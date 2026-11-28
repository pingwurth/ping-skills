"""自检：去函数体用例不依赖索引；夹具仓在临时目录里走一遍全流程。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path

from .pages import boundary_tags, build_page, first_para, openapi_index, proto_rpc_index
from .cards import propose_registry
from .cli import main
from .brief import upstream
from .codegraph import Graph, N, open_graph
from .doctor import check_links, doctor, has_tool
from .entries import diff_entries, indexer_skipped, scan_entries
from .evidence import SECTIONS
from .fixtures import FIXTURE, GO_SAMPLE, JAVA_SAMPLE, PY_SAMPLE, ROUTE_SAMPLE, RUST_SAMPLE, TS_SAMPLE, VUE_OPTIONS_SAMPLE, VUE_SAMPLE
from .routes import pages_json, resolve_import, route_table, tokens
from .skeleton import skeletonize
from .stacks import detect_modules, detect_stacks, load_registry
from .stale import openwiki_stale
from .template import SKEL_SUFFIX, build_template, template_readme
from .util import (AGENTS_END, AGENTS_START, CARDS_NAME, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, EVIDENCE_NAME,
    FINDINGS_NAME, IndexUnavailable, KW_VERSION, LINE_CACHE, MISSING_NAME, NOTES_NAME, TEMPLATE_DIR, detect_host, matches,
    module_of, repo_files, run, stable_json, write_if_changed,)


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
    LINE_CACHE[path] = text.split("\n")
    try:
        ctx = {"notes": notes or {}, "reach": {}, "usable": {path}}
        return skeletonize(".", path, _FakeGraph(nodes), lang, ctx, containers)
    finally:
        LINE_CACHE.pop(path, None)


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
    text5, st5 = _skel(RUST_SAMPLE, "d/commands.rs", "rust", [getn, items])
    ok("BIZ_TESTMOD" not in text5 and "mod tests {" in text5 and st5["test_mods"] == 1,
       "rust: 内联测试模块整块折叠，不算基础设施")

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
        reg = load_registry()
        found = detect_stacks(files, root, reg)
        ids = sorted(s["id"] for s in found)
        ok(ids == ["go-http", "java-spring", "proto", "python-fastapi", "rust-tauri", "sql-migration", "ts-express",
                   "ts-fastify", "ts-hono", "ts-koa", "ts-react", "ts-vue", "vue-uniapp"],
           "stack: 13 个栈全认出来（%s）" % "、".join(ids))
        ok(detect_host(root) == "none", "stack: 无远端时 host = none")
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

                out, stats = build_template(root, files, cfg, graph, groups)
                stats["outputs"] = sorted(out)
                out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
                sk = out["%s/infra/svc/src/main/java/demo/infra/config/WebConfig.java%s" % (TEMPLATE_DIR, SKEL_SUFFIX)]
                ok("BIZ_WIRE" not in sk and "class WebConfig" in sk and "TODO(实现)" in sk, "template: 基础设施骨架去掉了函数体")
                ok(not any("WebConfigTest.java" in k for k in out), "template: 测试用例不算基础设施，哪怕它落在基础设施路径下")
                ex = [k for k in out if "/entries/java-spring--http_route--" in k][0]
                ok('ping()' in out[ex] and "BIZ_CONTROLLER" not in out[ex] and "BIZ_HELPER" not in out[ex] and "@GetMapping" in out[ex],
                   "template: Java 入口样板留注解与签名")
                ex = [k for k in out if "/entries/ts-fastify--http_route--" in k][0]
                ok('app.get("/ping"' in out[ex] and "BIZ_ROUTE" not in out[ex], "template: TS 入口样板留路由注册、去回调体")
                ex = [k for k in out if "/entries/go-http--http_route--" in k][0]
                ok('mux.HandleFunc("GET /healthz"' in out[ex] and "BIZ_GO" not in out[ex], "template: Go 入口样板留路由表")
                for vex in [k for k in out if "/entries/ts-vue--" in k]:
                    ok("BIZ_" not in out[vex], "template: Vue 入口样板 %s 没有业务代码" % vex.rsplit("/", 1)[-1])
                rtext, _ = skeletonize(root, "admin/src/router/index.ts", graph, "ts", {"notes": {}, "reach": {}, "usable": set(files)})
                ok('{ path: "/", name: "Dashboard"' in rtext and "component: DashboardView" in rtext,
                   "template: Vue 路由表骨架留路由")
                rex = out[TEMPLATE_DIR + "/entries/ts-vue--page_file--ReportsView.vue" + SKEL_SUFFIX]
                ok("<!-- TODO(实现)" in rex and "报表页" in rex, "template: .vue 页面也出入口样板，模板折成一行")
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
                ex = [k for k in out if "/entries/ts-react--page_route--" in k][0]
                ok('path: "/settings"' in out[ex] and "BIZ_HOME" not in out[ex], "template: React 入口样板留路由表、去函数体")
                ok(TEMPLATE_DIR + "/infra/ui/src/api/client.ts" + SKEL_SUFFIX in out, "template: 前端 api 客户端算基础设施")
                rd = out[TEMPLATE_DIR + "/README.md"]
                ok("`bot/**`" in rd and "整包都没有入口" in rd, "template: 自己没有入口、却被入口调到的包，按模块归并并提议整包算基础设施")
                ok(not any("BIZ_" in v for k, v in out.items() if k.endswith(SKEL_SUFFIX)), "template: 所有骨架里都没有业务代码")
                unparsed, negations = indexer_skipped(files, cfg, graph)
                ok("admin/src/views/build/index.vue" in unparsed and "!**/src/views/build/" in negations
                   and not [f for f in unparsed if "/build/" not in f and "/vendor/" not in f],
                   "entries: 索引器因为目录名默认忽略而没解析的源文件被点名，并给出 .gitignore 取反行（%s）" % negations)
                ok(stats["unresolved"] == [], "template: 没有去不掉的函数体")
                out2, _ = build_template(root, files, cfg, graph, groups)
                ok(out2 == {k: v for k, v in out.items() if k.endswith(SKEL_SUFFIX)}, "template: 两遍输出一致")

                # ---- 带着写盘的完整流程 + 体检
                for argv in (["entries", "--write"], ["pages", "--write"], ["template", "--write"]):
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = main(argv + ["--repo", str(d)])
                    ok(rc == 0, "%s --write: 退出码 0" % argv[0])
                # --write 必须真的落盘，不能只打报告（曾经因为提前 return 变成空操作）
                ok((d / (TEMPLATE_DIR + "/manifest.json")).exists() and (d / (TEMPLATE_DIR + "/README.md")).exists()
                   and (d / NOTES_NAME).exists()
                   and (d / (TEMPLATE_DIR + "/entries/java-spring--http_route--PingController.java" + SKEL_SUFFIX)).exists(),
                   "template --write: 产物真的落盘（manifest、README、NOTES.md、入口样板）")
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
                # NOTES.md 真的会被读：生效区进骨架，草稿区不进（曾经因解析顺序错，整份被跳过）
                (d / NOTES_NAME).write_text(
                    "# 补注\n\n## 生效区\n\n### svc/src/main/java/demo/infra/config/WebConfig.java::wire\n"
                    "- 如何用：只在装配时调用\n\n## 草稿区（LLM 写这里）\n\n"
                    "### svc/src/main/java/demo/infra/config/WebConfig.java::WebConfig\n- 什么时候用：草稿内容不该进模板\n",
                    encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    main(["template", "--repo", str(d), "--write"])
                skel = (d / (TEMPLATE_DIR + "/infra/svc/src/main/java/demo/infra/config/WebConfig.java" + SKEL_SUFFIX)).read_text(encoding="utf-8")
                ok("生效区 1 条，草稿区待审 1 条" in buf.getvalue() and "如何用：只在装配时调用" in skel
                   and "草稿内容不该进模板" not in skel, "template: 读 NOTES.md——生效区进骨架，草稿区不进")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = main(["render", "--repo", str(d)])
                ok(rc == 0 and "新增" in buf.getvalue() and not (d / "openwiki/INSTRUCTIONS.md").exists(), "render: 默认只出 diff，不落盘")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    main(["render", "--repo", str(d), "--write", "--makefile"])
                with contextlib.redirect_stdout(buf):
                    main(["render", "--repo", str(d), "--write", "--makefile"])
                agents = (d / "AGENTS.md").read_text(encoding="utf-8")
                ok("# 原有说明" in agents and agents.index("# 原有说明") < agents.index(AGENTS_START) and AGENTS_END in agents,
                   "render: AGENTS.md 原内容在前、路由块在后")
                ok("新增 0，修改 0" in buf.getvalue(), "render: 第二遍零改动（幂等）")
                ok((d / "openwiki/INSTRUCTIONS.md").exists() and (d / ".openwikiignore").exists() and (d / "knowledge/README.md").exists()
                   and "knowledge-wiki:start" in (d / "Makefile").read_text(encoding="utf-8"), "render: 说明、忽略、索引、Makefile 目标都写了")
                ok(".codegraph/" in (d / ".gitignore").read_text(encoding="utf-8") and "graphify-out/" in (d / ".gitignore").read_text(encoding="utf-8"),
                   "render: .gitignore 补了本地索引")
                ok("@AGENTS.md" in (d / "CLAUDE.md").read_text(encoding="utf-8"), "render: CLAUDE.md 指到 AGENTS.md")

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
                rc, _ = cards_run(["cards", "--write"])
                reg = json.loads((d / CARDS_NAME).read_text(encoding="utf-8"))
                ok(rc == 0 and reg["tiers"] == ["frontend"]
                   and [(f["id"], f["entries"]) for f in reg["features"]] == [("commands", ["get_items"])],
                   "cards --write: 默认提议落盘——第一档里一个入口组一个功能")
                ok((d / MISSING_NAME).exists() and "| `commands` |" in (d / MISSING_NAME).read_text(encoding="utf-8"),
                   "cards --write: 默认提议落盘时缺卡清单也落盘——这时每个功能都缺卡")
                (d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
                    {"id": "items", "title": "取数", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
                rc, out = cards_run(["cards", "--brief", "items"])
                ok("## 入口（1 条）" in out and "`get_items`" in out and "取不到就给空的" in out
                   and "entries/frontend/app/src-tauri.src.commands.rs.md" in out
                   and "knowledge/cards/frontend/app/items.md" in out,
                   "cards --brief: 入口表带签名与注释，指向索引页与落盘路径")
                flow = out.split("## 上游调用点")[-1].split("## 入口索引页")[0]
                ok("app/src/ipc.ts" in flow and "`loadItems`" in flow and "`mountPage`" in flow
                   and "app/src-tauri/src/commands.rs" not in flow,
                   "cards --brief: 上游调用点——入口名在哪、所在函数被谁调用；入口自己所在的文件不算")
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
                ok(rc == 0 and not card.exists() and "删孤儿卡 1 张" in out, "cards --write: 登记表齐了才删孤儿卡")
                rows, _ = doctor(d)
                ok(not [r for r in rows if r[0] == "fail"] and any(r[1] == "知识卡片" for r in rows),
                   "doctor: 有知识卡片一项，全程没有失败项")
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
                _, rstats = build_template(root, rfiles, rcfg, rgraph, rgroups)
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
    print("夹具仓（%s索引）" % ("带" if has_tool("codegraph") else "不带"))
    _t_repo(ok, has_tool("codegraph"))
    print("自检：%d 通过，%d 失败。" % (n[0], n[1]))
    return 1 if n[1] else 0
