"""SLR 核心编排引擎：全仓 POJO 索引 → 字段/注解/日志/注释扫描 → 去重排序 → 门禁判定。"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from slr.dictionary import load_catalog
from slr.git_diff import (
    get_added_line_numbers,
    get_changed_java_files,
    is_path_changed_since,
    real_rel,
    resolve_default_branch,
    resolve_diff_base,
    resolve_repo,
    to_display_path,
)
from slr import java_parser
from slr.java_parser import _TYPE_DECL_RE, JavaClassInfo, _extract_parents, declaration_levels, decode_java_source, mask_comments_and_literals, parse_java_source, read_java_text, type_body_brace
from slr.models import (
    SEVERITY_ORDER,
    FailureRecord,
    Finding,
    ReportData,
    ScanMeta,
    split_lines,
    validate_config_types,
)
from slr.pojo_config import is_pojo_file, is_test_java_file, load_pojo_config
from slr.scanners.comment_scan import scan_pojo_comments
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import compile_mask_patterns, load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring

# 字段类型里的类型标记，带可选的限定名：包名（com.a.UserDO），或者外层类名（OtherDTO.UserDO——这种写法不受简单名 import 的遮蔽），或者两者都有
_FIELD_TYPE_RE = re.compile(r"\b((?:[A-Za-z_$][\w$]*\.)+)?([A-Z][A-Za-z0-9_$]*)\b")
_Relations = dict[tuple[str, str], list[tuple[str, str, str | None]]]                  # (定义键, 类名) → [(字段名, 字段类型的简单类名, 写明的限定名或 None)]
_Impls = dict[tuple[str, str], list[tuple[str, str, bool]]]                             # (定义键, 类名) → [(父类型的简单类名, 写明的限定名, 这个类是不是顶层类)]
_Enclosings = dict[tuple[str, str], set[str]]                                            # (包, 类名) → {包住它的类型链（Outer.Mid）}
_Supers = dict[tuple[str, str], list[tuple[str, str]]]                                  # (定义键, 类名) → [(父类型的简单类名, 写明的限定名)]，接口也算
_PROJECT_CONFIG_NAME = ".slr.json"
_SOURCE_DECODE_REASON = "哪种编码都解不开，部分字符已被替换：注释与日志模板规则对这个文件必然失效"      # 哪种编码都解不开都不能悄悄扫出「无发现」
_CONFIG_LIST_KEYS = (
    "whitelist", "blacklist", "en_us_whitelist", "mask_call_patterns",
    "logger_names", "safe_wrapper_methods", "pojo_dirs", "pojo_suffixes", "exclude_paths",
)
_CONFIG_BOOL_KEYS = ("detect_system_out", "detect_print_stack_trace")


def _reject_undecodable(value: Any, where: str) -> None:
    """配置的键和值里任何一层（含嵌套的对象 / 数组）都不能有孤立代理字符。"""
    if isinstance(value, str):
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise ValueError(f"{where} 含无法编码的字符（孤立代理字符），请改成正常的 UTF-8 文本: {ascii(value)}")
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and any(0xD800 <= ord(ch) <= 0xDFFF for ch in k):
                raise ValueError(f"{where} 的键 {ascii(k)} 含无法编码的字符（孤立代理字符），请改成正常的 UTF-8 文本")
            _reject_undecodable(v, f"{where} 中 {k}")
    elif isinstance(value, list):
        for v in value:
            _reject_undecodable(v, where)


def _load_project_config(repo: Path, config_path: Path | None = None) -> dict[str, Any]:
    """加载项目级配置覆盖（默认 <repo>/.slr.json，或 --config 显式路径）。"""
    path = config_path if config_path is not None else (repo / _PROJECT_CONFIG_NAME)
    if config_path is not None and not path.is_file():
        raise FileNotFoundError(f"指定的配置文件不存在: {path}")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"项目配置文件格式错误（需为 JSON 对象）: {path}")
    validate_config_types(data, _CONFIG_LIST_KEYS, _CONFIG_BOOL_KEYS, f"项目配置 {path}")
    # JSON 转义就能写出孤立代理字符：配置附注里任何一层的键和值都会被原样带着，存盘时整份报告都写不出来
    _reject_undecodable(data, f"项目配置 {path}")
    encoding = data.get("source_encoding")
    if encoding is not None and not (isinstance(encoding, str) and _is_codec(encoding)):
        raise ValueError(f"项目配置 {path} 中 source_encoding 必须是 Python 认得的编码名（如 gbk、big5），现在是 {encoding!r}")
    return data


def _is_codec(name: str) -> bool:
    try:
        # 探测串要换成任何文本编码都解得开的字节（utf-32 还要求码点不超上限）；空串走不到编解码器；
        # codecs.lookup 也认 hex / base64 / zlib 这类字节转换编解码器，bytes.decode 才会把它们拒掉
        b"\x00\x01\x00\x00".decode(name)
    except (LookupError, ValueError):            # UnicodeError / binascii.Error 都是 ValueError 的子类：punycode 抛的就不是 UnicodeDecodeError
        return False
    return True


def _is_excluded_path(rel: str, exclude_patterns: list[str]) -> bool:
    for pat in exclude_patterns:
        p = pat.strip().replace("\\", "/")
        if not p:
            continue
        if rel == p or rel.startswith(p.rstrip("/") + "/") or fnmatch.fnmatchcase(rel, p):     # 各平台都区分大小写：fnmatch 只在 Windows 上折叠
            return True
    return False


_PKG_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)
_IMPORT_RE = re.compile(r"^\s*import\s+(?!static\b)([\w.]+?)(\.\*)?\s*;", re.M)
_STATIC_IMPORT_RE = re.compile(r"^\s*import\s+static\s+([\w.]+?)(\.\*)?\s*;", re.M)
_HEADER_STOP_RE = re.compile(r"[;{}]")


class _TypeContext(NamedTuple):
    """一个文件里「简单类名指哪个定义」的线索。"""
    package: str                             # 自己的包
    imports: dict[str, str]                  # 逐项 import 的名字 → 定义键的前缀：包名（import a.dto.UserDO），或者 import 的就是那个嵌套类时是
                                             # 「包名.外层类链」（import a.dto.Outer.UserDO → a.dto.Outer）。静态导入的成员类型也在里面
    top_level: frozenset[str]                # 本文件的顶层类型：整个编译单元都在它们的作用域里
    members: frozenset[str]                  # 只有一个顶层类型时它的成员类型：类体里都在作用域内（本类自己的 extends / implements 头里不算）
    narrow: frozenset[str]                   # 作用域盖不到整个文件的声明（局部类、嵌套类的成员、别的顶层类的成员，同一个简单名在更里层又声明了一次的也是）：分不清用的是哪一处
    deep: frozenset[str]                     # narrow 里同时也是唯一的顶层类型的成员的那几个（同一个简单名在更里层又声明了一次）：嵌套类的类头里看得到，取并集
    wildcards: tuple[str, ...]               # 通配 import：包名（import a.dto.*），或者一个类（import a.dto.Outer.*：它的嵌套类）
    static_wildcards: tuple[str, ...]        # 静态通配 import 的类（import static a.dto.Base.*）
    parents: tuple[tuple[str, str], ...]     # 本文件各个类型的父类型：(简单类名, 写明的限定名或空串)


_TYPE_CTX = _TypeContext
_OUTSIDE = ""       # _pick_package 的返回值之一：解析到了索引之外的类型（仓库外的类、没进索引的类），它没有敏感字段


def _type_context(masked_source: str) -> _TYPE_CTX:
    """入参是掩码后的源码：注释掉的旧 import 不算，也不能盖掉后面真实的 import。"""
    pkg = _PKG_RE.search(masked_source)
    imports: dict[str, str] = {}
    wildcards: list[str] = []
    for m in _IMPORT_RE.finditer(masked_source):
        if m.group(2):
            wildcards.append(m.group(1))
        else:
            outer, _, simple = m.group(1).rpartition(".")
            imports[simple] = outer
    static_wildcards: list[str] = []
    for m in _STATIC_IMPORT_RE.finditer(masked_source):
        if m.group(2):
            static_wildcards.append(m.group(1))
        else:
            # 静态导入只把这一个名字带进来（import static a.dto.Base.Inner）：它指的是 Base 里那个成员类型。同名的逐项 import 优先
            outer, _, simple = m.group(1).rpartition(".")
            if simple[:1].isupper():
                imports.setdefault(simple, outer)
    # 本文件声明的类型排在逐项 import 之前：同一个编译单元里声明的类型遮蔽单类型 import（JLS 6.4.1），它们也登记在本文件的包下；
    # import 的同名类反被它遮蔽。声明的作用域不一定盖到整个文件，按花括号深度分。
    declared = [(m.group("name"), level) for m, level in zip(_TYPE_DECL_RE.finditer(masked_source), declaration_levels(masked_source))]
    tops = frozenset(name for name, level in declared if level == 0)
    wide = frozenset(name for name, level in declared if level == 0 or (level == 1 and len(tops) == 1))   # 同名声明既有文件级的又有窄的：文件级的算
    # 同一个简单名在这个文件的几层里各声明了一次（Top.UserDO 和 Top.Mid.UserDO）：类体里裸写时，里外两层指的各是自己的那个，分不清，不算成员
    deep = (wide - tops) & frozenset(name for name, level in declared if level > 1)
    # 父类型：子类看得到父类型里的成员类型（Svc extends Base 里写 Inner.UserDO）
    parents: list[tuple[str, str]] = []
    for m in _TYPE_DECL_RE.finditer(masked_source):
        brace = type_body_brace(masked_source, m.end())
        if brace != -1:
            end = brace
        else:
            stop = _HEADER_STOP_RE.search(masked_source, m.end(), m.end() + 2000)
            end = stop.start() if stop else m.end() + 2000
        parents.extend(_extract_parents(masked_source[m.end():end]))
    return _TypeContext(
        package=pkg.group(1) if pkg else "",
        imports=imports,
        top_level=tops,
        members=(wide - tops) - deep,
        narrow=frozenset(name for name, _ in declared) - tops - ((wide - tops) - deep),
        deep=deep,
        wildcards=tuple(wildcards),
        static_wildcards=tuple(static_wildcards),
        parents=tuple(parents),
    )


def _def_key(enclosing: str, pkg: str) -> str:
    """类的定义键：顶层类是它的包名，嵌套类是「包名.外层类链」（a.dto.Outer.Mid）。索引按它分桶——
    同一个包里的顶层类和别的类里的嵌套类可以同名（a.dto.UserDO 和 a.dto.HolderVO.UserDO），不能并在一起。"""
    return f"{pkg}.{enclosing}" if enclosing else pkg


def _pick_package(simple: str, keys, ctx: _TYPE_CTX, *, header: bool = False, top_level: bool = True) -> str | None:
    """simple 这个名字在 ctx 这个文件里指向哪个定义（返回定义键，见 _def_key）：本文件声明的 → 逐项 import → 同包 → 通配 import。
    类体里继承来的同名成员类型不在这里分高下，由调用方用 _inherited_keys 并上去。
    按 Java 的规则：同一个编译单元里声明的类型遮蔽单类型 import，单类型 import 遮蔽同一个包里的同名类（JLS 6.4.1），通配 import 则不遮蔽。
    返回 _OUTSIDE：逐项 import 指向的就是它 import 的那个定义（顶层类，或者 import 的就是那个嵌套类），没进索引就是没有敏感字段，
    不会落到别的同名类上。返回 None：分不清（作用域盖不到整个文件的声明、同包和通配都对不上），调用方取并集。
    header：解析的是类头（extends / implements）里的名字。成员类型的作用域是类体、不含本类自己的头：顶层类的头里看不到它们，
    嵌套类的头声明在外层类的类体里，照常看得到；作用域更窄的声明在类头里一律不算。
    唯一的例外是 ctx.deep：它既是外层类的成员（嵌套类的头里看得到、压过逐项 import），又在更里层又声明了一次——嵌套类的头里分不清，取并集。"""
    if simple in ctx.top_level:
        return ctx.package
    if not (header and top_level) and simple in ctx.members:
        return f"{ctx.package}.{next(iter(ctx.top_level))}"       # 本文件唯一的顶层类型里的成员：嵌套类的定义键
    if not header and simple in ctx.narrow:
        return None
    if header and not top_level and simple in ctx.deep:
        return None
    imported = ctx.imports.get(simple)
    if imported is not None:
        return imported if imported in keys else _OUTSIDE
    if len(keys) == 1:
        return next(iter(keys))
    return next((k for k in (ctx.package, *ctx.wildcards) if k in keys), None)


def _candidates(hit: str | None, keys) -> set[str]:
    """_pick_package 的结果落到 keys 上：解析到了某个定义就只留它，分不清（None）是全部，索引之外（_OUTSIDE）是空集合。"""
    if hit == _OUTSIDE:
        return set()
    return set(keys) if hit is None else {hit}


def _inherited_keys(name: str, ctx: _TYPE_CTX, scope: _Scope | None) -> set[str]:
    """类体里从父类型继承来的同名成员类型（定义键）。本文件自己声明的同名类型遮蔽它（JLS 6.4.1），这时不看。
    父类型是按整个文件记的，分不清是文件里哪个类型继承来的：所以它不和逐项 import / 同包 / 通配分高下，由调用方并上去（宁多报不漏报）。"""
    if scope is None or name in ctx.top_level or name in ctx.members:
        return set()
    return scope.inherited(ctx).get(name, set())


def _outer_keys(name: str, ctx: _TYPE_CTX, pojo_defs: dict[str, set[str]], scope: _Scope | None = None) -> set[str] | None:
    """外层类的简单类名 name 在这个文件里是哪个（些）定义。和普通简单名同一套规则（声明 / 逐项 import / 同包 / 通配），
    另外静态导入的成员类型、从父类型继承来的成员类型（_inherited_keys）也看得到。同包和通配只带得来顶层类：别的类里的嵌套类不 import 就不在作用域里。
    返回 None：有顶层定义、这个文件里却认不出是哪一个，调用方取并集；空集合：索引之外，或者不在这个文件的作用域里。"""
    keys = pojo_defs.get(name)
    if not keys:
        return set()
    if name in ctx.top_level or name in ctx.members:            # 本文件声明的类型遮蔽继承来的同名成员类型，以它为准
        return _candidates(_pick_package(name, keys, ctx), keys)
    inherited = _inherited_keys(name, ctx, scope)
    if name in ctx.narrow or name in ctx.imports:
        return _candidates(_pick_package(name, keys, ctx), keys) | inherited
    top = set(scope.top_keys.get(name, ())) if scope is not None else set(keys)
    visible = {ctx.package} & top or {w for w in (*ctx.wildcards, *ctx.static_wildcards) if w in keys}
    if visible or inherited:
        return visible | inherited
    return None if top else set()


def _resolve_qualified(
    simple: str, hint: str | None, keys, ctx: _TYPE_CTX, pojo_defs: dict[str, set[str]], scope: _Scope | None = None,
) -> set[str]:
    """simple 前面带着限定名 hint（最后一个点前面的部分）时，在 ctx 这个文件里可能是哪些定义：返回定义键的集合，空集合 = 索引之外 / 不在这个文件的作用域里。
    限定名是定义键（包名 a.dto，或者包名加外层类链 a.dto.Outer.Mid）时就以它为准；全用简单类名写的外层类链（OtherDTO.UserDO、Outer.Mid.UserDO）
    从最外层起逐段解析——每一层归哪个定义由本文件的声明 / import / 包 / 继承决定，里一层是嵌套在外层定义里的那个（键 = 外层的键 + "." + 外层的类名）。
    没写限定名按本文件的声明 / import / 包解析。"""
    keys = keys or set()
    if not hint:
        return _candidates(_pick_package(simple, keys, ctx), keys)
    if hint in keys:
        return {hint}
    names = hint.split(".")
    if names[0] not in pojo_defs:
        return set()
    outer = _outer_keys(names[0], ctx, pojo_defs, scope)
    if outer is None:                    # 最外层分不清是哪个同名类：同名的那些里面嵌着的都算
        return {k for k in keys if k.endswith("." + hint)}
    for depth, name in enumerate(names[1:], 1):
        outer = {f"{k}.{names[depth - 1]}" for k in outer} & pojo_defs.get(name, set())
    return {f"{k}.{names[-1]}" for k in outer} & keys


def _record_class_relations(
    classes: list[JavaClassInfo],
    ctx: _TYPE_CTX,
    pojo_defs: dict[str, set[str]],
    top_keys: dict[str, set[str]],
    pojo_interfaces: dict[str, set[str]],
    impl_to_interfaces: _Impls,
    class_field_types: _Relations,
    class_ctx: dict[tuple[str, str], _TYPE_CTX],
    enclosing_of: _Enclosings,
    supers: _Supers,
) -> None:
    """记下仓里有哪些类（简单类名 → 定义键）以及类之间的关系，键是 (定义键, 类名)：不同模块里的同名类、同一个包里的顶层类和别的类里的嵌套类，互不串线。"""
    pkg = ctx.package
    for cls in classes:
        key = (_def_key(cls.enclosing, pkg), cls.name)
        pojo_defs.setdefault(cls.name, set()).add(key[0])
        if cls.enclosing:                       # 嵌套的接口 / 枚举一样有外层类限定的写法（OtherDTO.UserIF），所以记在分类之前
            enclosing_of.setdefault((pkg, cls.name), set()).add(cls.enclosing)
        else:
            top_keys.setdefault(cls.name, set()).add(pkg)
        class_ctx[key] = ctx
        supers[key] = cls.parents
        if cls.kind == "interface":
            pojo_interfaces.setdefault(cls.name, set()).add(key[0])
            continue
        if cls.is_spring_bean_only:
            continue
        if cls.parents:
            impl_to_interfaces.setdefault(key, []).extend((parent, hint, not cls.nested) for parent, hint in cls.parents)
        for f in cls.fields:
            if f.is_static:
                continue
            for hint, t in _FIELD_TYPE_RE.findall(f.type_name):
                if t != cls.name:
                    class_field_types.setdefault(key, []).append((f.name, t, hint.rstrip(".") if hint else None))


def _index_fields(pojo_index: dict[str, dict[str, set[str]]], classes: list[JavaClassInfo], sens_map: dict[str, set[str]], pkg: str) -> None:
    """把一个 POJO 文件里的敏感字段记进索引：桶按定义键分，同名的顶层类和别的类里的嵌套类不混在一起。
    sens_map 按简单类名给（field_scan 分不开同一个文件里的同名类）：一个文件里有几个同名类时，每一处都记上这同一份。"""
    def_keys: dict[str, set[str]] = {}
    for cls in classes:
        def_keys.setdefault(cls.name, set()).add(_def_key(cls.enclosing, pkg))
    for cname, sfields in sens_map.items():
        for k in def_keys.get(cname, {pkg}):
            pojo_index.setdefault(cname, {}).setdefault(k, set()).update(sfields)


class _Scope:
    """一次扫描里的类型索引，外加按定义键派生的几张表。"""

    def __init__(
        self,
        pojo_defs: dict[str, set[str]],
        top_keys: dict[str, set[str]],
        class_ctx: dict[tuple[str, str], _TYPE_CTX],
        supers: _Supers,
    ) -> None:
        self.defs = pojo_defs                             # 简单类名 → 定义键
        self.top_keys = top_keys                           # 简单类名 → 它的顶层定义所在的包
        self.class_ctx = class_ctx
        self.supers = supers
        self.top_names: dict[str, set[str]] = {}            # 包 → 这个包里的顶层类的简单类名
        self.members_of: dict[tuple[str, str], set[str]] = {}   # (定义键, 类名) → 直接写在它里面的成员类型的简单类名
        self.nested_outers: dict[str, list[tuple[str, str, str, str]]] = {}
        # 外层类链上某一层的简单类名 → [(那一层的外层类的定义键, 从这一层往里的写法, 嵌套类的定义键, 嵌套类的简单类名)]
        self._inherited: dict[int, tuple[_TYPE_CTX, dict[str, set[str]]]] = {}

    def finalize(self, enclosing_of: _Enclosings) -> _Scope:
        for name, pkgs in self.top_keys.items():
            for p in pkgs:
                self.top_names.setdefault(p, set()).add(name)
        for (pkg, name), chains in enclosing_of.items():
            for chain in chains:
                parts = chain.split(".")
                # 嵌套类的定义键 = 包名 + "." + 外层类链；它直接的外层类是链的最后一段（键 = 链去掉最后一段）。同包的顶层类定义键相同，
                # 所以这张表按 (定义键, 类名) 记
                self.members_of.setdefault((pkg if len(parts) == 1 else f"{pkg}.{'.'.join(parts[:-1])}", parts[-1]), set()).add(name)
                for i in range(len(parts)):
                    # import 到链的哪一层，就从那一层写起（import a.dto.Outer.Mid 之后写 Mid.UserDO）
                    outer_key = pkg if i == 0 else f"{pkg}.{'.'.join(parts[:i])}"
                    self.nested_outers.setdefault(parts[i], []).append((outer_key, ".".join(parts[i:]) + "." + name, f"{pkg}.{chain}", name))
        return self

    def inherited(self, ctx: _TYPE_CTX) -> dict[str, set[str]]:
        """这个文件的类型从父类型那里继承来的成员类型：简单名 → 定义键。沿继承链一直往上找，每个父类型按它自己那个文件的 import 解析。
        结果连着 ctx 一起缓存：非 POJO 文件的 ctx 用完就没了，光按 id() 缓存会被后来者顶掉。
        解析父类型时会回头问这个文件的继承（类头里写 extends Outer.UserIF，Outer 没 import、靠同包看得见），所以先登记再算：
        重入进来的拿到「到目前为止」的结果，不会再往下递归。父类型逐个解析、解析一个走完再解析下一个：写了限定名的那个，它的限定符
        （Outer.UserIF 里的 Outer、嵌套类头里 Sub.Token 的 Sub）可能是前面某个父类型带进来的成员；一时解析不上的等别的都走完再试，
        到没有进展为止。"""
        cached = self._inherited.get(id(ctx))
        if cached is not None and cached[0] is ctx:
            return cached[1]
        out: dict[str, set[str]] = {}
        self._inherited[id(ctx)] = (ctx, out)
        seen: set[tuple[str, str]] = set()
        frontier: list[tuple[str, str]] = []
        pending = sorted(ctx.parents, key=lambda parent: bool(parent[1]))     # 没写限定名的排前面：它们带进来的成员，后面的父类型用得上
        while pending:
            waiting: list[tuple[str, str]] = []
            moved = False
            for parent, hint in pending:
                keys = _resolve_qualified(parent, hint, self.defs.get(parent), ctx, self.defs, self)
                (frontier.extend((k, parent) for k in keys) if keys else waiting.append((parent, hint)))
                moved = moved or bool(keys)
                while frontier:                     # 解析一个就走完：下一个父类型的限定符可能是这一个带进来的成员
                    key = frontier.pop()
                    if key in seen:
                        continue
                    seen.add(key)
                    outer_key, name = key
                    for member in self.members_of.get(key, ()):
                        out.setdefault(member, set()).add(f"{outer_key}.{name}")
                    parent_ctx = self.class_ctx.get(key)
                    if parent_ctx is not None:
                        for grand, g_hint in self.supers.get(key, ()):
                            frontier.extend((k, grand) for k in _resolve_qualified(grand, g_hint, self.defs.get(grand), parent_ctx, self.defs, self))
            pending = waiting if moved else []      # 一时没解析上的（限定符要靠别的父类型带进来）等一轮再试；这一轮谁也没解析上就到头了
        return out


def _sensitivity(
    simple: str, ctx: _TYPE_CTX, pojo_defs: dict[str, set[str]], pojo_index: dict[str, dict[str, set[str]]], hint: str | None = None,
    scope: _Scope | None = None,
) -> set[str] | None:
    """simple 在 ctx 这个文件里指向的那个定义的敏感字段；分不清是哪个同名定义时取并集（宁多报不漏报）。"""
    keys = pojo_defs.get(simple)
    if not keys:
        return None
    hits = _resolve_qualified(simple, hint, keys, ctx, pojo_defs, scope)
    if hint is None:                        # 裸简单名：字段在类体里，继承来的同名成员类型也看得到
        hits = hits | _inherited_keys(simple, ctx, scope)
    by_pkg = pojo_index.get(simple, {})
    return set().union(*(by_pkg.get(k, set()) for k in hits)) or None


def _propagate_nested_pojo_sensitivity(
    pojo_defs: dict[str, set[str]],
    pojo_index: dict[str, dict[str, set[str]]],
    pojo_interfaces: dict[str, set[str]],
    impl_to_interfaces: _Impls,
    class_field_types: _Relations,
    class_ctx: dict[tuple[str, str], _TYPE_CTX],
    scope: _Scope | None = None,
    max_hops: int = 3,
) -> None:
    """将敏感度沿领域接口实现（Impl->Interface）与字段组合（Outer->FieldType）最多传递 3 跳。
    简单类名在多个包里都有定义时，按引用方所在文件的包 / import / 继承认它是哪一个；都对不上才取并集。"""
    # 1. 实现类敏感 -> 仓内领域 POJO 接口敏感（如 AlipayPayClientConfig -> PayClientConfig）
    for (def_key, cls_name), parents in impl_to_interfaces.items():
        own = pojo_index.get(cls_name, {}).get(def_key)
        if not own:
            continue
        for parent, hint, top_level in parents:
            keys = pojo_interfaces.get(parent)
            if not keys:
                continue
            ctx = class_ctx[(def_key, cls_name)]
            # 写了限定名就以它为准（指向仓库外的 `implements com.ext.UserIF` 不能落到仓里的同名接口上）；没写按本文件的声明 / import / 包解析
            if hint:
                targets = _resolve_qualified(parent, hint, keys, ctx, pojo_defs, scope)
            else:
                targets = _candidates(_pick_package(parent, keys, ctx, header=True, top_level=top_level), keys)
            for target in targets:
                pojo_index.setdefault(parent, {}).setdefault(target, set()).update(own)

    # 2. 组合字段类型敏感 -> 外层 POJO 敏感（如 PayChannelDO.config: PayClientConfig）
    for _ in range(max_hops):
        changed = False
        for key, ftypes in class_field_types.items():
            for fname, ftype, hint in ftypes:
                tags = _sensitivity(ftype, class_ctx[key], pojo_defs, pojo_index, hint, scope)
                if not tags:
                    continue
                tag = f"{fname}({ftype})"
                bucket = pojo_index.setdefault(key[1], {}).setdefault(key[0], set())
                if tag not in bucket:
                    bucket.add(tag)
                    changed = True
        if not changed:
            break


def _collect_all_java_files(repo: Path) -> list[str]:
    """全仓的 .java 相对路径（可显示名）。符号链接按它自己的路径列，不解析：换了链接的文件和 diff 模式一样归在它的路径上，
    是不是 POJO 也按这个路径算。目录上的符号链接不进（os.walk 不跟进）；打不开的文件链接（悬空 / 成环）由引擎记 failure。
    同一份源码的两条路径（链接指向仓内的文件）由 _one_path_per_source 合成一条。"""
    result: list[str] = []
    skip = {".git", "target", "build", "node_modules", ".idea", ".gradle"}
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for fn in filenames:
            if fn.endswith(".java"):
                try:
                    # 非 UTF-8 文件名用可显示名（坏字节写成 %XX），读文件时用 real_rel 换回去
                    rel = to_display_path(Path(dirpath, fn).relative_to(repo).as_posix())
                except ValueError:                  # dirpath 不在仓库里（上级目录上的符号链接被解析进了别的路径）
                    continue
                result.append(rel)
    return sorted(result)


def _one_path_per_source(repo: Path, files: list[str], pojo_dirs: frozenset[str], pojo_suffixes: tuple[str, ...]) -> list[str]:
    """全量扫描：同一份源码的两条路径只留一条——指向仓内文件的符号链接和它的目标、同一个文件的硬链接。否则同一个问题按两条路径各报一次、文件数也多计。
    两条路径按路径算 POJO 与否可能不一样（POJO 检查只在算得上的那条路径上有），所以算得上 POJO 的优先；
    都算得上或都算不上，留先列进来的那条。打不开的文件链接（悬空 / 成环）各得各的路径，由引擎各记一条 failure。"""
    kept: dict[tuple, str] = {}               # 真实文件 → 留下来的路径
    for rel in files:
        path = repo / real_rel(rel)
        try:
            st = path.stat()                  # 跟着链接看目标：硬链接 / 软链接指向的同一个文件，(设备号, inode) 相同
        except OSError:
            st = None
        key = ("file", st.st_dev, st.st_ino) if st is not None and st.st_ino else ("path", os.path.realpath(path)) if st is not None else ("missing", rel)
        if key in kept:
            is_pojo = is_pojo_file(path, repo, pojo_dirs, pojo_suffixes)
            if is_pojo == is_pojo_file(repo / real_rel(kept[key]), repo, pojo_dirs, pojo_suffixes):
                continue
            if not is_pojo:
                continue
        kept[key] = rel
    return sorted(kept.values())


def deduplicate_and_sort(findings: list[Finding]) -> list[Finding]:
    """按 (category, file, line, symbol) 去重，同位置留严重度高的。已仲裁项（verdict 非 open）和 LLM 留了意见的发现是审计痕迹，
    按 id 各自保留；其余按来源（规则 / LLM）各自去重。"""
    best: dict[tuple, Finding] = {}
    for f in findings:
        # 审计痕迹按 id 各自保留；规则发现与 LLM 补漏项落在同一位置时也各留各的——
        # 否则把 LLM 那条判成误报，会连带抹掉规则的确定性发现
        key = (f.dedup_key, f.id) if f.verdict != "open" or f.verdict_reason else (f.dedup_key, f.source)
        prev = best.get(key)
        if prev is None:
            best[key] = f
            continue
        f_rank = (0 if f.is_active() else 1, SEVERITY_ORDER.get(f.severity, 9))
        p_rank = (0 if prev.is_active() else 1, SEVERITY_ORDER.get(prev.severity, 9))
        if f_rank < p_rank:
            best[key] = f
    return sorted(
        best.values(),
        key=lambda x: (
            0 if x.is_active() else 1,
            SEVERITY_ORDER.get(x.severity, 9),
            x.file,
            x.line,
            x.rule_id,
        ),
    )


def evaluate_gate(findings: list[Finding], fail_on: list[str], *, include_llm: bool = False) -> str:
    """根据活跃发现与 --fail-on 规则计算门禁状态：BLOCKED / WARN / PASS。"""
    fail_set = {s.strip().upper() for s in fail_on if s.strip()}
    active = [f for f in findings if f.is_active() and (include_llm or f.source == "rule")]
    if any(f.severity.upper() in fail_set for f in active):
        return "BLOCKED"
    if active:
        return "WARN"
    return "PASS"


def _format_config_note(head: str, proj_cfg: dict[str, Any]) -> str:
    return head + ": " + " | ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in proj_cfg.items())


def _config_label(repo: Path, config_file: Path) -> tuple[str, str | None]:
    """→ (配置在报告里的叫法, 它在仓库内的真实相对路径或 None)。仓库内写相对路径，仓库外只写文件名：
    报告是拿去分享的，不带着扫描机的目录结构；叫法用可显示名，文件名里的非 UTF-8 字节不能原样进报告。"""
    try:
        rel = config_file.resolve().relative_to(repo).as_posix()
    except ValueError:                       # 仓库外的 --config：由调用方给定
        return to_display_path(f"{config_file.name}（仓库外）"), None
    return to_display_path(rel), rel


def _uncomparable_note(label: str, proj_cfg: dict[str, Any], exc: Exception) -> str:
    return _format_config_note(f"项目配置 {label} 本次变更新增/修改状态无法比对（{exc}）", proj_cfg)


def _project_config_note(repo: Path, config_file: Path, proj_cfg: dict[str, Any], compare_ref: str) -> str:
    """把生效中的项目配置摆到明面上：.slr.json 能白名单掉发现，不能让它静默生效。"""
    label, rel = _config_label(repo, config_file)
    note = f"项目配置 {label}"
    if rel is not None:
        try:
            changed = is_path_changed_since(repo, compare_ref, rel)
        except (subprocess.SubprocessError, OSError) as exc:   # 附注只是提示：git 超时 / 起不来不能让整个扫描白跑
            return _uncomparable_note(label, proj_cfg, exc)
        if changed:
            note += " 本次变更新增/修改（请评审其中的豁免项）"
    return _format_config_note(note, proj_cfg)


def run_scan(repo_path: Path, **kwargs: Any) -> ReportData:
    """扫描入口。兜底编码是进程级状态：按被扫仓库设了之后要还原，不漏给同一进程里之后的解码。"""
    previous = java_parser.FALLBACK_ENCODINGS
    try:
        return _run_scan(repo_path, **kwargs)
    finally:
        java_parser.FALLBACK_ENCODINGS = previous


def _run_scan(
    repo_path: Path,
    *,
    branch: str | None = None,
    full_scan: bool = False,
    fail_on: list[str] | None = None,
    skip_comments: bool = False,
    include_tests: bool = False,
    config_path: Path | None = None,
) -> ReportData:
    t0 = time.monotonic()
    repo = resolve_repo(repo_path)
    fail_levels = fail_on if fail_on is not None else ["P0", "P1"]
    proj_cfg = _load_project_config(repo, config_path)
    config_file = config_path if config_path is not None else repo / _PROJECT_CONFIG_NAME
    # 非 UTF-8 仓库（如 Big5）按项目声明的编码读，GBK 仍由内置兜底覆盖；每次扫描都重置，免得上一个仓库的设置残留
    java_parser.FALLBACK_ENCODINGS = tuple(dict.fromkeys((str(proj_cfg.get("source_encoding") or "gb18030"), "gb18030")))
    exclude_paths = [str(p) for p in proj_cfg.get("exclude_paths", []) if str(p).strip()]

    if full_scan:
        base_ref = branch or "FULL_SCAN"
        java_files = _collect_all_java_files(repo)
        untracked_set: set[str] = set()
        added_lines_map: dict[str, set[int]] | None = None
        mode = "full"
    else:
        base_ref = resolve_default_branch(repo, branch)
        java_files, untracked_set = get_changed_java_files(repo, base_ref)
        added_lines_map = get_added_line_numbers(repo, base_ref)
        mode = "diff"

    if not include_tests:
        java_files = [rel for rel in java_files if not is_test_java_file(rel)]
    if exclude_paths:
        java_files = [rel for rel in java_files if not _is_excluded_path(rel, exclude_paths)]

    catalog = load_catalog(
        extra_whitelist=set(proj_cfg.get("whitelist", [])),
        extra_blacklist=set(proj_cfg.get("blacklist", [])),
        extra_en_us_whitelist=set(proj_cfg.get("en_us_whitelist", [])),
    )
    log_cfg = load_log_config()
    if proj_cfg.get("mask_call_patterns"):
        compile_mask_patterns(proj_cfg["mask_call_patterns"], str(config_file))     # 报错指向真正的来源文件
        log_cfg["mask_call_patterns"] = list(log_cfg.get("mask_call_patterns", [])) + list(proj_cfg["mask_call_patterns"])
    if proj_cfg.get("safe_wrapper_methods"):
        log_cfg["safe_wrapper_methods"] = list(dict.fromkeys(
            [*log_cfg.get("safe_wrapper_methods", []), *proj_cfg["safe_wrapper_methods"]]
        ))
    if proj_cfg.get("logger_names"):
        log_cfg["logger_names"] = list(dict.fromkeys(list(log_cfg.get("logger_names", [])) + list(proj_cfg["logger_names"])))
    if "detect_system_out" in proj_cfg:
        log_cfg["detect_system_out"] = bool(proj_cfg["detect_system_out"])
    if "detect_print_stack_trace" in proj_cfg:
        log_cfg["detect_print_stack_trace"] = bool(proj_cfg["detect_print_stack_trace"])

    pojo_dirs, pojo_suffixes = load_pojo_config()
    if proj_cfg.get("pojo_dirs"):
        pojo_dirs = pojo_dirs | frozenset(str(d).strip().lower() for d in proj_cfg["pojo_dirs"] if str(d).strip())
    if proj_cfg.get("pojo_suffixes"):
        extra_sufs = [str(s).strip().lower() for s in proj_cfg["pojo_suffixes"] if str(s).strip()]
        pojo_suffixes = tuple(dict.fromkeys((*pojo_suffixes, *extra_sufs)))

    if mode == "full":
        java_files = _one_path_per_source(repo, java_files, pojo_dirs, pojo_suffixes)
    pojo_files = [
        rel for rel in java_files
        if is_pojo_file(repo / rel, repo, pojo_dirs, pojo_suffixes)
    ]
    changed_pojo_set = set(pojo_files)

    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    pojo_defs: dict[str, set[str]] = {}                           # 简单类名 → 定义键（_def_key）
    top_keys: dict[str, set[str]] = {}                            # 简单类名 → 它的顶层定义所在的包
    pojo_interfaces: dict[str, set[str]] = {}                     # 简单类名 → 定义键
    impl_to_interfaces: _Impls = {}
    class_field_types: _Relations = {}
    class_ctx: dict[tuple[str, str], _TYPE_CTX] = {}
    enclosing_of: _Enclosings = {}
    supers: _Supers = {}
    pojo_index: dict[str, dict[str, set[str]]] = {}              # 简单类名 → 定义键 → 敏感字段
    pojo_summaries: list[dict] = []
    missing: set[str] = set()

    def _skip_missing(rel: str, abs_path: Path) -> None:
        """diff 列出的文件打不开——工作区里没有（稀疏检出 / 部分克隆），或者是个坏掉的符号链接：留一条记录，不能既不出发现也不吭声。"""
        if rel not in missing:
            missing.add(rel)
            why = "符号链接无法解析（悬空或成环）" if abs_path.is_symlink() else "diff 里有这个文件、工作区里没有（稀疏检出 / 部分克隆）"
            failures.append(FailureRecord("file_missing", rel, f"{why}，已跳过"))

    def _file_added_lines(rel: str) -> set[int] | None:
        if added_lines_map is None or rel in untracked_set:
            return None
        # 纯重命名/复制不在 added_lines_map 中 → 返回空集合（不重报存量代码）
        return added_lines_map.get(rel, set())

    # 1. 变更 POJO 字段 + @ToString 扫描
    for rel in pojo_files:
        abs_path = repo / real_rel(rel)
        if not abs_path.is_file():
            _skip_missing(rel, abs_path)
            continue
        try:
            source = read_java_text(abs_path)
        except OSError as exc:
            failures.append(FailureRecord("pojo_parse", rel, to_display_path(str(exc))))
            continue
        masked = mask_comments_and_literals(source)
        classes = parse_java_source(source, masked=masked)
        lines = split_lines(source)
        ctx = _type_context(masked)
        file_added = _file_added_lines(rel)

        f_findings, sens_map, summaries = scan_pojo_fields(rel, lines, classes, catalog, file_added)
        findings.extend(f_findings)
        _index_fields(pojo_index, classes, sens_map, ctx.package)
        _record_class_relations(classes, ctx, pojo_defs, top_keys, pojo_interfaces, impl_to_interfaces, class_field_types, class_ctx, enclosing_of, supers)
        pojo_summaries.extend(summaries)

        # 仅当该 POJO 有真实新增行（或全量/未跟踪）时才检查 @ToString，且按类区间过滤未改动内部类
        if file_added is None or len(file_added) > 0:
            findings.extend(
                scan_tostring(rel, lines, classes, catalog, sens_map, added_lines=file_added, log_config=log_cfg)
            )

    # 1b. diff 模式下补充索引仓库内未变更 POJO，确保 LOG_WHOLE_POJO 联动生效
    if mode == "diff" and java_files:
        for rel in _collect_all_java_files(repo):
            if rel in changed_pojo_set or (not include_tests and is_test_java_file(rel)):
                continue
            if exclude_paths and _is_excluded_path(rel, exclude_paths):
                continue
            if not is_pojo_file(repo / rel, repo, pojo_dirs, pojo_suffixes):
                continue
            abs_path = repo / real_rel(rel)
            if not abs_path.is_file():
                continue
            try:
                source, replaced = decode_java_source(abs_path.read_bytes())
            except OSError:
                continue
            if replaced:
                failures.append(FailureRecord("source_decode", rel, _SOURCE_DECODE_REASON))
            masked = mask_comments_and_literals(source)
            classes = parse_java_source(source, masked=masked)
            ctx = _type_context(masked)
            _, sens_map, _ = scan_pojo_fields(rel, split_lines(source), classes, catalog, added_lines=set())
            _index_fields(pojo_index, classes, sens_map, ctx.package)
            _record_class_relations(classes, ctx, pojo_defs, top_keys, pojo_interfaces, impl_to_interfaces, class_field_types, class_ctx, enclosing_of, supers)

    for name, keys in pojo_defs.items():
        # 干净的定义也要在索引里占个位置：日志扫描要认得出「写明了包名的那个同名类是干净的」
        for k in keys:
            pojo_index.setdefault(name, {}).setdefault(k, set())
    scope = _Scope(pojo_defs, top_keys, class_ctx, supers).finalize(enclosing_of)
    _propagate_nested_pojo_sensitivity(pojo_defs, pojo_index, pojo_interfaces, impl_to_interfaces, class_field_types, class_ctx, scope)
    flat_index = {name: set().union(*by_pkg.values()) for name, by_pkg in pojo_index.items() if any(by_pkg.values())}
    ambiguous = [name for name in flat_index if len(pojo_defs.get(name, ())) > 1]

    def _pojo_view(masked_source: str) -> dict[str, set[str]]:
        """日志扫描用的「类名 → 敏感字段」：按这个文件的声明 / import / 包 / 继承挑出它真正引用的那个定义。要看的名字：同名类有好几个定义的、
        从父类型继承来的成员类型的简单名、
        以及本文件声明过、import 过的——哪怕全仓只有一个同名 POJO，服务类里自己嵌的同名类也不是它。其余的名字没有歧义，照用全局索引。
        另外带上外层类短写法的键（OtherDTO.UserDO、Outer.Mid.UserDO、Mid.UserDO → 敏感字段）：链上那一层的外层类是个简单名，按这个文件的
        声明 / import / 包 / 继承认它指的是哪个定义，只认得出一个时就是它，分不清时取并集。认不到、或者解析到干净的定义时没有这个键——
        日志扫描据此不报，也不退回全局索引。"""
        ctx = _type_context(masked_source)
        view = dict(flat_index)
        declared_or_imported = ctx.top_level | ctx.members | ctx.narrow | set(ctx.imports)
        inherited = scope.inherited(ctx)
        for name in (set(ambiguous) | (declared_or_imported & view.keys()) | (inherited.keys() & pojo_defs.keys())):
            hit = _pick_package(name, pojo_defs[name], ctx)
            if hit is None:                 # 分不清是哪个同名定义：照用全局的并集
                continue
            # 解析到了某个定义：类体里继承来的同名成员类型也看得到，并上去（_inherited_keys）
            resolved = _candidates(hit, pojo_defs[name]) | _inherited_keys(name, ctx, scope)
            fields = set().union(*(pojo_index[name].get(k, set()) for k in resolved))
            if fields:
                view[name] = fields
            else:
                view.pop(name, None)
        # 这个文件看得到的外层类简单名：本文件声明 / import 的（含静态导入的成员类型）、从父类型继承来的、自己包里的和通配 import 的包里的顶层类，
        # 以及通配 import 带进来的：包里的顶层类（import a.dto.*），或者一个类的成员类型（import a.dto.Base.*、import static a.dto.Base.*）
        visible = declared_or_imported | inherited.keys()
        for pkg in (ctx.package, *ctx.wildcards):
            visible |= scope.top_names.get(pkg, set())
        for spelled in (*ctx.wildcards, *ctx.static_wildcards):
            outer_key, _, outer_name = spelled.rpartition(".")
            visible |= scope.members_of.get((outer_key, outer_name), set())
        for outer in visible & scope.nested_outers.keys():
            hit = _outer_keys(outer, ctx, pojo_defs, scope)
            for outer_key, spelling, key, name in scope.nested_outers[outer]:
                if hit is None or outer_key in hit:
                    view[spelling] = view.get(spelling, set()) | pojo_index[name][key]
        return view

    # 2. 日志扫描（全部变更 Java 文件）
    for rel in java_files:
        abs_path = repo / real_rel(rel)
        if not abs_path.is_file():
            _skip_missing(rel, abs_path)
            continue
        try:
            source, replaced = decode_java_source(abs_path.read_bytes())
        except OSError as exc:
            failures.append(FailureRecord("log_scan", rel, to_display_path(str(exc))))
            continue
        if replaced:
            failures.append(FailureRecord("source_decode", rel, _SOURCE_DECODE_REASON))
        masked = mask_comments_and_literals(source)       # 掩码一次，POJO 视图和日志扫描共用
        findings.extend(scan_logs(rel, source, catalog, log_cfg, _pojo_view(masked), _file_added_lines(rel), pojo_by_package=pojo_index, masked=masked))

    # 3. Checkstyle POJO 注释检查（过滤掉纯重命名无新增行的 POJO）
    comment_targets = [rel for rel in pojo_files if _file_added_lines(rel) is None or len(_file_added_lines(rel) or set()) > 0]
    if not skip_comments and comment_targets:
        c_findings, c_failures = scan_pojo_comments(repo, comment_targets, added_lines_map)
        findings.extend(c_findings)
        failures.extend(c_failures)

    findings = deduplicate_and_sort(findings)
    gate_status = evaluate_gate(findings, fail_levels)
    duration_ms = int((time.monotonic() - t0) * 1000)

    config_note = ""
    if proj_cfg:
        try:
            config_note = _project_config_note(
                repo, config_file, proj_cfg, resolve_diff_base(repo, base_ref) if mode == "diff" else "HEAD"
            )
        except (subprocess.SubprocessError, OSError) as exc:   # 收尾的 git 调用挂了：扫描结果照常出
            config_note = _uncomparable_note(_config_label(repo, config_file)[0], proj_cfg, exc)

    meta = ScanMeta(
        repo=to_display_path(repo.name),
        branch=base_ref,
        mode=mode,
        timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        duration_ms=duration_ms,
        scanned_java_files=len(java_files),
        scanned_pojo_files=len(pojo_files),
        fail_on=fail_levels,
        gate_status=gate_status,
        repo_root=to_display_path(str(repo)),      # 可显示名（坏字节写成 %XX）：原样带代理字符的话，存盘时整份报告都写不出来
        repo_key=hashlib.sha256(os.fsencode(str(repo))).hexdigest()[:12],
        source_encoding=str(proj_cfg.get("source_encoding") or ""),
        config_note=config_note,
    )
    return ReportData(meta=meta, findings=findings, failures=failures, pojo_summaries=pojo_summaries)
