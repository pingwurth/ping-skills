"""扫描功能入口：按登记表取数（先索引、后正则补），归成入口组，与上次做差。

页面路由另有一套（登记表带 handler_path）：处理函数按页面文件登记，索引漏的路由由 routes.py 读路由表补上。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .codegraph import N, annotated_nodes, decorates_of
from .roles import decl_supers
from .routes import page_file, pages_json, resolve_import, route_table
from .scan import annot_block, annot_text, body_start, lex, node_doc
from .stacks import open_context, pad
from .util import (ENTRIES_DIR, CLASS_KINDS, DEFAULT_IGNORE, ENTRIES_NAME, FUNC_KINDS, KW_VERSION,
    TEST_GLOBS, KwError, entry_groups, file_lines, glob_regex, lang_of, matches,
    module_of, read_text, safe_name, short_hash, stable_json, tier_of, write_if_changed,)

ANNOT_TRIGGER_CAP = 100     # 入口触发词里的注解原文最多这么长：启动类的包扫描参数有几百个字符，只留注解名


def _scan_extra(cfg, stack_id, key):
    """wiki.json 的 scan 里这个仓库给这个栈补的 glob 列表。
    弹窗、子组件不是页面——全局登记表不该为一家仓库改，仓库自己在 scan 里说哪些不算、哪些漏了。
    写成单个字符串也认（与登记表里的 glob 同一口径）；别的形状是写错了，给一句话——悄悄当作没补的话，改了一轮还以为生效了。"""
    scan = cfg.get("scan") or {}
    shown = lambda x: json.dumps(x, ensure_ascii=False)[:120]     # noqa: E731
    if not isinstance(scan, dict):
        raise KwError("wiki.json 的 scan 要是对象（栈 id → {page_file_glob / page_file_skip_glob: [glob…]}），现在是 %s" % shown(scan))
    node = scan.get(stack_id)
    if node is None:
        return []
    if not isinstance(node, dict):
        raise KwError("wiki.json 的 scan.%s 要是对象（{page_file_glob / page_file_skip_glob: [glob…]}），现在是 %s"
                      % (stack_id, shown(node)))
    extra = node.get(key)
    if extra is None:
        return []
    if isinstance(extra, str):
        extra = [extra]
    if not isinstance(extra, list):
        raise KwError("wiki.json 的 scan.%s.%s 要是列表（如 [\"**/Modal.tsx\"]），现在是 %s" % (stack_id, key, shown(extra)))
    off = [g for g in extra if not isinstance(g, str) or not g]
    if off:                                     # 悄悄滤掉的话，改了一轮还以为生效了
        raise KwError("wiki.json 的 scan.%s.%s 里每一项都要是非空的 glob 字符串（如 \"**/Modal.tsx\"），现在是 %s"
                      % (stack_id, key, shown(off[0])))
    return extra


# register 的第一个实参容一层括号：register(fp(routes), { prefix })、register(require("./x.js"), { prefix })。
# 两个实参都跨不过没配对的「)」——不会串到下一处 register
REGISTER_RX = re.compile(r"\bregister\s*\(\s*((?:[^()]|\([^()]*\))*?)\s*,(?:[^()]|\([^()]*\))*?\bprefix\s*:\s*['\"]([^'\"]+)['\"]", re.S)
# 具名、默认、命名空间三种导入都认：import { routes } / import routes / import * as routes from "./x.js"；
# 默认导入与具名（或命名空间）导入写在一起时（import routes, { helper } from …）两个名字都收。
# 默认导入单独出现时整名字落在第 4 组：带逗号的那组只在后面真跟着 { 或 * as 时才成立，不然 `betaRoutes` 会被切成两截
IMPORT_RX = re.compile(r"\bimport\s+(?:(?:([A-Za-z_$][\w$]*)\s*,\s*)?(?:\{([^}]*)\}|\*\s*as\s+([A-Za-z_$][\w$]*))"
                       r"|([A-Za-z_$][\w$]*))\s+from\s*['\"]([^'\"]+)['\"]")
# register(require("./x.js")…)、register(import("./x.js")…)、await import(…)：第一个实参是现取的模块
LOAD_RX = re.compile(r"""^\s*(?:await\s+)?(?:require|import)\s*\(\s*['"]([^'"]+)['"]""")
# 第一个实参里的插件只可能是这两个名字之一：实参是个调用时（adminRoutes(deps)、fp(routes, {…})、ns.wrap(routes)）取调用的名字，
# 再看第一个内层实参自己是不是一个标识符（可以带限定：ns.plugin）——adminRoutes 是从路由文件导入的工厂，routes 是导入的插件。
# 箭头函数、function 表达式不算：不对整个实参做单词扫描，动态 import 的路径串、内联函数里的名字撞上某个导入进来的名字时，
# 前缀会挂到无关的文件上
CALL_RX = re.compile(r"^\s*([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*\(")
ARG_RX = re.compile(r"^\s*([A-Za-z_$][\w$]*)(?:\.[A-Za-z_$][\w$]*)*\s*(?:[,)]|$)")
NOT_A_CALL = ("async", "function", "await")
COMMENT_RX = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)


def _plugin_names(arg):
    """register 的第一个实参 → 可能是插件的本地名字（至多两个），按可能性排。"""
    code = COMMENT_RX.sub(" ", re.sub(r"['\"][^'\"]*['\"]", " ", arg))   # 字符串字面量与注释里的内容不是名字
    call = CALL_RX.match(code)
    if call:
        callee = call.group(1)
        if callee.split(".")[0] in NOT_A_CALL:
            return []
        inner = ARG_RX.match(code[call.end():])
        if "." in callee:            # ns.wrap(routes)：带限定的调用头多半是包装工具，插件更可能是内层实参——它排前面
            return ([inner.group(1)] if inner else []) + [callee.split(".")[0]]
        return [callee] + ([inner.group(1)] if inner else [])
    one = ARG_RX.match(code)
    return [one.group(1)] if one else []


def _import_names(text):
    """文本里导入进来的本地名字 → 模块路径（IMPORT_RX 全文匹配：多行 import、命名空间 import 都认）。"""
    out = {}
    for m in IMPORT_RX.finditer(text):
        for n in [m.group(1) or ""] + (m.group(2) if m.group(2) is not None else m.group(3) or m.group(4)).split(","):
            nm = n.strip().split(" as ")[-1].strip()      # as 后面才是本地名字：register(…) 里写的是它
            if nm:
                out[nm] = m.group(5)
    return out


def register_prefixes(root, files):
    """在注册处挂前缀的栈（Fastify）：路由文件里写的路径不带前缀，前缀在装配处 app.register(routes, { prefix: "/v1" })。
    → {(注册的插件解析出来的路由文件): [前缀…]}：第一个实参是导入进来的插件（routes、ns.plugin、fp(routes)、adminRoutes(deps)、
    ns.wrap(routes)、require(…)、import(…)）时才算，见 _plugin_names；同一个文件挂了几处就有几个前缀（按文件顺序）。
    shortcut: 前缀按文件记，不分文件里的哪个插件——一个文件导出两个插件各挂各的前缀时，触发词只带第一处的（点名出来）；
    实参里括号嵌套超过一层、前缀不是字面量（prefix: 变量）的注册认不出，前缀不拼——同没标 prefix_at_register；
    两个候选名都解析到库内文件时只认第一个（工厂本身）——不然 adminRoutes(deps) 的前缀会挂到 deps 所在的文件上"""
    out = {}
    for f in files:
        if not f.endswith((".ts", ".js", ".mts", ".cts")):
            continue
        text = read_text(Path(root) / f)
        names = _import_names(text)

        def target_of(spec):
            t = resolve_import(spec, f, files, root)
            if t is None and re.search(r"\.(js|mjs|cjs)$", spec):    # TS 的 ESM 写法：from "./x.js" 指的是 x.ts
                t = (resolve_import(re.sub(r"\.(js|mjs|cjs)$", ".ts", spec), f, files, root)
                     or resolve_import(re.sub(r"\.(js|mjs|cjs)$", ".tsx", spec), f, files, root))
            return t

        for m in REGISTER_RX.finditer(text):
            arg = m.group(1)
            load = LOAD_RX.match(arg)                           # register(require("./x.js"), { prefix })、register(import("./x.js"), …)
            cands = [names[c] for c in dict.fromkeys(_plugin_names(arg)) if c in names]
            specs = [load.group(1)] if load else cands
            if not load and len(cands) > 1:
                hit = next((s for s in cands if target_of(s)), None)   # 几个候选里认第一个解析到库内文件的：fp(gammaRoutes) 的 fp 是外部包，
                specs = [hit] if hit else []                           # adminRoutes(deps) 两个都解析得到时认工厂、不认它的依赖文件
            for spec in dict.fromkeys(specs):
                t = target_of(spec)
                if t and m.group(2) not in out.setdefault(t, []):
                    out[t].append(m.group(2))
    return out


def apply_register_prefixes(root, files, registry, groups):
    """登记表标了 prefix_at_register 的栈：把注册处的前缀拼进触发词——索引页好读，resolve 按 HTTP 路由认功能也对得上。
    → (groups, {挂了不止一个前缀的路由文件: [前缀…]})：触发词只带第一处的前缀，其余几处拼不进一条触发词，点名出来。"""
    flagged = {st["id"] for st in registry if st.get("prefix_at_register")}
    if not flagged or not any(g["stack"] in flagged for g in groups):
        return groups, {}
    prefixes = register_prefixes(root, files)
    for g in groups:
        pre = (prefixes.get(g["file"]) or [""])[0] if g["stack"] in flagged else ""
        pre = pre.rstrip("/")        # Fastify 把「/v2/」+「/things」注册成 /v2/things：触发词照它实际服务的路径写
        if not pre:
            continue

        def has_pre(p):             # 已经带着这个前缀才算：/v2beta 不是 /v2 底下的
            return p == pre or p.startswith(pre + "/")

        for e in g["entries"]:
            t = e["trigger"]
            head, _, path = t.partition(" ")
            if path.startswith("/") and not has_pre(path):
                e["trigger"] = head + " " + pre + path
            elif t.startswith("/") and not has_pre(t):
                e["trigger"] = pre + t
            if e["trigger"] != t:      # id 是拿触发词拼的：改了触发词同步重拼（尾部 #N 的跨组编号保留），不然 id 永久对不上
                suf = re.search(r"#\d+$", e["id"])
                e["id"] = e["id"].rsplit("|", 1)[0] + "|" + e["trigger"] + (suf.group(0) if suf else "")
    return groups, {t: ps for t, ps in prefixes.items() if len(ps) > 1}


def _fmt_trigger(template, m, line, path):
    out = template
    for gi in range(1, 5):
        val = (m.group(gi) or "") if m and m.lastindex and gi <= m.lastindex else ""
        out = out.replace("{m%d}" % gi, val).replace("{u%d}" % gi, val.upper())
    out = out.replace("{line}", line.strip()[:120]).replace("{file}", path.rsplit("/", 1)[-1])
    return " ".join(out.split())


def _is_comment(line):
    """兜底正则用的注释行判断——文档散文里的示例调用不该当成入口。
    `#[` 不算（Rust 属性就是 # 开头）。"""
    s = line.lstrip()
    return s.startswith(("//", "*", "/*")) or (s.startswith("#") and not s.startswith("#["))




# ---------------------------------------------------------------- Feign 契约

FEIGN_RX = re.compile(r"@\s*(?:[\w.]+\.)?FeignClient\b")
CLASS_RX = re.compile(r"\b(?:class|interface|enum|record)\s+(\w+)")
CONST_RX = re.compile(r"\b(?:static\s+final\s+String|String)\s+(\w+)\s*=\s*([^;]+);")
MAPPING_RX = re.compile(r"@\s*(?:[\w.]+\.)?(Get|Post|Put|Delete|Patch)Mapping\s*\(([^)]*)\)")
SERVER_RX = re.compile(r"@\s*(?:[\w.]+\.)?(?:Rest)?Controller\b")
LITERAL_RX = re.compile(r'"([^"]*)"|([A-Za-z_$][\w$]*)(?:\.([A-Za-z_$][\w$]*))?')


JAVA_IMPORT_RX = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", re.M)
STATIC_IMPORT_RX = re.compile(r"^\s*import\s+static\s+([\w.]+)\.(\w+|\*)\s*;", re.M)
PACKAGE_RX = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)


def _constants(root, files):
    """全仓库的字符串常量 → {类名: {文件路径: {常量名: 表达式}}}。只在 *Constants.java 里找：契约的路径都是常量拼出来的。"""
    consts = {}
    for f in files:
        if not f.endswith("Constants.java"):
            continue
        text = "\n".join(file_lines(root, f))
        m = CLASS_RX.search(text)
        if m:
            consts.setdefault(m.group(1), {})[f] = {c.group(1): c.group(2).strip() for c in CONST_RX.finditer(text)}
    return consts


def _pick_class(consts, cls, path, imports):
    """`ApiConstants` 这类常量类每个模块都有同名的一份：按这个文件的 import 认是哪一份。只有一份时直接用它；
    多份且 import 对不上时返回 None——宁可不解（触发词退注解原文），也不解错一份。"""
    cands = consts.get(cls) or {}
    if len(cands) <= 1:
        return next(iter(cands.values()), None)
    for fqn in imports:
        tail = fqn.rsplit(".", 1)
        if len(tail) == 2 and tail[1] == cls:
            want = "/" + tail[0].replace(".", "/") + "/" + cls + ".java"
            for f in cands:                     # 源码根就是仓库根时路径不带前导斜杠：精确对上的优先（endswith 会撞上 vendor 下的同名文件）
                if f == want[1:]:
                    return cands[f]
            for f in cands:
                if f.endswith(want):
                    return cands[f]
    return None


def _resolve(expr, consts, local, path, imports, depth=0):
    """`PREFIX + "/get"` → /rpc-api/system/dept/get：同一文件里的常量、别的文件的 A.B 常量一层层解；
    解不出来（变量、方法调用）返回 None。"""
    if depth > 4:
        return None
    out = []
    for m in LITERAL_RX.finditer(expr):
        if m.group(1) is not None:
            out.append(m.group(1))
            continue
        if m.group(3):
            table = _pick_class(consts, m.group(2), path, imports)
            if not table or m.group(3) not in table:
                return None
            got = _resolve(table[m.group(3)], consts, table, None, imports, depth + 1)
        elif m.group(2) in local:
            got = _resolve(local[m.group(2)], consts, local, path, imports, depth + 1)
        else:
            return None
        if got is None:
            return None
        out.append(got)
    return "".join(out)


def _is_feign(root, path):
    """文件的主类型上是不是 @FeignClient（契约接口）：它不是服务端路由，入口记在实现类上。"""
    names = _feign_cache.get((str(root), path))       # 键带 root：自检/库模式下一个进程先后算多个仓库，不能串
    if names is None:
        try:
            text = "\n".join(file_lines(root, path)[:80])
            # 注释、字符串里提到的 @FeignClient 不算（普通 Controller 的类注释写「对应 @FeignClient 的 XxxApi」
            # 会让整个文件的服务端入口静默消失）；注解后面还得跟着 interface 声明才是契约
            masked = "".join(" " * len(t) if k in ("c", "s") else t for k, t in lex(text, lang_of(path) or "java"))
            m = FEIGN_RX.search(masked)
            names = bool(m and re.search(r"\binterface\s+\w+", masked[m.end():]))
        except KwError:
            names = False
        _feign_cache[(str(root), path)] = names
    return names


_feign_cache = {}


def _mapping_arg(args):
    """映射注解的实参串 → 路径表达式。value=/path= 的命名参数认（produces 这些命名参数不是路径，别被第一个实参抢了）；
    数组写法取第一个元素——Spring 把 {"/a", "/b"} 映射成两条路由，触发词记第一条，不裸拼成不存在的 /a/b。"""
    m = re.search(r"(?:^|,)\s*(?:value|path)\s*=\s*(\{[^}]*\}|\"[^\"]*\"|[^,)]+)", args)
    arg = (m.group(1) if m else args.split(",", 1)[0]).strip()
    if arg.startswith("{"):
        arg = arg[1:].split(",", 1)[0].strip()
    return arg


def feign_triggers(root, iface, graph, consts):
    """契约接口的成员 → 触发词（`GET /rpc-api/system/dept/get`）。路径解不出来时退回注解原文。
    按方法名记：重载的方法同名，后一个盖掉前一个——入口索引一直是这个口径（改它就是改入口索引的产物）；台账要分重载，用 member_triggers。"""
    by_id = member_triggers(root, iface, graph, consts)
    return {m.name: by_id[m.id] for m in graph.members(iface) if m.id in by_id}


def member_triggers(root, iface, graph, consts):
    """契约接口的成员 → 触发词，按成员节点认：{成员节点 id: 触发词}，重载的方法各记各的。路径解不出来时退回注解原文。"""
    text = "\n".join(file_lines(root, iface.path))
    local = {c.group(1): c.group(2).strip() for c in CONST_RX.finditer(text)}
    imports = JAVA_IMPORT_RX.findall(text)
    out = {}
    for m in graph.members(iface):
        block = " ".join(annot_block(file_lines(root, iface.path), m, lang_of(iface.path) or ""))
        hit = MAPPING_RX.search(block)
        if not hit:
            continue
        arg = _mapping_arg(hit.group(2))
        path = _resolve(arg, consts, local, iface.path, imports) if arg else None
        if path is not None and not path.startswith("/"):
            path = "/" + path             # `@GetMapping("select")`：Spring 里是相对根的 /select，触发词照路由的写法
        out[m.id] = "%s %s" % (hit.group(1).upper(), path) if path is not None else hit.group(0)
    return out


def constants(root, files):
    """全仓库的字符串常量表，给台账解常量表达式用（与契约路由同一张表）。→ {类名: {文件路径: {常量名: 表达式}}}"""
    return _constants(root, files)


def constant_value(expr, consts, root, path, files=()):
    """`ApiConstants.NAME`、`PREFIX + "/get"` 这类常量表达式 → 字符串；解不出来（变量、方法调用、不认识的类）返回 None。
    按文件 path 里自己的常量与 import 去解——`ApiConstants` 这类常量类每个模块都有同名的一份。
    给了 files（代码全集）就再认两种写法（缓存名、主题名常这么写）：`import static a.b.C.NAME;` 之后直接写 NAME，
    与 import 点到的、不在 *Constants.java 里的类 C 的常量 C.NAME——按 import 的包名在代码全集里找到那个类，读它自己的常量表。"""
    try:
        text = "\n".join(file_lines(root, path))
    except KwError:
        return None
    local = {c.group(1): c.group(2).strip() for c in CONST_RX.finditer(text)}
    imports = JAVA_IMPORT_RX.findall(text)
    if files:
        consts, local = _widen(expr, consts, local, root, files, text)
    return _resolve(expr.strip(), consts, local, path, imports)


def _widen(expr, consts, local, root, files, text):
    """把表达式里点到、现有两张表里却没有的常量补进来 → (常量类表, 本文件常量表)，不改传进来的那两份。
    static import 进来的成员名：写的是 NAME，声明在 a.b.C 里 → 本文件常量表里记一笔 NAME → C.NAME；
    import 点到的类 C（不在 *Constants.java 里）：按 import 的全限定名在代码全集里找到它，读它自己的常量表。
    `import static a.b.C.*;` 之后的裸名：被导入的类里恰好一个定义了它，才算它的（同样记 NAME → C.NAME）；几个类都定义了同名常量不猜。"""
    consts, local = dict(consts), dict(local)
    statics, fqns, stars, taken = {}, {}, [], set()
    for fqn, member in STATIC_IMPORT_RX.findall(text):
        taken.add(fqn + "." + member)
        fqns.setdefault(fqn.rsplit(".", 1)[-1], []).append(fqn)
        if member == "*":
            stars.append(fqn.rsplit(".", 1)[-1])
        else:
            statics.setdefault(member, fqn.rsplit(".", 1)[-1] + "." + member)
    for f in JAVA_IMPORT_RX.findall(text):
        if f not in taken:
            fqns.setdefault(f.rsplit(".", 1)[-1], []).append(f)
    package = PACKAGE_RX.search(text)
    stars, bare, need = sorted(set(stars)), [], set()
    for m in LITERAL_RX.finditer(expr):
        if m.group(1) is not None:
            continue
        if m.group(3):
            if m.group(2) not in consts:
                need.add(m.group(2))
        elif m.group(2) not in local:
            if m.group(2) in statics:
                local[m.group(2)] = statics[m.group(2)]
                need.add(statics[m.group(2)].split(".", 1)[0])
            else:
                need.update(stars)               # `import static a.b.C.*;`：名字可能来自其中任何一个类
                if stars:
                    bare.append(m.group(2))
    for cls in sorted(need):
        got = _class_table(root, files, cls, fqns.get(cls) or ([package.group(1) + "." + cls] if package else []))
        if got:
            consts[cls] = got
    for name in bare:
        owners = [cls for cls in stars if any(name in table for table in (consts.get(cls) or {}).values())]
        if len(owners) == 1:
            local[name] = owners[0] + "." + name
    return consts, local


def _class_table(root, files, cls, fqns):
    """类 cls（简单名）的字符串常量表 → {文件路径: {常量名: 表达式}}。按它的全限定名（import 里写的、static import 里带的；
    都没有就是同一个包里的类）在代码全集里找文件；找不到、同名的好几份（对不上是哪一份），都给 None——不猜。"""
    paths = set()
    for fqn in fqns:
        rel = fqn.replace(".", "/") + ".java"
        paths.update(f for f in files if f == rel or f.endswith("/" + rel))
    if len(paths) != 1:
        return None
    rel = next(iter(paths))
    try:
        text = "\n".join(file_lines(root, rel))
    except KwError:
        return None
    return {rel: {c.group(1): c.group(2).strip() for c in CONST_RX.finditer(text)}}


def usable(path, cfg, graph):
    """这条路径算不算代码全集：不在忽略项与测试里，也不是索引标成的生成物。"""
    return (not matches(path, list(cfg.get("ignore_globs", [])) + DEFAULT_IGNORE) and not matches(path, TEST_GLOBS)
            and not (graph is not None and graph.is_generated(path)))


def _globs(pat, f):
    return any(glob_regex(p).match(f) for p in (pat if isinstance(pat, list) else [pat]))


# wiki.json 里 extra_entries（用户点名的入口）合成的伪栈：不受模块栈归属限制
MANUAL_STACK = {"id": "manual"}

KIND_RE = re.compile(r"[a-z0-9_]{1,32}")


def _extras(cfg, files):
    """wiki.json 的 extra_entries → [(这条, 命中的代码文件…)]。用户点名要进入口索引的代码，
    一时补不了 stacks 登记表时的轻量通路；`file` 指的文件必须存在（明确的用户意图），
    `glob` 空命中不报（可能匹配将来的文件）。"""
    raw = cfg.get("extra_entries") or []
    if not isinstance(raw, list):
        raise KwError("wiki.json 的 extra_entries 要是列表：%s" % json.dumps(raw, ensure_ascii=False)[:120])
    fset = set(files)
    ig = list(cfg.get("ignore_globs", []))      # 被 ignore_globs 盖住的文件不进：用户明确忽略的代码不该靠点名绕回索引
    out = []
    for i, spec in enumerate(raw):
        def bad(why):
            shown = json.dumps(spec, ensure_ascii=False)[:120] if isinstance(spec, (dict, list)) else spec
            raise KwError("wiki.json 的 extra_entries 第 %d 条%s：%s" % (i + 1, why, shown))
        if not isinstance(spec, dict):
            bad("要是对象")
        has_glob, has_file = "glob" in spec, "file" in spec
        if has_glob == has_file:
            bad("要恰好写 glob 或 file 之一")
        kind = spec.get("kind")
        if not isinstance(kind, str) or not KIND_RE.fullmatch(kind):
            bad("的 kind 要是小写字母、数字、下划线（如 http_route）")
        for k in ("trigger", "symbol"):
            if k in spec and (not isinstance(spec[k], str) or not spec[k]):
                bad("的 %s 要是非空字符串" % k)
        if has_file:
            if not isinstance(spec["file"], str) or not spec["file"]:
                bad("的 file 要是非空字符串")
            if spec["file"] not in fset:
                bad("的 file 指的 %s 不在代码全集里（不存在，或被 ignore_globs 忽略）" % spec["file"])
            if matches(spec["file"], ig):
                bad("的 file 指的 %s 被 ignore_globs 忽略——先从忽略项里放行，或换个文件" % spec["file"])
            out.append((spec, [spec["file"]]))
        else:
            pats = spec["glob"] if isinstance(spec["glob"], list) else [spec["glob"]]
            if not pats or not all(isinstance(p, str) and p for p in pats):
                bad("的 glob 要是非空字符串或字符串列表")
            out.append((spec, sorted(f for f in files if _globs(pats, f) and not matches(f, ig))))
    return out


# 索引的语言名里，哪些是「界面文件」：里面的路由节点页面路由的栈可以直接认
UI_LANGS = frozenset(("vue", "tsx", "jsx"))


class Page(N):
    """页面路由的处理函数按页面文件路径登记：页面组件名常与文件名相同（index），拿名字用会在登记表里重名。"""
    __slots__ = ()
    display = property(lambda self: self.path)


def _as_page(n):
    if n is None:
        return None
    p = Page()
    for s in N.__slots__:
        setattr(p, s, getattr(n, s))
    p.sig = ""            # 页面路由的处理方法一栏给页面文件，不给签名（多半只是个 `()`）
    return p


LOCAL_IMPORT = re.compile(r"\bconst\s+([\w$]+)\s*=\s*(?:\(\)\s*=>\s*)?import\(\s*['\"]([^'\"]+)['\"]")


def _import_spec(lines, sym):
    """文件里标识符 sym 是从哪导入的：import 语句（多行、命名空间写法都认——IMPORT_RX 全文匹配），或 `const X = () => import('…')`。"""
    text = "\n".join(lines)
    names = _import_names(text)
    if sym in names:
        return names[sym]
    m = next((m for m in LOCAL_IMPORT.finditer(text) if m.group(1) == sym), None)
    return m.group(2) if m else None


def _page_node(graph, path, sym=None):
    """页面文件的根节点：.vue 取组件节点（它就是整个文件）；别的取顶层函数——有标识符时只认同名的，
    没有时认名字等于文件名或 default 的，再没有取最靠前的。"""
    ns = graph.by_file.get(path, ()) if graph is not None else ()
    comps = [n for n in ns if n.kind == "component"]
    if comps:
        return min(comps, key=lambda n: n.start)
    fns = [n for n in ns if n.kind in FUNC_KINDS
           and not any(o is not n and o.kind in FUNC_KINDS and o.start <= n.start and n.end <= o.end for o in ns)]
    if sym:
        return next((n for n in fns if n.name == sym), None)
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return min(fns, key=lambda n: (n.name.lower() not in (stem, "default"), n.start)) if fns else None


# 路由守卫里的跳转目标 next({ path: '/' })、router.push({ path: '/x' })：不是路由定义
NAV_CALL = re.compile(r"\b(?:next|push|replace|resolve)\s*\(\s*\{\s*$")

IMPORT_LINE = re.compile(r"""^\s*import\s+(?:[^;'"]*?\s+from\s+)?['"]([^'"]+)['"]""", re.M)


def _imports(root, files, path):
    """索引没解析这个文件时，按导入串找它直接依赖的代码文件（认别名与相对路径，外部包不算）。→ [仓库相对路径]"""
    out = []
    for m in IMPORT_LINE.finditer("\n".join(file_lines(root, path))):
        f = resolve_import(m.group(1), path, files, root)
        if f and f != path and f not in out and lang_of(f):
            out.append(f)
    return out


def _page_file(root, files, path, r, base=None):
    """路由对象里的组件（导入串，或导入进来的标识符）→ 页面文件的仓库相对路径；找不到返回 None。"""
    if not (r and (r["imp"] or r["sym"])):
        return None
    spec = r["imp"] or _import_spec(file_lines(root, path), r["sym"])
    return resolve_import(spec, path, files, root, base if r.get("from_base") else None) if spec else None


def _page_imports(root, graph, files, pf):
    """页面文件在索引里没有可用的根节点（索引没解析它，或默认导出是匿名箭头函数）：按导入串给出直接依赖，否则 None。"""
    return _imports(root, files, pf) if pf and _page_node(graph, pf) is None else None


def _page_handler(root, graph, files, path, r=None, route=None, here=False, base=None, pf=None):
    """页面路由 → 页面文件的根节点（按文件路径命名）。路由对象里的组件导入优先，其次索引给的边；
    here：路由节点就在页面文件里（Nuxt、Next 的文件路由）；base：路由表里相对组件路径的起点目录；
    pf：调用方已解出的页面文件，传进来不重复解。"""
    n = None
    if graph is not None:
        if pf is None:
            pf = _page_file(root, files, path, r, base)
        n = _page_node(graph, pf, r["sym"]) if pf else None
    if n is None and route is not None:
        calls = graph.calls.get(route.id, ())
        for tid in [graph.route_ref.get(route.id)] + sorted(calls):
            t = graph.nodes.get(tid)
            if t is not None and (t.kind in FUNC_KINDS or (tid in calls and t.kind == "component")):
                n = t
                break
    if n is None and here:
        n = _page_node(graph, path)
    if n is None and pf:
        # 没建索引、或页面文件没有根节点（匿名箭头函数默认导出）：页面文件自己登记为处理函数（display 就是路径）。
        # 不然 handler 为空，页面文件又被 page_files 压掉兜底条目，从入口索引里整个消失
        p = Page()
        p.id, p.kind, p.name, p.qn = pf, "component", pf.rsplit("/", 1)[-1], pf
        p.path, p.lang = pf, lang_of(pf)
        p.start, p.end = 1, max(1, len(file_lines(root, pf)))
        p.sig, p.doc, p.deco = "", "", []
        return p
    return _as_page(n) if n is not None else None


def resolve_route_handler(root, graph, route):
    """路由 → (处理函数, 是否注册在容器函数体内)。优先用索引的 route→方法边。

    容器函数：路由那一行在处理函数的函数体开始之后——Python 看形参表收尾的冒号（装饰器、装饰器参数里的花括号都不算），
    别的语言看函数体的 { 或 =>。路由没有列号，与函数体同一行的分不出先后，不算。
    """
    tid = graph.route_ref.get(route.id)
    if tid and tid in graph.nodes and graph.nodes[tid].kind in FUNC_KINDS:
        return graph.nodes[tid], False
    enc = graph.enclosing(route.path, route.start, FUNC_KINDS)
    if enc is None:
        return None, False
    lang = lang_of(enc.path)
    body = body_start(file_lines(root, enc.path), enc, lang)
    return enc, bool(body and route.start > body[1] + 1)


def _route_tables(root, files, cfg, graph, registry):
    """登记表里带 table 的栈 → {栈: ({文件: {路径所在行: 路由}}, {文件: 不是路由的 path 所在行})}。"""
    out = {}
    for st in registry:
        ed = next((x for x in st.get("entries", []) if x.get("table") and x.get("fallback")), None)
        if ed:
            rule = ed["fallback"]
            tabs, noise = {}, {}
            for f in files:      # table_glob 另指：兜底正则的范围可能很大（整个 src/），逐个文件读路由表太慢
                if _globs(ed.get("table_glob") or rule["file_glob"], f) and usable(f, cfg, graph) and lang_of(f) == "ts":
                    table, noise[f] = route_table(file_lines(root, f))
                    for r in table:                       # 同一行可以写好几条路由：按行存成列表
                        tabs.setdefault(f, {}).setdefault(r["line"], []).append(r)
            out[st["id"]] = (tabs, noise)
    return out


IMPORT_SPEC = re.compile(r"""\b(?:from|import|require)\s*\(?\s*["']([^"']+)["']""")


def _route_explains(root, graph, registry, tables):
    """索引的路由节点 → {能解释它的栈}。先看文件导入的是哪个框架（登记表的 imports：express、hono、fastify…），
    一个都对不上再看栈的路由表在那一行有没有路由、兜底正则对不对得上那一行。
    同一个包里混着两个同语言的栈（Fastify 的服务端渲染 + Vue Router，或 Express 与 Koa）时模块分不开，只能看内容。
    → {(文件, 行): {栈}}"""
    libs = {st["id"]: st["imports"] for st in registry if st.get("imports")}
    rxs = {st["id"]: re.compile(ed["fallback"]["pattern"]) for st in registry for ed in st.get("entries", [])
           if ed.get("source") == "route" and ed.get("fallback")}
    if len(set(rxs) | set(tables) | set(libs)) < 2 or graph is None:
        return {}
    out, imported = {}, {}
    for n in graph.nodes.values():
        if n.kind != "route":
            continue
        lines = file_lines(root, n.path)
        if not 0 < n.start <= len(lines) or _is_comment(lines[n.start - 1]):
            continue
        if n.path not in imported:
            imported[n.path] = set(IMPORT_SPEC.findall("\n".join(lines)))
        by_lib = {sid for sid, names in libs.items()
                  if any(spec == lib or spec.startswith(lib + "/") for lib in names for spec in imported[n.path])}
        who = by_lib or ({sid for sid, rx in rxs.items() if rx.search(lines[n.start - 1])}
                         | {sid for sid, (tabs, _) in tables.items() if n.start - 1 in tabs.get(n.path, {})})
        if who:
            out[(n.path, n.start)] = who
    return out


def _abstract_member(graph, root, cls, m):
    """祖先的成员是不是必须由子类实现的：抽象方法，或接口里没给实现（非 default / static / private）的方法。
    覆写只认这一种——覆写基类具体方法的多半是模板步骤，不是从外面进来的入口。
    索引的签名不带修饰词，看声明原文：从节点起点（第一个注解所在行）到方法体的 `{` 或收尾的 `;` 之间。
    原文读不了、或索引的行范围伸到文件外面：按「是」算，宁可多认。"""
    try:
        lines = file_lines(root, cls.path)
    except KwError:
        return True
    if not 0 < m.start <= len(lines):
        return True
    head, depth = [], 0
    # 字符串字面量里的括号不参与配平：注解串里一个落单的「(」会让深度回不到 0，头就吞进后面的成员
    for ch in re.sub(r'"(?:[^"\\]|\\.)*"', "", "\n".join(lines[m.start - 1:m.end])):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in "{;":
            break
        head.append(ch)
    head = "".join(head)
    if cls.kind == "interface":
        return not re.search(r"(?<![\w$])(?:default|static|private)(?![\w$])", head)
    return re.search(r"(?<![\w$])abstract(?![\w$])", head) is not None


def scan_entries(root, files, cfg, registry, graph):
    """扫出全部功能入口。返回 (groups, suspects, skipped)。

    - 先用 CodeGraph 索引；索引不可用时用登记表里的兜底正则。
    - 每条入口标注来源；同一路由在两边都出现时以索引为准。
    """
    modules = cfg.get("modules", [])
    groups = {}
    skipped = []
    # 同一种语言可以有多个栈（前端路由与 BFF 路由都是 TS）：靠模块分——模块认出了哪些栈，入口就只记到它们名下；
    # 带清单文件却一个栈都没认出的模块（没登记的框架）不归任何栈；没有清单的目录不限。
    # 被挡下的候选入口记在 rejected 里，最后没有被别的栈记下的，随「疑似漏识别」点名，不悄悄消失
    # 路径字符串的模块与 dict 空列表同款：模块在清单里、一个栈都没认——它的候选入口被挡下并点名，不是整批放行
    claimed = {m.get("path", ".") if isinstance(m, dict) else str(m): set(m.get("stacks") or ()) if isinstance(m, dict) else set()
               for m in modules}
    scopes = {}
    fset = set(files)
    tables = _route_tables(root, files, cfg, graph, registry)
    explains = _route_explains(root, graph, registry, tables)
    extras = _extras(cfg, files)
    consts = _constants(root, files) if any(e.get("source") == "feign" for st in registry for e in st.get("entries", [])) else {}
    manual_files = {f for _, hits in extras for f in hits}      # 点过名的文件：里面没被认领的候选不再当孤儿点名
    page_files = set()        # 路由指向的页面文件：没建索引、认不出处理函数时也算"已挂路由"，不再当成没被引用的页面组件
    rejected = []             # (栈, 入口种类, 文件, 行)
    specs = {}                # 文件 → 它导入的包：登记表带 require_import 的入口种类，兜底正则只扫导入了这个框架的文件

    def imports_lib(f, libs):
        if f not in specs:
            specs[f] = set(IMPORT_SPEC.findall("\n".join(file_lines(root, f))))
        return any(spec == lib or spec.startswith(lib + "/") for lib in libs for spec in specs[f])

    def need_import(ed, st, f):     # 兜底正则的框架归属：接收者不限的写法（.get("/x")）会撞上前端的接口封装（api.get("/users")），
        # 只认导入了框架的文件（require_import）；反过来，导入了**别的**框架的文件（迁移期混栈、没自己清单的目录）不碰
        # （imports_exclude）——不然 ts-fastify 的兜底正则把裸 Express 写法也各记一遍。fastify 插件文件不 import fastify
        # （app 是参数），所以不能用 require_import 正向卡，只能反向排除
        if ed.get("imports_exclude") and imports_lib(f, ed["imports_exclude"]):
            return False
        return not ed.get("require_import") or imports_lib(f, st.get("imports", []))

    def stacks_of(path):
        if path not in scopes:
            scopes[path] = claimed.get(module_of(path, modules))
        return scopes[path]

    def foreign(st, path):        # 带清单文件的模块只记它认出的栈
        return stacks_of(path) is not None and st["id"] not in stacks_of(path)

    def add(st, ed, kind, trigger, node, path, line, end_line, source, container=False, label="", imports=None,
            any_module=False):
        if not any_module and foreign(st, path):
            rejected.append((st["id"], kind, path, line))
            return
        gb = ed.get("group_by", "file")
        # 入口节点本身就是类（启动类这类注解挂在类上）：它自己就是那个类，不用再找外层
        cls = (node if (node is not None and node.kind in CLASS_KINDS) else
               (graph.enclosing_class(node) if (graph is not None and node is not None and gb == "class") else None))
        if cls is not None:
            gkey, gname, title = cls.qn, cls.name, cls.name
        elif gb == "dir":
            gname = path.rsplit("/", 1)[0] if "/" in path else "."
            gkey, title = gname, gname
        else:
            gkey, title = path, path
            gname = path.rsplit("/", 1)[-1]
        module = module_of(path, modules)
        gid = "%s|%s|%s" % (st["id"], module, gkey)
        g = groups.setdefault(gid, {
            "id": gid, "stack": st["id"], "module": module, "tier": tier_of(module, cfg.get("tiers", [])),
            "group": gkey, "group_name": gname, "title": title,
            "file": "" if gb == "dir" else path, "entries": [], "_base": cls.name if cls is not None else gkey,
        })
        h = node
        g["entries"].append({
            "id": "%s|%s|%s|%s" % (kind, path, h.name if h else "", trigger),
            "kind": kind, "trigger": trigger, "title": label, "file": path, "line": line, "end_line": end_line,
            "handler": h.display if h else "", "handler_id": h.id if h else "",
            "signature": " ".join((h.sig or "").split())[:240] if h else "",
            "has_doc": bool(h and node_doc(root, h)),
            "container": container, "source": source,
        })
        if imports:
            g["entries"][-1]["imports"] = imports     # 索引没解析这个文件：调用链没有，至少给出直接依赖

    for st in registry:
        langs = set(st.get("languages", []))
        for ed in st.get("entries", []):
            kind, src = ed.get("kind", "entry"), ed.get("source", "regex")
            rule = ed if src in ("regex",) else ed.get("fallback")
            if graph is None and src in ("route", "annot", "decorator", "extends", "feign", "override") and not rule:
                skipped.append("%s/%s" % (st["id"], kind))
                continue
            if src == "route" and (graph is not None or ed.get("table")):
                seen = {}
                tabs, noise = tables.get(st["id"], ({}, {}))     # 索引会整片漏（Vue 2 的 .js 路由表只认出零头）：自己也读一遍路由表
                if graph is not None:
                    for n in graph.nodes.values():
                        if n.kind != "route" or n.lang not in langs or not usable(n.path, cfg, graph):
                            continue
                        if _is_feign(root, n.path):      # 契约接口不是服务端路由：入口记在实现类上（source: feign）
                            continue
                        who = explains.get((n.path, n.start)) or set()
                        if st["id"] not in who and who & (stacks_of(n.path) or set()):
                            rejected.append((st["id"], kind, n.path, n.start))   # 同一个模块认出的别的栈能解释这一行：归它
                            continue
                        here = tabs.get(n.path, {}).get(n.start - 1) or []
                        # 一行写多条路由时两个节点 n.start 相同：按路径对号，对不上再退旧行为（第一个带 imp/sym 的）
                        r = next((x for x in here if x["full"] == n.name), None) or \
                            next((x for x in here if x["imp"] or x["sym"]), here[0] if here else None)
                        if (ed.get("handler_path") and n.lang not in UI_LANGS and not r and not (who and st["id"] in who)
                                and not matches(n.path, ed.get("route_file_glob", []))):
                            rejected.append((st["id"], kind, n.path, n.start))
                            continue      # 页面路由的栈不认领 .ts/.js 里的路由节点，除非路由表或兜底正则对得上那一行：
                                          # 那多半是没登记的后端框架（Hono、Express）的接口，不是页面
                        label = ""
                        if ed.get("handler_path"):
                            h, cont = _page_handler(root, graph, fset, n.path, r, n, ed.get("file_route", False),
                                                    base=ed.get("component_base")), False
                            label = (r["title"] or r["name"] or "") if r else ""       # 路由自带的标题（meta.title）或路由名
                        else:
                            h, cont = resolve_route_handler(root, graph, n)
                        add(st, ed, kind, n.name, h, n.path, n.start, n.end, "codegraph:route", cont, label,
                            _page_imports(root, graph, fset, n.path) if (not h and ed.get("file_route") and n.lang in UI_LANGS) else None)
                        seen.setdefault(n.path, []).append((n.start, n.name))
                        if h and (r or (ed.get("file_route") and n.lang in UI_LANGS)):
                            page_files.add(h.path)
                for f, tab in sorted(tabs.items()):     # 索引没有的（多半索引也没解析出组件）：路由表里读到的补上
                    for ln, lst in sorted(tab.items()):
                        near = [nm for a, nm in seen.get(f, []) if a == ln + 1]   # 索引的路由节点就落在 path 那一行
                        if near:
                            if len(lst) == 1:           # 一行一条：整行算索引已收
                                continue
                            lst = [x for x in lst if x["full"] not in near]   # 一行多条：按路径对号，索引收走的不重复，其余照补
                            if not lst:
                                continue
                        seen.setdefault(f, []).extend((ln + 1, x["full"]) for x in lst)
                        for r in lst:
                            if r["imp"] or r["sym"]:  # 只有 component 的才是入口：纯跳转的、只用来分组的（没有 component）不算
                                pf = _page_file(root, fset, f, r, ed.get("component_base"))
                                if pf:
                                    page_files.add(pf)
                                add(st, ed, kind, r["full"], _page_handler(root, graph, fset, f, r, base=ed.get("component_base"), pf=pf),
                                    f, ln + 1, ln + 1, "table", False, r["title"] or r["name"] or "",
                                    _page_imports(root, graph, fset, pf))
                if rule:                # 索引会漏个别路由（如某些装饰器写法）：用兜底正则补，同文件 ±3 行内已有的不重复
                    rx = re.compile(rule["pattern"])
                    for f in files:
                        if not _globs(rule["file_glob"], f) or not usable(f, cfg, graph) or not need_import(ed, st, f):
                            continue
                        if kind == "http_route" and _is_feign(root, f):
                            continue                     # 契约接口上的映射注解不是服务端路由
                        near, tol = seen.get(f, []), (0 if f in tabs else 3)   # 读过路由表的文件按行精确去重
                        for i, line in enumerate(file_lines(root, f)):
                            m = None if (_is_comment(line) or i in noise.get(f, ())) else rx.search(line)
                            if m and NAV_CALL.search(line[:m.start()]):
                                m = None
                            # 同一条路由的索引结果就在附近（行号可能差几行）才算重复：就在同一行的直接算（子路由的相对路径拼不出
                            # 索引给的完整路径）；差几行的要路径对得上，兜底正则不取路径的（Java 注解行）按位置算
                            trig = _fmt_trigger(rule.get("trigger", "{line}"), m, line, f)
                            by_path = "{m" in rule.get("trigger", "{line}") or "{u" in rule.get("trigger", "{line}")
                            if m and not any(abs(a - i - 1) <= tol and (a == i + 1 or not by_path or nm == trig) for a, nm in near):
                                # 与索引臂同一个口径找处理函数：索引没这个节点（它漏了），造一个最小的给它
                                if graph is not None:
                                    rt = N()
                                    rt.id, rt.path, rt.start = "%s:%d" % (f, i + 1), f, i + 1
                                    h, cont = resolve_route_handler(root, graph, rt)
                                else:
                                    h, cont = None, False
                                add(st, ed, kind, trig, h, f, i + 1, h.end if h else i + 1, "regex", cont)
            elif src == "decorator" and graph is not None:
                names = set(ed.get("decorators", []))
                for n in graph.nodes.values():
                    if n.kind not in FUNC_KINDS or n.lang not in langs or not usable(n.path, cfg, graph):
                        continue
                    if any(d in names or any(d.startswith(x + "(") for x in names) for d in n.deco):
                        # trigger 带函数名——入口清单要能区分同注解下的多个命令
                        add(st, ed, kind, "%s %s" % (",".join(n.deco), n.name), n, n.path, n.start, n.end,
                            "codegraph:decorator")
            elif src == "annot" and graph is not None:
                kinds = set(ed.get("node_kinds", list(FUNC_KINDS)))
                for ref, lst in sorted(annotated_nodes(graph, ed.get("annotations", [])).items()):
                    for n in lst:
                        if n.kind in kinds and n.lang in langs and usable(n.path, cfg, graph):
                            # 触发词带注解参数（@Scheduled 的时间表达式是定时入口最要紧的信息）；太长的只留名字
                            text = annot_text(root, n, ref)
                            add(st, ed, kind, "@" + (text if len(text) <= ANNOT_TRIGGER_CAP else ref), n, n.path,
                                n.start, n.end, "codegraph:annot")
            elif src == "feign" and graph is not None:
                ctx_consts = consts
                # 契约接口（@FeignClient）的实现类上的方法就是服务端入口，触发词用接口上注解里的路径（同一文件的常量解出来）。
                # 映射常写在契约的父接口上（芋道的 XxxApi extends XxxCommonApi，后者在公共包里）：祖先的成员一起认，近的声明优先。
                # 契约里带映射、实现类又没覆写的 default 方法由契约自己应答：入口挂在声明它的接口节点上，每个契约只记一次
                defaulted = set()
                for cid in sorted(graph.extends):
                    c = graph.nodes[cid]
                    if c.kind not in CLASS_KINDS or c.lang not in langs or not usable(c.path, cfg, graph):
                        continue
                    if not SERVER_RX.search("\n".join(file_lines(root, c.path)[:120])):
                        continue             # 实现类也得是服务端（@RestController）：FallbackFactory 这些也 implements 契约
                    own = {m.name for m in graph.members(c)}
                    for pid in graph.extends[cid]:
                        f = graph.nodes.get(pid)
                        if f is None or f.kind != "interface" or not _is_feign(root, f.path) or not usable(f.path, cfg, graph):
                            continue
                        trig, queue, seen_if = {}, [f.id], {f.id}
                        while queue:
                            a = graph.nodes.get(queue.pop(0))     # 广度：直接父级全认完才轮到祖父——setdefault 先写者胜，深度的会倒过来
                            if a is None or a.kind != "interface" or not usable(a.path, cfg, graph):
                                continue                          # 忽略目录/生成物里的祖先接口不该贡献触发器与 default 方法入口
                            ta = feign_triggers(root, a, graph, ctx_consts)
                            for name, t in ta.items():
                                trig.setdefault(name, t)
                            for m in graph.members(a):
                                if m.name in ta and m.name not in own and m.id not in defaulted \
                                        and not _abstract_member(graph, root, a, m):
                                    add(st, ed, kind, ta[m.name], m, m.path, m.start, m.end, "codegraph:feign")
                                    defaulted.add(m.id)
                            for qid in graph.extends.get(a.id, ()):
                                if qid not in seen_if:
                                    seen_if.add(qid)
                                    queue.append(qid)
                        for m in graph.members(c):
                            if m.name in trig:
                                add(st, ed, kind, trig[m.name], m, m.path, m.start, m.end, "codegraph:feign")
            elif src == "override" and graph is not None:
                # 实现某个接口 / 继承某个父类进来的回调（监听器、任务类、Coap 资源）：方法上没有注解、名字与父类相同，只能按覆写认。
                # 范围由 file_glob 限定（文件名已经说明它是哪一类）；extends_pattern 给了的话，还要求祖先里有名字对得上的。
                # 祖先常常隔着中间那个抽象基类（芋道的 BpmProcessInstanceStatusEventListener），所以一路往上找。
                # 只列覆写了祖先抽象成员的方法（_abstract_member）：覆写基类具体方法的模板步骤不算；祖先的抽象成员一个都没解析出来时
                # 一条都不出——宁可少，不把类里的辅助方法当入口
                rx = re.compile(ed.get("extends_pattern", ".*$"))
                globs = ed.get("file_glob", [])
                ext = ed.get("external_members") or {}    # 仓库外的祖先（框架的监听接口）→ 它的回调成员；形状在 load_registry 里核过
                # 祖先全在仓库外的类连 extends 边都没有（边的目标不在索引里就被丢了）：配了 external_members 时要把全部类过一遍
                cands = sorted(graph.extends) if not ext else sorted(nid for nid, n in graph.nodes.items() if n.kind in CLASS_KINDS)
                for cid in cands:
                    c = graph.nodes[cid]
                    if (c.kind not in CLASS_KINDS or c.lang not in langs or not usable(c.path, cfg, graph)
                            or (globs and not _globs(globs, c.path))):
                        continue
                    chain, stack, seen = [], list(graph.extends.get(cid, ())), {cid}
                    while stack:                        # 祖先链（含它们实现的接口）；深度封顶防脏数据成环
                        p = graph.nodes.get(stack.pop())
                        if p is None or p.id in seen or len(chain) > 30:
                            continue
                        seen.add(p.id)
                        if p.kind == "interface" and _is_feign(root, p.path):
                            continue          # 契约祖先归 feign 入口收（http_route 记在实现类上），不算监听器覆写
                        chain.append(p)
                        stack.extend(graph.extends.get(p.id, ()))
                    # 祖先在仓库外（框架的监听接口：Flowable 的 ExecutionListener 这些）索引里没有节点、成员也看不到：
                    # 看声明原文认，回调成员由登记表的 external_members 点名——不然这类文件只能靠 extra_entries 手工登记整文件
                    outer = _outer_listeners(root, c, ext, {p.name for p in chain}) if ext else []
                    hit = next((p for p in chain if rx.search(p.name)), None)
                    outer_hit = next((s for s, _ in outer if rx.search(s)), None)
                    if hit is None and outer_hit is None:
                        continue
                    names = {m.name for p in chain for m in graph.members(p) if _abstract_member(graph, root, p, m)}
                    names |= {n for s, ms in outer if rx.search(s) for n in ms}
                    deco_of = decorates_of(graph)   # Java 注解在 unresolved_refs(decorates) 里，节点的 deco 列表收不到
                    for m in graph.members(c):
                        # 挂着路由注解的方法是 HTTP 入口（http_route 那条已收），不再记成监听器
                        if m.name in names and not (any(d.endswith("Mapping") for d in m.deco)
                                                    or any(d.endswith("Mapping") for d in deco_of.get(m.id, ()))):
                            add(st, ed, kind, "%s %s" % (hit.name if hit is not None else outer_hit, m.name), m, m.path,
                                m.start, m.end, "codegraph:override")
            elif src == "extends" and graph is not None:
                rx = re.compile(ed.get("extends_pattern", ".*$"))
                suffix = ed.get("parent_suffix", "")
                for cid in sorted(graph.extends):
                    c = graph.nodes[cid]
                    if c.kind not in CLASS_KINDS or c.lang not in langs or not usable(c.path, cfg, graph):
                        continue
                    for pid in graph.extends[cid]:
                        p = graph.nodes.get(pid)
                        if not p or not rx.search(p.name):
                            continue
                        svc = p.name[:-len(suffix)] if suffix and p.name.endswith(suffix) else p.name
                        # RPC 桩在父类成员里，或（新版 grpc 生成物）在父类 implements 的接口（AsyncService）里
                        rpc_names = {m.name for m in graph.members(p)}
                        for iid in graph.extends.get(pid, ()):  # extends 字典同时收 implements 边
                            rpc_names |= {m.name for m in graph.members(graph.nodes[iid])}
                        rpc_names -= {"bindService"}
                        skip = {c.name, "bindService", "<init>", "init"}
                        for m in graph.members(c):
                            # 只列覆写父类（ImplBase）的 RPC——辅助方法不是入口；
                            # 父类成员没解析出来时退回全方法口径，避免整页悄悄消失
                            if m.name in rpc_names or (not rpc_names and m.name not in skip):
                                add(st, ed, kind, "grpc %s.%s" % (svc, m.name), m, m.path, m.start, m.end,
                                    "codegraph:extends")
                        break
            elif src == "pages_json":       # uni-app、小程序：页面清单里声明的页面
                for f in files:
                    if not _globs(ed["file_glob"], f) or not usable(f, cfg, graph):
                        continue
                    base = f.rsplit("/", 1)[0] if "/" in f else ""
                    for p in pages_json(read_text(Path(root) / f)):
                        pf = page_file(base, p, ed.get("ext", [".vue"]), fset)
                        if pf:
                            node = _page_node(graph, pf)
                            add(st, ed, kind, "/" + p.strip("/"), _as_page(node), pf, 1, max(1, len(file_lines(root, pf))), "file",
                                False, "", None if node else _imports(root, fset, pf))
                            page_files.add(pf)
            elif src == "file":
                for f in files:
                    if not matches(f, st.get("entry_file_glob", [])) or not usable(f, cfg, graph):
                        continue
                    add(st, ed, kind, f.rsplit("/", 1)[-1], None, f, 1, max(1, len(file_lines(root, f))), "file")
            elif rule:
                rx = re.compile(rule["pattern"])
                for f in files:
                    if not _globs(rule["file_glob"], f) or not usable(f, cfg, graph) or not need_import(ed, st, f):
                        continue
                    if kind == "http_route" and _is_feign(root, f):
                        continue              # 兜底模式同守卫：契约接口上的映射注解不是服务端路由
                    for i, line in enumerate(file_lines(root, f)):
                        m = None if _is_comment(line) else rx.search(line)
                        if not m:
                            continue
                        h = graph.enclosing(f, i + 1, FUNC_KINDS) if graph is not None else None
                        add(st, ed, kind, _fmt_trigger(rule.get("trigger", "{line}"), m, line, f), h, f,
                            i + 1, h.end if h else i + 1, "regex")

    # wiki.json 里用户点名的入口（extra_entries）：登记表的写法不认识、或用户直接指着的代码。
    # 写了 symbol 且索引里找得到 → 挂处理函数（有签名、说明与调用链）；否则按整文件登记，不丢
    for spec, hits in extras:
        for f in hits:
            sym = spec.get("symbol")          # file 与 glob 都能带：在命中的每个文件里按名字找这个方法
            ns = graph.by_file.get(f, ()) if graph is not None else ()
            node = next((n for n in ns if n.name == sym and n.kind in FUNC_KINDS),
                        next((n for n in ns if n.name == sym), None)) if sym else None
            if node is not None:
                add(MANUAL_STACK, {"group_by": "file"}, spec["kind"], spec.get("trigger") or sym,
                    node, f, node.start, node.end, "manual", any_module=True)
            else:
                add(MANUAL_STACK, {"group_by": "file"}, spec["kind"], spec.get("trigger") or f.rsplit("/", 1)[-1],
                    None, f, 1, max(1, len(file_lines(root, f))), "manual", any_module=True,
                    imports=_imports(root, fset, f) or None)

    # 没被任何路由引用的页面组件（后端菜单动态下发的路由、按目录约定的页面）：按文件登记。
    # 两个栈都认的（Vue 与 uni-app）归 page_file_glob 更少的那个——写得更具体的栈先认
    routed = {e["file"] for g in groups.values() for e in g["entries"]} | page_files
    routed |= {graph.nodes[e["handler_id"]].path for g in groups.values() for e in g["entries"]
               if e["handler_id"] and graph is not None and e["handler_id"] in graph.nodes}   # 无索引/合成页面节点不在索引里
    for st in sorted(registry, key=lambda s: len(s.get("page_file_glob", []))):
        for f in files:
            if (not matches(f, st.get("page_file_glob", []) + _scan_extra(cfg, st["id"], "page_file_glob")) or f in routed
                    or matches(f, st.get("page_file_skip_glob", []) + _scan_extra(cfg, st["id"], "page_file_skip_glob"))
                    or not usable(f, cfg, graph)):
                continue
            routed.add(f)
            node = _page_node(graph, f)
            add(st, {"group_by": "file"}, "page_file", f, _as_page(node), f, 1, max(1, len(file_lines(root, f))), "file",
                False, "", None if node else _imports(root, fset, f))

    seen = {}                       # 入口 id 里没有栈与组：两个栈认下同一条入口时 id 也会重，所以跨组统一编号
    for g in sorted(groups.values(), key=lambda g: g["id"]):
        g["entries"].sort(key=lambda e: (e["file"], e["line"], e["trigger"], e["id"]))
        for e in g["entries"]:       # 同一条触发在同一文件里出现不止一次（同路径的两条路由、重载的方法）：第几个就编号，
            seen[e["id"]] = seen.get(e["id"], 0) + 1      # 按排好的顺序编、行号小的在前：索引重建后节点顺序变了也不对调
            if seen[e["id"]] > 1:
                e["id"] = "%s#%d" % (e["id"], seen[e["id"]])
        files_sorted = sorted({e["file"] for e in g["entries"]})
        g["files"] = files_sorted
        if not g["file"]:
            g["file"] = files_sorted[0] if files_sorted else ""
    out = sorted(groups.values(), key=lambda g: (g["stack"], g["module"], g["group"], g["id"]))
    _assign_pages(out)
    kept = {(e["file"], e["line"]) for g in out for e in g["entries"]}
    lost = {}
    for sid, k, fpath, line in rejected:       # 被这个栈挡下、也没有被别的栈记下的候选入口
        if (fpath, line) not in kept and fpath not in manual_files:
            lost.setdefault((fpath, line), ([], set()))[0].append(sid)
            lost[(fpath, line)][1].add(k)
    orphan = [{"stack": "、".join(sorted(sids)), "file": fpath, "line": line, "kind": "+".join(sorted(kinds)), "why": "unowned"}
              for (fpath, line), (stacks_, kinds) in sorted(lost.items()) for sids in [stacks_]]
    return out, _suspects(root, files, registry, cfg, graph, out) + orphan, sorted(set(skipped))


# CodeGraph 默认不进叫这些名字的目录（vendor、out 任意层级都跳过；build 在 1.6.7 起 src/ 之下自动放行，其余位置仍跳过），
# 里面的源码它不解析，没有符号也没有调用边。只有在仓库根的 .gitignore 里写取反才能让它进去；
# 它其余的默认忽略名（dist、target、node_modules…）本来就不在代码全集里。
INDEXER_SKIP_DIRS = ("build", "vendor", "out")


def indexer_skipped(files, cfg, graph):
    """代码全集里、索引器却一个符号都没给的源文件，且路径里有它默认忽略的目录名 → ([文件], [该加进 .gitignore 的取反行])。"""
    if graph is None:
        return [], []

    hit, by_root = [], {}
    for f in files:
        if lang_of(f) is None or f in graph.files or not usable(f, cfg, graph):
            continue
        parts = f.split("/")[:-1]
        k = next((i for i, seg in enumerate(parts) if seg in INDEXER_SKIP_DIRS), None)
        if k is None:
            continue
        hit.append(f)
        root_segs = tuple(parts[:k + 1])
        tail = parts[k + 1:]
        s = tail.index("src") if "src" in tail else None
        # 跳过目录之后还有名为 src 的子目录：只记到该 src 段用于收窄；否则记空元组表示整个跳过目录都要放行
        by_root.setdefault(root_segs, set()).add(tuple(tail[:s + 1]) if s is not None else ())

    negations, seen_single = [], set()
    for root_segs in sorted(by_root):
        tails = by_root[root_segs]
        if () in tails:
            at = root_segs.index("src") if "src" in root_segs else 0
            line = ("!**/" if "src" in root_segs else "!") + "/".join(root_segs[at:]) + "/"
            if line not in seen_single:
                seen_single.add(line)
                negations.append(line)
            continue
        # 跳过目录被忽略时，单行 !a/build/src/ 在 gitignore/CodeGraph 中不会生效：必须逐层先放行父目录、再忽略父/*、再放行子目录
        children = {}
        for tail in tails:
            cur = root_segs
            for seg in tail:
                children.setdefault(cur, set()).add(seg)
                cur = cur + (seg,)
        negations.append("!" + "/".join(root_segs) + "/")
        for parent in sorted(children, key=lambda t: (len(t), t)):
            p = "/".join(parent)
            negations.append(p + "/*")
            for seg in sorted(children[parent]):
                negations.append("!" + p + "/" + seg + "/")
    return hit, negations


def module_slug(module):
    return safe_name(module.replace("/", "."), 80) if module not in ("", ".") else "root"


def _assign_pages(groups):
    """索引页路径：knowledge/entries/[tier/]<模块>/<组名>.md；同模块同名加短哈希。只留路径的相对部分。"""
    used = {}
    for g in groups:
        mod = g["module"].rstrip("/")
        base = g["_base"]
        if base == g["file"] and "." in base.rsplit("/", 1)[-1]:
            base = base.rsplit(".", 1)[0]     # 去扩展名要趁 base 还是仓库相对的全路径：切完模块前缀就再也对不上 g["file"] 了
        if mod and mod != "." and base.startswith(mod + "/"):
            base = base[len(mod) + 1:]
        g.pop("_base", None)
        used.setdefault((module_slug(g["module"]), safe_name(base.replace("/", "."), 90) or "unnamed"), []).append(g)
    for (mslug, name), lst in used.items():
        for g in lst:
            suffix = "" if len(lst) == 1 else "~" + short_hash(g["id"])
            pre = (g.get("tier") + "/") if g.get("tier") else ""
            g["page"] = "%s/%s%s/%s%s.md" % (ENTRIES_DIR, pre, mslug, name, suffix)


def _suspects(root, files, registry, cfg, graph, groups):
    """像入口文件却一条入口都没扫出来的文件（测试文件不算）。
    页面路由的栈还要求文件里出现路由的写法：`router/index.ts` 多半只是 createRouter，不算漏识别。"""
    have = {e["file"] for g in groups for e in g["entries"]}
    ignored = list(cfg.get("suspect_ignore", []))     # 核实过、认得就不该再报的文件：每次重跑都要人再判一遍
    out = []
    for st in registry:
        rxs = [re.compile(ed["fallback"]["pattern"]) for ed in st.get("entries", [])
               if ed.get("handler_path") and ed.get("fallback")]
        for pat in st.get("suspect_file_glob", []):
            for f in files:
                if not glob_regex(pat).match(f) or f in have or not usable(f, cfg, graph) or matches(f, TEST_GLOBS):
                    continue
                if ignored and matches(f, ignored):
                    continue
                if rxs and not any(rx.search(ln) for rx in rxs for ln in file_lines(root, f) if not _is_comment(ln)):
                    continue
                out.append({"stack": st["id"], "file": f})
    return sorted(out, key=lambda s: (s["stack"], s["file"]))


def diff_entries(old, new):
    """与上次比较。只动行号算 moved，其余算 changed——来源（codegraph 还是兜底正则）、容器、直接依赖变了也算：
    索引降级重扫时不报 0 变化，让人误以为降级没代价。handler_id 不算：它是含行号的内容哈希，
    代码挪一行它必跟着变，算进去的话 moved 信号就没了。"""
    def flat(doc):
        return {e["id"]: e for g in doc.get("groups", []) for e in g["entries"]}
    o, n = flat(old), flat(new)
    added = sorted(set(n) - set(o))
    removed = sorted(set(o) - set(n))
    changed, moved = [], []
    for k in sorted(set(o) & set(n)):
        a, b = o[k], n[k]
        if any(a.get(f) != b.get(f) for f in ("trigger", "title", "handler", "signature", "has_doc",
                                              "file", "source", "container", "imports")):
            changed.append(k)
        elif (a.get("line"), a.get("end_line")) != (b.get("line"), b.get("end_line")):
            moved.append(k)
    og = {g["id"] for g in old.get("groups", [])}
    ng = {g["id"] for g in new.get("groups", [])}
    return {"added": added, "removed": removed, "changed": changed, "moved": moved,
            "groups_new": sorted(ng - og), "groups_gone": sorted(og - ng)}


def read_index(root):
    """上一份入口索引（entries.json 的原文）。没有、读不了、不是对象、形状坏了（手改过）都当没有——重生成不能反过来被它拦住。
    page_moves 不是「页路径 → 页路径」的条目丢掉：手改坏的记录不能让后面的改指写到别处去。"""
    prev = Path(root) / ENTRIES_NAME
    if not prev.exists():
        return {}
    try:
        entry_groups(root)            # 形状的把关照旧在这里（与 util.entry_groups 同一口径）
        doc = json.loads(prev.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, KwError):
        return {}
    if not isinstance(doc, dict):
        return {}
    moves = doc.get("page_moves")
    doc["page_moves"] = {k: v for k, v in moves.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(moves, dict) else {}
    return doc


# 触发词全局唯一、光凭 (kind, trigger) 就对得上同一条入口的入口种类：路由与 RPC 方法。
# scheduled（cron 文本）、event_listener（祖先名+方法名）这类会撞车——两条不同的入口共用一个触发词，凭它认页/认「还在」会认错。
TRIGGER_UNIQUE = frozenset(("http_route", "grpc_method"))


def moved_pages(old, new):
    """消失的索引页 → 它的入口都挪到了哪一页。只认这几种：处理函数还在（同一文件同一函数，只是归到了别的页），
    触发词一点没变（同一条路由换了个类来应答——只对路由类的入口种类：cron 文本、祖先名+方法名这类触发词会撞车，
    凭它认页会把删掉的页错指到不相干的页上），没有处理函数的入口按文件本身对（文件型入口一条就是一个文件），
    或契约接口的页挪到了实现类的页（XxxApi → XxxApiImpl，方法名都对得上——端点从契约接口改记到实现类的那一轮，
    路由的写法也跟着变，前面的都对不上）；对不上的、散到了几页的都不猜。"""
    live = {g["page"] for g in new}
    where, wtrig, wfile, impl = {}, {}, {}, {}
    for g in new:
        on = g["page"].rsplit("/", 1)[-1][:-3]
        for e in g["entries"]:
            if e["handler"]:
                where.setdefault((e["kind"], e["file"], e["handler"]), set()).add(g["page"])
                if on.endswith("Impl"):
                    impl.setdefault((e["kind"], e["handler"].rsplit("::", 1)[-1]), set()).add(on)   # 实现类的页，按页名存
            if e["kind"] in TRIGGER_UNIQUE:
                wtrig.setdefault((e["kind"], e["trigger"]), set()).add(g["page"])
            elif not e["handler"]:
                wfile.setdefault((e["kind"], e["file"]), set()).add(g["page"])
    out = {}
    for g in old:
        homes = set()
        if g["page"] in live:
            continue
        stem = g["page"].rsplit("/", 1)[-1][:-3]
        for e in g["entries"]:
            name = e["handler"].rsplit("::", 1)[-1]
            if name:
                hit = where.get((e["kind"], e["file"], e["handler"]))
                if not hit and e["kind"] in TRIGGER_UNIQUE:
                    hit = wtrig.get((e["kind"], e["trigger"]))
            else:
                hit = wtrig.get((e["kind"], e["trigger"])) if e["kind"] in TRIGGER_UNIQUE else wfile.get((e["kind"], e["file"]))
            if not hit and name and stem + "Impl" in impl.get((e["kind"], name), ()):
                hit = {g2["page"] for g2 in new if g2["page"].rsplit("/", 1)[-1][:-3] == stem + "Impl"}    # 同名的实现在几页里就不猜
            if not hit or len(homes | hit) != 1:
                break
            homes |= hit
        else:
            if homes:
                out[g["page"]] = next(iter(homes))
    return out


def chain_moves(prev, fresh, live):
    """这一轮的页迁移接上以前记下的：A→B 之后 B 又挪到 C，A 直接指到 C。只留目标页还在的——目标页没了的记录再也用不上，
    条数不会越积越多（每一轮 entries --write 都过一遍）。"""
    out = {}
    for old, new in list(fresh.items()) + [kv for kv in prev.items() if kv[0] not in fresh]:
        if old in live:
            continue                     # 这一页又回来了，用不着再指
        seen, target = {old}, new
        while target in fresh and target not in seen:
            seen.add(target)
            target = fresh[target]
        if target in live:
            out[old] = target
    return out


def _still_declared(root, e):
    """老位置附近还有没有入口的写法：路由类入口上下三行里的映射注解，文件型入口的文件本身 → None 表示文件型入口、文件还在。"""
    if not e["handler"]:
        return True if (Path(root) / e["file"]).is_file() else None
    try:
        lines = file_lines(root, e["file"])
    except KwError:
        return False
    return any(MAPPING_RX.search(ln) for ln in lines[max(0, e["line"] - 4):e["line"] + 2])


def explain_gone(root, graph, old, new):
    """上次有、这一轮没有的入口 → [(入口, 去哪了)]，每条给一个解释——改入口规则的人要能说清每一条为什么没了：
    还在（处理函数或路由没变，换了文件、类或页）／源码里还在，只是入口规则不再认它（规则变了）／源码里没了（代码删了）。"""
    ids, now, handlers = set(), {}, {}
    for g in new:
        for e in g["entries"]:
            ids.add(e["id"])
            name = e["handler"] or e["trigger"]
            shown = "%s（%s）" % (name, e["file"].rsplit("/", 1)[-1])
            if e["handler"]:
                now.setdefault((e["kind"], e["file"], e["handler"]), shown)
            if e["kind"] in TRIGGER_UNIQUE:
                now.setdefault((e["kind"], e["trigger"]), shown)
            if not e["handler"]:
                now.setdefault((e["kind"], e["file"]), shown)     # 文件型入口：文件本身就是身份，触发词只是文件名、会撞车
    if graph is not None:
        for path, ns in graph.by_file.items():
            handlers[path] = {n.name for n in ns if n.kind in FUNC_KINDS}
    out = []
    for g in old:
        for e in g["entries"]:
            if e["id"] in ids:
                continue
            name = e["handler"].rsplit("::", 1)[-1]
            hit = now.get((e["kind"], e["file"], e["handler"])) if name else None
            if not hit:
                hit = (now.get((e["kind"], e["trigger"])) if e["kind"] in TRIGGER_UNIQUE
                       else (None if name else now.get((e["kind"], e["file"]))))
            if hit:
                why = "还在，换了文件、类或页：" + hit
            elif name and name in handlers.get(e["file"], ()):
                why = "源码里这个处理函数还在，只是入口规则不再认它"
            else:
                declared = _still_declared(root, e)
                why = ("源码里没了（文件删掉了）" if not (Path(root) / e["file"]).is_file() else
                       "文件还在，但源码里这个入口的写法没找到——入口删掉了，或文件被 wiki.json 的 ignore_globs 忽略、不再索引"
                       if not declared else
                       "文件还在，只是不再当入口登记（多半是 wiki.json 的 extra_entries 去掉了，或登记规则变了）" if not name else
                       "源码里这个位置还有入口的写法，只是入口规则不再认它")
            out.append((e, why))
    return out


def _gone_rows(gone):
    """移除的入口去哪了 → JSON 里的形状（入口的定位字段加 why）。"""
    return [dict({"why": why}, **{k: e.get(k) for k in ("kind", "file", "line", "handler", "trigger")}) for e, why in gone]


def index_entries(root, files, cfg, registry, graph):
    """扫一遍入口、与上次比 → dict（doc 这一轮的索引、old 上一份、diff、moved 这一轮挪了家的页、gone 移除的入口去哪了、
    suspects、skipped、multi）。`cmd_entries` 与 `refresh` 共用：refresh 拿它算这一轮入口对登记表与卡片的影响，不写盘。"""
    groups, suspects, skipped = scan_entries(root, files, cfg, registry, graph)
    groups, multi = apply_register_prefixes(root, files, registry, groups)
    doc = {"kw_version": KW_VERSION, "index": "codegraph" if graph is not None else "regex-fallback", "groups": groups}
    old = read_index(root)
    moved = moved_pages(old.get("groups", []), groups) if old else {}
    doc["page_moves"] = chain_moves(old.get("page_moves", {}), moved, {g["page"] for g in groups})
    return {"doc": doc, "old": old, "diff": diff_entries(old, doc), "moved": moved,
            "gone": explain_gone(root, graph, old["groups"], groups) if old.get("groups") else [],
            "suspects": suspects, "skipped": skipped, "multi": multi}


def _outer_listeners(root, cls, table, indexed):
    """类声明里 extends / implements、却不在仓库索引里的祖先（框架的监听接口，索引里没有它的节点）：看声明原文认，
    回调成员由登记表的 external_members 点名 → [(祖先名, [成员名…])]，按声明顺序。
    嵌在别的类里的监听器类也认（decl_supers 允许缩进的声明——type_decls 只认顶格的）。"""
    try:
        supers = decl_supers(file_lines(root, cls.path), cls.name)
    except KwError:
        return []
    return [(s, list(table[s])) for s in supers if s in table and s not in indexed and table[s]]


def cmd_entries(args):
    if args.json and args.write:             # --json 先于一切落盘返回：不拦的话打出 JSON、退出码 0，却一个字不写
        raise KwError("--json 只输出结果、不落盘：要写就去掉 --json")
    root, files, cfg, registry, graph = open_context(args)
    scan = index_entries(root, files, cfg, registry, graph)      # 与上次比、页迁移、移除的入口去哪了：refresh 也拿它算影响
    doc, old, d = scan["doc"], scan["old"], scan["diff"]
    groups, suspects, skipped, multi = doc["groups"], scan["suspects"], scan["skipped"], scan["multi"]
    unparsed, negations = indexer_skipped(files, cfg, graph)
    if args.json:
        sys.stdout.write(stable_json({"groups": groups, "suspects": suspects, "skipped": skipped, "diff": d,
                                      "multi_prefix": multi, "indexer_skipped": {"files": unparsed, "gitignore": negations},
                                      "page_moves": scan["moved"], "gone": _gone_rows(scan["gone"])}))
        return 0
    total = sum(len(g["entries"]) for g in groups)
    by = {}                     # 按入口种类合并各栈：手工登记的与登记表扫出来的是同一种入口，不拆成两行
    for g in groups:
        for e in g["entries"]:
            row = by.setdefault(e["kind"], {"stacks": set(), "n": 0, "pages": set()})
            row["stacks"].add(g["stack"])
            row["n"] += 1
            row["pages"].add(g["id"])
    out = ["功能入口：%d 条，%d 张索引页；索引来源：%s" % (total, len(groups), doc["index"]), ""]
    out.append("  %s %s %6s %6s" % (pad("入口种类", 22), pad("栈", 20), "入口数", "页数"))
    if not total:
        out.append("  没扫到任何入口：先看 `kw.py stack` 的模块表——栈没认出来，或路由的写法登记表不支持"
                   "（小程序的页面清单、后端菜单动态下发的路由），要补 stacks/*.json。")
    for kind, row in sorted(by.items()):
        out.append("  %s %s %6d %6d" % (pad(kind, 22), pad("、".join(sorted(row["stacks"])), 20),
                                        row["n"], len(row["pages"])))
    tiers = cfg.get("tiers", [])
    if tiers:
        tt, disp = {}, {t_.get("id"): t_.get("display", t_.get("id")) for t_ in tiers}
        for g in groups:
            pg, en = tt.get(g.get("tier"), (0, 0))
            tt[g.get("tier")] = (pg + 1, en + len(g["entries"]))
        out.append("  分层：" + "；".join("%s %s：%d 页 / %d 条入口" % (disp.get(k, k), k, v[0], v[1])
                                           for k, v in sorted(tt.items(), key=lambda x: x[0] or "")))
        out.append("")
    cont = sum(1 for g in groups for e in g["entries"] if e["container"])
    noh = sum(1 for g in groups for e in g["entries"] if not e["handler_id"])
    out.append("")
    out.append("  其中：入口落在容器函数体内 %d 条（调用链按文件级算）；没有处理函数 %d 条（迁移、proto 这类文件型入口，"
               "或索引没解析出来）" % (cont, noh))
    if multi:
        out.append("")
        out.append("  同一个路由文件挂了不止一个前缀——触发词只带第一处的前缀（按文件顺序），其余几处的路径自己拼：")
        out += ["    %s：%s" % (t, "、".join(ps)) for t, ps in sorted(multi.items())[:10]]
    if unparsed:
        out.append("  索引器没解析 %d 个源文件：目录名正好是它默认忽略的（%s），这些文件没有调用链。"
                   "要调用链，在仓库根的 .gitignore 末尾加取反，再跑 codegraph sync："
                   % (len(unparsed), "、".join(sorted({seg for f in unparsed for seg in f.split("/")[:-1]
                                                        if seg in INDEXER_SKIP_DIRS}))))
        for ln in negations[:8]:
            out.append("    " + ln)
        if len(negations) > 8:
            out.append("    … 另 %d 行，--json 查看" % (len(negations) - 8))
        out.append("    （取反只放行这些源码目录；它们底下若有被别的规则忽略的产物，会变成未跟踪文件）")
    if skipped:
        out.append("  索引不可用，以下入口定义没有兜底正则、被跳过：%s" % "、".join(skipped))
    files_only = [s for s in suspects if not s.get("line")]
    orphans = [s for s in suspects if s.get("line")]
    if files_only:
        out.append("")
        out.append("疑似漏识别（像入口文件却没扫出入口，确认点 ②）：")
        for s in files_only[:25]:
            out.append("  - [%s] %s" % (s["stack"], s["file"]))
        if len(files_only) > 25:
            out.append("  … 另 %d 个，--json 查看" % (len(files_only) - 25))
    if orphans:
        out.append("")
        out.append("有 %d 条候选入口没有被任何栈记下（所在的模块没认出栈，或页面路由的栈不认这种写法）——"
                   "多半是没登记的后端框架（NestJS 这类），读两三个文件确认后补 stacks/*.json，重跑：" % len(orphans))
        for s in orphans[:15]:
            out.append("  - [%s] %s:L%d %s" % (s["stack"], s["file"], s["line"], s["kind"]))
        if len(orphans) > 15:
            out.append("  … 另 %d 条，--json 查看" % (len(orphans) - 15))
    if old:
        out.append("")
        out.append("与上次比较：新增 %d，移除 %d，内容变化 %d，仅行号变化 %d；新页 %d，消失的页 %d"
                   % (len(d["added"]), len(d["removed"]), len(d["changed"]), len(d["moved"]),
                      len(d["groups_new"]), len(d["groups_gone"])))
        if scan["gone"]:
            out.append("  移除的 %d 条去哪了（改入口规则时每一条都要说得清）：" % len(scan["gone"]))
            for e, why in scan["gone"][:25]:
                out.append("    - %s %s（%s:L%s）：%s" % (
                    e["kind"], e["handler"] or e["trigger"][:60], e["file"].rsplit("/", 1)[-1], e["line"], why))
            if len(scan["gone"]) > 25:
                out.append("    … 另 %d 条，--json 查看" % (len(scan["gone"]) - 25))
        if scan["moved"]:
            out.append("  消失的页里 %d 页的入口挪到了别的页：记进 entries.json 的 page_moves，"
                       "cards --write 据此把卡片的入口索引页链接改指过去" % len(scan["moved"]))
    if args.write:
        res = write_if_changed(root / ENTRIES_NAME, stable_json(doc))
        out.append("")
        out.append("entries.json：%s" % ("已写入" if res == "written" else "无变化"))
    else:
        out.append("")
        out.append("（未写文件；确认后加 --write 落盘 entries.json）")
    sys.stdout.write("\n".join(out) + "\n")
    return 0
