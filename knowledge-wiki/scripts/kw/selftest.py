"""自检：去函数体用例不依赖索引；夹具仓在临时目录里走一遍全流程。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from .pages import boundary_tags, build_page, first_para, openapi_index, proto_rpc_index
from .cards import ID_RE, check_registry, entry_index, propose_registry, ref_of
from .cli import main
from .brief import upstream
from .codegraph import Graph, N, open_graph
from .doctor import check_links, doctor, has_tool
from .entries import _assign_pages, _extras, diff_entries, indexer_skipped, scan_entries
from .evidence import SECTIONS, apply_drift, find_window, front_id, load_evidence, lost_sections, parse_refs, inspect, range_hash, text_hash
from .findings import PENDING, open_section, pending_findings
from .fixtures import FIXTURE, GO_SAMPLE, JAVA_SAMPLE, PY_SAMPLE, ROUTE_SAMPLE, RUST_SAMPLE, TS_SAMPLE, VUE_OPTIONS_SAMPLE, VUE_SAMPLE
from .routes import _strip_json, pages_json, resolve_import, route_table, tokens
from .resolve import id_hint, report, resolve, shown
from .roles import (_sig_parts, _split_params, assign_roles, load_roles, pick_representative, rel_dir, rel_path, role_facts,
    stack_exts, type_decls)
from .scan import code_chars
from .skeleton import skeletonize
from .stacks import detect_modules, detect_stacks, load_registry
from .stale import openwiki_stale
from .template import SKEL_SUFFIX, build_template, template_readme, unroled_rows
from .util import (AGENTS_END, AGENTS_START, CARDS_NAME, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, EVIDENCE_NAME,
    FINDINGS_NAME, GROUP_SHAPE, IndexUnavailable, KW_VERSION, LINE_CACHE, MISSING_NAME, NOTES_NAME, TEMPLATE_DIR, agents_pointer,
    call_depth, detect_host, eol_of, entry_groups, gitignored, matches, module_of, repo_files, run, stable_json, write_if_changed,
    KwError,)


class _FakeGraph(Graph):
    """不连索引：拿手写的节点范围驱动 skeletonize，测去函数体本身。"""

    def __init__(self, nodes):
        self.conn = None
        self.nodes = {n.id: n for n in nodes}
        self.by_file = {}
        self.callers = {}
        for n in nodes:
            self.by_file.setdefault(n.path, []).append(n)
        for lst in self.by_file.values():
            lst.sort(key=lambda n: (n.start, n.end, n.id))


def _rng(lines, start_re, end_re):
    s = next(i for i, l in enumerate(lines) if re.search(start_re, l))
    e = next(i for i in range(s, len(lines)) if re.search(end_re, lines[i]))
    return s + 1, e + 1


def _fn(path, kind, name, lines, start_re, end_re, qn=None, doc=""):
    n = N()
    n.id, n.kind, n.name, n.path = "id:%s:%s:%s" % (path, name, start_re), kind, name, path
    n.qn, n.lang, n.sig, n.doc, n.deco = qn or name, "", "", doc, []
    n.start, n.end = _rng(lines, start_re, end_re)
    return n


def _skel(text, path, lang, nodes, containers=frozenset(), notes=None):
    """把样例文本塞进行缓存，跑 skeletonize，再清掉。不碰磁盘上的索引。"""
    LINE_CACHE[(".", path)] = text.split("\n")     # 键带仓库根（file_lines 的规矩）
    try:
        ctx = {"notes": notes or {}, "reach": {}, "usable": {path}}
        return skeletonize(".", path, _FakeGraph(nodes), lang, ctx, containers)
    finally:
        LINE_CACHE.pop((".", path), None)


def _t_skeleton(ok):
    # ---- Java
    p, lines = "d/WebConfig.java", JAVA_SAMPLE.split("\n")
    cls = _fn(p, "class", "WebConfig", lines, r"public class WebConfig", r"^\}$", qn="demo::WebConfig", doc="Web 配置。")
    ping = _fn(p, "method", "ping", lines, r"@GetMapping", r"^    \}$", qn="demo::WebConfig::ping", doc="业务入口")
    plain = _fn(p, "method", "plain", lines, r"void plain", r"void plain", qn="demo::WebConfig::plain")
    base = _fn(p, "class", "Base", lines, r"abstract static class Base", r"^    \}$", qn="demo::WebConfig::Base")
    text, st = _skel(JAVA_SAMPLE, p, "java", [cls, ping, plain, base])
    ok(not re.search(r"BIZ_", text), "java: 函数体与 lambda、静态块里的业务都没了")
    ok("@GetMapping(value" in text and "public String ping(" in text and "abstract void noop();" in text, "java: 注解、签名、无体声明保留")
    ok("KEEP_CONST" in text and "// 业务入口" in text, "java: 常量与现有注释保留")
    ok("TODO(文档)" in text, "java: 没注释的函数留 TODO(文档)")
    ok(st["unresolved"] == [] and st["replaced"] == 2, "java: 去掉 2 个函数体，无遗漏")

    # ---- TypeScript：容器保留装配，回调体去掉
    p, lines = "d/routes.ts", TS_SAMPLE.split("\n")
    routes = _fn(p, "function", "pingRoutes", lines, r"export const pingRoutes", r"^\};$", doc="路由装配。")
    helper = _fn(p, "function", "helper", lines, r"export function helper", r"^\}$", doc="帮助函数。")
    arrow = _fn(p, "function", "arrow", lines, r"export const arrow", r"export const arrow")
    text, st = _skel(TS_SAMPLE, p, "ts", [routes, helper, arrow], {routes.id})
    ok('app.get("/ping"' in text and "BIZ_HANDLER" not in text, "ts: 容器里的路由注册保留，块体回调去掉")
    ok("WIRING_EXPR" not in text and "async (req, reply) => TODO_实现" in text,
       "ts: 当实参传入的表达式体回调也是处理函数，同样去体")
    ok("BIZ_HELPER" not in text and "BIZ_ARROW" not in text and "interface Shape" in text, "ts: 具名函数与表达式箭头去掉")
    ok(st["replaced"] == 2, "ts: 去掉 2 个函数体")
    text2, _ = _skel(TS_SAMPLE, p, "ts", [routes, helper, arrow])
    ok('app.get("/ping"' not in text2 and "WIRING_EXPR" not in text2, "ts: 不当容器时整个函数体去掉")

    # ---- Rust：doc 注释在属性上面
    p, lines = "d/commands.rs", RUST_SAMPLE.split("\n")
    getn = _fn(p, "function", "get_items", lines, r"pub fn get_items", r"^\}$")
    items = _fn(p, "function", "items", lines, r"^fn items", r"^fn items")
    text, st = _skel(RUST_SAMPLE, p, "rust", [getn, items])
    ok(not re.search(r"BIZ_", text) and "struct Config" in text, "rust: 函数体去掉，结构体保留")
    ok("/// 取数。\n#[tauri::command]\npub fn get_items" in text, "rust: doc 注释与属性留在原位")
    ok(text.count("TODO(文档)") == 1, "rust: 有 doc 注释的不记缺注释")
    text3, _ = _skel(RUST_SAMPLE, p, "rust", [getn, items], notes={getn.key: ["- 什么时候用：取全部条目"]})
    ok("[补注] - 什么时候用：取全部条目" in text3, "rust: 补注并入（已有注释时用行注释追加）")
    text4, _ = _skel(RUST_SAMPLE, p, "rust", [getn, items], notes={items.key: ["- 如何用：内部取数"]})
    ok("/// - 如何用：内部取数\nfn items" in text4, "rust: 没有注释时补注写成文档注释")


    # ---- Go：匿名函数体去掉
    p, lines = "d/transport.go", GO_SAMPLE.split("\n")
    new = _fn(p, "function", "New", lines, r"^func New", r"^\}$", doc="New 装配路由。")
    tok = _fn(p, "function", "withToken", lines, r"^func withToken", r"^\}$", doc="withToken 加令牌闸。")
    text, st = _skel(GO_SAMPLE, p, "go", [new, tok], {new.id})
    ok('mux.HandleFunc("GET /items"' in text and "BIZ_ANON" not in text and "BIZ_TOKEN" not in text, "go: 路由表保留，匿名函数体去掉")
    ok("type Server struct" in text, "go: 结构体保留")

    # ---- Python：docstring 保留
    p, lines = "d/tasks.py", PY_SAMPLE.split("\n")
    pfn = _fn(p, "function", "ping", lines, r"@router\.get", r'return \{"ok": True\}')
    hfn = _fn(p, "function", "helper", lines, r"^def helper", r"return BIZ_HELPER")
    tfn = _fn(p, "function", "tail", lines, r"^def tail", r"return BIZ_TAIL")
    text, st = _skel(PY_SAMPLE, p, "python", [pfn, hfn, tfn])
    ok(not re.search(r"BIZ_", text), "py: 函数体去掉")
    ok('"""返回 pong。"""' in text and text.index("返回 pong") < text.index("pass") and "@router.get(\"/ping\")" in text, "py: docstring 与装饰器保留，无 docstring 的补 pass")
    ok("KEEP_CONST" in text and "def tail():" in text and st["unresolved"] == [], "py: 模块级常量保留；行尾带注释的 def 也处理得了")
    stub = ('"""模块。"""\nclass Port(Protocol):\n    async def get(self, k: str) -> bytes | None: ...\n'
            '    async def put(\n        self, k: str, v: bytes,\n    ) -> bool:\n        ...\n\n\ndef real():\n    return BIZ_REAL\n')
    lines = stub.split("\n")
    g1 = _fn("d/port.py", "method", "get", lines, r"async def get", r"async def get")
    p1 = _fn("d/port.py", "method", "put", lines, r"async def put\(", r"^\s+\.\.\.$")
    r1 = _fn("d/port.py", "function", "real", lines, r"^def real", r"return BIZ_REAL")
    text, st = _skel(stub, "d/port.py", "python", [g1, p1, r1])
    ok("BIZ_REAL" not in text and st["unresolved"] == [] and st["replaced"] == 1 and text.count("...") == 2,
       "py: Protocol 的桩（函数体是省略号）算声明，不报「没能去掉」")
    text5, st5 = _skel(RUST_SAMPLE, "d/commands.rs", "rust", [getn, items])
    ok("BIZ_TESTMOD" not in text5 and "mod tests {" in text5 and st5["test_mods"] == 1,
       "rust: 内联测试模块整块折叠，不算基础设施")

    # ---- Kotlin 尾随/实参 lambda、Rust 块体闭包：索引不给回调建节点，容器函数只保装配、lambda 体要去掉
    kt = "\n".join([
        "fun page(): Route {",
        "    route(\"/orders\") {",
        "        call.respond(BIZ_KTOR)",
        "    }",
        "    apply(plugin) { BIZ_KT_ARG }",
        "    if (ready) { keep(BIZ_KT_IF) }",
        "    return buildPage()",
        "}",
    ])
    ktn = _fn("d/Routes.kt", "function", "page", kt.split("\n"), r"^fun page", r"^\}$")
    text8, st8 = _skel(kt, "d/Routes.kt", "kotlin", [ktn], {ktn.id})
    ok("BIZ_KTOR" not in text8 and "BIZ_KT_ARG" not in text8 and "keep(BIZ_KT_IF)" in text8
       and text8.count("TODO(实现)") == 2, "kotlin: 尾随/实参 lambda 的体换成 TODO，if 块不动（%s）" % text8)
    rs = "\n".join([
        "pub fn run() {",
        "    let h = spawn(move |x: u8| {",
        "        process(BIZ_MOVE)",
        "    });",
        "    let m = mount(|| {",
        "        serve(BIZ_RUST_LAMBDA)",
        "    });",
        "}",
    ])
    rsn = _fn("d/run.rs", "function", "run", rs.split("\n"), r"^pub fn run", r"^\}$")
    text9, st9 = _skel(rs, "d/run.rs", "rust", [rsn], {rsn.id})
    ok("BIZ_MOVE" not in text9 and "BIZ_RUST_LAMBDA" not in text9 and text9.count("TODO(实现)") == 2,
       "rust: 块体闭包（|x| {、|| {）的体换成 TODO（%s）" % text9)

    # ---- Vue 单文件组件：模板、样式折成一行；<script setup> 的顶层语句只留声明，函数去体
    p, lines = "d/Reports.vue", VUE_SAMPLE.split("\n")
    load = _fn(p, "function", "load", lines, r"async function load", r"^\}$")
    reset = _fn(p, "function", "reset", lines, r"const reset = \(\) => \{", r"^\};$")
    text, st = _skel(VUE_SAMPLE, p, "vue", [load, reset])
    ok(not re.search(r"BIZ_", text), "vue: 模板、样式、顶层语句、函数体里的业务都没了")
    ok("<!-- TODO(实现)" in text and "/* TODO(实现)" in text and text.count("<script> 的顶层语句只留声明") == 1,
       "vue: 模板与样式各折成一行，顶层语句只留一处 TODO")
    ok("import { useStats }" in text and "interface State" in text and 'defineOptions({ name: "ReportsView" })' in text
       and "defineProps<{" in text and "onMounted" not in text and "await load" not in text,
       "vue: 导入、类型声明、defineOptions / defineProps 留着，调用与回调整个丢掉")
    ok("async function load() {\n  // TODO(实现)" in text and "const reset = () => {\n  // TODO(实现)" in text
       and st["replaced"] == 2 and st["unresolved"] == [], "vue: 函数声明与箭头函数去体，留签名")
    ok(text.count("</script>") == 1 and text.index("<style") > text.index("</script>"),
       "vue: </script> 闭合标签本身留着（它不再是会被丢掉的顶层语句）")
    # 选项式：整个选项对象是签名，靠去方法体（含索引不建节点的 watch 处理器）与回调体
    p, lines = "d/UserList.vue", VUE_OPTIONS_SAMPLE.split("\n")
    data = _fn(p, "method", "data", lines, r"data\(\) \{", r"^  \},$")
    query = _fn(p, "method", "query", lines, r"query\(\) \{", r"^  \},$")     # 索引给的节点连带外层对象的收尾
    text, st = _skel(VUE_OPTIONS_SAMPLE, p, "vue", [data, query])
    ok(not re.search(r"BIZ_", text) and "components: { Dialog }" in text and "props: { visible: Boolean }" in text,
       "vue(选项式): 方法体、watch 处理器都去掉，组件声明留着")
    ok("data() {\n    // TODO(实现)" in text and "query() {\n      // TODO(实现)" in text
       and "visible(val) {\n      // TODO(实现)" in text and st["decl"] == 0,
       "vue(选项式): 节点范围连带 `},` 的也认得出函数体（%s）" % st)

    # ---- 索引过期：节点的行范围伸到文件外面（文件改短了）——不崩、不碰，单列出来
    ghost = _fn("d/WebConfig.java", "method", "ghost", JAVA_SAMPLE.split("\n"), r"public class WebConfig", r"^\}$")
    ghost.start, ghost.end = len(lines) + 5, len(lines) + 9
    text6, st6 = _skel(JAVA_SAMPLE, "d/WebConfig.java", "java", [cls, ping, plain, base, ghost])
    ok(text6 == _skel(JAVA_SAMPLE, "d/WebConfig.java", "java", [cls, ping, plain, base])[0] and st6["stale"] == [ghost.key],
       "skeleton: 索引过期的节点（行范围在文件外面）不崩，单列到 stale 里")

    # ---- Lombok 生成的成员：节点只占一行，那一行是字段或类的声明——没有函数体可去，也不催补注释
    lombok = """package demo;

/** 配置。 */
@Data
public class DemoProperties {
    /** 是否开启。 */
    private Boolean enable = true;
}
"""
    lp, ll = "d/DemoProperties.java", lombok.split("\n")
    eq = _fn(lp, "method", "equals", ll, r"public class DemoProperties", r"public class DemoProperties")
    getter = _fn(lp, "method", "getEnable", ll, r"private Boolean enable", r"private Boolean enable")
    setter = _fn(lp, "method", "setEnable", ll, r"private Boolean enable", r"private Boolean enable")
    text7, st7 = _skel(lombok, lp, "java", [eq, getter, setter])
    ok(text7 == lombok and st7["generated"] == 3 and not st7["unresolved"] and not st7["gaps"],
       "java: Lombok 生成的 equals / getter / setter 没有源码，不当作去不掉的函数体，也不催补注释（%s）" % st7)

    # ---- 文档注释里的不平衡括号：不算进声明块的括号平衡，说明还在、不催补注释
    jc = "/* 取 pong（见 bug(1234 */\npublic String pong() {\n    return BIZ_PONG;\n}\n"
    jl = jc.split("\n")
    jn = _fn("d/C.java", "method", "pong", jl, r"public String pong", r"^\}$")
    textA, stA = _skel(jc, "d/C.java", "java", [jn])
    ok("TODO(文档)" not in textA and not stA["gaps"], "scan: 注释里的 '(' 不再把声明块顶到注释上面（%s）" % stA)

    # ---- JS 的正则字面量、跨行的模板串、单引号字符串：里面的括号不是代码，否则函数体被判定在正则或字符串的 } 处闭合
    lex = "\n".join([
        "export function clean(s: string) {",
        "  const u = s.replace(/}/g, '').trim() + BIZ_REGEX;",
        "  const w = x / y / z + BIZ_DIV;",
        "  return `${u}",
        "}; ${BIZ_TEMPLATE}`;",
        "}",
        "export function cut(s: string) {",
        "  return s.replace(')}', '').join(BIZ_QUOTE);",
        "}",
        "export function spaced(s: string) {",
        "  const re = /}/g;",
        "  return /}/.test(s.replace(re, '')) + BIZ_SPACE;",      # 斜杠前面是空格：最常见的写法
        "}",
        "export function pick(s: string) {",
        "  const x = foo",
        "  return /}/.test(s) + BIZ_X;",                            # 上一行以标识符结尾、没有分号：return 仍是关键字
        "}",
        "export function pick2(s: string) {",
        "  const isBad = (t: string) =>",
        "    /}/.test(t)",
        "  return isBad(s) + BIZ_Y",                                # 箭头后面换行再接正则
        "}",
        "export function noted(s: string) {",
        "  const a = foo /* c */",
        "  return /* c */ /}/.test(s) + BIZ_NOTE;",                # 块注释不改变判定：return 隔着注释仍是关键字，后面是正则
        "}", ""])
    p, lines = "d/lex.ts", lex.split("\n")
    text, st = _skel(lex, p, "ts", [_fn(p, "function", "clean", lines, r"^export function clean", r"^}$"),
                                    _fn(p, "function", "cut", lines, r"^export function cut", r"^}$"),
                                    _fn(p, "function", "spaced", lines, r"^export function spaced", r"^}$"),
                                    _fn(p, "function", "pick", lines, r"^export function pick\(", r"^}$"),
                                    _fn(p, "function", "pick2", lines, r"^export function pick2", r"^}$"),
                                    _fn(p, "function", "noted", lines, r"^export function noted", r"^}$")])
    ok("BIZ_" not in text and st["replaced"] == 6 and st["unresolved"] == [],
       "ts: 正则字面量、跨行模板串、单引号字符串里的括号不是代码，函数体在真正的 } 处闭合（%s）" % st)
    ok("}" in "".join(c for _, _, c in code_chars(["{ x ` oops", "} BIZ"], 0, 1, "python"))
       and "}" not in "".join(c for _, _, c in code_chars(["{ x ` oops", "} BIZ"], 0, 1, "ts")),
       "code_chars: 反引号只在 ts / vue / go 里跨行，别的语言到行尾就复位")
    pyq = "def tail_q(x='(x'):\n    return BIZ_PYQ + x\n"
    p, lines = "d/pyq.py", pyq.split("\n")
    text, st = _skel(pyq, p, "python", [_fn(p, "function", "tail_q", lines, r"^def tail_q", r"return BIZ_PYQ")])
    ok("BIZ_" not in text and st["unresolved"] == [], "py: 单引号字符串里的括号不是代码（%s）" % st)
    sc = '<template>\n  <view>BIZ_SC</view>\n</template>\n<script setup lang="ts">\nconst a = BIZ_SCRIPT;\n</script>\n<style scoped />\n'
    text, _ = _skel(sc, "d/Sc.vue", "vue", [])
    ok("BIZ_" not in text and "<style scoped />" in text, "vue: 自闭合的空块没有内容可折，也不崩")

    # ---- 确定性
    again, _ = _skel(JAVA_SAMPLE, "d/WebConfig.java", "java", [cls, ping, plain, base])
    ok(again == _skel(JAVA_SAMPLE, "d/WebConfig.java", "java", [cls, ping, plain, base])[0], "determinism: 同样输入两遍输出一致")


def _t_routes(ok):
    lines = ROUTE_SAMPLE.split("\n")
    rs, noise = route_table(lines)
    ok(noise == [3], "routes: redirect 目标对象里的 path 不是路由，报给兜底正则去重（%s）" % noise)
    ok([r["full"] for r in rs] == ["/a", "/d", "/a", "/a/b", "/a", "/a/c"]
       and [r["line"] + 1 for r in rs] == [3, 4, 6, 10, 11, 12]
       and rs[0]["redirect"] == "/a/b" and rs[1]["redirect"] is True and rs[2]["title"] == "模块 A" and rs[2]["sym"] == "Layout"
       and rs[3]["imp"] == "@/views/a/b.vue" and rs[4]["sym"] == "PageB" and rs[5]["imp"] == "@/views/a/c.vue",
       "routes: 数组里的对象才算路由；子路由拼上父路径；注释里的、动态拼的路径不算（%s）" % [r["full"] for r in rs])
    toks = [t for _, t in tokens(lines)]
    ok(toks[-12:] == ["/re/", ".", "test", "(", "to", ".", "path", ")", ";"] or "/re/" in toks[-12:],
       "routes: 正则字面量里的斜杠不当成注释（%s）" % toks[-12:])
    ok(pages_json('{\n  // 注释\n  "pages": [{"path": "pages/index/index",},],\n "subPackages": [{"root": "pkg/", "pages": [{"path": "list"}]}]\n}')
       == ["pages/index/index", "pkg/list"], "routes: pages.json 认注释、尾逗号与分包")
    ok(_strip_json('{"t": "A,}B", "arr": ["a",], // c\n}') == '{"t": "A,}B", "arr": ["a"] \n}',
       "routes: 去尾逗号、去注释只动字符串外面的")
    ok(_strip_json("[1, 2,]") == "[1, 2]", "routes: 第一个字符串之前的尾逗号也去")


def _t_evidence(ok):
    """证据的解析与行号漂移、卡片的开头：纯函数，不读仓库。"""
    base = "knowledge/cards/frontend/app"
    text = ("[p](../../../../app/%28app%29/page.tsx#L1-L3) 见 `src/a.rs:L2-L2` 与 [a](../../../../src/a.rs#L2-L2)、"
            "[b](../../../../src/a.rs#L3-L3)；`my dir/Foo.java:L3-L5`\n")
    refs = parse_refs(text, base)
    ok([r[:3] for r in refs] == [("app/(app)/page.tsx", 1, 3), ("my dir/Foo.java", 3, 5), ("src/a.rs", 2, 2), ("src/a.rs", 3, 3)],
       "evidence: 链接里的转义解回来、带空格的反引号路径也认、同一行段的两种写法算一条（%s）" % [r[:3] for r in refs])
    moved = apply_drift(text, [(("src/a.rs", 2, 2, "", True), 4)], base)
    ok("`src/a.rs:L4`" in moved and "#L4)" in moved and "L2" not in moved and "#L3-L3)" in moved,
       "evidence: 行号漂移时同一行段的链接与反引号两种写法都改到")
    swapped = apply_drift(text, [(("src/a.rs", 2, 2, "", True), 3), (("src/a.rs", 3, 3, "", True), 2)], base)
    ok(swapped.count("#L3)") == 1 and swapped.count("#L2)") == 1 and "`src/a.rs:L3`" in swapped,
       "evidence: 两条证据前后互换时各改各的，不会都指到同一行段（%s）" % swapped.strip())
    overlap = apply_drift("见 `x](src/a.rs#L5):L9` 尾",
                          [(("src/a.rs", 5, 5, "", True), 15), (("x](src/a.rs#L5)", 9, 9, "", False), 19)], ".")
    ok(overlap == "见 `x](src/a.rs#L5):L19` 尾",
       "evidence: 反引号里包着链接、两处引用都漂移——按外层那处改，不再拼出乱码（%s）" % overlap)
    head = chr(0xFEFF) + "---\r\nkind: feature_card\r\ncard: demo\r\n---\r\n\r\n## 1. 功能全貌\r\n"
    ok(front_id(head) == "demo" and lost_sections(head)[0] == "第 2 节 接口", "evidence: 带 BOM、CRLF 的开头也认得出")
    prose = "见 `a.rs:L10 and b.rs:L20` 与 `x.py:L1\ny.py:L2`"
    ok(parse_refs(prose, ".") == [], "evidence: 一格反引号里两处引用夹着散文、跨了行的，都不算证据（%s）" % parse_refs(prose, "."))
    big = ["x%d" % i for i in range(5000)]
    ok(find_window(big, 1, 1000, range_hash(big, 4001, 5000)) is None          # 1000 × 5000 超过上限：原文在也不找
       and find_window(big[:2000], 1, 500, range_hash(big, 1501, 2000)) == 1501,  # 500 × 2000 没超：找得到
       "evidence: 宽引用在大文件里不逐窗口重哈希；没超上限的照常找得到")
    d = Path(tempfile.mkdtemp(prefix="kw-selftest-wide-"))
    try:
        (d / "big.txt").write_text("".join("line %d\n" % i for i in range(5000)), encoding="utf-8")
        (d / "pct%20dir").mkdir()
        (d / "pct%20dir" / "a%20b.rs").write_text("1\n2\n3\n", encoding="utf-8")
        (d / "knowledge/cards").mkdir(parents=True)
        card, skel = d / "knowledge/cards/w.md", "---\nkind: feature_card\ncard: w\n---\n\n" + "\n".join(
            "## %d. %s\n\n本功能不涉及。\n" % (i, n) for i, n in enumerate(SECTIONS, 1))

        def note_of(link, span, want="0" * 64, key=None):
            """写一张只引 link（相对卡片目录）的卡，带着 want 这个旧指纹去看它的现状。"""
            path = posixpath.normpath(posixpath.join("knowledge/cards", "..", "..", link))
            text = skel + "见 [b](../../%s#L1-L%d)。\n" % (link, span)
            LINE_CACHE.clear()
            card.write_text(text, encoding="utf-8")
            return inspect(d, "knowledge/cards/w.md", "w",
                           {"card": text_hash(text), "evidence": {key or "%s:L1-L%d" % (path, span): want}})

        wide = note_of("big.txt", 1000)
        ok(wide[0] == "stale" and wide[3].startswith("big.txt:L1-L1000 太宽") and "收到 80 行以内" in wide[3],
           "evidence: 太宽没找与真的变了分开说——前者把引用收窄、行号对上就能恢复，不用整卡重写（%s）" % wide[3])
        ok(note_of("big.txt", 3)[3] == "big.txt:L1-L3 的内容变了", "evidence: 没超上限、原文找不到的才是内容变了")
        (d / "huge.txt").write_text("".join("h%d\n" % i for i in range(60000)), encoding="utf-8")      # 60001 行
        ok("收到 66 行以内" in note_of("huge.txt", 80)[3],
           "evidence: 大文件里 80 行的引用也会超上限——说明里给的数是这个文件里做得到的（60001 × 66 不超），"
           "不是一句照做了也没用的「收窄到 80 行」")
        real = range_hash(["1", "2", "3", ""], 1, 2)
        ok(note_of("pct%20dir/a%20b.rs", 2, real)[0] == "fresh"
           and note_of("pct%2520dir/a%2520b.rs", 2, real, "pct%20dir/a%20b.rs:L1-L2")[0] == "fresh",
           "evidence: 文件名里本来就带 %20 的，原样找得到就不解码；转义过的链接照旧解码")
        note_of("pct%20dir/a%20b.rs", 2, real)                                     # 卡片里留着手写的、字面 %20 的链接
        ok(not [f for f in check_links(d, ["knowledge"]) if "a%20b.rs" in f["url"]],
           "links: 链接检查与证据解析同一条规矩——原样找得到的目标不算坏链，卡片说新鲜、体检就不能说目标不存在")
        (d / "knowledge/cards/evidence.json").write_text(
            '{"bad": null, "also-bad": "merge 留下的", "ok": {"card": "%s", "evidence": {}}}' % ("0" * 64),
            encoding="utf-8")
        ok(load_evidence(d) == {"ok": {"card": "0" * 64, "evidence": {}}},
           "evidence: 值不是对象的条目当作没有（全部重新盖戳），不当 AttributeError 裸栈崩（%s）" % load_evidence(d))
        (d / "fence.md").write_text("````md\n```\n````\n[dead](nope.md)\n", encoding="utf-8")
        ok(any(f["url"] == "nope.md" for f in check_links(d, ["fence.md"])),
           "links: 四反引号块里的 ``` 不再把围栏翻面——后面的死链照查（%s）" % check_links(d, ["fence.md"]))
        (d / "svc.proto").write_text(
            "service Ord {\n"
            "  rpc A(Req) returns (Res) { option (google.api.http) = { post: \"/a\" body: \"*\" }; }\n"
            "  rpc B(Req) returns (Res);\n"
            "}\n", encoding="utf-8")
        ok(sorted(proto_rpc_index(d, ["svc.proto"])) == [("Ord", "a"), ("Ord", "b")],
           "proto: 块式 rpc（带 option）自己的 } 不再把 service 关掉——后面的 rpc 也在契约里（%s）"
           % sorted(proto_rpc_index(d, ["svc.proto"])))
        (d / "openapi.yaml").write_text(
            "paths:\n"
            "  /a:\n"
            "    get:\n"
            "      operationId: ga\n"
            "  /b:\n"
            "    operationId: gb\n", encoding="utf-8")
        ok(sorted(openapi_index(d, ["openapi.yaml"])) == [("GET", "/a")],
           "openapi: 新路径开始时上一个路径的方法不串过来——/b 没有 get，不凭空造契约行（%s）"
           % sorted(openapi_index(d, ["openapi.yaml"])))
    finally:
        shutil.rmtree(str(d), ignore_errors=True)
        LINE_CACHE.clear()


def _t_registry(ok):
    """登记表认入口的写法、默认提议的功能 id、入口 id 与索引器取反行：不读仓库的用例。"""
    def entry(mod):
        return {"id": mod + "|1", "handler": "UserController::getUser", "file": "src/%s/UserController.java" % mod,
                "line": 3, "trigger": "GET /u"}

    def g(**kw):
        base = {"id": "g", "module": ".", "group_name": "x.ts", "title": "x.ts", "entries": [], "files": [], "tier": None}
        base.update(kw)
        return base

    pgs = [g(id="r", module=".", group="x.ts", file="x.ts", _base="x.ts"),
           g(id="m", module="admin", group="admin/src/views/x.ts", file="admin/src/views/x.ts", _base="admin/src/views/x.ts")]
    _assign_pages(pgs)
    ok(pgs[0]["page"].endswith("/root/x.md") and pgs[1]["page"].endswith("/admin/src.views.x.md"),
       "pages: 文件组的页面名去掉源扩展名（.ts/.vue 不再带进文件名，也不会让 index.ts 与 index.vue 撞名）（%s | %s）"
       % (pgs[0]["page"], pgs[1]["page"]))

    groups = [{"tier": "t", "module": m, "entries": [entry(m)]} for m in ("a", "b")]
    index = entry_index(groups)
    feats, probs = check_registry({"features": [{"id": "x", "title": "X", "entries": [ref_of(entry("a"), index)]}]}, groups)
    ok(ref_of(entry("a"), index) == "src/a/UserController.java::getUser" and not probs["ambiguous"] and not probs["unknown"]
       and [g["module"] for g, _ in feats[0]["picked"]] == ["a"],
       "cards: 不同目录下的同名文件要写全路径「文件路径::入口名」才分得开（%s）" % feats[0]["refs"])
    _, probs = check_registry({"features": [{"id": "x", "title": "X", "entries": ["UserController.java::getUser"]}]}, groups)
    ok(len(probs["ambiguous"]) == 1, "cards: 不同目录下还有同名文件时，只写「文件名::入口名」报有歧义")
    page = lambda i, g: {"id": i, "group": g, "group_name": g.rsplit("/", 1)[-1], "module": ".", "entries": []}   # noqa: E731
    ids = [f["id"] for f in propose_registry(
        [page("a", "src/views/订单管理/index.vue"), page("b", "src/views/收货地址/index.vue")], {})["features"]]
    ok(all(ID_RE.match(i) for i in ids) and len(set(ids)) == 2,
       "cards: 默认提议的功能 id 只含小写字母、数字、连字符；纯中文的组名分不开时用短哈希（%s）" % ids)
    d = Path(tempfile.mkdtemp(prefix="kw-selftest-ids-"))
    try:
        (d / "Twins.java").write_text('@GetMapping("/x")\nvoid a() {}\n@GetMapping("/x")\nvoid a() {}\n', encoding="utf-8")
        reg = [{"id": "s", "languages": ["java"], "entries": [
            {"kind": "http_route", "source": "regex", "file_glob": "**/*.java", "pattern": r'@GetMapping\("(\S+)"\)', "trigger": "GET {m1}"}]}]
        got, _, _ = scan_entries(d, ["Twins.java"], {"modules": [], "ignore_globs": []}, reg, None)
        ids = [e["id"] for g in got for e in g["entries"]]
    finally:
        shutil.rmtree(str(d), ignore_errors=True)
        LINE_CACHE.clear()
    ok(len(ids) == 2 and len(set(ids)) == 2,
       "entries: 同一条触发在同一文件里出现两次，id 不重复——做差与归功能都不吞掉一条（%s）" % ids)
    g = _FakeGraph([])
    g.files = {}
    _, negs = indexer_skipped(["admin/src/views/build/index.vue", "mysrc/build/util/Foo.java"], {"ignore_globs": []}, g)
    ok(negs == ["!**/src/views/build/", "!mysrc/build/"],
       "entries: .gitignore 取反行从名为 src 的那一段起，mysrc/ 这种只含 src 字样的整段放行（%s）" % negs)
    at_root = [{"tier": "t", "module": m, "entries": [{"id": m + "|1", "handler": "run", "file": f, "line": 1, "trigger": "run"}]}
               for m, f in ((".", "main.rs"), ("cmd", "cmd/main.rs"))]
    index = entry_index(at_root)
    refs = [ref_of(x["entries"][0], index) for x in at_root]
    feats, probs = check_registry({"features": [{"id": "x", "title": "X", "entries": refs}]}, at_root)
    ok(refs == ["./main.rs::run", "cmd/main.rs::run"] and [g["module"] for g, _ in feats[0]["picked"]] == [".", "cmd"]
       and not probs["ambiguous"] and not probs["unknown"],
       "cards: 仓库根下的文件与别处的同名文件分不开时写 ./main.rs::入口名——它的全路径与文件名是同一个写法（%s）" % refs)
    ok(eol_of("a\nb\nc\r\nd\n") == "\n" and eol_of("a\r\nb\r\nc\n") == "\r\n" and eol_of("a\r\nb\r\n") == "\r\n"
       and eol_of("a\r\nb") == "\r\n" and eol_of("") == "\n",
       "util: 行尾按多数行算——LF 为主混一行 CRLF 的算 LF，CRLF 为主、末行被 LF 工具追加过的算 CRLF")
    ok(agents_pointer("# x\n\n@AGENTS.md\n") and not agents_pointer("# 提一句 @AGENTS.md 的写法\n")
       and not agents_pointer("see" + chr(12) + "@AGENTS.md") and not agents_pointer("")
       and agents_pointer("# proj\r\r@AGENTS.md\r") and not agents_pointer("```\n@AGENTS.md\n```"),
       "util: CLAUDE.md 的指针只认 `@AGENTS.md` 独占一行——只按真换行分行（夹个换页符不算），只有 CR 的也认，"
       "``` 围栏里的示例不算")
    try:
        call_depth({"call_depth": "all"})
        cd = ""
    except KwError as e:
        cd = str(e)
    ok(call_depth({}) == 3 and call_depth({"call_depth": "2"}) == 2 and "call_depth" in cd,
       "util: call_depth 手改成非数字时给一句话，pages / template / brief 不裸崩")
    d = Path(tempfile.mkdtemp(prefix="kw-selftest-misc-"))
    try:
        (d / ".gitignore").write_bytes(b"**/.codegraph/**/\ngraphify-out/**/\n")
        (d / "knowledge/entries").mkdir(parents=True)
        (d / "knowledge/cards").mkdir()
        bad = ""
        empty = dict({k: "" for k in GROUP_SHAPE}, entries=[], files=[])          # 键都在、类型都对，就是组里没有入口
        for body in ('{"groups": [{}]}', '{"groups": [{"entries": []}]}', '{"groups": [{"entries": [{"handler": null}]}]}',
                     stable_json({"groups": [empty]})):
            (d / ENTRIES_NAME).write_text(body, encoding="utf-8")      # 手改瘦身过的入口索引：组缺键、入口缺键、值的类型不对、空组
            try:
                entry_groups(d)
            except KwError as e:
                bad += str(e)
        ok(gitignored(d, ".codegraph/") and gitignored(d, "graphify-out/") and bad.count("形状不对") == 4,
           "util: .gitignore 的 **/ 前缀、/** 与 /**/ 后缀都算同一项；入口索引缺键、类型不对、空组都给一句话，不给 KeyError / IndexError 堆栈（%s）"
           % bad[:60])
        (d / FINDINGS_NAME).write_bytes(b"| a | b |\r\n")
        open_section(d, ["x"])
        crlf = (d / FINDINGS_NAME).read_bytes()
        gbk = b"| a | " + "（待补）".encode("gbk") + b" | | | |\n"       # GBK 的清单里留着没填的行
        (d / FINDINGS_NAME).write_bytes(gbk)
        refused = ""
        for attempt in (lambda: open_section(d, ["y"]), lambda: pending_findings(d, {"a"}, {"a"})):
            try:
                attempt()
            except KwError as e:
                refused += str(e)
        ok(crlf.startswith(b"| a | b |\r\n") and crlf.count(b"\n") == crlf.count(b"\r\n")
           and ("| x | %s |" % PENDING).encode("utf-8") in crlf,
           "findings: 问题清单是 CRLF 的，追加的一节也是 CRLF（%r）" % crlf[-40:])
        ok(refused.count("读不了") == 2 and (d / FINDINGS_NAME).read_bytes() == gbk,
           "findings: 问题清单不是 UTF-8——写的路径报错、一个字节不动；只读的路径也报「读不了」，"
           "不把解码出的替换符当成「已填」而给出没事的假结论")
        (d / FINDINGS_NAME).write_bytes("| a | b |\r## 第 1 批 · x\r".encode("utf-8"))       # 只有 CR 的旧行尾
        open_section(d, ["y"])
        cr = (d / FINDINGS_NAME).read_bytes()
        ok(b"\r" not in cr and "第 2 批".encode("utf-8") in cr,
           "findings: 只有 CR 的旧式行尾统一成 LF，批号接着往下数、不重复（%r）" % cr[-50:])
        (d / FINDINGS_NAME).write_bytes(("| a | %s | | | |\r| b | %s | | | |\r" % (PENDING, PENDING)).encode("utf-8"))
        ok(pending_findings(d, {"a", "b"}, {"a", "b"}) == ["a", "b"],
           "findings: 只有 CR 的行尾，读路径也分行——每一行的待补都认得出，不把后面的行并进第一行")
        (d / "Order.java").write_text("a\nb\nc\n", encoding="utf-8")
        ol = ["a", "b", "c"]
        late, early = _fn("Order.java", "route", "/x", ol, r"^c$", r"^c$"), _fn("Order.java", "route", "/x", ol, r"^a$", r"^a$")
        late.lang = early.lang = "java"
        g = _FakeGraph([late, early])            # 索引里行号大的那条先插入
        g.files, g.route_ref, g.calls = {}, {}, {}
        order, _, _ = scan_entries(d, ["Order.java"], {"modules": [], "ignore_globs": []}, [{"id": "s", "languages": ["java"], "entries": [
            {"kind": "http_route", "source": "route", "fallback": {"file_glob": "**/*.none", "pattern": "NEVER", "trigger": "{line}"}}]}], g)
        numbered = {e["line"]: e["id"].rsplit("|", 1)[-1] for x in order for e in x["entries"]}
        (d / "Dup.ts").write_text('app.get("/users", h)\n', encoding="utf-8")
        both = [{"id": s, "languages": ["typescript"], "entries": [
            {"kind": "http_route", "source": "regex", "file_glob": "**/*.ts", "pattern": r'\.get\("(\S+)"', "trigger": "GET {m1}"}]}
            for s in ("stA", "stB")]                  # 两个同语言的栈都认下同一条入口
        twice, _, _ = scan_entries(d, ["Dup.ts"], {"modules": [], "ignore_globs": []}, both, None)
        across = sorted(e["id"].rsplit("|", 1)[-1] for x in twice for e in x["entries"])
    finally:
        shutil.rmtree(str(d), ignore_errors=True)
        LINE_CACHE.clear()
    ok(numbered == {1: "/x", 3: "/x#2"},
       "entries: 编号按行号排，不看索引里的插入顺序——索引重建后裸 id 与 #2 不对调（%s）" % numbered)
    ok(across == ["GET /users", "GET /users#2"],
       "entries: 两个栈认下同一条入口时 id 也不重复——编号跨组统一，做差与归功能才不吞掉一条（%s）" % across)


def _t_resolve(ok):
    """定目标：功能 id、入口、标题或入口里的词怎么对到登记表上。不读仓库。"""
    def entry(fid, handler, line, trigger=""):
        return {"id": fid, "handler": handler, "file": "src/" + fid.split("|")[0], "line": line, "trigger": trigger}

    groups = [{"tier": "frontend", "module": "app", "entries": [
        entry("a.rs|1", "trash_plan", 1), entry("a.rs|2", "trash_restore", 2),
        entry("b.rs|1", "read_asset", 3), entry("b.rs|2", "save_asset", 4), entry("b.rs|3", "show_window", 5),
        entry("c.rs|1", "Index", 6), entry("d.rs|1", "Index", 7),
        entry("routes.ts|1", "adminRoutes", 8, "POST /login"), entry("routes.ts|2", "adminRoutes", 9, "GET /me"),
        entry("Reward.java|1", "ReferralRewardExecutor::execute", 10),
        entry("svc/UserController.java|1", "UserController::getUser", 11),      # 不同目录下的同名文件
        entry("api/UserController.java|1", "UserController::getUser", 12),
        {"id": "root|1", "handler": "run", "file": "main.rs", "line": 13, "trigger": ""},      # 仓库根下的文件，与 cmd/main.rs 同名
        {"id": "cmd|1", "handler": "run", "file": "cmd/main.rs", "line": 14, "trigger": ""},
        entry("x.vue|1", "src/x.vue", 1)]}]     # 页面路由：处理函数一栏写的是页面文件的路径
    reg = {"tiers": ["frontend"], "features": [
        {"id": "trash", "title": "回收站", "entries": ["trash_plan", "trash_restore"]},
        {"id": "assets", "title": "配图资产", "entries": ["read_asset", "save_asset", "src/x.vue"]},
        {"id": "new-steps", "title": "新建 / 编辑 Steps", "entries": ["read_asset"]}], "skip": {"show_window": "纯窗口管理"}}

    def go(q):                 # 一个词 → (种类, 功能 id, 入口给人看的名字)
        features, _ = check_registry(reg, groups)
        kind, feats, hits = resolve(q, reg, features, groups)
        return kind, [f["id"] for f in feats], [shown(e, entry_index(groups)) for _, e in hits]

    def said(q):               # 报告全文：只问不碰磁盘的结果（没归功能、同名入口散在多个文件）
        features, _ = check_registry(reg, groups)
        kind, feats, hits = resolve(q, reg, features, groups)
        return "\n".join(report(None, None, q, kind, feats, hits, reg, features, groups))

    ok(go("trash") == ("feature", ["trash"], []), "resolve: 功能 id")
    ok(go("TRASH_RESTORE") == ("feature", ["trash"], ["trash_restore"]), "resolve: 入口名，大小写随手敲")
    ok(go("read_asset") == ("feature", ["assets", "new-steps"], ["read_asset"]), "resolve: 一条入口归在几个功能")
    ok(go("src/x.vue") == ("feature", ["assets"], ["src/x.vue"]), "resolve: 没有处理函数的入口写文件路径")
    ok(go("get /me") == ("new", [], ["adminRoutes GET /me"]), "resolve: HTTP 路由，大小写随手敲")
    ok(go("回收") == ("feature", ["trash"], []), "resolve: 标题里的词")
    ok(go("STEP") == ("feature", ["new-steps"], []), "resolve: id 里的词")
    ok(go("save_") == ("feature", ["assets"], ["save_asset"]), "resolve: 入口名里的词，对上已登记的功能")
    ok(go("show_window") == ("skipped", [], ["show_window"]), "resolve: 登记在 skip 里")
    ok(go("c.rs::Index") == ("new", [], ["Index"]), "resolve: 入口没归功能")
    ok('"entries": ["c.rs::Index"]' in said("c.rs::Index"),
       "resolve: 新登记的起手——带处理函数的入口直接带文件名，不怕以后别处重名")
    ok(go("Index") == ("ambiguous", [], ["Index", "Index"]), "resolve: 同名入口散在多个文件")
    ok(go("zzz") == ("none", [], []), "resolve: 都没找到")
    ok(go("POST /login") == ("new", [], ["adminRoutes POST /login"]),
       "resolve: HTTP 路由只报路由那一条，不带上同一个处理函数的别的路由")
    ok(go("ReferralReward") == ("new", [], ["ReferralRewardExecutor::execute"]), "resolve: 类名里的词，对到入口")
    ok(go("referralrewardexecutor::execute") == ("new", [], ["ReferralRewardExecutor::execute"]), "resolve: 带类名的入口名，大小写随手敲")
    ok(go("UserController.java::getUser") == ("ambiguous", [], ["UserController::getUser", "UserController::getUser"]),
       "resolve: 不同目录下的同名文件——只写文件名还是有歧义")
    ok(go("src/api/UserController.java::getUser") == ("new", [], ["UserController::getUser"]),
       "resolve: 不同目录下的同名文件——写全路径分得开")
    ok('"entries": ["src/api/UserController.java::getUser"]' in said("src/api/UserController.java::getUser"),
       "resolve: 新登记的起手——文件名分不开时直接给全路径")
    ok(go("./main.rs::run") == ("new", [], ["run"]), "resolve: 仓库根下的文件与别处的同名文件——写 ./main.rs::入口名分得开")
    ok('"entries": ["./main.rs::run"]' in said("./main.rs::run"), "resolve: 新登记的起手——仓库根下的文件给 ./ 开头的全路径")
    said_run = said("run")
    ok(go("run") == ("ambiguous", [], ["run", "run"]) and "- ./main.rs::run（main.rs:L13）" in said_run
       and "- cmd/main.rs::run（cmd/main.rs:L14）" in said_run,
       "resolve: 同名入口散在多个文件时，每一条都给出它自己分得开的写法，不让人去猜")
    ok([id_hint(x) for x in ("trash_restore", "Handlers::CreatePublication", "proto/billing/v1/billing.proto", "__")]
       == ["trash-restore", "create-publication", "billing", "feature"], "resolve: 入口名折成 id")


class _cached(object):
    """把手写的文件塞进行缓存：roles 的函数只读缓存里的行。用完清掉。"""

    def __init__(self, texts):
        self.texts = texts

    def __enter__(self):
        LINE_CACHE.update({(".", p): t.split("\n") for p, t in self.texts.items()})

    def __exit__(self, *exc):
        for p in self.texts:
            LINE_CACHE.pop((".", p), None)


def _t_roles(ok):
    """认角色、选代表、统计同类的共识：手写的文件和节点，不碰磁盘上的索引。"""
    reg = [{"id": "java-spring", "entry_exts": [".java", ".kt"], "roles": [
        {"id": "controller", "display": "Controller", "match": [{"annotations": ["RestController"]}]},
        {"id": "service", "display": "Service", "match": [{"annotations": ["Service"]}]}]},
        {"id": "ts-fastify", "entry_exts": [".ts"], "roles": [
            {"id": "route", "display": "路由文件", "match": [{"entry_kind": ["http_route"]}]}]}]

    # ---- 顶层类型
    src = "\n".join([
        "package demo;", "", "import x.y.Z;", "", "/** 说明里的 @param 不算注解 */",
        "@org.springframework.web.bind.annotation.RestController", '@RequestMapping(value = "/a",', '        produces = "application/json")',
        "public class AController {", "    @Deprecated", "    static class Inner {}", "}", "",
        "record Point(int x, int y) implements Comparable<Point> {", "}", "",
        "interface Port extends Base, Other {", "}", "", "enum State {", "    ON", "}", "",
        "@Service class SameLine {}", "data class Foo(val a: String) : Base(), Iface", ""])
    ds = type_decls(src.split("\n"))
    ok([(d["kind"], d["name"]) for d in ds] == [("class", "AController"), ("record", "Point"), ("interface", "Port"), ("enum", "State"),
                                                 ("class", "SameLine"), ("class", "Foo")],
       "roles: 顶格的 class / record / interface / enum 都认得出，缩进的嵌套类型不算（%s）" % [(d["kind"], d["name"]) for d in ds])
    ok(ds[0]["anns"] == ["RestController", "RequestMapping"] and ds[0]["line"] == 9 and ds[0]["public"] and ds[0]["supers"] == [],
       "roles: 注解取声明上方的（带多行参数、限定名），说明里的 @param 不算")
    ok(ds[1]["supers"] == ["Comparable"] and ds[2]["supers"] == ["Base", "Other"] and ds[4]["anns"] == ["Service"]
       and not ds[4]["public"] and ds[5]["supers"] == ["Base", "Iface"] and ds[5]["anns"] == [],
       "roles: 继承与实现的类型名（泛型参数里的 extends 不算）；与声明同一行的注解、Kotlin 的冒号也认")

    # ---- 读角色
    rm = load_roles({"roles": [{"id": "service", "stack": "java-spring", "display": "Svc", "match": [{"annotations": ["Component"]}]},
                               {"id": "model", "stack": "java-spring", "match": [{"decl": ["record"]}]}]}, reg)
    ok([r["id"] for r in rm["java-spring"]] == ["controller", "service", "model"] and rm["java-spring"][1]["display"] == "Svc"
       and rm["java-spring"][1]["match"] == [("annotations", ["Component"])] and rm["java-spring"][0]["stack"] == "java-spring",
       "roles: wiki.json 里 id 相同的覆盖默认角色，其余追加在该栈默认角色后面")
    errs = []
    for bad in ({"id": "X", "stack": "java-spring", "match": [{"glob": "**"}]},
                {"id": "x", "stack": "nope", "match": [{"glob": "**"}]},
                {"id": "x", "stack": "java-spring", "match": [{"colour": "red"}]},
                {"id": "x", "stack": "java-spring", "match": [{"suffix": "("}]},
                {"id": "x", "stack": "java-spring", "match": []},
                {"id": "x", "match": [{"glob": "**"}]}):
        try:
            load_roles({"roles": [bad]}, reg)
            errs.append("(没报错)")
        except KwError as e:
            errs.append(str(e))
    ok(len(errs) == 6 and all("roles" in e and "没报错" not in e for e in errs),
       "roles: id 不合法、栈没认出、认法不认识、正则写错、没有认法、没说哪个栈——各报一句话（%s）" % errs)

    # ---- 圈同类
    texts = {"svc/api/AController.java": "@RestController\nclass AController {\n}\n",
             "svc/api/Both.java": "@RestController\n@Service\nclass Both {\n}\n",
             "svc/api/AControllerTest.java": "@RestController\nclass AControllerTest {\n}\n",
             "svc/app/Svc.java": "@Service\nclass Svc {\n}\n",
             "svc/model/Pt.java": "record Pt(int x) {\n}\n",
             "svc/web/Other.java": "class Other {\n}\n",
             "svc/web/Routes.ts": "export const r = 1;\n",
             "svc/tool.py": "def f():\n    pass\n"}
    cfg = {"modules": [{"path": "svc", "stacks": ["java-spring", "ts-fastify"]}, {"path": "pkg", "stacks": []}]}
    rm2 = load_roles({"roles": [{"id": "model", "stack": "java-spring", "match": [{"decl": ["record"]}]}]}, reg)
    with _cached(texts):
        mem, un, sk, _ = assign_roles(".", sorted(texts), cfg, rm2, stack_exts(reg), set(texts), {"svc/web/Routes.ts": {"http_route"}})
    files_of = lambda mid: mem[("svc", mid)]["files"]
    ok(files_of("controller") == ["svc/api/AController.java", "svc/api/Both.java"] and files_of("model") == ["svc/model/Pt.java"]
       and files_of("route") == ["svc/web/Routes.ts"] and files_of("service") == ["svc/app/Svc.java"]
       and sorted(mem) == [("svc", "controller"), ("svc", "model"), ("svc", "route"), ("svc", "service")],
       "roles: 注解、声明形式、入口种类各认各的；一个文件只归第一个认它的角色；测试用例不进模板")
    ok(un == {"svc": {"web": ["svc/web/Other.java"]}} and dict(sk["svc"]) == {".py": 1},
       "roles: 没人认的进「没归角色」；语言不属于这个模块认出的栈的只记个数（%s %s）" % (un, sk))
    texts4 = dict(texts, **{"pkg/gen.py": "def g():\n    pass\n"})
    rm4 = load_roles({"roles": [{"id": "pytool", "stack": "java-spring", "match": [{"glob": ["svc/tool.py", "pkg/**"]}]}]}, reg)
    with _cached(texts4):
        mem4, un4, sk4, _ = assign_roles(".", sorted(texts4), cfg, rm4, stack_exts(reg), set(texts4), {})
    ok(mem4.get(("svc", "pytool"), {}).get("files") == ["svc/tool.py"]
       and mem4.get(("pkg", "pytool"), {}).get("files") == ["pkg/gen.py"] and not sk4,
       "roles: wiki.json 里纯 glob 的角色认得了模块栈不覆盖的语言、没认出栈的模块（%s %s）" % (sorted(mem4), sk4))
    ctl = lambda ov: load_roles({"roles": [dict({"id": "ctl2", "stack": "java-spring",
                                                 "match": [{"glob": "svc/api/AController.java"}]},
                                                **({"overlap": ov} if ov else {}))]}, reg)
    with _cached(texts):
        mo, _, _, oo = assign_roles(".", sorted(texts), cfg, ctl(None), stack_exts(reg), set(texts), {})
        mc, _, _, oc = assign_roles(".", sorted(texts), cfg, ctl("coexist"), stack_exts(reg), set(texts), {})
        mp, _, _, op = assign_roles(".", sorted(texts), cfg, ctl("preempt"), stack_exts(reg), set(texts), {})
    ok(mo.get(("svc", "ctl2")) is None and mo[("svc", "controller")]["files"] == ["svc/api/AController.java", "svc/api/Both.java"]
       and oo == {("svc", "ctl2"): [("svc/api/AController.java", "controller")]},
       "roles: 点名角色撞上现有角色、没写 overlap——文件照归原角色，重叠报出来等用户裁决（%s）" % oo)
    ok(mc[("svc", "ctl2")]["files"] == ["svc/api/AController.java"] and not oc
       and mc[("svc", "controller")]["files"] == ["svc/api/AController.java", "svc/api/Both.java"],
       "roles: overlap=coexist——点名的与原角色两份并存")
    ok(mp[("svc", "ctl2")]["files"] == ["svc/api/AController.java"] and not op
       and mp[("svc", "controller")]["files"] == ["svc/api/Both.java"],
       "roles: overlap=preempt——点名的先认，文件离开原角色")
    errs = []
    for bad in ({"id": "x", "stack": "java-spring", "match": [{"glob": "**"}], "overlap": "both"},
                {"id": "x", "stack": "java-spring", "match": [{"decl": ["record"]}], "overlap": "coexist"}):
        try:
            load_roles({"roles": [bad]}, reg)
            errs.append("(没报错)")
        except KwError as e:
            errs.append(str(e))
    ok(len(errs) == 2 and all("没报错" not in e for e in errs),
       "roles: overlap 取值不对、非纯 glob 角色写 overlap——各报一句话（%s）" % errs)
    ok(rel_path("svc/api/a/F.java", "svc") == "api/a/F.java" and rel_path("x/F.java", ".") == "x/F.java", "roles: 模块相对路径")

    # ---- 选代表
    tA, tB, tC = "function a() {}\n", "function b() {}\nfunction bb() {}\n", "function c() {}\nfunction cc() {}\nfunction ccc() {}\n"

    def mk(path, text, names, doc=""):
        return [_fn(path, "function", n, text.split("\n"), r"function %s\(" % n, r"\}$", doc=doc) for n in names]
    three = ["a/A.ts", "a/B.ts", "a/C.ts"]
    with _cached({"a/A.ts": tA, "a/B.ts": tB, "a/C.ts": tC}):
        bare = _FakeGraph(mk("a/A.ts", tA, ["a"]) + mk("a/B.ts", tB, ["b", "bb"]) + mk("a/C.ts", tC, ["c", "cc", "ccc"]))
        ok(pick_representative(".", three, bare) == "a/B.ts", "roles: 都没有注释时，取函数数最接近中位数的")
        docd = _FakeGraph(mk("a/A.ts", tA, ["a"]) + mk("a/B.ts", tB, ["b", "bb"]) + mk("a/C.ts", tC, ["c", "cc", "ccc"], doc="有说明"))
        ok(pick_representative(".", three, docd) == "a/C.ts", "roles: 有注释的符号最多的优先")
    with _cached({"a/A.ts": tA, "a/Z.ts": tA.replace("a()", "z()")}):
        tie = _FakeGraph(mk("a/A.ts", tA, ["a"]) + mk("a/Z.ts", tA.replace("a()", "z()"), ["z"]))
        ok(pick_representative(".", ["a/Z.ts", "a/A.ts"], tie) == "a/A.ts", "roles: 都一样时按路径字典序")

    # ---- 统计共识与变体
    ok(_sig_parts('ResponseEntity<M> (@RequestHeader(value = "a,b") String t, Map<String, X> m)') == (
        '@RequestHeader(value = "a,b") String t, Map<String, X> m', "ResponseEntity<M>", "")
       and _split_params('@RequestHeader(value = "a,b") String t, @Value("${x:y}") String v, Map<String, X> m') == [
           '@RequestHeader(value = "a,b") String t', '@Value("${x:y}") String v', "Map<String, X> m"],
       "roles: 签名按最外层括号切开，注解参数、字符串、泛型里的逗号不算")
    J1 = ('@RestController\n@RequestMapping("/one")\npublic class One {\n'
          '    public One(AService a, @Value("${t:}") String token) {\n    }\n'
          '    @GetMapping("/a")\n    public ResponseEntity<Map<String, Object>> get(@RequestParam String q) {\n        return null;\n    }\n}\n')
    J2 = ('@RestController\n@Validated\npublic class Two {\n    public Two(BStore b) {\n    }\n'
          '    @PatchMapping("/b")\n    public void patch() {\n    }\n'
          '    @Override\n    public String toString() {\n        return "";\n    }\n}\n')
    J3 = '@RestController\npublic class Three {\n    public Three(CService c) {\n    }\n}\n'
    nodes = []
    for path, text, names in (("m/One.java", J1, ["One", "get"]), ("m/Three.java", J3, ["Three"]), ("m/Two.java", J2, ["Two", "patch", "toString"])):
        for n in names:
            node = _fn(path, "method", n, text.split("\n"), r"    public .*\b%s\(" % n, r"^    \}$")
            node.sig = {"One": '(AService a, @Value("${t:}") String token)', "get": "ResponseEntity<Map<String, Object>> (@RequestParam String q)",
                        "Three": "(CService c)", "Two": "(BStore b)", "patch": "void ()", "toString": "String ()"}[n]
            nodes.append(node)
    deco = {n.id: {a} for n, a in zip(nodes, ["", "GetMapping", "", "", "PatchMapping", "Override"]) if a}
    js = ["m/One.java", "m/Three.java", "m/Two.java"]
    with _cached(dict(zip(js, [J1, J3, J2]))):
        facts = dict(role_facts(".", ".", js, "m/One.java", _FakeGraph(nodes), deco, [("m/One.java", '@GetMapping("/a")')]))
    ok(facts["类注解"] == ["@RestController 3/3", "@RequestMapping 1/3", "@Validated 1/3"] and facts["类型"] == ["class 3/3"],
       "roles: 类注解几个里几个（%s）" % facts["类注解"])
    ok(facts["注入"] == ["*Service 2/3", "其它 2 项不足 2 个"], "roles: 注入按类型名归类，只出现一次的并起来（%s）" % facts["注入"])
    ok(facts["函数注解"] == ["@GetMapping 1", "@PatchMapping 1"] and facts["参数注解"] == ["@RequestParam 1", "@Value 1"]
       and facts["返回类型"] == ["ResponseEntity 1", "String 1", "void 1"],
       "roles: 函数注解不算 @Override；参数注解、返回类型（Java 的返回类型写在括号前）（%s）" % facts)
    ok(facts["入口方法"] == [] and facts["代表里没有的写法"] == [
        "方法上 @PatchMapping 1 处（m/Two.java:L7）", "类上 @Validated 1 处（m/Two.java:L2）"],
       "roles: 代表里没有的写法带出处；有注解可数时入口方法不重复列（%s）" % facts["代表里没有的写法"])
    t = "export function a(): Promise<X> {\n}\nexport function b(): string {\n}\n"
    g = "func Ctx(ctx context.Context) (int, error) {\n}\n"
    r = "#[tauri::command]\npub fn open() -> Result<()> {\n}\n"
    tn = mk("r/a.ts", t, ["a", "b"])
    tn[0].sig, tn[1].sig = "(): Promise<X>", "(): string"
    gn = _fn("r/c.go", "function", "Ctx", g.split("\n"), r"^func Ctx", r"^\}$")
    gn.sig = "(ctx context.Context) (int, error)"
    rn = _fn("r/d.rs", "function", "open", r.split("\n"), r"^pub fn open", r"^\}$")
    rn.sig, rn.deco = "() -> Result<()>", ["tauri::command"]
    with _cached({"r/a.ts": t, "r/c.go": g, "r/d.rs": r}):
        mixed = ["r/a.ts", "r/c.go", "r/d.rs"]
        f2 = dict(role_facts(".", ".", mixed, "r/a.ts", _FakeGraph(tn + [gn, rn]), {}, [("r/a.ts", "GET /x"), ("r/a.ts", "POST /y")]))
        f3 = dict(role_facts(".", ".", mixed[:2], "r/a.ts", _FakeGraph(tn + [gn]), {}, [("r/a.ts", "GET /x"), ("r/a.ts", "POST /y")]))
    ok(f2["函数注解"] == ["#[tauri::command] 1"] and f2["返回类型"] == ["(多值) 1", "Promise 1", "Result 1", "string 1"]
       and f2["入口方法"] == [] and f3["入口方法"] == ["GET 1", "POST 1"],
       "roles: TS / Go / Rust 的签名写法各不相同；Rust 的属性按 #[x] 记；没有注解可数时列入口方法（%s）" % f2)

    # ---- 手改残留的光杆 @、一行多注解、嵌套泛型、模块根下的文件
    ok([d["name"] for d in type_decls(["@", "public class Foo {", "}"])] == ["Foo"]
       and type_decls(["@Service", "@", "public class S {", "}"])[0]["ann_at"] == {"Service": 1}
       and type_decls(["@Foo(1)", "@A @B", "public class C {", "}"])[0]["ann_at"] == {"A": 2, "B": 2, "Foo": 1},
       "roles: 光杆的 @（合并冲突的残留）不崩，也不抢别的注解的行号；一行写几个注解，各记各的行号")
    sneaky = type_decls(['@DS(Mapper.DATA_SOURCE) // 先开启 @Transactional 事务', '@PreAuthorize("@ss.hasPermission(\'x\')")',
                         "public class S {", "}"])[0]
    ok(sneaky["anns"] == ["DS", "PreAuthorize"] and sneaky["ann_at"] == {"DS": 1, "PreAuthorize": 2},
       "roles: 注解行尾的说明、注解参数的字符串里提到的 @X 不是注解——不计数，证据也不指到一行其实没有它的代码上")
    ok(type_decls(["class Foo implements Registry<Map<String, Integer>> {", "}"])[0]["supers"] == ["Registry"],
       "roles: 嵌套的泛型一遍一遍剥干净，Map 不漏进「继承/实现」")
    ok(rel_dir("svc/Main.java", "svc") == "." and rel_dir("svc/api/A.java", "svc") == "api",
       "roles: 模块根下的文件，目录是 `.`，不是文件名")
    two = [{"id": "va", "entry_exts": [".vue", ".nvue"], "roles": [
        {"id": "page", "display": "页面", "match": [{"entry_kind": ["page_route", "page_file"]}]}]},
        {"id": "vb", "entry_exts": [".vue", ".nvue"], "roles": [
            {"id": "page", "display": "页面", "match": [{"entry_kind": ["page_route"]}]}]}]
    page = "<template>\n  <view />\n</template>\n"
    with _cached({"m/A.vue": page, "m/N.nvue": page}):
        mem3, un3, sk3, _ = assign_roles(".", ["m/A.vue", "m/N.nvue"], {"modules": [{"path": "m", "stacks": ["va", "vb"]}]},
                                      load_roles({}, two), stack_exts(two), {"m/A.vue", "m/N.nvue"},
                                      {"m/A.vue": {"page_file"}, "m/N.nvue": {"page_route"}})
    ok(sorted(mem3) == [("m", "page")] and mem3[("m", "page")]["files"] == ["m/A.vue", "m/N.nvue"]
       and mem3[("m", "page")]["role"]["match"] == [("entry_kind", ["page_route", "page_file"])] and not un3 and not sk3,
       "roles: 几个栈都定义的角色（page）留排在前面的栈的定义，后面的栈不覆盖；.nvue 页面不会被整个丢掉（%s %s %s）"
       % (sorted(mem3), un3, sk3))


def _t_repo(ok, with_index):
    import contextlib
    import io
    d = Path(tempfile.mkdtemp(prefix="kw-selftest-"))
    try:
        run(["git", "-C", str(d), "init", "-q"])
        for rel, text in sorted(FIXTURE.items()):
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        files, root = repo_files(d)
        # git 仓库走 git ls-files：被 .gitignore 忽略的不进代码全集，已跟踪与未跟踪未忽略的都在。
        # （rev-parse 的输出曾带着结尾换行就传给 git -C，ls-files 必败后静默退回目录遍历，被忽略的构建产物全混了进来）
        ig = Path(tempfile.mkdtemp(prefix="kw-selftest-ignore-"))
        try:
            run(["git", "-C", str(ig), "init", "-q"])
            (ig / ".gitignore").write_text("ignored/\n*.env\n", encoding="utf-8")
            for rel in ("tracked/a.py", "fresh/b.py", "ignored/x.py", "secrets/.env"):
                (ig / rel).parent.mkdir(parents=True, exist_ok=True)
                (ig / rel).write_text("x = 1\n", encoding="utf-8")
            run(["git", "-C", str(ig), "add", ".gitignore", "tracked/a.py"])
            got, groot = repo_files(ig)
            ok(sorted(got) == [".gitignore", "fresh/b.py", "tracked/a.py"] and groot == ig.resolve(),
               "repo_files: git 仓库走 git ls-files——被 .gitignore 忽略的不进代码全集，已跟踪与未跟踪未忽略的都在（%s）" % sorted(got))
        finally:
            shutil.rmtree(str(ig), ignore_errors=True)
        # read_text 的截断告警只在默认上限上提醒，单位要写对（曾按整除取 MB，上限不到 1MB 时写成「超过 0MB」）。
        # 显式给了小上限的调用（认生成标记、认栈、看卡片抬头）本来就只要开头，文件比 8KB 长是常态，不是事——
        # 见文件就喊的话，真仓库 stack 空跑一次往 stderr 刷了 299 行
        from .util import read_text as _read_text
        cap = 4 * 1024 * 1024                                   # read_text 的默认上限；改了默认值这里要跟着改
        bigp = d / "big-source.txt"
        bigp.write_bytes(b"x" * (cap + 10))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            head = _read_text(bigp, cap=8192)
        ok(len(head) == 8192 and not err.getvalue(), "read_text: 显式只要开头的调用不喊截断——文件比上限长是常态")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            whole = _read_text(bigp)
        ok(len(whole) == cap and "超过 4MB，只按前 4MB 算" in err.getvalue() and "0MB" not in err.getvalue(),
           "read_text: 超过默认上限时提醒一次，单位写对（%s）" % err.getvalue().strip()[-60:])
        bigp.unlink()
        noisy = Path(tempfile.mkdtemp(prefix="kw-selftest-cap-"))
        try:
            run(["git", "-C", str(noisy), "init", "-q"])
            (noisy / "pkg").mkdir()
            (noisy / "pkg/package.json").write_text('{"dependencies": {"fastify": "^5"}}\n', encoding="utf-8")
            (noisy / "pkg/x.ts").write_text("// pad\n" * 3000 + 'import fastify from "fastify";\n', encoding="utf-8")   # 比 8KB 长
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = main(["stack", "--repo", str(noisy)])
            ok(rc == 0 and "ts-fastify" in out.getvalue() and not err.getvalue(),
               "stack: 读比 8KB 长的源文件的开头来认栈，不往 stderr 喊截断（%s）" % err.getvalue().strip()[:80])
        finally:
            shutil.rmtree(str(noisy), ignore_errors=True)
        reg = load_registry()
        found = detect_stacks(files, root, reg)
        ids = sorted(s["id"] for s in found)
        ok(ids == ["go-http", "java-spring", "proto", "python-fastapi", "rust-tauri", "sql-migration", "ts-express",
                   "ts-fastify", "ts-hono", "ts-koa", "ts-react", "ts-vue", "vue-uniapp"],
           "stack: 13 个栈全认出来（%s）" % "、".join(ids))
        ok(detect_host(root) == "none", "stack: 无远端时 host = none")
        # 托管方只看主机名：路径里的字样不算（github 上的仓库可以叫 gitee-mirror）；
        # 镜像域名在名字后面带一串数字（git@gitee199.com:…）也要认——只认「等于 key 的那一段」时它会掉成 other
        run(["git", "-C", str(d), "remote", "add", "origin", "git@gitee199.com:shiping5/step-by-step.git"])
        ok(detect_host(d) == "gitee", "stack: origin 是 git@gitee199.com:… 时 host = gitee（真跑 git remote get-url）")
        run(["git", "-C", str(d), "remote", "set-url", "origin", "git@github.com:acme/gitee-mirror.git"])
        ok(detect_host(d) == "github", "stack: 路径里带 gitee 字样、主机是 github 时 host = github")
        run(["git", "-C", str(d), "remote", "remove", "origin"])
        # 各种写法逐个过一遍（纯函数，不依赖 git）：路径里的字样、路径里的 @、端口、IPv6、本地路径、不带用户名的 scp 写法
        from .util import host_key
        cases = {"git@gitee199.com:shiping5/step-by-step.git": "gitee", "git@gitee.com:a/b.git": "gitee",
                 "git@github.com:acme/gitee-mirror.git": "github", "ssh://git@codeberg.org/x/y.git": "codeberg",
                 "https://gitlab.com/g/s.git": "gitlab", "https://user@bitbucket.org:443/t/r.git": "bitbucket",
                 "https://github.com/owner/repo@v1.git": "github", "git://github.com/o/r.git": "github",
                 "github.com:o/r.git": "github", "git@git.mycompany.com/x/y.git": "other",
                 "/home/u/github-mirror/repo.git": "other", "file:///home/u/gitlab-mirror/r.git": "other",
                 "https://[::1]:8080/github/x.git": "other", "": "none", None: "none"}
        wrong = {u: host_key(u) for u, want in cases.items() if host_key(u) != want}
        ok(not wrong, "stack: 托管方只看主机名——路径里的字样与路径里的 @ 都不算、带数字的镜像域名也认、"
                      "不带用户名的 scp 写法也取得到主机名（不对的：%s）"
           % ("" if not wrong else "、".join("%s → %s" % (u, got) for u, got in wrong.items())))
        mods = {m["path"]: m["stacks"] for m in detect_modules(files, found, root)}
        ok(mods.get("app") == ["rust-tauri"] and mods.get("svc") == ["java-spring"] and "tools" not in " ".join(mods)
           and mods.get("ui") == ["ts-react"] and mods.get("admin") == ["ts-vue"],
           "stack: src-tauri 归到上一层模块；React、Vue 模块各认各的栈")
        mlist = detect_modules(files, found, root)
        counts = {m["path"]: m["files"] for m in mlist}
        ok(counts["mini"] == 6 and counts["mini/src/uni_modules/uni-badge"] == 2 and counts["app"] == 4
           and sum(counts.values()) == len([f for f in files if module_of(f, mlist) in counts]),
           "stack: 模块的文件数各算各的（%s）" % counts)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["stack", "--repo", str(d), "--write"])
            cfg = json.loads((d / CONFIG_NAME).read_text(encoding="utf-8"))
        ok(rc == 0 and cfg["stacks"] == ids and cfg["host"] == "none", "stack --write: 配置落盘")
        ok("vue" in buf.getvalue() and "tsx" in buf.getvalue(), "stack: 模块表的主要语言列有值")
        ok("svc/build/**" in cfg["ignore_globs"] and "**/build/**" not in cfg["ignore_globs"],
           "stack: 只有 Gradle 模块的 build/ 算产物目录，前端的 build/ 不算")
        ok("未识别的模块 3 个" in buf.getvalue() and "1 个只有 TS/JS（bot）" in buf.getvalue()
           and "1 个没有代码文件（internal/tsconfig）" in buf.getvalue()
           and "1 个带页面文件或别的语言（misc）" in buf.getvalue(),
           "stack: 未识别的模块按形态分——只有 TS/JS 的、没有代码的、要读代码的")
        cfgmods = {m["path"]: m["stacks"] for m in cfg["modules"]}
        ok("**/uni_modules/**" in cfg["ignore_globs"] and "按栈的约定忽略" in buf.getvalue()
           and cfgmods.get("mini") == ["ts-vue", "vue-uniapp"] and not [p for p in cfgmods if "/uni_modules/" in p]
           and cfgmods.get("umi/src/widgets") == ["ts-react"] and cfgmods.get("py/libs/helpers") == ["python-fastapi"]
           and cfgmods.get("edge") == ["ts-hono"] and cfgmods.get("gateway") == ["ts-express", "ts-koa"]
           and cfgmods.get("inherited") == ["ts-express"],
           "stack: 栈自带的忽略约定（uni_modules）进提议，被忽略的目录不算模块")
        cfg["tiers"] = [{"id": "frontend", "display": "前端", "match": ["app", "app/**"]},
                        {"id": "backend", "display": "后端", "match": ["*"]}]
        write_if_changed(d / CONFIG_NAME, stable_json(cfg))
        caps = Path(tempfile.mkdtemp(prefix="kw-selftest-caps-"))
        try:                                   # 清单证据不截断：大仓库里清单文件有几百个，靠后的模块也要认出来
            for i in range(65):
                (caps / ("m%02d" % i)).mkdir()
                (caps / ("m%02d" % i) / "package.json").write_text(
                    '{"name": "m%d"%s}\n' % (i, ', "dependencies": {"fastify": "^5"}' if i == 64 else ""), encoding="utf-8")
            cfiles, croot = repo_files(caps)
            ok(any(e["file"] == "m64/package.json" for s_ in detect_stacks(cfiles, croot, load_registry())
                   if s_["id"] == "ts-fastify" for e in s_["evidence"]), "stack: 第 65 个清单文件也看（证据不截断）")
        finally:
            shutil.rmtree(str(caps), ignore_errors=True)
        # glob
        ok(matches("a/infrastructure/x/Y.java", ["**/infrastructure/**"]) and not matches("a/infrastructure.java", ["**/infrastructure/**"])
           and matches("x/gen/a.pb.go", ["*.pb.go"]), "glob: ** 与按文件名匹配")
        # extra_entries（wiki.json 里用户点名的入口）的形状
        errs = []
        for bad in ("nope", {"glob": "misc/**", "file": "misc/hook.go"}, {"glob": "misc/**"},
                    {"glob": "misc/**", "kind": "Http"}, {"file": "nope/X.java", "kind": "x"},
                    {"glob": [""], "kind": "x"}, {"file": "misc/hook.go", "kind": "x", "trigger": ""}):
            try:
                _extras({"extra_entries": [bad]}, files)
                errs.append("(没报错)")
            except KwError as e:
                errs.append(str(e))
        ok(len(errs) == 7 and all("extra_entries" in e and "没报错" not in e for e in errs),
           "extra_entries: 不是对象、glob 与 file 同写、缺 kind、kind 大写、file 不在代码全集、空 glob、空 trigger——各报一句话（%s）" % errs)
        ok(_extras({"extra_entries": [{"glob": "misc/*.go", "kind": "http_route"},
                                      {"file": "bot/src/server.ts", "kind": "cli", "symbol": "main"}]}, files)
           == [({"glob": "misc/*.go", "kind": "http_route"}, ["misc/hook.go"]),
               ({"file": "bot/src/server.ts", "kind": "cli", "symbol": "main"}, ["bot/src/server.ts"])],
           "extra_entries: glob 展开排序、file 原样；空命中不报（glob 留给将来的文件）")
        ok(_extras({}, files) == [], "extra_entries: 没写就当没有")
        fset = set(files)
        ok(resolve_import("@/views/SettingsView.vue", "admin/src/router/index.ts", fset, root) == "admin/src/views/SettingsView.vue"
           and resolve_import("../views/SettingsView.vue", "admin/src/router/index.ts", fset, root) == "admin/src/views/SettingsView.vue"
           and resolve_import("@/lib/util", "web/src/routes/ping.ts", fset, root) == "web/src/lib/util.ts"
           and resolve_import("@/nope", "web/src/routes/ping.ts", fset, root) is None
           and resolve_import("@/lib/util.ts", "src/router/index.ts", {"package.json", "src/lib/util.ts"}, root) == "src/lib/util.ts",
           "routes: 导入串解析认 tsconfig 的别名、所在包的 src/、相对路径")

        # ---- 没有索引：走兜底正则
        groups, suspects, skipped = scan_entries(root, files, cfg, load_registry(ids), None)
        got = {}
        for g in groups:
            for e in g["entries"]:
                got[(g["stack"], e["kind"])] = got.get((g["stack"], e["kind"]), 0) + 1
        ok(all(k in got for k in (("java-spring", "http_route"), ("ts-fastify", "http_route"), ("rust-tauri", "ipc_command"),
                                   ("python-fastapi", "http_route"), ("proto", "proto_service"), ("sql-migration", "migration"),
                                   ("ts-react", "page_route"), ("ts-vue", "page_route"), ("ts-vue", "page_file"),
                                   ("vue-uniapp", "page_route"))),
           "entries(兜底正则): 没有索引也扫得出入口（%s）" % sorted(got))
        ok(all(e["source"] in ("regex", "file", "table") for g in groups for e in g["entries"]),
           "entries(兜底正则): 来源都标成 regex/file/table")
        umi = sorted((g["stack"], e["trigger"], e["source"]) for g in groups for e in g["entries"] if g["module"].startswith("umi"))
        ok(umi == [("ts-react", "/user/login", "table"), ("ts-react", "/w", "table"), ("ts-react", "/welcome", "table")],
           "entries(兜底正则): umi 的路由表——字符串组件、routes 嵌套、redirect 不算；没声明依赖的包继承上层的栈（%s）" % umi)
        imp = {e["trigger"]: e.get("imports") for g in groups for e in g["entries"] if g["module"].startswith("umi") and e["source"] == "table"}
        ok(imp.get("/user/login") == ["umi/src/pages/user/components/Form.tsx"],
           "entries(兜底正则): 路由指向的页面文件索引里没有根节点时，按导入串给出直接依赖（%s）" % imp)
        ok(any(e["trigger"] == "GET /helper" for g in groups for e in g["entries"]),
           "entries(兜底正则): 依赖声明在上层的子包，入口照样记到上层的栈名下")
        rep = [e for g in groups for e in g["entries"] if e["file"].endswith("views/ReportsView.vue")][0]
        ok(rep.get("imports") == ["admin/src/composables/useStats.ts"],
           "entries(兜底正则): 索引没解析的页面文件，按导入串给出直接依赖（%s）" % rep.get("imports"))
        ok(not any(e["file"].endswith("lib/util.ts") for g in groups for e in g["entries"]),
           "entries(兜底正则): map.get/headers.get 与注释里的示例不算路由")
        ok(all(g.get("tier") in ("frontend", "backend") for g in groups), "tiers: 每组都归了档（app→frontend，其余→backend 兜底）")
        page = lambda i, g: {"id": i, "group": g, "group_name": g.rsplit("/", 1)[-1], "module": ".", "entries": []}   # noqa: E731
        prop = propose_registry([page("a", "src/views/ai/asr/index/index.vue"), page("b", "src/views/ai/chat/index/index.vue"),
                                 page("c", "src/views/system/user/index.vue"), page("d", "src/views/system/role/index.vue"),
                                 page("e", "src/components/Commands.vue"), page("f", "src/views/x/index.vue"),
                                 page("g", "src/pages/x/index.vue"), page("h", "apps/web-antd/src/views/crm/product/index.vue"),
                                 page("i", "apps/web-ele/src/views/crm/product/index.vue"),
                                 page("j", "apps/web-antd/src/views/crm/receivable/index.vue"),
                                 page("k", "x/demo/PingController.java"), page("l", "x/demo/DemoSeataAccountRpcController.java"),
                                 page("m", "x/demo/HTTPServer.java")], {})
        ok([f["id"] for f in prop["features"]] == ["asr-index-index", "chat-index-index", "user-index", "role-index", "commands",
                                                   "views-x-index", "pages-x-index", "web-antd-crm-product-index",
                                                   "web-ele-crm-product-index", "receivable-index",
                                                   "ping-controller", "demo-seata-account-rpc-controller", "http-server"],
           "cards: 默认提议的功能 id 不重名、不带通用目录名、类名转 kebab-case（%s）" % [f["id"] for f in prop["features"]])

        if with_index:
            r = run(["codegraph", "init", "-y", str(d)], timeout=300)
            try:
                graph = open_graph(root) if r is not None else None
            except IndexUnavailable:
                graph = None
            ok(graph is not None, "index: 夹具仓建起了 CodeGraph 索引")
            if graph is not None:
                def locked(self):                 # codegraph sync 正写库时，读方在 _load 的查询上撞到 database is locked
                    raise sqlite3.OperationalError("database is locked")
                real_load, guarded = Graph._load, ""
                Graph._load = locked
                try:
                    open_graph(root)
                except IndexUnavailable as e:
                    guarded = str(e)
                finally:
                    Graph._load = real_load
                ok("database is locked" in guarded,
                   "codegraph: 读索引途中出错也归成 IndexUnavailable——兜底正则与一句话诊断才接得上，不给裸堆栈")
                groups, suspects, skipped = scan_entries(root, files, cfg, load_registry(ids), graph)
                got = {}
                for g in groups:
                    for e in g["entries"]:
                        got[(g["stack"], e["kind"])] = got.get((g["stack"], e["kind"]), 0) + 1
                ok(("java-spring", "http_route") in got and ("ts-fastify", "http_route") in got
                   and ("rust-tauri", "ipc_command") in got and ("python-fastapi", "http_route") in got,
                   "entries(索引): 路由与 command 从索引取到（%s）" % sorted(got))
                ctrl = [g for g in groups if g["file"].endswith("PingController.java")]
                ok(len(ctrl) == 1 and ctrl[0]["group"].endswith("::PingController")
                   and any(e["handler"].endswith("::ping") for e in ctrl[0]["entries"]), "entries: Java 路由归到所属类")
                gs = [g for g in groups if g["stack"] == "java-spring" and g["file"].endswith("DemoGrpcService.java")]
                ok(len(gs) == 1 and [e["trigger"] for e in gs[0]["entries"]] == ["grpc Demo.rpc"],
                   "entries: gRPC 只列覆写 ImplBase 的 RPC，不列私有辅助方法（%s）"
                   % [e["trigger"] for e in gs[0]["entries"]] if gs else "没扫到")
                ok(any(e["source"] == "codegraph:route" for g in groups for e in g["entries"] if g["stack"] == "java-spring")
                   and any(e["source"] == "codegraph:decorator" for g in groups for e in g["entries"] if g["stack"] == "rust-tauri"),
                   "entries: 来源标成 codegraph（索引漏的会标 regex）")
                ipc = [e["trigger"] for g in groups for e in g["entries"] if e["kind"] == "ipc_command"]
                ok(ipc and all(re.match(r"tauri::command \w+$", t) for t in ipc),
                   "entries: ipc_command 的 trigger 带命令名（%s…）" % ipc[:2])
                by = {(g["stack"], e["trigger"]): e["handler"] for g in groups for e in g["entries"]}
                ok(by.get(("ts-vue", "/")) == "admin/src/views/DashboardView.vue"
                   and by.get(("ts-vue", "/settings")) == "admin/src/views/SettingsView.vue"
                   and by.get(("ts-vue", "/account/profile")) == "admin/src/views/ProfileView.vue"
                   and by.get(("ts-vue", "https://example.com/docs")) == "admin/src/views/DashboardView.vue"
                   and by.get(("ts-react", "/settings")) == "ui/src/pages/SettingsPage.tsx"
                   and by.get(("ts-react", "/cart")) == "shop/app/cart/page.tsx"
                   and by.get(("ts-react", "GET /cart")) == "shop/app/cart/route.ts"
                   and by.get(("ts-vue", "/about")) == "portal/pages/about.vue"
                   and by.get(("vue-uniapp", "/pages-order/list")) == "mini/src/pages-order/list.vue"
                   and by.get(("ts-fastify", "GET /stats")) == "stats"
                   and ("ts-fastify", "/") not in by and ("ts-fastify", "GET /cart") not in by
                   and not [k for k in by if k[0] in ("ts-react", "ts-vue") and k[1] == "GET /ping"],
                   "entries: 页面路由按页面文件登记（路由表、别名、嵌套、文件路由、pages.json）；同用 TS 的栈靠模块分开（%s）"
                   % sorted(by))
                fb = [e for g in groups for e in g["entries"] if e["file"].endswith("admin/src/routes.ts")]
                ok(len(fb) == 1 and fb[0]["trigger"] == "/fallback"
                   and not [s for s in suspects if s["file"].endswith("router/index.js")],
                   "entries: 对象不在数组里的路由靠兜底正则补上，守卫里 next({ path }) 的跳转目标不算；"
                   "只有 createRouter/history 的文件不算疑似漏识别（%s）" % suspects)
                ok(by.get(("ts-vue", "/ssr")) == "ssr/src/views/Home.vue" and by.get(("ts-fastify", "/ssr")) is None
                   and by.get(("ts-fastify", "GET /api/ping")) != "" and by.get(("ts-vue", "GET /api/ping")) is None
                   and ("ts-vue", "ALL /api/any") not in by and ("ts-fastify", "ALL /api/any") in by,
                   "entries: 同一个包里混着 Fastify 与 Vue Router 时按内容分——谁的路由表或兜底正则对得上那一行就归谁（%s）"
                   % sorted(k for k in by if k[0] in ("ts-fastify", "ts-vue")))
                umi = {(g["stack"], e["trigger"]): e["handler"] for g in groups for e in g["entries"] if g["module"] == "umi"}
                ok(umi.get(("ts-react", "/welcome")) == "umi/src/pages/Welcome/index.tsx"
                   and umi.get(("ts-react", "/user/login")) == "umi/src/pages/user/login.tsx",
                   "entries: umi 的字符串组件按 component_base 找到页面文件（%s）" % sorted(umi))
                hook = next(i + 1 for i, ln in enumerate((d / "bot/src/index.ts").read_text(encoding="utf-8").split("\n"))
                            if "app.all(" in ln)
                hook2 = next(i + 1 for i, ln in enumerate((d / "bot/src/server.ts").read_text(encoding="utf-8").split("\n"))
                             if "router.get(" in ln)
                hook3 = next(i + 1 for i, ln in enumerate((d / "misc/hook.go").read_text(encoding="utf-8").split("\n"))
                             if "HandleFunc(" in ln)
                ok(not [g for g in groups if g["module"] == "bot"]
                   and sorted((x["file"], x["line"]) for x in suspects if x.get("why"))
                   == [("bot/src/index.ts", hook), ("bot/src/server.ts", hook2), ("misc/hook.go", hook3)],
                   "entries: 没登记的框架的接口不被任何栈认领，随疑似漏识别点名、不悄悄消失（%s）"
                   % [x for x in suspects if x.get("why")])
                # ---- wiki.json 里用户点名的入口（extra_entries）：重扫后它们就是普通入口
                cfg["extra_entries"] = [{"glob": "misc/hook.go", "kind": "http_route", "symbol": "Hook"},
                                        {"file": "bot/src/server.ts", "kind": "http_route", "trigger": "GET /bot/items"}]
                write_if_changed(d / CONFIG_NAME, stable_json(cfg))
                groups, suspects, skipped = scan_entries(root, files, cfg, load_registry(ids), graph)
                mg = {g["group"]: g for g in groups if g["stack"] == "manual"}
                ok(sorted(mg) == ["bot/src/server.ts", "misc/hook.go"],
                   "extra_entries: 用户点名的入口各成一组（%s）" % sorted(mg))
                hk = next(e for g in groups if g["stack"] == "manual" for e in g["entries"] if e["handler"])
                ok(hk["file"] == "misc/hook.go" and hk["handler"].rsplit("::", 1)[-1] == "Hook" and hk["has_doc"]
                   and hk["signature"] and hk["source"] == "manual",
                   "extra_entries: 写了 symbol 且索引里找得到 → 挂上处理函数（签名、说明齐全）（%s）" % hk["handler"])
                bl = next(e for g in groups if g["stack"] == "manual" for e in g["entries"] if not e["handler"])
                ok(bl["trigger"] == "GET /bot/items" and bl["file"] == "bot/src/server.ts" and bl["line"] == 1,
                   "extra_entries: 只写 file → 按整文件登记（%s）" % bl["trigger"])
                ok(all(g["tier"] == "backend" for g in mg.values())
                   and mg["misc/hook.go"]["page"].endswith("/misc/hook.md")
                   and mg["bot/src/server.ts"]["page"].endswith("/bot/src.server.md"),
                   "extra_entries: 模块、档、索引页路径照常归位（页面名不带源扩展名）（%s）" % sorted(g["page"] for g in mg.values()))
                ok(sorted((s["file"], s["line"]) for s in suspects if s.get("why")) == [("bot/src/index.ts", hook)],
                   "extra_entries: 点过名的文件退出疑似漏识别，没点名的照旧点名（%s）" % [s for s in suspects if s.get("why")])
                ok(("ts-hono", "GET /api/hello") in by and ("ts-hono", "GET /api/v2") in by
                   and ("ts-fastify", "GET /api/hello") not in by,
                   "entries: Hono 的接口——索引给的接收者认得的那条，加上只扫导入文件的兜底正则补的（%s）"
                   % sorted(k for k in by if k[0] == "ts-hono"))
                ok(("ts-express", "GET /inherited/items") in by,
                   "entries: 清单里没写框架、代码里导入了的模块，按导入认栈并记下入口")
                ok(("ts-express", "GET /g/users") in by and ("ts-koa", "GET /k/items") in by
                   and ("ts-koa", "GET /g/users") not in by and ("ts-express", "GET /k/items") not in by
                   and not [e for g in groups for e in g["entries"] if e["file"].endswith("gateway/src/client.js")],
                   "entries: 同一个包里的 Express 与 Koa 按文件导入的框架分开；没导入框架的文件里 .get(\"/…\") 不算路由")
                router_es = [e for g in groups for e in g["entries"] if g["file"].endswith("admin/src/router/index.ts")]
                ok(len(router_es) == 5 and all(e["source"] != "regex" for e in router_es),
                   "entries: 索引已经给出的路由，兜底正则在同一行再命中也不重复记（子路由的相对路径对不上完整路径）（%d 条）" % len(router_es))
                pf = sorted(e["file"] for g in groups for e in g["entries"] if e["kind"] == "page_file")
                ok(pf == ["admin/src/views/ReportsView.vue", "admin/src/views/build/index.vue"],
                   "entries: 没被路由引用的页面组件按文件登记，表单与子组件不算；目录叫 build 的页面不算产物（%s）" % pf)
                doc = {"kw_version": KW_VERSION, "index": "codegraph", "groups": groups}
                write_if_changed(d / ENTRIES_NAME, stable_json(doc))
                dd = diff_entries(doc, doc)
                ok(not any(dd[k] for k in ("added", "removed", "changed", "moved")), "diff: 自己和自己比没有变化")
                ctx = {"openapi": openapi_index(root, files), "proto": proto_rpc_index(root, files),
                       "pages": {g["id"]: g for g in groups},
                       "by_handler": {g["id"]: {"handler_ids": {e["handler_id"] for e in g["entries"] if e["handler_id"]}} for g in groups}}
                ok(("GET", "/ping") in ctx["openapi"] and ("DemoService", "ping") in ctx["proto"], "contracts: OpenAPI 与 proto 索引建起来了")
                texts = {g["id"]: build_page(root, g, graph, cfg, ctx) for g in groups}
                for g in groups:
                    write_if_changed(d / g["page"], texts[g["id"]])
                jpage = [g for g in groups if g["file"].endswith("PingController.java")][0]
                tj = texts[jpage["id"]]
                ghost = dict(jpage, entries=[dict(jpage["entries"][0], handler_id="gone", has_doc=True)])
                ok("- `PingController::ping`：回 pong。" not in build_page(root, ghost, graph, cfg, ctx),
                   "pages: 索引重建后对不上的节点不列说明，也不崩")
                ok("| `GET /ping` |" in tj and "`pong`" in tj and "PingService.java" in tj, "pages: Java 索引页有入口清单与调用链")
                ok("PingControllerTest.java" in tj, "pages: 认出调用边能到达的测试")
                ok("OpenAPI `ping`" in tj, "pages: 对上 OpenAPI operation")
                ok("- `PingController::ping`：回 pong。" in tj, "pages: 入口上的现有说明列出短的中文注释")
                ok(first_para("订单页。") == "订单页。" and not first_para("─── 订单 ───") and not first_para("TODO"),
                   "first_para: 中文短说明保留，分隔线与 TODO 仍算没说明")
                vpage = [g for g in groups if g["stack"] == "ts-vue"][0]
                ok("### `/` → `admin/src/views/DashboardView.vue`" in texts[vpage["id"]] and "useStats.ts" in texts[vpage["id"]],
                   "pages: Vue 索引页有从页面组件出发的调用链")
                vtxt = texts[vpage["id"]]
                ok("| `/` | `仪表盘` | `admin/src/views/DashboardView.vue` |" in vtxt
                   and any(ln.startswith("| `/settings` |") and "admin/src/views/SettingsView.vue" in ln for ln in vtxt.split("\n")),
                   "pages: 入口清单带路由自带的标题；懒加载的页面也认到页面文件")
                ok(boundary_tags(type("N", (), {"path": "a/Comp.vue", "name": "emit"})()) == []
                   and boundary_tags(type("N", (), {"path": "a/bus.ts", "name": "emit"})()) == ["消息/事件"],
                   "pages: 组件的 emit 不算消息边界，事件总线的 emit 仍算")
                ok(not check_links(root, ["knowledge"]), "pages: 索引页里的链接全是相对的且目标存在")
                ok(any("%28group%29/info/page.tsx" in t for t in texts.values()),
                   "pages: 路径里的括号、空格在链接里转义（Next 的路由分组目录）")
                mt, mb = texts[mg["misc/hook.go"]["id"]], texts[mg["bot/src/server.ts"]["id"]]
                ok("### `Hook` →" in mt and "## 调用链" in mt and "`http_route` 是文件/契约型入口" in mb,
                   "pages: 用户点名的入口照常出索引页——symbol 条带调用链，file 条标注文件型入口")

                out, stats = build_template(root, files, cfg, graph, groups, load_registry(ids))
                out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
                got = {(r["module"], r["id"]): out[r["output"]] for r in stats["roles"]}
                stack_of = {(r["module"], r["id"]): r["stack"] for r in stats["roles"]}
                sk = got[("svc", "config")]
                ok("BIZ_WIRE" not in sk and "class WebConfig" in sk and "TODO(实现)" in sk and "同类 1 个" in sk,
                   "template: 角色模板里代表文件的函数体换成了 TODO")
                ok(not any("WebConfigTest.java" in k or "/src/test/" in k for k in got.values()), "template: 测试不进角色模板")
                ex = got[("svc", "controller")]
                ok('ping()' in ex and "BIZ_CONTROLLER" not in ex and "BIZ_HELPER" not in ex and "@GetMapping 1" in ex
                   and "@RestController 1/1" in ex, "template: Java 的 Controller 模板留注解与签名，文件头是同类的共识")
                ex = got[("svc", "grpc")]
                ok("rpc(" in ex and "BIZ_GRPC" not in ex, "template: gRPC 服务按「继承 ImplBase」认角色，去掉函数体")
                ex = got[("svc", "service")]
                ok("class VersionService" in ex and 'return "v1"' not in ex and "@Transactional 1" in ex and "@Service 2/2" in ex
                   and "demo/api/PingService.java" in ex,
                   "template: 同类 2 个——有注释的当代表，另一个列在文件末尾")
                ok('app.get("/ping"' in got[("web", "route")] and "BIZ_ROUTE" not in got[("web", "route")],
                   "template: TS 路由文件留路由注册、去回调体")
                ok('mux.HandleFunc("GET /healthz"' in got[("api", "transport")] and "BIZ_GO" not in got[("api", "transport")],
                   "template: Go 的路由装配留路由表")
                vue = [k for k in got if stack_of[k] == "ts-vue"]
                ok(vue and all("BIZ_" not in got[k] for k in vue), "template: Vue 的 %d 份角色模板都没有业务代码" % len(vue))
                rtext, _ = skeletonize(root, "admin/src/router/index.ts", graph, "ts", {"notes": {}, "reach": {}, "usable": set(files)})
                ok('{ path: "/", name: "Dashboard"' in rtext and "component: DashboardView" in rtext,
                   "template: Vue 路由表骨架留路由")
                pages = [k for k in got if k[1] == "page"]
                ok(pages and any("<!-- TODO(实现)" in got[k] for k in pages), "template: .vue 页面的角色模板把 template / style 折成一行")
                ok("DashboardView.vue" in got[("admin", "page")] and ("admin", "router") in got
                   and not any("views/DashboardView.vue" in f for _, _, fs in unroled_rows(stats["unroled"]) for f in fs),
                   "template: 路由挂上的页面组件归「页面」角色、路由表归「路由表」角色——入口种类记在处理函数所在的文件上，不是路由表上")
                vctx = {"notes": {}, "reach": {}, "usable": set(files)}
                vtext, vst = skeletonize(root, "admin/src/views/DashboardView.vue", graph, "vue", vctx)
                ok("BIZ_" not in vtext and "<!-- TODO(实现)" in vtext and vst["unresolved"] == [],
                   "skeleton(.vue): 真实索引下的单文件组件骨架没有业务代码")
                rg = [g for g in groups if g["file"].endswith("views/ReportsView.vue")]
                g2 = dict(rg[0], entries=[dict(x, handler="", handler_id="", signature="", imports=["admin/src/composables/useStats.ts"])
                                         for x in rg[0]["entries"][:1]])
                ok("## 直接依赖（索引没解析出处理函数，按导入串找的）" in build_page(root, g2, graph, cfg, ctx),
                   "pages: 索引没解析出处理函数的入口，索引页列出按导入串找的直接依赖")
                ups, _ = upstream(root, files, cfg, graph, ["useStats"], set(), cap=60)
                ok(any(f.endswith("views/DashboardView.vue") for f, *_ in ups["useStats"]), "upstream: .vue 文件也进上游调用点")
                _, uts = upstream(root, files, cfg, graph, ["pong"], set(), cap=60)
                ok(uts.get("pong", {}).get("svc/src/test/java/demo/api/PingControllerTest.java") == 1,
                   "upstream: 入口名在测试文件里的出处另算一类线索，brief 的「测试里另有」才出得来（%s）" % uts)
                react = [k for k in got if stack_of[k] == "ts-react"]
                ok(("ui", "page") in got and ("ui", "hook") in got and ("ui", "api") in got and all("BIZ_" not in got[k] for k in react),
                   "template: React 的页面、hook、接口客户端各成角色，没有业务代码")
                rd = out[TEMPLATE_DIR + "/README.md"]
                ok("| svc | Controller | 1 |" in rd and "没归角色的文件" in rd and "svc/src/main/java/demo/model/Version.java" in rd,
                   "template: README 第一张表是模块 × 角色，没人认的文件点名（顶层 record）")
                ok(not any(k.startswith((TEMPLATE_DIR + "/infra/", TEMPLATE_DIR + "/entries/")) for k in out)
                   and not any("BIZ_" in v for k, v in out.items() if k.endswith(SKEL_SUFFIX)), "template: 只出 roles/，所有模板里都没有业务代码")
                unparsed, negations = indexer_skipped(files, cfg, graph)
                ok("admin/src/views/build/index.vue" in unparsed and "!**/src/views/build/" in negations
                   and not [f for f in unparsed if "/build/" not in f and "/vendor/" not in f],
                   "entries: 索引器因为目录名默认忽略而没解析的源文件被点名，并给出 .gitignore 取反行（%s）" % negations)
                ok(stats["unresolved"] == [], "template: 没有去不掉的函数体")
                out2, _ = build_template(root, files, cfg, graph, groups, load_registry(ids))
                ok(out2 == {k: v for k, v in out.items() if k.endswith(SKEL_SUFFIX)}, "template: 两遍输出一致")
                cfg2 = dict(cfg, roles=[{"id": "hookfile", "stack": "go-http", "match": [{"glob": "misc/hook.go"}]}])
                out3, stats3 = build_template(root, files, cfg2, graph, groups, load_registry(ids))
                got3 = {(r["module"], r["id"]): out3[r["output"]] for r in stats3["roles"]}
                ok(("misc", "hookfile") in got3 and "func Hook" in got3[("misc", "hookfile")]
                   and "BIZ_MISC_HOOK" not in got3[("misc", "hookfile")] and stats3["unresolved"] == [],
                   "template: wiki.json 里纯 glob 的角色认领了没认出栈的模块里的文件，出模板且无业务代码")
                cfg3 = dict(cfg, roles=[{"id": "pingfile", "stack": "java-spring",
                                         "match": [{"glob": "svc/src/main/java/demo/api/PingController.java"}]}])
                _, stats4 = build_template(root, files, cfg3, graph, groups, load_registry(ids))
                ok(stats4["overlap"] == {("svc", "pingfile"): [("svc/src/main/java/demo/api/PingController.java", "controller")]},
                   "template: 点名角色撞上现有角色 → 报告带出来等用户裁决，文件照归原角色（%s）" % stats4["overlap"])

                # ---- 带着写盘的完整流程 + 体检
                # 旧格式的产物（按文件复制的骨架）还列在旧 manifest 里：重跑后要被清掉
                (d / (TEMPLATE_DIR + "/infra/legacy")).mkdir(parents=True)
                (d / (TEMPLATE_DIR + "/infra/legacy/X.java.tmpl")).write_text("// 旧产物\n", encoding="utf-8")
                (d / (TEMPLATE_DIR + "/manifest.json")).write_text(
                    stable_json({"kw_version": KW_VERSION, "files": [TEMPLATE_DIR + "/infra/legacy/X.java.tmpl"]}), encoding="utf-8")
                for argv in (["entries", "--write"], ["pages", "--write"], ["template", "--write"]):
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = main(argv + ["--repo", str(d)])
                    ok(rc == 0, "%s --write: 退出码 0" % argv[0])
                # --write 必须真的落盘，不能只打报告（曾经因为提前 return 变成空操作）
                ok((d / (TEMPLATE_DIR + "/manifest.json")).exists() and (d / (TEMPLATE_DIR + "/README.md")).exists()
                   and (d / NOTES_NAME).exists() and (d / (TEMPLATE_DIR + "/roles/svc/controller.java.tmpl")).exists(),
                   "template --write: 产物真的落盘（manifest、README、NOTES.md、角色模板）")
                ok(not (d / (TEMPLATE_DIR + "/infra")).exists(), "template --write: 旧 manifest 里不再产出的骨架被清掉，空目录也清掉")
                ok((d / ENTRIES_NAME).exists() and len(list((d / ENTRIES_DIR).rglob("*.md"))) == len(groups),
                   "entries / pages --write: 索引与全部索引页落盘")
                ok(any(g["page"].startswith(ENTRIES_DIR + "/frontend/") for g in groups)
                   and any(g["page"].startswith(ENTRIES_DIR + "/backend/") for g in groups),
                   "tiers: 索引页落在 tier 子目录里")
                for argv in (["entries"], ["pages"], ["template"]):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        main(argv + ["--write", "--repo", str(d)])
                    again = buf.getvalue()
                    quiet = "无变化" in again if argv[0] == "entries" else "新写/改写 0" in again
                    ok(quiet and "已创建" not in again, "%s --write: 第二遍零改动（幂等）" % argv[0])
                # NOTES.md 真的会被读：生效区进模板，草稿区不进（曾经因解析顺序错，整份被跳过）
                (d / NOTES_NAME).write_text(
                    "# 补注\n\n## 生效区\n\n### svc::service\n- 什么时候用：一个角色一条说明\n\n"
                    "### svc/src/main/java/demo/infra/config/WebConfig.java::wire\n- 如何用：只在装配时调用\n\n"
                    "### svc/src/main/java/demo/api/PingService.java::pong\n- 如何用：同类其它文件上的补注\n\n"
                    "## 草稿区（LLM 写这里）\n\n"
                    "### svc/src/main/java/demo/infra/config/WebConfig.java::WebConfig\n- 什么时候用：草稿内容不该进模板\n",
                    encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    main(["template", "--repo", str(d), "--write"])
                skel = (d / (TEMPLATE_DIR + "/roles/svc/config.java.tmpl")).read_text(encoding="utf-8")
                svc = (d / (TEMPLATE_DIR + "/roles/svc/service.java.tmpl")).read_text(encoding="utf-8")
                ok("角色级 1 条，符号级 2 条，草稿区待审 1 条，对不上符号 0 条" in buf.getvalue()
                   and "如何用：只在装配时调用" in skel and "草稿内容不该进模板" not in skel + svc
                   and "[补注]（knowledge/template/NOTES.md 里的 svc::service）" in svc and "- 什么时候用：一个角色一条说明" in svc
                   and "同类其它文件上的补注 ───" in svc and "PingService.java::pong" in svc,
                   "template: 读 NOTES.md——角色级的进文件头、同类其它文件上的附在末尾、草稿区不进")
                notes_bytes = (d / NOTES_NAME).read_bytes()
                (d / NOTES_NAME).write_bytes(b"# \xce\xd2\n")                        # 补注被存成了 GBK
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = main(["template", "--repo", str(d)])
                ok(rc == 3 and "不是 UTF-8" in buf.getvalue(),
                   "template: NOTES.md 不是 UTF-8 时给一句话、退出码 3——模板体系里唯一的人写输入，不裸崩")
                (d / NOTES_NAME).write_bytes(notes_bytes)
                # 没归角色的目录真按文件数排。原来先按模块名排再截前 25 条，标题却写「文件多的在前」——
                # 模块名靠后的大目录（真实仓库里 Java 服务的分层目录，281 个文件）在确认点 ④ 一条都看不见
                rows = unroled_rows({"a": {"x": ["a/x/f1"], "y": ["a/y/f1", "a/y/f2"]}, "zz": {"p": ["zz/p/g1", "zz/p/g2", "zz/p/g3"]},
                                     "m": {"q": ["m/q/h1"]}})
                ok([r[:2] for r in rows] == [("zz", "p"), ("a", "y"), ("a", "x"), ("m", "q")],
                   "template: 没归角色的目录按文件数从多到少排，不先按模块名排")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["template", "--repo", str(d)])
                sect = buf.getvalue().split("还没归角色的目录", 1)[-1].split("\n\n", 1)[0]
                counts = [int(x) for x in re.findall(r"(?m)^\s*(\d+)\s{2}\S", sect)]
                ok(rc == 0 and counts and counts == sorted(counts, reverse=True),
                   "template: 空跑报告的「没归角色的目录」一节，文件数从多到少（%s）" % counts[:8])
                big = {"m%02d" % i: {"d%02d" % j: ["f%d" % k for k in range(1 + (i * 7 + j * 3) % 40)] for j in range(4)}
                       for i in range(12)}                         # 12 个模块 × 4 个目录，文件数 1–40 交错
                top = unroled_rows(big)[:25]
                kept = {(t[0], t[1]) for t in top}
                rest = [len(fs) for m, ds in big.items() for d, fs in ds.items() if (m, d) not in kept]
                ok(len(top) == 25 and all(len(a[2]) >= len(b[2]) for a, b in zip(top, top[1:]))
                   and len(top[-1][2]) >= max(rest),
                   "template: 截前 25 条时留下的确实是文件最多的 25 个目录——模块名排在后面的不吃亏")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["render", "--repo", str(d)])
                ok(rc == 0 and "新增" in buf.getvalue() and not (d / "openwiki/INSTRUCTIONS.md").exists(), "render: 默认只出 diff，不落盘")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    main(["render", "--repo", str(d), "--write", "--makefile"])
                with contextlib.redirect_stdout(buf):
                    main(["render", "--repo", str(d), "--write", "--makefile"])
                # openwiki/ 里此刻只有 render 写出的说明文件、一页叙事页都没有：不算叙事层已建，更不能说「没有过期页」
                rows4 = doctor(d)[0]
                buf4 = io.StringIO()
                with contextlib.redirect_stdout(buf4):
                    rc4 = main(["stale", "--repo", str(d)])
                ok(any(r[0] == "skip" and r[1] == "OpenWiki" and "还没有页面" in r[2] for r in rows4)
                   and not any(r[1] == "叙事层证据" for r in rows4) and rc4 == 0 and "还没有页面" in buf4.getvalue(),
                   "doctor / stale: openwiki/ 里只有说明文件时叙事层还没建——不说「没有过期页」")
                agents = (d / "AGENTS.md").read_text(encoding="utf-8")
                ok("# 原有说明" in agents and agents.index("# 原有说明") < agents.index(AGENTS_START) and AGENTS_END in agents,
                   "render: AGENTS.md 原内容在前、路由块在后")
                ok("新增 0，修改 0" in buf.getvalue(), "render: 第二遍零改动（幂等）")
                ok((d / "openwiki/INSTRUCTIONS.md").exists() and (d / ".openwikiignore").exists() and (d / "knowledge/README.md").exists()
                   and "knowledge-wiki:start" in (d / "Makefile").read_text(encoding="utf-8"), "render: 说明、忽略、索引、Makefile 目标都写了")
                # Makefile 是要提交的文件：KW 不能写成本机绝对路径（别人的机器上没有这条路）
                from .util import KW_HOME as _kw_home
                kw_line = next(l for l in (d / "Makefile").read_text(encoding="utf-8").split("\n") if l.startswith("KW ?="))
                kw_py = _kw_home / "scripts" / "kw.py"
                kw_want = ("$(HOME)/" + kw_py.relative_to(Path.home()).as_posix()
                           if str(kw_py).startswith(str(Path.home()) + os.sep) else kw_py.as_posix())
                ok(kw_line == "KW ?= " + kw_want and (kw_want.startswith("/") or str(Path.home()) not in kw_line),
                   "render: Makefile 里的 KW 在家目录下写成 $(HOME)/…——不把本机绝对路径写进要提交的文件（%s）" % kw_line)
                ok(".codegraph/" in (d / ".gitignore").read_text(encoding="utf-8") and "graphify-out/" in (d / ".gitignore").read_text(encoding="utf-8"),
                   "render: .gitignore 补了本地索引")
                ok("@AGENTS.md" in (d / "CLAUDE.md").read_text(encoding="utf-8"), "render: CLAUDE.md 指到 AGENTS.md")

                # ---- 接线不动原文件的行尾；标记被手改坏了就报错；.gitignore 里等价的写法不重复追加
                crlf = ("# 原有说明\r\n\r\n" + AGENTS_START + "\r\n旧块\r\n" + AGENTS_END + "\r\n").encode("utf-8")
                (d / "AGENTS.md").write_bytes(crlf)
                (d / ".gitignore").write_bytes(b"/.codegraph/\n/graphify-out/\n")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["render", "--repo", str(d), "--write"])
                raw = (d / "AGENTS.md").read_bytes()
                ok(rc == 0 and raw.startswith("# 原有说明\r\n\r\n".encode("utf-8")) and "旧块".encode("utf-8") not in raw
                   and raw.count(AGENTS_START.encode("utf-8")) == 1 and raw.count(b"\n") == raw.count(b"\r\n")
                   and (d / ".gitignore").read_bytes() == b"/.codegraph/\n/graphify-out/\n",
                   "render: 只动标记块、保住原文件的 CRLF；.gitignore 里带开头斜杠的等价写法算已有，不重复追加")
                broken = ("# 原有说明\r\n\r\n" + AGENTS_START + "\r\n半截\r\n").encode("utf-8")
                (d / "AGENTS.md").write_bytes(broken)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = main(["render", "--repo", str(d), "--write"])
                ok(rc == 3 and "手改坏了" in buf.getvalue() and (d / "AGENTS.md").read_bytes() == broken,
                   "render: 有 start 没 end 的标记不追加第二份、不拼出重复段——报错让人先修标记")
                ok(any(r[0] == "fail" and r[1] == "AGENTS.md 路由块" and "end 标记" in r[2] for r in doctor(d)[0]),
                   "doctor: 有 start 没 end 的路由块算失败——render 会拒绝写入，体检不能报 ok、再开一张兑现不了的药方")
                (d / "AGENTS.md").write_bytes(crlf)
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["render", "--repo", str(d), "--write"])
                ok(any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(d)[0])
                   and any(r[0] == "fail" and r[1] == "仓库根" for r in doctor(d, at=d / "sub")[0])
                   and gitignored(d, ".codegraph/") and gitignored(d, "graphify-out/"),
                   "doctor: 查 CLAUDE.md 的指针；不在 git 仓库根时报失败；.gitignore 的等价写法算已忽略")
                # ---- 体检提醒缺指针，render 就得补得上；接线文件不是 UTF-8 时两边说法一致；标记原文出现在 start 之前不算坏
                cm_text = (d / "CLAUDE.md").read_text(encoding="utf-8")
                (d / "CLAUDE.md").write_text(cm_text.replace("@AGENTS.md\n", ""), encoding="utf-8")     # 标记还在、指针行被手删
                ok(any(r[0] == "warn" and r[1] == "CLAUDE.md 指针" for r in doctor(d)[0]), "doctor: CLAUDE.md 的指针行被手删了要提醒")
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main(["render", "--repo", str(d), "--write"])
                fixed = (d / "CLAUDE.md").read_text(encoding="utf-8")
                ok(rc == 0 and fixed.count("@AGENTS.md") == 1 and fixed.count("## 知识库入口") == 1
                   and fixed.count("<!-- knowledge-wiki:claude -->") == 1
                   and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(d)[0]),
                   "render: 体检提醒了缺指针，render --write 就得补得上——标记在、指针缺的只补那一行，不再追加一节")
                (d / "CLAUDE.md").write_text("# 项目\n\n```\n<!-- knowledge-wiki:claude -->\n```\n", encoding="utf-8")   # 标记只在围栏里当示例
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main(["render", "--repo", str(d), "--write"])
                fixed = (d / "CLAUDE.md").read_text(encoding="utf-8")
                ok(rc == 0 and "```\n<!-- knowledge-wiki:claude -->\n```" in fixed and fixed.rstrip().endswith("@AGENTS.md")
                   and fixed.count("## 知识库入口") == 1 and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(d)[0]),
                   "render: 标记只在 ``` 围栏里当示例的，指针不往围栏里插——在文末追加一节；体检也不把围栏里的那一行当成指针")
                (d / "CLAUDE.md").write_text(cm_text, encoding="utf-8")
                ow_bytes = (d / "openwiki/INSTRUCTIONS.md").read_bytes()
                (d / "openwiki/INSTRUCTIONS.md").write_bytes(b"# caf\xe9\n")                             # 归用户维护的文件转存成了 GBK
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc = main(["render", "--repo", str(d)])
                ok(rc == 0, "render: 不归我们动的文件（建过一次就归用户）读不了也不拦——连只看 diff 都不该被它中止")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc = main(["render", "--repo", str(d), "--write"])
                ok(rc == 0 and (d / "openwiki/INSTRUCTIONS.md").read_bytes() == b"# caf\xe9\n",
                   "render: 存成了 GBK 的 OpenWiki 说明——抬头读不出就归用户，--write 也不覆盖它")
                (d / "openwiki/INSTRUCTIONS.md").write_bytes(ow_bytes)

                # ---- 抬头还是 kw 写的生成物跟着配置走；用户改了抬头才归用户
                cfg_text = (d / CONFIG_NAME).read_text(encoding="utf-8")
                cfgd = json.loads(cfg_text)
                cfgd["ignore_globs"] = sorted(set(cfgd.get("ignore_globs", [])) | {"legacy/**"})
                write_if_changed(d / CONFIG_NAME, stable_json(cfgd))
                rows = doctor(d)[0]
                ok(any(r[0] == "warn" and r[1] == ".openwikiignore" and "render --write" in r[2] for r in rows)
                   and any(r[0] == "warn" and r[1] == "openwiki/INSTRUCTIONS.md" for r in rows),
                   "doctor: 改了 wiki.json 没重跑 render——.openwikiignore 与 OpenWiki 说明落后于配置时提醒")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["render", "--repo", str(d), "--write"])
                ok(rc == 0 and "legacy/**" in (d / ".openwikiignore").read_text(encoding="utf-8")
                   and "legacy/**" in (d / "openwiki/INSTRUCTIONS.md").read_text(encoding="utf-8")
                   and "修改 .openwikiignore" in buf.getvalue() and "修改 openwiki/INSTRUCTIONS.md" in buf.getvalue(),
                   "render: 抬头还是 kw 写的 .openwikiignore 与 INSTRUCTIONS.md 跟着 wiki.json 重生成，不留上一版的忽略项")
                ok(not any(r[1] in (".openwikiignore", "openwiki/INSTRUCTIONS.md") for r in doctor(d)[0]),
                   "doctor: 重跑 render 之后不再提醒")
                # 只为看抬头去读生成物：不走带截断的读法——否则说明文件一超过 4KB，每次体检都往 stderr 喊「超过 0MB」
                from .render import kw_owned as _kw_owned
                big = d / "openwiki/INSTRUCTIONS.md"
                big.write_bytes(big.read_bytes() + b"\n" + b"x" * 5000)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    owned = _kw_owned(big, big.read_bytes().split(b"\n", 1)[0].decode("utf-8"))
                ok(owned and not err.getvalue(), "render: 只为看抬头读生成物时不触发截断告警、不读整个文件")
                write_if_changed(d / CONFIG_NAME, cfg_text)                       # 配置还原，生成物跟着还原
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["render", "--repo", str(d), "--write"])
                (d / ".openwikiignore").write_text("# 我自己维护的忽略表\nkeep.me\n", encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["render", "--repo", str(d), "--write"])
                ok(rc == 0 and (d / ".openwikiignore").read_text(encoding="utf-8") == "# 我自己维护的忽略表\nkeep.me\n"
                   and "没动 1 个" in buf.getvalue() and not any(r[1] == ".openwikiignore" for r in doctor(d)[0]),
                   "render: 用户改了抬头的 .openwikiignore 归用户——不覆盖、如实说没动，体检也不催")
                (d / ".openwikiignore").unlink()
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["render", "--repo", str(d), "--write"])
                (d / "CLAUDE.md").write_bytes(b"# caf\xe9\n")                                           # GBK 的 CLAUDE.md
                gi_bytes = (d / ".gitignore").read_bytes()
                (d / ".gitignore").write_bytes(b"# caf\xe9\n")                                          # GBK 的 .gitignore
                rows = doctor(d)[0]
                ok(all(any(r[0] == "fail" and r[1] == n and "不是 UTF-8" in r[2] for r in rows)
                       for n in ("CLAUDE.md 读不了", ".gitignore 读不了"))
                   and not any(r[1] in ("CLAUDE.md 指针", ".gitignore") for r in rows),
                   "doctor: 读不了的接线文件（CLAUDE.md、.gitignore）各报一项失败、写明不是 UTF-8，不再开「去 render」的药方")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = main(["render", "--repo", str(d), "--write"])
                ok(rc == 3 and "读不了" in buf.getvalue(),
                   "render: 接线文件不是 UTF-8 就停、退出码 3——与体检的说法一致")
                (d / ".gitignore").write_bytes(gi_bytes)
                (d / "CLAUDE.md").write_text(cm_text, encoding="utf-8")
                if getattr(os, "geteuid", lambda: 0)() != 0:                # root 不受权限位约束，这项没法测；Windows 没有这个函数
                    (d / "AGENTS.md").chmod(0)
                    rows = doctor(d)[0]
                    (d / "AGENTS.md").chmod(0o644)
                    ok(any(r[0] == "fail" and r[1] == "AGENTS.md 读不了" and "不是 UTF-8" not in r[2] for r in rows),
                       "doctor: 没有读权限的接线文件照实说读不了，不说成编码问题")
                doc = ("文档里引用了标记原文：" + AGENTS_END + "\n\n" + AGENTS_START + "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
                (d / "AGENTS.md").write_bytes(doc)
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main(["render", "--repo", str(d), "--write"])
                raw = (d / "AGENTS.md").read_bytes()
                ok(rc == 0 and raw.startswith("文档里引用了标记原文：".encode("utf-8")) and "旧块".encode("utf-8") not in raw
                   and raw.count(AGENTS_END.encode("utf-8")) == 2,
                   "render: 只认 start 之后的 end 标记——上方文档里引用了标记原文不算坏")
                (d / "AGENTS.md").write_bytes(b"# a\n\nb\r\n\n" + AGENTS_START.encode("utf-8") + b"\nold\n" + AGENTS_END.encode("utf-8") + b"\n")
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main(["render", "--repo", str(d), "--write"])
                raw = (d / "AGENTS.md").read_bytes()
                ok(rc == 0 and raw.count(b"\r\n") == 1 and b"old" not in raw,
                   "render: 以 LF 为主、混了一行 CRLF 的文件，新块照 LF 写——不被那一行带偏")

                # ---- stale
                good = hashlib.sha256((d / "README.md").read_bytes()).hexdigest()
                bad = "0" * 64
                claims = {"claims": [{"id": "c1", "evidence": [{"resource": "repo://README.md", "version": "repo-file-v1:sha256:" + good}]},
                                     {"id": "c2", "evidence": [{"resource": "repo://svc/src/main/java/demo/api/PingService.java", "version": "repo-file-v1:sha256:" + bad}]}]}
                (d / "openwiki/.claims/x").mkdir(parents=True, exist_ok=True)
                (d / "openwiki/.claims/x/overview.json").write_text(stable_json(claims), encoding="utf-8")
                pages, info = openwiki_stale(d)
                ok(info["evidence"] == 2 and info["stale"] == 1 and pages[0]["stale"] == 1, "stale: 恰好抓到指纹变了的那条")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["stale", "--repo", str(d)])
                ok(rc == 1 and "x/overview.md" in buf.getvalue(), "stale: 有过期页时退出码 1")

                # repo-lines-v1：OpenWiki 现在写的行段证据（真实仓库里占八成）。指纹 = 首行、末行、前后各 3 行上下文的哈希；
                # 只认整文件指纹的话这类证据全被跳过——改了被引用的代码，叙事层照样报「没有过期页」
                def _h(block):
                    return hashlib.sha256("".join(x + "\n" for x in block).encode("utf-8")).hexdigest()

                def _ver(ls, a, b):                         # 照 OpenWiki 的写法造一条指纹：行号 1 基、含首尾、base64 不补「=」
                    meta = {"selectedLineCount": b - a + 1, "firstSelectedLineHash": _h([ls[a - 1]]),
                            "lastSelectedLineHash": _h([ls[b - 1]]), "precedingContextLineCount": min(3, a - 1),
                            "precedingContextHash": _h(ls[max(a - 4, 0):a - 1]), "followingContextLineCount": 3,
                            "followingContextHash": _h(ls[b:b + 3])}
                    for pad in range(4):                    # 多塞一个没人认的键，把载荷长度调到不是 4 的倍数：真仓库里近六成证据如此
                        meta["x"] = " " * pad               # （用 Python 自己带补位的 b64encode 造夹具时是看不出来的：自检全绿、真仓库误报 188 条）
                        b64 = base64.b64encode(json.dumps(meta).encode("utf-8")).decode("ascii").rstrip("=")
                        if len(b64) % 4:
                            break
                    return "repo-lines-v1:sha256:%s:%s" % (meta["firstSelectedLineHash"], b64)

                src = d / "svc/src/main/java/demo/api/PingService.java"
                src_bytes = src.read_bytes()
                res = "repo://svc/src/main/java/demo/api/PingService.java#L5-L7"
                cfile = d / "openwiki/.claims/x/overview.json"

                def _stale_with(version):
                    cfile.write_text(stable_json({"claims": [{"id": "c3", "evidence": [{"resource": res, "version": version}]}]}),
                                     encoding="utf-8")
                    return openwiki_stale(d)[1]

                ver = _ver(src_bytes.decode("utf-8").split("\n"), 5, 7)
                ok(len(ver.split(":", 3)[3]) % 4 != 0, "stale: 回归用的 repo-lines-v1 载荷不补「=」、长度不是 4 的倍数——照 OpenWiki 的真实写法")
                info = _stale_with(ver)
                ok(info["evidence"] == 1 and info["stale"] == 0 and info["unsupported"] == 0,
                   "stale: repo-lines-v1 的行段证据计入比对，没改过是新鲜的")
                src.write_bytes(src_bytes.replace(b"public class PingService {", b"public class PingServiceX {"))
                ok(_stale_with(ver)["stale"] == 1, "stale: 行段里的一行改了——过期")
                src.write_bytes(src_bytes)
                src.write_bytes(b"// \xe6\x96\xb0\xe5\xa2\x9e\xe7\x9a\x84\xe4\xb8\x80\xe8\xa1\x8c\n" + src_bytes)      # 上方插一行
                ok(_stale_with(ver)["stale"] == 0, "stale: 被引用的行段上方插了行、原文还在——不算过期")
                src.write_bytes(src_bytes.replace(b"public String pong() {", b"public String ping() {"))   # 只动了后面的上下文行
                ok(_stale_with(ver)["stale"] == 0, "stale: 只改了行段外面的上下文行——不算过期")
                src.write_bytes(src_bytes)
                src.write_bytes(b"// moved\n" + src_bytes.replace(b"public String pong() {", b"public String ping() {")
                                .replace(b"/** \xe4\xb8\x9a\xe5\x8a\xa1\xe6\x9c\x8d\xe5\x8a\xa1\xe3\x80\x82 */", b"/** changed */"))
                ok(_stale_with(ver)["stale"] == 1, "stale: 行段挪了位置、内容也变了——过期")
                src.write_bytes(src_bytes)
                src.rename(d / "svc/src/main/java/demo/api/PingService.java.bak")
                info = _stale_with(ver)
                ok(info["stale"] == 1 and info["missing"] == 1, "stale: 被引用的文件没了——过期并计入「文件已不存在」")
                (d / "svc/src/main/java/demo/api/PingService.java.bak").rename(src)
                info = _stale_with("repo-lines-v9:sha256:abc")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["stale", "--repo", str(d)])
                ok(info["evidence"] == 0 and info["unsupported"] == 1 and rc == 0 and "1 条" in buf.getvalue() and "没比对" in buf.getvalue(),
                   "stale: 指纹格式不认识的证据如实报出来（没比对），不悄悄跳过")
                cfile.write_text(stable_json(claims), encoding="utf-8")
                LINE_CACHE.clear()

                # ---- 链接
                (d / "knowledge/bad.md").write_text("[a](/openwiki/overview.md) [b](nope.md) [c](README.md#没有的标题) [d](README.md#写一篇走查的约定) [e](https://x.y)\n", encoding="utf-8")
                kinds = sorted(f["kind"] for f in check_links(d, ["knowledge"]))
                ok(kinds == ["missing-anchor", "missing-target", "root-absolute"], "links: 根绝对路径、坏目标、坏锚点都抓到（%s）" % kinds)
                (d / "knowledge/bad.md").unlink()

                # ---- 体检
                rows, findings = doctor(d)
                bad_rows = [r for r in rows if r[0] == "fail"]
                ok(not bad_rows, "doctor: 全流程走完没有失败项（%s）" % bad_rows)

                # ---- 漂移：入口上方加一行 → 行号变，算 moved
                ctrl_file = d / "svc/src/main/java/demo/api/PingController.java"
                before = ctrl_file.read_text(encoding="utf-8")
                ctrl_file.write_text(before.replace("    /** 回 pong。 */", "    // 新增的一行\n    /** 回 pong。 */"), encoding="utf-8")
                LINE_CACHE.clear()             # 改了文件：行缓存里还是旧内容，不清的话扫的是旧字节
                synced = run(["codegraph", "sync", "-q", str(d)], timeout=120) is not None
                g2 = open_graph(root)
                groups2, _, _ = scan_entries(root, files, cfg, load_registry(ids), g2)
                old_groups = json.loads((d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
                dd = diff_entries({"groups": old_groups}, {"groups": groups2})
                ok(not dd["added"] and not dd["removed"] and (not synced or len(dd["moved"]) >= 1),
                   "drift: 只动行号算 moved，不算新增或移除（moved %d）" % len(dd["moved"]))

                # ---- 知识卡片（同一个进程里连跑几次命令：改了文件要先清行缓存）
                def cards_run(argv):
                    LINE_CACHE.clear()
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                        rc = main(argv + ["--repo", str(d)])
                    return rc, buf.getvalue()

                rc, out = cards_run(["cards"])
                ok(rc == 0 and "默认提议" in out and "commands" in out and not (d / CARDS_NAME).exists(),
                   "cards: 没有登记表时出默认提议，不落盘")
                # ---- doctor 的几处口径（此刻：路由块在、入口索引在、登记表还没有）
                from .stacks import _width
                rows = doctor(d)[0]
                card = next(r for r in rows if r[1] == "知识卡片")
                ok(card[0] == "skip" and "还没登记功能" in card[2] and "未启用" not in card[2] and "确认点" in card[2],
                   "doctor: 还没有登记表时说「还没登记功能」、指向确认点 ③——不说「未启用」，也不劝人直接 --write")
                dout = cards_run(["doctor"])[1]
                cols = set()
                for st, name, detail in rows:                 # 每行的说明从同一显示宽度起：中日韩字符算 2，列宽跟最长的一行走
                    if detail:
                        line = next(l for l in dout.split("\n")
                                    if l.startswith("  [%s] %s" % ({"ok": " ok ", "warn": "warn", "fail": "FAIL", "skip": " -- "}[st], name)))
                        cols.add(_width(line[:line.index(detail)]))
                ok(len(cols) == 1, "doctor: 各行的说明从同一显示宽度起——带中文的行不再短一截，长名称不再顶破列宽（%s）" % sorted(cols))
                gone, back = d / ENTRIES_NAME, d / "entries.json.bak"
                gone.rename(back)
                ok(any(r[0] == "warn" and r[1] == "AGENTS.md 指向不存在的层" and "knowledge/entries/" in r[2] for r in doctor(d)[0]),
                   "doctor: 路由块在而它指向的入口索引不在——提醒接线悬空，新会话会被指到空处")
                back.rename(gone)
                mf, good = d / TEMPLATE_DIR / "manifest.json", (d / ENTRIES_NAME).read_bytes()
                mf_good = mf.read_bytes()
                old = ('"kw_version": "%s"' % KW_VERSION).encode("utf-8")
                (d / ENTRIES_NAME).write_bytes(good.replace(old, b'"kw_version": "0.0.1"'))
                mf.write_bytes(mf_good.replace(old, b'"kw_version": "0.0.1"'))
                LINE_CACHE.clear()
                ver = [r for r in doctor(d)[0] if r[1] == "引擎版本"]
                (d / ENTRIES_NAME).write_bytes(good)
                mf.write_bytes(mf_good)
                LINE_CACHE.clear()
                ok(len(ver) == 1 and ver[0][0] == "warn" and ver[0][2].count("kw 0.0.1") == 2
                   and "entries --write" in ver[0][2] and "template --write" in ver[0][2],
                   "doctor: 入口索引与代码模板是旧版引擎写的（版本号对不上）——点名要求重生成（%s）" % (ver[0][2][:90] if ver else "没有这一行"))
                wf = d / ".github/workflows/openwiki-update.yml"
                wf.parent.mkdir(parents=True, exist_ok=True)
                wf.write_text("name: OpenWiki Update\n", encoding="utf-8")
                ok(any(r[0] == "warn" and r[1] == "OpenWiki 定时工作流" for r in doctor(d)[0]),
                   "doctor: 仓库里有 OpenWiki 的定时工作流而托管不在 GitHub——提醒删掉，它永远不会触发")
                run(["git", "-C", str(d), "remote", "add", "origin", "https://github.com/acme/app.git"])
                ok(not any(r[1] == "OpenWiki 定时工作流" for r in doctor(d)[0]), "doctor: 托管在 GitHub 时这份工作流是正当的，不提醒")
                run(["git", "-C", str(d), "remote", "remove", "origin"])
                wf.unlink()
                for empty in (wf.parent, d / ".github"):
                    try:
                        empty.rmdir()
                    except OSError:
                        pass
                ok(not any(r[1] in ("引擎版本", "OpenWiki 定时工作流", "AGENTS.md 指向不存在的层") for r in doctor(d)[0]),
                   "doctor: 以上几样各归各位之后都不再出现")
                rc, _ = cards_run(["cards", "--write"])
                reg = json.loads((d / CARDS_NAME).read_text(encoding="utf-8"))
                ok(rc == 0 and reg["tiers"] == ["frontend"]
                   and [(f["id"], f["entries"]) for f in reg["features"]] == [("commands", ["get_items"])],
                   "cards --write: 默认提议落盘——第一档里一个入口组一个功能")
                ok((d / MISSING_NAME).exists() and "| `commands` |" in (d / MISSING_NAME).read_text(encoding="utf-8"),
                   "cards --write: 默认提议落盘时缺卡清单也落盘——这时每个功能都缺卡")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
                    {"id": "items", "title": "取数", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
                rc, out = cards_run(["resolve", "get_items"])
                ok(rc == 0 and "items「取数」" in out and "items.md：缺卡" in out,
                   "resolve: 入口名对到功能，报出入口与卡的状态（%s）" % out.strip().splitlines()[-1])
                rc, out = cards_run(["resolve", "zzz"])
                ok(rc == 1 and "都没有" in out, "resolve: 都没找到——要用户点，退出码 1")
                rc, out = cards_run(["cards", "--brief", "items"])
                ok("## 入口（1 条）" in out and "`get_items`" in out and "取不到就给空的" in out
                   and "entries/frontend/app/src-tauri.src.commands.md" in out
                   and "knowledge/cards/frontend/app/items.md" in out,
                   "cards --brief: 入口表带签名与注释，指向索引页与落盘路径")
                flow = out.split("## 上游调用点")[-1].split("## 入口索引页")[0]
                ok("app/src/ipc.ts" in flow and "`loadItems`" in flow and "`mountPage`" in flow
                   and "app/src-tauri/src/commands.rs" not in flow,
                   "cards --brief: 上游调用点——入口名在哪、所在函数被谁调用；入口自己所在的文件不算")
                good_cfg = (d / CONFIG_NAME).read_text(encoding="utf-8")
                (d / CONFIG_NAME).write_text(good_cfg.replace('"call_depth": 3', '"call_depth": "all"'), encoding="utf-8")
                rcs = {}
                for argv in (["pages"], ["template"], ["cards", "--brief", "items"]):      # wiki.json 的 call_depth 被手改成非数字
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                        rcs["brief" if "--brief" in argv else argv[0]] = main(argv + ["--repo", str(d)])
                ok('"call_depth": 3' in good_cfg and rcs == {"pages": 3, "template": 3, "brief": 3},
                   "pages / template / brief: call_depth 不是数字时给一句话、退出码 3，不裸崩（%s）" % rcs)
                (d / CONFIG_NAME).write_text(good_cfg, encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 0 and "缺卡 1 张" in out and "items「取数」" in out and "收尾时把这份清单告诉用户" in out,
                   "cards: 登记了功能却没有卡片 → 点名报缺卡，但不拦（退出码 0）")
                rows, _ = doctor(d)
                ok(any(r[0] == "warn" and "缺卡 1 张" in r[2] and "items" in r[2] for r in rows)
                   and not [r for r in rows if r[0] == "fail"],
                   "doctor: 一张卡都没写 → 提醒缺的是哪张；提醒不算失败，体检不被它拦住")
                card = d / "knowledge/cards/frontend/app/items.md"
                card.parent.mkdir(parents=True, exist_ok=True)
                card.write_text("---\nkind: feature_card\ncard: items\ntitle: 取数\n---\n\n# 取数\n\n没有证据。\n",
                                encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 1 and "开头不对 1" in out and "没有证据链接" in out, "cards: 卡片里没有证据链接 → 开头不对")
                head = "---\nkind: feature_card\ncard: items\ntitle: 取数\n---\n\n# 取数\n\n"
                secs = "\n".join("## %d. %s\n\n本功能不涉及。\n" % (i, name) for i, name in enumerate(SECTIONS, 1))
                evid = ("命令在 [commands.rs:L6-L8](../../../../app/src-tauri/src/commands.rs#L6-L8)，"
                        "界面经 `app/src/ipc.ts:L5-L5` 调过来。\n")
                card.write_text(head + "## 1. 功能全貌\n\n" + evid + "## 9. 关联\n\n略。\n", encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 1 and "九节要齐全" in out and "第 2 节 接口" in out, "cards: 九节缺了 → 开头不对，点名缺哪节")
                card.write_text(head + secs.replace("## 2. 接口\n\n本功能不涉及。", "## 2. 接口\n\n" + evid), encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 1 and "待盖戳 1" in out and "加 --write 盖戳" in out
                   and not (d / EVIDENCE_NAME).exists() and not (d / FINDINGS_NAME).exists(),
                   "cards: 刚写的卡是待盖戳，不落盘、退出码 1（没盖戳就不会在问题清单里留位）")
                gbk = b"| a | \xce\xd2 |\n"                      # 人维护的流水存成了 GBK
                (d / FINDINGS_NAME).write_bytes(gbk)
                rc, out = cards_run(["cards", "--write"])
                ok(rc == 3 and "读不了" in out and not (d / EVIDENCE_NAME).exists() and (d / FINDINGS_NAME).read_bytes() == gbk,
                   "cards --write: 问题清单读不了（不是 UTF-8）就什么都不写——不把人维护的流水按替换符重写")
                (d / FINDINGS_NAME).unlink()
                rc, out = cards_run(["cards", "--write"])
                ev = (d / EVIDENCE_NAME).read_text(encoding="utf-8")
                log = (d / FINDINGS_NAME).read_text(encoding="utf-8")
                ok("盖戳 1 张" in out and '"app/src-tauri/src/commands.rs:L6-L8"' in ev
                   and '"app/src/ipc.ts:L5-L5"' in ev, "cards --write: 给新卡记指纹（链接与反引号两种写法都认）")
                ok("## 第 1 批 · items" in log and "| items | （待补） | | | |" in log and rc == 1,
                   "cards --write: 问题清单追加一节，给新卡留一行待补，退出码 1")
                ok(not (d / MISSING_NAME).exists(), "cards --write: 不缺卡了，缺卡清单跟着删")
                rc, out = cards_run(["cards", "--write"])
                ok(rc == 1 and "新鲜 1" in out and "盖戳 0 张" in out and "问题清单待填" in out
                   and (d / EVIDENCE_NAME).read_text(encoding="utf-8") == ev
                   and (d / FINDINGS_NAME).read_text(encoding="utf-8") == log,
                   "cards: 第二遍零改动（幂等），但问题清单没填就退出码 1")
                gbk_log = b"| items | " + "（待补）".encode("gbk") + b" | | | |\n"     # GBK 的清单里留着没填的行
                (d / FINDINGS_NAME).write_bytes(gbk_log)
                rc, out = cards_run(["cards"])
                ok(rc == 3 and "读不了" in out and "问题清单待填" not in out and (d / FINDINGS_NAME).read_bytes() == gbk_log,
                   "cards（只读）: 问题清单不是 UTF-8 就报「读不了」——不把解码出的替换符当成「已填」、给出没事的假结论")
                (d / FINDINGS_NAME).write_text(log, encoding="utf-8")
                (d / FINDINGS_NAME).write_text(log.replace(
                    "| items | （待补） | | | |",
                    "| items | 取不到条目时界面没有提示 | 没接上 | app/src/ipc.ts:L5 | 新发现 |"), encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 0 and "问题清单待填" not in out, "cards: 发现记进问题清单之后才算完")
                more = json.loads((d / CARDS_NAME).read_text(encoding="utf-8"))
                more["features"].append({"id": "items-more", "title": "还有一张没写", "entries": ["get_items"]})
                (d / CARDS_NAME).write_text(stable_json(more), encoding="utf-8")
                rc, out = cards_run(["cards"])
                rows, _ = doctor(d)
                ok(rc == 0 and "缺卡 1 张" in out and "items-more「还有一张没写」" in out and "新鲜 1" in out
                   and any(r[0] == "warn" and "缺卡 1 张" in r[2] and "items-more" in r[2] for r in rows),
                   "cards / doctor: 写了一张、还有一张没写 → 不拦，但点名缺的是哪张")
                rc, out = cards_run(["cards", "--write"])
                page = (d / MISSING_NAME).read_text(encoding="utf-8")
                ok(rc == 0 and "记在" in out and "| `items-more` | 还有一张没写 | 1 | get_items |" in page,
                   "cards --write: 缺卡清单落盘，一行一个功能")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
                    {"id": "items", "title": "取数", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
                rc, out = cards_run(["cards", "--write"])
                ok(rc == 0 and "已删" in out and not (d / MISSING_NAME).exists(),
                   "cards --write: 缺卡补上了，缺卡清单跟着删")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
                    {"id": "items", "title": "取数", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
                stray = d / "knowledge/cards/frontend/app/wrong-place.md"
                stray.write_text("---\nkind: feature_card\ncard: items\ntitle: 放错位置\n---\n\n# 放错位置\n", encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 1 and "位置不对或没写 card: 的卡 1 张" in out,
                   "cards: 卡放错了位置也拦住——它盖不了戳，也进不了问题清单")
                stray.unlink()
                cmd_file = d / "app/src-tauri/src/commands.rs"
                cmd_file.write_text(cmd_file.read_text(encoding="utf-8").replace(
                    "/// 取数：给界面的全部条目，取不到就给空的。", "// 新增的一行\n/// 取数：给界面的全部条目，取不到就给空的。"),
                    encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 0 and "行号漂移 1 处" in out and "新鲜 1" in out, "cards: 只是行号挪了不算过期")
                rc, out = cards_run(["cards", "--write"])
                ok("#L7-L9" in card.read_text(encoding="utf-8")
                   and "L6-L8" not in (d / EVIDENCE_NAME).read_text(encoding="utf-8"), "cards --write: 行号漂移自动改号")
                cmd_file.write_text(cmd_file.read_text(encoding="utf-8").replace('vec!["BIZ_RUST"]', 'vec!["BIZ_OTHER"]'),
                                    encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 1 and "过期 1" in out and "内容变了" in out, "cards: 被引用的行段内容变了 → 过期，退出码 1")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
                    {"id": "items", "title": "取数", "entries": ["get_items", "nope"]}], "skip": {}}), encoding="utf-8")
                rc, out = cards_run(["cards", "--write"])
                ok(rc == 3 and "认不出的入口" in out, "cards: 登记表里有认不出的入口 → --write 什么都不写，退出码 3")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [], "skip": {}}), encoding="utf-8")
                rc, out = cards_run(["cards", "--write"])
                ok(rc == 1 and "没归功能" in out and "孤儿卡 1 张" in out and card.exists(),
                   "cards: 登记表还有入口没归功能时，孤儿卡不删（怕的是登记表被清空）")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [],
                                                         "skip": {"get_items": "示例，不立卡"}}), encoding="utf-8")
                rc, out = cards_run(["cards", "--write"])
                ok(rc == 0 and card.exists() and "孤儿卡 1 张" in out and "不自动删" in out,
                   "cards --write: 孤儿卡只点名不自动删——重命名过功能 id 时手写的卡不能就这么没了")
                rows, _ = doctor(d)
                ok(not [r for r in rows if r[0] == "fail"] and any(r[1] == "知识卡片" for r in rows),
                   "doctor: 有知识卡片一项，全程没有失败项")
                agents_now = (d / "AGENTS.md").read_text(encoding="utf-8")
                (d / "AGENTS.md").write_text(agents_now.replace("knowledge-wiki", "knowledge-card"), encoding="utf-8")
                ok(any(r[1] == "AGENTS.md 路由块" and r[0] == "warn" and "render --write" in r[2] for r in doctor(d)[0]),
                   "doctor: 路由块标记齐全但内容还是旧技能的（合并 knowledge-card 之前接的线）——提醒重跑 render")
                (d / "AGENTS.md").write_text(agents_now, encoding="utf-8")
                ok(any(r[1] == "AGENTS.md 路由块" and r[0] == "ok" for r in doctor(d)[0]),
                   "doctor: 路由块与当前模板一致时报 ok，不催重跑")
                # ---- 索引过期：删掉一个入口调用的文件，索引没跟上——体检提醒、索引页不链接它、模板不崩
                hook_file = d / "ui/src/hooks/useOrders.ts"
                hook_text = hook_file.read_text(encoding="utf-8")
                hook_file.unlink()
                LINE_CACHE.clear()
                rfiles, _ = repo_files(root)
                rgraph = open_graph(root)
                rcfg = json.loads((d / CONFIG_NAME).read_text(encoding="utf-8"))
                rgroups = [gg for gg in json.loads((d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
                           if gg["stack"] == "ts-react" and gg["file"].endswith("router.tsx")]
                rctx = {"openapi": {}, "proto": {}, "pages": {gg["id"]: gg for gg in rgroups}, "by_handler": {},
                        "files": set(rfiles)}
                rpage = build_page(root, rgroups[0], rgraph, rcfg, rctx)
                rrows, _ = doctor(d)
                ok(any(r[1] == "索引与文件对得上" and r[0] == "warn" for r in rrows) and "useOrders.ts" not in rpage,
                   "stale index: 文件删了索引没跟上——体检提醒 codegraph sync，索引页不再链接它")
                hook_file.write_text("// 文件改短了，索引里节点的行范围还伸在外面\n", encoding="utf-8")
                LINE_CACHE.clear()
                rfiles, _ = repo_files(root)
                _, rstats = build_template(root, rfiles, rcfg, rgraph, rgroups, load_registry(ids))
                ok(rstats["stale"] and all(k.startswith("ui/src/hooks/useOrders.ts::useOrders") for k in rstats["stale"]),
                   "stale index: 节点的行范围伸到文件外面——模板不崩，节点单列出来（%s）" % rstats["stale"])
                hook_file.write_text(hook_text, encoding="utf-8")
                LINE_CACHE.clear()
                ok(not [r for r in doctor(d)[0] if r[0] == "fail"], "stale index: 文件恢复后体检没有失败项")
                # ---- 一条入口都没有：要提醒，不能报 ok
                (d / ENTRIES_NAME).write_text(stable_json({"kw_version": KW_VERSION, "index": "codegraph", "groups": []}),
                                              encoding="utf-8")
                rows, _ = doctor(d)
                ok(any(r[0] == "warn" and "0 条入口" in r[2] for r in rows), "doctor: 一条入口都没有时提醒，不报 ok")
                # ---- 入口索引坏了：给一句话、退出码 3，不给堆栈
                (d / ENTRIES_NAME).write_text('{"groups": [', encoding="utf-8")
                rc, out = cards_run(["cards"])
                ok(rc == 3 and "重生成" in out, "cards / pages / template / render: 入口索引不是合法 JSON 时报一句话（%s）" % out.strip())
                rc, out = cards_run(["resolve", "items"])
                ok(rc == 3 and "重生成" in out, "resolve: 入口索引不是合法 JSON 时报一句话、退出码 3，不裸崩（%s）" % out.strip())
                rows, _ = doctor(d)
                ok(any(r[0] == "fail" and r[1] == ENTRIES_NAME for r in rows) and not [r for r in rows if "0 条入口" in r[2]]
                   and not any(r[1] == "入口索引" for r in rows),
                   "doctor: 入口索引不是合法 JSON 算失败项，且不再同时提醒「0 条入口」或让人去跑 pages --write——几张药方指向相反")
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = main(["entries", "--write", "--repo", str(d)])
                ok(rc == 0 and entry_groups(d),
                   "entries --write: 上次的索引坏了就当没有、直接重建——别的命令开给坏索引的药方正是这一条，它自己不能崩")
                good_entries = (d / ENTRIES_NAME).read_text(encoding="utf-8")
                hollow = stable_json({"groups": [dict(json.loads(good_entries)["groups"][0], entries=[])]})   # 键都在，就是组里没有入口
                rcs = {}
                for bi, body in enumerate(('{"groups": [{}]}', '{"groups": [{"entries": [{"handler": null}]}]}', hollow)):   # 手改瘦身过的索引
                    (d / ENTRIES_NAME).write_text(body, encoding="utf-8")
                    rcs[bi] = {}
                    for cmd in ("doctor", "render", "pages", "template", "cards"):   # 每个子主体分开记：只看最后一个会把前面的裸栈瞒过去
                        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                            rcs[bi][cmd] = main([cmd, "--repo", str(d)])
                ok(rcs == {0: {"doctor": 1, "render": 3, "pages": 3, "template": 3, "cards": 3},
                           1: {"doctor": 1, "render": 3, "pages": 3, "template": 3, "cards": 3},
                           2: {"doctor": 1, "render": 3, "pages": 3, "template": 3, "cards": 3}},
                   "doctor / render / pages / template / cards: 入口索引的组缺键、入口缺键、空组，都是一句话、没有裸堆栈（%s）" % rcs)
                # ---- 手改过的 page 不能让 pages --write 覆盖别的文件
                hijacked = json.loads(good_entries)
                hijacked["groups"][0]["page"] = "AGENTS.md"
                (d / ENTRIES_NAME).write_text(stable_json(hijacked), encoding="utf-8")
                agents_before = (d / "AGENTS.md").read_bytes()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = main(["pages", "--write", "--repo", str(d)])
                ok(rc == 3 and "越出" in buf.getvalue() and (d / "AGENTS.md").read_bytes() == agents_before,
                   "pages --write: 索引页只写 knowledge/entries/ 之下——手改过的 page 指向别的文件就拒写，别的文件一个字节不动")
                (d / ENTRIES_NAME).write_text(good_entries, encoding="utf-8")
        else:
            ok(True, "integration: 本机没有 codegraph，跳过带索引的用例")
    finally:
        run(["codegraph", "uninit", "-f", str(d)], timeout=120)
        shutil.rmtree(str(d), ignore_errors=True)


def cmd_selftest(args):
    n = [0, 0]

    def ok(cond, name):
        n[0 if cond else 1] += 1
        print("  %s %s" % ("✓" if cond else "✗", name))

    print("去函数体（手写节点范围，不依赖索引）")
    _t_skeleton(ok)
    print("路由表（按文本读，不依赖索引）")
    _t_routes(ok)
    print("证据、登记表与定目标（纯函数）")
    _t_evidence(ok)
    _t_registry(ok)
    _t_resolve(ok)
    print("角色（手写的文件与节点，不依赖索引）")
    _t_roles(ok)
    print("夹具仓（%s索引）" % ("带" if has_tool("codegraph") else "不带"))
    _t_repo(ok, has_tool("codegraph"))
    print("自检：%d 通过，%d 失败。" % (n[0], n[1]))
    return 1 if n[1] else 0
