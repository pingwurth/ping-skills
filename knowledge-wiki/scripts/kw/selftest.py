"""自检：声明登记的用例不依赖索引；夹具仓在临时目录里走一遍全流程。"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import sqlite3
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace

from .pages import boundary_tags, build_page, first_para, openapi_index, proto_rpc_index
from .cards import ID_RE, check_registry, entry_index, missing_page, propose_registry, propose_rows, ref_of
from .cli import main
from .brief import upstream
from .codegraph import Graph, N, open_graph
from .doctor import check_links, doctor, has_tool
from .entries import _abstract_member, _assign_pages, _extras, _is_feign, diff_entries, feign_triggers, indexer_skipped, scan_entries
from .evidence import (SECTIONS, apply_drift, find_window, front_id, heal_labels, inspect, load_evidence, lost_sections,
    parse_refs, range_hash, text_hash)
from .findings import PENDING, open_section, pending_findings
from .fixtures import FIXTURE, GO_SAMPLE, JAVA_SAMPLE, PY_SAMPLE, ROUTE_SAMPLE, RUST_SAMPLE, TS_SAMPLE, VUE_OPTIONS_SAMPLE, VUE_SAMPLE
from .routes import _strip_json, pages_json, resolve_import, route_table, tokens
from .resolve import id_hint, report, resolve, shown
from .roles import (_sig_parts, _split_params, assign_roles, load_roles, pick_representative, rel_dir, rel_path, role_facts,
    stack_exts, type_decls)
from .scan import code_chars
from .skeleton import TOP_N, _rust_test_modules, decl_text, file_decls, role_decls
from .stacks import detect_modules, detect_stacks, load_registry, top_join
from .stale import changed_since, openwiki_stale
from .template import SKEL_SUFFIX, build_template, template_readme, unroled_rows
from .util import (AGENTS_END, AGENTS_START, CARDS_NAME, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, EVIDENCE_NAME,
    FINDINGS_NAME, GROUP_SHAPE, IndexUnavailable, KW_VERSION, LINE_CACHE, MISSING_NAME, NOTES_NAME, READ_CAP, TEMPLATE_DIR, agents_pointer,
    call_depth, detect_host, eol_of, entry_groups, gitignored, matches, module_of, repo_files, run, stable_json, write_if_changed,
    KwError, bare_line,)


class _FakeGraph(Graph):
    """不连索引：拿手写的节点范围驱动声明登记。"""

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


def _reg(sample, path, lang, specs, notes=None, score=None):
    """把样例文本塞进行缓存，按 specs 造手写的节点，跑 file_decls + role_decls，再清掉。不碰磁盘上的索引。

    specs：[(节点种类, 名字, 起始行正则, 结束行正则)]。
    → (正文, {类别: (登记数, 候选数)}, 用上了的补注键, 候选 [(节点, 类别, 写法键, 是否嵌在函数里)], 注解处理器生成的成员数, 各节点, 各行)
    """
    lines = sample.split("\n")
    nodes = [_fn(path, kind, name, lines, s, e) for kind, name, s, e in specs]
    LINE_CACHE[(".", path)] = lines         # 键带仓库根（file_lines 的规矩）
    g = _FakeGraph(nodes)
    try:
        decls, generated = file_decls(".", path, g, lang)
        body, used, kept = role_decls(lines, decls, lang, g, notes or {}, score or {},
                                      path.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        return "\n".join(body).lstrip("\n"), kept, used, decls, generated, nodes, lines
    finally:
        LINE_CACHE.pop((".", path), None)


@contextlib.contextmanager
def _tmp(prefix="kw-selftest-"):
    """临时目录，出块时整棵删掉（删不动也不吭声）。→ Path"""
    p = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield p
    finally:
        shutil.rmtree(str(p), ignore_errors=True)


def _streams(argv, repo):
    """同一个进程里跑一条 kw 命令，stdout、stderr 分开接住：→ (退出码, stdout, stderr)。"""
    LINE_CACHE.clear()            # 前面的用例改过文件，行缓存里留着旧行
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(argv + ["--repo", str(repo)])
    return rc, out.getvalue(), err.getvalue()


def _run(argv, repo):
    """同 _streams，两路输出合成一份（报错的话在 stderr，断言里多半不分它从哪来）：→ (退出码, 全文)。"""
    rc, out, err = _streams(argv, repo)
    return rc, out + err


def _err(fn, *a, none=""):
    """跑一下该报错的调用 → 报错的那句话；没报就回 none（默认空串）。"""
    try:
        fn(*a)
    except KwError as e:
        return str(e)
    return none


def _page(i, g):
    """入口组的最小形状——默认提议功能 id 时只用到组路径。"""
    return {"id": i, "group": g, "group_name": g.rsplit("/", 1)[-1], "module": ".", "entries": []}


RANK_SPECS = [("function", "a", r"^function a", r"BIZ }$"), ("function", "b", r"export function b", r"BIZ }$"),
              ("function", "c", r"async function c", r"BIZ }$"), ("function", "d", r"export async function d", r"BIZ }$"),
              ("function", "e", r"export function e", r"BIZ }$"), ("function", "f", r"export const f", r"BIZ }$")]
RANK = "\n".join(["function a() { BIZ }", "export function b() { BIZ }", "async function c() { BIZ }",
                  "export async function d() { BIZ }", "export function e() { BIZ }", "export const f = () => { BIZ }"])

_NON_ROOT = getattr(os, "geteuid", lambda: 0)() != 0      # 非 root：只有这时「权限 000」才真读不了（root 不受权限位约束；Windows 上没有 geteuid，也不算）


def _t_decl(ok):
    # ---- Java：注解保留、字面量与参数表换占位符；与文件同名的类用 $NAME$；嵌套类型、无函数体的方法照样登记
    specs = [("class", "WebConfig", r"public class WebConfig", r"^\}$"),
             ("field", "KEEP_CONST", r"private static final String KEEP_CONST", r"KEEP_CONST"),
             ("method", "ping", r"@GetMapping", r"^    \}$"),
             ("method", "plain", r"void plain", r"void plain"),
             ("class", "Base", r"abstract static class Base", r"^    \}$"),
             ("method", "noop", r"abstract void noop", r"noop")]
    p = "d/WebConfig.java"
    text, kept, _, decls, _, (cls, konst, ping, plain, base, noop), lines = _reg(JAVA_SAMPLE, p, "java", specs)
    ok(not re.search(r"BIZ_|WebConfig|KEEP_CONST|/ping|application/json", text),
       "java: 函数体、lambda、静态块里的业务，连同类名、常量名、字面量都不进模板")
    ok('@GetMapping(value = "$VALUE$",\n        produces = "$VALUE$")\npublic String $METHOD_NAME$($PARAMS$) {\n    $END$\n}' in text,
       "java: 注解保留、注解里的字面量换 $VALUE$、参数表换 $PARAMS$、函数体是 $END$")
    ok("public class $NAME$ {\n    $END$\n}" in text and "abstract static class $TYPE_NAME$ {\n    $END$\n}" in text
       and "abstract void $METHOD_NAME$();" in text, "java: 与文件同名的类用 $NAME$；嵌套类型与无函数体的方法照样登记")
    ok("void $METHOD_NAME$() { $END$ }" in text and "private static final String $FIELD_NAME$ = $VALUE$;" in text,
       "java: 体与签名同一行的收成一行；字段的名字、字面量换掉，语言内置的 String 保留")
    ok(kept == {"type": (2, 2), "var": (1, 1), "func": (3, 3)} and text.startswith("// ── 类型：登记 2 条（代表文件里共 2 个） ──\n\n"),
       "java: 类型、变量、函数各一节，节头写登记了几条、共几个（%s）" % (kept,))
    ok(_reg(JAVA_SAMPLE, p, "java", specs)[0] == text, "determinism: 同样输入两遍输出一致")
    notes = {cls.key: ["- 如何用：只在装配时调用"]}
    text2, _, used, _, _, _, _ = _reg(JAVA_SAMPLE, p, "java", specs, notes=notes)
    ok(used == {cls.key} and text2.count("// [补注]（d/WebConfig.java::WebConfig）\n// - 如何用：只在装配时调用") == 4,
       "补注：写类名的补注对全类生效——类自己与类里登记的每个函数上方各渲染一次")
    # ---- 注解参数、泛型参数、record、throws
    jv = "\n".join([
        "package demo;", "", "@RestController", "@RequestMapping(\"/internal/v1/orders\")", "public class OrderController {",
        "    private final OrderService svc;", "    public record Cmd(String id, java.time.Instant at,",
        "            long amount) { void noop() {} }", "    @ExceptionHandler(BizException.class)",
        "    @Scheduled(fixedDelay = 5000)",
        "    public <T extends Comparable<T>> List<T> sort(List<T> xs) throws IOException, BizException { return BIZ }",
        "    @RequestMapping(method = RequestMethod.GET, name = \"x\")",
        "    private static final String CONST = \"SECRET_LITERAL\";", "}",
    ])
    text, kept, _, _, _, (ctl, svc, sort, konst), _ = _reg(jv, "d/OrderController.java", "java", [
        ("class", "OrderController", r"^@RestController", r"^\}$"),
        ("field", "svc", r"private final OrderService svc", r"svc;"),
        ("method", "sort", r"@ExceptionHandler", r"BIZ }"),
        ("field", "CONST", r"private static final String CONST", r";")])
    ok(not re.search(r"BIZ|OrderService|/internal|java\.time|BizException|SECRET", text),
       "java: 包名、字段类型、路由、注解参数里的类型名、常量的字面量都不进模板")
    ok("public record $TYPE_NAME$($PARAMS$) {\n    $END$\n}" in text and kept["type"] == (2, 2),
       "java: 索引不建节点的 record（含嵌在类里的）扫出来登记（%s）" % (kept,))
    ok("@ExceptionHandler($VALUE$)\n@Scheduled(fixedDelay = $VALUE$)\npublic <T extends Comparable<T>> List<T> $METHOD_NAME$($PARAMS$) throws IOException, $TYPE$ { $END$ }"
       in text, "java: 注解参数里只留「名 =」的成员名与 true / false；泛型参数 T 与 java.lang / java.io 的类型名保留")
    ok("@RequestMapping(method = $VALUE$, name = \"$VALUE$\")\nprivate static final String $FIELD_NAME$ = $VALUE$;" in text,
       "java: 注解参数里的限定名（RequestMethod.GET）整段算一个 $VALUE$")
    ok(decl_text(lines, _fn(p, "method", "renamed", lines, r"@GetMapping", r"^    \}$"), "java", "WebConfig") is None,
       "登记不了就不登记：节点的名字在声明头里找不到")

    # ---- 索引过期、匿名类、Lombok 生成的成员
    ghost = _fn(p, "method", "ghost", lines, r"public class WebConfig", r"^\}$")
    ghost.start, ghost.end = 10 ** 6, 10 ** 6 + 3
    anon = _fn(p, "class", "<TypeReference$anon@24>", lines, r"public class WebConfig", r"^\}$")
    LINE_CACHE[(".", p)] = lines
    try:
        ds, generated = file_decls(".", p, _FakeGraph([cls, ping, ghost, anon]), "java")
    finally:
        LINE_CACHE.pop((".", p), None)
    ok([n.name for n, _, _, _ in ds] == ["WebConfig", "ping"] and decl_text(lines, ghost, "java", "WebConfig") is None,
       "索引过期（行范围伸到文件外面）的节点、名字不是普通标识符的（匿名类）不登记，也不崩")
    lombok = "package demo;\n\n/** 配置。 */\n@Data\npublic class DemoProperties {\n    /** 是否开启。 */\n    private Boolean enable = true;\n}\n"
    text, _, _, _, generated, _, _ = _reg(lombok, "d/DemoProperties.java", "java", [
        ("class", "DemoProperties", r"public class DemoProperties", r"^\}$"),
        ("method", "equals", r"public class DemoProperties", r"public class DemoProperties"),
        ("method", "getEnable", r"private Boolean enable", r"private Boolean enable"),
        ("field", "enable", r"private Boolean enable", r"private Boolean enable")])
    ok(generated == 2 and "private Boolean $FIELD_NAME$ = $VALUE$;" in text and "public class $NAME$ {\n    $END$\n}" in text,
       "java: Lombok 生成的 equals / getter 没有源码，不登记、单独计数；同一行上的字段与类照样登记")
    # 真实仓库里的两种形态：声明行尾跟着一句注释（注解行不能丢、分号不能丢）；显式类型实参的调用 MapUtil.<String, DbType>builder()
    # 跨行（里面的逗号不是声明的分隔）；同行带 Lombok getter 的字段初始化里有括号时，字段不能被当成「嵌在函数里」丢掉
    jc = ["@Getter", "private final Map<Long, Dept> cache = new ConcurrentHashMap<>(16); // 按部门缓存", ""]
    ok(decl_text(jc, _fn("d/C.java", "field", "cache", jc, r"Map<Long", r"ConcurrentHashMap<>\(16\);"), "java", "C")
       == "@Getter\nprivate final Map<Long, $TYPE$> $FIELD_NAME$ = $VALUE$;",
       "java: 声明行尾跟一句 // 注释——上方的注解行与结尾的分号都在（注释不算「; 后面还有别的声明」）")
    jt = ["    private static final Map<String, DbType> TYPES = MapUtil.<String, DbType>builder()",
          "            .put(\"mysql\", DbType.MYSQL).build();"]
    ok(decl_text(jt, _fn("d/T.java", "field", "TYPES", jt, r"Map<String, DbType> TYPES", r"\.build\(\);"), "java", "T")
       == "private static final Map<String, $TYPE$> $FIELD_NAME$ = $VALUE$;",
       "java: 显式类型实参的调用 MapUtil.<String, DbType>builder()——尖括号里的逗号不是声明的分隔，跨行的初值照常换 $VALUE$（%r）"
       % decl_text(jt, _fn("d/T.java", "field", "TYPES", jt, r"Map<String, DbType> TYPES", r"\.build\(\);"), "java", "T"))
    lg = "@Data\npublic class Demo {\n    @Getter private final Map<Long, String> cache = new ConcurrentHashMap<>(16);\n}\n"
    text, kept, _, ds, generated, _, _ = _reg(lg, "d/Demo.java", "java", [
        ("class", "Demo", r"public class Demo", r"^\}$"), ("field", "cache", r"@Getter private final", r"\(16\);"),
        ("method", "getCache", r"@Getter private final", r"\(16\);")])
    ok("getCache" not in text and "@Getter private final Map<Long, String> $FIELD_NAME$ = $VALUE$;" in text
       and [n.name for n, _, _, _ in ds] == ["Demo", "cache", "getCache"],
       "java: 同行有 Lombok 生成的 getter、字段自己的初始化里带括号（启发式认不出它是生成的）——字段照样登记，"
       "不被当成「嵌在函数里」静默丢掉；getter 自己登记不出来，不进模板（%s）" % kept)
    jc = "/* 取 pong（见 bug(1234 */\npublic String pong() {\n    return BIZ_PONG;\n}\n"
    jl = jc.split("\n")
    ok(decl_text(jl, _fn("d/C.java", "method", "pong", jl, r"public String pong", r"^\}$"), "java", "C")
       == "public String $METHOD_NAME$() {\n    $END$\n}", "java: 声明上方的注释（里有不平衡的括号）不进声明头")

    # ---- TypeScript：块体箭头函数、表达式体箭头函数
    specs = [("constant", "KEEP_CONST", r"export const KEEP_CONST", r"KEEP_CONST"),
             ("function", "pingRoutes", r"export const pingRoutes", r"^\};$"),
             ("function", "helper", r"export function helper", r"^\}$"),
             ("function", "arrow", r"export const arrow", r"export const arrow"),
             ("interface", "Shape", r"interface Shape", r"^\}$")]
    p = "d/routes.ts"
    text, kept, _, _, _, (kc, routes, helper, arrow, shape), lines = _reg(TS_SAMPLE, p, "ts", specs)
    ok(not re.search(r"BIZ_|KEEP_CONST|WIRING|/ping|FastifyPluginCallback|Row", text),
       "ts: 回调体、装配语句、表达式体、路由字符串、第三方的类型名都不进模板")
    ok("export const $METHOD_NAME$: $TYPE$ = ($PARAMS$) => {\n  $END$\n}" in text, "ts: 块体箭头函数——参数表是 => 前那一组括号")
    ok(decl_text(lines, arrow, "ts", "routes") == "export const $METHOD_NAME$ = ($PARAMS$) => $END$;",
       "ts: 表达式体的箭头函数：=> 表达式 换成 => $END$")
    ok("export function $METHOD_NAME$($PARAMS$): string {" in text and "interface $TYPE_NAME$ {\n  $END$\n}" in text
       and "export const $FIELD_NAME$ = $VALUE$;" in text, "ts: 具名函数留返回类型；接口登记到 { 为止；常量的初值换 $VALUE$")
    ok(kept["func"] == (2, 3), "ts: 两种块体箭头常量是同一种写法（export const … => {），只留一条（%s）" % (kept,))
    tq = "\n".join([
        "import type { FC } from \"react\";", "export type Handler = (req: Req) => Promise<Resp>;",
        "export interface Props { onChange: (value: string) => void; readonly id: string }",
        "export const useThing = useCallback(async (a: number) => { BIZ }, []);",
        "export const wrapped = useMemo(", "  () => { BIZ },", "  [],", ");",
        "export default function Page<T extends object>(props: React.FC<T> & { x: domain.Thing }) { BIZ }",
        "export enum Kind { A = \"A\", B = \"B\" }",
    ])
    text, kept, _, _, _, (h, props, onchange, thing, wrapped, page, kind), _ = _reg(tq, "d/page.tsx", "ts", [
        ("type_alias", "Handler", r"export type Handler", r";"),
        ("interface", "Props", r"export interface Props", r"}$"),
        ("property", "onChange", r"onChange: \(value", r"void;"),
        ("function", "useThing", r"export const useThing", r"\[\]\);"),
        ("function", "wrapped", r"export const wrapped", r"^\);$"),
        ("function", "Page", r"export default function Page", r"BIZ }"),
        ("enum", "Kind", r"export enum Kind", r"}$")])
    ok(not re.search(r"BIZ|React|domain|Thing|value|\"A\"", text),
       "ts: 限定名整段算一个类型（React.FC、domain.Thing）；属性里函数类型的参数表换 $PARAMS$；枚举体的字面量不进模板")
    ok("export type $TYPE_NAME$ = $END$;" in text and "export interface $TYPE_NAME$ { $END$ }" in text
       and "$FIELD_NAME$: ($PARAMS$) => void;" in text.split("\n") and "export enum $TYPE_NAME$ { $END$ }" in text,
       "ts: 类型别名登记到 = 为止；单行的接口体、枚举体收成一行，成员不带后面的兄弟成员")
    ok("export default function $METHOD_NAME$<T extends object>($PARAMS$) { $END$ }" in text,
       "ts: 泛型参数保留；参数表换 $PARAMS$")
    ok(decl_text(tq.split("\n"), thing, "ts", "page") == "export const $METHOD_NAME$ = useCallback(async ($PARAMS$) => { $END$ }"
       and decl_text(tq.split("\n"), wrapped, "ts", "page") == "export const $METHOD_NAME$ = useMemo(\n  () => { $END$ }",
       "ts: 包在外层调用里的箭头函数（useCallback(async (a) => {…})）参数表是 => 前那一组，外层的括号不动")
    # ---- 一行里有好几段声明：只取自己这一段。单行的类型体、同一行上的几个字段、单行类里的方法；
    #      同一行的成员也不再让容器类型被算成「嵌在函数里」
    def one(L, kind, name, path="d/p.tsx"):        # 只占一行的节点：名字在哪一行，范围就是那一行
        return _fn(path, kind, name, L, r"\b%s\b" % re.escape(name), r"\b%s\b" % re.escape(name))

    ol = ["export interface Props { onChange: (value: string) => void; readonly id: string }",
          "export interface Props2 { a: string; b: number }"]
    got = [decl_text(ol, one(ol, "property", nm), "ts", "p") for nm in ("onChange", "id", "a", "b")]
    ok(got == ["$FIELD_NAME$: ($PARAMS$) => void;", "readonly $FIELD_NAME$: string;", "$FIELD_NAME$: string;", "$FIELD_NAME$: number;"],
       "单行的类型体：成员只取自己那一段，不带上后面的兄弟成员与 }（%s）" % got)
    fl = ["interface X { foo(a: string): void; bar(): number }", "class Svc { ping(name: string) { BIZ } }"]
    got = [decl_text(fl, one(fl, k, nm), "ts", "x") for k, nm in (
        ("interface", "X"), ("method", "foo"), ("method", "bar"), ("class", "Svc"), ("method", "ping"))]
    ok(got == ["interface $TYPE_NAME$ { $END$ }", "$METHOD_NAME$($PARAMS$): void;", "$METHOD_NAME$(): number;",
               "class $TYPE_NAME$ { $END$ }", "$METHOD_NAME$($PARAMS$) { $END$ }"],
       "ts: 单行类型体里的函数成员登记得出来（原先整条静默丢掉）；最后一个成员没写 ; 也登记（%s）" % got)
    kl = ["class Holder {", "    interface Port { fun load(): Int }", "}"]
    text, kept, _, ds, _, _, _ = _reg("\n".join(kl) + "\n", "d/Holder.kt", "kotlin", [
        ("class", "Holder", r"\bHolder\b", r"^\}$"), ("class", "Port", r"\bPort\b", r"\bPort\b"), ("method", "load", r"\bload\b", r"\bload\b")])
    ok([n.name for n, _, _, _ in ds] == ["Holder", "Port", "load"] and kept == {"type": (1, 2), "func": (1, 1)}
       and "fun $METHOD_NAME$(): $TYPE$" in text,
       "kotlin: 单行接口里的函数成员登记得出来；带单行成员的容器类型不再被当成「嵌在函数里」丢掉（外层类与接口是同一种写法，只留一条）（%s）" % (kept,))
    jf = ["public class C {", "    private int x, y;", "    static final String A = \"SECRET_A\", B = \"SECRET_B\";", "}"]
    got = [decl_text(jf, one(jf, "field", nm, "d/C.java"), "java", "C") for nm in ("x", "y", "A", "B")]
    ok(got == ["private int $FIELD_NAME$;", "$FIELD_NAME$;", "static final String $FIELD_NAME$ = $VALUE$;", "$FIELD_NAME$ = $VALUE$;"],
       "java: 同一行上声明几个字段时各记各的，不带上兄弟字段的名字（%s）" % got)
    je = ["public enum Kind { A, B, C }"]
    got = [decl_text(je, one(je, "constant", nm, "d/Kind.java"), "java", "Kind") for nm in "ABC"]
    ok(got == ["$FIELD_NAME$"] * 3, "java: 单行枚举体里的常量各记各的（%s）" % got)
    tj = ["const routes = { a: 1, b: 2 };"]
    got = [decl_text(tj, one(tj, "property", nm), "ts", "tj") for nm in "ab"]
    ok(got == ["$FIELD_NAME$: $VALUE$;", "$FIELD_NAME$: $VALUE$;"] and decl_text(tj, one(tj, "constant", "routes"), "ts", "tj")
       == "const $FIELD_NAME$ = $VALUE$;", "ts: 对象字面量里的属性各记各的，外层的常量不受影响（%s）" % got)
    jl = ["class Ok { void a() { return A; } static int b() { return B; } }"]
    got = [decl_text(jl, one(jl, "method", nm, "d/Ok.java"), "java", "Ok") for nm in "ab"]
    ok(got == ["void $METHOD_NAME$() { $END$ }", "static int $METHOD_NAME$() { $END$ }"],
       "java: 单行类体里几个带体方法各记各的——前一个不把兄弟的真实源码带进模板（%s）" % got)
    al = ["public class Flags {", "    @Config", "    private int timeout, retries;", "}"]
    got = [decl_text(al, _fn("d/Flags.java", "field", nm, al, r"private int", r"\b%s\b" % nm), "java", "Flags")
           for nm in ("timeout", "retries")]
    ok(got == ["@Config\nprivate int $FIELD_NAME$;", "@Config\n$FIELD_NAME$;"],
       "java: 同一行几个字段截段时，声明上方的注解行不丢（%s）" % got)
    sl = "const h = () => { let t = prep(); use(t); }; const k = 1;"
    text, kept, _, ds, _, _, _ = _reg(sl + "\n", "d/sl.ts", "ts", [
        ("function", "h", r"const h", r";\s*$"), ("variable", "t", r"let t", r"let t"), ("constant", "k", r"const k", r"const k")])
    ok([n.name for n, _, _, _ in ds] == ["h", "k"],
       "ts: 单行函数体里的局部变量按列判成「嵌在函数里」不登记；同行的兄弟常量照常登记（%s）" % [n.name for n, _, _, _ in ds])

    # ---- 泛型：默认值里的 = 不是类型的右值；名字与参数表之间的 <…>、注解、constructor 不妨碍认出参数表
    gd = ["export interface Props<T = string> { size?: T }", "export type Handler<T = unknown> = (req: Req) => Promise<Resp>;",
          "interface P<T = Item> {}"]
    got = [decl_text(gd, one(gd, k, nm), "ts", "g") for k, nm in (
        ("interface", "Props"), ("type_alias", "Handler"), ("interface", "P"))]
    ok(got == ["export interface $TYPE_NAME$<T = string> { $END$ }", "export type $TYPE_NAME$<T = unknown> = $END$;",
               "interface $TYPE_NAME$<T = $TYPE$> { $END$ }"],
       "ts: 泛型的默认值 <T = string> 里的 = 不是右值——接口照样登记、类型别名到真正的 = 为止（%s）" % got)
    k4 = ["package demo", "", "data class Page<T>(val items: List<T>, val total: Long)",
          "class Service @Inject constructor(val db: Database) { fun find() = BIZ }",
          "class Derived(val a: Int) : Base(a), Iface {", "class Generic<T> : Base<T>() {"]
    got = [decl_text(k4, one(k4, "class", nm, "d/Page.kt"), "kotlin", "Page") for nm in ("Page", "Service", "Derived", "Generic")]
    ok(got[:2] == ["data class $NAME$<T>($PARAMS$)", "class $TYPE_NAME$ @Inject constructor($PARAMS$) { $END$ }"]
       and got[2].startswith("class $TYPE_NAME$($PARAMS$) : $TYPE$(") and got[3] == "class $TYPE_NAME$<T> : $TYPE$<T>() {\n    $END$\n}",
       "kotlin: 泛型类、带注解的主构造的参数表换 $PARAMS$（真实参数名不进模板）；父类的调用括号不换（%s）" % got)
    jr = ["package demo;", "", "public record Box<T extends Comparable<T>>(T value, int size) { public int doubled() { return BIZ } }"]
    got = [decl_text(jr, one(jr, "record", "Box", "d/Box.java"), "java", "Box"),
           decl_text(jr, one(jr, "method", "doubled", "d/Box.java"), "java", "Box")]
    ok(got == ["public record $NAME$<T extends Comparable<T>>($PARAMS$) {\n    $END$\n}", "public int $METHOD_NAME$() { $END$ }"],
       "java: 泛型 record 的参数表换 $PARAMS$；单行 record 体里的方法只取自己那一段（%s）" % got)

    # ---- JS 的正则字面量、跨行的模板串、单引号字符串、块注释：里面的括号不是代码，声明头停在真正的函数体 {
    lex = "\n".join([
        "export function clean(s: string) {", "  const u = s.replace(/}/g, '').trim() + BIZ_REGEX;", "  const w = x / y / z + BIZ_DIV;",
        "  return `${u}", "}; ${BIZ_TEMPLATE}`;", "}", "export function cut(s: string) {",
        "  return s.replace(')}', '').join(BIZ_QUOTE);", "}", "export function spaced(s: string) {", "  const re = /}/g;",
        "  return /}/.test(s.replace(re, '')) + BIZ_SPACE;", "}", "export function pick(s: string) {", "  const x = foo",
        "  return /}/.test(s) + BIZ_X;", "}", "export function pick2(s: string) {", "  const isBad = (t: string) =>",
        "    /}/.test(t)", "  return isBad(s) + BIZ_Y", "}", "export function noted(s: string) {", "  const a = foo /* c */",
        "  return /* c */ /}/.test(s) + BIZ_NOTE;", "}", ""])
    ll = lex.split("\n")
    ln = [_fn("d/lex.ts", "function", nm, ll, r"^export function %s" % nm, r"^}$")
         for nm in ("clean", "cut", "spaced", "pick", "pick2", "noted")]
    got = [decl_text(ll, n, "ts", "lex") for n in ln]
    ok(all(t == "export function $METHOD_NAME$($PARAMS$) {\n  $END$\n}" for t in got),
       "ts: 正则字面量、跨行模板串、单引号字符串、块注释里的括号不是代码，声明头停在真正的函数体 {（%s）" % got[0])
    ok("}" in "".join(c for _, _, c in code_chars(["{ x ` oops", "} BIZ"], 0, 1, "python"))
       and "}" not in "".join(c for _, _, c in code_chars(["{ x ` oops", "} BIZ"], 0, 1, "ts")),
       "code_chars: 反引号只在 ts / vue / go 里跨行，别的语言到行尾就复位")
    # ---- 嵌在函数里的变量不算声明；嵌在函数里的函数留着但排在后面
    nx = "export function outer() {\n  const inner = BIZ_INNER;\n  function deep() { return BIZ_DEEP }\n  return BIZ_OUTER\n}\nexport const TOP = BIZ_TOP\n"
    text, _, _, ds, _, _, _ = _reg(nx, "d/nest.ts", "ts", [
        ("function", "outer", r"export function outer", r"^\}$"),
        ("constant", "inner", r"const inner", r"BIZ_INNER;"),
        ("function", "deep", r"function deep", r"BIZ_DEEP }"),
        ("constant", "TOP", r"export const TOP", r"BIZ_TOP")])
    ok(not re.search(r"BIZ|inner|deep", text) and [(n.name, nested) for n, _, _, nested in ds] == [("outer", False), ("deep", True), ("TOP", False)],
       "嵌在函数里的变量不算声明；嵌在函数里的函数留着，但标了「嵌在函数里」、排在后面")

    # ---- top 3 怎么排
    text, kept, _, ds, _, (a, b, c, d, e, f), _ = _reg(RANK, "d/rank.ts", "ts", RANK_SPECS)
    got = [l for l in text.split("\n") if "$METHOD_NAME$" in l]
    ok(kept["func"] == (3, 6) and got == ["export function $METHOD_NAME$() { $END$ }", "export async function $METHOD_NAME$() { $END$ }",
                                          "export const $METHOD_NAME$ = () => { $END$ }"],
       "top 3：导出的在前，再按源码顺序；写法相同的（b 与 e）只留一条；不导出的（a、c）排不进前三（%s）" % got)
    key_of = {n.name: k for n, _, k, _ in ds}
    text2, kept2, _, _, _, _, _ = _reg(RANK, "d/rank.ts", "ts", RANK_SPECS, score={key_of["a"]: 9})
    got2 = [l for l in text2.split("\n") if "$METHOD_NAME$" in l]
    ok(kept2["func"][0] == 3 and got2[0] == "function $METHOD_NAME$() { $END$ }" and got2[1] == "export function $METHOD_NAME$() { $END$ }",
       "top 3：同类文件里出现得多的写法排前面，盖过「导出的在前」（%s）" % got2)
    ok(key_of["b"] == key_of["e"] and key_of["a"] != key_of["c"] and key_of["b"] != key_of["f"] and key_of["a"][4] is False and key_of["b"][4] is True,
       "写法键：注解、修饰词、可见性都相同才是同一种；export、async 算修饰词，导出与否也算")
    text3, _, used, _, _, _, _ = _reg(RANK, "d/rank.ts", "ts", RANK_SPECS, notes={a.key: ["- 什么时候用：内部函数"], b.key: ["- 什么时候用：对外接口"]})
    ok(used == {b.key} and "// [补注]（d/rank.ts::b）\n// - 什么时候用：对外接口\n\nexport function $METHOD_NAME$() { $END$ }" in text3
       and "内部函数" not in text3, "补注：登记了的声明，补注渲染在它上方；没登记的不渲染，由调用方附在模板末尾")
    text4, _, _, _, _, _, _ = _reg("export function other() { BIZ }\nfunction Thing() { BIZ }\n", "d/Thing.ts", "ts", [
        ("function", "other", r"export function other", r"BIZ }"), ("function", "Thing", r"function Thing", r"BIZ }")])
    ok("function $NAME$() { $END$ }" in text4 and "export function $METHOD_NAME$() { $END$ }" in text4
       and text4.index("function $NAME$()") < text4.index("export function $METHOD_NAME$()"), "与文件同名的主声明排最前，名字用 $NAME$")

    # ---- Go
    p = "d/transport.go"
    text, kept, _, _, _, (srv, new, tok), _ = _reg(GO_SAMPLE, p, "go", [
        ("struct", "Server", r"type Server struct", r"^\}$"),
        ("function", "New", r"^func New", r"^\}$"),
        ("function", "withToken", r"^func withToken", r"^\}$")])
    ok(not re.search(r"BIZ_|healthz|items|Handler", text), "go: 匿名函数体、路由字符串、结构体的成员都不进模板")
    ok("func $METHOD_NAME$($PARAMS$) *$TYPE$ {\n\t$END$\n}" in text and "func $METHOD_NAME$($PARAMS$) $TYPE$ {\n\t$END$\n}" in text
       and kept == {"type": (1, 1), "func": (2, 2)}, "go: 首字母大写的排前面；缩进单位（制表符）照原样；导出与否是两种写法（%s）" % (kept,))
    ok("type $TYPE_NAME$ struct {\n\t$END$\n}" in text, "go: 结构体登记到 { 为止")
    gi = "package store\n\ntype Store interface {\n\tGet(ctx context.Context, id string) (*Item, error)\n}\n\ntype Alias = other.Thing\n\nfunc (s *Redis) Close() error { return s.rdb.Close() }\n\nfunc strPtr(s string) *string { BIZ }\n"
    text, _, _, ds, _, (store, get, alias, close, sp), _ = _reg(gi, "d/store.go", "go", [
        ("interface", "Store", r"type Store interface", r"^\}$"),
        ("method", "Get", r"\tGet\(", r"error\)"),
        ("type_alias", "Alias", r"type Alias", r"Thing$"),
        ("method", "Close", r"func \(s \*Redis\) Close", r"Close\(\) \}"),
        ("function", "strPtr", r"func strPtr", r"BIZ \}")])
    ok(not re.search(r"BIZ|rdb|context|\bItem\b|other", text) and "$METHOD_NAME$($PARAMS$) (*$TYPE$, error)" in text,
       "go: 接口方法没有函数体，原样登记；多值返回的括号不当作参数表")
    ok("func (s *$TYPE$) $METHOD_NAME$() error { $END$ }" in text and "func $METHOD_NAME$($PARAMS$) *string { $END$ }" in text
       and "type $TYPE_NAME$ = $END$" in text, "go: 带接收者的方法、单行的函数体、类型别名")
    ok(ds[3][2][5] and not ds[4][2][5], "写法键：名字前有括号组（Go 的接收者）也算写法的一部分")
    # 内置类型表按语言分开：同名的东西在别的语言里是仓库自己的类型
    gs = "package domain\n\n// Error 领域错误。\ntype Error struct{ Code string }\n\nfunc (e *Error) Error() string { return BIZ_MSG }\n\nfunc New(code string) *Error { return BIZ_NEW }\n"
    text, _, _, _, _, _, _ = _reg(gs, "d/error.go", "go", [
        ("struct", "Error", r"^type Error struct", r"^type Error struct"),
        ("method", "Error", r"func \(e \*Error\) Error", r"BIZ_MSG \}"),
        ("function", "New", r"^func New", r"BIZ_NEW \}")])
    ok(not re.search(r"BIZ|\bError\b", text) and "func (e *$TYPE$) $METHOD_NAME$() string { $END$ }" in text
       and "func $METHOD_NAME$($PARAMS$) *$TYPE$ { $END$ }" in text and "type $TYPE_NAME$ struct{ $END$ }" in text,
       "go: 内置的是小写的 error——大写的 Error 是仓库自己的类型，换成 $TYPE$；与类型同名的方法照常登记")
    jres = ["public Result parse(String raw) { return BIZ }"]
    ok(decl_text(jres, _fn("d/R.java", "method", "parse", jres, r"public Result parse", r"BIZ }"), "java", "R")
       == "public $TYPE$ $METHOD_NAME$($PARAMS$) { $END$ }", "java: Result 不是 Java 的内置类型（多半是仓库自己的枚举），换成 $TYPE$")
    rres = ["pub fn load() -> Result<(), Error> { BIZ }"]
    ok(decl_text(rres, _fn("d/r.rs", "function", "load", rres, r"pub fn load", r"BIZ }"), "rust", "r")
       == "pub fn $METHOD_NAME$() -> Result<(), $TYPE$> { $END$ }", "rust: Result 是内置的，保留")

    # ---- Python
    p = "d/tasks.py"
    text, kept, _, _, _, (kc, pfn, hfn, tfn), _ = _reg(PY_SAMPLE, p, "python", [
        ("constant", "KEEP_CONST", r"^KEEP_CONST", r"^KEEP_CONST"),
        ("function", "ping", r"@router\.get", r'return \{"ok": True\}'),
        ("function", "helper", r"^def helper", r"return BIZ_HELPER"),
        ("function", "tail", r"^def tail", r"return BIZ_TAIL")])
    ok(not re.search(r"BIZ_|pong|KEEP_CONST|/ping", text), "py: 函数体、docstring、路由字符串都不进模板")
    ok('@router.get("$VALUE$")\nasync def $METHOD_NAME$($PARAMS$) -> dict:\n    $END$' in text, "py: 装饰器保留、路径换 $VALUE$、头到冒号为止")
    ok(text.startswith("# ── 变量") and kept["func"] == (2, 3) and "def $METHOD_NAME$():" in text,
       "py: 注释符是 #；带 async 的与不带的各一条，普通函数只留一条（%s）" % (kept,))
    pq = "def tail_q(x='(x'):\n    return BIZ_PYQ + x\n\n\ndef one(): return BIZ_ONE\n\n\nclass Port(Protocol):\n    async def get(self, k: str) -> bytes | None: ...\n"
    text, _, _, _, _, (tq_, one_fn, port, get), _ = _reg(pq, "d/pyq.py", "python", [
        ("function", "tail_q", r"^def tail_q", r"return BIZ_PYQ"),
        ("function", "one", r"^def one", r"BIZ_ONE"),
        ("class", "Port", r"^class Port", r"\.\.\.$"),
        ("method", "get", r"async def get", r"async def get")])
    ok(not re.search(r"BIZ", text) and "def $METHOD_NAME$($PARAMS$):\n    $END$" in text,
       "py: 单引号字符串里的括号不是代码；与 def 同一行的函数体不进模板")
    ok("class $TYPE_NAME$($TYPE$):" in text and "async def $METHOD_NAME$($PARAMS$) -> bytes | None:" in text,
       "py: 类的基类留着；省略号桩的函数体换成 $END$")
    text, _, _, _, _, _, _ = _reg("def calc(n: int = 10 // 3) -> int:\n    return BIZ_CALC\n", "d/calc.py", "python", [
        ("function", "calc", r"^def calc", r"BIZ_CALC")])
    ok(re.search(r"def \$(?:NAME|METHOD_NAME)\$\(\$PARAMS\$\) -> int:", text) and "BIZ" not in text,
       "py: 默认值里的整除 // 不是注释——这样的函数照样登记，不静默丢掉")
    ok("}" in "".join(c for _, _, c in code_chars(["{ x = 1 // 2 }"], 0, 0, "python", hash_comment=True))
       and "}" not in "".join(c for _, _, c in code_chars(["{ x = 1 // 2 }"], 0, 0, "ts")),
       "code_chars: Python 模式下 // 不截断这一行，别的语言照旧")

    # ---- Rust
    p = "d/commands.rs"
    text, kept, _, _, _, (getn, items, cfg, tfn), _ = _reg(RUST_SAMPLE, p, "rust", [
        ("function", "get_items", r"pub fn get_items", r"^\}$"),
        ("function", "items", r"^fn items", r"^fn items"),
        ("struct", "Config", r"^struct Config", r"^\}$"),
        ("function", "t_get_items", r"fn t_get_items", r"fn t_get_items")])
    ok(not re.search(r"BIZ_|AppState|#\[test\]", text), "rust: 函数体与内联测试模块都不进模板")
    ok("#[tauri::command]\npub fn $METHOD_NAME$($PARAMS$) -> Vec<String> {\n    $END$\n}" in text,
       "rust: 属性原样保留、doc 注释不进模板、生命周期所在的参数表换 $PARAMS$")
    ok("fn $METHOD_NAME$($PARAMS$) -> Vec<String> { $END$ }" in text and "struct $TYPE_NAME$ {\n    $END$\n}" in text
       and kept == {"type": (1, 1), "func": (2, 2)}, "rust: 单行的函数体；结构体到 { 为止；测试模块里的函数不登记（%s）" % (kept,))
    rs = "\n".join([
        "use std::collections::BTreeMap;", "#[derive(Debug, Clone)]", "#[serde(rename_all = \"camelCase\")]",
        "pub struct Item {", "    pub id: String,", "    cache: BTreeMap<&'a str, crate::model::Row>,", "}",
        "pub type Alias<T> = std::result::Result<T, MyError>;", "pub const MAX: usize = 42;",
        "pub async fn run<'a>(x: &'a str) -> rusqlite::Result<Vec<domain::Row>> where 'a: 'static { BIZ }",
    ])
    text, _, _, _, _, (item, id, cache, alias, mx, run), _ = _reg(rs, "d/item.rs", "rust", [
        ("struct", "Item", r"^#\[derive", r"^\}$"),
        ("variable", "id", r"pub id: String", r"String,"),
        ("variable", "cache", r"cache: BTreeMap", r"Row>,"),
        ("type_alias", "Alias", r"pub type Alias", r";"),
        ("constant", "MAX", r"pub const MAX", r";"),
        ("function", "run", r"pub async fn run", r"BIZ }")])
    ok(not re.search(r"BIZ|MyError|model|camelCase|domain", text), "rust: 限定名里的模块名、类型别名的右值、属性里的字面量都不进模板")
    ok("#[derive(Debug, Clone)]\n#[serde(rename_all = \"$VALUE$\")]\npub struct $TYPE_NAME$ {" in text
       and "pub type $TYPE_NAME$<T> = $END$;" in text, "rust: derive 的 trait 原样保留；serde 的参数换 $VALUE$；类型别名登记到 = 为止")
    ok("$FIELD_NAME$: $TYPE$<&'a str, $TYPE$>," in text and "pub const $FIELD_NAME$: usize = $VALUE$;" in text
       and "$TYPE$<Vec<$TYPE$>> where 'a: 'static { $END$ }" in text, "rust: 结构体字段算变量；生命周期不是字符串；限定名整段算一个类型")
    rt = ["pub fn items() -> Vec<String> { BIZ_ITEMS }", "#[cfg(test)] mod tests { #[test] fn ping_works() { assert!(true) } }"]
    ok(_rust_test_modules(rt) == [(1, 1)], "rust: 属性与 mod 写在同一行的测试模块也认出来")
    text, kept, _, ds, _, _, _ = _reg("\n".join(rt) + "\n", "d/one.rs", "rust", [
        ("function", "items", r"pub fn items", r"BIZ_ITEMS \}"), ("function", "ping_works", r"fn ping_works", r"fn ping_works")])
    ok([n.name for n, _, _, _ in ds] == ["items"] and kept == {"func": (1, 1)},
       "rust: 单行测试模块里的函数不登记，也不算进「共几个」（%s）" % (kept,))

    # ---- Kotlin
    kt = "\n".join([
        "package demo", "", "@Service", "class OrderService(", "    private val repo: OrderRepo,",
        ") : Base() {", "    val cache: Map<String, Order> = BIZ_CACHE", "    fun find(id: Long): Order? = BIZ_EXPR",
        "    suspend fun List<Order>.fresh(): List<Order> { return BIZ_BODY }", "    object Singleton { val x = BIZ_X }",
        "    interface Port { fun load(): Int }", "}",
    ])
    text, kept, _, _, _, (svc, cache, find, fresh), _ = _reg(kt, "d/OrderService.kt", "kotlin", [
        ("class", "OrderService", r"^class OrderService", r"^\}$"),
        ("field", "cache", r"val cache", r"BIZ_CACHE"),
        ("function", "find", r"fun find", r"BIZ_EXPR"),
        ("function", "fresh", r"suspend fun List<Order>", r"BIZ_BODY")])
    ok(not re.search(r"BIZ|OrderRepo|\bOrder\b", text), "kotlin: 表达式体、主构造的属性名、扩展函数的接收者类型都不进模板")
    ok("@Service\nclass $NAME$($PARAMS$) : $TYPE$() {" in text, "kotlin: 主构造的参数表换 $PARAMS$，父类换 $TYPE$")
    ok("fun $METHOD_NAME$($PARAMS$): $TYPE$? = $END$" in text and "suspend fun List<$TYPE$>.$METHOD_NAME$(): List<$TYPE$> { $END$ }" in text,
       "kotlin: 表达式体函数的 = 右边换 $END$")
    ok("object $TYPE_NAME$ {\n    $END$\n}" in text and kept["type"] == (2, 2),
       "kotlin: 索引不建节点的 object 扫出来登记；data class 不重复算（%s）" % (kept,))

    # ---- Vue 单文件组件
    p = "d/Reports.vue"
    text, _, _, _, _, (st, load, reset), _ = _reg(VUE_SAMPLE, p, "vue", [
        ("interface", "State", r"interface State", r"^\}$"),
        ("function", "load", r"async function load", r"^\}$"),
        ("function", "reset", r"const reset = \(\) => \{", r"^\};$")])
    ok(not re.search(r"BIZ_|<template|<style|defineProps|useStats|onMounted|ReportsView", text),
       "vue(<script setup>): 模板、样式、顶层语句、函数体都不进模板")
    ok("interface $TYPE_NAME$ {\n  $END$\n}" in text and "async function $METHOD_NAME$() {\n  $END$\n}" in text
       and "const $METHOD_NAME$ = () => {\n  $END$\n}" in text, "vue: 接口、函数声明、箭头函数各登记一条")
    text, _, _, _, _, _, _ = _reg(VUE_OPTIONS_SAMPLE, "d/UserList.vue", "vue", [("method", "query", r"query\(\) \{", r"^  \},$")])
    ok(not re.search(r"BIZ_|Dialog|visible|UserList", text) and "$METHOD_NAME$() {\n  $END$\n}" in text,
       "vue(选项式): 节点范围连带 `},` 的方法也登记得出来，选项对象的其余内容不进模板")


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
    def safe(fn, *a):                           # 别人维护的文件手改坏了：调用不能裸崩，崩了就把异常名交给断言
        try:
            return fn(*a)
        except (AttributeError, TypeError, ValueError) as e:
            return "!!" + type(e).__name__

    got = [safe(pages_json, '{"pages": null, "subPackages": [{"root": "p"}, "typo", {"root": "q", "pages": null}, 7]}'),
           safe(pages_json, '{"pages": [{"path": "a"}, "x"], "subPackages": {"pkg": {"pages": [{"path": "b"}]}}}')]
    ok(got == [[], ["a"]],
       "routes: pages.json 手改坏了（分包里混进字符串、pages 写成 null、subPackages 写成对象）不裸崩——坏掉的条目跳过，其余照读（%s）" % got)
    from .routes import _aliases
    from . import routes as routes_mod
    with _tmp("kw-selftest-alias-") as alias_home:                                        # tsconfig 是别人维护的文件：常见到 compilerOptions、paths 写成 null 的空壳
        (alias_home / "tsconfig.json").write_text('{"compilerOptions": null}', encoding="utf-8")
        (alias_home / "admin").mkdir()
        (alias_home / "admin/jsconfig.json").write_text(
            '{"compilerOptions": {"paths": {"@/*": null, "@lib/*": ["src/lib/*", 7]}}}', encoding="utf-8")
        routes_mod._ALIAS.clear()
        got = safe(_aliases, alias_home, "admin/src/x.ts")
        ok(got == [("@lib/*", ["admin/src/lib/*"])],
           "routes: tsconfig / jsconfig 的 compilerOptions、paths、某条别名写成了 null——不裸崩，坏掉的别名跳过（%s）" % got)
        (alias_home / "admin/deep").mkdir()
        (alias_home / "admin/deep/tsconfig.json").write_text('{"compilerOptions": {"paths": "@/*"}}', encoding="utf-8")
        (alias_home / "admin/deep/jsconfig.json").write_text('{"compilerOptions": "oops"}', encoding="utf-8")
        routes_mod._ALIAS.clear()
        got = safe(_aliases, alias_home, "admin/deep/src/x.ts")
        ok(got == [("@lib/*", ["admin/src/lib/*"])],
           "routes: compilerOptions / paths 手改成真值非对象（字符串）——当没配，不 AttributeError 裸崩（%s）" % got)
    routes_mod._ALIAS.clear()
    ok(_strip_json('{"t": "A,}B", "arr": ["a",], // c\n}') == '{"t": "A,}B", "arr": ["a"] \n}',
       "routes: 去尾逗号、去注释只动字符串外面的")
    ok(_strip_json("[1, 2,]") == "[1, 2]", "routes: 第一个字符串之前的尾逗号也去")
    from .entries import _plugin_names, register_prefixes
    ok(_plugin_names("ns.wrap(routes)") == ["routes", "ns"]
       and _plugin_names("routes /* 主路由 */") == ["routes"]
       and _plugin_names("adminRoutes(deps)") == ["adminRoutes", "deps"]
       and _plugin_names("async (fastify) => {}") == [],
       "entries: register 首参认点号调用头与注释尾巴——点号调用的内层实参排前面（带限定的调用头多半是包装工具）；箭头函数照旧不认")
    with _tmp("kw-selftest-prefix2-") as pr:                                # 工厂与它的依赖都解析到库内文件：前缀只挂工厂的路由文件
        (pr / "routes").mkdir()
        (pr / "routes/admin.ts").write_text("export const adminRoutes = (d) => (app) => {};\n", encoding="utf-8")
        (pr / "routes/deps.ts").write_text("export const deps = 1;\n", encoding="utf-8")
        (pr / "server.ts").write_text('import { adminRoutes } from "./routes/admin.js";\n'
                                      'import { deps } from "./routes/deps.js";\n'
                                      'app.register(adminRoutes(deps), { prefix: "/v10" });\n', encoding="utf-8")
        got = register_prefixes(pr, ["server.ts", "routes/admin.ts", "routes/deps.ts"])
        ok(got == {"routes/admin.ts": ["/v10"]},
           "entries: adminRoutes(deps) 两段都解析到库内文件时认第一个——前缀不挂到依赖文件上（%s）" % got)


def _t_evidence(ok):
    """证据的解析与行号漂移（纯函数）；卡片的开头、链接检查、proto / OpenAPI 契约索引（临时目录里的小仓库）。"""
    base = "knowledge/cards/frontend/app"
    text = ("[p](../../../../app/%28app%29/page.tsx#L1-L3) 见 `src/a.rs:L2-L2` 与 [a](../../../../src/a.rs#L2-L2)、"
            "[b](../../../../src/a.rs#L3-L3)；`my dir/Foo.java:L3-L5`\n")
    refs = parse_refs(text, base)
    ok([r[:3] for r in refs] == [("app/(app)/page.tsx", 1, 3), ("my dir/Foo.java", 3, 5), ("src/a.rs", 2, 2), ("src/a.rs", 3, 3)],
       "evidence: 链接里的转义解回来、带空格的反引号路径也认、同一行段的两种写法算一条（%s）" % [r[:3] for r in refs])
    moved = apply_drift(text, [(("src/a.rs", 2, 2, "", True), 4)], base)
    ok("`src/a.rs:L4`" in moved and "#L4)" in moved and "L2" not in moved and "#L3-L3)" in moved,
       "evidence: 行号漂移时同一行段的链接与反引号两种写法都改到")
    labeled = ("见 [a.rs:L2-L3](src/a.rs#L2-L3) 与 [b.rs:L2](src/a.rs#L2)、[别的说明:L9](src/a.rs#L3-L3)；"
               "[c.rs:L3-L3](src/a.rs#L3-L3) 与 [L3-L3](src/a.rs#L3-L3)")
    got = apply_drift(labeled, [(("src/a.rs", 2, 3, "", True), 5), (("src/a.rs", 2, 2, "", True), 7),
                                (("src/a.rs", 3, 3, "", True), 9)], ".")
    ok("[a.rs:L5-L6](src/a.rs#L5-L6)" in got and "[b.rs:L7](src/a.rs#L7)" in got and "[c.rs:L9](src/a.rs#L9)" in got
       and " [L9](src/a.rs#L9)" in got and "[别的说明:L9](src/a.rs#L9)" in got and "L2" not in got,
       "evidence: 链接文字里照卡片模板重复了一遍行号的（[文件:L起-L止](路径#L起-L止)，或只有行号的 [L起-L止]），漂移时跟锚点一起改；"
       "文字里的行号与这条证据对不上的（引的是别处的行号）不动（%s）" % got)
    healed, n = heal_labels("见 [a.rs:L2-L3](src/a.rs#L5-L6)、[L2](src/a.rs#L7) 与 `a.rs:L2`", ".")
    ok(healed == "见 [a.rs:L5-L6](src/a.rs#L5-L6)、[L7](src/a.rs#L7) 与 `a.rs:L2`" and n == 2,
       "evidence: 文字里的行号与锚点对不上的链接按锚点改齐；反引号写法的不归它管（%s）" % healed)
    healed, n = heal_labels("见 [历史位置:L9](src/a.rs#L3-L3) 与 [a.rs:L9](src/a.rs#L3-L3)、[L9](src/a.rs#L3-L3)", ".")
    ok(healed == "见 [历史位置:L9](src/a.rs#L3-L3) 与 [a.rs:L3](src/a.rs#L3-L3)、[L3](src/a.rs#L3-L3)" and n == 2,
       "evidence: heal 只认模板写法的标签（纯行号、或文件名与锚点文件对得上）——有意交叉引用别处行号的标签不改写，"
       "与 apply_drift「引的是别处行号的不动」同一条口径（%s）" % healed)
    wrapped = "见 [a.rs:L2-L2\n](src/a.rs#L2-L2)"
    ok(apply_drift(wrapped, [(("src/a.rs", 2, 2, "", True), 4)], ".") == "见 [a.rs:L4\n](src/a.rs#L4)"
       and heal_labels("见 [a.rs:L2-L2\n](src/a.rs#L4)", ".") == ("见 [a.rs:L4\n](src/a.rs#L4)", 1),
       "evidence: 标签与链接之间折了行的，换行原样保住——$ 锚在行尾换行之前 matched，尾巴要接回去")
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
    with _tmp("kw-selftest-wide-") as d:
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
        text = skel + "见 [b](../../nope.txt#L1-L2)。\n"
        LINE_CACHE.clear()
        card.write_text(text, encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "unstamped" and st[1] == {} and "指向的行段已不存在" in (st[3] or ""),
           "evidence: 没盖戳的卡链接指空 → 还是「待盖戳」、毛病写进说明、证据表给空的（--write 靠它知道不给这张盖戳）——"
           "不说「过期」，它没有可过的指纹（%s）" % st[3])
        # ---- 入口索引页的链接不带行号、不是证据，指纹管不到：索引页改名、合并之后卡片照样「新鲜」，只有体检的链接检查报
        (d / "knowledge/entries/backend/svc").mkdir(parents=True)
        (d / "knowledge/entries/backend/svc/Here.md").write_text("# 页\n", encoding="utf-8")
        (d / "src.txt").write_text("one\n", encoding="utf-8")
        text = skel + ("见 [b](../../src.txt#L1-L1) 与 [在的](../entries/backend/svc/Here.md)、"
                       "[没了](../entries/backend/svc/Gone.md#接口)；代码块里的不算：\n\n```\n](../entries/backend/svc/In Fence.md)\n```\n")
        LINE_CACHE.clear()
        card.write_text(text, encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "unstamped" and st[1] == {} and "入口索引页链接先要能解析" in (st[3] or "") and "Gone.md" in (st[3] or ""),
           "evidence: 没盖戳的卡指向不存在的入口索引页 → 还是「待盖戳」、说明里点名、证据表给空的——盖了戳它就成了一张永远"
           "「新鲜」的坏链卡；围栏里的链接、指向别处的链接不管（%s）" % st[3])
        st = inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(text), "evidence": {"src.txt:L1-L1": range_hash(["one\n"], 1, 1)}})
        ok(st[0] == "stale" and st[1] == {} and "入口索引页链接指向的页面已不存在" in (st[3] or "") and "Gone.md" in (st[3] or ""),
           "evidence: 盖过戳的卡，入口索引页被改名、合并之后 → 「过期」并点名是哪个链接——内容未必过期，改指链接再盖戳即可，"
           "不用整卡重写（%s）" % st[3])
        text = text.replace("[没了](../entries/backend/svc/Gone.md#接口)", "[挪了](../entries/backend/svc/Here.md)")
        LINE_CACHE.clear()
        card.write_text(text, encoding="utf-8")
        ok(inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(text), "evidence": {"src.txt:L1-L1": range_hash(["one\n"], 1, 1)}})[0]
           == "fresh", "evidence: 把失效的链接改指到现在的页面、重新盖戳 → 回到「新鲜」")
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
        (d / "links").mkdir()
        for name in ("订单(新).md", "x(1).md"):                     # 文件名里带成对的括号：GitHub 上 [..](x(1).md) 点得开
            (d / "links" / name).write_text("# t\n", encoding="utf-8")
        (d / "links/l.md").write_text('[a](订单(新).md) [b](x(1).md "T") [c](gone(1).md) [d](https://x.org/Foo_(bar))\n',
                                     encoding="utf-8")
        ok([f["url"] for f in check_links(d, ["links/l.md"])] == ["gone(1).md"],
           "links: 目标里成对的括号是路径的一部分——不再截在第一个「)」误报目标不存在（那算硬失败）；真不存在的照报（%s）"
           % check_links(d, ["links/l.md"]))
        (d / "links/l.md").write_text('[![徽章](b.svg)](订单(新).md) [![徽章](b.svg)](gone(1).md) ![图](nope.png)\n', encoding="utf-8")
        ok([f["url"] for f in check_links(d, ["links/l.md"])] == ["gone(1).md"],
           "links: 链接文字是一张图（[![徽章](b.svg)](页.md)）——查的是外层的目标；图的路径不当成链接报，纯图片照旧不查（%s）"
           % check_links(d, ["links/l.md"]))
        (d / "links/s.md").write_text(
            '---\nokf_version: "0.2"\n---\n接口约定\n=====\n\n正文\n\n小节\n-----\n\n```\n围栏里\n===\n```\n\n## 真 ATX\n',
            encoding="utf-8")
        (d / "links/l.md").write_text(
            "# 主干流程\n\n[a](#主干流程) [b](#没有的) [c](s.md#接口约定) [d](s.md#小节) [e](s.md#围栏里) [f](s.md#okf_version-02) [g](s.md#真-atx)\n",
            encoding="utf-8")
        ok([f["url"] for f in check_links(d, ["links/l.md"])] == ["#没有的", "s.md#围栏里", "s.md#okf_version-02"],
           "links: 同页锚点（#x）照查；setext 标题（正文行 + 下一行 === / ---）也是锚点——围栏里的、YAML front matter 里的行不算标题（%s）"
           % check_links(d, ["links/l.md"]))
        (d / "svc.proto").write_text(
            "service Ord {\n"
            "  rpc A(Req) returns (Res) { option (google.api.http) = { post: \"/a\" body: \"*\" }; }\n"
            "  rpc B(Req) returns (Res);\n"
            "}\n", encoding="utf-8")
        ok(sorted(proto_rpc_index(d, ["svc.proto"])) == [("Ord", "a"), ("Ord", "b")],
           "proto: 块式 rpc（带 option）自己的 } 不再把 service 关掉——后面的 rpc 也在契约里（%s）"
           % sorted(proto_rpc_index(d, ["svc.proto"])))
        ok(proto_rpc_index(d, ["svc.proto"]) == {("Ord", "a"): [("svc.proto", 2, "A")], ("Ord", "b"): [("svc.proto", 3, "B")]},
           "proto: 键按小写对齐、值里留着 proto 里声明的原名——页面打印的原名才能在 proto 里 grep 到（%s）"
           % proto_rpc_index(d, ["svc.proto"]))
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
    LINE_CACHE.clear()


def _t_registry(ok):
    """登记表认入口的写法、默认提议的功能 id、入口 id 与索引器取反行；外加读登记表、清单、配置的几处口径——手写数据与临时目录，不依赖夹具仓。"""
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
    tg = [g(id="bk", module="svc", tier="backend", entries=[entry("svc")]),
          g(id="fr", module="app", tier="frontend", entries=[entry("app")])]
    ti = entry_index(tg)
    by_order, _ = check_registry({"features": [{"id": "x", "title": "X",
                                                "entries": [ref_of(entry("svc"), ti), ref_of(entry("app"), ti)]}]}, tg)
    declared, _ = check_registry({"features": [{"id": "x", "title": "X", "tier": "frontend",
                                                "entries": [ref_of(entry("svc"), ti), ref_of(entry("app"), ti)]}]}, tg)
    ok(by_order[0]["card"].startswith("knowledge/cards/backend/") and declared[0]["card"].startswith("knowledge/cards/frontend/"),
       "cards: 跨档功能的卡落在哪一档——不声明时跟着第一条入口（调 entries 顺序就会「放错位置」），"
       "登记表里写 tier 就写死（%s → %s）" % (by_order[0]["card"], declared[0]["card"]))
    # 手改坏的登记表：tier 不是字符串、档名拼错、入口不是字符串——记进 problems、卡不落进孤儿目录、不裸崩；
    # 不传 tiers 也照样查档名：体检与 resolve 走的就是这条路，只让 cards 命令拦的话它们报 ok
    one_ref = [ref_of(entry("svc"), ti)]

    def shapes(reg):                            # 修之前：tier 是列表、入口不是字符串都会裸崩
        try:
            return check_registry(reg, tg)
        except (AttributeError, TypeError, ValueError) as e:
            return "!!" + type(e).__name__, {}
    list_tier, p1 = shapes({"features": [{"id": "x", "title": "X", "tier": ["backend"], "entries": one_ref}]})
    typo_tier, p2 = shapes({"features": [{"id": "x", "title": "X", "tier": "backend2", "entries": one_ref}]})
    non_str, p3 = shapes({"features": [{"id": "x", "title": "X", "entries": one_ref + [1, ""]}]})
    ok(not isinstance(list_tier, str) and p1["bad_tier"] == ["x → ['backend']"]
       and list_tier[0]["card"].startswith("knowledge/cards/backend/") and p2["bad_tier"] == ["x → backend2"]
       and typo_tier[0]["card"].startswith("knowledge/cards/backend/") and p3["unknown"] == ["x → 1", "x → ''"]
       and len(non_str[0]["picked"]) == 1 and typo_tier[0]["wrong"] and non_str[0]["wrong"] and list_tier[0]["wrong"]
       and not by_order[0]["wrong"],
       "cards: 登记表里 tier 不是字符串、档名拼错、入口不是字符串——都报出来，卡落回入口自己那一档，不落孤儿目录（%s | %s | %s）"
       % (list_tier, p2.get("bad_tier"), p3.get("unknown")))
    scalar, p4 = shapes({"features": [{"id": "x", "title": 42, "entries": "get_items"}]})
    ok(not isinstance(scalar, str) and p4["unknown"] == ["x → 'get_items'"] and scalar[0]["refs"] == []
       and scalar[0]["title"] == "x" and scalar[0]["wrong"],
       "cards: entries 整个写成标量、title 不是字符串——记「登记表写错」，refs 归空、标题回落到 id，"
       "缺卡清单不再裸崩或把字符串逐字符印出来（%s）" % (scalar[0] if not isinstance(scalar, str) else scalar,))
    ok(non_str[0]["refs"] == one_ref,
       "cards: 手改进 entries 的数字/空串不再留在 refs 里——缺卡清单拼「入口」列时 join 不到 TypeError（%s）" % non_str[0]["refs"])
    empty_tier, p5 = shapes({"features": [{"id": "x", "title": "X", "tier": "", "entries": one_ref}]})
    ok(not isinstance(empty_tier, str) and p5["bad_tier"] == ["x → "],
       "cards: 功能声明空串 tier 同样报 bad_tier——不报的话卡落在哪一档取决于 entries 顺序（%s）" % p5.get("bad_tier"))
    _, p6 = check_registry({"tiers": ["frontend"], "features": []}, tg)
    _, p7 = check_registry({"tiers": ["fronted"], "features": []}, tg)      # 手滑拼错
    ok(not p6["bad_want"] and p7["bad_want"] == ["fronted"],
       "cards: 登记表顶层 tiers 拼错档 id（fronted）报「登记表写错」——放过去的话没归功能的入口会被静默清零（%s）" % p7["bad_want"])
    ok(ID_RE.match("pay") and not ID_RE.match("pay\n") and not ID_RE.match("Pay"),
       "cards: 功能 id 带行尾换行不认——$ 还匹配换行之前，会溜进卡片文件名、状态表与缺卡清单的表格行")
    from .cards import entries_stale, more
    ok(entries_stale({"tiers": ["frontend"]}, [{"tier": None}])
       and not entries_stale({"tiers": ["frontend"]}, [{"tier": "frontend"}])
       and not entries_stale({}, [{"tier": None}]) and not entries_stale({"tiers": ["frontend"]}, []),
       "cards: 登记表指定的档在入口索引里一条入口都没有（entries.json 早于 wiki.json 配档）→ 认得出，指路重扫")
    ok(more(["a", "b"], 2) == "a、b" and more(list("abcd"), 2) == "a、b …共 4 处",
       "cards: 清单截断带「…共 N」尾注——裸截断会让长清单看起来像已经列全（%s）" % more(list("abcd"), 2))
    with _tmp("kw-selftest-reg-") as dr:
        from .cards import load_registry as load_cards_registry      # 与 stacks.load_registry（栈登记表）重名，起个别名
        (dr / "knowledge").mkdir()
        (dr / CARDS_NAME).write_text('{"tiers": "frontend", "features": [], "skip": {}}', encoding="utf-8")
        msg = _err(load_cards_registry, dr)
        ok("tiers" in msg and "列表" in msg,
           "cards: 登记表的 tiers 写成字符串——读登记表时一句话拦下，不逐字符拆成档名、让 uncovered 静默归零（%s）" % msg)
        (dr / CARDS_NAME).write_text('{"features": [], "skip": {"run": 5}}', encoding="utf-8")
        msg2 = _err(load_cards_registry, dr)
        ok("skip" in msg2 and "字符串" in msg2,
           "cards: skip 的理由写成数字——读登记表时一句话拦下，resolve 拼一句话时不 TypeError 裸崩（%s）" % msg2)
    from .render import topic_lines
    ok(topic_lines({("sql-migration", "."): 58, ("rust-tauri", "apps/desktop"): 140})
       == ["- rust-tauri · apps/desktop：140 个入口", "- sql-migration · （仓库根）：58 个入口"],
       "render: 候选主题入口多的在前，根模块显示成（仓库根）而不是一个孤零零的点")
    from .render import code_areas
    areas = code_areas(["db/migrations/V1__init.sql", "svc/pom.xml", "api/a.proto"], {"modules": ["db", "svc", "api"]})
    ok(areas == ["db", "api"],
       "render: 只有迁移、proto 的模块也算有代码——它们的入口就在候选主题行里，不能从模块清单里掉出去；"
       "只有清单文件的模块不算；modules 写成字符串也认（%s）" % areas)
    from . import stacks as stacks_mod
    with _tmp("kw-selftest-stack-") as tmp:
        (tmp / "stacks").mkdir()
        (tmp / "stacks" / "s.json").write_text(            # 手写的栈：页面 glob 写成了单个字符串
            '{"id": "s", "page_file_glob": "**/*.vue", "page_file_skip_glob": "**/Modal.vue", "entry_file_glob": "**/*Command.kt",'
            ' "suspect_file_glob": "**/*Mapper.kt", "route_file_glob": "**/routes/*.ts", "ignore_globs": "**/generated/**",'
            ' "entries": [{"kind": "http_route", "file_glob": "**/*.kt", "table_glob": "**/routes.ts"}]}', encoding="utf-8")
        home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
        try:
            st = load_registry()[0]
        finally:
            stacks_mod.KW_HOME = home
        ok(st["page_file_glob"] == ["**/*.vue"] and st["page_file_skip_glob"] == ["**/Modal.vue"],
           "stacks: 登记表里的页面 glob 写成单个字符串也认——读进来就归成列表，下游不当 TypeError 裸崩（%s）" % st)
        ok(all(st[k] == v for k, v in (("entry_file_glob", ["**/*Command.kt"]), ("suspect_file_glob", ["**/*Mapper.kt"]),
                                       ("route_file_glob", ["**/routes/*.ts"]), ("ignore_globs", ["**/generated/**"])))
           and st["entries"][0]["file_glob"] == ["**/*.kt"] and st["entries"][0]["table_glob"] == ["**/routes.ts"],
           "stacks: 登记表里别的 glob（entry_file_glob、suspect_file_glob、route_file_glob、ignore_globs、入口的 file_glob）"
           "写成单个字符串也归成列表——不归的话字符串被逐字符当成 glob，带 * 的匹配所有文件（%s）" % st)
        # 非 glob 的列表键同口径归一；fallback 是请用户手补的部分，拼错键名/正则读进来就一句话
        (tmp / "stacks" / "u.json").write_text(
            '{"id": "u", "imports": "flask", "entries": [{"kind": "scheduled", "source": "annot", "annotations": "Scheduled",'
            ' "node_kinds": "method", "imports_exclude": "express",'
            ' "fallback": {"pattern": "@Scheduled", "file_glob": "**/*.py", "trigger": "{line}"}}]}', encoding="utf-8")
        home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
        try:
            su = next(s for s in load_registry() if s["id"] == "u")
        finally:
            stacks_mod.KW_HOME = home
        ok(su["imports"] == ["flask"] and su["entries"][0]["annotations"] == ["Scheduled"]
           and su["entries"][0]["node_kinds"] == ["method"] and su["entries"][0]["imports_exclude"] == ["express"],
           "stacks: 非 glob 的列表键（imports、annotations、node_kinds、imports_exclude）写成单个字符串也归成列表——"
           "不归的话字符串被逐字符迭代（annotations: \"Scheduled\" 成了 ['S','c',…]），整类入口静默归零（%s）" % su["entries"][0])
        wrong2 = []
        for want, text in (("annotations", '{"id": "v", "entries": [{"kind": "s", "source": "annot", "annotations": {"a": 1}}]}'),
                           ("fallback", '{"id": "v", "entries": [{"kind": "s", "fallback": {"file_glob": "**/*.ts", "regexp": "x"}}]}'),
                           ("fallback", '{"id": "v", "entries": [{"kind": "s", "fallback": "**/*.ts"}]}'),
                           ("fallback 的正则", '{"id": "v", "entries": [{"kind": "s", "fallback": {"pattern": "(", "file_glob": "**/*.ts"}}]}'),
                           ("route", '{"id": "v", "entries": [{"kind": "http_route", "source": "route",'
                                     ' "fallback": {"pattern": "a", "file_glob": "**/*.ts"}},'
                                     ' {"kind": "page_route", "source": "route",'
                                     ' "fallback": {"pattern": "b", "file_glob": "**/*.ts"}}]}')):
            (tmp / "stacks" / "v.json").write_text(text, encoding="utf-8")
            home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
            try:
                said = _err(load_registry)
            finally:
                stacks_mod.KW_HOME = home
            if "v.json" not in said or want not in said:
                wrong2.append((want, said))
        (tmp / "stacks" / "v.json").unlink()
        ok(not wrong2,
           "stacks: 入口的列表键形状不对、fallback 拼错键名（\"regexp\"）/ 写成字符串 / 正则写错——读登记表就一句话，"
           "不是扫到一半 KeyError、re.error 裸堆栈（%s）" % wrong2)
        (tmp / "stacks" / "t.json").write_text('{"id": "t", "entry_file_glob": {"glob": "**/x.kt"}}', encoding="utf-8")
        home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
        try:
            said = _err(load_registry)
        finally:
            stacks_mod.KW_HOME = home
        ok("entry_file_glob" in said and "t.json" in said,
           "stacks: 登记表里的 glob 写成了别的形状——给一句话，不悄悄当成没写（%s）" % said)
        wrong = []                    # 手写的识别规则：漏了 file、规则列表写成了对象、正则写错
        for want, text in (("detect 第 1 条", '{"id": "r", "detect": [{"contains": "ember"}]}'),
                           ("detect 要是规则列表", '{"id": "r", "detect": {"file": "**/x.ts", "contains": "ember"}}'),
                           ("detect 第 1 条的 contains", '{"id": "r", "detect": [{"file": "**/x.ts", "contains": "emb("}]}'),
                           ("code_detect", '{"id": "r", "code_detect": ["from emb("]}')):
            (tmp / "stacks" / "r.json").write_text(text, encoding="utf-8")
            home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
            try:
                said = _err(load_registry)
            finally:
                stacks_mod.KW_HOME = home
            if "r.json" not in said or want not in said:
                wrong.append((want, said))
        ok(not wrong, "stacks: 手写的识别规则缺 file、detect 写成了对象、正则写错——读登记表时一句话点名，"
                      "不在认栈时裸崩（KeyError / re.error）（%s）" % wrong)
    ids = [f["id"] for f in propose_registry(
        [_page("a", "src/views/订单管理/index.vue"), _page("b", "src/views/收货地址/index.vue")], {})["features"]]
    ok(all(ID_RE.match(i) for i in ids) and len(set(ids)) == 2,
       "cards: 默认提议的功能 id 只含小写字母、数字、连字符；纯中文的组名分不开时用短哈希（%s）" % ids)
    page = missing_page([("big", "入口很多", 9, "、".join("e%d" % i for i in range(9))), ("one", "入口一个", 1, "only")])
    ok("| `big` | 入口很多 | 9 | e0、e1、e2、e3、e4 …共 9 条 |" in page and "| `one` | 入口一个 | 1 | only |" in page,
       "cards: 缺卡清单的「入口」列只列前 5 个名字、其余写「共 N 条」——三百多个功能时这一列不再把文件撑到上百 KB（%s）"
       % page.strip().split("\n")[-2:])
    fake = {"tiers": [], "features": [{"id": "f%02d" % i, "title": "t%d" % i, "entries": ["e%d" % i]} for i in range(45)]}
    from .cards import propose_by
    class _NoGraph:                    # graph 必填：没有索引的调用方传个空节点表——标题算不出、id 照常分派
        nodes = {}
        def enclosing_class(self, node):
            return None
    def grp(gid, gname, stack, module, tier, group):
        e = {"id": gid, "kind": "http_route", "trigger": "GET /x", "title": "", "file": group, "line": 1, "end_line": 1,
             "handler": group if "/src/views/" in group else gname, "handler_id": "", "signature": "", "has_doc": False,
             "container": False, "source": "regex"}
        return {"id": gid, "group": group, "group_name": gname, "module": module, "stack": stack, "tier": tier,
                "title": gname, "file": group, "files": [group], "entries": [e]}
    bg = [grp("b1", "UserController", "java-spring", "svc/yudao-module-svc-server", "backend",
              "cn.demo.svc.controller.admin.user::UserController"),
          grp("b2", "DeptController", "java-spring", "svc/yudao-module-svc-server", "backend",
              "cn.demo.svc.controller.admin.dept::DeptController"),
          grp("b3", "DeptApi", "java-spring", "svc/yudao-module-svc-api", "backend",
              "cn.demo.svc.api.dept::DeptApi"),
          grp("w1", "WebController", "java-spring", "web/yudao-module-web-server", "backend",
              "cn.demo.web.controller.admin.page::WebController"),
          grp("f1", "index.vue", "ts-vue", "ui", "frontend", "ui/src/views/system/user/index.vue"),
          grp("f2", "index.vue", "ts-vue", "ui", "frontend", "ui/src/views/system/role/index.vue")]
    pkg = propose_by(bg, {"tiers": [{"id": "frontend"}, {"id": "backend"}]}, _NoGraph(), ".", "package")
    ids = [f["id"] for f in pkg["features"]]
    ok(pkg["tiers"] == ["frontend", "backend"],
       "cards --by: 草案盖全部档，tiers 列全——只写第一档的话，别的档的入口没归功能也不报（%s）" % pkg["tiers"])
    ok("svc-user" in ids and "svc-dept" in ids and "fe-system-user" in ids and "fe-system-role" in ids,
       "cards --by package: 按「模块 × 域」与 views 的两级目录分派；模块短名去掉全体共有的前缀（yudao-module-）、"
       "与兄弟模块共有的 -server 后缀，前端 id 去扩展名、转小写（%s）" % ids)
    ok("UserController" in (pkg["features"][ids.index("svc-user")].get("entry_controllers") or []),
       "cards --by package: 每个功能带它装了哪些控制器类——切错了（比如岗位的控制器放在 dept 包里）一眼能看见")
    # propose_by 的守门：认不出的路由/布局不再全并进 fe-shell、中文折叠撞名拆开、同名模块带父目录、前端档改了名也认得
    def fe_grp(gid, path, trigger, tier="frontend"):
        e = {"id": gid, "kind": "page", "trigger": trigger, "title": "", "file": path, "line": 1, "end_line": 1,
             "handler": path, "handler_id": "", "signature": "", "has_doc": False, "container": False, "source": "regex"}
        return {"id": gid, "group": path, "group_name": path.rsplit("/", 1)[-1], "module": "ui", "stack": "ts-vue",
                "tier": tier, "title": "", "file": path, "files": [path], "entries": [e]}
    rt = propose_by([fe_grp("r1", "ui/src/views/crm/product/index.vue", "ui/src/views/crm/product/index.vue"),   # trigger 是文件路径
                     fe_grp("r2", "ui/src/views/hr/emp/index.vue", "GET /pms")],                                 # 单段路由
                    {"tiers": [{"id": "frontend"}]}, _NoGraph(), ".", "route")
    rids = [f["id"] for f in rt["features"]]
    ok("fe-crm-product" in rids and "fe-hr-emp" in rids and "fe-shell" not in rids,
       "cards --by route: trigger 是文件路径、单段路由这类认不出路由的入口按页面目录派生 id，不再全并进一个 fe-shell（%s）" % rids)
    cn = propose_by([fe_grp("c1", "src/views/订单管理/list.vue", "GET /a"), fe_grp("c2", "src/views/用户中心/list.vue", "GET /b")],
                    {"tiers": [{"id": "frontend"}]}, _NoGraph(), ".", "package")
    cids = [f["id"] for f in cn["features"]]
    ok(len(cids) == 2 and len(set(cids)) == 2 and all(ID_RE.match(i) for i in cids),
       "cards --by package: 中文目录折成连字符后撞名（都折成 fe-list）——加短哈希拆开，两个域不并成一个功能（%s）" % cids)
    be = propose_by([grp("k1", "UserController", "java-spring", "svc/user/core", "backend",
                         "cn.demo.svc.controller.admin.user::UserController"),
                     grp("k2", "DeptController", "java-spring", "svc/order/core", "backend",
                         "cn.demo.svc.controller.admin.dept::DeptController"),
                     grp("k3", "XController", "java-spring", "a/svc", "backend", "cn.demo.controller.admin.x::XController"),
                     grp("k4", "YController", "java-spring", "b/svc-server", "backend",
                         "cn.demo.controller.admin.y::YController")],
                    {"tiers": [{"id": "backend"}]}, _NoGraph(), ".", "package")
    bids = [f["id"] for f in be["features"]]
    ok("user-core-user" in bids and "order-core-dept" in bids and "svc-x" in bids and "svc-server-y" in bids,
       "cards --by package: 不同路径下的同名模块（a/core 与 b/core）短名带父目录、svc 与 svc-server 不互剥——"
       "不再并出一个横跨两模块的功能（%s）" % bids)
    web = propose_by([fe_grp("w1", "ui/src/views/crm/product/index.vue", "GET /a", tier="web")],
                     {"tiers": [{"id": "web"}]}, _NoGraph(), ".", "package")
    wids = [f["id"] for f in web["features"]]
    ok(wids and wids[0].startswith("fe-"),
       "cards --by: 前端档不叫 frontend（web）也认得——按「这一档的入口多半是页面文件」推导，前端入口不静默走后端分支（%s）" % wids)

    lines = propose_rows(fake, lambda ref: 1)
    ok(len(lines) == 41 and lines[0].startswith("  f00") and "另 5 个" in lines[-1] and "--json" in lines[-1],
       "cards: 默认提议的功能行最多列 40 个，其余报个数、指到 --json——大仓库里三百多行的清单没人读得了（%d 行）" % len(lines))
    ok(top_join({"m%02d" % i: i + 1 for i in range(30)}, 8)
       == "m29 30、m28 29、m27 28、m26 27、m25 26、m24 25、m23 24、m22 23、另 22 个模块共 253 个"
       and top_join({"b": 2, "a": 1}, 8) == "b 2、a 1",
       "stack: 「没归角色的文件」按模块只列前 8 个，其余并成「另 M 个模块共 K 个」——不再把 70 多项写在一行里")
    with _tmp("kw-selftest-ids-") as d:
        (d / "Twins.java").write_text('@GetMapping("/x")\nvoid a() {}\n@GetMapping("/x")\nvoid a() {}\n', encoding="utf-8")
        reg = [{"id": "s", "languages": ["java"], "entries": [
            {"kind": "http_route", "source": "regex", "file_glob": "**/*.java", "pattern": r'@GetMapping\("(\S+)"\)', "trigger": "GET {m1}"}]}]
        got, _, _ = scan_entries(d, ["Twins.java"], {"modules": [], "ignore_globs": []}, reg, None)
        ids = [e["id"] for g in got for e in g["entries"]]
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
    ok(not agents_pointer("# t\n\n````md\n<!-- knowledge-wiki:claude -->\n@AGENTS.md\n````\n")
       and agents_pointer("# t\n\n````md\n```\n@AGENTS.md\n```\n```\n```\n````\n\n@AGENTS.md\n")
       and bare_line("# a\n````\n```\n<!-- knowledge-wiki:claude -->\n```\n```\n```\n````\n\n<!-- knowledge-wiki:claude -->\n@AGENTS.md\n",
                     "<!-- knowledge-wiki:claude -->") == 9,
       "util: 四反引号围栏里记着的 ```、标记、指针都不算——只有不短于开围栏的反引号串才关得上，与体检查链接同一条规矩；"
       "不然 render --write 每跑一次就往 CLAUDE.md 多接一节「知识库入口」")
    cd = _err(call_depth, {"call_depth": "all"})
    ok(call_depth({}) == 3 and call_depth({"call_depth": "2"}) == 2 and "call_depth" in cd,
       "util: call_depth 手改成非数字时给一句话，pages / brief 不裸崩")
    with _tmp("kw-selftest-misc-") as d:
        (d / ".gitignore").write_bytes(b"**/.codegraph/**/\ngraphify-out/**/\n")
        (d / "knowledge/entries").mkdir(parents=True)
        (d / "knowledge/cards").mkdir()
        bad = ""
        empty = dict({k: "" for k in GROUP_SHAPE}, entries=[], files=[])          # 键都在、类型都对，就是组里没有入口
        for body in ('{"groups": [{}]}', '{"groups": [{"entries": []}]}', '{"groups": [{"entries": [{"handler": null}]}]}',
                     stable_json({"groups": [empty]})):
            (d / ENTRIES_NAME).write_text(body, encoding="utf-8")      # 手改瘦身过的入口索引：组缺键、入口缺键、值的类型不对、空组
            bad += _err(entry_groups, d)
        ok(gitignored(d, ".codegraph/") and gitignored(d, "graphify-out/") and bad.count("形状不对") == 4,
           "util: .gitignore 的 **/ 前缀、/** 与 /**/ 后缀都算同一项；入口索引缺键、类型不对、空组都给一句话，不给 KeyError / IndexError 堆栈（%s）"
           % bad[:60])
        (d / ENTRIES_NAME).write_text('{"kw_version": "0.3.1"}', encoding="utf-8")     # groups 键被手改整个删掉
        miss = _err(entry_groups, d)
        ok("groups 要是列表" in miss,
           "util: 缺 groups 键的入口索引不静默当空表——空表会让体检开「补栈识别」的错药方，而不是「重跑 entries --write」（%s）" % miss)
        (d / FINDINGS_NAME).write_bytes(b"| a | b |\r\n")
        open_section(d, ["x"])
        crlf = (d / FINDINGS_NAME).read_bytes()
        gbk = b"| a | " + "（待补）".encode("gbk") + b" | | | |\n"       # GBK 的清单里留着没填的行
        (d / FINDINGS_NAME).write_bytes(gbk)
        refused = ""
        for attempt in (lambda: open_section(d, ["y"]), lambda: pending_findings(d, {"a"}, {"a"})):
            refused += _err(attempt)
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
    multi = "\n".join([
        '@SuppressWarnings("X") // 行尾的说明', '@SpringBootApplication(scanBasePackages = {"${a}.server", "${a}.module"},',
        "        excludeName = {", "            // RPC 相关（注释里的括号不算）", '//            "org.springframework.cloud.FeignAutoConfiguration"',
        "// 被注释掉的另一个注解 @Disabled", "        })", "public class App {", "}", "",
        "// 说明 @Service", "class Plain {", "}"])
    md = type_decls(multi.split("\n"))
    ok([d["anns"] for d in md] == [["SuppressWarnings", "SpringBootApplication"], []] and md[0]["line"] == 8,
       "roles: 多行注解的参数里夹着注释行（被注释掉的注解、括号）——向上扫描不停下，类注解照样认全；"
       "注解外面的注释照旧是结束（%s）" % [d["anns"] for d in md])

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
        errs.append(_err(load_roles, {"roles": [bad]}, reg, none="(没报错)"))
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
        mem4, _, sk4, _ = assign_roles(".", sorted(texts4), cfg, rm4, stack_exts(reg), set(texts4), {})
    ok(mem4.get(("svc", "pytool"), {}).get("files") == ["svc/tool.py"]
       and mem4.get(("pkg", "pytool"), {}).get("files") == ["pkg/gen.py"] and not sk4,
       "roles: wiki.json 里纯 glob 的角色认得了模块栈不覆盖的语言、没认出栈的模块（%s %s）" % (sorted(mem4), sk4))
    rm5 = load_roles({"roles": [{"id": "pytool", "stack": "java-spring", "match": [{"glob": ["svc/tool.py"]}]}]}, reg)
    with _cached(texts4):
        _, _, sk5, _ = assign_roles(".", sorted(texts4), cfg, rm5, stack_exts(reg), set(texts4), {})
    ok(not sk5,
       "roles: 模块一个栈都没认出来时不算「没参与」——否则加了任何一个点名角色，所有没认栈的模块都报一遍（%s）" % sk5)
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
        errs.append(_err(load_roles, {"roles": [bad]}, reg, none="(没报错)"))
    ok(len(errs) == 2 and all("没报错" not in e for e in errs),
       "roles: overlap 取值不对、非纯 glob 角色写 overlap——各报一句话（%s）" % errs)
    lay_ok = load_roles({"roles": [{"id": "ctl2", "stack": "java-spring", "kind": "layer",
                                    "match": [{"glob": "svc/api/AController.java"}]}]}, reg)
    with _cached(texts):
        _, _, _, ov_l = assign_roles(".", sorted(texts), cfg, lay_ok, stack_exts(reg), set(texts), {})
        _, _, _, ov_n = assign_roles(".", sorted(texts), cfg, ctl(None), stack_exts(reg), set(texts), {})
    bad_layer = _err(load_roles, {"roles": [{"id": "x", "stack": "java-spring", "kind": "role",
                                               "match": [{"glob": "**"}]}]}, reg)
    ok(not ov_l and bool(ov_n) and "只认 layer" in bad_layer,
       "roles: kind=layer 的分层角色与现有角色按路径重叠时不报重叠（不用每次都问用户覆盖还是共存）；kind 写错给一句话（%s / %s）"
       % (ov_l, bad_layer))
    ok(rel_path("svc/api/a/F.java", "svc") == "api/a/F.java" and rel_path("x/F.java", ".") == "x/F.java", "roles: 模块相对路径")
    cvt = {"svc/api/UserConvert.java": "@Mapper\ninterface UserConvert {\n}\n",
           "svc/api/UserMapper.java": "@Mapper\ninterface UserMapper extends BaseMapper {\n}\n"}
    real = load_registry(["java-spring"])
    cfg_c = {"modules": [{"path": "svc", "stacks": ["java-spring"]}]}
    with _cached(cvt):
        mc, un_c, _, _ = assign_roles(".", sorted(cvt), cfg_c, load_roles({}, real), stack_exts(real), set(cvt), {})
    got_c = {r: v["files"] for (m, r), v in mc.items()}
    ok(got_c == {"convert": ["svc/api/UserConvert.java"], "mapper": ["svc/api/UserMapper.java"]} and not un_c,
       "roles: java-spring 的默认角色认 MapStruct 转换器（@Mapper interface XxxConvert）——不再被 mapper 角色一并认走"
       "（芋道 84 个 Convert 里 78 个归了 mapper）（%s）" % got_c)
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
    peers = {("svc/dal/M%02d.java" % i): "package p;\n\n@Mapper\npublic interface M%02dMapper extends BaseMapper<X> {\n    void select();\n}\n" % i
             for i in range(9)}
    peers["svc/dal/RedisDAO.java"] = ("package p;\n\n/** 缓存访问对象 */\n@Repository\npublic class RedisDAO {\n"
                                      "    /** 取值 */\n    public String get() {\n        BIZ\n    }\n}\n")
    nodes = []
    with _cached(peers):
        for f, text in peers.items():
            ls = text.split("\n")
            cls = "RedisDAO" if "Redis" in f else f.rsplit("/", 1)[-1][:-5]
            nodes.append(_fn(f, "class", cls, ls, r"^public (?:interface|class) %s" % cls, r"^\}$", qn=cls))
            nodes.append(_fn(f, "method", "get" if "Redis" in f else "select", ls, r"\b(?:get|select)\(", r"[;}]\s*$", qn=cls))
    js_files = {"j/a.js": "import request from '@/utils/request'\nexport function a() { return request({}) }\n",
                "j/b.js": "import request from '@/utils/request'\nexport const b = 1\n"}
    with _cached(js_files):
        f_js = dict(role_facts(".", "j", sorted(js_files), "j/a.js", _FakeGraph([]), {}, []))
    ok(f_js.get("导入来源", [])[:1] == ["@/utils/request 2"] and "export function 1" in f_js.get("导出形式", [])
       and f_js.get("调用的封装") == ["request 1"],
       "roles: 前端（JS/TS/Vue）的模板有共识事实——导入来源、导出形式、调用的封装（request / emit / dispatch）；"
       "这类角色没有注解、注入与返回类型可统计（%s）" % {k: f_js.get(k) for k in ("导入来源", "导出形式", "调用的封装")})
    rep9 = pick_representative(".", sorted(peers), _FakeGraph(nodes))
    ok(rep9 != "svc/dal/RedisDAO.java",
       "roles: 选代表挑「写法最能代表同类」的——类声明的形状、方法上的注解组合在同类里最常见的；"
       "不再只看有注释的符号多（芋道 system 模块的 35 个 Mapper 里 3 个带注释的 Redis DAO 之一总当选）（%s）" % rep9)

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
    deep = type_decls(["@SpringBootApplication(scanBasePackages = { /* 说明第一行",
                       "括号 ( 出现在注释续行里", "结尾 */ \"x\" })", "public class App {", "}"])
    ok(len(deep) == 1 and deep[0]["anns"] == ["SpringBootApplication"],
       "roles: 注解参数里的块注释续行不带注释标记、括号也不配对——向上扫描按块注释跳过，注解不丢（%s）"
       % (deep[0]["anns"] if deep else deep,))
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


def _t_calls(ok):
    """调用边的可信度（置信度低的、隔着工程按名字连过来的不进调用链），以及靠它出的索引页、上游调用点、接口说明注解：手搭一个最小的索引库，不依赖 codegraph。"""
    LINE_CACHE.clear()
    with _tmp("kw-selftest-calls-") as d, contextlib.closing(sqlite3.connect(":memory:")) as conn:
        for rel, text in {
                "a/Svc.java": "package a;\n\nimport b.Bean;\n\nclass Svc {\n    void run() {\n        Helper.go();\n"
                              "        Local.go();\n        bean.getCreator();\n        nope();\n    }\n}\n",
                "a/SvcTest.java": "package a;\n\nclass SvcTest {\n    void t() {\n        Helper.go();\n        new Svc().run(); // create\n    }\n}\n",
                "a/Local.java": "package a;\n\nclass Local {\n    void go() {\n    }\n}\n",
                "b/Helper.java": "package b;\n\n/** 去干活 */\nclass Helper {\n    void go() {\n    }\n}\n",
                "b/HelperTest.java": "package b;\n\nclass HelperTest {\n    void t() {\n        new Helper().go();\n    }\n}\n",
                "b/Other.java": "package b;\n\nclass Other {\n    void go() {\n    }\n    void guess() {\n    }\n}\n",
                "b/Impl.java": "package b;\n\nclass Impl {\n    void go() {\n    }\n}\n",
                "b/Base.java": "package b;\n\nclass Base {\n    void getCreator() {\n    }\n}\n",
                "b/Bean.java": "package b;\n\nclass Bean extends Base {\n}\n"}.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        conn.executescript("""
            create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                                start_line integer, end_line integer, signature text, docstring text, decorators text);
            create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
            create table files (path text, language text, generated integer);
            create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
            create table project_metadata (key text, value text);
        """)
        nodes = [("m:svc-run", "method", "run", "a.Svc::run", "a/Svc.java", 7, 12, "", ""),
                 ("m:svc-test", "method", "t", "a.SvcTest::t", "a/SvcTest.java", 4, 7, "", ""),
                 ("m:helper-test", "method", "t", "b.HelperTest::t", "b/HelperTest.java", 4, 6, "", ""),
                 ("m:local-go", "method", "go", "a.Local::go", "a/Local.java", 4, 6, "", ""),
                 ("m:helper-go", "method", "go", "b.Helper::go", "b/Helper.java", 5, 7, "", "去干活"),
                 ("m:other-go", "method", "go", "b.Other::go", "b/Other.java", 4, 6, "", ""),
                 ("m:other-guess", "method", "guess", "b.Other::guess", "b/Other.java", 7, 9, "", ""),
                 ("m:impl-go", "method", "go", "b.Impl::go", "b/Impl.java", 4, 6, "", ""),
                 ("m:base-creator", "method", "getCreator", "b.Base::getCreator", "b/Base.java", 4, 6, "", "")]
        for nid, kind, name, qn, path, s, e, sig, doc in nodes:
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, ?, ?, '[]')", (nid, kind, name, qn, path, s, e, sig, doc))
        for path, cls, s in (("a/Svc.java", "Svc", 5), ("a/SvcTest.java", "SvcTest", 3), ("a/Local.java", "Local", 3),
                             ("b/Helper.java", "Helper", 4), ("b/HelperTest.java", "HelperTest", 3), ("b/Other.java", "Other", 3),
                             ("b/Impl.java", "Impl", 3), ("b/Base.java", "Base", 3), ("b/Bean.java", "Bean", 3)):   # 类型节点：被调方所在的类靠它认
            conn.execute("insert into nodes values (?, 'class', ?, ?, ?, 'java', ?, 8, '', '', '[]')",
                         ("c:" + cls, cls, cls, path, s))
        conn.execute("insert into edges values ('c:Bean', 'c:Base', 'extends', NULL, 1, 1, NULL)")
        sure, unsure = '{"confidence":0.9,"resolvedBy":"import"}', '{"confidence":0.65,"resolvedBy":"instance-method"}'
        edges = [("m:svc-run", "m:helper-go", sure, None),      # 另一个工程里的类，本文件里提到过：可信
                 ("m:svc-run", "m:local-go", unsure, None),     # 同一个工程：讲得通，但置信度只有 0.65
                 ("m:svc-run", "m:other-go", sure, None),       # 另一个工程、本文件里没出现过的类：按名字连错了
                 ("m:svc-run", "m:other-guess", "not json", None),    # 元数据读不出来：只看讲不讲得通
                 ("m:svc-run", "m:impl-go", None, "heuristic"),       # 索引器合成的「接口方法 → 实现方法」
                 ("m:svc-run", "m:base-creator", sure, None),        # 继承来的成员：Base 没被提到，导入的 Bean 继承了它
                 ("m:svc-test", "m:svc-run", sure, None), ("m:svc-test", "m:helper-go", sure, None),   # 本文件的测试
                 ("m:helper-test", "m:helper-go", sure, None)]        # 别的文件的测试：只调了公共符号
        for s, t, meta, prov in edges:
            conn.execute("insert into edges values (?, ?, 'calls', ?, 1, 1, ?)", (s, t, meta, prov))
        g = Graph(conn, d)
        ok(g.calls.get("m:svc-run") == {"m:helper-go", "m:impl-go", "m:base-creator"}
           and g.calls_weak.get("m:svc-run") == {"m:local-go", "m:other-go", "m:other-guess"}
           and g.callers.get("m:helper-go") == {"m:svc-run", "m:svc-test", "m:helper-test"}
           and g.callers_weak.get("m:local-go") == {"m:svc-run"},
           "codegraph: calls 边按可信度分两层——置信度低于 0.9 的、被调方所在的类在调用方文件里没出现又隔着工程的，"
           "不进调用链；提到过的、导入的类型的祖先、同一个工程里的、索引器合成的接口到实现留在调用链（%s / %s）"
           % (sorted(g.calls.get("m:svc-run", ())), sorted(g.calls_weak.get("m:svc-run", ()))))
        ok(set(g.closure(["m:svc-run"], 3)) == {"m:helper-go", "m:impl-go", "m:base-creator"} and len(g.callees("m:svc-run")) == 6,
           "codegraph: 沿 calls 边的可达只用可信的边；找路由处理函数这类宁多勿漏的地方把两层都给（%s）" % g.callees("m:svc-run"))
        entry = {"id": "x", "kind": "http_route", "trigger": "GET /x", "title": "", "file": "a/Svc.java", "line": 4, "end_line": 8,
                 "handler": "Svc::run", "handler_id": "m:svc-run", "signature": "void ()", "has_doc": False,
                 "container": False, "source": "codegraph:route"}
        group = {"id": "g", "stack": "java-spring", "module": "a", "tier": None, "group": "a::Svc", "group_name": "Svc",
                 "title": "Svc", "file": "a/Svc.java", "files": ["a/Svc.java"], "entries": [entry],
                 "page": "knowledge/entries/backend/a/Svc.md"}
        ctx = {"openapi": {}, "proto": {}, "pages": {}, "by_handler": {}, "files": set()}
        page = build_page(d, group, g, {"call_depth": 3}, ctx)
        main, _, tail = page.partition("按名字推断")
        ok("[Helper.java]" in main and "[Impl.java]" in main and "[Base.java]" in main
           and "[Other.java]" not in main and "[Local.java]" not in main and "[Other.java]" in tail and "待核" in tail,
           "pages: 索引页的调用链只列可信的被调方，按名字推断的另起一行、标「待核」（%s）" % tail.strip()[:160])
        ok("a/SvcTest.java)（到达 1 个符号）" in page and "HelperTest.java" not in page,
           "pages: 「测试」只列调到本文件代码的测试——按公共符号（success、convertList）连过来的别的模块的测试不算（%s）"
           % page.split("## 测试", 1)[1].split("## ", 1)[0].strip()[:160])

        # ---- Feign 契约（@FeignClient）：接口不是服务端路由，入口记在实现类上；路径常量在同一文件里解出来
        (d / "x").mkdir(exist_ok=True)
        (d / "x/PayApi.java").write_text("package p;\n\n@FeignClient(name = \"x-server\")\npublic interface PayApi {\n"
                                        "    String PREFIX = \"/rpc/pay\";\n\n    @GetMapping(PREFIX + \"/get\")\n"
                                        "    CommonResult<String> get(@RequestParam(\"id\") Long id);\n}\n", encoding="utf-8")
        (d / "x/PayApiImpl.java").write_text("package p;\n\n@RestController\npublic class PayApiImpl implements PayApi {\n"
                                             "    @Override\n    public CommonResult<String> get(Long id) {\n        BIZ\n"
                                             "    }\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:PayApi', 'interface', 'PayApi', 'p.PayApi', 'x/PayApi.java', 'java', 4, 8, '', '', '[]')")
        conn.execute("insert into nodes values ('m:api-get', 'method', 'get', 'PayApi::get', 'x/PayApi.java', 'java', 7, 7, 'CommonResult<String> (@RequestParam(\"id\") Long id)', '', '[]')")
        conn.execute("insert into nodes values ('c:PayApiImpl', 'class', 'PayApiImpl', 'p.PayApiImpl', 'x/PayApiImpl.java', 'java', 4, 9, '', '', '[]')")
        conn.execute("insert into nodes values ('m:impl-get', 'method', 'get', 'PayApiImpl::get', 'x/PayApiImpl.java', 'java', 6, 8, 'CommonResult<String> (Long id)', '', '[]')")
        conn.execute("insert into edges values ('c:PayApiImpl', 'c:PayApi', 'implements', NULL, 4, 1, NULL)")
        REG = load_registry(["java-spring"])
        gf, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                     {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        fent = sorted((e["file"], e["trigger"]) for g in gf for e in g["entries"] if e["kind"] == "http_route")
        ok(("x/PayApiImpl.java", "GET /rpc/pay/get") in fent and not [x for x in fent if x[0] == "x/PayApi.java"],
           "entries: Feign 契约接口（@FeignClient）不再当成服务端路由——入口记在实现类上，触发词用接口注解里的路径，"
           "同一文件的常量解出来（%s）" % fent)
        # ---- 映射注解下面跟着数组式注解（Swagger 的 @Parameters({ … })）：回扫注解块不能把以 { 结尾的注解行当成边界，
        #      不然 @PutMapping 被挡在外面、触发词解不出来，实现类上就没有这个入口（芋道 16 个契约接口的 39 个方法）
        (d / "x/StockApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface StockApi {\n    String PREFIX = \"/rpc/pay\";\n\n"
            "    @GetMapping(PREFIX + \"/gone\") void gone();\n"       # 注解与声明同一行的成员：它不归下一个方法的注解块
            "    @PutMapping(PREFIX + \"/stock\")\n    @Operation(summary = \"扣库存\")\n    @Parameters({\n"
            "            @Parameter(name = \"id\", required = true),\n            @Parameter(name = \"count\", required = true),\n"
            "    })\n    CommonResult<Boolean> stock(@RequestParam(\"id\") Long id, @RequestParam(\"count\") Integer count);\n}\n",
            encoding="utf-8")
        (d / "x/StockApiImpl.java").write_text("package p;\n\n@RestController\npublic class StockApiImpl implements StockApi {\n"
                                              "    @Override\n    public CommonResult<Boolean> stock(Long id, Integer count) {\n        BIZ\n"
                                              "    }\n}\n", encoding="utf-8")
        for row in (("c:StockApi", "interface", "StockApi", "p.StockApi", "x/StockApi.java", 4, 16),
                    ("m:api-stock", "method", "stock", "StockApi::stock", "x/StockApi.java", 8, 14),
                    ("c:StockApiImpl", "class", "StockApiImpl", "p.StockApiImpl", "x/StockApiImpl.java", 4, 9),
                    ("m:impl-stock", "method", "stock", "StockApiImpl::stock", "x/StockApiImpl.java", 5, 8)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        conn.execute("insert into edges values ('c:StockApiImpl', 'c:StockApi', 'implements', NULL, 4, 1, NULL)")
        gs, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        sent = sorted((e["file"], e["trigger"]) for g in gs for e in g["entries"] if e["file"] == "x/StockApiImpl.java")
        ok(sent == [("x/StockApiImpl.java", "PUT /rpc/pay/stock")],
           "entries: 契约方法的映射注解下面跟着 @Parameters({ … }) 这类数组式注解时，注解块照样收全——触发词解得出来，"
           "入口落在实现类上；注解与声明同一行的成员（`@GetMapping(…) void gone();`）照样是边界，它的映射不算到下一个方法头上（%s）" % sent)

        # ---- 守卫口径必须各分支一致（审查 2026-12-01 三条现行 bug）：实现契约的类叫 *Resource.java 时撞 override 的
        #      file_glob——契约接口不算监听器祖先，同一方法不再双记成 event_listener；索引不可用的兜底模式下，
        #      兜底正则同样不把 @FeignClient 契约记成服务端路由，而没有兜底正则的 feign/override 入口要在 skipped 里点名
        (d / "x/PayResource.java").write_text(
            "package p;\n\n@RestController\npublic class PayResource implements PayApi {\n"
            "    @Override\n    public CommonResult<String> get(Long id) {\n    }\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:PayRes', 'class', 'PayResource', 'p.PayResource', 'x/PayResource.java', 'java', 4, 7, '', '', '[]')")
        conn.execute("insert into nodes values ('m:res-get', 'method', 'get', 'PayResource::get', 'x/PayResource.java', 'java', 5, 6, '', '', '[]')")
        conn.execute("insert into edges values ('c:PayRes', 'c:PayApi', 'implements', NULL, 4, 1, NULL)")
        gres, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                  {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        rent = sorted((e["kind"], e["trigger"]) for g in gres for e in g["entries"] if e["file"] == "x/PayResource.java")
        ok(rent == [("http_route", "GET /rpc/pay/get")],
           "entries: 实现契约的类叫 *Resource.java（撞 override 入口的 file_glob）时只记 feign 入口——契约接口不算监听器祖先，"
           "实现方法不再被双记成 event_listener（%s）" % rent)
        (d / "x/src/main/java/LitApi.java").parent.mkdir(parents=True, exist_ok=True)
        (d / "x/src/main/java/LitApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface LitApi {\n"
            "    @GetMapping(\"/lit/get\")\n    CommonResult<String> get(@RequestParam(\"id\") Long id);\n}\n", encoding="utf-8")
        gfb, _, skfb = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                    {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, None)
        fb_fake = [e for g in gfb for e in g["entries"] if e["kind"] == "http_route"
                   and e["file"] in ("x/PayApi.java", "x/StockApi.java", "x/src/main/java/LitApi.java")]
        ok(not fb_fake and {"java-spring/http_route", "java-spring/event_listener"} <= set(skfb),
           "entries: 兜底正则（索引不可用）不把 @FeignClient 契约接口记成服务端路由；没有兜底正则的 feign/override 入口"
           "在 skipped 里点名——http_route 仍由 route 入口的兜底正则出，feign 的整类静默消失要能看出来（%s / %s）"
           % (fb_fake, skfb))

        # ---- 一行写两条路由（两个索引路由节点同一行）按路径对号；组件符号用多行 / 命名空间 import 导入也解析得出页面文件
        (d / "ui/router").mkdir(parents=True, exist_ok=True)
        (d / "ui/views").mkdir(parents=True, exist_ok=True)
        (d / "ui/router/index.ts").write_text(
            'import {\n  PackA,\n} from "../views/PackA.vue";\n'
            'import * as PackB from "../views/PackB.vue";\n\n'
            'export const routes = [\n'
            '  { path: "/pack/a", component: PackA }, { path: "/pack/b", component: PackB },\n'
            '];\n', encoding="utf-8")
        (d / "ui/views/PackA.vue").write_text('<script setup lang="ts">\n/** 打包页 A。 */\nconst a = BIZ_PACK_A;\n</script>\n\n'
                                              '<template><p>{{ a }}</p></template>\n', encoding="utf-8")
        (d / "ui/views/PackB.vue").write_text('<script setup lang="ts">\n/** 打包页 B。 */\nconst b = BIZ_PACK_B;\n</script>\n\n'
                                              '<template><p>{{ b }}</p></template>\n', encoding="utf-8")
        conn.execute("insert into nodes values ('r:pa', 'route', '/pack/a', '/pack/a', 'ui/router/index.ts', 'typescript', 7, 7, '', '', '[]')")
        conn.execute("insert into nodes values ('r:pb', 'route', '/pack/b', '/pack/b', 'ui/router/index.ts', 'typescript', 7, 7, '', '', '[]')")
        conn.execute("insert into nodes values ('c:pa', 'component', 'PackA', 'PackA', 'ui/views/PackA.vue', 'vue', 2, 3, '', '打包页 A', '[]')")
        conn.execute("insert into nodes values ('c:pb', 'component', 'PackB', 'PackB', 'ui/views/PackB.vue', 'vue', 2, 3, '', '打包页 B', '[]')")
        guv, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                 {"ignore_globs": [], "modules": [{"path": "ui", "stacks": ["ts-vue"]}]},
                                 load_registry(["ts-vue"]), Graph(conn, d))
        vby = {e["trigger"]: e["handler"] for g in guv for e in g["entries"] if e["kind"] == "page_route"}
        ok(vby.get("/pack/a") == "ui/views/PackA.vue" and vby.get("/pack/b") == "ui/views/PackB.vue",
           "entries: 一行写两条路由时两个索引节点按路径对号——'/b' 不再挂到 '/a' 的页面文件上；路由表给的是符号时，"
           "多行 import 与 import * as 写法也解析得出页面文件（%s）" % vby)

        # ---- _feign_cache 的键要带 root：自检/库模式下一个进程先后算多个仓库，同名路径不能串
        with _tmp("kw-selftest-2root-") as d2:
            (d2 / "x").mkdir(exist_ok=True)
            (d2 / "x/PayApi.java").write_text("package p;\n\n@RestController\npublic class PayApi {\n"
                                              "    @GetMapping(\"/get\")\n    String get();\n}\n", encoding="utf-8")
            ok(_is_feign(d, "x/PayApi.java") and not _is_feign(d2, "x/PayApi.java"),
               "entries: _is_feign 的缓存按 (root, path) 记——先扫过的仓库在同名路径上的判定不污染后扫的（d2 的 PayApi "
               "是普通 @RestController，不是契约）")

        # ---- 映射注解的实参解析：value=/path= 命名参数认（produces 不是路径）、数组取第一个（不裸拼成 /a/b）
        (d / "x/NamedApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface NamedApi {\n"
            "    @GetMapping(value = \"/named\", produces = \"application/json\")\n    CommonResult<String> named();\n\n"
            "    @GetMapping({\"/arr1\", \"/arr2\"})\n    CommonResult<String> arr();\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:NamedApi', 'interface', 'NamedApi', 'p.NamedApi', 'x/NamedApi.java', 'java', 4, 9, '', '', '[]')")
        conn.execute("insert into nodes values ('m:api-named', 'method', 'named', 'NamedApi::named', 'x/NamedApi.java', 'java', 6, 6, '', '', '[]')")
        conn.execute("insert into nodes values ('m:api-arr', 'method', 'arr', 'NamedApi::arr', 'x/NamedApi.java', 'java', 8, 8, '', '', '[]')")
        g2 = Graph(conn, d)
        trig = feign_triggers(d, g2.nodes["c:NamedApi"], g2, {})
        ok(trig.get("named") == "GET /named" and trig.get("arr") == "GET /arr1",
           "entries: 映射注解的 value=/path= 命名参数照常解出路径（produces 这些命名参数不当路径）、数组写法取第一条映射"
           "——不退注解原文、不拼出不存在的 /arr1arr2（%s）" % trig)

        # ---- _abstract_member 的括号配平不认字符串字面量：注解串里落单的「(」+ 脏的节点行范围，不能把抽象方法判成非抽象
        (d / "x/StrIfc.java").write_text(
            "interface StrIfc {\n    @RequestMapping(name = \"x(\", value = \"/y\")\n    void a();\n"
            "    default String label() {\n        return \"\";\n    }\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:StrIfc', 'interface', 'StrIfc', 'p.StrIfc', 'x/StrIfc.java', 'java', 1, 7, '', '', '[]')")
        conn.execute("insert into nodes values ('m:str-a', 'method', 'a', 'StrIfc::a', 'x/StrIfc.java', 'java', 2, 6, '', '', '[]')")
        ok(_abstract_member(Graph(conn, d), d, Graph(conn, d).nodes["c:StrIfc"], Graph(conn, d).nodes["m:str-a"]),
           "entries: _abstract_member 的括号配平剥掉字符串字面量——注解串里落单的「(」不再让头吞进后面的 default 方法，"
           "接口的抽象成员照常认出（覆写入口不静默漏）")

        # ---- annot 的空 languages 与其它 source 同口径：空 = 零命中，不是「不限语言」
        (d / "x/Job.java").write_text("package p;\n\nclass Job {\n    @Scheduled(fixedDelay = 5000)\n    void poll() {\n    }\n}\n",
                                      encoding="utf-8")
        conn.execute("insert into nodes values ('c:Job', 'class', 'Job', 'p.Job', 'x/Job.java', 'java', 3, 6, '', '', '[]')")
        conn.execute("insert into nodes values ('m:job-poll', 'method', 'poll', 'Job::poll', 'x/Job.java', 'java', 4, 5, '', '', '[]')")
        conn.execute("insert into unresolved_refs values ('m:job-poll', 'Scheduled', 'decorates')")
        anno_reg = lambda langs: [{"id": "s", "languages": langs,
                                   "entries": [{"kind": "scheduled", "source": "annot", "annotations": ["Scheduled"]}]}]
        all_f = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
        got_annot = lambda reg: [e["trigger"] for g in scan_entries(d, all_f, {"ignore_globs": [], "modules": []},
                                                                    reg, Graph(conn, d))[0] for e in g["entries"]]
        ok(not got_annot(anno_reg([])) and got_annot(anno_reg(["java"])) == ["@Scheduled(fixedDelay = 5000)"],
           "entries: annot 入口在 languages 为空时零命中——与 route/decorator/feign/override/extends 同口径，"
           "注解撞名的别的语言不会被这个栈悄悄收走（%s / %s）" % (got_annot(anno_reg([])), got_annot(anno_reg(["java"]))))

        # ---- 兜底补录臂的 container 与索引臂同口径：索引漏掉的路由多半落在插件函数体内，不再是写死的 False
        (d / "src").mkdir(exist_ok=True)
        (d / "src/plug.ts").write_text('export default (app) => {\n  app.get("/plug", async () => ({}));\n};\n', encoding="utf-8")
        conn.execute("insert into nodes values ('f:plug', 'function', 'default', 'default', 'src/plug.ts', 'typescript', 1, 3, '', '', '[]')")
        all_f = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())   # 带上新写的 plug.ts
        gp, _, _ = scan_entries(d, all_f, {"ignore_globs": [], "modules": [{"path": "src", "stacks": ["ts-fastify"]}]},
                                load_registry(["ts-fastify"]), Graph(conn, d))
        pl = [(e["trigger"], e["container"], e["handler"]) for g in gp for e in g["entries"] if e["file"] == "src/plug.ts"]
        ok(pl == [("GET /plug", True, "default")],
           "entries: 索引漏掉、兜底正则补上的路由按 resolve_route_handler 判容器——写在插件函数体内的标 container，"
           "页面按文件级算调用链，与索引臂同口径（%s）" % pl)

        # ---- 靠实现接口进来的回调（监听器、任务类）：方法上没有注解、名字与父类相同，只能按覆写认
        (d / "x/Parent.java").write_text("package p;\n\ninterface Parent {\n    void onEvent();\n    default String label() {\n        return \"\";\n    }\n}\n", encoding="utf-8")
        (d / "x/MyListener.java").write_text("package p;\n\nclass MyListener implements Parent {\n    public void onEvent() {\n"
                                           "    }\n    public String label() {\n        return \"x\";\n    }\n    public void helper() {\n    }\n}\n", encoding="utf-8")
        (d / "x/FakeListener.java").write_text("package p;\n\nclass FakeListener {\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:Parent', 'interface', 'Parent', 'p.Parent', 'x/Parent.java', 'java', 3, 8, '', '', '[]')")
        conn.execute("insert into nodes values ('m:parent-on', 'method', 'onEvent', 'p.Parent::onEvent', 'x/Parent.java', 'java', 4, 4, '', '', '[]')")
        conn.execute("insert into nodes values ('m:parent-label', 'method', 'label', 'p.Parent::label', 'x/Parent.java', 'java', 5, 7, '', '', '[]')")
        conn.execute("insert into nodes values ('c:MyListener', 'class', 'MyListener', 'p.MyListener', 'x/MyListener.java', 'java', 3, 11, '', '', '[]')")
        conn.execute("insert into nodes values ('m:listener-on', 'method', 'onEvent', 'MyListener::onEvent', 'x/MyListener.java', 'java', 4, 5, '', '', '[]')")
        conn.execute("insert into nodes values ('m:listener-label', 'method', 'label', 'MyListener::label', 'x/MyListener.java', 'java', 6, 8, '', '', '[]')")
        conn.execute("insert into nodes values ('m:listener-helper', 'method', 'helper', 'p.MyListener::helper', 'x/MyListener.java', 'java', 9, 10, '', '', '[]')")
        conn.execute("insert into nodes values ('c:FakeListener', 'class', 'FakeListener', 'p.FakeListener', 'x/FakeListener.java', 'java', 3, 4, '', '', '[]')")
        conn.execute("insert into edges values ('c:MyListener', 'c:Parent', 'implements', NULL, 3, 1, NULL)")
        (d / "x/App.java").write_text("package p;\n\n@SpringBootApplication\npublic class App {\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:App', 'class', 'App', 'p.App', 'x/App.java', 'java', 3, 5, '', '', '[]')")
        conn.execute("insert into unresolved_refs values ('c:App', 'SpringBootApplication', 'decorates')")
        all_f = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
        cfg_x = {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}
        gx, susp_x, _ = scan_entries(d, all_f, cfg_x, REG, Graph(conn, d))
        lent = [(e["kind"], e["handler"]) for g in gx for e in g["entries"] if e["file"] == "x/MyListener.java"]
        app_pages = [g["page"] for g in gx if any(e["kind"] == "app_main" for e in g["entries"])]
        ok(app_pages and all(p.endswith("/App.md") for p in app_pages),
           "entries: 启动类的入口页按类名命名——注解挂在类上时入口节点就是那个类，不再退回成源文件路径（%s）" % app_pages)
        ok(lent == [("event_listener", "MyListener::onEvent")] and "x/FakeListener.java" in {s["file"] for s in susp_x},
           "entries: 实现 ApplicationListener 这类接口的回调按「覆写了父类成员」认出来——芋道的 18 个事件监听子类、"
           "Flowable 的监听器、Quartz 任务都靠它；类里的辅助方法不算，接口里给了实现的 default 方法也不算（%s）" % lent)
        # ---- 覆写认出的监听器要排除挂着路由注解的方法：Java 注解在 unresolved_refs(decorates) 里，
        #      节点的 deco 列表收不到——只看 deco 的话这个守卫对 Java 恒真空转，同一方法 http_route/event_listener 双记
        (d / "x/MapListener.java").write_text("package p;\n\nclass MapListener implements Parent {\n"
                                              "    public void onEvent() {\n    }\n}\n", encoding="utf-8")
        conn.execute("insert into nodes values ('c:MapL', 'class', 'MapListener', 'p.MapListener', 'x/MapListener.java', 'java', 3, 5, '', '', '[]')")
        conn.execute("insert into nodes values ('m:map-on', 'method', 'onEvent', 'MapListener::onEvent', 'x/MapListener.java', 'java', 4, 5, '', '', '[]')")
        conn.execute("insert into edges values ('c:MapL', 'c:Parent', 'implements', NULL, 3, 1, NULL)")
        conn.execute("insert into unresolved_refs values ('m:map-on', 'GetMapping', 'decorates')")
        all_f = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())   # 带上新写的 MapListener
        gmap, _, _ = scan_entries(d, all_f, cfg_x, REG, Graph(conn, d))
        ok(not [e for g in gmap for e in g["entries"] if e["file"] == "x/MapListener.java"],
           "entries: 覆写认出的回调方法挂着 @GetMapping（注解在 unresolved_refs 里）时不再记成监听器——"
           "它是 HTTP 入口，http_route 那条已收（%s）"
           % [e["kind"] for g in gmap for e in g["entries"] if e["file"] == "x/MapListener.java"])
        # ---- modules 写成路径字符串（load_config 认的写法）：与 dict 空列表同款——模块在、一个栈都没认，
        #      候选入口被挡下点名，不是整批放行（字符串被 claimed 丢弃的话归属门全仓库失效）
        gstr, sstr, _ = scan_entries(d, all_f, {"ignore_globs": [], "modules": ["x"]}, REG, Graph(conn, d))
        orphan_files = {o["file"] for o in sstr if o.get("why")}
        ok(not [e for g in gstr for e in g["entries"] if g["stack"] == "java-spring"]
           and any(f.startswith("x/") for f in orphan_files),
           "entries: modules 写成路径字符串时这个模块一个栈都没认——入口被挡下并点名，不是字符串被整批丢弃、"
           "归属门全开（%s）" % sorted(orphan_files)[:4])
        # ---- 覆写只认祖先的抽象成员，且只看类自己的成员：芋道 IoT 的轮询调度器继承一个抽象基类，基类里只有 pollPoint 是抽象的。
        #      按「与祖先成员同名」认的话，覆写基类具体方法的模板步骤、嵌套类里同名的 getter 全成了入口（一个类 6 条，5 条是假的）
        (d / "x/AbstractPollScheduler.java").write_text(
            "package p;\n\nabstract class AbstractPollScheduler {\n"
            "    public void updatePolling() {\n    }\n"
            "    protected Integer getPollInterval() {\n        return null;\n    }\n"
            "    protected void pollTask() {\n    }\n"
            "    protected abstract void pollPoint();\n"
            "}\n", encoding="utf-8")
        (d / "x/TcpPollScheduler.java").write_text(
            "package p;\n\nclass TcpPollScheduler extends AbstractPollScheduler {\n"
            "    @Override\n    protected void pollTask() {\n    }\n"
            "    @Override\n    protected void pollPoint() {\n    }\n"
            "    static class Key {\n        Integer getPollInterval() {\n            return null;\n        }\n    }\n"
            "}\n", encoding="utf-8")
        for row in (("c:Abs", "class", "AbstractPollScheduler", "p.AbstractPollScheduler", "x/AbstractPollScheduler.java", 3, 12),
                    ("m:abs-update", "method", "updatePolling", "AbstractPollScheduler::updatePolling", "x/AbstractPollScheduler.java", 4, 5),
                    ("m:abs-get", "method", "getPollInterval", "AbstractPollScheduler::getPollInterval", "x/AbstractPollScheduler.java", 6, 8),
                    ("m:abs-task", "method", "pollTask", "AbstractPollScheduler::pollTask", "x/AbstractPollScheduler.java", 9, 10),
                    ("m:abs-point", "method", "pollPoint", "AbstractPollScheduler::pollPoint", "x/AbstractPollScheduler.java", 11, 11),
                    ("c:Tcp", "class", "TcpPollScheduler", "p.TcpPollScheduler", "x/TcpPollScheduler.java", 3, 15),
                    ("m:tcp-task", "method", "pollTask", "TcpPollScheduler::pollTask", "x/TcpPollScheduler.java", 4, 6),
                    ("m:tcp-point", "method", "pollPoint", "TcpPollScheduler::pollPoint", "x/TcpPollScheduler.java", 7, 9),
                    ("c:Key", "class", "Key", "p.TcpPollScheduler::Key", "x/TcpPollScheduler.java", 10, 14),
                    ("m:key-get", "method", "getPollInterval", "TcpPollScheduler::Key::getPollInterval", "x/TcpPollScheduler.java", 11, 13)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        conn.execute("insert into edges values ('c:Tcp', 'c:Abs', 'extends', NULL, 3, 1, NULL)")
        gx, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()), cfg_x, REG, Graph(conn, d))
        hooks = [(e["kind"], e["handler"]) for g in gx for e in g["entries"] if e["file"] == "x/TcpPollScheduler.java"]
        ok(hooks == [("event_listener", "TcpPollScheduler::pollPoint")],
           "entries: 覆写只认祖先的抽象成员、只看类自己的成员——覆写基类具体方法的模板步骤、嵌套类里同名的 getter 不算入口"
           "（芋道 IoT 的轮询调度器：6 条里只有 1 条是真的）（%s）" % hooks)
        cfg_x["suspect_ignore"] = ["x/FakeListener.java"]
        _, susp_y, _ = scan_entries(d, all_f, cfg_x, REG, Graph(conn, d))
        ok("x/FakeListener.java" not in {s["file"] for s in susp_y},
           "entries: wiki.json 的 suspect_ignore 认下「已核实、可忽略」的疑似漏识别——不再每次重跑都报一遍")

        def page_with(siblings):
            ctx2 = {"openapi": {}, "proto": {}, "pages": {"g": group}, "by_handler": {}, "files": set()}
            for i, s in enumerate(siblings):
                ctx2["pages"]["s%d" % i] = {"id": "s%d" % i, "group": s, "group_name": s.rsplit("/", 1)[-1], "title": s,
                                             "module": "a", "page": "knowledge/entries/backend/a/%s.md" % s.rsplit("/", 1)[-1]}
            return build_page(d, group, g, {"call_depth": 3}, ctx2)
        far = ["a/dir%02d/Far%02d" % (i, i) for i in range(13)]
        before, after = page_with(far[:12]), page_with(far)
        ok("同模块另有" not in after and before == after and before.count("- 同模块：") == 12,
           "pages: 「同模块」的关联页不带会变的计数——模块里新增一页、又没排进前 12 个时，别的页一个字节都不用改写"
           "（原先每个模块 300 多页，多一页就全改）（%s）" % [l for l in after.split("\n") if "同模块" in l][-1:])

        # ---- brief 的上游调用点：同名方法在别的工程里成百上千，按名字全文搜出来的多半不是调用方
        for rel, text in {"a/Peer.java": "package a;\n\nclass Peer {\n    void go() {\n        // todo: create\n    }\n}\n",
                          "b/Other.java": "package b;\n\nclass Other {\n    void create() {\n    }\n}\n",
                          "b/Caller.java": "package b;\n\nclass Caller {\n    void t() {\n        new Other().create();\n    }\n}\n",
                          "b/Api.java": "package b;\n\nimport a.Svc;\n\nclass Api {\n    void call() {\n        BIZ\n    }\n}\n",
                          "ui/api/x.js": "export function create() {\n  return request({ url: '/x', method: 'post' })\n}\n"}.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        conn.execute("insert into nodes values ('m:svc-create', 'method', 'create', 'a.Svc::create', 'a/Svc.java', 'java', 13, 15, '', '', '[]')")
        conn.execute("insert into nodes values ('m:api-call', 'method', 'call', 'b.Api::call', 'b/Api.java', 'java', 4, 6, '', '', '[]')")
        conn.execute("insert into edges values ('m:api-call', 'm:svc-create', 'calls', ?, 5, 1, NULL)", (sure,))
        g2 = Graph(conn, d)
        LINE_CACHE.clear()
        all_files = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
        ups, uts = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, ["create"], {"a/Svc.java"},
                            scope={"a"}, routes=["/x"], seeds={"create": ["m:svc-create"]})
        hit = sorted({r[0] for r in ups.get("create", [])})
        ok(hit == ["a/Peer.java", "b/Api.java"] and "b/Caller.java" not in hit and "a/SvcTest.java" not in hit
           and uts.get("create", {}).get("a/SvcTest.java") == 1,
           "brief: 上游调用点——名字只在这个功能所在的工程里找（别的工程里的同名方法不算），"
           "沿可信调用边真正调到入口的文件不限工程都算；测试文件另算（%s）" % hit)
        ok([r[0] for r in ups.get("/x", [])] == ["ui/api/x.js"],
           "brief: HTTP 入口的路由串到前端文件里搜——前端调用方跟后端不在一个工程，按名字搜不到（%s）" % ups.get("/x"))

        # ---- 接口说明注解：芋道这类仓库不在源码里写 Javadoc，说明全在 @Operation / @Tag 上
        from .scan import annot_text, node_doc, tag_of
        (d / "x/Ctl.java").write_text("\n".join([
            "public class Ctl {", "    @Resource", "    private Svc svc;", "",
            '    @Operation(summary = "新增用户")', '    @PreAuthorize("@ss.hasPermission(\'system:user:create\')")',
            "    public Long create() {", "        BIZ", "    }", "",
            '    @Operation(summary = "多行参数",', '            description = "折行的说明")', "    public void multi() {", "    }", "",
            '    @GetMapping("/x")', "    public void none() {", "    }", "",
            "    /** 老式的 Javadoc 说明 */", '    @Operation(summary = "注解里的说明")', "    public void both() {", "    }", "",
            '    @ApiOperation(value = "旧接口说明")', "    public void legacy() {", "    }", "",
            "    @Scheduled(fixedDelay = 1000, initialDelay = 500)", "    public void tick() {", "    }", "}"]), encoding="utf-8")
        (d / "x/Tagged.java").write_text(
            '@Tag(name = "管理后台 - 用户")\n@RestController\npublic class Tagged {\n    public void run() {\n    }\n}\n', encoding="utf-8")
        LINE_CACHE.clear()
        xl = (d / "x/Ctl.java").read_text(encoding="utf-8").split("\n")
        jn = {n: _fn("x/Ctl.java", "method", n, xl, r"\b%s\(" % n, r"\}$", qn="Ctl::" + n)
              for n in ("create", "multi", "none", "both", "legacy", "tick")}
        docs = {n: node_doc(d, x) for n, x in jn.items()}
        ok(docs["create"] == "新增用户" and docs["multi"] == "多行参数" and docs["none"] == ""
           and docs["both"].startswith("老式的 Javadoc") and docs["legacy"] == "旧接口说明",
           "scan: Java 的接口说明认注解——@Operation(summary = …)、@ApiOperation(value = …)，参数折行也认；有 Javadoc 时 Javadoc 优先"
           "（%s）" % docs)
        ok(annot_text(d, jn["tick"], "Scheduled") == "Scheduled(fixedDelay = 1000, initialDelay = 500)"
           and annot_text(d, jn["create"], "Scheduled") == "Scheduled",
           "scan: 注解原文带参数——@Scheduled 的时间表达式是定时入口最要紧的信息")
        tl = (d / "x/Tagged.java").read_text(encoding="utf-8").split("\n")
        ok(tag_of(d, _fn("x/Tagged.java", "class", "Tagged", tl, r"^public class Tagged", r"^\}$")) == "管理后台 - 用户"
           and tag_of(d, _fn("x/Ctl.java", "class", "Ctl", xl, r"^public class Ctl", r"^\}$")) == "",
           "scan: 类上的 @Tag(name) 认得出——芋道用它写「管理后台 - 用户」这类接口分组")
        conn.execute("insert into nodes values ('m:tagged-run', 'method', 'run', 'x.Tagged::run', 'x/Tagged.java', 'java', 4, 5, '', '', '[]')")
        conn.execute("insert into nodes values ('c:Tagged', 'class', 'Tagged', 'Tagged', 'x/Tagged.java', 'java', 3, 6, '', '', '[]')")
        LINE_CACHE.clear()
        tick = dict(entry, trigger="@Scheduled(fixedDelay = 1000, initialDelay = 500)", handler="Tagged::run", handler_id="m:tagged-run",
                    has_doc=False, line=4, end_line=5)
        pg = build_page(d, dict(group, group="x::Tagged", group_name="Tagged", title="Tagged", file="x/Tagged.java",
                                files=["x/Tagged.java"], entries=[tick], page="knowledge/entries/backend/x/Tagged.md"),
                       Graph(conn, d), {"call_depth": 3}, ctx)
        crm = type("N", (), {"path": "x/views/crm/contract/ContractForm.vue", "name": "ContractForm"})()
        grpc = type("N", (), {"path": "x/ipc/Stub.ts", "name": "Stub"})()
        ok(boundary_tags(crm) == [] and "IPC/契约" in boundary_tags(grpc),
           "pages: 业务词 contract（CRM 合同）不算 IPC 契约——路径正则只认 /ipc/ /grpc/ /proto/（%s / %s）"
           % (boundary_tags(crm), boundary_tags(grpc)))
        file_entry = dict(entry, handler="", handler_id="", signature="", kind="migration")
        pg2 = build_page(d, dict(group, group="x::V1", group_name="V1", title="V1", file="x/V1.sql", files=["x/V1.sql"],
                                 entries=[file_entry], page="knowledge/entries/backend/x/V1.md"), Graph(conn, d),
                         {"call_depth": 3}, ctx)
        ok("| `GET /x` | — |" in pg2,
           "pages: 没有处理方法的文件型入口，处理方法一列写「—」——空的反引号看着像漏了（%s）"
           % [l for l in pg2.split("\n") if "GET /x" in l][:1])
        ok("@Scheduled(fixedDelay = 1000, initialDelay = 500)" in pg and "接口分组：管理后台 - 用户" in pg,
           "pages: 定时入口的触发词带着时间表达式（原来只有一个光杆 @Scheduled）；类上的 @Tag 写成页头的「接口分组」")
    LINE_CACHE.clear()


def _t_repo(ok, with_index):
    """夹具仓：先走不依赖索引的几段，本机有 codegraph 时再建索引走带索引的几段。
    各段共享的状态都挂在 st 上，后面的段接着前面的段在磁盘上留下的东西往下走；哪一段崩了只丢它后面的用例。"""
    d = Path(tempfile.mkdtemp(prefix="kw-selftest-"))
    try:
        run(["git", "-C", str(d), "init", "-q"])
        for rel, text in sorted(FIXTURE.items()):
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        st = SimpleNamespace(d=d)
        st.files, st.root = repo_files(d)
        for step in _REPO_PLAIN:
            _safe(ok, step, st)
        if with_index:
            r = run(["codegraph", "init", "-y", str(d)], timeout=300)
            try:
                st.graph = open_graph(st.root) if r is not None else None
            except IndexUnavailable:
                st.graph = None
            ok(st.graph is not None, "index: 夹具仓建起了 CodeGraph 索引")
            if st.graph is not None:
                for step in _REPO_INDEXED:
                    _safe(ok, step, st)
        else:
            ok(True, "integration: 本机没有 codegraph，跳过带索引的用例")
    finally:
        run(["codegraph", "uninit", "-f", str(d)], timeout=120)
        shutil.rmtree(str(d), ignore_errors=True)


def _repo_files(ok, st):
    """repo_files：git 仓库走 git ls-files，是仓库却列不出文件要明说；read_text 的截断提醒只在默认上限上喊。"""
    # git 仓库走 git ls-files：被 .gitignore 忽略的不进代码全集，已跟踪与未跟踪未忽略的都在。
    # （rev-parse 的输出曾带着结尾换行就传给 git -C，ls-files 必败后静默退回目录遍历，被忽略的构建产物全混了进来）
    with _tmp("kw-selftest-ignore-") as ig:
        run(["git", "-C", str(ig), "init", "-q"])
        (ig / ".gitignore").write_text("ignored/\n*.env\n", encoding="utf-8")
        for rel in ("tracked/a.py", "fresh/b.py", "ignored/x.py", "secrets/.env"):
            (ig / rel).parent.mkdir(parents=True, exist_ok=True)
            (ig / rel).write_text("x = 1\n", encoding="utf-8")
        run(["git", "-C", str(ig), "add", ".gitignore", "tracked/a.py"])
        got, groot = repo_files(ig)
        ok(sorted(got) == [".gitignore", "fresh/b.py", "tracked/a.py"] and groot == ig.resolve(),
           "repo_files: git 仓库走 git ls-files——被 .gitignore 忽略的不进代码全集，已跟踪与未跟踪未忽略的都在（%s）" % sorted(got))
    # read_text 的截断告警只在默认上限上提醒，单位要写对（曾按整除取 MB，上限不到 1MB 时写成「超过 0MB」）。
    # 显式给了小上限的调用（认生成标记、认栈、看卡片抬头）本来就只要开头，文件比 8KB 长是常态，不是事——
    # 见文件就喊的话，真仓库 stack 空跑一次往 stderr 刷了 299 行
    from .util import read_text as _read_text
    cap = READ_CAP
    bigp = st.d / "big-source.txt"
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
    with _tmp("kw-selftest-cap-") as noisy:
        run(["git", "-C", str(noisy), "init", "-q"])
        (noisy / "pkg").mkdir()
        (noisy / "pkg/package.json").write_text('{"dependencies": {"fastify": "^5"}}\n', encoding="utf-8")
        (noisy / "pkg/x.ts").write_text("// pad\n" * 3000 + 'import fastify from "fastify";\n', encoding="utf-8")   # 比 8KB 长
        rc, out, err = _streams(["stack"], noisy)
        rows_nc, _ = doctor(noisy)
        ok(not [r for r in rows_nc if r[1] in (".gitignore", "AGENTS.md 路由块") and r[0] == "warn"],
           "doctor: 还没配置的仓库不给「去 render」的药方（render 在那里会因缺配置退出码 3）——"
           ".gitignore 与路由块写成「还没配置」（%s）" % [r for r in rows_nc if r[1] in (".gitignore", "AGENTS.md 路由块")])
        ok(rc == 0 and "ts-fastify" in out and not err,
           "stack: 读比 8KB 长的源文件的开头来认栈，不往 stderr 喊截断（%s）" % err.strip()[:80])
        from . import util as util_mod
        real_run = util_mod.run                 # 是 git 仓库、git ls-files 却失败了（出错、大仓库超时）：不能悄悄改按目录遍历
        util_mod.run = lambda cmd, cwd=None, timeout=120: None if "ls-files" in cmd else real_run(cmd, cwd, timeout)
        try:
            said = _err(repo_files, noisy)
        finally:
            util_mod.run = real_run
        ok("ls-files" in said, "repo_files: 是 git 仓库却列不出文件就明说——按目录遍历的范围与 git 的不同，"
           "--write 会照另一个范围重写整份索引，下一次又换回来（%s）" % said)


def _repo_stack(ok, st):
    """认栈（13 个栈全认出来）、认模块、认托管方；stack 空跑与 --write 落盘；子模块跟着上层认出的栈走；已有配置时不覆盖。"""
    reg = load_registry()
    found = detect_stacks(st.files, st.root, reg)
    st.ids = sorted(s["id"] for s in found)
    ok(st.ids == ["go-http", "java-spring", "proto", "python-fastapi", "rust-tauri", "sql-migration", "ts-express",
               "ts-fastify", "ts-hono", "ts-koa", "ts-react", "ts-vue", "vue-uniapp"],
       "stack: 13 个栈全认出来（%s）" % "、".join(st.ids))
    ok(detect_host(st.root) == "none", "stack: 无远端时 host = none")
    # 托管方只看主机名：路径里的字样不算（github 上的仓库可以叫 gitee-mirror）；
    # 镜像域名在名字后面带一串数字（git@gitee199.com:…）也要认——只认「等于 key 的那一段」时它会掉成 other
    run(["git", "-C", str(st.d), "remote", "add", "origin", "git@gitee199.com:shiping5/step-by-step.git"])
    ok(detect_host(st.d) == "gitee", "stack: origin 是 git@gitee199.com:… 时 host = gitee（真跑 git remote get-url）")
    run(["git", "-C", str(st.d), "remote", "set-url", "origin", "git@github.com:acme/gitee-mirror.git"])
    ok(detect_host(st.d) == "github", "stack: 路径里带 gitee 字样、主机是 github 时 host = github")
    run(["git", "-C", str(st.d), "remote", "remove", "origin"])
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
    mods = {m["path"]: m["stacks"] for m in detect_modules(st.files, found, st.root)}
    ok(mods.get("app") == ["rust-tauri"] and mods.get("svc") == ["java-spring"] and "tools" not in " ".join(mods)
       and mods.get("ui") == ["ts-react"] and mods.get("admin") == ["ts-vue"],
       "stack: src-tauri 归到上一层模块；React、Vue 模块各认各的栈")
    mlist = detect_modules(st.files, found, st.root)
    counts = {m["path"]: m["files"] for m in mlist}
    ok(counts["mini"] == 6 and counts["mini/src/uni_modules/uni-badge"] == 2 and counts["app"] == 4
       and sum(counts.values()) == len([f for f in st.files if module_of(f, mlist) in counts]),
       "stack: 模块的文件数各算各的（%s）" % counts)
    buf = _run(["stack"], st.d)[1]  # 报告在空跑里看；--write 只报结果
    rc, wrote = _run(["stack", "--write"], st.d)
    st.cfg = json.loads((st.d / CONFIG_NAME).read_text(encoding="utf-8"))
    ok(rc == 0 and st.cfg["stacks"] == st.ids and st.cfg["host"] == "none" and "已写入" in wrote
       and len(wrote.strip().split("\n")) <= 3,
       "stack --write: 配置落盘，只报「已写入」（%d 行）" % len(wrote.strip().split("\n")))
    ok(all(g in st.cfg["ignore_globs"] for g in (".codegraph/**", "graphify-out/**", ".claude/**"))
       and not (st.d / ".codegraph").exists(),
       "stack --write: 本地索引目录还没建也进 ignore_globs——冷启动时 .codegraph/ 到阶段 2 才建，"
       "而配置阶段 1 就写好了（%s）" % st.cfg["ignore_globs"])
    ok("vue" in buf and "tsx" in buf, "stack: 模块表的主要语言列有值")
    with _tmp("kw-selftest-inh-") as inh:
        for rel in ("m/pom.xml", "m/api/pom.xml"):
            (inh / rel).parent.mkdir(parents=True, exist_ok=True)
            (inh / rel).write_text("<project><dependencies><dependency><artifactId>m-common</artifactId>"
                                   "</dependency></dependencies></project>", encoding="utf-8")
        ilist = detect_modules(["m/pom.xml", "m/api/pom.xml"],
                               [{"id": "java-spring", "evidence": [{"file": "m/pom.xml"}]}], inh)
        imods = {m["path"]: m["stacks"] for m in ilist}
        ok(imods.get("m/api") == ["java-spring"],
           "stack: 子模块自己的清单里没有框架标记（Maven 的纯 API 子模块只依赖内部包）时，跟着上层认出的栈走"
           "（yudao 的 mp-api、report-api 原来报「未识别的模块」）（%s）" % imods)
        ok([m["path"] for m in ilist if m.get("inherited")] == ["m/api"],
           "stack: 靠继承认栈的模块带 inherited 记号——报告靠它点名（%s）" % [(m["path"], m.get("inherited")) for m in ilist])
    ok("已有知识源" not in buf or "knowledge（本技能的" not in buf,
       "stack: --write 之后重跑 stack，自己的 knowledge/ 不算「已有知识源」（--write 之前没有这一条）")
    ok("svc/build/**" in st.cfg["ignore_globs"] and "**/build/**" not in st.cfg["ignore_globs"],
       "stack: 只有 Gradle 模块的 build/ 算产物目录，前端的 build/ 不算")
    ok("未识别的模块 3 个" in buf and "1 个只有 TS/JS（bot）" in buf
       and "1 个没有代码文件（internal/tsconfig）" in buf
       and "1 个带页面文件或别的语言（misc）" in buf,
       "stack: 未识别的模块按形态分——只有 TS/JS 的、没有代码的、要读代码的")
    cfgmods = {m["path"]: m["stacks"] for m in st.cfg["modules"]}
    ok("**/uni_modules/**" in st.cfg["ignore_globs"] and "按栈的约定忽略" in buf
       and cfgmods.get("mini") == ["ts-vue", "vue-uniapp"] and not [p for p in cfgmods if "/uni_modules/" in p]
       and cfgmods.get("umi/src/widgets") == ["ts-react"] and cfgmods.get("py/libs/helpers") == ["python-fastapi"]
       and cfgmods.get("edge") == ["ts-hono"] and cfgmods.get("gateway") == ["ts-express", "ts-koa"]
       and cfgmods.get("inherited") == ["ts-express"],
       "stack: 栈自带的忽略约定（uni_modules）进提议，被忽略的目录不算模块")
    # ---- 已有 wiki.json 时的 stack：.gradle.kts 是构建脚本不算 Kotlin 源码（svc 只有 Java 源码，别报 java,kotlin）
    buf = _run(["stack"], st.d)[1]
    svc_row = next(l for l in buf.split("\n") if l.strip().startswith("svc "))
    ok("java" in svc_row and "kotlin" not in svc_row,
       "stack: 模块表的主要语言不算 .gradle.kts——Java 服务不再是「java,kotlin」（…%s）" % svc_row.strip()[-30:])
    rc, buf = _run(["stack", "--write"], st.d)
    ok(rc == 0 and len(buf.strip().split("\n")) <= 3 and "未覆盖" in buf,
       "stack --write: 已有配置又没带 --force 时只报「已存在、未覆盖」——不再把整份报告重印一遍（%d 行）"
       % len(buf.strip().split("\n")))


def _repo_stack2(ok, st):
    """专门的仓：读已有配置、生成器产物清单、脚手架、知识源、本地索引、分档提议，--force 只重建扫出来的几样。"""
    with _tmp("kw-selftest-stack2-") as s2:
        for rel, text in {"pkg/package.json": '{"name": "p", "dependencies": {"fastify": "^5"}}\n',
                          "pkg/src/routes.ts": "export const r = 1;\n",
                          "pkg/.openapi-generator/FILES": "src/models/A.rs\nsrc/models/B.rs\n",
                          "pkg/src/models/A.rs": "/* Generated by openapi-generator */\n",
                          "pkg/src/models/B.rs": "/* Generated by openapi-generator */\n",
                          "pkg/src/lib.rs": "pub fn hand_written() {}\n",
                          "ui/package.json": '{"name": "u", "dependencies": {"react": "^19"}}\n',
                          "ui/src/App.tsx": 'import React from "react";\n',
                          "ui/src/Random.tsx": "export const R = 1;\n",
                          "tools/scaffolds/demo/package.json": '{"name": "demo"}\n',
                          "a/gen/g1.rs": "// Generated by poc\n", "b/generated/g2.rs": "// Generated by poc\n",
                          "svc2/build.gradle.kts": "plugins { java }\n",
                          "svc2/src/main/java/A.java": "class A {}\n"}.items():
            (s2 / rel).parent.mkdir(parents=True, exist_ok=True)
            (s2 / rel).write_text(text, encoding="utf-8")
        (s2 / ".codegraph").mkdir()
        (s2 / ".qoder/repowiki").mkdir(parents=True)
        (s2 / ".qoder/repowiki/x.md").write_text("x", encoding="utf-8")
        rc, buf = _run(["stack"], s2)
        out2 = buf
        ok(rc == 0 and "代码生成器的产物" in out2 and "pkg/src/models/**" in out2,
           "stack: .openapi-generator/FILES 清单里的产物计入忽略（整目录都在清单里写 目录/**）")
        ok("识别出的入库生成物目录" in out2 and "a/gen/**" in out2 and "b/generated" not in out2,
           "stack: 已被 **/generated/** 这类默认项盖住的生成物目录不再单列")
        ok("疑似脚手架、示例或 PoC 的模块" in out2 and "tools/scaffolds/demo" in out2,
           "stack: 疑似脚手架 / PoC 的模块点名（tools/scaffolds/demo）")
        ok("已有知识源" in out2 and ".qoder/repowiki" in out2, "stack: 已有知识源逐个提示处置")
        ok("本地索引目录" in out2 and ".codegraph" in out2, "stack: 报告里列出已计入忽略的本地索引目录")
        ok("分档（tiers，必配）" in out2 and '"ui", "ui/**"' in out2,
           "stack: 界面端与服务端同仓时提议 tiers（前端 = 只有界面端栈的模块）")
        ok("最多的几处" in out2, "stack: 没归角色的文件列出最多的几处目录，不只报个数")
        _run(["stack", "--write"], s2)
        cfg2 = json.loads((s2 / CONFIG_NAME).read_text(encoding="utf-8"))
        ok(".codegraph/**" in cfg2["ignore_globs"] and "pkg/src/models/**" in cfg2["ignore_globs"]
           and "a/gen/**" in cfg2["ignore_globs"] and "b/generated/**" not in cfg2["ignore_globs"],
           "stack --write: 本地索引、生成器清单、gen 目录都进 ignore_globs，默认项盖住的不重复写")
        cfg2.update({"tiers": [{"id": "f", "display": "前", "match": ["ui", "ui/**"]}],
                     "roles": [{"id": "x", "display": "X", "stack": "ts-fastify", "match": [{"glob": ["**/x/**"]}]}],
                     "extra_entries": [{"file": "pkg/src/routes.ts", "kind": "http_route"}], "call_depth": 7, "language": "en",
                     "scan": {"ts-fastify": {"page_file_skip_glob": ["**/Modal.tsx"]}},
                     "suspect_ignore": ["ui/src/Random.tsx"]})
        write_if_changed(s2 / CONFIG_NAME, stable_json(cfg2))
        buf = _run(["stack", "--write", "--force"], s2)[1]
        cfg3 = json.loads((s2 / CONFIG_NAME).read_text(encoding="utf-8"))
        ok(cfg3.get("tiers") == cfg2["tiers"] and cfg3.get("roles") == cfg2["roles"]
           and cfg3.get("extra_entries") == cfg2["extra_entries"] and cfg3.get("call_depth") == 7 and cfg3.get("language") == "en"
           and cfg3.get("scan") == cfg2["scan"]
           and any(m["path"] == "ui" for m in cfg3["modules"]),
           "stack --write --force 只重建扫出来的几样——tiers / roles / extra_entries / scan / call_depth / language 原样保留")
        ok(cfg3.get("suspect_ignore") == cfg2["suspect_ignore"],
           "stack --write --force：suspect_ignore 也原样保留——核实过的「疑似漏识别」是用户的裁决、不是扫出来的，"
           "重建冲掉的话 entries 每次重跑都把那些文件重报一遍（现在是 %s）" % cfg3.get("suspect_ignore"))


def _repo_stack_more(ok, st):
    """stack 报告与重建的几处口径：生成器清单与包根自己的文件、靠继承认栈的模块点名、给不出能用的 tiers 提议时不给、空 tiers 算定过、坏角色不挡报告与重建、--json 不落盘、证据总数照实报。"""
    from .stacks import detect_generator_output
    with _tmp("kw-selftest-genroot-") as g5:
        (g5 / "pkg/.openapi-generator").mkdir(parents=True)
        (g5 / "pkg/.openapi-generator/FILES").write_text("pom.xml\nsrc/main/java/A.java\n", encoding="utf-8")
        got = detect_generator_output(["pkg/.openapi-generator/FILES", "pkg/pom.xml", "pkg/src/main/java/A.java", "pkg/Hand.java"], g5)
        ok(got == ["pkg/pom.xml", "pkg/src/main/java/**"],
           "stack: 生成器清单里列在包根自己的文件也计入忽略——只看严格在包根之下的目录的话，生成的 pom.xml 留在文件集里，"
           "立出一个幻影模块，还给认栈供证据（%s）" % got)
        (g5 / "pkg/.openapi-generator/FILES").write_text(".openapi-generator/FILES\npom.xml\nsrc/main/java/A.java\n", encoding="utf-8")
        got = detect_generator_output(["pkg/.openapi-generator/FILES", "pkg/pom.xml", "pkg/src/main/java/A.java"], g5)
        ok(got == ["pkg/**"], "stack: 包根自己的文件全在清单里就整包忽略，不再把下面的目录逐个列出来（%s）" % got)
    with _tmp("kw-selftest-stack5-") as s5:
        for rel, text in {"svc/pom.xml": "<project><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId>"
                                         "</dependency></dependencies></project>",
                          "svc/api/pom.xml": "<project><dependencies><dependency><artifactId>svc-common</artifactId>"
                                             "</dependency></dependencies></project>",
                          "svc/api/A.java": "class A {}\n", "svc/B.java": "class B {}\n"}.items():
            (s5 / rel).parent.mkdir(parents=True, exist_ok=True)
            (s5 / rel).write_text(text, encoding="utf-8")
        rc, buf = _run(["stack"], s5)
        ok(rc == 0 and "跟着上层认栈的模块 1 个（svc/api）" in buf,
           "stack: 靠继承认栈的模块在模块表下面点名——门槛不看清单声明了什么依赖，用了登记表不认的框架的子模块也跟着上层走，"
           "不点名就没人去判（%s）" % [l.strip() for l in buf.split("\n") if "跟着上层" in l])
        _run(["stack", "--write"], s5)
        c5 = json.loads((s5 / CONFIG_NAME).read_text(encoding="utf-8"))
        c5["roles"] = [{"id": "zzuser", "stack": "java-spring", "match": [{"glob": "**/api/**"}]},
                       {"id": "svc", "stack": "no-such-stack", "match": [{"glob": "**/svc/**"}]}]
        write_if_changed(s5 / CONFIG_NAME, stable_json(c5))
        rc, buf, err = _streams(["stack"], s5)
        out5 = buf
        ok(rc == 0 and re.search(r"^  java-spring\s+[^\n]*\bzzuser\b", out5, re.M) and "第 2 条" in out5
           and "no-such-stack" in out5,
           "stack: wiki.json 的 roles 里有一条读不了——报告照出、好的角色照算、坏的那条点名（从前一条坏角色就让整个命令"
           "在打出报告前退出；退出码 %s）" % rc)
        rc, buf = _run(["stack", "--write", "--force"], s5)
        c5b = json.loads((s5 / CONFIG_NAME).read_text(encoding="utf-8"))
        ok(rc == 0 and "第 2 条" in buf and c5b.get("roles") == c5["roles"],
           "stack --write --force：roles 里有读不了的条目也照常重建、结果里点名——修复的入口不能被一条坏角色挡住；"
           "这几条原样保留，重建不等于修好（退出码 %s）" % rc)
        c5b["modules"] = "svc"                 # 别的键坏了（existing_config 给 {}）：角色要按原始解析算，与落盘同一口径
        write_if_changed(s5 / CONFIG_NAME, stable_json(c5b))
        rc, buf = _run(["stack"], s5)
        ok(rc == 0 and re.search(r"^  java-spring\s+[^\n]*\bzzuser\b", buf, re.M),
           "stack: wiki.json 别的键坏了时角色照样算进命中数——从前预览按校验过的配置取（空）、落盘却按原始解析保留，"
           "确认时看到的角色和写下去的不一样（退出码 %s）" % rc)
        raw5 = (s5 / CONFIG_NAME).read_bytes()
        rc, buf, err = _streams(["stack", "--json", "--write", "--force"], s5)
        ok(rc == 3 and not buf and "--json" in err and (s5 / CONFIG_NAME).read_bytes() == raw5,
           "stack: --json 与 --write 同用时明说不落盘——从前打出 JSON、退出码 0，却一个字不写（退出码 %s，%s）"
           % (rc, err.strip()[:70]))
    with _tmp("kw-selftest-stack6-") as s6:
        for rel, text in {"package.json": '{"name": "m", "dependencies": {"vue": "^3"}}\n',
                          "pom.xml": "<project><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId>"
                                     "</dependency></dependencies></project>",
                          "a.vue": "<template><div/></template>\n", "A.java": "class A {}\n"}.items():
            (s6 / rel).parent.mkdir(parents=True, exist_ok=True)
            (s6 / rel).write_text(text, encoding="utf-8")
        rc, buf = _run(["stack"], s6)
        out6 = buf
        ok(rc == 0 and "分档（tiers，必配）" in out6 and '"match": []' not in out6 and "手写" in out6,
           "stack: 前后端的栈都在同一个模块里（没有只有界面端栈的模块）时给不出能用的 tiers 提议——只提示手写，"
           "不给 match 为空的写法（照抄进去读配置就报错）（%s）"
           % [l.strip() for l in out6.split("\n") if "tiers" in l][:3])
        _run(["stack", "--write"], s6)
        c6 = json.loads((s6 / CONFIG_NAME).read_text(encoding="utf-8"))
        c6["tiers"] = []                         # 用户定了不分档
        write_if_changed(s6 / CONFIG_NAME, stable_json(c6))
        buf = _run(["stack"], s6)[1]
        ok("分档（tiers，必配）" not in buf,
           "stack: wiki.json 里写了 \"tiers\": []（定了不分档）就不再替用户提议分档")
        _run(["stack", "--write", "--force"], s6)
        ok(json.loads((s6 / CONFIG_NAME).read_text(encoding="utf-8")).get("tiers") == [],
           "stack --write --force：\"tiers\": [] 原样保留——空列表也是用户的裁决，按真值判断会把它抹掉")
    with _tmp("kw-selftest-count-") as s8:
        for i in range(61):
            (s8 / ("m%02d" % i)).mkdir()
            (s8 / ("m%02d/package.json" % i)).write_text('{"name": "m", "dependencies": {"fastify": "^5"}}\n', encoding="utf-8")
        rc, buf = _run(["stack", "--json"], s8)
        st8 = {s_["id"]: s_ for s_ in json.loads(buf)["stacks"]}
        buf = _run(["stack"], s8)[1]
        ok(rc == 0 and st8["ts-fastify"].get("count") == 61 and len(st8["ts-fastify"]["evidence"]) == 60
           and "等 61 处" in buf,
           "stack: 证据给人看的截到 60 处，总数照实报（--json 的 count、报告的「等 N 处」）——先截断再数的话，"
           "两百个 pom 的仓库也只说「等 60 处」（count=%s，留下的证据 %s 条）"
           % (st8["ts-fastify"].get("count"), len(st8["ts-fastify"]["evidence"])))


def _repo_prefix(ok, st):
    """Fastify 的路由前缀拼进触发词；wiki.json 的 scan 按仓库补页面扫描的 glob（专门的仓）。"""
    with _tmp("kw-selftest-prefix-") as e2:
        for rel, text in {
            "pkg/package.json": '{"name":"p","dependencies":{"fastify":"^5"}}\n',
            "pkg/src/routes/vip.ts": 'import type { FastifyInstance } from "fastify";\n'
                                     'export const vipRoutes = (app: FastifyInstance) => {\n'
                                     '  app.get("/entitlements", async () => ({}));\n'
                                     '  app.post("/claims", async () => ({}));\n};\n',
            # 默认导入；前缀带尾斜杠；/v2beta 不是已经带了 /v2 的路径
            "pkg/src/routes/beta.ts": 'import type { FastifyInstance } from "fastify";\n'
                                     'export const betaRoutes = (app: FastifyInstance) => {\n'
                                     '  app.get("/things", async () => ({}));\n'
                                     '  app.get("/v2beta/legacy", async () => ({}));\n};\n'
                                     'export default betaRoutes;\n',
            # 命名空间导入
            "pkg/src/routes/gamma.ts": 'import type { FastifyInstance } from "fastify";\n'
                                      'export async function gammaRoutes(app: FastifyInstance) {\n'
                                      '  app.get("/g", async () => ({}));\n}\n'
                                      'export default gammaRoutes;\n',
            # 在 register 处 require
            "pkg/src/routes/delta.ts": 'import type { FastifyInstance } from "fastify";\n'
                                      'export const deltaRoutes = (app: FastifyInstance) => {\n'
                                      '  app.get("/d", async () => ({}));\n};\n',
            "pkg/src/server.ts": 'import { vipRoutes } from "./routes/vip.js";\n'
                                'import betaRoutes from "./routes/beta.js";\n'
                                'import * as gammaRoutes from "./routes/gamma.js";\n'
                                'import fp from "fastify-plugin";\n'
                                'export async function build(app) {\n'
                                '  await app.register(vipRoutes, { prefix: "/v1/vip" });\n'
                                '  await app.register(vipRoutes, { prefix: "/v9" });\n'
                                '  await app.register(betaRoutes, { prefix: "/v2/" });\n'
                                '  await app.register(fp(gammaRoutes), { prefix: "/v3" });\n'
                                '  await app.register(require("./routes/delta"), { prefix: "/v4" });\n}\n',
            "web/package.json": '{"name":"w","dependencies":{"react":"^19"}}\n',
            "web/src/views/Ok.tsx": 'import React from "react";\nexport const Ok = () => <div />;\n',
            "web/src/views/Modal.tsx": 'import React from "react";\nexport const Modal = () => <div />;\n',
            # 注册处的第一个实参是动态 import()、默认 + 具名写在一起的导入、命名空间成员、内联的箭头函数；
            # 以及从路由文件导入的工厂（adminRoutes(deps)）——插件是调用的名字，实参是它的选项
            "pkg/src/other.ts": 'import { routes } from "./routes/handlers.js";\n'
                               'import mixed, { helper } from "./routes/mixed.js";\n'
                               'import * as ns from "./routes/ns.js";\n'
                               'import { adminRoutes } from "./routes/admin.js";\n'
                               'export async function buildOther(app, deps) {\n'
                               '  await app.register(import("./routes/things.js"), { prefix: "/v5" });\n'
                               '  await app.register(mixed, { prefix: "/v6" });\n'
                               '  await app.register(ns.plugin, { prefix: "/v7" });\n'
                               '  await app.register(async (fastify) => { fastify.get(routes("/inline"), async () => ({})); }, { prefix: "/v8" });\n'
                               '  await app.register(adminRoutes(deps), { prefix: "/v10" });\n}\n',
            "pkg/src/routes/admin.ts": 'export const adminRoutes = (opts) => (app) => {\n  app.get("/admin-home", async () => ({}));\n};\n',
            "pkg/src/routes/handlers.ts": 'export const routes = (app) => {\n  app.get("/h", async () => ({}));\n};\n',
            "pkg/src/routes/things.ts": 'export default (app) => {\n  app.get("/t", async () => ({}));\n};\n',
            "pkg/src/routes/mixed.ts": 'export default (app) => {\n  app.get("/m", async () => ({}));\n};\nexport const helper = 1;\n',
            "pkg/src/routes/ns.ts": 'export const plugin = (app) => {\n  app.get("/n", async () => ({}));\n};\n',
        }.items():
            (e2 / rel).parent.mkdir(parents=True, exist_ok=True)
            (e2 / rel).write_text(text, encoding="utf-8")
        _run(["stack", "--write"], e2)
        cfg_e2 = json.loads((e2 / CONFIG_NAME).read_text(encoding="utf-8"))
        cfg_e2["scan"] = {"ts-react": {"page_file_skip_glob": ["**/Modal.tsx"]}}
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf2, err2 = _streams(["entries", "--json", "--write"], e2)
        ok(rc == 3 and "--json" in err2 and "不落盘" in err2,
           "entries: --json 与 --write 同给一句话拦下——不是打出 JSON、退出码 0，却一个字不写（%s）" % err2.strip()[:60])
        rc, buf = _run(["entries", "--json"], e2)
        edoc2 = json.loads(buf)
        es = sorted(e["trigger"] for g in edoc2["groups"] for e in g["entries"])
        ok(rc == 0 and "GET /v1/vip/entitlements" in es and "POST /v1/vip/claims" in es
           and not [t for t in es if t.endswith("/entitlements") and "/v1/vip" not in t],
           "entries: 登记表标了 prefix_at_register 的栈，注册处的前缀拼进触发词——"
           "路由文件里写的路径不带前缀，前缀挂在 app.register(x, { prefix })（%s）" % es[:4])
        pages_of = [e["file"] for g in edoc2["groups"] if g["stack"] == "ts-react" for e in g["entries"]]
        ok("web/src/views/Ok.tsx" in pages_of and "web/src/views/Modal.tsx" not in pages_of,
           "entries: wiki.json 的 scan 按仓库补 page_file_skip_glob——弹窗不是页面，不用改全局登记表（%s）" % pages_of)
        ok(all(t in es for t in ("GET /v2/things", "GET /v2/v2beta/legacy", "GET /v3/g", "GET /v4/d"))
           and not [t for t in es if t.endswith("/things") and t != "GET /v2/things"],
           "entries: 前缀拼得全——默认导入、命名空间导入、register(require(…))、实参里带括号的注册都认；"
           "带尾斜杠的前缀不拼出 //；/v2beta 不算已经带了 /v2（%s）"
           % sorted(t for t in es if t.startswith(("GET /v2", "GET /v3", "GET /v4"))))
        th_e = next(e for g in edoc2["groups"] for e in g["entries"] if e["trigger"] == "GET /v2/things")
        ok(th_e["id"].endswith("GET /v2/things"),
           "entries: 前缀拼进触发词后 id 同步重拼——id 对得上自己的触发词，同文件里带前缀与不带前缀的两条在索引页可分辨（%s）"
           % th_e["id"])
        ok(edoc2.get("multi_prefix") == {"pkg/src/routes/vip.ts": ["/v1/vip", "/v9"]},
           "entries: 同一个路由文件挂了不止一个前缀——触发词只带第一处的，其余的点名（--json 的 multi_prefix：%s）"
           % edoc2.get("multi_prefix"))
        ok(all(t in es for t in ("GET /v5/t", "GET /v6/m", "GET /v7/n", "GET /h", "GET /v10/admin-home"))
           and not [t for t in es if t.endswith(("/t", "/m", "/n", "/h", "/admin-home"))
                    and t not in ("GET /v5/t", "GET /v6/m", "GET /v7/n", "GET /h", "GET /v10/admin-home")],
           "entries: register 的第一个实参是插件本身才算——import(\"./x.js\")、默认与具名写在一起的导入、ns.plugin、"
           "从路由文件导入的工厂 adminRoutes(deps) 都认；动态 import 的路径串、内联箭头函数里的标识符不会被当成导入进来的名字"
           "挂到无关文件上（%s）" % sorted(t for t in es if t.endswith(("/t", "/m", "/n", "/h", "/admin-home"))))
        buf = _run(["entries"], e2)[1]
        ok("pkg/src/routes/vip.ts：/v1/vip、/v9" in buf,
           "entries: 控制台也点名挂了多个前缀的路由文件——别让人以为它只挂在第一处")
        cfg_e2["scan"] = {"ts-react": {"page_file_skip_glob": "**/Modal.tsx"}}          # 写成单个字符串也认
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf = _run(["entries", "--json"], e2)
        pages_of = [e["file"] for g in json.loads(buf)["groups"] if g["stack"] == "ts-react"
                    for e in g["entries"]]
        ok(rc == 0 and "web/src/views/Modal.tsx" not in pages_of,
           "entries: wiki.json 的 scan 把 glob 写成单个字符串也认——与登记表里的 glob 同一口径（%s）" % pages_of)
        cfg_e2["scan"] = {"ts-react": {"page_file_skip_glob": ["**/Modal.tsx", None, 42]}}     # 列表里混进了非字符串
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf = _run(["entries"], e2)
        ok(rc == 3 and "scan.ts-react.page_file_skip_glob" in buf and "非空" in buf,
           "entries: scan 的列表里混进非字符串的项也给一句话——悄悄滤掉的话，改了一轮还以为生效了（%s）" % buf.strip()[-80:])
        cfg_e2["scan"] = {"ts-react": {"page_file_skip_glob": {"glob": "**/Modal.tsx"}}}     # 形状写错了
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf = _run(["entries"], e2)
        ok(rc == 3 and "scan.ts-react.page_file_skip_glob 要是列表" in buf,
           "entries: scan 的形状写错了给一句话、退出码 3——不悄悄当作没补，让人以为生效了（%s）" % buf.strip()[-70:])


def _repo_config(ok, st):
    """给夹具仓配档；清单证据不截断；glob、extra_entries 的形状、导入串解析。"""
    st.cfg["tiers"] = [{"id": "frontend", "display": "前端", "match": ["app", "app/**"]},
                    {"id": "backend", "display": "后端", "match": ["*"]}]
    write_if_changed(st.d / CONFIG_NAME, stable_json(st.cfg))
    with _tmp("kw-selftest-caps-") as caps:                                   # 清单证据不截断：大仓库里清单文件有几百个，靠后的模块也要认出来
        for i in range(65):
            (caps / ("m%02d" % i)).mkdir()
            (caps / ("m%02d" % i) / "package.json").write_text(
                '{"name": "m%d"%s}\n' % (i, ', "dependencies": {"fastify": "^5"}' if i == 64 else ""), encoding="utf-8")
        cfiles, croot = repo_files(caps)
        ok(any(e["file"] == "m64/package.json" for s_ in detect_stacks(cfiles, croot, load_registry())
               if s_["id"] == "ts-fastify" for e in s_["evidence"]), "stack: 第 65 个清单文件也看（证据不截断）")
    # glob
    ok(matches("a/infrastructure/x/Y.java", ["**/infrastructure/**"]) and not matches("a/infrastructure.java", ["**/infrastructure/**"])
       and matches("x/gen/a.pb.go", ["*.pb.go"]), "glob: ** 与按文件名匹配")
    # extra_entries（wiki.json 里用户点名的入口）的形状
    errs = []
    for bad in ("nope", {"glob": "misc/**", "file": "misc/hook.go"}, {"glob": "misc/**"},
                {"glob": "misc/**", "kind": "Http"}, {"file": "nope/X.java", "kind": "x"},
                {"glob": [""], "kind": "x"}, {"file": "misc/hook.go", "kind": "x", "trigger": ""}):
        errs.append(_err(_extras, {"extra_entries": [bad]}, st.files, none="(没报错)"))
    ok(len(errs) == 7 and all("extra_entries" in e and "没报错" not in e for e in errs),
       "extra_entries: 不是对象、glob 与 file 同写、缺 kind、kind 大写、file 不在代码全集、空 glob、空 trigger——各报一句话（%s）" % errs)
    ok(_extras({"extra_entries": [{"glob": "misc/*.go", "kind": "http_route"},
                                  {"file": "bot/src/server.ts", "kind": "cli", "symbol": "main"}]}, st.files)
       == [({"glob": "misc/*.go", "kind": "http_route"}, ["misc/hook.go"]),
           ({"file": "bot/src/server.ts", "kind": "cli", "symbol": "main"}, ["bot/src/server.ts"])],
       "extra_entries: glob 展开排序、file 原样；空命中不报（glob 留给将来的文件）")
    ok(_extras({}, st.files) == [], "extra_entries: 没写就当没有")
    said = _err(_extras, {"ignore_globs": ["misc/**"], "extra_entries": [{"file": "misc/hook.go", "kind": "x"}]}, st.files,
                none="(没报错)")
    ok("ignore_globs" in said,
       "extra_entries: file 指的文件被 ignore_globs 盖住——一句话拦下，用户明确忽略的代码不靠点名绕回索引（%s）" % said)
    ok(_extras({"ignore_globs": ["misc/**"], "extra_entries": [{"glob": "misc/*.go", "kind": "http_route"}]}, st.files)
       == [({"glob": "misc/*.go", "kind": "http_route"}, [])],
       "extra_entries: glob 命中里被 ignore_globs 盖住的也剔掉——报错文案说的一直是这个口径")
    gh = _extras({"extra_entries": [{"glob": "misc/*.go", "kind": "cli", "symbol": "hook", "trigger": "hook"}]}, st.files)
    ok(gh == [({"glob": "misc/*.go", "kind": "cli", "symbol": "hook", "trigger": "hook"}, ["misc/hook.go"])],
       "extra_entries: glob 也能带 symbol——命中的每个文件里按名字找那个方法（%s）" % gh)
    fset = set(st.files)
    ok(resolve_import("@/views/SettingsView.vue", "admin/src/router/index.ts", fset, st.root) == "admin/src/views/SettingsView.vue"
       and resolve_import("../views/SettingsView.vue", "admin/src/router/index.ts", fset, st.root) == "admin/src/views/SettingsView.vue"
       and resolve_import("@/lib/util", "web/src/routes/ping.ts", fset, st.root) == "web/src/lib/util.ts"
       and resolve_import("@/nope", "web/src/routes/ping.ts", fset, st.root) is None
       and resolve_import("@/lib/util.ts", "src/router/index.ts", {"package.json", "src/lib/util.ts"}, st.root) == "src/lib/util.ts",
       "routes: 导入串解析认 tsconfig 的别名、所在包的 src/、相对路径")


def _repo_entries_regex(ok, st):
    """没有索引：入口走兜底正则；默认提议的功能 id。"""
    st.groups, suspects, _ = scan_entries(st.root, st.files, st.cfg, load_registry(st.ids), None)
    got = {}
    for g in st.groups:
        for e in g["entries"]:
            got[(g["stack"], e["kind"])] = got.get((g["stack"], e["kind"]), 0) + 1
    ok(all(k in got for k in (("java-spring", "http_route"), ("ts-fastify", "http_route"), ("rust-tauri", "ipc_command"),
                               ("python-fastapi", "http_route"), ("proto", "proto_service"), ("sql-migration", "migration"),
                               ("ts-react", "page_route"), ("ts-vue", "page_route"), ("ts-vue", "page_file"),
                               ("vue-uniapp", "page_route"))),
       "entries(兜底正则): 没有索引也扫得出入口（%s）" % sorted(got))
    ok(all(e["source"] in ("regex", "file", "table") for g in st.groups for e in g["entries"]),
       "entries(兜底正则): 来源都标成 regex/file/table")
    # 没有清单认领的目录（modules 没写）里：ts-fastify 的兜底正则匹配裸 Express/Koa 写法（receiver 撞名），
    # 但这些文件 import 的是别的框架——imports_exclude 排除，不再同一条路由两个栈各记一遍
    groups2, _, _ = scan_entries(st.root, st.files, {"ignore_globs": []},
                                 load_registry(["ts-express", "ts-fastify", "ts-koa"]), None)
    dou = {(g["stack"], e["trigger"]) for g in groups2 for e in g["entries"] if e["file"] == "gateway/src/koa.ts"}
    ok(dou and dou == {("ts-koa", "GET /k/items")},
       "entries(兜底正则): 没认领的目录里 Koa 写法只归 ts-koa——ts-fastify 的兜底正则把导入了别的框架的文件排除，"
       "不把裸 Express/Koa 各记一遍；fastify 插件文件不 import fastify（app 是参数），所以只能反向排除（%s）" % sorted(dou))
    umi = sorted((g["stack"], e["trigger"], e["source"]) for g in st.groups for e in g["entries"] if g["module"].startswith("umi"))
    ok(umi == [("ts-react", "/user/login", "table"), ("ts-react", "/w", "table"), ("ts-react", "/welcome", "table")],
       "entries(兜底正则): umi 的路由表——字符串组件、routes 嵌套、redirect 不算；没声明依赖的包继承上层的栈（%s）" % umi)
    imp = {e["trigger"]: e.get("imports") for g in st.groups for e in g["entries"] if g["module"].startswith("umi") and e["source"] == "table"}
    ok(imp.get("/user/login") == ["umi/src/pages/user/components/Form.tsx"],
       "entries(兜底正则): 路由指向的页面文件索引里没有根节点时，按导入串给出直接依赖（%s）" % imp)
    ok(any(e["trigger"] == "GET /helper" for g in st.groups for e in g["entries"]),
       "entries(兜底正则): 依赖声明在上层的子包，入口照样记到上层的栈名下")
    rep = [e for g in st.groups for e in g["entries"] if e["file"].endswith("views/ReportsView.vue")][0]
    ok(rep.get("imports") == ["admin/src/composables/useStats.ts"],
       "entries(兜底正则): 索引没解析的页面文件，按导入串给出直接依赖（%s）" % rep.get("imports"))
    ok(not any(e["file"].endswith("lib/util.ts") for g in st.groups for e in g["entries"]),
       "entries(兜底正则): map.get/headers.get 与注释里的示例不算路由")
    ok(all(g.get("tier") in ("frontend", "backend") for g in st.groups), "tiers: 每组都归了档（app→frontend，其余→backend 兜底）")
    prop = propose_registry([_page("a", "src/views/ai/asr/index/index.vue"), _page("b", "src/views/ai/chat/index/index.vue"),
                             _page("c", "src/views/system/user/index.vue"), _page("d", "src/views/system/role/index.vue"),
                             _page("e", "src/components/Commands.vue"), _page("f", "src/views/x/index.vue"),
                             _page("g", "src/pages/x/index.vue"), _page("h", "apps/web-antd/src/views/crm/product/index.vue"),
                             _page("i", "apps/web-ele/src/views/crm/product/index.vue"),
                             _page("j", "apps/web-antd/src/views/crm/receivable/index.vue"),
                             _page("k", "x/demo/PingController.java"), _page("l", "x/demo/DemoSeataAccountRpcController.java"),
                             _page("m", "x/demo/HTTPServer.java")], {})
    ok([f["id"] for f in prop["features"]] == ["asr-index-index", "chat-index-index", "user-index", "role-index", "commands",
                                               "views-x-index", "pages-x-index", "web-antd-crm-product-index",
                                               "web-ele-crm-product-index", "receivable-index",
                                               "ping-controller", "demo-seata-account-rpc-controller", "http-server"],
       "cards: 默认提议的功能 id 不重名、不带通用目录名、类名转 kebab-case（%s）" % [f["id"] for f in prop["features"]])


def _repo_locked(ok, st):
    """读索引途中撞上 database is locked：归成 IndexUnavailable，兜底正则与一句话诊断才接得上。"""
    def locked(self):                 # codegraph sync 正写库时，读方在 _load 的查询上撞到 database is locked
        raise sqlite3.OperationalError("database is locked")
    real_load, guarded = Graph._load, ""
    Graph._load = locked
    try:
        open_graph(st.root)
    except IndexUnavailable as e:
        guarded = str(e)
    finally:
        Graph._load = real_load
    ok("database is locked" in guarded,
       "codegraph: 读索引途中出错也归成 IndexUnavailable——兜底正则与一句话诊断才接得上，不给裸堆栈")


def _repo_entries(ok, st):
    """有索引：路由、command、页面路由从索引取；疑似漏识别点名；wiki.json 里点名的入口重扫后就是普通入口。"""
    st.groups, suspects, _ = scan_entries(st.root, st.files, st.cfg, load_registry(st.ids), st.graph)
    got = {}
    for g in st.groups:
        for e in g["entries"]:
            got[(g["stack"], e["kind"])] = got.get((g["stack"], e["kind"]), 0) + 1
    ok(("java-spring", "http_route") in got and ("ts-fastify", "http_route") in got
       and ("rust-tauri", "ipc_command") in got and ("python-fastapi", "http_route") in got,
       "entries(索引): 路由与 command 从索引取到（%s）" % sorted(got))
    ctrl = [g for g in st.groups if g["file"].endswith("PingController.java")]
    ok(len(ctrl) == 1 and ctrl[0]["group"].endswith("::PingController")
       and any(e["handler"].endswith("::ping") for e in ctrl[0]["entries"]), "entries: Java 路由归到所属类")
    gs = [g for g in st.groups if g["stack"] == "java-spring" and g["file"].endswith("DemoGrpcService.java")]
    ok(len(gs) == 1 and [e["trigger"] for e in gs[0]["entries"]] == ["grpc Demo.rpc"],
       "entries: gRPC 只列覆写 ImplBase 的 RPC，不列私有辅助方法（%s）"
       % [e["trigger"] for e in gs[0]["entries"]] if gs else "没扫到")
    ok(any(e["source"] == "codegraph:route" for g in st.groups for e in g["entries"] if g["stack"] == "java-spring")
       and any(e["source"] == "codegraph:decorator" for g in st.groups for e in g["entries"] if g["stack"] == "rust-tauri"),
       "entries: 来源标成 codegraph（索引漏的会标 regex）")
    ipc = [e["trigger"] for g in st.groups for e in g["entries"] if e["kind"] == "ipc_command"]
    ok(ipc and all(re.match(r"tauri::command \w+$", t) for t in ipc),
       "entries: ipc_command 的 trigger 带命令名（%s…）" % ipc[:2])
    by = {(g["stack"], e["trigger"]): e["handler"] for g in st.groups for e in g["entries"]}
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
    fb = [e for g in st.groups for e in g["entries"] if e["file"].endswith("admin/src/routes.ts")]
    ok(len(fb) == 1 and fb[0]["trigger"] == "/fallback"
       and not [s for s in suspects if s["file"].endswith("router/index.js")],
       "entries: 对象不在数组里的路由靠兜底正则补上，守卫里 next({ path }) 的跳转目标不算；"
       "只有 createRouter/history 的文件不算疑似漏识别（%s）" % suspects)
    ok(by.get(("ts-vue", "/ssr")) == "ssr/src/views/Home.vue" and by.get(("ts-fastify", "/ssr")) is None
       and by.get(("ts-fastify", "GET /api/ping")) != "" and by.get(("ts-vue", "GET /api/ping")) is None
       and ("ts-vue", "ALL /api/any") not in by and ("ts-fastify", "ALL /api/any") in by,
       "entries: 同一个包里混着 Fastify 与 Vue Router 时按内容分——谁的路由表或兜底正则对得上那一行就归谁（%s）"
       % sorted(k for k in by if k[0] in ("ts-fastify", "ts-vue")))
    umi = {(g["stack"], e["trigger"]): e["handler"] for g in st.groups for e in g["entries"] if g["module"] == "umi"}
    ok(umi.get(("ts-react", "/welcome")) == "umi/src/pages/Welcome/index.tsx"
       and umi.get(("ts-react", "/user/login")) == "umi/src/pages/user/login.tsx",
       "entries: umi 的字符串组件按 component_base 找到页面文件（%s）" % sorted(umi))
    hook = next(i + 1 for i, ln in enumerate((st.d / "bot/src/index.ts").read_text(encoding="utf-8").split("\n"))
                if "app.all(" in ln)
    hook2 = next(i + 1 for i, ln in enumerate((st.d / "bot/src/server.ts").read_text(encoding="utf-8").split("\n"))
                 if "router.get(" in ln)
    hook3 = next(i + 1 for i, ln in enumerate((st.d / "misc/hook.go").read_text(encoding="utf-8").split("\n"))
                 if "HandleFunc(" in ln)
    ok(not [g for g in st.groups if g["module"] == "bot"]
       and sorted((x["file"], x["line"]) for x in suspects if x.get("why"))
       == [("bot/src/index.ts", hook), ("bot/src/server.ts", hook2), ("misc/hook.go", hook3)],
       "entries: 没登记的框架的接口不被任何栈认领，随疑似漏识别点名、不悄悄消失（%s）"
       % [x for x in suspects if x.get("why")])
    # ---- wiki.json 里用户点名的入口（extra_entries）：重扫后它们就是普通入口
    st.cfg["extra_entries"] = [{"glob": "misc/hook.go", "kind": "http_route", "symbol": "Hook"},
                            {"file": "bot/src/server.ts", "kind": "http_route", "trigger": "GET /bot/items"}]
    write_if_changed(st.d / CONFIG_NAME, stable_json(st.cfg))
    st.groups, suspects, _ = scan_entries(st.root, st.files, st.cfg, load_registry(st.ids), st.graph)
    st.mg = {g["group"]: g for g in st.groups if g["stack"] == "manual"}
    ok(sorted(st.mg) == ["bot/src/server.ts", "misc/hook.go"],
       "extra_entries: 用户点名的入口各成一组（%s）" % sorted(st.mg))
    hk = next(e for g in st.groups if g["stack"] == "manual" for e in g["entries"] if e["handler"])
    ok(hk["file"] == "misc/hook.go" and hk["handler"].rsplit("::", 1)[-1] == "Hook" and hk["has_doc"]
       and hk["signature"] and hk["source"] == "manual",
       "extra_entries: 写了 symbol 且索引里找得到 → 挂上处理函数（签名、说明齐全）（%s）" % hk["handler"])
    bl = next(e for g in st.groups if g["stack"] == "manual" for e in g["entries"] if not e["handler"])
    ok(bl["trigger"] == "GET /bot/items" and bl["file"] == "bot/src/server.ts" and bl["line"] == 1,
       "extra_entries: 只写 file → 按整文件登记（%s）" % bl["trigger"])
    ok(all(g["tier"] == "backend" for g in st.mg.values())
       and st.mg["misc/hook.go"]["page"].endswith("/misc/hook.md")
       and st.mg["bot/src/server.ts"]["page"].endswith("/bot/src.server.md"),
       "extra_entries: 模块、档、索引页路径照常归位（页面名不带源扩展名）（%s）" % sorted(g["page"] for g in st.mg.values()))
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
       and not [e for g in st.groups for e in g["entries"] if e["file"].endswith("gateway/src/client.js")],
       "entries: 同一个包里的 Express 与 Koa 按文件导入的框架分开；没导入框架的文件里 .get(\"/…\") 不算路由")
    router_es = [e for g in st.groups for e in g["entries"] if g["file"].endswith("admin/src/router/index.ts")]
    ok(len(router_es) == 5 and all(e["source"] != "regex" for e in router_es),
       "entries: 索引已经给出的路由，兜底正则在同一行再命中也不重复记（子路由的相对路径对不上完整路径）（%d 条）" % len(router_es))
    pf = sorted(e["file"] for g in st.groups for e in g["entries"] if e["kind"] == "page_file")
    ok(pf == ["admin/src/views/ReportsView.vue", "admin/src/views/build/index.vue"],
       "entries: 没被路由引用的页面组件按文件登记，表单与子组件不算；目录叫 build 的页面不算产物（%s）" % pf)


def _repo_pages(ok, st):
    """入口做差；OpenAPI / proto 契约索引；索引页的生成、调用链与链接。"""
    doc = {"kw_version": KW_VERSION, "index": "codegraph", "groups": st.groups}
    write_if_changed(st.d / ENTRIES_NAME, stable_json(doc))
    dd = diff_entries(doc, doc)
    ok(not any(dd[k] for k in ("added", "removed", "changed", "moved")), "diff: 自己和自己比没有变化")
    e0 = dict(next(e for g in doc["groups"] for e in g["entries"]))
    g0 = next(g for g in doc["groups"] if g["entries"])
    wrap = lambda e: {"groups": [dict(g0, entries=[e])]}
    d_move = diff_entries(wrap(e0), wrap(dict(e0, line=e0["line"] + 3, end_line=e0["end_line"] + 3)))
    d_src = diff_entries(wrap(e0), wrap(dict(e0, source="regex", handler_id="method:别的")))
    ok(d_move["moved"] and not d_move["changed"] and d_src["changed"] and not d_src["moved"],
       "diff: 只动行号算 moved；只变 source（索引降级重扫）算 changed——handler_id 含行号不算，"
       "不然代码挪一行 moved 信号就没了（%s / %s）" % (sorted(d_move), sorted(d_src)))
    st.ctx = {"openapi": openapi_index(st.root, st.files), "proto": proto_rpc_index(st.root, st.files),
           "pages": {g["id"]: g for g in st.groups},
           "by_handler": {g["id"]: {"handler_ids": {e["handler_id"] for e in g["entries"] if e["handler_id"]}} for g in st.groups}}
    ok(("GET", "/ping") in st.ctx["openapi"] and ("DemoService", "ping") in st.ctx["proto"], "contracts: OpenAPI 与 proto 索引建起来了")
    texts = {g["id"]: build_page(st.root, g, st.graph, st.cfg, st.ctx) for g in st.groups}
    for g in st.groups:
        write_if_changed(st.d / g["page"], texts[g["id"]])
    jpage = [g for g in st.groups if g["file"].endswith("PingController.java")][0]
    tj = texts[jpage["id"]]
    ghost = dict(jpage, entries=[dict(jpage["entries"][0], handler_id="gone", has_doc=True)])
    ok("- `PingController::ping`：回 pong。" not in build_page(st.root, ghost, st.graph, st.cfg, st.ctx),
       "pages: 索引重建后对不上的节点不列说明，也不崩")
    ok("| `GET /ping` |" in tj and "`pong`" in tj and "PingService.java" in tj, "pages: Java 索引页有入口清单与调用链")
    ok("`PingController::ping`（" in tj,
       "pages: 处理方法列名字在前、签名进括号——光给签名的话整列都是参数表，认不出是哪个函数")
    ok("PingControllerTest.java" in tj, "pages: 认出调用边能到达的测试")
    ok("OpenAPI `ping`" in tj, "pages: 对上 OpenAPI operation")
    ok("- `PingController::ping`：回 pong。" in tj, "pages: 入口上的现有说明列出短的中文注释")
    ok(first_para("订单页。") == "订单页。" and not first_para("─── 订单 ───") and not first_para("TODO"),
       "first_para: 中文短说明保留，分隔线与 TODO 仍算没说明")
    vpage = [g for g in st.groups if g["stack"] == "ts-vue"][0]
    ok("### `/` → `admin/src/views/DashboardView.vue`" in texts[vpage["id"]] and "useStats.ts" in texts[vpage["id"]],
       "pages: Vue 索引页有从页面组件出发的调用链")
    vtxt = texts[vpage["id"]]
    ok("| `/` | `仪表盘` | `admin/src/views/DashboardView.vue` |" in vtxt
       and any(ln.startswith("| `/settings` |") and "admin/src/views/SettingsView.vue" in ln for ln in vtxt.split("\n")),
       "pages: 入口清单带路由自带的标题；懒加载的页面也认到页面文件")
    ok(boundary_tags(type("N", (), {"path": "a/Comp.vue", "name": "emit"})()) == []
       and boundary_tags(type("N", (), {"path": "a/bus.ts", "name": "emit"})()) == ["消息/事件"],
       "pages: 组件的 emit 不算消息边界，事件总线的 emit 仍算")
    ok(not check_links(st.root, ["knowledge"]), "pages: 索引页里的链接全是相对的且目标存在")
    ok(any("%28group%29/info/page.tsx" in t for t in texts.values()),
       "pages: 路径里的括号、空格在链接里转义（Next 的路由分组目录）")
    mt, mb = texts[st.mg["misc/hook.go"]["id"]], texts[st.mg["bot/src/server.ts"]["id"]]
    ok("### `Hook` →" in mt and "## 调用链" in mt and "`http_route` 是文件/契约型入口" in mb,
       "pages: 用户点名的入口照常出索引页——symbol 条带调用链，file 条标注文件型入口")


def _repo_template(ok, st):
    """角色模板：登记声明、名字换占位符、同类的共识、两遍一致、点名角色与重叠报告。"""
    out, stats = build_template(st.root, st.files, st.cfg, st.graph, st.groups, load_registry(st.ids))
    out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
    got = {(r["module"], r["id"]): out[r["output"]] for r in stats["roles"]}
    stack_of = {(r["module"], r["id"]): r["stack"] for r in stats["roles"]}
    sk = got[("svc", "config")]
    ok("BIZ_WIRE" not in sk and "class $NAME$ {" in sk and "$METHOD_NAME$() {" in sk and "同类 1 个" in sk
       and "wire" not in sk,
       "template: 角色模板里登记代表文件的声明（名字换成占位符），函数体不进模板")
    ok(not any("WebConfigTest.java" in k or "/src/test/" in k for k in got.values()), "template: 测试不进角色模板")
    ex = got[("svc", "controller")]
    ok('@GetMapping("$VALUE$")\npublic String $METHOD_NAME$() {' in ex and "public $NAME$($PARAMS$) {" in ex
       and "private final $TYPE$ $FIELD_NAME$;" in ex and "private String $METHOD_NAME$() {" in ex,
       "template: Java 的 Controller 模板登记构造函数、字段、带注解的方法与私有方法（名字换成占位符）")
    ok(not re.search(r"BIZ_|\bping\(|\bhelper\(|PingService|/ping", ex) and "@GetMapping 1" in ex and "@RestController 1/1" in ex,
       "template: 方法名、参数名、字段类型、路由都不进模板；文件头是同类的共识")
    ex = got[("svc", "grpc")]
    ok("@Override\npublic void $METHOD_NAME$($PARAMS$) {" in ex and "extends $TYPE$ {" in ex
       and not re.search(r"BIZ_|rpc\(|StreamObserver|helper", ex),
       "template: gRPC 服务按「继承 ImplBase」认角色；登记注解与签名，父类与参数类型换成 $TYPE$")
    ex = got[("svc", "service")]
    ok("class $NAME$ {" in ex and 'return "v1"' not in ex and "@Transactional 1" in ex and "@Service 2/2" in ex
       and "demo/api/PingService.java" in ex,
       "template: 同类 2 个——有注释的当代表，另一个列在文件末尾")
    ok("export const $METHOD_NAME$: $TYPE$ = ($PARAMS$) => {" in got[("web", "route")]
       and not re.search(r'BIZ_|"/ping"|"/stats"|pingRoutes|stats\(', got[("web", "route")]),
       "template: TS 路由文件只登记声明——路由注册、回调体、路由字符串都不进模板")
    ok("func $METHOD_NAME$() *$TYPE$ {" in got[("api", "transport")] and "type $TYPE_NAME$ struct {" in got[("api", "transport")]
       and not re.search(r"BIZ_|HandleFunc|healthz|http\.Handler", got[("api", "transport")]),
       "template: Go 的路由装配只登记函数与结构体")
    vue = [k for k in got if stack_of[k] == "ts-vue"]
    ok(vue and all("BIZ_" not in got[k] for k in vue), "template: Vue 的 %d 份角色模板都没有业务代码" % len(vue))
    ok("const $FIELD_NAME$ = $VALUE$;" in got[("admin", "router")] and not re.search(r"BIZ_|/settings|/account|Dashboard", got[("admin", "router")]),
       "template: Vue 路由表只登记常量，路由表本身不进模板")
    pages = [k for k in got if k[1] == "page"]
    ok(pages and all("BIZ_" not in got[k] and "<template>" not in got[k] for k in pages)
       and "const $FIELD_NAME$ = $VALUE$;" in got[("admin", "page")],
       "template: .vue 页面的角色模板只登记 <script> 里的声明，模板与样式的标记不进模板")
    ok("DashboardView.vue" in got[("admin", "page")] and ("admin", "router") in got
       and not any("views/DashboardView.vue" in f for _, _, fs in unroled_rows(stats["unroled"]) for f in fs),
       "template: 路由挂上的页面组件归「页面」角色、路由表归「路由表」角色——入口种类记在处理函数所在的文件上，不是路由表上")
    rg = [g for g in st.groups if g["file"].endswith("views/ReportsView.vue")]
    g2 = dict(rg[0], entries=[dict(x, handler="", handler_id="", signature="", imports=["admin/src/composables/useStats.ts"])
                             for x in rg[0]["entries"][:1]])
    ok("## 直接依赖（索引没解析出处理函数，按导入串找的）" in build_page(st.root, g2, st.graph, st.cfg, st.ctx),
       "pages: 索引没解析出处理函数的入口，索引页列出按导入串找的直接依赖")
    ups, _ = upstream(st.root, st.files, st.cfg, st.graph, ["useStats"], set(), cap=60)
    ok(any(f.endswith("views/DashboardView.vue") for f, *_ in ups["useStats"]), "upstream: .vue 文件也进上游调用点")
    _, uts = upstream(st.root, st.files, st.cfg, st.graph, ["pong"], set(), cap=60)
    ok(uts.get("pong", {}).get("svc/src/test/java/demo/api/PingControllerTest.java") == 1,
       "upstream: 入口名在测试文件里的出处另算一类线索，brief 的「测试里另有」才出得来（%s）" % uts)
    react = [k for k in got if stack_of[k] == "ts-react"]
    ok(("ui", "page") in got and ("ui", "hook") in got and ("ui", "api") in got and all("BIZ_" not in got[k] for k in react),
       "template: React 的页面、hook、接口客户端各成角色，没有业务代码")
    rd = out[TEMPLATE_DIR + "/README.md"]
    ok("| svc | Controller | 1 |" in rd and "没归角色的文件" in rd and "svc/src/main/java/demo/model/Version.java" in rd,
       "template: README 第一张表是模块 × 角色，没人认的文件点名（顶层 record）")
    ok("## 占位符" in rd and "| `$END$` |" in rd and "登记声明" in rd
       and "还没有说明的符号" not in rd and "未能去除函数体" not in rd,
       "template: README 有占位符表与登记数，没有整份骨架时代的两节")
    ok(not any(k.startswith((TEMPLATE_DIR + "/infra/", TEMPLATE_DIR + "/entries/")) for k in out)
       and not any("BIZ_" in v for k, v in out.items() if k.endswith(SKEL_SUFFIX)), "template: 只出 roles/，所有模板里都没有业务代码")
    unparsed, negations = indexer_skipped(st.files, st.cfg, st.graph)
    ok("admin/src/views/build/index.vue" in unparsed and "!**/src/views/build/" in negations
       and not [f for f in unparsed if "/build/" not in f and "/vendor/" not in f],
       "entries: 索引器因为目录名默认忽略而没解析的源文件被点名，并给出 .gitignore 取反行（%s）" % negations)
    counts = [int(x) for t in got.values() for x in re.findall(r"登记 (\d+) 条", t)]
    ok(stats["stale"] == [] and counts and max(counts) <= TOP_N
       and sum(counts) == sum(v[0] for v in stats["kept"].values()),
       "template: 每份模板里每类登记数不超过 TOP_N，各节登记数之和就是统计里的登记数；索引没有过期（最多 %d 条；%s）"
       % (max(counts) if counts else 0, stats["kept"]))
    out2, _ = build_template(st.root, st.files, st.cfg, st.graph, st.groups, load_registry(st.ids))
    ok(out2 == {k: v for k, v in out.items() if k.endswith(SKEL_SUFFIX)}, "template: 两遍输出一致")
    cfg2 = dict(st.cfg, roles=[{"id": "hookfile", "stack": "go-http", "match": [{"glob": "misc/hook.go"}]}])
    out3, stats3 = build_template(st.root, st.files, cfg2, st.graph, st.groups, load_registry(st.ids))
    got3 = {(r["module"], r["id"]): out3[r["output"]] for r in stats3["roles"]}
    ok(("misc", "hookfile") in got3 and "func $METHOD_NAME$($PARAMS$) {" in got3[("misc", "hookfile")]
       and not re.search(r"BIZ_MISC_HOOK|Hook\(|/tool/hook", got3[("misc", "hookfile")]),
       "template: wiki.json 里纯 glob 的角色认领了没认出栈的模块里的文件，出模板且无业务代码")
    cfg3 = dict(st.cfg, roles=[{"id": "pingfile", "stack": "java-spring",
                             "match": [{"glob": "svc/src/main/java/demo/api/PingController.java"}]}])
    _, stats4 = build_template(st.root, st.files, cfg3, st.graph, st.groups, load_registry(st.ids))
    ok(stats4["overlap"] == {("svc", "pingfile"): [("svc/src/main/java/demo/api/PingController.java", "controller")]},
       "template: 点名角色撞上现有角色 → 报告带出来等用户裁决，文件照归原角色（%s）" % stats4["overlap"])
    # ---- 重叠的裁决项 README 里也要有：控制台说「完整报告会写进 README」，要用户动手的事不能只在终端里待一屏
    rd4 = template_readme(stats4)
    ok("svc::pingfile" in rd4 and "svc/src/main/java/demo/api/PingController.java（现在归 controller）" in rd4
       and '"overlap": "preempt"' in rd4 and '或 "coexist"' in rd4,
       "template: 点名角色撞上现有角色的裁决项（哪个文件、现在归谁、overlap 怎么写）README 里也有——只在控制台的话终端一滚就没了")
    # ---- coexist：同一个文件属于两个角色，「覆盖 N 个文件」只算一次
    cfg_co = dict(st.cfg, roles=[{"id": "pingfile", "stack": "java-spring", "overlap": "coexist",
                                  "match": [{"glob": "svc/src/main/java/demo/api/PingController.java"}]}])
    _, stats_co = build_template(st.root, st.files, cfg_co, st.graph, st.groups, load_registry(st.ids))
    ok(stats_co["files"] == stats["files"] and ("svc", "pingfile") in {(r["module"], r["id"]) for r in stats_co["roles"]},
       "template: overlap=coexist 时同一个文件属于两个角色——覆盖的文件数只算一次（原来 %d → %d）" % (stats["files"], stats_co["files"]))
    # ---- 一份角色模板占一个路径：仓库根的目录别名 _root 撞上真叫 _root 的模块时另起别名，不然后写的静默盖掉先写的
    cfg_r = dict(st.cfg, roles=list(st.cfg.get("roles", [])) + [
        {"id": "ctlx", "stack": "java-spring", "match": [{"glob": ["RootCtl.java", "_root/Ctl.java"]}]}])
    out_r, sr = build_template(st.root, st.files + ["RootCtl.java", "_root/Ctl.java"], cfg_r, st.graph, st.groups, load_registry(st.ids))
    ok(len({r["output"] for r in sr["roles"]}) == len(sr["roles"]) == len(out_r)
       and {r["module"] for r in sr["roles"] if r["id"] == "ctlx"} == {".", "_root"},
       "template: 每份角色模板各占一个路径——仓库根（目录别名 _root）与真叫 _root 的模块撞路径时另起别名，不静默盖掉一份（%s）"
       % sorted(r["output"] for r in sr["roles"] if r["id"] == "ctlx"))
    # ---- 登记表认得、模板引擎还没有登记器的语言（.sql、.proto……）：三个桶都不收，单列一栏。夹具仓自己的两个也在其中
    sql = ["svc/src/main/resources/db/V1__init.sql", "svc/src/main/resources/db/V2__add.sql", "svc/notes.txt"]
    _, su = build_template(st.root, st.files + sql, st.cfg, st.graph, st.groups, load_registry(st.ids))
    rdu = template_readme(su)
    ok(stats.get("unsupported") == {"db": {".sql": 1}, "proto": {".proto": 1}}
       and su.get("unsupported", {}).get("svc") == {".sql": 2} and "svc .sql 2" in rdu and "出不了模板" in rdu
       and "notes.txt" not in rdu and ".sql" not in str(su["skipped"])
       and not any(f.endswith(".sql") for _, _, fs in unroled_rows(su["unroled"]) for f in fs),
       "template: 登记表认得的栈（sql-migration / proto）里的 .sql / .proto 文件出不了模板（引擎没有这种语言的登记器）——不进角色、"
       "不进没归角色、不进没参与，单列一栏点名；不是源码的文件（.txt）不算（夹具仓自己的 %s；加进 svc 的 %s）"
       % (stats.get("unsupported"), su.get("unsupported", {}).get("svc")))
    # ---- 同类里不是代表的文件：过期节点也要报。原来只扫代表文件，同类的过期节点被静默丢出共识统计，报告却印「对不上 0 个」
    rep_svc = next(r["rep"] for r in stats["roles"] if (r["module"], r["id"]) == ("svc", "service"))
    sib = next(p for p in ("svc/src/main/java/demo/api/PingService.java", "svc/src/main/java/demo/api/VersionService.java")
               if p != rep_svc)
    ghost = N()                   # 种类取 field：不进选代表的函数计数，代表文件不变
    ghost.id, ghost.kind, ghost.name, ghost.path, ghost.qn = "id:ghost", "field", "ghost", sib, "X::ghost"
    ghost.lang, ghost.sig, ghost.doc, ghost.deco, ghost.start, ghost.end = "", "", "", [], 10 ** 6, 10 ** 6
    _, s_ghost = build_template(st.root, st.files, st.cfg, _with_nodes(st.graph, [ghost]), st.groups, load_registry(st.ids))
    ok(s_ghost["stale"] == ["%s::ghost (%s)" % (sib, sib)] and s_ghost.get("oversize") == [],
       "template: 同类里不是代表的文件有过期节点也报——不然 19 个同类里 18 个过期，README 照印「对不上 0 个」、共识照写 19/19（%s）"
       % s_ghost["stale"])
    # ---- README 里的字面量转义；自述的登记顺序与引擎一致
    weird = dict(stats, roles=[dict(stats["roles"][0], module="a|b", display="页面|弹窗\n第二行")],
                 unroled={"m": {"d[1]": ["m/d[1]/A[1].java", "m/d[1]/B.java"]}})
    rd_w = template_readme(weird)
    ok("| a\\|b | 页面\\|弹窗 第二行 |" in rd_w and "[A\\[1\\].java](../../m/d%5B1%5D/A%5B1%5D.java)" in rd_w,
       "template: README 的表格单元、链接文字转义竖线、换行、方括号——带 | 的角色名撑破表格，带 ] 的文件名让链接提前闭合")
    ok("嵌在函数里的函数排在后面" in rd,
       "template: README 自述的登记顺序写全——嵌在函数里的函数排在后面，与 skeleton.role_decls 的排序键一致")


def _repo_write(ok, st):
    """带着写盘的完整流程：entries / pages / template --write 落盘且幂等；NOTES.md 生效区进模板、草稿区不进；没归角色的目录按文件数排；render 默认只出 diff。"""
    # 旧格式的产物（按文件复制的骨架）还列在旧 manifest 里：重跑后要被清掉
    (st.d / (TEMPLATE_DIR + "/infra/legacy")).mkdir(parents=True)
    (st.d / (TEMPLATE_DIR + "/infra/legacy/X.java.tmpl")).write_text("// 旧产物\n", encoding="utf-8")
    (st.d / (TEMPLATE_DIR + "/manifest.json")).write_text(
        stable_json({"kw_version": KW_VERSION, "files": [TEMPLATE_DIR + "/infra/legacy/X.java.tmpl"]}), encoding="utf-8")
    for argv in (["entries", "--write"], ["pages", "--write"], ["template", "--write"]):
        rc = _run(argv, st.d)[0]
        ok(rc == 0, "%s --write: 退出码 0" % argv[0])
    # --write 必须真的落盘，不能只打报告（曾经因为提前 return 变成空操作）
    ok((st.d / (TEMPLATE_DIR + "/manifest.json")).exists() and (st.d / (TEMPLATE_DIR + "/README.md")).exists()
       and (st.d / NOTES_NAME).exists() and (st.d / (TEMPLATE_DIR + "/roles/svc/controller.java.tmpl")).exists(),
       "template --write: 产物真的落盘（manifest、README、NOTES.md、角色模板）")
    ok(not (st.d / (TEMPLATE_DIR + "/infra")).exists(), "template --write: 旧 manifest 里不再产出的骨架被清掉，空目录也清掉")
    ok((st.d / ENTRIES_NAME).exists() and len(list((st.d / ENTRIES_DIR).rglob("*.md"))) == len(st.groups),
       "entries / pages --write: 索引与全部索引页落盘")
    ok(any(g["page"].startswith(ENTRIES_DIR + "/frontend/") for g in st.groups)
       and any(g["page"].startswith(ENTRIES_DIR + "/backend/") for g in st.groups),
       "tiers: 索引页落在 tier 子目录里")
    for argv in (["entries"], ["pages"], ["template"]):
        buf = _run(argv + ["--write"], st.d)[1]
        again = buf
        quiet = "无变化" in again if argv[0] == "entries" else "新写/改写 0" in again
        ok(quiet and "已创建" not in again, "%s --write: 第二遍零改动（幂等）" % argv[0])
    # NOTES.md 真的会被读：生效区进模板，草稿区不进（曾经因解析顺序错，整份被跳过）
    (st.d / NOTES_NAME).write_text(
        "# 补注\n\n## 生效区\n\n### svc::service\n- 什么时候用：一个角色一条说明\n\n"
        "### svc/src/main/java/demo/infra/config/WebConfig.java::wire\n- 如何用：只在装配时调用\n\n"
        "### svc/src/main/java/demo/api/PingService.java::pong\n- 如何用：同类其它文件上的补注\n\n"
        "## 草稿区（LLM 写这里）\n\n"
        "### svc/src/main/java/demo/infra/config/WebConfig.java::WebConfig\n- 什么时候用：草稿内容不该进模板\n",
        encoding="utf-8")
    buf = _run(["template", "--write"], st.d)[1]
    skel = (st.d / (TEMPLATE_DIR + "/roles/svc/config.java.tmpl")).read_text(encoding="utf-8")
    svc = (st.d / (TEMPLATE_DIR + "/roles/svc/service.java.tmpl")).read_text(encoding="utf-8")
    ok("角色级 1 条，符号级 2 条，草稿区待审 1 条，对不上符号 0 条" in buf
       and "// [补注]（svc/src/main/java/demo/infra/config/WebConfig.java::wire）\n// - 如何用：只在装配时调用" in skel
       and "草稿内容不该进模板" not in skel + svc
       and "[补注]（knowledge/template/NOTES.md 里的 svc::service）" in svc and "- 什么时候用：一个角色一条说明" in svc
       and "没登记进模板的声明上的补注 ───" in svc and "PingService.java::pong" in svc and "同类其它文件上的补注" in svc,
       "template: 读 NOTES.md——角色级的进文件头、登记了的声明上的渲染在其上方、同类其它文件上的附在末尾、草稿区不进")
    notes_bytes = (st.d / NOTES_NAME).read_bytes()
    (st.d / NOTES_NAME).write_bytes(b"# \xce\xd2\n")                        # 补注被存成了 GBK
    rc, buf = _run(["template"], st.d)
    ok(rc == 3 and "不是 UTF-8" in buf,
       "template: NOTES.md 不是 UTF-8 时给一句话、退出码 3——模板体系里唯一的人写输入，不裸崩")
    (st.d / NOTES_NAME).write_bytes(notes_bytes)
    # 没归角色的目录真按文件数排。原来先按模块名排再截前 25 条，标题却写「文件多的在前」——
    # 模块名靠后的大目录（真实仓库里 Java 服务的分层目录，281 个文件）在确认点 ④ 一条都看不见
    rows = unroled_rows({"a": {"x": ["a/x/f1"], "y": ["a/y/f1", "a/y/f2"]}, "zz": {"p": ["zz/p/g1", "zz/p/g2", "zz/p/g3"]},
                         "m": {"q": ["m/q/h1"]}})
    ok([r[:2] for r in rows] == [("zz", "p"), ("a", "y"), ("a", "x"), ("m", "q")],
       "template: 没归角色的目录按文件数从多到少排，不先按模块名排")
    rc, buf = _run(["template"], st.d)
    sect = buf.split("还没归角色的目录", 1)[-1].split("\n\n", 1)[0]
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
    rc, buf = _run(["render"], st.d)
    ok(rc == 0 and "新增" in buf and not (st.d / "openwiki/INSTRUCTIONS.md").exists(), "render: 默认只出 diff，不落盘")
    _run(["render", "--write", "--makefile"], st.d)
    buf = _run(["render", "--write", "--makefile"], st.d)[1]
    # openwiki/ 里此刻只有 render 写出的说明文件、一页叙事页都没有：不算叙事层已建，更不能说「没有过期页」
    rows4 = doctor(st.d)[0]
    rc4, buf4 = _run(["stale"], st.d)
    ok(any(r[0] == "skip" and r[1] == "OpenWiki" and "还没有页面" in r[2] for r in rows4)
       and not any(r[1] == "叙事层证据" for r in rows4) and rc4 == 0 and "还没有页面" in buf4,
       "doctor / stale: openwiki/ 里只有说明文件时叙事层还没建——不说「没有过期页」")
    agents = (st.d / "AGENTS.md").read_text(encoding="utf-8")
    ok("# 原有说明" in agents and agents.index("# 原有说明") < agents.index(AGENTS_START) and AGENTS_END in agents,
       "render: AGENTS.md 原内容在前、路由块在后")
    ok("新增 0，修改 0" in buf, "render: 第二遍零改动（幂等）")
    ok((st.d / "openwiki/INSTRUCTIONS.md").exists() and (st.d / ".openwikiignore").exists() and (st.d / "knowledge/README.md").exists()
       and "knowledge-wiki:start" in (st.d / "Makefile").read_text(encoding="utf-8"), "render: 说明、忽略、索引、Makefile 目标都写了")
    instr = (st.d / "openwiki/INSTRUCTIONS.md").read_text(encoding="utf-8")
    ok("internal/tsconfig" not in instr and "（单模块仓库）" not in instr and "ui" in instr,
       "render: INSTRUCTIONS 的模块清单按忽略项过滤、只留还有代码的——没代码的配置包不列（照抄 wiki.json 会列上）")
    # Makefile 是要提交的文件：KW 不能写成本机绝对路径（别人的机器上没有这条路）
    from .util import KW_HOME as _kw_home
    kw_line = next(l for l in (st.d / "Makefile").read_text(encoding="utf-8").split("\n") if l.startswith("KW ?="))
    kw_py = _kw_home / "scripts" / "kw.py"
    kw_want = ("$(HOME)/" + kw_py.relative_to(Path.home()).as_posix()
               if str(kw_py).startswith(str(Path.home()) + os.sep) else kw_py.as_posix())
    ok(kw_line == "KW ?= " + kw_want and (kw_want.startswith("/") or str(Path.home()) not in kw_line),
       "render: Makefile 里的 KW 在家目录下写成 $(HOME)/…——不把本机绝对路径写进要提交的文件（%s）" % kw_line)
    ok(".codegraph/" in (st.d / ".gitignore").read_text(encoding="utf-8") and "graphify-out/" in (st.d / ".gitignore").read_text(encoding="utf-8"),
       "render: .gitignore 补了本地索引")
    ok("@AGENTS.md" in (st.d / "CLAUDE.md").read_text(encoding="utf-8"), "render: CLAUDE.md 指到 AGENTS.md")


def _repo_wiring(ok, st):
    """接线：不动原文件的行尾；标记手改坏了就报错；缺指针 render 补得上；不是 UTF-8 时两边说法一致。"""
    crlf = ("# 原有说明\r\n\r\n" + AGENTS_START + "\r\n旧块\r\n" + AGENTS_END + "\r\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(crlf)
    (st.d / ".gitignore").write_bytes(b"/.codegraph/\n/graphify-out/\n")
    rc, buf = _run(["render", "--write"], st.d)
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and raw.startswith("# 原有说明\r\n\r\n".encode("utf-8")) and "旧块".encode("utf-8") not in raw
       and raw.count(AGENTS_START.encode("utf-8")) == 1 and raw.count(b"\n") == raw.count(b"\r\n")
       and (st.d / ".gitignore").read_bytes() == b"/.codegraph/\n/graphify-out/\n",
       "render: 只动标记块、保住原文件的 CRLF；.gitignore 里带开头斜杠的等价写法算已有，不重复追加")
    broken = ("# 原有说明\r\n\r\n" + AGENTS_START + "\r\n半截\r\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(broken)
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 3 and "手改坏了" in buf and (st.d / "AGENTS.md").read_bytes() == broken,
       "render: 有 start 没 end 的标记不追加第二份、不拼出重复段——报错让人先修标记")
    ok(any(r[0] == "fail" and r[1] == "AGENTS.md 路由块" and "end 标记" in r[2] for r in doctor(st.d)[0]),
       "doctor: 有 start 没 end 的路由块算失败——render 会拒绝写入，体检不能报 ok、再开一张兑现不了的药方")
    (st.d / "AGENTS.md").write_bytes(crlf)
    _run(["render", "--write"], st.d)
    ok(not [r for r in doctor(st.d)[0] if r[1] == "AGENTS.md 路由块" and r[0] != "ok"],
       "doctor: CRLF 的 AGENTS.md，路由块与模板内容一致时报 ok——render --write 刚写的就是它，不能永远提醒「内容不一致」、又修不掉")
    ok(any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(st.d)[0])
       and any(r[0] == "fail" and r[1] == "仓库根" for r in doctor(st.d, at=st.d / "sub")[0])
       and gitignored(st.d, ".codegraph/") and gitignored(st.d, "graphify-out/"),
       "doctor: 查 CLAUDE.md 的指针；不在 git 仓库根时报失败；.gitignore 的等价写法算已忽略")
    try:
        from .doctor import INSTALL
        hint = INSTALL["graphify"]
    except (ImportError, KeyError):
        hint = ""
    ok(hint.endswith("install graphifyy"),
       "doctor: graphify 的安装提示——包名是 graphifyy（两个 y）；安装命令只写在脚本里，文档不重复")
    # ---- 体检提醒缺指针，render 就得补得上；接线文件不是 UTF-8 时两边说法一致；标记原文出现在 start 之前不算坏
    st.cm_text = (st.d / "CLAUDE.md").read_text(encoding="utf-8")
    (st.d / "CLAUDE.md").write_text(st.cm_text.replace("@AGENTS.md\n", ""), encoding="utf-8")     # 标记还在、指针行被手删
    ok(any(r[0] == "warn" and r[1] == "CLAUDE.md 指针" for r in doctor(st.d)[0]), "doctor: CLAUDE.md 的指针行被手删了要提醒")
    rc = _run(["render", "--write"], st.d)[0]
    fixed = (st.d / "CLAUDE.md").read_text(encoding="utf-8")
    ok(rc == 0 and fixed.count("@AGENTS.md") == 1 and fixed.count("## 知识库入口") == 1
       and fixed.count("<!-- knowledge-wiki:claude -->") == 1
       and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(st.d)[0]),
       "render: 体检提醒了缺指针，render --write 就得补得上——标记在、指针缺的只补那一行，不再追加一节")
    (st.d / "CLAUDE.md").write_text("# 项目\n\n```\n<!-- knowledge-wiki:claude -->\n```\n", encoding="utf-8")   # 标记只在围栏里当示例
    rc = _run(["render", "--write"], st.d)[0]
    fixed = (st.d / "CLAUDE.md").read_text(encoding="utf-8")
    ok(rc == 0 and "```\n<!-- knowledge-wiki:claude -->\n```" in fixed and fixed.rstrip().endswith("@AGENTS.md")
       and fixed.count("## 知识库入口") == 1 and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(st.d)[0]),
       "render: 标记只在 ``` 围栏里当示例的，指针不往围栏里插——在文末追加一节；体检也不把围栏里的那一行当成指针")
    # 四反引号围栏里引着一段 ``` 示例：里面的标记行、指针行都不是真的——render 不能把指针往围栏里补，补了体检还是说缺
    (st.d / "CLAUDE.md").write_text("# 项目\n\n````md\n```\n<!-- knowledge-wiki:claude -->\n```\n@AGENTS.md\n````\n", encoding="utf-8")
    rc = _run(["render", "--write"], st.d)[0]
    fixed4 = (st.d / "CLAUDE.md").read_bytes()
    ok(rc == 0 and fixed4.startswith("# 项目\n\n````md\n```\n<!-- knowledge-wiki:claude -->\n```\n@AGENTS.md\n````\n".encode("utf-8"))
       and fixed4.rstrip().endswith(b"@AGENTS.md") and fixed4.count(b"@AGENTS.md") == 2
       and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(st.d)[0]),
       "render: 四反引号围栏里的标记行不算「那一节还在」——在文末追加一节，指针不落进围栏")
    _run(["render", "--write"], st.d)
    ok((st.d / "CLAUDE.md").read_bytes() == fixed4, "render: 接好线的 CLAUDE.md 再跑一遍 render --write 一个字节不动——不一次多接一节")
    (st.d / "CLAUDE.md").write_text(st.cm_text, encoding="utf-8")
    ow_bytes = (st.d / "openwiki/INSTRUCTIONS.md").read_bytes()
    (st.d / "openwiki/INSTRUCTIONS.md").write_bytes(b"# caf\xe9\n")                             # 归用户维护的文件转存成了 GBK
    rc = _run(["render"], st.d)[0]
    ok(rc == 0, "render: 不归我们动的文件（建过一次就归用户）读不了也不拦——连只看 diff 都不该被它中止")
    rc = _run(["render", "--write"], st.d)[0]
    ok(rc == 0 and (st.d / "openwiki/INSTRUCTIONS.md").read_bytes() == b"# caf\xe9\n",
       "render: 存成了 GBK 的 OpenWiki 说明——抬头读不出就归用户，--write 也不覆盖它")
    (st.d / "openwiki/INSTRUCTIONS.md").write_bytes(ow_bytes)


def _repo_owned(ok, st):
    """抬头还是 kw 写的生成物跟着 wiki.json 走，用户改了抬头才归用户；读不了的接线文件照实说。"""
    cfg_text = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    cfgd = json.loads(cfg_text)
    cfgd["ignore_globs"] = sorted(set(cfgd.get("ignore_globs", [])) | {"legacy/**"})
    write_if_changed(st.d / CONFIG_NAME, stable_json(cfgd))
    rows = doctor(st.d)[0]
    ok(any(r[0] == "warn" and r[1] == ".openwikiignore" and "render --write" in r[2] for r in rows)
       and any(r[0] == "warn" and r[1] == "openwiki/INSTRUCTIONS.md" for r in rows),
       "doctor: 改了 wiki.json 没重跑 render——.openwikiignore 与 OpenWiki 说明落后于配置时提醒")
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and "legacy/**" in (st.d / ".openwikiignore").read_text(encoding="utf-8")
       and "legacy/**" in (st.d / "openwiki/INSTRUCTIONS.md").read_text(encoding="utf-8")
       and "修改 .openwikiignore" in buf and "修改 openwiki/INSTRUCTIONS.md" in buf,
       "render: 抬头还是 kw 写的 .openwikiignore 与 INSTRUCTIONS.md 跟着 wiki.json 重生成，不留上一版的忽略项")
    ok(not any(r[1] in (".openwikiignore", "openwiki/INSTRUCTIONS.md") for r in doctor(st.d)[0]),
       "doctor: 重跑 render 之后不再提醒")
    # 只为看抬头去读生成物：不走带截断的读法——否则说明文件一超过 4KB，每次体检都往 stderr 喊「超过 0MB」
    from .render import kw_owned as _kw_owned
    big = st.d / "openwiki/INSTRUCTIONS.md"
    big.write_bytes(big.read_bytes() + b"\n" + b"x" * 5000)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        owned = _kw_owned(big, big.read_bytes().split(b"\n", 1)[0].decode("utf-8"))
    ok(owned and not err.getvalue(), "render: 只为看抬头读生成物时不触发截断告警、不读整个文件")
    write_if_changed(st.d / CONFIG_NAME, cfg_text)                       # 配置还原，生成物跟着还原
    _run(["render", "--write"], st.d)
    (st.d / ".openwikiignore").write_text("# 我自己维护的忽略表\nkeep.me\n", encoding="utf-8")
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and (st.d / ".openwikiignore").read_text(encoding="utf-8") == "# 我自己维护的忽略表\nkeep.me\n"
       and "没动 1 个" in buf and not any(r[1] == ".openwikiignore" for r in doctor(st.d)[0]),
       "render: 用户改了抬头的 .openwikiignore 归用户——不覆盖、如实说没动，体检也不催")
    (st.d / ".openwikiignore").unlink()
    _run(["render", "--write"], st.d)
    (st.d / "CLAUDE.md").write_bytes(b"# caf\xe9\n")                                           # GBK 的 CLAUDE.md
    gi_bytes = (st.d / ".gitignore").read_bytes()
    (st.d / ".gitignore").write_bytes(b"# caf\xe9\n")                                          # GBK 的 .gitignore
    rows = doctor(st.d)[0]
    ok(all(any(r[0] == "fail" and r[1] == n and "不是 UTF-8" in r[2] for r in rows)
           for n in ("CLAUDE.md 读不了", ".gitignore 读不了"))
       and not any(r[1] in ("CLAUDE.md 指针", ".gitignore") for r in rows),
       "doctor: 读不了的接线文件（CLAUDE.md、.gitignore）各报一项失败、写明不是 UTF-8，不再开「去 render」的药方")
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 3 and "读不了" in buf,
       "render: 接线文件不是 UTF-8 就停、退出码 3——与体检的说法一致")
    (st.d / ".gitignore").write_bytes(gi_bytes)
    (st.d / "CLAUDE.md").write_text(st.cm_text, encoding="utf-8")
    if _NON_ROOT:                                               # root 不受权限位约束，这项没法测
        (st.d / "AGENTS.md").chmod(0)
        try:
            rows = doctor(st.d)[0]
        finally:
                (st.d / "AGENTS.md").chmod(0o644)        # doctor 一旦回归成裸崩，也不能把文件留在 000
        ok(any(r[0] == "fail" and r[1] == "AGENTS.md 读不了" and "不是 UTF-8" not in r[2] for r in rows),
           "doctor: 没有读权限的接线文件照实说读不了，不说成编码问题")
    doc = ("文档里引用了标记原文：" + AGENTS_END + "\n\n" + AGENTS_START + "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(doc)
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and raw.startswith("文档里引用了标记原文：".encode("utf-8")) and "旧块".encode("utf-8") not in raw
       and raw.count(AGENTS_END.encode("utf-8")) == 2,
       "render: 只认 start 之后的 end 标记——上方文档里引用了标记原文不算坏")
    (st.d / "AGENTS.md").write_bytes(b"# a\n\nb\r\n\n" + AGENTS_START.encode("utf-8") + b"\nold\n" + AGENTS_END.encode("utf-8") + b"\n")
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and raw.count(b"\r\n") == 1 and b"old" not in raw,
       "render: 以 LF 为主、混了一行 CRLF 的文件，新块照 LF 写——不被那一行带偏")


def _repo_boot(ok, st):
    """首次接线：OpenWiki 说明按写完之后算，第二遍 render 一个字节都不用改；.openwikiignore 的默认项。"""
    from .render import plan_render
    with _tmp("kw-selftest-boot-") as boot:
        (boot / "CLAUDE.md").write_text("# 项目\n", encoding="utf-8")
        bcfg = {"stacks": [], "modules": [], "ignore_globs": [], "language": "zh-CN", "host": "none"}
        first = dict(plan_render(boot, [], bcfg))
        for rel, new in first.items():
            if new is not None:
                (boot / rel).parent.mkdir(parents=True, exist_ok=True)
                (boot / rel).write_bytes(new.encode("utf-8"))
        again = dict(plan_render(boot, [], bcfg))
        ok((boot / "AGENTS.md").exists() and "根目录 AGENTS.md 里的约定与坑" in (boot / "openwiki/INSTRUCTIONS.md").read_text(encoding="utf-8")
           and "CLAUDE.md" not in again and all(first[k] == v for k, v in again.items()),
           "render: 首次接线写出的 OpenWiki 说明就带着 AGENTS.md 这一条——第二遍 render 一个字节都不用改（%s）"
           % [k for k, v in again.items() if first.get(k) != v])
        ign = first.get(".openwikiignore") or ""
        with _tmp("kw-selftest-cm-") as fresh:
            with_cm = dict(plan_render(fresh, [], dict(bcfg, host="none"), claude_md=True))
            ok("@AGENTS.md" in with_cm.get("CLAUDE.md", ""),
               "render --claude-md: 冷启动的仓库没有 CLAUDE.md 时建一个只有 @AGENTS.md 指针的——"
               "不然 Claude Code 不会加载 AGENTS.md 的路由块（%s）" % with_cm.get("CLAUDE.md"))
        ok("knowledge/entries/**" in ign and "knowledge/template/**" in ign and "knowledge/cards/缺卡清单.md" in ign
           and "knowledge/cards/evidence.json" in ign,
           "render: .openwikiignore 默认带上 kw 自己的确定性生成物（入口索引、模板、登记表、指纹、缺卡清单）——wiki.json 一条忽略项"
           "都没写时也写这个文件。不带的话 OpenWiki 每次更新都把上千页生成物当成「上次更新之后改过的路径」，永远不返回 noop（%s）"
           % ign.strip().split("\n")[-3:])


def _repo_stale(ok, st):
    """叙事层保鲜：repo-file / repo-lines 两种指纹、被引用的文件没了、上次更新之后改过的源文件、未提交的文件单算。"""
    good = hashlib.sha256((st.d / "README.md").read_bytes()).hexdigest()
    bad = "0" * 64
    claims = {"claims": [{"id": "c1", "evidence": [{"resource": "repo://README.md", "version": "repo-file-v1:sha256:" + good}]},
                         {"id": "c2", "evidence": [{"resource": "repo://svc/src/main/java/demo/api/PingService.java", "version": "repo-file-v1:sha256:" + bad}]}]}
    (st.d / "openwiki/.claims/x").mkdir(parents=True, exist_ok=True)
    (st.d / "openwiki/.claims/x/overview.json").write_text(stable_json(claims), encoding="utf-8")
    pages, info = openwiki_stale(st.d)
    ok(info["evidence"] == 2 and info["stale"] == 1 and pages[0]["stale"] == 1, "stale: 恰好抓到指纹变了的那条")
    rc, buf = _run(["stale"], st.d)
    ok(rc == 1 and "x/overview.md" in buf, "stale: 有过期页时退出码 1")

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

    src = st.d / "svc/src/main/java/demo/api/PingService.java"
    src_bytes = src.read_bytes()
    res = "repo://svc/src/main/java/demo/api/PingService.java#L5-L7"
    cfile = st.d / "openwiki/.claims/x/overview.json"

    def _stale_with(version):
        cfile.write_text(stable_json({"claims": [{"id": "c3", "evidence": [{"resource": res, "version": version}]}]}),
                         encoding="utf-8")
        return openwiki_stale(st.d)[1]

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
    payload = ver.split(":", 3)[3]           # 指纹里的元数据被手改坏了（计数字段不是整数、行数是负数）：算过期，不裸崩
    bad_int = []
    for over in ({"selectedLineCount": "abc"}, {"precedingContextLineCount": "2.0"}, {"followingContextLineCount": [3]},
                 {"selectedLineCount": -3}):
        meta = json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4)))
        meta.update(over)
        try:
            bad_int.append(_stale_with("repo-lines-v1:sha256:%s:%s" % (
                meta["firstSelectedLineHash"], base64.b64encode(json.dumps(meta).encode("utf-8")).decode("ascii").rstrip("=")))["stale"])
        except (TypeError, ValueError) as e:
            bad_int.append("%s" % type(e).__name__)
    ok(bad_int == [1, 1, 1, 1], "stale: 指纹元数据里的计数字段不是整数、行数是负数——算过期，不给裸堆栈；"
       "负数行数会让负下标从文件尾取行、把已损坏的证据判成新鲜（%s）" % (bad_int,))
    src.write_bytes(src_bytes)
    src.rename(st.d / "svc/src/main/java/demo/api/PingService.java.bak")
    info = _stale_with(ver)
    ok(info["stale"] == 1 and info["missing"] == 1, "stale: 被引用的文件没了——过期并计入「文件已不存在」")
    (st.d / "svc/src/main/java/demo/api/PingService.java.bak").rename(src)
    info = _stale_with("repo-lines-v9:sha256:abc")
    rc, buf = _run(["stale"], st.d)
    ok(info["evidence"] == 0 and info["unsupported"] == 1 and rc == 0 and "1 条" in buf and "没比对" in buf,
       "stale: 指纹格式不认识的证据如实报出来（没比对），不悄悄跳过")
    cfile.write_text(stable_json(claims), encoding="utf-8")
    LINE_CACHE.clear()
    # 上次更新之后改过的源文件：各页写定在同一个提交上时点名——写页的人才知道对着什么核
    run(["git", "-C", str(st.d), "add", "openwiki", "svc/src/main/java/demo/api/PingService.java"])
    # 只提交这两样：夹具里别的文件留着未跟踪（后面的用例还要靠它们），PingService 提交后改一行就是「改过的跟踪文件」
    run(["git", "-C", str(st.d), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "selftest"])
    head = (run(["git", "-C", str(st.d), "rev-parse", "HEAD"]) or "").strip()
    ok(bool(head), "selftest: 夹具仓提交得上——后面「上次更新之后改过什么」的用例靠它"
       + ("" if head else "（git commit 失败：user.name / 邮箱没配，或 hook 拦了）"))
    (st.d / "openwiki/.page-manifest.json").write_text(stable_json(
        {"schemaVersion": 1, "pages": {"x/overview.md": {"gitHead": head, "pageVersion": "sha256:x"}}}),
        encoding="utf-8")
    ping = st.d / "svc/src/main/java/demo/api/PingService.java"
    ping_bytes = ping.read_bytes()
    ping.write_bytes(ping_bytes + b"\n")
    rc, buf = _run(["stale"], st.d)
    ok(rc == 1 and "个源文件" in buf and "PingService.java" in buf
       and "对着现状核" in buf,
       "stale: 上次更新之后改过的源文件点名（不含 openwiki/、knowledge/）——证据没变也要知道对着什么核")
    wiring = [c for c in changed_since(st.d, head) if c in ("AGENTS.md", "CLAUDE.md", ".gitignore", "Makefile")]
    ok(not wiring and any(c.endswith("PingService.java") for c in changed_since(st.d, head)),
       "stale: 接线文件（AGENTS.md、CLAUDE.md、.gitignore、Makefile）不算「改过的源文件」——引导流程里 "
       "render --write 之后、提交之前它们必然是改过的（%s）" % wiring)
    # 工作区里有一大片未提交的文件（没提交的前端、生成物）：不是「上次更新之后改过的源文件」，数量大时不能混进点名的清单；
    # OpenWiki 自己写的定时工作流也不算
    (st.d / ".github/workflows").mkdir(parents=True, exist_ok=True)
    (st.d / ".github/workflows/openwiki-update.yml").write_text("on: [schedule]\n", encoding="utf-8")
    for i in range(40):
        p = st.d / ("untracked/f%d.js" % i)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("export const f = 1;\n", encoding="utf-8")
    rc, buf = _run(["stale"], st.d)
    hint = [l for l in buf.split("\n") if "未提交" in l]
    ok(rc == 1 and "PingService.java" in buf and "对着现状核" in buf
       and len(hint) == 1 and "未提交的文件（未跟踪）" in hint[0]
       and int(re.search(r"另有 (\d+) 个", hint[0]).group(1)) >= 40
       and "untracked/f" not in buf and "openwiki-update.yml" not in buf,
       "stale: 未提交的文件单独数——数量再多也只报一句，不混进「上次更新之后改过的源文件」的清单；"
       "OpenWiki 自己的定时工作流不算（%s）" % hint[:1])
    for i in range(40):
        (st.d / ("untracked/f%d.js" % i)).unlink()
    (st.d / "untracked").rmdir()
    (st.d / ".github/workflows/openwiki-update.yml").unlink()
    # .page-manifest.json 是随仓库提交的：里面的 gitHead 不加检查就传给 git，写成 --output=路径 就能写文件
    with _tmp("kw-selftest-pwn-") as t:
        marker = t / "marker"
        ok(changed_since(st.d, "--output=" + str(marker)) is None and not marker.exists()
           and changed_since(st.d, "HEAD") is None and changed_since(st.d, None) is None,
           "stale: gitHead 只认提交号——以 - 开头的内容不会被 git 当成选项（--output=路径 能写文件）")
    ignored = st.d / "svc/src/main/java/demo/api/IgnoredHelper.java"
    ignored.write_text("class IgnoredHelper {}\n", encoding="utf-8")
    cfg_keep = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    cfg_ign = json.loads(cfg_keep)
    cfg_ign["ignore_globs"] = sorted(set(cfg_ign.get("ignore_globs", [])) | {"**/IgnoredHelper.java"})
    write_if_changed(st.d / CONFIG_NAME, stable_json(cfg_ign))
    buf = _run(["stale"], st.d)[1]
    try:
        leak = [c for c in changed_since(st.d, head, ["**/IgnoredHelper.java"]) if c.endswith("IgnoredHelper.java")]
    except TypeError:
        leak = "TypeError"
    ok("IgnoredHelper" not in buf and "PingService.java" in buf and not leak,
       "stale: wiki.json 忽略的文件不算「上次更新之后改过的源文件」——工具与配置的改动不是叙事页的证据源（%s）"
       % [l for l in buf.split("\n") if "IgnoredHelper" in l][:1])
    write_if_changed(st.d / CONFIG_NAME, cfg_keep)
    ignored.unlink()
    ping.write_bytes(ping_bytes)


def _repo_links_drift(ok, st):
    """链接检查；全流程走完体检没有失败项；入口上方加一行只算 moved。"""
    (st.d / "knowledge/bad.md").write_text("[a](/openwiki/overview.md) [b](nope.md) [c](README.md#没有的标题) [d](README.md#写一篇走查的约定) [e](https://x.y)\n", encoding="utf-8")
    kinds = sorted(f["kind"] for f in check_links(st.d, ["knowledge"]))
    ok(kinds == ["missing-anchor", "missing-target", "root-absolute"], "links: 根绝对路径、坏目标、坏锚点都抓到（%s）" % kinds)
    (st.d / "knowledge/bad.md").unlink()

    # ---- 体检
    rows, _ = doctor(st.d)
    bad_rows = [r for r in rows if r[0] == "fail"]
    ok(not bad_rows, "doctor: 全流程走完没有失败项（%s）" % bad_rows)

    # ---- 漂移：入口上方加一行 → 行号变，算 moved
    ctrl_file = st.d / "svc/src/main/java/demo/api/PingController.java"
    before = ctrl_file.read_text(encoding="utf-8")
    ctrl_file.write_text(before.replace("    /** 回 pong。 */", "    // 新增的一行\n    /** 回 pong。 */"), encoding="utf-8")
    LINE_CACHE.clear()             # 改了文件：行缓存里还是旧内容，不清的话扫的是旧字节
    synced = run(["codegraph", "sync", "-q", str(st.d)], timeout=120) is not None
    g2 = open_graph(st.root)
    groups2, _, _ = scan_entries(st.root, st.files, st.cfg, load_registry(st.ids), g2)
    old_groups = json.loads((st.d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
    dd = diff_entries({"groups": old_groups}, {"groups": groups2})
    ok(not dd["added"] and not dd["removed"] and (not synced or len(dd["moved"]) >= 1),
       "drift: 只动行号算 moved，不算新增或移除（moved %d）" % len(dd["moved"]))


def _repo_cards(ok, st):
    """知识卡片：默认提议的口径；doctor 的几处口径；体检读不了状态文件时不裸崩；tier 拼错、features 里混进字符串。"""
    # 默认提议的口径：入口数按名字解析成入口算（同名入口散在几处算几条——落盘前后两边要一致），
    # 名单截断带省略号；配了 tiers 时明说只盖第一档
    ent_path, ent_good = st.d / ENTRIES_NAME, (st.d / ENTRIES_NAME).read_bytes()
    edoc = json.loads(ent_good.decode("utf-8"))
    grp = next(gg for gg in edoc["groups"] if gg["module"] == "app")
    base = grp["entries"][0]
    grp["entries"].append(dict(base, id=base["id"] + "#same"))         # 同名入口第二条：名字一条、入口两条（#same：别与下面 x2 的编号撞 id）
    grp["entries"] += [dict(base, id="%sx%d" % (base["id"], i),
                            handler="dup_long_command_name_%02d_for_clip_test" % i) for i in range(40)]
    ent_path.write_text(stable_json(edoc), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "默认提议" in out and "commands" in out and not (st.d / CARDS_NAME).exists(),
       "cards: 没有登记表时出默认提议，不落盘")
    prop_out = out        # 下面的检查复用 out 变量：截断名单与「只盖第一档」的断言要用提议的输出
    rc, out = _run(["cards", "--json", "--write"], st.d)
    ok(rc == 3 and "--json" in out and "不落盘" in out,
       "cards: --json 与 --write 同给一句话拦下——不是打出 JSON、退出码却表示没事，一个字不写（%s）" % out.strip()[:60])
    rc, out = _run(["cards", "--brief", "items"], st.d)
    ok(rc == 3 and CARDS_NAME in out,
       "cards: 还没有登记表时 --brief 一句话拦下——不是静默丢掉 --brief、照默认提议退出 0（%s）" % out.strip()[:60])
    line = next(l for l in prop_out.split("\n") if l.strip().startswith("commands"))
    ok(" 42 条入口" in line and line.rstrip().endswith("…"),
       "cards: 提议的入口数按解析后的入口算（同名入口两条都算），名单截断带省略号（…%s）" % line.strip()[:100])
    ok("默认提议只盖第一档" in prop_out and "确认点 ③" in prop_out,
       "cards: 配了 tiers 时明说默认提议只盖第一档——其余档的入口靠聚合提案，确认点 ③ 别漏")
    # wiki.json 配了档、入口索引却是配档之前扫的（一条入口都没分档）：默认提议是空的——要指路重扫，
    # 不能报一个把全部入口都算进去的「其余 N 条入口在别的档」
    ent_path.write_text(stable_json(dict(edoc, groups=[dict(gg, tier=None) for gg in edoc["groups"]])), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "入口索引里还没有档" in out and "kw.py entries --write" in out and "其余" not in out,
       "cards: 入口索引早于 wiki.json 的 tiers（还没分档）→ 指路重扫，不报一个把全部入口都算进去的「其余 N 条」")
    ent_path.write_bytes(ent_good)
    # ---- doctor 的几处口径（此刻：路由块在、入口索引在、登记表还没有）
    from .stacks import _width
    rows = doctor(st.d)[0]
    card = next(r for r in rows if r[1] == "知识卡片")
    ok(card[0] == "skip" and "还没登记功能" in card[2] and "未启用" not in card[2] and "确认点" in card[2],
       "doctor: 还没有登记表时说「还没登记功能」、指向确认点 ③——不说「未启用」，也不劝人直接 --write")
    dout = _run(["doctor"], st.d)[1]
    cols = set()
    for state, name, detail in rows:                 # 每行的说明从同一显示宽度起：中日韩字符算 2，列宽跟最长的一行走
        if detail:
            line = next(l for l in dout.split("\n")
                        if l.startswith("  [%s] %s" % ({"ok": " ok ", "warn": "warn", "fail": "FAIL", "skip": " -- "}[state], name)))
            cols.add(_width(line[:line.index(detail)]))
    ok(len(cols) == 1, "doctor: 各行的说明从同一显示宽度起——带中文的行不再短一截，长名称不再顶破列宽（%s）" % sorted(cols))
    gone, back = st.d / ENTRIES_NAME, st.d / "entries.json.bak"
    gone.rename(back)
    ok(any(r[0] == "warn" and r[1] == "AGENTS.md 指向不存在的层" and ENTRIES_NAME in r[2]
           and "knowledge/entries/ 却不在" not in r[2] for r in doctor(st.d)[0]),
       "doctor: 路由块在而它指向的入口索引不在——提醒接线悬空，新会话会被指到空处；点名的是缺的那个文件，不是说整层不在")
    back.rename(gone)
    mf, good = st.d / TEMPLATE_DIR / "manifest.json", (st.d / ENTRIES_NAME).read_bytes()
    mf_good = mf.read_bytes()
    old = ('"kw_version": "%s"' % KW_VERSION).encode("utf-8")
    (st.d / ENTRIES_NAME).write_bytes(good.replace(old, b'"kw_version": "0.0.1"'))
    mf.write_bytes(mf_good.replace(old, b'"kw_version": "0.0.1"'))
    LINE_CACHE.clear()
    ver = [r for r in doctor(st.d)[0] if r[1] == "引擎版本"]
    (st.d / ENTRIES_NAME).write_bytes(good)
    mf.write_bytes(mf_good)
    LINE_CACHE.clear()
    ok(len(ver) == 1 and ver[0][0] == "warn" and ver[0][2].count("kw 0.0.1") == 2
       and "entries --write" in ver[0][2] and "template --write" in ver[0][2],
       "doctor: 入口索引与代码模板是旧版引擎写的（版本号对不上）——点名要求重生成（%s）" % (ver[0][2][:90] if ver else "没有这一行"))
    (st.d / ENTRIES_NAME).write_bytes(                              # 入口索引比 4MB 大：版本号排在文件尾（键按字母序）
        good.replace(old, b" " * (4 * 1024 * 1024) + b'"kw_version": "0.0.1"'))
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        ver_big = [r[2] for r in doctor(st.d)[0] if r[1] == "引擎版本"]
    ok(len(ver_big) == 1 and ver_big[0].count("kw 0.0.1") == 1 and "超过" not in err.getvalue(),
       "doctor: 入口索引超过 4MB 时版本号照样比得出（只看文件尾），也不为它打「后面的行号不准」的告警（%s｜%s）"
       % (ver_big, err.getvalue().strip()[-40:]))
    (st.d / ENTRIES_NAME).write_bytes(good)
    LINE_CACHE.clear()
    wf = st.d / ".github/workflows/openwiki-update.yml"
    wf.parent.mkdir(parents=True, exist_ok=True)
    wf.write_text("name: OpenWiki Update\n", encoding="utf-8")
    ok(any(r[0] == "warn" and r[1] == "OpenWiki 定时工作流" for r in doctor(st.d)[0]),
       "doctor: 仓库里有 OpenWiki 的定时工作流而托管不在 GitHub——提醒删掉，它永远不会触发")
    run(["git", "-C", str(st.d), "remote", "add", "origin", "https://github.com/acme/app.git"])
    ok(not any(r[1] == "OpenWiki 定时工作流" for r in doctor(st.d)[0]), "doctor: 托管在 GitHub 时这份工作流是正当的，不提醒")
    run(["git", "-C", str(st.d), "remote", "remove", "origin"])
    wf.unlink()
    for empty in (wf.parent, st.d / ".github"):
        try:
            empty.rmdir()
        except OSError:
            pass
    ok(not any(r[1] in ("引擎版本", "OpenWiki 定时工作流", "AGENTS.md 指向不存在的层") for r in doctor(st.d)[0]),
       "doctor: 以上几样各归各位之后都不再出现")
    rc, _ = _run(["cards", "--write"], st.d)
    reg = json.loads((st.d / CARDS_NAME).read_text(encoding="utf-8"))
    ok(rc == 0 and reg["tiers"] == ["frontend"]
       and [(f["id"], f["entries"]) for f in reg["features"]] == [("commands", ["get_items"])],
       "cards --write: 默认提议落盘——第一档里一个入口组一个功能")
    ok((st.d / MISSING_NAME).exists() and "| `commands` |" in (st.d / MISSING_NAME).read_text(encoding="utf-8"),
       "cards --write: 默认提议落盘时缺卡清单也落盘——这时每个功能都缺卡")
    # 登记表在了、入口索引却是配档之前扫的（全组 tier=null）：uncovered 会被静默清零——要指路重扫
    ent_path.write_text(stable_json(dict(edoc, groups=[dict(gg, tier=None) for gg in edoc["groups"]])), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "先重跑 kw.py entries --write" in out and "没归功能的入口」是空的" in out,
       "cards: 登记表的 tiers 在入口索引里一条入口都没有 → 指路重扫，不报一个干净的空报告（%s）"
       % next((l.strip()[:80] for l in out.split("\n") if "注意" in l), ""))
    rc, out = _run(["cards", "--json"], st.d)
    ok(rc == 0 and json.loads(out).get("entries_stale") is True,
       "cards --json: 入口索引早于配档时带 entries_stale 标记——agent 读 JSON 也看得见")
    ent_path.write_bytes(ent_good)
    LINE_CACHE.clear()
    # ---- 体检不能自己先崩：它读的状态文件读不了（权限 000、该是文件的地方是目录）或被手改坏形状时，照实报、开得出药方
    def hurt(rel, mode="000"):
        """把 rel 弄坏（"000" 权限、"dir" 换成目录、其余 = 写入这段内容），跑体检，原样恢复。
        → 体检的各行；体检裸崩时是一行 ("crash", 异常类, 异常文本)。"""
        p, keep, had = st.d / rel, st.d / (rel + ".keep"), (st.d / rel).exists()
        if had:
            p.rename(keep)
        p.parent.mkdir(parents=True, exist_ok=True)
        if mode == "dir":
            p.mkdir()
        else:
            p.write_bytes(keep.read_bytes() if mode == "000" and had else mode if isinstance(mode, bytes) else b"{}")
            if mode == "000":
                p.chmod(0o000)
        try:
            return doctor(st.d)[0]
        except Exception as e:         # 裸崩就是这条用例要抓的：包成一行让断言失败，别让自检自己崩
            return [("crash", type(e).__name__, str(e))]
        finally:
            p.rmdir() if mode == "dir" else p.unlink()
            if had:
                keep.rename(p)

    state = [CONFIG_NAME, ENTRIES_NAME, TEMPLATE_DIR + "/manifest.json", CARDS_NAME, EVIDENCE_NAME,
             ".openwikiignore", "openwiki/INSTRUCTIONS.md", "openwiki/.last-update.json", ".mcp.json",
             "knowledge/README.md"]
    broken = {}
    for rel in state:
        for mode in ("000", "dir") if _NON_ROOT else ("dir",):     # root 读得了 000 的文件：这个形态测不出东西
            crash = [r for r in hurt(rel, mode) if r[0] == "crash"]
            if crash:
                broken["%s（%s）" % (rel, mode)] = crash[0][1:]
    ok(not broken, "doctor: 状态文件读不了（权限 000 / 该是文件的地方是目录）时体检照实报，不裸崩（%s）" % broken)
    if _NON_ROOT:              # root 读得了 000 的文件：「读不了」那两行没法测
        ok(all(any(r[0] == "fail" and r[1] == name and "读不了" in r[2] for r in hurt(rel))
               for rel, name in ((CONFIG_NAME, CONFIG_NAME), (ENTRIES_NAME, ENTRIES_NAME),
                                 (CARDS_NAME, "知识卡片"), (EVIDENCE_NAME, "知识卡片"))),
           "doctor: wiki.json / 入口索引 / 登记表 / 证据表读不了——各自那一行报失败并点名「读不了」，"
           "不说成「缺配置」「还没登记功能」，也不把卡都说成「待盖戳」")
        rd = [r for r in hurt("knowledge/README.md") if r[1] == "knowledge/README.md"]
        ok(len(rd) == 1 and rd[0][0] == "warn" and "读不了" in rd[0][2],
           "doctor: knowledge/README.md 读不了——漂移比对那一行照实说「读不了」、先修好它，不说它落后，也不裸崩（%s）" % (rd,))
    for bad in (b'{"files":[1]}', b"{}", b'{"files":"README.md"}'):
        shape = [r for r in hurt(TEMPLATE_DIR + "/manifest.json", bad) if r[1] == "代码模板 manifest"]
        ok(len(shape) == 1 and shape[0][0] == "fail" and "template --write" in shape[0][2],
           "doctor: manifest 的 files 不是路径列表（%s）——报失败并让人重生成，不裸崩、也不报 ok「0 个产物」（%s）"
           % (bad.decode("utf-8"), shape))
    mf_prev = mf.read_bytes()
    mf.write_bytes(b'{"files":[1]}')
    try:
        rc = _run(["template", "--write"], st.d)[0]
    except Exception as e:         # 药方自己裸崩也是这条要抓的：记进 rc，别让自检死在这一条上
        rc = "%s: %s" % (type(e).__name__, e)
    regen = json.loads(mf.read_text(encoding="utf-8")).get("files") if mf.is_file() else None
    mf.write_bytes(mf_prev)
    ok(rc == 0 and isinstance(regen, list) and TEMPLATE_DIR + "/README.md" in regen
       and not [r for r in doctor(st.d)[0] if r[1] == "代码模板 manifest"],
       "template --write: 旧 manifest 被手改坏（files 里混了数字）照样重生成——体检开的这张药方走得通，"
       "体检那一行随之消失（rc=%s）" % rc)
    mcp = [r for r in hurt(".mcp.json", b'{"mcpServers":null}') if r[1] == "项目 MCP（codegraph）"]
    ok(len(mcp) == 1 and mcp[0][0] == "skip",
       "doctor: .mcp.json 的 mcpServers 被手改成 null——当作没接、这一行照旧是 skip，不裸崩（%s）" % (mcp,))
    # ---- README（走查页的目录，也是 render 的生成物）落后于走查页要提醒；openwiki/ 整个被删掉也算接线悬空
    walk = st.d / "knowledge/支付走查.md"
    walk.write_text("# 走查\n", encoding="utf-8")
    behind = [r for r in doctor(st.d)[0] if r[1] == "knowledge/README.md"]
    walk.unlink()
    ok(len(behind) == 1 and behind[0][0] == "warn" and "render --write" in behind[0][2]
       and not [r for r in doctor(st.d)[0] if r[1] == "knowledge/README.md"],
       "doctor: knowledge/ 下新写了一篇走查、没重跑 render——README 的目录落后于走查页时提醒（链接检查只抓得到被删的那一篇）；"
       "走查页与 README 对得上时不出现（%s）" % (behind,))
    away = st.d / "openwiki.away"
    (st.d / "openwiki").rename(away)                      # 叙事层整个被删掉：路由块还在
    try:
        dangling = [r[2] for r in doctor(st.d)[0] if r[1] == "AGENTS.md 指向不存在的层"]
    finally:
        away.rename(st.d / "openwiki")
    ok(len(dangling) == 1 and "openwiki/" in dangling[0]
       and not [r for r in doctor(st.d)[0] if r[1] == "AGENTS.md 指向不存在的层"],
       "doctor: 路由块在、openwiki/ 却被整个删掉——提醒接线悬空，不等 OpenWiki 自己写进 AGENTS.md 的块来作证"
       "（只认它的块的话，手粘的路由块、OpenWiki 改了标记写法，这一半永远不响）；"
       "目录还在、只是还没 init（只有说明文件）不算悬空（%s）" % (dangling,))
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
        {"id": "commands", "title": "T", "entries": ["get_items"]},
        {"id": "again", "title": "A", "entries": ["get_items"]}]}), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "2 个功能、1 条入口（几份功能共用，重复计是 2 条）" in out and "「" not in out
       and ("缺卡 2 张" in out) and MISSING_NAME in out and "还是旧的" in out,
       "cards: 共用的入口按去重计数说清；缺卡只在状态列点名，不再整段重列一遍；"
       "手改过登记表、缺卡清单还没重写时如实说它是旧的（%s…）" % out.split("\n")[0])
    (st.d / CARDS_NAME).write_bytes(b"\xef\xbb\xbf" + stable_json(reg).encode("utf-8"))     # Windows 记事本存出来的是带 BOM 的
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "不是合法 JSON" not in out,
       "cards: 带 BOM 的 cards.json 照样读得出——wiki.json、entries.json 那边都认，最常手改的这个文件不能例外（%s）" % out.strip()[:70])
    # 功能声明的 tier 要是 wiki.json 里档的 id：拼错了会落出一个 knowledge/cards/<拼错>/ 的孤儿目录，各处都不报
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
        {"id": "items", "title": "取数", "tier": "frontned", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    rcw, outw = _run(["cards", "--write"], st.d)
    ok(rcw == 3 and "items → frontned" in out and "tier" in outw and not (st.d / EVIDENCE_NAME).exists(),
       "cards: 功能声明的 tier 不是 wiki.json 里档的 id → 登记表写错；--write 什么都不写，不落一个拼错的目录")
    rc, out = _run(["resolve", "items"], st.d)
    ok("登记表写错" in out and "frontned" in out and "knowledge/cards/frontned/" not in out
       and any(r[1] == "知识卡片" and "登记表写错" in r[2] for r in doctor(st.d)[0]),
       "doctor / resolve: tier 拼错了也报——不止 cards 命令拦；卡的位置指回入口自己那一档（%s）" % out.strip().split("\n")[-1][:100])
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
        "items", {"id": "items", "title": "取数", "tier": "frontend", "entries": ["get_items"]}],
        "skip": {}}), encoding="utf-8")
    try:
        rc, out = _run(["cards"], st.d)
    except AttributeError as e:                      # 修之前：裸崩
        rc, out = -1, "AttributeError %s" % e
    ok(rc == 0 and "登记表写错" in out and "（缺 id）" in out
       and any(l.strip().startswith("items") and "缺卡" in l for l in out.split("\n")),
       "cards: features 里混进一个字符串 → 记「缺 id」、一句话报出来，别的功能照常（rc=%s）" % rc)


def _repo_card_lifecycle(ok, st):
    """默认提议落盘之后一张卡的生老病死：brief、盖戳、漂移改号、过期、孤儿卡。"""
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
        {"id": "items", "title": "取数", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
    rc, out = _run(["resolve", "get_items"], st.d)
    ok(rc == 0 and "items「取数」" in out and "items.md：缺卡" in out,
       "resolve: 入口名对到功能，报出入口与卡的状态（%s）" % out.strip().splitlines()[-1])
    rc, out = _run(["resolve", "zzz"], st.d)
    ok(rc == 1 and "都没有" in out, "resolve: 都没找到——要用户点，退出码 1")
    rc, out = _run(["cards", "--brief", "items"], st.d)
    ok("## 入口（1 条）" in out and "`get_items`" in out and "取不到就给空的" in out
       and "entries/frontend/app/src-tauri.src.commands.md" in out
       and "knowledge/cards/frontend/app/items.md" in out,
       "cards --brief: 入口表带签名与注释，指向索引页与落盘路径")
    ok("相对前缀" in out and "到仓库根是 `../../../..`、到 knowledge/ 根是 `../../..`" in out,
       "brief: 给出卡片到仓库根、到 knowledge/ 根的相对前缀——按卡片目录的层数数出来，不随启动目录或仓库所在的绝对路径变；"
       "往 knowledge/ 下写链接别少一级")
    reg_b = json.loads((st.d / CARDS_NAME).read_text(encoding="utf-8"))
    reg_b["features"].append({"id": "pf", "title": "契约", "entries": ["proto/demo/v1/demo.proto"]})
    (st.d / CARDS_NAME).write_text(stable_json(reg_b), encoding="utf-8")
    rc, out2 = _run(["cards", "--brief", "pf"], st.d)
    row = next(l for l in out2.split("\n") if "proto/demo/v1/demo.proto" in l and l.startswith("|"))
    ok(rc == 0 and "服务" in row and "syntax" not in row,
       "brief: 文件型入口（迁移、proto）给文件头第一行注释——按文件名归功能猜错的，写卡的人一眼看见")
    from .brief import head_note
    with _tmp("kw-selftest-head-") as hn:
        (hn / "gen.ts").write_text("/* Generated by openapi-generator */\nbody\n", encoding="utf-8")
        (hn / "tool.py").write_text("#!/usr/bin/env python3\n# 取数脚本\n", encoding="utf-8")
        (hn / "v.sql").write_text("-- 建表\n", encoding="utf-8")
        (hn / "big.sql").write_bytes(b"-- big\n" + b"x\n" * 2200000)            # 4.4MB：文件头注释不该为它整读
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            notes = [head_note(hn, n) for n in ("gen.ts", "tool.py", "v.sql", "big.sql", "nope.sql")]
        ok(notes == ["Generated by openapi-generator", "取数脚本", "建表", "big", ""]
           and "超过" not in err.getvalue(),
           "brief: 文件头注释去掉收尾的 */、跳过 shebang；只为取一行注释的文件只读开头——"
           "超 4MB 也不打「行号不准」的告警（%s）" % notes)
    reg_b["features"].pop()
    (st.d / CARDS_NAME).write_text(stable_json(reg_b), encoding="utf-8")
    flow = out.split("## 上游调用点")[-1].split("## 入口索引页")[0]
    ok("app/src/ipc.ts" in flow and "`loadItems`" in flow and "`mountPage`" in flow
       and "app/src-tauri/src/commands.rs" not in flow,
       "cards --brief: 上游调用点——入口名在哪、所在函数被谁调用；入口自己所在的文件不算")
    good_cfg = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    (st.d / CONFIG_NAME).write_text(good_cfg.replace('"call_depth": 3', '"call_depth": "all"'), encoding="utf-8")
    rcs = {}
    for argv in (["pages"], ["cards", "--brief", "items"]):      # wiki.json 的 call_depth 被手改成非数字
        rcs["brief" if "--brief" in argv else argv[0]] = _run(argv, st.d)[0]
    ok('"call_depth": 3' in good_cfg and rcs == {"pages": 3, "brief": 3},
       "pages / brief: call_depth 不是数字时给一句话、退出码 3，不裸崩（%s）" % rcs)
    (st.d / CONFIG_NAME).write_text(good_cfg, encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "缺卡 1 张" in out and any(l.strip().startswith("items") and "缺卡" in l for l in out.split("\n"))
       and "「" not in out and "状态列" in out and "还是旧的" in out,
       "cards: 登记了功能却没有卡片 → 状态列点名报缺卡，但不拦（退出码 0），不再整段重列一遍；"
       "缺卡清单还停在手改登记表之前，如实说是旧的")
    rows, _ = doctor(st.d)
    ok(any(r[0] == "warn" and "缺卡 1 张" in r[2] and "items" in r[2] for r in rows)
       and not [r for r in rows if r[0] == "fail"],
       "doctor: 一张卡都没写 → 提醒缺的是哪张；提醒不算失败，体检不被它拦住")
    card = st.d / "knowledge/cards/frontend/app/items.md"
    card.parent.mkdir(parents=True, exist_ok=True)
    card.write_text("---\nkind: feature_card\ncard: items\ntitle: 取数\n---\n\n# 取数\n\n没有证据。\n",
                    encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "开头不对 1" in out and "没有证据链接" in out, "cards: 卡片里没有证据链接 → 开头不对")
    head = "---\nkind: feature_card\ncard: items\ntitle: 取数\n---\n\n# 取数\n\n"
    secs = "\n".join("## %d. %s\n\n本功能不涉及。\n" % (i, name) for i, name in enumerate(SECTIONS, 1))
    evid = ("命令在 [commands.rs:L6-L8](../../../../app/src-tauri/src/commands.rs#L6-L8)，"
            "界面经 `app/src/ipc.ts:L5-L5` 调过来。\n")
    card.write_text(head + "## 1. 功能全貌\n\n" + evid + "## 9. 关联\n\n略。\n", encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "九节要齐全" in out and "第 2 节 接口" in out, "cards: 九节缺了 → 开头不对，点名缺哪节")
    # 证据链接指空的卡：待盖戳、说明里点名；--write 不给它盖戳——盖了，假指纹进了 evidence.json，下次就成了「过期」，
    # 还在人维护的问题清单里留了一行待补
    card.write_text(head + secs.replace("## 2. 接口\n\n本功能不涉及。",
                                        "## 2. 接口\n\n见 [没有的文件](../../../../nope.txt#L1-L2)。"), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    rcw, outw = _run(["cards", "--write"], st.d)
    rc2, out2 = _run(["cards"], st.d)
    ok(rc == 1 and "待盖戳 1" in out and "证据链接先要能解析：nope.txt:L1-L2 指向的行段已不存在" in out
       and "--write 不给它们盖戳" in out,
       "cards: 证据链接指空的卡 → 待盖戳，说明里点名是哪条链接、--write 不会给它盖戳（%s）"
       % " / ".join(l.strip() for l in out.split("\n") if "指空" in l or "先要能解析" in l))
    ok("盖戳 0 张" in outw and not (st.d / EVIDENCE_NAME).exists() and not (st.d / FINDINGS_NAME).exists()
       and rc2 == 1 and "待盖戳 1" in out2 and "过期 1" not in out2,
       "cards --write: 证据链接指空的卡不盖戳——不写假指纹、不在问题清单留位，下一遍还是「待盖戳」而不是「过期」")
    card.write_text(head + secs.replace("## 2. 接口\n\n本功能不涉及。", "## 2. 接口\n\n" + evid), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "待盖戳 1" in out and "加 --write 盖戳" in out
       and not (st.d / EVIDENCE_NAME).exists() and not (st.d / FINDINGS_NAME).exists(),
       "cards: 刚写的卡是待盖戳，不落盘、退出码 1（没盖戳就不会在问题清单里留位）")
    gbk = b"| a | \xce\xd2 |\n"                      # 人维护的流水存成了 GBK
    (st.d / FINDINGS_NAME).write_bytes(gbk)
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 3 and "读不了" in out and not (st.d / EVIDENCE_NAME).exists() and (st.d / FINDINGS_NAME).read_bytes() == gbk,
       "cards --write: 问题清单读不了（不是 UTF-8）就什么都不写——不把人维护的流水按替换符重写")
    (st.d / FINDINGS_NAME).unlink()
    rc, out = _run(["cards", "--write"], st.d)
    ev = (st.d / EVIDENCE_NAME).read_text(encoding="utf-8")
    log = (st.d / FINDINGS_NAME).read_text(encoding="utf-8")
    ok("盖戳 1 张" in out and '"app/src-tauri/src/commands.rs:L6-L8"' in ev
       and '"app/src/ipc.ts:L5-L5"' in ev, "cards --write: 给新卡记指纹（链接与反引号两种写法都认）")
    ok("## 第 1 批 · items" in log and "| items | （待补） | | | |" in log and rc == 1,
       "cards --write: 问题清单追加一节，给新卡留一行待补，退出码 1")
    ok(not (st.d / MISSING_NAME).exists(), "cards --write: 不缺卡了，缺卡清单跟着删")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 1 and "新鲜 1" in out and "盖戳 0 张" in out and "问题清单待填" in out
       and (st.d / EVIDENCE_NAME).read_text(encoding="utf-8") == ev
       and (st.d / FINDINGS_NAME).read_text(encoding="utf-8") == log,
       "cards: 第二遍零改动（幂等），但问题清单没填就退出码 1")
    gbk_log = b"| items | " + "（待补）".encode("gbk") + b" | | | |\n"     # GBK 的清单里留着没填的行
    (st.d / FINDINGS_NAME).write_bytes(gbk_log)
    rc, out = _run(["cards"], st.d)
    ok(rc == 3 and "读不了" in out and "问题清单待填" not in out and (st.d / FINDINGS_NAME).read_bytes() == gbk_log,
       "cards（只读）: 问题清单不是 UTF-8 就报「读不了」——不把解码出的替换符当成「已填」、给出没事的假结论")
    (st.d / FINDINGS_NAME).write_text(log, encoding="utf-8")
    (st.d / FINDINGS_NAME).write_text(log.replace(
        "| items | （待补） | | | |",
        "| items | 取不到条目时界面没有提示 | 没接上 | app/src/ipc.ts:L5 | 新发现 |"), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "问题清单待填" not in out, "cards: 发现记进问题清单之后才算完")
    more = json.loads((st.d / CARDS_NAME).read_text(encoding="utf-8"))
    more["features"].append({"id": "items-more", "title": "还有一张没写", "entries": ["get_items"]})
    (st.d / CARDS_NAME).write_text(stable_json(more), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    rows, _ = doctor(st.d)
    ok(rc == 0 and "缺卡 1 张" in out and any(l.strip().startswith("items-more") and "缺卡" in l for l in out.split("\n"))
       and "新鲜 1" in out and "要跑一次 --write 才落盘" in out
       and any(r[0] == "warn" and "缺卡 1 张" in r[2] and "items-more" in r[2] for r in rows),
       "cards / doctor: 写了一张、还有一张没写 → 不拦，但点名缺的是哪张；缺卡清单还没落盘时如实说，不指到一个不存在的文件")
    # 缺卡的行多了不再逐个打印：点名的清单在 缺卡清单.md，控制台只报数、指路（三百多个功能时状态表是三百多行）
    many = json.loads((st.d / CARDS_NAME).read_text(encoding="utf-8"))
    keep = stable_json(many)
    many["features"] += [{"id": "bulk-%02d" % i, "title": "批量 %d" % i, "entries": ["get_items"]} for i in range(13)]
    (st.d / CARDS_NAME).write_text(stable_json(many), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and not [l for l in out.split("\n") if l.strip().startswith(("bulk-", "items-more"))]
       and "缺卡 14 张" in out and MISSING_NAME in out and len(out.strip().split("\n")) < 25
       and any(l.strip().startswith("items") and "新鲜" in l for l in out.split("\n")),
       "cards: 缺卡的行超过 12 张时不再逐个打印——有卡的和有毛病的照旧逐行，缺卡的报数、指到缺卡清单"
       "（%d 行）" % len(out.strip().split("\n")))
    (st.d / CARDS_NAME).write_text(keep, encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    page = (st.d / MISSING_NAME).read_text(encoding="utf-8")
    ok(rc == 0 and "记在" in out and "| `items-more` | 还有一张没写 | 1 | get_items |" in page,
       "cards --write: 缺卡清单落盘，一行一个功能")
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
        {"id": "items", "title": "取数", "entries": ["get_items"]}], "skip": {}}), encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 0 and "已删" in out and not (st.d / MISSING_NAME).exists(),
       "cards --write: 缺卡补上了，缺卡清单跟着删")
    stray = st.d / "knowledge/cards/frontend/app/wrong-place.md"
    stray.write_text("---\nkind: feature_card\ncard: items\ntitle: 放错位置\n---\n\n# 放错位置\n", encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "位置不对或没写 card: 的卡 1 张" in out,
       "cards: 卡放错了位置也拦住——它盖不了戳，也进不了问题清单")
    stray.unlink()
    cmd_file = st.d / "app/src-tauri/src/commands.rs"
    cmd_file.write_text(cmd_file.read_text(encoding="utf-8").replace(
        "/// 取数：给界面的全部条目，取不到就给空的。", "// 新增的一行\n/// 取数：给界面的全部条目，取不到就给空的。"),
        encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "行号漂移 1 处" in out and "新鲜 1" in out, "cards: 只是行号挪了不算过期")
    rc, out = _run(["cards", "--write"], st.d)
    fixed = card.read_text(encoding="utf-8")
    ok("[commands.rs:L7-L9](../../../../app/src-tauri/src/commands.rs#L7-L9)" in fixed
       and "commands.rs:L6-L8" not in fixed and "L6-L8" not in (st.d / EVIDENCE_NAME).read_text(encoding="utf-8"),
       "cards --write: 行号漂移自动改号——锚点与链接文字里的行号一起改，卡面上不留旧行号")
    stale_label = fixed.replace("[commands.rs:L7-L9]", "[commands.rs:L6-L8]")     # 旧引擎修漂移时只改了锚点
    card.write_text(stale_label, encoding="utf-8")
    evd = json.loads((st.d / EVIDENCE_NAME).read_text(encoding="utf-8"))
    evd["items"]["card"] = text_hash(stale_label)
    (st.d / EVIDENCE_NAME).write_text(stable_json(evd), encoding="utf-8")
    LINE_CACHE.clear()
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 0 and "[commands.rs:L7-L9](../../../../app/src-tauri/src/commands.rs#L7-L9)" in card.read_text(encoding="utf-8")
       and "commands.rs:L6-L8" not in card.read_text(encoding="utf-8") and "链接文字" in out and "盖戳 0 张" in out
       and _run(["cards"], st.d)[0] == 0,
       "cards --write: 旧引擎修漂移时只改了锚点的卡（文字里的行号与锚点对不上、状态却是新鲜）——按锚点把文字改齐，不用重新盖戳")
    cmd_file.write_text(cmd_file.read_text(encoding="utf-8").replace('vec!["BIZ_RUST"]', 'vec!["BIZ_OTHER"]'),
                        encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "过期 1" in out and "内容变了" in out, "cards: 被引用的行段内容变了 → 过期，退出码 1")
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [
        {"id": "items", "title": "取数", "entries": ["get_items", "nope"]}], "skip": {}}), encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 3 and "认不出的入口" in out, "cards: 登记表里有认不出的入口 → --write 什么都不写，退出码 3")
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [], "skip": {}}), encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 1 and "没归功能" in out and "孤儿卡 1 张" in out and card.exists(),
       "cards: 登记表还有入口没归功能时，孤儿卡不删（怕的是登记表被清空）")
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [],
                                             "skip": {"get_items": "示例，不立卡"}}), encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 0 and card.exists() and "孤儿卡 1 张" in out and "不自动删" in out,
       "cards --write: 孤儿卡只点名不自动删——重命名过功能 id 时手写的卡不能就这么没了")
    rows, _ = doctor(st.d)
    ok(not [r for r in rows if r[0] == "fail"] and any(r[1] == "知识卡片" for r in rows),
       "doctor: 有知识卡片一项，全程没有失败项")
    agents_now = (st.d / "AGENTS.md").read_text(encoding="utf-8")
    (st.d / "AGENTS.md").write_text(agents_now.replace("knowledge-wiki", "knowledge-card"), encoding="utf-8")
    ok(any(r[1] == "AGENTS.md 路由块" and r[0] == "warn" and "render --write" in r[2] for r in doctor(st.d)[0]),
       "doctor: 路由块标记齐全但内容还是旧技能的（合并 knowledge-card 之前接的线）——提醒重跑 render")
    (st.d / "AGENTS.md").write_text(agents_now, encoding="utf-8")
    ok(any(r[1] == "AGENTS.md 路由块" and r[0] == "ok" for r in doctor(st.d)[0]),
       "doctor: 路由块与当前模板一致时报 ok，不催重跑")


def _repo_stale_index(ok, st):
    """索引过期：删了一个入口调用的文件、索引没跟上——体检提醒、索引页不链接它、模板不崩。"""
    hook_file = st.d / "ui/src/hooks/useOrders.ts"
    hook_text = hook_file.read_text(encoding="utf-8")
    hook_file.unlink()
    LINE_CACHE.clear()
    rfiles, _ = repo_files(st.root)
    rgraph = open_graph(st.root)
    rcfg = json.loads((st.d / CONFIG_NAME).read_text(encoding="utf-8"))
    rgroups = [gg for gg in json.loads((st.d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
               if gg["stack"] == "ts-react" and gg["file"].endswith("router.tsx")]
    rctx = {"openapi": {}, "proto": {}, "pages": {gg["id"]: gg for gg in rgroups}, "by_handler": {},
            "files": set(rfiles)}
    rpage = build_page(st.root, rgroups[0], rgraph, rcfg, rctx)
    rrows, _ = doctor(st.d)
    ok(any(r[1] == "索引与文件对得上" and r[0] == "warn" for r in rrows) and "useOrders.ts" not in rpage,
       "stale index: 文件删了索引没跟上——体检提醒 codegraph sync，索引页不再链接它")
    hook_file.write_text("// 文件改短了，索引里节点的行范围还伸在外面\n", encoding="utf-8")
    LINE_CACHE.clear()
    rfiles, _ = repo_files(st.root)
    _, rstats = build_template(st.root, rfiles, rcfg, rgraph, rgroups, load_registry(st.ids))
    ok(rstats["stale"] and all(k.startswith("ui/src/hooks/useOrders.ts::useOrders") for k in rstats["stale"]),
       "stale index: 节点的行范围伸到文件外面——模板不崩，节点单列出来（%s）" % rstats["stale"])
    hook_file.write_text(hook_text, encoding="utf-8")
    LINE_CACHE.clear()
    ok(not [r for r in doctor(st.d)[0] if r[0] == "fail"], "stale index: 文件恢复后体检没有失败项")


def _repo_bad_index(ok, st):
    """入口索引一条都没有、坏了、被手改：提醒；一句话加退出码 3；重建；拒写别的文件。"""
    (st.d / ENTRIES_NAME).write_text(stable_json({"kw_version": KW_VERSION, "index": "codegraph", "groups": []}),
                                  encoding="utf-8")
    rows, _ = doctor(st.d)
    ok(any(r[0] == "warn" and "0 条入口" in r[2] for r in rows), "doctor: 一条入口都没有时提醒，不报 ok")
    # ---- 入口索引坏了：给一句话、退出码 3，不给堆栈
    (st.d / ENTRIES_NAME).write_text('{"groups": [', encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 3 and "重生成" in out, "cards / pages / template / render: 入口索引不是合法 JSON 时报一句话（%s）" % out.strip())
    rc, out = _run(["resolve", "items"], st.d)
    ok(rc == 3 and "重生成" in out, "resolve: 入口索引不是合法 JSON 时报一句话、退出码 3，不裸崩（%s）" % out.strip())
    rows, _ = doctor(st.d)
    ok(any(r[0] == "fail" and r[1] == ENTRIES_NAME for r in rows) and not [r for r in rows if "0 条入口" in r[2]]
       and not any(r[1] == "入口索引" for r in rows),
       "doctor: 入口索引不是合法 JSON 算失败项，且不再同时提醒「0 条入口」或让人去跑 pages --write——几张药方指向相反")
    rc = _run(["entries", "--write"], st.d)[0]
    ok(rc == 0 and entry_groups(st.d),
       "entries --write: 上次的索引坏了就当没有、直接重建——别的命令开给坏索引的药方正是这一条，它自己不能崩")
    good_entries = (st.d / ENTRIES_NAME).read_text(encoding="utf-8")
    hollow = stable_json({"groups": [dict(json.loads(good_entries)["groups"][0], entries=[])]})   # 键都在，就是组里没有入口
    rcs = {}
    for bi, body in enumerate(('{"groups": [{}]}', '{"groups": [{"entries": [{"handler": null}]}]}', hollow)):   # 手改瘦身过的索引
        (st.d / ENTRIES_NAME).write_text(body, encoding="utf-8")
        rcs[bi] = {}
        for cmd in ("doctor", "render", "pages", "template", "cards"):   # 每个子主体分开记：只看最后一个会把前面的裸栈瞒过去
            rcs[bi][cmd] = _run([cmd], st.d)[0]
    ok(rcs == {0: {"doctor": 1, "render": 3, "pages": 3, "template": 3, "cards": 3},
               1: {"doctor": 1, "render": 3, "pages": 3, "template": 3, "cards": 3},
               2: {"doctor": 1, "render": 3, "pages": 3, "template": 3, "cards": 3}},
       "doctor / render / pages / template / cards: 入口索引的组缺键、入口缺键、空组，都是一句话、没有裸堆栈（%s）" % rcs)
    # ---- 手改过的 page 不能让 pages --write 覆盖别的文件
    hijacked = json.loads(good_entries)
    hijacked["groups"][0]["page"] = "AGENTS.md"
    (st.d / ENTRIES_NAME).write_text(stable_json(hijacked), encoding="utf-8")
    agents_before = (st.d / "AGENTS.md").read_bytes()
    rc, buf = _run(["pages", "--write"], st.d)
    ok(rc == 3 and "越出" in buf and (st.d / "AGENTS.md").read_bytes() == agents_before,
       "pages --write: 索引页只写 knowledge/entries/ 之下——手改过的 page 指向别的文件就拒写，别的文件一个字节不动")
    (st.d / ENTRIES_NAME).write_text(good_entries, encoding="utf-8")


def _repo_bad_config(ok, st):
    """wiki.json 手改坏了：每个命令一句话、退出码 3；体检报失败项；stack --write --force 照常重建并保留手改的键。"""
    cfg_text = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    good_cfg = json.loads(cfg_text)
    shapes = [("__top__", []), ("tiers", ["frontend"]), ("ignore_globs", None),
              ("modules", None), ("stacks", "ts-fastify"), ("roles", None), ("extra_entries", {})]
    bad_cfg = {}
    BARE = (AttributeError, TypeError, ValueError, IndexError, KeyError)

    def run_cfg(argv):              # 修之前：这些命令碰到坏配置裸崩；崩了就把异常名记下来交给断言
        try:
            return _run(argv, st.d)[0]
        except BARE as e:
            return "!!" + type(e).__name__

    def doc_cfg():
        try:
            return doctor(st.d)[0]
        except BARE as e:
            return [("!!" + type(e).__name__, CONFIG_NAME, "")]
    for i, (key, val) in enumerate(shapes):
        (st.d / CONFIG_NAME).write_text(json.dumps(val if key == "__top__" else dict(good_cfg, **{key: val})), encoding="utf-8")
        bad_cfg[i] = {cmd: run_cfg([cmd]) for cmd in ("entries", "pages", "template", "cards", "render", "stack")}
        bad_cfg[i]["doctor"] = "fail" if any(r[0] == "fail" and r[1] == CONFIG_NAME for r in doc_cfg()) else "quiet"
        bad_cfg[i]["force"] = run_cfg(["stack", "--write", "--force"])
    want_cfg = {i: {"entries": 3, "pages": 3, "template": 3, "cards": 3, "render": 3, "stack": 0, "doctor": "fail", "force": 0}
                for i in range(len(shapes))}
    ok(bad_cfg == want_cfg, "wiki.json 手改坏了：entries / pages / template / cards / render 都是一句话、退出码 3（不裸崩），"
       "体检报失败项，stack --write --force 照常重建（%s）" % {k: v for k, v in bad_cfg.items() if v != want_cfg[k]})
    # 形状坏但 JSON 合法：--force 重建要按原始解析把手维护的键带出来——existing_config 给 {}，照着它保留就静默丢了
    broken_keep = dict(good_cfg, ignore_globs=None,
                       tiers=[{"id": "ui", "match": ["ui/**"]}],
                       roles=[{"id": "ctl", "stack": "ts-fastify", "match": [{"glob": "**/*Controller.ts"}]}],
                       extra_entries=[{"kind": "manual", "glob": "**/legacy/**"}])
    (st.d / CONFIG_NAME).write_text(json.dumps(broken_keep), encoding="utf-8")
    run_cfg(["stack", "--write", "--force"])
    rebuilt = json.loads((st.d / CONFIG_NAME).read_text(encoding="utf-8"))
    ok(rebuilt.get("tiers") == broken_keep["tiers"] and rebuilt.get("roles") == broken_keep["roles"]
       and rebuilt.get("extra_entries") == broken_keep["extra_entries"] and isinstance(rebuilt.get("ignore_globs"), list),
       "stack --write --force：wiki.json 形状坏（ignore_globs: null）时按原始解析保留 tiers / roles / extra_entries——"
       "doctor 推荐的修复命令不能静默丢掉手改的裁决（%s）" % {k: rebuilt.get(k) for k in ("tiers", "roles", "extra_entries")})
    (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")
    from .util import load_config
    lenient = dict(good_cfg, tiers=[{"id": "ui", "display": "界面", "match": "ui/**"}, {"id": "rest", "match": ["*"]}])
    (st.d / CONFIG_NAME).write_text(json.dumps(lenient), encoding="utf-8")
    got_tiers = load_config(st.d)["tiers"]
    (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")
    rc = _run(["stack", "--write", "--force"], st.d)[0]
    kept = json.loads((st.d / CONFIG_NAME).read_text(encoding="utf-8"))
    ok(got_tiers[0]["match"] == ["ui/**"] and got_tiers[1] == {"id": "rest", "match": ["*"]}
       and rc == 0 and kept.get("tiers") == good_cfg.get("tiers") and kept.get("roles") == good_cfg.get("roles")
       and kept.get("extra_entries") == good_cfg.get("extra_entries"),
       "wiki.json: tiers 的 match 写成单个 glob 也认（与 ignore_globs 同一口径）；stack --write --force 对没坏的配置"
       "照常只重建扫出来的几样——手改的键都在（%s）" % sorted(kept))
    no_id = dict(good_cfg, tiers=[{"display": "界面", "match": ["ui/**"]}])       # id 忘写了
    (st.d / CONFIG_NAME).write_text(json.dumps(no_id), encoding="utf-8")
    msg = _err(load_config, st.d)
    (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")
    ok("tiers 第 1 项" in msg,
       "util: tiers 的项缺 id——读配置时一句话拦下；放行的话 tier_of 归兜底的 misc、tier_ids 却算出 None，"
       "入口目录与卡片目录各处对不上（%s）" % msg)
    for bad_tiers, why in (([{"id": "ui", "display": "界面", "paths": ["ui/**"]}], "match 写成了 paths"),
                           ([{"id": "ui", "display": "界面", "match": []}], "match 是空列表")):
        (st.d / CONFIG_NAME).write_text(json.dumps(dict(good_cfg, tiers=bad_tiers)), encoding="utf-8")
        msg = _err(load_config, st.d)
        ok("tiers 第 1 项" in msg and "match" in msg,
           "util: tiers 的%s——读配置时一句话拦下；放行的话这一档永远匹配不上，入口静默全归兜底档（%s）"
           % (why, msg))
    for bad_si, why in (("**/gen/**", "写成了单个字符串"), ({"glob": "**/gen/**"}, "写成了对象")):
        (st.d / CONFIG_NAME).write_text(json.dumps(dict(good_cfg, suspect_ignore=bad_si)), encoding="utf-8")
        msg = _err(load_config, st.d)
        ok("suspect_ignore" in msg,
           "util: suspect_ignore 的%s——读配置时一句话拦下；放行的话字符串被逐字符迭代，"
           "路径里没有 / 的疑似文件全被「确认忽略」（%s）" % (why, msg))
    (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")


class _with_nodes(object):
    """给真索引补几个手写节点：只经过 by_file 读节点的调用方看得到。"""

    def __init__(self, graph, extra):
        self.graph, self.by_file = graph, dict(graph.by_file)
        for n in extra:
            self.by_file.setdefault(n.path, []).append(n)

    def __getattr__(self, name):
        return getattr(self.graph, name)


def _repo_template_edges(ok, st):
    """template 的几处边角：盘上不在清单里的模板点名、先删后写、删不掉给一句话、模板目录是符号链接、模块路径带尾斜杠、
    补注只有标题、控制台与 README 说同一套数、超过读入上限的文件。每一段跑完都把盘上的东西复原。"""
    base, mf = st.d / TEMPLATE_DIR, st.d / (TEMPLATE_DIR + "/manifest.json")
    cfg_text, notes_bytes = (st.d / CONFIG_NAME).read_text(encoding="utf-8"), (st.d / NOTES_NAME).read_bytes()
    # ---- 盘上有、清单没列的模板：对不了账，也不会被自动清（删除只认清单列了的）——清单读不了、被手改过都要点名
    orphan = base / "roles/legacy/Old.java.tmpl"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_text("// 旧产物\n", encoding="utf-8")
    rc, buf = _run(["template"], st.d)
    mf.write_text('{"files": [', encoding="utf-8")
    rc2, buf2 = _run(["template", "--write"], st.d)
    ok(rc == 0 and "roles/legacy/Old.java.tmpl" in buf and "不在清单里" in buf and rc2 == 0 and orphan.exists()
       and "不在清单里" in buf2 and "不在清单里" in (base / "README.md").read_text(encoding="utf-8"),
       "template: 盘上有、清单没列的模板（清单读不了或被手改过）点名——对不了账也不会被自动清，原来一声不吭地留一辈子"
       "（rc=%s / %s）" % (rc, rc2))
    shutil.rmtree(str(orphan.parent))
    _run(["template", "--write"], st.d)
    # ---- 先删后写；删不掉给一句话。清单是过期产物的唯一记录：先写新清单再删，中间一断旧清单就没了
    if _NON_ROOT:              # root 不受权限位约束，「删不掉」造不出来
        locked = base / "roles/locked"
        locked.mkdir(parents=True)
        (locked / "X.java.tmpl").write_text("// 旧产物\n", encoding="utf-8")
        doc = json.loads(mf.read_text(encoding="utf-8"))
        doc["files"].append(TEMPLATE_DIR + "/roles/locked/X.java.tmpl")
        mf.write_text(stable_json(doc), encoding="utf-8")
        mf_bytes, ctl = mf.read_bytes(), base / "roles/svc/controller.java.tmpl"
        (st.d / NOTES_NAME).write_text("# 补注\n\n## 生效区\n\n### svc::controller\n- 什么时候用：这一轮本该重写模板\n",
                                       encoding="utf-8")
        locked.chmod(0o555)
        try:
            try:
                rc, buf = _run(["template", "--write"], st.d)
            except OSError as e:          # 修之前：OSError 裸着冒出 main
                rc, buf = "!!" + type(e).__name__, str(e)
            intact = "这一轮本该重写模板" not in ctl.read_text(encoding="utf-8") and mf.read_bytes() == mf_bytes
        finally:
            locked.chmod(0o755)
        ok(rc == 3 and "删不掉" in buf and intact,
           "template --write: 过期产物删不掉——一句话、退出码 3，且因为先删后写，一个产物都没动（修之前写完才裸栈崩，"
           "汇总行不出）（rc=%s）" % rc)
        (locked / "X.java.tmpl").unlink()
        locked.rmdir()
        (st.d / NOTES_NAME).write_bytes(notes_bytes)
        _run(["template", "--write"], st.d)
    # ---- 模板目录是指向仓库外的符号链接（monorepo 把 knowledge/ 软链到共享目录）：照常落盘（entries / pages / cards 都能），
    #      越界守卫两边都按解析后的路径比
    outside = Path(tempfile.mkdtemp(prefix="kw-selftest-tpl-"))
    real = outside / "template"
    shutil.move(str(base), str(real))
    base.symlink_to(real, target_is_directory=True)
    try:
        rc, buf = _run(["template", "--write"], st.d)
        linked = rc == 0 and (real / "roles/svc/controller.java.tmpl").is_file()
    finally:
        base.unlink()
        shutil.move(str(real), str(base))
        shutil.rmtree(str(outside), ignore_errors=True)
    ok(linked, "template --write: knowledge/template 是符号链接时照常落盘——越界守卫拿解析后的目标比没解析的仓库根，"
               "链接布局下一条模板都写不出来（rc=%s %s）" % (rc, buf.strip()[-60:]))
    # ---- wiki.json 的模块路径手写成 "svc/" 或 ""：读配置时归一，不然模块相对路径按「长度 + 1」切就烂了
    from .util import load_config
    doc = json.loads(cfg_text)
    (st.d / CONFIG_NAME).write_text(json.dumps(dict(doc, modules=[
        dict(m, path=m["path"] + "/") if isinstance(m, dict) and m.get("path", ".") != "." else m for m in doc["modules"]]
        + [{"path": ""}, "svc/"])), encoding="utf-8")
    try:
        got_paths = [m["path"] if isinstance(m, dict) else m for m in load_config(st.d)["modules"]]
    except (AttributeError, KeyError, TypeError) as e:      # 修之前：字符串的模块没有 path 可取
        got_paths = ["!!" + type(e).__name__]
    rc, buf = _run(["template", "--write"], st.d)
    rd, paths = (base / "README.md").read_text(encoding="utf-8"), json.loads(mf.read_text(encoding="utf-8"))["files"]
    (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")
    _run(["template", "--write"], st.d)
    ok(got_paths[-2:] == [".", "svc"] and rc == 0 and "| svc | Controller | 1 |" in rd
       and TEMPLATE_DIR + "/roles/svc/controller.java.tmpl" in paths and not any("//" in p for p in paths),
       "util / template: wiki.json 的模块路径写成 \"svc/\" 或 \"\"——读配置时归一成 svc / .；不归一的话模板路径带双斜杠、"
       "模块相对路径切烂（%s；rc=%s）" % (got_paths[-2:], rc))
    # ---- 补注只有标题、没有正文：不算一条。四个数勾稽：角色级 + 符号级 + 对不上符号 = 生效区里有正文的键数
    (st.d / NOTES_NAME).write_text(
        "# 补注\n\n## 生效区\n\n### svc::controller\n- 什么时候用：有正文\n\n### svc::config\n\n"
        "### nope/X.java::y\n- 对不上符号\n\n### svc::ghost\n\n## 草稿区\n\n### svc::service\n- 草稿\n", encoding="utf-8")
    rc, buf = _run(["template", "--write"], st.d)
    rd = (base / "README.md").read_text(encoding="utf-8")
    (st.d / NOTES_NAME).write_bytes(notes_bytes)
    _run(["template", "--write"], st.d)
    said = "补注：角色级 1 条，符号级 0 条，草稿区待审 1 条，对不上符号 1 条。"
    ok(rc == 0 and said in buf and said in rd and "`nope/X.java::y`" in rd and "svc::ghost" not in rd + buf
       and "`svc::config`" in rd.split("## 还没有说明的角色模板", 1)[1],
       "template: 只有标题没有正文的补注键不算一条（原来统计里算「有」、TODO 里算「没有」，还让人去写这个已经写了的键）；"
       "符号级只数用上了的，四个数对得上账；控制台与 README 说同一句话")
    # ---- 同类的文件超过读入上限（4MB）：后半截的节点不是「索引过期」，sync 治不了——单列，别开错药方
    big = "svc/src/main/java/demo/api/Huge.java"
    (st.d / big).write_text("package demo.api;\n@Service\npublic class Huge {\n" + ("// " + "x" * 1100 + "\n") * 4000
                            + "    void late() {\n    }\n}\n", encoding="utf-8")
    late = N()
    late.id, late.kind, late.name, late.path, late.qn = "id:huge:late", "method", "late", big, "Huge::late"
    late.lang, late.sig, late.doc, late.deco, late.start, late.end = "", "void ()", "", [], 4004, 4005
    cfg, groups = json.loads(cfg_text), json.loads((st.d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
    files, _ = repo_files(st.root)
    LINE_CACHE.clear()
    with contextlib.redirect_stderr(io.StringIO()):        # read_text 的截断提醒照常出，只是不刷进自检的输出
        _, s_big = build_template(st.root, files + [big], cfg, _with_nodes(open_graph(st.root), [late]), groups,
                                  load_registry(st.ids))
    (st.d / big).unlink()
    LINE_CACHE.clear()
    ok(s_big.get("oversize") == [big] and not any(k.endswith("(%s)" % big) for k in s_big["stale"])
       and "超过读入上限" in template_readme(s_big),
       "template: 文件超过读入上限时后半截的节点单列「超过读入上限」——不说成索引过期、让人白跑 codegraph sync（%s / %s）"
       % (s_big.get("oversize"), [k for k in s_big["stale"] if big in k]))


# _t_repo 的各段，按先后跑
_REPO_PLAIN = (_repo_files, _repo_stack, _repo_stack2, _repo_stack_more, _repo_prefix, _repo_config, _repo_entries_regex)
_REPO_INDEXED = (_repo_locked, _repo_entries, _repo_pages, _repo_template, _repo_write, _repo_wiring, _repo_owned, _repo_boot, _repo_stale,
                 _repo_links_drift, _repo_cards, _repo_card_lifecycle, _repo_stale_index, _repo_bad_index, _repo_bad_config,
                 _repo_template_edges)


def _safe(ok, step, *a):
    """跑一步自检。它自己崩了（多半是 ok(...) 的实参在取值时抛了）就记一条失败——后面的用例照跑，汇总行照出。"""
    try:
        step(ok, *a)
    except Exception as e:
        LINE_CACHE.clear()            # 崩在哪一步说不准：行缓存里可能留着改过的文件的旧行
        at = traceback.extract_tb(e.__traceback__)[-1]
        ok(False, "%s：自检自己崩了：%s:%d %s: %s（这一步后面的用例没跑）"
           % (getattr(step, "__name__", "selftest"), Path(at.filename).name, at.lineno, type(e).__name__, e))


def _t_harness(ok):
    """自检自己的兜底：半路抛异常的用例只记一条失败，不带崩调用它的人。"""
    def boom(_):
        raise RuntimeError("模拟：用例半路崩了")
    got = []
    _safe(lambda cond, name: got.append(cond), boom)
    ok(got == [False], "harness: 用例自己崩了只记一条失败，后面的照跑")


def cmd_selftest(args):
    n = [0, 0]

    def ok(cond, name):
        n[0 if cond else 1] += 1
        print("  %s %s" % ("✓" if cond else "✗", name))

    def group(title, *steps):              # 同一个标题下的几组依次跑：哪一组崩了只丢它后面的用例
        print(title)
        for step in steps:
            _safe(ok, step)

    group("声明登记（手写节点范围，不依赖索引）", _t_decl)
    group("路由表（按文本读，不依赖索引）", _t_routes)
    group("证据、登记表与定目标（不依赖夹具仓与索引）", _t_evidence, _t_registry, _t_resolve)
    group("角色（手写的文件与节点，不依赖索引）", _t_roles)
    group("调用边的可信度（手搭的最小索引库，不依赖 codegraph）", _t_calls)
    indexed = has_tool("codegraph")
    print("夹具仓（%s索引）" % ("带" if indexed else "不带"))
    _safe(ok, _t_repo, indexed)
    group("自检自己的兜底", _t_harness)
    print("自检：%d 通过，%d 失败。" % (n[0], n[1]))
    return 1 if n[1] else 0
