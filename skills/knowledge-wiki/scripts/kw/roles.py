"""角色：模块里同一种角色的文件合成一份模板——认角色、选代表、统计同类的共识与变体。

角色是数据：栈登记表给默认角色，wiki.json 的 roles 里 id 相同的覆盖它、其余排在该栈默认角色后面。"""

from __future__ import annotations

import json
import re
from collections import Counter

from .codegraph import N
from .ontology import check as check_concept
from .scan import code_chars, generated_member, in_file, lex, node_doc
from .util import (CONFIG_NAME, FUNC_KINDS, KwError, TEST_CASE_GLOBS, TEST_GLOBS, VAR_KINDS, file_lines, lang_of, matches,
                   module_of)


ROLE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")

# 认法：顶层类型上的注解、继承的名字、类型名、声明形式、文件路径、这个文件有哪种入口
COND_KINDS = ("annotations", "extends", "suffix", "decl", "glob", "entry_kind")

# 语言自带、人人都有的注解与装饰器：不算一种「写法」
NOISE = frozenset(["Override", "property", "classmethod", "staticmethod"])

# 类型声明写在文件里、注解挂在类型上的语言：只有它们扫顶层类型（CodeGraph 不给 Java 的 record 建类型节点）；
# TS、Go、Python、Rust 的角色靠路径和入口种类认
TYPE_LANGS = ("java", "kotlin")

JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".nvue")     # .nvue 是 uni-app 的页面，写法同 .vue

# 函数签名里算「写法」的词：修饰词与可见性。返回类型不算——它每个方法都不同，带上它同类文件就两两不同
MODS = frozenset(("public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
                  "open", "override", "suspend", "inline", "internal"))

_SKIP_FILES = frozenset(["package-info.java", "module-info.java"])

# 角色对象里认的键：别的多半是拼错了（overlapp、dispaly），悄悄忽略的话改了一轮还以为生效了。
# concept 把角色绑到本体里的一类（ontology/core.json 的 roles），跨栈共用一套叫法；没绑的由 kw.py ontology 点名
ROLE_KEYS = frozenset(["id", "display", "stack", "match", "overlap", "kind", "concept"])
DECL_KINDS = ("class", "record", "interface", "enum", "object")


def display_width(text):
    """终端显示宽度：中日韩字符算 2。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


# ---------------------------------------------------------------- 顶层类型

# 注解参数里还能嵌套注解（@A(@B(@C(1)))）：括号剥到三层，字符串保持原子
_ANN_P1 = r'\([^()]*\)'
_ANN_P2 = r'\((?:[^()"]|"[^"]*"|' + _ANN_P1 + r')*\)'
_ANN_ARGS = r'\((?:[^()"]|"[^"]*"|' + _ANN_P2 + r')*\)'
_LEADING_ANN = r'(?:@[\w.]+(?:' + _ANN_ARGS + r')?\s+)*'
_MODIFIERS = ("public|protected|private|abstract|final|static|sealed|non-sealed|strictfp|open|data|value|inner|"
              "annotation|expect|actual|external|companion|override|operator|inline|suspend|internal")
# 种类：Kotlin 的 enum class / fun interface、Java 的 @interface 写法不同，各归到自己的种类（见 _decl_kind）；名字可以是 Kotlin 的反引号名字
_DECL = re.compile(r"^(%s)(?:(?:%s)\s+)*(@\s*interface|enum\s+class|fun\s+interface|class|record|interface|enum|object)\s+(`[^`\n]+`|\w+)"
                   % (_LEADING_ANN, _MODIFIERS))
_PUBLIC = re.compile(r"^(?:%s)(?:(?:%s)\s+)*public\s" % (_LEADING_ANN, _MODIFIERS))
_ANN_NAME = re.compile(r"@([\w.]+)")
_KIND_OF = {"@interface": "interface", "enumclass": "enum", "funinterface": "interface"}


def _decl_kind(raw, pattern=None):
    """这一行是不是类型声明 → (种类, 名字)，不是返回 None。pattern 缺省只认顶格的（_DECL_NESTED 允许缩进）。"""
    m = (pattern or _DECL).match(raw)
    if not m:
        return None
    return _KIND_OF.get("".join(m.group(2).split()), m.group(2)), m.group(3).strip("`")


def _paren_delta(text):
    """一行里括号的净深度：按 _code_only 抹掉字符串与注释之后的代码算——字符串里的括号、转义引号都不碍事。"""
    code = _code_only(text)
    return code.count("(") - code.count(")")


def _peel(text, l, r):
    """把 l…r 包着的内容从里往外剥干净，原位留一个空格（嵌套几层都剥得掉）：("<", ">") 剥泛型，("(", ")") 剥参数表。
    留空格是因为索引的签名里注解的右括号后面常常不空格：@RequestParam("count")Integer count——不留的话注解名和类型粘成一个词。"""
    inner = re.compile(re.escape(l) + "[^" + re.escape(l + r) + "]*" + re.escape(r))
    while True:
        bare = inner.sub(" ", text)
        if bare == text:
            return text
        text = bare


def _supers(head):
    """声明头（到左花括号为止）里 extends / implements 的类型名；Kotlin 的 `: Base()` 也认。"""
    head = re.split(r"\bwhere\b", head)[0]    # Kotlin：where T : Base 是类型参数的上界，不是继承
    head = _peel(head, "<", ">")              # 泛型参数里的 extends 不是继承
    got = []
    for m in (re.search(r"\bextends\s+(.+?)(?=\bimplements\b|$)", head), re.search(r"\bimplements\s+(.+?)$", head)):
        got += re.findall(r"\b[A-Z]\w*", m.group(1)) if m else []
    if not got:                               # Kotlin：主构造的参数表里也有冒号，先把它整个抹掉（带嵌套括号的也抹得掉）
        head = _peel(head, "(", ")")
        m = re.search(r"\b(?:class|interface|object)\s+\S+[^:{]*:\s*(.+?)$", head)
        got = re.findall(r"\b[A-Z]\w*", m.group(1)) if m else []
    return list(dict.fromkeys(got))


def _code_only(text):
    """一行里算代码的部分：字符串字面量的内容抹掉，`//`、`/*` 起的注释截掉。
    注解行尾常跟一句说明（`@DS(x) // 再开启 @Transactional 事务`），参数里也常有带 @ 的字符串（`@PreAuthorize("@ss.hasPermission(…)")`）：
    那里面提到的 @X 不是注解，不当成「类注解」去计数，证据也不会指到一行其实没有它的代码上。"""
    out, q, i = [], "", 0
    while i < len(text):
        c = text[i]
        if q:
            if c == "\\":
                i += 1
            elif c == q:
                q = ""
        elif c in "\"'":
            q = c
        elif text[i:i + 2] in ("//", "/*"):
            break
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _ann_names(text):
    """文本里挂在声明上的注解名（最后一段）：字符串、注释里的 @X 不算（见 _code_only），
    注解参数里嵌套的注解值也不算——@JsonSubTypes({ @Type(…) }) 里的 Type 不是这个声明的注解。"""
    return [a.rsplit(".", 1)[-1] for a in _ANN_NAME.findall(_peel(_code_only(text), "(", ")"))]


def _no_bom(lines):
    """第 1 行开头的 BOM 去掉：`^` 锚定的 _DECL 过不了它，声明就在第 1 行的文件会一个类型都认不出。"""
    return [lines[0].lstrip("\ufeff")] + lines[1:] if lines and lines[0].startswith("\ufeff") else lines


def _decl_head(lines, i):
    """声明头：从声明行起到收尾的 { 或 ; 之前的代码，拼成一行。注解参数里的花括号、字符串与注释里的都不算收尾；
    字符串与注释本身也不留——注解参数里的 where（@Query("… where x = 1")）会把 _supers 的声明头切掉半截，
    注释里提到的 extends / implements 也不是这个声明继承的东西。
    撞到下一个顶格的类型声明就停：没有体的声明（Kotlin 的 `interface Marker`）等不到自己的收尾符，不能一路吞到文件尾。"""
    depth, out, at = 0, [], i
    for li, col, c in code_chars(lines, i, len(lines) - 1, "java"):
        if li != at:
            if depth <= 0 and not lines[li][:col].strip() and _decl_kind(lines[li]):
                break
            at = li
        if c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif c in "{;" and depth <= 0:
            break
        out.append(c)
    return " ".join("".join(out).split())


def type_decls(lines):
    """Java / Kotlin 文件里顶格的类型声明 → [{"kind", "name", "anns", "ann_at", "supers", "line", "public"}]（行号 1 基）。

    只看顶格的：嵌在类里面的类型跟着外层走。注解取声明行开头的，和上方紧挨着的注解行（参数可以折行）。"""
    out = []
    lines = _no_bom(lines)
    for i, raw in enumerate(lines):
        decl = _decl_kind(raw)
        if decl is None:
            continue
        anns, at = _ann_names(_DECL.match(raw).group(1)), {}
        j, depth, in_block = i - 1, 0, False       # depth：从下往上数的括号净深度，负数说明还在某个注解的参数里
        while j >= 0:                              # in_block：向上撞进了块注释内部（这一行有落单的 */）
            t = lines[j].strip()
            if in_block:
                k = t.find("/*")
                if k < 0:
                    j -= 1             # 块注释中间：注释文字里的括号不参与深度——不然一个「(」就把扫描顶断、上面的注解全丢
                    continue
                t = t[:k].strip()      # 注释从这一行开始：/* 之前的部分仍是代码，照常走下面的判定
                in_block = False
                if not t:
                    j -= 1
                    continue
            else:
                k = t.find("*/")
                if k >= 0 and "/*" not in t[:k]:
                    in_block = True    # 块注释的收尾：开头在更上面，整行跳过
                    j -= 1
                    continue
            if depth < 0 and t.startswith(("//", "/*", "*")):
                j -= 1                 # 还在某个注解的参数里：参数块中间夹的注释行（被注释掉的值、说明）不算结束，括号也不数
                continue
            d = _paren_delta(t)
            if _decl_kind(lines[j]) is not None or t.startswith(("//", "/*", "*")) or (depth + d >= 0 and not t.startswith("@")):
                break
            if t.startswith("@") and depth + d >= 0:   # 把深度带回 ≥ 0 的 @ 行才是挂在这个声明上的注解；深度还是负数时遇到的 @ 行，
                found = _ann_names(t)                  # 是别的声明参数表里的，或是注解参数里嵌套的注解值——都不算
                anns[0:0] = found
                for a in found:                   # 一行写几个注解，各记各的行号；光杆的 @（合并冲突的残留）没有名字，跳过
                    at.setdefault(a, j + 1)
            depth += d
            j -= 1
        out.append({"kind": decl[0], "name": decl[1], "anns": list(dict.fromkeys(anns)), "ann_at": at,
                    "supers": _supers(_decl_head(lines, i)), "line": i + 1, "public": _PUBLIC.match(raw) is not None})
    return out


def main_decl(decls):
    """文件的主类型：public 的优先，其次第一个。"""
    return next((d for d in decls if d["public"]), decls[0] if decls else None)


_DECL_NESTED = re.compile("[ \\t]*" + _DECL.pattern[1:])      # 允许缩进：嵌在类里的也算


def decl_supers(lines, name):
    """叫这个名字的类型声明（含嵌在别的类里的——type_decls 只认顶格的）的祖先名 → [名…]；没有这个声明返回 []。
    判法与 type_decls 同一套（_supers(_decl_head)），取第一个匹配的声明。"""
    lines = _no_bom(lines)
    for i, raw in enumerate(lines):
        decl = _decl_kind(raw, _DECL_NESTED)
        if decl is None or decl[1] != name:
            continue
        return _supers(_decl_head(lines, i))
    return []


def record_decls(lines, have, path=""):
    """Java / Kotlin 里索引不建节点的类型声明（record、object），含嵌在类里的 → [N]。节点范围到声明头收尾的 { 或 ; 那一行。

    have：这个文件里已经有节点的类型名，重名的不重复算。只认 record 与 object：类、接口、枚举索引里有。
    path：文件在仓库里的路径，写进节点——补注的键是「路径::名字」，节点不带路径就永远对不上。"""
    out = []
    lines = _no_bom(lines)
    for i, raw in enumerate(lines):
        decl = _decl_kind(raw, _DECL_NESTED)
        if decl is None or decl[0] not in ("record", "object") or decl[1] in have:
            continue
        n = N()
        n.id, n.kind, n.name = "record:%d" % i, decl[0], decl[1]
        n.qn, n.path, n.lang, n.sig, n.doc, n.deco = n.name, path, "", "", "", []
        n.start = i + 1
        hit = head_end(lines, i)
        if hit is None:
            continue
        n.end = hit[0] + 1
        out.append(n)
    return out


def head_end(lines, start):
    """类型声明头到名字之后第一个顶层的 { 或 ; → (行, 列)（0 基）；没有返回 None。start 是声明行（0 基）。
    顶层的才算：注解参数里（@Format({1, 2})）、主构造参数表里的 { ; 不算。不设行数上限——头再长也只是扫到收尾符为止；
    撞到下一个顶格的类型声明还没等到收尾符的（没有体的声明），不算有：返回 None。start 是声明行（0 基）。"""
    depth = 0
    for li, col, c in code_chars(lines, start, len(lines) - 1, "java"):
        if li > start and depth <= 0 and not lines[li][:col].strip() and _decl_kind(lines[li]):
            return None
        if depth <= 0 and c in "{;":
            return li, col
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
    return None


# ---------------------------------------------------------------- 读角色

def _role(raw, where, stack=None):
    def bad(why):
        shown = json.dumps(raw, ensure_ascii=False)[:120] if isinstance(raw, (dict, list)) else raw
        raise KwError("%s 的 roles 里%s：%s" % (where, why, shown))

    if not isinstance(raw, dict) or not isinstance(raw.get("match"), list) or not raw["match"]:
        return bad("每个角色要有非空的 match（认法的列表）")
    rid = raw.get("id")
    if rid is None:
        return bad("每个角色要有 id")
    if not isinstance(rid, str) or not ROLE_ID_RE.fullmatch(rid):
        return bad("角色 id 只许小写字母、数字、连字符、下划线，首位要是字母或数字")
    stray = sorted(set(raw) - ROLE_KEYS)
    if stray:
        return bad("角色 %s 有不认识的键 %s（只认 %s）" % (rid, "、".join(stray), " / ".join(sorted(ROLE_KEYS))))
    stack = stack or raw.get("stack")
    if not isinstance(stack, str) or not stack:
        return bad("角色 %s 没说属于哪个栈（要有 stack）" % rid)
    conds = []
    for cond in raw["match"]:
        if not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in COND_KINDS:
            return bad("角色 %s 的认法要是单键的对象，键取 %s 之一" % (rid, " / ".join(COND_KINDS)))
        kind, val = next(iter(cond.items()))
        vals = val if isinstance(val, list) else [val]
        if not vals or not all(isinstance(v, str) and v for v in vals):
            return bad("角色 %s 的 %s 要是非空字符串或字符串列表" % (rid, kind))
        if kind in ("extends", "suffix"):
            for v in vals:
                try:
                    re.compile(v)
                except re.error as e:
                    return bad("角色 %s 的 %s 正则写错了（%s）" % (rid, kind, e))
        if kind == "decl" and not set(vals) <= set(DECL_KINDS):
            return bad("角色 %s 的 decl 要是 %s 之一，多出 %s" % (rid, " / ".join(DECL_KINDS), "、".join(sorted(set(vals) - set(DECL_KINDS)))))
        if kind == "annotations":              # 写成 @Service、带包名的也认：比对用的是简单名
            vals = [v.lstrip("@").rsplit(".", 1)[-1] for v in vals]
        conds.append((kind, vals))
    role = {"id": rid, "display": str(raw.get("display") or rid), "stack": stack, "match": conds}
    concept = check_concept(raw.get("concept"), "%s 的 roles 里角色 %s" % (where, rid), "roles")
    if concept:
        role["concept"] = concept       # 没绑的不加这个键：没写 concept 的栈里，角色对象与从前一字不差
    return role


def load_roles(cfg, registry):
    """→ {栈 id: [角色…]}。登记表给默认角色；wiki.json 的 roles 里 id 相同的覆盖它，其余排在该栈默认角色后面。"""
    out = {st["id"]: [_role(r, "stacks/%s.json" % st["id"], st["id"]) for r in st.get("roles", [])] for st in registry}
    # 入口种类的词表：登记表各栈 entries 的 kind、引擎按 page_file_glob 自己生成的 page_file、wiki.json 的 extra_entries 里手工登记的
    kinds = {ed.get("kind") for st in registry for ed in st.get("entries", []) if isinstance(ed, dict)} | {"page_file"}
    kinds |= {spec.get("kind") for spec in cfg.get("extra_entries") or [] if isinstance(spec, dict)}
    seen = {}
    for order, raw in enumerate(cfg.get("roles", []) or []):
        role = _role(raw, CONFIG_NAME)
        rid = role["id"]
        if rid in seen:                        # 复制一条角色忘了改 id：后一条静默盖掉前一条，前一条认的文件就没了着落
            raise KwError("%s 的 roles 里角色 %s 写了两遍（第 %d 条与第 %d 条）：要改默认角色就只留改的那一条，另一种角色换一个 id" % (
                CONFIG_NAME, rid, seen[rid], order + 1))
        seen[rid] = order + 1
        role["order"] = order                 # 在配置里的先后：几个点名的 glob 角色抢同一个文件时按它认（assign_roles）
        for kind, vals in role["match"]:
            if kind == "entry_kind" and not set(vals) <= kinds:
                raise KwError("%s 的 roles 里，角色 %s 的 entry_kind 要是登记表或 extra_entries 里有的入口种类"
                              "（引擎按 page_file_glob 生成的 page_file 也算），%s 没见过" % (CONFIG_NAME, rid, "、".join(sorted(set(vals) - kinds))))
        if all(k == "glob" for k, _ in role["match"]):
            role["user_glob"] = True      # 用户点名的纯 glob 角色：不受模块栈与扩展名限制（登记表自带的 glob 角色照旧受限）
        elif raw.get("overlap") is not None or raw.get("kind") is not None:
            raise KwError("%s 的 roles 里，角色 %s 不是纯 glob 认法，不能写 overlap / kind（overlap 只裁决点名角色与现有角色的重叠，"
                          "kind 只给分层角色）" % (CONFIG_NAME, rid))
        if raw.get("overlap") is not None:
            if raw["overlap"] not in ("preempt", "coexist"):
                raise KwError("%s 的 roles 里，角色 %s 的 overlap 要是 preempt（点名的先认）或 coexist（两份并存）" % (
                    CONFIG_NAME, role["id"]))
            role["overlap"] = raw["overlap"]
        if raw.get("kind") is not None:            # layer：仓库自己的分层角色，按顺序认，撞上现有角色不报重叠
            if raw["kind"] != "layer":
                raise KwError("%s 的 roles 里，角色 %s 的 kind 只认 layer（分层角色：按顺序认，与现有角色重叠时不报）"
                              % (CONFIG_NAME, role["id"]))
            role["layer"] = True
        if role["stack"] not in out:
            raise KwError("%s 的 roles 里，角色 %s 的栈 %s 没认出来：stack 要写 stacks 里有的栈" % (
                CONFIG_NAME, role["id"], role["stack"]))
        lst = out[role["stack"]]
        for i, old in enumerate(lst):
            if old["id"] == role["id"]:
                lst[i] = role
                break
        else:
            lst.append(role)
    return out


def _fits(role, path, decl, kinds):
    for kind, vals in role["match"]:
        if kind == "glob":
            if matches(path, vals):
                return True
        elif kind == "entry_kind":
            if kinds and set(vals) & set(kinds):
                return True
        elif decl is not None:
            if kind == "annotations" and set(vals) & set(decl["anns"]):
                return True
            if kind == "extends" and any(re.search(v, s) for v in vals for s in decl["supers"]):
                return True
            # suffix 是「以它结尾」：VO、VO$、.*VO$ 三种写法都成立（从前是 fullmatch，带 $ 的写法永远匹配不上）。
            # 结尾的 $ 是锚点才去掉——Dto\$ 里的是字面量（匹配以 Dto$ 结尾的名字），去掉就剩个落单的反斜杠；要匹配内部类 Foo$Dto 写 \$Dto
            if kind == "suffix" and any(re.search(r"(?:%s)$" % (v[:-1] if v.endswith("$") and not v.endswith("\\$") else v),
                                                 decl["name"]) for v in vals):
                return True
            if kind == "decl" and decl["kind"] in vals:
                return True
    return False


def rel_path(path, module):
    """仓库相对路径 → 模块相对路径（写进模板里短一些）。"""
    if module not in (".", "") and path.startswith(module.rstrip("/") + "/"):
        return path[len(module) + 1:]
    return path


def rel_dir(path, module):
    """文件在模块里的目录（模块相对路径）；模块根下的文件是 `.`。"""
    rel = rel_path(path, module)
    return rel.rsplit("/", 1)[0] if "/" in rel else "."


def stack_exts(registry):
    """{栈 id: {它的源文件扩展名（小写）}}。"""
    return {st["id"]: {e.lower() for e in st.get("entry_exts", [])} for st in registry}


def _sits_out(f, usable):
    """不参与认角色的文件：被忽略的、生成物、测试、package-info。"""
    return (f not in usable or matches(f, TEST_GLOBS) or matches(f, TEST_CASE_GLOBS)
            or f.rsplit("/", 1)[-1] in _SKIP_FILES)


def assign_roles(root, files, cfg, role_map, exts_of, usable, entry_kinds):
    """文件按「模块 → 该模块的栈 → 角色顺序」归位，一个文件只归第一个认它的角色
    （用户点名的角色带 overlap 时例外：coexist 两处都记，preempt 抢先认）。

    → ({(模块, 角色 id): {"role": 角色, "files": […]}},
       {模块: {目录: [没归角色的文件]}},
       {模块: {扩展名: 个数}},
       {(模块, 点名角色 id): [(文件, 它现在归的角色 id)]})。
    第三个是没参与的：语言不属于这个模块认出的栈（多半是还没登记的栈），不算「没归角色」。
    第四个是点名角色与现有角色的重叠、还没写 overlap 的——报告给用户裁决，不算认领。
    usable：没被忽略、不是生成物的文件；entry_kinds：{文件: {它有的入口种类}}；exts_of：stack_exts 的结果。"""
    mods = cfg.get("modules", [])
    stacks_of = {m.get("path", "."): m.get("stacks", []) for m in mods if isinstance(m, dict)}
    free = sorted((r for rs in role_map.values() for r in rs if r.get("user_glob")), key=lambda r: r["order"])   # 按在 wiki.json 里的先后
    roles_of, exts_in, members, unroled, skipped, overlap = {}, {}, {}, {}, {}, {}
    for f in sorted(files):
        lang = lang_of(f)
        if lang is None or _sits_out(f, usable):      # 引擎没有登记器的语言（.sql、.proto……）在这一关放下：unsupported_files 单列
            continue
        module = module_of(f, mods)
        if module not in roles_of:        # 几个栈都定义了的角色（page）：排在前面的栈说了算
            merged = {}
            for s in stacks_of.get(module, []):
                for r in role_map.get(s, []):
                    merged.setdefault(r["id"], r)       # 同名的角色留第一个栈的定义，后面的栈不覆盖它
            for r in free:                 # 用户点名的纯 glob 角色排最后：正常角色先认
                merged.setdefault(r["id"], r)
            roles_of[module] = list(merged.values())
            exts_in[module] = set().union(*(exts_of.get(s, set()) for s in stacks_of.get(module, []))) if stacks_of.get(module) else set()
        ext = "." + f.rsplit(".", 1)[-1].lower()
        if ext not in exts_in[module] and not any(_fits(r, f, None, ()) for r in free):
            # 「没参与」说的是语言不属于所在模块认出的栈。按认出的栈判，不按角色表判：
            # 只认出没有角色的栈（sql-migration/proto）时角色表是空的，文件会三个桶都进不去、静默消失
            if stacks_of.get(module):
                skipped.setdefault(module, Counter())[ext] += 1
            continue
        decl = main_decl(type_decls(file_lines(root, f))) if lang in TYPE_LANGS else None
        # 用户点名的角色与正常角色抢同一个文件时按 overlap 裁决：preempt 点名的先认（文件离开原角色），
        # coexist 两份并存；没写就保持现状（归正常角色），记进 overlap 报告让用户裁决
        hit = next((r for r in free if _fits(r, f, None, ())), None)
        role = next((r for r in roles_of[module] if not r.get("user_glob") and _fits(r, f, decl, entry_kinds.get(f, ()))), None)
        if hit is not None and role is not None and hit.get("overlap") == "preempt":
            members.setdefault((module, hit["id"]), {"role": hit, "files": []})["files"].append(f)
        elif role is not None:
            members.setdefault((module, role["id"]), {"role": role, "files": []})["files"].append(f)
            if hit is not None:
                if hit.get("overlap") == "coexist":
                    members.setdefault((module, hit["id"]), {"role": hit, "files": []})["files"].append(f)
                elif not hit.get("layer"):          # 分层角色撞上现有角色是路径本来就会盖住的，不必每次跑都问一遍
                    overlap.setdefault((module, hit["id"]), []).append((f, role["id"]))
        elif hit is not None:
            members.setdefault((module, hit["id"]), {"role": hit, "files": []})["files"].append(f)
        elif roles_of[module]:
            unroled.setdefault(module, {}).setdefault(rel_dir(f, module), []).append(f)
    return members, unroled, skipped, overlap


def unsupported_files(files, usable, mods, exts_of):
    """出不了模板的源文件 → {模块: {扩展名: 个数}}：本仓库认出的栈声称认这种扩展名，模板引擎却没有它的登记器
    （.sql、.proto……不在 SKELETON_LANG 里）。assign_roles 在 lang is None 那一关把它们放下了——不进角色、不进「没归角色」、
    也不进「没参与」，三个桶都看不见；登记表认 sql-migration / proto，补 stacks/*.json 这张药方治不了它，所以单列一栏。"""
    known, out = set().union(*exts_of.values()), {}
    for f in sorted(files):
        name = f.rsplit("/", 1)[-1]
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in known and lang_of(f) is None and not _sits_out(f, usable):
            out.setdefault(module_of(f, mods), Counter())[ext] += 1
    return out


# ---------------------------------------------------------------- 选代表

def pick_representative(root, files, graph, deco=None):
    """代表文件：写法最能代表同类 → 有注释的符号多 → 函数数最接近中位数 → 路径字典序。
    「写法」= 类声明的形式与类注解 + 每个函数上的注解组合，同一形状的同类文件越多分越高。只看有注释的符号最多的话，
    一个少数派的、恰好写着注释的文件会当选（芋道的 35 个 Mapper 里 3 个带注释的 Redis DAO 之一），模板登记的写法就不是同类的主流写法。
    deco 是 decorates_of 的结果：Java / Kotlin / Python 的注解在它里面（Rust 的属性在节点自己身上），不传就没有方法注解。
    索引过期的节点、注解处理器生成的成员（Lombok 的 getter，源码里没有）不算。"""
    info, shapes = {}, {}
    for f in files:
        lines = file_lines(root, f)
        funcs = [n for n in graph.by_file.get(f, ()) if n.kind in FUNC_KINDS and in_file(n, lines)
                 and not generated_member(lines, n)]
        info[f] = (sum(1 for n in funcs if node_doc(root, n).strip()), len(funcs))
        cls = main_decl(type_decls(lines)) if lang_of(f) in TYPE_LANGS else None
        shape = [(cls["kind"],) + tuple(sorted(cls["anns"]))] if cls else []
        # 函数：注解 + 修饰词（去重）。返回类型不进：每个方法的返回类型各不相同，带上的话同类文件几乎两两不同，等于没算
        shape += [tuple(sorted(marks_of(n, deco or {}))) + (tuple(m for m in sorted(set(n.sig.split("(", 1)[0].split()))
                                                                 if m in MODS and m != n.name),) for n in funcs]
        shapes[f] = tuple(shape)
    score = Counter(shapes.values())
    sizes = sorted(v[1] for v in info.values())
    med = sizes[len(sizes) // 2]
    return sorted(files, key=lambda f: (-score[shapes[f]], -info[f][0], abs(info[f][1] - med), f))[0]


# ---------------------------------------------------------------- 共识与变体


def _sig_parts(sig):
    """索引给的签名 → (参数表, 左括号之前, 右括号之后)。索引的写法各语言不同：Java 是「返回类型 (参数)」，
    TS / Python / Rust 是「(参数): 类型」「(参数) -> 类型」，Go 是「(参数) 类型」或「(参数) (多值)」。
    字符串里的括号不算；括号配不上时参数表给空串。"""
    sig = sig or ""
    i = sig.find("(")
    if i < 0:
        return "", sig.strip(), ""
    depth, j, quote = 0, i, ""
    while j < len(sig):
        c = sig[j]
        if quote:
            if c == "\\":                 # 转义引号（\"）不是字符串的结尾——与 _code_only 同一口径
                j += 1
            elif c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        j += 1
    if depth != 0:
        return "", sig.strip(), ""
    return sig[i + 1:j], sig[:i].strip(), sig[j + 1:].strip()


def _ret_type(before, after, lang):
    """签名里的返回类型，去掉泛型与空白；没有就是空串。
    括号后面跟着 -> 或 : 的（TS / Python / Rust）按括号后面取；Java 是「返回类型 (参数)」，按括号前面取。
    Kotlin 不硬套 Java 的：它的签名长成哪种样子，就按哪种走。"""
    m = re.match(r"(?:->|:)\s*(.*)", after, re.S)
    if m is None and lang in TYPE_LANGS:
        return re.split(r"[<\s\[]", before, 1)[0]
    body = (m.group(1) if m else after).strip().lstrip("|& \n")
    if body.startswith("("):                 # Go 的多返回值
        return "(多值)"
    return re.split(r"[<\s(]", re.sub(r"[{\n]", " ", body), 1)[0].strip()


def _split_params(text):
    """参数表按最外层的逗号切开；注解的参数、泛型、字符串里的逗号不算。"""
    out, cur, depth, quote, esc = [], [], 0, "", False
    for c in re.sub(r"\s+", " ", text):
        if quote:
            if esc:                        # 转义引号（\"）不是字符串的结尾——与 _code_only 同一口径
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c in "([{<":
            depth += 1
        elif c in ")]}>":
            depth -= 1
        elif c == "," and depth <= 0:
            if "".join(cur).strip():
                out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def _type_key(t):
    """构造参数的类型名 → 一类：「QuotaService」是 *Service，「String」就是 String；全大写的后缀同样归类（「UserDAO」是 *DAO）。"""
    m = re.search(r"[A-Z][a-z0-9]+$", t) or re.search(r"[A-Z]+$", t)
    return "*" + m.group(0) if m and len(m.group(0)) < len(t) else t


def _share(counter, total, cap=6, at_least=1):
    """计数 →「@RestController 19/19」这样的条目，多的在前；超过 cap 的并成「等」，出现次数不足 at_least 的并成最后一行「其它」。
    total 为 0 时不出（at_least：只出现一次的注入类型没有代表性）。"""
    if not total:
        return []
    items = ["%s %d/%d" % (k, n, total) for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])) if n >= at_least]
    items = items[:cap] + (["等 %d 项" % (len(items) - cap)] if len(items) > cap else [])
    rest = sum(1 for n in counter.values() if n < at_least)
    if rest:                                # 「其它」不占 cap 里的名额，也不让「等 N 项」把它数进去
        items.append("其它 %d 项不足 %d 个" % (rest, at_least))
    return items


def _counts(counter, cap=6):
    items = ["%s %d" % (k, n) for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))]
    return items[:cap] + (["等 %d 种" % (len(items) - cap)] if len(items) > cap else [])


def marks_of(node, deco):
    """节点上挂的注解 / 属性，带各自语言的写法：索引的 decorates 引用是 `@X`，Rust 的属性是 `#[x]`。
    节点的 decorators 列只对 Rust 当属性读：别的语言往这一列里放的不是写在源码上的东西
    （Java 的 Lombok 生成成员带着一个 lombok 标记，当成写法印出来就是 #[lombok]）。"""
    out = {"@" + a for a in deco.get(node.id, ()) if a not in NOISE}
    if lang_of(node.path) == "rust":
        out |= {"#[" + x + "]" for x in node.deco if x.rsplit("::", 1)[-1] not in NOISE}
    return out


def _tag_end(tag):
    """开标签到哪儿结束 → 第一个属性值外的 > 的下标（Vue 3.3 的 generic="T extends Foo<Bar>"：引号里的 > 不算）；
    这一行上没有（开标签跨行）返回 -1。"""
    q = None
    for i, c in enumerate(tag):
        if q:
            if c == q:
                q = None
        elif c in "\"'":
            q = c
        elif c == ">":
            return i
    return -1


_VUE_TAG = re.compile(r"<!--|</?template(?=[\s/>]|$)|</?script(?=[\s/>]|$)")


def _vue_script(lines):
    """Vue 单文件组件：只留 <script> 块里的脚本，其余抹成空串——行数不变（同一行上隔着标签的几段脚本用空格接起来）。
    按块认，不看标签在行首还是行中间：HTML 注释（<!-- -->）里的不算；<template> 里面（按嵌套数）的 <script> 是模板正文；
    开标签到属性值外的第一个 > 为止（generic="T extends Foo<Bar>" 引号里的不算）；
    脚本体到第一个 </script> 为止——与 Vue 自己的解析器一样，字符串里的 </script> 也算（合法写法是 <\\/script>）；
    自闭合的 <script src="…"/> 没有脚本体；开标签自己跨行的，下一行起就算脚本（夹在标签里的属性行不碍事）。
    shortcut: 顶格写的 <script> 不看 <template> 的嵌套数——嵌套数被属性值、字符串里的 <template> 带偏时，块级标签仍是块级标签；
    真要连模板正文里顶格写的 <script> 也排除，再按属性值切模板"""
    out, keep, on, inc, depth = [], [], False, False, 0     # on：在脚本体里；inc：在 HTML 注释里；depth：<template> 的嵌套
    for raw in lines:
        rest, bol = raw, True
        while rest:
            if on:
                e = rest.find("</script")
                if e < 0:
                    keep.append(rest)
                    break
                keep.append(rest[:e])
                rest, on = rest[e + 9:], False
            elif inc:
                e = rest.find("-->")
                if e < 0:
                    break
                rest, inc = rest[e + 3:], False
            else:
                m = _VUE_TAG.search(rest)
                if not m:
                    break
                top = bol and m.start() == 0      # 顶格：第 0 列（块级标签都顶格写，模板正文里的都缩进）
                rest = rest[m.start():]
                if rest.startswith("<!--"):
                    inc, rest = True, rest[4:]
                elif rest.startswith("<template"):
                    depth, rest = depth + 1, rest[9:]
                elif rest.startswith("</template"):
                    depth, rest = max(depth - 1, 0), rest[10:]
                elif rest.startswith("</script"):
                    rest = rest[9:]                              # 没开过就收的落单标签
                elif depth and not top:                         # <template> 里的 <script>：模板正文
                    rest = rest[7:]
                else:
                    e = _tag_end(rest)
                    if e < 0:                                   # 开标签自己跨行
                        rest, on = "", True
                    elif rest[:e].rstrip().endswith("/"):       # 自闭合的外部脚本没有脚本体
                        rest = rest[e + 1:]
                    else:
                        rest, on = rest[e + 1:], True
            bol = False
        out.append(" ".join(keep))
        keep = []
    return out


def _js_code(lines, lang="ts"):
    """JS / TS / Vue 文件的代码：注释去掉，字符串留着（import 的来源写在字符串里）；模板串（反引号）不留，单行的也不留——
    它的正文不是代码，里面的 `import … from`、`request(` 不算。→ [行]，与 lines 一一对应。

    建在公共的词法器 lex 上：它知道反引号串从哪一行开、到哪一行闭（从前一行一行地认，模板串的正文被当成代码数了），
    也认正则字面量里的 //。.vue 只读 <script> 块：模板正文里的反引号、注释符都不是 JS——
    落单的一个反引号会让后面的内容全成了「字符串」，<script> 的导入 / 导出 / 调用一个都数不到。"""
    if lang == "vue":
        lines = _vue_script(lines)
    text = "\n".join(lines)
    out, pos = list(text), 0
    for kind, tok in lex(text, "ts"):
        if kind == "c" or kind == "s" and (tok[0] == "`" or "\n" in tok):
            out[pos:pos + len(tok)] = re.sub(r"[^\n]", " ", tok)     # 等长抹掉、换行留着：行号、列都不变
        pos += len(tok)
    return "".join(out).split("\n")


def role_facts(root, module, files, rep, graph, deco, triggers=()):
    """同类的共识与变体 → [(标签, [条目])]，没有内容的标签不出；最后一项是「代表里没有的写法」。

    deco 是 decorates_of 的结果；triggers 是这些文件的入口触发词 [(文件, 触发词)]。"""
    total = len(files)
    facts, decls = [], {}
    for f in files:
        if lang_of(f) in TYPE_LANGS:
            d = main_decl(type_decls(file_lines(root, f)))
            if d:
                decls[f] = d
    nd = len(decls)
    facts.append(("放在哪", _share(Counter(rel_dir(f, module) for f in files), total, cap=3)))
    tails = Counter()
    for d in decls.values():
        m = re.search(r"[A-Z][a-z0-9]+$", d["name"]) or re.search(r"[A-Z]+$", d["name"])
        if m and len(m.group(0)) < len(d["name"]):
            tails["*" + m.group(0)] += 1
    facts.append(("命名", _share(tails, nd, cap=2) if tails and tails.most_common(1)[0][1] * 2 >= nd else []))
    facts.append(("类型", _share(Counter(d["kind"] for d in decls.values()), nd)))

    cls, supers, where = Counter(), Counter(), {}
    for f in sorted(decls):
        for a in decls[f]["anns"]:
            cls["@" + a] += 1
            where.setdefault(("类注解", "@" + a), (f, decls[f]["ann_at"].get(a, decls[f]["line"])))
        for s in decls[f]["supers"]:
            supers[s] += 1
    facts.append(("类注解", _share(cls, nd, cap=8)))
    facts.append(("继承/实现", _share(supers, nd, cap=4, at_least=2)))

    fn, field, param, ret, inj, injected = Counter(), Counter(), Counter(), Counter(), Counter(), 0

    def live(f):
        """这个文件里算数的节点：行范围在文件里的（伸到外面是索引过期），函数还得是源码里真有的
        （注解处理器生成的成员——Lombok 的 getter——索引建了节点、源码里没有；单行的字段长得跟它一样，所以只对函数判）。"""
        lines = file_lines(root, f)
        return [n for n in graph.by_file.get(f, ()) if in_file(n, lines) and not (n.kind in FUNC_KINDS and generated_member(lines, n))]

    for f in sorted(files):
        lang, nodes = lang_of(f), live(f)
        for n in nodes:
            marks = marks_of(n, deco)
            if n.kind in FUNC_KINDS:
                for a in sorted(marks):
                    fn[a] += 1
                    where.setdefault(("函数注解", a), (f, n.start))
                args, before, after = _sig_parts(n.sig)
                for a in _ann_names(args):
                    param["@" + a] += 1
                r = _ret_type(before, after, lang)
                if r:
                    ret[r] += 1
            elif n.kind in VAR_KINDS:
                for a in sorted(marks):
                    field[a] += 1
                    where.setdefault(("字段注解", a), (f, n.start))
        if lang == "java" and f in decls:            # 注入：构造参数
            injected += 1
            ctor = next((n for n in nodes if n.kind in FUNC_KINDS and n.name == decls[f]["name"]), None)
            keys = set()
            for p in _split_params(_sig_parts(ctor.sig)[0]) if ctor is not None else ():
                bare = _peel(_code_only(p), "(", ")")      # 字符串、注解的参数都不看
                anns = _ANN_NAME.findall(bare)
                words = [w for w in re.findall(r"[\w.$]+", _ANN_NAME.sub("", bare)) if w not in MODS]     # 索引的签名留着 final 一类的修饰词，它们不是类型
                if anns:
                    keys.add("@" + anns[0].rsplit(".", 1)[-1])
                elif words:
                    keys.add(_type_key(words[0]))
            for k in sorted(keys):
                inj[k] += 1
    facts.append(("注入", _share(inj, injected, cap=4, at_least=2)))     # 分母只数真走进了「注入」这段的文件（Kotlin 的、没有顶层声明的进不了）
    facts.append(("函数注解", _counts(fn, cap=8)))
    facts.append(("字段注解", _counts(field)))
    facts.append(("参数注解", _counts(param)))
    facts.append(("返回类型", _counts(ret, cap=5)))

    verbs = Counter()
    for _, t in triggers:
        m = re.match(r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", t) or re.match(
            r"@(Get|Post|Put|Patch|Delete|Request)Mapping\b", t)
        if m:
            verbs[m.group(1).upper()] += 1
    facts.append(("入口方法", _counts(verbs) if verbs and not fn else []))     # 有注解可数时（Java）方法已经在了

    # 代表里没有的写法：同类的别的文件用过、代表文件没用上的，带出现次数和一个出处
    have = {("类注解", "@" + a) for a in decls.get(rep, {}).get("anns", ())}
    for n in live(rep):
        if n.kind in FUNC_KINDS:
            have |= {("函数注解", a) for a in marks_of(n, deco)}
        elif n.kind in VAR_KINDS:
            have |= {("字段注解", a) for a in marks_of(n, deco)}
    tables = {"类注解": cls, "函数注解": fn, "字段注解": field}
    where_on = {"类注解": "类上 ", "函数注解": "方法上 ", "字段注解": "字段上 "}
    missing = []
    for (label, a), (f, line) in sorted(where.items(), key=lambda kv: (-tables[kv[0][0]][kv[0][1]], kv[0])):
        if (label, a) not in have:
            missing.append("%s%s %d 处（%s:L%d）" % (where_on[label], a, tables[label][a], rel_path(f, module), line))
    # 前端（JS / TS / Vue）的共识事实：注解、注入、返回类型都没有，光靠登记的声明头等于没信息。
    # 三行都数「有几个文件」：同一个文件 import 十次、调用二百次不算十次、二百次。注释里的不算
    js_imports, js_exports, js_calls = Counter(), Counter(), Counter()
    for f in sorted(files):
        if not f.lower().endswith(JS_EXTS):
            continue
        code = _js_code(file_lines(root, f), lang_of(f))
        text = "\n".join(code)
        js_imports.update({"（相对路径）" if m.group(1).startswith(".") else m.group(1)
                           for m in re.finditer(r"""\bfrom\s+['"]([^'"]+)['"]""", text)})
        js_exports.update({"export default" if m.group(1) else "export " + m.group(2) for m in re.finditer(
            r"^\s*export\s+(default\s+)?(?:async\s+)?(function|const|class|interface|type)", text, re.M)})
        bare = "\n".join(_code_only(l) for l in code)      # 行注释、字符串抹掉之后再看用没用哪种封装
        js_calls.update([api for api in ("request", "emit", "dispatch") if re.search(r"\b%s\s*\(" % api, bare)]
                        + (["axios"] if re.search(r"\baxios\b", bare) else []))
    facts.append(("导入来源", _counts(js_imports, cap=4)))
    facts.append(("导出形式", _counts(js_exports, cap=4)))
    facts.append(("调用的封装", _counts(js_calls, cap=4)))
    facts.append(("代表里没有的写法", missing[:6] + (["等 %d 种" % (len(missing) - 6)] if len(missing) > 6 else [])))
    return facts
