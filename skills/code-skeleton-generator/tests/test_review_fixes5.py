"""2026-12-05 第五轮 max 复审的 13 条回修，每条一个用例（编号同 docs/code-review/2026-12-05-fifth-review-max.md）。

依赖真工具的用例在工具缺失时 skip；其余在进程内直接调 sk.py 的函数，外部命令一律用假的 node / ArchUnit 输出。
"""
from __future__ import annotations

import inspect
import json
import re
import subprocess

import pytest

import sk as skm
from conftest import (
    BASE, PLAN, RULES, SKELETON,
    boot, fake_tool, needs_arch, needs_checkstyle, needs_eslint, needs_node, state, write,
)
from test_review_fixes import _on_path, _stripped

JAVA = "src/main/java/com/demo"
PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR


def _commit_all(repo):
    """把现在的内容提交掉：之后改文件才有「相对 HEAD 的新增行」可用。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)


def _added(repo, rel):
    """这个文件相对 HEAD 新增的行（git 的口径：只数 \\n）。"""
    return skm._added_lines(repo, rel)


def _tsc_env(repo, monkeypatch, canned, rc):
    """一个假的前端包：package.json、tsconfig、假 node（吐 canned、退 rc）。"""
    write(repo, "fe/package.json", "{}")
    write(repo, "fe/tsconfig.json", json.dumps({"include": ["src/**/*"]}))
    write(repo, "fe/node_modules/vue-tsc/bin/vue-tsc.js", "")
    node = fake_tool(repo, "node", f"cat <<'CANNED'\n{canned}CANNED\nexit {rc}\n")
    _on_path(monkeypatch, node)


# ==================== important ====================


@needs_eslint
def test_V1a_rules_gate_recomputes_a_part_after_filtering_to_added_lines(repo):
    """modify 文件唯一的硬发现在历史行上：过滤后这一部件是过的，不是「ESLint FAIL（0 条）」的死循环。"""
    src = write(repo, "src/a.ts", "export function bad(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
                                "  throw new Error('TODO')\n}\n")
    _commit_all(repo)
    src.write_text(src.read_text(encoding="utf-8") + "// 登记一个入口\n", encoding="utf-8")
    g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/a.ts", "action": "modify"}])
    assert g.status == PASS and not g.items, (g.status, g.note, [(i.rule, i.line) for i in g.items])
    assert "ESLint PASS（0 条）" in g.note and "FAIL（0 条）" not in g.note


@needs_checkstyle
def test_V1b_parse_finding_on_a_modified_file_is_kept(repo):
    """modify 文件里新增的语法错误：PARSE（行 0）不随新增行过滤丢掉，照旧单列一条、关卡 FAIL。"""
    src = write(repo, "src/main/java/com/x/A.java", "package com.x;\n\n/** A。 */\nclass A {\n}\n")
    _commit_all(repo)
    src.write_text("package com.x;\n\n/** A。 */\nclass A {\n    void broken( {\n}\n", encoding="utf-8")
    g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert g.status == FAIL and [(i.rule, i.line) for i in g.items] == [("PARSE", 0)], (g.status, g.note, g.items)
    assert "Checkstyle FAIL（1 条）" in g.note


def test_V2_listfiles_reconciliation_also_runs_when_tsc_exits_nonzero(repo, monkeypatch):
    """既有代码有类型错误（tsc 退非零）时照样对账：include 外的计划文件是 SKIPPED，不是「既有代码不计」的 PASS。"""
    write(repo, "fe/src/a.ts", "export const a = 1\n")
    write(repo, "fe/src/old.ts", "export const o = 1\n")
    old = (repo / "fe/src/old.ts").resolve()
    _tsc_env(repo, monkeypatch, f"{old}\nsrc/old.ts(3,1): error TS2322: 既有代码的错。\n", 2)
    g = skm.compile_gate(repo, RULES, ["fe/src/a.ts"], None, 30)
    assert g.status == SKIPPED and "a.ts" in g.note and "不在 tsconfig 程序里" in g.note, g.note
    assert "既有代码有 1 条类型错误" in g.note                      # 既有错误照旧说明，但不计


def test_V3_draft_anywhere_in_the_header_wins_over_a_stale_confirmed():
    """头部区出现过一个不是精确 Confirmed 的状态行就按 Draft（HEAD 的保守不变量）：旧的 Confirmed 行压在真状态之上、
    tab 当列表标记的，都绕不过草稿门禁。"""
    s = skm._design_status
    assert s("# d\n\n状态: Confirmed\n\n状态: Draft\n") == "Draft"
    assert s("# d\n\n*\t状态: Confirmed\n\n状态: Draft\n") == "Draft"
    assert s("# d\n\n+\t状态: Confirmed\n\n状态: draft\n") == "Draft"
    assert s("# d\n\n状态: Confirmed\n\n状态机设计如下\n") == "Confirmed"      # 既有口径：正文说到状态不算
    assert s("# d\n\n> 旧：状态: Draft\n\n状态: Confirmed\n") == "Confirmed"    # 既有口径：引文不算


def test_V4_missing_plan_classes_are_named_in_the_scope_error(repo, monkeypatch):
    """SCOPE 对账少了类时点名是哪一个（ArchGate 的 MISS 行）。"""
    write(repo, f"{JAVA}/a/A.java", "package com.demo.a;\n\n/** A。 */\npublic class A {\n}\n")
    write(repo, f"{JAVA}/b/B.java", "package com.demo.b;\n\n/** B。 */\npublic class B {\n}\n")
    monkeypatch.setattr(skm, "_run", lambda *a, **k: (0, "MISS\tcom.demo.b.B\nSCOPE\t414\t1\nPASS\tDIP-1\nSUMMARY\t0\n"))
    g = skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/a/A.java", f"{JAVA}/b/B.java"], "target/classes")
    assert g.status == ERROR and "com.demo.b.B" in g.note and "com.demo.a.A" not in g.note, g.note


@needs_arch
def test_V4_nested_classes_do_not_stand_in_for_a_missing_plan_class(repo):
    """SCOPE 的「计划内 N 个」数的是不同的顶层类：一个计划类的嵌套类顶替不了一个没进编译产物的计划类。"""
    sources = {
        f"{JAVA}/a/A.java": "package com.demo.a;\n\n/** A。 */\npublic class A {\n\n    /** 嵌套类。 */\n"
                            "    public static class Inner {\n    }\n}\n",
        f"{JAVA}/b/B.java": "package com.demo.b;\n\n/** B。 */\npublic class B {\n}\n",
    }
    for rel, code in sources.items():
        write(repo, rel, code)
    (repo / "target/classes").mkdir(parents=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "target/classes"), str(repo / f"{JAVA}/a/A.java")],
                   check=True)                                    # B 的源码在、class 不在（陈旧的输出目录）
    g = skm.arch_gate(repo, RULES, "impl", list(sources))
    assert g.status == ERROR and "计划内 2 个类只进去了 1 个" in g.note and "com.demo.b.B" in g.note, g.note


def test_V5_js_errors_count_as_source_errors_in_the_triage(repo, monkeypatch):
    """allowJs / checkJs 项目里既有 .js 的类型错误是「既有代码不计」，不是说成 tsconfig 坏了的 ERROR。"""
    write(repo, "fe/src/a.ts", "export const a = 1\n")
    write(repo, "fe/src/legacy.js", "module.exports = 1\n")
    a = (repo / "fe/src/a.ts").resolve()
    _tsc_env(repo, monkeypatch, f"{a}\nsrc/legacy.js(3,1): error TS2322: checkJs 报的错。\n", 2)
    g = skm.compile_gate(repo, RULES, ["fe/src/a.ts"], None, 30)
    assert g.status == PASS and "既有代码有 1 条类型错误" in g.note and "tsconfig" not in g.note, g.note


@needs_arch
def test_V6_arrays_of_impl_suffixed_interfaces_or_enums_are_not_dependencies_on_impl_classes(repo):
    """依赖写成 `ConvertImpl[]`（接口）/ `StatusImpl[]`（枚举）不报 DIP-2：接口 / 枚举判在元素类型上，不在数组类上。"""
    sources = {
        f"{JAVA}/svc/Svc.java": "package com.demo.svc;\n\n/** 接口。 */\npublic interface Svc {\n}\n",
        f"{JAVA}/util/ConvertImpl.java": "package com.demo.util;\n\n/** 名字带 Impl 的接口。 */\npublic interface ConvertImpl {\n}\n",
        f"{JAVA}/util/StatusImpl.java": "package com.demo.util;\n\n/** 名字带 Impl 的枚举。 */\npublic enum StatusImpl {\n    A\n}\n",
        f"{JAVA}/svc/Holder.java": """package com.demo.svc;

import com.demo.util.ConvertImpl;
import com.demo.util.StatusImpl;

/** 依赖写成数组。 */
public class Holder implements Svc {
    private ConvertImpl[] converts;
    private ConvertImpl[][] grid;
    private StatusImpl[] statuses;
    private OrderServiceImpl[] reals;
}
""",
        f"{JAVA}/svc/OrderServiceImpl.java": "package com.demo.svc;\n\n/** 真的实现类。 */\npublic class OrderServiceImpl {\n}\n",
    }
    for rel, code in sources.items():
        write(repo, rel, code)
    (repo / "target/classes").mkdir(parents=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "target/classes"),
                    *[str(repo / rel) for rel in sources]], check=True)
    g = skm.arch_gate(repo, RULES, "impl", list(sources))
    hit = [i for i in g.items if i.rule == "DIP-2"]
    assert [(i.file.rsplit("/", 1)[-1], "OrderServiceImpl" in i.msg) for i in hit] == [("Holder.java", True)], (
        g.status, g.note, [i.msg for i in hit])
    # 多维数组同理：元素类型是接口的不报，是真实现类的报一次
    (repo / f"{JAVA}/util/ConvertImpl.java").write_text(
        "package com.demo.util;\n\n/** 改成真的实现类。 */\npublic class ConvertImpl {\n}\n", encoding="utf-8")
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "target/classes"),
                    *[str(repo / rel) for rel in sources if "Holder" not in rel], str(repo / f"{JAVA}/util/ConvertImpl.java")],
                   check=True)
    hit = [i for i in skm.arch_gate(repo, RULES, "impl", list(sources)).items if i.rule == "DIP-2"]
    assert sorted(i.msg.split(">")[0].split(".")[-1] for i in hit) == ["converts", "grid", "reals"], [i.msg for i in hit]


# ==================== nit ====================


def test_V7a_engine_line_numbers_count_only_newlines_like_git(repo):
    """`\\f`、孤 `\\r`、`\\x85`、U+2028 不算换行：新增行上的占位符照报、TODO 照进清单（行号与 git 一致）。"""
    src = write(repo, "src/main/java/com/x/A.java", "package com.x;\n\nclass A {\n}\n")
    _commit_all(repo)
    odd = "package com.x;\n\x85\nclass A {\n    $TYPE$ x;\n}\n"     # \x85：str.splitlines 断行、git 不断
    src.write_text(odd, encoding="utf-8")
    assert _added(repo, "src/main/java/com/x/A.java") == {2, 4}
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert [(i.rule, i.line) for i in g.items] == [("SHAPE", 4)] and "残留模板占位符 $TYPE$" in g.items[0].msg, (
        g.status, [(i.rule, i.line) for i in g.items])
    src.write_text(odd.replace("    $TYPE$ x;", "    // TODO t"), encoding="utf-8")
    todos = skm.collect_todos(repo, [{"path": "src/main/java/com/x/A.java", "action": "modify"}])
    assert todos == [("src/main/java/com/x/A.java", 4, "TODO t")], todos


@needs_eslint
def test_V7b_rules_gate_filters_by_line_only_when_eslint_counts_lines_like_git(repo):
    """ESLint 当换行、git 不当的字符（U+2028、U+2029、孤 \r——后面不跟 \n 才算，跟了是 CRLF）：规矩关卡不按行过滤
    （整文件查，保守），不让新增行过滤静默吞掉发现。\f、\v、\x85、CRLF 实测两边一致：照旧只看新增行，
    历史行上的发现不卡登记式修改。"""
    text = ("// head\nexport function bad(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
            "  throw new Error('TODO')\n}\n")
    write(repo, "src/a.ts", text)
    _commit_all(repo)
    for odd in (" ", " ", "// head\rX"):
        write(repo, "src/a.ts", text.replace("// head", odd))
        g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/a.ts", "action": "modify"}])
        assert g.status == FAIL and any(i.rule == "SRP-4" for i in g.items), (odd, g.status, g.note, g.items)
    for odd in ("\x0c", "\x0b", "\x85", "// head\r\n"):
        write(repo, "src/a.ts", text.replace("// head", odd))
        g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/a.ts", "action": "modify"}])
        assert g.status == PASS and not g.items, (odd, g.status, g.note, g.items)


def test_V8_prose_that_mentions_status_does_not_read_as_a_status_line():
    """宽认形态只认真像状态值的：前言里的 `Status of this specification: stable …` 不把文档拦成 Draft。"""
    s = skm._design_status
    assert s("# Spec\n\nStatus of this specification: stable, see review record\n\n状态: Confirmed\n") == "Confirmed"
    assert s("# 设计\n\n状态 设计如下：三态机\n\n状态: Confirmed\n") == "Confirmed"
    assert s("# 设计\n\n**状态** Draft\n") == "Draft"           # 无冒号的真状态行照旧认
    assert s("# 设计\n\n**状态** 草稿\n") == "Draft"
    assert s("# 设计\n\nStatus draft\n") == "Draft"
    assert s("# 设计\n\nStatus Draft\n\n状态: Confirmed\n") == "Draft"


def test_V9_hints_point_to_check_compile_cmd_and_the_flag_works(sk, repo, tmp_path):
    """提示不再指 init（已有台账要 --reset，会作废已批准的计划）；改用 `check --compile-cmd`，传空串清除。"""
    src = inspect.getsource(skm.compile_jobs)
    assert "重新 init 时登记" not in src and "init" not in src
    assert "check --compile-cmd" in src
    tooling = (skm.SKILL_HOME / "references" / "tooling.md").read_text(encoding="utf-8")
    for line in tooling.splitlines():                  # 编译 SKIPPED 的几行：补不了工具时指 check --compile-cmd，不指 init
        if "--compile-cmd" in line and "SKIPPED" in line:
            assert "init" not in line and "check --compile-cmd" in line, line
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    env = _stripped(tmp_path, keep=["java", "node"])
    ok = fake_tool(repo, "ok", "exit 0\n")
    code, out = sk("check", "--compile-cmd", str(ok), cwd=repo, env=env)
    assert re.search(r"(?m)^编译\s+PASS", out) and state(repo)["compile_cmd"] == str(ok), out
    code, out = sk("check", "--compile-cmd", "", cwd=repo, env=env)
    assert re.search(r"(?m)^编译\s+SKIPPED", out) and state(repo)["compile_cmd"] is None, out


def test_V10_reconciliation_skip_note_does_not_claim_pass(repo, monkeypatch):
    """对账触发 SKIPPED 时说明里不写「通过」。"""
    write(repo, "fe/src/a.ts", "export const a = 1\n")
    write(repo, "fe/src/other.ts", "export const o = 1\n")
    other = (repo / "fe/src/other.ts").resolve()
    _tsc_env(repo, monkeypatch, f"{other}\n", 0)
    g = skm.compile_gate(repo, RULES, ["fe/src/a.ts"], None, 30)
    assert g.status == SKIPPED and "通过" not in g.note and "不在 tsconfig 程序里" in g.note, g.note


def test_V11_skill_md_promise_matches_what_the_status_gate_recognizes():
    """硬约束 1 别说过头：加粗是认得的；拦的是不认识的值。"""
    text = (skm.SKILL_HOME / "SKILL.md").read_text(encoding="utf-8")
    assert "加粗等不认识的样子一律按 Draft 拦" not in text
    s = skm._design_status
    assert s("# d\n\n**状态**: Confirmed\n") == "Confirmed" and s("# d\n\n状态: **Confirmed**\n") == "Confirmed"
    assert s("# d\n\n**状态** Confirmed\n") == "Confirmed"


def test_V12_pinned_file_that_is_not_utf8_means_not_installed(monkeypatch, tmp_path):
    """`.pinned` 坏成非 UTF-8 字节：当作没装（None），init / tools 不裸崩。"""
    chain = tmp_path / "node"
    (chain / "node_modules/eslint/bin").mkdir(parents=True)
    (chain / "node_modules/eslint/bin/eslint.js").write_text("", encoding="utf-8")
    monkeypatch.setattr(skm, "SKILL_HOME", tmp_path / "skill")
    monkeypatch.setattr(skm, "cache_home", lambda: tmp_path)
    manifest = tmp_path / "skill/rules/ts/package.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"dependencies":{"eslint":"10.16.0"}}', encoding="utf-8")
    (chain / ".pinned").write_bytes(b"\xff\xfe\x00\x9a")
    assert skm.node_toolchain() is None


def test_V13_code_frame_lines_in_pretty_output_are_not_errors(repo):
    """pretty 输出的代码框行（行号栏 + 源码）里引了错误形的字符串：不算错误；真错误一条不少。"""
    write(repo, "src/a.ts", "const s = 1\n")
    out = ("src/a.ts:3:7 - error TS2322: Type 'string' is not assignable to type 'number'.\n\n"
           "3 const s = \"x:1:2 - error TS9999: fake\"\n"
           "          ~~~\n"
           "7   throw fmt('./cfg.ts(1,2): error TS2322: x')\n"
           "  8   throw fmt('./cfg.ts(1,2): error TS2322: y')\n\n"
           "src/a.ts:4:1 - error TS2741: Property 'x' is missing.\n\n"
           "  4 const y = 1\n\n")
    errs = skm._ts_errors(out, repo, repo)
    assert [(e[0], e[1], e[2].split(":")[0]) for e in errs] == [("src/a.ts", 3, "TS2322"), ("src/a.ts", 4, "TS2741")], errs


@pytest.mark.parametrize("name", ["test_V1a_rules_gate_recomputes_a_part_after_filtering_to_added_lines",
                                  "test_V7b_rules_gate_filters_by_line_only_when_eslint_counts_lines_like_git",
                                  "test_V4_nested_classes_do_not_stand_in_for_a_missing_plan_class",
                                  "test_V6_arrays_of_impl_suffixed_interfaces_or_enums_are_not_dependencies_on_impl_classes",
                                  "test_V1b_parse_finding_on_a_modified_file_is_kept"])
def test_V14_tool_dependent_tests_carry_a_skip_guard(name):
    """依赖真工具的用例挂上跳过标记（缺工具的机器上 skip，不硬失败）。"""
    assert hasattr(globals()[name], "pytestmark"), name
