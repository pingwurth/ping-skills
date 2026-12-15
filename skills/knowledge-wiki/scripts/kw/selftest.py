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
from .cards import (ID_RE, by_route, check_registry, entry_index, index_page, index_stale, missing_page, propose_registry, propose_rows,
                    ref_of, registry_impact, resolve_ref, stable_ref, write_index)
from .cli import main
from .brief import known_tags, upstream
from .codegraph import Graph, N, annotated_nodes, decorates_of, open_graph
from .doctor import check_links, doctor, has_tool, written_by
from .entries import (_abstract_member, _assign_pages, _extras, _is_feign, chain_moves, diff_entries, explain_gone, feign_triggers,
                       indexer_skipped, moved_pages, scan_entries)
from .evidence import (SECTIONS, TAG_NOTE, apply_drift, card_index, evidence_of, find_window, front_id, front_tags, heal_labels, inspect,
                       load_evidence, dead_page_links, lost_sections, parse_refs, range_hash, stray_cards, tags_problem, text_hash, _outside,
                       RELINK_NOTE, relink_pages)
from .findings import HEAD, PENDING, _cells, open_section, pending_findings
from . import findings as findings_mod
from .fixtures import FIXTURE, GO_SAMPLE, JAVA_SAMPLE, PY_SAMPLE, ROUTE_SAMPLE, RUST_SAMPLE, TS_SAMPLE, VUE_OPTIONS_SAMPLE, VUE_SAMPLE
from .routes import _strip_json, pages_json, resolve_import, route_table, tokens
from .resolve import LISTED, id_hint, report, resolve, shown, skip_map
from .roles import (_fits, _ret_type, _role, _share, _sig_parts, _split_params, _type_key, assign_roles, load_roles, marks_of,
                    pick_representative, record_decls, rel_dir, rel_path, role_facts, stack_exts, type_decls)
from .scan import code_chars
from .skeleton import TOP_N, _rust_test_modules, decl_text, file_decls, parse_notes, role_decls
from .stacks import detect_modules, detect_stacks, load_registry, top_join
from .stale import changed_since, openwiki_stale, untracked_files
from .template import SKEL_SUFFIX, build_template, manual_templates, template_readme, unroled_rows
from .util import (AGENTS_END, AGENTS_START, CARDS_NAME, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, EVIDENCE_NAME,
                   FINDINGS_NAME, GROUP_SHAPE, INDEX_NAME, IndexUnavailable, KW_HOME, KW_VERSION, LINE_CACHE, MISSING_NAME, NOTES_NAME, READ_CAP, TEMPLATE_DIR,
                   agents_pointer,
                   call_depth, detect_host, eol_of, entry_groups, gitignored, lang_of, matches, md_path, module_of, repo_files, read_exact, run, stable_json,
                   write_if_changed, KwError, bare_line, TEST_CASE_GLOBS, TEST_GLOBS, walk_tree,)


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
    n.id, n.kind, n.name, n.path = "id:%s:%s:%s" % (
        path, name, start_re), kind, name, path
    n.qn, n.lang, n.sig, n.doc, n.deco = qn or name, "", "", doc, []
    n.start, n.end = _rng(lines, start_re, end_re)
    return n


def _node(path, kind, name, start, end, sig="", deco=None):
    """手写一个行范围直接给定的节点：注解处理器生成的成员（只占一行）、索引过期的节点，这类 _fn 的正则定位写不出来。"""
    n = N()
    n.id, n.kind, n.name, n.path = "id:%s:%s:%d" % (
        path, name, start), kind, name, path
    n.qn, n.lang, n.doc, n.deco = name, lang_of(path) or "", "", deco or []
    n.start, n.end, n.sig = start, end, sig
    return n


def _reg(sample, path, lang, specs, notes=None, score=None):
    """把样例文本塞进行缓存，按 specs 造手写的节点，跑 file_decls + role_decls，再清掉。不碰磁盘上的索引。

    specs：[(节点种类, 名字, 起始行正则, 结束行正则)]。
    → (正文, {类别: (登记数, 候选数)}, 用上了的补注键, 候选 [(节点, 类别, 写法键, 是否嵌在函数里)], 注解处理器生成的成员数, 各节点, 各行)
    """
    lines = sample.split("\n")
    nodes = [_fn(path, kind, name, lines, s, e) for kind, name, s, e in specs]
    LINE_CACHE[(".", path, None)] = lines         # 键带仓库根（file_lines 的规矩）
    g = _FakeGraph(nodes)
    try:
        decls, generated = file_decls(".", path, g, lang)
        body, used, kept = role_decls(lines, decls, lang, g, notes or {}, score or {},
                                      path.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        return "\n".join(body).lstrip("\n"), kept, used, decls, generated, nodes, lines
    finally:
        LINE_CACHE.pop((".", path, None), None)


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
              ("function", "c", r"async function c", r"BIZ }$"), ("function",
                                                                  "d", r"export async function d", r"BIZ }$"),
              ("function", "e", r"export function e", r"BIZ }$"), ("function", "f", r"export const f", r"BIZ }$")]
RANK = "\n".join(["function a() { BIZ }", "export function b() { BIZ }", "async function c() { BIZ }",
                  "export async function d() { BIZ }", "export function e() { BIZ }", "export const f = () => { BIZ }"])

# 非 root：只有这时「权限 000」才真读不了（root 不受权限位约束；Windows 上没有 geteuid，也不算）
_NON_ROOT = getattr(os, "geteuid", lambda: 0)() != 0


def _t_decl(ok):
    # ---- Java：注解保留、字面量与参数表换占位符；与文件同名的类用 $NAME$；嵌套类型、无函数体的方法照样登记
    specs = [("class", "WebConfig", r"public class WebConfig", r"^\}$"),
             ("field", "KEEP_CONST",
              r"private static final String KEEP_CONST", r"KEEP_CONST"),
             ("method", "ping", r"@GetMapping", r"^    \}$"),
             ("method", "plain", r"void plain", r"void plain"),
             ("class", "Base", r"abstract static class Base", r"^    \}$"),
             ("method", "noop", r"abstract void noop", r"noop")]
    p = "d/WebConfig.java"
    text, kept, _, decls, _, (cls, konst, ping, plain, base, noop), lines = _reg(
        JAVA_SAMPLE, p, "java", specs)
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
    ok(_reg(JAVA_SAMPLE, p, "java", specs)[
       0] == text, "determinism: 同样输入两遍输出一致")
    notes = {cls.key: ["- 如何用：只在装配时调用"]}
    text2, _, used, _, _, _, _ = _reg(
        JAVA_SAMPLE, p, "java", specs, notes=notes)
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
    ghost = _fn(p, "method", "ghost", lines,
                r"public class WebConfig", r"^\}$")
    ghost.start, ghost.end = 10 ** 6, 10 ** 6 + 3
    anon = _fn(p, "class", "<TypeReference$anon@24>",
               lines, r"public class WebConfig", r"^\}$")
    LINE_CACHE[(".", p, None)] = lines
    try:
        ds, generated = file_decls(".", p, _FakeGraph(
            [cls, ping, ghost, anon]), "java")
    finally:
        LINE_CACHE.pop((".", p, None), None)
    ok([n.name for n, _, _, _ in ds] == ["WebConfig", "ping"] and decl_text(lines, ghost, "java", "WebConfig") is None,
       "索引过期（行范围伸到文件外面）的节点、名字不是普通标识符的（匿名类）不登记，也不崩")
    lombok = "package demo;\n\n/** 配置。 */\n@Data\npublic class DemoProperties {\n    /** 是否开启。 */\n    private Boolean enable = true;\n}\n"
    text, _, _, _, generated, _, _ = _reg(lombok, "d/DemoProperties.java", "java", [
        ("class", "DemoProperties", r"public class DemoProperties", r"^\}$"),
        ("method", "equals", r"public class DemoProperties",
         r"public class DemoProperties"),
        ("method", "getEnable", r"private Boolean enable", r"private Boolean enable"),
        ("field", "enable", r"private Boolean enable", r"private Boolean enable")])
    ok(generated == 2 and "private Boolean $FIELD_NAME$ = $VALUE$;" in text and "public class $NAME$ {\n    $END$\n}" in text,
       "java: Lombok 生成的 equals / getter 没有源码，不登记、单独计数；同一行上的字段与类照样登记")
    # 真实仓库里的两种形态：声明行尾跟着一句注释（注解行不能丢、分号不能丢）；显式类型实参的调用 MapUtil.<String, DbType>builder()
    # 跨行（里面的逗号不是声明的分隔）；同行带 Lombok getter 的字段初始化里有括号时，字段不能被当成「嵌在函数里」丢掉
    jc = ["@Getter",
          "private final Map<Long, Dept> cache = new ConcurrentHashMap<>(16); // 按部门缓存", ""]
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
        ("class", "Demo", r"public class Demo", r"^\}$"), ("field",
                                                           "cache", r"@Getter private final", r"\(16\);"),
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
    text, kept, _, _, _, (kc, routes, helper, arrow, shape), lines = _reg(
        TS_SAMPLE, p, "ts", specs)
    ok(not re.search(r"BIZ_|KEEP_CONST|WIRING|/ping|FastifyPluginCallback|Row", text),
       "ts: 回调体、装配语句、表达式体、路由字符串、第三方的类型名都不进模板")
    ok("export const $METHOD_NAME$: $TYPE$ = ($PARAMS$) => {\n  $END$\n}" in text,
       "ts: 块体箭头函数——参数表是 => 前那一组括号")
    ok(decl_text(lines, arrow, "ts", "routes") == "export const $METHOD_NAME$ = ($PARAMS$) => $END$;",
       "ts: 表达式体的箭头函数：=> 表达式 换成 => $END$")
    ok("export function $METHOD_NAME$($PARAMS$): string {" in text and "interface $TYPE_NAME$ {\n  $END$\n}" in text
       and "export const $FIELD_NAME$ = $VALUE$;" in text, "ts: 具名函数留返回类型；接口登记到 { 为止；常量的初值换 $VALUE$")
    ok(kept["func"] == (2, 3),
       "ts: 两种块体箭头常量是同一种写法（export const … => {），只留一条（%s）" % (kept,))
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
    got = [decl_text(ol, one(ol, "property", nm), "ts", "p")
           for nm in ("onChange", "id", "a", "b")]
    ok(got == ["$FIELD_NAME$: ($PARAMS$) => void;", "readonly $FIELD_NAME$: string;", "$FIELD_NAME$: string;", "$FIELD_NAME$: number;"],
       "单行的类型体：成员只取自己那一段，不带上后面的兄弟成员与 }（%s）" % got)
    fl = ["interface X { foo(a: string): void; bar(): number }",
          "class Svc { ping(name: string) { BIZ } }"]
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
    jf = ["public class C {", "    private int x, y;",
          "    static final String A = \"SECRET_A\", B = \"SECRET_B\";", "}"]
    got = [decl_text(jf, one(jf, "field", nm, "d/C.java"), "java", "C")
           for nm in ("x", "y", "A", "B")]
    ok(got == ["private int $FIELD_NAME$;", "private int $FIELD_NAME$;", "static final String $FIELD_NAME$ = $VALUE$;", "$FIELD_NAME$ = $VALUE$;"],
       "review-fix-1215b: 同一行几个字段各记各的，不带上兄弟字段的名字；共享的类型前缀补上（y 不再是光杆 $FIELD_NAME$;）；"
       "兄弟带初始化器时前缀剥不净就不补（%s）" % got)
    je = ["public enum Kind { A, B, C }"]
    got = [decl_text(je, one(je, "constant", nm, "d/Kind.java"),
                     "java", "Kind") for nm in "ABC"]
    ok(got == ["$FIELD_NAME$"] * 3, "java: 单行枚举体里的常量各记各的（%s）" % got)
    tj = ["const routes = { a: 1, b: 2 };"]
    got = [decl_text(tj, one(tj, "property", nm), "ts", "tj") for nm in "ab"]
    ok(got == ["$FIELD_NAME$: $VALUE$;", "$FIELD_NAME$: $VALUE$;"] and decl_text(tj, one(tj, "constant", "routes"), "ts", "tj")
       == "const $FIELD_NAME$ = $VALUE$;", "ts: 对象字面量里的属性各记各的，外层的常量不受影响（%s）" % got)
    jl = ["class Ok { void a() { return A; } static int b() { return B; } }"]
    got = [decl_text(jl, one(jl, "method", nm, "d/Ok.java"),
                     "java", "Ok") for nm in "ab"]
    ok(got == ["void $METHOD_NAME$() { $END$ }", "static int $METHOD_NAME$() { $END$ }"],
       "java: 单行类体里几个带体方法各记各的——前一个不把兄弟的真实源码带进模板（%s）" % got)
    al = ["public class Flags {", "    @Config",
          "    private int timeout, retries;", "}"]
    got = [decl_text(al, _fn("d/Flags.java", "field", nm, al, r"private int", r"\b%s\b" % nm), "java", "Flags")
           for nm in ("timeout", "retries")]
    ok(got == ["@Config\nprivate int $FIELD_NAME$;", "@Config\nprivate int $FIELD_NAME$;"],
       "java: 同一行几个字段截段时，声明上方的注解行不丢，共享类型前缀也在（%s）" % got)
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
    got = [decl_text(k4, one(k4, "class", nm, "d/Page.kt"), "kotlin", "Page")
           for nm in ("Page", "Service", "Derived", "Generic")]
    ok(got[:2] == ["data class $NAME$<T>($PARAMS$)", "class $TYPE_NAME$ @Inject constructor($PARAMS$) { $END$ }"]
       and got[2].startswith("class $TYPE_NAME$($PARAMS$) : $TYPE$(") and got[3] == "class $TYPE_NAME$<T> : $TYPE$<T>() {\n    $END$\n}",
       "kotlin: 泛型类、带注解的主构造的参数表换 $PARAMS$（真实参数名不进模板）；父类的调用括号不换（%s）" % got)
    jr = ["package demo;", "",
          "public record Box<T extends Comparable<T>>(T value, int size) { public int doubled() { return BIZ } }"]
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

    # ---- 泛型深度没进门 / -> 提前关掉泛型计数 / 三引号 / 反引号名字 / 箭头函数的对象字面量 / 带体的枚举常量 /
    #      record 成员的补注 / parse_notes 的正文行（2026-12-02 审查回修，先红后绿）
    rg = ["pub fn map<T, F: FnOnce(T) -> U>(f: F, xs: Vec<T>) -> Vec<U> { BIZ }",
          "pub fn run<F: FnMut(T) -> U, T, U>(f: F, x: T) -> U { BIZ }"]
    got = [decl_text(rg, one(rg, "function", nm, "d/m.rs"), "rust", "m")
           for nm in ("map", "run")]
    ok(got == ["pub fn $METHOD_NAME$<T, F: FnOnce(T) -> U>($PARAMS$) -> Vec<U> { $END$ }",
               "pub fn $METHOD_NAME$<F: FnMut(T) -> U, T, U>($PARAMS$) -> U { $END$ }"],
       "rust: 泛型上界里的括号组不是参数表、-> 不提前关掉泛型计数——真实参数名不进模板、声明不截断（%s）" % got)
    kg = [
        "class Foo<T : () -> Unit, R>(val x: T) { BIZ }", "class Bar<T>(val y: T) { BIZ }"]
    got = [decl_text(kg, one(kg, "class", nm, "d/F.kt"), "kotlin", "F")
           for nm in ("Foo", "Bar")]
    ok(got == ["class $TYPE_NAME$<T : () -> Unit, R>($PARAMS$) { $END$ }", "class $TYPE_NAME$<T>($PARAMS$) { $END$ }"],
       "kotlin: 泛型里函数类型的 -> 不关掉泛型计数，主构造的参数表照常换 $PARAMS$、声明不截断（%s）" % got)
    ktq = ["@Query(\"\"\"SELECT * FROM t WHERE n = \"x\" AND f(y) = 1\"\"\")",
           "fun findByName(n: String): List<Row> { BIZ }"]
    ok(decl_text(ktq, _fn("d/Q.kt", "method", "findByName", ktq, r"^fun ", r"BIZ }"), "kotlin", "Q")
       == "@Query(\"$VALUE$\")\nfun $METHOD_NAME$($PARAMS$): List<$TYPE$> { $END$ }",
       "kotlin: 三引号原始串整段是一条字符串（与 code_chars 同口径），注解里的引号不再搅乱记号流")
    a1 = ["export const makeStyle = () => ({ color: \"red\", size: 42 });"]
    a2 = ["export const makeStyle = () => ({", "  color: \"red\"", "});"]
    ok(decl_text(a1, one(a1, "function", "makeStyle"), "ts", "a") == "export const $METHOD_NAME$ = () => ({ $END$ })"
       and decl_text(a2, _fn("d/p.tsx", "function", "makeStyle", a2, r"export const makeStyle", r"\}\);$"), "ts", "a")
       == "export const $METHOD_NAME$ = () => ({\n  $END$\n})",
       "ts: 返回对象字面量的箭头函数 () => ({…})——包着对象的那对括号要补在 } 之后（%s）"
       % decl_text(a1, one(a1, "function", "makeStyle"), "ts", "a"))
    ec = ["public enum Kind {", "    PLUS {",
          "        int apply(int x) { return x + 1; }", "    },", "}"]
    ok(decl_text(ec, _fn("d/Kind.java", "constant", "PLUS", ec, r"\bPLUS \{", r"^\s*\},$"), "java", "Kind")
       == "$FIELD_NAME$ {\n    $END$\n},",
       "java: 带类体的枚举常量只登记到 { 为止，常量体里的方法头不进模板")
    rtext, _, used, _, _, _, _ = _reg("public record Box(int v) {\n    int doubled() { return BIZ }\n}\n", "d/Box.java", "java",
                                      [("method", "doubled", r"int doubled", r"BIZ \}")],
                                      notes={"d/Box.java::Box": ["- 如何用：只在装配时调用"]})
    ok(used == {"d/Box.java::Box"} and rtext.count("// [补注]（d/Box.java::Box）") == 2,
       "补注：写 record 键上的补注对 record 里的成员也生效（record 节点不在索引里，按登记出来的类体范围兜底）")
    na, nd = parse_notes("## 生效区\n\n### d/P.kt::bar\n说明第一行\n# 开头的说明行\n## 误粘贴的标题\nbar 的后半段\n\n"
                         "## 草稿区\n\n### d/Q.kt::qux\n草稿正文\n")
    ok(na == {"d/P.kt::bar": ["说明第一行", "# 开头的说明行", "## 误粘贴的标题", "bar 的后半段"]}
       and nd == {"d/Q.kt::qux": ["草稿正文"]},
       "parse_notes: 正文里 # / ## 开头的行照常收进条目——只有空行（或紧跟标题）之后的才是节头；条目头不空行也认，见 _t_recheck_fix（%s / %s）" % (na, nd))
    fence = chr(96) * 3
    fa, fd = parse_notes("## 生效区\n\n### d/P.ts::foo\n说明\n\n" + fence + "\n### d/Q.ts::bar\n围栏示例里的条目头\n" + fence + "\n\n## 草稿区\n\n### d/R.ts::baz\n草稿\n")
    ok(list(fa) == ["d/P.ts::foo"] and list(fd) == ["d/R.ts::baz"] and "围栏示例里的条目头" in fa["d/P.ts::foo"]
       and "d/Q.ts::bar" not in fa and "d/Q.ts::bar" not in fd,
       "review-fix-1216: parse_notes 围栏里贴的骨架示例不是键——里面的 ### 条目头不登记，整段算当前补注的正文（%s / %s）" % (list(fa), list(fd)))
    kb = "fun `enter-quit`() { BIZ }"
    kbtext, _, _, kbds, _, _, _ = _reg(
        kb + "\n", "d/K.kt", "kotlin", [("function", "`enter-quit`", r"fun `enter", r"BIZ }")])
    ok([n.name for n, _, _, _ in kbds] == ["`enter-quit`"] and "fun $METHOD_NAME$() { $END$ }" in kbtext,
       "kotlin: 反引号名字（`enter-quit`）整条登记得出来，不静默丢（%s）" % [n.name for n, _, _, _ in kbds])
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
    text, kept, _, ds, _, (a, b, c, d, e, f), _ = _reg(
        RANK, "d/rank.ts", "ts", RANK_SPECS)
    got = [l for l in text.split("\n") if "$METHOD_NAME$" in l]
    ok(kept["func"] == (3, 6) and got == ["export function $METHOD_NAME$() { $END$ }", "export async function $METHOD_NAME$() { $END$ }",
                                          "export const $METHOD_NAME$ = () => { $END$ }"],
       "top 3：导出的在前，再按源码顺序；写法相同的（b 与 e）只留一条；不导出的（a、c）排不进前三（%s）" % got)
    key_of = {n.name: k for n, _, k, _ in ds}
    text2, kept2, _, _, _, _, _ = _reg(
        RANK, "d/rank.ts", "ts", RANK_SPECS, score={key_of["a"]: 9})
    got2 = [l for l in text2.split("\n") if "$METHOD_NAME$" in l]
    ok(kept2["func"][0] == 3 and got2[0] == "function $METHOD_NAME$() { $END$ }" and got2[1] == "export function $METHOD_NAME$() { $END$ }",
       "top 3：同类文件里出现得多的写法排前面，盖过「导出的在前」（%s）" % got2)
    ok(key_of["b"] == key_of["e"] and key_of["a"] != key_of["c"] and key_of["b"] != key_of["f"] and key_of["a"][4] is False and key_of["b"][4] is True,
       "写法键：注解、修饰词、可见性都相同才是同一种；export、async 算修饰词，导出与否也算")
    text3, _, used, _, _, _, _ = _reg(
        RANK, "d/rank.ts", "ts", RANK_SPECS, notes={a.key: ["- 什么时候用：内部函数"], b.key: ["- 什么时候用：对外接口"]})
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
    ok(not re.search(r"BIZ_|healthz|items|Handler", text),
       "go: 匿名函数体、路由字符串、结构体的成员都不进模板")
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
    ok(not re.search(r"BIZ_|pong|KEEP_CONST|/ping", text),
       "py: 函数体、docstring、路由字符串都不进模板")
    ok('@router.get("$VALUE$")\nasync def $METHOD_NAME$($PARAMS$) -> dict:\n    $END$' in text,
       "py: 装饰器保留、路径换 $VALUE$、头到冒号为止")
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
    ok("}" in "".join(c for _, _, c in code_chars(["{ x = 1 // 2 }"], 0, 0, "python"))
       and "}" not in "".join(c for _, _, c in code_chars(["{ x = 1 // 2 }"], 0, 0, "ts")),
       "code_chars: Python 模式下 // 不截断这一行，别的语言照旧")

    # ---- Rust
    p = "d/commands.rs"
    text, kept, _, _, _, (getn, items, cfg, tfn), _ = _reg(RUST_SAMPLE, p, "rust", [
        ("function", "get_items", r"pub fn get_items", r"^\}$"),
        ("function", "items", r"^fn items", r"^fn items"),
        ("struct", "Config", r"^struct Config", r"^\}$"),
        ("function", "t_get_items", r"fn t_get_items", r"fn t_get_items")])
    ok(not re.search(
        r"BIZ_|AppState|#\[test\]", text), "rust: 函数体与内联测试模块都不进模板")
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
    ok(not re.search(r"BIZ|MyError|model|camelCase|domain", text),
       "rust: 限定名里的模块名、类型别名的右值、属性里的字面量都不进模板")
    ok("#[derive(Debug, Clone)]\n#[serde(rename_all = \"$VALUE$\")]\npub struct $TYPE_NAME$ {" in text
       and "pub type $TYPE_NAME$<T> = $END$;" in text, "rust: derive 的 trait 原样保留；serde 的参数换 $VALUE$；类型别名登记到 = 为止")
    ok("$FIELD_NAME$: $TYPE$<&'a str, $TYPE$>," in text and "pub const $FIELD_NAME$: usize = $VALUE$;" in text
       and "$TYPE$<Vec<$TYPE$>> where 'a: 'static { $END$ }" in text, "rust: 结构体字段算变量；生命周期不是字符串；限定名整段算一个类型")
    rt = ["pub fn items() -> Vec<String> { BIZ_ITEMS }",
          "#[cfg(test)] mod tests { #[test] fn ping_works() { assert!(true) } }"]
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
    ok(not re.search(r"BIZ|OrderRepo|\bOrder\b", text),
       "kotlin: 表达式体、主构造的属性名、扩展函数的接收者类型都不进模板")
    ok("@Service\nclass $NAME$($PARAMS$) : $TYPE$() {" in text,
       "kotlin: 主构造的参数表换 $PARAMS$，父类换 $TYPE$")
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
    text, _, _, _, _, _, _ = _reg(VUE_OPTIONS_SAMPLE, "d/UserList.vue", "vue", [
                                  ("method", "query", r"query\(\) \{", r"^  \},$")])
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
    # tsconfig 是别人维护的文件：常见到 compilerOptions、paths 写成 null 的空壳
    with _tmp("kw-selftest-alias-") as alias_home:
        (alias_home /
         "tsconfig.json").write_text('{"compilerOptions": null}', encoding="utf-8")
        (alias_home / "admin").mkdir()
        (alias_home / "admin/jsconfig.json").write_text(
            '{"compilerOptions": {"paths": {"@/*": null, "@lib/*": ["src/lib/*", 7]}}}', encoding="utf-8")
        routes_mod._ALIAS.clear()
        got = safe(_aliases, alias_home, "admin/src/x.ts")
        ok(got == [("@lib/*", ["admin/src/lib/*"])],
           "routes: tsconfig / jsconfig 的 compilerOptions、paths、某条别名写成了 null——不裸崩，坏掉的别名跳过（%s）" % got)
        (alias_home / "admin/deep").mkdir()
        (alias_home / "admin/deep/tsconfig.json").write_text(
            '{"compilerOptions": {"paths": "@/*"}}', encoding="utf-8")
        (alias_home / "admin/deep/jsconfig.json").write_text(
            '{"compilerOptions": "oops"}', encoding="utf-8")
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
    # 工厂与它的依赖都解析到库内文件：前缀只挂工厂的路由文件
    with _tmp("kw-selftest-prefix2-") as pr:
        (pr / "routes").mkdir()
        (pr / "routes/admin.ts").write_text(
            "export const adminRoutes = (d) => (app) => {};\n", encoding="utf-8")
        (pr / "routes/deps.ts").write_text("export const deps = 1;\n", encoding="utf-8")
        (pr / "server.ts").write_text('import { adminRoutes } from "./routes/admin.js";\n'
                                      'import { deps } from "./routes/deps.js";\n'
                                      'app.register(adminRoutes(deps), { prefix: "/v10" });\n', encoding="utf-8")
        got = register_prefixes(
            pr, ["server.ts", "routes/admin.ts", "routes/deps.ts"])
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
    got = parse_refs("[a](src/a.rs#L2-L3) 与 `my dir/b.rs:L4`\n", ".")
    ok(got == [("my dir/b.rs", 4, 4, False), ("src/a.rs", 2, 3, True)],
       "evidence: 证据是四元组（仓库相对路径, 起, 止, 是不是链接）——原来第 4 位还存着一份引用原文，引擎里没有谁读它，"
       "手工构造漂移的地方都得填一个占位空串（%s）" % got)
    ok(parse_refs("见 `src/./a.rs:L1-L1` 与 `src/a.rs:L1`\n", ".") == [("src/a.rs", 1, 1, False)],
       "evidence: 反引号路径先归一再当键——`src/./a.rs:L1-L1` 与 `src/a.rs:L1` 是同一行，以前是两个键、指纹表存两份（%s）"
       % parse_refs("见 `src/./a.rs:L1-L1` 与 `src/a.rs:L1`\n", "."))
    moved = apply_drift(text, [(("src/a.rs", 2, 2, True), 4)], base)
    ok("`src/a.rs:L4`" in moved and "#L4)" in moved and "L2" not in moved and "#L3-L3)" in moved,
       "evidence: 行号漂移时同一行段的链接与反引号两种写法都改到")
    labeled = ("见 [a.rs:L2-L3](src/a.rs#L2-L3) 与 [a.rs:L2](src/a.rs#L2)、[别的说明:L9](src/a.rs#L3-L3)；"
               "[a.rs:L3-L3](src/a.rs#L3-L3) 与 [L3-L3](src/a.rs#L3-L3)")
    got = apply_drift(labeled, [(("src/a.rs", 2, 3, True), 5), (("src/a.rs", 2, 2, True), 7),
                                (("src/a.rs", 3, 3, True), 9)], ".")
    ok("[a.rs:L5-L6](src/a.rs#L5-L6)" in got and "[a.rs:L7](src/a.rs#L7)" in got and "[a.rs:L9](src/a.rs#L9)" in got
       and " [L9](src/a.rs#L9)" in got and "[别的说明:L9](src/a.rs#L9)" in got and "L2" not in got,
       "evidence: 链接文字里照卡片模板重复了一遍行号的（[文件:L起-L止](路径#L起-L止)，或只有行号的 [L起-L止]），漂移时跟锚点一起改；"
       "文字里的行号与这条证据对不上的（引的是别处的行号）不动（%s）" % got)
    cross = "迁移前的写法见 [order.rs:L2-L2](src/a.rs#L2-L2)，迁移后见 [a.rs:L3](src/a.rs#L3)"
    got = apply_drift(
        cross, [(("src/a.rs", 2, 2, True), 8), (("src/a.rs", 3, 3, True), 9)], ".")
    ok(got == "迁移前的写法见 [order.rs:L2-L2](src/a.rs#L8)，迁移后见 [a.rs:L9](src/a.rs#L9)",
       "evidence: 链接文字里的文件名与锚点文件对不上的（[order.rs:L2-L2](src/a.rs#…)，有意的交叉引用）漂移时只改锚点、不动文字——"
       "以前只比行号，引着别的文件同号行段的文字被改成引擎没核实过的行号；与 heal_labels 同一条口径（%s）" % got)
    alike = "对照 [xa.rs:L2-L2](src/a.rs#L2-L2) 与 [UserList.java:L9](pkg/List.java#L10-L10)"
    got = apply_drift(alike, [(("src/a.rs", 2, 2, True), 12)], ".")
    ok(got == "对照 [xa.rs:L2-L2](src/a.rs#L12) 与 [UserList.java:L9](pkg/List.java#L10-L10)" and heal_labels(alike, ".") == (alike, 0)
       and apply_drift("[src/a.rs:L2-L2](src/a.rs#L2-L2)", [(("src/a.rs", 2, 2, True), 12)], ".") == "[src/a.rs:L12](src/a.rs#L12)",
       "evidence: 标签里的文件名要与锚点文件名整个对上才算模板写法——xa.rs 不是 a.rs、UserList.java 不是 List.java，这样的交叉引用不动；"
       "带路径的 [src/a.rs:L2-L2] 照旧对得上（以前只比结尾几个字，xa.rs 撞 a.rs 的被改了行号）")
    ok(heal_labels("见 [src\\a.rs:L2-L3](src/a.rs#L9-L9)", ".") == ("见 [src\\a.rs:L9](src/a.rs#L9-L9)", 1)
       and apply_drift("[src\\a.rs:L2-L3](src/a.rs#L2-L3)", [(("src/a.rs", 2, 3, True), 9)], ".") == "[src\\a.rs:L9-L10](src/a.rs#L9-L10)",
       "evidence: 标签前缀用反斜杠分隔的（[src\\a.rs:L2-L3]，Windows 上手写的）也算模板写法——文件名改成整个对上之后它被当成交叉引用，"
       "锚点改了、标签留着旧行号，heal 也数成 0 处")
    alike2 = "对照 [models/user.rs:L9](src/user.rs#L3-L3) 与 [src/user.rs:L9](src/user.rs#L5-L5) 与 [user.rs:L9](src/user.rs#L7-L7)"
    ok(heal_labels(alike2, ".") == ("对照 [models/user.rs:L9](src/user.rs#L3-L3) 与 [src/user.rs:L5](src/user.rs#L5-L5) 与 [user.rs:L7](src/user.rs#L7-L7)", 2),
       "evidence: 标签里的路径要与锚点在仓库里的路径整个对上才算模板写法——别的目录下同名文件的（[models/user.rs:L9](src/user.rs#…)）是有意的交叉引用，不动；"
       "写文件名、或写全仓库相对路径的才改（以前只比结尾的文件名，models/user.rs 撞 src/user.rs 的被改了行号）")
    healed, n = heal_labels(
        "见 [a.rs:L2-L3](src/a.rs#L5-L6)、[L2](src/a.rs#L7) 与 `a.rs:L2`", ".")
    ok(healed == "见 [a.rs:L5-L6](src/a.rs#L5-L6)、[L7](src/a.rs#L7) 与 `a.rs:L2`" and n == 2,
       "evidence: 文字里的行号与锚点对不上的链接按锚点改齐；反引号写法的不归它管（%s）" % healed)
    healed, n = heal_labels(
        "见 [历史位置:L9](src/a.rs#L3-L3) 与 [a.rs:L9](src/a.rs#L3-L3)、[L9](src/a.rs#L3-L3)", ".")
    ok(healed == "见 [历史位置:L9](src/a.rs#L3-L3) 与 [a.rs:L3](src/a.rs#L3-L3)、[L3](src/a.rs#L3-L3)" and n == 2,
       "evidence: heal 只认模板写法的标签（纯行号、或文件名与锚点文件对得上）——有意交叉引用别处行号的标签不改写，"
       "与 apply_drift「引的是别处行号的不动」同一条口径（%s）" % healed)
    wrapped = "见 [a.rs:L2-L2\n](src/a.rs#L2-L2)"
    ok(apply_drift(wrapped, [(("src/a.rs", 2, 2, True), 4)], ".") == "见 [a.rs:L4\n](src/a.rs#L4)"
       and heal_labels("见 [a.rs:L2-L2\n](src/a.rs#L4)", ".") == ("见 [a.rs:L4\n](src/a.rs#L4)", 1),
       "evidence: 标签与链接之间折了行的，换行原样保住——锚用向前看停在行尾换行之前，尾巴要接回去")
    crlf = "见 [a.rs:L2-L2\r\n](src/a.rs#L2-L2)\r\n"
    ok(apply_drift(crlf, [(("src/a.rs", 2, 2, True), 4)], ".") == "见 [a.rs:L4\r\n](src/a.rs#L4)\r\n"
       and heal_labels("见 [a.rs:L2-L2\r\n](src/a.rs#L4)", ".") == ("见 [a.rs:L4\r\n](src/a.rs#L4)", 1),
       "evidence: CRLF 的卡上折了行的标签也改得到、行尾原样保住——锚只认 \\n 的话，锚点改了、卡面留着旧行号，heal 也数成 0 处")
    blank = "见 [a.rs:L2-L2\n\n](src/a.rs#L2)"
    ok(apply_drift(blank, [(("src/a.rs", 2, 2, True), 4)], ".") == "见 [a.rs:L4\n\n](src/a.rs#L4)"
       and heal_labels("见 [a.rs:L2-L2\n\n](src/a.rs#L4)", ".") == ("见 [a.rs:L4\n\n](src/a.rs#L4)", 1),
       "evidence: 标签与链接之间空了一行的也改得到、空行原样保住——锚只容一个行尾的话，空行隔开的标签永远配不上，锚点改了、卡面一直留着旧行号")
    swapped = apply_drift(
        text, [(("src/a.rs", 2, 2, True), 3), (("src/a.rs", 3, 3, True), 2)], base)
    ok(swapped.count("#L3)") == 1 and swapped.count("#L2)") == 1 and "`src/a.rs:L3`" in swapped,
       "evidence: 两条证据前后互换时各改各的，不会都指到同一行段（%s）" % swapped.strip())
    overlap = apply_drift("见 `x](src/a.rs#L5):L9` 尾",
                          [(("src/a.rs", 5, 5, True), 15), (("x](src/a.rs#L5)", 9, 9, False), 19)], ".")
    ok(overlap == "见 `x](src/a.rs#L5):L19` 尾",
       "evidence: 反引号里包着链接、两处引用都漂移——按外层那处改，不再拼出乱码（%s）" % overlap)
    head = chr(
        0xFEFF) + "---\r\nkind: feature_card\r\ncard: demo\r\n---\r\n\r\n## 1. 功能全貌\r\n"
    ok(front_id(head) == "demo" and lost_sections(head)[
       0] == "第 2 节 接口", "evidence: 带 BOM、CRLF 的开头也认得出")
    prose = "见 `a.rs:L10 and b.rs:L20` 与 `x.py:L1\ny.py:L2`"
    ok(parse_refs(prose, ".") == [],
       "evidence: 一格反引号里两处引用夹着散文、跨了行的，都不算证据（%s）" % parse_refs(prose, "."))
    urls = "参考 `https://github.com/x/y/blob/main/a.rs:L40-L42`，见 `src/a.rs:L2-L2`\n"
    ok([r[:3] for r in parse_refs(urls, ".")] == [("src/a.rs", 2, 2)],
       "evidence: 反引号里的外部地址不是证据（链接那边早就这样）——以前当成仓库相对路径，文件永远找不到，整张卡卡在「待盖戳」（%s）"
       % [r[:3] for r in parse_refs(urls, ".")])
    big = ["x%d" % i for i in range(5000)]
    ok(find_window(big, 1000, range_hash(big, 4001, 5000)) is None          # 1000 × 5000 超过上限：原文在也不找
       # 500 × 2000 没超：找得到
       and find_window(big[:2000], 500, range_hash(big, 1501, 2000)) == [1501],
       "evidence: 宽引用在大文件里不逐窗口重哈希；没超上限的照常找得到——一次扫出全部位置，inspect 不用再扫第二遍")
    with _tmp("kw-selftest-wide-") as d:
        (d / "big.txt").write_text("".join("line %d\n" %
                                           i for i in range(5000)), encoding="utf-8")
        (d / "pct%20dir").mkdir()
        (d / "pct%20dir" / "a%20b.rs").write_text("1\n2\n3\n", encoding="utf-8")
        (d / "knowledge/cards").mkdir(parents=True)
        card, skel = d / "knowledge/cards/w.md", "---\nkind: feature_card\ncard: w\ntitle: 示例\ntags: [示例, 取数]\n---\n\n" + "\n".join(
            "## %d. %s\n\n本功能不涉及。\n" % (i, n) for i, n in enumerate(SECTIONS, 1))

        def note_of(link, span, want="0" * 64, key=None):
            """写一张只引 link（相对卡片目录）的卡，带着 want 这个旧指纹去看它的现状。"""
            path = posixpath.normpath(posixpath.join(
                "knowledge/cards", "..", "..", link))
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
        # ---- 越出仓库的证据（../、绝对路径，转义成 %2E%2E 的 ../ 也一样）：只报，不读——读了就能拿一张卡探仓库外有没有某个文件（stale 同一条规矩）
        # 仓库是临时目录的子目录：仓库外的文件跟着临时目录一起清
        r = d / "r"
        (r / "knowledge/cards").mkdir(parents=True)
        (r / "src.txt").write_text("one\n", encoding="utf-8")
        (d / "outside.txt").write_text("outside\n", encoding="utf-8")
        rcard, reads = r / "knowledge/cards/w.md", []
        for away in ("../../../outside.txt", str(d / "outside.txt"), "../../%2E%2E/outside.txt"):
            rcard.write_text(
                skel + "见 [b](../../src.txt#L1-L1) 与 [o](%s#L1-L1)。\n" % away, encoding="utf-8")
            LINE_CACHE.clear()
            st = inspect(r, "knowledge/cards/w.md", "w", None)
            reads.append((st[0], st[1], sorted(k[1] for k in LINE_CACHE)))
        ok(all(s == "unstamped" and cur == {} for s, cur, _ in reads)
           # 仓库里的那条照常读：行缓存这条线索是通的
           and all("src.txt" in paths for _, _, paths in reads)
           and not [p for _, _, paths in reads for p in paths if p.endswith("outside.txt")],
           "evidence: 越出仓库的证据（../、绝对路径、转义成 %%2E%%2E 的 ../）只报、不读——以前判非法之前已经读进内存算过指纹，"
           "拿一张卡就能探仓库外有没有某个文件（%s）" % [paths for _, _, paths in reads])
        text = skel + \
            "见 [o](../../../outside.txt#L1-L1) 与 `../../../outside.txt:L1`。\n"
        rcard.write_text(text, encoding="utf-8")
        st, st2 = [inspect(r, "knowledge/cards/w.md", "w", rec)
                   for rec in (None, {"card": text_hash(text), "evidence": {}})]
        ok([st[0], st2[0]] == ["unstamped", "stale"]
           and all("越出了仓库" in s[3] and "行段已不存在" not in s[3] for s in (st, st2)),
           "evidence: 证据越出仓库时说明里说的是路径拼法——文件在、行号也对，只是写成了卡片目录相对的或绝对路径；"
           "以前一律报「指向的行段已不存在」，作者照着去核对行段，找不到任何问题（%s / %s）" % (st[3], st2[3]))
        # ---- 反引号写法原样存路径：中间夹 .. 的（`a/../../x`）也算越出仓库——只看开头的话它绕过检查，仓库外的文件照样被读
        (r / "a").mkdir()
        rcard.write_text(
            skel + "见 `a/../../outside.txt:L1-L1`。\n", encoding="utf-8")
        LINE_CACHE.clear()
        st = inspect(r, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "unstamped" and st[1] == {} and "越出了仓库" in (st[3] or "")
           and not [k[1] for k in LINE_CACHE if k[1].endswith("outside.txt")],
           "evidence: 反引号路径中间夹 .. 的（`a/../../outside.txt:L1-L1`）也算越出仓库：只报、不读、不盖戳——以前只认 ../ 开头的，"
           "它绕过检查，仓库外那一行的哈希进了证据表（%s / %s）" % (st[1], st[3]))
        # ---- 反斜杠的拼法也算越界：`a\..\..\x`、UNC、Windows 盘符——Linux 上它只是个怪文件名，Windows 上读得到仓库外
        rcard.write_text(
            skel + "见 `a\\..\\..\\outside.txt:L1-L1` 与 `C:\\src\\a.rs:L1`。\n", encoding="utf-8")
        LINE_CACHE.clear()
        st = inspect(r, "knowledge/cards/w.md", "w", None)
        ok(all(_outside(p) for p in ("a\\..\\..\\x", "\\\\srv\\share\\x.rs", "C:\\src\\a.rs", "C:src/a.rs"))
           and not _outside("src\\a.rs") and not _outside("weird:name.rs")
           and st[0] == "unstamped" and st[1] == {} and "越出了仓库" in st[3]
           and not [k[1] for k in LINE_CACHE if k[1].endswith("outside.txt")],
           "evidence: 反斜杠拼的越界路径（`a\\..\\..\\x`、UNC、Windows 盘符，含盘符相对的 `C:src`）也算越出仓库：只报、不读——"
           "以前 Linux 上把它当成仓库里的怪文件名、"
           "说明说成「行段已不存在」，Windows 上更会读到仓库外（%s / %s）" % (st[0], st[3]))
        # ---- 百分号编码的越界路径：解码之后越出仓库的，用解码写法往下走——说明才说得出「越出了仓库」（照旧不读、不探）
        rcard.write_text(
            skel + "见 [o](../../src%2F..%2F..%2Foutside.txt#L1-L1)。\n", encoding="utf-8")
        LINE_CACHE.clear()
        st = inspect(r, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "unstamped" and st[1] == {} and "越出了仓库" in st[3]
           and not [k[1] for k in LINE_CACHE if k[1].endswith("outside.txt")],
           "evidence: 百分号编码的越界路径（`../../src%%2F..%%2F..%%2Foutside.txt`）说明里也说是越出了仓库——以前只报通用的「行段已不存在」，"
           "作者照着去核对行段一无所获（%s）" % st[3])
        shutil.rmtree(str(r), ignore_errors=True)
        (d / "outside.txt").unlink()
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
        st = inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(
            text), "evidence": {"src.txt:L1-L1": range_hash(["one\n"], 1, 1)}})
        ok(st[0] == "stale" and st[1] == {} and "入口索引页链接指向的页面已不存在" in (st[3] or "") and "Gone.md" in (st[3] or ""),
           "evidence: 盖过戳的卡，入口索引页被改名、合并之后 → 「过期」并点名是哪个链接——内容未必过期，改指链接再盖戳即可，"
           "不用整卡重写（%s）" % st[3])
        text = text.replace("[没了](../entries/backend/svc/Gone.md#接口)",
                            "[挪了](../entries/backend/svc/Here.md)")
        LINE_CACHE.clear()
        card.write_text(text, encoding="utf-8")
        ok(inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(text), "evidence": {"src.txt:L1-L1": range_hash(["one\n"], 1, 1)}})[0]
           == "fresh", "evidence: 把失效的链接改指到现在的页面、重新盖戳 → 回到「新鲜」")
        # ---- 入口索引页的死链：外部地址的判法与证据解析同一条（带 // 才算）——像协议开头、其实落在 knowledge/entries/ 里的照查
        got = [dead_page_links("见 [y](%s)。\n" % u, "knowledge/cards", d) for u in
               ("x:../../../entries/backend/svc/Gone.md", "https://x.io/Foo.md", "mailto:a@b.c")]
        ok(got == [["knowledge/entries/backend/svc/Gone.md"], [], []],
           "evidence: 入口索引页的死链检查与证据解析同一条判法——像协议开头、其实落在 knowledge/entries/ 里的链接照查；"
           "以前只看协议开头就当外部地址跳过，页面改名后的死链没人报（%s）" % got)
        # ---- ``` 围栏里的是示例、贴的报错原文，不是证据：与入口索引页的死链、体检的链接检查同一条规矩
        (d / "b.rs").write_text("1\n2\n3\n4\n5\n", encoding="utf-8")
        text = skel + ("见 [a](../../b.rs#L1-L1)，围栏里的是贴的报错原文、不算：\n\n"
                       "```md\n错在 [b.rs:L9](../../b.rs#L2-L2)、`../../b.rs:L3`\n```\n\n还有 [c](../../b.rs#L5-L5)。\n")
        LINE_CACHE.clear()
        card.write_text(text, encoding="utf-8")
        want = evidence_of(d, text, "knowledge/cards/w.md")
        got = sorted(want)
        (d / "b.rs").write_text("1\nx\ny\n4\n5\n",
                                encoding="utf-8")                  # 只动了围栏里引的那两行
        LINE_CACHE.clear()
        st = inspect(d, "knowledge/cards/w.md", "w",
                     {"card": text_hash(text), "evidence": want})
        (d / "b.rs").write_text("9\nx\ny\n4\n5\n",
                                encoding="utf-8")                  # 正文里引的那一行也变了
        LINE_CACHE.clear()
        st2 = inspect(d, "knowledge/cards/w.md", "w",
                      {"card": text_hash(text), "evidence": want})
        ok(got == ["b.rs:L1-L1", "b.rs:L5-L5"] and st[0] == "fresh" and st2[0] == "stale" and st2[3].startswith("b.rs:L1-L1")
           and heal_labels(text, "knowledge/cards", d) == (text, 0),
           "evidence: ``` 围栏里的链接、反引号路径不是证据（与入口索引页的死链、体检的链接检查同一条规矩），heal 也不动它——"
           "以前照收进指纹表，围栏里贴的行段一变整张卡就被判过期；正文里引的行变了照旧过期（%s / %s / %s）" % (got, st[0], st2[0]))
        # ---- ``` 围栏没闭合：围栏延伸到文件尾，它后面的链接、反引号路径都当围栏里的、不再是证据——不拦的话这一段从此没人核对
        (d / "c.rs").write_text("1\n", encoding="utf-8")
        text = skel + \
            "见 [a](../../b.rs#L1-L1)。\n\n```\n示例忘收回栏\n\n还引了 [c](../../c.rs#L1-L1)。\n"
        card.write_text(text, encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "invalid" and "围栏没闭合" in st[3] and st[1] == {},
           "evidence: 卡里有 ``` 围栏没闭合 → 「开头不对」、说明里点名，不给它盖戳——以前照盖，围栏后那条证据不在指纹表里，"
           "它指的代码删了卡还是「新鲜」（%s）" % st[3])
        # ---- 原文在文件里不止一处的（单行的 }、return;、建表脚本里重复的列定义，多行的一字不差的复制段）：不当成漂移
        (d /
         "brace.rs").write_text("}\nfn a() {\n}\nfn b() {\n}\n", encoding="utf-8")
        text = skel + "见 [b](../../brace.rs#L1-L1)。\n"
        card.write_text(text, encoding="utf-8")
        # 引的那一行变了；文件里另有两处 }
        (d /
         "brace.rs").write_text("x\nfn a() {\n}\nfn b() {\n}\n", encoding="utf-8")
        LINE_CACHE.clear()
        st = inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(
            text), "evidence": {"brace.rs:L1-L1": range_hash(["}"], 1, 1)}})
        (d / "dup.txt").write_text("a\nb\n", encoding="utf-8")
        text = skel + "见 [b](../../dup.txt#L1-L2)。\n"
        card.write_text(text, encoding="utf-8")
        (d / "dup.txt").write_text("x\ny\na\nb\na\nb\n",
                                   encoding="utf-8")                # 原来那两行改掉了，别处有两段一模一样的
        LINE_CACHE.clear()
        st2 = inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(
            text), "evidence": {"dup.txt:L1-L2": range_hash(["a", "b"], 1, 2)}})
        lone = ["fn a() {", "}", "", "fn b() {", "}", ""]
        ok(st[0] == "stale" and st[2] == [] and "不止一处" in st[3]                   # 以前：就近挪到 L3，新鲜、漂移 1 处
           # 单行、全文唯一：照旧找得到
           and find_window(lone, 1, range_hash(lone, 1, 1)) == [1]
           # 多行、全文唯一：照旧找得到
           and find_window(["}", "", "x"], 2, range_hash(["}", ""], 1, 2)) == [1]
           # 多行、两处一样：inspect 当过期
           and find_window(["}", "", "x", "}", "", "y"], 2, range_hash(["}", ""], 1, 2)) == [1, 4]
           # 以前：挪到 L3 那段复制段上，新鲜、漂移 1 处
           and st2[0] == "stale" and st2[2] == [] and "不止一处" in st2[3],
           "evidence: 原文在文件里不止一处的（单行的 }、return; 这类，多行的一字不差的复制段）不当成漂移——原位置的内容变了，"
           "就近找一处同内容的顶上，等于拿一处无关的位置当证据、状态还是「新鲜」；现在按过期处理、说明里写怎么改。全文唯一的照旧找得到（%s / %s）"
           % (st[3], st2[3]))
        # ---- 文件末尾的换行不是一行：指到 EOF 之后一行的引用是坏链，不能盖戳成「新鲜」，漂移也不能往它上面挪
        (d / "one.txt").write_text("a\n", encoding="utf-8")
        text = skel + "见 [x](../../one.txt#L2-L2)。\n"
        card.write_text(text, encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        phantom = range_hash([""], 1, 1)
        st2 = inspect(d, "knowledge/cards/w.md", "w",
                      {"card": text_hash(text), "evidence": {"one.txt:L2-L2": phantom}})
        ok(st[0] == "unstamped" and st[1] == {} and "指向的行段已不存在" in st[3] and st2[0] == "stale"
           and find_window(["a", "b", ""], 1, phantom) == [],
           "evidence: 指到 EOF 之后一行的引用是坏链——不给盖戳，盖过的算过期，漂移也不往它上面挪。以前 file_lines 多出的末尾空串被算成一行，"
           "不存在的行盖戳成「新鲜」（%s / %s / %s）" % (st[0], st2[0], find_window(["a", "b", ""], 1, phantom)))
        # ---- 只引一行、这一行在文件里一处都对不上：就是内容变了，说明里不提「不止一处」
        (d / "gone.txt").write_text("one\none\none\n", encoding="utf-8")
        text = skel + "见 [b](../../gone.txt#L1-L1)。\n"
        card.write_text(text, encoding="utf-8")
        st3 = inspect(d, "knowledge/cards/w.md", "w", {"card": text_hash(
            text), "evidence": {"gone.txt:L1-L1": range_hash(["nine"], 1, 1)}})
        ok(st3[0] == "stale" and st3[3] == "gone.txt:L1-L1 的内容变了",
           "evidence: 只引一行、这一行在文件里一处都对不上 → 就是内容变了，说明里不再提「不止一处」——以前单行的不分开判，"
           "说明让人去找并不存在的重复行（%s）" % st3[3])
        # ---- 卡片正文的指纹对行尾、开头的 BOM 不敏感：同一个文件在 Windows 上保存、或 git autocrlf 检出，不算改过
        text = skel + "见 [b](../../src.txt#L1-L1)。\n"
        rec = {"card": text_hash(text), "evidence": {
            "src.txt:L1-L1": range_hash(["one\n"], 1, 1)}}
        states = []
        for raw in (text.replace("\n", "\r\n"), chr(0xFEFF) + text.replace("\n", "\r\n")):
            card.write_bytes(raw.encode("utf-8"))
            states.append(inspect(d, "knowledge/cards/w.md", "w", rec)[0])
        ok(states == ["fresh", "fresh"] and text_hash(text) == text_hash(text.replace("\n", "\r"))
           and text_hash("a\nb\n") != text_hash("a\nbb\n"),
           "evidence: 卡片只换了行尾（CRLF、带 BOM、只有 CR）、内容一个字没动 → 照旧「新鲜」——以前正文哈希逐字节算，"
           "autocrlf 一检出全部卡翻成「待盖戳」、退出码 1，重盖又翻回去（%s）" % states)
        # ---- 旧引擎存的是逐字节的正文哈希（在 Windows 上盖的戳，行尾是 CRLF）：那种记录也认，不然九节的老卡一升级就翻成「开头不对」
        raw = (skel.split("## 10. ")[
               0] + "见 [b](../../src.txt#L1-L1)。\n").replace("\n", "\r\n")
        card.write_bytes(raw.encode("utf-8"))
        st = inspect(d, "knowledge/cards/w.md", "w", {"card": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                                                      "evidence": {"src.txt:L1-L1": range_hash(["one\n"], 1, 1)}})
        ok(st[0] == "fresh" and "老骨架" in st[3],
           "evidence: 旧引擎按字节存的正文哈希也认作盖过戳——正文哈希改成归一行尾之后，在 Windows 上盖过戳的九节老卡对不上号，"
           "翻成「开头不对」、--write 拒盖，只有 --legacy 能救而说明里不提（%s / %s）" % (st[0], st[3]))
        # ---- 各节的标题只出现在 ``` 围栏里的（卡里嵌了一份骨架示例）不算有
        front, secs = skel.split("\n\n", 1)
        card.write_text(front + "\n\n```\n" + secs +
                        "```\n\n见 [b](../../src.txt#L1-L1)。\n", encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "invalid" and "第 1 节 功能全貌" in st[3]
           and lost_sections(front + "\n\n```\n## 9. 关联\n```\n\n" + secs.replace("## 9. 关联\n", "## 9. 改名了\n")) == ["第 9 节 关联"],
           "evidence: ``` 围栏里的节标题不算有——以前只看全文搜不搜得到标题，正文一节没写、围栏里贴了骨架示例的空壳卡照样过闸、"
           "盖戳成「新鲜」；围栏之后的真标题照旧认（%s）" % st[3])
        # ---- 第 10、11 节是后加的：盖过戳、没再动过的老卡（只有前九节）不拦只提醒；没盖过、动过的都照新骨架
        ok(len(SECTIONS) == 11 and SECTIONS[9:] == ("关联系统接口", "中间件与应用场景"),
           "evidence: 十一节的标题定死——与 templates/card.md 的骨架一一对应（%s）" % (SECTIONS,))
        tpl = (KW_HOME / "templates" / "card.md").read_text(
            encoding="utf-8").split("```markdown\n", 1)[1].split("\n```", 1)[0]
        ok(lost_sections(tpl) == [],
           "evidence: templates/card.md 的骨架与 SECTIONS 对得上——模板少一节、标题写错，照它写出的卡全是「开头不对」（%s）"
           % lost_sections(tpl))
        ok("\ntags: [〈主题词〉, 〈主题词〉]\n---\n" in tpl
           and front_tags(tpl.replace("〈主题词〉, 〈主题词〉", "示例, 取数")) == ["示例", "取数"],
           "evidence: templates/card.md 的骨架开头带 tags 行、写法与 front_tags 对得上——模板少这一行，照它写出的卡全是「开头不对」（%s）"
           % tpl.split("\n---\n", 1)[0])
        old9 = skel.split("## 10. ")[0]
        want = {"src.txt:L1-L1": range_hash(["one\n"], 1, 1)}
        text = old9 + "见 [b](../../src.txt#L1-L1)。\n"
        LINE_CACHE.clear()
        card.write_text(text, encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w",
                     {"card": text_hash(text), "evidence": want})
        ok(st[0] == "fresh" and "第 10 节 关联系统接口" in st[3] and "第 11 节 中间件与应用场景" in st[3],
           "evidence: 盖过戳、没再动过的老卡（只有前九节）→ 还是「新鲜」，说明里点名后两节——不拦（%s）" % st[3])
        (d / "src.txt").write_text("x\none\n", encoding="utf-8")
        LINE_CACHE.clear()
        st = inspect(d, "knowledge/cards/w.md", "w",
                     {"card": text_hash(text), "evidence": want})
        ok(st[0] == "fresh" and len(st[2]) == 1 and "老骨架" in st[3],
           "evidence: 老卡的行号漂移——照样新鲜、漂移照报，提醒也还在（%s）" % st[2])
        ok(st[1] == evidence_of(d, text, "knowledge/cards/w.md") == {"src.txt:L1-L1": range_hash(["x\n"], 1, 1)},
           "evidence: inspect 的第二返回值就是这张卡当下的证据表（键照卡片里现有的引用，与 evidence_of 同一个）——"
           "以前带漂移的新鲜卡返回的是一张按漂移后行号改过键的表，没有谁读它（%s）" % st[1])
        (d / "src.txt").write_text("one\n", encoding="utf-8")
        LINE_CACHE.clear()
        # 盖戳之后动了一个字
        card.write_text(text + "\n", encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w",
                     {"card": text_hash(text), "evidence": want})
        # evidence.json 丢了 / 坏了：记录没了
        st2 = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == st2[0] == "invalid" and "各节要齐全" in st[3]
           and "第 10 节 关联系统接口" in st[3] and "第 1 节" not in st[3],
           "evidence: 老卡盖戳后动过、或记录没了 → 照新骨架：只报后两节，开头不对（%s）" % st[3])
        ok(lost_sections(skel.replace("## 11. 中间件与应用场景", "## 11. 中间件")) == ["第 11 节 中间件与应用场景"]
           and lost_sections(skel.replace("## 9. 关联\n", "## 9. 关联性\n")) == ["第 9 节 关联"]
           and lost_sections(old9) == ["第 10 节 关联系统接口", "第 11 节 中间件与应用场景"],
           "evidence: 十一节缺哪节、哪节标题写错都点名；前九节写错的照旧点名")
        # ---- 节的标题按出现顺序核、只在围栏外算：贴反的、只出现在围栏示例里的，不算有这一节
        fenced = old9 + \
            "```markdown\n## 10. 关联系统接口\n## 11. 中间件与应用场景\n```\n见 [b](../../src.txt#L1-L1)。\n"
        out_of_order = "\n".join("## %d. %s\n\n本功能不涉及。\n" % (
            i, SECTIONS[i - 1]) for i in list(range(1, 10)) + [11, 10])
        ok(lost_sections(fenced) == ["第 10 节 关联系统接口", "第 11 节 中间件与应用场景"]
           and lost_sections(out_of_order) == ["第 11 节 中间件与应用场景"] and lost_sections(skel) == [],
           "evidence: 节的标题按出现顺序核、围栏里的不算——两节贴反、只把标题贴进代码块示例，都还算缺（%s / %s）"
           % (lost_sections(fenced), lost_sections(out_of_order)))
        LINE_CACHE.clear()
        card.write_text(fenced, encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w",
                     {"card": text_hash(fenced), "evidence": want})
        ok(st[0] == "fresh" and "老骨架" in st[3],
           "evidence: 只把两节的标题贴进围栏示例的老卡——仍是老骨架，照常提醒补两节（%s）" % st[3])
        # ---- 节贴反了：按 lost_sections 的口径报「第 3 节 不对」之外，另点一句是谁排到了谁后面——只说前者，作者去查第 3 节一无所获
        def order(seq): return (front + "\n\n" + "\n".join("## %d. %s\n\n本功能不涉及。\n" % (i, SECTIONS[i - 1]) for i in seq)
                                + "见 [b](../../src.txt#L1-L1)。\n")
        card.write_text(order((1, 3, 2) + tuple(range(4, 12))),
                        encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        card.write_text(order((1, 3, 2, 4, 5, 6, 8, 9, 10, 11)),
                        encoding="utf-8")        # 第 2、3 节贴反，第 7 节真缺
        st3 = inspect(d, "knowledge/cards/w.md", "w", None)
        card.write_text(
            order(list(range(1, 9)) + [10, 11, 9]), encoding="utf-8")
        st2 = inspect(d, "knowledge/cards/w.md", "w",
                      {"card": text_hash(card.read_text(encoding="utf-8")), "evidence": want})
        ok(st[0] == "invalid" and st[3] == "各节的顺序照模板：第 2 节 接口 排到了第 3 节 数据库表 后面"
           and st3[3] == "各节要齐全、标题照模板：第 7 节 边界与异常 不对；第 2 节 接口 排到了第 3 节 数据库表 后面"
           and st2[0] == "fresh" and "第 9 节 关联 排到了第 10 节 关联系统接口 后面" in st2[3] and "缺" not in st2[3],
           "evidence: 节贴反了时说明里点出是谁排到了谁后面，只是排反的节不混进「标题没照模板」那一句——以前先说「第 3 节 数据库表 不对」，"
           "它明明在、标题也对；盖过戳的老卡后两节排到第 9 节前面时说「缺第 10、11 节」，两节都在（%s / %s / %s）" % (st[3], st3[3], st2[3]))
        # ---- 只缺后两节的九节卡报「开头不对」时，说明里指一下恢复的路：evidence.json 丢了之后用 cards --write --legacy 盖回戳
        card.write_text(
            old9 + "见 [b](../../src.txt#L1-L1)。\n", encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        card.write_text(skel.replace("## 3. 数据库表\n", "## 3. 表\n") +
                        "见 [b](../../src.txt#L1-L1)。\n", encoding="utf-8")
        st2 = inspect(d, "knowledge/cards/w.md", "w", None)
        card.write_text(skel.replace("## 10. 关联系统接口\n", "## 10. 改名了\n") +
                        # 只缺第 10 节
                        "见 [b](../../src.txt#L1-L1)。\n", encoding="utf-8")
        st3 = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "invalid" and "cards --write --legacy" in st[3] and st2[0] == "invalid" and "--legacy" not in st2[3]
           and "补上缺的节" in st3[3] and "这两节" not in st3[3],
           "evidence: 只缺后两节的九节卡报「开头不对」时，说明里指一下 cards --write --legacy——resolve、写卡 agent 的自检都不带这个开关，"
           "以前只叫人补两节，agent 会去重写一张没病的卡；缺的是别的节时不提它。只缺一节的也只说「补上缺的节」，"
           "不说「补上这两节」——照字面做会重复补一节（%s / %s / %s）" % (st[3], st2[3], st3[3]))
        ok(note_of("big.txt", 3)[
           3] == "big.txt:L1-L3 的内容变了", "evidence: 没超上限、原文找不到的才是内容变了")
        (d / "huge.txt").write_text("".join("h%d\n" %
                                            # 60001 行
                                            i for i in range(60000)), encoding="utf-8")
        ok("收到 66 行以内" in note_of("huge.txt", 80)[3],
           "evidence: 大文件里 80 行的引用也会超上限——说明里给的数是这个文件里做得到的（60001 × 66 不超），"
           "不是一句照做了也没用的「收窄到 80 行」")
        real = range_hash(["1", "2", "3", ""], 1, 2)
        ok(note_of("pct%20dir/a%20b.rs", 2, real)[0] == "fresh"
           and note_of("pct%2520dir/a%2520b.rs", 2, real, "pct%20dir/a%20b.rs:L1-L2")[0] == "fresh",
           "evidence: 文件名里本来就带 %20 的，原样找得到就不解码；转义过的链接照旧解码")
        # 卡片里留着手写的、字面 %20 的链接
        note_of("pct%20dir/a%20b.rs", 2, real)
        ok(not [f for f in check_links(d, ["knowledge"]) if "a%20b.rs" in f["url"]],
           "links: 链接检查与证据解析同一条规矩——原样找得到的目标不算坏链，卡片说新鲜、体检就不能说目标不存在")
        (d / "knowledge/cards/evidence.json").write_text(
            '{"bad": null, "also-bad": "merge 留下的", "ok": {"card": "%s", "evidence": {}}}' % (
                "0" * 64),
            encoding="utf-8")
        ok(load_evidence(d) == {"ok": {"card": "0" * 64, "evidence": {}}},
           "evidence: 值不是对象的条目当作没有（全部重新盖戳），不当 AttributeError 裸栈崩（%s）" % load_evidence(d))
        # ---- 指纹表本身不是对象的（merge 留下的字符串、列表）：整张记录当作没有。只滤外层的话，正文哈希对得上的那张走到指纹比对时裸崩，
        #      cards 整条命令栈 traceback，后面所有卡都查不了
        text = skel + "见 [b](../../src.txt#L1-L1)。\n"
        card.write_text(text, encoding="utf-8")
        (d / "knowledge/cards/evidence.json").write_text(
            '{"w": {"card": "%s", "evidence": "merge 留下的"}, "u": {"card": "%s", "evidence": ["x"]}}' % (
                (text_hash(text),) * 2),
            encoding="utf-8")
        rec = load_evidence(d)
        try:
            got = [inspect(d, "knowledge/cards/w.md", "w", rec.get(k))[0]
                   for k in ("w", "u")]
        except AttributeError as e:                 # 裸崩就是这条用例要抓的：包成一行让断言失败，别让自检自己崩
            got = "AttributeError: %s" % e
        ok(rec == {} and got == ["unstamped", "unstamped"],
           "evidence: 记录里的指纹表不是对象的，整张记录当作没有（这张卡重新盖戳）——以前只滤外层，正文哈希对得上的卡裸崩（%s / %s）"
           % (rec, got))
        # ---- 指纹不是字符串的记录（语义合并把一条指纹并成了数组）：也整张当作没有。留着的话，卡与源码都没动却报「过期」
        (d / "knowledge/cards/evidence.json").write_text(
            '{"w": {"card": "%s", "evidence": {"src.txt:L1-L1": ["%s"]}}}' % (
                text_hash(text), range_hash(["one\n"], 1, 1)),
            encoding="utf-8")
        rec = load_evidence(d)
        st = inspect(d, "knowledge/cards/w.md", "w", rec.get("w"))
        ok(rec == {} and st[0] == "unstamped",
           "evidence: 指纹不是字符串的记录（语义合并把一条指纹并成数组）也整张当作没有、这张卡重新盖戳——以前记录留着，"
           "卡与源码都没动却报「过期」（%s / %s）" % (rec, st[0]))
        # ---- 超过 4MB 的卡：检查也按全文读，和 --write 记哈希用的是同一份文本；读不了的卡（不是 UTF-8）报得出原因
        card.write_text(skel + "见 [b](../../src.txt#L1-L1)。\n\n" +
                        "注" * 1500000 + "\n", encoding="utf-8")     # 4.5MB
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            st = inspect(d, "knowledge/cards/w.md", "w",
                         None)                 # 普通一遍
            # --write 记指纹时读的就是这一份
            full = read_exact(card)
            want = {"card": text_hash(full), "evidence": evidence_of(
                d, full, "knowledge/cards/w.md")}
            st2 = inspect(d, "knowledge/cards/w.md", "w",
                          want)                # 下一遍普通运行
        card.write_bytes(
            b"---\nkind: feature_card\ncard: w\n---\n\n\xff\xfe\n")   # 不是 UTF-8
        st3 = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(st[0] == "unstamped" and bool(st[1]) and st2[0] == "fresh" and err.getvalue() == ""
           and st3[0] == "invalid" and "UTF-8" in st3[3],
           "evidence: 检查卡片与 --write 记指纹读的是同一份全文，读不了的卡报「开头不对」、说得出原因——以前检查只读前 4MB，"
           "超过 4MB 的卡普通运行永远「待盖戳」、--write 重盖后又对不上，退出码永远不是 0，4MB 之后的引用也没人查（%s / %s / %s）"
           % (st[0], st2[0], st3[3][-40:]))
        # ---- 路径里写了反斜杠的（Windows 上手写的）：哪个平台都判坏链、说明里说清要写成 /。不折过去——反斜杠在 Markdown 里
        #      不是分隔符，折过去证据能过，卡面上的链接在 GitHub 上照样点不开
        (d / "src").mkdir()
        (d / "src/a.rs").write_text("one\ntwo\n", encoding="utf-8")
        card.write_text(skel + "见 `src\\a.rs:L1-L1`。\n", encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        card.write_text(
            skel + "见 [a](..\\..\\src\\a.rs#L1-L1)。\n", encoding="utf-8")
        st2 = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(all(s[0] == "unstamped" and s[1] == {} and "反斜杠" in s[3] for s in (st, st2)),
           "evidence: 路径里写反斜杠的证据（`src\\a.rs:L1-L1`、[..\\..\\src\\a.rs#L1]）在哪个平台都判坏链、说明里说清要写成 /——"
           "以前 Windows 上能盖戳，同一个仓库拿到 Linux 就报「行段已不存在」，文件明明在（%s / %s）" % (st[3], st2[3]))
        # ---- 名字第二个字符是冒号的仓库文件（c:x.rs）不是盘符：能当证据
        (d / "c:x.rs").write_text("x\n", encoding="utf-8")
        card.write_text(
            skel + "见 [c](../../c:x.rs#L1-L1)。\n", encoding="utf-8")
        st = inspect(d, "knowledge/cards/w.md", "w", None)
        ok(not _outside("c:x.rs") and st[0] == "unstamped" and "c:x.rs:L1-L1" in st[1] and _outside("C:src/a.rs"),
           "evidence: 名字第二个字符是冒号的仓库文件（c:x.rs）不是 Windows 盘符，能当证据——盘符只认后面还有分隔符的（C:src/a.rs 照旧越界）；"
           "以前一律当越界、不给盖戳，说明还让作者去改一个没毛病的路径（%s / %s）" % (st[0], st[3]))
        # ---- 放错位置的卡：front matter 比读入上限长的也认得出是卡
        (d / "knowledge/cards/stray").mkdir()
        (d / "knowledge/cards/stray/Big.md").write_text(
            "---\nkind: feature_card\ncard: big\nnote: " + "长" * 3000 + "\n---\n正文\n", encoding="utf-8")
        got = stray_cards(d, {"knowledge/cards/w.md"}, {"big"})
        ok(got == ([], ["knowledge/cards/stray/Big.md"]),
           "evidence: front matter 超过 4KB 的卡也认得出是卡、照报「位置不对」——以前只读前 4KB 认开头，认不出的既不算孤儿"
           "也不算位置不对，从报表里静默消失（%s）" % (got,))
        (d / "knowledge/cards/stray/Huge.md").write_text("# 不是卡片\n" +
                                                         "长" * 1400000, encoding="utf-8")   # 4MB 出头
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = stray_cards(d, {"knowledge/cards/w.md"}, {"big"})
        ok(got == ([], ["knowledge/cards/stray/Big.md"]) and err.getvalue() == "",
           "evidence: 认放错位置的卡时，卡片目录里超过 4MB 的文件不打截断提醒——提醒说的是行号与行段指纹，跟认卡头无关（%r）"
           % err.getvalue()[:80])
        # ---- 文件名里带冒号的，长得像外部地址（`weird:name.rs:L1-L2`）：仓库里真有这个文件的算证据
        (d / "weird:name.rs").write_text("1\n2\n", encoding="utf-8")
        got = parse_refs("见 `weird:name.rs:L1-L2`、[w](../../weird:name.rs#L2-L2) 与 `https://x.io/y/a.rs:L1`\n",
                         "knowledge/cards", d)
        ok(got == [("weird:name.rs", 1, 2, False), ("weird:name.rs", 2, 2, True)],
           "evidence: 文件名里带冒号的（`weird:name.rs:L1-L2`）长得像外部地址——仓库里真有这个文件的算证据，链接、反引号两种写法都认；"
           "外部地址照旧不算（%s）" % got)
        # ---- 长得像协议、仓库里又没有对应文件的引用（带冒号的文件名、Windows 绝对路径）：照坏链报出来，不悄悄丢掉
        text = skel + "见 `weird:name.rs:L1-L2` 与 [a](../../src.txt#L1-L1)。\n"
        card.write_text(text, encoding="utf-8")
        want = evidence_of(d, text, "knowledge/cards/w.md")
        # 盖戳之后文件没了
        (d / "weird:name.rs").unlink()
        LINE_CACHE.clear()
        st = inspect(d, "knowledge/cards/w.md", "w",
                     {"card": text_hash(text), "evidence": want})
        ok("weird:name.rs:L1-L2" in want and st[0] == "stale" and "weird:name.rs:L1-L2 指向的行段已不存在" in st[3],
           "evidence: 长得像协议、仓库里又没有对应文件的引用照坏链报出来——以前带冒号的文件名在盖戳之后被删，那条证据悄悄退出引用、"
           "卡照常「新鲜」、说明是空的（%s / %s）" % (sorted(want), st[3]))
        (d / "fence.md").write_text(
            "````md\n```\n````\n[dead](nope.md)\n", encoding="utf-8")
        ok(any(f["url"] == "nope.md" for f in check_links(d, ["fence.md"])),
           "links: 四反引号块里的 ``` 不再把围栏翻面——后面的死链照查（%s）" % check_links(d, ["fence.md"]))
        (d / "tilde.md").write_text(
            "~~~md\n[dead](nope.md)\n~~~\n[dead](nope2.md)\n", encoding="utf-8")
        ok([f["url"] for f in check_links(d, ["tilde.md"])] == ["nope2.md"],
           "links: ~~~ 围栏里的链接不算（与 ``` 是同一种围栏）——围栏里的示例死链不报，围栏外的照查（%s）" % check_links(d, ["tilde.md"]))
        from .render import unfenced_find
        from .util import fence_state
        tilde = "~~~\n<!-- a -->\n~~~\n\n<!-- a -->\n"
        ok(fence_state(0, "~~~") == (-3, True) and fence_state(-3, "```") == (-3, False) and fence_state(-3, "~~~") == (0, True)
           and unfenced_find(tilde, "<!-- a -->") == len(tilde) - len("<!-- a -->\n")
           and bare_line("# t\n~~~\n@AGENTS.md\n~~~\n\n@AGENTS.md\n", "@AGENTS.md") == 5,
           "fence: ~~~ 也是围栏，``` 关不上它——围栏里的标记、指针行都不算（%s / %s / %s）"
           % (fence_state(0, "~~~"), unfenced_find(tilde, "<!-- a -->"),
              bare_line("# t\n~~~\n@AGENTS.md\n~~~\n\n@AGENTS.md\n", "@AGENTS.md")))
        (d / "links").mkdir()
        # 文件名里带成对的括号：GitHub 上 [..](x(1).md) 点得开
        for name in ("订单(新).md", "x(1).md"):
            (d / "links" / name).write_text("# t\n", encoding="utf-8")
        (d / "links/l.md").write_text('[a](订单(新).md) [b](x(1).md "T") [c](gone(1).md) [d](https://x.org/Foo_(bar))\n',
                                      encoding="utf-8")
        ok([f["url"] for f in check_links(d, ["links/l.md"])] == ["gone(1).md"],
           "links: 目标里成对的括号是路径的一部分——不再截在第一个「)」误报目标不存在（那算硬失败）；真不存在的照报（%s）"
           % check_links(d, ["links/l.md"]))
        (d / "links/l.md").write_text(
            '[![徽章](b.svg)](订单(新).md) [![徽章](b.svg)](gone(1).md) ![图](nope.png)\n', encoding="utf-8")
        ok([f["url"] for f in check_links(d, ["links/l.md"])] == ["gone(1).md"],
           "links: 链接文字是一张图（[![徽章](b.svg)](页.md)）——查的是外层的目标；图的路径不当成链接报，纯图片照旧不查（%s）"
           % check_links(d, ["links/l.md"]))
        # ---- 链接检查与证据解析同一条规矩：带 #L 行号的证据链接不按「像协议开头」跳过；解码后的目标越出仓库的不去探
        # links2 之外、临时目录之内：仓库外的文件
        (d / "secret.txt").write_text("s\n", encoding="utf-8")
        (d / "links2/pkg").mkdir(parents=True)
        (d / "links2/weird:name.md").write_text("# t\n", encoding="utf-8")
        (d / "links2/pkg/p.md").write_text("[a](../weird:name.md) [b](weird:name.rs#L5-L6) [m](mailto:a@b.c) [z](..%2F..%2Fsecret.txt)\n",
                                           encoding="utf-8")
        got = [(f["url"], f["kind"])
               for f in check_links(d / "links2", ["pkg/p.md"])]
        ok(got == [("weird:name.rs#L5-L6", "missing-target"), ("..%2F..%2Fsecret.txt", "outside-root")],
           "links: 体检的链接检查与证据解析同一条规矩——像协议开头、带 #L 行号的证据链接（`weird:name.rs#L5-L6`）目标不存在照报，"
           "以前当外部地址跳过；解码后越出仓库的目标直接记越界、不去探，以前编码的 `../../secret.txt` 能拿一个页面探仓库外有没有某个文件（%s）" % got)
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
        # ---- 标签：卡片开头的 tags 行，索引按它反查。一行写完的才认：引号可有可无、中英文逗号都认、不带方括号的 `tags: a, b` 也认，
        #      重复的只留第一个。写了这一行却取不出标签的（tags: []、多行的块列表）是空列表，没写的是 None——
        #      盖戳的校验与索引靠这个区分「老卡还没有标签」与「写了但写错」
        tagged = "---\nkind: feature_card\ncard: w\ntitle: 示例\ntags: [人事, \"导入导出\"，员工档案，人事]\n---\n\n# 示例\n"
        ok(front_tags(tagged) == ["人事", "导入导出", "员工档案"],
           "evidence: front_tags 认开头一行的 tags——引号可有可无、中英文逗号都认，重复的只留第一个（%s）" % front_tags(tagged))
        edge = (front_tags(tagged.replace('[人事, "导入导出"，员工档案，人事]', "人事, 导入导出")),
                front_tags("---\nkind: feature_card\ncard: w\ntags: []\n---\n"),
                front_tags("---\nkind: feature_card\ncard: w\ntags:\n  - 人事\n  - 导入\n---\n"),
                front_tags("---\nkind: feature_card\ncard: w\n---\n"),
                front_tags("# 不是卡片\ntags: [a, b]\n"),
                front_tags("---\nkind: feature_card\ncard: w\n---\n\n```yaml\ntags: [a, b]\n```\n"),
                front_tags(chr(0xFEFF) + tagged.replace("\n", "\r\n")))
        ok(edge == (["人事", "导入导出"], [], [], None, None, None, ["人事", "导入导出", "员工档案"]),
           "evidence: front_tags 的几种开头——不带方括号的 `tags: a, b` 也认；`tags: []`、多行的块列表是空列表（写了、写错了）；"
           "没写这一行、没有 front matter、只在正文的围栏里出现的是 None（没有）；带 BOM 与 CRLF 的照认（%r）" % (edge,))
        bad = [[], ["a"], list("abcdef"), ["a", "长" * 31], ["a", "〈主题词〉"], ["a", "b|c"], ["a", "b[c]"]]
        ok([tags_problem(t) for t in bad] == ["要 2–5 个，现在是 0 个", "要 2–5 个，现在是 1 个", "要 2–5 个，现在是 6 个",
                                              "「长长长长长长长长长长长长」太长", "「〈主题词〉」带了方括号、竖线或〈〉",
                                              "「b|c」带了方括号、竖线或〈〉", "「b[c]」带了方括号、竖线或〈〉"]
           and tags_problem(["人事", "导入导出", "XxlJob", "Redis", "缓存"]) == "",
           "evidence: tags_problem——个数（2–5）、太长（超过 30 个字）、带方括号竖线与模板占位符〈〉的各说各的；5 个短词合规（%s）"
           % [tags_problem(t) for t in bad])
        # ---- 标签不进指纹：开头的 tags 行不参与正文哈希。只改标签、老卡补一行标签都不算改卡；没有 tags 行的卡哈希与加标签之前一字不差
        plain = "---\nkind: feature_card\ncard: w\ntitle: 示例\n---\n\n正文\n"
        same = (text_hash(plain.replace("title: 示例\n", "title: 示例\ntags: [a, b]\n")),
                text_hash(plain.replace("kind: feature_card\n", "tags: [a]\nkind: feature_card\n")),
                text_hash(chr(0xFEFF) + plain.replace("---\n", "---\ntags: [a]\r\n", 1)))
        ok(same == (text_hash(plain),) * 3
           and text_hash(plain) == "82f4a992de4ca9d00afb3ecd0880e88d13a61ea44464aedb5c78d2b247ea7a3d"
           and text_hash(plain + "```yaml\ntags: [a, b]\n```\n") != text_hash(plain),
           "evidence: 开头的 tags 行不进正文哈希——加一行、挪到最前、带 CRLF 与 BOM，算出来都与没有标签时相同；没有 tags 行的卡哈希钉死"
           "（= 0.3.11 算出来的那个），存量 evidence.json 不用重盖；正文围栏里以 tags: 开头的行照旧算（%s）" % (same,))
        # ---- 标签的校验：新写的卡（没盖过戳）没有 tags 或写错 → 开头不对，说明里给写法；--legacy 恢复时不要求（老卡才盖得回去）
        secs, link = skel.split("---\n\n", 1)[1], "见 [b](../../src.txt#L1-L1)。\n"
        fm = "kind: feature_card\ncard: w\ntitle: 示例\ntags: [示例, 取数]\n"

        def put(head, body=secs):
            """写一张开头是 head 的卡 → (现状, 全文)。"""
            text = "---\n" + head + "---\n\n" + body + link
            card.write_text(text, encoding="utf-8")
            LINE_CACHE.clear()
            return inspect(d, "knowledge/cards/w.md", "w", None), text

        got = [put(h)[0] for h in (fm.replace("tags: [示例, 取数]\n", ""),                 # 没写
                                   fm.replace("[示例, 取数]", "[只有一个]"),                # 1 个
                                   fm.replace("[示例, 取数]", "[a, b, c, d, e, f]"),        # 6 个
                                   fm.replace("[示例, 取数]", "[示例, " + "长" * 31 + "]"),   # 太长
                                   fm.replace("[示例, 取数]", "[示例, 〈主题词〉]"),           # 还是模板占位符
                                   fm.replace("tags: [示例, 取数]", "tags:\n  - 示例\n  - 取数"))]  # 多行的块列表
        why = ["开头的 front matter 缺 tags", "现在是 1 个", "现在是 6 个", "」太长", "「〈主题词〉」", "现在是 0 个"]
        ok(all(st[0] == "invalid" and want in st[3] and "tags: [人事, 导入导出]" in st[3] for st, want in zip(got, why)),
           "evidence: 新写的卡没有 tags、只有 1 个、6 个、太长、还是模板占位符、写成了多行的块列表 → 都是「开头不对」，"
           "说明点名是哪种、给出写法（%s）" % [st[3] for st in got])
        ok(put(fm.replace("[示例, 取数]", "[a, b, c, d, e]"))[0][0] == "unstamped"
           and inspect(d, "knowledge/cards/w.md", "w", None, legacy=True)[0] == "unstamped",
           "evidence: 5 个标签的卡是待盖戳；--legacy（evidence.json 丢了之后的恢复）不要求标签——加标签之前的老卡才盖得回去")
        # ---- 老卡（盖过戳、没有 tags 行）不拦只提醒；在开头补一行 tags 不算改卡——仍是新鲜、提醒消失、指纹不用重记
        _, text = put(fm.replace("tags: [示例, 取数]\n", ""))
        rec = {"card": text_hash(text), "evidence": evidence_of(d, text, "knowledge/cards/w.md")}
        st = inspect(d, "knowledge/cards/w.md", "w", rec)
        ok(st[0] == "fresh" and st[3] == TAG_NOTE,
           "evidence: 盖过戳、没有 tags 的卡是新鲜 + 说明「缺标签」——不拦，加标签之前盖的戳不该一升级都成「开头不对」（%s / %s）"
           % (st[0], st[3]))
        old9 = secs.split("## 10. ")[0]
        _, text9 = put(fm.replace("tags: [示例, 取数]\n", ""), old9)
        rec9 = {"card": text_hash(text9), "evidence": evidence_of(d, text9, "knowledge/cards/w.md")}
        st9 = inspect(d, "knowledge/cards/w.md", "w", rec9)
        ok(st9[0] == "fresh" and st9[3].startswith("老骨架") and st9[3].endswith(TAG_NOTE),
           "evidence: 九节老卡又没有标签——老骨架与缺标签两条提醒并排，都算新鲜、都不拦（%s）" % st9[3])
        _, text9t = put(fm, old9)
        st9t = inspect(d, "knowledge/cards/w.md", "w", rec9)
        ok(text9t != text9 and st9t[0] == "fresh" and TAG_NOTE not in st9t[3] and st9t[3].startswith("老骨架"),
           "evidence: 老卡在开头补一行 tags——标签不进指纹，记录不用重记就仍是新鲜、缺标签的提醒消失；九节的老卡也不因此要补两节（%s）"
           % st9t[3])
        put(fm.replace("[示例, 取数]", "[示例]"), old9)
        ok(inspect(d, "knowledge/cards/w.md", "w", rec9)[0] == "invalid",
           "evidence: 老卡补了 tags 但写错了（只有 1 个）→ 开头不对——不拦的只是「还没有标签」，写了就得写对")
        # ---- 卡片索引的原料：card_index 按路径列出卡片目录里每张卡的开头。孤儿卡、放错位置的卡照列——索引说的是盘上有什么；
        #      问题清单、索引自己、不是卡片的文件不进；不是 UTF-8 的卡标签取不出、位置照列
        put(fm)
        (d / "knowledge/cards/后 端").mkdir()
        (d / "knowledge/cards/后 端/a b.md").write_text(
            "---\nkind: feature_card\ncard: ab\ntitle: 甲 | 乙\ntags: [人事, 导入导出]\n---\n\n正文\n", encoding="utf-8")
        (d / "knowledge/cards/gbk.md").write_bytes(
            "---\nkind: feature_card\ncard: gbk\ntitle: 员工\n---\n\n正文\n".encode("gbk"))
        (d / "knowledge/cards/问题清单.md").write_text("| 卡片 | 问题 |\n", encoding="utf-8")
        (d / "knowledge/cards/stray/Huge.md").unlink()       # 4MB 出头、不是卡片：下面要读几遍目录，别拖着它
        (d / INDEX_NAME).write_text("# 知识卡片 · 索引\n", encoding="utf-8")
        rows = card_index(d)
        ok([(r[0], r[3]) for r in rows] == [("", "knowledge/cards/gbk.md"), ("big", "knowledge/cards/stray/Big.md"),
                                            ("w", "knowledge/cards/w.md"), ("ab", "knowledge/cards/后 端/a b.md")]
           and rows[0][1:3] == ("", []) and rows[2][1:3] == ("示例", ["示例", "取数"])
           and rows[3][1:3] == ("甲 | 乙", ["人事", "导入导出"]) and rows == card_index(d),
           "evidence: card_index 按路径列出卡片目录里每张卡的开头，跑两遍相同——放错位置的卡也列，问题清单、索引自己、不是卡片的文件不进；"
           "不是 UTF-8 的卡标签取不出、位置照列（%s）" % rows)
        page, u = index_page(rows), "%E5%90%8E%20%E7%AB%AF/a%20b.md"
        L = page.split("\n")
        ok(L[:2] == ["# 知识卡片 · 索引", ""] and "勿手改" in L[2]
           and L[4:7] == ["| 卡片 | 标题 | 标签 | 位置 |", "|---|---|---|---|", "| `` |  | — | [gbk.md](gbk.md) |"]
           and "| `ab` | 甲 \\| 乙 | 人事、导入导出 | [后 端/a b.md](%s) |" % u in L
           and "| `w` | 示例 | 示例、取数 | [w.md](w.md) |" in L and "| `big` |  | — | [stray/Big.md](stray/Big.md) |" in L,
           "cards: index_page 一张一行——功能 id、标题、标签、从索引出发的相对链接（中文与空格转义，体检的链接检查点得开）；"
           "标题里的竖线转义、没有标签写 —（%s）" % page)
        ok(page.endswith("## 标签 → 卡片\n\n- 人事：[`ab`](%s)\n- 取数：[`w`](w.md)\n- 导入导出：[`ab`](%s)\n- 示例：[`w`](w.md)\n" % (u, u))
           and index_page(list(reversed(rows))).split("\n## 标签 → 卡片")[1] == page.split("\n## 标签 → 卡片")[1]
           and index_page([r for r in rows if not r[2]]).endswith("## 标签 → 卡片\n\n（还没有带标签的卡）\n"),
           "cards: 文末按标签反查——标签按码点排、卡片按路径排，与行的先后无关；没有标签的卡不出现，一张带标签的卡都没有时写一句实话（%s）"
           % page[-200:])

        def on_disk():
            return (d / INDEX_NAME).read_text(encoding="utf-8") if (d / INDEX_NAME).exists() else ""

        ok(index_stale(d) and write_index(d) == (4, True) and on_disk() == page and not index_stale(d) and write_index(d) == (4, True),
           "cards: 索引还是别的抬头（上面写的那一行）→ 落后；write_index 重写落盘，之后与按盘上的卡重写出来的逐字相同就不算落后；"
           "再写一遍是同一个内容（幂等）")
        (d / INDEX_NAME).write_text(page + "手改的一行\n", encoding="utf-8")
        ok(index_stale(d) and write_index(d) == (4, True) and on_disk() == page and not index_stale(d),
           "cards: 索引被手改 → 落后；write_index 一次重写还原")
        (d / "knowledge/cards/后 端/a b.md").rename(d / "a b.keep")
        ok(index_stale(d) and write_index(d) == (3, True) and "| `ab` |" not in on_disk(),
           "cards: 卡被手删 → 落后；重写后没有它的行")
        (d / "a b.keep").rename(d / "knowledge/cards/后 端/a b.md")
        with _tmp("kw-selftest-nocard-") as e:
            (e / "knowledge/cards").mkdir(parents=True)
            ok(card_index(e) == [] and not index_stale(e) and write_index(e) == (0, False) and not (e / INDEX_NAME).exists(),
               "cards: 一张卡都没有、也没有索引——不落一份空的索引，也不算落后")
            (e / INDEX_NAME).write_text("# 知识卡片 · 索引\n\n旧内容\n", encoding="utf-8")
            ok(index_stale(e) and write_index(e) == (0, True) and not (e / INDEX_NAME).exists(),
               "cards: 卡都没了、引擎生成的索引还留着 → 落后；重写就是删掉它——不留一份指向已经不存在的卡的清单")
            (e / INDEX_NAME).write_text("# 旧的\n", encoding="utf-8")
            ok(index_stale(e) and "不是引擎生成的卡片索引" in _err(write_index, e)
               and (e / INDEX_NAME).read_text(encoding="utf-8") == "# 旧的\n",
               "review-fix-1215b: 卡都没了、手写的同名索引页不删——先让人改名挪走（空 rows 分支也过抬头检查）")
        if _NON_ROOT:
            (d / INDEX_NAME).chmod(0o000)
            try:
                ok(index_stale(d), "cards: 索引读不了（权限）当作落后——write_index 会说出原因，index_stale 自己不裸崩")
            finally:
                (d / INDEX_NAME).chmod(0o644)
            (d / "knowledge/cards/locked.md").write_text(
                "---\nkind: feature_card\ncard: lk\ntitle: 锁\n---\n正文\n", encoding="utf-8")
            (d / "knowledge/cards/locked.md").chmod(0o000)
            try:
                ok(any(r[3] == "knowledge/cards/locked.md" and r[:3] == ("", "", []) for r in card_index(d)),
                   "evidence: 读不了的卡（权限）位置照列——索引不少报一张盘上有的卡（%s）"
                   % [r[3] for r in card_index(d)])
            finally:
                (d / "knowledge/cards/locked.md").chmod(0o644)
    LINE_CACHE.clear()


def _t_registry(ok):
    """登记表认入口的写法、默认提议的功能 id、入口 id 与索引器取反行；外加读登记表、清单、配置的几处口径——手写数据与临时目录，不依赖夹具仓。"""
    def entry(mod):
        return {"id": mod + "|1", "handler": "UserController::getUser", "file": "src/%s/UserController.java" % mod,
                "line": 3, "trigger": "GET /u"}

    def g(**kw):
        base = {"id": "g", "module": ".", "group_name": "x.ts",
                "title": "x.ts", "entries": [], "files": [], "tier": None}
        base.update(kw)
        return base

    pgs = [g(id="r", module=".", group="x.ts", file="x.ts", _base="x.ts"),
           g(id="m", module="admin", group="admin/src/views/x.ts", file="admin/src/views/x.ts", _base="admin/src/views/x.ts")]
    _assign_pages(pgs)
    ok(pgs[0]["page"].endswith("/root/x.md") and pgs[1]["page"].endswith("/admin/src.views.x.md"),
       "pages: 文件组的页面名去掉源扩展名（.ts/.vue 不再带进文件名，也不会让 index.ts 与 index.vue 撞名）（%s | %s）"
       % (pgs[0]["page"], pgs[1]["page"]))

    groups = [{"tier": "t", "module": m,
               "entries": [entry(m)]} for m in ("a", "b")]
    index = entry_index(groups)
    feats, probs = check_registry({"features": [
                                  {"id": "x", "title": "X", "entries": [ref_of(entry("a"), index)]}]}, groups)
    ok(ref_of(entry("a"), index) == "src/a/UserController.java::getUser" and not probs["ambiguous"] and not probs["unknown"]
       and [g["module"] for g, _ in feats[0]["picked"]] == ["a"],
       "cards: 不同目录下的同名文件要写全路径「文件路径::入口名」才分得开（%s）" % feats[0]["refs"])
    _, probs = check_registry({"features": [{"id": "x", "title": "X", "entries": [
                              "UserController.java::getUser"]}]}, groups)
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
    # 不传 tiers 也照样查档名：没配 wiki.json 的仓库（tier_ids 给空）只能按入口组实际归的档核，不能只有 cards 命令拦
    one_ref = [ref_of(entry("svc"), ti)]

    def shapes(reg):                            # 修之前：tier 是列表、入口不是字符串都会裸崩
        try:
            return check_registry(reg, tg)
        except (AttributeError, TypeError, ValueError) as e:
            return "!!" + type(e).__name__, {}
    list_tier, p1 = shapes(
        {"features": [{"id": "x", "title": "X", "tier": ["backend"], "entries": one_ref}]})
    typo_tier, p2 = shapes(
        {"features": [{"id": "x", "title": "X", "tier": "backend2", "entries": one_ref}]})
    non_str, p3 = shapes(
        {"features": [{"id": "x", "title": "X", "entries": one_ref + [1, ""]}]})
    ok(not isinstance(list_tier, str) and p1["bad_tier"] == ["x → ['backend']"]
       and list_tier[0]["card"].startswith("knowledge/cards/backend/") and p2["bad_tier"] == ["x → backend2"]
       and typo_tier[0]["card"].startswith("knowledge/cards/backend/") and p3["unknown"] == ["x → 1", "x → ''"]
       and len(non_str[0]["picked"]) == 1 and typo_tier[0]["wrong"] and non_str[0]["wrong"] and list_tier[0]["wrong"]
       and not by_order[0]["wrong"],
       "cards: 登记表里 tier 不是字符串、档名拼错、入口不是字符串——都报出来，卡落回入口自己那一档，不落孤儿目录（%s | %s | %s）"
       % (list_tier, p2.get("bad_tier"), p3.get("unknown")))
    scalar, p4 = shapes(
        {"features": [{"id": "x", "title": 42, "entries": "get_items"}]})
    ok(not isinstance(scalar, str) and p4["unknown"] == ["x → 'get_items'"] and scalar[0]["refs"] == []
       and scalar[0]["title"] == "x" and scalar[0]["wrong"],
       "cards: entries 整个写成标量、title 不是字符串——记「登记表写错」，refs 归空、标题回落到 id，"
       "缺卡清单不再裸崩或把字符串逐字符印出来（%s）" % (scalar[0] if not isinstance(scalar, str) else scalar,))
    ok(non_str[0]["refs"] == one_ref,
       "cards: 手改进 entries 的数字/空串不再留在 refs 里——缺卡清单拼「入口」列时 join 不到 TypeError（%s）" % non_str[0]["refs"])
    empty_tier, p5 = shapes(
        {"features": [{"id": "x", "title": "X", "tier": "", "entries": one_ref}]})
    ok(not isinstance(empty_tier, str) and p5["bad_tier"] == ["x → "],
       "cards: 功能声明空串 tier 同样报 bad_tier——不报的话卡落在哪一档取决于 entries 顺序（%s）" % p5.get("bad_tier"))
    _, p6 = check_registry({"tiers": ["frontend"], "features": []}, tg)
    _, p7 = check_registry(
        {"tiers": ["fronted"], "features": []}, tg)      # 手滑拼错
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
        # 与 stacks.load_registry（栈登记表）重名，起个别名
        from .cards import load_registry as load_cards_registry
        (dr / "knowledge").mkdir()
        (dr / CARDS_NAME).write_text(
            '{"tiers": "frontend", "features": [], "skip": {}}', encoding="utf-8")
        msg = _err(load_cards_registry, dr)
        ok("tiers" in msg and "列表" in msg,
           "cards: 登记表的 tiers 写成字符串——读登记表时一句话拦下，不逐字符拆成档名、让 uncovered 静默归零（%s）" % msg)
        (dr / CARDS_NAME).write_text(
            '{"features": [], "skip": {"run": 5}}', encoding="utf-8")
        msg2 = _err(load_cards_registry, dr)
        ok("skip" in msg2 and "字符串" in msg2,
           "cards: skip 的理由写成数字——读登记表时一句话拦下，resolve 拼一句话时不 TypeError 裸崩（%s）" % msg2)
    from .render import topic_lines
    ok(topic_lines({("sql-migration", "."): 58, ("rust-tauri", "apps/desktop"): 140})
       == ["- rust-tauri · apps/desktop：140 个入口", "- sql-migration · （仓库根）：58 个入口"],
       "render: 候选主题入口多的在前，根模块显示成（仓库根）而不是一个孤零零的点")
    ok(topic_lines({("manual", "apps/x"): 3}) == ["- 手工登记的入口 · apps/x：3 个入口"],
       "render: manual 不是栈——用户点名的入口合成的组写成「手工登记的入口」")
    from .render import _modules_line, _stack_ignores
    ok(_modules_line(["a/x/f.py", "a/y/f.py", "b/f.py"], {"modules": ["a/x", "a/y", "b"], "ignore_globs": []})
       == "a（2 个模块）、b；共 3 个模块",
       "render: 说明里的模块行按一级目录归并、共几个——几十个 starter 不各占一项")
    ok(_stack_ignores({"ignore_globs": ["**/*.pb.go", ".codegraph/**", "graphify-out/**", ".claude/**", "legacy/**"]})
       == ["legacy/**"],
       "render: 说明里的忽略行只写用户自己加的——默认忽略项与本地索引目录是噪声，不进来")
    from .render import code_areas
    areas = code_areas(["db/migrations/V1__init.sql", "svc/pom.xml",
                       "api/a.proto"], {"modules": ["db", "svc", "api"]})
    ok(areas == ["db", "api"],
       "render: 只有迁移、proto 的模块也算有代码——它们的入口就在候选主题行里，不能从模块清单里掉出去；"
       "只有清单文件的模块不算；modules 写成字符串也认（%s）" % areas)
    ok(code_areas(["a/x.py"], {"modules": ["a", "a", {"path": "a"}]}) == ["a"],
       "render: modules 手写重复（字符串与对象混写同一个模块）先去重——归并计数不翻倍（%s）"
       % code_areas(["a/x.py"], {"modules": ["a", "a", {"path": "a"}]}))
    from . import stacks as stacks_mod
    with _tmp("kw-selftest-stack-") as tmp:
        (tmp / "stacks").mkdir()
        (tmp / "stacks" / "s.json").write_text(            # 手写的栈：页面 glob 写成了单个字符串
            '{"id": "s", "entry_exts": [".x"], "page_file_glob": "**/*.vue", "page_file_skip_glob": "**/Modal.vue", "entry_file_glob": "**/*Command.kt",'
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
            '{"id": "u", "entry_exts": [".x"], "imports": "flask", "entries": [{"kind": "scheduled", "source": "annot", "annotations": "Scheduled",'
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
        for want, text in (("annotations", '{"id": "v", "entry_exts": [".x"], "entries": [{"kind": "s", "source": "annot", "annotations": {"a": 1}}]}'),
                           ("fallback",
                            '{"id": "v", "entry_exts": [".x"], "entries": [{"kind": "s", "fallback": {"file_glob": "**/*.ts", "regexp": "x"}}]}'),
                           ("fallback",
                            '{"id": "v", "entry_exts": [".x"], "entries": [{"kind": "s", "fallback": "**/*.ts"}]}'),
                           ("fallback 的正则",
                            '{"id": "v", "entry_exts": [".x"], "entries": [{"kind": "s", "fallback": {"pattern": "(", "file_glob": "**/*.ts"}}]}'),
                           ("route", '{"id": "v", "entry_exts": [".x"], "entries": [{"kind": "http_route", "source": "route",'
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
        (tmp / "stacks" / "t.json").write_text(
            '{"id": "t", "entry_exts": [".x"], "entry_file_glob": {"glob": "**/x.kt"}}', encoding="utf-8")
        home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
        try:
            said = _err(load_registry)
        finally:
            stacks_mod.KW_HOME = home
        ok("entry_file_glob" in said and "t.json" in said,
           "stacks: 登记表里的 glob 写成了别的形状——给一句话，不悄悄当成没写（%s）" % said)
        (tmp / "stacks" /
         "t.json").write_text('{"id": "t", "languages": ["java"]}', encoding="utf-8")
        home, stacks_mod.KW_HOME = stacks_mod.KW_HOME, tmp
        try:
            said = _err(load_registry)
        finally:
            stacks_mod.KW_HOME = home
        ok("entry_exts" in said and "t.json" in said,
           "stacks: 栈没写 entry_exts——读登记表就一句话（少了它，认出这个栈的模块里所有文件都成了「没参与」，提示语却指向"
           "「还没登记的栈」）（%s）" % said)
        wrong = []                    # 手写的识别规则：漏了 file、规则列表写成了对象、正则写错
        for want, text in (("detect 第 1 条", '{"id": "r", "entry_exts": [".x"], "detect": [{"contains": "ember"}]}'),
                           ("detect 要是规则列表",
                            '{"id": "r", "entry_exts": [".x"], "detect": {"file": "**/x.ts", "contains": "ember"}}'),
                           ("detect 第 1 条的 contains",
                            '{"id": "r", "entry_exts": [".x"], "detect": [{"file": "**/x.ts", "contains": "emb("}]}'),
                           ("code_detect", '{"id": "r", "entry_exts": [".x"], "code_detect": ["from emb("]}')):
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
    page = missing_page([("big", "入口很多", 9, "、".join(
        "e%d" % i for i in range(9))), ("one", "入口一个", 1, "only")])
    ok("| `big` | 入口很多 | 9 | e0、e1、e2、e3、e4 …共 9 条 |" in page and "| `one` | 入口一个 | 1 | only |" in page,
       "cards: 缺卡清单的「入口」列只列前 5 个名字、其余写「共 N 条」——三百多个功能时这一列不再把文件撑到上百 KB（%s）"
       % page.strip().split("\n")[-2:])
    fake = {"tiers": [], "features": [{"id": "f%02d" %
                                       i, "title": "t%d" % i, "entries": ["e%d" % i]} for i in range(45)]}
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
          grp("f1", "index.vue", "ts-vue", "ui", "frontend",
              "ui/src/views/system/user/index.vue"),
          grp("f2", "index.vue", "ts-vue", "ui", "frontend", "ui/src/views/system/role/index.vue")]
    pkg = propose_by(bg, {"tiers": [{"id": "frontend"}, {
                     "id": "backend"}]}, _NoGraph(), ".", "package")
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
                     # 单段路由
                     fe_grp("r2", "ui/src/views/hr/emp/index.vue", "GET /pms")],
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
                     grp("k3", "XController", "java-spring", "a/svc",
                         "backend", "cn.demo.controller.admin.x::XController"),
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
        got, _, _ = scan_entries(
            d, ["Twins.java"], {"modules": [], "ignore_globs": []}, reg, None)
        ids = [e["id"] for g in got for e in g["entries"]]
    LINE_CACHE.clear()
    ok(len(ids) == 2 and len(set(ids)) == 2,
       "entries: 同一条触发在同一文件里出现两次，id 不重复——做差与归功能都不吞掉一条（%s）" % ids)
    g = _FakeGraph([])
    g.files = {}
    _, negs = indexer_skipped(["admin/src/views/build/index.vue",
                              "mysrc/build/util/Foo.java"], {"ignore_globs": []}, g)
    ok(negs == ["!**/src/views/build/", "!mysrc/build/"],
       "entries: .gitignore 取反行从名为 src 的那一段起，mysrc/ 这种只含 src 字样的整段放行（%s）" % negs)
    at_root = [{"tier": "t", "module": m, "entries": [{"id": m + "|1", "handler": "run", "file": f, "line": 1, "trigger": "run"}]}
               for m, f in ((".", "main.rs"), ("cmd", "cmd/main.rs"))]
    index = entry_index(at_root)
    refs = [ref_of(x["entries"][0], index) for x in at_root]
    feats, probs = check_registry(
        {"features": [{"id": "x", "title": "X", "entries": refs}]}, at_root)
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
    cd2 = _err(call_depth, {"call_depth": 2.9})      # 修之前：int() 静默截成 2
    cd3 = _err(call_depth, {"call_depth": True})     # 修之前：int(True) 当 1
    cd4 = _err(call_depth, {"call_depth": "3"})      # 修之前：字符串数字也认
    ok(call_depth({}) == 3 and call_depth({"call_depth": 2}) == 2
       and all("call_depth" in c for c in (cd, cd2, cd3, cd4)),
       "util: call_depth 手改成字符串、小数、true——读配置时一句话拦下（不 int() 静默截断），pages / brief 不裸崩（%s）" % cd2)
    with _tmp("kw-selftest-misc-") as d:
        (d / ".gitignore").write_bytes(b"**/.codegraph/**/\ngraphify-out/**/\n")
        (d / "knowledge/entries").mkdir(parents=True)
        (d / "knowledge/cards").mkdir()
        bad = ""
        empty = dict({k: "" for k in GROUP_SHAPE}, entries=[],
                     files=[])          # 键都在、类型都对，就是组里没有入口
        for body in ('{"groups": [{}]}', '{"groups": [{"entries": []}]}', '{"groups": [{"entries": [{"handler": null}]}]}',
                     stable_json({"groups": [empty]})):
            # 手改瘦身过的入口索引：组缺键、入口缺键、值的类型不对、空组
            (d / ENTRIES_NAME).write_text(body, encoding="utf-8")
            bad += _err(entry_groups, d)
        ok(gitignored(d, ".codegraph/") and gitignored(d, "graphify-out/") and bad.count("形状不对") == 4,
           "util: .gitignore 的 **/ 前缀、/** 与 /**/ 后缀都算同一项；入口索引缺键、类型不对、空组都给一句话，不给 KeyError / IndexError 堆栈（%s）"
           % bad[:60])
        # dir/*、dir/**/* 写法：git 同样忽略整个目录
        (d / ".gitignore").write_bytes(b".codegraph/*\ngraphify-out/**/*\n")
        ok(gitignored(d, ".codegraph/") and gitignored(d, "graphify-out/"),
           "util: .gitignore 写 dir/*、dir/**/* 也算忽略了该目录——不认的话 doctor 催用户改一个已经生效的文件")
        # groups 键被手改整个删掉
        (d /
         ENTRIES_NAME).write_text('{"kw_version": "0.3.1"}', encoding="utf-8")
        miss = _err(entry_groups, d)
        ok("groups 要是列表" in miss,
           "util: 缺 groups 键的入口索引不静默当空表——空表会让体检开「补栈识别」的错药方，而不是「重跑 entries --write」（%s）" % miss)
        (d / FINDINGS_NAME).write_bytes(b"| a | b |\r\n")
        open_section(d, ["x"])
        crlf = (d / FINDINGS_NAME).read_bytes()
        # GBK 的清单里留着没填的行
        gbk = b"| a | " + "（待补）".encode("gbk") + b" | | | |\n"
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
        # 只有 CR 的旧行尾
        (d / FINDINGS_NAME).write_bytes("| a | b |\r## 第 1 批 · x\r".encode("utf-8"))
        open_section(d, ["y"])
        cr = (d / FINDINGS_NAME).read_bytes()
        ok(b"\r" not in cr and "第 2 批".encode("utf-8") in cr,
           "findings: 只有 CR 的旧式行尾统一成 LF，批号接着往下数、不重复（%r）" % cr[-50:])
        (d / FINDINGS_NAME).write_bytes(("| a | %s | | | |\r| b | %s | | | |\r" %
                                         (PENDING, PENDING)).encode("utf-8"))
        ok(pending_findings(d, {"a", "b"}, {"a", "b"}) == ["a", "b"],
           "findings: 只有 CR 的行尾，读路径也分行——每一行的待补都认得出，不把后面的行并进第一行")
        # ---- 读路径：行的写法从宽、坏掉的文件从严。下面每一条修之前都把没填的卡报成「已填」
        for raw in (b"", b"\xef\xbb\xbf\r\n"):        # 被截空的清单；Windows 编辑器存出的空文件（只剩 BOM）
            (d / FINDINGS_NAME).write_bytes(raw)
            ok(pending_findings(d, {"a", "b"}, {"a", "b"}) == ["a", "b"],
               "findings: 清单被清空（%r）与清单不存在同口径——盖过戳且还在的卡全报待填，不报成全部已填、让记发现的义务静默丢失" % raw)
        (d / FINDINGS_NAME).write_text("| a | 已填 |\n | b | %s | | | |\n" %
                                       PENDING, encoding="utf-8")
        ok(pending_findings(d, {"a", "b"}, {"a", "b"}) == ["b"],
           "findings: 行首带空格的表格行照常渲染成表格，也照常算一行——不因为没顶格就报成已填")
        (d / FINDINGS_NAME).write_bytes(("| a | %s | | | |\r| b | %s | | | |\n" %
                                         (PENDING, PENDING)).encode("utf-8"))
        ok(pending_findings(d, {"a", "b"}, {"a", "b"}) == ["a", "b"],
           "findings: 混合行尾里夹着孤立的 CR 也照样分行——b 的待补不并进 a 那一行")
        (d / FINDINGS_NAME).write_text("| `a` | %s |\n| **b** | %s |\n| [c](cards/c.md) | %s |\n" % (PENDING, PENDING, PENDING),
                                       encoding="utf-8")
        ok(pending_findings(d, {"a", "b", "c"}, {"a", "b", "c"}) == ["a", "b", "c"],
           "findings: 卡片格加了反引号、加粗，或者写成了表格导航的链接——剥掉装饰、取链接文字，整行不因为对不上 id 就算已填")
        (d / FINDINGS_NAME).write_text("| a |\n| b | 没有新发现 |\n", encoding="utf-8")
        ok(pending_findings(d, {"a", "b"}, {"a", "b"}) == ["a"],
           "findings: 只写了卡片格的残行（连问题格都没有）算没记——问题一格空着都算，格都没有更该报")
        (d / FINDINGS_NAME).write_text("| a | 已填 |\n\n```\n| a | %s | | | |\n```\n" %
                                       PENDING, encoding="utf-8")
        ok(pending_findings(d, {"a"}, {"a"}) == [],
           "findings: 围栏里的行只是示例，不当活行——真行早就填掉的卡不永远报待填")
        (d / FINDINGS_NAME).write_text("| a |  | | | |\n| b | %s | | | |\n| c | %s | | | |\n" % (PENDING, PENDING),
                                       encoding="utf-8")
        ok(pending_findings(d, {"a", "b", "c"}, {"a", "b"}) == ["a", "b"],
           "findings: 问题一格留空也算没记；没盖戳的卡（不在盖过戳的那批里）清单里有它的行也不归这里报——它归「待盖戳」")
        (d / FINDINGS_NAME).unlink()
        (d / FINDINGS_NAME).symlink_to(d / "moved-away.md")        # 清单被挪走了，链接断着
        gone = _err(pending_findings, d, {"a"}, {
                    "a"}) + _err(open_section, d, ["x"])
        ok(gone.count("断掉的符号链接") == 2 and not (d / "moved-away.md").exists(),
           "findings: 问题清单是断掉的符号链接——读、写两条路径各报一句话；不照「还没有清单」处理，"
           "不然 --write 顺着链接把被指走的那份重新建出来（%s）" % gone[:60])
        (d / FINDINGS_NAME).unlink()
        # ---- 写路径
        (d / FINDINGS_NAME).write_text("| a | 已填 |\n\n```\n| b | %s |\n" %
                                       PENDING, encoding="utf-8")     # 文末的围栏没关：b 的待补行落在里面
        before = (d / FINDINGS_NAME).read_bytes()
        shut = _err(open_section, d, ["x"]) + \
            _err(pending_findings, d, {"a", "b"}, {"a", "b"})
        ok(shut.count("文末还开着围栏") == 2 and (d / FINDINGS_NAME).read_bytes() == before,
           "findings: 文末还开着围栏——写路径不追加（整节会落进代码块），读路径也不把围栏后面的待补行当成没有；"
           "两条路径各报一句话，让人先补上闭合（%s）" % shut[:40])
        (d / FINDINGS_NAME).write_text(
            "# 知识卡片 · 问题清单\n\n## 第 1 批 · a\n\n| a | 已填 |\n\n## 备注\n\n略。\n", encoding="utf-8")
        open_section(d, ["x"])
        ok("## 第 2 批 · x" in (d / FINDINGS_NAME).read_text(encoding="utf-8"),
           "findings: 批号只数「## 第 N 批」——人加的二级标题（## 备注）不占批号，下一批不跳号")
        # 混合行尾：批标题前面是孤立的 CR
        (d / FINDINGS_NAME).write_bytes("| a | 已填 |\r## 第 2 批 · a\n".encode("utf-8"))
        open_section(d, ["x"])
        ok("## 第 3 批 · x" in (d / FINDINGS_NAME).read_text(encoding="utf-8"),
           "findings: 批标题前面是孤立的 CR 也数得到——不再写出重号的批")
        (d / FINDINGS_NAME).write_bytes(b"\r\n")        # Windows 编辑器存出的空清单
        open_section(d, ["x"])
        rebuilt = (d / FINDINGS_NAME).read_bytes()
        ok(b"\r" not in rebuilt and rebuilt.startswith(HEAD.encode("utf-8")),
           "findings: 空白的清单（哪怕行尾是 CRLF）当作还没有清单——抬头与追加的一节都是 LF，不写出混合行尾")
        (d / FINDINGS_NAME).unlink()
        kept, findings_mod.ROW_HEAD = findings_mod.ROW_HEAD, findings_mod.ROW_HEAD + \
            ["备注"]     # 给清单加一列
        try:
            open_section(d, ["x"])
            widths = [len(_cells(ln)) for ln in (
                d / FINDINGS_NAME).read_text(encoding="utf-8").split("\n") if ln.startswith("|")]
        finally:
            findings_mod.ROW_HEAD = kept
        ok(widths == [6, 6, 6],
           "findings: 数据行的格数跟着表头走（ROW_HEAD 加一列：表头、分隔行、数据行都是 6 格），不再写死 5 格（%s）" % widths)
        if _NON_ROOT:              # root 不受权限位约束，「写不了」造不出来
            ro = d / "只读.txt"
            ro.write_text("旧\n", encoding="utf-8")
            ro.chmod(0o444)
            try:
                try:
                    denied = _err(write_if_changed, ro, "新\n")
                except OSError as e:          # 修之前：PermissionError 裸着冒出来
                    denied = "!!" + type(e).__name__
            finally:
                ro.chmod(0o644)
            ok("写不了" in denied and ro.read_text(encoding="utf-8") == "旧\n",
               "util: write_if_changed 写不了（只读权限）给一句话、文件不动——下游只认 KwError，26 个调用点不用各自包 OSError（%s）"
               % denied[:50])
        (d / "Order.java").write_text("a\nb\nc\n", encoding="utf-8")
        ol = ["a", "b", "c"]
        late, early = _fn("Order.java", "route", "/x", ol, r"^c$",
                          r"^c$"), _fn("Order.java", "route", "/x", ol, r"^a$", r"^a$")
        late.lang = early.lang = "java"
        g = _FakeGraph([late, early])            # 索引里行号大的那条先插入
        g.files, g.route_ref, g.calls = {}, {}, {}
        order, _, _ = scan_entries(d, ["Order.java"], {"modules": [], "ignore_globs": []}, [{"id": "s", "languages": ["java"], "entries": [
            {"kind": "http_route", "source": "route", "fallback": {"file_glob": "**/*.none", "pattern": "NEVER", "trigger": "{line}"}}]}], g)
        numbered = {e["line"]: e["id"].rsplit(
            "|", 1)[-1] for x in order for e in x["entries"]}
        (d / "Dup.ts").write_text('app.get("/users", h)\n', encoding="utf-8")
        both = [{"id": s, "languages": ["typescript"], "entries": [
            {"kind": "http_route", "source": "regex", "file_glob": "**/*.ts", "pattern": r'\.get\("(\S+)"', "trigger": "GET {m1}"}]}
            for s in ("stA", "stB")]                  # 两个同语言的栈都认下同一条入口
        twice, _, _ = scan_entries(
            d, ["Dup.ts"], {"modules": [], "ignore_globs": []}, both, None)
        across = sorted(e["id"].rsplit("|", 1)[-1]
                        for x in twice for e in x["entries"])
    LINE_CACHE.clear()
    ok(numbered == {1: "/x", 3: "/x#2"},
       "entries: 编号按行号排，不看索引里的插入顺序——索引重建后裸 id 与 #2 不对调（%s）" % numbered)
    ok(across == ["GET /users", "GET /users#2"],
       "entries: 两个栈认下同一条入口时 id 也不重复——编号跨组统一，做差与归功能才不吞掉一条（%s）" % across)


def _t_resolve(ok):
    """定目标：功能 id、入口、标题或入口里的词怎么对到登记表上。只在自己的临时目录里落登记表与入口索引，不依赖夹具仓与索引。"""
    def entry(fid, handler, line, trigger=""):
        return {"id": fid, "handler": handler, "file": "src/" + fid.split("|")[0], "line": line, "trigger": trigger}

    groups = [{"tier": "frontend", "module": "app", "entries": [
        entry("a.rs|1", "trash_plan", 1), entry("a.rs|2", "trash_restore", 2),
        entry("b.rs|1", "read_asset", 3), entry(
            "b.rs|2", "save_asset", 4), entry("b.rs|3", "show_window", 5),
        entry("c.rs|1", "Index", 6), entry("d.rs|1", "Index", 7),
        entry("routes.ts|1", "adminRoutes", 8,
              "POST /login"), entry("routes.ts|2", "adminRoutes", 9, "GET /me"),
        entry("Reward.java|1", "ReferralRewardExecutor::execute", 10),
        entry("svc/UserController.java|1",
              "UserController::getUser", 11),      # 不同目录下的同名文件
        entry("api/UserController.java|1", "UserController::getUser", 12),
        {"id": "root|1", "handler": "run", "file": "main.rs",
            "line": 13, "trigger": ""},      # 仓库根下的文件，与 cmd/main.rs 同名
        {"id": "cmd|1", "handler": "run",
            "file": "cmd/main.rs", "line": 14, "trigger": ""},
        entry("x.vue|1", "src/x.vue", 1)]}]     # 页面路由：处理函数一栏写的是页面文件的路径
    reg = {"tiers": ["frontend"], "features": [
        {"id": "trash", "title": "回收站", "entries": [
            "trash_plan", "trash_restore"]},
        {"id": "assets", "title": "配图资产", "entries": [
            "read_asset", "save_asset", "src/x.vue"]},
        {"id": "new-steps", "title": "新建 / 编辑 Steps", "entries": ["read_asset"]}], "skip": {"show_window": "纯窗口管理"}}

    def go(q, registry=reg, gs=groups):      # 一个词 → (种类, 功能 id, 入口给人看的名字)
        idx = entry_index(gs)
        features, _ = check_registry(registry, gs)
        kind, feats, hits = resolve(
            q, features, gs, idx, skip_map(registry, idx))
        return kind, [f["id"] for f in feats], [shown(e, idx) for _, e in hits]

    def said(q, registry=reg, gs=groups):    # 报告全文（卡一律按「还没有」算：只问、不碰夹具仓）
        idx = entry_index(gs)
        features, problems = check_registry(registry, gs)
        kind, feats, hits = resolve(
            q, features, gs, idx, skip_map(registry, idx))
        with _tmp() as root:                 # 空目录：卡一律「缺卡」
            return "\n".join(report(root, {}, q, kind, feats, hits, features, idx, problems, skip_map(registry, idx)))

    ok(go("trash") == ("feature", ["trash"], []), "resolve: 功能 id")
    ok(go("TRASH_RESTORE") == ("feature", ["trash"], [
       "trash_restore"]), "resolve: 入口名，大小写随手敲")
    ok(go("read_asset") == ("feature", [
       "assets", "new-steps"], ["read_asset"]), "resolve: 一条入口归在几个功能")
    ok(go("src/x.vue") == ("feature", ["assets"],
       ["src/x.vue"]), "resolve: 没有处理函数的入口写文件路径")
    ok(go("get /me") == ("new", [], ["adminRoutes GET /me"]), "resolve: HTTP 路由，大小写随手敲")
    ok(go("回收") == ("feature", ["trash"], []), "resolve: 标题里的词")
    ok(go("STEP") == ("feature", ["new-steps"], []), "resolve: id 里的词")
    ok(go("save_") == ("feature", ["assets"], [
       "save_asset"]), "resolve: 入口名里的词，对上已登记的功能")
    ok(go("show_window") == ("skipped", [], ["show_window"]), "resolve: 登记在 skip 里")
    ok(go("c.rs::Index") == ("new", [], ["Index"]), "resolve: 入口没归功能")
    ok('"entries": ["c.rs::Index"]' in said("c.rs::Index"),
       "resolve: 新登记的起手——带处理函数的入口直接带文件名，不怕以后别处重名")
    ok(go("Index") == ("ambiguous", [], ["Index", "Index"]), "resolve: 同名入口散在多个文件")
    ok(go("zzz") == ("none", [], []), "resolve: 都没找到")
    ok(go("POST /login") == ("new", [], ["adminRoutes POST /login"]),
       "resolve: HTTP 路由只报路由那一条，不带上同一个处理函数的别的路由")
    ok(go("ReferralReward") == ("new", [], [
       "ReferralRewardExecutor::execute"]), "resolve: 类名里的词，对到入口")
    ok(go("referralrewardexecutor::execute") == ("new", [], [
       "ReferralRewardExecutor::execute"]), "resolve: 带类名的入口名，大小写随手敲")
    ok(go("UserController.java::getUser") == ("ambiguous", [], ["UserController::getUser", "UserController::getUser"]),
       "resolve: 不同目录下的同名文件——只写文件名还是有歧义")
    ok(go("src/api/UserController.java::getUser") == ("new", [], ["UserController::getUser"]),
       "resolve: 不同目录下的同名文件——写全路径分得开")
    ok('"entries": ["src/api/UserController.java::getUser"]' in said("src/api/UserController.java::getUser"),
       "resolve: 新登记的起手——文件名分不开时直接给全路径")
    ok(go("./main.rs::run") == ("new", [], ["run"]),
       "resolve: 仓库根下的文件与别处的同名文件——写 ./main.rs::入口名分得开")
    ok('"entries": ["./main.rs::run"]' in said("./main.rs::run"),
       "resolve: 新登记的起手——仓库根下的文件给 ./ 开头的全路径")
    said_run = said("run")
    ok(go("run") == ("ambiguous", [], ["run", "run"]) and "- ./main.rs::run（main.rs:L13）" in said_run
       and "- cmd/main.rs::run（cmd/main.rs:L14）" in said_run,
       "resolve: 同名入口散在多个文件时，每一条都给出它自己分得开的写法，不让人去猜")
    ok([id_hint(x) for x in ("trash_restore", "Handlers::CreatePublication", "proto/billing/v1/billing.proto", "__",
                             "Handlers::URLSanitizer", "main.rs", "Dockerfile")]
       == ["trash-restore", "create-publication", "billing", "feature", "url-sanitizer", "main", "dockerfile"],
       "resolve: 入口名折成 id——连续大写与 cards 的提议折成同一个（URLSanitizer → url-sanitizer，不是 urlsanitizer）；"
       "仓库根下的文件与带目录的一样剥扩展名（main.rs → main）")

    # ---- 登记表写错了：入口显示成「还没归功能」时要说清是登记表的锅，别照起手再登记一个功能
    # Index 散在两个文件：cards 判这条 skip 有歧义、不算盖住了谁
    r_skip = {"skip": {"Index": "不立卡"}}
    # 拼错了：cards 判「认不出」，这条入口没归上
    r_typo = {"features": [
        {"id": "assets", "title": "配图资产", "entries": ["read_asst"]}]}
    ok(go("c.rs::Index", r_skip) == ("new", [], ["Index"]) and "登记表写错了" in said("c.rs::Index", r_skip)
       and "skip → Index" in said("c.rs::Index", r_skip) and "起手" not in said("c.rs::Index", r_skip),
       "resolve: skip 里的写法同名散在多个文件——不说「在 skip 里、从 skip 删掉它」，与 cards 同口径算没归功能，点出 skip → Index 写错了")
    ok(go("read_asset", r_typo) == ("new", [], ["read_asset"]) and "登记表写错了" in said("read_asset", r_typo)
       and "assets → read_asst" in said("read_asset", r_typo) and "起手" not in said("read_asset", r_typo),
       "resolve: 功能把入口拼错了（认不出）——入口显示成「还没归功能」时点名 assets → read_asst、先改登记表，不给人再登记一个功能的起手")
    far = said("c.rs::Index", {"features": [{"id": "x", "title": "X", "entries": [
               "no_such_handler"]}], "skip": {"run": "命令行"}})
    ok("起手可以这样" in far and "登记表写错了" not in far,
       "resolve: 登记表里认不出、有歧义的写法与这几条入口不相干时不在这里报——照常给起手"
       "（不然登记表里一处陈旧的写法就把所有新入口的起手都挡了；cards 命令、体检照旧报）")

    # ---- 同一个名字散在几个文件：路由、触发词也不例外，不并成一个建议功能
    extra = [{"tier": "frontend", "module": "web", "entries": [
        entry("a.ts|1", "loginA", 20, "POST /login"), entry("b.ts|1",
                                                            "loginB", 21, "POST /login"),    # 两个文件登记了同一条路由
        entry("deploy.ts|1", "", 22, "deploy"), entry(
            "ci.rs|1", "Deploy", 23),                      # 触发词与别处的入口名只差大小写
        {"id": "Sync|1", "handler": "", "file": "Sync", "line": 24,
            "trigger": ""},                 # 没有处理函数、仓库根下的文件就叫 Sync
        # 别处的处理函数叫 SYNC
        entry("Synced.rs|1", "SYNC", 25),
        entry("p.vue|1", "", 26, "/welcome"), entry("p.vue|2",
                                                    "", 27, "/about"),                   # 同一个页面文件的两条路由
        # 路径里带 ::
        {"id": "odd|1", "handler": "", "file": "docs/weird::name.md",
            "line": 28, "trigger": ""},
        {"id": "root-run|1", "handler": "run", "file": "run",
            "line": 29, "trigger": ""},           # 处理函数名恰好就是文件名
        entry("e.rs|1", "Index2", 30), entry("Baz.java|1", "Baz::bar",
                                             31),                         # 给「登记表的错误冲不冲着这条入口来」用
        {"id": "pa|1", "handler": "", "file": "proto/a/billing.proto",
            "line": 32, "trigger": "billing.proto"},    # 同名的两个文件、同一条触发词
        # 其中一个路径里带 ::
        {"id": "pw|1", "handler": "", "file": "proto/weird::name.proto", "line": 33, "trigger": "billing.proto"}]}]
    wide = groups + extra
    r_ci = {"features": [{"id": "ci", "title": "持续集成", "entries": ["Deploy"]}]}
    said_route = said("post /login", gs=wide)
    ok(go("post /login", gs=wide) == ("ambiguous", [], ["adminRoutes POST /login", "loginA", "loginB"])
       and "- routes.ts::adminRoutes（src/routes.ts:L8）" in said_route and "- a.ts::loginA（src/a.ts:L20）" in said_route,
       "resolve: 同一条路由登记在两个文件里、又都没归功能——报散在多个文件、各给带文件名的写法，不并成一个新功能的起手")
    ok(go("deploy", r_ci, wide) == ("feature", ["ci"], ["src/deploy.ts", "Deploy"])
       and go("Deploy", r_ci, wide) == ("feature", ["ci"], ["Deploy"]),
       "resolve: 触发词与别处的入口名只差大小写（deploy / Deploy）——两个都认，不因为命中了触发词就丢掉归着功能的那一个")
    r_login = {"features": [
        {"id": "login", "title": "登录", "entries": ["loginA"]}]}
    r_skip3 = {"skip": {"adminRoutes": "后台路由",
                        "a.ts::loginA": "登录", "b.ts::loginB": "登录"}}
    ok(go("post /login", r_login, wide) == ("feature", ["login"], ["adminRoutes POST /login", "loginA", "loginB"])
       and go("post /login", r_skip3, wide) == ("skipped", [], ["adminRoutes POST /login", "loginA", "loginB"]),
       "resolve: 触发词正好就是这个的，散在几个文件也不算歧义——有功能认领就报功能、全在 skip 里就报 skip，照常列出每一条的归宿"
       "（一条路由、一个注解在几个文件里各登记一次是常态，报成「带上文件名再点」反而把人拦住）")
    said_sync = said("sync", gs=wide)
    ok(go("sync", gs=wide) == ("ambiguous", [], ["Sync", "SYNC"])
       and "- Sync（Sync:L24）" in said_sync and "- Synced.rs::SYNC（src/Synced.rs:L25）" in said_sync
       and "Sync::" not in said_sync,
       "resolve: 同名入口散在多个文件时，没有处理函数的入口给文件路径——不给人一个它自己都认不出的「Sync::」")
    ok(go("c.rs::index") == ("new", [], ["Index"]) and go("SRC/API/USERCONTROLLER.JAVA::GETUSER") == ("new", [], ["UserController::getUser"]),
       "resolve: 带文件名的写法不分大小写也认——刚教人「带上文件名再点」，别因为大小写落空成「都没找到」、让人去重扫入口")
    ok("同一个触发词" in said_route and "同名入口散在多个文件" not in said_route and "同名入口散在多个文件" in said_run,
       "resolve: 散在几个文件的是同一个触发词（各是各的入口）时不说「同名入口」——说法对得上，才知道是带文件名点其中一个")
    said_bill = said("billing.proto", gs=wide)
    ok(go("billing.proto", gs=wide) == ("ambiguous", [], ["proto/a/billing.proto", "proto/weird::name.proto"])
       and "- proto/a/billing.proto（proto/a/billing.proto:L32）" in said_bill and "- proto/weird::name.proto（" not in said_bill
       and "`proto/weird::name.proto` 的路径里有 `::`，登记表认不出这种写法" in said_bill,
       "resolve: 歧义分支给的写法与起手同一套——路径里带 :: 的不列成「带上文件名再点」（照着点引擎认不出），另起一句说它登记表认不出")

    # ---- 登记表的错误是不是冲着这条入口来：认不出的带文件名的写法，名字要像、文件也要对得上
    # Index 有歧义：对到的是 c.rs、d.rs 那两条
    r_amb = {"features": [{"id": "x", "title": "X", "entries": ["Index"]}]}
    # 认不出：方法名相同、文件不同
    r_far = {"features": [
        {"id": "x", "title": "X", "entries": ["Foo.java::bar"]}]}
    r_near = {"features": [{"id": "x", "title": "X",
                            # 认不出：文件对得上、名字拼错了
                            "entries": ["Baz.java::barx"]}]}
    # 同上，仓库根下的文件写成 ./main.rs::入口名
    r_root = {"features": [
        {"id": "x", "title": "X", "entries": ["./main.rs::runx"]}]}
    ok("起手" in said("Index2", r_amb, wide) and "登记表写错了" not in said("Index2", r_amb, wide)
       and "起手" in said("Baz::bar", r_far, wide) and "登记表写错了" not in said("Baz::bar", r_far, wide),
       "resolve: 有歧义的写法只按它对到的入口判、认不出的带文件名的还要文件对得上——与这条入口不相干就照常给起手"
       "（按名字像不像乱认的话，别的类里同名的方法、名字相近的别的入口都会把它顶掉）")
    near = said("Baz::bar", r_near, wide)
    ok("登记表写错了" in near and "x → Baz.java::barx" in near and "入口 bar 可能本来就要归在" in near and "起手" not in near
       and "登记表写错了" in said("./main.rs::run", r_root, wide),
       "resolve: 认不出的写法文件对得上、名字拼错——算冲着这条入口来，点名是哪条入口、该改哪一处（./ 开头的全路径也算文件对得上）")
    tie = ["在 skip 里：理由甲" in said("show_window", {"skip": s}, wide) for s in
           ({"b.rs::show_window": "理由甲", "show_window": "理由乙"}, {"show_window": "理由乙", "b.rs::show_window": "理由甲"})]
    ok(tie == [True, True],
       "resolve: 几条 skip 写法盖住同一条入口——理由按写法的字母序取第一条，不看登记表里键的先后")

    # ---- 起手只收没归功能的入口；登记表认不出的写法不给人抄
    said_half = said("asset", {"skip": {"read_asset": "只读"}})
    ok('"entries": ["b.rs::save_asset"]' in said_half and "另有 1 条登记在不立卡的 `skip` 里" in said_half,
       "resolve: 对上的入口一部分在 skip 里、一部分没归功能——起手只收没归功能的，skip 里的另起一句提醒（登记表两边同时盖住就自相矛盾）")
    said_odd = said("docs/weird::name.md", gs=wide)
    ok('"entries": []' in said_odd and "`docs/weird::name.md` 的路径里有 `::`，登记表认不出这种写法" in said_odd
       and "同一个处理函数下的几条路由" not in said_odd and '"entries": ["run::run"]' in said("run::run", gs=wide),
       "resolve: 起手的建议写法以登记表认得出为准——路径里带 :: 的不给人抄（抄了 cards 报「认不出」），"
       "处理函数名恰好等于文件名的给 run::run")
    ok(go("src/p.vue", gs=wide) == ("new", [], ["src/p.vue /welcome", "src/p.vue /about"]),
       "resolve: 同一个页面文件的好几条路由——没有处理函数的入口按文件路径数重名、带上路由，不渲染成一样的两行")

    # ---- 对上功能时的报告：清单有上限；功能 id 重复时说清是登记表写错了
    ok("trash「回收站」｜ 入口 2 条：trash_plan、trash_restore" in said("trash") and "卡 knowledge/cards/frontend/app/trash.md：缺卡" in said("trash")
       and "登记在不立卡的 `skip` 里" in said("show_window"),
       "resolve: 对上功能、登记在 skip 里时的报告在自检里也渲染一遍（卡按「缺卡」算），不只靠夹具仓兜着")
    said_many = said("用户", {"features": [
                     {"id": "f%d" % i, "title": "用户管理 %d" % i, "entries": ["trash_plan"]} for i in range(30)]})
    ok(said_many.count("｜ 入口") == LISTED and "另有 %d 个，换个更具体的词" % (30 - LISTED) in said_many,
       "resolve: 标题里带这个词的功能很多——只列前 %d 个、其余报个数（每个都要读一次卡文件）" % LISTED)
    said_dup = said(
        "user-mgmt", {"features": [{"id": "user-mgmt", "title": "用户", "entries": ["trash_plan"]}] * 2})
    ok(said_dup.count("user-mgmt「用户」") == 2 and "登记表写错了：功能 id 重复（user-mgmt）" in said_dup,
       "resolve: 功能 id 重复——两段长得一模一样、用户无从点名，带一行「登记表写错了」")

    # ---- cmd_resolve 只读登记表与入口索引：临时目录里落这两样就够
    def full(e):                # 入口索引里一条入口的完整形状（util.ENTRY_SHAPE）
        return dict(e, kind="", title="", end_line=e["line"], handler_id="", signature="", has_doc=False, container=False, source="")

    def land(repo, gs, registry):
        def group(g):           # 入口索引里一个入口组的完整形状（util.GROUP_SHAPE）
            return dict(id="g", stack="", module=g["module"], group="", group_name="", title="", file="", files=[], page="x.md",
                        tier=g["tier"], entries=[full(e) for e in g["entries"]])
        (repo / ENTRIES_NAME).parent.mkdir(parents=True, exist_ok=True)
        (repo / ENTRIES_NAME).write_text(stable_json(
            {"groups": [group(g) for g in gs]}), encoding="utf-8")
        (repo / CARDS_NAME).write_text(stable_json(registry), encoding="utf-8")

    with _tmp() as repo:
        land(repo, wide, reg)

        def ran(*words):        # kw resolve <词>… → (退出码, stdout, stderr)
            return _streams(["resolve"] + list(words), repo)

        rc, out, err = ran("")
        ok(rc == 2 and "要点名功能" in err and not out and ran("  ")[0] == 2 and ran()[0] == 2
           and ran("", "trash")[:2] == (0, ran("trash")[1]),
           "resolve: 空词（shell 变量为空时混进来的）与没给词同样回「要点名功能」、退出码 2——不报成「都没找到」让人去重扫入口（rc=%s）" % rc)
        rc, out, _ = ran("trash", "zzz")
        ok(rc == 1 and out.index("【trash】") < out.index("\n\n【zzz】") and ran("trash", "assets")[0] == 0 and ran("trash", "save_")[0] == 0,
           "resolve: 给了几个词——每个词各报一段、空行隔开；都只对一个功能、对上的入口也都归了功能才退出码 0，"
           "有一个要用户点就退出码 1（rc=%s）" % rc)
        land(repo, wide, {"features": [
             {"id": "a1", "title": "配图", "entries": ["read_asset"]}]})
        rc, out, _ = ran("asset")
        ok(rc == 1 and "a1「配图」" in out and "save_asset" in out and "还没归功能" in out,
           "resolve: 一个词同时命中已归与没归功能的入口——退出码 1，与「入口没归功能 = 1」一致，按退出码走的写卡 agent 不会跳过登记（rc=%s）" % rc)
        land(repo, wide, {"features": [{"id": "a1", "title": "配图", "entries": [
             "read_asset"]}], "skip": {"save_asset": "只存不读"}})
        ok(ran("asset")[0] == 0,
           "resolve: 对上的入口归在功能里、或在不立卡的 skip 里，都算对上了——skip 是有意不立卡，不要用户再点什么，退出码 0")
        raw = io.BytesIO()
        # Windows 中文系统的重定向 / 管道就是这个编码
        gbk = io.TextIOWrapper(raw, encoding="gbk")
        try:
            with contextlib.redirect_stdout(gbk):
                rc = main(["resolve", "\U0001F600", "--repo", str(repo)])
        except UnicodeEncodeError:                             # 修之前：裸栈
            rc = -1
        gbk.flush()
        ok(rc == 1 and "都没有" in raw.getvalue().decode("gbk") and "\U0001F600" not in raw.getvalue().decode("gbk"),
           "cli: 非 UTF-8 的输出流碰到编不了的字符（emoji）换成 ? 照常出报告，不 UnicodeEncodeError 裸栈（rc=%s）" % rc)
        land(repo, wide, {"features": [
             {"id": "assets", "title": "配图资产", "tier": "api", "entries": ["read_asset"]}]})
        (repo / CONFIG_NAME).write_text('{"tiers": [', encoding="utf-8")
        rc, out, err = ran("read_asset")
        ok(rc == 3 and "wiki.json 坏了" in err and "登记表写错" not in out,
           "resolve: wiki.json 手改坏了——与 cards 同口径报「先修配置」、退出码 3，不把配置的锅记成「登记表写错」让人去改 cards.json（rc=%s）" % rc)


class _cached(object):
    """把手写的文件塞进行缓存：roles 的函数只读缓存里的行。用完清掉。"""

    def __init__(self, texts):
        self.texts = texts

    def __enter__(self):
        LINE_CACHE.update({(".", p, None): t.split("\n")
                          for p, t in self.texts.items()})

    def __exit__(self, *exc):
        for p in self.texts:
            LINE_CACHE.pop((".", p, None), None)


def _t_roles(ok):
    """认角色、选代表、统计同类的共识：手写的文件和节点，不碰磁盘上的索引。"""
    reg = [{"id": "java-spring", "entry_exts": [".java", ".kt"], "roles": [
        {"id": "controller", "display": "Controller",
            "match": [{"annotations": ["RestController"]}]},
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
                {"id": "x", "stack": "java-spring",
                    "match": [{"colour": "red"}]},
                {"id": "x", "stack": "java-spring",
                    "match": [{"suffix": "("}]},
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
    cfg = {"modules": [{"path": "svc", "stacks": [
        "java-spring", "ts-fastify"]}, {"path": "pkg", "stacks": []}]}
    rm2 = load_roles({"roles": [
                     {"id": "model", "stack": "java-spring", "match": [{"decl": ["record"]}]}]}, reg)
    with _cached(texts):
        mem, un, sk, _ = assign_roles(".", sorted(texts), cfg, rm2, stack_exts(
            reg), set(texts), {"svc/web/Routes.ts": {"http_route"}})

    def files_of(mid): return mem[("svc", mid)]["files"]
    ok(files_of("controller") == ["svc/api/AController.java", "svc/api/Both.java"] and files_of("model") == ["svc/model/Pt.java"]
       and files_of("route") == ["svc/web/Routes.ts"] and files_of("service") == ["svc/app/Svc.java"]
       and sorted(mem) == [("svc", "controller"), ("svc", "model"), ("svc", "route"), ("svc", "service")],
       "roles: 注解、声明形式、入口种类各认各的；一个文件只归第一个认它的角色；测试用例不进模板")
    ok(un == {"svc": {"web": ["svc/web/Other.java"]}} and dict(sk["svc"]) == {".py": 1},
       "roles: 没人认的进「没归角色」；语言不属于这个模块认出的栈的只记个数（%s %s）" % (un, sk))
    texts4 = dict(texts, **{"pkg/gen.py": "def g():\n    pass\n"})
    rm4 = load_roles({"roles": [{"id": "pytool", "stack": "java-spring",
                     "match": [{"glob": ["svc/tool.py", "pkg/**"]}]}]}, reg)
    with _cached(texts4):
        mem4, _, sk4, _ = assign_roles(".", sorted(
            texts4), cfg, rm4, stack_exts(reg), set(texts4), {})
    ok(mem4.get(("svc", "pytool"), {}).get("files") == ["svc/tool.py"]
       and mem4.get(("pkg", "pytool"), {}).get("files") == ["pkg/gen.py"] and not sk4,
       "roles: wiki.json 里纯 glob 的角色认得了模块栈不覆盖的语言、没认出栈的模块（%s %s）" % (sorted(mem4), sk4))
    rm5 = load_roles({"roles": [
                     {"id": "pytool", "stack": "java-spring", "match": [{"glob": ["svc/tool.py"]}]}]}, reg)
    with _cached(texts4):
        _, _, sk5, _ = assign_roles(".", sorted(
            texts4), cfg, rm5, stack_exts(reg), set(texts4), {})
    ok(not sk5,
       "roles: 模块一个栈都没认出来时不算「没参与」——否则加了任何一个点名角色，所有没认栈的模块都报一遍（%s）" % sk5)

    def ctl(ov): return load_roles({"roles": [dict({"id": "ctl2", "stack": "java-spring",
                                                    "match": [{"glob": "svc/api/AController.java"}]},
                                                   **({"overlap": ov} if ov else {}))]}, reg)
    with _cached(texts):
        mo, _, _, oo = assign_roles(".", sorted(texts), cfg, ctl(
            None), stack_exts(reg), set(texts), {})
        mc, _, _, oc = assign_roles(".", sorted(texts), cfg, ctl(
            "coexist"), stack_exts(reg), set(texts), {})
        mp, _, _, op = assign_roles(".", sorted(texts), cfg, ctl(
            "preempt"), stack_exts(reg), set(texts), {})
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
        _, _, _, ov_l = assign_roles(".", sorted(
            texts), cfg, lay_ok, stack_exts(reg), set(texts), {})
        _, _, _, ov_n = assign_roles(".", sorted(texts), cfg, ctl(
            None), stack_exts(reg), set(texts), {})
    bad_layer = _err(load_roles, {"roles": [{"id": "x", "stack": "java-spring", "kind": "role",
                                             "match": [{"glob": "**"}]}]}, reg)
    ok(not ov_l and bool(ov_n) and "只认 layer" in bad_layer,
       "roles: kind=layer 的分层角色与现有角色按路径重叠时不报重叠（不用每次都问用户覆盖还是共存）；kind 写错给一句话（%s / %s）"
       % (ov_l, bad_layer))
    ok(rel_path("svc/api/a/F.java", "svc") ==
       "api/a/F.java" and rel_path("x/F.java", ".") == "x/F.java", "roles: 模块相对路径")
    cvt = {"svc/api/UserConvert.java": "@Mapper\ninterface UserConvert {\n}\n",
           "svc/api/UserMapper.java": "@Mapper\ninterface UserMapper extends BaseMapper {\n}\n"}
    real = load_registry(["java-spring"])
    cfg_c = {"modules": [{"path": "svc", "stacks": ["java-spring"]}]}
    with _cached(cvt):
        mc, un_c, _, _ = assign_roles(".", sorted(cvt), cfg_c, load_roles(
            {}, real), stack_exts(real), set(cvt), {})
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
        bare = _FakeGraph(mk("a/A.ts", tA, ["a"]) + mk("a/B.ts",
                          tB, ["b", "bb"]) + mk("a/C.ts", tC, ["c", "cc", "ccc"]))
        ok(pick_representative(".", three, bare) ==
           "a/B.ts", "roles: 都没有注释时，取函数数最接近中位数的")
        docd = _FakeGraph(mk("a/A.ts", tA, ["a"]) + mk("a/B.ts", tB, ["b", "bb"]) + mk(
            "a/C.ts", tC, ["c", "cc", "ccc"], doc="有说明"))
        ok(pick_representative(".", three, docd)
           == "a/C.ts", "roles: 有注释的符号最多的优先")
    with _cached({"a/A.ts": tA, "a/Z.ts": tA.replace("a()", "z()")}):
        tie = _FakeGraph(
            mk("a/A.ts", tA, ["a"]) + mk("a/Z.ts", tA.replace("a()", "z()"), ["z"]))
        ok(pick_representative(
            ".", ["a/Z.ts", "a/A.ts"], tie) == "a/A.ts", "roles: 都一样时按路径字典序")
    peers = {("svc/dal/M%02d.java" % i): "package p;\n\n@Mapper\npublic interface M%02dMapper extends BaseMapper<X> {\n    void select();\n}\n" % i
             for i in range(9)}
    peers["svc/dal/RedisDAO.java"] = ("package p;\n\n/** 缓存访问对象 */\n@Repository\npublic class RedisDAO {\n"
                                      "    /** 取值 */\n    public String get() {\n        BIZ\n    }\n}\n")
    nodes = []
    with _cached(peers):
        for f, text in peers.items():
            ls = text.split("\n")
            cls = "RedisDAO" if "Redis" in f else f.rsplit("/", 1)[-1][:-5]
            nodes.append(_fn(
                f, "class", cls, ls, r"^public (?:interface|class) %s" % cls, r"^\}$", qn=cls))
            nodes.append(_fn(f, "method", "get" if "Redis" in f else "select",
                         ls, r"\b(?:get|select)\(", r"[;}]\s*$", qn=cls))
    js_files = {"j/a.js": "import request from '@/utils/request'\nexport function a() { return request({}) }\n",
                "j/b.js": "import request from '@/utils/request'\nexport const b = 1\n"}
    with _cached(js_files):
        f_js = dict(role_facts(".", "j", sorted(js_files),
                    "j/a.js", _FakeGraph([]), {}, []))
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
            node = _fn(path, "method", n, text.split("\n"),
                       r"    public .*\b%s\(" % n, r"^    \}$")
            node.sig = {"One": '(AService a, @Value("${t:}") String token)', "get": "ResponseEntity<Map<String, Object>> (@RequestParam String q)",
                        "Three": "(CService c)", "Two": "(BStore b)", "patch": "void ()", "toString": "String ()"}[n]
            nodes.append(node)
    deco = {n.id: {a} for n, a in zip(
        nodes, ["", "GetMapping", "", "", "PatchMapping", "Override"]) if a}
    js = ["m/One.java", "m/Three.java", "m/Two.java"]
    with _cached(dict(zip(js, [J1, J3, J2]))):
        facts = dict(role_facts(".", ".", js, "m/One.java",
                     _FakeGraph(nodes), deco, [("m/One.java", '@GetMapping("/a")')]))
    ok(facts["类注解"] == ["@RestController 3/3", "@RequestMapping 1/3", "@Validated 1/3"] and facts["类型"] == ["class 3/3"],
       "roles: 类注解几个里几个（%s）" % facts["类注解"])
    ok(facts["注入"] == ["*Service 2/3", "其它 2 项不足 2 个"],
       "roles: 注入按类型名归类，只出现一次的并起来（%s）" % facts["注入"])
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
    rn = _fn("r/d.rs", "function", "open",
             r.split("\n"), r"^pub fn open", r"^\}$")
    rn.sig, rn.deco = "() -> Result<()>", ["tauri::command"]
    with _cached({"r/a.ts": t, "r/c.go": g, "r/d.rs": r}):
        mixed = ["r/a.ts", "r/c.go", "r/d.rs"]
        f2 = dict(role_facts(".", ".", mixed, "r/a.ts", _FakeGraph(tn +
                  [gn, rn]), {}, [("r/a.ts", "GET /x"), ("r/a.ts", "POST /y")]))
        f3 = dict(role_facts(".", ".", mixed[:2], "r/a.ts", _FakeGraph(
            tn + [gn]), {}, [("r/a.ts", "GET /x"), ("r/a.ts", "POST /y")]))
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
                                         load_roles({}, two), stack_exts(
                                             two), {"m/A.vue", "m/N.nvue"},
                                         {"m/A.vue": {"page_file"}, "m/N.nvue": {"page_route"}})
    ok(sorted(mem3) == [("m", "page")] and mem3[("m", "page")]["files"] == ["m/A.vue", "m/N.nvue"]
       and mem3[("m", "page")]["role"]["match"] == [("entry_kind", ["page_route", "page_file"])] and not un3 and not sk3,
       "roles: 几个栈都定义的角色（page）留排在前面的栈的定义，后面的栈不覆盖；.nvue 页面不会被整个丢掉（%s %s %s）"
       % (sorted(mem3), un3, sk3))


def _t_roles_fix(ok):
    """2026-12-02 审查回修：不换签名就验得了的那部分（顶层类型、认法的取值、共识统计）。每条在回修前的引擎上都是红的。"""
    reg = [{"id": "java-spring", "entry_exts": [".java", ".kt"], "roles": []}]
    kd = lambda *lines: [(d["kind"], d["name"], d["anns"], d["supers"])
                         for d in type_decls(list(lines))]
    ok(kd("enum class OrderStatus {") == [("enum", "OrderStatus", [], [])] and kd("fun interface Handler {") == [("interface", "Handler", [], [])]
       and kd("public @interface MyAnno {") == [("interface", "MyAnno", [], [])]
       and [d["public"] for d in type_decls(["public @interface MyAnno {"])] == [True]
       and [d[1] for d in kd("class `fun interface` {")] == ["fun interface"]
       and [(d[0], d[1]) for d in kd("public enum State {", "    ON")] == [("enum", "State")],
       "roles: Kotlin 的 enum class / fun interface、Java 的 @interface、反引号名字各归各的种类，名字取真正的标识符"
       "（原来 enum class 读成「叫 class 的 enum」，后三种认不出）")
    role = lambda **m: load_roles(
        {"roles": [dict({"id": "r", "stack": "java-spring"}, **m)]}, reg)["java-spring"][0]
    user_status = {"kind": "enum",
                   "name": "UserStatus", "anns": [], "supers": []}
    enum_files = {"a/OrderStatus.kt": "enum class OrderStatus {\n    PENDING\n}\n",
                  "a/UserType.java": "public enum UserType {\n    A\n}\n"}
    with _cached(enum_files):
        hit = assign_roles(".", sorted(enum_files), {"modules": [{"path": "a", "stacks": ["java-spring"]}]},
                           load_roles({"roles": [
                                      {"id": "status", "stack": "java-spring", "match": [{"suffix": "Status$"}]}]}, reg),
                           stack_exts(reg), set(enum_files), {})
    ok(all(_fits(role(match=[{"suffix": p}]), "x.java", user_status, ()) for p in ("Status", "Status$", ".*Status$"))
       and not _fits(role(match=[{"suffix": "User"}]), "x.java", user_status, ())
       and sorted(hit[0]) == [("a", "status")] and hit[0][("a", "status")]["files"] == ["a/OrderStatus.kt"] and hit[1] == {"a": {".": ["a/UserType.java"]}},
       "roles: suffix 是「以它结尾」——Status、Status$、.*Status$ 三种写法都认，Kotlin 的枚举文件靠它也归得了角色"
       "（原来走 fullmatch，带 $ 的永远匹配不上；enum class 的名字读成了 class）（%s %s）" % (sorted(hit[0]), hit[1]))

    def sup(text): return [d[3] for d in kd(text)]
    ok(sup("class B(val g: (Long) -> Unit) : Base() {") == [["Base"]]
       and sup("class C(val m: Mapper = MapperImpl()) : Iface {") == [["Iface"]]
       and sup("class D(val m: Mapper) : Iface {") == [["Iface"]] and sup("data class Foo(val a: String) : Base(), Iface") == [["Base", "Iface"]]
       and sup("class Repo<T> where T : BaseEntity {") == [[]],
       "roles: Kotlin 的父类型从主构造的参数表之后找——带括号的参数（函数类型、默认值里的调用）也抹得干净；"
       "where 子句是类型参数的上界，不算继承（原来参数类型进了「继承/实现」）")
    ok(sup('@SuppressWarnings({"unused", "raw"}) public class FooController extends BaseController implements Bar {') == [["BaseController", "Bar"]]
       and [d[3] for d in kd(*(["class A extends B"] + ["// 说明 %d" % k for k in range(20)] + ["implements Compat {"]))] == [["B", "Compat"]]
       and sup("interface Port extends Base, Other {") == [["Base", "Other"]],
       "roles: 声明头取到收尾的 { 为止——声明行上注解参数里的花括号不算收尾，头超过 12 行也不截"
       "（原来这两种情况下 extends / implements 整个丢）")
    bleed = type_decls(['public record Req(@NotEmpty String name,',
                       '    @Email String email)', '@Controller', 'class FooController {', "}"])
    ok([d["anns"] for d in bleed] == [[], ["Controller"]] and "Email" not in {a for d in bleed for a in d["ann_at"]},
       "roles: 上一个声明的参数表以单独一行的右括号收尾、后面不空行时，向上扫描不越过它——它的参数注解不再成了下一个类的类注解"
       "（%s）" % [(d["anns"], d["ann_at"]) for d in bleed])
    nested = type_decls(
        ['@JsonSubTypes({', '    @JsonSubTypes.Type(value = Cat.class, name = "cat"),', '})', 'public abstract class Animal {', "}"])
    ann = lambda *lines: [d[2] for d in kd(*lines)]
    ok(ann('@Valid @PreAuthorize("@ss.hasPermission(1)") public class FooController {') == [["Valid", "PreAuthorize"]]
       and ann('@Named(value = "x", impl = @Impl(1)) public class Foo {') == [["Named"]]
       and [(d["anns"], d["ann_at"], d["line"]) for d in nested] == [(["JsonSubTypes"], {"JsonSubTypes": 1}, 4)]
       and ann('@file:JvmName("Util")', "package p", '@Foo(x = "\\") )")', "class C {") == [["Foo"]],
       "roles: 类注解里只有真挂在类上的——声明行与上方行里字符串中的 @、注解参数里嵌套的注解值、转义引号错位后扫到的 @file 都不算，"
       "出处行号也只记它们的")
    bom = chr(0xFEFF)
    ok([d[1] for d in kd(bom + "class Foo {")] == ["Foo"] and [n.name for n in record_decls([bom + "object Foo {"], set())] == ["Foo"],
       "roles: 第 1 行开头的 BOM 不挡声明（原来 ^ 锚定的正则过不了它，声明就在第 1 行的文件一个类型都认不出）")
    longr = ['public record R('] + ['    @NotNull String f%d,' %
                                    k for k in range(45)] + [')', '{', '}']
    ok([(n.name, n.start, n.end) for n in record_decls(longr, set())] == [("R", 1, len(longr) - 1)],
       "roles: record 的头再长也扫得到收尾的 {（原来只看 40 行，超过就没有节点、也不报）")
    ok(_share({"a": 9, "b": 8, "c": 7, "d": 6, "e": 5, "f": 4, "g": 1, "h": 1, "i": 1}, 40, cap=6, at_least=2) ==
       ["a 9/40", "b 8/40", "c 7/40", "d 6/40", "e 5/40", "f 4/40", "其它 3 项不足 2 个"]
       and _share(dict({k: 3 for k in "abcdefghi"}, j=1, k=1), 40, cap=6, at_least=2)[-2:] == ["等 3 项", "其它 2 项不足 2 个"]
       and _share({}, 0, cap=6, at_least=2) == [],
       "roles: 「其它 N 项不足 X 个」不占上限里的名额、也不让「等 N 项」把它数进去（原来满了上限时它消失，「等 1 项」指的就是它）")

    def rt(sig, lang): return _ret_type(*_sig_parts(sig)[1:], lang)
    ok(_type_key("UserDAO") == "*DAO" and _type_key("UserDto") == "*Dto" and _type_key("String") == "String" and _type_key("DTO") == "DTO"
       and rt("fun foo(x: Int): String", "kotlin") == "String" and rt("foo(x: Int): String", "kotlin") == "String"
       and rt("String foo(Int x)", "kotlin") == "String" and rt("void run()", "java") == "void",
       "roles: 全大写的后缀也归类（UserDAO 是 *DAO）；Kotlin 的签名不管长成哪种样子，返回类型都取得对"
       "（原来硬套 Java 的口径，读到的是 fun 或函数名）")
    ok(_split_params('@Value("\\"a,b\\"") String v, Map<String, X> m') == ['@Value("\\"a,b\\"") String v', 'Map<String, X> m']
       and _sig_parts('void f(@P("\\"(x") String s)') == ('@P("\\"(x") String s', 'void f', ''),
       "roles: 参数表与签名按最外层切开时，字符串里的转义引号不算字符串的结尾（与 _code_only 同一口径）")
    said = lambda raw, **kw: _err(load_roles,
                                  {"roles": [raw]}, reg, none="(没报错)", **kw)
    ok("要有 id" in said({"match": [{"glob": "**"}], "stack": "java-spring"})
       and "首位" in said({"id": "_x", "match": [{"glob": "**"}], "stack": "java-spring"})
       and "非空的 match" in said({"id": "x", "match": [], "stack": "java-spring"}),
       "roles: 忘写 id、id 不合法、没有认法——各报各的那一句（原来忘写 id 也说「id 只许小写字母…」）")
    ok("不认识的键" in said({"id": "x", "stack": "java-spring", "match": [{"glob": "**"}], "overlapp": "preempt"})
       and "写了两遍" in _err(load_roles, {"roles": [{"id": "x", "stack": "java-spring", "match": [{"glob": "a/**"}]},
                                                 {"id": "x", "stack": "java-spring", "match": [{"glob": "b/**"}]}]}, reg)
       and "不能写 overlap / kind" in said({"id": "x", "stack": "java-spring", "kind": "layer", "match": [{"suffix": "DO$"}]})
       and "decl" in said({"id": "x", "stack": "java-spring", "match": [{"decl": ["clas"]}]})
       and "entry_kind" in said({"id": "x", "stack": "java-spring", "match": [{"entry_kind": ["http_rout"]}]}),
       "roles: 角色里拼错的键、写了两遍的 id、非纯 glob 角色上的 kind、拼错的 decl 与入口种类——都报一句，不静默当作没写")
    ok(_fits(role(match=[{"annotations": ["@Service"]}]), "x.java", {"kind": "class", "name": "X", "anns": ["Service"], "supers": []}, ())
       and load_roles({"roles": [{"id": "x", "stack": "java-spring", "match": [{"entry_kind": ["http_route"]}]}]},
                      [{"id": "java-spring", "entry_exts": [".java"], "roles": [], "entries": [{"kind": "http_route"}]}])["java-spring"][0]["match"]
       == [("entry_kind", ["http_route"])],
       "roles: annotations 写成 @Service 也认（比对用简单名）；entry_kind 是登记表里有的种类就过")
    reg2 = [{"id": "alpha", "entry_exts": [".ts"], "roles": []},
            {"id": "zeta", "entry_exts": [".ts"], "roles": []}]
    rm = load_roles({"roles": [{"id": "legacy", "stack": "zeta", "match": [{"glob": "src/**"}]},
                               {"id": "api", "stack": "alpha", "match": [{"glob": "src/api/**"}]}]}, reg2)
    with _cached({"src/api/Old.ts": "export const r = 1;\n"}):
        got = sorted(assign_roles(".", ["src/api/Old.ts"], {"modules": [{"path": "src", "stacks": ["alpha", "zeta"]}]}, rm, stack_exts(reg2),
                                  {"src/api/Old.ts"}, {})[0])
    ok(got == [("src", "legacy")],
       "roles: 几个点名的 glob 角色抢同一个文件时，按它们在 wiki.json 里的先后认（原来按登记表里栈的先后）（%s）" % got)
    # ---- 共识统计
    one = "@Data\nclass %s {\n    public void run() {\n    }\n}\n"
    lombok = {"m/D1.java": "@Data\nclass D1 {\n    private Long id;\n\n    public void run() {\n    }\n}\n",
              "m/D2.java": one % "D2"}
    gen = [_node("m/D1.java", "method", "getId", 3, 3, "Long getId()", ["lombok"]),
           _node("m/D1.java", "method", "setId", 3, 3, "void setId(Long id)", ["lombok"])]
    real = [_node("m/D1.java", "method", "run", 5, 6, "void run()"),
            _node("m/D2.java", "method", "run", 3, 4, "void run()")]
    with _cached(lombok):
        lf = dict(role_facts(".", "m", sorted(lombok),
                  "m/D1.java", _FakeGraph(gen + real), {}, []))
    ok(lf["函数注解"] == [] and lf["返回类型"] == ["void 2"] and marks_of(gen[0], {}) == set()
       and marks_of(_node("m/A.rs", "function", "open", 1, 2, "", ["tauri::command"]), {}) == {"#[tauri::command]"},
       "roles: 注解处理器生成的成员（Lombok 的 getter：索引建了节点、源码里没有）不进共识——函数注解里不再有 #[lombok]，返回类型也不数它们；"
       "节点的 decorators 列只对 Rust 当属性读（%s %s）" % (lf["函数注解"], lf["返回类型"]))
    stale, prop, fld = (_node("m/S.java", "method", "gone", 99, 120, "void gone()"), _node("m/P.tsx", "property", "name", 2, 2, "name: string"),
                        _node("m/F.java", "field", "y", 2, 2))
    chk = _node("m/F.java", "method", "check", 4, 5,
                'void check(@PreAuthorize("@ss.hasPermission(\'x\')") String p)')
    fx = {"m/S.java": "class S {\n}\n", "m/P.tsx": "class P {\n  name = 1\n}\n",
          "m/F.java": "class F {\n  private X y;\n\n  void check() {\n  }\n}\n"}
    with _cached(fx):
        ff = dict(role_facts(".", "m", sorted(fx), "m/S.java", _FakeGraph([stale, prop, fld, chk]),
                             {prop.id: {"Input"}, fld.id: {"Resource"}, stale.id: {"Scheduled"}}, []))
    ok(ff["函数注解"] == [] and ff["返回类型"] == ["void 1"] and ff["参数注解"] == ["@PreAuthorize 1"] and ff["字段注解"] == ["@Input 1", "@Resource 1"]
       and ff["代表里没有的写法"] == ["字段上 @Input 1 处（P.tsx:L2）", "字段上 @Resource 1 处（F.java:L2）"],
       "roles: 索引过期（行范围伸到文件外面）的节点不进共识；参数注解不数签名字符串里的 @；字段注解也数 variable / constant / property"
       "（原来过期节点照数、参数注解里多出 @hasPermission、TS 的 property 不数）（%s %s %s %s）"
       % (ff["函数注解"], ff["返回类型"], ff["参数注解"], ff["字段注解"]))
    js = {"m/a.ts": "import a from 'v'\nimport b from 'v'\n" + "request({});\n" * 5 + "// request( 在注释里\n// import z from 'old'\n",
          "m/b.ts": "import c from 'v'\nconst g = import.meta.glob('**/*.vue')\nimport d from 'v'\nexport default function load() {}\n"}
    with _cached(js):
        jf = dict(role_facts(".", "m", sorted(js),
                  "m/a.ts", _FakeGraph([]), {}, []))
    ok(jf["导入来源"] == ["v 2"] and jf["调用的封装"] == ["request 1"] and jf["导出形式"] == ["export default 1"],
       "roles: 前端三行都数「有几个文件」，注释里的 import / 调用不算，字符串里的 /* 也不是注释"
       "（原来导入来源按 import 语句数、调用的封装按文件数，注释里的也算）（%s %s %s）" % (jf["导入来源"], jf["调用的封装"], jf["导出形式"]))

    def j(
        cls, param): return "@Service\nclass %s {\n    public %s(%s) {\n    }\n}\n" % (cls, cls, param)
    ij = {"m/A.java": j("A", "ASvc a"), "m/B.java": j("B", "BSvc b"), "m/C.java": j("C", "final CSvc c"), "m/D.java": j("D", "UserDAO dao"),
          "m/K.kt": "@Service\nclass K(val e: ESvc) {\n}\n"}
    ct = [_node(p, "method", p[2:-5], 3, 4, "(%s)" % v) for p, v in (("m/A.java", "ASvc a"), ("m/B.java", "BSvc b"), ("m/C.java", "final CSvc c"),
                                                                     ("m/D.java", "UserDAO dao"))]
    with _cached(ij):
        inj = dict(role_facts(".", "m", sorted(ij),
                   "m/A.java", _FakeGraph(ct), {}, []))["注入"]
    ok(inj == ["*Svc 3/4", "其它 1 项不足 2 个"],
       "roles: 注入不把参数上的 final 当成类型，全大写的后缀也归类，分母只数真走进了「注入」的文件（Kotlin 的进不了）"
       "（原来是 *Svc 2/5，final 成了一种注入）（%s）" % inj)


def _t_roles_fix_calls(ok):
    """2026-12-02 审查回修里签名跟着变的几处（record 的节点带路径、选代表收 deco）。
    单独成一步：回修前的引擎在这里是崩（参数个数不对），不是红，并进上一步会吞掉它后面用例的红。"""
    body, kept, used, *_ = _reg("class Foo {\n    int y;\n}\nrecord Point(int x) {\n}\n", "m/A.java", "java",
                                [("class", "Foo", r"^class Foo", r"^\}$")],
                                notes={"m/A.java::Point": ["记录上的说明"], "m/A.java::Foo": ["类上的说明"]})
    ok(used == {"m/A.java::Foo", "m/A.java::Point"} and "[补注]（m/A.java::Point）\n// 记录上的说明\n\nrecord $TYPE_NAME$(" in body,
       "roles: 写在 record 上的补注挂得上——record 的节点带文件路径，键是「路径::名字」，渲染在登记的 record 上方"
       "（原来节点不带路径，键成了「::Point」，补注对不上）（%s）" % sorted(used))
    ok([n.key for n in record_decls(["record Point(int x) {"], set(), "m/A.java")] == ["m/A.java::Point"],
       "roles: record_decls 把文件路径写进节点")
    one = "@Component\nclass %s {\n    %spublic void run() {\n    }\n}\n"
    three = {"m/A1.java": one % ("A1", ""), "m/A2.java": one %
             ("A2", ""), "m/B.java": one % ("B", "/** 说明 */\n")}
    ns = [_node("m/A1.java", "method", "run", 3, 4, "void run()"), _node("m/A2.java", "method", "run", 3, 4, "void run()"),
          _node("m/B.java", "method", "run", 4, 5, "void run()")]
    with _cached(three):
        got = pick_representative(".", sorted(three), _FakeGraph(ns), {ns[0].id: {
                                  "Scheduled"}, ns[1].id: {"Scheduled"}, ns[2].id: {"EventListener"}})
    ok(got == "m/A1.java",
       "roles: 选代表的「写法」里有函数上的注解——类声明一样时，同类里最多的那种注解组合当选（A1、A2 都是 @Scheduled，"
       "B 是带说明的少数派）（%s）" % got)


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
                 ("m:svc-test", "method", "t", "a.SvcTest::t",
                  "a/SvcTest.java", 4, 7, "", ""),
                 ("m:helper-test", "method", "t", "b.HelperTest::t",
                  "b/HelperTest.java", 4, 6, "", ""),
                 ("m:local-go", "method", "go", "a.Local::go",
                  "a/Local.java", 4, 6, "", ""),
                 ("m:helper-go", "method", "go", "b.Helper::go",
                  "b/Helper.java", 5, 7, "", "去干活"),
                 ("m:other-go", "method", "go", "b.Other::go",
                  "b/Other.java", 4, 6, "", ""),
                 ("m:other-guess", "method", "guess",
                  "b.Other::guess", "b/Other.java", 7, 9, "", ""),
                 ("m:impl-go", "method", "go", "b.Impl::go",
                  "b/Impl.java", 4, 6, "", ""),
                 ("m:base-creator", "method", "getCreator", "b.Base::getCreator", "b/Base.java", 4, 6, "", "")]
        for nid, kind, name, qn, path, s, e, sig, doc in nodes:
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, ?, ?, '[]')",
                         (nid, kind, name, qn, path, s, e, sig, doc))
        for path, cls, s in (("a/Svc.java", "Svc", 5), ("a/SvcTest.java", "SvcTest", 3), ("a/Local.java", "Local", 3),
                             ("b/Helper.java", "Helper", 4), ("b/HelperTest.java",
                                                              "HelperTest", 3), ("b/Other.java", "Other", 3),
                             # 类型节点：被调方所在的类靠它认
                             ("b/Impl.java", "Impl", 3), ("b/Base.java", "Base", 3), ("b/Bean.java", "Bean", 3)):
            conn.execute("insert into nodes values (?, 'class', ?, ?, ?, 'java', ?, 8, '', '', '[]')",
                         ("c:" + cls, cls, cls, path, s))
        conn.execute(
            "insert into edges values ('c:Bean', 'c:Base', 'extends', NULL, 1, 1, NULL)")
        sure, unsure = '{"confidence":0.9,"resolvedBy":"import"}', '{"confidence":0.65,"resolvedBy":"instance-method"}'
        edges = [("m:svc-run", "m:helper-go", sure, None),      # 另一个工程里的类，本文件里提到过：可信
                 # 同一个工程：讲得通，但置信度只有 0.65
                 ("m:svc-run", "m:local-go", unsure, None),
                 # 另一个工程、本文件里没出现过的类：按名字连错了
                 ("m:svc-run", "m:other-go", sure, None),
                 # 元数据读不出来：置信度不明，归 calls_weak
                 ("m:svc-run", "m:other-guess", "not json", None),
                 # 索引器合成的「接口方法 → 实现方法」
                 ("m:svc-run", "m:impl-go", None, "heuristic"),
                 # 继承来的成员：Base 没被提到，导入的 Bean 继承了它
                 ("m:svc-run", "m:base-creator", sure, None),
                 ("m:svc-test", "m:svc-run", sure, None), ("m:svc-test",
                                                           "m:helper-go", sure, None),   # 本文件的测试
                 # 别的文件的测试：只调了公共符号
                 ("m:helper-test", "m:helper-go", sure, None)]
        for s, t, meta, prov in edges:
            conn.execute(
                "insert into edges values (?, ?, 'calls', ?, 1, 1, ?)", (s, t, meta, prov))
        g = Graph(conn, d)
        ok(g.calls.get("m:svc-run") == {"m:helper-go", "m:impl-go", "m:base-creator"}
           and g.calls_weak.get("m:svc-run") == {"m:local-go", "m:other-go", "m:other-guess"}
           and g.callers.get("m:helper-go") == {"m:svc-run", "m:svc-test", "m:helper-test"}
           and g.callers_weak.get("m:local-go") == {"m:svc-run"},
           "codegraph: calls 边按可信度分两层——置信度低于 0.9 的、被调方所在的类在调用方文件里没出现又隔着工程的，"
           "不进调用链；提到过的、导入的类型的祖先、同一个工程里的、索引器合成的接口到实现留在调用链（%s / %s）"
           % (sorted(g.calls.get("m:svc-run", ())), sorted(g.calls_weak.get("m:svc-run", ()))))
        ok(set(g.closure(["m:svc-run"], 3)) == {"m:helper-go", "m:impl-go", "m:base-creator"},
           "codegraph: 沿 calls 边的可达只用可信的边（%s）" % sorted(g.closure(["m:svc-run"], 3)))
        entry = {"id": "x", "kind": "http_route", "trigger": "GET /x", "title": "", "file": "a/Svc.java", "line": 4, "end_line": 8,
                 "handler": "Svc::run", "handler_id": "m:svc-run", "signature": "void ()", "has_doc": False,
                 "container": False, "source": "codegraph:route"}
        group = {"id": "g", "stack": "java-spring", "module": "a", "tier": None, "group": "a::Svc", "group_name": "Svc",
                 "title": "Svc", "file": "a/Svc.java", "files": ["a/Svc.java"], "entries": [entry],
                 "page": "knowledge/entries/backend/a/Svc.md"}
        ctx = {"openapi": {}, "proto": {}, "pages": {},
               "by_handler": {}, "files": set()}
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
        conn.execute(
            "insert into nodes values ('c:PayApi', 'interface', 'PayApi', 'p.PayApi', 'x/PayApi.java', 'java', 4, 8, '', '', '[]')")
        conn.execute("insert into nodes values ('m:api-get', 'method', 'get', 'PayApi::get', 'x/PayApi.java', 'java', 7, 7, 'CommonResult<String> (@RequestParam(\"id\") Long id)', '', '[]')")
        conn.execute(
            "insert into nodes values ('c:PayApiImpl', 'class', 'PayApiImpl', 'p.PayApiImpl', 'x/PayApiImpl.java', 'java', 4, 9, '', '', '[]')")
        conn.execute("insert into nodes values ('m:impl-get', 'method', 'get', 'PayApiImpl::get', 'x/PayApiImpl.java', 'java', 6, 8, 'CommonResult<String> (Long id)', '', '[]')")
        conn.execute(
            "insert into edges values ('c:PayApiImpl', 'c:PayApi', 'implements', NULL, 4, 1, NULL)")
        REG = load_registry(["java-spring"])
        gf, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        fent = sorted((e["file"], e["trigger"])
                      for g in gf for e in g["entries"] if e["kind"] == "http_route")
        ok(("x/PayApiImpl.java", "GET /rpc/pay/get") in fent and not [x for x in fent if x[0] == "x/PayApi.java"],
           "entries: Feign 契约接口（@FeignClient）不再当成服务端路由——入口记在实现类上，触发词用接口注解里的路径，"
           "同一文件的常量解出来（%s）" % fent)
        # ---- 映射注解下面跟着数组式注解（Swagger 的 @Parameters({ … })）：回扫注解块不能把以 { 结尾的注解行当成边界，
        #      不然 @PutMapping 被挡在外面、触发词解不出来，实现类上就没有这个入口（芋道 16 个契约接口的 39 个方法）
        (d / "x/StockApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface StockApi {\n    String PREFIX = \"/rpc/pay\";\n\n"
            # 注解与声明同一行的成员：它不归下一个方法的注解块
            "    @GetMapping(PREFIX + \"/gone\") void gone();\n"
            "    @PutMapping(PREFIX + \"/stock\")\n    @Operation(summary = \"扣库存\")\n    @Parameters({\n"
            "            @Parameter(name = \"id\", required = true),\n            @Parameter(name = \"count\", required = true),\n"
            "    })\n    CommonResult<Boolean> stock(@RequestParam(\"id\") Long id, @RequestParam(\"count\") Integer count);\n}\n",
            encoding="utf-8")
        (d / "x/StockApiImpl.java").write_text("package p;\n\n@RestController\npublic class StockApiImpl implements StockApi {\n"
                                               "    @Override\n    public CommonResult<Boolean> stock(Long id, Integer count) {\n        BIZ\n"
                                               "    }\n}\n", encoding="utf-8")
        for row in (("c:StockApi", "interface", "StockApi", "p.StockApi", "x/StockApi.java", 4, 16),
                    ("m:api-stock", "method", "stock",
                     "StockApi::stock", "x/StockApi.java", 8, 14),
                    ("c:StockApiImpl", "class", "StockApiImpl",
                     "p.StockApiImpl", "x/StockApiImpl.java", 4, 9),
                    ("m:impl-stock", "method", "stock", "StockApiImpl::stock", "x/StockApiImpl.java", 5, 8)):
            conn.execute(
                "insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        conn.execute(
            "insert into edges values ('c:StockApiImpl', 'c:StockApi', 'implements', NULL, 4, 1, NULL)")
        gs, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        sent = sorted((e["file"], e["trigger"])
                      for g in gs for e in g["entries"] if e["file"] == "x/StockApiImpl.java")
        ok(sent == [("x/StockApiImpl.java", "PUT /rpc/pay/stock")],
           "entries: 契约方法的映射注解下面跟着 @Parameters({ … }) 这类数组式注解时，注解块照样收全——触发词解得出来，"
           "入口落在实现类上；注解与声明同一行的成员（`@GetMapping(…) void gone();`）照样是边界，它的映射不算到下一个方法头上（%s）" % sent)
        # ---- 映射写在契约的父接口上（芋道的 XxxApi extends XxxCommonApi，后者在公共包里）、契约里带映射的 default 方法：
        #      实现方法从祖先拿到触发词；实现类没覆写的 default 方法由契约自己应答——入口挂在声明它的接口节点上，每个契约只记一次
        #      （两个服务端实现类也只记一条）；覆写了的就只落实现类。`@GetMapping("select")` 这种不带斜杠的字面量补成 /select
        (d / "x/OrderCommonApi.java").write_text(
            "package p;\n\npublic interface OrderCommonApi {\n\n    String PREFIX = \"/rpc/order\";\n\n"
            "    @PostMapping(PREFIX + \"/cancel\")\n    CommonResult<Boolean> cancel(@RequestParam(\"id\") Long id);\n\n"
            "    @GetMapping(\"select\")\n    default CommonResult<String> select(@RequestParam(\"id\") Long id) {\n"
            "        return get(id);\n    }\n\n"
            "    @GetMapping(PREFIX + \"/gone\")\n    default CommonResult<String> gone() {\n        return null;\n    }\n}\n",
            encoding="utf-8")
        (d / "x/OrderApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface OrderApi extends OrderCommonApi {\n\n"
            "    String PREFIX = \"/rpc/order\";\n\n    @GetMapping(PREFIX + \"/get\")\n"
            "    CommonResult<String> get(@RequestParam(\"id\") Long id);\n}\n", encoding="utf-8")
        (d / "x/OrderApiImpl.java").write_text(
            "package p;\n\n@RestController\npublic class OrderApiImpl implements OrderApi {\n\n"
            "    @Override\n    public CommonResult<String> get(Long id) {\n        BIZ\n    }\n\n"
            "    @Override\n    public CommonResult<Boolean> cancel(Long id) {\n        BIZ\n    }\n\n"
            "    @Override\n    public CommonResult<String> gone() {\n        return null;\n    }\n}\n", encoding="utf-8")
        IMPL2 = ("package p;\n\n@RestController\npublic class OrderApiImpl2 implements OrderApi {\n\n"
                 "    @Override\n    public CommonResult<String> get(Long id) {\n        BIZ\n    }\n\n"
                 "    @Override\n    public CommonResult<Boolean> cancel(Long id) {\n        BIZ\n    }\n\n"
                 "    @Override\n    public CommonResult<String> gone() {\n        return null;\n    }\n}\n")
        (d / "x/OrderApiImpl2.java").write_text(IMPL2, encoding="utf-8")
        for row in (("c:OrderCommonApi", "interface", "OrderCommonApi", "p.OrderCommonApi", "x/OrderCommonApi.java", 3, 19),
                    ("m:common-cancel", "method", "cancel", "OrderCommonApi::cancel", "x/OrderCommonApi.java", 7, 8),
                    ("m:common-select", "method", "select", "OrderCommonApi::select", "x/OrderCommonApi.java", 10, 13),
                    ("m:common-gone", "method", "gone", "OrderCommonApi::gone", "x/OrderCommonApi.java", 15, 18),
                    ("c:OrderApi", "interface", "OrderApi", "p.OrderApi", "x/OrderApi.java", 4, 10),
                    ("m:order-get", "method", "get", "OrderApi::get", "x/OrderApi.java", 8, 9),
                    ("c:OrderApiImpl", "class", "OrderApiImpl", "p.OrderApiImpl", "x/OrderApiImpl.java", 4, 20),
                    ("m:impl-order-get", "method", "get", "OrderApiImpl::get", "x/OrderApiImpl.java", 6, 9),
                    ("m:impl-order-cancel", "method", "cancel", "OrderApiImpl::cancel", "x/OrderApiImpl.java", 11, 14),
                    ("m:impl-order-gone", "method", "gone", "OrderApiImpl::gone", "x/OrderApiImpl.java", 16, 19),
                    ("c:OrderApiImpl2", "class", "OrderApiImpl2", "p.OrderApiImpl2", "x/OrderApiImpl2.java", 4, 20),
                    ("m:impl2-order-get", "method", "get", "OrderApiImpl2::get", "x/OrderApiImpl2.java", 6, 9),
                    ("m:impl2-order-cancel", "method", "cancel", "OrderApiImpl2::cancel", "x/OrderApiImpl2.java", 11, 14),
                    ("m:impl2-order-gone", "method", "gone", "OrderApiImpl2::gone", "x/OrderApiImpl2.java", 16, 19)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        for src, dst in (("c:OrderApiImpl", "c:OrderApi"), ("c:OrderApiImpl2", "c:OrderApi"), ("c:OrderApi", "c:OrderCommonApi")):
            conn.execute("insert into edges values (?, ?, 'implements', NULL, 4, 1, NULL)", (src, dst))
        go, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        oent = sorted((e["file"], e["trigger"], e["handler"]) for g in go for e in g["entries"]
                      if e["kind"] == "http_route" and "/Order" in e["file"])
        ok(oent == [("x/OrderApiImpl.java", "GET /rpc/order/get", "OrderApiImpl::get"),
                    ("x/OrderApiImpl.java", "GET /rpc/order/gone", "OrderApiImpl::gone"),
                    ("x/OrderApiImpl.java", "POST /rpc/order/cancel", "OrderApiImpl::cancel"),
                    ("x/OrderApiImpl2.java", "GET /rpc/order/get", "OrderApiImpl2::get"),
                    ("x/OrderApiImpl2.java", "GET /rpc/order/gone", "OrderApiImpl2::gone"),
                    ("x/OrderApiImpl2.java", "POST /rpc/order/cancel", "OrderApiImpl2::cancel"),
                    ("x/OrderCommonApi.java", "GET /select", "OrderCommonApi::select")],
           "entries: 映射写在契约的父接口上（XxxApi extends XxxCommonApi）时，实现类的同名方法从祖先拿到触发词；契约里带映射、"
           "实现类没覆写的 default 方法由契约自己应答——入口挂在声明它的接口节点上，两个服务端实现类也只记一条；覆写了的只落实现类；"
           "@GetMapping(\"select\") 这种不带斜杠的字面量补成 /select（%s）" % oent)
        # ---- 祖先在仓库外（框架的监听接口：Flowable 的 ExecutionListener 这些）：索引里没有它的节点，连 extends 边都没有。
        #      登记表的 external_members 点名它的回调成员，声明里 implements 它的 *Listener.java 就出方法级入口，
        #      不用再靠 extra_entries 手工登记整文件；没点名的成员（helper）不算
        (d / "x/FlowListener.java").write_text(
            "package p;\n\n@Component\npublic class FlowListener implements ExecutionListener {\n"
            "    @Override\n    public void notify(DelegateExecution execution) {\n        BIZ\n    }\n\n"
            "    public void helper() {\n    }\n}\n", encoding="utf-8")
        for row in (("c:FlowListener", "class", "FlowListener", "p.FlowListener", "x/FlowListener.java", 4, 12),
                    ("m:flow-notify", "method", "notify", "FlowListener::notify", "x/FlowListener.java", 5, 8),
                    ("m:flow-helper", "method", "helper", "FlowListener::helper", "x/FlowListener.java", 10, 11)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        gx, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        xent = sorted((e["kind"], e["trigger"]) for g in gx for e in g["entries"] if e["file"] == "x/FlowListener.java")
        ok(xent == [("event_listener", "ExecutionListener notify")],
           "entries: 类 implements 的是仓库外的监听接口（索引里没有它的节点、没有边）时，照声明原文认、回调成员由登记表的 "
           "external_members 点名——出方法级入口，不再只能靠 extra_entries 手工登记整文件；没点名的成员不算（%s）" % xent)

        # ---- 守卫口径必须各分支一致（审查 2026-12-01 三条现行 bug）：实现契约的类叫 *Resource.java 时撞 override 的
        #      file_glob——契约接口不算监听器祖先，同一方法不再双记成 event_listener；索引不可用的兜底模式下，
        #      兜底正则同样不把 @FeignClient 契约记成服务端路由，而没有兜底正则的 feign/override 入口要在 skipped 里点名
        (d / "x/PayResource.java").write_text(
            "package p;\n\n@RestController\npublic class PayResource implements PayApi {\n"
            "    @Override\n    public CommonResult<String> get(Long id) {\n    }\n}\n", encoding="utf-8")
        conn.execute(
            "insert into nodes values ('c:PayRes', 'class', 'PayResource', 'p.PayResource', 'x/PayResource.java', 'java', 4, 7, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:res-get', 'method', 'get', 'PayResource::get', 'x/PayResource.java', 'java', 5, 6, '', '', '[]')")
        conn.execute(
            "insert into edges values ('c:PayRes', 'c:PayApi', 'implements', NULL, 4, 1, NULL)")
        gres, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                  {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        rent = sorted((e["kind"], e["trigger"])
                      for g in gres for e in g["entries"] if e["file"] == "x/PayResource.java")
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
        # ---- feign 的祖先遍历按广度：直接父级全认完才轮到祖父——同名方法时近的声明优先（与 Java 自己的解析顺序一致），
        #      深度优先 + setdefault 先写者胜会让祖父的旧路由压过直接父级
        (d / "x/P1.java").write_text(
            "package p;\n\npublic interface P1 {\n\n    @GetMapping(\"/v1/item\")\n"
            "    CommonResult<String> getItem(@RequestParam(\"id\") Long id);\n}\n", encoding="utf-8")
        (d / "x/P0.java").write_text(
            "package p;\n\npublic interface P0 {\n\n    @GetMapping(\"/v0/legacy\")\n"
            "    CommonResult<String> getItem(@RequestParam(\"id\") Long id);\n}\n", encoding="utf-8")
        (d / "x/P2.java").write_text("package p;\n\npublic interface P2 extends P0 {\n}\n", encoding="utf-8")
        (d / "x/WideApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface WideApi extends P1, P2 {\n}\n", encoding="utf-8")
        (d / "x/WideApiImpl.java").write_text(
            "package p;\n\n@RestController\npublic class WideApiImpl implements WideApi {\n\n"
            "    @Override\n    public CommonResult<String> getItem(Long id) {\n        BIZ\n    }\n}\n", encoding="utf-8")
        for row in (("c:P1", "interface", "P1", "p.P1", "x/P1.java", 3, 6),
                    ("m:p1-item", "method", "getItem", "P1::getItem", "x/P1.java", 5, 5),
                    ("c:P0", "interface", "P0", "p.P0", "x/P0.java", 3, 6),
                    ("m:p0-item", "method", "getItem", "P0::getItem", "x/P0.java", 5, 5),
                    ("c:P2", "interface", "P2", "p.P2", "x/P2.java", 3, 3),
                    ("c:WideApi", "interface", "WideApi", "p.WideApi", "x/WideApi.java", 4, 5),
                    ("c:WideApiImpl", "class", "WideApiImpl", "p.WideApiImpl", "x/WideApiImpl.java", 4, 9),
                    ("m:wide-impl-item", "method", "getItem", "WideApiImpl::getItem", "x/WideApiImpl.java", 7, 9)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        for src, dst in (("c:WideApiImpl", "c:WideApi"), ("c:WideApi", "c:P1"), ("c:WideApi", "c:P2"), ("c:P2", "c:P0")):
            conn.execute("insert into edges values (?, ?, 'implements', NULL, 4, 1, NULL)", (src, dst))
        gwd, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                 {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        went = [(e["file"], e["trigger"]) for g in gwd for e in g["entries"] if e["file"] == "x/WideApiImpl.java"]
        ok(went == [("x/WideApiImpl.java", "GET /v1/item")],
           "entries: feign 祖先按广度认——直接父级（P1）的映射压过更远祖先（P0 经 P2）的同名方法（%s）" % went)
        # ---- 忽略目录里的契约祖先（vendored 的公共包）不贡献触发词、也不替它登记 default 方法入口
        (d / "x/gen").mkdir()
        (d / "x/gen/VendCommonApi.java").write_text(
            "package p;\n\npublic interface VendCommonApi {\n\n    @GetMapping(\"/vend/abs\")\n"
            "    CommonResult<String> abs(@RequestParam(\"id\") Long id);\n\n"
            "    @GetMapping(\"/vend/def\")\n    default CommonResult<String> def() {\n        return null;\n    }\n}\n",
            encoding="utf-8")
        (d / "x/VendApi.java").write_text(
            "package p;\n\n@FeignClient(name = \"x-server\")\npublic interface VendApi extends VendCommonApi {\n}\n", encoding="utf-8")
        (d / "x/VendApiImpl.java").write_text(
            "package p;\n\n@RestController\npublic class VendApiImpl implements VendApi {\n\n"
            "    @Override\n    public CommonResult<String> abs(Long id) {\n        BIZ\n    }\n}\n", encoding="utf-8")
        for row in (("c:VendCommonApi", "interface", "VendCommonApi", "p.VendCommonApi", "x/gen/VendCommonApi.java", 3, 11),
                    ("m:vend-abs", "method", "abs", "VendCommonApi::abs", "x/gen/VendCommonApi.java", 5, 5),
                    ("m:vend-def", "method", "def", "VendCommonApi::def", "x/gen/VendCommonApi.java", 8, 10),
                    ("c:VendApi", "interface", "VendApi", "p.VendApi", "x/VendApi.java", 4, 4),
                    ("c:VendApiImpl", "class", "VendApiImpl", "p.VendApiImpl", "x/VendApiImpl.java", 4, 9),
                    ("m:vendimpl-abs", "method", "abs", "VendApiImpl::abs", "x/VendApiImpl.java", 7, 9)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        for src, dst in (("c:VendApiImpl", "c:VendApi"), ("c:VendApi", "c:VendCommonApi")):
            conn.execute("insert into edges values (?, ?, 'implements', NULL, 4, 1, NULL)", (src, dst))
        gvg, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                 {"ignore_globs": ["x/gen/**"], "modules": [{"path": "x", "stacks": ["java-spring"]}]},
                                 REG, Graph(conn, d))
        vent = [(e["file"], e["trigger"]) for g in gvg for e in g["entries"]
                if "Vend" in e["file"] or e["file"].startswith("x/gen/")]
        ok(vent == [],
           "entries: 忽略目录里的契约祖先（vendored 公共包）不贡献触发词、也不替它登记 default 方法入口（%s）" % vent)
        # ---- 嵌在别的类里的监听器类（type_decls 只认顶格的声明）也认得出 implements 的仓库外接口
        (d / "x/BatchListener.java").write_text(
            "package p;\n\npublic class BatchListener {\n\n"
            "    public static class InnerExecutionListener implements ExecutionListener {\n\n"
            "        @Override\n        public void notify(DelegateExecution execution) {\n            BIZ\n        }\n    }\n}\n",
            encoding="utf-8")
        for row in (("c:BatchListener", "class", "BatchListener", "p.BatchListener", "x/BatchListener.java", 3, 10),
                    ("c:InnerExecL", "class", "InnerExecutionListener", "p.BatchListener.InnerExecutionListener",
                     "x/BatchListener.java", 5, 9),
                    ("m:inner-notify", "method", "notify", "InnerExecutionListener::notify", "x/BatchListener.java", 7, 9)):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        gnl, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                 {"ignore_globs": [], "modules": [{"path": "x", "stacks": ["java-spring"]}]}, REG, Graph(conn, d))
        nent = [(e["kind"], e["trigger"], e["handler"]) for g in gnl for e in g["entries"] if e["file"] == "x/BatchListener.java"]
        ok(nent == [("event_listener", "ExecutionListener notify", "InnerExecutionListener::notify")],
           "entries: 嵌在别的类里的监听器类也认得出仓库外的监听接口（external_members 点名）——不再静默消失（%s）" % nent)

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
        conn.execute(
            "insert into nodes values ('r:pa', 'route', '/pack/a', '/pack/a', 'ui/router/index.ts', 'typescript', 7, 7, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('r:pb', 'route', '/pack/b', '/pack/b', 'ui/router/index.ts', 'typescript', 7, 7, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('c:pa', 'component', 'PackA', 'PackA', 'ui/views/PackA.vue', 'vue', 2, 3, '', '打包页 A', '[]')")
        conn.execute(
            "insert into nodes values ('c:pb', 'component', 'PackB', 'PackB', 'ui/views/PackB.vue', 'vue', 2, 3, '', '打包页 B', '[]')")
        guv, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
                                 {"ignore_globs": [], "modules": [
                                     {"path": "ui", "stacks": ["ts-vue"]}]},
                                 load_registry(["ts-vue"]), Graph(conn, d))
        vby = {e["trigger"]: e["handler"]
               for g in guv for e in g["entries"] if e["kind"] == "page_route"}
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
        conn.execute(
            "insert into nodes values ('c:NamedApi', 'interface', 'NamedApi', 'p.NamedApi', 'x/NamedApi.java', 'java', 4, 9, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:api-named', 'method', 'named', 'NamedApi::named', 'x/NamedApi.java', 'java', 6, 6, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:api-arr', 'method', 'arr', 'NamedApi::arr', 'x/NamedApi.java', 'java', 8, 8, '', '', '[]')")
        g2 = Graph(conn, d)
        trig = feign_triggers(d, g2.nodes["c:NamedApi"], g2, {})
        ok(trig.get("named") == "GET /named" and trig.get("arr") == "GET /arr1",
           "entries: 映射注解的 value=/path= 命名参数照常解出路径（produces 这些命名参数不当路径）、数组写法取第一条映射"
           "——不退注解原文、不拼出不存在的 /arr1arr2（%s）" % trig)

        # ---- _abstract_member 的括号配平不认字符串字面量：注解串里落单的「(」+ 脏的节点行范围，不能把抽象方法判成非抽象
        (d / "x/StrIfc.java").write_text(
            "interface StrIfc {\n    @RequestMapping(name = \"x(\", value = \"/y\")\n    void a();\n"
            "    default String label() {\n        return \"\";\n    }\n}\n", encoding="utf-8")
        conn.execute(
            "insert into nodes values ('c:StrIfc', 'interface', 'StrIfc', 'p.StrIfc', 'x/StrIfc.java', 'java', 1, 7, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:str-a', 'method', 'a', 'StrIfc::a', 'x/StrIfc.java', 'java', 2, 6, '', '', '[]')")
        ok(_abstract_member(Graph(conn, d), d, Graph(conn, d).nodes["c:StrIfc"], Graph(conn, d).nodes["m:str-a"]),
           "entries: _abstract_member 的括号配平剥掉字符串字面量——注解串里落单的「(」不再让头吞进后面的 default 方法，"
           "接口的抽象成员照常认出（覆写入口不静默漏）")

        # ---- annot 的空 languages 与其它 source 同口径：空 = 零命中，不是「不限语言」
        (d / "x/Job.java").write_text("package p;\n\nclass Job {\n    @Scheduled(fixedDelay = 5000)\n    void poll() {\n    }\n}\n",
                                      encoding="utf-8")
        conn.execute(
            "insert into nodes values ('c:Job', 'class', 'Job', 'p.Job', 'x/Job.java', 'java', 3, 6, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:job-poll', 'method', 'poll', 'Job::poll', 'x/Job.java', 'java', 4, 5, '', '', '[]')")
        conn.execute(
            "insert into unresolved_refs values ('m:job-poll', 'Scheduled', 'decorates')")

        def anno_reg(langs): return [{"id": "s", "languages": langs,
                                      "entries": [{"kind": "scheduled", "source": "annot", "annotations": ["Scheduled"]}]}]
        all_f = sorted(str(p.relative_to(d))
                       for p in d.rglob("*") if p.is_file())

        def got_annot(reg): return [e["trigger"] for g in scan_entries(d, all_f, {"ignore_globs": [], "modules": []},
                                                                       reg, Graph(conn, d))[0] for e in g["entries"]]
        ok(not got_annot(anno_reg([])) and got_annot(anno_reg(["java"])) == ["@Scheduled(fixedDelay = 5000)"],
           "entries: annot 入口在 languages 为空时零命中——与 route/decorator/feign/override/extends 同口径，"
           "注解撞名的别的语言不会被这个栈悄悄收走（%s / %s）" % (got_annot(anno_reg([])), got_annot(anno_reg(["java"]))))

        # ---- 兜底补录臂的 container 与索引臂同口径：索引漏掉的路由多半落在插件函数体内，不再是写死的 False
        (d / "src").mkdir(exist_ok=True)
        (d / "src/plug.ts").write_text(
            'export default (app) => {\n  app.get("/plug", async () => ({}));\n};\n', encoding="utf-8")
        conn.execute(
            "insert into nodes values ('f:plug', 'function', 'default', 'default', 'src/plug.ts', 'typescript', 1, 3, '', '', '[]')")
        all_f = sorted(str(p.relative_to(d))
                       for p in d.rglob("*") if p.is_file())   # 带上新写的 plug.ts
        gp, _, _ = scan_entries(d, all_f, {"ignore_globs": [], "modules": [{"path": "src", "stacks": ["ts-fastify"]}]},
                                load_registry(["ts-fastify"]), Graph(conn, d))
        pl = [(e["trigger"], e["container"], e["handler"])
              for g in gp for e in g["entries"] if e["file"] == "src/plug.ts"]
        ok(pl == [("GET /plug", True, "default")],
           "entries: 索引漏掉、兜底正则补上的路由按 resolve_route_handler 判容器——写在插件函数体内的标 container，"
           "页面按文件级算调用链，与索引臂同口径（%s）" % pl)

        # ---- 靠实现接口进来的回调（监听器、任务类）：方法上没有注解、名字与父类相同，只能按覆写认
        (d / "x/Parent.java").write_text(
            "package p;\n\ninterface Parent {\n    void onEvent();\n    default String label() {\n        return \"\";\n    }\n}\n", encoding="utf-8")
        (d / "x/MyListener.java").write_text("package p;\n\nclass MyListener implements Parent {\n    public void onEvent() {\n"
                                             "    }\n    public String label() {\n        return \"x\";\n    }\n    public void helper() {\n    }\n}\n", encoding="utf-8")
        (d / "x/FakeListener.java").write_text(
            "package p;\n\nclass FakeListener {\n}\n", encoding="utf-8")
        conn.execute(
            "insert into nodes values ('c:Parent', 'interface', 'Parent', 'p.Parent', 'x/Parent.java', 'java', 3, 8, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:parent-on', 'method', 'onEvent', 'p.Parent::onEvent', 'x/Parent.java', 'java', 4, 4, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:parent-label', 'method', 'label', 'p.Parent::label', 'x/Parent.java', 'java', 5, 7, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('c:MyListener', 'class', 'MyListener', 'p.MyListener', 'x/MyListener.java', 'java', 3, 11, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:listener-on', 'method', 'onEvent', 'MyListener::onEvent', 'x/MyListener.java', 'java', 4, 5, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:listener-label', 'method', 'label', 'MyListener::label', 'x/MyListener.java', 'java', 6, 8, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:listener-helper', 'method', 'helper', 'p.MyListener::helper', 'x/MyListener.java', 'java', 9, 10, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('c:FakeListener', 'class', 'FakeListener', 'p.FakeListener', 'x/FakeListener.java', 'java', 3, 4, '', '', '[]')")
        conn.execute(
            "insert into edges values ('c:MyListener', 'c:Parent', 'implements', NULL, 3, 1, NULL)")
        (d / "x/App.java").write_text(
            "package p;\n\n@SpringBootApplication\npublic class App {\n}\n", encoding="utf-8")
        conn.execute(
            "insert into nodes values ('c:App', 'class', 'App', 'p.App', 'x/App.java', 'java', 3, 5, '', '', '[]')")
        conn.execute(
            "insert into unresolved_refs values ('c:App', 'SpringBootApplication', 'decorates')")
        all_f = sorted(str(p.relative_to(d))
                       for p in d.rglob("*") if p.is_file())
        cfg_x = {"ignore_globs": [], "modules": [
            {"path": "x", "stacks": ["java-spring"]}]}
        gx, susp_x, _ = scan_entries(d, all_f, cfg_x, REG, Graph(conn, d))
        lent = [(e["kind"], e["handler"])
                for g in gx for e in g["entries"] if e["file"] == "x/MyListener.java"]
        app_pages = [g["page"] for g in gx if any(
            e["kind"] == "app_main" for e in g["entries"])]
        ok(app_pages and all(p.endswith("/App.md") for p in app_pages),
           "entries: 启动类的入口页按类名命名——注解挂在类上时入口节点就是那个类，不再退回成源文件路径（%s）" % app_pages)
        ok(lent == [("event_listener", "MyListener::onEvent")] and "x/FakeListener.java" in {s["file"] for s in susp_x},
           "entries: 实现 ApplicationListener 这类接口的回调按「覆写了父类成员」认出来——芋道的 18 个事件监听子类、"
           "Flowable 的监听器、Quartz 任务都靠它；类里的辅助方法不算，接口里给了实现的 default 方法也不算（%s）" % lent)
        # ---- 覆写认出的监听器要排除挂着路由注解的方法：Java 注解在 unresolved_refs(decorates) 里，
        #      节点的 deco 列表收不到——只看 deco 的话这个守卫对 Java 恒真空转，同一方法 http_route/event_listener 双记
        (d / "x/MapListener.java").write_text("package p;\n\nclass MapListener implements Parent {\n"
                                              "    public void onEvent() {\n    }\n}\n", encoding="utf-8")
        conn.execute(
            "insert into nodes values ('c:MapL', 'class', 'MapListener', 'p.MapListener', 'x/MapListener.java', 'java', 3, 5, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:map-on', 'method', 'onEvent', 'MapListener::onEvent', 'x/MapListener.java', 'java', 4, 5, '', '', '[]')")
        conn.execute(
            "insert into edges values ('c:MapL', 'c:Parent', 'implements', NULL, 3, 1, NULL)")
        conn.execute(
            "insert into unresolved_refs values ('m:map-on', 'GetMapping', 'decorates')")
        all_f = sorted(str(p.relative_to(d))
                       # 带上新写的 MapListener
                       for p in d.rglob("*") if p.is_file())
        gmap, _, _ = scan_entries(d, all_f, cfg_x, REG, Graph(conn, d))
        ok(not [e for g in gmap for e in g["entries"] if e["file"] == "x/MapListener.java"],
           "entries: 覆写认出的回调方法挂着 @GetMapping（注解在 unresolved_refs 里）时不再记成监听器——"
           "它是 HTTP 入口，http_route 那条已收（%s）"
           % [e["kind"] for g in gmap for e in g["entries"] if e["file"] == "x/MapListener.java"])
        # ---- modules 写成路径字符串（load_config 认的写法）：与 dict 空列表同款——模块在、一个栈都没认，
        #      候选入口被挡下点名，不是整批放行（字符串被 claimed 丢弃的话归属门全仓库失效）
        gstr, sstr, _ = scan_entries(
            d, all_f, {"ignore_globs": [], "modules": ["x"]}, REG, Graph(conn, d))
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
                    ("m:abs-update", "method", "updatePolling",
                     "AbstractPollScheduler::updatePolling", "x/AbstractPollScheduler.java", 4, 5),
                    ("m:abs-get", "method", "getPollInterval",
                     "AbstractPollScheduler::getPollInterval", "x/AbstractPollScheduler.java", 6, 8),
                    ("m:abs-task", "method", "pollTask", "AbstractPollScheduler::pollTask",
                     "x/AbstractPollScheduler.java", 9, 10),
                    ("m:abs-point", "method", "pollPoint", "AbstractPollScheduler::pollPoint",
                     "x/AbstractPollScheduler.java", 11, 11),
                    ("c:Tcp", "class", "TcpPollScheduler",
                     "p.TcpPollScheduler", "x/TcpPollScheduler.java", 3, 15),
                    ("m:tcp-task", "method", "pollTask",
                     "TcpPollScheduler::pollTask", "x/TcpPollScheduler.java", 4, 6),
                    ("m:tcp-point", "method", "pollPoint",
                     "TcpPollScheduler::pollPoint", "x/TcpPollScheduler.java", 7, 9),
                    ("c:Key", "class", "Key", "p.TcpPollScheduler::Key",
                     "x/TcpPollScheduler.java", 10, 14),
                    ("m:key-get", "method", "getPollInterval", "TcpPollScheduler::Key::getPollInterval", "x/TcpPollScheduler.java", 11, 13)):
            conn.execute(
                "insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, '', '', '[]')", row)
        conn.execute(
            "insert into edges values ('c:Tcp', 'c:Abs', 'extends', NULL, 3, 1, NULL)")
        gx, _, _ = scan_entries(d, sorted(str(p.relative_to(d)) for p in d.rglob(
            "*") if p.is_file()), cfg_x, REG, Graph(conn, d))
        hooks = [(e["kind"], e["handler"]) for g in gx for e in g["entries"]
                 if e["file"] == "x/TcpPollScheduler.java"]
        ok(hooks == [("event_listener", "TcpPollScheduler::pollPoint")],
           "entries: 覆写只认祖先的抽象成员、只看类自己的成员——覆写基类具体方法的模板步骤、嵌套类里同名的 getter 不算入口"
           "（芋道 IoT 的轮询调度器：6 条里只有 1 条是真的）（%s）" % hooks)
        cfg_x["suspect_ignore"] = ["x/FakeListener.java"]
        _, susp_y, _ = scan_entries(d, all_f, cfg_x, REG, Graph(conn, d))
        ok("x/FakeListener.java" not in {s["file"] for s in susp_y},
           "entries: wiki.json 的 suspect_ignore 认下「已核实、可忽略」的疑似漏识别——不再每次重跑都报一遍")

        def page_with(siblings):
            ctx2 = {"openapi": {}, "proto": {}, "pages": {
                "g": group}, "by_handler": {}, "files": set()}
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
                          "b/Api.java": "package b;\n\nimport a.Svc;\n\nclass Api {\n    void call() {\n        BIZ  // create\n    }\n}\n",
                          "ui/api/x.js": "export function create() {\n  return request({ url: '/x', method: 'post' })\n}\n"}.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        conn.execute(
            "insert into nodes values ('m:svc-create', 'method', 'create', 'a.Svc::create', 'a/Svc.java', 'java', 13, 15, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('m:api-call', 'method', 'call', 'b.Api::call', 'b/Api.java', 'java', 6, 8, '', '', '[]')")
        conn.execute(
            "insert into edges values ('m:api-call', 'm:svc-create', 'calls', ?, 5, 1, NULL)", (sure,))
        g2 = Graph(conn, d)
        LINE_CACHE.clear()
        all_files = sorted(str(p.relative_to(d))
                           for p in d.rglob("*") if p.is_file())
        ups, _, uts = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, ["create"], {"a/Svc.java"},
                               scope={"a"}, routes=["/x"], seeds={"create": ["m:svc-create"]})
        hit = sorted({r[0] for r in ups.get("create", [])})
        ok(hit == ["a/Peer.java", "b/Api.java"] and "b/Caller.java" not in hit and "a/SvcTest.java" not in hit
           and uts.get("create", {}).get("a/SvcTest.java") == 1,
           "brief: 上游调用点——名字只在这个功能所在的工程里找（别的工程里的同名方法不算），"
           "沿可信调用边真正调到入口的文件不限工程都算；测试文件另算（%s）" % hit)
        ok([r[0] for r in ups.get("/x", [])] == ["ui/api/x.js"],
           "brief: HTTP 入口的路由串到前端文件里搜——前端调用方跟后端不在一个工程，按名字搜不到（%s）" % ups.get("/x"))

        # ---- brief 路由匹配的三个洞：前缀遮蔽、占位符路由、seed 被 cap 挤掉
        (d / "ui/api/y.js").write_text(
            "export const updPw = () => request({ url: '/x/y/update-password' })\n"
            "export const upd = () => request({ url: '/x/y/update' })\n"
            "export const one = (id) => request({ url: '/x/y/item/' + id })\n", encoding="utf-8")
        (d / "ui/sv").mkdir(parents=True, exist_ok=True)
        (d / "ui/sv/App.svelte").write_text(
            "<script>\n  export const load = (id) => fetch('/x/z/' + id)\n</script>\n", encoding="utf-8")
        (d / "ui/old.html").write_text("<script>fetch('/x/z/' + id)</script>\n", encoding="utf-8")
        for i in range(10):        # 同名文本命中灌满 cap=8，挤不挤得掉 seed 一验便知
            (d / ("a/Noise%02d.java" % i)).write_text(
                "package a;\n\nclass Noise%02d {\n    void x() { create(); }\n}\n" % i, encoding="utf-8")
        (d / "a/Use.java").write_text(
            "package a;\n\nclass Use {\n    void x() { $helper(); }\n}\n", encoding="utf-8")
        LINE_CACHE.clear()
        all_files = sorted(str(p.relative_to(d))
                           for p in d.rglob("*") if p.is_file())
        ups2, _, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, [], set(),
                              routes=["/x/y/update", "/x/y/update-password", "/x/y/item/{id}", "/x/z/{id}"])
        rows2 = {k: [(f, ln) for f, ln, *_ in v] for k, v in ups2.items()}
        ok(rows2.get("/x/y/update") == [("ui/api/y.js", 2)] and rows2.get("/x/y/update-password") == [("ui/api/y.js", 1)],
           "brief: 一条路由是另一条的前缀时互不遮蔽——短路由不再把长路由的前端调用行记到自己名下（%s）" % rows2)
        ok(rows2.get("/x/y/item/{id}") == [("ui/api/y.js", 3)],
           "brief: 带占位符的路由搜第一个占位符前的静态前缀——前端写具体路径或拼接串也搜得到，"
           "不再断言式地报「没有出现」（%s）" % rows2.get("/x/y/item/{id}"))
        ok(rows2.get("/x/z/{id}") == [("ui/old.html", 1), ("ui/sv/App.svelte", 2)],
           "brief: 前端源文件按扩展名认（.svelte/.html 也搜）——lang_of 不认的文件不再整个跳过，"
           "svelte 前端的调用方不再断言式地报「没有出现」（%s）" % rows2.get("/x/z/{id}"))
        ups3, more3, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, ["create"], {"a/Svc.java"},
                                  scope={"a"}, seeds={"create": ["m:svc-create"]})
        ok(any(f == "b/Api.java" for f, *_ in ups3.get("create", [])),
           "brief: 沿可信调用边找到的调用方不占 cap 名额——8 条以上同名文本命中挤不掉跨工程的真调用方（%s）"
           % sorted(f for f, *_ in ups3.get("create", [])))
        ok(more3.get("create") == 3,
           "brief: 同名文本命中被 cap 截断时带出截掉的数量——只列 8 行、看似全集比少列更误导（%s）" % more3)
        ups4, _, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, ["create"], {"a/Svc.java"},
                              cap=50, seeds={"create": ["m:svc-create"]})
        api_rows = [ln for f, ln, *
                    _ in ups4.get("create", []) if f == "b/Api.java"]
        ok(len(api_rows) == 1,
           "brief: 文本命中（记调用行）与 seed（记所在函数起始行）指到同一调用方时只出一行——按 文件+所在函数 去重（%s）"
           % api_rows)
        ups5, _, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, [
                              "$helper"], set(), scope={"a"})
        ok([(f, ln) for f, ln, *_ in ups5.get("$helper", [])] == [("a/Use.java", 4)],
           "brief: $ 开头的名字也搜得到——边界用索引层同款 lookaround，\\b 对它的左边界永远不成立（%s）"
           % ups5.get("$helper"))

        # ---- 占位符路由的三个尾巴：前缀以 / 结尾时右边界把具体路径挡掉；占位符在第一段时前缀只剩 /；同前缀的两条路由共用一桶
        (d / "ui/api/z.js").write_text(
            # 具体路径：/x/y/item/{id}
            "export const a = () => request({ url: '/x/y/item/42' })\n"
            # 模板串：/x/y/item/{id}/roles
            "export const b = () => request({ url: `/x/y/item/${id}/roles` })\n"
            # 拼接串：分不清是哪条
            "export const c = () => request({ url: '/x/y/item/' + id + '/roles' })\n"
            # 只有一个斜杠：不是 /{module}/x 的调用
            "export const d = () => import('@/api/')\n"
            "export const e = () => request({ url: '/x/y/item/7' })\n", encoding="utf-8")
        LINE_CACHE.clear()
        all_files = sorted(str(p.relative_to(d))
                           for p in d.rglob("*") if p.is_file())
        ups6, _, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, [], set(),
                              routes=["/x/y/item/{id}", "/x/y/item/{id}/roles", "/{module}/x"])
        rows6 = {k: [(f, ln) for f, ln, *_ in v] for k, v in ups6.items()}
        ok(rows6.get("/x/y/item/{id}") == [("ui/api/y.js", 3), ("ui/api/z.js", 1), ("ui/api/z.js", 3), ("ui/api/z.js", 5)],
           "brief: 占位符路由的前缀以 / 结尾时不加右边界——前端写具体路径（'/x/y/item/42'）也搜得到；"
           "对不上整条路由的拼接串几条共用前缀的路由都列（%s）" % rows6.get("/x/y/item/{id}"))
        ok(rows6.get("/x/y/item/{id}/roles") == [("ui/api/y.js", 3), ("ui/api/z.js", 2), ("ui/api/z.js", 3)],
           "brief: 共用静态前缀的两条路由按整条路由分命中——对得上整条的只归它（模板串里的 /roles 归带 /roles 的那条），"
           "不再两节一模一样（%s）" % rows6.get("/x/y/item/{id}/roles"))
        ok(rows6.get("/{module}/x") == [],
           "brief: 占位符在第一段的路由没有可搜的静态前缀，不搜——前缀 / 会把前端文件里所有斜杠都算成调用方（%s）"
           % rows6.get("/{module}/x"))
        # ---- seed 去重：同一个处理函数登记成两条入口（seeds 里同一个 id 两遍）、两个处理函数共用一个调用方，都只出一行
        conn.execute("insert into nodes values ('m:svc-create2', 'method', 'create2', 'a.Svc2::create2', 'a/Svc2.java',"
                     " 'java', 3, 5, '', '', '[]')")
        conn.execute(
            "insert into edges values ('m:api-call', 'm:svc-create2', 'calls', ?, 5, 1, NULL)", (sure,))
        LINE_CACHE.clear()
        ups7, _, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, Graph(conn, d), ["create2"], set(),
                              seeds={"create2": ["m:svc-create", "m:svc-create", "m:svc-create2"]})
        ok([(f, ln) for f, ln, *_ in ups7.get("create2", [])] == [("b/Api.java", 6)],
           "brief: 沿调用边找到的调用方去重到底——同一个 id 两遍、两个处理函数共用一个调用方，都只出一行（%s）"
           % ups7.get("create2"))
        # ---- 上游调用点只讲别的文件：处理函数所在的文件整个不算（页面路由型入口别把自己组件的声明行当调用方），
        #      同文件里的调用也不列。口径从来如此——后端入口的登记文件就是处理函数所在的文件
        conn.execute("insert into nodes values ('m:page-x', 'function', 'PageX', 'PageX', 'ui/src/views/PageX.ts',"
                     " 'ts', 1, 1, '', '', '[]')")
        for rel, text in {"ui/src/views/PageX.ts": "export function PageX() { return 1 }\n"
                          "export function sibling() { return PageX() }\n",
                          "ui/src/router.ts": "export const routes = [{ path: '/p', component: PageX }]\n",
                          "ui/src/other.ts": "export const go = () => PageX()\n"}.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        LINE_CACHE.clear()
        all_files = sorted(str(p.relative_to(d))
                           for p in d.rglob("*") if p.is_file())
        ups8, _, _ = upstream(d, all_files, {"call_depth": 3, "ignore_globs": []}, Graph(conn, d), ["PageX"],
                              {"ui/src/router.ts", "ui/src/views/PageX.ts"}, scope={"ui"})
        ok([(f, ln) for f, ln, *_ in ups8.get("PageX", [])] == [("ui/src/other.ts", 1)],
           "brief: 上游调用点只列别的文件——入口登记的文件、处理函数所在的文件都不算，同文件里的调用也不列（%s）"
           % ups8.get("PageX"))

        # ---- brief 入口表：两条入口共用一个 handler 时带上触发词，两行不再逐字相同
        from .brief import brief
        feat = {"id": "user", "title": "用户`列表\n(旧)", "card": "knowledge/cards/user.md", "picked": [
            ({"page": "knowledge/entries/a/simple.md"},
             {"handler": "UserController::getSimpleUserList", "trigger": "GET /a/list-all-simple",
              "signature": "", "file": "a/Ctl.java", "line": 1, "handler_id": "", "id": "e1"}),
            ({"page": "knowledge/entries/a/simple.md"},
             {"handler": "UserController::getSimpleUserList", "trigger": "GET /a/simple-list",
              "signature": "", "file": "a/Ctl.java", "line": 5, "handler_id": "", "id": "e2"})],
            "wrong": ["入口 getSimpleUserList 同名散在多个文件，要写成「文件名::入口名」"]}
        txt = brief(d, all_files, {"call_depth": 3, "ignore_globs": []}, g2, [], feat,
                    {"dup": ["user"]})
        ok("UserController::getSimpleUserList（GET /a/list-all-simple）" in txt
           and "UserController::getSimpleUserList（GET /a/simple-list）" in txt
           and "`UserController::getSimpleUserList` |" not in txt,
           "brief: 两条入口共用一个 handler 时入口列带上触发词——两行分得清是两个端点（用户少漏写一个）")
        ok("\n---\nkind: feature_card\ncard: user\ntitle: 用户'列表 (旧)\ntags: [〈主题词〉, 〈主题词〉]\n---\n" in txt,
           "brief: 照抄的 front matter 是带 --- 的完整块、行首不缩进，末行是待填的 tags；登记表标题里的换行与反引号先清掉——"
           "抄出来的卡才能过「开头不对」这一关")
        ok("同名散在多个文件" in txt and "只服务登记表里靠前的一条" in txt,
           "brief: check_registry 算好的本功能错误直接渲染；dup 记的是裸 id，按 id 点名——"
           "重复 id 时 --brief 只服务第一条这件事要让人看见")
        # ---- brief 的两句话要对得上事实：没搜的路由不说「没有出现」；共用前缀的路由点明哪些命中分不清
        feat_r = {"id": "item", "title": "条目", "card": "knowledge/cards/item.md", "picked": [
            ({"page": "knowledge/entries/a/c.md"},
             {"handler": "Ctl::get%d" % i, "trigger": t, "signature": "", "file": "a/Ctl.java", "line": 1,
              "handler_id": "", "id": "e%d" % i})
            for i, t in enumerate(("GET /x/y/item/{id}", "GET /x/y/item/{id}/roles", "GET /{module}/x"))], "wrong": []}
        txt_r = brief(d, all_files, {"call_depth": 3,
                      "ignore_globs": []}, g2, [], feat_r, {})
        tail = txt_r.split("### `/{module}/x`")[1].split("\n## ")[0]
        ok("没搜" in tail and "没有出现这个路径串" not in tail,
           "brief: 占位符在路径开头、没搜的路由如实说没搜——不说「前端文件里没有出现这个路径串」")
        sec = txt_r.split("### `/x/y/item/{id}/roles`")[1].split("\n### ")[0]
        ok("与另外 1 条路由共用静态前缀 `/x/y/item/`" in sec and "分不清" in sec,
           "brief: 与别的路由共用静态前缀时点明——对得上整条路由的各归各，拼接串对不上、分不清是哪条")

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
        conn.execute(
            "insert into nodes values ('m:tagged-run', 'method', 'run', 'x.Tagged::run', 'x/Tagged.java', 'java', 4, 5, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('c:Tagged', 'class', 'Tagged', 'Tagged', 'x/Tagged.java', 'java', 3, 6, '', '', '[]')")
        LINE_CACHE.clear()
        tick = dict(entry, trigger="@Scheduled(fixedDelay = 1000, initialDelay = 500)", handler="Tagged::run", handler_id="m:tagged-run",
                    has_doc=False, line=4, end_line=5)
        pg = build_page(d, dict(group, group="x::Tagged", group_name="Tagged", title="Tagged", file="x/Tagged.java",
                                files=["x/Tagged.java"], entries=[tick], page="knowledge/entries/backend/x/Tagged.md"),
                        Graph(conn, d), {"call_depth": 3}, ctx)
        crm = type("N", (), {
                   "path": "x/views/crm/contract/ContractForm.vue", "name": "ContractForm"})()
        grpc = type("N", (), {"path": "x/ipc/Stub.ts", "name": "Stub"})()
        ok(boundary_tags(crm) == [] and "IPC/契约" in boundary_tags(grpc),
           "pages: 业务词 contract（CRM 合同）不算 IPC 契约——路径正则只认 /ipc/ /grpc/ /proto/（%s / %s）"
           % (boundary_tags(crm), boundary_tags(grpc)))
        file_entry = dict(entry, handler="", handler_id="",
                          signature="", kind="migration")
        pg2 = build_page(d, dict(group, group="x::V1", group_name="V1", title="V1", file="x/V1.sql", files=["x/V1.sql"],
                                 entries=[file_entry], page="knowledge/entries/backend/x/V1.md"), Graph(conn, d),
                         {"call_depth": 3}, ctx)
        ok("| `GET /x` | — |" in pg2,
           "pages: 没有处理方法的文件型入口，处理方法一列写「—」——空的反引号看着像漏了（%s）"
           % [l for l in pg2.split("\n") if "GET /x" in l][:1])
        ok("@Scheduled(fixedDelay = 1000, initialDelay = 500)" in pg and "接口分组：管理后台 - 用户" in pg,
           "pages: 定时入口的触发词带着时间表达式（原来只有一个光杆 @Scheduled）；类上的 @Tag 写成页头的「接口分组」")
    LINE_CACHE.clear()


def _t_codegraph_fix(ok):
    """codegraph.py 2026-12-03 审查回修：members / 仓库自定义注解 / 通配与 Kotlin 导入 / heuristic 过滤 / open_graph 守护 /
    不可读文件与 CJK 边界 / Python 装饰器 enclosing / 按列取 provenance / extends 去重 / _parse_deco / 清理。"""
    import io
    import sqlite3
    import sys
    from .codegraph import _parse_deco
    from .util import FUNC_KINDS
    SCHEMA = """
        create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                            start_line integer, end_line integer, signature text, docstring text, decorators text);
        create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
        create table files (path text, language text, generated integer);
        create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
        create table project_metadata (key text, value text);
    """

    # 1. members()：同跨度兄弟（Lombok 同行生成方法）不丢，嵌在别的函数里的排除，嵌套类里的排除
    with _tmp() as d:
        conn = sqlite3.connect(":memory:")
        conn.executescript(SCHEMA)
        for row in (("c:DO", "class", "DemoDO", "DemoDO", "a/DemoDO.java", "java", 1, 20),
                    ("m:a_eq", "method", "equals", "DemoDO::equals",
                     "a/DemoDO.java", "java", 2, 2),
                    ("m:b_hc", "method", "hashCode",
                     "DemoDO::hashCode", "a/DemoDO.java", "java", 2, 2),
                    ("m:c_ts", "method", "toString",
                     "DemoDO::toString", "a/DemoDO.java", "java", 2, 2),
                    ("m:outer", "method", "outer", "DemoDO::outer",
                     "a/DemoDO.java", "java", 5, 12),
                    ("m:inner_fn", "function", "innerFn",
                     "DemoDO::outer::innerFn", "a/DemoDO.java", "java", 7, 9),
                    ("c:Nested", "class", "Nested", "DemoDO::Nested",
                     "a/DemoDO.java", "java", 14, 19),
                    ("m:nested_m", "method", "sub", "DemoDO::Nested::sub", "a/DemoDO.java", "java", 15, 17)):
            conn.execute(
                "insert into nodes values (?, ?, ?, ?, ?, ?, ?, ?, '', '', '[]')", row)
        g = Graph(conn, d)
        got = sorted(m.name for m in g.members(g.nodes["c:DO"]))
        ok(got == ["equals", "hashCode", "outer", "toString"],
           "codegraph.members: 同跨度兄弟方法全保留，嵌在别的函数里与嵌套类里的都排除（%s）" % got)

        # 2. 仓库自定义注解（edges(kind='decorates')）与外部注解（unresolved_refs）合并，全限定名按最后一段归一，_FakeGraph 不崩
        conn.execute(
            "insert into nodes values ('c:Ann', 'interface', 'TenantIgnore', 'TenantIgnore', 'a/TenantIgnore.java', 'java', 1, 2, '', '', '[]')")
        conn.execute(
            "insert into nodes values ('c:Ann2', 'interface', 'ApiLog', 'ApiLog', 'a/ApiLog.java', 'java', 1, 2, '', '', '[]')")
        conn.execute(
            "insert into edges values ('m:outer', 'c:Ann', 'decorates', '{\"refName\":\"cn.iocoder.TenantIgnore\"}', 4, 1, NULL)")
        conn.execute(
            "insert into edges values ('m:outer', 'c:Ann2', 'decorates', NULL, 4, 1, NULL)")
        conn.execute(
            "insert into unresolved_refs values ('m:outer', 'org.springframework.web.bind.annotation.GetMapping', 'decorates')")
        g2 = Graph(conn, d)
        a_res = annotated_nodes(
            g2, ["TenantIgnore", "ApiLog", "org.springframework.web.bind.annotation.GetMapping"])
        d_res = decorates_of(g2).get("m:outer", set())
        ok(set(a_res) == {"TenantIgnore", "ApiLog", "GetMapping"} and len(a_res["TenantIgnore"]) == 1
           and {"TenantIgnore", "ApiLog", "GetMapping"} <= set(d_res)
           and annotated_nodes(_FakeGraph([]), ["TenantIgnore"]) == {},
           "codegraph.annotated_nodes/decorates_of: 合并 edges(decorates)（refName 与目标节点名兜底）+ unresolved_refs，"
           "按最后一段归一，_FakeGraph 安全返回空（%s / %s）" % (sorted(a_res), sorted(d_res)))

        # 3. _uses：通配导入、Kotlin 无分号/as 导入、跨模块同名隔离、默认包同包腿
        files = {
            "m1/src/main/java/com/a/Wild.java": "package com.a;\nimport com.b.*;\nclass Wild { void f() { x.fromBase(); } }\n",
            "m1/src/main/kotlin/com/a/KtCaller.kt": "package com.a\nimport com.b.Bean as B\nclass KtCaller { fun f() { b.fromBase() } }\n",
            "m1/src/main/java/com/a/ErpUse.java": "package com.a;\nimport com.erp.Item;\nclass ErpUse { void f() { x.onlyFms(); } }\n",
            "m1/src/main/java/DefA.java": "class DefA { void f() { x.defBase(); } }\n",
            "m2/src/main/java/com/b/Bean.java": "package com.b;\nclass Bean extends Base {}\n",
            "m2/src/main/java/com/b/Base.java": "package com.b;\nclass Base { void fromBase() {} }\n",
            "m2/src/main/java/com/erp/Item.java": "package com.erp;\nclass Item {}\n",
            "m3/src/main/java/com/fms/Item.java": "package com.fms;\nclass Item extends FmsBase {}\n",
            "m3/src/main/java/com/fms/FmsBase.java": "package com.fms;\nclass FmsBase { void onlyFms() {} }\n",
            "m2/src/main/java/DefB.java": "class DefB extends DefBase {}\n",
            "m2/src/main/java/DefBase.java": "class DefBase { void defBase() {} }\n",
            "m1/src/main/java/com/a/Cjk.java": "package com.a;\nclass Cjk {\n    //调用CjkTarget处理\n    void f() {}\n}\n",
            "m2/src/main/java/com/b/CjkTarget.java": "package com.b;\nclass CjkTarget { void run() {} }\n",
        }
        for rel, text in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        c3 = sqlite3.connect(":memory:")
        c3.executescript(SCHEMA)
        n3 = [
            ("c:Wild", "class", "Wild", "Wild",
             "m1/src/main/java/com/a/Wild.java", "java", 3, 3),
            ("m:wild-f", "method", "f", "Wild::f",
             "m1/src/main/java/com/a/Wild.java", "java", 3, 3),
            ("c:Kt", "class", "KtCaller", "KtCaller",
             "m1/src/main/kotlin/com/a/KtCaller.kt", "kotlin", 3, 3),
            ("m:kt-f", "method", "f", "KtCaller::f",
             "m1/src/main/kotlin/com/a/KtCaller.kt", "kotlin", 3, 3),
            ("c:ErpUse", "class", "ErpUse", "ErpUse",
             "m1/src/main/java/com/a/ErpUse.java", "java", 3, 3),
            ("m:erp-f", "method", "f", "ErpUse::f",
             "m1/src/main/java/com/a/ErpUse.java", "java", 3, 3),
            ("c:DefA", "class", "DefA", "DefA",
             "m1/src/main/java/DefA.java", "java", 1, 1),
            ("m:defa-f", "method", "f", "DefA::f",
             "m1/src/main/java/DefA.java", "java", 1, 1),
            ("c:Bean", "class", "Bean", "Bean",
             "m2/src/main/java/com/b/Bean.java", "java", 2, 2),
            ("c:Base", "class", "Base", "Base",
             "m2/src/main/java/com/b/Base.java", "java", 2, 2),
            ("m:base-f", "method", "fromBase", "Base::fromBase",
             "m2/src/main/java/com/b/Base.java", "java", 2, 2),
            ("c:ErpItem", "class", "Item", "Item",
             "m2/src/main/java/com/erp/Item.java", "java", 2, 2),
            ("c:FmsItem", "class", "Item", "Item",
             "m3/src/main/java/com/fms/Item.java", "java", 2, 2),
            ("c:FmsBase", "class", "FmsBase", "FmsBase",
             "m3/src/main/java/com/fms/FmsBase.java", "java", 2, 2),
            ("m:fms-f", "method", "onlyFms", "FmsBase::onlyFms",
             "m3/src/main/java/com/fms/FmsBase.java", "java", 2, 2),
            ("c:DefB", "class", "DefB", "DefB",
             "m2/src/main/java/DefB.java", "java", 1, 1),
            ("c:DefBase", "class", "DefBase", "DefBase",
             "m2/src/main/java/DefBase.java", "java", 1, 1),
            ("m:defb-f", "method", "defBase", "DefBase::defBase",
             "m2/src/main/java/DefBase.java", "java", 1, 1),
            ("c:Cjk", "class", "Cjk", "Cjk",
             "m1/src/main/java/com/a/Cjk.java", "java", 2, 5),
            ("m:cjk-f", "method", "f", "Cjk::f",
             "m1/src/main/java/com/a/Cjk.java", "java", 4, 4),
            ("c:CjkT", "class", "CjkTarget", "CjkTarget",
             "m2/src/main/java/com/b/CjkTarget.java", "java", 2, 2),
            ("m:cjkt-r", "method", "run", "CjkTarget::run",
             "m2/src/main/java/com/b/CjkTarget.java", "java", 2, 2),
            ("m:gone-f", "method", "f", "Gone::f",
             "m1/src/main/java/com/a/Gone.java", "java", 1, 1),  # 磁盘上不存在：读不了文件一律当讲得通
        ]
        for row in n3:
            c3.execute(
                "insert into nodes values (?, ?, ?, ?, ?, ?, ?, ?, '', '', '[]')", row)
        # 重复的 extends 行：应去重
        for s, t in (("c:Bean", "c:Base"), ("c:Bean", "c:Base"), ("c:FmsItem", "c:FmsBase"), ("c:DefB", "c:DefBase")):
            c3.execute(
                "insert into edges values (?, ?, 'extends', NULL, 1, 1, NULL)", (s, t))
        sure = '{"confidence":0.9}'
        for s, t, m, p in (("m:wild-f", "m:base-f", sure, None),
                           ("m:kt-f", "m:base-f", sure, None),
                           ("m:erp-f", "m:fms-f", sure, None),
                           ("m:defa-f", "m:defb-f", sure, None),
                           ("m:cjk-f", "m:cjkt-r", sure, None),
                           ("m:gone-f", "m:cjkt-r", sure, None),
                           ("m:wild-f", "m:cjk-f", None, None)):     # 同工程但缺失置信度：按契约进 calls_weak
            c3.execute(
                "insert into edges values (?, ?, 'calls', ?, 1, 1, ?)", (s, t, m, p))
        g3 = Graph(c3, d)
        ok("m:base-f" in g3.calls.get("m:wild-f", ()) and "m:base-f" in g3.calls.get("m:kt-f", ()),
           "codegraph._uses: Java 通配导入与 Kotlin 无分号/as 导入均生效（%s / %s）"
           % (g3.calls.get("m:wild-f"), g3.calls.get("m:kt-f")))
        ok("m:fms-f" in g3.calls_weak.get("m:erp-f", ()) and "m:fms-f" not in g3.calls.get("m:erp-f", ()),
           "codegraph._uses: import com.erp.Item 按包限定，不拉进 com.fms.Item 的祖先（%s）" % g3.calls.get("m:erp-f"))
        ok("m:defb-f" in g3.calls.get("m:defa-f", ()),
           "codegraph._uses: 默认包源文件（java/DefA.java）拿得到同包类型（%s）" % g3.calls.get("m:defa-f"))
        ok("m:cjkt-r" in g3.calls.get("m:cjk-f", ()),
           "codegraph._mentions: 贴着汉字的注释（//调用CjkTarget处理）照样认得出（%s）" % g3.calls.get("m:cjk-f"))
        ok("m:cjkt-r" in g3.calls.get("m:gone-f", ()),
           "codegraph._plausible: 读不了调用方文件（索引过期文件已删）按 docstring 一律当讲得通（%s）" % g3.calls.get("m:gone-f"))
        ok("m:cjk-f" in g3.calls_weak.get("m:wild-f", ()) and "m:cjk-f" not in g3.calls.get("m:wild-f", ()),
           "codegraph._trusted: 置信度缺失/读不出时归 calls_weak，不把老索引的猜测边当可信（%s）" % g3.calls.get("m:wild-f"))
        ok(g3.extends.get("c:Bean") == ["c:Base"],
           "codegraph._load: 重复的 extends 边去重（%s）" % g3.extends.get("c:Bean"))

        # brief 同款 CJK 环视：//调用CjkTarget处理 也能搜到
        cjk_hits, _, _ = upstream(d, ["m1/src/main/java/com/a/Cjk.java"], {"call_depth": 2, "ignore_globs": []},
                                  g3, ["CjkTarget"], set(), scope={"m1"})
        ok(bool(cjk_hits.get("CjkTarget")),
           "brief.upstream: 贴着汉字的名字（//调用CjkTarget处理）照样命中（%s）" % cjk_hits)

        # 4. heuristic 过滤：interface-impl / 同文件 vue-handler 留可信；route 伪节点 / 跨文件 vue-handler / callback / event-emitter 降弱
        c4 = sqlite3.connect(":memory:")
        c4.executescript(SCHEMA)
        for row in (("c:VueA", "component", "VueA", "VueA", "ui/A.vue", "vue", 1, 20),
                    ("m:a-click", "method", "onClick",
                     "VueA::onClick", "ui/A.vue", "vue", 5, 10),
                    ("m:b-vis", "method", "visible",
                     "VueB::visible", "ui/B.vue", "vue", 5, 10),
                    ("r:get", "route", "GET /pms/x",
                     "GET /pms/x", "be/Ctl.java", "java", 3, 3),
                    ("m:w-emit", "method", "emit", "W::emit",
                     "ui/workerMain.js", "javascript", 1, 1),
                    ("m:impl", "method", "run", "Impl::run", "be/Impl.java", "java", 2, 4)):
            c4.execute(
                "insert into nodes values (?, ?, ?, ?, ?, ?, ?, ?, '', '', '[]')", row)
        for t, meta in (("m:a-click", '{"synthesizedBy":"vue-handler"}'),
                        ("m:b-vis", '{"synthesizedBy":"vue-handler"}'),
                        ("r:get", '{"synthesizedBy":"http-client"}'),
                        ("m:w-emit", '{"synthesizedBy":"event-emitter"}'),
                        ("m:impl", '{"synthesizedBy":"interface-impl"}')):
            c4.execute(
                "insert into edges values ('c:VueA', ?, 'calls', ?, 1, 1, 'heuristic')", (t, meta))
        g4 = Graph(c4, d)
        ok(g4.calls.get("c:VueA") == {"m:a-click", "m:impl"}
           and g4.calls_weak.get("c:VueA") == {"m:b-vis", "r:get", "m:w-emit"},
           "codegraph._trusted: heuristic 只信结构分派——同文件 vue-handler 与 interface-impl 留可信，"
           "跨文件 vue-handler / route 伪节点 / event-emitter 进弱层（%s / %s）"
           % (sorted(g4.calls.get("c:VueA", ())), sorted(g4.calls_weak.get("c:VueA", ()))))

        # 5. edges 只有 provenance 没有 metadata 列时：按名取列不错位
        c5 = sqlite3.connect(":memory:")
        c5.executescript("""
            create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                                start_line integer, end_line integer, signature text, docstring text, decorators text);
            create table edges (source text, target text, kind text, provenance text);
            create table files (path text, language text, generated integer);
            create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
            create table project_metadata (key text, value text);
        """)
        c5.execute(
            "insert into nodes values ('m:1', 'method', 'a', 'A::a', 'a/A.java', 'java', 1, 2, '', '', '[]')")
        c5.execute(
            "insert into nodes values ('m:2', 'method', 'b', 'B::b', 'b/B.java', 'java', 1, 2, '', '', '[]')")
        c5.execute(
            "insert into edges values ('m:1', 'm:2', 'calls', 'heuristic')")
        g5 = Graph(c5, d)
        ok(g5.calls.get("m:1") == {"m:2"},
           "codegraph._load: edges 只有 provenance 没有 metadata 列时按名取列，heuristic 照样认得出（%s）" % g5.calls.get("m:1"))

        # 6. Python enclosing 跨装饰器行
        (d / "py").mkdir(exist_ok=True)
        (d / "py/app.py").write_text("x = 1\n\n@app.get('/u')\n@login_required\ndef list_u():\n    return []\n", encoding="utf-8")
        c6 = sqlite3.connect(":memory:")
        c6.executescript(SCHEMA)
        c6.execute(
            "insert into nodes values ('f:u', 'function', 'list_u', 'list_u', 'py/app.py', 'python', 5, 6, '', '', '[]')")
        g6 = Graph(c6, d)
        ok(g6.enclosing("py/app.py", 3, FUNC_KINDS) is g6.nodes["f:u"]
           and g6.enclosing("py/app.py", 1, FUNC_KINDS) is None,
           "codegraph.enclosing: Python 装饰器行能解析到紧邻其下的函数，前面的普通语句不误挂")

        # 7. open_graph：start_line 存非整数文本转 IndexUnavailable（不漏 ValueError）
        cg_dir = d / ".codegraph"
        cg_dir.mkdir()
        disk = sqlite3.connect(str(cg_dir / "codegraph.db"))
        disk.executescript(SCHEMA)
        disk.execute(
            "insert into nodes values ('n:bad', 'function', 'f', 'f', 'a.py', 'python', 'not-a-line', 15, '', '', '[]')")
        disk.commit()
        disk.close()
        bad_err, bad_kind = None, None
        try:
            open_graph(d)
        except Exception as e:
            bad_err, bad_kind = str(e), type(e)
        ok(bad_kind is IndexUnavailable,
           "codegraph.open_graph: start_line 存非整数文本转成 IndexUnavailable，不裸抛 ValueError（%s: %s）" % (bad_kind, bad_err))

        # 8. 超 4MB 源文件不往 stderr 打「行号不准」告警
        (d / "m1/src/main/java/com/a/Huge.java").write_text(
            "package com.a;\nclass Huge { void f() {} }\n" + (" " * (READ_CAP + 32)), encoding="utf-8")
        c3.execute("insert into nodes values ('c:Huge', 'class', 'Huge', 'Huge', 'm1/src/main/java/com/a/Huge.java', 'java', 2, 2, '', '', '[]')")
        c3.execute("insert into nodes values ('m:huge-f', 'method', 'f', 'Huge::f', 'm1/src/main/java/com/a/Huge.java', 'java', 2, 2, '', '', '[]')")
        c3.execute(
            "insert into edges values ('m:huge-f', 'm:cjkt-r', 'calls', '{\"confidence\":0.9}', 2, 1, NULL)")
        buf, old_err = io.StringIO(), sys.stderr
        sys.stderr = buf
        try:
            Graph(c3, d)
        finally:
            sys.stderr = old_err
        ok("超过" not in buf.getvalue(),
           "codegraph._source: 超 READ_CAP 的源文件静默截断，不往 stderr 打与调用边无关的「行号不准」告警（%r）" % buf.getvalue()[:120])

        # 9. _parse_deco：JSON 字符串与带逗号实参的非 JSON 回退 + 死代码已清 + 只读类默认
        ok(_parse_deco('"@Override"') == ["@Override"] and _parse_deco('{"a":1}') == []
           and _parse_deco('@PreAuthorize("hasAnyRole(\'a\',\'b\')"), @GetMapping') == ['@PreAuthorize("hasAnyRole(\'a\',\'b\')")', '@GetMapping']
           and _parse_deco('#[derive(Debug)]') == ['#[derive(Debug)]'],
           "codegraph._parse_deco: JSON 字符串保留、对象归空、带逗号实参不撕碎、属性尾方括号不误剥")
        fg = _FakeGraph([])
        ro_err = None
        try:
            fg.calls_weak["x"] = {"y"}
        except TypeError as e:
            ro_err = str(e)
        ok(ro_err is not None and not hasattr(Graph, "dispatch") and not hasattr(Graph, "callees")
           and not hasattr(Graph, "file_nodes") and not hasattr(N, "where"),
           "codegraph: 类默认表只读防串扰，死 API（dispatch / callees / file_nodes / N.where）已清")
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
    ok(len(head) == 8192 and not err.getvalue(),
       "read_text: 显式只要开头的调用不喊截断——文件比上限长是常态")
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        whole = _read_text(bigp)
    ok(len(whole) == cap and "超过 4MB，只按前 4MB 算" in err.getvalue() and "0MB" not in err.getvalue(),
       "read_text: 超过默认上限时提醒一次，单位写对（%s）" % err.getvalue().strip()[-60:])
    bigp.unlink()
    with _tmp("kw-selftest-cap-") as noisy:
        run(["git", "-C", str(noisy), "init", "-q"])
        (noisy / "pkg").mkdir()
        (noisy / "pkg/package.json").write_text(
            '{"dependencies": {"fastify": "^5"}}\n', encoding="utf-8")
        (noisy / "pkg/x.ts").write_text("// pad\n" * 3000 +
                                        'import fastify from "fastify";\n', encoding="utf-8")   # 比 8KB 长
        rc, out, err = _streams(["stack"], noisy)
        rows_nc, _ = doctor(noisy)
        ok(not [r for r in rows_nc if r[1] in (".gitignore", "AGENTS.md 路由块") and r[0] == "warn"],
           "doctor: 还没配置的仓库不给「去 render」的药方（render 在那里会因缺配置退出码 3）——"
           ".gitignore 与路由块写成「还没配置」（%s）" % [r for r in rows_nc if r[1] in (".gitignore", "AGENTS.md 路由块")])
        ok(rc == 0 and "ts-fastify" in out and not err,
           "stack: 读比 8KB 长的源文件的开头来认栈，不往 stderr 喊截断（%s）" % err.strip()[:80])
        from . import util as util_mod
        # 是 git 仓库、git ls-files 却失败了（出错、大仓库超时）：不能悄悄改按目录遍历
        real_run = util_mod.run
        util_mod.run = lambda cmd, cwd=None, timeout=120, errors="replace": None if "ls-files" in cmd else real_run(
            cmd, cwd, timeout, errors)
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
    run(["git", "-C", str(st.d), "remote", "add", "origin",
        "git@gitee199.com:shiping5/step-by-step.git"])
    ok(detect_host(st.d) == "gitee",
       "stack: origin 是 git@gitee199.com:… 时 host = gitee（真跑 git remote get-url）")
    run(["git", "-C", str(st.d), "remote", "set-url",
        "origin", "git@github.com:acme/gitee-mirror.git"])
    ok(detect_host(st.d) == "github",
       "stack: 路径里带 gitee 字样、主机是 github 时 host = github")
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
    wrong = {u: host_key(u)
             for u, want in cases.items() if host_key(u) != want}
    ok(not wrong, "stack: 托管方只看主机名——路径里的字样与路径里的 @ 都不算、带数字的镜像域名也认、"
                  "不带用户名的 scp 写法也取得到主机名（不对的：%s）"
       % ("" if not wrong else "、".join("%s → %s" % (u, got) for u, got in wrong.items())))
    mods = {m["path"]: m["stacks"]
            for m in detect_modules(st.files, found, st.root)}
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
    rc, jout, _ = _streams(["stack", "--json"], st.d)
    ok("没参与的文件 1 个（语言不属于所在模块认出的栈，多半是还没登记的栈）：app 1（.ts）。" in buf
       and rc == 0 and json.loads(jout).get("skipped") == {"app": {".ts": 1}},
       "stack: 报告与 --json 里带一行「没参与的文件」——确认栈正是在这一步，不能等到 template 阶段才报（%s）"
       % [l for l in buf.split("\n") if "没参与" in l])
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
        (g5 / "pkg/.openapi-generator/FILES").write_text(
            "pom.xml\nsrc/main/java/A.java\n", encoding="utf-8")
        got = detect_generator_output(
            ["pkg/.openapi-generator/FILES", "pkg/pom.xml", "pkg/src/main/java/A.java", "pkg/Hand.java"], g5)
        ok(got == ["pkg/pom.xml", "pkg/src/main/java/**"],
           "stack: 生成器清单里列在包根自己的文件也计入忽略——只看严格在包根之下的目录的话，生成的 pom.xml 留在文件集里，"
           "立出一个幻影模块，还给认栈供证据（%s）" % got)
        (g5 / "pkg/.openapi-generator/FILES").write_text(
            ".openapi-generator/FILES\npom.xml\nsrc/main/java/A.java\n", encoding="utf-8")
        got = detect_generator_output(
            ["pkg/.openapi-generator/FILES", "pkg/pom.xml", "pkg/src/main/java/A.java"], g5)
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
        # 别的键坏了（existing_config 给 {}）：角色要按原始解析算，与落盘同一口径
        c5b["modules"] = "svc"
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
        c5b["roles"] = [{"id": "zzuser", "stack": "java-spring", "match": [{"glob": "**/api/**"}]},
                        {"id": "zzuser", "stack": "java-spring", "match": [{"glob": "**/svc/B.java"}]}]
        write_if_changed(s5 / CONFIG_NAME, stable_json(c5b))
        rc, buf, err = _streams(["stack"], s5)
        ok(rc == 0 and "写了两遍" in buf and "第 2 条" in buf and re.search(r"\bzzuser 1\b", buf),
           "stack: wiki.json 里两条角色 id 相同——报告照出，后一条点名、留先出现的那条（整表读会报错，不能让它把修复入口挡回去；"
           "从前是后一条静默盖掉前一条）（退出码 %s）" % rc)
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
            (s8 / ("m%02d/package.json" % i)).write_text(
                '{"name": "m", "dependencies": {"fastify": "^5"}}\n', encoding="utf-8")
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
        cfg_e2["scan"] = {
            "ts-react": {"page_file_skip_glob": ["**/Modal.tsx"]}}
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf2, err2 = _streams(["entries", "--json", "--write"], e2)
        ok(rc == 3 and "--json" in err2 and "不落盘" in err2,
           "entries: --json 与 --write 同给一句话拦下——不是打出 JSON、退出码 0，却一个字不写（%s）" % err2.strip()[:60])
        rc, buf = _run(["entries", "--json"], e2)
        edoc2 = json.loads(buf)
        es = sorted(e["trigger"] for g in edoc2["groups"]
                    for e in g["entries"])
        ok(rc == 0 and "GET /v1/vip/entitlements" in es and "POST /v1/vip/claims" in es
           and not [t for t in es if t.endswith("/entitlements") and "/v1/vip" not in t],
           "entries: 登记表标了 prefix_at_register 的栈，注册处的前缀拼进触发词——"
           "路由文件里写的路径不带前缀，前缀挂在 app.register(x, { prefix })（%s）" % es[:4])
        pages_of = [e["file"] for g in edoc2["groups"]
                    if g["stack"] == "ts-react" for e in g["entries"]]
        ok("web/src/views/Ok.tsx" in pages_of and "web/src/views/Modal.tsx" not in pages_of,
           "entries: wiki.json 的 scan 按仓库补 page_file_skip_glob——弹窗不是页面，不用改全局登记表（%s）" % pages_of)
        ok(all(t in es for t in ("GET /v2/things", "GET /v2/v2beta/legacy", "GET /v3/g", "GET /v4/d"))
           and not [t for t in es if t.endswith("/things") and t != "GET /v2/things"],
           "entries: 前缀拼得全——默认导入、命名空间导入、register(require(…))、实参里带括号的注册都认；"
           "带尾斜杠的前缀不拼出 //；/v2beta 不算已经带了 /v2（%s）"
           % sorted(t for t in es if t.startswith(("GET /v2", "GET /v3", "GET /v4"))))
        th_e = next(e for g in edoc2["groups"]
                    for e in g["entries"] if e["trigger"] == "GET /v2/things")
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
        # 写成单个字符串也认
        cfg_e2["scan"] = {"ts-react": {"page_file_skip_glob": "**/Modal.tsx"}}
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf = _run(["entries", "--json"], e2)
        pages_of = [e["file"] for g in json.loads(buf)["groups"] if g["stack"] == "ts-react"
                    for e in g["entries"]]
        ok(rc == 0 and "web/src/views/Modal.tsx" not in pages_of,
           "entries: wiki.json 的 scan 把 glob 写成单个字符串也认——与登记表里的 glob 同一口径（%s）" % pages_of)
        cfg_e2["scan"] = {
            # 列表里混进了非字符串
            "ts-react": {"page_file_skip_glob": ["**/Modal.tsx", None, 42]}}
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf = _run(["entries"], e2)
        ok(rc == 3 and "scan.ts-react.page_file_skip_glob" in buf and "非空" in buf,
           "entries: scan 的列表里混进非字符串的项也给一句话——悄悄滤掉的话，改了一轮还以为生效了（%s）" % buf.strip()[-80:])
        cfg_e2["scan"] = {
            # 形状写错了
            "ts-react": {"page_file_skip_glob": {"glob": "**/Modal.tsx"}}}
        write_if_changed(e2 / CONFIG_NAME, stable_json(cfg_e2))
        rc, buf = _run(["entries"], e2)
        ok(rc == 3 and "scan.ts-react.page_file_skip_glob 要是列表" in buf,
           "entries: scan 的形状写错了给一句话、退出码 3——不悄悄当作没补，让人以为生效了（%s）" % buf.strip()[-70:])


def _repo_config(ok, st):
    """给夹具仓配档；清单证据不截断；glob、extra_entries 的形状、导入串解析。"""
    st.cfg["tiers"] = [{"id": "frontend", "display": "前端", "match": ["app", "app/**"]},
                       {"id": "backend", "display": "后端", "match": ["*"]}]
    write_if_changed(st.d / CONFIG_NAME, stable_json(st.cfg))
    # 清单证据不截断：大仓库里清单文件有几百个，靠后的模块也要认出来
    with _tmp("kw-selftest-caps-") as caps:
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
    ok(matches("build/x.js", ["/build/**"]) and not matches("src/Makefile", ["/Makefile"])
       and matches("Makefile", ["/Makefile"]) and matches("src/x/Makefile", ["Makefile"])
       and matches("axb", ["a?b"]) and not matches("axxb", ["a?b"]) and not matches("a/b", ["a?b"])
       and matches("a1", ["a[12]"]) and not matches("a3", ["a[12]"]) and matches("a3", ["a[!12]"])
       and matches("]", ["[]]"]),
       "glob: 前导 /、?、[...] 照 gitignore 的方言——照习惯写的规则不再静默不生效（/x 与 x 同一条，? 不跨 /，[]] 认 ]）")
    ok(matches("src/components/Foo.spec.tsx", TEST_GLOBS) and matches("src/Foo.spec.js", TEST_GLOBS)
       and matches("src/components/Foo.spec.tsx", TEST_CASE_GLOBS) and matches("src/Foo.spec.js", TEST_CASE_GLOBS),
       "glob: *.spec.tsx / *.spec.js 也算测试文件——Jest 的默认命名之一，漏了会被选成角色代表、混进功能清单")
    # extra_entries（wiki.json 里用户点名的入口）的形状
    errs = []
    for bad in ("nope", {"glob": "misc/**", "file": "misc/hook.go"}, {"glob": "misc/**"},
                {"glob": "misc/**", "kind": "Http"}, {"file": "nope/X.java", "kind": "x"},
                {"glob": [""], "kind": "x"}, {"file": "misc/hook.go", "kind": "x", "trigger": ""}):
        errs.append(
            _err(_extras, {"extra_entries": [bad]}, st.files, none="(没报错)"))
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
    gh = _extras({"extra_entries": [
                 {"glob": "misc/*.go", "kind": "cli", "symbol": "hook", "trigger": "hook"}]}, st.files)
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
    st.groups, suspects, _ = scan_entries(
        st.root, st.files, st.cfg, load_registry(st.ids), None)
    got = {}
    for g in st.groups:
        for e in g["entries"]:
            got[(g["stack"], e["kind"])] = got.get(
                (g["stack"], e["kind"]), 0) + 1
    ok(all(k in got for k in (("java-spring", "http_route"), ("ts-fastify", "http_route"), ("rust-tauri", "ipc_command"),
                              ("python-fastapi", "http_route"), ("proto",
                                                                 "proto_service"), ("sql-migration", "migration"),
                              ("ts-react", "page_route"), ("ts-vue",
                                                           "page_route"), ("ts-vue", "page_file"),
                              ("vue-uniapp", "page_route"))),
       "entries(兜底正则): 没有索引也扫得出入口（%s）" % sorted(got))
    ok(all(e["source"] in ("regex", "file", "table") for g in st.groups for e in g["entries"]),
       "entries(兜底正则): 来源都标成 regex/file/table")
    # 没有清单认领的目录（modules 没写）里：ts-fastify 的兜底正则匹配裸 Express/Koa 写法（receiver 撞名），
    # 但这些文件 import 的是别的框架——imports_exclude 排除，不再同一条路由两个栈各记一遍
    groups2, _, _ = scan_entries(st.root, st.files, {"ignore_globs": []},
                                 load_registry(["ts-express", "ts-fastify", "ts-koa"]), None)
    dou = {(g["stack"], e["trigger"])
           for g in groups2 for e in g["entries"] if e["file"] == "gateway/src/koa.ts"}
    ok(dou and dou == {("ts-koa", "GET /k/items")},
       "entries(兜底正则): 没认领的目录里 Koa 写法只归 ts-koa——ts-fastify 的兜底正则把导入了别的框架的文件排除，"
       "不把裸 Express/Koa 各记一遍；fastify 插件文件不 import fastify（app 是参数），所以只能反向排除（%s）" % sorted(dou))
    umi = sorted((g["stack"], e["trigger"], e["source"])
                 for g in st.groups for e in g["entries"] if g["module"].startswith("umi"))
    ok(umi == [("ts-react", "/user/login", "table"), ("ts-react", "/w", "table"), ("ts-react", "/welcome", "table")],
       "entries(兜底正则): umi 的路由表——字符串组件、routes 嵌套、redirect 不算；没声明依赖的包继承上层的栈（%s）" % umi)
    imp = {e["trigger"]: e.get("imports") for g in st.groups for e in g["entries"]
           if g["module"].startswith("umi") and e["source"] == "table"}
    ok(imp.get("/user/login") == ["umi/src/pages/user/components/Form.tsx"],
       "entries(兜底正则): 路由指向的页面文件索引里没有根节点时，按导入串给出直接依赖（%s）" % imp)
    ok(any(e["trigger"] == "GET /helper" for g in st.groups for e in g["entries"]),
       "entries(兜底正则): 依赖声明在上层的子包，入口照样记到上层的栈名下")
    rep = [e for g in st.groups for e in g["entries"]
           if e["file"].endswith("views/ReportsView.vue")][0]
    ok(rep.get("imports") == ["admin/src/composables/useStats.ts"],
       "entries(兜底正则): 索引没解析的页面文件，按导入串给出直接依赖（%s）" % rep.get("imports"))
    ok(not any(e["file"].endswith("lib/util.ts") for g in st.groups for e in g["entries"]),
       "entries(兜底正则): map.get/headers.get 与注释里的示例不算路由")
    ok(all(g.get("tier") in ("frontend", "backend")
       for g in st.groups), "tiers: 每组都归了档（app→frontend，其余→backend 兜底）")
    prop = propose_registry([_page("a", "src/views/ai/asr/index/index.vue"), _page("b", "src/views/ai/chat/index/index.vue"),
                             _page("c", "src/views/system/user/index.vue"), _page("d",
                                                                                  "src/views/system/role/index.vue"),
                             _page(
                                 "e", "src/components/Commands.vue"), _page("f", "src/views/x/index.vue"),
                             _page("g", "src/pages/x/index.vue"), _page("h",
                                                                        "apps/web-antd/src/views/crm/product/index.vue"),
                             _page(
                                 "i", "apps/web-ele/src/views/crm/product/index.vue"),
                             _page(
                                 "j", "apps/web-antd/src/views/crm/receivable/index.vue"),
                             _page("k", "x/demo/PingController.java"), _page("l",
                                                                             "x/demo/DemoSeataAccountRpcController.java"),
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
    st.groups, suspects, _ = scan_entries(
        st.root, st.files, st.cfg, load_registry(st.ids), st.graph)
    got = {}
    for g in st.groups:
        for e in g["entries"]:
            got[(g["stack"], e["kind"])] = got.get(
                (g["stack"], e["kind"]), 0) + 1
    ok(("java-spring", "http_route") in got and ("ts-fastify", "http_route") in got
       and ("rust-tauri", "ipc_command") in got and ("python-fastapi", "http_route") in got,
       "entries(索引): 路由与 command 从索引取到（%s）" % sorted(got))
    ctrl = [g for g in st.groups if g["file"].endswith("PingController.java")]
    ok(len(ctrl) == 1 and ctrl[0]["group"].endswith("::PingController")
       and any(e["handler"].endswith("::ping") for e in ctrl[0]["entries"]), "entries: Java 路由归到所属类")
    gs = [g for g in st.groups if g["stack"] ==
          "java-spring" and g["file"].endswith("DemoGrpcService.java")]
    ok(len(gs) == 1 and [e["trigger"] for e in gs[0]["entries"]] == ["grpc Demo.rpc"],
       "entries: gRPC 只列覆写 ImplBase 的 RPC，不列私有辅助方法（%s）"
       % [e["trigger"] for e in gs[0]["entries"]] if gs else "没扫到")
    ok(any(e["source"] == "codegraph:route" for g in st.groups for e in g["entries"] if g["stack"] == "java-spring")
       and any(e["source"] == "codegraph:decorator" for g in st.groups for e in g["entries"] if g["stack"] == "rust-tauri"),
       "entries: 来源标成 codegraph（索引漏的会标 regex）")
    ipc = [e["trigger"]
           for g in st.groups for e in g["entries"] if e["kind"] == "ipc_command"]
    ok(ipc and all(re.match(r"tauri::command \w+$", t) for t in ipc),
       "entries: ipc_command 的 trigger 带命令名（%s…）" % ipc[:2])
    by = {(g["stack"], e["trigger"]): e["handler"]
          for g in st.groups for e in g["entries"]}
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
    fb = [e for g in st.groups for e in g["entries"]
          if e["file"].endswith("admin/src/routes.ts")]
    ok(len(fb) == 1 and fb[0]["trigger"] == "/fallback"
       and not [s for s in suspects if s["file"].endswith("router/index.js")],
       "entries: 对象不在数组里的路由靠兜底正则补上，守卫里 next({ path }) 的跳转目标不算；"
       "只有 createRouter/history 的文件不算疑似漏识别（%s）" % suspects)
    ok(by.get(("ts-vue", "/ssr")) == "ssr/src/views/Home.vue" and by.get(("ts-fastify", "/ssr")) is None
       and by.get(("ts-fastify", "GET /api/ping")) != "" and by.get(("ts-vue", "GET /api/ping")) is None
       and ("ts-vue", "ALL /api/any") not in by and ("ts-fastify", "ALL /api/any") in by,
       "entries: 同一个包里混着 Fastify 与 Vue Router 时按内容分——谁的路由表或兜底正则对得上那一行就归谁（%s）"
       % sorted(k for k in by if k[0] in ("ts-fastify", "ts-vue")))
    umi = {(g["stack"], e["trigger"]): e["handler"]
           for g in st.groups for e in g["entries"] if g["module"] == "umi"}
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
    st.groups, suspects, _ = scan_entries(
        st.root, st.files, st.cfg, load_registry(st.ids), st.graph)
    st.mg = {g["group"]: g for g in st.groups if g["stack"] == "manual"}
    ok(sorted(st.mg) == ["bot/src/server.ts", "misc/hook.go"],
       "extra_entries: 用户点名的入口各成一组（%s）" % sorted(st.mg))
    hk = next(e for g in st.groups if g["stack"] ==
              "manual" for e in g["entries"] if e["handler"])
    ok(hk["file"] == "misc/hook.go" and hk["handler"].rsplit("::", 1)[-1] == "Hook" and hk["has_doc"]
       and hk["signature"] and hk["source"] == "manual",
       "extra_entries: 写了 symbol 且索引里找得到 → 挂上处理函数（签名、说明齐全）（%s）" % hk["handler"])
    bl = next(e for g in st.groups if g["stack"] ==
              "manual" for e in g["entries"] if not e["handler"])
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
    router_es = [e for g in st.groups for e in g["entries"]
                 if g["file"].endswith("admin/src/router/index.ts")]
    ok(len(router_es) == 5 and all(e["source"] != "regex" for e in router_es),
       "entries: 索引已经给出的路由，兜底正则在同一行再命中也不重复记（子路由的相对路径对不上完整路径）（%d 条）" % len(router_es))
    pf = sorted(e["file"] for g in st.groups for e in g["entries"]
                if e["kind"] == "page_file")
    ok(pf == ["admin/src/views/ReportsView.vue", "admin/src/views/build/index.vue"],
       "entries: 没被路由引用的页面组件按文件登记，表单与子组件不算；目录叫 build 的页面不算产物（%s）" % pf)


def _repo_pages(ok, st):
    """入口做差；OpenAPI / proto 契约索引；索引页的生成、调用链与链接。"""
    doc = {"kw_version": KW_VERSION, "index": "codegraph", "groups": st.groups}
    write_if_changed(st.d / ENTRIES_NAME, stable_json(doc))
    dd = diff_entries(doc, doc)
    ok(not any(dd[k] for k in ("added", "removed",
       "changed", "moved")), "diff: 自己和自己比没有变化")
    e0 = dict(next(e for g in doc["groups"] for e in g["entries"]))
    g0 = next(g for g in doc["groups"] if g["entries"])
    def wrap(e): return {"groups": [dict(g0, entries=[e])]}
    d_move = diff_entries(wrap(e0), wrap(
        dict(e0, line=e0["line"] + 3, end_line=e0["end_line"] + 3)))
    d_src = diff_entries(wrap(e0), wrap(
        dict(e0, source="regex", handler_id="method:别的")))
    ok(d_move["moved"] and not d_move["changed"] and d_src["changed"] and not d_src["moved"],
       "diff: 只动行号算 moved；只变 source（索引降级重扫）算 changed——handler_id 含行号不算，"
       "不然代码挪一行 moved 信号就没了（%s / %s）" % (sorted(d_move), sorted(d_src)))
    st.ctx = {"openapi": openapi_index(st.root, st.files), "proto": proto_rpc_index(st.root, st.files),
              "pages": {g["id"]: g for g in st.groups},
              "by_handler": {g["id"]: {"handler_ids": {e["handler_id"] for e in g["entries"] if e["handler_id"]}} for g in st.groups}}
    ok(("GET", "/ping") in st.ctx["openapi"] and ("DemoService", "ping")
       in st.ctx["proto"], "contracts: OpenAPI 与 proto 索引建起来了")
    texts = {g["id"]: build_page(
        st.root, g, st.graph, st.cfg, st.ctx) for g in st.groups}
    for g in st.groups:
        write_if_changed(st.d / g["page"], texts[g["id"]])
    jpage = [g for g in st.groups if g["file"].endswith(
        "PingController.java")][0]
    tj = texts[jpage["id"]]
    ghost = dict(jpage, entries=[
                 dict(jpage["entries"][0], handler_id="gone", has_doc=True)])
    ok("- `PingController::ping`：回 pong。" not in build_page(st.root, ghost, st.graph, st.cfg, st.ctx),
       "pages: 索引重建后对不上的节点不列说明，也不崩")
    ok("| `GET /ping` |" in tj and "`pong`" in tj and "PingService.java" in tj,
       "pages: Java 索引页有入口清单与调用链")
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
    mt, mb = texts[st.mg["misc/hook.go"]["id"]
                   ], texts[st.mg["bot/src/server.ts"]["id"]]
    ok("### `Hook` →" in mt and "## 调用链" in mt and "`http_route` 是文件/契约型入口" in mb,
       "pages: 用户点名的入口照常出索引页——symbol 条带调用链，file 条标注文件型入口")


def _repo_template(ok, st):
    """角色模板：登记声明、名字换占位符、同类的共识、两遍一致、点名角色与重叠报告。"""
    out, stats = build_template(
        st.root, st.files, st.cfg, st.graph, st.groups, load_registry(st.ids))
    out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
    got = {(r["module"], r["id"]): out[r["output"]] for r in stats["roles"]}
    stack_of = {(r["module"], r["id"]): r["stack"] for r in stats["roles"]}
    sk = got[("svc", "config")]
    ok("BIZ_WIRE" not in sk and "class $NAME$ {" in sk and "$METHOD_NAME$() {" in sk and "同类 1 个" in sk
       and "wire" not in sk,
       "template: 角色模板里登记代表文件的声明（名字换成占位符），函数体不进模板")
    ok(not any("WebConfigTest.java" in k or "/src/test/" in k for k in got.values()),
       "template: 测试不进角色模板")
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
    ok(vue and all("BIZ_" not in got[k] for k in vue),
       "template: Vue 的 %d 份角色模板都没有业务代码" % len(vue))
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
    ups, _, _ = upstream(st.root, st.files, st.cfg, st.graph, [
                         "useStats"], set(), cap=60)
    ok(any(f.endswith("views/DashboardView.vue")
       for f, *_ in ups["useStats"]), "upstream: .vue 文件也进上游调用点")
    _, _, uts = upstream(st.root, st.files, st.cfg,
                         st.graph, ["pong"], set(), cap=60)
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
    # ---- 第一层是人工的：README 把目录规则写出来，并列出人工模板（保留名之外、子目录里的也算；列不了照实说）
    ok("## 目录规则" in rd and "**仅人工**" in rd and "不写、不改、不删" in rd and "永远不会写到第一层" in rd
       and "## 人工维护的模板（第一层）" in rd and "（还没有。）" in rd
       and rd.index("## 目录规则") < rd.index("## 人工维护的模板（第一层）") < rd.index("## 占位符"),
       "template: README 有「目录规则」（第一层仅人工、生成器不动、自动模板永远不会写到第一层），后面紧跟「人工维护的模板」一节")
    ok("第一层的人工模板" not in rd and "第一层列不了" not in rd,
       "template: 第一层没有人工模板时 README 与汇总句不多这两句")
    rd_m = template_readme(dict(stats, manual=[("统一响应.java.tmpl", "java", 120), ("custom/x|y[1].ts.tmpl", "ts", 40)]))
    ok("| [统一响应.java.tmpl](%s) | java | 120 |" % md_path("统一响应.java.tmpl") in rd_m
       and "| [custom/x\\|y\\[1\\].ts.tmpl](%s) | ts | 40 |" % md_path("custom/x|y[1].ts.tmpl") in rd_m
       and "第一层的人工模板 2 份" in rd_m and "（还没有。）" not in rd_m,
       "template: README 列出第一层的人工模板（链接文字、链接路径各按自己的写法转义），汇总句带份数")
    rd_none = template_readme(dict(stats, manual=None))
    ok("（列不了：目录没有读权限。）" in rd_none and "第一层列不了" in rd_none and "（还没有。）" not in rd_none,
       "template: 第一层列不了时 README 与汇总句照实说，不悄悄当没有")
    ok(not any(k.startswith((TEMPLATE_DIR + "/infra/", TEMPLATE_DIR + "/entries/")) for k in out)
       and not any("BIZ_" in v for k, v in out.items() if k.endswith(SKEL_SUFFIX)), "template: 只出 roles/，所有模板里都没有业务代码")
    ok(all(k.startswith(TEMPLATE_DIR + "/roles/") for k in out if k.endswith(SKEL_SUFFIX)),
       "template: 自动生成的模板一份都不落第一层——全在 knowledge/template/roles/ 之下（%d 份）"
       % sum(1 for k in out if k.endswith(SKEL_SUFFIX)))
    unparsed, negations = indexer_skipped(st.files, st.cfg, st.graph)
    # 夹具仓里 admin/src/views/build/index.vue 在 codegraph 1.6.7 起因在 src/ 下自动放行，旧版则跳过；
    # 另用两文件微型仓实测任意版本都会跳过的 out/ 与非 src/ 下的 build/src/
    ok(not [f for f in unparsed if "/build/" not in f and "/vendor/" not in f and "/out/" not in f],
       "entries: 夹具仓正常源文件不会被误报成索引器默认跳过（%s）" % unparsed)
    sk_dir = Path(tempfile.mkdtemp(prefix="kw-selftest-skip-"))
    try:
        run(["git", "-C", str(sk_dir), "init", "-q"])
        for rel, body in (("admin/src/views/out/index.vue", "<script setup lang='ts'>\nconst x = 1;\n</script>\n"),
                          ("pkg/build/src/a.ts", "export const a = 1;\n")):
            p = sk_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        run(["codegraph", "init", "-y", str(sk_dir)], timeout=120)
        sk_files, sk_root = repo_files(sk_dir)
        sk_graph = open_graph(sk_root)
        sk_unparsed, sk_negs = indexer_skipped(sk_files, {"ignore_globs": []}, sk_graph)
        ok("admin/src/views/out/index.vue" in sk_unparsed and "pkg/build/src/a.ts" in sk_unparsed
           and "!**/src/views/out/" in sk_negs
           and sk_negs[-3:] == ["!pkg/build/", "pkg/build/*", "!pkg/build/src/"],
           "entries: 索引器因为目录名默认忽略而没解析的源文件被点名，并给出收窄后的 .gitignore 取反行（%s）" % sk_negs)
    finally:
        run(["codegraph", "uninit", "-f", str(sk_dir)], timeout=60)
        shutil.rmtree(str(sk_dir), ignore_errors=True)
    counts = [int(x) for t in got.values()
              for x in re.findall(r"登记 (\d+) 条", t)]
    ok(stats["stale"] == [] and counts and max(counts) <= TOP_N
       and sum(counts) == sum(v[0] for v in stats["kept"].values()),
       "template: 每份模板里每类登记数不超过 TOP_N，各节登记数之和就是统计里的登记数；索引没有过期（最多 %d 条；%s）"
       % (max(counts) if counts else 0, stats["kept"]))
    out2, _ = build_template(st.root, st.files, st.cfg,
                             st.graph, st.groups, load_registry(st.ids))
    ok(out2 == {k: v for k, v in out.items()
       if k.endswith(SKEL_SUFFIX)}, "template: 两遍输出一致")
    cfg2 = dict(st.cfg, roles=[
                {"id": "hookfile", "stack": "go-http", "match": [{"glob": "misc/hook.go"}]}])
    out3, stats3 = build_template(
        st.root, st.files, cfg2, st.graph, st.groups, load_registry(st.ids))
    got3 = {(r["module"], r["id"]): out3[r["output"]] for r in stats3["roles"]}
    ok(("misc", "hookfile") in got3 and "func $METHOD_NAME$($PARAMS$) {" in got3[("misc", "hookfile")]
       and not re.search(r"BIZ_MISC_HOOK|Hook\(|/tool/hook", got3[("misc", "hookfile")]),
       "template: wiki.json 里纯 glob 的角色认领了没认出栈的模块里的文件，出模板且无业务代码")
    cfg3 = dict(st.cfg, roles=[{"id": "pingfile", "stack": "java-spring",
                                "match": [{"glob": "svc/src/main/java/demo/api/PingController.java"}]}])
    _, stats4 = build_template(
        st.root, st.files, cfg3, st.graph, st.groups, load_registry(st.ids))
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
    _, stats_co = build_template(
        st.root, st.files, cfg_co, st.graph, st.groups, load_registry(st.ids))
    ok(stats_co["files"] == stats["files"] and ("svc", "pingfile") in {(r["module"], r["id"]) for r in stats_co["roles"]},
       "template: overlap=coexist 时同一个文件属于两个角色——覆盖的文件数只算一次（原来 %d → %d）" % (stats["files"], stats_co["files"]))
    # ---- 一份角色模板占一个路径：仓库根的目录别名 _root 撞上真叫 _root 的模块时另起别名，不然后写的静默盖掉先写的
    cfg_r = dict(st.cfg, roles=list(st.cfg.get("roles", [])) + [
        {"id": "ctlx", "stack": "java-spring", "match": [{"glob": ["RootCtl.java", "_root/Ctl.java"]}]}])
    out_r, sr = build_template(
        st.root, st.files + ["RootCtl.java", "_root/Ctl.java"], cfg_r, st.graph, st.groups, load_registry(st.ids))
    ok(len({r["output"] for r in sr["roles"]}) == len(sr["roles"]) == len(out_r)
       and {r["module"] for r in sr["roles"] if r["id"] == "ctlx"} == {".", "_root"},
       "template: 每份角色模板各占一个路径——仓库根（目录别名 _root）与真叫 _root 的模块撞路径时另起别名，不静默盖掉一份（%s）"
       % sorted(r["output"] for r in sr["roles"] if r["id"] == "ctlx"))
    # ---- 登记表认得、模板引擎还没有登记器的语言（.sql、.proto……）：三个桶都不收，单列一栏。夹具仓自己的两个也在其中
    sql = ["svc/src/main/resources/db/V1__init.sql",
           "svc/src/main/resources/db/V2__add.sql", "svc/notes.txt"]
    _, su = build_template(st.root, st.files + sql, st.cfg,
                           st.graph, st.groups, load_registry(st.ids))
    rdu = template_readme(su)
    ok(stats.get("unsupported") == {"db": {".sql": 1}, "proto": {".proto": 1}}
       and su.get("unsupported", {}).get("svc") == {".sql": 2} and "svc .sql 2" in rdu and "出不了模板" in rdu
       and "notes.txt" not in rdu and ".sql" not in str(su["skipped"])
       and not any(f.endswith(".sql") for _, _, fs in unroled_rows(su["unroled"]) for f in fs),
       "template: 登记表认得的栈（sql-migration / proto）里的 .sql / .proto 文件出不了模板（引擎没有这种语言的登记器）——不进角色、"
       "不进没归角色、不进没参与，单列一栏点名；不是源码的文件（.txt）不算（夹具仓自己的 %s；加进 svc 的 %s）"
       % (stats.get("unsupported"), su.get("unsupported", {}).get("svc")))
    # ---- 同类里不是代表的文件：过期节点也要报。原来只扫代表文件，同类的过期节点被静默丢出共识统计，报告却印「对不上 0 个」
    rep_svc = next(r["rep"] for r in stats["roles"] if (
        r["module"], r["id"]) == ("svc", "service"))
    sib = next(p for p in ("svc/src/main/java/demo/api/PingService.java", "svc/src/main/java/demo/api/VersionService.java")
               if p != rep_svc)
    ghost = N()                   # 种类取 field：不进选代表的函数计数，代表文件不变
    ghost.id, ghost.kind, ghost.name, ghost.path, ghost.qn = "id:ghost", "field", "ghost", sib, "X::ghost"
    ghost.lang, ghost.sig, ghost.doc, ghost.deco, ghost.start, ghost.end = "", "", "", [], 10 ** 6, 10 ** 6
    _, s_ghost = build_template(st.root, st.files, st.cfg, _with_nodes(
        st.graph, [ghost]), st.groups, load_registry(st.ids))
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
    # 旧 manifest 里列着、这一轮不再产出的模板（旧格式按文件复制的骨架）：重跑后要被清掉，空目录也清掉。
    # 夹具放在 roles/ 里——删除只在 roles/ 之内，第一层是人工的（见 _repo_template_edges）
    (st.d / (TEMPLATE_DIR + "/roles/infra/legacy")).mkdir(parents=True)
    (st.d / (TEMPLATE_DIR + "/roles/infra/legacy/X.java.tmpl")
     ).write_text("// 旧产物\n", encoding="utf-8")
    (st.d / (TEMPLATE_DIR + "/manifest.json")).write_text(
        stable_json({"kw_version": KW_VERSION, "files": [TEMPLATE_DIR + "/roles/infra/legacy/X.java.tmpl"]}), encoding="utf-8")
    for argv in (["entries", "--write"], ["pages", "--write"], ["template", "--write"]):
        rc = _run(argv, st.d)[0]
        ok(rc == 0, "%s --write: 退出码 0" % argv[0])
    # --write 必须真的落盘，不能只打报告（曾经因为提前 return 变成空操作）
    ok((st.d / (TEMPLATE_DIR + "/manifest.json")).exists() and (st.d / (TEMPLATE_DIR + "/README.md")).exists()
       and (st.d / NOTES_NAME).exists() and (st.d / (TEMPLATE_DIR + "/roles/svc/controller.java.tmpl")).exists(),
       "template --write: 产物真的落盘（manifest、README、NOTES.md、角色模板）")
    ok(not (st.d / (TEMPLATE_DIR + "/roles/infra")).exists(),
       "template --write: 旧 manifest 里不再产出的模板被清掉，空目录也清掉")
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
    skel = (st.d / (TEMPLATE_DIR + "/roles/svc/config.java.tmpl")
            ).read_text(encoding="utf-8")
    svc = (st.d / (TEMPLATE_DIR + "/roles/svc/service.java.tmpl")
           ).read_text(encoding="utf-8")
    ok("角色级 1 条，符号级 2 条，草稿区待审 1 条，对不上符号 0 条" in buf
       and "// [补注]（svc/src/main/java/demo/infra/config/WebConfig.java::wire）\n// - 如何用：只在装配时调用" in skel
       and "草稿内容不该进模板" not in skel + svc
       and "[补注]（knowledge/template/NOTES.md 里的 svc::service）" in svc and "- 什么时候用：一个角色一条说明" in svc
       and "没登记进模板的声明上的补注 ───" in svc and "PingService.java::pong" in svc and "同类其它文件上的补注" in svc,
       "template: 读 NOTES.md——角色级的进文件头、登记了的声明上的渲染在其上方、同类其它文件上的附在末尾、草稿区不进")
    notes_bytes = (st.d / NOTES_NAME).read_bytes()
    # 补注被存成了 GBK
    (st.d / NOTES_NAME).write_bytes(b"# \xce\xd2\n")
    rc, buf = _run(["template"], st.d)
    ok(rc == 3 and "不是 UTF-8" in buf,
       "template: NOTES.md 不是 UTF-8 时给一句话、退出码 3——模板体系里唯一的人写输入，不裸崩")
    (st.d / NOTES_NAME).write_bytes(notes_bytes)
    # record 上的补注：节点带文件路径之后「路径::名字」对得上，渲染在登记的 record 上方（原来落到「没登记进模板的声明」里）
    cfg_ver = dict(st.cfg, roles=[{"id": "version", "stack": "java-spring",
                   "match": [{"glob": "svc/src/main/java/demo/model/Version.java"}]}])
    (st.d / NOTES_NAME).write_text(notes_bytes.decode("utf-8").replace(
        "\n## 草稿区", "\n### svc/src/main/java/demo/model/Version.java::Version\n- 记录上的说明\n\n## 草稿区", 1), encoding="utf-8")
    LINE_CACHE.clear()
    try:
        out_v, st_v = build_template(
            st.root, st.files, cfg_ver, st.graph, st.groups, load_registry(st.ids))
    finally:
        (st.d / NOTES_NAME).write_bytes(notes_bytes)
    ver = out_v[TEMPLATE_DIR + "/roles/svc/version.java.tmpl"]
    at = ver.find("[补注]（svc/src/main/java/demo/model/Version.java::Version）")
    ok(at >= 0 and "// - 记录上的说明\n" in ver[at:at + 120] and "record $NAME$(" in ver[at:at + 200]
       and "没登记进模板的声明上的补注" not in ver and st_v["notes"]["orphan"] == [],
       "template: 写在 record 上的补注渲染在登记的 record 上方（原来 record 的节点不带路径，补注对不上键、被当成「没登记进模板」）（%s）"
       % ver[at:at + 160] if at >= 0 else "template: record 上的补注（没找到）")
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
           # 12 个模块 × 4 个目录，文件数 1–40 交错
           for i in range(12)}
    top = unroled_rows(big)[:25]
    kept = {(t[0], t[1]) for t in top}
    rest = [len(fs) for m, ds in big.items()
            for d, fs in ds.items() if (m, d) not in kept]
    ok(len(top) == 25 and all(len(a[2]) >= len(b[2]) for a, b in zip(top, top[1:]))
       and len(top[-1][2]) >= max(rest),
       "template: 截前 25 条时留下的确实是文件最多的 25 个目录——模块名排在后面的不吃亏")
    rc, buf = _run(["render"], st.d)
    ok(rc == 0 and "新增" in buf and not (
        st.d / "openwiki/INSTRUCTIONS.md").exists(), "render: 默认只出 diff，不落盘")
    rc, dbuf = _run(["render", "--makefile"], st.d)
    ok(rc == 0 and "再加 --makefile" not in dbuf and "加 --write" in dbuf,
       "render: 已带 --makefile 的空跑不再指人去重复加同一个参数——缺的是 --write")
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
    mk_text = (st.d / "Makefile").read_text(encoding="utf-8")
    ok((st.d / "openwiki/INSTRUCTIONS.md").exists() and (st.d / ".openwikiignore").exists() and (st.d / "knowledge/README.md").exists()
       and "knowledge-wiki:start" in mk_text
       and all(t in mk_text for t in ("wiki-check:", "wiki-refresh:", "wiki-ledger:", "wiki-rules:")),
       "render: 说明、忽略、索引、Makefile 目标（含 wiki-check / wiki-refresh / wiki-ledger / wiki-rules）都写了")
    instr = (st.d / "openwiki/INSTRUCTIONS.md").read_text(encoding="utf-8")
    ok("internal/tsconfig" not in instr and "（单模块仓库）" not in instr and "ui" in instr,
       "render: INSTRUCTIONS 的模块清单按忽略项过滤、只留还有代码的——没代码的配置包不列（照抄 wiki.json 会列上）")
    # Makefile 是要提交的文件：KW 不能写成本机绝对路径（别人的机器上没有这条路）
    from .util import KW_HOME as _kw_home
    kw_line = next(l for l in (
        st.d / "Makefile").read_text(encoding="utf-8").split("\n") if l.startswith("KW ?="))
    kw_py = _kw_home / "scripts" / "kw.py"
    kw_want = ("$(HOME)/" + kw_py.relative_to(Path.home()).as_posix()
               if str(kw_py).startswith(str(Path.home()) + os.sep) else kw_py.as_posix())
    ok(kw_line == 'KW ?= "%s"' % kw_want and (kw_want.startswith("/") or str(Path.home()) not in kw_line),
       "render: Makefile 里的 KW 在家目录下写成 $(HOME)/…——不把本机绝对路径写进要提交的文件；"
       "值带引号：装在带空格的路径下 make 也能跑（%s）" % kw_line)
    ok(".codegraph/" in (st.d / ".gitignore").read_text(encoding="utf-8") and "graphify-out/" in (st.d / ".gitignore").read_text(encoding="utf-8"),
       "render: .gitignore 补了本地索引")
    ok("@AGENTS.md" in (st.d / "CLAUDE.md").read_text(encoding="utf-8"),
       "render: CLAUDE.md 指到 AGENTS.md")


def _repo_wiring(ok, st):
    """接线：不动原文件的行尾；标记手改坏了就报错；缺指针 render 补得上；不是 UTF-8 时两边说法一致。"""
    crlf = ("# 原有说明\r\n\r\n" + AGENTS_START + "\r\n旧块\r\n" +
            AGENTS_END + "\r\n").encode("utf-8")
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
    (st.d / "CLAUDE.md").write_text(st.cm_text.replace("@AGENTS.md\n", ""),
                                    encoding="utf-8")     # 标记还在、指针行被手删
    ok(any(r[0] == "warn" and r[1] == "CLAUDE.md 指针" for r in doctor(
        st.d)[0]), "doctor: CLAUDE.md 的指针行被手删了要提醒")
    rc = _run(["render", "--write"], st.d)[0]
    fixed = (st.d / "CLAUDE.md").read_text(encoding="utf-8")
    ok(rc == 0 and fixed.count("@AGENTS.md") == 1 and fixed.count("## 知识库入口") == 1
       and fixed.count("<!-- knowledge-wiki:claude -->") == 1
       and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(st.d)[0]),
       "render: 体检提醒了缺指针，render --write 就得补得上——标记在、指针缺的只补那一行，不再追加一节")
    (st.d / "CLAUDE.md").write_text("# 项目\n\n```\n<!-- knowledge-wiki:claude -->\n```\n",
                                    encoding="utf-8")   # 标记只在围栏里当示例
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
    ok((st.d / "CLAUDE.md").read_bytes() == fixed4,
       "render: 接好线的 CLAUDE.md 再跑一遍 render --write 一个字节不动——不一次多接一节")
    (st.d / "CLAUDE.md").write_text(st.cm_text, encoding="utf-8")
    ow_bytes = (st.d / "openwiki/INSTRUCTIONS.md").read_bytes()
    # 归用户维护的文件转存成了 GBK
    (st.d / "openwiki/INSTRUCTIONS.md").write_bytes(b"# caf\xe9\n")
    rc = _run(["render"], st.d)[0]
    ok(rc == 0, "render: 不归我们动的文件（建过一次就归用户）读不了也不拦——连只看 diff 都不该被它中止")
    rc = _run(["render", "--write"], st.d)[0]
    ok(rc == 0 and (st.d / "openwiki/INSTRUCTIONS.md").read_bytes() == b"# caf\xe9\n",
       "render: 存成了 GBK 的 OpenWiki 说明——抬头读不出就归用户，--write 也不覆盖它")
    (st.d / "openwiki/INSTRUCTIONS.md").write_bytes(ow_bytes)
    rm_gbk = "# \xd6\xd0\xce\xc4 README\n".encode(
        "latin-1")                    # 存成 GBK 的走查目录
    rm_ok = (st.d / "knowledge/README.md").read_bytes()
    (st.d / "knowledge/README.md").write_bytes(rm_gbk)
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and (st.d / "knowledge/README.md").read_bytes() == rm_gbk and "没动 1 个" in buf,
       "render: 存成 GBK 的 knowledge/README.md 读不出抬头就归用户——不拦接线也不覆盖，与另两个生成物同一套规则（rc=%s）" % rc)
    rm_user = "# 本 wiki 怎么用\n自定义目录\n"
    (st.d / "knowledge/README.md").write_text(rm_user, encoding="utf-8")
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and (st.d / "knowledge/README.md").read_text(encoding="utf-8") == rm_user and "没动 1 个" in buf
       and not any(r[1] == "knowledge/README.md" for r in doctor(st.d)[0]),
       "render: 用户改了 knowledge/README.md 的抬头就归用户——不再无声清掉、体检不催")
    # 还原成 kw 的，别把「归用户」的状态留给后面的用例
    (st.d / "knowledge/README.md").write_bytes(rm_ok)
    gi_half = "# knowledge-wiki：本地索引\ngraphify-out/\n"        # 有注释头、只缺其中一条
    (st.d / ".gitignore").write_text(gi_half, encoding="utf-8")
    rc = _run(["render", "--write"], st.d)[0]
    gt = (st.d / ".gitignore").read_text(encoding="utf-8")
    ok(rc == 0 and gt.startswith(gi_half) and gt.count("# knowledge-wiki：本地索引") == 1 and gt.count(".codegraph/") == 1,
       "render: .gitignore 已有注释头、只缺其中一条时只补缺的条目行——不追加第二个头（%r）" % gt)
    # 纯 CR 行尾的老文件：补指针行也得保住 CR，不整份重排成 LF（git diff 会显示每一行都改了）
    (st.d / "CLAUDE.md").write_bytes("# t\r\r<!-- knowledge-wiki:claude -->\r\r".encode("utf-8"))
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "CLAUDE.md").read_bytes()
    ok(rc == 0 and b"\n" not in raw and raw.count(b"@AGENTS.md") == 1,
       "render: 纯 CR 的 CLAUDE.md 补指针——保住原行尾")
    # 以未闭合围栏结尾的 CLAUDE.md：先把围栏补闭合再追加，指针不落进围栏、也不每跑一遍追加一节
    (st.d / "CLAUDE.md").write_text("# t\n\n```python\nfoo()\n", encoding="utf-8")
    rc = _run(["render", "--write"], st.d)[0]
    fixed = (st.d / "CLAUDE.md").read_text(encoding="utf-8")
    ok(rc == 0 and "```python\nfoo()\n```" in fixed and fixed.count("## 知识库入口") == 1
       and fixed.rstrip().endswith("@AGENTS.md")
       and any(r[1] == "CLAUDE.md 指针" and r[0] == "ok" for r in doctor(st.d)[0]),
       "render: 未闭合围栏结尾的 CLAUDE.md——补一行闭合再追加一节，指针算数")
    _run(["render", "--write"], st.d)
    ok((st.d / "CLAUDE.md").read_text(encoding="utf-8") == fixed,
       "render: 补好的 CLAUDE.md 再跑一遍一个字节不动——不再无界追加")
    (st.d / "CLAUDE.md").write_text(st.cm_text, encoding="utf-8")
    # 围栏里引用的标记原文只是示例：换的是围栏外那块真的，用户写的示例不能被动
    fenced = ("# 说明\n\n```\n" + AGENTS_START + "\n示例\n" + AGENTS_END + "\n```\n\n"
              + AGENTS_START + "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(fenced)
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and "示例".encode("utf-8") in raw and raw.count(AGENTS_START.encode("utf-8")) == 2 and "旧块".encode("utf-8") not in raw
       and not any(r[1] == "AGENTS.md 路由块" and r[0] != "ok" for r in doctor(st.d)[0]),
       "render: AGENTS.md 围栏里的标记示例不算接线标记——替换围栏外那块真的，示例原样保留")
    fenced_t = ("# 说明\n\n~~~\n" + AGENTS_START + "\n示例\n" + AGENTS_END + "\n~~~\n\n"
                # 波浪线围栏里的示例
                + AGENTS_START + "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(fenced_t)
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and "示例".encode("utf-8") in raw and raw.count(AGENTS_START.encode("utf-8")) == 2
       and "旧块".encode("utf-8") not in raw
       and not any(r[1] == "AGENTS.md 路由块" and r[0] != "ok" for r in doctor(st.d)[0]),
       "render: ~~~ 围栏与 ``` 围栏一样算围栏——里面的标记示例不被当成接线标记换掉（rc=%s）" % rc)
    # 正文里、行内代码里提到标记原文：标记只认独占一行的，提到不算「第二处」
    below = ("# 说明\n\n" + AGENTS_START + "\n旧块\n" + AGENTS_END + "\n\n路由块是 `" + AGENTS_START + "` 到 `"
             + AGENTS_END + "` 之间那一段。\n").encode("utf-8")
    above = ("# 说明\n\n路由块是 `" + AGENTS_START + "` 到 `" + AGENTS_END + "` 之间那一段。\n\n"
             + AGENTS_START + "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
    for tag, doc in (("下方", below), ("上方", above)):
        (st.d / "AGENTS.md").write_bytes(doc)
        rc, buf = _run(["render", "--write"], st.d)
        raw = (st.d / "AGENTS.md").read_bytes()
        ok(rc == 0 and "旧块".encode("utf-8") not in raw and "之间那一段".encode("utf-8") in raw
           and raw.count(AGENTS_START.encode("utf-8")) == 2 and raw.count(AGENTS_END.encode("utf-8")) == 2
           and not [r for r in doctor(st.d)[0] if r[1] == "AGENTS.md 路由块" and r[0] != "ok"],
           "render / doctor: 路由块%s用行内代码提到标记原文——只换独占一行的那块真的，提到的那处原样保留，不当成「第二处」（%s）"
           % (tag, buf.strip()[:120]))
    # 路由块上方有没闭合的围栏：真块被围栏吞了、认不出标记在哪——报错让人先补上，不在文末一遍遍追加第二段
    stray = ("# 说明\n\n```txt\n没闭合\n\n" + AGENTS_START +
             "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(stray)
    rc, buf = _run(["render", "--write"], st.d)
    rows = doctor(st.d)[0]
    ok(rc == 3 and "围栏" in buf and (st.d / "AGENTS.md").read_bytes() == stray,
       "render: 路由块上方有没闭合的围栏——报错、退出码 3，一个字不写（原先会在文末再追加一整段，越跑越长）（%s）"
       % buf.strip()[:120])
    ok(any(r[0] == "fail" and r[1] == "AGENTS.md 路由块" and "围栏" in r[2] for r in rows)
       and not any(r[1] == "AGENTS.md 路由块" and "缺 knowledge-wiki 路由块" in r[2] for r in rows),
       "doctor: 没闭合的围栏算失败、写明先补围栏——不开一张 render 兑现不了的「缺路由块」药方")
    (st.d / "AGENTS.md").write_bytes("# 说明\n\n```txt\n到文件尾都没关\n".encode("utf-8"))
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 3 and "围栏" in buf and (st.d / "AGENTS.md").read_text(encoding="utf-8") == "# 说明\n\n```txt\n到文件尾都没关\n",
       "render: 文件尾还在没闭合的围栏里——这时追加的路由块整个落进围栏，同样报错不写")
    # 两段完整路由块拼在一起（分支合并的典型产物）：只换第一段的话第二段永远活着——拒绝写入、点名让人先删
    two = ("# 说明\n\n" + AGENTS_START + "\n旧一\n" + AGENTS_END + "\n\n"
           + AGENTS_START + "\n旧二\n" + AGENTS_END + "\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(two)
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 3 and "第二" in buf and (st.d / "AGENTS.md").read_bytes() == two,
       "render: 两段路由块拼在一起时拒绝写入、点名让人清理——不能只换第一段、旧段一直路由到已删除的层")
    ok(any(r[0] == "fail" and r[1] == "AGENTS.md 路由块" and "第二" in r[2] for r in doctor(st.d)[0]),
       "doctor: 两段路由块与坏标记同罪——fail 并写明先删旧段，不开一张 render 兑现不了的药方")
    (st.d / "AGENTS.md").write_bytes(("# 说明\n\n" +
                                      AGENTS_START + "\n" + AGENTS_END + "\n").encode("utf-8"))
    _run(["render", "--write"], st.d)
    if _NON_ROOT:                                          # root 不受权限位约束，这项没法测
        cfg_saved = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
        cfg2 = json.loads(cfg_saved)
        cfg2["ignore_globs"] = sorted(
            set(cfg2.get("ignore_globs", [])) | {"wtest/**"})
        write_if_changed(st.d / CONFIG_NAME, stable_json(cfg2)
                         )      # 改配置：INSTRUCTIONS 一定有 diff 要写
        ow2 = st.d / "openwiki/INSTRUCTIONS.md"
        ow2.chmod(0o444)
        try:
            rc, buf = _run(["render", "--write"], st.d)
        finally:
            ow2.chmod(0o644)
        ok(rc == 3 and "写不了" in buf and "Traceback" not in buf,
           "render: 写不了的生成物（只读权限）一句话、退出码 3——写路径与读路径一样收敛，不裸抛 OSError 栈（rc=%s）" % rc)
        write_if_changed(st.d / CONFIG_NAME, cfg_saved)
        _run(["render", "--write"], st.d)


def _repo_owned(ok, st):
    """抬头还是 kw 写的生成物跟着 wiki.json 走，用户改了抬头才归用户；读不了的接线文件照实说。"""
    cfg_text = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    cfgd = json.loads(cfg_text)
    cfgd["ignore_globs"] = sorted(
        set(cfgd.get("ignore_globs", [])) | {"legacy/**"})
    write_if_changed(st.d / CONFIG_NAME, stable_json(cfgd))
    # AGENTS.md 的路由块坏了（两段拼在一起）：三个生成物的漂移提醒照报——它们的新内容不依赖 AGENTS.md
    ag_ok = (st.d / "AGENTS.md").read_bytes()
    (st.d / "AGENTS.md").write_bytes(("# 说明\n\n" + AGENTS_START + "\n旧一\n" + AGENTS_END + "\n\n"
                                      + AGENTS_START + "\n旧二\n" + AGENTS_END + "\n").encode("utf-8"))
    rows = doctor(st.d)[0]
    ok(any(r[0] == "warn" and r[1] == ".openwikiignore" and "render --write" in r[2] for r in rows)
       and any(r[0] == "warn" and r[1] == "openwiki/INSTRUCTIONS.md" and "render --write" in r[2] for r in rows)
       and any(r[0] == "fail" and r[1] == "AGENTS.md 路由块" for r in rows),
       "doctor: AGENTS.md 的路由块坏了，生成物的漂移提醒照报——接线的错不把它们的行吞掉，也不开一张 render 兑现不了的药方")
    (st.d / "AGENTS.md").write_bytes(ag_ok)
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
    from .render import kw_owned as _kw_owned, KW_HEADS
    big = st.d / "openwiki/INSTRUCTIONS.md"
    big.write_bytes(big.read_bytes() + b"\n" + b"x" * 5000)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        owned = _kw_owned(
            big, (big.read_bytes().split(b"\n", 1)[0].decode("utf-8"),))
    ok(owned and not err.getvalue(), "render: 只为看抬头读生成物时不触发截断告警、不读整个文件")
    # 盘上第一行与 kw 写过的抬头逐字全等（BOM、行尾空白不算）才归 kw：三个模板的第一行都得登记在 KW_HEADS 里
    for rel, tpl in ((".openwikiignore", None), ("openwiki/INSTRUCTIONS.md", "openwiki-INSTRUCTIONS.md"),
                     ("knowledge/README.md", "knowledge-README.md")):
        head = KW_HEADS[rel][0] if tpl is None else (
            KW_HOME / "templates" / tpl).read_text(encoding="utf-8").split("\n", 1)[0]
        ok(head in KW_HEADS[rel], "render: %s 模板的第一行登记在 KW_HEADS 里——模板抬头改了措辞，新写法要加进去、旧写法留着（%r）" % (
            rel, head))
    big.write_bytes(
        b"\xef\xbb\xbf" + (KW_HEADS["openwiki/INSTRUCTIONS.md"][0] + "\r\n正文\r\n").encode("utf-8"))
    ok(_kw_owned(big, KW_HEADS["openwiki/INSTRUCTIONS.md"]),
       "render: 带 BOM、CRLF 的抬头也算 kw 写的（逐字比对前先去掉）")
    # 旧版措辞的抬头：登记在 KW_HEADS 里就仍认得是 kw 的——重生成，存量仓库不静默失管
    from . import render as render_mod
    keep = render_mod.KW_HEADS["openwiki/INSTRUCTIONS.md"]
    render_mod.KW_HEADS["openwiki/INSTRUCTIONS.md"] = keep + \
        ("# OpenWiki 说明（旧版措辞）",)
    big.write_bytes("# OpenWiki 说明（旧版措辞）\n正文\n".encode("utf-8"))
    try:
        rc, buf = _run(["render", "--write"], st.d)
    finally:
        render_mod.KW_HEADS["openwiki/INSTRUCTIONS.md"] = keep
    ok(rc == 0 and "knowledge-wiki 生成" in big.read_text(encoding="utf-8"),
       "render: 旧版措辞的 INSTRUCTIONS 抬头登记在 KW_HEADS 里就仍认得是 kw 的——重生成，存量仓库不静默失管")
    big.write_bytes(
        ("﻿" + KW_HEADS["openwiki/INSTRUCTIONS.md"][0] + "\n正文\n").encode("utf-8"))
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and not big.read_bytes().startswith(b"\xef\xbb\xbf") and "knowledge-wiki 生成" in big.read_text(encoding="utf-8"),
       "render: 被记事本重存加了 BOM 的生成物还是 kw 的——重生成，不像「归用户维护」那样静默跳过")
    # 只改了第一行后半、或自己维护的文件恰好以同一抬头开头：不是 kw 写过的任何一种抬头——归用户，不覆盖
    tuned = (
        "# OpenWiki 说明（knowledge-wiki 生成的定稿；OpenWiki 只读不改）（我们仓库补的一句）\n正文\n").encode("utf-8")
    big.write_bytes(tuned)
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and big.read_bytes() == tuned and "没动 1 个" in buf
       and not any(r[1] == "openwiki/INSTRUCTIONS.md" for r in doctor(st.d)[0]),
       "render: 只在第一行后半补了一句的 INSTRUCTIONS 归用户——前缀还在也不覆盖、不催（%s）" % buf.strip().split("\n")[-1])
    mine = "# knowledge/ 目录说明（人工维护）\n自己写的目录\n"
    (st.d / "knowledge/README.md").write_text(mine, encoding="utf-8")
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and (st.d / "knowledge/README.md").read_text(encoding="utf-8") == mine and "没动 2 个" in buf
       and not any(r[1] == "knowledge/README.md" for r in doctor(st.d)[0]),
       "render: 用户自己维护的 README 以同一抬头开头也归用户——不整份覆盖（%s）" % buf.strip().split("\n")[-1])
    # 模板第一行没登记：重生成一次之后它就不在表里、被判成归用户——当场点名
    render_mod.KW_HEADS["openwiki/INSTRUCTIONS.md"] = ("# OpenWiki 说明（别的措辞）",)
    try:
        rc, buf = _run(["render", "--write"], st.d)
    finally:
        render_mod.KW_HEADS["openwiki/INSTRUCTIONS.md"] = keep
    ok(rc == 3 and "KW_HEADS" in buf and big.read_bytes() == tuned,
       "render: 模板第一行没登记在 KW_HEADS 里就停、退出码 3——不写出一个下次就被判成「归用户」的文件（%s）" % buf.strip()[:120])
    big.write_bytes((KW_HEADS["openwiki/INSTRUCTIONS.md"]
                    [0] + "\n正文\n").encode("utf-8"))     # 还原成 kw 的
    (st.d / "knowledge/README.md").write_text(
        KW_HEADS["knowledge/README.md"][0] + "\n", encoding="utf-8")
    _run(["render", "--write"], st.d)
    _run(["render", "--write"], st.d)
    # 配置还原，生成物跟着还原
    write_if_changed(st.d / CONFIG_NAME, cfg_text)
    _run(["render", "--write"], st.d)
    (st.d / ".openwikiignore").write_text("# 我自己维护的忽略表\nkeep.me\n", encoding="utf-8")
    rc, buf = _run(["render", "--write"], st.d)
    ok(rc == 0 and (st.d / ".openwikiignore").read_text(encoding="utf-8") == "# 我自己维护的忽略表\nkeep.me\n"
       and "没动 1 个" in buf and not any(r[1] == ".openwikiignore" for r in doctor(st.d)[0]),
       "render: 用户改了抬头的 .openwikiignore 归用户——不覆盖、如实说没动，体检也不催")
    (st.d / ".openwikiignore").unlink()
    _run(["render", "--write"], st.d)
    # GBK 的 CLAUDE.md
    (st.d / "CLAUDE.md").write_bytes(b"# caf\xe9\n")
    gi_bytes = (st.d / ".gitignore").read_bytes()
    # GBK 的 .gitignore
    (st.d / ".gitignore").write_bytes(b"# caf\xe9\n")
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
            # doctor 一旦回归成裸崩，也不能把文件留在 000
            (st.d / "AGENTS.md").chmod(0o644)
        ok(any(r[0] == "fail" and r[1] == "AGENTS.md 读不了" and "不是 UTF-8" not in r[2] for r in rows),
           "doctor: 没有读权限的接线文件照实说读不了，不说成编码问题")
    doc = ("文档里引用了标记原文：" + AGENTS_END + "\n\n" + AGENTS_START +
           "\n旧块\n" + AGENTS_END + "\n").encode("utf-8")
    (st.d / "AGENTS.md").write_bytes(doc)
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and raw.startswith("文档里引用了标记原文：".encode("utf-8")) and "旧块".encode("utf-8") not in raw
       and raw.count(AGENTS_END.encode("utf-8")) == 2,
       "render: 只认 start 之后的 end 标记——上方文档里引用了标记原文不算坏")
    (st.d / "AGENTS.md").write_bytes(b"# a\n\nb\r\n\n" +
                                     AGENTS_START.encode("utf-8") + b"\nold\n" + AGENTS_END.encode("utf-8") + b"\n")
    rc = _run(["render", "--write"], st.d)[0]
    raw = (st.d / "AGENTS.md").read_bytes()
    ok(rc == 0 and raw.count(b"\r\n") == 1 and b"old" not in raw,
       "render: 以 LF 为主、混了一行 CRLF 的文件，新块照 LF 写——不被那一行带偏")


def _repo_boot(ok, st):
    """首次接线：OpenWiki 说明按写完之后算，第二遍 render 一个字节都不用改；.openwikiignore 的默认项。"""
    from .render import plan_render
    with _tmp("kw-selftest-boot-") as boot:
        (boot / "CLAUDE.md").write_text("# 项目\n", encoding="utf-8")
        bcfg = {"stacks": [], "modules": [], "ignore_globs": [],
                "language": "zh-CN", "host": "none"}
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
        ok("knowledge/cards/index.md" in (first.get("AGENTS.md") or "") + (first.get("openwiki/INSTRUCTIONS.md") or "")
           and "cards/index.md" in (first.get("knowledge/README.md") or ""),
           "render: 路由块、knowledge/README、OpenWiki 说明都指向卡片索引 knowledge/cards/index.md——新会话找得到有哪些卡、能按标签反查"
           "（README 自己在 knowledge/ 下，写相对路径）")
        ign = first.get(".openwikiignore") or ""
        with _tmp("kw-selftest-cm-") as fresh:
            with_cm = dict(plan_render(fresh, [], dict(
                bcfg, host="none"), claude_md=True))
            ok("@AGENTS.md" in with_cm.get("CLAUDE.md", ""),
               "render --claude-md: 冷启动的仓库没有 CLAUDE.md 时建一个只有 @AGENTS.md 指针的——"
               "不然 Claude Code 不会加载 AGENTS.md 的路由块（%s）" % with_cm.get("CLAUDE.md"))
            ok("根目录 CLAUDE.md 里的约定与坑" in (with_cm.get("openwiki/INSTRUCTIONS.md") or ""),
               "render --claude-md: 坑清单按「这一轮写完之后」算——CLAUDE.md 还没落盘也要列它，"
               "首跑就稳定、doctor 不误报漂移（%s）" % [l for l in (with_cm.get("openwiki/INSTRUCTIONS.md") or "").split("\n")
                                           if "约定与坑" in l])
        ok("knowledge/entries/**" in ign and "knowledge/template/**" in ign and "knowledge/cards/缺卡清单.md" in ign
           and "knowledge/cards/evidence.json" in ign,
           "render: .openwikiignore 默认带上 kw 自己的确定性生成物（入口索引、模板、登记表、指纹、缺卡清单）——wiki.json 一条忽略项"
           "都没写时也写这个文件。不带的话 OpenWiki 每次更新都把上千页生成物当成「上次更新之后改过的路径」，永远不返回 noop（%s）"
           % ign.strip().split("\n")[-3:])
        # language 写成 null：cfg.get 的默认值只在键缺失时生效，str(None) 会把字面量 None 写进说明
        with _tmp("kw-selftest-lang-") as lang:
            instr2 = dict(plan_render(lang, [], {"language": None, "stacks": [], "modules": [],
                                                 "ignore_globs": [], "host": "none"})).get("openwiki/INSTRUCTIONS.md") or ""
            ok("语言：zh-CN" in instr2 and "None" not in instr2,
               "render: wiki.json 的 language 写成 null 也按 zh-CN 算——不把字面量 None 写进说明（%s）"
               % [l for l in instr2.split("\n") if "语言" in l])
        from .util import md_path
        with _tmp("kw-selftest-walk-") as wt:
            (wt / "knowledge").mkdir()
            (wt / "knowledge/下单(旧版)-实现走查.md").write_text(
                "> **是什么**：登录 | 老流程\n> **交付坐标**：docs/x.md\n", encoding="utf-8")
            (wt / "knowledge/列表式.md").write_text(
                "> - **是什么**：列表式抬头\n> - **交付坐标**：docs/y.md\n", encoding="utf-8")
            (wt / "knowledge/.draft.md").write_text("> **是什么**：草稿\n", encoding="utf-8")
            (wt / "knowledge/crlf.md").write_bytes(
                "> **是什么**：Windows 里存的走查\r\n> **交付坐标**：`docs/z.md`\r\n".encode("utf-8"))
            rd = dict(plan_render(wt, [], {"stacks": [], "modules": [], "ignore_globs": [],
                                           "language": "zh-CN", "host": "none"}))["knowledge/README.md"]
            row = next((l for l in rd.split("\n") if "crlf.md" in l), "")
            ok(row == "| [crlf.md](crlf.md) | Windows 里存的走查 | docs/z.md |",
               "render: CRLF 存的走查页——引用块里的值不带行尾的回车，单元格不多出一个反引号把表格行撑断（%r）" % row)
            ok(".draft.md" not in rd,
               "render: knowledge/ 下的点号开头隐藏草稿不进 README 目录——pathlib 的 glob 不跳它们")
            ok("列表式抬头" in rd and "> -" not in rd,
               "render: 引用块里写成列表的「是什么」也取得出值——成员判断与剥前缀同一条正则，不把整行原文进表格")
            ok("\\|" in rd and ("](%.60s" % md_path("下单(旧版)-实现走查.md")) in rd,
               "render: 目录行的链接过 md_path、单元值里的 | 转义——空格括号处不断链、表格不被撑成五列")
        from .render import _fill
        ok(_fill("a {{x}} b", {"x": "1"}) == "a 1 b" and "未登记" in _err(_fill, "a {{y}} b", {"x": "1"}),
           "render: 模板里有未登记的占位符当场点名——不静默替换成空串（残缺行过任何闸都不响）")


def _repo_stale(ok, st):
    """叙事层保鲜：repo-file / repo-lines 两种指纹、被引用的文件没了、上次更新之后改过的源文件、未提交的文件单算。"""
    good = hashlib.sha256((st.d / "README.md").read_bytes()).hexdigest()
    bad = "0" * 64
    claims = {"claims": [{"id": "c1", "evidence": [{"resource": "repo://README.md", "version": "repo-file-v1:sha256:" + good}]},
                         {"id": "c2", "evidence": [{"resource": "repo://svc/src/main/java/demo/api/PingService.java", "version": "repo-file-v1:sha256:" + bad}]}]}
    (st.d / "openwiki/x").mkdir(parents=True, exist_ok=True)
    # claims 与页面成对：只有 claims、没有页面的样子留到后面单独验
    overview = st.d / "openwiki/x/overview.md"
    overview_text = "---\ntitle: 总览\n---\n# 总览\n"
    overview.write_text(overview_text, encoding="utf-8")
    (st.d / "openwiki/.claims/x").mkdir(parents=True, exist_ok=True)
    (st.d / "openwiki/.claims/x/overview.json").write_text(stable_json(claims), encoding="utf-8")
    pages, info = openwiki_stale(st.d)
    ok(info["evidence"] == 2 and info["stale"] ==
       1 and pages[0]["stale"] == 1, "stale: 恰好抓到指纹变了的那条")
    rc, buf = _run(["stale"], st.d)
    ok(rc == 1 and "x/overview.md" in buf, "stale: 有过期页时退出码 1")

    # repo-lines-v1：OpenWiki 现在写的行段证据（真实仓库里占八成）。指纹 = 整段原文的哈希，加行数、首末行、前后各至多 3 行上下文的哈希；
    # 只认整文件指纹的话这类证据全被跳过——改了被引用的代码，叙事层照样报「没有过期页」
    # 照 OpenWiki resolver.js 的 splitSourceLines：每行连着自己的换行符，结尾的换行不多出一行
    def _lines(data):
        parts = data.decode("utf-8").split("\n")
        return [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

    def _h(block):                             # 它的 hashText(getLineRangeContent(…))：整段原文（连换行符）的 sha256
        return hashlib.sha256("".join(block).encode("utf-8")).hexdigest()

    def _ver(ls, a, b):                         # 照 OpenWiki 的写法造一条指纹：严格 7 字段、行号 1 基含首尾、base64url 不补「=」
        meta = {"selectedLineCount": b - a + 1, "firstSelectedLineHash": _h([ls[a - 1]]),
                "lastSelectedLineHash": _h([ls[b - 1]]), "precedingContextLineCount": min(3, a - 1),
                "precedingContextHash": _h(ls[max(a - 4, 0):a - 1]), "followingContextLineCount": len(ls[b:b + 3]),
                "followingContextHash": _h(ls[b:b + 3])}
        # 默认 json.dumps 带空格（457 字节 → 610 % 4 = 2，不补 = 的长度不是 4 的倍数），不靠塞多余键凑数
        b64 = base64.urlsafe_b64encode(json.dumps(
            meta).encode("utf-8")).decode("ascii").rstrip("=")
        # 版本串里的哈希是整段原文的，不是首行的
        return "repo-lines-v1:sha256:%s:%s" % (_h(ls[a - 1:b]), b64)

    src = st.d / "svc/src/main/java/demo/api/PingService.java"
    src_bytes = src.read_bytes()
    res = "repo://svc/src/main/java/demo/api/PingService.java#L5-L7"
    cfile = st.d / "openwiki/.claims/x/overview.json"

    def _stale_with(version, resource=res):
        cfile.write_text(stable_json({"claims": [{"id": "c3", "evidence": [{"resource": resource, "version": version}]}]}),
                         encoding="utf-8")
        return openwiki_stale(st.d)[1]

    ver = _ver(_lines(src_bytes), 5, 7)
    ok(len(ver.split(":", 3)[
       3]) % 4 != 0, "stale: 回归用的 repo-lines-v1 载荷不补「=」、长度不是 4 的倍数——照 OpenWiki 的真实写法")
    info = _stale_with(ver)
    ok(info["evidence"] == 1 and info["stale"] == 0 and info["unsupported"] == 0,
       "stale: repo-lines-v1 的行段证据计入比对，没改过是新鲜的")
    block, meta64 = ver.split(":", 3)[2:]       # 版本串里的整段哈希与 base64 的元数据

    def _rehash(h, b64=meta64):                 # 换掉整段哈希或元数据，其余照旧
        return "repo-lines-v1:sha256:%s:%s" % (h, b64)

    src.write_bytes(src_bytes.replace(
        b"@Service\n", b"@ServiceX\n"))      # 只改行段中间那行，首末行没动
    ok(_stale_with(ver)["stale"] == 1,
       "stale: 行段中间的行改了、首末行没动——过期（版本串里的整段哈希对不上）")
    ok(_stale_with(_rehash(("1" if block[0] == "0" else "0") + block[1:]))["stale"] == 1,
       "stale: 版本串里的整段哈希坏了——过期")
    src.write_bytes(src_bytes)                 # 换回原文：下面几条看重定位与元数据校验
    # #21: 资源跨度与元数据行数打架（文件未改）：OpenWiki 把 #L 当提示、按 selectedLineCount 重定位，唯一命中判新鲜
    ok(_stale_with(ver, res.replace("#L5-L7", "#L5-L6"))["stale"] == 0,
       "stale: 资源跨度被写短但文件未改——照 resolver.js 按 selectedLineCount 重定位，唯一命中判新鲜")
    # #19: 元数据严格 7 字段、范围与 64 位小写哈希校验（缺键、多余键、上下文 > 3、坏哈希都判过期）
    strict_bad = []
    for mut in (lambda d: d.pop("firstSelectedLineHash"),
                lambda d: d.__setitem__("extra", 1),
                lambda d: d.__setitem__("precedingContextLineCount", 4),
                lambda d: d.__setitem__("followingContextLineCount", 4),
                lambda d: d.__setitem__("lastSelectedLineHash", "Z" * 64)):
        mm = json.loads(base64.urlsafe_b64decode(
            meta64 + "=" * (-len(meta64) % 4)))
        mut(mm)
        b64m = base64.urlsafe_b64encode(json.dumps(
            mm).encode("utf-8")).decode("ascii").rstrip("=")
        strict_bad.append(_stale_with(_rehash(block, b64m))["stale"])
    ok(strict_bad == [1] * 5,
       "stale: 元数据校验与 resolver.js 对齐（精确 7 字段、上下文 0..3、64 位小写哈希）——不合规算过期（%s）" % (strict_bad,))
    src.write_bytes(src_bytes.replace(
        b"public class PingService {", b"public class PingServiceX {"))
    ok(_stale_with(ver)["stale"] == 1, "stale: 行段里的一行改了——过期")
    src.write_bytes(src_bytes)
    src.write_bytes(
        b"// \xe6\x96\xb0\xe5\xa2\x9e\xe7\x9a\x84\xe4\xb8\x80\xe8\xa1\x8c\n" + src_bytes)      # 上方插一行
    ok(_stale_with(ver)["stale"] == 0, "stale: 被引用的行段上方插了行、原文还在——不算过期")
    src.write_bytes(src_bytes.replace(
        b"public String pong() {", b"public String ping() {"))   # 只动了后面的上下文行
    ok(_stale_with(ver)["stale"] == 0, "stale: 只改了行段外面的上下文行——不算过期")
    # 结尾的换行不多出一行（照 OpenWiki 的切法）；末行没有换行符时也不给它补——补了的话这种文件最后几行永远对不上
    (st.d / "stale-tail").mkdir(parents=True, exist_ok=True)
    tail, tail_res = st.d / "stale-tail/t.txt", "repo://stale-tail/t.txt"
    tail.write_bytes(b"a\n\n")
    tv = _ver(_lines(b"a\n\n"), 2, 2)          # 引的是末尾那个空行
    ok(_stale_with(tv, tail_res + "#L2")
       ["stale"] == 0, "stale: 引用末尾空行的证据，文件没改——新鲜")
    tail.write_bytes(b"a\n")                   # 被引用的那个空行删掉了
    ok(_stale_with(tv, tail_res + "#L2")["stale"] == 1,
       "stale: 被引用的末尾空行删掉了——过期（split 多出的那个空元素不能顶替它）")
    tail.write_bytes(b"a\nb")                  # 末行没有换行符
    ok(_stale_with(_ver(_lines(b"a\nb"), 1, 2), tail_res + "#L1-L2")["stale"] == 0
       and _stale_with(_ver(_lines(b"a\nb"), 2, 2), tail_res + "#L2")["stale"] == 0,
       "stale: 行段落到没有换行符的末行——照原文算，不给它补换行")
    # #1: 整文件证据对含非 UTF-8 字节的文件，与 OpenWiki 同口径（utf8 replace 解码后再 sha256）
    nonutf = st.d / "stale-tail/gbk.txt"
    (st.d / "stale-tail").mkdir(parents=True, exist_ok=True)
    raw_bad = b"hello \xff world\n"
    nonutf.write_bytes(raw_bad)
    dec_h = hashlib.sha256(raw_bad.decode(
        "utf-8", "replace").encode("utf-8")).hexdigest()
    raw_h = hashlib.sha256(raw_bad).hexdigest()
    ok(_stale_with("repo-file-v1:sha256:" + dec_h, "repo://stale-tail/gbk.txt")["stale"] == 0
       and _stale_with("repo-file-v1:sha256:" + raw_h, "repo://stale-tail/gbk.txt")["stale"] == 1,
       "stale: 整文件证据对含非 UTF-8 字节的文件按 UTF-8 replace 解码后取哈希——与 OpenWiki resolver.js 同口径")
    # #2: 行段重定位——唯一内容命中直接新鲜（即使前后上下文改了）；多处命中再用上下文消歧，歧义判过期
    reloc = st.d / "stale-tail/reloc.txt"
    reloc_orig = b"A\nB\nC\nX1\nX2\nZ\n"
    reloc.write_bytes(reloc_orig)
    rv = _ver(_lines(reloc_orig), 4, 5)
    reloc.write_bytes(b"Q\nR\nX1\nX2\nZ\n")       # 删掉上方两行，上下文全变，但 X1\nX2 全文唯一
    ok(_stale_with(rv, "repo://stale-tail/reloc.txt#L4-L5")["stale"] == 0,
       "stale: 行段挪位且前后上下文改了、但原文全文唯一——照 resolver.js 判新鲜，不误报过期")
    dup_orig = b"U1\nX1\nX2\nV1\nU2\nX1\nX2\nV2\n"
    reloc.write_bytes(dup_orig)
    dv = _ver(_lines(dup_orig), 6, 7)             # 第二处 X1\nX2（上下文 U2 / V2）
    # 上方插一行：两处 X1\nX2，靠上下文 U2/V2 唯一消歧
    reloc.write_bytes(b"TOP\n" + dup_orig)
    ok(_stale_with(dv, "repo://stale-tail/reloc.txt#L6-L7")["stale"] == 0,
       "stale: 同文多处命中时靠上下文唯一消歧——新鲜")
    # before=1, after=1：复制一份后两处上下文都完全相同 → 歧义
    amb_orig = b"U\nX\nV\n"
    reloc.write_bytes(amb_orig)
    av = _ver(_lines(amb_orig), 2, 2)
    reloc.write_bytes(b"TOP\nU\nX\nV\nU\nX\nV\n")
    ok(_stale_with(av, "repo://stale-tail/reloc.txt#L2")["stale"] == 1,
       "stale: 同文多处命中且上下文也歧义——照 resolver.js 判过期")
    # #24: CRLF 字节精确口径（行段内改换行符 = 过期；行段外 CRLF 行变动不影响）
    crlf_f = st.d / "stale-tail/crlf.txt"
    crlf_orig = b"top\r\nkeep1\r\nkeep2\r\nbot\r\n"
    crlf_f.write_bytes(crlf_orig)
    cv = _ver(_lines(crlf_orig), 2, 3)
    crlf_f.write_bytes(b"top_changed\r\nkeep1\r\nkeep2\r\nbot_changed\r\n")
    ok(_stale_with(cv, "repo://stale-tail/crlf.txt#L2-L3")["stale"] == 0,
       "stale: CRLF 文件只改行段外面的行——新鲜")
    crlf_f.write_bytes(b"top\r\nkeep1\nkeep2\n\r\nbot\r\n")
    ok(_stale_with(cv, "repo://stale-tail/crlf.txt#L2-L3")["stale"] == 1,
       "stale: CRLF 文件行段里的换行符改了——过期（与 OpenWiki 同口径）")
    # #16: 文件名字面带 #L5（OpenWiki 编码为 %23）：按 resource.js 先切 # 再解码，精准命中
    sharp = st.d / "stale-tail/notes a#L5"
    sharp.write_bytes(b"hi\n")
    ok(_stale_with("repo-file-v1:sha256:" + hashlib.sha256(b"hi\n").hexdigest(),
                   "repo://stale-tail/notes%20a%23L5")["stale"] == 0,
       "stale: 文件名含字面 #L5（编码为 %23）——先切 # 再解码，不被误拆成跨度")
    shutil.rmtree(st.d / "stale-tail", ignore_errors=True)
    src.write_bytes(src_bytes)
    src.write_bytes(b"// moved\n" + src_bytes.replace(b"public String pong() {", b"public String ping() {")
                    .replace(b"/** \xe4\xb8\x9a\xe5\x8a\xa1\xe6\x9c\x8d\xe5\x8a\xa1\xe3\x80\x82 */", b"/** changed */"))
    ok(_stale_with(ver)["stale"] == 1, "stale: 行段挪了位置、内容也变了——过期")
    # 指纹里的元数据被手改坏了（计数字段不是整数、行数是 0 或负数）：算过期，不裸崩
    bad_int = []
    for over in ({"selectedLineCount": "abc"}, {"precedingContextLineCount": "2.0"}, {"followingContextLineCount": [3]},
                 {"selectedLineCount": -3}, {"selectedLineCount": 0}, {
                     "selectedLineCount": "3"}, {"selectedLineCount": True},
                 {"followingContextLineCount": 2.5}):
        meta = json.loads(base64.b64decode(meta64 + "=" * (-len(meta64) % 4)))
        meta.update(over)
        try:
            bad_int.append(_stale_with(_rehash(
                block, base64.b64encode(json.dumps(meta).encode("utf-8")).decode("ascii").rstrip("=")))["stale"])
        except (TypeError, ValueError) as e:
            bad_int.append("%s" % type(e).__name__)
    ok(bad_int == [1] * 8, "stale: 指纹元数据里的计数字段不是整数（字符串、布尔、小数）、行数是 0 或负数——算过期，不给裸堆栈；"
       "负数行数会让负下标从文件尾取行、0 会被 or 吞掉，已损坏的证据可能被碰巧判成「新鲜」（%s）" % (bad_int,))
    src.write_bytes(src_bytes)
    src.rename(st.d / "svc/src/main/java/demo/api/PingService.java.bak")
    info = _stale_with(ver)
    ok(info["stale"] == 1 and info["missing"]
       == 1, "stale: 被引用的文件没了——过期并计入「文件已不存在」")
    (st.d / "svc/src/main/java/demo/api/PingService.java.bak").rename(src)
    info = _stale_with("repo-lines-v9:sha256:abc")
    rc, buf = _run(["stale"], st.d)
    ok(info["evidence"] == 0 and info["unsupported"] == 1 and rc == 1 and "1 条" in buf and "没比对" in buf
       and "退出码 1" in buf,
       "stale: 指纹格式不认识的证据如实报出来（没比对），不悄悄跳过——有没比对过的就退出码 1，靠退出码判断的脚本"
       "不会把它读成「叙事层不用动」")

    def _shape(obj):                            # 写一份形状任意的 claims → 汇总；裸崩了给异常本身
        cfile.write_text(stable_json(obj), encoding="utf-8")
        try:
            return openwiki_stale(st.d)[1]
        except (TypeError, AttributeError, ValueError) as e:
            return e

    def _evidence_rows():
        return [r for r in doctor(st.d)[0] if r[1] == "叙事层证据"]

    broken = [_shape(o) for o in ({"claims": None}, {"claims": "c"}, {"claims": [2]}, [], {"claims": [{"evidence": None}]},
                                  {"claims": [{"evidence": [1]}]})]
    ok(all(isinstance(i, dict) and i.get("bad_claims") == ["x/overview.md"] for i in broken),
       "stale: claims 形状坏了（claims / evidence 不是列表、条目不是对象、文件不是对象）——点名这一页没比对过，不裸崩；"
       "裸崩的退出码 1 还与「有过期页」撞车（%s）"
       % [i.get("bad_claims") if isinstance(i, dict) else type(i).__name__ for i in broken])
    i = _shape(
        {"claims": [{"id": "c3", "evidence": [{"resource": res, "version": ver}]}, 2]})
    ok(i.get("evidence") == 1 and i.get("stale") == 0 and i.get("bad_claims") == ["x/overview.md"],
       "stale: 坏条目旁边的好证据照比，这一页照样点名")
    # 带 BOM 的 claims（Windows 编辑器一存就有）：以前解析失败被静默跳过，证据全过期也报「没有过期页」
    cfile.write_bytes(b"\xef\xbb\xbf" + stable_json({"claims": [{"id": "c3", "evidence": [
        {"resource": "repo://README.md", "version": "repo-file-v1:sha256:" + bad}]}]}).encode("utf-8"))
    i = openwiki_stale(st.d)[1]
    ok(i["evidence"] == 1 and i["stale"] == 1 and not i.get(
        "bad_claims"), "stale: 带 BOM 的 claims 照样比对——不让整页证据没比过却算新鲜")
    cfile.write_text("{not json", encoding="utf-8")
    rc, buf = _run(["stale"], st.d)
    rows = _evidence_rows()
    ok(rc == 1 and "x/overview.md" in buf and "没比对" in buf and "没有过期页" not in buf
       and _run(["stale", "--json"], st.d)[0] == 1
       and json.loads(_run(["stale", "--json"], st.d)[1])["info"].get("bad_claims") == ["x/overview.md"]
       and bool(rows) and rows[0][0] == "warn" and "读不了" in rows[0][2],
       "stale / doctor: claims 读不了、不是 JSON——点名这一页没比对过（文本与 --json 都带），退出码 1，体检记 warn，不再说「叙事层不用动」")
    # 换回好的 claims：下面这条只看目录读不了
    cfile.write_text(stable_json(claims), encoding="utf-8")
    locked = st.d / "openwiki/.claims/locked"
    locked.mkdir(parents=True, exist_ok=True)
    (locked /
     "gone.json").write_text(stable_json({"claims": []}), encoding="utf-8")
    locked.chmod(0)
    try:
        try:
            os.listdir(locked)
            denied = False
        except OSError:
            denied = True
        i = openwiki_stale(st.d)[1]
    finally:
        locked.chmod(0o755)
    shutil.rmtree(locked, ignore_errors=True)
    ok(not denied or i.get("bad_claims") == [".claims/locked/"],
       "stale: .claims 下有读不了的目录（rglob 遇到会静默跳过）——照实点名，不让里面的页从清单里消失")
    # 页面文件丢了、claims 还在：以前照样「没有过期页」退出 0
    cfile.write_text(stable_json({"claims": [{"id": "c3", "evidence": [
        {"resource": "repo://README.md", "version": "repo-file-v1:sha256:" + good}]}]}), encoding="utf-8")
    overview.unlink()
    rc, buf = _run(["stale"], st.d)
    rows = _evidence_rows()
    i = openwiki_stale(st.d)[1]
    overview.write_text(overview_text, encoding="utf-8")
    ok(i.get("lost_pages") == ["x/overview.md"] and rc == 1 and "x/overview.md（页面文件不在了）" in buf
       and bool(rows) and rows[0][0] == "warn" and "页面文件不在了" in rows[0][2],
       "stale / doctor: 页面文件丢了、claims 还在——点名并退出码 1，体检记 warn")
    # #3/#4/#8/#9/#10/#11/#12/#20: 越界、安全闸、坏 resource、退化/超长/非法跨度、混搭、落页计数
    with _tmp("kw-selftest-out-") as t:
        outside = t / "outside.txt"
        outside.write_bytes(b"outside\n")
        oh = hashlib.sha256(b"outside\n").hexdigest()
        sym = st.d / "stale-sym.md"
        sym.symlink_to(st.d / "README.md")
        try:
            empty_meta = base64.urlsafe_b64encode(json.dumps({
                "selectedLineCount": 0, "firstSelectedLineHash": "0" * 64, "lastSelectedLineHash": "0" * 64,
                "precedingContextLineCount": 0, "precedingContextHash": _h([]),
                "followingContextLineCount": 0, "followingContextHash": _h([]),
            }).encode("utf-8")).decode("ascii").rstrip("=")
            empty_ver = "repo-lines-v1:sha256:%s:%s" % (_h([]), empty_meta)
            evs = [
                {"resource": "repo://" +
                    os.path.relpath(outside, st.d), "version": "repo-file-v1:sha256:" + oh},
                {"resource": "repo://" +
                    str(outside).replace("/", "%2F"), "version": "repo-file-v1:sha256:" + oh},
                # #3: Windows 根相对路径 /x、%5Cx、反斜杠穿越
                {"resource": "repo://%2Fx", "version": "repo-file-v1:sha256:" + oh},
                {"resource": "repo://%5Cx", "version": "repo-file-v1:sha256:" + oh},
                {"resource": "repo://a%5C..%5C..%5Cx",
                    "version": "repo-file-v1:sha256:" + oh},
                # #11: .git/、openwiki/（大小写不敏感）与符号链接
                {"resource": "repo://.git/HEAD",
                    "version": "repo-file-v1:sha256:" + oh},
                {"resource": "repo://OPENWIKI/x/overview.md",
                    "version": "repo-file-v1:sha256:" + oh},
                {"resource": "repo://stale-sym.md",
                    "version": "repo-file-v1:sha256:" + good},
                # #4: resource 缺失、空串、repo:// 解析失败（外链仍跳过）
                {"resource": None, "version": "repo-file-v1:sha256:" + good},
                {"resource": "", "version": "repo-file-v1:sha256:" + good},
                {"resource": "repo://", "version": "repo-file-v1:sha256:" + good},
                {"resource": "https://example.com/doc", "version": "http-v1"},
                # #8: 退化跨度 #L2-L1 不能靠空切片凑出新鲜
                {"resource": "repo://README.md#L2-L1", "version": empty_ver},
                # #9: 超 4300 位数字不触发 int() ValueError 裸崩
                {"resource": "repo://README.md#L" + "9" * 4301, "version": ver},
                # #10: 带跨度却配 repo-file-v1 混搭，不静默按整文件比
                {"resource": res, "version": "repo-file-v1:sha256:" +
                    hashlib.sha256(src_bytes).hexdigest()},
                # #20: 非法跨度语法与非法百分号编码
                {"resource": "repo://README.md#L5-7", "version": ver},
                {"resource": "repo://README.md#L05", "version": ver},
                {"resource": "repo://README.md#L0", "version": ver},
                {"resource": "repo://%ZZ", "version": "repo-file-v1:sha256:" + good},
            ]
            cfile.write_text(stable_json(
                {"claims": [{"id": "c3", "evidence": evs}]}), encoding="utf-8")
            try:
                ps, i = openwiki_stale(st.d)
                rc_u, buf_u = _run(["stale"], st.d)
            except ValueError as e:
                ps, i, rc_u, buf_u = [{}], {"err": str(e)}, -1, ""
        finally:
            sym.unlink(missing_ok=True)
            cfile.write_text(stable_json(claims), encoding="utf-8")
        # 19 条里 1 条外链跳过，其余 18 条全进 unsupported，且落到页、文本点名页
        ok(i.get("evidence") == 0 and i.get("stale") == 0 and i.get("unsupported") == 18
           and ps[0].get("unsupported") == 18 and rc_u == 1 and "x/overview.md" in buf_u,
           "stale: 越界（含 Windows /x、\\x）、.git/openwiki/软链、缺 resource、退化/超长/非法跨度、混搭全计入 unsupported 并落到页（%s / %s）"
           % (i.get("unsupported"), ps[0]))
    # #5: 页面文件在、claims 丢了要点名（保留导航页 index.md / log.md / INSTRUCTIONS.md 不算）
    unclaimed = st.d / "openwiki/x/unclaimed.md"
    idx_page = st.d / "openwiki/index.md"
    sub_idx = st.d / "openwiki/x/index.md"
    unclaimed.write_text("# 未核对\n", encoding="utf-8")
    idx_page.write_text("# 首页\n", encoding="utf-8")
    sub_idx.write_text("# 目录\n", encoding="utf-8")
    cfile.write_text(stable_json({"claims": [{"id": "c3", "evidence": [
        {"resource": "repo://README.md", "version": "repo-file-v1:sha256:" + good}]}]}), encoding="utf-8")
    rc_mc, buf_mc = _run(["stale"], st.d)
    rows_mc = _evidence_rows()
    i_mc = openwiki_stale(st.d)[1]
    for _p in (unclaimed, idx_page, sub_idx):
        _p.unlink()
    ok(i_mc.get("missing_claims") == ["x/unclaimed.md"] and rc_mc == 1 and "x/unclaimed.md" in buf_mc
       and "index.md" not in buf_mc and bool(rows_mc) and rows_mc[0][0] == "warn" and "claims" in rows_mc[0][2],
       "stale / doctor: 内容页缺少 claims 要点名并退 1，index.md 导航页不误报（%s）" % (i_mc.get("missing_claims"),))
    # #6 + #15: openwiki/ 下读不了的子目录不静默当「还没建」；.claims 下符号链接目录记进 bad_claims
    with _tmp("kw-selftest-walk-") as tw:
        ld = tw / "openwiki/secret"
        ld.mkdir(parents=True)
        (ld / "p.md").write_text("# p\n", encoding="utf-8")
        ld.chmod(0)
        try:
            try:
                os.listdir(ld)
                denied_w = False
            except OSError:
                denied_w = True
            iw = openwiki_stale(tw)[1]
            rc_w, _ = _run(["stale"], tw)
        finally:
            ld.chmod(0o755)
        ok(not denied_w or (iw["exists"] and "secret/" in iw.get("bad_claims", []) and rc_w == 1),
           "stale: openwiki/ 读不了的子目录不静默当「叙事层还没建」——点名并退 1（%s）" % (iw.get("bad_claims"),))
        # #15: .claims 下的符号链接目录记进 bad_claims
        ext = tw / "ext_claims"
        ext.mkdir()
        (ext /
         "p.json").write_text(stable_json({"claims": []}), encoding="utf-8")
        (tw / "openwiki/.claims").mkdir(parents=True)
        (tw / "openwiki/.claims/linked").symlink_to(ext)
        isym = openwiki_stale(tw)[1]
        ok(".claims/linked/" in isym.get("bad_claims", []),
           "stale: .claims 下的符号链接目录记进 bad_claims，不静默跳过（%s）" % (isym.get("bad_claims"),))
    cfile.write_text(stable_json(claims), encoding="utf-8")
    # .last-update.json 半截写盘（值是 null）：写「未知」，不打出字面「None」
    (st.d / "openwiki/.last-update.json").write_text(stable_json({"updatedAt": None, "command": None, "status": None}),
                                                     encoding="utf-8")
    buf = _run(["stale"], st.d)[1]
    rows = [r for r in doctor(st.d)[0] if r[1] == "OpenWiki"]
    (st.d / "openwiki/.last-update.json").unlink()
    ok("上次更新 未知，命令 未知，状态 未知" in buf and "None" not in buf
       and bool(rows) and rows[0][0] == "ok" and "上次状态 未知" in rows[0][2],
       "stale / doctor: .last-update.json 里的 null 写成「未知」——不打出字面「None」，也不算运行出错")
    # #14: 没有 .page-manifest.json（heads 为空）时点名「没有记录统一的 gitHead」，不再无声消失
    ok("没有记录统一的 gitHead" in buf and "逐页对着现状核" in buf,
       "stale: 缺少 .page-manifest.json（heads 为空）时明确提示逐页对着现状核")
    # 上次更新之后改过的源文件：各页写定在同一个提交上时点名——写页的人才知道对着什么核
    run(["git", "-C", str(st.d), "add", "openwiki",
        "svc/src/main/java/demo/api/PingService.java"])
    # 只提交这两样：夹具里别的文件留着未跟踪（后面的用例还要靠它们），PingService 提交后改一行就是「改过的跟踪文件」
    run(["git", "-C", str(st.d), "-c", "user.email=t@t", "-c",
        "user.name=t", "commit", "-q", "-m", "selftest"])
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
       and "对着现状核" in buf and "默认忽略项" in buf,
       "stale: 上次更新之后改过的源文件点名（不含 openwiki/、knowledge/ 与默认忽略项）——证据没变也要知道对着什么核")
    # #7: .last-update.json 与 .page-manifest.json 带 UTF-8 BOM 也能读，状态不降级成「未知」、heads 不清空
    lp_bom = st.d / "openwiki/.last-update.json"
    mf_bom = st.d / "openwiki/.page-manifest.json"
    mf_bom_keep = mf_bom.read_bytes()
    lp_bom.write_bytes(b"\xef\xbb\xbf" + stable_json(
        {"updatedAt": "t", "command": "update", "status": "failed"}).encode("utf-8"))
    mf_bom.write_bytes(b"\xef\xbb\xbf" + mf_bom_keep)
    i_bom = openwiki_stale(st.d)[1]
    rows_bom = [r for r in doctor(st.d)[0] if r[1] == "OpenWiki"]
    lp_bom.unlink()
    mf_bom.write_bytes(mf_bom_keep)
    ok(i_bom["last"].get("status") == "failed" and i_bom["heads"] == [head]
       and bool(rows_bom) and rows_bom[0][0] == "warn",
       "stale / doctor: 带 BOM 的 .last-update.json 与 .page-manifest.json 照常解析——状态不降级、基线不消失")
    mf = st.d / "openwiki/.page-manifest.json"
    mf_keep = mf.read_text(encoding="utf-8")
    mf.write_text(stable_json({"schemaVersion": 1, "pages": {"x/overview.md": {"gitHead": "abcdef0" * 5, "pageVersion": "sha256:x"}}}),
                  encoding="utf-8")
    buf = _run(["stale"], st.d)[1]
    ok("算不出" in buf and "个源文件" not in buf and "逐页对着现状核" in buf,
       "stale: gitHead 像提交号、git 却认不出（浅克隆、提交被重写后回收、git 出错或超时）——点名「算不出」，不与「什么都没改」分不开")
    mf.write_text(stable_json({"schemaVersion": 1, "pages": {"x/overview.md": {"gitHead": head, "pageVersion": "sha256:x"},
                                                             "y/other.md": {"gitHead": "1234abcd" * 5}}}), encoding="utf-8")
    buf = _run(["stale"], st.d)[1]
    mf.write_text(mf_keep, encoding="utf-8")
    ok("2 个不同的提交" in buf and "算不出" in buf and "个源文件" not in buf,
       "stale: 各页写定在不同提交上——说一句算不出统一基线，不静默跳过")
    wiring = [c for c in changed_since(st.d, head) if c in (
        "AGENTS.md", "CLAUDE.md", ".gitignore", "Makefile")]
    ok(not wiring and any(c.endswith("PingService.java") for c in changed_since(st.d, head)),
       "stale: 接线文件（AGENTS.md、CLAUDE.md、.gitignore、Makefile）不算「改过的源文件」——引导流程里 "
       "render --write 之后、提交之前它们必然是改过的（%s）" % wiring)
    # 工作区里有一大片未提交的文件（没提交的前端、生成物）：不是「上次更新之后改过的源文件」，数量大时不能混进点名的清单；
    # OpenWiki 自己写的定时工作流也不算
    (st.d / ".github/workflows").mkdir(parents=True, exist_ok=True)
    (st.d / ".github/workflows/openwiki-update.yml").write_text(
        "on: [schedule]\n", encoding="utf-8")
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
    with _tmp("kw-selftest-git-") as t:
        ok(untracked_files(t) is None and changed_since(t, head) is None,
           "stale: 列不出未跟踪文件时（这里不是 git 仓库；git 出错、超时同理）给 None——不与「没有未跟踪的文件」混为一谈")
        weird, added = t / "weird\nname.txt", t / \
            "new\none.txt"      # 文件名里有换行：git 不带 -z 时输出的是带引号的转义形式
        weird.write_text("a\n", encoding="utf-8")
        run(["git", "-C", str(t), "init", "-q"])
        run(["git", "-C", str(t), "add", "-A"])
        run(["git", "-C", str(t), "-c", "user.email=t@t",
            "-c", "user.name=t", "commit", "-q", "-m", "c"])
        h = (run(["git", "-C", str(t), "rev-parse", "HEAD"]) or "").strip()
        weird.write_text("b\n", encoding="utf-8")
        added.write_text("c\n", encoding="utf-8")
        got = changed_since(t, h)
        ok(bool(h) and got == ["weird\nname.txt", "new\none.txt"] and untracked_files(t) == {"new\none.txt"},
           "stale: 文件名里有换行的文件（改过的、未跟踪的）照原样点名——git 的输出按 NUL 切（%r）" % got)
        # #13: tag 撞上提交 A 的缩写哈希时，--disambiguate 仍解出提交 A，不被指向 B 的 tag 劫持
        (t / "b.txt").write_text("2\n", encoding="utf-8")
        run(["git", "-C", str(t), "add", "b.txt"])
        run(["git", "-C", str(t), "-c", "user.email=t@t",
            "-c", "user.name=t", "commit", "-q", "-m", "B"])
        run(["git", "-C", str(t), "tag", h[:7], "HEAD"])
        got_tag = changed_since(t, h[:7])
        ok(got_tag is not None and "b.txt" in got_tag,
           "stale: hex 命名的 tag 撞上提交缩写时仍按提交对象算 diff，不被 tag 劫持（%r）" % (got_tag,))
        # #17: .openwikiignore 与 openwiki-update.yml 精确匹配，不误滤前缀撞车的 .bak/.orig
        (t / ".openwikiignore.bak").write_text("x\n", encoding="utf-8")
        (t / ".github/workflows").mkdir(parents=True, exist_ok=True)
        (t / ".github/workflows/openwiki-update.yml.orig").write_text("x\n", encoding="utf-8")
        got_bak = changed_since(t, h)
        ok(".openwikiignore.bak" in (got_bak or []) and ".github/workflows/openwiki-update.yml.orig" in (got_bak or []),
           "stale: .openwikiignore 与工作流路径按精确相等排除，不误滤 .bak/.orig（%r）" % (got_bak,))
        # #18: 文件名带非 UTF-8 字节时 git -z 走 surrogateescape，磁盘存在且 ignore_globs 能匹配上
        nonutf_name = os.fsdecode(b"caf\xe9.ts")
        try:
            (t / nonutf_name).write_text("x\n", encoding="utf-8")
            wrote_nonutf = True
        except OSError:
            wrote_nonutf = False
        if wrote_nonutf:
            got_nu = changed_since(t, h)
            got_nu_ign = changed_since(t, h, ["caf*.ts"])
            ok(nonutf_name in (got_nu or []) and (t / nonutf_name).exists() and nonutf_name not in (got_nu_ign or []),
               "stale: 非 UTF-8 文件名按 surrogateescape 保留原路径——磁盘存在且 ignore_globs 能滤掉（%r）" % (got_nu,))
    # #22: --repo 敲错或指向非 git 目录（且没有 openwiki/）时退非 0，不平静报「叙事层还没建」退 0
    with _tmp("kw-selftest-badrepo-") as t:
        rc_miss, _ = _run(["stale"], t / "no-such-dir")
        rc_nongit, _ = _run(["stale"], t)
        ok(rc_miss == 3 and rc_nongit == 3,
           "stale: --repo 敲错或指向非 git 空目录时返回错误码 3，不平静退出 0（%s / %s）" % (rc_miss, rc_nongit))
    with _tmp("kw-selftest-big-") as t:         # 整文件证据指到仓库里提交着的大文件：分块算，不整个读进内存
        (t / "openwiki/.claims").mkdir(parents=True)
        big = b"0123456789abcdef" * 200000
        (t / "big.bin").write_bytes(big)
        (t / "openwiki/.claims/p.json").write_text(stable_json({"claims": [{"id": "c", "evidence": [
            {"resource": "repo://big.bin", "version": "repo-file-v1:sha256:" + hashlib.sha256(big).hexdigest()}]}]}),
            encoding="utf-8")
        ok(openwiki_stale(t)[1]["stale"] == 0,
           "stale: 整文件证据分块算哈希——跨过分块边界的大文件也算得对")
    ignored = st.d / "svc/src/main/java/demo/api/IgnoredHelper.java"
    ignored.write_text("class IgnoredHelper {}\n", encoding="utf-8")
    cfg_keep = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    cfg_ign = json.loads(cfg_keep)
    cfg_ign["ignore_globs"] = sorted(set(cfg_ign.get("ignore_globs", [])) | {
                                     "**/IgnoredHelper.java"})
    write_if_changed(st.d / CONFIG_NAME, stable_json(cfg_ign))
    buf = _run(["stale"], st.d)[1]
    try:
        leak = [c for c in changed_since(
            st.d, head, ["**/IgnoredHelper.java"]) if c.endswith("IgnoredHelper.java")]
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
    (st.d / "knowledge/bad.md").write_text(
        "[a](/openwiki/overview.md) [b](nope.md) [c](README.md#没有的标题) [d](README.md#写一篇走查的约定) [e](https://x.y)\n", encoding="utf-8")
    kinds = sorted(f["kind"] for f in check_links(st.d, ["knowledge"]))
    ok(kinds == ["missing-anchor", "missing-target",
       "root-absolute"], "links: 根绝对路径、坏目标、坏锚点都抓到（%s）" % kinds)
    (st.d / "knowledge/bad.md").unlink()

    # ---- 体检
    rows, _ = doctor(st.d)
    bad_rows = [r for r in rows if r[0] == "fail"]
    ok(not bad_rows, "doctor: 全流程走完没有失败项（%s）" % bad_rows)

    # ---- 漂移：入口上方加一行 → 行号变，算 moved
    ctrl_file = st.d / "svc/src/main/java/demo/api/PingController.java"
    before = ctrl_file.read_text(encoding="utf-8")
    ctrl_file.write_text(before.replace(
        "    /** 回 pong。 */", "    // 新增的一行\n    /** 回 pong。 */"), encoding="utf-8")
    LINE_CACHE.clear()             # 改了文件：行缓存里还是旧内容，不清的话扫的是旧字节
    synced = run(["codegraph", "sync", "-q", str(st.d)],
                 timeout=120) is not None
    g2 = open_graph(st.root)
    groups2, _, _ = scan_entries(
        st.root, st.files, st.cfg, load_registry(st.ids), g2)
    old_groups = json.loads(
        (st.d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
    dd = diff_entries({"groups": old_groups}, {"groups": groups2})
    ok(not dd["added"] and not dd["removed"] and (not synced or len(dd["moved"]) >= 1),
       "drift: 只动行号算 moved，不算新增或移除（moved %d）" % len(dd["moved"]))


def _repo_cards(ok, st):
    """知识卡片：默认提议的口径；doctor 的几处口径；体检读不了状态文件时不裸崩；tier 拼错、features 里混进字符串。"""
    # 默认提议的口径：入口数按名字解析成入口算（同名入口散在几处算几条——落盘前后两边要一致），
    # 名单截断带省略号；配了 tiers 时明说只盖第一档
    ent_path, ent_good = st.d / \
        ENTRIES_NAME, (st.d / ENTRIES_NAME).read_bytes()
    edoc = json.loads(ent_good.decode("utf-8"))
    grp = next(gg for gg in edoc["groups"] if gg["module"] == "app")
    base = grp["entries"][0]
    # 同名入口第二条：名字一条、入口两条（#same：别与下面 x2 的编号撞 id）
    grp["entries"].append(dict(base, id=base["id"] + "#same"))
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
    line = next(l for l in prop_out.split("\n")
                if l.strip().startswith("commands"))
    ok(" 42 条入口" in line and line.rstrip().endswith("…"),
       "cards: 提议的入口数按解析后的入口算（同名入口两条都算），名单截断带省略号（…%s）" % line.strip()[:100])
    ok("默认提议只盖第一档" in prop_out and "确认点 ③" in prop_out,
       "cards: 配了 tiers 时明说默认提议只盖第一档——其余档的入口靠聚合提案，确认点 ③ 别漏")
    # wiki.json 配了档、入口索引却是配档之前扫的（一条入口都没分档）：默认提议是空的——要指路重扫，
    # 不能报一个把全部入口都算进去的「其余 N 条入口在别的档」
    ent_path.write_text(stable_json(dict(edoc, groups=[dict(
        gg, tier=None) for gg in edoc["groups"]])), encoding="utf-8")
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
    mf, good = st.d / TEMPLATE_DIR / \
        "manifest.json", (st.d / ENTRIES_NAME).read_bytes()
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
    run(["git", "-C", str(st.d), "remote", "add",
        "origin", "https://github.com/acme/app.git"])
    ok(not any(r[1] == "OpenWiki 定时工作流" for r in doctor(
        st.d)[0]), "doctor: 托管在 GitHub 时这份工作流是正当的，不提醒")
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
       and [(f["id"], f["entries"]) for f in reg["features"]] == [("commands", ["commands.rs::get_items"])],
       "cards --write: 默认提议落盘——第一档里一个入口组一个功能；写法一律带文件名（stable_ref），以后别处出现同名入口也不写坏")
    ok((st.d / MISSING_NAME).exists() and "| `commands` |" in (st.d / MISSING_NAME).read_text(encoding="utf-8"),
       "cards --write: 默认提议落盘时缺卡清单也落盘——这时每个功能都缺卡")
    # 登记表在了、入口索引却是配档之前扫的（全组 tier=null）：uncovered 会被静默清零——要指路重扫
    ent_path.write_text(stable_json(dict(edoc, groups=[dict(
        gg, tier=None) for gg in edoc["groups"]])), encoding="utf-8")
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
        p, keep, had = st.d / rel, st.d / \
            (rel + ".keep"), (st.d / rel).exists()
        if had:
            p.rename(keep)
        p.parent.mkdir(parents=True, exist_ok=True)
        if mode == "dir":
            p.mkdir()
        else:
            p.write_bytes(keep.read_bytes() if mode == "000" and had else mode if isinstance(
                mode, bytes) else b"{}")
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
             "knowledge/README.md", INDEX_NAME]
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
        rd = [r for r in hurt("knowledge/README.md")
              if r[1] == "knowledge/README.md"]
        ok(rd == [],
           "doctor: knowledge/README.md 读不了——读不出抬头就视同归用户（与另两个生成物同一套规则）：不比对它、"
           "不说它落后，也不裸崩（%s）" % (rd,))
    for bad in (b'{"files":[1]}', b"{}", b'{"files":"README.md"}'):
        shape = [r for r in hurt(
            TEMPLATE_DIR + "/manifest.json", bad) if r[1] == "代码模板 manifest"]
        ok(len(shape) == 1 and shape[0][0] == "fail" and "template --write" in shape[0][2],
           "doctor: manifest 的 files 不是路径列表（%s）——报失败并让人重生成，不裸崩、也不报 ok「0 个产物」（%s）"
           % (bad.decode("utf-8"), shape))
    mf_prev = mf.read_bytes()
    mf.write_bytes(b'{"files":[1]}')
    try:
        rc = _run(["template", "--write"], st.d)[0]
    except Exception as e:         # 药方自己裸崩也是这条要抓的：记进 rc，别让自检死在这一条上
        rc = "%s: %s" % (type(e).__name__, e)
    regen = json.loads(mf.read_text(encoding="utf-8")
                       ).get("files") if mf.is_file() else None
    mf.write_bytes(mf_prev)
    ok(rc == 0 and isinstance(regen, list) and TEMPLATE_DIR + "/README.md" in regen
       and not [r for r in doctor(st.d)[0] if r[1] == "代码模板 manifest"],
       "template --write: 旧 manifest 被手改坏（files 里混了数字）照样重生成——体检开的这张药方走得通，"
       "体检那一行随之消失（rc=%s）" % rc)
    mcp = [r for r in hurt(
        ".mcp.json", b'{"mcpServers":null}') if r[1] == "项目 MCP（codegraph）"]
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
    if _NON_ROOT:                                       # root 不受权限位约束，这项没法测
        noacc = st.d / "knowledge/权限走查.md"
        noacc.write_text("# 走查\n", encoding="utf-8")
        _run(["render", "--write"], st.d)               # README 目录先带上它
        noacc.chmod(0)
        try:
            rc, buf = _run(["render", "--write"], st.d)
        finally:
            noacc.chmod(0o644)                          # 读不了的走查页也要把文件留在能修的状态
        ok(rc == 0 and "权限走查" in buf and "读不了" in buf,
           "render: 读不了的走查页点名跳过，不在 README 目录里静默退化成「— | —」（rc=%s）" % rc)
        noacc.unlink()
        # 目录还原，别把「少了它」的状态留给后面的用例
        _run(["render", "--write"], st.d)
    away = st.d / "openwiki.away"
    (st.d / "openwiki").rename(away)                      # 叙事层整个被删掉：路由块还在
    try:
        dangling = [r[2]
                    for r in doctor(st.d)[0] if r[1] == "AGENTS.md 指向不存在的层"]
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
    (st.d / CARDS_NAME).write_bytes(b"\xef\xbb\xbf" +
                                    # Windows 记事本存出来的是带 BOM 的
                                    stable_json(reg).encode("utf-8"))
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
    ok(rc == 1 and "登记表写错" in out and "（缺 id）" in out
       and any(l.strip().startswith("items") and "缺卡" in l for l in out.split("\n")),
       "cards: features 里混进一个字符串 → 记「缺 id」、一句话报出来，别的功能照常，干跑也退 1（rc=%s）" % rc)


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
    ok("title: 取数\ntags: [〈主题词〉, 〈主题词〉]\n---" in out and "由你填" in out and "还没有别的卡带标签" in out,
       "brief: 开头的 front matter 带 tags 行、由写卡的人填（写法跟着给出）；仓库里还没有带标签的卡时照实说")
    ok("相对前缀" in out and "到仓库根是 `../../../..`、到 knowledge/ 根是 `../../..`" in out,
       "brief: 给出卡片到仓库根、到 knowledge/ 根的相对前缀——按卡片目录的层数数出来，不随启动目录或仓库所在的绝对路径变；"
       "往 knowledge/ 下写链接别少一级")
    ok("十一节骨架" in out, "brief: 模板一行按十一节说——写卡的 agent 看到的节数要与引擎核的一致")
    reg_b = json.loads((st.d / CARDS_NAME).read_text(encoding="utf-8"))
    reg_b["features"].append(
        {"id": "pf", "title": "契约", "entries": ["proto/demo/v1/demo.proto"]})
    (st.d / CARDS_NAME).write_text(stable_json(reg_b), encoding="utf-8")
    rc, out2 = _run(["cards", "--brief", "pf"], st.d)
    row = next(l for l in out2.split("\n")
               if "proto/demo/v1/demo.proto" in l and l.startswith("|"))
    ok(rc == 0 and "服务" in row and "syntax" not in row,
       "brief: 文件型入口（迁移、proto）给文件头第一行注释——按文件名归功能猜错的，写卡的人一眼看见")
    from .brief import head_note
    with _tmp("kw-selftest-head-") as hn:
        (hn / "gen.ts").write_text("/* Generated by openapi-generator */\nbody\n", encoding="utf-8")
        (hn / "tool.py").write_text("#!/usr/bin/env python3\n# 取数脚本\n", encoding="utf-8")
        (hn / "v.sql").write_text("-- 建表\n", encoding="utf-8")
        (hn / "big.sql").write_bytes(b"-- big\n" +
                                     b"x\n" * 2200000)            # 4.4MB：文件头注释不该为它整读
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            notes = [head_note(hn, n) for n in (
                "gen.ts", "tool.py", "v.sql", "big.sql", "nope.sql")]
        ok(notes == ["Generated by openapi-generator", "取数脚本", "建表", "big", ""]
           and "超过" not in err.getvalue(),
           "brief: 文件头注释去掉收尾的 */、跳过 shebang；只为取一行注释的文件只读开头——"
           "超 4MB 也不打「行号不准」的告警（%s）" % notes)
        (hn / "svc.proto").write_text('syntax = "proto3";\npackage demo;\n' + 'import "x.proto";\n' * 12
                                      + "// 用户服务定义\nservice U {}\n", encoding="utf-8")
        ok(head_note(hn, "svc.proto") == "用户服务定义",
           "brief: 文件头注释的窗口数到 40 行——proto 开头 syntax/package/import 就占十几行，"
           "说明排在 10 行之外也认得，不再把有说明说成没有（%r）" % head_note(hn, "svc.proto"))
        (hn / "cut.txt").write_bytes(("-- " + "说" * 20000).encode("utf-8"))
        from .util import read_text as _read
        got = _read(hn / "cut.txt", cap=8192)
        ok("�" not in got and got.endswith("说"),
           "util: read_text 按 cap 切完把被刀口切断的末尾多字节字符整只丢掉——内容里不进 U+FFFD（尾 %r）" % got[-2:])
    reg_b["features"].pop()
    (st.d / CARDS_NAME).write_text(stable_json(reg_b), encoding="utf-8")
    flow = out.split("## 上游调用点")[-1].split("## 入口索引页")[0]
    ok("app/src/ipc.ts" in flow and "`loadItems`" in flow and "`mountPage`" in flow
       and "app/src-tauri/src/commands.rs" not in flow,
       "cards --brief: 上游调用点——入口名在哪、所在函数被谁调用；入口自己所在的文件不算")
    good_cfg = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
    (st.d / CONFIG_NAME).write_text(good_cfg.replace('"call_depth": 3',
                                                     '"call_depth": "all"'), encoding="utf-8")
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
    head = "---\nkind: feature_card\ncard: items\ntitle: 取数\ntags: [取数, 示例应用]\n---\n\n# 取数\n\n"
    secs = "\n".join("## %d. %s\n\n本功能不涉及。\n" % (i, name)
                     for i, name in enumerate(SECTIONS, 1))
    evid = ("命令在 [commands.rs:L6-L8](../../../../app/src-tauri/src/commands.rs#L6-L8)，"
            "界面经 `app/src/ipc.ts:L5-L5` 调过来。\n")
    card.write_text(head + "## 1. 功能全貌\n\n" + evid +
                    "## 9. 关联\n\n略。\n", encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "各节要齐全" in out and "第 2 节 接口" in out, "cards: 节缺了 → 开头不对，点名缺哪节")
    # ---- 新写的卡没有 tags、或 tags 还是模板占位符 → 开头不对，说明点名是哪种、给出写法
    whole = head + secs.replace("## 2. 接口\n\n本功能不涉及。", "## 2. 接口\n\n" + evid)
    card.write_text(whole.replace("tags: [取数, 示例应用]\n", ""), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "开头不对 1" in out and "开头的 front matter 缺 tags" in out and "tags: [人事, 导入导出]" in out,
       "cards: 新写的卡没有 tags → 开头不对，说明里给写法——以前这样的卡盖得了戳，索引里它永远没有标签（%s）"
       % next((l.strip() for l in out.split("\n") if l.strip().startswith("items")), ""))
    card.write_text(whole.replace("tags: [取数, 示例应用]", "tags: [〈主题词〉, 〈主题词〉]"), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "开头不对 1" in out and "「〈主题词〉」" in out,
       "cards: tags 原样照抄了 brief 里的占位符 → 开头不对，点名是哪一个（%s）"
       % next((l.strip() for l in out.split("\n") if l.strip().startswith("items")), ""))
    ok(json.loads(_run(["cards", "--json"], st.d)[1]).get("index_stale") is True
       and "卡片索引落后" in _run(["cards"], st.d)[1] and not (st.d / INDEX_NAME).exists(),
       "cards: 卡写了、还没 --write——卡片索引还没有跟上：空跑点出来、--json 带 index_stale，不另落盘")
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
    card.write_text(head + secs.replace("## 2. 接口\n\n本功能不涉及。",
                    "## 2. 接口\n\n" + evid), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "待盖戳 1" in out and "加 --write 盖戳" in out
       and not (st.d / EVIDENCE_NAME).exists() and not (st.d / FINDINGS_NAME).exists(),
       "cards: 刚写的卡是待盖戳，不落盘、退出码 1（没盖戳就不会在问题清单里留位）")
    if _NON_ROOT:              # root 不受权限位约束，「只读」造不出来
        (st.d / FINDINGS_NAME).write_text("| 旧 | 已填 |\n", encoding="utf-8")
        (st.d / FINDINGS_NAME).chmod(0o444)
        try:
            try:
                rc, out = _run(["cards", "--write"], st.d)
            except OSError as e:          # 修之前：PermissionError 裸着冒出 main
                rc, out = "!!" + type(e).__name__, str(e)
        finally:
            (st.d / FINDINGS_NAME).chmod(0o644)
        rc2, out2 = _run(["cards"], st.d)
        ok(rc == 3 and "写不了" in out and rc2 == 1 and "待盖戳 1" in out2
           and "待补" not in (st.d / FINDINGS_NAME).read_text(encoding="utf-8"),
           "cards --write: 问题清单只读——一句话、退出码 3，指纹没落盘，下一遍仍报「待盖戳」（rc=%s）。"
           "修之前：裸栈崩，戳却已记下，下一遍退出码 0——这一批的记发现义务静默丢失" % rc)
        if (st.d / EVIDENCE_NAME).exists():      # 修之前的引擎把指纹先落了盘
            (st.d / EVIDENCE_NAME).unlink()
        (st.d / FINDINGS_NAME).unlink()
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
    # ---- 卡片索引：cards --write 重写 knowledge/cards/index.md——每张卡开头的标签与位置一张一行，文末按标签反查。
    #      卡片新增、改了开头的标签、手挪手删，或索引被手改，空跑与体检都报它落后（不拦）；--write 一次重写
    idx = st.d / INDEX_NAME

    def now():
        return idx.read_text(encoding="utf-8") if idx.exists() else ""

    page = now()
    ok("| `items` | 取数 | 取数、示例应用 | [frontend/app/items.md](frontend/app/items.md) |" in page
       and page.endswith("## 标签 → 卡片\n\n- 取数：[`items`](frontend/app/items.md)\n- 示例应用：[`items`](frontend/app/items.md)\n")
       and "勿手改" in page,
       "cards --write: 卡片索引落盘——一张一行（功能 id、标题、标签、从索引出发的相对链接），文末按标签反查（%s）" % page[-240:])
    ok([r for r in doctor(st.d)[0] if r[1] == "卡片索引"] == [("ok", "卡片索引", "")]
       and "卡片索引落后" not in _run(["cards"], st.d)[1],
       "doctor / cards: 索引与盘上的卡对得上——体检 ok、空跑不提它")
    b = _run(["cards", "--brief", "items"], st.d)[1]
    ok("本仓库已有的标签" in b and "取数、示例应用" in b,
       "brief: 列出本仓库已有的标签——写卡的人能沿用就沿用，反查才聚得拢（%s）"
       % next((l for l in b.split("\n") if "已有的标签" in l), ""))
    # 只改开头的 tags：标签不进指纹——卡仍是新鲜，不用重新盖戳、问题清单不留行；索引落后，--write 只重写索引
    ev0, log0 = (st.d / EVIDENCE_NAME).read_bytes(), (st.d / FINDINGS_NAME).read_bytes()
    full0 = card.read_text(encoding="utf-8")
    card.write_text(full0.replace("tags: [取数, 示例应用]", "tags: [取数, 条目]"), encoding="utf-8")
    LINE_CACHE.clear()
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "新鲜 1" in out and "待盖戳" not in out and "卡片索引落后" in out,
       "cards: 只改了开头的 tags——标签不进指纹，卡仍是新鲜（不是待盖戳）；索引落后，空跑点出来（%s）"
       % next((l.strip() for l in out.split("\n") if l.strip().startswith("items")), ""))
    rc, outw = _run(["cards", "--write"], st.d)
    ok("盖戳 0 张" in outw and "卡片索引：1 张，记在 %s" % INDEX_NAME in outw
       and (st.d / EVIDENCE_NAME).read_bytes() == ev0 and (st.d / FINDINGS_NAME).read_bytes() == log0
       and "| `items` | 取数 | 取数、条目 |" in now() and "卡片索引落后" not in _run(["cards"], st.d)[1],
       "cards --write: 只重写了索引——指纹、问题清单一个字节不动（不留待补的行），空跑不再报落后（%s）" % outw.strip().split("\n")[-3:])
    card.write_text(full0, encoding="utf-8")
    (st.d / EVIDENCE_NAME).write_bytes(ev0)
    (st.d / FINDINGS_NAME).write_bytes(log0)
    LINE_CACHE.clear()
    _run(["cards", "--write"], st.d)
    ok(now() == page and (st.d / EVIDENCE_NAME).read_bytes() == ev0 and (st.d / FINDINGS_NAME).read_bytes() == log0,
       "cards --write: 标签改回去，索引也跟着回去——指纹与问题清单自始至终没动")
    # 索引被手改：空跑报落后、--json 带 index_stale、体检提醒并给药方；--write 还原
    idx.write_text(page + "手改的一行\n", encoding="utf-8")
    out = _run(["cards"], st.d)[1]
    row = [r for r in doctor(st.d)[0] if r[1] == "卡片索引"]
    ok("卡片索引落后" in out and json.loads(_run(["cards", "--json"], st.d)[1]).get("index_stale") is True
       and len(row) == 1 and row[0][0] == "warn" and "kw.py cards --write" in row[0][2],
       "cards / doctor: 索引被手改——空跑点出来、--json 带 index_stale、体检「卡片索引」提醒并给药方（不拦：%s）" % row)
    _run(["cards", "--write"], st.d)
    ok(now() == page and [r[0] for r in doctor(st.d)[0] if r[1] == "卡片索引"] == ["ok"]
       and (st.d / EVIDENCE_NAME).read_bytes() == ev0 and (st.d / FINDINGS_NAME).read_bytes() == log0,
       "cards --write: 手改过的索引被重写还原，体检回到 ok；指纹与问题清单不动")
    # 卡被手删了没跑 --write：索引里留着它的行——落后，体检提醒；那条链接成了死链，链接检查照旧报失败。
    # 最后一张卡也没了，--write 把索引删掉
    away = st.d / "knowledge/cards/frontend/app/items.away"
    card.rename(away)
    try:
        out = _run(["cards"], st.d)[1]
        rows = doctor(st.d)[0]
        outw = _run(["cards", "--write"], st.d)[1]
    finally:
        away.rename(card)
    LINE_CACHE.clear()
    ok("卡片索引落后" in out and any(r[1] == "卡片索引" and r[0] == "warn" for r in rows)
       and any(r[1] == "链接检查" and r[0] == "fail" for r in rows),
       "cards / doctor: 卡被手删、索引没重写——空跑与体检都点出来；索引里那条链接成了死链，链接检查照旧报失败（%s）"
       % [(r[0], r[1]) for r in rows if r[0] == "fail"])
    ok("盖戳 0 张" in outw and not idx.exists() and (st.d / MISSING_NAME).exists() and "卡片索引：没有卡" in outw,
       "cards --write: 最后一张卡也没了——索引跟着删掉（不留一份指向已经不存在的卡的清单）；缺卡清单照常落盘（%s）"
       % outw.strip().split("\n")[-2:])
    _run(["cards", "--write"], st.d)
    ok(now() == page and not (st.d / MISSING_NAME).exists()
       and (st.d / EVIDENCE_NAME).read_bytes() == ev0 and (st.d / FINDINGS_NAME).read_bytes() == log0,
       "cards --write: 卡回来了索引跟着回去、缺卡清单跟着删；指纹与问题清单自始至终没动")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 1 and "新鲜 1" in out and "盖戳 0 张" in out and "问题清单待填" in out
       and (st.d / EVIDENCE_NAME).read_text(encoding="utf-8") == ev
       and (st.d / FINDINGS_NAME).read_text(encoding="utf-8") == log,
       "cards: 第二遍零改动（幂等），但问题清单没填就退出码 1")
    gbk_log = b"| items | " + \
        "（待补）".encode("gbk") + b" | | | |\n"     # GBK 的清单里留着没填的行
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
    # ---- 老卡（加第 10、11 节之前写的，只有前九节）：盖过戳、没再动过 → 新鲜、退出码 0、说明列提醒，--write 不碰它；
    # 动过一个字 → 开头不对；补上两节 → 待盖戳 → 重新盖戳后提醒消失
    full = card.read_text(encoding="utf-8")
    old9 = full.split("## 10. ")[0]
    ev_keep, log_keep = (st.d / EVIDENCE_NAME).read_bytes(), (st.d /
                                                              FINDINGS_NAME).read_text(encoding="utf-8")
    evd = json.loads(ev_keep.decode("utf-8"))
    evd["items"]["card"] = text_hash(old9)                     # 老引擎只核九节，照盖不误
    card.write_text(old9, encoding="utf-8")
    (st.d / EVIDENCE_NAME).write_text(stable_json(evd), encoding="utf-8")
    LINE_CACHE.clear()
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "新鲜 1" in out and "老骨架 1 张" in out and "第 10 节 关联系统接口" in out and "开头不对" not in out,
       "cards: 老卡（盖过戳、没再动过，只有前九节）→ 新鲜、退出码 0，说明列与合计行提醒补第 10、11 节——不拦（%s）"
       % next((l.strip() for l in out.split("\n") if l.strip().startswith("items")), ""))
    # 加 tags 之前盖的戳、又是九节的老卡：老骨架与缺标签两条提醒并排，都不拦（退出码 0）；resolve 带出来、体检一行点数。
    # 在开头补一行 tags 不算改卡：仍是新鲜、缺标签的提醒消失；--write 只重写索引
    no_tags = old9.replace("tags: [取数, 示例应用]\n", "")
    evd["items"]["card"] = text_hash(no_tags)
    card.write_text(no_tags, encoding="utf-8")
    (st.d / EVIDENCE_NAME).write_text(stable_json(evd), encoding="utf-8")
    LINE_CACHE.clear()
    ev_no = (st.d / EVIDENCE_NAME).read_bytes()
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "老骨架 1 张" in out and "缺标签 1 张" in out and "卡片索引落后" in out
       and "缺标签" in _run(["resolve", "items"], st.d)[1]
       and any(r[1] == "知识卡片" and r[0] == "warn" and "缺标签 1 张" in r[2] for r in doctor(st.d)[0]),
       "cards / resolve / doctor: 九节老卡又没有标签——两条提醒并排，都不拦（退出码 0）；resolve 带出来，体检「知识卡片」一行点数；"
       "索引落后也一并报出来（%s）" % next((l.strip() for l in out.split("\n") if l.strip().startswith("items")), ""))
    card.write_text(old9, encoding="utf-8")
    LINE_CACHE.clear()
    rc, out = _run(["cards"], st.d)
    outw = _run(["cards", "--write"], st.d)[1]
    ok(rc == 0 and "老骨架 1 张" in out and "缺标签" not in out and "卡片索引落后" not in out and "盖戳 0 张" in outw
       and (st.d / EVIDENCE_NAME).read_bytes() == ev_no and "| `items` | 取数 | 取数、示例应用 |" in now(),
       "cards / --write: 老卡在开头补一行 tags——标签不进指纹，指纹不重记就仍是新鲜、缺标签的提醒消失（九节也不用补两节）；"
       "--write 只重写索引、不在问题清单留行（%s）" % next((l.strip() for l in out.split("\n") if l.strip().startswith("items")), ""))
    evd["items"]["card"] = text_hash(old9)          # 新旧引擎下都与上面同一个值；写回去，别把状态留给后面的用例
    (st.d / EVIDENCE_NAME).write_text(stable_json(evd), encoding="utf-8")
    LINE_CACHE.clear()
    ok("老骨架" in _run(["resolve", "items"], st.d)[1]
       and any(r[1] == "知识卡片" and r[0] == "warn" and "老骨架 1 张" in r[2] for r in doctor(st.d)[0]),
       "resolve / doctor: 老卡也提醒——resolve 在状态后面带一句，体检的「知识卡片」行点数（提醒，不算失败）")
    cmd_file = st.d / "app/src-tauri/src/commands.rs"
    cmd_file.write_text(cmd_file.read_text(encoding="utf-8").replace(
        "/// 取数：给界面的全部条目，取不到就给空的。", "// 新增的一行\n/// 取数：给界面的全部条目，取不到就给空的。"),
        encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "行号漂移 1 处" in out and "老骨架" in out,
       "cards: 老卡的行号漂移——提醒与「--write 自动改」并排出现，提醒不盖掉漂移")
    cmd_file.write_text(cmd_file.read_text(
        encoding="utf-8").replace("// 新增的一行\n", ""), encoding="utf-8")
    LINE_CACHE.clear()
    rc, outw = _run(["cards", "--write"], st.d)
    ok(rc == 0 and "盖戳 0 张" in outw and card.read_text(encoding="utf-8") == old9
       and (st.d / EVIDENCE_NAME).read_bytes() == stable_json(evd).encode("utf-8"),
       "cards --write: 老卡不碰——不盖戳、不改卡、evidence.json 一个字节不动，退出码 0")
    # 盖戳之后动了一个字
    card.write_text(old9 + "\n", encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "开头不对 1" in out and "各节要齐全" in out and "第 10 节 关联系统接口" in out,
       "cards: 老卡动过一个字 → 照新骨架，后两节报「开头不对」——改到哪张补哪张")
    # 补上第 10、11 节
    card.write_text(full, encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "待盖戳 1" in out and "老骨架" not in out and "开头不对" not in out,
       "cards: 老卡补上第 10、11 节 → 待盖戳，提醒消失")
    rc, out = _run(["cards", "--write"], st.d)
    rc2, out2 = _run(["cards"], st.d)
    ok("盖戳 1 张" in out and rc == 1 and "留了待填的行" in out and rc2 == 1 and "新鲜 1" in out2
       and "老骨架" not in out2 and "问题清单待填" in out2,
       "cards --write: 补了节的老卡重新盖戳 → 新鲜、说明为空；重新盖戳照旧在问题清单多留一行待补（填了才退出码 0）")
    card.write_text(full.replace("## 11. 中间件与应用场景\n\n本功能不涉及。\n",
                    ""), encoding="utf-8")   # 新写的卡只缺第 11 节
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "开头不对 1" in out and "第 11 节 中间件与应用场景" in out and "第 10 节" not in out,
       "cards: 新写的卡只缺第 11 节 → 开头不对，点名是哪一节（%s）" % next(
           (l.strip() for l in out.split("\n") if l.strip().startswith("items")), out[-300:]))
    # ---- evidence.json 丢了：九节的老卡证明不了自己盖过戳，全变「开头不对」，--write 也不给它们重盖；
    #      显式加 --legacy 才按老骨架盖回去（盖完照常提醒补两节）
    card.write_text(old9, encoding="utf-8")
    (st.d / EVIDENCE_NAME).unlink()
    rc, out = _run(["cards"], st.d)
    ok(rc == 1 and "开头不对 1" in out and "第 10 节 关联系统接口" in out,
       "cards: evidence.json 丢了——九节的老卡变「开头不对」，退出码 1")
    rc, outw = _run(["cards", "--write"], st.d)
    ok(rc == 1 and "盖戳 0 张" in outw and not (st.d / EVIDENCE_NAME).exists(),
       "cards --write: 不加 --legacy 不给缺后两节的卡盖戳——放宽到底的话，新卡漏了两节也盖得上")
    rc, outw = _run(["cards", "--write", "--legacy"], st.d)
    rc2, out2 = _run(["cards"], st.d)
    ok("盖戳 1 张" in outw and "老骨架" in outw and rc2 == 1 and "新鲜 1" in out2 and "老骨架 1 张" in out2
       and "开头不对" not in out2 and "问题清单待填" in out2
       and "--legacy：这次盖了 1 张；其中缺后两节的九节卡是按老骨架盖的" in outw,
       "cards --write --legacy: 九节的老卡按老骨架盖回戳——下一起仍是新鲜、带补两节的提醒；缺的卡照常留待补；"
       "收尾行说的是「这次盖了几张、其中缺后两节的九节卡按老骨架盖的」——evidence.json 丢了时十一节的卡也一起重盖，"
       "以前把这次盖的全说成缺后两节的（%s / %s）"
       % (outw.strip().split("\n")[-3:], [l.strip() for l in out2.split("\n") if l.strip().startswith("items")]))
    # ---- 后两节都在、只是排到第 9 节前面的卡：--legacy 只核前九节的顺序，盖得上；之后说明是「挪回顺序」，不是「缺后两节」
    # [抬头, 第 1 节, …, 第 11 节]
    parts = re.split(r"(?m)^(?=## \d+\. )", full)
    card.write_text(
        "".join(parts[:9] + parts[10:] + parts[9:10]), encoding="utf-8")
    _run(["cards", "--write", "--legacy"], st.d)
    rc, out = _run(["cards"], st.d)
    ok("新鲜 1" in out and "排到了" in out and "老骨架" not in out,
       "cards: 后两节都在、只是排到第 9 节前面的盖过戳的卡——说明是「挪回顺序」，合计行不把它数成「老骨架 N 张——缺第 10、11 节」（%s）"
       % [l.strip() for l in out.split("\n") if "骨架" in l or l.strip().startswith("items")])
    # 还原：别把「待补」与老骨架留给后面的用例
    card.write_text(full, encoding="utf-8")
    (st.d / EVIDENCE_NAME).write_bytes(ev_keep)
    (st.d / FINDINGS_NAME).write_text(log_keep, encoding="utf-8")
    LINE_CACHE.clear()
    ok(_run(["cards"], st.d)[0] == 0, "cards: 还原之后回到盖戳、填完的状态")
    more = json.loads((st.d / CARDS_NAME).read_text(encoding="utf-8"))
    more["features"].append(
        {"id": "items-more", "title": "还有一张没写", "entries": ["get_items"]})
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
    many["features"] += [{"id": "bulk-%02d" % i, "title": "批量 %d" %
                          i, "entries": ["get_items"]} for i in range(13)]
    (st.d / CARDS_NAME).write_text(stable_json(many), encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 0 and "缺卡 14 张" in out and MISSING_NAME in out
       and any(l.strip().startswith("items-more") for l in out.split("\n"))
       and any(l.strip().startswith("bulk-00") for l in out.split("\n"))
       and not [l for l in out.split("\n") if l.strip().startswith(("bulk-11", "bulk-12"))]
       and "只列前 12 张" in out
       and any(l.strip().startswith("items") and "新鲜" in l for l in out.split("\n")),
       "review-fix-1215b: 缺卡超过 12 张也逐个点名前 12 张（状态表承诺点名，不能只报数），其余报数、指到缺卡清单"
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
    stray.write_text(
        "---\nkind: feature_card\ncard: items\ntitle: 放错位置\n---\n\n# 放错位置\n", encoding="utf-8")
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
    stale_label = fixed.replace(
        "[commands.rs:L7-L9]", "[commands.rs:L6-L8]")     # 旧引擎修漂移时只改了锚点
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
    (st.d / CARDS_NAME).write_text(stable_json(
        {"tiers": ["frontend"], "features": [], "skip": {}}), encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 1 and "没归功能" in out and "孤儿卡 1 张" in out and card.exists(),
       "cards: 登记表还有入口没归功能时，孤儿卡不删（怕的是登记表被清空）")
    (st.d / CARDS_NAME).write_text(stable_json({"tiers": ["frontend"], "features": [],
                                                "skip": {"get_items": "示例，不立卡"}}), encoding="utf-8")
    rc, out = _run(["cards", "--write"], st.d)
    ok(rc == 0 and card.exists() and "孤儿卡 1 张" in out and "不自动删" in out,
       "cards --write: 孤儿卡只点名不自动删——重命名过功能 id 时手写的卡不能就这么没了")
    ok("| `items` | 取数 | 取数、示例应用 | [frontend/app/items.md](frontend/app/items.md) |" in now(),
       "cards --write: 孤儿卡也进索引——索引说的是盘上有什么卡片文件，不看登记表（%s）" % now()[-160:])
    rows, _ = doctor(st.d)
    ok(not [r for r in rows if r[0] == "fail"] and any(r[1] == "知识卡片" for r in rows),
       "doctor: 有知识卡片一项，全程没有失败项")
    agents_now = (st.d / "AGENTS.md").read_text(encoding="utf-8")
    (st.d / "AGENTS.md").write_text(agents_now.replace("knowledge-wiki",
                                                       "knowledge-card"), encoding="utf-8")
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
    _, rstats = build_template(
        st.root, rfiles, rcfg, rgraph, rgroups, load_registry(st.ids))
    ok(rstats["stale"] and all(k.startswith("ui/src/hooks/useOrders.ts::useOrders") for k in rstats["stale"]),
       "stale index: 节点的行范围伸到文件外面——模板不崩，节点单列出来（%s）" % rstats["stale"])
    hook_file.write_text(hook_text, encoding="utf-8")
    LINE_CACHE.clear()
    ok(not [r for r in doctor(st.d)[0] if r[0]
       == "fail"], "stale index: 文件恢复后体检没有失败项")


def _repo_bad_index(ok, st):
    """入口索引一条都没有、坏了、被手改：提醒；一句话加退出码 3；重建；拒写别的文件。"""
    (st.d / ENTRIES_NAME).write_text(stable_json({"kw_version": KW_VERSION, "index": "codegraph", "groups": []}),
                                     encoding="utf-8")
    rows, _ = doctor(st.d)
    ok(any(r[0] == "warn" and "0 条入口" in r[2]
       for r in rows), "doctor: 一条入口都没有时提醒，不报 ok")
    # ---- 入口索引坏了：给一句话、退出码 3，不给堆栈
    (st.d / ENTRIES_NAME).write_text('{"groups": [', encoding="utf-8")
    rc, out = _run(["cards"], st.d)
    ok(rc == 3 and "重生成" in out,
       "cards / pages / template / render: 入口索引不是合法 JSON 时报一句话（%s）" % out.strip())
    rc, out = _run(["resolve", "items"], st.d)
    ok(rc == 3 and "重生成" in out,
       "resolve: 入口索引不是合法 JSON 时报一句话、退出码 3，不裸崩（%s）" % out.strip())
    rows, _ = doctor(st.d)
    ok(any(r[0] == "fail" and r[1] == ENTRIES_NAME for r in rows) and not [r for r in rows if "0 条入口" in r[2]]
       and not any(r[1] == "入口索引" for r in rows),
       "doctor: 入口索引不是合法 JSON 算失败项，且不再同时提醒「0 条入口」或让人去跑 pages --write——几张药方指向相反")
    rc = _run(["entries", "--write"], st.d)[0]
    ok(rc == 0 and entry_groups(st.d),
       "entries --write: 上次的索引坏了就当没有、直接重建——别的命令开给坏索引的药方正是这一条，它自己不能崩")
    good_entries = (st.d / ENTRIES_NAME).read_text(encoding="utf-8")
    hollow = stable_json({"groups": [dict(json.loads(good_entries)[
                         "groups"][0], entries=[])]})   # 键都在，就是组里没有入口
    rcs = {}
    # 手改瘦身过的索引
    for bi, body in enumerate(('{"groups": [{}]}', '{"groups": [{"entries": [{"handler": null}]}]}', hollow)):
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
        (st.d / CONFIG_NAME).write_text(json.dumps(val if key ==
                                                   "__top__" else dict(good_cfg, **{key: val})), encoding="utf-8")
        bad_cfg[i] = {cmd: run_cfg([cmd]) for cmd in (
            "entries", "pages", "template", "cards", "render", "stack")}
        bad_cfg[i]["doctor"] = "fail" if any(
            r[0] == "fail" and r[1] == CONFIG_NAME for r in doc_cfg()) else "quiet"
        bad_cfg[i]["force"] = run_cfg(["stack", "--write", "--force"])
    want_cfg = {i: {"entries": 3, "pages": 3, "template": 3, "cards": 3, "render": 3, "stack": 0, "doctor": "fail", "force": 0}
                for i in range(len(shapes))}
    ok(bad_cfg == want_cfg, "wiki.json 手改坏了：entries / pages / template / cards / render 都是一句话、退出码 3（不裸崩），"
       "体检报失败项，stack --write --force 照常重建（%s）" % {k: v for k, v in bad_cfg.items() if v != want_cfg[k]})
    # 形状坏但 JSON 合法：--force 重建要按原始解析把手维护的键带出来——existing_config 给 {}，照着它保留就静默丢了
    broken_keep = dict(good_cfg, ignore_globs=None,
                       tiers=[{"id": "ui", "match": ["ui/**"]}],
                       roles=[{"id": "ctl", "stack": "ts-fastify",
                               "match": [{"glob": "**/*Controller.ts"}]}],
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
    lenient = dict(good_cfg, tiers=[
                   {"id": "ui", "display": "界面", "match": "ui/**"}, {"id": "rest", "match": ["*"]}])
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
    no_id = dict(good_cfg, tiers=[
                 {"display": "界面", "match": ["ui/**"]}])       # id 忘写了
    (st.d / CONFIG_NAME).write_text(json.dumps(no_id), encoding="utf-8")
    msg = _err(load_config, st.d)
    (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")
    ok("tiers 第 1 项" in msg,
       "util: tiers 的项缺 id——读配置时一句话拦下；放行的话 tier_of 归兜底的 misc、tier_ids 却算出 None，"
       "入口目录与卡片目录各处对不上（%s）" % msg)
    for bad_tiers, why in (([{"id": "ui", "display": "界面", "paths": ["ui/**"]}], "match 写成了 paths"),
                           ([{"id": "ui", "display": "界面", "match": []}], "match 是空列表")):
        (st.d / CONFIG_NAME).write_text(json.dumps(dict(good_cfg,
                                                        tiers=bad_tiers)), encoding="utf-8")
        msg = _err(load_config, st.d)
        ok("tiers 第 1 项" in msg and "match" in msg,
           "util: tiers 的%s——读配置时一句话拦下；放行的话这一档永远匹配不上，入口静默全归兜底档（%s）"
           % (why, msg))
    (st.d / CONFIG_NAME).write_text(json.dumps(dict(good_cfg, tiers=[
        {"id": "ui", "display": "界面", "match": ["ui/**"]}, {"id": "ui", "display": "又一份", "match": ["svc/**"]}])),
        encoding="utf-8")                     # 复制了一条 tier 忘改 id
    msg = _err(load_config, st.d)
    ok("重复" in msg and "ui" in msg,
       "util: tiers 的 id 重复——读配置时一句话拦下；放行的话两档静默合成一个（display 后写覆盖前写）（%s）" % msg)
    for bad_si, why in (("**/gen/**", "写成了单个字符串"), ({"glob": "**/gen/**"}, "写成了对象")):
        (st.d / CONFIG_NAME).write_text(json.dumps(dict(good_cfg,
                                                        suspect_ignore=bad_si)), encoding="utf-8")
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
    cfg_text, notes_bytes = (
        st.d / CONFIG_NAME).read_text(encoding="utf-8"), (st.d / NOTES_NAME).read_bytes()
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
    # ---- 第一层是人工的：人工模板（含子目录里的、空目录）生成器不写、不删——不报「不在清单里」，清单被手改、列了它也不删；
    #      不进新清单；README 与空跑都报份数；第二遍零改动
    mine, sub, empty = base / "统一响应.java.tmpl", base / "custom/x.ts.tmpl", base / "自定义"
    sub.parent.mkdir()
    mine.write_text("// 统一响应体\n", encoding="utf-8")
    sub.write_text("export {}\n", encoding="utf-8")
    empty.mkdir()
    doc = json.loads(mf.read_text(encoding="utf-8"))
    doc["files"].append(TEMPLATE_DIR + "/统一响应.java.tmpl")
    mf.write_text(stable_json(doc), encoding="utf-8")
    rc, buf = _run(["template", "--write"], st.d)
    again = _run(["template", "--write"], st.d)[1]
    dry = _run(["template"], st.d)[1]
    rd = (base / "README.md").read_text(encoding="utf-8")
    listed = json.loads(mf.read_text(encoding="utf-8"))["files"]
    try:
        ok(rc == 0 and mine.is_file() and mine.read_text(encoding="utf-8") == "// 统一响应体\n"
           and sub.is_file() and sub.read_text(encoding="utf-8") == "export {}\n" and empty.is_dir()
           and "不在清单里" not in buf and "第一层的人工模板 2 份" in buf and "第一层的人工模板 2 份" in dry
           and "## 目录规则" in rd and "| [统一响应.java.tmpl](%s) | java |" % md_path("统一响应.java.tmpl") in rd
           and "custom/x.ts.tmpl" in rd and "新写/改写 0" in again and "第一层的人工模板 2 份" in again
           and not any("统一响应" in f or "custom/" in f for f in listed),
           "template --write: 第一层的人工模板（含子目录里的、空目录）生成器不动——不报「不在清单里」、清单被手改列了它也不删、"
           "不进新清单；README 与空跑都报份数，第二遍零改动（原来：报成「不在清单里…手动删」，清单列了就真删，空目录被清）（rc=%s）" % rc)
    finally:                                # 行为退回去时人工文件已被删掉：复原不能因此崩，不然这一段后面的用例都不跑
        mine.unlink(missing_ok=True)
        shutil.rmtree(str(sub.parent), ignore_errors=True)
        if empty.is_dir():
            empty.rmdir()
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
            intact = "这一轮本该重写模板" not in ctl.read_text(
                encoding="utf-8") and mf.read_bytes() == mf_bytes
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
        linked = rc == 0 and (
            real / "roles/svc/controller.java.tmpl").is_file()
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
        got_paths = [m["path"] if isinstance(
            m, dict) else m for m in load_config(st.d)["modules"]]
    except (AttributeError, KeyError, TypeError) as e:      # 修之前：字符串的模块没有 path 可取
        got_paths = ["!!" + type(e).__name__]
    rc, buf = _run(["template", "--write"], st.d)
    rd, paths = (base / "README.md").read_text(encoding="utf-8"), json.loads(
        mf.read_text(encoding="utf-8"))["files"]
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
    late.lang, late.sig, late.doc, late.deco, late.start, late.end = "", "void ()", "", [
    ], 4004, 4005
    cfg, groups = json.loads(cfg_text), json.loads(
        (st.d / ENTRIES_NAME).read_text(encoding="utf-8"))["groups"]
    files, _ = repo_files(st.root)
    LINE_CACHE.clear()
    # read_text 的截断提醒照常出，只是不刷进自检的输出
    with contextlib.redirect_stderr(io.StringIO()):
        _, s_big = build_template(st.root, files + [big], cfg, _with_nodes(open_graph(st.root), [late]), groups,
                                  load_registry(st.ids))
    (st.d / big).unlink()
    LINE_CACHE.clear()
    ok(s_big.get("oversize") == [big] and not any(k.endswith("(%s)" % big) for k in s_big["stale"])
       and "超过读入上限" in template_readme(s_big),
       "template: 文件超过读入上限时后半截的节点单列「超过读入上限」——不说成索引过期、让人白跑 codegraph sync（%s / %s）"
       % (s_big.get("oversize"), [k for k in s_big["stale"] if big in k]))


def _repo_refresh(ok, st):
    """refresh：空跑只出影响；--write 会给登记表多出「认不出」时停下、一个文件不动；页迁移记进 entries.json 之后，
    cards --write 把卡片里的入口索引页链接改指过去——九节的老卡不用补两节，照样新鲜。跑完整棵 knowledge/ 与接线文件复原。"""
    from . import util as _u
    from .cards import page_moves
    K = st.d / "knowledge"
    wiring = [st.d / x for x in ("AGENTS.md", ".openwikiignore", "openwiki/INSTRUCTIONS.md", "CLAUDE.md")]
    with _tmp("kw-selftest-refresh-keep-") as keep:
        shutil.copytree(str(K), str(keep / "knowledge"))
        for i, w in enumerate(wiring):
            if w.exists():
                shutil.copy2(str(w), str(keep / ("w%d" % i)))
        try:
            rc, out = _run(["refresh"], st.d)
            ok(rc == 0 and "保鲜预演（未写文件；确认后加 --write）" in out and "对登记表与卡片的影响" in out
               and "依次会跑：entries → pages → template → render" in out,
               "refresh: 空跑只出预演——这一轮入口的增减与对登记表、卡片的影响，一个文件不写（%s）" % out.strip().splitlines()[-1])
            doc = json.loads((st.d / ENTRIES_NAME).read_text(encoding="utf-8-sig"))
            ent = next(e for g in doc["groups"] for e in g["entries"]
                       if e["file"] == "svc/src/main/java/demo/api/PingController.java" and e["handler"])
            page = next(g["page"] for g in doc["groups"] if any(x["id"] == ent["id"] for x in g["entries"]))
            (st.d / CARDS_NAME).write_text(stable_json({"tiers": [], "features": [
                {"id": "rl", "title": "改指", "entries": [ref_of(ent, entry_index(doc["groups"]))]}], "skip": {}}), encoding="utf-8")
            rc, js = _run(["cards", "--json"], st.d)
            card = next(f["card"] for f in json.loads(js)["features"] if f["id"] == "rl")
            (st.d / card).parent.mkdir(parents=True, exist_ok=True)
            here = posixpath.dirname(card)
            old_page = posixpath.join(posixpath.dirname(page), "OldName.md")
            far = posixpath.relpath(old_page, here)
            L = ["---", "kind: feature_card", "card: rl", "title: 改指", "tags: [测试, 改指]", "---", "", "# 改指", "",
                 "> **入口索引页**：[OldName](%s)｜[看这个](%s#入口清单)" % (far, far), "",
                 "## 1. %s" % SECTIONS[0], "",
                 "说明：[PingController.java:L%d-L%d](%s#L%d-L%d)" % (
                     ent["line"], ent["line"], posixpath.join(posixpath.relpath(".", here), ent["file"]), ent["line"], ent["line"]), ""]
            L += [bit for i, name in enumerate(SECTIONS[1:9], 2) for bit in ("## %d. %s" % (i, name), "", "内容", "")]
            (st.d / card).write_text("\n".join(L), encoding="utf-8")
            (st.d / old_page).write_text("# OldName\n", encoding="utf-8")      # 先让链接指得到，盖得上升；盖完再让它「挪走」
            _run(["cards", "--write", "--legacy"], st.d)                        # 九节的老骨架：--legacy 才盖得上
            ok("rl" in load_evidence(st.d), "refresh 前置：九节的老卡按老骨架盖上了戳")
            (st.d / old_page).unlink()
            doc["page_moves"] = {old_page: page, "knowledge/entries/bad.md": 5, "knowledge/entries/bad2.md": None}   # 后两条是手改坏的
            (st.d / ENTRIES_NAME).write_text(stable_json(doc), encoding="utf-8")
            rc, out = _run(["entries", "--write"], st.d)
            ok(rc == 0 and page_moves(st.d) == {old_page: page}
               and json.loads((st.d / ENTRIES_NAME).read_text(encoding="utf-8"))["page_moves"] == {old_page: page},
               "entries: entries.json 里的 page_moves（消失的页 → 入口挪去的页）重写时留着——目标页还在的才留，手改坏的条目丢掉（%s）"
               % page_moves(st.d))
            rc, out = _run(["cards"], st.d)
            row = next((l for l in out.split("\n") if l.startswith("  rl ")), "")
            ok("新鲜" in row and RELINK_NOTE % 1 in row and "老骨架" in row,
               "cards: 索引页挪走之后，链接指空但旧页对得到新页的卡不算过期——状态照证据指纹算，说明里只说 --write 会自动改指（%s）"
               % row.strip())
            rc, out = _run(["cards", "--write"], st.d)
            text = (st.d / card).read_text(encoding="utf-8")
            near = posixpath.relpath(page, here)
            ok("入口索引页链接自动改指 1 张" in out and not dead_page_links(text, here, st.d)
               and "[%s](%s)｜[看这个](%s#入口清单)" % (page.rsplit("/", 1)[-1][:-3], near, near) in text,
               "cards --write: 把卡片里的入口索引页链接改指到新页——文字等于旧页文件名的换成新页的，别的文字与锚点不动；"
               "引擎改的不算人动过（%s）" % text.split("\n")[10])
            rc, out = _run(["cards"], st.d)
            row = next((l for l in out.split("\n") if l.startswith("  rl ")), "")
            ok("新鲜" in row and "老骨架" in row and "自动改指" not in row and "开头不对" not in out
               and not [f for f in check_links(st.d, ["knowledge"]) if f["file"] == card],
               "cards: 改指之后九节的老卡还是新鲜（不用为了改链接补第 10、11 节），说明里不再提改指，体检的链接检查里也没有它（%s）"
               % row.strip())

            cfg_text = (st.d / CONFIG_NAME).read_text(encoding="utf-8")
            cfg = json.loads(cfg_text)
            cfg["ignore_globs"] = list(cfg.get("ignore_globs") or []) + [ent["file"]]      # 这次的入口里不再有登记表引用的那一条
            (st.d / CONFIG_NAME).write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            frozen = (st.d / ENTRIES_NAME).read_bytes()
            rc, out = _run(["refresh", "--write"], st.d)
            ok(rc == 1 and "没有写" in out and "认不出 1 处（现在 0）" in out and (st.d / ENTRIES_NAME).read_bytes() == frozen,
               "refresh --write: 重生成会让登记表多出「认不出」的写法时停下——先照预演改登记表，一个文件不写（%s）"
               % out.strip().splitlines()[-1])
            (st.d / CONFIG_NAME).write_text(cfg_text, encoding="utf-8")
            rc, out = _run(["refresh", "--write"], st.d)
            steps = [l.strip() for l in out.split("\n") if re.match(r"  (entries|pages|template|render|cards)：", l)]
            ok(len(steps) == 5 and steps[0].startswith("entries：") and "entries.json：无变化" in steps[0]
               and steps[1].startswith("pages：") and "落盘：" in steps[1] and steps[2].startswith("template：")
               and steps[3].startswith("render：") and steps[4].startswith("cards：") and page_moves(st.d) == {old_page: page},
               "refresh --write: 依次重生成入口、索引页、模板、接线、卡片，每步一行汇总（卡片那一步的要人处理就全文带出来，退出码带出来）；"
               "页迁移的记录还在（rc=%s；%s）" % (rc, " ⏎ ".join(l[:120] for l in steps)))
            at = {name: next((i for i, l in enumerate(out.split("\n")) if l.startswith("  %s：" % name)), -1) for name in ("ledger", "cards")}
            led_file = st.d / getattr(_u, "LEDGER_NAME", "")
            ok(0 <= at["ledger"] < at["cards"] and led_file.is_file(),
               "refresh --write: 依赖台账排在 cards 前面重生成、落了盘——卡片的状态表与盖戳看的才是这一轮的台账（%s）" % at)
            doc2 = json.loads((st.d / ENTRIES_NAME).read_text(encoding="utf-8-sig"))
            idx2 = entry_index(doc2["groups"])
            skips = {stable_ref(e, idx2): "不立卡" for g in doc2["groups"] for e in g["entries"]
                     if e["id"] != ent["id"]}      # 其余入口全进 skip：cards 那步才能退 0（没归功能的入口本来就拦）
            (st.d / CARDS_NAME).write_text(stable_json({"tiers": [], "features": [
                {"id": "rl", "title": "改指", "entries": [ref_of(ent, idx2)]}], "skip": skips}), encoding="utf-8")
            keep_card = (st.d / card).read_text(encoding="utf-8")
            (st.d / card).unlink()             # 卡被手删：索引落后、功能缺卡——cards 那步退出码 0 时这两句提醒不能被汇总吞掉
            rc, out = _run(["refresh", "--write"], st.d)
            ok(rc == 0 and "卡片索引落后" in out and "缺卡 1 张" in out,
               "refresh --write: cards 那一步没事时只留几行汇总——「卡片索引落后」「缺卡」的提醒照留，不静默吞掉（rc=%s）" % rc)
            (st.d / card).write_text(keep_card, encoding="utf-8")
            # ---- refresh --check / --json / --sync 与 CodeGraph 修改/新增漂移检测
            rc, out = _run(["refresh", "--write", "--check"], st.d)
            ok(rc == 3 and "--check 只检查" in out, "refresh: --write 与 --check 互斥，退出码 3")
            rc, out = _run(["refresh", "--write", "--json"], st.d)
            ok(rc == 3 and "--json 只输出结果" in out, "refresh: --write 与 --json 互斥，退出码 3")
            # 先填完问题清单待补行并同步索引 + 写齐各层，验证全层同步时 --check 返回 0
            fdoc = st.d / FINDINGS_NAME
            if fdoc.exists():
                fdoc.write_text(fdoc.read_text(encoding="utf-8").replace("待补", "没有新发现"), encoding="utf-8")
            _run(["refresh", "--sync", "--write"], st.d)
            rc, out = _run(["refresh", "--check"], st.d)
            ok(rc == 0 and "全部同步" in out, "refresh --check: 全层同步时退出码 0（rc=%s；%s）" % (rc, out.strip().splitlines()[-1]))
            rc, js = _run(["refresh", "--check", "--json"], st.d)
            data = json.loads(js)
            ok(rc == 0 and data["drifted"] is False and data["reasons"] == []
               and data["codegraph"]["stale"] is False and "openwiki" in data,
               "refresh --check --json: 同步时返回结构化摘要且 drifted=False（%s）" % data["reasons"])
            # 改写已被索引的源码文件但不跑 codegraph sync：doctor 与 refresh --check 都要抓出来
            ping_file = st.d / ent["file"]
            orig_ping = ping_file.read_bytes()
            new_java = st.d / "svc/src/main/java/demo/api/UnindexedHelper.java"
            try:
                ping_file.write_bytes(orig_ping + b"\n// stale-index-check\n")
                drows = doctor(st.d)[0]
                ok(any(r[1] == "索引与文件对得上" and r[0] == "warn" and "已修改未同步" in r[2] for r in drows),
                   "doctor: 已索引文件被修改且未 codegraph sync 时告警「已修改未同步」")
                rc, js = _run(["refresh", "--check", "--json"], st.d)
                d2 = json.loads(js)
                ok(rc == 1 and d2["drifted"] is True and "codegraph_stale" in d2["reasons"] and d2["codegraph"]["modified"] >= 1,
                   "refresh --check --json: 索引落后于已修改文件时退 1 并报 codegraph_stale（%s）" % d2["reasons"])
                new_java.write_text("package demo.api;\npublic class UnindexedHelper {}\n", encoding="utf-8")
                drows2 = doctor(st.d)[0]
                rc3, js3 = _run(["refresh", "--check", "--json"], st.d)
                d3 = json.loads(js3)
                ok(any(r[1] == "索引与文件对得上" and r[0] == "warn" and "新源文件未进索引" in r[2] for r in drows2)
                   and rc3 == 1 and d3["codegraph"]["added"] >= 1,
                   "doctor / refresh --check: 新增未索引源文件时告警「新源文件未进索引」且 refresh --check 退 1")
            finally:
                ping_file.write_bytes(orig_ping)
                new_java.unlink(missing_ok=True)
            # --sync 同步索引后恢复干净状态
            rc, out = _run(["refresh", "--sync", "--check"], st.d)
            ok(rc == 0 and "已执行 codegraph sync" in out and "全部同步" in out,
               "refresh --sync --check: 先同步 CodeGraph 索引再核对，同步后退出码 0（rc=%s）" % rc)
            # 接线文件漂移：refresh --check 退出码 1 并报 render_changed
            ag_file = st.d / "AGENTS.md"
            orig_ag = ag_file.read_bytes()
            try:
                ag_file.write_text(orig_ag.decode("utf-8").replace("改动顺带提醒", "改坏的一行"), encoding="utf-8")
                rc, js = _run(["refresh", "--check", "--json"], st.d)
                d4 = json.loads(js)
                ok(rc == 1 and "render_changed" in d4["reasons"] and "AGENTS.md" in d4["render"]["changed"],
                   "refresh --check: AGENTS.md 路由块漂移时退出码 1 并报 render_changed（%s）" % d4["reasons"])
            finally:
                ag_file.write_bytes(orig_ag)
        finally:
            LINE_CACHE.clear()
            shutil.rmtree(str(K), ignore_errors=True)
            shutil.copytree(str(keep / "knowledge"), str(K))
            for i, w in enumerate(wiring):
                if (keep / ("w%d" % i)).exists():
                    shutil.copy2(str(keep / ("w%d" % i)), str(w))
            LINE_CACHE.clear()


# _t_repo 的各段，按先后跑
_REPO_PLAIN = (_repo_files, _repo_stack, _repo_stack2,
               _repo_stack_more, _repo_prefix, _repo_config, _repo_entries_regex)
_REPO_INDEXED = (_repo_locked, _repo_entries, _repo_pages, _repo_template, _repo_write, _repo_wiring, _repo_owned, _repo_boot, _repo_stale,
                 _repo_links_drift, _repo_cards, _repo_card_lifecycle, _repo_stale_index, _repo_bad_index, _repo_bad_config,
                 _repo_template_edges, _repo_refresh)


def _safe(ok, step, *a):
    """跑一步自检。它自己崩了（多半是 ok(...) 的实参在取值时抛了）就记一条失败——后面的用例照跑，汇总行照出。"""
    try:
        step(ok, *a)
    except Exception as e:
        LINE_CACHE.clear()            # 崩在哪一步说不准：行缓存里可能留着改过的文件的旧行
        at = traceback.extract_tb(e.__traceback__)[-1]
        ok(False, "%s：自检自己崩了：%s:%d %s: %s（这一步后面的用例没跑）"
           % (getattr(step, "__name__", "selftest"), Path(at.filename).name, at.lineno, type(e).__name__, e))


def _t_scan(ok):
    """源码扫描（scan.py）：词法、括号匹配、声明块、注解与说明文本、路由在不在容器函数体内。手写的文件与节点，不依赖索引。"""
    from . import entries, scan
    d = Path(tempfile.mkdtemp(prefix="kw-selftest-scan-"))
    try:
        def put(path, lines):
            p = d / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        def node(lines, pattern, kind="method", name="m", lang="java", path="x/A.java", doc="", span=None):
            """pattern 匹配到的那一行当节点首行；节点到第一个以 } 结尾的行为止（没有就到文件尾），span 是自己说的行数（单行的成员给 1）。"""
            n = N()
            n.id, n.kind, n.name, n.qn, n.path, n.lang, n.sig, n.doc, n.deco = "t:" + \
                name, kind, name, "C::" + name, path, lang, "", doc, []
            n.start = next(i for i, l in enumerate(
                lines) if re.search(pattern, l)) + 1
            n.end = n.start + span - 1 if span else next((i + 1 for i in range(
                n.start - 1, len(lines)) if lines[i].rstrip().endswith("}")), len(lines))
            return n

        def code(lines, lang, a=0, b=None):
            return "".join(c for _, _, c in scan.code_chars(lines, a, len(lines) - 1 if b is None else b, lang))

        # ---- 词法与括号匹配：注释、字符串、正则字面量里的括号都不是代码
        rs = [
            "#[cfg(test)]", "mod tests {", '    assert_eq!(json(r#"{"k": "}"}"# as &str), 1);', "    fn helper() {}", "}"]
        ok(_rust_test_modules(rs) == [(1, 4)]
           and scan.last_closed_pair(["pub fn t() -> u8 {", '    let s = r#"a" }"#;', "    s.len() as u8", "}"], 1, 4, "rust") == (0, 17, 3, 0)
           and code(['let cfg = r#"', '    {"a": 1}', '"#;', "x = 1;"], "rust") == "let cfg = ;\nx = 1;",
           "rust: 原始串 r\"…\" / r#\"…\"#（可以跨行）里的括号不是代码——函数体与测试模块的边界落在真正的花括号上")
        ok(code(['let s = "a {\\', 'b} c";', "x = 1;"], "rust") == "let s = ;\nx = 1;",
           "rust: 用反斜杠接到下一行的字符串，下一行里的括号不是代码")
        ok(code(['let s = "a (', 'b) {', 'c";', "x = (1);"], "rust") == "let s = ;\nx = (1);",
           "rust: 普通字符串可以直接跨行（不用反斜杠接）——中间几行里的括号不是代码")
        ok(code(["/* a /* b */ c */ { x = (1); }"], "rust") == " { x = (1); }"
           and code(["/* a /* b */ c */ { x = (1); }"], "java") == " c */ { x = (1); }",
           "rust: 块注释可以嵌套（/* … /* … */ … */ 整段是注释）；别的语言到第一个 */ 就完")
        ok(scan.last_closed_pair(["def f():", "    # 格式 {name: value} 映射", "    return calc(1)"], 1, 3, "python") is None
           and scan.last_closed_pair(['@app.get("/items")', "def list_items():", "    return {i // 2: i for i in range(9)}  # dict"], 2, 3, "python")
           == (2, 11, 2, 39),
           "python: # 是注释、// 是整除——括号匹配按 lang 自己判，包装函数不用另传开关")
        ok("{" not in code(["def f():", "    '''doc {not code}'''", "    return 1"], "python")
           and scan.last_closed_pair(["def f():", "    '''", '    {"code": 0}', "    '''", "    return resp"], 1, 5, "python") is None,
           "python: '''…''' 跨行字符串里的括号不是代码")
        py = ["def render(tpl='''", "<div>{name}</div>", "'''):", "    pass"]
        ok(decl_text(py, node(py, r"def render", name="render", lang="python", path="x/a.py"), "python", "a")
           == "def $METHOD_NAME$($PARAMS$):\n    $END$",
           "python: 形参默认值里的 ''' 跨到下一行，收尾冒号照样找得到——这样的函数不静默丢掉")
        ok(code(['s = """a\\""" + {1:2}"""', "x = 1"], "python") == "s = \nx = 1",
           "python: 三引号串里的 \\\" 不闭合，后面的内容仍是字符串")
        ok(scan.last_closed_pair(["func splitPath(p string) []string {", "    return strings.Split(p, `\\`)", "    x = 1", "}"], 1, 4, "go")
           == (0, 34, 3, 0),
           "go: 反引号原始串里的反斜杠就是反斜杠——以它结尾的串照样在同一个反引号上闭合")
        ok(scan.last_closed_pair(["function f(ok: boolean) {", "  return `msg: ${ok ? `err {` : `ok`}`;", "}"], 1, 3, "ts") == (0, 24, 2, 0),
           "ts: 模板串的 ${…} 里嵌着模板串时，里层的反引号不闭合外层")
        ok(code(["const rate = stats.return / views; // v2"], "ts") == "const rate = stats.return / views; "
           and code(["const r = /a{2,}/.test(s);"], "ts") == "const r = .test(s);",
           "ts: 属性名叫关键字的（obj.return / 2）后面是除号；= /a{2,}/ 后面的仍是正则字面量")
        ok(code(["a /* } */ = 1; }"], "java") ==
           "a  = 1; }", "块注释 /* … */ 里的括号不是代码")
        ok(("i", "`enter-quit`") in scan.lex("fun `enter-quit`() {}", "kotlin")
           and ("i", "`enter-quit`") not in scan.lex("const s = `enter-quit`", "ts"),
           "kotlin: 反引号包起来的名字是一个标识符记号（占位符替换要找得到声明名）；别的语言里同一行上成对的反引号是字符串")
        ok(code(["call('a { b', fn)"], None) == "call(, fn)",
           "lang=None（不认识的语言）：单引号包起来的是字符串，不按 Rust 的生命周期读")

        # ---- 声明块：注解 / 属性 / 装饰器的顶行
        L = ["", '    @Operation(summary = "分页",', '            description = "详细")',
             "    public Page page() {", "    }"]
        ok(scan.decl_top(L, node(L, r"public Page", name="page"), "java")
           == 1, "java: 折行注解的续行算注解块（顶行是第一条注解）")
        L = ["", "// 用户分页", '@Operation(summary = "分页")',
             "@Parameters({", '@Parameter(name = "p")', "})", '@PostMapping("/page")', "public Page page() {", "}"]
        got = decl_text(L, node(L, r"public Page", name="page"), "java", "X")
        ok(scan.decl_top(L, node(L, r"public Page", name="page"), "java") == 2
           and got.startswith('@Operation(summary = "$VALUE$")\n@Parameters({\n@Parameter(name = "$VALUE$")\n})\n@PostMapping("$VALUE$")\npublic $TYPE$ $METHOD_NAME$('),
           "java: 以 }) 收尾的折行注解也算——上方的注释是边界，登记文本带上整块注解（%s）" % got)
        L = ["const props = defineProps({", "  a: 1,", "})",
             "const emits = defineEmits(['update:childNode'])"]
        ok(scan.decl_top(L, node(L, r"const emits", kind="variable", lang="ts", path="x/a.ts"), "ts") == 3,
           "ts: 上一个语句的收尾行 }) 不是折行注解——括号不是注解开的")
        L = [
            'private static final String X = f("http://a");', 'private static final String S = "y";']
        ok(scan.decl_top(L, node(L, r"String S = ", kind="field", name="S"), "java") == 1,
           "java: 上一条语句串里的 // 不把它算成这一条的注解块")
        L = ["", "    private List<String> picUrls;", "", '    @Schema(description = "图片，最多 9 张", requiredMode = Schema.RequiredMode.REQUIRED,',
             '            example = "[https://www.iocoder.cn/xx.png]")', '    @Size(max = 9, message = "最多 9 张")', "    private List<String> urls;"]
        ok(scan.decl_top(L, node(L, r"List<String> urls", kind="field", name="urls"), "java") == 3,
           "java: 注解参数串里的方括号、网址不算括号——折行的 @Schema 照样收进来")
        L = ["", '@Operation(summary = "创建用户",', '        description = "详细说明")',
             "public CommonResult<Long> create() {", "}"]
        ok(scan.decl_top(L, node(L, r"CommonResult<Long> create", name="create"), "java") == 1,
           "java: 参数折成两行的注解是一条注解")
        L = ["# 查询用户", "@app.get(", '    "/users",', "    response_model=User,",
             ")", "def list_users():", "    pass"]
        ok(scan.decl_top(L, node(L, r"def list_users", name="list_users", lang="python", path="x/a.py"), "python") == 1,
           "python: 折行的装饰器算声明块，再上面的注释是边界")

        # ---- 注解与声明同行、注解括号里的注释、没有收尾符的上一个成员
        L = ["", '    @Operation(summary = "查询")',
             '    @GetMapping("/list") public void list() {', "    }"]
        ok(scan.annotation_doc(L, node(L, r"public void list", name="list"), "java") == "查询"
           and scan.annotation_doc(L, node(L, r"@GetMapping", name="list"), "java") == "查询",
           "java: 注解与声明写在同一行——取同一行上注解的那一段，摞在它上面的注解不丢")
        L = [
            "", '    @Operation(summary = "查询") public void list() {', "    }"]
        ok(scan.annotation_doc(L, node(L, r"public void list", name="list"), "java") == "查询",
           "java: 只有一条注解、与声明同行时也取得到")
        L = ["", "@Deprecated @Parameters({", '    "p")',
             '@GetMapping("/x")', "public void a() {", "}"]
        L2 = ["", "@Parameters ({", '    "p")',
              '@GetMapping("/x")', "public void a() {", "}"]
        ok(scan.decl_top(L, node(L, r"public void a", name="a"), "java") == 1 and scan.decl_top(L2, node(L2, r"public void a", name="a"), "java") == 1,
           "java: 同一行几个注解、名字与括号之间有空格的，都是注解行")
        L = ["", "@RestController // 提供 RESTful API",
             "public class Ctl {", "}"]
        L2 = ["", "    @Deprecated public void a() {", "    }",
              '    @GetMapping("/b")', "    public void b() {", "    }"]
        ok(scan.decl_top(L, node(L, r"public class Ctl", kind="class", name="Ctl"), "java") == 1
           and scan.decl_top(L2, node(L2, r"public void b", name="b"), "java") == 3,
           "java: 带行尾注释的注解行仍是注解行；上一个成员的「注解 + 声明」那一行是边界")
        K = ["    @KafkaListener(", '            topics = "${yudao.sse.sender-kafka.topic}",', "            // 在 Group 上，使用 UUID 生成其后缀",
             '            groupId = "${yudao.sse.sender-kafka.consumer-group}" + "-" + "#{T(java.util.UUID).randomUUID()}")',
             "    public void onMessage(SseMessage message) {", "    }"]
        put("x/K.java", K)
        got = scan.annot_text(d, node(
            K, r"@KafkaListener", name="onMessage", path="x/K.java"), "KafkaListener")
        ok(got.startswith('KafkaListener( topics = "${yudao.sse.sender-kafka.topic}", groupId = ')
           and "//" not in got,
           "java: 注解括号里的注释行是注解的一部分，不当边界——折行注解的原文收得全（%s）" % got)
        K2 = ["interface Api {", '    @GetMapping("/rpc-api/a")', "    fun a()",
              '    @GetMapping("/rpc-api/b")', "    fun b()", "}"]
        ok(scan.annot_block(K2, node(K2, r"fun b\(\)", lang="kotlin", path="x/Api.kt"), "kotlin") == ['@GetMapping("/rpc-api/b")']
           and scan.annot_block(K2, node(K2, r'@GetMapping\("/rpc-api/b"\)', lang="kotlin", path="x/Api.kt"), "kotlin") == ['@GetMapping("/rpc-api/b")'],
           "kotlin: 上一个成员没有分号（接口方法）也是边界——注解块不会扫进上一个成员的注解")
        TS = ["class CartStore {", "    @observable", "    #count = 0", "    @action", "    addItem() {}", "}"]
        ok(scan._quick("#count = 0", "ts") == ("code", 0) and scan._quick("# 注释", "python") == ("comment", 0)
           and scan.annot_block(TS, node(TS, r"addItem", name="addItem", lang="ts", path="x/CartStore.ts"), "ts") == ["@action"]
           and scan.decl_top(TS, node(TS, r"addItem", name="addItem", lang="ts", path="x/CartStore.ts"), "ts") == 3,
           "review-fix-1216: TS/JS 行首的 #name 是私有字段不是注释——当注释的话它不再当声明块边界，相邻成员的装饰器归错（%s）"
           % (scan.annot_block(TS, node(TS, r"addItem", name="addItem", lang="ts", path="x/CartStore.ts"), "ts"),))
        P = ['@app.route("/a")', "def a(): return 1",
             '@app.route("/b")', "def b(): return 2"]
        ok(scan.decl_top(P, node(P, r"def b", name="b", lang="python", path="x/a.py"), "python") == 2,
           "python: 单行函数、不带空行的上一个语句也是边界")
        R = ["", '@JsonProperty("prompt") String prompt;',
             '@JsonProperty("model") String model;', '@JsonProperty("size") Integer size;']
        got = [decl_text(R, node(R, p, kind="field", name=n, span=1), "java", "X")
               for p, n in ((r"String prompt;", "prompt"), (r"Integer size;", "size"))]
        ok(got == ['@JsonProperty("$VALUE$") String $FIELD_NAME$;', '@JsonProperty("$VALUE$") Integer $FIELD_NAME$;'],
           "java: record 组件（注解与声明同行）各归各，不把上面几个组件的行带进来（%s）" % got)

        # ---- 注解文本：字符串里的 // 与括号、参数顺序、同一行的几个注解
        L = ["", '    @Operation(summary = "见 http://doc.example.com/x 完成")',
             '    @PostMapping("/go")', "    public Result go() {", "    }"]
        L2 = ["", '    @Operation(summary = "审批(驳回原因")',
              "    public Result go() {", "    }"]
        ok(scan.annotation_doc(L, node(L, r"public Result", name="go"), "java") == "见 http://doc.example.com/x 完成"
           and scan.annotation_doc(L2, node(L2, r"@Operation", name="go"), "java") == "审批(驳回原因",
           "java: 注解串里的 //（网址）不是行尾注释，串里的括号不配平也不影响——说明不丢、不串到下一个注解")
        L = ["", "    @Scheduled(fixedDelay = 1000)   // 每 1 秒 (可配置",
             "    public void tick() {", "    }"]
        put("x/S.java", L)
        ok(scan.annot_text(d, node(L, r"@Scheduled", name="tick", path="x/S.java"), "Scheduled") == "Scheduled(fixedDelay = 1000)",
           "java: 注解原文去掉行尾注释，注释里的括号不算数")

        def cls_tag(tag, first):
            C = ["", first, "public class C%s {" % tag, "}"]
            put("x/C%s.java" % tag, C)
            return scan.tag_of(d, node(C, r"public class", kind="class", name="C" + tag, path="x/C%s.java" % tag))

        L = ["", '    @Operation(description = "详情", summary = "创建用户")',
             "    public Result go() {", "    }"]
        ok(scan.annotation_doc(L, node(L, r"public Result", name="go"), "java") == "创建用户"
           and cls_tag("1", '@Tag(description = "d", name = "管理后台")') == "管理后台" and cls_tag("2", '@Tag("用户管理")') == "用户管理",
           "java: @Operation 的 summary、@Tag 的 name 写在哪个位置都认，第一个位置参数也算")
        L = ["", "    @Async @Scheduled(fixedDelay = 1000)",
             "    public void run() {", "    }"]
        L2 = ["", "    @DependsOn(", "            EventListener.NAME)",
              "    @EventListener", "    public void on() {", "    }"]
        put("x/R.java", L)
        put("x/E.java", L2)
        ok(scan.annot_text(d, node(L, r"@Async", name="run", path="x/R.java"), "Async") == "Async"
           and scan.annot_text(d, node(L, r"@Async", name="run", path="x/R.java"), "Scheduled") == "Scheduled(fixedDelay = 1000)"
           and scan.annot_text(d, node(L2, r"@DependsOn", name="on", path="x/E.java"), "EventListener") == "EventListener",
           "java: 同一行上有几个注解时 annot_text 只取要的那一个；上一个折行注解的续行行首正好是名字时不误中")
        ok(cls_tag("3", '@Tag(name = "a \\"b\\" c")') ==
           'a "b" c', "java: @Tag 里的转义引号还原成引号（与 @Operation 同一处理）")

        # ---- 说明：空片段、分隔线、纯函数标记
        L = ["", "    /**", "     * 写入文本单元格",
             "     */", "    public void w() {", "    }"]
        ok(scan.source_doc(L, 4, "java") == (
            True, "写入文本单元格"), "说明：/** 与 */ 独占一行时不留首尾空白")
        ok(scan.source_doc(["# 前缀是 https://api.example.com/v1/", "def f():", "    pass"], 1, "python") == (True, "前缀是 https://api.example.com/v1/")
           and scan.source_doc(["// 通配符 foo/*", "func f() {", "}"], 1, "go") == (True, "通配符 foo/*"),
           "说明：只去掉块注释收尾的 */，说明结尾的 / 与 *（网址、通配符）留着")
        ok(not scan._is_divider("max_retries_exceeded_flag") and not scan._is_divider("true - 增加；false - 减少；null - 不筛选")
           and scan._is_divider("────────── 分页 ──────────") and scan._is_divider("=========== 和 ServiceException 的集成 ==========="),
           "说明：分隔线要有一段连续的线字符；带下划线、带单个减号的短说明是说明，真分隔线照旧不算")
        for tag, mid in (("d1", ["    /**", "     * ────────── 分页 ──────────", "     */"]), ("d2", ["    //"]), ("d3", ["    /**", "     */"])):
            L = [""] + mid + \
                ['    @Operation(summary = "创建用户")',
                 "    public void create() {", "    }"]
            put("x/%s.java" % tag, L)
            ok(scan.node_doc(d, node(L, r"@Operation", name="create", path="x/%s.java" % tag)) == "创建用户",
               "说明：只有分隔线的 Javadoc、光杆的 //、空的 /** */ 不算有说明——挡不住 @Operation 的兜底（%s）" % tag)
        L = ["// 获取用户", "// @__PURE__", "function getUser() {", "}"]
        put("x/p.js", L)
        ok(scan.node_doc(d, node(L, r"function getUser", name="getUser", lang="ts", path="x/p.js")) == "获取用户"
           and scan.node_doc(d, node(L, r"function getUser", name="getUser", lang="ts", path="x/p.js", doc="@__NO_SIDE_EFFECTS__")) == "获取用户",
           "说明：打包器的纯函数标记（@__PURE__、@__NO_SIDE_EFFECTS__）不是说明——注释与索引 docstring 两种来源都跳过")

        # ---- 路由在不在容器函数体内
        class G(object):
            route_ref = {}

            def __init__(self, enc):
                self.enc = enc

            def enclosing(self, path, line, kinds):
                return self.enc

        def container(src, lang, line, name="f"):
            path = "r/%s.%s" % (name, {"python": "py", "ts": "ts"}[lang])
            put(path, src.split("\n"))
            f = node(src.split("\n"), r"^.", kind="function",
                     name=name, lang=lang, path=path)
            r = node(src.split("\n"), r"^.", kind="route",
                     name=name + "-route", lang=lang, path=path)
            r.id, r.start = "r:%d" % line, line
            return entries.resolve_route_handler(d, G(f), r)[1]

        ok(container('@some_decorator({\n    "key": 1,\n})\n@app.get("/x")\ndef x():\n    return 1', "python", 4, "py1") is False
           and container('@other  # {flag}\n@app.get("/x")\ndef x():\n    return 1', "python", 2, "py2") is False
           and container('def setup(app):\n    @app.get("/ping")\n    def ping():\n        return 1', "python", 2, "py3") is True,
           "路由：Python 的函数体从形参表收尾的冒号算起——装饰器参数里的花括号、上一行注释里的花括号不算容器函数，写在函数体里的装饰器才算")
        ok(container('export const registerRoutes = (app: Hono) =>\n  app.get("/health", health);', "ts", 2, "ts1") is True
           and container("export function register(app) {\n  app.get('/ping', handler);\n}", "ts", 2, "ts2") is True
           and container("export function register(app) { app.get('/ping', handler); }", "ts", 1, "ts3") is False,
           "路由：表达式体的箭头函数（路由在 => 的下一行）与多行块都算容器函数；与函数体同一行的分不出先后，不算")
        ok(len([t for t in tokens(["{ path: 'a', rate: stats.return / 2 }", ", { path: '/b' }"]) if t[1] == "'/b'"]) == 1,
           "路由表：属性名叫关键字的（stats.return / 2）后面是除号，不吞掉后面的记号（正则判定与 scan 共用同一张表）")

        # ---- 复审补的：注解参数里的文本块、注解说明的字符串里提到别的注解、块注释夹在注解与声明之间
        TB = ['class A {', '    @Query("""', '    SELECT 1', '    FROM t',
              '    WHERE x = 1', '        """)', '    List<Row> find();', '}']
        TB2 = ['@Operation(summary =', '    """',
               '    text ( parens', '    """)', 'public void m() {', '}']
        ok(scan.annot_block(TB, node(TB, r"@Query", name="find", path="x/TB.java"), "java")
           == ['@Query("""', 'SELECT 1', 'FROM t', 'WHERE x = 1', '""")']
           and scan.annot_block(TB2, node(TB2, r"@Operation", name="m", path="x/TB2.java"), "java")
           == ['@Operation(summary =', '"""', 'text ( parens', '""")'],
           "java: 注解参数里的文本块——隔好几行才闭合的、开头单独成一行的——整块收全，声明行不被吞进去")
        SEL = ['@Select("""', '    SELECT * FROM t',
               '    WHERE x = 1', '""")', 'List<Row> all();']
        put("x/SEL.java", SEL)
        ok(scan.annot_text(d, node(SEL, r"@Select", name="all", path="x/SEL.java"), "Select") == 'Select(""" SELECT * FROM t WHERE x = 1 """)',
           "java: 注解原文里看得到文本块的内容")
        TB5 = ['', '    @Query("""', '    SELECT 1', '    FROM t',
               '    WHERE x = 1', '    """)', '    List<Row> all();']
        ok(scan.decl_top(TB5, node(TB5, r"List<Row> all", name="all", path="x/TB5.java"), "java") == 1
           and scan.annot_block(TB5, node(TB5, r"List<Row> all", name="all", path="x/TB5.java"), "java")
           == ['@Query("""', 'SELECT 1', 'FROM t', 'WHERE x = 1', '""")'],
           "java: 索引没把注解算进节点时，从声明行往上也认得出上面带文本块的注解——收尾行（三个双引号加右括号）不是上一个语句")
        MEN = ['', '    @Operation(summary = "兼容 @GetMapping(\\"/old\\") 的旧入口")',
               '    @GetMapping("/v2/x")', '    public Result x() {', '    }']
        MEN2 = ['', '    @Operation(summary = "按 @Scheduled(fixedDelay = 5) 的旧规矩")',
                '    @Scheduled(fixedDelay = 1000)', '    public void y() {', '    }']
        put("x/MEN.java", MEN)
        put("x/MEN2.java", MEN2)
        ok(scan.annot_text(d, node(MEN, r"public Result", name="x", path="x/MEN.java"), "GetMapping") == 'GetMapping("/v2/x")'
           and scan.annot_text(d, node(MEN2, r"public void y", name="y", path="x/MEN2.java"), "Scheduled") == "Scheduled(fixedDelay = 1000)",
           "java: 注解说明的字符串里提到 @GetMapping(…)、@Scheduled(…) 不算注解——找注解只在代码里找")
        CM = ['', '    @GetMapping("/x")', '    /* bridge */',
              '    @Deprecated public void a() {', '    }']
        ok(scan.annot_block(CM, node(CM, r"@GetMapping", name="a", path="x/CM.java"), "java") == ['@GetMapping("/x")', '@Deprecated'],
           "java: 注解与声明之间夹着块注释（抬头行没有括号）也不是边界，同一行上的注解照取")
        ok(code(['const s = `${ {k: 1} `v` } done`; let x = (1);'], "ts") == "const s = ; let x = (1);"
           and code(['const a = `${JSON.stringify({k: [1, 2]})} end`;'], "ts") == "const a = ;",
           "ts: 模板串 ${…} 里成对的花括号（对象字面量）只抵消自己，不提前结束这一层插值")
        ok(list(tokens(["/api\\/v[12]/.source"]))[0][1] == "/re/",
           "路由表：记号流开头的 / 开的是正则字面量（与 scan.lex 同一口径）")

        # 放在最后：旧引擎上空列表会直接崩，崩了只丢它后面的用例
        ok(scan.last_closed_pair(["a", "b", "void f() {}"], 0, 0, "java") is None
           and scan.last_closed_pair([], 0, 0, "java") is None and scan.decl_top([], node(["x"], "x"), "java") == 0,
           "起始行不是正数（索引给了 0）、文件是空的：不去读 lines[-1]，也不崩")
    finally:
        shutil.rmtree(d, ignore_errors=True)
        LINE_CACHE.clear()


def _t_recheck_fix(ok):
    """2026-12-03 复审回修（复审里落在并行会话文件里的 5 条）：stack 读角色带上 extra_entries、NOTES.md 不空行的条目、
    JS 的跨行模板串、suffix 结尾的字面量 $、glob 的坏范围。纯函数为主，不依赖索引。"""
    from .roles import _js_code
    from .util import glob_regex
    # ---- stack：角色引用仓库自己在 extra_entries 里登记的入口种类
    role = {"id": "my-thing", "stack": "java-spring",
            "match": [{"entry_kind": ["custom_thing"]}]}
    extra = [{"kind": "custom_thing", "file_glob": "**/*.thing"}]
    with _tmp() as d:
        (d / "knowledge").mkdir()
        (d / CONFIG_NAME).write_text(stable_json({"kw_version": KW_VERSION, "stacks": [], "modules": [], "roles": [role],
                                                  "extra_entries": extra}), encoding="utf-8")
        rc, buf = _run(["stack"], d)
        ok(rc == 0 and "没见过" not in buf and "读不了" not in buf,
           "stack: 角色按仓库自己在 extra_entries 里登记的入口种类认——template 读得过、stack 也读得过，不当成坏角色剔出命中（%s）"
           % buf.strip().split("\n")[-1][:160])
    # ---- NOTES.md：条目之间不空行
    na, _ = parse_notes(
        "## 生效区\n\n### d/P.java::bar\n- bar 的说明\n### d/P.java::baz\n- baz 的说明\n### 粘进来的小标题\n- 还是 baz 的\n")
    ok(na == {"d/P.java::bar": ["- bar 的说明"], "d/P.java::baz": ["- baz 的说明", "### 粘进来的小标题", "- 还是 baz 的"]},
       "补注：NOTES.md 的条目之间不空行也是两个条目；正文里不带 :: 的 ### 标题留在正文里（%s）" % na)
    # ---- JS 的跨行模板串
    js = ["import real from 'real-lib'", "const tpl = `", "import fake from 'old-lib'", "request(x);", "`;",
          "// import c from 'comment-lib'", "call('/x // y')", "export default function f() {}"]
    got = [l.strip() for l in _js_code(js)]
    ok(got == ["import real from 'real-lib'", "const tpl =", "", "", ";", "", "call('/x // y')", "export default function f() {}"],
       "角色事实：JS 的跨行模板串整个不算代码——正文里的 import / request( 不进「导入来源 / 调用的封装」；注释去掉、单行字符串留着、行数不变（%s）" % got)

    def hits(vals, *names):
        r = _role({"id": "r", "stack": "java-spring",
                  "match": [{"suffix": vals}]}, CONFIG_NAME)
        out = []
        for nm in names:                      # 从前裸 re.error 从这里逃出去、崩掉 template / stack：崩了也记成「不匹配」，不让用例自己崩
            try:
                if _fits(r, "a/%s.java" % nm, {"name": nm, "kind": "class", "anns": [], "supers": []}, set()):
                    out.append(nm)
            except re.error as e:
                out.append("re.error: %s" % e)
        return out

    ok(hits(["Dto\\$"], "XDto", "XDto$") == ["XDto$"] and hits(["VO", "VO$", ".*VO$"], "UserVO", "UserService") == ["UserVO"],
       "角色：suffix 写成 Dto\\$ 时结尾的 $ 是字面量（内部类 Xxx$Dto）——不再裸崩；VO、VO$、.*VO$ 照旧是「以它结尾」")
    try:
        glob_regex("a/[z-a]/x")
        msg = "没报错"
    except KwError as e:
        msg = str(e)
    except re.error as e:                     # 从前就是这个裸异常逃出去的
        msg = "re.error: %s" % e
    ok("a/[z-a]/x" in msg and "z-a" in msg and "glob 写得不对" in msg,
       "glob：[...] 里写了倒序的范围报一句话（点名是哪条 glob），不当裸 re.error 崩掉整个命令（%s）" % msg)


def _t_worktree_fix(ok):
    """2026-12-03 全仓库复审的 14 条：注解连写与文本块的行数上限、.vue 只读 script、数组注解元素行、注释里的 @Name、
    Kotlin 作用目标、注解说明参数、NOTES.md 的节头与正文、导入只认顶格、通配导入的非标准布局、测试文件、模块依赖图。"""
    from . import roles, scan
    from .codegraph import Graph
    from .roles import _js_code
    TMP = Path(tempfile.mkdtemp(prefix="kw-selftest-wtfix-"))
    try:
        def node(lines, pat, name="m", kind="method", lang="java", path="x/A.java", span=None):
            """pattern 匹配到的那一行当节点首行；span 是节点占几行（不给就到第一个以 } 结尾的行）。"""
            n = N()
            n.id, n.kind, n.name, n.qn, n.path, n.lang, n.sig, n.doc, n.deco = "t:" + name, kind, name, "C::" + name, path, lang, "", "", []
            n.start = next(i for i, l in enumerate(lines) if re.search(pat, l)) + 1
            n.end = n.start + span - 1 if span else next((i + 1 for i in range(n.start - 1, len(lines)) if lines[i].rstrip().endswith("}")), len(lines))
            return n

        def put(path, lines):
            p = TMP / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # ---- 注解连写 68 行、文本块正文 63 / 400 行：块收全，最后是紧挨声明的那条
        RUN = ["class C {", "    @Parameters({"] + ['    @Parameter(name = "p%d")' % i for i in range(68)] + [
            "    })", '    @GetMapping("/v2/x")', "    public void x() {", "}"]
        put("x/Run.java", RUN)
        run = node(RUN, r"@Parameters", name="x", path="x/Run.java")
        got = scan.annot_block(RUN, run, "java")
        ok(len(got) == 71 and got[-2:] == ["})", '@GetMapping("/v2/x")']
           and scan.annot_text(TMP, run, "GetMapping") == 'GetMapping("/v2/x")',
           "java: 注解连写 68 行也收全——块的最后是紧挨声明的 @GetMapping，不再留头丢尾（%d 条，最后一条 %s）" % (len(got), got[-1:]))
        for count in (63, 400):
            TB = ["", '    @Query("""'] + ["    SELECT %d" % i for i in range(count)] + ['    """)', "    List<Row> all();"]
            n = node(TB, r"List<Row> all", name="all", span=1)
            b = scan.annot_block(TB, n, "java")
            ok(scan.decl_top(TB, n, "java") == 1 and len(b) == count + 2 and b[-1] == '""")',
               "java: 注解参数里的文本块正文 %d 行，从声明行往上也认得出整块（%d 条）" % (count, len(b)))
        # ---- 数组式注解里以逗号收尾的元素行（节点首行 = 签名）
        ARR = ["", '    @GetMapping("/get")', "    @Parameters({", '        @Parameter(name = "a", description = "da"),',
               '        @Parameter(name = "b", description = "db")', "    })", "    CommonResult<X> get();", ""]
        got = scan.annot_block(ARR, node(ARR, r"CommonResult<X> get", name="get", span=1), "java")
        ok(got == ['@GetMapping("/get")', "@Parameters({", '@Parameter(name = "a", description = "da"),',
                   '@Parameter(name = "b", description = "db")', "})"],
           "java: 数组式注解里以逗号收尾的元素行也是注解行——节点首行是签名时，上方的注解块照样收全（%s）" % got)
        # ---- 注释里提到的 @Name、名字与括号之间夹注释
        CM = ["", '    @Async /* see @Operation(summary = "old") */ @Operation(summary = "new")', "    public void x() {", "    }"]
        GP = ["", '    @GetMapping/* v */("/x")', "    public void x() {", "    }"]
        put("x/GP.java", GP)
        XJ = ["", '@XxlJob("sync")', "@TenantJob", "    public String execute() {", "    }"]
        put("x/XJ.java", XJ)
        ok(scan.annotation_doc(CM, node(CM, r"public void x", name="x", path="x/CM.java"), "java") == "new"
           and scan.annot_text(TMP, node(GP, r"public void x", name="x", path="x/GP.java"), "GetMapping") == 'GetMapping("/x")'
           and scan.annot_text(TMP, node(XJ, r"public String execute", name="execute", path="x/XJ.java"), "XxlJob") == 'XxlJob("sync")',
           "java: 找注解只在代码里找——注释里提到的 @Operation(…) 不算，名字与括号之间夹注释也取得到参数")
        # ---- Kotlin 的作用目标注解
        KT = ["class P {", '    @get:JsonProperty("age")', "    val age: Int = 0", "}"]
        put("x/P.kt", KT)
        ok(scan.annot_text(TMP, node(KT, r"val age", name="age", lang="kotlin", path="x/P.kt", span=1), "JsonProperty") == 'get:JsonProperty("age")',
           "kotlin: 作用目标注解 @get:JsonProperty(\"age\") 取得到参数")
        # ---- 说明参数按记号取，不跨过别的参数的字符串
        TG = ['@Tag(description = "字段 name = ", name = "管理后台")', "public class T {", "}"]
        OA = ['@ApiOperation(notes = "value = ", value = "旧接口说明")', "public class A {", "}"]
        put("x/T.java", TG)
        ok(scan.tag_of(TMP, node(TG, r"public class T", kind="class", name="T", path="x/T.java", span=2)) == "管理后台"
           and scan.annotation_doc(OA, node(OA, r"public class A", kind="class", name="A", span=2), "java") == "旧接口说明",
           "java: @Tag / @ApiOperation 的说明参数按词法记号取——别的参数的字符串里带着「name = 」也不会取到垃圾")
        # ---- .vue 只读 <script> 块
        V = ["<template>", "  <p>价格以 ` 元为单位</p>", "  <span>{{ from 'tpl-lib' }}</span>", "</template>", "<script setup>",
             "import real from 'real-lib'", "request({})", "export default function f() {}", "</script>",
             "<style>.a { content: 'x' }</style>"]
        try:
            code = _js_code(V, "vue")
        except TypeError:                      # 旧签名没有 lang
            code = [""] * len(V)
        text = "\n".join(code)
        bare = "\n".join(roles._code_only(l) for l in code)
        im = sorted({m.group(1) for m in re.finditer(r"\bfrom\s+['\"]([^'\"]+)['\"]", text)})
        calls = [a for a in ("request", "emit", "dispatch") if re.search(r"\b%s\s*\(" % a, bare)]
        ok(len(code) == len(V) and not code[1].strip() and not code[2].strip() and im == ["real-lib"] and calls == ["request"]
           and "export default" in code[7] and not code[9].strip(),
           "角色事实：.vue 只读 <script> 块——模板正文里落单的反引号、`from '…'` 都不影响，脚本里的导入 / 调用照数（%s / %s）" % (im, calls))
        # ---- NOTES.md：节头不空行也是结构；正文里 # 开头的行不丢
        na, nd = parse_notes("## 生效区\n\n### d/P.java::bar\n- bar 的说明\n## 草稿区\n\n### d/Q.kt::qux\n- 草稿正文\n")
        ok(na == {"d/P.java::bar": ["- bar 的说明"]} and nd == {"d/Q.kt::qux": ["- 草稿正文"]},
           "补注：## 草稿区 紧跟正文、前面不空行也是节头——草稿区的补注不会进生效区（%s / %s）" % (na, nd))
        na, _ = parse_notes("## 生效区\n\n### d/P.java::foo\n# 特殊说明：此接口走灰度\n- 普通\n\n# 补充\n## 误粘贴的标题\n- 更多\n")
        ok(na == {"d/P.java::foo": ["# 特殊说明：此接口走灰度", "- 普通", "", "# 补充", "## 误粘贴的标题", "- 更多"]},
           "补注：正文里 # 开头的行（紧跟条目标题的、空行之后的）照常收进条目，粘进来的标题也是正文（%s）" % na)
        # ---- 导入只认顶格；通配导入在非标准目录布局下
        files = {
            "svc/src/main/java/x/Block.java": 'package x;\nclass Block { void run(Object d) {\n        String doc = """\n            说明：\n            import com.deep.Deep;\n            """;\n        work();\n    }\n    void work() {}\n}\n',
            "svc/src/main/java/x/Real.java": "package x;\nimport com.deep.Deep;\nclass Real { void run(Deep d) { work(); } void work() {} }\n",
            "lib/src/main/java/com/deep/Deep.java": "package com.deep;\nclass Deep extends DeepBase {}\n",
            "lib/src/main/java/com/deep/DeepBase.java": "package com.deep;\nclass DeepBase { void m() {} }\n",
            "app/src/main/java/other/Caller.java": "package other;\nimport com.b.*;\nclass Caller { void go(Bean b) { b.base(); } }\n",
            "flat/com/b/Bean.java": "package com.b;\nclass Bean extends BeanBase {}\n",
            "flat/com/b/BeanBase.java": "package com.b;\nclass BeanBase { void base() {} }\n",
        }
        for rel, text in files.items():
            (TMP / rel).parent.mkdir(parents=True, exist_ok=True)
            (TMP / rel).write_text(text, encoding="utf-8")
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            "create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text, start_line integer, end_line integer, "
            "signature text, docstring text, decorators text); "
            "create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text); "
            "create table files (path text, language text, generated integer); "
            "create table unresolved_refs (from_node_id text, reference_name text, reference_kind text); "
            "create table project_metadata (key text, value text)")
        for row in (("c:Deep", "class", "Deep", "lib/src/main/java/com/deep/Deep.java"), ("c:DeepBase", "class", "DeepBase", "lib/src/main/java/com/deep/DeepBase.java"),
                    ("m:base-f", "method", "m", "lib/src/main/java/com/deep/DeepBase.java"), ("m:block-f", "method", "run", "svc/src/main/java/x/Block.java"),
                    ("m:real-f", "method", "run", "svc/src/main/java/x/Real.java"), ("c:Bean", "class", "Bean", "flat/com/b/Bean.java"),
                    ("c:BeanBase", "class", "BeanBase", "flat/com/b/BeanBase.java"), ("m:beanbase-f", "method", "base", "flat/com/b/BeanBase.java"),
                    ("m:caller-f", "method", "go", "app/src/main/java/other/Caller.java")):
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, ?, ?, ?, '', '', '[]')", (row[0], row[1], row[2], row[2], row[3], "java", 2, 2))
        for s_, t_ in (("c:Deep", "c:DeepBase"), ("c:Bean", "c:BeanBase")):
            conn.execute("insert into edges values (?, ?, 'extends', NULL, 1, 1, NULL)", (s_, t_))
        for s_, t_ in (("m:block-f", "m:base-f"), ("m:real-f", "m:base-f"), ("m:caller-f", "m:beanbase-f")):
            conn.execute("insert into edges values (?, ?, 'calls', ?, 1, 1, NULL)", (s_, t_, '{"confidence":0.9}'))
        g = Graph(conn, TMP)
        ok("m:base-f" in g.calls.get("m:real-f", ()) and "m:base-f" not in g.calls.get("m:block-f", ())
           and "m:base-f" in g.calls_weak.get("m:block-f", ()),
           "codegraph: 导入只认顶格——Java 文本块正文里缩进的 import 不算导入，调用边照旧归 calls_weak；顶格 import 照旧可信")
        ok("m:beanbase-f" in g.calls.get("m:caller-f", ()),
           "codegraph: 通配导入在非标准目录布局下也解析得到（类型在 flat/com/b/ 下、import com.b.*）")
        # ---- 测试文件的常见命名
        ok(matches("a/Foo.test.js", TEST_GLOBS) and matches("a/Foo.test.jsx", TEST_GLOBS),
           "测试文件：Jest 最常见的 .test.js / .test.jsx 也算测试文件")
        # ---- DEVELOPERS.md 的模块依赖图与实际的 import 一致
        doc = (KW_HOME / "DEVELOPERS.md").read_text(encoding="utf-8").split("\n")
        want = {}
        for l in doc:
            m = re.match(r"\s*[├└]── (\w+)\s+.*?← (.+)$", l)
            if m and m.group(1) not in ("cli", "selftest"):
                want[m.group(1)] = {x.strip() for x in m.group(2).split("、") if x.strip() and x.strip() != "无"}
        wrong = {}
        for k, listed in want.items():
            real = set(re.findall(r"^from \.(\w+) import", (KW_HOME / "scripts" / "kw" / (k + ".py")).read_text(encoding="utf-8"), re.M))
            if real != listed:
                wrong[k] = (sorted(listed - real), sorted(real - listed))
        ok(want and not wrong, "DEVELOPERS.md 的模块依赖图与各模块实际的 import 一致（图里多的 / 缺的：%s）" % wrong)
    finally:
        shutil.rmtree(str(TMP), ignore_errors=True)
        LINE_CACHE.clear()


def _t_rereview_fix(ok):
    """2026-12-03 晚第二次 max 复审的 11 条：老索引的调用边、enclosing 的兜底撞上读入上限、第 1 行带 BOM、带内容的文本块收尾行、
    向上回扫的行数上限、.nvue 的前端共识、注解串里的 where、record 的类体花括号、窗口起点行开头的除号，以及两处文档。"""
    import sqlite3
    from . import codegraph as cg, scan
    from .codegraph import Graph
    from .roles import role_facts
    from .util import FUNC_KINDS
    TMP = Path(tempfile.mkdtemp(prefix="kw-selftest-rereview-"))
    cap, cg.READ_CAP = cg.READ_CAP, None          # 出块时还原：下面的用例会把它改小
    BOM = chr(0xfeff)
    try:
        def node(lines, pat, name="m", kind="method", lang="java", path="x/A.java", span=None):
            """pattern 匹配到的那一行当节点首行；span 是节点占几行（不给就到第一个以 } 结尾的行）。"""
            n = N()
            n.id, n.kind, n.name, n.qn, n.path, n.lang, n.sig, n.doc, n.deco = "t:" + name, kind, name, "C::" + name, path, lang, "", "", []
            n.start = next(i for i, l in enumerate(lines) if re.search(pat, l)) + 1
            n.end = n.start + span - 1 if span else next((i + 1 for i in range(n.start - 1, len(lines)) if lines[i].rstrip().endswith("}")), len(lines))
            return n

        def put(path, lines, bom=False):
            p = TMP / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(((BOM if bom else "") + "\n".join(lines) + "\n").encode("utf-8"))

        def index(edges, nodes, calls=()):
            """手搭索引库：edges 是 edges 表的建表语句（有哪几列），calls [(源, 目标, metadata)]。"""
            conn = sqlite3.connect(":memory:")
            conn.executescript(
                "create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text, start_line integer, "
                "end_line integer, signature text, docstring text, decorators text); " + edges +
                "create table files (path text, language text, generated integer); "
                "create table unresolved_refs (from_node_id text, reference_name text, reference_kind text); "
                "create table project_metadata (key text, value text)")
            for row in nodes:
                conn.execute("insert into nodes values (?, ?, ?, ?, ?, ?, ?, ?, '', '', '[]')", row)
            for s_, t_, meta in calls:
                conn.execute("insert into edges values (?, ?, 'calls', ?)", (s_, t_, meta))
            return Graph(conn, TMP)

        # ---- 老版本的索引：edges 表没有 metadata 列（最后一列是 line，占个位）
        OLD, NEW = ("create table edges (source text, target text, kind text, line integer); ",
                    "create table edges (source text, target text, kind text, metadata text); ")
        svc = [("c:A", "class", "A", "A", "svc/A.java", "java", 2, 2), ("m:a-f", "method", "go", "A::go", "svc/A.java", "java", 2, 2),
               ("m:b-f", "method", "run", "B::run", "svc/B.java", "java", 2, 2)]
        g = index(OLD, svc, [("m:a-f", "m:b-f", 1)])
        ok("m:b-f" in g.calls.get("m:a-f", ()) and not g.calls_weak,
           "codegraph: 老版本索引（edges 表没有 metadata 列）的调用边照旧「讲得通就信」——不至于整个仓库的调用链都空、退出码还是 0")
        g = index(NEW, svc, [("m:a-f", "m:b-f", '{"confidence": 0.4}')])
        ok("m:b-f" in g.calls_weak.get("m:a-f", ()) and not g.calls,
           "对照：索引里有 metadata 列、置信度不到 STRONG 的边照旧归 calls_weak")

        # ---- enclosing 的兜底：问的行落在读进来的那一段之外（文件超过读入上限）
        big = ["import os"] + ["# pad %d" % i for i in range(60)] + ["def later():", "    pass"]
        put("a.py", big)
        cg.READ_CAP = 40
        g = index(NEW, [("m:later", "function", "later", "later", "a.py", "python", 62, 63)])
        got = g.enclosing("a.py", 61, FUNC_KINDS)
        ok(got is None, "codegraph.enclosing: 文件超过读入上限、问的行落在读进来的那一段之外时不猜——不把下方不相干的函数认成这一行的（%s）"
           % (got.name if got else None))
        got = g.enclosing("a.py", 62, FUNC_KINDS)
        ok(got is not None and got.name == "later", "对照：索引里的节点照旧按行范围找得到")
        cg.READ_CAP = cap

        # ---- 第 1 行带 BOM
        B1 = [BOM + '@Tag(name = "管理后台")', "public class Ctl {", "}"]
        B4 = [BOM + "/** 说明 */", "public class D {", "}"]
        put("x/B.java", B1, bom=True)
        put("x/D.java", B4, bom=True)
        cls = node(B1, r"public class Ctl", kind="class", name="Ctl", path="x/B.java", span=2)
        doc = scan.node_doc(TMP, node(B4, r"public class D", kind="class", name="D", path="x/D.java", span=2))
        ok(scan.decl_top(B1, cls, "java") == 0 and scan.annot_block(B1, cls, "java") == ['@Tag(name = "管理后台")']
           and scan.tag_of(TMP, cls) == "管理后台" and doc == "说明",
           "java: 第 1 行带 BOM 不挡声明块——类上的 @Tag、类上方的说明注释照样认得出（声明块顶行 %s、注解 %s、分组 %s、说明 %s）"
           % (scan.decl_top(B1, cls, "java"), scan.annot_block(B1, cls, "java"), scan.tag_of(TMP, cls), doc))
        B2 = [BOM + "@Service", "public class S {", "}"]
        ok(scan.annot_block(B2, node(B2, r"public class S", kind="class", name="S", span=2), "java") == ["@Service"],
           "java: 第 1 行是带 BOM 的光杆注解（没有参数表）也是注解行")
        B3 = [BOM + "// 版权", "@X", "public void x() {", "}"]
        ok(scan.decl_top(B3, node(B3, r"public void x", name="x"), "java") == 1, "对照：带 BOM 的第 1 行是注释，仍是声明块的边界")

        # ---- 文本块的收尾行前面还带着正文
        TB = ['@Operation(summary = """', '获得用户信息 trailing """)', '@GetMapping("/x")', "void x();"]
        m = node(TB, r"void x", name="x", span=1)
        ok(scan.decl_top(TB, m, "java") == 0 and scan.annotation_doc(TB, m, "java") == "获得用户信息 trailing",
           "java: 文本块的收尾行前面还带着正文（三个双引号不是在行首）——单独看这一行像个没闭合的串，并进上面的注解一起认（顶行 %s、说明 %s）"
           % (scan.decl_top(TB, m, "java"), scan.annotation_doc(TB, m, "java")))

        # ---- 向上回扫不设行数上限，跳过文本块也不占额度
        RUN = ["class C {", '    @Tag(name = "g")'] + ['    @Parameter(name = "p%d")' % i for i in range(68)] + ["    void x();", "}"]
        TQ = ['@Tag(name = "g")', '    @Query("""'] + ["    SELECT %d" % i for i in range(100)] + ['    """)', "    List<Row> all();"]
        a = scan.decl_top(RUN, node(RUN, r"void x", name="x", span=1), "java")
        b = scan.decl_top(TQ, node(TQ, r"List<Row> all", name="all", span=1), "java")
        ok(a == 1 and b == 0, "java: 从声明行往上收注解不设行数上限，跳过文本块也不占额度——68 行连写上面的 @Tag、百行文本块上面的 @Tag 都还在块里（顶行 %s、%s）" % (a, b))

        # ---- .nvue 也是前端文件
        NV = ("<template>\n  <view />\n</template>\n<script>\nimport req from '@/utils/req'\nexport default {\n"
              "  methods: { load() { request({ url: '/x' }) } }\n}\n</script>\n")
        with _cached({"m/N.nvue": NV}):
            facts = dict(role_facts(".", "m", ["m/N.nvue"], "m/N.nvue", _FakeGraph([]), {}))
        ok(facts.get("导入来源") == ["@/utils/req 1"] and facts.get("调用的封装") == ["request 1"],
           "角色事实：.nvue 页面也数导入来源 / 调用的封装——与同目录的 .vue 一样（%s / %s）" % (facts.get("导入来源"), facts.get("调用的封装")))

        # ---- 注解串里的 where：声明头只取代码
        def sup(text): return type_decls(text.split("\n"))[0]["supers"]
        ok(sup('@Query("select * from t where x = 1") class Repo : Base() {') == ["Base"]
           and sup('@Table(name = "where")\npublic class A implements B {') == ["B"]
           and sup("class Box<T>(val v: T) where T : Base {") == [] and sup("public class A extends Base implements Iface {") == ["Base", "Iface"],
           "roles: 声明头只取代码——注解串里的 where 不再把 extends / implements 切没；真的 where 子句照旧不算继承")

        # ---- record / object 的类体花括号：头部行上注解里也有一个 {
        body, _, _, _, _, _, _ = _reg(
            "package x;\nrecord Rec(@Format({1, 2}) int f) {\n    public int doubled() { return f * 2; }\n}\n",
            "x/A.java", "java", [("method", "doubled", r"int doubled", r"int doubled")], {"x/A.java::Rec": ["- 全类说明"]})
        ok(body.count("[补注]（x/A.java::Rec）") == 2,
           "补注：record 头部行上的注解里有花括号时，类体按顶层那个 { 算——record 里的方法也吃得到写在类上的补注（%d 处）" % body.count("[补注]（x/A.java::Rec）"))

        # ---- 文档与实现一致
        row = next((l for l in (KW_HOME / "references" / "template.md").read_text(encoding="utf-8").split("\n") if l.lstrip().startswith("| `entry_kind`")), "")
        dev = (KW_HOME / "DEVELOPERS.md").read_text(encoding="utf-8")
        ok("`page_file`" in row and "`\\$Dto` 匹配内部类 `Foo$Dto`" in dev and "`Dto\\$` 匹配内部类" not in dev,
           "文档：template.md 的 entry_kind 一行写着引擎生成的 page_file；DEVELOPERS.md 的 suffix 例子里，能匹配内部类 Foo$Dto 的是 `\\$Dto`")
        d = {"name": "Foo$Dto", "kind": "class", "anns": [], "ann_at": {}, "supers": [], "line": 1, "public": True}
        ok(_fits({"match": [["suffix", ["\\$Dto"]]]}, "x/A.java", d, ()) and not _fits({"match": [["suffix", ["Dto\\$"]]]}, "x/A.java", d, ()),
           "对照：suffix 以它结尾——`\\$Dto` 匹配内部类 Foo$Dto，`Dto\\$` 匹配的是以字面量 Dto$ 结尾的名字")

        # ---- 从文件中间读起时，起点行开头的 / 是除号（旧引擎没有 lex 的 mid 参数，会抛 TypeError：放在最后）
        L = ["const r = a", "  / scale(x) / 2;"]
        brackets = "".join(c for _, _, c in scan.code_chars(L, 1, 1, "ts") if c in "()")
        win = [t[:2] for t in scan._window(L, 1, 2, "ts")[0][0]]
        ok(brackets == "()" and ("p", "(") in win and ("p", ")") in win and ("s", "/ scale(x) /") not in scan.lex(L[1], "ts", mid=True),
           "词法：从文件中间读起时（节点行、回扫的窗口、单独一行），起点行开头的 / 是除号——不再当正则字面量吞掉同一行后面的括号（%s / %s）"
           % (brackets, win))
        ok("".join(c for _, _, c in scan.code_chars(["/ re(x) /.test(s)", "a = 1"], 0, 0, "ts") if c in "()") == "()",
           "对照：文件开头的 / 仍是正则字面量（正则里的 (x) 不算括号，后面的 .test(s) 算）")
    finally:
        cg.READ_CAP = cap
        shutil.rmtree(str(TMP), ignore_errors=True)
        LINE_CACHE.clear()


def _t_rereview3_fix(ok):
    """2026-12-03 晚第三次 max 复审回修的 6 条：注解处理器生成成员的判定只对 Java / Kotlin、老索引里的 heuristic 分派边、
    单行模板串、.vue 里不在行首的 <script> 与自闭合的 <script/>、补注兜底里距离相同的两个类体。"""
    import sqlite3
    from .codegraph import Graph
    from .roles import _js_code, role_facts
    from .skeleton import _note_of
    TMP = Path(tempfile.mkdtemp(prefix="kw-selftest-rereview3-"))
    try:
        # ---- 注解处理器生成的成员：只对 Java / Kotlin 判（Java 的 Lombok 成员照旧不登记，见 _t_decl 与 _t_roles_fix）
        text, _, _, _, generated, _, _ = _reg(
            "const double = x => x * 2;\nexport default double;\n", "d/math.ts", "ts", [("function", "double", r"const double", r"const double")])
        ok(generated == 0 and "const $METHOD_NAME$ = x => $END$;" in text,
           "ts: 单行又没有括号的函数节点（`const f = x => x * 2`）是真声明——不再当成注解处理器生成的成员丢掉（生成 %d 个）" % generated)
        getter = _node("m/G.js", "function", "double", 1, 1, "(x): number")
        with _cached({"m/G.js": "const double = x => x * 2;\n"}):
            lf = dict(role_facts(".", "m", ["m/G.js"], "m/G.js", _FakeGraph([getter]), {getter.id: ["Memoize"]}))
        ok(lf["函数注解"] == ["@Memoize 1"] and lf["返回类型"] == ["number 1"],
           "roles: 没有括号的单行函数进共识——函数注解、返回类型都数它（%s / %s）" % (lf["函数注解"], lf["返回类型"]))

        # ---- 老版本的索引只有 provenance 列、没有 metadata 列：heuristic 的分派边照样信
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            "create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text, start_line integer, "
            "end_line integer, signature text, docstring text, decorators text); "
            "create table edges (source text, target text, kind text, provenance text); "
            "create table files (path text, language text, generated integer); "
            "create table unresolved_refs (from_node_id text, reference_name text, reference_kind text); "
            "create table project_metadata (key text, value text)")
        for row in [("m:go", "method", "go", "A::go", "svc/A.java", "java", 1, 1),
                    ("m:run", "method", "run", "B::run", "lib/B.java", "java", 1, 1),
                    ("m:other", "method", "other", "C::other", "lib/C.java", "java", 1, 1)]:
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, ?, ?, ?, '', '', '[]')", row)
        for s_, t_, prov in [("m:go", "m:run", "heuristic"), ("m:go", "m:other", None)]:
            conn.execute("insert into edges values (?, ?, 'calls', ?)", (s_, t_, prov))
        (TMP / "svc").mkdir()
        (TMP / "svc" / "A.java").write_text("class A implements I {\n}\n", encoding="utf-8")     # 调用方读得到、又没提到实现类
        g = Graph(conn, TMP)
        ok(g.calls.get("m:go") == {"m:run"} and g.calls_weak.get("m:go") == {"m:other"},
           "codegraph: 索引只有 provenance 列、没有 metadata 列时，heuristic 的分派边照样信——接口到实现，调用方文件里不会出现实现类的名字，"
           "按「讲得通」判必被拒；普通边照旧讲得通就信（可信 %s / 弱 %s）" % (sorted(g.calls.get("m:go", ())), sorted(g.calls_weak.get("m:go", ()))))

        # ---- 单行模板串：正文不是代码
        tpl = '`usage: import fake from "fake-lib"`'
        js = ["import real from 'real-lib'", "const doc = " + tpl + ";", "call('/x // y')"]
        got = _js_code(js)
        ok(len(got) == 3 and got[0] == js[0] and got[1] == "const doc = " + " " * len(tpl) + ";" and got[2] == js[2],
           "角色事实：单行模板串也不算代码——正文整个抹掉，行数不变，引号字符串照旧留着（%r）" % got[1])
        with _cached({"m/D.ts": "\n".join(js) + "\n"}):
            lf = dict(role_facts(".", "m", ["m/D.ts"], "m/D.ts", _FakeGraph([]), {}))
        ok(lf["导入来源"] == ["real-lib 1"], "角色事实：模板串里写的 `import fake from \"fake-lib\"` 不进「导入来源」（%s）" % lf["导入来源"])

        # ---- .vue：模板注释里举例写的 <script>、自闭合的 <script src="…"/>
        V = ["<template>", "<!-- 举例：<script>evil()</script> -->", "  <p>{{ from 'tpl-lib' }}</p>", "</template>",
             "<script>", "import real from 'real-lib'", "export default { methods: { load() { request({}) } } }", "</script>"]
        code = _js_code(V, "vue")
        ok(code == [""] * 5 + V[5:7] + [""],
           "角色事实：.vue 的 <script> 开标签只认独占一行的——模板注释里举例写的 <script> 不开脚本块（第 2 行 %r）" % code[1])
        V = ["<template>", "  <p>x</p>", "</template>", '<script src="./comp.js"/>', "<style>.a { content: 'x' }</style>"]
        ok(_js_code(V, "vue") == [""] * 5, "角色事实：.vue 里自闭合的 <script src=\"…\"/> 没有脚本体——后面的 <style> 不当脚本数")

        # ---- .vue 按块认脚本：<script> 不在行首、压成一行的、多行注释里整段举例的
        V = ["<template>", "  <p>{{ from 'tpl-lib' }}</p>", "</template><script>", "import real from 'real-lib'", "</script>"]
        ok(_js_code(V, "vue") == ["", "", "", "import real from 'real-lib'", ""],
           "角色事实：.vue 的 </template> 与 <script> 连着写也认得出脚本块（第 4 行 %r）" % _js_code(V, "vue")[3])
        V = ["<template><p>{{ from 'tpl-lib' }}</p></template><script>import real from 'real-lib'</script>"
             "<style>.a { content: 'x' }</style>"]
        ok(_js_code(V, "vue") == ["import real from 'real-lib'"], "角色事实：压成一行的 .vue 按块认——只留脚本，模板、样式都不算")
        V = ["<!-- 用法：", "<template>", "  <ace-editor />", "</template>", "<script>", "import AceEditor from '@/components/AceEditor'",
             "export default { components: { AceEditor } }", "-->", "<template>", "  <template #title>t</template>", "  <p>x</p>",
             "</template>", "<script>", "import real from 'real-lib'", "</script>"]
        code = _js_code(V, "vue")
        ok(code == [""] * 13 + ["import real from 'real-lib'", ""],
           "角色事实：.vue 的多行注释里整段举例（顶格的 <script> 也在里面）不开脚本块；模板里单行的 <template #slot> 不带偏嵌套数（留下的 %s）"
           % [c for c in code if c.strip()])
        with _cached({"m/Ace.vue": "\n".join(V) + "\n"}):
            lf = dict(role_facts(".", "m", ["m/Ace.vue"], "m/Ace.vue", _FakeGraph([]), {}))
        ok(lf["导入来源"] == ["real-lib 1"],
           "角色事实：注释里举例的 `import AceEditor from '@/components/AceEditor'` 不进「导入来源」（%s）" % lf["导入来源"])
        V = ["<template>", "  <div :tip=\"'<template>'\" />", "  <p>use <script> tags</p>", "</template>",
             "<script>", "import real from 'real-lib'", "</script>"]
        ok(_js_code(V, "vue") == [""] * 5 + ["import real from 'real-lib'", ""],
           "对照：.vue 模板属性值里的 <template> 把嵌套数带偏、模板正文里行中间写着 <script>——顶格的块级 <script> 照样认得出")

        # ---- .vue 开标签的属性值里带 >（Vue 3.3 的 generic）：脚本从真正的 > 之后算
        V = ['<script setup lang="ts" generic="T extends Record<string, any>">', "import real from 'real-lib'",
             "export default defineComponent({})", "</script>"]
        ok(_js_code(V, "vue") == ["", "import real from 'real-lib'", "export default defineComponent({})", ""],
           "角色事实：.vue 的 <script> 开标签属性值里带 >（generic=\"T extends Record<string, any>\"）——脚本从真正的 > 之后算，"
           "引号里的 > 后面那一截不当脚本（第 1 行 %r）" % _js_code(V, "vue")[0])
        V = ['<script data-x="a>b" />', "<style>.a { content: 'x' }</style>"]
        ok(_js_code(V, "vue") == ["", ""],
           "角色事实：开标签属性值里带 > 的自闭合 <script … /> 照旧没有脚本体——后面的 <style> 不当脚本数")

        # ---- 补注的兜底：两个 record / object 的范围距离相同（修复前距离相同就去比节点对象，抛 TypeError）
        r1, r2 = _node("x/A.java", "record", "R1", 5, 5), _node("x/A.java", "record", "R2", 7, 7)
        m = _node("x/A.java", "method", "m", 8, 8, "void m()")
        try:
            got = _note_of(m, {"x/A.java::R1": ["- 说明"]}, _FakeGraph([r1, r2, m]), [(r1, 10), (r2, 12)])
        except TypeError as e:
            got = "TypeError: %s" % e
        ok(got == ("x/A.java::R1", ["- 说明"]),
           "补注：所在的 record / object 有两个范围距离相同（花括号不配平）时只比距离——不崩，取先遇到的那个（%s）" % (got,))
    finally:
        shutil.rmtree(str(TMP), ignore_errors=True)
        LINE_CACHE.clear()


def _t_rereview4_fix(ok):
    """2026-12-04 第四次 max 复审回修：注解数组的收尾行、两侧各两个线字符的分隔线、NOTES.md 漏了空行的节头（往后再看一行）、
    没有体的类型声明、stale 输出里的非 UTF-8 文件名、JS 正则跨行、.vue 的顶格、含汉字的名字、_source 的截断刀口、code_chars 的分段，
    以及拿 HEAD 对拍多出来的两个（`**/` 收尾多一个星、包在 useCallback(…) 里的箭头函数丢了说明）。"""
    from . import codegraph as cg, roles, scan
    from .codegraph import Graph
    from .roles import _js_code, type_decls
    from .util import read_text
    TMP = Path(tempfile.mkdtemp(prefix="kw-selftest-rereview4-"))
    cap, cg.READ_CAP = cg.READ_CAP, None          # 出块时还原：下面的用例会把它改小
    try:
        def node(lines, pat, name="m", kind="method", lang="java", path="x/A.java", span=None):
            """pattern 匹配到的那一行当节点首行；span 是节点占几行（不给就到第一个以 } 结尾的行）。"""
            n = N()
            n.id, n.kind, n.name, n.qn, n.path, n.lang, n.sig, n.doc, n.deco = "t:" + name, kind, name, "C::" + name, path, lang, "", "", []
            n.start = next(i for i, l in enumerate(lines) if re.search(pat, l)) + 1
            n.end = n.start + span - 1 if span else next((i + 1 for i in range(n.start - 1, len(lines)) if lines[i].rstrip().endswith("}")), len(lines))
            return n

        def put(path, lines):
            p = TMP / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # ---- 注解数组的最后一个元素与收尾的 }) 同行
        ARR = ["class C {", '    @Operation(summary = "导出用户", parameters = {', '        @Parameter(name = "page"),',
               '        @Parameter(name = "size")})', "    public void exportUsers() {", "    }", "}"]
        m = node(ARR, r"public void exportUsers", name="exportUsers")
        ok(scan.decl_top(ARR, m, "java") == 1 and scan.annot_block(ARR, m, "java") == [l.strip() for l in ARR[1:4]]
           and scan.annotation_doc(ARR, m, "java") == "导出用户",
           "java: 注解数组的最后一个元素与收尾的 }) 同行（`@Parameter(name = \"size\")})`）——节点从声明行起，注解块照样收全"
           "（顶行 %s、注解 %s、说明 %r）" % (scan.decl_top(ARR, m, "java"), scan.annot_block(ARR, m, "java"), scan.annotation_doc(ARR, m, "java")))

        # ---- 两侧各两个线字符的分隔线
        D = ["class C {", "    // ── 初始化 ──", '    @Operation(summary = "初始化缓存")', "    public void init() {", "    }", "}"]
        put("x/D.java", D)
        ok(scan.node_doc(TMP, node(D, r"@Operation", name="init", path="x/D.java")) == "初始化缓存"
           and scan._is_divider("── 小标题 ──") and scan._is_divider("-- Users --") and scan._is_divider("== 配置 =="),
           "说明：两侧各两个线字符的分隔线（`// ── 初始化 ──`）不算说明——接着往下取到 @Operation 的 summary（%r）"
           % scan.node_doc(TMP, node(D, r"@Operation", name="init", path="x/D.java")))
        M = ["class S {", "    // ── OTP ──", "    /** 设定 OTP 验证码（默认 123456） */", "    setOtpCode(code: string): void;", "}"]
        put("x/M.ts", M)
        m = node(M, r"setOtpCode", kind="method", lang="ts", path="x/M.ts", span=1)
        m.doc = "── OTP ──\n设定 OTP 验证码（默认 123456）"
        ok(scan.node_doc(TMP, m) == "设定 OTP 验证码（默认 123456）",
           "说明：索引把分隔线连同 JSDoc 一起收成了 docstring——分隔线不算说明，取声明上方的 JSDoc（%r）" % scan.node_doc(TMP, m))
        ok(not scan._is_divider("max_retries_exceeded_flag") and not scan._is_divider("TODO--fix later")
           and not scan._is_divider("INV-004 / FR-M03-004 E1"),
           "对照：散开的下划线、连成两段但总共只有两个线字符的、带单个减号的说明仍是说明")

        # ---- NOTES.md：别的二级标题前漏了空行
        na, nd = parse_notes("## 生效区\n### a/X.java::foo\n说明\n## 归档\n### a/Y.java::bar\n旧说明\n")
        ok(na == {"a/X.java::foo": ["说明"]} and not nd,
           "补注：别的二级标题前漏了空行、后面紧跟带 :: 的条目头——仍是节头，归档的补注不进生效区、标题行也不进上一条的正文（%s / %s）" % (na, nd))
        na, _ = parse_notes("## 生效区\n### a/X.java::foo\n说明\n## 归档\n\n### a/Y.java::bar\n旧说明\n")
        ok(na == {"a/X.java::foo": ["说明"]},
           "补注：漏了空行、隔一个空行才是条目头的别的二级标题——也是节头（%s）" % na)
        na, _ = parse_notes("## 生效区\n### a/X.java::foo\n- 说明\n## 粘进来的标题\n### 小节\n- 更多\n")
        ok(na == {"a/X.java::foo": ["- 说明", "## 粘进来的标题", "### 小节", "- 更多"]},
           "对照：粘进正文的 ## 标题后面是不带 :: 的 ### 小标题和正文——仍是正文，往后再看一行只认带 :: 的条目头（%s）" % na)

        # ---- 没有体的类型声明
        K = ["class Marker"] + ["// 说明 %d" % i for i in range(30)] + ["class Other : SomethingElse {", "}"]
        got = [(d["name"], d["supers"]) for d in type_decls(K)]
        ok(got == [("Marker", []), ("Other", ["SomethingElse"])],
           "kotlin: 没有体的类型声明（`class Marker`）等不到自己的收尾符——声明头到下一个顶格的类型声明为止，不把别的类的继承记到它头上（%s）" % got)
        ok(roles.head_end(K, 0) is None and roles.head_end(K, 31) == (31, 28),
           "kotlin: 没有体的声明没有类体范围（record / object 补注的兜底不乱认）；别的声明照旧")

        # ---- stale：openwiki/ 下有非 UTF-8 的文件名
        with _tmp() as d:
            claims, pages = d / "openwiki" / ".claims" / "x", d / "openwiki" / "x"
            claims.mkdir(parents=True)
            pages.mkdir(parents=True)
            body = stable_json({"claims": [{"id": "c", "evidence": [{"resource": "repo://src/A.java", "version": "weird"}]}]}).encode("utf-8")
            with open(os.fsencode(str(claims)) + b"/pa\xffge.json", "wb") as fh:
                fh.write(body)
            with open(os.fsencode(str(claims)) + b"/ba\xffd.json", "wb") as fh:
                fh.write(b"{not json")
            with open(os.fsencode(str(pages)) + b"/mi\xffss.md", "wb") as fh:
                fh.write(b"# page\n")
            lone = lambda s: any(0xDC80 <= ord(c) <= 0xDCFF for c in s)      # noqa: E731
            rc, buf = _run(["stale"], d)
            ok(rc == 1 and "pa�ge.md" in buf and "ba�d.md" in buf and "mi�ss.md" in buf and not lone(buf),
               "stale：openwiki/ 下的文件名不是 UTF-8（os.walk 给的名字带 lone surrogate）——没比对的证据、坏掉的 claims、缺 claims 的页、"
               "过期页表格都照常打印，不崩（%s）" % buf.strip().split("\n")[-1][:60])
            rc, buf = _run(["stale", "--json"], d)
            ok(rc == 1 and "pa�ge.md" in buf and not lone(buf), "stale --json：同样写得出去，lone surrogate 换成替换字符")

        # ---- JS 正则字面量在行尾以反斜杠收不了口
        RX = ["return /a\\", "if (x) { y } / z;"]
        ok("".join(c for _, _, c in scan.code_chars(RX, 0, 1, "ts") if c in "{}") == "{}"
           and not [t for k, t in scan.lex("\n".join(RX), "ts") if k == "s" and "\n" in t],
           "词法：JS 正则字面量在行尾以反斜杠收不了口——不算跨行的正则（JS 的正则不能跨行），第二行的花括号照常是代码")

        # ---- .vue：<template> 里缩进写的演示 <script>
        V = ["<template>", "  <pre>", "    <script>", "      import legacy from 'old-lib'", "      export const x = 1", "    </script>",
             "  </pre>", "</template>", "<script setup>", "import real from 'real-lib'", "</script>"]
        ok(_js_code(V, "vue") == [""] * 9 + ["import real from 'real-lib'", ""],
           "角色事实：.vue 的 <template> 里缩进写的演示 <script> 是模板正文——顶格只认第 0 列，不算脚本（%s）"
           % [l.strip() for l in _js_code(V, "vue") if l.strip()])

        # ---- 名字本身含汉字
        g = Graph.__new__(Graph)
        g._src, g._mentioned = {"a/A.java": "重新获取用户(); 调用getUser();"}, {}
        ok(not g._mentions("a/A.java", {"获取用户"}) and g._mentions("a/A.java", {"getUser"}),
           "codegraph._mentions: 名字本身含汉字时仍按整词比（获取用户 不在 重新获取用户 里）；ASCII 名字贴着汉字注释照样认得出")

        # ---- _source 的截断刀口
        (TMP / "big.js").write_text("x" * 20 + "中尾", encoding="utf-8")
        g = Graph.__new__(Graph)
        g.root, g._src = TMP, {}
        cg.READ_CAP = 21
        ok(g._source("big.js") == "x" * 20 and read_text(TMP / "big.js", cap=21) == "x" * 20,
           "codegraph._source: 读满上限时刀口落在多字节字符中间——与 read_text 同一个口径，整只丢掉末尾字符（%r / %r）"
           % (g._source("big.js")[-3:], read_text(TMP / "big.js", cap=21)[-3:]))
        cg.READ_CAP = cap

        # ---- code_chars 按段算
        calls, orig = [], scan._lex

        def spy(text, lang, i, prev, prev2, stop):
            out = orig(text, lang, i, prev, prev2, stop)
            calls.append((text.count("\n", 0, i), stop, text.count("\n", 0, out[1])))
            return out
        scan._lex = spy
        try:
            for l2, _, _ in scan.code_chars(["a = %d" % i for i in range(100)], 0, 99, "ts"):
                if l2 == 30:                      # 第 31 行的第一个字符之后停
                    break
        finally:
            scan._lex = orig
        ok(calls[-1][2] <= 40 and all(c[1] == 8 for c in calls),
           "code_chars：按 8 行一段算，消费方停在第 31 行时最多词法化到第 39 行（各段 (起点行, stop, 算到行) %s）" % calls)

        # ---- 拿 HEAD 对拍多出来的两个
        ok(scan.source_doc(["/** 处理已处理 / 已忽略的操作 **/", "handleProcessClick(row) {"], 1, "ts") == (True, "处理已处理 / 已忽略的操作")
           and scan.source_doc(["/** 匹配 * 的文件 */", "f() {"], 1, "ts") == (True, "匹配 * 的文件"),
           "说明：块注释以 **/ 收尾时星号一并去掉，说明结尾不带一个多余的 *；正文里的 * 照旧留着")
        W = ["export function P() {", "  /** 新建一轮执行 */", "  const startPlan = useCallback(", "    (planId: string) => {",
             "      void 1;", "    },", "  );", "  const noDoc = useCallback(", "    (id: string) => {", "      void 2;", "    },", "  );",
             "  // Esc 收起", "  useEffect(() => {", "    const onKey = (event: string) => {", "      void 3;", "    };", "  });", "}"]
        put("x/W.tsx", W)
        ok(scan.node_doc(TMP, node(W, r"\(planId", name="startPlan", lang="ts", path="x/W.tsx", span=3)) == "新建一轮执行"
           and scan.node_doc(TMP, node(W, r"\(id: string", name="noDoc", lang="ts", path="x/W.tsx", span=3)) == ""
           and scan.node_doc(TMP, node(W, r"\(event: string", name="onKey", lang="ts", path="x/W.tsx", span=3)) == "",
           "说明：包在 useCallback(…) 里的箭头函数，节点从回调那一行起——上一行的括号没配平，说明写在那个语句的上方也算它的；"
           "没有说明的不借用别的注释，useEffect 里回调的说明是那个 effect 的，不算它的")
    finally:
        cg.READ_CAP = cap
        shutil.rmtree(str(TMP), ignore_errors=True)
        LINE_CACHE.clear()


def _t_refresh_parts(ok):
    """refresh 的影响预演用到的零件：页迁移（moved_pages / chain_moves）、移除的入口去哪了（explain_gone）、登记表按路由引用入口
    与带文件名的写法（resolve_ref / stable_ref）、卡片入口索引页链接的自动改指（relink_pages）。手写的数据与临时目录，不依赖夹具仓。"""
    from types import SimpleNamespace
    P = "knowledge/entries/backend/svc/"

    def ent(kind, trigger, handler="Ctl::get", file="svc/Ctl.java", n=0, line=5):
        return {"id": "%s|%d" % (kind, n), "kind": kind, "trigger": trigger, "handler": handler, "file": file, "line": line}

    def grp(page, *es):
        return {"page": page, "entries": list(es)}

    old = [grp(P + "Old.md", ent("http_route", "GET /a", n=1), ent("http_route", "GET /b", "Ctl2::get", "svc/Ctl2.java", 2))]
    new = [grp(P + "New.md", ent("http_route", "GET /a", "Ctl9::get", "svc/Ctl9.java", 1),
               ent("http_route", "GET /b", "Ctl2::get", "svc/Ctl2.java", 2)), grp(P + "Same.md", ent("http_route", "GET /c", "Ctl::c", n=3))]
    mv = moved_pages(old, new)
    ok(mv == {P + "Old.md": P + "New.md"},
       "entries: 消失的索引页 → 入口挪去的页——同一条路由换了类来应答（GET /a）、处理函数没变只是归到别的页（GET /b）都认得出；"
       "还活着的页不算（%s）" % mv)
    split = moved_pages([grp(P + "S.md", ent("http_route", "GET /a"), ent("http_route", "GET /b", n=2))],
                        [grp(P + "N1.md", ent("http_route", "GET /a")), grp(P + "N2.md", ent("http_route", "GET /b", n=2))])
    ok(split == {}, "entries: 一页的入口散到了两页——说不出该指哪一页，不记迁移（%s）" % split)
    api = moved_pages([grp("knowledge/entries/backend/m-api/DeptApi.md", ent("http_route", '@GetMapping(PREFIX + "/get")', "DeptApi::get", n=1),
                           ent("http_route", '@GetMapping(PREFIX + "/list")', "DeptApi::getList", n=2))],
                      [grp("knowledge/entries/backend/m-server/DeptApiImpl.md",
                           ent("http_route", "GET /rpc/dept/get", "DeptApiImpl::get", n=1),
                           ent("http_route", "GET /rpc/dept/list", "DeptApiImpl::getList", n=2))])
    ok(api == {"knowledge/entries/backend/m-api/DeptApi.md": "knowledge/entries/backend/m-server/DeptApiImpl.md"},
       "entries: 契约接口的页挪到实现类的页（DeptApi → DeptApiImpl）——方法名都对得上就认，路由的写法变了也认（%s）" % api)
    near = moved_pages([grp("knowledge/entries/backend/m-api/DeptApi.md", ent("http_route", "x", "DeptApi::get", n=1),
                            ent("http_route", "y", "DeptApi::gone", n=2))],
                       [grp("knowledge/entries/backend/m-server/DeptApiImpl.md", ent("http_route", "GET /a", "DeptApiImpl::get", n=1))])
    ok(near == {}, "entries: 契约页里有一个方法在实现类页上找不到——不记迁移，免得把链接指到一个已经没有那条入口的页（%s）" % near)
    live = {P + "C.md", P + "D.md"}
    ch = chain_moves({P + "B.md": P + "C.md", P + "X.md": P + "gone.md"}, {P + "A.md": P + "B.md", P + "B.md": P + "C.md"}, live)
    ok(ch == {P + "A.md": P + "C.md", P + "B.md": P + "C.md"},
       "entries: 页迁移接得上——A→B 之后 B 又挪到 C，A 直接指到 C；目标页已经没了的旧记录丢掉，不会越积越多（%s）" % ch)

    with _tmp("kw-selftest-gone-") as d:
        (d / "svc").mkdir()
        (d / "svc/Ctl.java").write_text('package p;\n\n@RestController\npublic class Ctl {\n    @GetMapping("/still")\n'
                                        '    public void still() {\n    }\n}\n', encoding="utf-8")
        gone_old = [grp(P + "G.md",
                        ent("http_route", '@GetMapping("/moved")', "Ctl::moved", n=1),       # 还在：换了类
                        ent("http_route", '@GetMapping("/still")', "Ctl::still", n=2),       # 源码里还有映射注解：规则不再认
                        ent("http_route", '@PostMapping("/bye")', "Ctl::bye", n=3, line=40),  # 源码里没了
                        ent("page_file", "ui/views/Bye.vue", "", "ui/views/Bye.vue", 4),      # 文件型入口：文件没了
                        ent("page_file", "svc/Ctl.java", "", "svc/Ctl.java", 5))]             # 文件型入口：文件还在
        gone_new = [grp(P + "N.md", ent("http_route", '@GetMapping("/moved")', "Ctl2::moved", "svc/Ctl2.java", 9))]
        why = ["%s→%s" % (e["handler"] or e["file"], w) for e, w in explain_gone(d, None, gone_old, gone_new)]
        ok(why == ["Ctl::moved→还在，换了文件、类或页：Ctl2::moved（Ctl2.java）",
                   "Ctl::still→源码里这个位置还有入口的写法，只是入口规则不再认它",
                   "Ctl::bye→文件还在，但源码里这个入口的写法没找到——入口删掉了，或文件被 wiki.json 的 ignore_globs 忽略、不再索引",
                   "ui/views/Bye.vue→源码里没了（文件删掉了）",
                   "svc/Ctl.java→文件还在，只是不再当入口登记（多半是 wiki.json 的 extra_entries 去掉了，或登记规则变了）"],
           "entries: 移除的入口每条给一个解释——还在（换了类）、源码里还有写法只是规则不再认、文件删掉了与入口删掉了分开说"
           "（被忽略的文件也落在后一条，不再说成代码删了）；文件型入口看文件在不在（%s）" % why)
        node = N()
        node.name, node.kind = "still", "method"
        helper = SimpleNamespace(by_file={"svc/Ctl.java": [node]})
        why2 = [w for _, w in explain_gone(d, helper, gone_old, gone_new)]
        ok(why2[1] == "源码里这个处理函数还在，只是入口规则不再认它", "entries: 有索引时先看处理函数还在不在——在就是规则变了（%s）" % why2[1])

    groups = [{"module": "svc", "tier": "backend", "entries": [
        ent("http_route", "GET /a", "Ctl::get", "svc/Ctl.java", 1),
        ent("http_route", "GET /dup", "A::x", "svc/A.java", 2), ent("http_route", "GET /dup", "B::x", "svc/B.java", 3),
        ent("http_route", "POST /c", "Other::create", "svc/Other.java", 4),
        ent("page_file", "ui/views/X.vue", "", "ui/views/X.vue", 5)]}]
    index = entry_index(groups)
    hit = resolve_ref("GET /a", index)
    ok(len(hit) == 1 and hit[0][1]["id"] == "http_route|1" and by_route("GET /a", index) and not by_route("get", index),
       "cards: 登记表可以按路由引用入口（`GET /a`，照触发词的写法）——端点换了个类来应答时路由不变，登记表不用跟着改（%s）"
       % [e["id"] for _, e in hit])
    feats, probs = check_registry({"features": [{"id": "f", "title": "F", "entries": ["GET /a"]},
                                                {"id": "g", "title": "G", "entries": ["GET /dup"]}]}, groups, [])
    ok(not probs["unknown"] and not feats[0]["wrong"] and len(feats[0]["picked"]) == 1
       and probs["ambiguous"] == ["g → GET /dup"] and feats[1]["wrong"] == ["路由 GET /dup 在几个文件里各登记了一次，要写成「文件名::入口名」"],
       "cards: 同一条路由在几个文件里各登记了一次时按路由引用算有歧义，话术说「路由在几个文件里各登记了一次」；名字写法的话术不变（%s / %s）"
       % (probs["ambiguous"], feats[1]["wrong"]))
    ok(resolve_ref("ui/views/X.vue", index)[0][1]["id"] == "page_file|5"
       and stable_ref(groups[0]["entries"][0], index) == "Ctl.java::get" and stable_ref(groups[0]["entries"][4], index) == "ui/views/X.vue",
       "cards: stable_ref——带处理函数的一律带文件名，没有处理函数的写文件路径；文件路径的写法照旧认得")

    with _tmp("kw-selftest-relink-") as d:
        (d / "knowledge/entries/backend/svc").mkdir(parents=True)
        (d / "knowledge/entries/backend/svc/New.md").write_text("# New\n", encoding="utf-8")
        base = "knowledge/cards/backend"
        O, NW = "knowledge/entries/backend/svc/Old.md", "knowledge/entries/backend/svc/New.md"
        text = "\n".join([
            "> **入口索引页**：[Old](../../entries/backend/svc/Old.md)｜[看这个](../../entries/backend/svc/Old.md#入口清单)",
            "````", "[Old](../../entries/backend/svc/Old.md)", "````", "[Nope](../../entries/backend/svc/Nope.md)", ""])
        got, n = relink_pages(text, base, d, {O: NW})
        ok(n == 2 and "[New](../../entries/backend/svc/New.md)｜[看这个](../../entries/backend/svc/New.md#入口清单)" in got
           and got.count("Old.md") == 1 and "Nope.md" in got,
           "evidence: 入口索引页链接自动改指——对得到新页的改过去（文字等于旧页文件名的一起换、别的文字与锚点原样带走），"
           "围栏里的、对不上新页的不动（%s）" % got.replace("\n", " ⏎ "))
        cr, n2 = relink_pages(text.replace("\n", "\r"), base, d, {O: NW})
        ok(n2 == 2 and "\n" not in cr and cr.count("\r") == 5, "evidence: 只有 CR 的旧式行尾改完还是只有 CR（%r）" % cr[:60])
        ok(dead_page_links(text, base, d) == sorted({O, "knowledge/entries/backend/svc/Nope.md"}),
           "evidence: dead_page_links 与改指用同一个口径找入口索引页链接（围栏里的不算）")
        # 改指写出的链接也走 md_path 转义：档名（wiki.json 的 tiers[].id）里可以有空格、中文——裸写出去的链接引擎自己都解析不了
        (d / "knowledge/entries/backend/svc/新 页.md").write_text("# 新页\n", encoding="utf-8")
        got3, n3 = relink_pages(text, base, d, {O: "knowledge/entries/backend/svc/新 页.md"})
        ok(n3 == 2 and "[新 页](../../entries/backend/svc/%E6%96%B0%20%E9%A1%B5.md)" in got3,
           "evidence: 自动改指写出的相对链接百分号编码（与 index_page / pages 同一个口径）——空格不裸写（%s）"
           % [ln for ln in got3.split("\n") if "新" in ln])

    # ---- 触发词的回退只对路由类的入口种类：scheduled 的 cron 文本、event_listener 的「祖先名+方法名」会撞车——
    #      两条不同的入口共用一个触发词时，删掉的页不能被幸存者「继承」（cards --write 会照着假映射把卡改指过去）
    CRON = '@Scheduled(cron = "0 0 0 * * ?")'
    ok(moved_pages([grp(P + "OldJob.md", ent("scheduled", CRON, "OldJob::run", "job/OldJob.java", 1))],
                   [grp(P + "NewJob.md", ent("scheduled", CRON, "NewJob::run", "job/NewJob.java", 2))]) == {},
       "entries: 相同 cron 的两条定时入口——触发词不唯一，删掉的页不指到不相干的幸存页（%s）"
       % moved_pages([grp(P + "OldJob.md", ent("scheduled", CRON, "OldJob::run", "job/OldJob.java", 1))],
                     [grp(P + "NewJob.md", ent("scheduled", CRON, "NewJob::run", "job/NewJob.java", 2))]))
    ok(moved_pages([grp(P + "AListener.md", ent("event_listener", "TaskListener notify", "AListener::notify", "x/A.java", 1))],
                   [grp(P + "BListener.md", ent("event_listener", "TaskListener notify", "BListener::notify", "x/B.java", 2))]) == {},
       "entries: 同一监听接口的两个实现共用触发词（TaskListener notify）——不记迁移（%s）"
       % moved_pages([grp(P + "AListener.md", ent("event_listener", "TaskListener notify", "AListener::notify", "x/A.java", 1))],
                     [grp(P + "BListener.md", ent("event_listener", "TaskListener notify", "BListener::notify", "x/B.java", 2))]))
    fmv = moved_pages([grp(P + "F.md", ent("migration", "db/V1__x.sql", "", "db/V1__x.sql", 1))],
                      [grp(P + "G.md", ent("migration", "db/V1__x.sql", "", "db/V1__x.sql", 1))])
    ok(fmv == {P + "F.md": P + "G.md"},
       "entries: 没有处理函数的入口按文件本身对——文件还在、只是归到了别的页，照记迁移（%s）" % fmv)
    ok(moved_pages([grp(P + "F.md", ent("migration", "V1__x.sql", "", "a/V1__x.sql", 1))],
                   [grp(P + "G.md", ent("migration", "V1__x.sql", "", "b/V1__x.sql", 1))]) == {},
       "entries: 不同目录下的同名文件（文件型入口的触发词只是文件名，会撞车）——不算同一个入口，不记迁移（%s）"
       % moved_pages([grp(P + "F.md", ent("migration", "V1__x.sql", "", "a/V1__x.sql", 1))],
                     [grp(P + "G.md", ent("migration", "V1__x.sql", "", "b/V1__x.sql", 1))]))
    with _tmp("kw-selftest-clash-") as d:
        why = [w for _, w in explain_gone(d, None,
                                          [grp(P + "OldJob.md", ent("scheduled", CRON, "OldJob::run", "job/OldJob.java", 1))],
                                          [grp(P + "NewJob.md", ent("scheduled", CRON, "NewJob::run", "job/NewJob.java", 2))])]
        ok(why == ["源码里没了（文件删掉了）"],
           "entries: 删除审计不凭会撞车的触发词说「还在」——同 cron 的另一条入口不算这条的归宿（%s）" % why)

    # ---- refresh 的登记表影响：盘上的 entries.json 手改坏了当没有上一份（不拦 refresh，与 read_index 同一个口径）；
    #      停止门比问题集不比总数——等量交换（一条旧的认出来了、另一条新的断了）也要停下
    def sent(handler, file, n):
        return {"id": "http_route|%d" % n, "kind": "http_route", "trigger": "GET /x%d" % n, "title": "", "file": file,
                "line": 3, "end_line": 4, "handler": handler, "handler_id": "", "signature": "", "has_doc": False,
                "container": False, "source": "codegraph"}

    def sgrp(page, *es):
        return {"id": "java-spring|m|%s" % page, "stack": "java-spring", "module": "m", "group": "g", "group_name": "g",
                "title": "", "file": es[0]["file"], "entries": list(es), "files": [], "page": page}

    with _tmp("kw-selftest-impact-") as d:
        (d / ENTRIES_DIR).mkdir(parents=True)
        (d / CARDS_NAME).parent.mkdir(parents=True, exist_ok=True)
        (d / CARDS_NAME).write_text(json.dumps(
            {"features": [{"id": "f1", "title": "F1", "entries": ["gone"]},
                          {"id": "f2", "title": "F2", "entries": ["A.java::x"]}], "skip": {}, "tiers": []}), encoding="utf-8")
        new_groups = [sgrp("knowledge/entries/m/B.md", sent("B::gone", "m/B.java", 1))]
        (d / ENTRIES_NAME).write_text("not json", encoding="utf-8")
        lines, worse = registry_impact(d, new_groups, [], {})
        ok(isinstance(lines, list) and worse,
           "cards: 盘上的 entries.json 手改坏了——registry_impact 当没有上一份照常算，refresh 不被它拦住（%s / %s）" % (lines, worse))
        (d / ENTRIES_NAME).write_text(json.dumps(
            {"kw_version": "0.3.15", "index": "codegraph",
             "groups": [sgrp("knowledge/entries/m/A.md", sent("A::x", "m/A.java", 1))]}), encoding="utf-8")
        lines2, worse2 = registry_impact(d, new_groups, [], {})
        ok(worse2,
           "cards: refresh 的停止门比问题集不比总数——一条旧的认出来了、另一条新的断了（1↔1 等量交换）也要停（%s）" % lines2)

    _, unc = check_registry({"features": [], "skip": {}}, groups, [])
    ok(unc["uncovered"] == sorted(["Ctl.java::get", "A.java::x", "B.java::x", "Other.java::create", "ui/views/X.vue"]),
       "cards: 没归功能的入口建议写成 stable_ref（一律带文件名）——照抄进登记表，以后别处出现同名入口也不会写坏（%s）"
       % unc["uncovered"])
    pipe = index_page([("f", "T", ["a"], "knowledge/cards/mod|x/f.md")])
    ok("[mod\\|x/f.md](mod%7Cx/f.md)" in pipe,
       "cards: 索引页位置单元格的链接文字也转义竖线——卡目录名里的 | 不拆表格（%s）"
       % [ln for ln in pipe.split("\n") if "mod" in ln])

    # ---- 卡片索引不换掉手写的同名文件；标签建议池只收合规的；版本尾窗兜底；挪走索引页的提示说清只改功能卡
    with _tmp("kw-selftest-indexown-") as d:
        (d / "knowledge/cards").mkdir(parents=True)
        (d / "knowledge/cards/a.md").write_text(
            "---\nkind: feature_card\ncard: a\ntitle: A\ntags: [人事, 考勤]\n---\n正文\n", encoding="utf-8")
        (d / "knowledge/cards/b.md").write_text(
            "---\nkind: feature_card\ncard: b\ntitle: B\ntags: [非常非常非常长的超过三十个字符的标签字, 〈主题词〉]\n---\n正文\n",
            encoding="utf-8")
        ok(known_tags(d) == ["人事", "考勤"],
           "brief: 已有标签的建议池只收合规的——太长的、占位符的标签不荐给写卡的 agent（%s）" % known_tags(d))
        (d / INDEX_NAME).write_text("# 我手写的索引\n\n内容\n", encoding="utf-8")
        ok("不是引擎生成的卡片索引" in _err(write_index, d) and (d / INDEX_NAME).read_text(encoding="utf-8").startswith("# 我手写的"),
           "cards: 手写的 cards/index.md 不被静默换掉——报一句话让人先改名挪走（%s）" % _err(write_index, d))
    with _tmp("kw-selftest-version-") as d:
        moves = {"knowledge/entries/o%03d.md" % i: "knowledge/entries/n%03d.md" % i for i in range(120)}
        (d / "entries.json").write_text(json.dumps(
            {"groups": [], "index": "codegraph", "kw_version": "0.3.9", "page_moves": moves}, indent=2, sort_keys=True),
            encoding="utf-8")
        ok(written_by(d / "entries.json") == "0.3.9" and written_by(d / "没有.json") is None,
           "doctor: page_moves 攒多了把 kw_version 挤出 4KB 尾窗——兜底整读，版本比对不悄悄失效（%r）"
           % written_by(d / "entries.json"))
    with _tmp("kw-selftest-movedhint-") as d:
        (d / "knowledge/entries/backend").mkdir(parents=True)
        (d / "knowledge/cards/backend").mkdir(parents=True)
        (d / "openwiki").mkdir()
        (d / "knowledge/entries/backend/New.md").write_text("# New\n", encoding="utf-8")
        (d / "knowledge/cards/backend/f.md").write_text("[Old](../../entries/backend/Old.md)\n", encoding="utf-8")
        (d / "openwiki/o.md").write_text("[Old](../knowledge/entries/backend/Old.md)\n", encoding="utf-8")
        hs = {f["file"]: f["hint"] for f in check_links(
            d, ["knowledge", "openwiki"], moves={"knowledge/entries/backend/Old.md": "knowledge/entries/backend/New.md"})}
        ok(len(hs) == 2 and all("本页的要手改" in h for h in hs.values()),
           "doctor: 挪走的索引页——提示说清 cards --write 只自动改功能卡，本页（openwiki 叙事页这类）要手改（%s）" % hs)

    # ---- graph_staleness 与无 CodeGraph 索引时的 refresh --check（不依赖 codegraph 可执行文件）
    import hashlib as _hl
    import sqlite3 as _sq
    from .codegraph import graph_staleness, open_graph
    with _tmp("kw-selftest-gfresh-") as d:
        (d / "src").mkdir()
        a = d / "src/A.java"
        b = d / "src/B.java"
        a.write_text("class A {}\n", encoding="utf-8")
        b.write_text("class B {}\n", encoding="utf-8")
        db_dir = d / ".codegraph"
        db_dir.mkdir()
        conn = _sq.connect(str(db_dir / "codegraph.db"))
        conn.executescript("""
            CREATE TABLE nodes(id TEXT, kind TEXT, name TEXT, qualified_name TEXT, file_path TEXT,
                language TEXT, start_line INT, end_line INT, signature TEXT, docstring TEXT, decorators TEXT);
            CREATE TABLE edges(source TEXT, target TEXT, kind TEXT);
            CREATE TABLE files(path TEXT, content_hash TEXT, language TEXT, modified_at REAL, generated INT);
            CREATE TABLE unresolved_refs(from_node_id TEXT, reference_name TEXT, reference_kind TEXT);
            CREATE TABLE project_metadata(key TEXT, value TEXT);
        """)
        conn.execute("INSERT INTO project_metadata VALUES('index_state','complete')")
        conn.execute("INSERT INTO files VALUES(?,?,?,?,0)", (
            "src/A.java", _hl.sha256(a.read_bytes()).hexdigest(), "java", a.stat().st_mtime * 1000.0))
        conn.execute("INSERT INTO files VALUES(?,?,?,?,0)", (
            "src/Gone.java", "deadbeef", "java", 1.0))
        conn.commit()
        conn.close()
        g = open_graph(d)
        st0 = graph_staleness(d, g, ["src/A.java", "src/B.java"], {})
        ok(st0["gone"] == ["src/Gone.java"] and st0["modified"] == [] and st0["added"] == ["src/B.java"],
           "codegraph: graph_staleness 同时识别已删、未改（mtime 命中）与新增未索引源文件（%s）" % st0)
        a.write_text("class A { int x; }\n", encoding="utf-8")
        os.utime(str(a), (a.stat().st_atime, a.stat().st_mtime + 5))
        st1 = graph_staleness(d, g, ["src/A.java"], {})
        ok(st1["modified"] == ["src/A.java"] and st1["added"] == [],
           "codegraph: mtime 变动且内容哈希变化时检出 modified（%s）" % st1)
        g.conn.close()

    with _tmp("kw-selftest-noidx-") as d:
        run(["git", "-C", str(d), "init", "-q"])
        (d / "src").mkdir()
        (d / "src/A.java").write_text("public class A {}\n", encoding="utf-8")
        (d / "knowledge/entries").mkdir(parents=True)
        (d / CONFIG_NAME).write_text(json.dumps({
            "kw_version": KW_VERSION, "stacks": ["java-spring"], "modules": [{"path": "."}],
            "tiers": [], "roles": [], "ignore_globs": [],
        }), encoding="utf-8")
        (d / ENTRIES_NAME).write_text(json.dumps({"kw_version": KW_VERSION, "index": "regex", "groups": []}), encoding="utf-8")
        (d / CARDS_NAME).write_text(json.dumps({"tiers": [], "features": [], "skip": {}}), encoding="utf-8")
        rc, js = _run(["refresh", "--check", "--json"], d)
        dn = json.loads(js)
        ok(rc == 1 and "codegraph_missing" in dn["reasons"] and dn["codegraph"]["available"] is False and dn["ledger"] is None,
           "refresh --check: 有登记表但缺 CodeGraph 索引时不静默跳过台账退 0——退出码 1 并报 codegraph_missing（%s）" % dn["reasons"])

    # ---- resolve 的 report 一个词只整读一遍 entries.json：不逐功能重读重校验几 MB 的索引
    from . import resolve as _rz
    calls = []
    _orig_pm, _rz.page_moves = _rz.page_moves, (lambda root: calls.append(1) or {})
    try:
        feats2 = [{"id": "f%d" % i, "title": "T", "picked": [], "card": "knowledge/cards/f%d.md" % i, "wrong": []}
                  for i in (1, 2)]
        report(d, {}, "q", "feature", feats2, [], feats2, entry_index([]),
               {"unknown": [], "ambiguous": [], "dup": []}, {})
        ok(len(calls) == 1, "resolve: 一个词的 report 只整读一遍 entries.json 的 page_moves——不逐功能重读（%d 次）" % len(calls))
    finally:
        _rz.page_moves = _orig_pm

    from .stacks import _norm_members
    shaped = {"external_members": {"ExecutionListener": "notify"}}
    _norm_members(shaped, "stacks/x.json")
    empty = {"external_members": {}}
    _norm_members(empty, "stacks/x.json")       # 规则配了、成员还没点名：合法，先什么都不收
    bad = _err(_norm_members, {"external_members": {"ExecutionListener": 3}}, "stacks/x.json")
    ok(shaped["external_members"] == {"ExecutionListener": ["notify"]} and empty["external_members"] == {}
       and "external_members 每一项要是" in bad
       and "要是对象" in _err(_norm_members, {"external_members": ["notify"]}, "stacks/x.json"),
       "stacks: external_members 写成单个字符串也认、归成列表；空对象合法（先什么都不收）；别的形状读进来就报一句话（%s）" % bad)


def _t_ontology(ok):
    """本体（手写的数据，不依赖夹具仓与索引）：core.json 的形状、concept 绑定的校验、汇总，与 kw.py ontology。"""
    try:
        from . import ontology
    except ImportError:
        ontology = None
    yes = ontology is not None                 # 旧引擎没有这个模块：下面每条都红，不留「跳过」
    doc = ontology.load() if yes else {}
    ok(yes and len(doc["concepts"]) == 11 and len(doc["roles"]) == 10 and len(doc["relations"]) == 12
       and set(doc["provenance"]) == {"extracted", "inferred", "declared"} and len(doc["rules"]) == 6,
       "ontology: core.json 读得进来——11 类台账概念、10 类代码角色、12 种关系、3 种来源、6 种规则")
    from . import rules as rules_mod
    ok(yes and set(rules_mod.PARAMS) == set(doc["rules"]),
       "ontology: rules.PARAMS 与 core.json 的规则集合一一对应——加规则忘了登记参数在这里就红，不等到用户配参数时裸 KeyError")
    saved = rules_mod.PARAMS.pop("contract_unused") if yes else None
    try:
        msg = _err(rules_mod._rule_params, {"rules": {"contract_unused": {"nope": True}}}) if yes else "x"
    finally:
        if yes:
            rules_mod.PARAMS["contract_unused"] = saved
    ok("不认识参数" in msg,
       "ontology: 规则在 core.json 里但 PARAMS 没登记时，参数报错仍是一句话不裸 KeyError（%s）" % msg)
    ok(yes and all(set(ends) <= set(doc["concepts"]) for ends in doc["relations"].values()),
       "ontology: 每种关系的两端都是已声明的概念")
    ok(yes and set(doc["relations"]) == {"exposes", "provides", "consumes", "publishes", "subscribes", "reads", "writes",
                                         "uses_cache", "calls_external", "fetches", "belongs_to", "part_of"},
       "ontology: 12 种关系的名字写死在这里——台账、卡片盖戳与治理规则都按名字取，改名就是改协议")
    bad = ontology.shape_problems({"concepts": {"entry": {"channels": ["http"]}}, "roles": {"x": {}},
                                   "relations": {"a": ["entry", "nope"], "b": "entry"},
                                   "provenance": {"extracted": "x"}, "rules": ["a", "a"]}) if yes else []
    ok(yes and len(bad) == 4 and any("nope 没见过" in b for b in bad) and any("要写成 [起点概念" in b for b in bad)
       and any("三种来源" in b for b in bad) and any("不重复" in b for b in bad),
       "ontology: core.json 自己的形状坏了逐条点名——关系的终点没声明、关系不是两端、缺来源、规则种类重复（%s）" % bad)
    order, names = getattr(ontology, "REL_ORDER", ()), getattr(ontology, "REL_NAMES", {})
    ok(yes and set(order) == set(names) and set(order) <= set(doc["relations"]) and all(names[r] for r in order),
       "ontology: 关系的叫法与展示次序（REL_ORDER / REL_NAMES）一一对应，名字都在 core.json 的关系里——台账、brief、卡片提醒共用这一份")
    ok(ontology.shape_problems([]) == ["要是一个对象"] if yes else False, "ontology: 根不是对象")
    empty = ontology.shape_problems({}) if yes else ["x"]
    ok(yes and len(empty) == 6 and all(isinstance(b, str) and b for b in empty),
       "ontology: 空对象六个键各报一条、都是一句话，不裸崩（%s）" % empty)
    w = "stacks/x.json 的 roles 里角色 r"
    ok(yes and ontology.check(None, w, "roles") is None, "ontology: 没写 concept 合法——绑定是逐步补的")
    msg = _err(ontology.check, "nope", w, "roles") if yes else "x"
    ok("concept 要是本体里有的" in msg and "adapter_in" in msg, "ontology: concept 拼错报一句话，话里带着能选的（%s）" % msg)
    ok(yes and ontology.check_binding("system", None, w) == ("system", None),
       "ontology: 绑到 entry 之外的概念、不带通道是合法的（启动类绑 system）")
    ok("通道只给绑到 entry" in (_err(ontology.check_binding, "system", "http", w) if yes else "x"),
       "ontology: 带了通道却绑在 entry 之外，读进来就报")
    ok("channel 要是入口通道之一" in (_err(ontology.check_binding, "entry", "nope", w) if yes else "x"),
       "ontology: 通道名拼错报一句话，话里带着能选的")
    if yes:
        from .roles import _role
        base = {"id": "r", "stack": "s", "match": [{"suffix": "X$"}]}
        plain = _role(dict(base), "stacks/s.json")
        bound = _role(dict(base, concept="adapter_in"), "stacks/s.json")
        msg = _err(_role, dict(base, concept="nope"), "stacks/s.json")
    else:
        plain, bound, msg = {}, {}, "x"
    ok(plain == {"id": "r", "display": "r", "stack": "s", "match": [("suffix", ["X$"])]},
       "ontology: 没写 concept 的角色，角色对象里不多这个键——产物与从前一字不差（%s）" % plain)
    ok(bound.get("concept") == "adapter_in", "ontology: 角色的 concept 读进来后带着")
    ok("角色 r 的 concept 要是本体里有的" in msg, "ontology: 角色的 concept 拼错，读角色时报一句话（%s）" % msg)
    reg = load_registry() if yes else []
    js = next((st for st in reg if st["id"] == "java-spring"), None)
    by = {(e["kind"], e["source"]): (e.get("concept"), e.get("channel")) for e in (js["entries"] if js else [])}
    ok(by == {("http_route", "feign"): ("entry", "http"), ("http_route", "route"): ("entry", "http"),
              ("scheduled", "annot"): ("entry", "job"), ("event_listener", "annot"): ("entry", "msg"),
              ("app_main", "annot"): ("system", None), ("event_listener", "override"): ("entry", "msg"),
              ("grpc_method", "extends"): ("entry", "rpc")},
       "ontology: java-spring 的七条入口规则各绑到一类——Feign 契约与服务端路由都是 http 入口、定时 job、监听 msg、gRPC rpc、启动类是 system（%s）" % by)
    roles = {r["id"]: r.get("concept") for r in (js["roles"] if js else [])}
    ok(roles == {"controller": "adapter_in", "advice": "adapter_in", "grpc": "adapter_in", "service": "service",
                 "convert": "converter", "mapper": "persistence", "po": "data", "bo": "data", "vo": "data",
                 "dto": "data", "config": "config", "app_main": "bootstrap", "worker": "worker"},
       "ontology: java-spring 的十三个角色各绑到一类——接入口的是 adapter_in、Mapper 是 persistence、PO / BO / VO / DTO 都是 data（%s）" % roles)
    ok(len(reg) == 13 and all(e.get("concept") for st in reg for e in st.get("entries", [])),
       "ontology: 13 个栈登记表的每条入口规则都绑了 concept（%s 个栈）" % len(reg))
    ok(yes and ontology.entry_binding("http_route", reg) == {"concept": "entry", "channel": "http"}
       and ontology.entry_binding("page_file", reg) == {"concept": "entry", "channel": "ui"}
       and ontology.entry_binding("coap_resource", reg) is None
       and ontology.entry_binding("coap_resource", reg, {"extra_entries": [{"kind": "coap_resource", "concept": "entry", "channel": "http"}]})
       == {"concept": "entry", "channel": "http"},
       "ontology: entry_binding 依次看栈登记表、引擎自己生成的 page_file、wiki.json 点名的种类；哪里都没写给 None，不替人猜")
    got = ontology.bindings(reg, {}) if yes else {"stacks": [], "unbound": ["x"]}
    ok(yes and got["unbound"] == sorted(set(got["unbound"])) and "stacks/ts-vue.json 的角色 composable" in got["unbound"]
       and "stacks/python-fastapi.json 的角色 deps" in got["unbound"] and [s["id"] for s in got["stacks"]][-1] == "engine",
       "ontology: bindings 把没绑的逐个点名（排序去重），引擎自己生成的种类列在最后（%s 处）" % len(got["unbound"]))
    cfg = {"extra_entries": [{"kind": "coap_resource"}, {"kind": "coap_resource"}], "roles": [{"id": "feign-api"}]}
    got = ontology.bindings(reg[:1], cfg) if yes else {"stacks": [], "unbound": ["x"]}
    manual = next((s for s in got["stacks"] if s["id"] == "manual"), None) if yes else None
    ok(yes and got["unbound"] == ["wiki.json 的 extra_entries 里手工登记的种类 coap_resource", "wiki.json 的 roles 里角色 feign-api"]
       and manual is not None and len(manual["entries"]) == 2 and len(manual["roles"]) == 1,
       "ontology: wiki.json 里点名的入口种类与角色也在汇总里，同一种类点名两处只报一次（%s）" % got["unbound"])
    with _tmp() as box:
        def call(argv):
            # 旧引擎没有这个子命令：argparse 不认识就 sys.exit(2)，会把整个自检带走——接住，这一条红、后面的照跑
            try:
                return _streams(argv, box)
            except SystemExit as e:
                return getattr(e, "code", None), "", ""

        def run(argv):
            rc, out, err = call(argv)
            return rc, out + err
        rc, out, err = call(["ontology", "--all", "--json"])
        doc = json.loads(out) if rc == 0 and out.strip() else {}
        ok(rc == 0 and not err and doc.get("ontology", {}).get("version") == 1
           and any(s["id"] == "engine" for s in doc.get("stacks", []))
           and "stacks/ts-vue.json 的角色 composable" in doc.get("unbound", []) and len(doc.get("stacks", [])) == 14,
           "ontology: kw.py ontology --json 输得出一份 JSON：本体、各栈的绑定、没绑的清单（退出码 %s，%s 个栈，%s）" % (rc, len(doc.get("stacks", [])), err[:120]))
        rc2, out2, _ = call(["ontology", "--all", "--json"])
        ok(rc2 == 0 and out2 == out, "ontology: 同一输入跑两遍输出逐字相同")
        rc, text = run(["ontology"])
        ok(rc == 0 and "本体：ontology/core.json" in text and "绑定（全部技术栈）" in text
           and "java-spring · Java · Spring Boot" in text and "controller" in text and "→ adapter_in" in text and "没绑定的" in text,
           "ontology: 没有配置的仓库列全部技术栈，人读的报告带概念、绑定与没绑的清单（%s）" % text[:200])
        (box / "knowledge").mkdir()
        (box / CONFIG_NAME).write_text(json.dumps({"stacks": ["java-spring"], "modules": [{"path": ".", "stacks": ["java-spring"]}]}),
                                       encoding="utf-8")
        rc, text = run(["ontology"])
        ok(rc == 0 and "绑定（这个仓库认出的栈：java-spring" in text and "ts-vue · " not in text and "page_file" in text,
           "ontology: 有配置的仓库默认只列它认出的栈（引擎自己生成的种类照列），全部技术栈要加 --all（%s）" % text[:160])


def _t_ledger(ok):
    """依赖台账（手搭的最小索引库，不依赖夹具仓与 codegraph）：契约与契约方法、表绑定、数据访问调用、注解与调用上的事实、
    功能级的边与证据行、精度闸、切片摘要、ledger.md、配方校验、kw.py ledger。"""
    try:
        from . import ledger
        from .evidence import LEDGER_NONE_NOTE, SECTIONS
        from .scan import annot_args, split_top_args
        from .stacks import _norm_facts
    except ImportError:
        ledger = None
    yes = ledger is not None                 # 旧引擎没有这个模块：下面每条都红，不留「跳过」
    from . import util as _u
    from .codegraph import open_graph
    from .render import OPENWIKI_IGNORE
    BUILTIN_IGNORE, KW_VERSION, load_config = _u.BUILTIN_IGNORE, _u.KW_VERSION, _u.load_config
    LEDGER_NAME, LEDGER_MD = getattr(_u, "LEDGER_NAME", ""), getattr(_u, "LEDGER_MD", "")
    doc, g, ids = {}, None, {}
    LINE_CACHE.clear()
    src = {
        "svc/FooApplication.java": "package demo;\n\n@SpringBootApplication\npublic class FooApplication {\n"
                                   "    public static void main(String[] args) {\n    }\n}\n",
        "svc/FooController.java": "package demo;\n\n@RestController\npublic class FooController {\n    @Resource\n"
                                  "    private FooService fooService;\n\n    @GetMapping(\"/foo/{id}\")\n"
                                  "    public String get(Long id) {\n        return fooService.get(id);\n    }\n}\n",
        "svc/FooApi.java": "package demo;\n\n@FeignClient(name = \"foo-server\")\npublic interface FooApi {\n\n"
                           "    @GetMapping(\"/rpc-api/foo/get\")\n    String get(Long id);\n}\n",
        "svc/BarApi.java": "package demo;\n\n@FeignClient(name = \"bar-server\", url = \"http://bar.example.com\")\n"
                           "public interface BarApi {\n\n    @GetMapping(\"/bar/ping\")\n    String ping();\n\n"
                           "    @GetMapping(\"/bar/pong\")\n    String pong();\n\n    @GetMapping(\"/bar/pong2\")\n"
                           "    String pong(Long id);\n\n    @GetMapping(\"/bar/nobody\")\n    String nobody(String tag);\n\n"
                           "    default String nobody() {\n        return nobody(\"x\");\n    }\n\n"
                           "    @GetMapping(\"/bar/queue\")\n    String queue(String body);\n\n"
                           "    default String queue() {\n        return queue(\"x\");\n    }\n\n"
                           "    @GetMapping(\"/bar/dead\")\n    String dead();\n\n"
                           "    @GetMapping(\"/bar/ghost\")\n    String ghost();\n}\n",
        "svc/test/BarApiTest.java": "package demo;\n\nclass BarApiTest {\n\n    public void callsNobody() {\n"
                                    "        barApi.dead();\n    }\n}\n",
        "svc/FooApiImpl.java": "package demo;\n\n@RestController\npublic class FooApiImpl implements FooApi {\n\n"
                               "    @Override\n    public String get(Long id) {\n        return \"ok\";\n    }\n}\n",
        "svc/BarApiImpl.java": "package demo;\n\n@RestController\npublic class BarApiImpl implements BarApi {\n\n"
                               "    @Override\n    public String pong() {\n        return \"pong\";\n    }\n\n"
                               "    @Override\n    public String pong(Long id) {\n        return \"pong\";\n    }\n}\n",
        "svc/RedisKeyDefinitions.java": "package demo;\n\npublic interface RedisKeyDefinitions {\n\n    String CACHE_FOO = \"foo\";\n}\n",
        "svc/FooServiceImpl.java": "package demo;\n\nimport static svc.RedisKeyDefinitions.CACHE_FOO;\n\n@Service\n"
                                   "public class FooServiceImpl {\n    @Resource\n"
                                   "    private FooApi fooApi;\n    @Resource\n    private BarApi barApi;\n    @Resource\n"
                                   "    private FooMapper fooMapper;\n    @Resource\n    private StreamBridge streamBridge;\n"
                                   "    @Resource\n    private RestTemplate restTemplate;\n\n"
                                   "    public String get(Long id) {\n        fooApi.get(id);\n        barApi.ping();\n        barApi.queue();\n"
                                   "        barApi.nobody();\n        barApi.ghost();\n"
                                   "        fooMapper.insert(new FooDO());\n        fooMapper.selectById(id);\n"
                                   "        restTemplate.getForObject(\"/x\", String.class);\n        cached(id);\n"
                                   "        return \"x\";\n    }\n\n    @Cacheable(cacheNames = CACHE_FOO)\n"
                                   "    public String cached(Long id) {\n        return get(id);\n    }\n\n"
                                   "    @Scheduled(fixedDelay = 1000)\n    public void send(String msg) {\n"
                                   "        streamBridge.send(\"foo-topic\", msg);\n"
                                   "        streamBridge.send(TopicConstants.BAR, msg);\n    }\n}\n",
        "svc/FooService.java": "package demo;\n\npublic interface FooService {\n\n    String get(Long id);\n}\n",
        "svc/FooMapper.java": "package demo;\n\npublic interface FooMapper extends BaseMapperX<FooDO> {\n\n"
                              "    default FooDO selectX(Long id) {\n        return null;\n    }\n}\n",
        "svc/BaseMapperX.java": "package demo;\n\npublic interface BaseMapperX<T> {\n\n"
                               "    default int insertBatch(java.util.Collection<T> entities) {\n        return 0;\n    }\n}\n",
        "svc/OddMapper.java": "package demo;\n\npublic interface OddMapper<T> extends BaseMapperX<T> {\n}\n",
        "svc/FooDO.java": "package demo;\n\n@TableName(\"foo\")\npublic class FooDO {\n\n    private Long id;\n}\n",
        "svc/TopicConstants.java": "package demo;\n\npublic class TopicConstants {\n\n    public static final String BAR = \"bar-topic\";\n}\n",
        "svc/FooListener.java": "package demo;\n\n@Component\n@RocketMQMessageListener(topic = \"foo-topic\")\n"
                                "public class FooListener {\n\n    public void onMessage(String msg) {\n    }\n\n"
                                "    @RocketMQMessageListener(topic = TopicConstants.BAR)\n    public void onBar(String msg) {\n    }\n\n"
                                "    @RocketMQMessageListener(topic = topicProps.getName())\n    public void onDyn(String msg) {\n    }\n}\n"}
    A, C, P, B, I, S, N = ("svc/FooApplication.java", "svc/FooController.java", "svc/FooApi.java", "svc/BarApi.java",
                           "svc/FooApiImpl.java", "svc/FooServiceImpl.java", "svc/FooListener.java")
    T, BI = "svc/test/BarApiTest.java", "svc/BarApiImpl.java"

    def line(rel, needle):
        return next(k + 1 for k, l in enumerate(src[rel].split("\n")) if needle in l)

    def sp(rel, a, b=None):
        """从含 a 的那一行到它后面第一行含 b 的（b 是 None 就到文件最后一个非空行）→ (起, 止)，1 基。"""
        ls = src[rel].split("\n")
        i = next(k for k, l in enumerate(ls) if a in l)
        return i + 1, (next(k for k in range(i, len(ls)) if b in ls[k]) + 1 if b else max(k for k, l in enumerate(ls) if l.strip()) + 1)

    def mspan(rel, decl):
        """方法节点（索引把声明上方的注解算进节点）：含 decl 的那一行的上一行，到函数体的右花括号 → (起, 止)，1 基。"""
        ls = src[rel].split("\n")
        a = line(rel, decl) - 2
        return a + 1, next(k for k in range(a, len(ls)) if ls[k].strip() == "}") + 1

    if yes:
        d = Path(tempfile.mkdtemp(prefix="kw-selftest-ledger-"))
        for rel, text in src.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        conn = sqlite3.connect(":memory:")
        conn.executescript("""
            create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                                start_line integer, end_line integer, signature text, docstring text, decorators text);
            create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
            create table files (path text, language text, generated integer);
            create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
            create table project_metadata (key text, value text);
        """)
        ids = {}

        def add(key, kind, name, rel, span, qn="", sig=""):
            ids[key] = kind[0] + ":" + key
            conn.execute("insert into nodes values (?, ?, ?, ?, ?, 'java', ?, ?, ?, '', '[]')",
                         (ids[key], kind, name, qn, rel, span[0], span[1], sig))
        add("app", "class", "FooApplication", A, sp(A, "public class", None), qn="demo::FooApplication")
        add("main", "method", "main", A, sp(A, "public static void main", "}"))
        add("ctrl", "class", "FooController", C, sp(C, "public class", None))
        add("ctrl_f", "field", "fooService", C, sp(C, "private FooService fooService", "private FooService fooService"), sig="FooService fooService")
        add("ctrl_get", "method", "get", C, sp(C, "@GetMapping", "}"))
        add("api", "interface", "FooApi", P, sp(P, "@FeignClient", None))
        add("api_get", "method", "get", P, sp(P, "@GetMapping", "String get"), sig="String (Long id)")
        add("bar", "interface", "BarApi", B, sp(B, "@FeignClient", None))
        add("bar_ping", "method", "ping", B, sp(B, "@GetMapping(\"/bar/ping\")", "String ping"), sig="String ()")
        add("bar_pong", "method", "pong", B, sp(B, "@GetMapping(\"/bar/pong\")", "String pong"), sig="String ()")
        add("bar_pong2", "method", "pong", B, sp(B, "@GetMapping(\"/bar/pong2\")", "String pong"), sig="String (Long id)")
        add("bar_nobody", "method", "nobody", B, sp(B, "@GetMapping(\"/bar/nobody\")", "String nobody(String tag)"), sig="String (String tag)")
        add("bar_nobody_d", "method", "nobody", B, sp(B, "default String nobody()", "}"))
        add("bar_queue", "method", "queue", B, sp(B, "@GetMapping(\"/bar/queue\")", "String queue(String body)"), sig="String (String body)")
        add("bar_qd", "method", "queue", B, sp(B, "default String queue()", "}"))
        add("bar_dead", "method", "dead", B, sp(B, "@GetMapping(\"/bar/dead\")", "String dead"))
        add("bar_ghost", "method", "ghost", B, sp(B, "@GetMapping(\"/bar/ghost\")", "String ghost"))
        add("impl2", "class", "BarApiImpl", BI, sp(BI, "public class", None))
        add("b_pong", "method", "pong", BI, mspan(BI, "public String pong()"), sig="String ()")
        add("b_pong2", "method", "pong", BI, mspan(BI, "public String pong(Long id)"), sig="String (Long id)")
        add("t_call", "method", "callsNobody", T, sp(T, "public void callsNobody", "}"))
        add("impl", "class", "FooApiImpl", I, sp(I, "public class", None))
        add("impl_get", "method", "get", I, sp(I, "@Override", "}"))
        add("svc", "class", "FooServiceImpl", S, sp(S, "public class", None))
        add("svc_if", "interface", "FooService", "svc/FooService.java", sp("svc/FooService.java", "public interface", None))
        add("svc_i", "method", "get", "svc/FooService.java", sp("svc/FooService.java", "String get(Long id)", "String get(Long id)"), sig="String (Long id)")
        for key, decl in (("f_api", "private FooApi fooApi"), ("f_bar", "private BarApi barApi"),
                          ("f_map", "private FooMapper fooMapper"), ("f_sb", "private StreamBridge streamBridge"),
                          ("f_rest", "private RestTemplate restTemplate")):
            add(key, "field", decl.split()[-1], S, sp(S, decl, decl), sig=decl.replace("private ", ""))
        add("svc_get", "method", "get", S, sp(S, "public String get", "}"))
        add("svc_cached", "method", "cached", S, sp(S, "@Cacheable", "}"))
        add("svc_send", "method", "send", S, sp(S, "@Scheduled", "}"))
        add("mapper", "interface", "FooMapper", "svc/FooMapper.java", sp("svc/FooMapper.java", "public interface", None))
        add("mapper_x", "method", "selectX", "svc/FooMapper.java", sp("svc/FooMapper.java", "default FooDO selectX", "}"))
        add("base", "interface", "BaseMapperX", "svc/BaseMapperX.java", sp("svc/BaseMapperX.java", "public interface", None))
        add("odd", "interface", "OddMapper", "svc/OddMapper.java", sp("svc/OddMapper.java", "public interface", None))
        add("do", "class", "FooDO", "svc/FooDO.java", sp("svc/FooDO.java", "@TableName", None))
        add("do_id", "field", "id", "svc/FooDO.java", sp("svc/FooDO.java", "private Long id", "private Long id"), sig="Long id")
        add("listener", "class", "FooListener", N, sp(N, "@Component", None))
        add("on_msg", "method", "onMessage", N, sp(N, "public void onMessage", "}"))
        add("on_bar", "method", "onBar", N, sp(N, "@RocketMQMessageListener(topic = TopicConstants.BAR)", "}"))
        add("on_dyn", "method", "onDyn", N, sp(N, "@RocketMQMessageListener(topic = topicProps.getName())", "}"))
        sure = '{"confidence":0.9,"resolvedBy":"instance-method"}'
        for s, t, rel, needle in (("ctrl_get", "svc_i", C, "fooService.get(id)"), ("svc_i", "svc_get", "svc/FooService.java", "String get(Long id)"),
                                  ("svc_get", "api_get", S, "fooApi.get(id)"),
                                  ("svc_get", "bar_ping", S, "barApi.ping()"), ("svc_get", "svc_cached", S, "cached(id);"),
                                  ("svc_cached", "bar_pong", S, "return get(id);"), ("t_call", "bar_dead", T, "barApi.dead()"),
                                  ("svc_get", "bar_qd", S, "barApi.queue();"), ("bar_qd", "bar_queue", B, "return queue("),
                                  ("svc_get", "bar_nobody_d", S, "barApi.nobody();")):
            # 第 4 条是错边：不带接收者的同类调用被连到契约方法上（pong 没人真调）；第 5 条只在测试里调（dead 主代码里没人用）；
            # 后三条是契约接口的 default 重载：queue 连了接口内部的转调边（不带接收者的 queue("x") 是对的），nobody 没连
            # （索引实际的模样：外面调 nobody()，带路由的 nobody(String) 一条边都没有）；ghost() 在代码里有、索引里没有边
            conn.execute("insert into edges values (?, ?, 'calls', ?, ?, 1, NULL)", (ids[s], ids[t], sure, line(rel, needle)))
        conn.commit()
        (d / ".codegraph").mkdir()
        dst = sqlite3.connect(str(d / ".codegraph" / "codegraph.db"))
        conn.backup(dst)
        dst.close()
        conn.close()

        def ent(kind, source, rel, span, handler, hid, trigger):
            return {"id": "%s|%s|%s" % (kind, rel, handler), "kind": kind, "trigger": trigger, "title": "", "file": rel,
                    "line": span[0], "end_line": span[1], "handler": handler, "handler_id": hid, "signature": "",
                    "has_doc": False, "container": False, "source": source}

        def grp(rel, entries):
            return {"id": "g:" + rel, "stack": "java-spring", "module": "svc", "group": rel, "group_name": rel.rsplit("/", 1)[-1],
                    "title": "", "file": rel, "entries": entries, "files": [rel],
                    "page": "knowledge/entries/svc/%s.md" % rel.rsplit("/", 1)[-1][:-5]}

        groups = [
            grp(C, [ent("http_route", "codegraph:route", C, sp(C, "@GetMapping", "}"), "FooController::get", ids["ctrl_get"], "GET /foo/{id}")]),
            grp(I, [ent("http_route", "codegraph:feign", I, sp(I, "@Override", "}"), "FooApiImpl::get", ids["impl_get"], "GET /rpc-api/foo/get")]),
            # 入口索引按方法名记路由：两个 pong 拿到的是同一个（最后一个重载的）；这两条入口不归任何功能
            grp(BI, [ent("http_route", "codegraph:feign", BI, mspan(BI, "public String pong()"), "BarApiImpl::pong", ids["b_pong"],
                         "GET /bar/pong2"),
                     ent("http_route", "codegraph:feign", BI, mspan(BI, "public String pong(Long id)"), "BarApiImpl::pong", ids["b_pong2"],
                         "GET /bar/pong2")]),
            grp(S, [ent("scheduled", "codegraph:annot", S, sp(S, "@Scheduled", "}"), "FooServiceImpl::send", ids["svc_send"],
                        "@Scheduled(fixedDelay = 1000)")]),
            grp(N, [ent("event_listener", "codegraph:annot", N, sp(N, "public void onMessage", "}"), "FooListener::onMessage",
                        ids["on_msg"], "FooListener::onMessage"),
                    ent("event_listener", "codegraph:annot", N, sp(N, "@RocketMQMessageListener(topic = TopicConstants.BAR)", "}"),
                        "FooListener::onBar", ids["on_bar"], "FooListener::onBar"),
                    ent("event_listener", "codegraph:annot", N, sp(N, "@RocketMQMessageListener(topic = topicProps.getName())", "}"),
                        "FooListener::onDyn", ids["on_dyn"], "FooListener::onDyn")]),
            grp(A, [ent("app_main", "codegraph:annot", A, sp(A, "@SpringBootApplication", None), "demo::FooApplication",
                        ids["app"], "@SpringBootApplication")])]
        (d / "knowledge" / "entries").mkdir(parents=True)
        (d / "knowledge" / "wiki.json").write_text(json.dumps({"stacks": ["java-spring"], "ignore_globs": []}), encoding="utf-8")
        (d / "knowledge" / "entries" / "entries.json").write_text(json.dumps({"kw_version": KW_VERSION, "index": "codegraph", "groups": groups}),
                                                                  encoding="utf-8")
        (d / "knowledge" / "cards.json").write_text(json.dumps({"features": [
            {"id": "foo", "title": "Foo 功能", "entries": ["FooController.java::get", "FooApiImpl.java::get", "FooServiceImpl.java::send"]},
            {"id": "msg", "title": "Msg", "entries": ["FooListener.java::onMessage", "FooListener.java::onBar", "FooListener.java::onDyn"]}],
            "skip": {}}), encoding="utf-8")
        g = open_graph(d)
        try:
            doc = ledger.build(d, sorted(src), load_config(d), load_registry(["java-spring"]), g)
        except Exception:                        # noqa: BLE001 — 夹具自己搭错了也要让下面每条都跑到
            traceback.print_exc()
    nodes = {n["id"]: n for n in doc.get("nodes", [])}
    edges = doc.get("edges", [])
    stats, feats = doc.get("stats", {}), doc.get("features", {})

    def of(fid):
        return {(e["rel"], e["to"]): e for e in edges if e["from"] == "feature:" + fid}

    def rows_of(es, fid):
        return sorted((e["rel"], e["to"]) for e in es if e["from"] == "feature:" + fid)

    SYS = "system:svc/FooApplication"
    L_CLS = line(N, '@RocketMQMessageListener(topic = "foo-topic")')
    L_CACHE = line(S, "@Cacheable(cacheNames")
    L_REST, L_Q, L_QS, L_PING, L_NOB = (line(S, "restTemplate.getForObject("), line(B, "return queue("), line(S, "barApi.queue();"),
                                         line(S, "barApi.ping()"), line(S, "barApi.nobody();"))
    foo, msg = of("foo"), of("msg")
    ok(yes and stats.get("features") == 2 and doc["call_depth"] == 3 and doc["ontology_version"] == 1,
       "ledger: 手搭的最小索引库 + 登记表能建出台账（2 个功能、走 3 层、本体版本 1）")
    ok(yes and stats.get("types") == {"system": 1, "contract": 2, "contract_method": 8, "table": 1, "topic": 3, "cache": 1,
                                      "external_system": 1} and len(edges) == 15,
       "ledger: 节点按概念类型数——系统 1、契约 2、契约方法 8（含一个重载；不带路由的 default 方法不算）、数据表 1、主题 3（两个解出来的 + 一个"
       "没解出来的）、缓存 1、外部系统 1；边 15 条（%s）"
       % stats.get("types"))
    ok(yes and nodes["contract:FooApi"]["service"] == "foo-server" and nodes["contract:BarApi"]["url"] == "http://bar.example.com"
       and nodes["contract_method:FooApi.get"]["trigger"] == "GET /rpc-api/foo/get"
       and nodes["contract_method:BarApi.ping"]["trigger"] == "GET /bar/ping",
       "ledger: 契约读源码认（@FeignClient 的 name / url），契约方法的路由与服务端入口的触发词同一个写法")
    ok(yes and nodes["table:foo"]["entity"] == "FooDO" and stats.get("unbound_mappers") == 1,
       "ledger: 数据访问接口读声明头的泛型实参绑到实体、再取 @TableName；类型实参是类型变量的（OddMapper<T>）不绑表也不算错")
    ok(yes and set(foo) == {("calls_external", "external_system:RestTemplate"), ("consumes", "contract_method:BarApi.ping"),
                            ("consumes", "contract_method:BarApi.queue"), ("consumes", "contract_method:BarApi.nobody"),
                            ("part_of", SYS), ("publishes", "topic:bar-topic"), ("publishes", "topic:foo-topic"),
                            ("provides", "contract_method:FooApi.get"), ("reads", "table:foo"), ("uses_cache", "cache:foo"),
                            ("writes", "table:foo")},
       "ledger: 功能的依赖切片——提供、调出、写表、读表、发布主题（字面量与常量引用各一）、用缓存（缓存名是 static import 进来的常量）、"
       "调外部系统、属于系统（%s）" % sorted(foo))
    ok(yes and {k: (v["provenance"], v.get("depth")) for k, v in foo.items()} == {
        ("calls_external", "external_system:RestTemplate"): ("inferred", None),
        ("consumes", "contract_method:BarApi.ping"): ("inferred", 2),
        ("consumes", "contract_method:BarApi.queue"): ("inferred", 2),
        ("consumes", "contract_method:BarApi.nobody"): ("inferred", 2),
        ("part_of", SYS): ("inferred", None),
        ("publishes", "topic:bar-topic"): ("extracted", None),
        ("publishes", "topic:foo-topic"): ("extracted", None),
        ("provides", "contract_method:FooApi.get"): ("extracted", None),
        ("reads", "table:foo"): ("inferred", 1),
        ("uses_cache", "cache:foo"): ("inferred", None),
        ("writes", "table:foo"): ("inferred", 1)} and stats.get("depth") == {"consumes": {"2": 3}, "reads": {"1": 1}, "writes": {"1": 1}},
       "ledger: 来源分得清——注解与字面量挂在功能自己的入口上是 extracted，挂在沿调用边够到的方法上是 inferred（读写表都是 inferred）；"
       "每条边记着最浅第几层够到（按边数，不按到达的路径数）；服务接口 → 实现、契约的 default 方法 → 带路由的成员这两跳是分发，"
       "不多算一层（%s）" % {k: (v["provenance"], v.get("depth")) for k, v in sorted(foo.items())})
    ok(yes and foo[("consumes", "contract_method:BarApi.queue")]["evidence"] == [[S, L_QS, L_QS], [B, L_Q, L_Q]],
       "ledger: 契约接口的 default 方法转调带路由的重载时，证据头一处是外面调 default 方法的那一行，后面是接口里转调的那一行")
    ok(yes and foo[("consumes", "contract_method:BarApi.nobody")]["evidence"] == [[S, L_NOB, L_NOB]],
       "ledger: 接口内部的转调在索引里没有边时，够到不带路由的同名 default 成员就算调了这个契约——证据是外面调它的那一行")
    ok(yes and foo[("consumes", "contract_method:BarApi.ping")]["evidence"] == [[S, L_PING, L_PING]]
       and foo[("writes", "table:foo")]["evidence"][0][1] == line(S, "fooMapper.insert(")
       and foo[("reads", "table:foo")]["evidence"][0][1] == line(S, "fooMapper.selectById(")
       and [foo[k]["evidence"][0][1] for k in sorted(foo) if k[0] == "publishes"] == [line(S, "TopicConstants.BAR"), line(S, '"foo-topic"')]
       and foo[("calls_external", "external_system:RestTemplate")]["evidence"] == [[S, L_REST, L_REST]],
       "ledger: 证据是调用处的那一行——调出契约取索引的 edges.line，读写表、发消息、调外部客户端取「变量.方法(」所在的行"
       "（框架基接口里的方法没有节点也认得）")
    ok(yes and ("consumes", "contract_method:FooApi.get") not in foo and stats.get("dropped") == 1,
       "ledger: 自己按契约应答的方法不算调出；错边（不带接收者的 get(id) 被连到契约方法）证据行里不是「.方法名(」，丢掉并计数")
    ok(yes and set(msg) == {("subscribes", "topic:bar-topic"), ("subscribes", "topic:foo-topic"),
                            ("subscribes", "topic:unresolved:topicProps.getName()"), ("part_of", SYS)}
       and msg[("subscribes", "topic:foo-topic")]["evidence"] == [[N, L_CLS, L_CLS]]
       and foo[("uses_cache", "cache:foo")]["evidence"] == [[S, L_CACHE, L_CACHE]]
       and msg[("subscribes", "topic:bar-topic")]["provenance"] == "extracted"
       and doc["unresolved"] == ["onDyn 上的 @RocketMQMessageListener 的值没解出来（topicProps.getName()）"],
       "ledger: 注解写在类上的监听器，类里每个方法都算订阅（证据指到注解那一行）；值是常量引用解一层；解不出来的是变量、方法调用，"
       "记成 unresolved:<表达式> 并列进「没解出来的」，不猜（%s；%s）" % (sorted(msg), doc.get("unresolved")))
    ok(yes and nodes["contract_method:FooApi.get"]["provider"] == {
        "module": "svc", "file": I, "line": sp(I, "@Override", "}")[0], "handler": "FooApiImpl::get", "systems": ["FooApplication"]}
       and nodes[SYS]["name"] == "FooApplication",
       "ledger: 提供方是入口级的事实，记在契约方法上（模块、入口、所属系统）；系统按「模块 / 启动类」认，类名取文件名")
    pong, pong2 = nodes.get("contract_method:BarApi.pong", {}), nodes.get("contract_method:BarApi.pong#2", {})
    ok(yes and [pong["trigger"], pong2["trigger"]] == ["GET /bar/pong", "GET /bar/pong2"]
       and [pong["provider"]["line"], pong2["provider"]["line"]] == [mspan(BI, "public String pong()")[0], mspan(BI, "public String pong(Long id)")[0]]
       and pong["provider"]["handler"] == pong2["provider"]["handler"] == "BarApiImpl::pong"
       and "provider" not in nodes["contract_method:BarApi.ping"]
       and ledger._ptypes('String (@NotEmpty(message = "a, b") byte[] content, Map<String, Object> ext)') == ["byte[]", "Map<String,Object>"]
       and ledger._ptypes("String (byte[] content, Map<String, Object> ext)") == ["byte[]", "Map<String,Object>"]
       and ledger._ptypes("String ()") == [],
       "ledger: 重载的契约方法路由各记各的；两个重载在入口索引里共用一个路由，提供方按入口的参数类型各对各的（注解、参数名不碍事）")
    ok(yes and stats.get("unconsumed") == ["contract_method:BarApi.dead", "contract_method:BarApi.ghost",
                                          "contract_method:BarApi.pong", "contract_method:BarApi.pong#2",
                                          "contract_method:FooApi.get"]
       and stats.get("unused") == ["contract_method:BarApi.dead"] and stats.get("unlinked") == ["contract_method:BarApi.ghost"]
       and stats.get("no_provider") == ["contract_method:BarApi.dead", "contract_method:BarApi.ghost",
                                        "contract_method:BarApi.nobody", "contract_method:BarApi.ping",
                                        "contract_method:BarApi.queue"]
       and stats.get("with_edges") == 2 and stats.get("consumers") == 1 and stats.get("table_users") == 1,
       "ledger: 没有功能调到的契约方法（光有人提供、没人调的也算）；全仓库一处调用边都没有、文本里也搜不到的另列（只在测试里调的不算调用方，"
       "重载按方法名合并，外面调 default 重载也算）；调用边没连上、文本里却有调用的单列（索引的盲区，不是没人用）；"
       "本仓库没有提供方的契约方法各点名；功能覆盖的三个数（%s）" % {
           k: stats.get(k) for k in ("unconsumed", "unused", "unlinked", "no_provider", "with_edges", "consumers", "table_users")})
    ok(yes and feats["foo"]["systems"] == ["FooApplication"] and feats["msg"]["systems"] == ["FooApplication"]
       and all(ledger._digest(rows_of(edges, f)) == v["digest"] for f, v in feats.items())
       and ledger.delta(doc, {"keys": set(), "digests": {}})["added"] == sorted((e["from"], e["rel"], e["to"]) for e in edges),
       "ledger: 每个功能带依赖切片的摘要（只看关系与对象，卡片盖戳要记它）与所属系统；delta 对得出相对上一份新增的边")
    try:
        tweak = json.loads(json.dumps(doc))
        tweak["edges"][0]["to"] = "table:other"
        fid = tweak["edges"][0]["from"][len("feature:"):]
        tweak["features"][fid]["digest"] = ledger._digest(rows_of(tweak["edges"], fid))
        old = edges[0]
        moved = ledger.delta(tweak, {"keys": {(e["from"], e["rel"], e["to"]) for e in edges},
                                     "digests": {f: v["digest"] for f, v in feats.items()}})
    except Exception:                        # noqa: BLE001
        fid, old, moved = "", {}, {}
    ok(yes and moved.get("added") == [(old["from"], old["rel"], "table:other")]
       and moved.get("removed") == [(old["from"], old["rel"], old["to"])] and moved.get("changed") == [fid],
       "ledger: 对象变了的边算新增一条、移除一条，它所属的功能算切片变了（%s）" % moved)
    md = ledger.markdown(doc) if yes else ""
    ok(yes and all(x in md for x in (
            "## 概览", "## 系统之间的调用", "## 契约", "## 主题", "## 缓存", "## 外部系统", "## 数据表", "## 没解出来的",
            "`foo-topic`", "`bar-topic`", "`unresolved:topicProps.getName()`", "| `foo` | `FooDO` |", "Foo 功能", "Msg",
            "（本仓库没有提供方）", "（入口不归功能）", "topicProps.getName()", "没有功能调到的方法", "〔无人调用〕dead", "不等于没人调", "stats.unlinked")),
       "ledger: ledger.md 按概览、系统之间的调用、契约、主题、缓存、外部系统、数据表、没解出来的分节；无人调用的标出来、话不说满")
    text = "\n".join(ledger.summary(doc, None, False)) if yes else ""
    ok(yes and "这是第一份" in text and "丢掉 1 处调用边" in text and "调出契约的 1 个" in text and "没解出来的 1 处" in text
       and "没有功能调到的契约方法 5 个" in text and "全仓库一处调用边都没有的契约方法 1 个" in text
       and "调用边一条都没连上、文本里却有" in text and "本仓库没有提供方的契约方法 5 个" in text,
       "ledger: 控制台汇总报得出功能覆盖、丢掉的错边、没有功能调到 / 无人调用 / 没提供方的契约方法、没解出来的、第一份台账（%s）" % text[:80])
    ok(yes and stable_json(ledger.build(d, sorted(src), load_config(d), load_registry(["java-spring"]), open_graph(d))) == stable_json(doc),
       "ledger: 同一输入建两遍逐字节相同")
    ok(yes and annot_args(d, g.nodes[ids["api"]], "FeignClient") == {"name": '"foo-server"'}
       and annot_args(d, g.nodes[ids["bar"]], "FeignClient") == {"name": '"bar-server"', "url": '"http://bar.example.com"'}
       and annot_args(d, g.nodes[ids["svc_cached"]], "Cacheable") == {"cacheNames": "CACHE_FOO"}
       and annot_args(d, g.nodes[ids["api_get"]], "GetMapping") == {"0": '"/rpc-api/foo/get"'}
       and split_top_args('"a", key = "b,c", arr = {"x", "y"}', "java") == ['"a"', 'key = "b,c"', 'arr = { "x" , "y" }'],
       "ledger: annot_args 按顶层逗号切参数、位置参数按次序编号、字符串里的逗号不算；split_top_args 是它的底")
    bad = (load_registry(),)
    rule = next(st for st in bad[0] if st["id"] == "java-spring")["facts"] if yes else {}
    probes = []
    muts = (lambda f: f["named"][0].__setitem__("rel", "reads"), lambda f: f["called"][0].__setitem__("concept", "nope"),
            lambda f: f.__setitem__("persistence", {"extends": "[z-a]", "generic": 0}), lambda f: f.__setitem__("nope", 1))
    for mut in (muts if yes else ()):         # 旧引擎没有 facts：不变异，让下面每条都红着跑到，不崩
        probe = json.loads(json.dumps(rule))
        mut(probe)
        probes.append(_err(_norm_facts, {"id": "x", "facts": probe}))
    ok(yes and all(p.startswith("stacks/x.json 的 facts") for p in probes) and "rel 从 feature 指到这个 concept" in probes[0]
       and "正则写错了" in probes[2] and "不认识的键" in probes[3],
       "ledger: facts 配方形状不对读进来就报一句话——关系与概念对不上本体、正则写错、不认识的键（%s）" % [p[:40] for p in probes])
    ok("knowledge/ledger.json" in BUILTIN_IGNORE and "knowledge/ledger.md" in BUILTIN_IGNORE and "knowledge/ledger.json" in OPENWIKI_IGNORE
       and "knowledge/ledger.md" not in OPENWIKI_IGNORE,
       "ledger: 台账文件不算代码全集；ledger.json 不给叙事层读，ledger.md 是知识导航、留给叙事页指向")
    box = d if yes else Path(tempfile.mkdtemp(prefix="kw-selftest-ledger-"))
    try:
        def call(argv):
            try:
                rc, out, err = _streams(argv, box)
            except SystemExit as e:              # 旧引擎没有这个子命令：argparse 的 sys.exit 不能把自检带走
                return getattr(e, "code", None), ""
            return rc, out + err
        rc, text = call(["ledger", "--json"])
        got = json.loads(text) if rc == 0 and text.strip() else {}
        ok(rc == 0 and len(got.get("edges", [])) == 15 and got.get("delta") is None and got.get("stats", {}).get("dropped") == 1,
           "ledger: kw.py ledger --json 输出整份台账（15 条边、丢掉的错边计 1）加 delta（退出码 %s，%s）" % (rc, text[:100]))
        rc, text = call(["ledger", "--write"])
        prev = ledger.previous(box) if yes else None
        ok(rc == 0 and "已写入" in text and (box / LEDGER_NAME).is_file() and (box / LEDGER_MD).is_file()
           and "# 依赖台账" in (box / LEDGER_MD).read_text(encoding="utf-8")
           and prev is not None and len(prev["keys"]) == 15 and prev["digests"] == {f: v["digest"] for f, v in feats.items()},
           "ledger: --write 落盘 ledger.json 与 ledger.md；previous 读回上一份的边与各功能的摘要（退出码 %s，%s）" % (rc, text[:120]))
        rc, text = call(["ledger", "--write"])
        ok(rc == 0 and "新增 0 条边，移除 0 条" in text and "无变化" in text, "ledger: 再写一遍零改动，与上一份比较是零差（%s）" % text[-120:])
        rc, text = call(["ledger", "--feature", "foo"])
        ok(rc == 0 and "调出契约" in text and "contract_method BarApi.ping" in text and "写表" in text and "发布主题" in text,
           "ledger: --feature 打印一个功能的依赖切片，带来源、深度与证据行（%s）" % text[:100].replace("\n", " "))
        rc, text = call(["ledger", "--feature", "nope"])
        ok(rc == 2 and "没有这个功能" in text, "ledger: 点名的功能不在登记表里退出码 2、一句话")
        rc, text = call(["ledger", "--json", "--write"])
        ok(rc == 3 and "--json 只输出结果" in text, "ledger: --json 与 --write 不能同用（打完 JSON 退出码 0 却一个字不写）")
        # ---- 卡片闭环：盖戳时记下台账里这个功能的切片摘要，台账变了卡就过期；brief 带一节依赖台账
        rc, text = call(["cards", "--brief", "foo"])
        got = re.search(r"卡片落盘：`([^`]+)`", text)
        card_rel = got.group(1) if got else ""
        ok(rc == 0 and "## 依赖台账" in text and "### 调出契约（3）" in text and "`BarApi.ping`" in text
           and "### 属于系统（1）" in text and "先照它写第 3、10、11 节" in text and card_rel.startswith("knowledge/cards/"),
           "card-loop: brief 多一节「依赖台账」——按关系分组，每条带来源、深度与一处证据行，叮嘱先照它写第 3、10、11 节（%s）"
           % text[:60].replace("\n", " "))
        rc, text = call(["cards", "--brief", "msg"])
        ok(rc == 0 and "### 订阅主题（3）" in text and "`unresolved:topicProps.getName()`" in text,
           "card-loop: 没解出来的值在 brief 里原样带着 unresolved: 前缀，写卡的人知道这条要去读代码")
        if yes and card_rel:
            from .cards import cards_summary
            ev_path, led_path = box / "knowledge" / "cards" / "evidence.json", box / LEDGER_NAME
            ups = "../" * card_rel.count("/")

            def card(mention):
                L = ["---", "kind: feature_card", "card: foo", "title: Foo 功能", "tags: [测试, 台账]", "---", "", "# Foo 功能", ""]
                for i, name in enumerate(SECTIONS, 1):
                    L += ["## %d. %s" % (i, name), "",
                          ("调出契约 `BarApi.ping`。" if mention else "入口是 `FooController::get`。") if i != 1 else "用户按编号查一个 Foo。",
                          "见 [FooController.java:L8-L8](%ssvc/FooController.java#L8-L8)。" % ups, ""]
                return "\n".join(L)

            def ev():
                return json.loads(ev_path.read_text(encoding="utf-8"))

            (box / card_rel).parent.mkdir(parents=True, exist_ok=True)
            (box / card_rel).write_text(card(False), encoding="utf-8")
            call(["cards", "--write"])
            digest = json.loads(led_path.read_text(encoding="utf-8"))["features"]["foo"]["digest"]
            ok(ev()["foo"].get("ledger") == digest, "card-loop: 盖戳时记下台账里这个功能的切片摘要（evidence.json 的 ledger）")
            rc, text = call(["cards"])
            ok(rc == 1 and "foo" in text and "新鲜" in text
               and "台账里 10 项依赖这张卡没提到：调出契约 BarApi.nobody、调出契约 BarApi.ping、调出契约 BarApi.queue、提供契约 FooApi.get …共 10 项" in text
               and "没记依赖台账摘要" not in text,
               "card-loop: 新鲜的卡提醒「台账里有几项依赖这张卡没提到」——只提醒不拦，说明列里点名（%s）" % text[:80].replace("\n", " "))
            doc = json.loads(led_path.read_text(encoding="utf-8"))
            doc["features"]["foo"]["digest"] = "0" * 16                  # 代码没动，台账里这个功能的依赖变了
            led_path.write_text(json.dumps(doc), encoding="utf-8")
            rc, text = call(["cards"])
            ok(rc == 1 and "过期" in text and "依赖台账变了：这个功能调出 / 读写的对象有增减" in text and "依赖台账变了 1 张" in text
               and cards_summary(box, _u.entry_groups(box))[1].get("stale") == 1,
               "card-loop: 台账切片变了，盖过戳的卡报「过期——依赖台账变了」，体检也把它算成过期（%s）" % text[:80].replace("\n", " "))
            rc, text = call(["resolve", "foo"])
            ok("过期（依赖台账变了" in text, "card-loop: resolve 报的卡的状态也是「过期——依赖台账变了」（%s）" % text[:60].replace("\n", " "))
            (box / card_rel).write_text(card(True), encoding="utf-8")
            call(["cards", "--write"])
            rc, text = call(["cards"])
            ok(ev()["foo"].get("ledger") == "0" * 16 and "新鲜" in text
               and "台账里 9 项依赖这张卡没提到：调出契约 BarApi.nobody、调出契约 BarApi.queue、提供契约 FooApi.get、写表 foo …共 9 项" in text,
               "card-loop: 照台账核过、改完重新盖戳，记下的是新的切片摘要；提过了的不再提醒，其余按关系的展示次序列、"
               "契约方法的简名太短（get）不算提到（%s）" % text[:80].replace("\n", " "))
            rec = ev()
            rec["foo"].pop("ledger")
            ev_path.write_text(json.dumps(rec), encoding="utf-8")
            rc, text = call(["cards"])
            ok("新鲜" in text and "没记依赖台账摘要 1 张" in text and LEDGER_NONE_NOTE in text,
               "card-loop: 加台账之前盖的戳（记录里没有摘要）状态照旧、只提醒「没记依赖台账摘要」（%s）" % text[:80].replace("\n", " " ))
            led_path.unlink()
            rc, text = call(["cards"])
            ok("新鲜" in text and "台账" not in text.split("合计")[0],
               "card-loop: 没有 ledger.json 的仓库老样子——不报台账的过期，也不提醒")
            ok("还没有这个功能的依赖台账" in call(["cards", "--brief", "foo"])[1], "card-loop: 没有台账时 brief 说清先 kw.py ledger --write 建一份")
            led_path.write_text("{坏了", encoding="utf-8")
            ok("新鲜" in call(["cards"])[1] and "还没有这个功能的依赖台账" in call(["cards", "--brief", "foo"])[1],
               "card-loop: ledger.json 坏了当没有——卡片这边不裸崩、不替 ledger 命令报错")
        if yes:                                    # 旧引擎没有 LEDGER_NAME：box / "" 是目录本身，写不进去
            (box / LEDGER_NAME).write_text("{坏了", encoding="utf-8")
        ok(yes and ledger.previous(box) is None, "ledger: 上一份台账读不了、形状坏了都当没有——当第一份重写，不报错")
        shutil.rmtree(str(box / ".codegraph"), ignore_errors=True)
        rc, text = call(["ledger"])
        ok(rc == 3 and "codegraph init" in text, "ledger: 没有索引时一句话说清要先建索引，退出码 3")
    finally:
        shutil.rmtree(str(box), ignore_errors=True)
        LINE_CACHE.clear()


def _t_manual_templates(ok):
    """第一层的人工模板（手写的目录，不依赖夹具仓）：保留名与点文件不算，子目录里的也列，语言去掉 .tmpl 再认；列不了回 None。"""
    box = Path(tempfile.mkdtemp(prefix="kw-selftest-manual-"))
    try:
        for rel in ("README.md", "manifest.json", "NOTES.md", "roles/svc/controller.java.tmpl", ".DS_Store", "统一响应.java.tmpl",
                    "规范.md", "custom/x.ts.tmpl", "custom/deep/y.vue.tmpl", "custom/.DS_Store", "custom/deep/.gitkeep"):
            (box / rel).parent.mkdir(parents=True, exist_ok=True)
            (box / rel).write_text("xyz", encoding="utf-8")
        (box / "custom/空目录").mkdir()
        got = manual_templates(box)
        ok(got == [("custom/deep/y.vue.tmpl", "vue", 3), ("custom/x.ts.tmpl", "ts", 3), ("统一响应.java.tmpl", "java", 3),
                   ("规范.md", "—", 3)],
           "manual_templates: 第一层的保留名与点开头的文件不算（每一层——子目录里的 .DS_Store 也不算）、子目录里的也列、"
           "语言去掉 .tmpl 再认（认不出写 —）、按路径排（%s）" % got)
        ok(manual_templates(box / "没有这个目录") == [], "manual_templates: 目录还没有（第一次生成之前）当没有，不报错")
        locked = box / "锁着的"
        locked.mkdir()
        if _NON_ROOT:                 # root 不受权限位约束，「列不了」造不出来
            locked.chmod(0o000)
            try:
                got_lock = manual_templates(box)
            finally:
                locked.chmod(0o755)
            ok(got_lock is None, "manual_templates: 目录列不了（权限）回 None——照实说，不悄悄当没有、不裸崩（%r）" % got_lock)
    finally:
        shutil.rmtree(str(box), ignore_errors=True)


def _t_workspace(ok):
    """工作区、业务域、标签词表、前端调后端（fetches）、跨仓库对齐与合并视图（手搭的两个最小仓，不依赖夹具仓与 codegraph）。"""
    import subprocess
    try:
        from . import ledger, workspace
        from .util import load_config
    except ImportError:
        ok(False, "workspace: 缺 scripts/kw/workspace.py 或 scripts/kw/ledger.py")
        return

    # 1. 工作区形状校验 + 加载 + 查找优先级
    valid_ws = {
        "name": "demo-ws",
        "domains": [
            {"id": "order", "display": "订单中心", "aliases": ["下单", "交易"], "packages": ["svc/order/**", "web/src/views/order/**"], "title_words": ["订单"]},
            {"id": "pay", "display": "支付中心", "aliases": ["收款"], "packages": ["svc/pay/**"], "title_words": ["支付"]},
        ],
        "vocab": {"订单": ["下单", "单据"], "支付": ["扣款"]},
        "repos": [{"id": "repo-a", "path": "./repo-a"}, {"id": "repo-b", "path": "./repo-b"}],
        "identity": {"repo-b:table:local_only": "db_b.local_only"},
        "rules": {"table_multi_writer": {"scope": "system"}},
    }
    ok(workspace.shape_problems(valid_ws) == [], "workspace: 合法工作区的形状校验通过")
    bad_cases = [
        ("not-a-dict", "对象"),
        ({"oops": 1}, "不认识的键"),
        ({"domains": [{"id": "Bad_ID"}]}, "小写字母"),
        ({"domains": [{"id": "a"}, {"id": "a"}]}, "重复"),
        ({"vocab": {"订单": "下单"}}, "列表"),
        ({"repos": [{"id": "r"}]}, "非空的 id 与 path"),
        ({"identity": {"table:x": 123}}, "字符串"),
        ({"rules": {"r1": []}}, "参数对象"),
    ]
    ok(all(any(hint in m for m in workspace.shape_problems(doc)) for doc, hint in bad_cases),
       "workspace: 各类坏形状逐一拦住（非对象、未知键、非法或重复域 id、词表/仓库/身份/规则类型不对）")

    # 2. 业务域规则匹配、查词、词表提醒
    ok(workspace.match_domain(valid_ws, ["svc/order/OrderController.java"], "任意标题") == ("order", "packages")
       and workspace.match_domain(valid_ws, ["svc/other/X.java"], "交易流水") == ("order", "title")
       and workspace.match_domain(valid_ws, ["svc/order/A.java", "svc/pay/B.java"], "其他")[0] is None
       and workspace.match_domain(valid_ws, ["svc/misc/M.java"], "杂项")[0] is None,
       "workspace: match_domain 过半路径命中算 packages，标题命中别名/显示名/词算 title，多域撞车或都不中时不猜")
    ok(workspace.lookup(valid_ws, "ORDER") == "order"
       and workspace.lookup(valid_ws, "订单中心") == "order"
       and workspace.lookup(valid_ws, "交易") == "order"
       and workspace.lookup(valid_ws, "不存在") is None,
       "workspace: lookup 认域 id、显示名与别名（不分大小写）")
    vn = workspace.vocab_note(valid_ws, ["订单", "下单", "自造1", "自造2"])
    ok(len(vn) == 2 and "「下单」" in vn[0] and "「订单」" in vn[0] and "「自造1」「自造2」" in vn[1],
       "workspace: vocab_note 规范名静默、别名提醒规范名、不在词表里的并成一句提醒（%s）" % vn)

    # 3. 双仓集成：Repo A（消费端 + 前端 Vue 页面）与 Repo B（提供端），测 belongs_to / fetches / elsewhere / merge / cards / resolve / doctor
    box = Path(tempfile.mkdtemp(prefix="kw-selftest-ws-"))
    try:
        ra, rb = box / "repo-a", box / "repo-b"
        ws_file = box / "kw-workspace.json"
        ws_file.write_text(json.dumps(valid_ws, ensure_ascii=False, indent=2), encoding="utf-8")
        loaded_ws = workspace.load(ws_file)
        ok(loaded_ws.get("name") == "demo-ws" and Path(loaded_ws[workspace.WHERE_FILE]) == ws_file,
           "workspace: load 读入合法文件并记下 __file__")
        ok(workspace.find(str(ws_file), {"workspace": "nonexistent.json"}, ra)["name"] == "demo-ws",
           "workspace: find 里显式路径优先于 wiki.json 的 workspace")
        try:
            workspace.find(None, {"workspace": "missing-ws.json"}, ra)
            bad_ws_err = ""
        except KwError as e:
            bad_ws_err = str(e)
        ok("读不了" in bad_ws_err, "workspace: 指了不存在的工作区文件直接抛 KwError，不静默当没有（%s）" % bad_ws_err)

        def init_git(repo):
            repo.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=str(repo), check=True)

        def write_db(repo, nodes, edges):
            (repo / ".codegraph").mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(repo / ".codegraph" / "codegraph.db"))
            db.executescript("""
                create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                                    start_line integer, end_line integer, signature text, docstring text, decorators text);
                create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
                create table files (path text, language text, generated integer);
                create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
                create table project_metadata (key text, value text);
            """)
            for row in nodes:
                db.execute("insert into nodes values (?, ?, ?, '', ?, ?, ?, ?, ?, '', '[]')", row)
            sure = '{"confidence":0.9,"resolvedBy":"instance-method"}'
            for row in edges:
                db.execute("insert into edges values (?, ?, ?, ?, ?, 0, 'static')", (row[0], row[1], row[2], sure, row[3]))
            for p_rel, lang in sorted({(r[3], r[4]) for r in nodes}):
                db.execute("insert into files values (?, ?, 0)", (p_rel, lang))
            db.execute("insert into project_metadata values ('index_state', 'complete')")
            db.commit()
            db.close()

        def run_kw(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = main(argv)
            return rc, buf.getvalue()

        # --- Repo B：提供 PayApi 的远程实现 + /pay/status HTTP 入口 + 写 shared_log & local_only + 订阅 order_paid
        init_git(rb)
        rb_src = {
            "svc/pay/PayApp.java": "package svc.pay;\n@SpringBootApplication\npublic class PayApp {\n  public static void main(String[] a) {}\n}\n",
            "svc/pay/PayApi.java": "package svc.pay;\n@FeignClient(name = \"pay-srv\")\npublic interface PayApi {\n  @PostMapping(\"/rpc-api/pay/charge\")\n  String charge(Long id);\n}\n",
            "svc/pay/PayApiImpl.java": "package svc.pay;\n@RestController\npublic class PayApiImpl implements PayApi {\n  private SharedMapper sm;\n  private LocalMapper lm;\n  @Override\n  public String charge(Long id) {\n    sm.insertRow();\n    lm.insertLocal();\n    return \"ok\";\n  }\n  @GetMapping(\"/pay/status\")\n  public String status() { return \"up\"; }\n  @KafkaListener(topics = \"order_paid\")\n  public void onPaid(String m) {}\n}\n",
            "svc/pay/SharedDO.java": "package svc.pay;\n@TableName(\"shared_log\")\npublic class SharedDO {}\n",
            "svc/pay/SharedMapper.java": "package svc.pay;\npublic interface SharedMapper extends BaseMapper<SharedDO> {\n  void insertRow();\n}\n",
            "svc/pay/LocalDO.java": "package svc.pay;\n@TableName(\"local_only\")\npublic class LocalDO {}\n",
            "svc/pay/LocalMapper.java": "package svc.pay;\npublic interface LocalMapper extends BaseMapper<LocalDO> {\n  void insertLocal();\n}\n",
        }
        for rel, body in rb_src.items():
            (rb / rel).parent.mkdir(parents=True, exist_ok=True)
            (rb / rel).write_text(body, encoding="utf-8")
        (rb / "knowledge").mkdir(parents=True, exist_ok=True)
        (rb / CONFIG_NAME).write_text(json.dumps({
            "stacks": ["java-spring"], "modules": [{"path": "svc/pay", "stacks": ["java-spring"]}],
            "tiers": [{"id": "backend", "display": "后端", "match": ["**"]}], "call_depth": 3,
            # 仓库自己手登记的入口种类（wiki.json 的 extra_entries）也绑成 HTTP 入口：别的仓库跨仓对路由时要认得它
            "extra_entries": [{"kind": "legacy_http", "concept": "entry", "channel": "http"}],
        }), encoding="utf-8")
        write_db(rb, [
            ("c:app", "class", "PayApp", "svc/pay/PayApp.java", "java", 2, 5, ""),
            ("m:main", "method", "main", "svc/pay/PayApp.java", "java", 4, 4, "void (String[] a)"),
            ("i:api", "interface", "PayApi", "svc/pay/PayApi.java", "java", 2, 6, ""),
            ("m:api_charge", "method", "charge", "svc/pay/PayApi.java", "java", 4, 5, "String (Long id)"),
            ("c:impl", "class", "PayApiImpl", "svc/pay/PayApiImpl.java", "java", 2, 16, ""),
            ("f:bsm", "field", "sm", "svc/pay/PayApiImpl.java", "java", 4, 4, "SharedMapper sm"),
            ("f:blm", "field", "lm", "svc/pay/PayApiImpl.java", "java", 5, 5, "LocalMapper lm"),
            ("m:charge", "method", "charge", "svc/pay/PayApiImpl.java", "java", 6, 11, "String (Long id)"),
            ("m:status", "method", "status", "svc/pay/PayApiImpl.java", "java", 12, 13, "String ()"),
            ("m:paid", "method", "onPaid", "svc/pay/PayApiImpl.java", "java", 14, 15, "void (String m)"),
            ("c:sdo", "class", "SharedDO", "svc/pay/SharedDO.java", "java", 2, 3, ""),
            ("i:sm", "interface", "SharedMapper", "svc/pay/SharedMapper.java", "java", 2, 4, ""),
            ("m:sm_ins", "method", "insertRow", "svc/pay/SharedMapper.java", "java", 3, 3, "void ()"),
            ("c:ldo", "class", "LocalDO", "svc/pay/LocalDO.java", "java", 2, 3, ""),
            ("i:lm", "interface", "LocalMapper", "svc/pay/LocalMapper.java", "java", 2, 4, ""),
            ("m:lm_ins", "method", "insertLocal", "svc/pay/LocalMapper.java", "java", 3, 3, "void ()"),
        ], [
            ("c:app", "m:main", "contains", 4), ("i:api", "m:api_charge", "contains", 5),
            ("c:impl", "m:charge", "contains", 6), ("c:impl", "m:status", "contains", 12), ("c:impl", "m:paid", "contains", 14),
            ("c:impl", "i:api", "implements", 3),
            ("i:sm", "m:sm_ins", "contains", 3), ("i:lm", "m:lm_ins", "contains", 3),
            ("m:charge", "m:sm_ins", "calls", 8), ("m:charge", "m:lm_ins", "calls", 9),
        ])
        def mk_e(eid, kind, fpath, ln, eln, handler, hid, trig, sig="", src="codegraph"):
            return {"id": eid, "kind": kind, "file": fpath, "line": ln, "end_line": eln, "handler": handler,
                    "handler_id": hid, "trigger": trig, "signature": sig, "source": src, "title": "", "has_doc": False, "container": False}

        def mk_g(gid, stack, mod, page, entries, tier="backend"):
            return {"id": gid, "stack": stack, "module": mod, "tier": tier, "group": gid, "group_name": gid,
                    "title": gid, "file": entries[0]["file"], "files": sorted({e["file"] for e in entries}),
                    "page": page, "entries": entries}

        (rb / "knowledge/entries").mkdir(parents=True, exist_ok=True)
        (rb / ENTRIES_NAME).write_text(json.dumps({"kw_version": KW_VERSION, "groups": [
            mk_g("PayApiImpl", "java-spring", "svc/pay", "knowledge/entries/backend/svc.pay/PayApiImpl.md", [
                mk_e("http_route|svc/pay/PayApiImpl.java|charge|POST /rpc-api/pay/charge", "http_route",
                     "svc/pay/PayApiImpl.java", 6, 11, "PayApiImpl::charge", "m:charge", "POST /rpc-api/pay/charge", "String (Long id)", "codegraph:feign"),
                mk_e("http_route|svc/pay/PayApiImpl.java|status|GET /pay/status", "http_route",
                     "svc/pay/PayApiImpl.java", 12, 13, "PayApiImpl::status", "m:status", "GET /pay/status", "String ()"),
                mk_e("event_listener|svc/pay/PayApiImpl.java|onPaid|order_paid", "event_listener",
                     "svc/pay/PayApiImpl.java", 14, 15, "PayApiImpl::onPaid", "m:paid", "order_paid", "void (String m)"),
            ]),
            mk_g("PayApp", "java-spring", "svc/pay", "knowledge/entries/backend/svc.pay/PayApp.md", [
                mk_e("app_main|svc/pay/PayApp.java|main|", "app_main", "svc/pay/PayApp.java", 4, 4, "PayApp::main", "m:main", ""),
            ]),
            mk_g("LegacyCtrl", "java-spring", "svc/pay", "knowledge/entries/backend/svc.pay/LegacyCtrl.md", [
                mk_e("legacy_http|svc/pay/LegacyCtrl.java|ping|GET /legacy/ping", "legacy_http",
                     "svc/pay/LegacyCtrl.java", 4, 5, "LegacyCtrl::ping", "", "GET /legacy/ping", "String ()"),
            ]),
        ], "page_moves": {}}), encoding="utf-8")
        (rb / CARDS_NAME).write_text(json.dumps({"features": [
            {"id": "pay-charge", "title": "支付扣款", "domain": "pay",
             "entries": ["PayApiImpl.java::charge", "PayApiImpl.java::status", "PayApiImpl.java::onPaid"]},
        ], "skip": {"PayApp.java::main": "启动类"}}), encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(rb), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(rb), check=True)
        rc_b, out_b = run_kw(["ledger", "--repo", str(rb), "--workspace", str(ws_file), "--write"])
        ok(rc_b == 0 and (rb / ledger.LEDGER_NAME).is_file(), "workspace: Repo B 落盘 ledger.json 成功（rc=%s）" % rc_b)

        # --- Repo A：消费 PayApi.charge（本地无提供方）+ 写 shared_log & local_only + 发布 order_paid + 前端 Vue 页面调本地和 Repo B 路由
        init_git(ra)
        ra_src = {
            "svc/order/OrderApp.java": "package svc.order;\n@SpringBootApplication\npublic class OrderApp {\n  public static void main(String[] a) {}\n}\n",
            "svc/order/PayApi.java": "package svc.order;\n@FeignClient(name = \"pay-srv\")\npublic interface PayApi {\n  @PostMapping(\"/rpc-api/pay/charge\")\n  String charge(Long id);\n}\n",
            "svc/order/OrderController.java": "package svc.order;\n@RestController\npublic class OrderController {\n  private PayApi payApi;\n  private SharedMapper sm;\n  private LocalMapper $lm;\n  private KafkaTemplate $kt;\n  @PostMapping(\"/order/create\")\n  public String create() {\n    payApi.charge(1L);\n    sm.insertRow();\n    $lm.insertLocal();\n    $kt.send(\"order_paid\", \"ok\");\n    return \"ok\";\n  }\n  @PostMapping(\"/order/delete\")\n  public String remove() { return \"del\"; }\n  @GetMapping(\"/order/list\")\n  public String list() { return \"[]\"; }\n}\n",
            "svc/misc/MiscController.java": "package svc.misc;\n@RestController\npublic class MiscController {\n  @GetMapping(\"/misc/ping\")\n  public String ping() { return \"pong\"; }\n}\n",
            "svc/order/SharedDO.java": "package svc.order;\n@TableName(\"shared_log\")\npublic class SharedDO {}\n",
            "svc/order/SharedMapper.java": "package svc.order;\npublic interface SharedMapper extends BaseMapper<SharedDO> {\n  void insertRow();\n}\n",
            "svc/order/LocalDO.java": "package svc.order;\n@TableName(\"local_only\")\npublic class LocalDO {}\n",
            "svc/order/LocalMapper.java": "package svc.order;\npublic interface LocalMapper extends BaseMapper<LocalDO> {\n  void insertLocal();\n}\n",
            "web/package.json": "{\"name\": \"web\"}\n",
            "web/src/api/order.js": "export function createOrder() {\n  return request({ url: '/order/create', method: 'post' })\n}\nexport function deleteOrder() {\n  return request({ url: '/order/delete', method: 'post' })\n}\nexport function getPayStatus() {\n  return request({ url: '/pay/status', method: 'get' })\n}\nexport function legacyPing() {\n  return request({ url: '/legacy/ping', method: 'get' })\n}\n",
            "web/src/api/orderUtil.js": "import { pingMisc } from './misc'\nexport function helper() {\n  return 1\n}\n",
            "web/src/api/misc.js": "export function pingMisc() {\n  return request({ url: '/misc/ping', method: 'get' })\n}\n",
            "web/src/views/order/index.vue": "<script>\nimport { createOrder, getPayStatus, legacyPing } from '@/api/order'\nimport { helper } from '@/api/orderUtil'\nimport util from '@/api/orderUtil'\nexport default { methods: { go() { createOrder(); getPayStatus() } } }\n</script>\n",
        }
        for rel, body in ra_src.items():
            (ra / rel).parent.mkdir(parents=True, exist_ok=True)
            (ra / rel).write_text(body, encoding="utf-8")
        (ra / "knowledge").mkdir(parents=True, exist_ok=True)
        (ra / CONFIG_NAME).write_text(json.dumps({
            "stacks": ["java-spring", "ts-vue"],
            "modules": [{"path": "svc/order", "stacks": ["java-spring"]}, {"path": "svc/misc", "stacks": ["java-spring"]},
                        {"path": "web", "stacks": ["ts-vue"]}],
            "tiers": [{"id": "frontend", "display": "前端", "match": ["web/**"]}, {"id": "backend", "display": "后端", "match": ["**"]}],
            "call_depth": 3, "workspace": "../kw-workspace.json",
        }), encoding="utf-8")
        write_db(ra, [
            ("c:app", "class", "OrderApp", "svc/order/OrderApp.java", "java", 2, 5, ""),
            ("m:main", "method", "main", "svc/order/OrderApp.java", "java", 4, 4, "void (String[] a)"),
            ("i:api", "interface", "PayApi", "svc/order/PayApi.java", "java", 2, 6, ""),
            ("m:api_charge", "method", "charge", "svc/order/PayApi.java", "java", 4, 5, "String (Long id)"),
            ("c:ctrl", "class", "OrderController", "svc/order/OrderController.java", "java", 2, 20, ""),
            ("f:asm", "field", "sm", "svc/order/OrderController.java", "java", 5, 5, "SharedMapper sm"),
            ("f:alm", "field", "$lm", "svc/order/OrderController.java", "java", 6, 6, "LocalMapper $lm"),
            ("f:kt", "field", "$kt", "svc/order/OrderController.java", "java", 7, 7, "KafkaTemplate $kt"),
            ("m:create", "method", "create", "svc/order/OrderController.java", "java", 8, 15, "String ()"),
            ("m:remove", "method", "remove", "svc/order/OrderController.java", "java", 16, 17, "String ()"),
            ("m:list", "method", "list", "svc/order/OrderController.java", "java", 18, 19, "String ()"),
            ("c:misc", "class", "MiscController", "svc/misc/MiscController.java", "java", 2, 6, ""),
            ("m:ping", "method", "ping", "svc/misc/MiscController.java", "java", 4, 5, "String ()"),
            ("c:sdo", "class", "SharedDO", "svc/order/SharedDO.java", "java", 2, 3, ""),
            ("i:sm", "interface", "SharedMapper", "svc/order/SharedMapper.java", "java", 2, 4, ""),
            ("m:sm_ins", "method", "insertRow", "svc/order/SharedMapper.java", "java", 3, 3, "void ()"),
            ("c:ldo", "class", "LocalDO", "svc/order/LocalDO.java", "java", 2, 3, ""),
            ("i:lm", "interface", "LocalMapper", "svc/order/LocalMapper.java", "java", 2, 4, ""),
            ("m:lm_ins", "method", "insertLocal", "svc/order/LocalMapper.java", "java", 3, 3, "void ()"),
            ("fn:co", "function", "createOrder", "web/src/api/order.js", "javascript", 1, 3, ""),
            ("fn:do", "function", "deleteOrder", "web/src/api/order.js", "javascript", 4, 6, ""),
            ("fn:ps", "function", "getPayStatus", "web/src/api/order.js", "javascript", 7, 9, ""),
            ("fn:lp", "function", "legacyPing", "web/src/api/order.js", "javascript", 10, 12, ""),
            ("fn:helper", "function", "helper", "web/src/api/orderUtil.js", "javascript", 2, 4, ""),
            ("fn:pm", "function", "pingMisc", "web/src/api/misc.js", "javascript", 1, 3, ""),
        ], [
            ("c:app", "m:main", "contains", 4), ("i:api", "m:api_charge", "contains", 5),
            ("c:ctrl", "f:kt", "contains", 7), ("c:ctrl", "m:create", "contains", 8),
            ("c:ctrl", "m:remove", "contains", 16), ("c:ctrl", "m:list", "contains", 18),
            ("c:misc", "m:ping", "contains", 4),
            ("i:sm", "m:sm_ins", "contains", 3), ("i:lm", "m:lm_ins", "contains", 3),
            ("m:create", "m:api_charge", "calls", 10), ("m:create", "m:sm_ins", "calls", 11), ("m:create", "m:lm_ins", "calls", 12),
        ])
        (ra / "knowledge/entries").mkdir(parents=True, exist_ok=True)
        (ra / ENTRIES_NAME).write_text(json.dumps({"kw_version": KW_VERSION, "groups": [
            mk_g("OrderController", "java-spring", "svc/order", "knowledge/entries/backend/svc.order/OrderController.md", [
                mk_e("http_route|svc/order/OrderController.java|create|POST /order/create", "http_route",
                     "svc/order/OrderController.java", 8, 15, "OrderController::create", "m:create", "POST /order/create", "String ()"),
                mk_e("http_route|svc/order/OrderController.java|remove|POST /order/delete", "http_route",
                     "svc/order/OrderController.java", 16, 17, "OrderController::remove", "m:remove", "POST /order/delete", "String ()"),
                mk_e("http_route|svc/order/OrderController.java|list|GET /order/list", "http_route",
                     "svc/order/OrderController.java", 18, 19, "OrderController::list", "m:list", "GET /order/list", "String ()"),
            ]),
            mk_g("MiscController", "java-spring", "svc/misc", "knowledge/entries/backend/svc.misc/MiscController.md", [
                mk_e("http_route|svc/misc/MiscController.java|ping|GET /misc/ping", "http_route",
                     "svc/misc/MiscController.java", 4, 5, "MiscController::ping", "m:ping", "GET /misc/ping", "String ()"),
            ]),
            mk_g("OrderApp", "java-spring", "svc/order", "knowledge/entries/backend/svc.order/OrderApp.md", [
                mk_e("app_main|svc/order/OrderApp.java|main|", "app_main", "svc/order/OrderApp.java", 4, 4, "OrderApp::main", "m:main", ""),
            ]),
            mk_g("web-order", "ts-vue", "web", "knowledge/entries/frontend/web/index.md", [
                mk_e("page_file|web/src/views/order/index.vue||", "page_file", "web/src/views/order/index.vue", 1, 4, "", "", "", "", "page_file"),
            ], tier="frontend"),
        ], "page_moves": {}}), encoding="utf-8")
        (ra / CARDS_NAME).write_text(json.dumps({"features": [
            {"id": "order-create", "title": "创建订单", "domain": "order", "entries": ["OrderController.java::create", "OrderController.java::remove"]},
            {"id": "order-list", "title": "查询列表", "entries": ["OrderController.java::list"]},
            {"id": "misc-ping", "title": "杂项探活", "entries": ["MiscController.java::ping"]},
            {"id": "fe-order", "title": "订单页", "tier": "frontend", "entries": ["web/src/views/order/index.vue"]},
        ], "skip": {"OrderApp.java::main": "启动类"}}), encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ra), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(ra), check=True)

        # check_registry bad_domain 校验
        bad_reg = {"features": [{"id": "x", "title": "X", "domain": "ghost", "entries": ["MiscController.java::ping"]}]}
        bad_ch = {"features": [{"id": "x", "title": "X", "domain": "Bad_Dom", "entries": ["MiscController.java::ping"]}]}
        _, probs_ws = check_registry(bad_reg, entry_groups(ra), ["frontend", "backend"], loaded_ws)
        _, probs_no = check_registry(bad_reg, entry_groups(ra), ["frontend", "backend"], None)
        _, probs_ch = check_registry(bad_ch, entry_groups(ra), ["frontend", "backend"], None)
        feats_ch = check_registry(bad_ch, entry_groups(ra), ["frontend", "backend"], None)[0]
        ok(bool(probs_ws["bad_domain"]) and not probs_no["bad_domain"] and not probs_ch["bad_domain"]
           and feats_ch[0]["domain"] == "Bad_Dom",
           "workspace: 登记表里的 domain 在有工作区时必须是工作区里的业务域 id；没有工作区时随便写（写成显示名也行），台账与索引按声明的记")

        # Repo A 跑 ledger --write（经 wiki.json 里的 workspace 自动找到工作区）
        rc_a, out_a = run_kw(["ledger", "--repo", str(ra), "--write"])
        doc_a = json.loads((ra / ledger.LEDGER_NAME).read_text(encoding="utf-8"))
        nodes_a = {n["id"]: n for n in doc_a["nodes"]}
        edges_a = doc_a["edges"]
        bel = {(e["from"], e["to"]): e["provenance"] for e in edges_a if e["rel"] == "belongs_to"}
        ok(rc_a == 0 and bel.get(("feature:order-create", "domain:order")) == "declared"
           and bel.get(("feature:order-list", "domain:order")) == "inferred"
           and doc_a["stats"]["no_domain"] == ["misc-ping"],
           "workspace: 台账 belongs_to 区分 declared 与 inferred，归不了的进 stats.no_domain（%s / %s）" % (bel, doc_a["stats"]["no_domain"]))
        # 不带工作区算出的 digest 与带工作区的一致（belongs_to 不让卡片过期）
        no_ws_doc = ledger.build(ra, sorted(ra_src), load_config(ra), load_registry(["java-spring", "ts-vue"]), open_graph(ra), ws=None)
        ok(no_ws_doc["features"]["order-create"]["digest"] == doc_a["features"]["order-create"]["digest"]
           and no_ws_doc["features"]["order-list"]["digest"] == doc_a["features"]["order-list"]["digest"],
           "workspace: 配上工作区产生 belongs_to 边时，功能依赖摘要不变（不让已盖戳的卡片误报过期）")
        # fetches：按具名导入收窄，只命中 createOrder (/order/create) 和 getPayStatus (/pay/status)，不误中未导入的 deleteOrder (/order/delete)
        fe_routes = sorted(e["to"] for e in edges_a if e["from"] == "feature:fe-order" and e["rel"] == "fetches")
        ok(fe_routes == ["entry:/legacy/ping", "entry:/misc/ping", "entry:/order/create", "entry:/pay/status"]
           and nodes_a["entry:/order/create"].get("features") == ["order-create"]
           and nodes_a["entry:/misc/ping"].get("features") == ["misc-ping"]
           and nodes_a["entry:/pay/status"].get("elsewhere") == ["repo-b"]
           and nodes_a["entry:/legacy/ping"].get("elsewhere") == ["repo-b"],
           "workspace: fetches 沿 ES import 与具名导入收窄命中本地路由与跨仓库路由，不误中同文件未导入的函数；"
           "先具名导入、后被整文件导入拓宽的文件接着走它自己的 import；对端仓库 wiki.json 的 extra_entries 手登记的 HTTP 入口种类也认（%s）" % fe_routes)
        # 跨仓库 elsewhere：PayApi.charge 在 Repo B 找到提供方
        ok(nodes_a["contract_method:PayApi.charge"].get("elsewhere") == ["repo-b"]
           and doc_a.get("cross_repo", {}).get("resolved") == ["contract_method:PayApi.charge"],
           "workspace: 本仓库无提供方的契约方法按路由串对到工作区里别的仓库（elsewhere=['repo-b']）")
        # 确定性：再跑一遍无变化
        rc_a2, out_a2 = run_kw(["ledger", "--repo", str(ra), "--write"])
        ok(rc_a2 == 0 and "无变化" in out_a2, "workspace: ledger --write 连跑两遍字节无变化")

        # resolve 认业务域（显示名、别名、id）
        rc_res, out_res = run_kw(["resolve", "--repo", str(ra), "订单中心"])
        ok(rc_res == 1 and "业务域 订单中心（`order`）" in out_res and "order-create" in out_res and "order-list" in out_res
           and "misc-ping" not in out_res,
           "workspace: resolve 认业务域显示名，列出声明与规则认出的全部功能（退出码 1 等人点名）")
        rc_res2, out_res2 = run_kw(["resolve", "--repo", str(ra), "交易"])
        ok(rc_res2 == 1 and "order-create" in out_res2, "workspace: resolve 也认业务域别名")
        ws_one = box / "ws-one.json"
        ws_one.write_text(json.dumps({"domains": [{"id": "order", "display": "订单中心", "packages": ["svc/nope/**"]}]},
                                     ensure_ascii=False), encoding="utf-8")
        rc_one, out_one = run_kw(["resolve", "--repo", str(ra), "--workspace", str(ws_one), "订单中心"])
        ok(rc_one == 0 and "业务域 订单中心" in out_one and "order-create" in out_one and "order-list" not in out_one,
           "workspace: 业务域词只对上一个功能、它的入口也都归了功能时 resolve 退出码 0——与按功能 id 点名同一条契约（rc=%s）" % rc_one)

        # cards + brief + 索引「业务域 → 卡片」+ 标签词表提醒不拦
        card_rel = "knowledge/cards/backend/svc.order/order-create.md"
        (ra / card_rel).parent.mkdir(parents=True, exist_ok=True)
        card_body = "---\nkind: feature_card\ncard: order-create\ntitle: 创建订单\ntags: [下单, 临时标签]\n---\n\n# 创建订单\n\n" + "\n\n".join(
            "## %d. %s\n\n见 [OrderController.java:L8-L9](../../../../svc/order/OrderController.java#L8-L9)。" % (i + 1, name)
            for i, name in enumerate(SECTIONS)) + "\n"
        (ra / card_rel).write_text(card_body, encoding="utf-8")
        rc_c1, out_c1 = run_kw(["cards", "--repo", str(ra), "--write"])
        ev_a = json.loads((ra / "knowledge/cards/evidence.json").read_text(encoding="utf-8"))
        idx_text = (ra / "knowledge/cards/index.md").read_text(encoding="utf-8")
        ok("order-create" in ev_a and "## 业务域 → 卡片" in idx_text and "订单中心" in idx_text and "order-create" in idx_text,
           "workspace: cards --write 盖戳不拦别名/词表外标签，卡片索引写出「业务域 → 卡片」")
        rc_c2, out_c2 = run_kw(["cards", "--repo", str(ra)])
        ok("「下单」是工作区词表「订单」的别名" in out_c2 and "「临时标签」不在工作区的词表里" in out_c2 and "没归业务域 3 个" in out_c2,
           "workspace: cards 状态表带标签词表提醒（不拦）并点名未声明 domain 的功能")
        rc_br, out_br = run_kw(["cards", "--repo", str(ra), "--brief", "order-list"])
        ok(rc_br == 0 and "工作区的词表" in out_br and "订单中心" in out_br and "规则认的" in out_br,
           "workspace: brief 带工作区词表与规则认出的业务域提示")
        # --workspace 的临时覆盖：同一次调用里索引的「业务域 → 卡片」按它算，自己不报自己落后
        ws_ov = box / "ws-override.json"
        ws_ov.write_text(json.dumps(dict(valid_ws, domains=[dict(d, display="订单域-覆盖") if d["id"] == "order" else d
                                                   for d in valid_ws["domains"]]), ensure_ascii=False), encoding="utf-8")
        run_kw(["cards", "--repo", str(ra), "--workspace", str(ws_ov), "--write"])
        idx_ov = (ra / "knowledge/cards/index.md").read_text(encoding="utf-8")
        rc_ov, out_ov = run_kw(["cards", "--repo", str(ra), "--workspace", str(ws_ov), "--json"])
        out_doc_ov = run_kw(["doctor", "--repo", str(ra), "--workspace", str(ws_ov)])[1]
        ok("- 订单域-覆盖：[`order-create`]" in idx_ov and json.loads(out_ov).get("index_stale") is False
           and "[ ok ] 卡片索引" in out_doc_ov,
           "workspace: cards --write --workspace 的临时覆盖进得了卡片索引的业务域名；同一份覆盖下空跑与体检都不报「索引落后」")
        run_kw(["cards", "--repo", str(ra), "--write"])      # 还原成 wiki.json 指的那份工作区算出来的索引

        # doctor 带工作区检查
        rc_doc, out_doc = run_kw(["doctor", "--repo", str(ra)])
        ok("[ ok ] 工作区" in out_doc and "demo-ws" in out_doc, "workspace: doctor 报出工作区状态")
        rc_doc_bad, out_doc_bad = run_kw(["doctor", "--repo", str(ra), "--workspace", str(box / "no-such.json")])
        ok(rc_doc_bad == 1 and "[FAIL] 工作区" in out_doc_bad, "workspace: 损坏或缺失的工作区让 doctor 报 FAIL")

        # 仓库子目录里跑、不给 --repo：照别的子命令上溯到仓库根出本仓库台账，不静默改走合并视图
        (ra / ledger.LEDGER_NAME).unlink()
        old_cwd = os.getcwd()
        try:
            os.chdir(str(ra / "svc" / "order"))
            rc_sub, out_sub = run_kw(["ledger", "--workspace", str(ws_file), "--write"])
        finally:
            os.chdir(old_cwd)
        ok(rc_sub == 0 and (ra / ledger.LEDGER_NAME).is_file() and "工作区合并台账" not in out_sub
           and not (box / ledger.WS_LEDGER).exists(),
           "workspace: 仓库子目录里 ledger --workspace（不给 --repo）出的是本仓库台账，不静默改走跨仓库合并视图（rc=%s）" % rc_sub)

        # 跨仓库合并视图：删掉两个仓的 .codegraph 后照跑（纯读已提交 JSON，不依赖索引）
        shutil.rmtree(str(ra / ".codegraph"), ignore_errors=True)
        shutil.rmtree(str(rb / ".codegraph"), ignore_errors=True)
        rc_m, out_m = run_kw(["ledger", "--merge", "--workspace", str(ws_file), "--write"])
        m_json = box / ledger.WS_LEDGER
        m_md = box / ledger.WS_LEDGER_MD
        ok(rc_m == 0 and m_json.is_file() and m_md.is_file(), "workspace: ledger --merge 不靠索引在工作区旁写出合并台账")
        mdoc = json.loads(m_json.read_text(encoding="utf-8"))
        ok(len(mdoc["cross_contracts"]) == 1 and mdoc["cross_contracts"][0]["from_repo"] == "repo-a"
           and mdoc["cross_contracts"][0]["to_repo"] == "repo-b" and mdoc["cross_contracts"][0]["to_features"] == ["pay-charge"],
           "workspace: 合并视图对齐跨仓库契约调用（repo-a:order-create → repo-b:pay-charge）")
        ok(sorted(x["route"] for x in mdoc["cross_fetches"]) == ["/legacy/ping", "/pay/status"]
           and {x["to_repo"] for x in mdoc["cross_fetches"]} == {"repo-b"}
           and {(x["from_repo"], x["from_feature"]) for x in mdoc["cross_fetches"]} == {("repo-a", "fe-order")},
           "workspace: 合并视图对齐跨仓库前端调后端（repo-a:fe-order → /pay/status、/legacy/ping（对端 extra_entries 手登记的入口种类）→ repo-b）")
        ok(mdoc["topics"]["topic:order_paid"]["publishers"] == ["repo-a:order-create"]
           and mdoc["topics"]["topic:order_paid"]["subscribers"] == ["repo-b:pay-charge"],
           "workspace: 合并视图把跨仓库同一主题的发布方与订阅方合到一起")
        ok(mdoc["tables"]["table:shared_log"]["writers"] == ["repo-a:order-create", "repo-b:pay-charge"]
           and mdoc["tables"]["table:local_only"]["writers"] == ["repo-a:order-create"]
           and mdoc["tables"]["db_b.local_only"]["writers"] == ["repo-b:pay-charge"],
           "workspace: 合并视图按 identity 覆盖把不同库的同名表拆开、没覆盖的同名表归到一起（%s）" % list(mdoc["tables"]))
        ok(mdoc["domains"]["order"]["features"] == ["repo-a:fe-order", "repo-a:order-create", "repo-a:order-list"]
           and mdoc["domains"]["pay"]["features"] == ["repo-b:pay-charge"],
           "workspace: 合并视图按业务域汇总跨仓库功能")
        # 合并视图只认显式的 --merge：非仓库目录里不带 --merge 也不静默改走合并，报一句话指路（退出码 3）
        old_cwd = os.getcwd()
        try:
            os.chdir(str(box))
            rc_nm, out_nm = run_kw(["ledger", "--workspace", str(ws_file)])
        finally:
            os.chdir(old_cwd)
        ok(rc_nm == 3 and "--merge" in out_nm,
           "workspace: 非仓库目录里 ledger --workspace 不带 --merge 退出码 3 并指路加 --merge，不自动改走合并视图（%s）" % out_nm.strip()[:60])
        rc_fe, out_fe = run_kw(["ledger", "--merge", "--workspace", str(ws_file), "--feature", "order-create"])
        ok(rc_fe == 3 and "不看单个功能" in out_fe,
           "workspace: --merge 与 --feature 同用报错退出 3——合并视图不看单个功能，不悄悄忽略 --feature（%s）" % out_fe.strip()[:60])
    finally:
        shutil.rmtree(str(box), ignore_errors=True)
        LINE_CACHE.clear()


def _t_rules(ok):
    """架构治理规则（6 种内置规则 + 基线冻结 + CI 无索引模式 + doctor 汇总 + Feign 跨进程边界不串表）。"""
    import subprocess
    try:
        from . import ledger, rules
        RULES_BASELINE = rules.RULES_BASELINE
    except ImportError:
        ok(False, "rules: 缺 scripts/kw/rules.py 或 scripts/kw/ledger.py")
        return

    box = Path(tempfile.mkdtemp(prefix="kw-selftest-rules-"))
    try:
        ra, rb = box / "repo-a", box / "repo-b"
        ws_file = box / "kw-workspace.json"
        ws_doc = {
            "name": "rules-ws",
            "domains": [
                {"id": "order", "display": "订单", "packages": ["svc/order/**"]},
                {"id": "pay", "display": "支付", "packages": ["svc/pay/**"]},
            ],
            "repos": [{"id": "repo-a", "path": "./repo-a"}, {"id": "repo-b", "path": "./repo-b"}],
            "identity": {"repo-b:table:split_tbl": "db_b.split_tbl"},
            "rules": {"role_edges_denied": {"pairs": [["adapter_in", "persistence"]]}},
        }
        ws_file.write_text(json.dumps(ws_doc, ensure_ascii=False, indent=2), encoding="utf-8")

        def run_kw(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = main(argv)
            return rc, buf.getvalue()

        def init_git(repo):
            repo.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=str(repo), check=True)

        # Repo B：只有已提交的 ledger.json（提供 RemoteApi.ok、订阅 cross_topic、写 shared_tbl 和 split_tbl）
        rb.mkdir(parents=True, exist_ok=True)
        (rb / "knowledge").mkdir(parents=True, exist_ok=True)
        (rb / ledger.LEDGER_NAME).write_text(json.dumps({
            "kw_version": KW_VERSION, "ontology_version": 1, "call_depth": 3,
            "nodes": [
                {"id": "contract_method:RemoteApi.ok", "type": "contract_method", "name": "RemoteApi.ok",
                 "trigger": "GET /rpc-api/remote/ok", "provider": {"handler": "RemoteApiImpl::ok"}},
                {"id": "topic:cross_topic", "type": "topic", "name": "cross_topic"},
                {"id": "table:shared_tbl", "type": "table", "name": "shared_tbl"},
                {"id": "table:split_tbl", "type": "table", "name": "split_tbl"},
            ],
            "edges": [
                {"from": "feature:b-feat", "rel": "provides", "to": "contract_method:RemoteApi.ok", "provenance": "extracted", "evidence": []},
                {"from": "feature:b-feat", "rel": "subscribes", "to": "topic:cross_topic", "provenance": "extracted", "evidence": []},
                {"from": "feature:b-feat", "rel": "writes", "to": "table:shared_tbl", "provenance": "inferred", "evidence": []},
                {"from": "feature:b-feat", "rel": "writes", "to": "table:split_tbl", "provenance": "inferred", "evidence": []},
            ],
            "features": {"b-feat": {"title": "远端功能", "digest": "a", "systems": ["PayApp"], "domain": "支付", "edges": 4}},
            "unresolved": [], "stats": {"unused": [], "unconsumed": [], "unlinked": [], "no_provider": [], "no_domain": []},
        }), encoding="utf-8")

        # Repo A：真实文件 + 最小索引（Controller 直接调 Mapper 触发 role_edges_denied；同时验证 Feign 调用不穿进服务端实现写表）
        init_git(ra)
        ra_src = {
            "svc/order/OrderController.java": "package svc.order;\n@RestController\npublic class OrderController {\n  private OrderMapper orderMapper;\n  @GetMapping(\"/order/a\")\n  public String bad() {\n    orderMapper.selectById(1L);\n    return \"ok\";\n  }\n}\n",
            "svc/order/OrderMapper.java": "package svc.order;\npublic interface OrderMapper extends BaseMapper<OrderDO> {\n  void selectById(Long id);\n}\n",
            "svc/order/OrderDO.java": "package svc.order;\n@TableName(\"orders\")\npublic class OrderDO {}\n",
        }
        for rel, body in ra_src.items():
            (ra / rel).parent.mkdir(parents=True, exist_ok=True)
            (ra / rel).write_text(body, encoding="utf-8")
        (ra / "knowledge").mkdir(parents=True, exist_ok=True)
        (ra / CONFIG_NAME).write_text(json.dumps({
            "stacks": ["java-spring"],
            "modules": [{"path": "svc/order", "stacks": ["java-spring"]}],
            "tiers": [{"id": "backend", "display": "后端", "match": ["**"]}],
            "workspace": "../kw-workspace.json",
        }), encoding="utf-8")
        (ra / ".codegraph").mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(ra / ".codegraph" / "codegraph.db"))
        db.executescript("""
            create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                                start_line integer, end_line integer, signature text, docstring text, decorators text);
            create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
            create table files (path text, language text, generated integer);
            create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
            create table project_metadata (key text, value text);
        """)
        sure = '{"confidence":0.9,"resolvedBy":"instance-method"}'
        for row in [
            ("c:ctrl", "class", "OrderController", "svc/order/OrderController.java", "java", 2, 10, ""),
            ("m:bad", "method", "bad", "svc/order/OrderController.java", "java", 5, 9, "String ()"),
            ("i:map", "interface", "OrderMapper", "svc/order/OrderMapper.java", "java", 2, 4, ""),
            ("m:sel", "method", "selectById", "svc/order/OrderMapper.java", "java", 3, 3, "void (Long id)"),
            ("c:do", "class", "OrderDO", "svc/order/OrderDO.java", "java", 2, 3, ""),
        ]:
            db.execute("insert into nodes values (?, ?, ?, '', ?, ?, ?, ?, ?, '', '[]')", row)
        db.execute("insert into edges values ('c:ctrl', 'm:bad', 'contains', ?, 5, 0, 'static')", (sure,))
        db.execute("insert into edges values ('i:map', 'm:sel', 'contains', ?, 3, 0, 'static')", (sure,))
        db.execute("insert into edges values ('m:bad', 'm:sel', 'calls', ?, 7, 0, 'static')", (sure,))
        for rel in sorted(ra_src):
            db.execute("insert into files values (?, 'java', 0)", (rel,))
        db.execute("insert into project_metadata values ('index_state', 'complete')")
        db.commit()
        db.close()

        # 缺 ledger.json 时退 3
        rc_miss, out_miss = run_kw(["rules", "--repo", str(ra)])
        ok(rc_miss == 3 and "ledger" in out_miss, "rules: 缺少 ledger.json 时一句话提示先跑 ledger --write，退出码 3")

        # 写一份覆盖全部 6 条规则（含正反用例）的 ledger.json
        base_ledger = {
            "kw_version": KW_VERSION, "ontology_version": 1, "call_depth": 3,
            "nodes": [
                {"id": "contract:DeadApi", "type": "contract", "name": "DeadApi"},
                {"id": "contract:ExtApi", "type": "contract", "name": "ExtApi", "url": "https://ext.example.com"},
                {"id": "contract:RemoteApi", "type": "contract", "name": "RemoteApi"},
                {"id": "contract_method:DeadApi.unusedOne", "type": "contract_method", "name": "DeadApi.unusedOne", "contract": "contract:DeadApi", "evidence": ["svc/order/DeadApi.java", 5, 5]},
                {"id": "contract_method:DeadApi.unconsumedOnly", "type": "contract_method", "name": "DeadApi.unconsumedOnly", "contract": "contract:DeadApi"},
                {"id": "contract_method:DeadApi.ghostCall", "type": "contract_method", "name": "DeadApi.ghostCall", "contract": "contract:DeadApi", "trigger": "GET /rpc-api/ghost"},
                {"id": "contract_method:ExtApi.ping", "type": "contract_method", "name": "ExtApi.ping", "contract": "contract:ExtApi", "trigger": "GET /ext/ping"},
                {"id": "contract_method:RemoteApi.ok", "type": "contract_method", "name": "RemoteApi.ok", "contract": "contract:RemoteApi", "trigger": "GET /rpc-api/remote/ok"},
                {"id": "topic:only_pub", "type": "topic", "name": "only_pub"},
                {"id": "topic:cross_topic", "type": "topic", "name": "cross_topic"},
                {"id": "topic:unresolved:dynTopic", "type": "topic", "name": "unresolved:dynTopic"},
                {"id": "table:shared_tbl", "type": "table", "name": "shared_tbl"},
                {"id": "table:split_tbl", "type": "table", "name": "split_tbl"},
            ],
            "edges": [
                {"from": "feature:f-ok", "rel": "belongs_to", "to": "domain:order", "provenance": "declared", "evidence": []},
                {"from": "feature:f-inferred", "rel": "belongs_to", "to": "domain:order", "provenance": "inferred", "evidence": []},
                {"from": "feature:f-ok", "rel": "consumes", "to": "contract_method:DeadApi.ghostCall", "provenance": "inferred", "evidence": [["svc/order/OrderController.java", 7, 7]]},
                {"from": "feature:f-ok", "rel": "consumes", "to": "contract_method:ExtApi.ping", "provenance": "inferred", "evidence": []},
                {"from": "feature:f-ok", "rel": "consumes", "to": "contract_method:RemoteApi.ok", "provenance": "inferred", "evidence": []},
                {"from": "feature:f-ok", "rel": "publishes", "to": "topic:only_pub", "provenance": "extracted", "evidence": []},
                {"from": "feature:f-ok", "rel": "publishes", "to": "topic:cross_topic", "provenance": "extracted", "evidence": []},
                {"from": "feature:f-ok", "rel": "publishes", "to": "topic:unresolved:dynTopic", "provenance": "extracted", "evidence": []},
                {"from": "feature:f-ok", "rel": "writes", "to": "table:shared_tbl", "provenance": "inferred", "evidence": []},
                {"from": "feature:f-ok", "rel": "writes", "to": "table:split_tbl", "provenance": "inferred", "evidence": []},
            ],
            "features": {
                "f-ok": {"title": "有域功能", "digest": "a", "systems": ["OrderApp"], "domain": "订单", "edges": 8},
                "f-inferred": {"title": "推域功能", "digest": "b", "systems": ["OrderApp"], "domain": "订单", "edges": 1},
                "f-nodom": {"title": "无域功能", "digest": "c", "systems": ["OrderApp"], "domain": "", "edges": 0},
            },
            "unresolved": [],
            "stats": {
                "unused": ["contract_method:DeadApi.unusedOne"],
                "unconsumed": ["contract_method:DeadApi.unconsumedOnly"],
                "unlinked": [],
                "no_provider": ["contract_method:DeadApi.ghostCall", "contract_method:ExtApi.ping", "contract_method:RemoteApi.ok"],
                "no_domain": ["f-nodom"],
            },
        }
        (ra / ledger.LEDGER_NAME).write_text(json.dumps(base_ledger), encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(ra), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(ra), check=True)

        # 1. 空跑：6 条规则各自命中预期且无误报，退出码 1
        rc1, out1 = run_kw(["rules", "--repo", str(ra), "--json"])
        j1 = json.loads(out1)
        by_r = {r: [f["target"] for f in j1["new"] if f["rule"] == r] for r in j1["ran"]}
        ok(rc1 == 1 and len(j1["ran"]) == 6 and not j1["skipped"],
           "rules: 有索引时 6 条规则全部执行，未冻基线有违规时退出码 1（rc=%s, ran=%s）" % (rc1, j1["ran"]))
        ok(by_r["feature_has_domain"] == ["f-nodom"],
           "rules: feature_has_domain 只报未归域功能，不误报声明或规则推得的（%s）" % by_r["feature_has_domain"])
        ok(by_r["contract_unused"] == ["contract_method:DeadApi.unusedOne"],
           "rules: contract_unused 只报 stats.unused，绝不误报 unconsumed（%s）" % by_r["contract_unused"])
        ok(by_r["contract_unresolved"] == ["contract_method:DeadApi.ghostCall"],
           "rules: contract_unresolved 报无提供方的调出契约，放行工作区他仓提供的与带直连 url 的外部客户端（%s）" % by_r["contract_unresolved"])
        ok(by_r["topic_one_sided"] == ["topic:only_pub"],
           "rules: topic_one_sided 报单侧主题，跨仓库凑齐 pub+sub 的不报，unresolved 动态名跳过（%s）" % by_r["topic_one_sided"])
        ok(by_r["table_multi_writer"] == ["table:shared_tbl"],
           "rules: table_multi_writer 报多系统写的共享表，按 identity 拆开的同名表不误报（%s）" % by_r["table_multi_writer"])
        ok(by_r["role_edges_denied"] == ["svc/order/OrderController.java::bad->svc/order/OrderMapper.java::selectById"],
           "rules: role_edges_denied 按本体概念 adapter_in → persistence 抓出 Controller 直调 Mapper（%s）" % by_r["role_edges_denied"])

        # require_declared 参数与未知规则报错
        ws_req = dict(ws_doc, rules={"feature_has_domain": {"require_declared": True}})
        ws_req_f = box / "ws-req.json"
        ws_req_f.write_text(json.dumps(ws_req), encoding="utf-8")
        _, out_req = run_kw(["rules", "--repo", str(ra), "--workspace", str(ws_req_f), "--json"])
        j_req = json.loads(out_req)
        ok(sorted(f["target"] for f in j_req["new"] if f["rule"] == "feature_has_domain") == ["f-inferred", "f-nodom"],
           "rules: feature_has_domain 的 require_declared=true 把仅推断未声明的也报出来")
        ws_bad_f = box / "ws-bad.json"
        ws_bad_f.write_text(json.dumps({"rules": {"no_such_rule": {}}}), encoding="utf-8")
        rc_bad, out_bad = run_kw(["rules", "--repo", str(ra), "--workspace", str(ws_bad_f)])
        ok(rc_bad == 3 and "不认识的规则" in out_bad, "rules: 工作区写了不认识的规则名直接报错（退出码 3）")
        ws_prm = box / "ws-params.json"
        for rule, prm, hint in (("feature_has_domain", {"enabled": 0}, "布尔"), ("feature_has_domain", {"enabled": "false"}, "布尔"),
                                ("feature_has_domain", {"enabled": []}, "布尔"), ("feature_has_domain", {"enabled": None}, "布尔"),
                                ("feature_has_domain", {"require_declared": "yes"}, "布尔"),
                                ("feature_has_domain", {"require_declaredd": True}, "不认识"),
                                ("table_multi_writer", {"scope": "module"}, "scope"),
                                ("role_edges_denied", {"pairs": [["adapter_in"]]}, "pairs")):
            ws_prm.write_text(json.dumps({"rules": {rule: prm}}), encoding="utf-8")
            rc_prm, out_prm = run_kw(["rules", "--repo", str(ra), "--workspace", str(ws_prm)])
            ok(rc_prm == 3 and hint in out_prm and prm and True,
               "rules: 规则参数 %s.%s 写坏了报错退出 3（%s）——不悄悄当成开着或用默认值（%s）"
               % (rule, next(iter(prm)), hint, out_prm.strip()[:70]))
        ws_prm.write_text(json.dumps({"rules": {"feature_has_domain": {"enabled": False}}}), encoding="utf-8")
        _, out_off = run_kw(["rules", "--repo", str(ra), "--workspace", str(ws_prm), "--json"])
        j_off = json.loads(out_off)
        ok("feature_has_domain" not in j_off["ran"] and not [f for f in j_off["new"] if f["rule"] == "feature_has_domain"],
           "rules: enabled: false 的规则不跑，也不把基线里它冻住的项判成已消除")

        # 2. 参数防呆：--write 不带 --freeze、--json 与 --write 同用
        ok(run_kw(["rules", "--repo", str(ra), "--write"])[0] == 3
           and run_kw(["rules", "--repo", str(ra), "--freeze", "--write", "--json"])[0] == 3,
           "rules: --write 不带 --freeze 或与 --json 同用都报错退出 3")

        # 3. doctor 冻结前报 warn（还没冻基线）
        _, doc_pre = run_kw(["doctor", "--repo", str(ra)])
        ok("[warn] 治理规则" in doc_pre and "还没冻基线" in doc_pre, "rules / doctor: 冻结前体检提醒还没冻基线")

        # 4. --freeze 预览不落盘 → --freeze --write 落盘 → 再跑零改动 → 规则检查退出 0
        rc_fp, _ = run_kw(["rules", "--repo", str(ra), "--freeze"])
        ok(rc_fp == 0 and not (ra / RULES_BASELINE).exists(), "rules: --freeze 不带 --write 只预览不写基线文件")
        rc_fw, out_fw = run_kw(["rules", "--repo", str(ra), "--freeze", "--write"])
        rc_fw2, out_fw2 = run_kw(["rules", "--repo", str(ra), "--freeze", "--write"])
        ok(rc_fw == 0 and (ra / RULES_BASELINE).is_file() and rc_fw2 == 0 and "无变化" in out_fw2,
           "rules: --freeze --write 落盘 rules-baseline.json，连跑两遍字节无变化")
        rc_ok, out_ok = run_kw(["rules", "--repo", str(ra)])
        _, doc_ok = run_kw(["doctor", "--repo", str(ra)])
        ok(rc_ok == 0 and "新增 0 条" in out_ok and "[ ok ] 治理规则" in doc_ok,
           "rules / doctor: 冻结后空跑退出码 0，体检治理规则行变 ok")

        # 5. CI 无索引模式：删 .codegraph 后照常跑前 5 条，跳过 role_edges_denied 且不误删它已冻住的基线
        shutil.rmtree(str(ra / ".codegraph"), ignore_errors=True)
        rc_ci, out_ci = run_kw(["rules", "--repo", str(ra), "--json"])
        j_ci = json.loads(out_ci)
        ok(rc_ci == 0 and "role_edges_denied" in j_ci["skipped"] and len(j_ci["ran"]) == 5 and j_ci["resolved"] == [],
           "rules: 删 .codegraph（CI 模式）前 5 条照跑退出 0，跳过 role_edges_denied 且不把其基线判成已消除")
        # CI 模式下再 freeze 也不丢 role_edges_denied 已冻住的键
        run_kw(["rules", "--repo", str(ra), "--freeze", "--write"])
        bl = json.loads((ra / RULES_BASELINE).read_text(encoding="utf-8"))
        ok(any(x["rule"] == "role_edges_denied" for x in bl["frozen"]),
           "rules: 无索引时重冻基线保留被跳过规则原有的冻结项")

        # 6. 新增一条违规 → 退出码 1、doctor 变 warn；消除一条旧违规 → 进 resolved
        tweaked = json.loads(json.dumps(base_ledger))
        tweaked["features"]["f-new-bad"] = {"title": "新增无域", "digest": "d", "systems": ["OrderApp"], "domain": "", "edges": 0}
        tweaked["stats"]["unused"] = []
        (ra / ledger.LEDGER_NAME).write_text(json.dumps(tweaked), encoding="utf-8")
        rc_new, out_new = run_kw(["rules", "--repo", str(ra), "--json"])
        rc_new_txt, out_new_txt = run_kw(["rules", "--repo", str(ra)])
        j_new = json.loads(out_new)
        _, doc_new = run_kw(["doctor", "--repo", str(ra)])
        ok(rc_new == 1 and rc_new_txt == 1 and "新增 1 条" in out_new_txt
           and [f["target"] for f in j_new["new"]] == ["f-new-bad"]
           and j_new["resolved"] == ["contract_unused|contract_method:DeadApi.unusedOne"]
           and "[warn] 治理规则" in doc_new and "新增 1 条" in doc_new,
           "rules / doctor: 新增违规（文本与 --json 都）退出码 1 并报新增明细，已消除项进 resolved，体检提醒新增 1 条")

        # 7. 基线文件损坏 → 报错退出 3，doctor 报 FAIL
        (ra / RULES_BASELINE).write_text("{坏了", encoding="utf-8")
        rc_brk, _ = run_kw(["rules", "--repo", str(ra)])
        _, doc_brk = run_kw(["doctor", "--repo", str(ra)])
        ok(rc_brk == 3 and "[FAIL] 治理规则" in doc_brk, "rules / doctor: 损坏的基线文件让 rules 退出 3、doctor 报 FAIL")

        # 8. 契约边界不串表：A 系统经 @FeignClient 调 B 系统的 Impl，reach 停在契约接口，不把 B 写的表算成 A 直接写
        rc_rpc = box / "rpc-mono"
        init_git(rc_rpc)
        rpc_src = {
            "svc/a/AppA.java": "package svc.a;\n@SpringBootApplication\npublic class AppA {\n  public static void main(String[] a) {}\n}\n",
            "svc/a/ACtrl.java": "package svc.a;\n@RestController\npublic class ACtrl {\n  private BApi bApi;\n  @GetMapping(\"/a/go\")\n  public String go() {\n    return bApi.save();\n  }\n}\n",
            "svc/b/AppB.java": "package svc.b;\n@SpringBootApplication\npublic class AppB {\n  public static void main(String[] a) {}\n}\n",
            "svc/b/BApi.java": "package svc.b;\n@FeignClient(name = \"b-srv\")\npublic interface BApi {\n  @PostMapping(\"/rpc-api/b/save\")\n  String save();\n}\n",
            "svc/b/BApiImpl.java": "package svc.b;\n@RestController\npublic class BApiImpl implements BApi {\n  private BMapper bm;\n  @Override\n  public String save() {\n    bm.insert(1);\n    return \"ok\";\n  }\n}\n",
            "svc/b/BDO.java": "package svc.b;\n@TableName(\"b_tbl\")\npublic class BDO {}\n",
            "svc/b/BMapper.java": "package svc.b;\npublic interface BMapper extends BaseMapper<BDO> {}\n",
        }
        for rel, body in rpc_src.items():
            (rc_rpc / rel).parent.mkdir(parents=True, exist_ok=True)
            (rc_rpc / rel).write_text(body, encoding="utf-8")
        (rc_rpc / "knowledge/entries").mkdir(parents=True, exist_ok=True)
        (rc_rpc / CONFIG_NAME).write_text(json.dumps({
            "stacks": ["java-spring"],
            "modules": [{"path": "svc/a", "stacks": ["java-spring"]}, {"path": "svc/b", "stacks": ["java-spring"]}],
            "tiers": [{"id": "backend", "display": "后端", "match": ["**"]}], "call_depth": 3,
        }), encoding="utf-8")
        (rc_rpc / ".codegraph").mkdir(parents=True, exist_ok=True)
        db2 = sqlite3.connect(str(rc_rpc / ".codegraph" / "codegraph.db"))
        db2.executescript("""
            create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                                start_line integer, end_line integer, signature text, docstring text, decorators text);
            create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
            create table files (path text, language text, generated integer);
            create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
            create table project_metadata (key text, value text);
        """)
        for row in [
            ("c:aa", "class", "AppA", "svc/a/AppA.java", "java", 2, 5, ""),
            ("m:am", "method", "main", "svc/a/AppA.java", "java", 4, 4, ""),
            ("c:ac", "class", "ACtrl", "svc/a/ACtrl.java", "java", 2, 9, ""),
            ("m:go", "method", "go", "svc/a/ACtrl.java", "java", 5, 8, "String ()"),
            ("c:bb", "class", "AppB", "svc/b/AppB.java", "java", 2, 5, ""),
            ("m:bm0", "method", "main", "svc/b/AppB.java", "java", 4, 4, ""),
            ("i:ba", "interface", "BApi", "svc/b/BApi.java", "java", 2, 6, ""),
            ("m:bs", "method", "save", "svc/b/BApi.java", "java", 4, 5, "String ()"),
            ("c:bi", "class", "BApiImpl", "svc/b/BApiImpl.java", "java", 2, 10, ""),
            ("f:bm", "field", "bm", "svc/b/BApiImpl.java", "java", 4, 4, "BMapper bm"),
            ("m:bis", "method", "save", "svc/b/BApiImpl.java", "java", 5, 9, "String ()"),
            ("c:bdo", "class", "BDO", "svc/b/BDO.java", "java", 2, 3, ""),
            ("i:bmap", "interface", "BMapper", "svc/b/BMapper.java", "java", 2, 2, ""),
        ]:
            db2.execute("insert into nodes values (?, ?, ?, '', ?, ?, ?, ?, ?, '', '[]')", row)
        for s_id, t_id, k_id, ln in [
            ("c:aa", "m:am", "contains", 4), ("c:ac", "m:go", "contains", 5),
            ("c:bb", "m:bm0", "contains", 4), ("i:ba", "m:bs", "contains", 5),
            ("c:bi", "f:bm", "contains", 4), ("c:bi", "m:bis", "contains", 5), ("c:bi", "i:ba", "implements", 3),
            ("m:go", "m:bs", "calls", 7), ("m:bs", "m:bis", "calls", 5),
        ]:
            db2.execute("insert into edges values (?, ?, ?, ?, ?, 0, 'static')", (s_id, t_id, k_id, sure, ln))
        for rel in sorted(rpc_src):
            db2.execute("insert into files values (?, 'java', 0)", (rel,))
        db2.execute("insert into project_metadata values ('index_state', 'complete')")
        db2.commit()
        db2.close()
        def mk_e(eid, kind, fp, ln, eln, h, hid, tr, src="codegraph"):
            return {"id": eid, "kind": kind, "file": fp, "line": ln, "end_line": eln, "handler": h, "handler_id": hid,
                    "trigger": tr, "signature": "String ()", "source": src, "title": "", "has_doc": False, "container": False}
        def mk_g(gid, mod, page, es):
            return {"id": gid, "stack": "java-spring", "module": mod, "tier": "backend", "group": gid, "group_name": gid,
                    "title": gid, "file": es[0]["file"], "files": [es[0]["file"]], "page": page, "entries": es}
        (rc_rpc / ENTRIES_NAME).write_text(json.dumps({"kw_version": KW_VERSION, "groups": [
            mk_g("ACtrl", "svc/a", "knowledge/entries/backend/svc.a/ACtrl.md", [mk_e("http|a", "http_route", "svc/a/ACtrl.java", 5, 8, "ACtrl::go", "m:go", "GET /a/go")]),
            mk_g("AppA", "svc/a", "knowledge/entries/backend/svc.a/AppA.md", [mk_e("app|a", "app_main", "svc/a/AppA.java", 4, 4, "AppA::main", "m:am", "")]),
            mk_g("BApiImpl", "svc/b", "knowledge/entries/backend/svc.b/BApiImpl.md", [mk_e("http|b", "http_route", "svc/b/BApiImpl.java", 5, 9, "BApiImpl::save", "m:bis", "POST /rpc-api/b/save", "codegraph:feign")]),
            mk_g("AppB", "svc/b", "knowledge/entries/backend/svc.b/AppB.md", [mk_e("app|b", "app_main", "svc/b/AppB.java", 4, 4, "AppB::main", "m:bm0", "")]),
        ], "page_moves": {}}), encoding="utf-8")
        (rc_rpc / CARDS_NAME).write_text(json.dumps({"features": [
            {"id": "feat-a", "title": "A功能", "entries": ["ACtrl.java::go"]},
            {"id": "feat-b", "title": "B功能", "entries": ["BApiImpl.java::save"]},
        ], "skip": {"AppA.java::main": "启动类", "AppB.java::main": "启动类"}}), encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(rc_rpc), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(rc_rpc), check=True)
        run_kw(["ledger", "--repo", str(rc_rpc), "--write"])
        rdoc = json.loads((rc_rpc / ledger.LEDGER_NAME).read_text(encoding="utf-8"))
        writers_b = sorted(e["from"] for e in rdoc["edges"] if e["rel"] == "writes" and e["to"] == "table:b_tbl")
        consumes_a = sorted(e["to"] for e in rdoc["edges"] if e["from"] == "feature:feat-a" and e["rel"] == "consumes")
        ok(consumes_a == ["contract_method:BApi.save"] and writers_b == ["feature:feat-b"]
           and rules._check_table_multi_writer(rdoc, None, "rpc-mono", [], {}) == [],
           "ledger / rules: reach 停在 @FeignClient 契约接口，调出方记 consumes 但不穿进服务端实现误算成直接写表（writers=%s）" % writers_b)
    finally:
        shutil.rmtree(str(box), ignore_errors=True)
        LINE_CACHE.clear()


def _t_review_fix(ok):
    """2026-12-12 max 审查回修里不依赖仓库的几条（手写的数据，不依赖夹具仓与索引）。"""
    try:
        from . import brief, entries, ledger, workspace
        from .render import OPENWIKI_IGNORE
    except ImportError:
        ok(False, "review-fix: 缺 scripts/kw/ledger.py 或 scripts/kw/workspace.py")
        return
    from . import util as _u
    box = Path(tempfile.mkdtemp(prefix="kw-selftest-fix-"))
    try:
        # brief.ledger_section：行数到上限后不再发空节头
        (box / getattr(_u, "LEDGER_NAME", "knowledge/ledger.json")).parent.mkdir(parents=True, exist_ok=True)
        (box / getattr(_u, "LEDGER_NAME", "knowledge/ledger.json")).write_text(json.dumps({
            "features": {"f": {"title": "F", "digest": "x", "systems": [], "domain": "", "edges": 85}},
            "nodes": ([{"id": "contract_method:C.m%d" % i, "type": "contract_method", "name": "C.m%d" % i} for i in range(65)]
                      + [{"id": "table:t%d" % i, "type": "table", "name": "t%d" % i} for i in range(15)]
                      + [{"id": "topic:p%d" % i, "type": "topic", "name": "p%d" % i} for i in range(5)]),
            "edges": [{"from": "feature:f", "rel": rel, "to": "%s:%s" % (pre, name), "provenance": "inferred", "depth": 1,
                       "evidence": [["a.java", 1, 1]]}
                      for rel, pre, names in (("consumes", "contract_method", ["C.m%d" % i for i in range(65)]),
                                              ("reads", "table", ["t%d" % i for i in range(15)]),
                                              ("publishes", "topic", ["p%d" % i for i in range(5)])) for name in names],
        }), encoding="utf-8")
        text = "\n".join(brief.ledger_section(box, {"id": "f"}))
        heads = [ln for ln in text.split("\n") if ln.startswith("### ")]
        ok(heads == ["### 调出契约（65）"] and "只列了前 60 条，另有 25 条" in text,
           "review-fix: brief 的依赖台账一节行数到上限后不再发空节头（以前「读表（15）」这类节头下面一行都没有；%s）" % heads)

        # 星号 static import 的裸名：恰好一个被导入的类里有定义才算它的，几个类都定义了同名常量就不猜
        star = box / "star"
        star_files = ["demo/CacheA.java", "demo/CacheB.java", "demo/StarUser.java", "demo/StarTwo.java"]
        for rel, body in zip(star_files, [
                "package demo;\n\npublic interface CacheA {\n\n    String USER_CACHE = \"user:cache\";\n    String BOTH = \"a\";\n}\n",
                "package demo;\n\npublic interface CacheB {\n\n    String BOTH = \"b\";\n}\n",
                "package demo;\n\nimport static demo.CacheA.*;\n\npublic class StarUser {\n    @Cacheable(cacheNames = USER_CACHE)\n    public String x() {\n        return null;\n    }\n}\n",
                "package demo;\n\nimport static demo.CacheA.*;\nimport static demo.CacheB.*;\n\npublic class StarTwo {\n    @Cacheable(cacheNames = BOTH)\n    public String x() {\n        return null;\n    }\n}\n"]):
            (star / rel).parent.mkdir(parents=True, exist_ok=True)
            (star / rel).write_text(body, encoding="utf-8")
        consts = entries.constants(star, star_files)
        ok(entries.constant_value("USER_CACHE", consts, star, "demo/StarUser.java", star_files) == "user:cache"
           and entries.constant_value("BOTH", consts, star, "demo/StarTwo.java", star_files) is None,
           "review-fix: `import static a.b.C.*;` 之后裸写的常量名解得出来（以前只把常量表装进来、裸名接不上，一律进 unresolved）；"
           "两个星号导入的类都定义了同名常量就不猜")

        # 带 $ 的变量名 / 类型名进得了调用点正则
        rx = getattr(ledger, "_names_rx", None)
        call = rx(["$http", "api"], call=True) if rx else None
        ok(call is not None and call.search(' return $http.get("/x");') is not None and call.search("api.get(") is not None
           and call.search("$api.get(") is None and call.search("xapi.get(") is None
           and rx(["$http"]).search("private HttpClient $http;") is not None,
           "review-fix: 调用点正则认得带 $ 的变量名（Java / JS 的合法标识符；以前 $ 被当成行尾锚点，走这种变量的事实整段漏掉）")

        # 工作区：跨域重名的 id / 显示名 / 别名在读进来时就拦下；按名字查业务域撞上几个域时不猜
        overlap = {"domains": [{"id": "user", "display": "用户", "aliases": ["账号"]},
                               {"id": "auth", "display": "认证", "aliases": ["账号"]}]}
        probs = workspace.shape_problems(overlap)
        ok(any("共用名字" in m and "账号" in m for m in probs) and workspace.lookup(overlap, "账号") is None
           and workspace.lookup(overlap, "用户") == "user",
           "review-fix: 两个业务域共用一个别名时工作区读进来就报错，lookup 撞上几个域时不猜（%s）" % probs)
        half = {"domains": [{"id": "order", "display": "订单", "packages": ["svc/order/**"]}]}
        ok(workspace.match_domain(half, ["svc/order/A.java", "svc/other/B.java"], "其他")[0] is None
           and workspace.match_domain(half, ["svc/order/A.java", "svc/order/B.java", "svc/other/C.java"], "其他") == ("order", "packages"),
           "review-fix: match_domain 要的是严格过半——恰好一半入口落在域里不替人起草（以前 >= 把平票也算过半）")

        # OpenWiki 的忽略清单：机器写的规则基线与 ledger.json 同类
        ok("knowledge/rules-baseline.json" in OPENWIKI_IGNORE and "knowledge/ledger.json" in OPENWIKI_IGNORE,
           "review-fix: .openwikiignore 也忽略 knowledge/rules-baseline.json（纯引擎产物，与 ledger.json 同类）")
    finally:
        shutil.rmtree(str(box), ignore_errors=True)
        LINE_CACHE.clear()


def _t_infra(ok):
    """基础设施与公共工具清单（kw.py infra）：Java/TS/Python 扫描、公共库识别、infra-notes 生效区合并与漂移检查。"""
    from .infra import infra_drifted
    from .render import OPENWIKI_IGNORE
    from .util import BUILTIN_IGNORE, INFRA_MD, INFRA_NAME, INFRA_NOTES

    box = Path(tempfile.mkdtemp(prefix="kw-selftest-infra-"))
    try:
        (box / "src/main/java/com/demo/util").mkdir(parents=True)
        (box / "src/main/java/com/demo/util/DateUtils.java").write_text(
            "package com.demo.util;\n/** 日期格式化工具 */\npublic class DateUtils {\n"
            "    /** 按 yyyy-MM-dd 格式化 */\n"
            "    public static String formatDay(long ts) { return \"\"; }\n"
            "    public static void main(String[] args) {}\n"
            "}\n",
            encoding="utf-8",
        )
        (box / "src/test/java/com/demo/util").mkdir(parents=True)
        (box / "src/test/java/com/demo/util/DateUtilsTest.java").write_text(
            "public class DateUtilsTest { public static void helper() {} }\n", encoding="utf-8"
        )
        (box / "web/src/composables").mkdir(parents=True)
        (box / "web/src/composables/useLoading.ts").write_text(
            "// 统一加载态封装\nexport function useLoading(init = false): boolean { return init; }\n",
            encoding="utf-8",
        )
        (box / "pom.xml").write_text(
            "<project><dependencies><dependency><artifactId>hutool-all</artifactId></dependency></dependencies></project>\n",
            encoding="utf-8",
        )
        (box / "web/package.json").write_text('{"dependencies": {"dayjs": "^1.11.0", "@vueuse/core": "^10.0.0"}}\n', encoding="utf-8")

        rc0, out0, err0 = _streams(["infra", "--json"], box)
        data0 = json.loads(out0) if rc0 == 0 else {}
        syms = {it["symbol"] for it in data0.get("items", [])}
        libs = {l["name"] for l in data0.get("libraries", [])}
        ok(rc0 == 0 and not err0 and syms == {"DateUtils", "useLoading"} and "DateUtilsTest" not in syms,
           "infra: 零索引扫出 Java/TS 公共工具且排除测试类（%s）" % sorted(syms))
        ok({"hutool", "dayjs", "@vueuse/core"} <= libs,
           "infra: 自动识别 pom.xml 与 package.json 已引入公共库（%s）" % sorted(libs))
        du = next(it for it in data0["items"] if it["symbol"] == "DateUtils")
        ok(du["category"] == "日期时间" and [m["name"] for m in du["methods"]] == ["formatDay"],
           "infra: 正确归类并排除 main 入口方法（%s）" % du)

        rc1, out1, _ = _streams(["infra", "--write"], box)
        ok(rc1 == 0 and (box / INFRA_NAME).is_file() and (box / INFRA_MD).is_file() and (box / INFRA_NOTES).is_file(),
           "infra --write: 写出 infra.json、infra.md 与初始 infra-notes.md")
        raw_j1 = (box / INFRA_NAME).read_text(encoding="utf-8")
        rc2, _, _ = _streams(["infra", "--write"], box)
        ok(rc2 == 0 and (box / INFRA_NAME).read_text(encoding="utf-8") == raw_j1 and not infra_drifted(box, repo_files(box)[0], {}),
           "infra: 重复执行字节完全一致且无漂移")

        (box / INFRA_NOTES).write_text(
            "# 补注\n\n## 生效区\n\n### DateUtils\n优先使用本类，禁止直接 new SimpleDateFormat。\n\n"
            "## 草稿区\n\n### DraftOnly\n不应进入生效区。\n",
            encoding="utf-8",
        )
        ok(infra_drifted(box, repo_files(box)[0], {}), "infra: 修改生效区补注后 infra_drifted 检出漂移")
        rc3, _, _ = _streams(["infra", "--write"], box)
        md3 = (box / INFRA_MD).read_text(encoding="utf-8")
        ok(rc3 == 0 and "SimpleDateFormat" in md3 and "DraftOnly" not in md3,
           "infra: 仅合并 infra-notes.md 生效区，忽略草稿区且不覆写人工文件")
        ok(INFRA_NAME in BUILTIN_IGNORE and INFRA_MD in BUILTIN_IGNORE and INFRA_NAME in OPENWIKI_IGNORE
           and INFRA_MD not in OPENWIKI_IGNORE,
           "infra: BUILTIN_IGNORE 排除生成物，OPENWIKI_IGNORE 仅忽略 infra.json 保留 infra.md")
    finally:
        shutil.rmtree(str(box), ignore_errors=True)


def _t_review_fix_20261214(ok):
    """2026-12-14 max 审查回修：10 条代码项的针对性回归用例（不依赖夹具仓与索引）。"""
    from .evidence import apply_drift, ledger_slice, parse_refs
    from .findings import open_section
    from .infra import _extract_file_entry, infra_drifted
    from .rules import evaluate as eval_rules
    from .stacks import _write_cfg
    from .util import FINDINGS_NAME, INFRA_MD, INFRA_NAME, LEDGER_NAME, fence_state, open_fence

    # 1. stacks._write_cfg: --force 重建保留手写的 workspace 与 infra
    box = Path(tempfile.mkdtemp(prefix="kw-selftest-fix20261214-"))
    try:
        old_raw = {
            "workspace": "../kw-workspace.json",
            "infra": {"include_globs": ["common/src/**/*.java"]},
            "tiers": [],
        }
        res_stub = {"host": "github", "stacks": [], "modules": [], "ignore_globs": []}
        _write_cfg(box, old_raw, res_stub, [], force=True)
        saved = json.loads((box / CONFIG_NAME).read_text(encoding="utf-8"))
        hint = _write_cfg(box, old_raw, res_stub, [], force=False)[0]
        ok(saved.get("workspace") == "../kw-workspace.json"
           and saved.get("infra") == {"include_globs": ["common/src/**/*.java"]}
           and "workspace" in hint and "infra" in hint,
           "review-fix-1214: stack --write --force 保留手写的 workspace 与 infra 键，未加 --force 提示文案也列出它们")

        # 2. util.fence_state: CommonMark 关栏检查——带 info 字符串的行不能关闭已开围栏
        card_md = "```\n```ts\n[a](src/a.ts#L1-L2)\n```\n"
        ok(fence_state(3, "```js") == (3, False)
           and fence_state(3, "```   ") == (0, True)
           and fence_state(-3, "~~~py") == (-3, False)
           and open_fence(card_md) == 0
           and parse_refs(card_md, "knowledge/cards") == [],
           "review-fix-1214: fence_state 关栏要求围栏串后仅留空白（CommonMark），代码块里的 ```ts 示例不再提前关栏")

        # 3. rules: edges 混入非 dict 条目（null / 字符串）与缺 to 的 consumes 边时不裸崩
        rbox = box / "rules-repo"
        rbox.mkdir()
        led_bad = {
            "features": {"f1": {"title": "F1", "domain": "d1", "systems": ["S1"]}},
            "nodes": [{"id": "contract_method:A.m", "type": "contract_method", "name": "A.m"}],
            "edges": [
                None,
                "broken-edge",
                {"from": "feature:f1", "rel": "consumes"},
                {"from": "feature:f1", "rel": "publishes", "to": "topic:t1"},
                {"from": "feature:f1", "rel": "writes", "to": "table:t1"},
            ],
            "stats": {"unused": []},
        }
        (rbox / "knowledge").mkdir()
        (rbox / LEDGER_NAME).write_text(json.dumps(led_bad), encoding="utf-8")
        res_r = eval_rules(rbox, ws={"repos": [], "rules": {"feature_has_domain": {"require_declared": True}}}, open_index=False)
        ok(isinstance(res_r, dict) and "feature_has_domain" in res_r["ran"],
           "review-fix-1214: rules 四条规则跳过 ledger.json edges 里的非 dict 条目，不 AttributeError 裸崩")

        # 4. evidence / findings: 超长数字串（>4300 位）不触发 Python 3.11 int() 位数上限裸崩
        big = "9" * 5000
        long_text = "[a.py:L%s](a.py#L%s) `a.py:L%s` [a.py:L1](a.py#L1)" % (big, big, big)
        refs_big = parse_refs(long_text, ".")
        drifted_big = apply_drift("[a.py:L%s](a.py#L1)" % big, [(("a.py", 1, 1, True), 2)], ".")
        ok(refs_big == [("a.py", 1, 1, True)] and "(a.py#L2)" in drifted_big,
           "review-fix-1214: evidence 链接/反引号/标签里的超长行号串不触发 int() 4300 位上限裸崩")
        fbox = box / "findings-repo"
        (fbox / "knowledge/cards").mkdir(parents=True)
        (fbox / FINDINGS_NAME).write_text("# 标题\n\n## 第 %s 批 · old\n" % big, encoding="utf-8")
        open_section(fbox, ["feat-a"])
        ftxt = (fbox / FINDINGS_NAME).read_text(encoding="utf-8")
        ok("## 第 1 批 · feat-a" in ftxt,
           "review-fix-1214: findings.open_section 遇到超长批号串不触发 int() 4300 位上限裸崩")

        # 5. entries.indexer_skipped: 跳过目录之后还有 src/ 子目录时输出逐层收窄序列，同目录混有直接文件时退回放行整目录
        g = _FakeGraph([])
        g.files = {}
        _, negs1 = indexer_skipped(
            ["build/src/a.java", "app/build/src/c.java", "app/build/sub/src/d.java",
             "mysrc/out/x.java", "m1/src/views/out/a.vue", "m2/src/views/out/b.vue"],
            {"ignore_globs": []}, g,
        )
        want1 = [
            "!app/build/", "app/build/*", "!app/build/src/", "!app/build/sub/",
            "app/build/sub/*", "!app/build/sub/src/",
            "!build/", "build/*", "!build/src/",
            "!**/src/views/out/",
            "!mysrc/out/",
        ]
        _, negs2 = indexer_skipped(["app/build/top.java", "app/build/src/c.java"], {"ignore_globs": []}, g)
        ok(negs1 == want1 and negs2 == ["!app/build/"],
           "review-fix-1214: indexer_skipped 对跳过目录下的 src/ 逐层收窄、同目录有顶层源码时退回整目录、重复通配去重（%s）" % negs1)

        # 6. evidence.ledger_slice: 缺 rel 或缺 to 的坏边跳过，不 KeyError 裸崩
        sl_doc = {
            "features": {"pay": {"digest": "d"}},
            "nodes": [{"id": "table:pay_order", "type": "table", "name": "pay_order"}],
            "edges": [
                {"from": "feature:pay", "to": "table:pay_order"},
                {"from": "feature:pay", "rel": "reads"},
                {"from": "feature:pay", "rel": "reads", "to": "table:pay_order"},
            ],
        }
        cut = ledger_slice(sl_doc, "pay")
        ok(cut is not None and len(cut["edges"]) == 1 and cut["deps"][0][0] == "reads",
           "review-fix-1214: ledger_slice 跳过缺 rel 或缺 to 的边，不抛 KeyError")

        # 7. pages --write: 过期索引页删不掉时转成 KwError（退出码 3）且不半写新页
        if _NON_ROOT:
            pbox = box / "pages-repo"
            pbox.mkdir()
            run(["git", "-C", str(pbox), "init", "-q"])
            (pbox / ".codegraph").mkdir()
            pdb = sqlite3.connect(str(pbox / ".codegraph/codegraph.db"))
            pdb.executescript(
                "create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,"
                " start_line integer, end_line integer, signature text, docstring text, decorators text);"
                "create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);"
                "create table files (path text, language text, generated integer);"
                "create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);"
                "create table project_metadata (key text, value text);"
            )
            pdb.close()
            (pbox / "knowledge/entries/locked").mkdir(parents=True)
            (pbox / CONFIG_NAME).write_text(stable_json({"stacks": [], "modules": []}), encoding="utf-8")
            (pbox / ENTRIES_NAME).write_text(stable_json({
                "kw_version": KW_VERSION,
                "groups": [{
                    "id": "g1", "stack": "s", "module": ".", "group": "A", "group_name": "A",
                    "title": "A", "file": "A.java", "files": ["A.java"],
                    "page": "knowledge/entries/root/A.md",
                    "entries": [{"id": "e1", "kind": "http_route", "trigger": "GET /a", "title": "",
                                 "file": "A.java", "line": 1, "end_line": 1, "handler": "a", "handler_id": "",
                                 "signature": "", "has_doc": False, "container": False, "source": "regex"}],
                }],
            }), encoding="utf-8")
            (pbox / "A.java").write_text("class A { void a() {} }\n", encoding="utf-8")
            locked_dir = pbox / "knowledge/entries/locked"
            (locked_dir / "old.md").write_text("# old\n", encoding="utf-8")
            locked_dir.chmod(0o555)
            try:
                rc_p, out_p = _run(["pages", "--write"], pbox)
                no_half = not (pbox / "knowledge/entries/root/A.md").exists()
            finally:
                locked_dir.chmod(0o755)
            ok(rc_p == 3 and "删不掉" in out_p and no_half,
               "review-fix-1214: pages --write 删不掉过期页时返回退出码 3 且先删后写不留半写状态（rc=%s %s）" % (rc_p, out_p.strip()[:60]))

        # 8. infra: infra_drifted 接住非 UTF-8 解码错；_extract_file_entry 按 \n 计行号不受换页符干扰
        ibox = box / "infra-fix"
        (ibox / "src/util").mkdir(parents=True)
        (ibox / "knowledge").mkdir()
        (ibox / "src/util/PageUtil.java").write_text(
            "package demo.util;\n// 页前\x0c注释\npublic class PageUtil {\n"
            "    public static int pageNo() { return 1; }\n}\n",
            encoding="utf-8",
        )
        entry_ff = _extract_file_entry(ibox, "src/util/PageUtil.java")
        (ibox / INFRA_NAME).write_text("{}", encoding="utf-8")
        (ibox / INFRA_MD).write_bytes("中文GBK".encode("gbk"))
        ok(entry_ff is not None and entry_ff["methods"][0]["line"] == 4
           and infra_drifted(ibox, ["src/util/PageUtil.java"], {}) is True,
           "review-fix-1214: infra 按 \\n 计行号（换页符不错位）且 infra_drifted 遇到 GBK infra.md 返回 True 不裸崩")

        # 9. render: 生成物含非 UTF-8 字节时宽松解码照常预览；读失败 OSError 转成 KwError（退出码 3）不裸栈
        from . import render as _render
        rdbox = box / "render-fix"
        rdbox.mkdir()
        run(["git", "-C", str(rdbox), "init", "-q"])
        (rdbox / "knowledge").mkdir()
        (rdbox / CONFIG_NAME).write_text(stable_json({"stacks": [], "modules": []}), encoding="utf-8")
        (rdbox / ".openwikiignore").write_bytes((_render.IGNORE_HEAD + "\n").encode("utf-8") + b"\x80\xff\n")
        rc_rd, out_rd = _run(["render"], rdbox)
        ok(rc_rd == 0 and "修改 .openwikiignore" in out_rd,
           "review-fix-1214: render 空跑遇到带 kw 抬头但含非 UTF-8 字节的生成物照常宽松解码预览（rc=%s）" % rc_rd)
        (rdbox / "knowledge/README.md").mkdir()
        real_owned = _render.kw_owned
        _render.kw_owned = lambda p, heads: True
        try:
            rc_rd2, out_rd2 = _run(["render"], rdbox)
        finally:
            _render.kw_owned = real_owned
        ok(rc_rd2 == 3 and "读不了" in out_rd2,
           "review-fix-1214: render 空跑读生成物遇到 OSError 转成 KwError 退出码 3，不裸栈（rc=%s）" % rc_rd2)
    finally:
        shutil.rmtree(str(box), ignore_errors=True)
        LINE_CACHE.clear()


def _t_harness(ok):
    """自检自己的兜底：半路抛异常的用例只记一条失败，不带崩调用它的人。"""
    def boom(_):
        raise RuntimeError("模拟：用例半路崩了")
    got = []
    _safe(lambda cond, name: got.append(cond), boom)
    ok(got == [False], "harness: 用例自己崩了只记一条失败，后面的照跑")


def _t_review_fix_20261214b(ok):
    """2026-12-14 深度审查回修（第二批）：module_of 根模块遮蔽、坏栈登记表不静默丢、
    walk_tree 读不了的目录不假干净（doctor / 卡片索引 / pages）、体检补 infra 漂移、路由块模板带 infra 行。"""
    from . import stacks as stacks_mod
    from .util import CARDS_DIR, INFRA_NAME

    # 1. module_of：根模块 "." 的前缀长度算 0，单字符目录不被它压过（与模块列表顺序无关）
    mods = [{"path": "."}, {"path": "a"}]
    ok(module_of("a/x.py", mods) == "a" and module_of("a/x.py", mods[::-1]) == "a"
       and module_of("ab/x.py", mods) == "." and module_of("x.py", mods) == ".",
       "review-fix-1214b: module_of 根模块不遮蔽单字符目录，最长前缀照旧（%s / %s）"
       % (module_of("a/x.py", mods), module_of("ab/x.py", mods)))

    # 2. load_registry：随技能发行的栈登记表坏了要报错，不静默丢整个栈
    with _tmp("kw-selftest-badpack-") as home:
        (home / "stacks").mkdir()
        (home / "stacks/broken.json").write_text("{not json", encoding="utf-8")
        real_home = stacks_mod.KW_HOME
        stacks_mod.KW_HOME = home
        try:
            msg = _err(load_registry)
            ok("broken.json" in msg, "review-fix-1214b: 坏的发行栈登记表点名报错，不静默跳过（%s）" % msg)
            (home / "stacks/broken.json").write_text(stable_json(
                {"id": "mini", "languages": ["python"], "imports": [], "entry_exts": [".py"]}), encoding="utf-8")
            ok([s["id"] for s in load_registry()] == ["mini"], "review-fix-1214b: 好的登记表照常加载")
        finally:
            stacks_mod.KW_HOME = real_home

    # 3. walk_tree / check_links / doctor：读不了的子目录点名，不假干净
    with _tmp("kw-selftest-denied-") as d:
        (d / "knowledge/locked").mkdir(parents=True)
        (d / "knowledge/locked/p.md").write_text("[死链](gone.md)\n", encoding="utf-8")
        (d / "knowledge/ok.md").write_text("# ok\n", encoding="utf-8")
        locked = d / "knowledge/locked"
        locked.chmod(0)
        try:
            try:
                os.listdir(locked)
                denied = False
            except OSError:
                denied = True
            fs, _ = walk_tree(d / "knowledge", on_denied=lambda rel: None)
            findings = check_links(d, ["knowledge"])
            rows, _ = doctor(d)
        finally:
            locked.chmod(0o755)
        link_row = next((r for r in rows if r[1] == "链接检查"), None)
        ok(not denied or ([p.name for p in fs] == ["ok.md"]
                          and any(f["kind"] == "unreadable-dir" and f["file"] == "knowledge/locked/" for f in findings)
                          and not any(f["file"].startswith("knowledge/locked/") and f["kind"] != "unreadable-dir" for f in findings)
                          and link_row is not None and link_row[0] == "warn"),
           "review-fix-1214b: 读不了的子目录——walk_tree 不吞、链接检查点名 unreadable-dir、体检记 warn 不假干净")

    # 4. card_index / index_page：读不了的卡片子目录进索引点名（行尾带 /），不出死链
    with _tmp("kw-selftest-carddenied-") as d:
        cards = d / CARDS_DIR
        (cards / "locked").mkdir(parents=True)
        (cards / "locked/c.md").write_text("---\nkind: feature_card\ncard: f\ntitle: t\ntags: [a, b]\n---\n", encoding="utf-8")
        (cards / "f.md").write_text("---\nkind: feature_card\ncard: f\ntitle: t\ntags: [a, b]\n---\n正文\n", encoding="utf-8")
        locked = cards / "locked"
        locked.chmod(0)
        try:
            try:
                os.listdir(locked)
                denied = False
            except OSError:
                denied = True
            rows = card_index(d)
            page = index_page(rows)
            n, _ = write_index(d)
        finally:
            locked.chmod(0o755)
        ok(not denied or (any(r[3] == CARDS_DIR + "/locked/" for r in rows)
                          and "](locked" not in page and "目录读不了" in page and n == 1),
           "review-fix-1214b: 卡片目录读不了——索引点名、不出链到目录的死链、张数不把目录算成卡")

    # 5. pages --write：entries/ 里有读不了的目录时退 3，一个新页都不写
    with _tmp("kw-selftest-pagesdenied-") as d:
        run(["git", "-C", str(d), "init", "-q"])
        (d / "knowledge/entries/locked").mkdir(parents=True)
        (d / "knowledge/entries/locked/old.md").write_text("# 旧页\n", encoding="utf-8")
        (d / CONFIG_NAME).write_text(stable_json({"stacks": [], "modules": [], "ignore_globs": []}), encoding="utf-8")
        (d / ENTRIES_NAME).write_text(stable_json({"groups": []}), encoding="utf-8")
        (d / ".codegraph").mkdir()      # 空的最小索引：让 pages 过了索引闸走到删除那一步
        conn = sqlite3.connect(str(d / ".codegraph/codegraph.db"))
        conn.executescript("""
            create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                start_line integer, end_line integer, signature text, docstring text, decorators text);
            create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
            create table files (path text, language text, generated integer);
            create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
            create table project_metadata (key text, value text);""")
        conn.commit()
        conn.close()
        locked = d / "knowledge/entries/locked"
        locked.chmod(0)
        try:
            try:
                os.listdir(locked)
                denied = False
            except OSError:
                denied = True
            rc, buf = _run(["pages", "--write"], d)
        finally:
            locked.chmod(0o755)
        ok(not denied or (rc == 3 and "读不了" in buf and (locked / "old.md").is_file()),
           "review-fix-1214b: pages --write 遇读不了的目录转 KwError 退 3，不半写不裸栈（rc=%s）" % rc)

    # 6. doctor 补 infra 漂移：非 UTF-8 的 infra.json 记 warn 不裸崩；没启用时 skip
    with _tmp("kw-selftest-doctorinfra-") as d:
        run(["git", "-C", str(d), "init", "-q"])
        (d / "knowledge").mkdir()
        (d / INFRA_NAME).write_bytes(b"\xff\xfe{}")
        rows = doctor(d)[0]
        r = next((r for r in rows if r[1] == "基础设施清单"), None)
        ok(r is not None and r[0] == "warn" and "infra --write" in r[2],
           "review-fix-1214b: doctor 查 infra 漂移——非 UTF-8 的 infra.json 记 warn 不裸崩（%s）" % (r,))
        (d / INFRA_NAME).unlink()
        r2 = next((r for r in doctor(d)[0] if r[1] == "基础设施清单"), None)
        ok(r2 is not None and r2[0] == "skip", "review-fix-1214b: 没启用 infra 时体检记 skip（可选层）")

    # 7. 路由块模板带 infra 行：下游 agent 才被指到基础设施清单（文档↔模板契约）
    block = (KW_HOME / "templates/agents-block.md").read_text(encoding="utf-8")
    ok("knowledge/infra.md" in block and "infra-notes.md" in block,
       "review-fix-1214b: AGENTS 路由块模板带基础设施清单行（docs↔模板契约）")


def _t_review_fix_20261215(ok):
    """2026-12-15 深度审查回修（8 条 P1）：原子写、落单引号不吞路由表、stack 重绑 git 顶层、
    台账值形状、infra glob 校验、畸形行号守护、祖先归栈不断链、工作区重复仓库 id。"""
    from .codegraph import _line_no
    from .evidence import ledger_of
    from .stacks import cmd_stack
    from .util import load_config, write_if_changed
    from .workspace import shape_problems

    # 1. write_if_changed：临时文件 + os.replace——失败时旧文件原样、无残留；成功保权限位、内容没变不重写
    with _tmp("kw-selftest-atomic-") as d:
        p = d / "ledger.json"
        p.write_text('{"committed": true}\n', encoding="utf-8")
        os.chmod(p, 0o644)
        real = os.replace

        def boom(*a, **k):
            raise OSError("模拟磁盘满")
        try:
            os.replace = boom
            msg = _err(lambda: write_if_changed(p, '{"new": 1}\n'))
        finally:
            os.replace = real
        ok("写不了" in msg and p.read_text(encoding="utf-8") == '{"committed": true}\n'
           and not list(d.glob("*.tmp")),
           "review-fix-1215: write_if_changed 失败旧文件原样、无临时残留（%s）" % msg)
        ok(write_if_changed(p, '{"new": 1}\n') == "written" and write_if_changed(p, '{"new": 1}\n') == "same"
           and (os.name != "posix" or (p.stat().st_mode & 0o777) == 0o644),
           "review-fix-1215: 原子写保原权限位、内容没变不重写")

    # 2. routes.tokens：JSX 里落单的撇号不吞路由表；反引号模板串仍可跨行
    toks = [t for _, t in tokens(["{ path: '/a', element: <div>Don't panic</div> },",
                                  "{ path: '/b', element: <div>Hello</div> },"])]
    toks2 = [t for _, t in tokens(["const s = 'ok';", "const t = `a", "b`;"])]
    ok("'/a'" in toks and "'/b'" in toks and "'ok'" in toks2 and "`a\nb`" in toks2,
       "review-fix-1215: 落单撇号不吞路由表（'/b' 还在），跨行模板串照旧")

    # 3. cmd_stack：--repo 指子目录时重绑 git 顶层（与 open_context 同口径），自带清单的子模块认得出栈
    if has_tool("git"):
        with _tmp("kw-selftest-subrepo-") as d:
            pom = ("<project><modelVersion>4.0.0</modelVersion><groupId>d</groupId><artifactId>%s</artifactId>"
                   "<version>1</version><dependencies><dependency><groupId>org.springframework.boot</groupId>"
                   "<artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>")
            (d / "pom.xml").write_text(pom % "root", encoding="utf-8")
            (d / "svc/src").mkdir(parents=True)
            (d / "svc/pom.xml").write_text(pom % "svc", encoding="utf-8")
            (d / "svc/src/Svc.java").write_text("class Svc {}\n", encoding="utf-8")
            run(["git", "-C", str(d), "init", "-q"])
            run(["git", "-C", str(d), "add", "-A"])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cmd_stack(SimpleNamespace(repo=str(d / "svc"), json=True, write=False, force=False))
            doc = json.loads(buf.getvalue())
            svc = next((m for m in doc["modules"] if m["path"] == "svc"), None)
            ok(rc == 0 and svc is not None and "java-spring" in svc["stacks"]
               and not (d / "svc/knowledge").exists(),
               "review-fix-1215: stack --repo 子目录重绑顶层，自带清单的子模块认出栈（svc: %s）" % (svc and svc["stacks"]))

    # 4. ledger_of：features 值 / stats 形状坏了当没有——rules、doctor 不裸崩
    with _tmp("kw-selftest-ledgershape-") as d:
        (d / "knowledge").mkdir()
        p = d / "knowledge/ledger.json"
        good = {"edges": [], "nodes": [], "features": {"f1": {"title": "t"}}}
        p.write_text(stable_json(good), encoding="utf-8")
        ok(ledger_of(d) is not None, "review-fix-1215: 形状好的台账照常读")
        p.write_text(stable_json(dict(good, features={"f1": "oops"})), encoding="utf-8")
        ok(ledger_of(d) is None, "review-fix-1215: features 值不是对象给 None，不 AttributeError 裸崩")
        p.write_text(stable_json(dict(good, stats=[])), encoding="utf-8")
        ok(ledger_of(d) is None, "review-fix-1215: stats 不是对象给 None")

    # 5. load_config：infra 的 glob 要是字符串列表——int / 字符串点名拦下，不裸崩、不按字符迭代
    with _tmp("kw-selftest-infracfg-") as d:
        (d / "knowledge").mkdir()
        p = d / CONFIG_NAME
        p.write_text(stable_json({"infra": {"include_globs": 5}}), encoding="utf-8")
        msg = _err(lambda: load_config(d))
        p.write_text(stable_json({"infra": {"include_globs": "src/lib/**"}}), encoding="utf-8")
        msg2 = _err(lambda: load_config(d))
        p.write_text(stable_json({"infra": {"include_globs": ["src/lib/**"], "exclude_globs": []}}), encoding="utf-8")
        ok("infra.include_globs" in msg and "字符串列表" in msg2
           and load_config(d)["infra"]["include_globs"] == ["src/lib/**"],
           "review-fix-1215: infra glob int/字符串点名拦下（%s），列表写法照常" % msg)

    # 6. _line_no：畸形行号（inf / 5000 位串 / 非数字）给 0，不让 OverflowError 漏成裸栈
    ok(_line_no("12") == 12 and _line_no(None) == 0 and _line_no(float("inf")) == 0
       and _line_no("9" * 5000) == 0 and _line_no("abc") == 0,
       "review-fix-1215: 畸形行号给 0（inf / 5000 位串 / 非数字），call_sites 不再裸崩")
    schema = """
        create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                            start_line integer, end_line integer, signature text, docstring text, decorators text);
        create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
        create table files (path text, language text, generated integer);
        create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
        create table project_metadata (key text, value text);
    """
    with _tmp("kw-selftest-badline-") as d:
        cg = d / ".codegraph"
        cg.mkdir()
        db = sqlite3.connect(str(cg / "codegraph.db"))
        db.executescript(schema)
        db.execute("insert into nodes values ('n:inf','function','f','f','a.py','python',?,15,'','','[]')",
                   (float("inf"),))
        db.commit()
        db.close()
        kind = None
        try:
            open_graph(d)
        except Exception as e:
            kind = type(e)
        ok(kind is IndexUnavailable,
           "review-fix-1215: start_line 存 inf 转 IndexUnavailable，OverflowError 不再穿透守护（%s）" % kind)
        conn = sqlite3.connect(":memory:")
        conn.executescript(schema)
        conn.execute("insert into nodes values ('m:1','method','a','A::a','a/A.java','java',1,2,'','','[]')")
        conn.execute("insert into nodes values ('m:2','method','b','B::b','b/B.java','java',1,2,'','','[]')")
        conn.execute("insert into edges (source,target,kind,line) values ('m:1','m:2','calls',?)", (float("inf"),))
        conn.execute("insert into edges (source,target,kind,line) values ('m:1','m:2','calls',7)")
        g = Graph(conn, d)
        g.calls = {"m:1": {"m:2"}}
        ok(g.call_sites("m:1", "m:2") == [7],
           "review-fix-1215: edges.line 的 inf 被 call_sites 过滤，好行号照给（%s）" % g.call_sites("m:1", "m:2"))

    # 7. detect_modules：中间目录没清单也不断上层归栈
    files = ["pom.xml", "a/pom.xml", "a/b/c/pom.xml", "a/b/c/src/X.java", "a/src/Y.java"]
    mods = detect_modules(files, [{"id": "java-spring", "evidence": [{"file": "a/b/c/pom.xml"}]}], None)
    a = next(m for m in mods if m["path"] == "a")
    ok("java-spring" in a["stacks"],
       "review-fix-1215: a/b 没清单不断 a 的归栈（%s）" % a["stacks"])

    # 8. shape_problems：重复仓库 id 点名拦下——merge 不再静默丢整仓
    probs = shape_problems({"repos": [{"id": "r", "path": "a"}, {"id": "r", "path": "b"}]})
    ok(any("重复" in s for s in probs)
       and shape_problems({"repos": [{"id": "r1", "path": "a"}, {"id": "r2", "path": "b"}]}) == [],
       "review-fix-1215: 工作区重复仓库 id 点名（%s），不同 id 照常" % (probs and probs[0]))


def _t_review_fix_20261215b(ok):
    """2026-12-15 第六轮深度审查回修第二批（61 条）：越界 / 符号链接闸、畸形输入守护、启发式漏边、
    BOM / CRLF 跨文件口径、refresh 漂移信号、文档契约。手写的数据；仓库用例要 git。"""
    import sqlite3 as _sq
    from . import ledger as L
    from .brief import ledger_section
    from .cards import write_index, write_missing, tier_ids, index_stale, _cmd_propose
    from .cli import LEDGER_LINES
    from .codegraph import Graph, graph_staleness
    from .doctor import check_links, md_headings, doctor
    from .entries import _is_feign, _pick_class, scan_entries
    from .evidence import evidence_of
    from .infra import build_infra, _scan_known_libs, infra_drifted
    from .ontology import bindings, entry_binding
    from .pages import openapi_index, boundary_tags
    from .roles import type_decls, assign_roles
    from .routes import route_table, pages_json
    from .rules import _check_table_multi_writer, evaluate as rules_evaluate
    from .scan import annot_block, decl_top, split_top_args, _open_ended
    from .skeleton import decl_text
    from .stacks import _norm_rules, _norm_facts, detect_stacks, cmd_stack
    from .template import manual_templates, _reserved_aliases
    from .util import host_key, repo_files, md_path, write_if_changed, INFRA_NAME, INFRA_MD
    from .workspace import shape_problems, load as ws_load

    _SCHEMA = """
        create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
            start_line integer, end_line integer, signature text, docstring text, decorators text);
        create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
        create table files (path text, language text, generated integer);
        create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
        create table project_metadata (key text, value text);
    """

    def mkindex(d):
        (d / ".codegraph").mkdir()
        conn = _sq.connect(str(d / ".codegraph/codegraph.db"))
        conn.executescript(_SCHEMA)
        conn.execute("insert into project_metadata values ('index_state','complete')")
        conn.commit()
        conn.close()

    # ---- util：坏 remote、非 UTF-8 文件名、读不了的目录
    ok(host_key("https://[::1/repo.git") == "other",
       "review-fix-1215b: remote 缺 ] 不 ValueError 裸崩（host_key 退回 other）")
    if has_tool("git"):
        with _tmp("kw-1215b-utf8-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            with open(os.fsencode(str(d)) + b"/caf\xe9.java", "wb") as fh:
                fh.write(b"class C {}\n")
            run(["git", "-C", str(d), "add", "-A"])
            files, root = repo_files(d)
            ok(files == ["caf\udce9.java"] and (root / files[0]).is_file()
               and md_path("caf\udce9.md") == "caf%E9.md",
               "review-fix-1215b: 非 UTF-8 文件名保原始字节——扫描不丢文件、md_path 不崩（%s）" % files)
            p = d / "out.json"
            write_if_changed(p, '{"f": "caf\udce9.java"}')
            ok(p.read_bytes() == b'{"f": "caf\xe9.java"}',
               "review-fix-1215b: 带非 UTF-8 文件名的生成物原样落盘")
        with _tmp("kw-1215b-walk-") as d:
            (d / "ok").mkdir()
            (d / "ok" / "A.java").write_text("class A{}", encoding="utf-8")
            (d / "locked").mkdir()
            (d / "locked" / "B.java").write_text("class B{}", encoding="utf-8")
            (d / "locked").chmod(0)
            try:
                try:
                    os.listdir(d / "locked")
                    denied = False
                except OSError:
                    denied = True
                msg = _err(repo_files, d)
            finally:
                (d / "locked").chmod(0o755)
            ok(not denied or "读不了" in msg,
               "review-fix-1215b: 非 git 目录走查遇读不了的子目录点名报错，不静默跳过（%s）" % msg)

    # ---- scan / roles：声明块回扫、字符串字面量、Rust 嵌套注释、嵌套注解、没参与判定
    lines = ["@GetMapping('/x')", "# 兼容旧客户端", "def f():", "    pass"]
    n = _node("a.py", "method", "f", 3, 4)
    ok(decl_top(lines, n, "python") == 0 and annot_block(lines, n, "python") == ["@GetMapping('/x')"],
       "review-fix-1215b: 注解与声明之间夹注释不是边界（节点从声明行开始也收得到注解）")
    lines2 = ["@Foo(", "    x = 1,", "", "    y = 2", ")", "public void f() {}"]
    ok(decl_top(lines2, _node("A.java", "method", "f", 6, 6), "java") == 0,
       "review-fix-1215b: 注解参数折行里的空行不断向上回扫")
    ok(split_top_args('"cache a . b", a . b', "java") == ['"cache a . b"', "a.b"],
       "review-fix-1215b: split_top_args 不改写字符串字面量内部的 ` . `（%s）"
       % split_top_args('"cache a . b", a . b', "java"))
    ok(_open_ended("c", "/* note /* nested */ still comment", "rust")
       and not _open_ended("c", "/* a /* b */ c */", "rust")
       and not _open_ended("c", "/* note /* nested */ still comment", "java"),
       "review-fix-1215b: Rust 嵌套块注释按深度判闭合，别的语言口径不变")
    ok([t["name"] for t in type_decls(["@A(@B(@C(1))) class Z {", "}"])] == ["Z"],
       "review-fix-1215b: 两层嵌套的同行注解仍认得出类型声明")
    _, _, sk, _ = assign_roles(".", ["m/a.py"], {"modules": [{"path": "m", "stacks": ["sql-migration"]}]},
                               {"sql-migration": []}, {"sql-migration": {".sql"}}, {"m/a.py"}, {})
    ok(sk.get("m", {}).get(".py") == 1,
       "review-fix-1215b: 只认出无角色栈的模块——外来扩展名文件进「没参与」，不三个桶都进不去")

    # ---- entries / routes：feign 误认、多行导航、children 顺序、常量类精确匹配、无索引页面 handler
    if has_tool("git"):
        with _tmp("kw-1215b-feign-") as d:
            (d / "PingController.java").write_text(
                "// 对应 @FeignClient 的 PingApi\n@RestController\npublic class PingController {\n"
                "    @GetMapping(\"/pong\")\n    public String pong() { return \"ok\"; }\n}\n", encoding="utf-8")
            ok(not _is_feign(d, "PingController.java"),
               "review-fix-1215b: 注释里提到 @FeignClient 不让整个 Controller 的服务端入口消失")
    tab, noise = route_table(["router.beforeEach((to, from, next) => {", "  next({", "    path: '/login'", "  })", "})",
                              "export default [{ path: '/real', component: () => import('./Real.vue') }]"])
    ok(noise == [2] and [r["full"] for r in tab] == ["/real"],
       "review-fix-1215b: 多行 next({ path }) 的 path 行进 noise，不当真路由（noise=%s）" % noise)
    tab2, _ = route_table(["export default [{ component: Layout, children: [{ path: 'list', "
                           "component: () => import('./List.vue') }], path: '/users' }]"])
    ok({r["path"]: r["full"] for r in tab2} == {"list": "/users/list", "/users": "/users"},
       "review-fix-1215b: children 写在 path 之前，子路由仍拼上父前缀（%s）"
       % {r["path"]: r["full"] for r in tab2})
    consts = {"ApiConstants": {"com/acme/ApiConstants.java": {"PATH": '"/x"'},
                               "vendor/com/acme/ApiConstants.java": {"PATH": '"/y"'}}}
    ok(_pick_class(consts, "ApiConstants", "p.java", ["com.acme.ApiConstants"]) == {"PATH": '"/x"'},
       "review-fix-1215b: 源码根就是仓库根的常量类精确对上，不撞 vendor 下的同名文件")
    if has_tool("git"):
        with _tmp("kw-1215b-vue-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "package.json").write_text('{"name":"app"}', encoding="utf-8")
            (d / "src/router").mkdir(parents=True)
            (d / "src/views").mkdir(parents=True)
            (d / "src/router/index.ts").write_text(
                "export default [{ path: '/', component: () => import('../views/HomeView.vue') }]\n", encoding="utf-8")
            (d / "src/views/HomeView.vue").write_text("<template><div/></template>\n", encoding="utf-8")
            reg = [json.loads((KW_HOME / "stacks/ts-vue.json").read_text(encoding="utf-8"))]
            groups, _, _ = scan_entries(d, ["package.json", "src/router/index.ts", "src/views/HomeView.vue"],
                                      {"modules": [{"path": ".", "stacks": ["ts-vue"]}]}, reg, None)
            es = [e for g in groups for e in g["entries"] if e["kind"] == "page_route"]
            ok(es and all(e["handler"] == "src/views/HomeView.vue" for e in es),
               "review-fix-1215b: 无索引时页面路由的 handler 是页面文件，页面不从入口索引消失（%s）"
               % [(e["trigger"], e["handler"]) for e in es])

    # ---- ledger：类级注解回退、同名 Mapper、契约祖先、常量数组、嵌套实参、跨仓 service 对齐
    ST = json.loads((KW_HOME / "stacks/java-spring.json").read_text(encoding="utf-8"))

    def led_setup(src, nodes, extends=None, modules=None):
        LINE_CACHE.clear()
        for p, text in src.items():
            LINE_CACHE[(".", p, None)] = text.split("\n")
        g = _FakeGraph(nodes)
        g.files, g.extends = {}, extends or {}
        cfg = {"modules": modules or [{"path": ".", "stacks": ["java-spring"]}]}
        led = L._Ledger(".", sorted(src), cfg, [ST], g)
        led.stack(ST)
        return led

    src = {"mq/Listener.java": '@RocketMQMessageListener(topic = "topic-x")\npublic class Listener {\n'
                               '    @CacheEvict(cacheNames = "cache-y")\n    public void onMessage(String msg) {\n    }\n}\n'}
    m = _node("mq/Listener.java", "method", "onMessage", 3, 5)
    led = led_setup(src, [_node("mq/Listener.java", "class", "Listener", 1, 6), m])
    ok({(r, t) for r, t, _ in led.pending.get(m.id, [])} == {("subscribes", "topic:topic-x"), ("uses_cache", "cache:cache-y")},
       "review-fix-1215b: 类级 MQ 注解 + 方法级缓存注解——每条规则单独回退 owner，主题不丢（%s）"
       % [(r, t) for r, t, _ in led.pending.get(m.id, [])])
    src = {"a/UserMapper.java": "public interface UserMapper extends BaseMapper<UserDO> {\n}\n",
           "a/UserDO.java": '@TableName("a_user")\npublic class UserDO {\n}\n',
           "b/UserMapper.java": "public interface UserMapper extends BaseMapper<UserDO> {\n}\n",
           "b/UserDO.java": '@TableName("b_user")\npublic class UserDO {\n}\n',
           "a/Service.java": "public class Service {\n    private UserMapper userMapper;\n"
                             "    public void save(Object x) {\n        userMapper.insert(x);\n    }\n}\n"}
    sv = _node("a/Service.java", "method", "save", 3, 5)
    nodes = [_node("a/UserMapper.java", "interface", "UserMapper", 1, 2),
             _node("a/UserDO.java", "class", "UserDO", 1, 3),
             _node("b/UserMapper.java", "interface", "UserMapper", 1, 2),
             _node("b/UserDO.java", "class", "UserDO", 1, 3),
             _node("a/Service.java", "class", "Service", 1, 6),
             _node("a/Service.java", "field", "userMapper", 2, 2, sig="UserMapper userMapper"), sv]
    led = led_setup(src, nodes, modules=[{"path": "a", "stacks": ["java-spring"]}, {"path": "b", "stacks": ["java-spring"]}])
    ok([(r, t) for r, t, _ in led.pending.get(sv.id, [])] == [("writes", "table:a_user")],
       "review-fix-1215b: 两模块同名 UserMapper——调用按所在模块认那份，读写表不记错（%s）"
       % [(r, t) for r, t, _ in led.pending.get(sv.id, [])])
    src = {"api/OrderCommonApi.java": 'public interface OrderCommonApi {\n    @GetMapping("/select")\n    String select();\n}\n',
           "api/OrderApi.java": '@FeignClient(name = "order-service")\npublic interface OrderApi extends OrderCommonApi {\n}\n'}
    common = _node("api/OrderCommonApi.java", "interface", "OrderCommonApi", 1, 4)
    api = _node("api/OrderApi.java", "interface", "OrderApi", 1, 3)
    led = led_setup(src, [common, _node("api/OrderCommonApi.java", "method", "select", 2, 3), api],
                    extends={api.id: [common.id]})
    ok("contract_method:OrderApi.select" in led.nodes,
       "review-fix-1215b: 映射写在契约父接口上——台账沿 extends 收祖先成员，契约方法不缺（%s）"
       % [k for k in led.nodes if k.startswith("contract_method")])
    # yudao 对拍抓到的：父接口自己也是契约（XxxCommonApi 带 @FeignClient）时不在子契约下重复建方法
    SIG = "Boolean hasAnyRoles(Long userId, String[] roles)"
    src = {"common/PermissionCommonApi.java": '@FeignClient(name = "system-server", primary = false)\npublic interface PermissionCommonApi {\n'
                                             '    @GetMapping("/rpc-api/system/permission/has-any-roles")\n    Boolean hasAnyRoles(Long userId, String[] roles);\n}\n',
           "mod-api/PermissionApi.java": '@FeignClient(name = "system-server")\npublic interface PermissionApi extends PermissionCommonApi {\n}\n',
           "mod-server/PermissionApiImpl.java": '@RestController\npublic class PermissionApiImpl implements PermissionApi {\n'
                                                '    @Override\n    public Boolean hasAnyRoles(Long userId, String[] roles) { return true; }\n}\n'}
    cm = _node("common/PermissionCommonApi.java", "interface", "PermissionCommonApi", 1, 5)
    ch = _node("common/PermissionCommonApi.java", "method", "hasAnyRoles", 3, 4, sig=SIG)
    api = _node("mod-api/PermissionApi.java", "interface", "PermissionApi", 1, 3)
    ih = _node("mod-server/PermissionApiImpl.java", "method", "hasAnyRoles", 3, 5, sig=SIG)
    mods = [{"path": x, "stacks": ["java-spring"]} for x in ("common", "mod-api", "mod-server", "mod-a", "mod-b")]
    led = led_setup(src, [cm, ch, api, _node("mod-server/PermissionApiImpl.java", "class", "PermissionApiImpl", 1, 6), ih],
                    extends={api.id: [cm.id], ih.id: [api.id]}, modules=mods)
    ok(sorted(k for k in led.nodes if k.startswith("contract_method:")) == ["contract_method:PermissionCommonApi.hasAnyRoles"]
       and led.iface_members.get(ch.id) == "contract:PermissionCommonApi",
       "review-fix-1215b: 父子都是契约（芋道 XxxApi extends XxxCommonApi）——方法归声明它的契约，子契约下不重复建，"
       "父接口的成员不因处理顺序被抢走")
    entry = {"kind": "http_route", "source": "codegraph:feign", "trigger": "GET /rpc-api/system/permission/has-any-roles",
             "handler": "PermissionApiImpl::hasAnyRoles", "handler_id": ih.id, "file": "mod-server/PermissionApiImpl.java",
             "line": 3, "end_line": 5}
    ok(led._provided_by(entry) == ["contract_method:PermissionCommonApi.hasAnyRoles"]
       and not [u for u in led.unresolved if "哪个重载对不上" in u],
       "review-fix-1215b: 父子皆契约的入口按路由对上父契约的方法，不报「哪个重载对不上」")
    SIG2 = "String get(Long id)"
    src = {"common/PlainApi.java": 'public interface PlainApi {\n    @GetMapping("/rpc-api/system/plain/get")\n    String get(Long id);\n}\n',
           "mod-a/AApi.java": '@FeignClient(name = "a-server")\npublic interface AApi extends PlainApi {\n}\n',
           "mod-b/BApi.java": '@FeignClient(name = "b-server")\npublic interface BApi extends PlainApi {\n}\n',
           "mod-server/AApiImpl.java": '@RestController\npublic class AApiImpl implements AApi {\n    @Override\n'
                                       '    public String get(Long id) { return "ok"; }\n}\n'}
    pl = _node("common/PlainApi.java", "interface", "PlainApi", 1, 4)
    pg = _node("common/PlainApi.java", "method", "get", 2, 3, sig=SIG2)
    aa, ba = _node("mod-a/AApi.java", "interface", "AApi", 1, 3), _node("mod-b/BApi.java", "interface", "BApi", 1, 3)
    ag = _node("mod-server/AApiImpl.java", "method", "get", 3, 5, sig=SIG2)
    led = led_setup(src, [pl, pg, aa, ba, _node("mod-server/AApiImpl.java", "class", "AApiImpl", 1, 6), ag],
                    extends={aa.id: [pl.id], ba.id: [pl.id], ag.id: [aa.id]}, modules=mods)
    ok(sorted(k for k in led.nodes if k.startswith("contract_method:")) == ["contract_method:AApi.get", "contract_method:BApi.get"],
       "review-fix-1215b: 不带契约注解的普通父接口——映射被几个契约继承，每个契约各得一份")
    entry = {"kind": "http_route", "source": "codegraph:feign", "trigger": "GET /rpc-api/system/plain/get",
             "handler": "AApiImpl::get", "handler_id": ag.id, "file": "mod-server/AApiImpl.java", "line": 3, "end_line": 5}
    ok(led._provided_by(entry) == ["contract_method:AApi.get", "contract_method:BApi.get"]
       and not [u for u in led.unresolved if "哪个重载对不上" in u],
       "review-fix-1215b: 同一个方法经几个契约都能调到——参数类型一样不算重载歧义，不报「哪个重载对不上」")
    ok(L._value('{Mq.A, Mq.B}', {"Mq": {"Mq.java": {"A": '"topic-a"', "B": '"topic-b"'}}}, ".", "T.java", ()) == "topic-a",
       "review-fix-1215b: 常量数组取第一个元素再解，不拼出不存在的主题")
    src = {"a/Api.java": '@FeignClient(name = "a-service")\npublic interface Api {\n    @GetMapping("/x")\n    String x();\n}\n',
           "b/Api.java": '@FeignClient(name = "b-service")\npublic interface Api {\n    @GetMapping("/y")\n    String y();\n}\n'}
    na, nb = _node("a/Api.java", "interface", "Api", 1, 5), _node("b/Api.java", "interface", "Api", 1, 5)
    na.qn, nb.qn = "a.Api", "b.Api"
    led = led_setup(src, [na, _node("a/Api.java", "method", "x", 3, 4), nb, _node("b/Api.java", "method", "y", 3, 4)],
                    modules=[{"path": "a", "stacks": ["java-spring"]}, {"path": "b", "stacks": ["java-spring"]}])
    cids = sorted(k for k in led.nodes if k.startswith("contract:"))
    ok(cids == ["contract:Api", "contract:b.Api"]
       and led.nodes["contract:Api"]["service"] == "a-service"
       and led.nodes["contract:b.Api"]["service"] == "b-service"
       and "contract_method:Api.x" in led.nodes and "contract_method:b.Api.y" in led.nodes,
       "review-fix-1215b: 不同包的同名契约不合并成一个节点——方法与提供方不互相串（%s）" % cids)
    src = {"a/UserMapper.java": "public interface UserMapper extends BaseMapper<UserDO> {\n}\n",
           "a/UserDO.java": '@TableName("a_user")\npublic class UserDO {\n}\n',
           "b/UserMapper.java": "public interface UserMapper extends BaseMapper<UserDO> {\n}\n",
           "b/UserDO.java": '@TableName("b_user")\npublic class UserDO {\n}\n',
           "c/Caller.java": "import a.UserMapper;\npublic class Caller {\n    private UserMapper userMapper;\n"
                            "    public void save(Object x) {\n        userMapper.insert(x);\n    }\n}\n"}
    sv = _node("c/Caller.java", "method", "save", 4, 6)
    nodes = [_node("a/UserMapper.java", "interface", "UserMapper", 1, 2),
             _node("a/UserDO.java", "class", "UserDO", 1, 3),
             _node("b/UserMapper.java", "interface", "UserMapper", 1, 2),
             _node("b/UserDO.java", "class", "UserDO", 1, 3),
             _node("c/Caller.java", "class", "Caller", 2, 7),
             _node("c/Caller.java", "field", "userMapper", 3, 3, sig="UserMapper userMapper"), sv]
    led = led_setup(src, nodes, modules=[{"path": "a", "stacks": ["java-spring"]}, {"path": "b", "stacks": ["java-spring"]}])
    ok([(r, t) for r, t, _ in led.pending.get(sv.id, [])] == [("writes", "table:a_user")],
       "review-fix-1215b: 第三个模块的调用按 import 认同名 Mapper 那份（%s）"
       % [(r, t) for r, t, _ in led.pending.get(sv.id, [])])
    ok(L._Ledger._arg_value(['cache.put(TOPIC_A, buildEvent(x)); log.info(y);'], 0, len("cache.put"), 1, "java")
       == "buildEvent ( x )",
       "review-fix-1215b: _arg_value 只扣本次调用的右括号——嵌套调用不切坏、后面的调用不吞进来")
    if has_tool("git"):
        with _tmp("kw-1215b-xrepo-") as da, _tmp("kw-1215b-xrepo-b-") as db:
            (db / "knowledge").mkdir()
            mine = {"nodes": [{"id": "contract:FooApi", "type": "contract", "name": "FooApi", "service": "foo-service",
                               "evidence": [["FooApi.java", 1, 2]]},
                              {"id": "contract_method:FooApi.get", "type": "contract_method", "name": "FooApi.get",
                               "trigger": "POST /get", "contract": "contract:FooApi", "evidence": [["FooApi.java", 3, 3]]}],
                    "edges": [], "features": {}}
            other = {"nodes": [{"id": "contract:BarApi", "type": "contract", "name": "BarApi", "service": "bar-service",
                                "evidence": [["BarApi.java", 1, 2]]},
                               {"id": "contract_method:BarApi.get", "type": "contract_method", "name": "BarApi.get",
                                "trigger": "POST /get", "contract": "contract:BarApi", "provider": {"module": "b"},
                                "evidence": [["BarApi.java", 3, 3]]}],
                     "edges": [], "features": {}}
            (db / "knowledge/ledger.json").write_text(stable_json(other), encoding="utf-8")
            ws = {"repos": [{"id": "a", "path": str(da)}, {"id": "b", "path": str(db)}], "domains": [],
                  "identity": {}, "__file__": str(da / "kw-workspace.json")}
            cr = L.elsewhere(ws, da, json.loads(json.dumps(mine)))
            other["nodes"][0]["service"] = "foo-service"
            (db / "knowledge/ledger.json").write_text(stable_json(other), encoding="utf-8")
            cr2 = L.elsewhere(ws, da, json.loads(json.dumps(mine)))
            ok(cr["resolved"] == [] and cr2["resolved"] == ["contract_method:FooApi.get"],
               "review-fix-1215b: 跨仓契约对齐带上 service——不同服务的同路径契约不互相认领，同服务照常")

    # ---- evidence / rules / brief：符号链接闸、坏形状台账、业务域按边归并
    if hasattr(os, "symlink"):
        with _tmp("kw-1215b-sym-") as d, _tmp("kw-1215b-out-") as o:
            (d / "knowledge/cards").mkdir(parents=True)
            secret = o / "secret.md"
            secret.write_text("# t\n", encoding="utf-8")
            os.symlink(str(secret), str(d / "knowledge/cards/link.md"))
            ok(evidence_of(d, "[x](link.md#L1-L1)\n", "knowledge/cards/f.md") == {},
               "review-fix-1215b: 证据经仓库内符号链接指向仓库外——不读不算哈希（存在性/哈希 oracle 关掉）")
    with _tmp("kw-1215b-badled-") as d:
        (d / "knowledge").mkdir()
        doc = {"nodes": [{"id": "contract_method:A.m", "type": "contract_method", "name": "A.m",
                          "trigger": ["POST", "/x"], "contract": ["contract:A"]},
                         {"id": "table:t", "type": "table", "name": "t"}],
               "edges": ["oops", None,
                         {"from": "feature:f1", "rel": "consumes", "to": "contract_method:A.m", "evidence": [["A.java", 1, 1]]},
                         {"from": "feature:f1", "rel": "writes", "to": "table:t", "evidence": [["A.java", 2, 2]]}],
               "features": {"f1": {"title": "T", "domain": "order", "systems": ["s"]}}}
        (d / "knowledge/ledger.json").write_text(stable_json(doc), encoding="utf-8")
        res = rules_evaluate(d, open_index=False)
        sec = ledger_section(d, {"id": "f1", "title": "T", "picked": []})
        ok(isinstance(res["findings"], list) and isinstance(sec, list),
           "review-fix-1215b: edges 混字符串/null、contract/trigger 是列表——rules 与 brief 逐项跳过不裸崩")
    ws = {"domains": [{"id": "order", "display": "订单中心"}], "repos": [{"id": "a", "path": "."}, {"id": "b", "path": "."}],
          "identity": {}, "__file__": "kw-workspace.json"}

    def mkfeat(fid, domain_field):
        return {"nodes": [{"id": "table:t", "type": "table", "name": "t"}],
                "edges": [{"from": "feature:" + fid, "rel": "writes", "to": "table:t", "evidence": [["X.java", 1, 1]]},
                          {"from": "feature:" + fid, "rel": "belongs_to", "to": "domain:order", "provenance": "declared"}],
                "features": {fid: {"title": "T", "domain": domain_field, "systems": []}}}

    ok(_check_table_multi_writer(mkfeat("f1", "订单中心"), ws, "a", [("b", mkfeat("f2", "order"))], {"scope": "domain"}) == [],
       "review-fix-1215b: 同一域 id、旧台账存显示名——按 belongs_to 边归并，不报假的多域写表")

    # ---- doctor：越界链接不探不读、符号链接环、CRLF/BOM front matter、坏锚点至少 warn
    if has_tool("git"):
        with _tmp("kw-1215b-links-") as d, _tmp("kw-1215b-ext-") as o:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            ext = o / "outside.md"
            ext.write_text("# 外部标题\n", encoding="utf-8")
            rel = os.path.relpath(str(ext), str(d / "knowledge"))
            (d / "knowledge/p.md").write_text("[x](%s#nope)\n" % rel, encoding="utf-8")
            f1 = check_links(d, ["knowledge"])
            ext.unlink()
            f2 = check_links(d, ["knowledge"])
            ok([x["kind"] for x in f1] == ["outside-root"] and [x["kind"] for x in f2] == ["outside-root"],
               "review-fix-1215b: 越界链接存在与否都只报越界——不探仓库外文件、不读它的标题（%s / %s）"
               % ([x["kind"] for x in f1], [x["kind"] for x in f2]))
        with _tmp("kw-1215b-loop-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            os.symlink("loop", str(d / "knowledge/loop"))
            (d / "knowledge/p.md").write_text("[a](loop/x.md)\n", encoding="utf-8")
            f3 = check_links(d, ["knowledge"])
            ok([x["kind"] for x in f3] == ["missing-target"],
               "review-fix-1215b: 符号链接环转成 finding，整份体检不 traceback 中止")
        with _tmp("kw-1215b-fm-") as d:
            p = d / "fm.md"
            p.write_bytes(b"---\r\ntags: a b\r\n---\r\n\r\n# Real Heading\r\n")
            ok(md_headings(p) == ["real-heading"],
               "review-fix-1215b: CRLF 的 front matter 剥得掉，不产 tags-a-b 假锚点（%s）" % md_headings(p))
        with _tmp("kw-1215b-anchor-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            (d / "knowledge/t.md").write_text("# 存在的标题\n", encoding="utf-8")
            (d / "knowledge/p.md").write_text("[c](t.md#没有的标题)\n", encoding="utf-8")
            rows, findings = doctor(d)
            row = next(r for r in rows if r[1] == "链接检查")
            ok(findings and row[0] == "warn",
               "review-fix-1215b: 只有坏锚点时链接检查至少 warn，不再 ok 骗人（%s）" % (row,))

    # ---- cards / template：手写清单保护、空配置、空提议、缺卡点名、大小写别名
    if has_tool("git"):
        with _tmp("kw-1215b-own-") as d:
            (d / "knowledge/cards").mkdir(parents=True)
            (d / "knowledge/cards/index.md").write_text("# 我自己的笔记\n", encoding="utf-8")
            (d / "knowledge/cards/缺卡清单.md").write_text("# 我的缺卡笔记\n", encoding="utf-8")
            ok("不是引擎生成的卡片索引" in _err(write_index, d)
               and (d / "knowledge/cards/index.md").read_text(encoding="utf-8") == "# 我自己的笔记\n"
               and "不是引擎生成的缺卡清单" in _err(lambda: write_missing(d, []))
               and "不是引擎生成的缺卡清单" in _err(lambda: write_missing(d, [("f", "t", 1, "e")]))
               and (d / "knowledge/cards/缺卡清单.md").read_text(encoding="utf-8") == "# 我的缺卡笔记\n",
               "review-fix-1215b: 手写的 index.md / 缺卡清单.md 不删不覆盖（空 rows 分支也过抬头检查）")
        with _tmp("kw-1215b-cfg-") as d:
            (d / "knowledge").mkdir()
            (d / "knowledge/wiki.json").write_text("{}", encoding="utf-8")
            ok(tier_ids(d) == [], "review-fix-1215b: 合法的空配置 {} 不当坏配置（tier_ids 给空列表）")
        with _tmp("kw-1215b-prop-") as d:
            (d / "knowledge").mkdir()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = _cmd_propose(SimpleNamespace(by=None, json=False, write=True, workspace=None), d, [], {}, None)
            ok(rc == 3 and not (d / CARDS_NAME).exists(),
               "review-fix-1215b: 0 功能的提议不落空登记表——cards 不被锁进状态模式（rc=%s）" % rc)
        with _tmp("kw-1215b-cap-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            mkindex(d)
            (d / "knowledge/wiki.json").write_text(stable_json({"stacks": [], "modules": [], "ignore_globs": []}), encoding="utf-8")
            gs = []
            for i in range(13):
                e = {"id": "e%d" % i, "kind": "http_route", "trigger": "GET /x%d" % i, "title": "",
                     "file": "C%d.java" % i, "line": 1, "end_line": 1, "handler": "", "handler_id": "",
                     "signature": "", "has_doc": False, "container": False, "source": "regex"}
                gs.append({"id": "g%d" % i, "stack": "java-spring", "module": ".", "group": "C%d.java" % i,
                           "group_name": "C%d.java" % i, "title": "C%d" % i, "file": "C%d.java" % i,
                           "entries": [e], "files": ["C%d.java" % i], "page": "knowledge/entries/root/C%d.md" % i,
                           "tier": None})
            (d / "knowledge/entries").mkdir()
            (d / "knowledge/entries/entries.json").write_text(
                stable_json({"kw_version": KW_VERSION, "index": "regex-fallback", "groups": gs}), encoding="utf-8")
            (d / "knowledge/cards.json").write_text(stable_json(
                {"features": [{"id": "f%02d" % i, "title": "T%d" % i, "entries": ["C%d.java" % i]} for i in range(13)]}),
                encoding="utf-8")
            rc, out = _run(["cards"], d)
            ok(rc == 0 and "缺卡 13 张" in out and "只列前 12 张" in out
               and any(l.strip().startswith("f00") for l in out.split("\n"))
               and not [l for l in out.split("\n") if l.strip().startswith("f12")],
               "review-fix-1215b: 缺卡超过 12 张也点名前 12 张，其余报数指到缺卡清单")
    with _tmp("kw-1215b-tpl-") as d:
        base = d / "knowledge/template"
        base.mkdir(parents=True)
        (base / "readme.md").write_text("我的模板说明\n", encoding="utf-8")
        ok([m[0] for m in manual_templates(base)] == ["readme.md"],
           "review-fix-1215b: Linux 上 readme.md 与 README.md 是两份文件——仍算人工模板")
        real_exists = Path.exists

        def fake_exists(self):
            if self.name == "README.md" and (self.parent / "readme.md").is_file():
                return True
            return real_exists(self)

        Path.exists = fake_exists
        try:
            ok(manual_templates(base) == [] and _reserved_aliases(base) == [("readme.md", "README.md")],
               "review-fix-1215b: 大小写不敏感 FS 上 readme.md 即 README.md——不列人工模板，--write 前点名拦下")
        finally:
            Path.exists = real_exists

    # ---- BOM / CRLF 跨文件口径
    ok(pages_json('﻿{"pages":[{"path":"pages/index/index"}]}') == ["pages/index/index"],
       "review-fix-1215b: 带 BOM 的 pages.json 照认（loose_json 剥 BOM）")
    if has_tool("git"):
        with _tmp("kw-1215b-bom-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "package.json").write_text('﻿{"dependencies":{"lodash-es":"^4"}}', encoding="utf-8")
            libs = _scan_known_libs(d, ["package.json"])
            (d / "package.json").write_text("[]", encoding="utf-8")
            doc2, _ = build_infra(d, ["package.json"], {})
            ok([l["name"] for l in libs] == ["lodash-es"] and doc2["libraries"] == [],
               "review-fix-1215b: 带 BOM 的 package.json 认得出依赖；合法 JSON 但不是对象不 AttributeError 裸崩")
        with _tmp("kw-1215b-crlf-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge/cards").mkdir(parents=True)
            (d / "knowledge/cards/a.md").write_text(
                "---\nkind: feature_card\ncard: a\ntitle: A\ntags: [x]\n---\n正文\n", encoding="utf-8")
            write_index(d)
            p = d / "knowledge/cards/index.md"
            p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
            ok(not index_stale(d), "review-fix-1215b: CRLF 的卡片索引内容没动不算落后（to_lf 再比）")
        with _tmp("kw-1215b-infracrlf-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "src/util").mkdir(parents=True)
            (d / "src/util/U.java").write_text("public class U {\n    public static int f(int x) { return x; }\n}\n",
                                               encoding="utf-8")
            files = ["src/util/U.java"]
            doc, md = build_infra(d, files, {})
            (d / "knowledge").mkdir()
            write_if_changed(d / INFRA_NAME, stable_json(doc))
            write_if_changed(d / INFRA_MD, md)
            ok(not infra_drifted(d, files, {}), "review-fix-1215b: infra 清单与当前代码一致时不报漂移")
            for rel in (INFRA_NAME, INFRA_MD):
                p = d / rel
                p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
            ok(not infra_drifted(d, files, {}), "review-fix-1215b: CRLF 的 infra.json / infra.md 内容没动不算漂移")
        with _tmp("kw-1215b-testpom-") as d:
            (d / "src/test/resources/demo").mkdir(parents=True)
            (d / "src/test/resources/demo/pom.xml").write_text(
                "<project><dependencies><dependency><groupId>com.google.guava</groupId>"
                "<artifactId>guava</artifactId></dependency></dependencies></project>", encoding="utf-8")
            ok(_scan_known_libs(d, ["src/test/resources/demo/pom.xml"]) == [],
               "review-fix-1215b: 测试夹具里的样例 pom 不算项目真实依赖")

    # ---- skeleton / stacks：supertype 逗号、多声明符、contains 假值、concept 非字符串、证据去重、坏 --repo
    jl = ["public class UserDTO extends BaseDTO implements Serializable, Comparable<UserDTO> {",
          "    private Long id;", "}"]
    t = decl_text(jl, _node("UserDTO.java", "class", "UserDTO", 1, 3), "java", "UserDTO")
    ok(t and "Comparable" in t and "$END$" in t,
       "review-fix-1215b: supertype 列表的同层逗号不是声明段边界——模板不丢后面的超类型与类体（%s）" % t)
    jl2 = ["public class A {", "    private int x, y;", "}"]
    got = [decl_text(jl2, _node("A.java", "field", nm, 2, 2), "java", "A") for nm in ("x", "y")]
    ok(got == ["private int $FIELD_NAME$;", "private int $FIELD_NAME$;"],
       "review-fix-1215b: 一行多声明符共享类型前缀（%s）" % got)
    gl = ["package main", "", "var a, b int"]
    got = [decl_text(gl, _node("m.go", "variable", nm, 3, 3), "go", "m") for nm in ("a", "b")]
    ok(got == ["var $FIELD_NAME$ int", "var $FIELD_NAME$ int"],
       "review-fix-1215b: Go 类型写在最后的声明符之后——首段补后缀、后段补前缀（%s）" % got)
    ok("要是" in _err(_norm_rules, {"id": "my-fw", "detect": [{"file": "**/pom.xml", "contains": []}]})
       and "不认识的键" in _err(_norm_rules, {"id": "my-fw", "detect": [{"file": "**/pom.xml", "contain": "x"}]}),
       "review-fix-1215b: detect 的 contains 假值与拼错的键点名拦下，不静默当纯文件规则")
    ok("不对" in _err(_norm_facts, {"id": "x", "facts": {"named": [
        {"concept": ["topic"], "rel": "subscribes", "annotations": {"A": "v"}}]}}),
       "review-fix-1215b: facts 的 concept 写成列表给一句话，不 TypeError 裸崩")
    if has_tool("git"):
        with _tmp("kw-1215b-ev-") as d:
            (d / "src").mkdir()
            for i in range(3):
                (d / "src" / ("V%d.vue" % i)).write_text("<script>\nimport vue from 'vue'\n</script>\n", encoding="utf-8")
            reg = [{"id": "ts-vue", "languages": ["vue"], "entry_exts": [".vue"], "code_exts": [".vue"],
                    "code_detect": ["import vue"], "detect": []}]
            found = detect_stacks(["src/V%d.vue" % i for i in range(3)], d, reg)
            ok(found and len(found[0]["evidence"]) == 3,
               "review-fix-1215b: 扩展名与模式都命中的文件只计一处证据（%s）"
               % (len(found[0]["evidence"]) if found else None))
        bad = d / "nonexistent"
        ok("不存在" in _err(cmd_stack, SimpleNamespace(repo=str(bad), json=False, write=True, force=False))
           and not bad.exists(),
           "review-fix-1215b: stack --repo 拼错的路径点名拦下，不在错误位置建配置")

    # ---- codegraph / cli：已删未 rm 进 gone、pragma 锁、refresh 漂移信号、LEDGER_LINES
    if has_tool("git"):
        with _tmp("kw-1215b-gone-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "A.java").write_text("class A {}\n", encoding="utf-8")
            run(["git", "-C", str(d), "add", "-A"])
            g = _FakeGraph([_node("A.java", "class", "A", 1, 1)])
            g.files = {"A.java": ("java", False)}
            g.file_hashes = {"A.java": hashlib.sha256(b"class A {}\n").hexdigest()}
            g.file_mtimes, g.meta = {}, {"index_state": "complete"}
            (d / "A.java").unlink()
            files, _ = repo_files(d)
            st = graph_staleness(d, g, files, {})
            ok(st["gone"] == ["A.java"],
               "review-fix-1215b: 已删但未 git rm 的文件进 gone——doctor 不再假报索引一致（%s）" % st["gone"])
    conn = _sq.connect(":memory:")
    conn.executescript(_SCHEMA)
    conn.execute("insert into nodes values ('m:1','method','a','A::a','a/A.java','java',1,2,'','','[]')")
    conn.execute("insert into nodes values ('m:2','method','b','B::b','b/B.java','java',1,2,'','','[]')")
    conn.commit()
    with _tmp("kw-1215b-lock-") as d:
        g2 = Graph(conn, d)
        g2.calls = {"m:1": {"m:2"}}

        class _Locked:
            def execute(self, *a, **k):
                raise _sq.OperationalError("database is locked")

        g2.conn, g2._has_line = _Locked(), None
        ok(g2.call_sites("m:1", "m:2") == [],
           "review-fix-1215b: pragma table_info 也在锁的退路里——db 被 sync 占住时不裸崩")
    conn.close()
    if has_tool("git"):
        with _tmp("kw-1215b-empty-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            (d / "knowledge/wiki.json").write_text(stable_json({"stacks": [], "modules": [], "ignore_globs": []}),
                                                   encoding="utf-8")
            mkindex(d)
            (d / "knowledge/entries").mkdir()
            (d / "knowledge/entries/entries.json").write_text(
                stable_json({"kw_version": KW_VERSION, "index": "regex-fallback", "groups": []}), encoding="utf-8")
            rc, out = _run(["refresh", "--check", "--json"], d)
            pay = json.loads(out)
            ok(pay["entries"]["changed"] is False and pay["entries"]["had_index"] is True,
               "review-fix-1215b: 合法的 groups:[] 是有索引——entries_changed 不再永远为真（%s）" % pay["entries"])
        with _tmp("kw-1215b-nocg-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            (d / "knowledge/wiki.json").write_text(stable_json({"stacks": [], "modules": [], "ignore_globs": []}),
                                                   encoding="utf-8")
            (d / "knowledge/entries").mkdir()
            before = stable_json({"kw_version": KW_VERSION, "index": "regex-fallback", "groups": []})
            (d / "knowledge/entries/entries.json").write_text(before, encoding="utf-8")
            rc, out = _run(["refresh", "--check", "--json"], d)
            pay = json.loads(out)
            rc2, out2 = _run(["refresh", "--write"], d)
            ok("codegraph_missing" in pay["reasons"] and rc2 == 3
               and (d / "knowledge/entries/entries.json").read_text(encoding="utf-8") == before,
               "review-fix-1215b: 无索引无登记表也报 codegraph_missing；--write 先拒绝，entries 不半写")
        with _tmp("kw-1215b-tier-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "package.json").write_text('{"name":"app"}', encoding="utf-8")
            (d / "src/router").mkdir(parents=True)
            (d / "src/views").mkdir(parents=True)
            (d / "src/router/index.ts").write_text(
                "export default [{ path: '/', component: () => import('../views/HomeView.vue') }]\n", encoding="utf-8")
            (d / "src/views/HomeView.vue").write_text("<template><div/></template>\n", encoding="utf-8")
            (d / "knowledge").mkdir()
            cfg = {"stacks": ["ts-vue"], "modules": [{"path": ".", "stacks": ["ts-vue"]}],
                   "tiers": [{"id": "fe", "display": "前端", "match": ["src/**"]}]}
            (d / "knowledge/wiki.json").write_text(stable_json(cfg), encoding="utf-8")
            _run(["entries", "--write"], d)
            cfg["tiers"][0]["id"] = "web"
            (d / "knowledge/wiki.json").write_text(stable_json(cfg), encoding="utf-8")
            rc, out = _run(["refresh", "--check", "--json"], d)
            pay = json.loads(out)
            rc2, out2 = _run(["refresh", "--check"], d)
            ok(pay["entries"]["changed"] is True
               and any("knowledge/entries/fe/" in l and "knowledge/entries/web/" in l
                       for l in out2.split("\n") if "挪到了别的页" in l),
               "review-fix-1215b: 换档 id 的页迁移算漂移，提示带全路径（不再是 X.md → X.md）")
    doc = {"stats": {"types": {"contract_method": 2}, "rels": {"consumes": 1}, "features": 1, "with_edges": 1,
                     "consumers": 1, "table_users": 0, "depth": {"consumes": {"3": 1}}, "dropped": 3,
                     "unconsumed": ["contract_method:A.m"], "unused": ["contract_method:B.m"],
                     "unlinked": ["contract_method:C.m"], "no_provider": ["contract_method:D.m"], "no_domain": []},
           "call_depth": 3, "features": {"f1": {"title": "T"}}, "unresolved": ["x 没解出来"], "edges": [], "nodes": []}
    missed = [l for l in L.summary(doc, None, True) if not l.startswith(LEDGER_LINES)]
    ok(missed == [], "review-fix-1215b: ledger 汇总的盲区/无人调用/未解析提醒都在 LEDGER_LINES 里（%s）" % missed)

    # ---- pages / workspace / render / ontology
    if has_tool("git"):
        for label, edoc, want_rc, want_gone in (
                ("引擎写的空索引", {"kw_version": KW_VERSION, "index": "regex-fallback", "groups": []}, 0, True),
                ("手改坏的空索引", {"groups": []}, 3, False)):
            with _tmp("kw-1215b-prune-") as d:
                run(["git", "-C", str(d), "init", "-q"])
                (d / "knowledge").mkdir()
                (d / "knowledge/wiki.json").write_text(stable_json({"stacks": [], "modules": [], "ignore_globs": []}),
                                                       encoding="utf-8")
                mkindex(d)
                (d / "knowledge/entries/root").mkdir(parents=True)
                (d / "knowledge/entries/entries.json").write_text(stable_json(edoc), encoding="utf-8")
                (d / "knowledge/entries/root/Old.md").write_text("# 旧页\n", encoding="utf-8")
                rc, _ = _run(["pages", "--write"], d)
                gone = not (d / "knowledge/entries/root/Old.md").exists()
                ok(rc == want_rc and gone == want_gone,
                   "review-fix-1215b: %s——pages --write rc=%s 旧页清掉=%s（合法清空放行，手改坏仍拦）" % (label, rc, gone))
    LINE_CACHE.clear()
    yaml = ("openapi: 3.0.0\npaths:\n  /users:\n    post:\n      requestBody:\n        content:\n"
            "          application/json:\n            schema:\n              properties:\n"
            "                operationId: not-a-real-one\n      operationId: createUser\n")
    with _tmp("kw-1215b-oas-") as d:
        LINE_CACHE[(str(d), "openapi.yaml", None)] = yaml.split("\n")
        idx = openapi_index(d, ["openapi.yaml"])
        ok(idx == {("POST", "/users"): [("openapi.yaml", 11, "createUser")]},
           "review-fix-1215b: operationId 只认方法块自己那一层——schema 属性里的同名键不算（%s）" % idx)
    LINE_CACHE.clear()
    ok(boundary_tags(_node("AuthController.java", "method", "login", 1, 1)) == []
       and "日志" in boundary_tags(_node("LogHelper.java", "method", "log", 1, 1)),
       "review-fix-1215b: login/logic 不再被 ^log 标成日志边界，log 照常")
    ok(any("冒号" in s for s in shape_problems({"repos": [{"id": "a:b", "path": "./r1"}]})),
       "review-fix-1215b: 仓库 id 带冒号点名拦下（ident 与合并视图按冒号切）")
    if has_tool("git"):
        with _tmp("kw-1215b-ws-") as d:
            (d / "r1").mkdir()
            (d / "kw-workspace.json").write_text(stable_json(
                {"repos": [{"id": "a", "path": "./r1"}, {"id": "b", "path": "./r1"}]}), encoding="utf-8")
            ok("同一目录" in _err(ws_load, d / "kw-workspace.json"),
               "review-fix-1215b: 两个 id 指向同一目录——读进来就拦，台账不被合并两遍")
        with _tmp("kw-1215b-walk-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "knowledge").mkdir()
            cfg = {"stacks": [], "modules": [], "ignore_globs": []}
            (d / "knowledge/wiki.json").write_text(stable_json(cfg), encoding="utf-8")
            (d / "knowledge/infra.md").write_text("# 基础设施与公共工具清单（自动生成，勿手改）\n", encoding="utf-8")
            (d / "knowledge/infra-notes.md").write_text("# 补注\n", encoding="utf-8")
            (d / "knowledge/订单-实现走查.md").write_text("> **是什么**: 订单\n> **交付坐标**: `x`\n", encoding="utf-8")
            from .render import plan_render
            plan = dict(plan_render(d, [], cfg, wiring=False))
            walk = [l for l in plan.get("knowledge/README.md", "").split("\n") if l.startswith("| [")]
            ok(len(walk) == 1 and "订单" in walk[0],
               "review-fix-1215b: 生成的 infra.md 与补注 infra-notes.md 不混进实现走查索引（%s）" % walk)
    ok("本体里有的" in _err(bindings, [], {"extra_entries": [{"file": "A.java", "kind": "my_kind", "concept": "entri"}]})
       and "本体里有的" in _err(entry_binding, "my_kind", [],
                              {"extra_entries": [{"file": "A.java", "kind": "my_kind", "concept": "entri"}]}),
       "review-fix-1215b: extra_entries 拼错的 concept 报错，不显示成有效绑定、不静默当未绑定")
    ok(entry_binding("my_kind", [], {"extra_entries": [{"file": "A.java", "kind": "my_kind", "concept": "entry"}]})
       == {"concept": "entry", "channel": None},
       "review-fix-1215b: 拼对的 extra_entries 绑定照常")
    with _tmp("kw-1215b-trunc-") as d:
        (d / "src/util").mkdir(parents=True)
        for i in range(205):
            (d / "src/util" / ("U%03d.java" % i)).write_text(
                "public class U%03d {\n    public static int f%d(int x) { return x; }\n}\n" % (i, i), encoding="utf-8")
        doc, md = build_infra(d, ["src/util/U%03d.java" % i for i in range(205)], {})
        ok(doc["total_items"] == 205 and doc["truncated"] and "共 205 项" in md and "只列前 200 项" in md,
           "review-fix-1215b: 截断时人读清单报真实总数与上限，不再声称共 200 项")


def _t_review_fix_20261215c(ok):
    """2026-12-15 第六轮审查 P2 回修（20 条）：porcelain -z、stale 导航空层、fetches 三处漏边、
    render 纯 CR、缺卡清单压换行、cards 干跑拦 wrong、流式 sha256、登记表形状、extends_pattern、
    ignore_globs 字符串、skeleton 同名占位符、doctor NUL、infra 生效区/exclusions/措辞、argparse 契约、文档漂移。"""
    from .codegraph import _added_since_index, graph_staleness
    from .infra import _scan_known_libs, build_infra, parse_infra_notes
    from .ledger import _Ledger
    from .render import _eol, _replace_block
    from .skeleton import placeholderize
    from .stacks import cmd_stack
    from . import stacks as stacks_mod

    schema = """
        create table nodes (id text, kind text, name text, qualified_name text, file_path text, language text,
                            start_line integer, end_line integer, signature text, docstring text, decorators text);
        create table edges (source text, target text, kind text, metadata text, line integer, col integer, provenance text);
        create table files (path text, language text, generated integer);
        create table unresolved_refs (from_node_id text, reference_name text, reference_kind text);
        create table project_metadata (key text, value text);
    """

    def mk_db(repo, nodes=(), files=(), meta=(), extra_cols=""):
        (repo / ".codegraph").mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(repo / ".codegraph/codegraph.db"))
        db.executescript(schema.replace("generated integer)", "generated integer" + extra_cols + ")") if extra_cols else schema)
        for r in nodes:
            db.execute("insert into nodes values (?,?,?,'',?,?,?,?,'','','[]')", r)
        for row in files:
            row = tuple(row) + (0,) if len(row) == 2 else tuple(row)   # generated 列缺省 0
            db.execute("insert into files values (%s)" % ",".join("?" * len(row)), row)
        for k, v in meta:
            db.execute("insert into project_metadata values (?,?)", (k, v))
        db.commit()
        db.close()

    def mk_e(eid, kind, f, trig):
        return {"id": eid, "kind": kind, "file": f, "line": 1, "end_line": 1, "handler": f, "handler_id": "",
                "trigger": trig, "signature": "", "source": "codegraph", "title": "", "has_doc": False, "container": False}

    def mk_g(gid, stack, entries, tier="backend"):
        return {"id": gid, "stack": stack, "module": "src", "tier": tier, "group": gid, "group_name": gid,
                "title": gid, "file": entries[0]["file"], "files": sorted({e["file"] for e in entries}),
                "page": "knowledge/entries/%s/%s.md" % (tier, gid), "entries": entries}

    def run_kw(argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = main(argv)
        return rc, buf.getvalue()

    # 1. porcelain -z：含空格/引号/尾随空格的新增、重命名、提交后的新文件都报得出（indexed_at_commit 生产路径）
    if has_tool("git"):
        with _tmp("kw-selftest-porcelain-") as d:
            def git(*a):
                run(["git", "-C", str(d)] + list(a))
            git("init", "-q")
            git("config", "user.email", "t@t")
            git("config", "user.name", "t")
            (d / "base.java").write_text("class Base {}\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", "base")
            sha = (run(["git", "-C", str(d), "rev-parse", "HEAD"]) or "").strip()
            mk_db(d, files=[("base.java", "java")], meta=[("indexed_at_commit", sha)])
            os.utime(d / ".codegraph/codegraph.db", (1000000, 1000000))
            (d / "committed new.java").write_text("class C {}\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", "c")
            for rel in ("new file.java", 'quo"te.java', "tail .java"):
                (d / rel).write_text("class N {}\n", encoding="utf-8")
            git("mv", "base.java", "renamed file.java")
            g = open_graph(d)
            allf = sorted(os.path.relpath(os.path.join(dp, f), d) for dp, _, fns in os.walk(d)
                          for f in fns if ".git" not in dp and ".codegraph" not in dp)
            added = _added_since_index(d, g, allf, {})
            ok(all(x in added for x in ("new file.java", 'quo"te.java', "tail .java", "renamed file.java", "committed new.java")),
               "review-fix-1215c: porcelain -z 含空格/引号/尾随空格的新增与重命名都报得出（%s）" % added)

    # 1b. git 拿不到部分答案（基准提交不在浅克隆边界里、diff 报错）：退回全量扫，不把 git 的失败当成「没有新增」
    if has_tool("git"):
        with _tmp("kw-selftest-gitbroke-") as d:
            def git(*a):
                run(["git", "-C", str(d)] + list(a))
            git("init", "-q")
            git("config", "user.email", "t@t")
            git("config", "user.name", "t")
            (d / "base.java").write_text("class Base {}\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", "base")
            mk_db(d, files=[("base.java", "java")], meta=[("indexed_at_commit", "0" * 40)])   # 盘上没有这个提交：git diff 必败
            os.utime(d / ".codegraph/codegraph.db", (1000000, 1000000))
            (d / "late.java").write_text("class Late {}\n", encoding="utf-8")
            g = open_graph(d)
            allf = sorted(os.path.relpath(os.path.join(dp, f), d) for dp, _, fns in os.walk(d)
                          for f in fns if ".git" not in dp and ".codegraph" not in dp)
            added = _added_since_index(d, g, allf, {})
            ok("late.java" in added,
               "review-fix-1216: git diff 报错（基准提交不在）不当成「没有新增」——退回全量扫照样报得出（%s）" % added)

    # 2. stale：只有导航/保留页时叙事层「还没建」，不说「不用动」；有内容页缺 claims 仍退 1
    if has_tool("git"):
        with _tmp("kw-selftest-navstale-") as d:
            run(["git", "-C", str(d), "init", "-q"])
            (d / "openwiki").mkdir()
            (d / "openwiki/index.md").write_text("# 导航\n", encoding="utf-8")
            (d / "openwiki/log.md").write_text("# 日志\n", encoding="utf-8")
            rc, out = run_kw(["stale", "--repo", str(d)])
            ok(rc == 0 and "还没建" in out and "不用动" not in out,
               "review-fix-1215c: 仅 index.md/log.md 时 stale 说「还没建」，不假绿灯「不用动」")
            (d / "openwiki/page.md").write_text("# 内容\n", encoding="utf-8")
            rc2, out2 = run_kw(["stale", "--repo", str(d)])
            ok(rc2 == 1 and "缺少 claims" in out2,
               "review-fix-1215c: 有内容页缺 claims 仍退 1（没比对过的不算没过期）")

    # 3-5. fetches：barrel re-export / 副作用 import 跟得下去；同行多路由各归各；拓宽/降深重展后继
    with _tmp("kw-selftest-fetches-") as d:
        (d / "src").mkdir()
        for rel, body in {
            "src/page.vue": "<script>\nimport {getUser} from './barrel';\nimport './side';\n</script>\n",
            "src/barrel.js": "export {getUser} from './api';\n",
            "src/api.js": "export function getUser(){ return fetch('/api/user/7'); }\n",
            "src/side.js": "fetch('/api/side/route');\n",
            "src/page2.vue": "<script>\nimport './many';\n</script>\n",
            "src/many.js": 'fetch("/api/user/7");fetch("/api/user/7/roles")\n',
        }.items():
            (d / rel).write_text(body, encoding="utf-8")
        mk_db(d, nodes=[("f:getUser", "function", "getUser", "src/api.js", "javascript", 1, 1)],
              files=[(p, "javascript") for p in ("src/api.js", "src/barrel.js", "src/side.js", "src/many.js")]
              + [("src/page.vue", "vue"), ("src/page2.vue", "vue")])
        files = ["src/page.vue", "src/barrel.js", "src/api.js", "src/side.js", "src/page2.vue", "src/many.js"]
        reg = load_registry()
        gp = mk_g("page", "ts-vue", [mk_e("page_route|src/page.vue|p", "page_route", "src/page.vue", "page src/page.vue")], "frontend")
        gp2 = mk_g("page2", "ts-vue", [mk_e("page_route|src/page2.vue|p", "page_route", "src/page2.vue", "page src/page2.vue")], "frontend")
        gh = mk_g("Api", "java-spring", [
            mk_e("http_route|Api.java|u7", "http_route", "src/Api.java", "GET /api/user/7"),
            mk_e("http_route|Api.java|side", "http_route", "src/Api.java", "GET /api/side/route"),
            mk_e("http_route|Api.java|uid", "http_route", "src/Api.java", "GET /api/user/:id"),
            mk_e("http_route|Api.java|roles", "http_route", "src/Api.java", "GET /api/user/:id/roles")])
        led = _Ledger(d, files, {}, reg, Graph(sqlite3.connect(str(d / ".codegraph/codegraph.db")), d))
        led.fetches([{"id": "fe", "picked": [(gp, gp["entries"][0])]},
                     {"id": "fe2", "picked": [(gp2, gp2["entries"][0])]}], [gp, gp2, gh], 3)
        fe = {k[2] for k in led.edges if k[1] == "fetches" and k[0] == "feature:fe"}
        fe2 = {k[2] for k in led.edges if k[1] == "fetches" and k[0] == "feature:fe2"}
        ok({"entry:/api/user/7", "entry:/api/side/route"} <= fe,
           "review-fix-1215c: fetches 跟 barrel 的 export…from 与副作用 import（%s）" % sorted(fe))
        ok({"entry:/api/user/:id", "entry:/api/user/:id/roles"} <= fe2,
           "review-fix-1215c: 同行两处 fetch 各归各的路由，不再只留最长（%s）" % sorted(fe2))
    with _tmp("kw-selftest-fetchdepth-") as d:
        (d / "src").mkdir()
        for rel, body in {
            "src/page.vue": "<script>\nimport {fn} from './c';\nimport './b';\nimport './late';\n</script>\n",
            "src/b.js": "import './x';\n", "src/x.js": "import './d';\n",
            "src/late.js": "import * as c from './c';\n",
            "src/c.js": "import './d';\nexport function fn(){ return 1; }\n",
            "src/d.js": "import './e';\n", "src/e.js": "fetch('/api/deep/route');\n",
        }.items():
            (d / rel).write_text(body, encoding="utf-8")
        mk_db(d, nodes=[("f:fn", "function", "fn", "src/c.js", "javascript", 2, 2)],
              files=[(p, "javascript") for p in ("src/b.js", "src/x.js", "src/late.js", "src/c.js", "src/d.js", "src/e.js")]
              + [("src/page.vue", "vue")])
        f3 = ["src/page.vue", "src/b.js", "src/x.js", "src/late.js", "src/c.js", "src/d.js", "src/e.js"]
        gp = mk_g("p", "ts-vue", [mk_e("page_route|src/page.vue|p", "page_route", "src/page.vue", "page src/page.vue")], "frontend")
        gh = mk_g("H", "java-spring", [mk_e("http_route|H.java|deep", "http_route", "src/H.java", "GET /api/deep/route")])
        led = _Ledger(d, f3, {}, load_registry(), Graph(sqlite3.connect(str(d / ".codegraph/codegraph.db")), d))
        led.fetches([{"id": "f", "picked": [(gp, gp["entries"][0])]}], [gp, gh], 3)
        got = {k[2] for k in led.edges if k[1] == "fetches"}
        ok("entry:/api/deep/route" in got,
           "review-fix-1215c: 先具名后拓宽、后继已按更深层排过——降深重展后深层路由不漏（%s）" % sorted(got))

    # 6. render：纯 CR 老文件追加/替换保 CR，不混 LF
    ok(_eol("a\rb") == "\r" and _eol("a\r\nb") == "\r\n" and _eol("a\nb") == "\n",
       "review-fix-1215c: _eol 纯 CR 给 CR")
    replaced = _replace_block("old mac\rsecond line\r", AGENTS_START, AGENTS_END, "NEW")
    ok("\n" not in replaced and "NEW" in replaced,
       "review-fix-1215c: 纯 CR 文件无标记追加段不混 LF")

    # 7. 缺卡清单：标题里的换行压成空格，不撑破表格
    page = missing_page([("f1", "第一行\n| 注入行 | x | y | z |", 1, "入口A")])
    rows = [l for l in page.splitlines() if l.startswith("| `f1`")]
    ok(len(rows) == 1 and "第一行 \\| 注入行" in rows[0]
       and rows[0].count("|") - rows[0].count("\\|") == 5,
       "review-fix-1215c: 缺卡清单标题含换行不撑破表格")

    # 8. cards：登记表写错时空跑/--json 也退 1（干跑当 CI 闸不假绿）
    with _tmp("kw-selftest-cardswrong-") as d:
        (d / "knowledge/entries").mkdir(parents=True)
        (d / CONFIG_NAME).write_text(stable_json({"stacks": [], "modules": []}), encoding="utf-8")
        (d / ENTRIES_NAME).write_text(stable_json({"kw_version": KW_VERSION, "groups": []}), encoding="utf-8")
        (d / "knowledge/cards.json").write_text(stable_json(
            {"features": [{"id": "f1", "title": "t", "tier": "nope", "entries": []}]}), encoding="utf-8")
        mk_db(d)
        rc, out = run_kw(["cards", "--repo", str(d), "--json"])
        ok(rc == 1 and "bad_tier" in out,
           "review-fix-1215c: 登记表写错（拼错的档）cards 干跑退 1（rc=%s）" % rc)

    # 9. graph_staleness：多块大文件流式 sha256，改没改判得对
    with _tmp("kw-selftest-bighash-") as d:
        (d / "big.py").write_text("x = 1\n" + "# pad\n" * 400000, encoding="utf-8")   # > 1MB，跨多个读块
        old = hashlib.sha256(b"old content\n").hexdigest()
        mk_db(d, files=[("big.py", "python", 0, old)], extra_cols=", content_hash text")
        g = open_graph(d)
        st = graph_staleness(d, g, ["big.py"])
        ok(st["modified"] == ["big.py"],
           "review-fix-1215c: 跨块大文件流式 sha256 判得出 modified（%s）" % st["modified"])

    # 10-11. 发行登记表：合法 JSON 但非对象/缺 id/非字符串 id 点名；extends_pattern 坏正则点名
    with _tmp("kw-selftest-badpack2-") as home:
        (home / "stacks").mkdir()
        real_home = stacks_mod.KW_HOME
        stacks_mod.KW_HOME = home
        try:
            msgs = []
            for name, body in [("bad1.json", "[]"), ("bad2.json", '{"entry_exts":[".py"]}'),
                               ("bad3.json", '{"id":123,"entry_exts":[".py"]}')]:
                (home / "stacks" / name).write_text(body, encoding="utf-8")
                msgs.append(_err(load_registry))
                (home / "stacks" / name).unlink()
            ok(all(n in m for n, m in zip(("bad1.json", "bad2.json", "bad3.json"), msgs)),
               "review-fix-1215c: 非对象/缺 id/非字符串 id 的登记表点名报错，不静默丢")
            (home / "stacks/bad4.json").write_text(stable_json(
                {"id": "mini", "entry_exts": [".py"], "entries": [{"kind": "k", "extends_pattern": "["}]}), encoding="utf-8")
            m4 = _err(load_registry)
            (home / "stacks/bad4.json").write_text(stable_json(
                {"id": "mini", "entry_exts": [".py"], "entries": [{"kind": "k", "extends_pattern": 5}]}), encoding="utf-8")
            m5 = _err(load_registry)
            ok("extends_pattern" in m4 and "extends_pattern" in m5,
               "review-fix-1215c: extends_pattern 坏正则/非字符串在 load_registry 点名，不留到扫描时裸崩")
        finally:
            stacks_mod.KW_HOME = real_home

    # 12. stack --force：ignore_globs 手写成单个字符串也不丢用户裁决
    with _tmp("kw-selftest-igstr-") as d:
        (d / "src").mkdir()
        (d / "src/a.py").write_text("x = 1\n", encoding="utf-8")
        (d / "knowledge").mkdir()
        (d / CONFIG_NAME).write_text(stable_json({"ignore_globs": "mysrc/out/"}), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_stack(SimpleNamespace(repo=str(d), json=False, write=True, force=True))
        cfg = json.loads((d / CONFIG_NAME).read_text(encoding="utf-8"))
        ok("mysrc/out/" in cfg["ignore_globs"],
           "review-fix-1215c: ignore_globs 写成字符串 --force 重建仍保留（%s）" % cfg["ignore_globs"])

    # 13. skeleton：类型与声明同名时占位符不互换
    v = placeholderize("private Foo Foo;", "java", "Foo", "$FIELD_NAME$", "var")
    f = placeholderize("public Foo Foo()", "java", "Foo", "$FUNC_NAME$", "func")
    n = placeholderize("private Foo bar;", "java", "bar", "$FIELD_NAME$", "var")
    ok(v and f and n and v.index("$TYPE$") < v.index("$FIELD_NAME$")
       and f.index("$TYPE$") < f.index("$FUNC_NAME$") and "$FIELD_NAME$" in n,
       "review-fix-1215c: private Foo Foo; → %s；public Foo Foo() → %s" % (v, f))

    # 14. doctor：%00 链接转 finding，不裸栈崩全体检
    with _tmp("kw-selftest-nullink-") as d:
        (d / "knowledge").mkdir()
        (d / "knowledge/a.md").write_text("[z](a%00b.md)\n", encoding="utf-8")
        findings = check_links(d, ["knowledge"])
        ok(any(f["kind"] == "missing-target" and "非法字符" in f["hint"] for f in findings),
           "review-fix-1215c: NUL 链接按目标解析不了报，不 ValueError 裸栈")

    # 15. infra 生效区：围栏里的示例标题不算数，## 后空格数不限
    notes = parse_infra_notes("##  生效区\n### DateUtils\n- 推荐用\n```\n## 草稿区\n### 假标题\n- 不该收\n```\n### hutool\n- 禁用\n## 草稿区\n### 真草稿\n- 不收\n")
    ok(notes == {"DateUtils": ["- 推荐用"], "hutool": ["- 禁用"]},
       "review-fix-1215c: 生效区跳围栏、认双空格（%s）" % notes)

    # 16. infra 认库：exclusions 里/注释里的不算已引入
    with _tmp("kw-selftest-excl-") as d:
        (d / "pom.xml").write_text(
            "<project><dependencies><dependency><groupId>com.google.guava</groupId><artifactId>guava</artifactId>"
            "<exclusions><exclusion><groupId>org.slf4j</groupId><artifactId>slf4j-api</artifactId></exclusion></exclusions>"
            "</dependency></dependencies><!-- hutool 曾经用过 --></project>", encoding="utf-8")
        names = [l["name"] for l in _scan_known_libs(d, ["pom.xml"])]
        ok("guava" in names and "hutool" not in names and "slf4j" not in names,
           "review-fix-1215c: exclusions/注释里的库不算已引入（%s）" % names)

    # 16b. infra 认库：dependencyManagement 里锁版本的、Gradle exclude 掉的不算已引入
    with _tmp("kw-selftest-depmgmt-") as d:
        (d / "pom.xml").write_text(
            "<project><dependencyManagement><dependencies><dependency><groupId>com.google.guava</groupId>"
            "<artifactId>guava</artifactId></dependency></dependencies></dependencyManagement></project>", encoding="utf-8")
        (d / "build.gradle").write_text("dependencies { implementation 'cn.hutool:hutool-all:5.8.0' }\n"
                                        "configurations.all { exclude group: 'com.google.guava' }\n", encoding="utf-8")
        names = [l["name"] for l in _scan_known_libs(d, ["pom.xml", "build.gradle"])]
        ok("hutool" in names and "guava" not in names,
           "review-fix-1216: dependencyManagement 只锁版本、Gradle 的 exclude 是排除——都不算已引入（%s）" % names)
    # 16c. infra-notes 不是 UTF-8：报一句话停下，不把替换字符渲染进 infra.md
    with _tmp("kw-selftest-notesutf-") as d:
        (d / "knowledge").mkdir()
        (d / "knowledge" / "infra.json").write_text('{"kw_version": "0.4.0"}', encoding="utf-8")
        (d / "knowledge" / "infra-notes.md").write_bytes(("# 补注\n## 生效区\n### hutool\n- 禁用\n").encode("gbk"))
        try:
            build_infra(d, [], None)
            ok(False, "review-fix-1216: 非 UTF-8 的 infra-notes 报 KwError，不静默渲染替换字符")
        except KwError as e:
            ok("infra-notes" in str(e) and "UTF-8" in str(e),
               "review-fix-1216: 非 UTF-8 的 infra-notes 报 KwError，不静默渲染替换字符（%s）" % e)

    # 17. infra.md 措辞：方法超 24 时不说「完整列表见 infra.json」
    with _tmp("kw-selftest-methodcap-") as d:
        (d / "util").mkdir()
        (d / "util/big.py").write_text("".join("def f%d():\n    pass\n" % i for i in range(25)), encoding="utf-8")
        (d / "util/small.py").write_text("".join("def g%d():\n    pass\n" % i for i in range(13)), encoding="utf-8")
        doc, md = build_infra(d, ["util/big.py", "util/small.py"], {"infra": {"include_globs": ["**"]}})
        ok("前 24 个见 `knowledge/infra.json`" in md and "完整列表见 `knowledge/infra.json`" in md,
           "review-fix-1215c: 方法超上限说「前 24 个」，没超的仍说「完整列表」")

    # 18. argparse：输入有误退 3 + 中文一句话；没给子命令仍退 2
    rc, out = run_kw(["--bogus"])
    rc2, _ = run_kw(["stack", "--nope"])
    rc3, _ = run_kw([])
    ok(rc == 3 and "参数有误" in out and rc2 == 3 and rc3 == 2,
       "review-fix-1215c: 参数有误退 3 中文一句话（%s），没给子命令退 2" % out.strip()[:50])

    # 19-20. 文档契约：节号与空弹头
    pipe = (KW_HOME / "references/pipeline.md").read_text(encoding="utf-8")
    boot = (KW_HOME / "references/bootstrap.md").read_text(encoding="utf-8")
    dev = (KW_HOME / "DEVELOPERS.md").read_text(encoding="utf-8")
    ok("第 3、10、11 节（表、关联系统接口、中间件与应用场景）" in pipe and "第 3、10、11 节的起点材料" in boot,
       "review-fix-1215c: pipeline/bootstrap 的台账起点节号是 3、10、11")
    ok("`page_file_glob` / `page_file_skip_glob`：页面文件约定" in dev,
       "review-fix-1215c: DEVELOPERS 的 page_file_glob 弹头有正文")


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
    group("源码扫描：词法、括号匹配、声明块、注解与说明（手写的文件与节点，不依赖索引）", _t_scan)
    group("角色回修（2026-12-02 审查）", _t_roles_fix, _t_roles_fix_calls)
    group("复审回修（2026-12-03 复审里落在 roles / skeleton / stacks / util 的 5 条）", _t_recheck_fix)
    group("全仓库复审回修（2026-12-03 的 14 条）", _t_worktree_fix)
    group("第二次复审回修（2026-12-03 晚的 11 条）", _t_rereview_fix)
    group("第三次复审回修（2026-12-03 晚的 6 条）", _t_rereview3_fix)
    group("第四次复审回修（2026-12-04 的 12 处）", _t_rereview4_fix)
    group("调用边的可信度（手搭的最小索引库，不依赖 codegraph）", _t_calls, _t_codegraph_fix)
    indexed = has_tool("codegraph")
    print("夹具仓（%s索引）" % ("带" if indexed else "不带"))
    _safe(ok, _t_repo, indexed)
    group("第一层的人工模板（手写的目录，不依赖夹具仓）", _t_manual_templates)
    group("依赖台账（手搭的最小索引库，不依赖夹具仓与 codegraph）", _t_ledger)
    group("保鲜与登记表的零件（手写的数据与临时目录，不依赖夹具仓）", _t_refresh_parts)
    group("本体（手写的数据，不依赖夹具仓与索引）", _t_ontology)
    group("工作区、业务域、前端调后端与跨仓库合并（手搭双仓，不依赖夹具仓与 codegraph）", _t_workspace)
    group("架构治理规则与基线冻结（不依赖夹具仓与 codegraph）", _t_rules)
    group("2026-12-12 max 审查回修（手写的数据，不依赖夹具仓与索引）", _t_review_fix)
    group("基础设施与公共工具清单（kw.py infra，不依赖夹具仓与索引）", _t_infra)
    group("2026-12-14 max 审查回修（不依赖夹具仓与索引）", _t_review_fix_20261214)
    group("2026-12-14 深度审查回修第二批（不依赖夹具仓与索引）", _t_review_fix_20261214b)
    group("2026-12-15 深度审查回修（8 条 P1，手写的数据；子目录用例要 git）", _t_review_fix_20261215)
    group("2026-12-15 深度审查回修第二批（61 条里的手写数据用例；仓库用例要 git）", _t_review_fix_20261215b)
    group("2026-12-15 第六轮审查 P2 回修（20 条，手写的数据；porcelain/stale 用例要 git）", _t_review_fix_20261215c)
    group("自检自己的兜底", _t_harness)
    print("自检：%d 通过，%d 失败。" % (n[0], n[1]))
    return 1 if n[1] else 0
