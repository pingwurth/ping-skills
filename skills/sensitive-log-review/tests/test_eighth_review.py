"""第八轮 max 审查的回归测试：六条 important 全是第五至七轮回修带出来的或没修干净，另修了几条影响面大的旧问题。

每一处修改都先写两组用例：这次要报对的（先红），以及「旧规则原来报对的情形」的守卫（先绿、修完还得绿）。
整批差异另由 tests/diff_corpus.py 拿回修前的代码逐用例核对。"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from js_harness import NODE, _STUB
from slr.engine import run_scan
from slr.java_parser import parse_java_source
from slr.models import Finding, ReportData, ScanMeta, make_finding_id
from slr.report import render_html
from test_fourth_review import _plain_repo

SLR = Path(__file__).resolve().parents[1] / "scripts" / "slr.py"
SENS = "package {pkg};\n\npublic class UserDO {{\n    /** 身份证号 */\n    public String idCard;\n}}\n"
CLEAN = "package {pkg};\n\npublic class UserDO {{\n    public String name;\n}}\n"


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _comment(body: str, field: str = "idNo") -> str:
    fields = [f for cls in parse_java_source("package dto;\n\npublic class CardDTO {\n" + body + "}\n") for f in cls.fields if f.name == field]
    return fields[0].comment if fields else "<字段丢了>"


def _whole(report) -> list[str]:
    return sorted(f.symbol for f in report.findings if f.rule_id == "LOG_WHOLE_POJO")


def _rule(report, rule_id: str) -> list[tuple]:
    return sorted((f.file, f.line, f.symbol) for f in report.findings if f.rule_id == rule_id)


# ---- #1 行尾注释：字段那一行从上一行开的块注释里接出来 ---------------------------------

@pytest.mark.parametrize("body", [
    "    /*\n    don't ever log it */ private String idNo; // 证件号\n",       # 撇号
    '    /*\n    say " and more */ private String idNo; // 证件号\n',          # 落单的双引号
    "    /* a\n // 里面也有 //\n */ private String idNo; // 证件号\n",         # 块注释里也有 //
    '    private String k = "/*"; // x\n    /*\n    it\'s */ private String idNo; // 证件号\n',
], ids=["apostrophe", "double-quote", "slash-inside", "after-another-field"])
def test_a_trailing_comment_after_a_block_comment_opened_on_an_earlier_line_is_read(body: str):
    """第七轮的哨兵判法只看本行：行首还在上一行开的块注释里时，注释文字里的撇号被当成字符字面量的开头，哨兵被吞，
    真实的行尾 `//` 注释被丢——已提交版本是读得到的。"""

    assert "证件号" in _comment(body)


@pytest.mark.parametrize("body", [
    '    private String remark = "//尾注"\n        ;\n',                      # 字符串里的 //，分号在下一行
    "    private String x; /* open // 尾注\n    */\n",                         # 本行开的块注释没闭合
], ids=["open-string", "open-block"])
def test_a_double_slash_inside_a_literal_or_comment_is_still_not_a_trailing_comment(body: str):
    assert "尾注" not in _comment(body, "x" if "x;" in body else "remark")


def test_a_field_whose_line_starts_inside_a_block_comment_keeps_its_comment_through_the_engine(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    /*\n    don't ever log it */ private String remark; // 证件号\n}\n")

    report = run_scan(repo, skip_comments=True)

    assert _rule(report, "FIELD_COMMENT_SENSITIVE") == [("src/main/java/dto/CardDTO.java", 6, "CardDTO.remark")]      # 字段名不敏感，敏感信息只在注释里


def test_trailing_comments_on_generated_sources():
    """按语法生成合法 Java（上一行开的块注释贴着字段行闭合、跨行文本块、刁钻的字符串 / 字符字面量），
    行尾注释有没有取到由构造给出。分行声明（分号在下一行）那一行的行尾注释现在读不到，是已知限制，不在断言里。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from diff_corpus import fuzz_sources

    sources = fuzz_sources(800)
    assert len(sources) == 800                  # 生成器退化成空的话下面的循环空转、恒真
    missed = []
    for i, (src, expected, split) in enumerate(sources):
        if split:
            continue
        got = _comment(src.split("public class CardDTO {\n", 1)[1].rsplit("}", 1)[0], field="remark")
        if ("证件号" in got) != bool(expected):
            missed.append((i, expected, got))

    assert missed == []


# ---- #1 续：块注释的收尾和行尾注释粘连（`*///`）--------------------------------------------------------

@pytest.mark.parametrize("body", [
    "    private String remark; /* a */// 证件号\n",
    "    private String remark; /* a **/// 证件号\n",
    "    private String remark; /**/// 证件号\n",
    "    private String remark; /* don't */// 证件号\n",
    "    private String remark;/* a */// 证件号\n",
    "    /*\n    it's */ private String remark; /* x */// 证件号\n",
    "    private String remark; /** doc */// 证件号\n",
    "    private String remark; /* a *//// 证件号\n",
], ids=["plain", "double-star", "empty-block", "apostrophe", "no-space", "after-cross-line-block", "javadoc-close", "four-slashes"])
def test_a_trailing_comment_glued_to_the_close_of_a_block_comment_is_read(body: str):
    """`*/` 后面不留空格直接接 `//`：find("//") 先撞上的是块注释的收尾斜杠和行尾注释的第一个斜杠，这一对不是行尾注释；
    被否掉以后从它后面第二个字符再找，真正的行尾注释正好被跳过去——已提交版本是读得到的。"""
    assert "证件号" in _comment(body, "remark")


def test_the_comment_text_of_a_glued_trailing_comment_starts_after_both_slashes():
    assert _comment("    private String remark; /* a */// 证件号\n", "remark") == "证件号"


@pytest.mark.parametrize("body", [
    "    private String remark; /* 证件号 */// 说明\n",                      # 敏感词只在同行的块注释里，行尾注释里没有
    "    private String remark; /* a */ /* open // 证件号\n    */\n",      # 同行闭合了一段，后面又开了一段没闭合的
    "    private String remark; /* a */ //\n",                              # 行尾注释是空的
], ids=["block-only", "second-block-open", "empty-comment"])
def test_a_glued_form_does_not_turn_block_comment_text_into_a_trailing_comment(body: str):
    assert "证件号" not in _comment(body, "remark")


def test_a_glued_trailing_comment_is_reported_through_the_engine(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String remark; /* don't */// 证件号\n}\n")

    report = run_scan(repo, skip_comments=True)

    assert _rule(report, "FIELD_COMMENT_SENSITIVE") == [("src/main/java/dto/CardDTO.java", 5, "CardDTO.remark")]


# ---- #2 类声明区的 diff 窗口 -------------------------------------------------------------------

_HEAD = "package dto;\n\n"
_CLASS = "@lombok.Data\npublic class CardDTO {\n    private String password;\n}\n"
_RECORD = "public record R(String password) {\n}\n"


def _class_diff(tmp_path: Path, variant: str, base: str = _HEAD + _CLASS, rel: str = "src/main/java/dto/CardDTO.java"):
    """基准提交里是 base，工作区改成 variant（只动了类上方那几行）→ 扫描结果。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, rel, base)
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "add", "."], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-qm", "files"], check=True, capture_output=True)
    _write(repo, rel, variant)
    return run_scan(repo, skip_comments=True)


def _tostring_files(report) -> list[str]:
    return [f.file for f in report.findings if f.rule_id == "TOSTRING_MISSING"]


@pytest.mark.parametrize("insert", ["/** brand new doc */\n", "// brand new\n", "/**\n * brand\n * new\n */\n"], ids=["javadoc", "line-comment", "multiline-javadoc"])
def test_a_comment_added_right_above_the_class_pulls_it_into_the_diff(tmp_path: Path, insert: str):
    """第五轮为了不把「上方加空行」的类拉进来，去掉了窗口上方的那一行，结果紧贴类上方加一行注释的 diff 也不扫这个类了，
    它原有的 TOSTRING_MISSING 消失。注释行属于类的声明区，只有空行和别的代码不算。"""

    assert _tostring_files(_class_diff(tmp_path, _HEAD + insert + _CLASS)) == ["src/main/java/dto/CardDTO.java"]


def test_a_comment_added_right_above_a_record_pulls_it_into_the_diff(tmp_path: Path):
    assert _tostring_files(_class_diff(tmp_path, _HEAD + "/** brand new doc */\n" + _RECORD, _HEAD + _RECORD, "src/main/java/dto/R.java")) == ["src/main/java/dto/R.java"]


@pytest.mark.parametrize("insert", ["\n", "/** doc */\n\n", "class Other {\n}\n", "    // 尾注\n"], ids=["blank-line", "comment-then-blank", "glued-other-class", "comment-above-package"])
def test_lines_outside_the_class_declaration_do_not_pull_it_into_the_diff(tmp_path: Path, insert: str):
    """守卫：第五轮修对的那些——只加空行、注释后面隔着空行、紧贴着的是别的类、只动了 package 上方——都不该报没动过的类。"""

    assert _tostring_files(_class_diff(tmp_path, insert + _HEAD + _CLASS)) == []


# ---- #6 本文件声明的类型压过同名 import ------------------------------------------------------

_NESTED_FIELDS = "        /** 身份证号 */\n        public String idCard;\n"
_CLEAN_FIELDS = "        public String name;\n"


def _nested_repo(tmp_path: Path, nested_fields: str, imported_sensitive: bool) -> Path:
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/SvcDTO.java", (
        "package p.dto;\n\nimport q.UserDO;\n\npublic class SvcDTO {\n    public static class UserDO {\n" + nested_fields
        + "    }\n\n    void f(UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n"))
    _write(repo, "src/main/java/q/UserDO.java", (SENS if imported_sensitive else CLEAN).format(pkg="q"))
    return repo


def test_a_type_declared_in_the_same_file_shadows_a_same_named_import(tmp_path: Path):
    """第六轮把逐项 import 提到同包之前（它要遮蔽同包的类），但本文件自己声明的类型排得更前：
    文件里嵌套的敏感类被 import 进来的干净类遮住，整对象打印漏报。"""

    assert _whole(run_scan(_nested_repo(tmp_path, _NESTED_FIELDS, False), skip_comments=True)) == ["u (UserDO)"]


def test_a_clean_type_declared_in_the_same_file_still_shadows_a_sensitive_import(tmp_path: Path):
    assert _whole(run_scan(_nested_repo(tmp_path, _CLEAN_FIELDS, True), skip_comments=True)) == []


@pytest.mark.parametrize("imported_sensitive, expected", [(True, ["u (UserDO)"]), (False, [])], ids=["import-sensitive", "import-clean"])
def test_a_nested_type_declared_in_another_file_does_not_shadow_the_import(tmp_path: Path, imported_sensitive, expected):
    """守卫：别的文件里的嵌套类不在本文件的作用域里，引用到的是 import 的那个。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/p/dto/OtherDTO.java", "package p.dto;\n\npublic class OtherDTO {\n    public static class UserDO {\n" + _NESTED_FIELDS + "    }\n}\n")
    _write(repo, "src/main/java/p/dto/SvcDTO.java", "package p.dto;\n\nimport q.UserDO;\n\npublic class SvcDTO {\n    void f(UserDO u) {\n        log.info(\"u={}\", u);\n    }\n}\n")
    _write(repo, "src/main/java/q/UserDO.java", (SENS if imported_sensitive else CLEAN).format(pkg="q"))

    assert _whole(run_scan(repo, skip_comments=True)) == expected


# ---- #6 续：本文件声明的类型，作用域不一定覆盖整个文件 -----------------------------------------

_SCOPE_USE = "    void f() {\n        UserDO u = new UserDO();\n        log.info(\"u={}\", u);\n    }\n"
_Q = "src/main/java/q/UserDO.java"


def _scope_repo(tmp_path: Path, body: str, pojos: dict[str, bool], rel: str = "src/main/java/p/dto/SvcDTO.java", pkg: str = "p.dto") -> Path:
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, rel, f"package {pkg};\n\nimport q.UserDO;\n\n" + body)
    for path, sensitive in pojos.items():
        _write(repo, path, (SENS if sensitive else CLEAN).format(pkg=path.split("/")[3]))
    return repo


def test_a_local_class_does_not_shadow_the_import_outside_its_method(tmp_path: Path):
    """局部类只在它所在的代码块里遮蔽 import，别的方法里的 UserDO 还是 import 的那个。看不出一处声明管不管得到这里时取并集
    （宁多报不漏报）：这里局部类干净、import 的那个敏感，按局部类算就是整对象打印漏报。"""
    repo = _scope_repo(tmp_path, "public class SvcDTO {\n    void g() {\n        class UserDO {\n            public String name;\n        }\n    }\n" + _SCOPE_USE + "}\n", {_Q: True})

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


def test_a_member_type_of_one_nested_class_does_not_shadow_imports_in_its_sibling(tmp_path: Path):
    repo = _scope_repo(tmp_path, (
        "public class SvcDTO {\n    static class B {\n        static class UserDO {\n            public String name;\n        }\n    }\n\n"
        "    static class A {\n        void f() {\n            UserDO u = new UserDO();\n            log.info(\"u={}\", u);\n        }\n    }\n}\n"), {_Q: True})

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


def test_a_member_type_of_a_second_top_level_class_does_not_shadow_the_import_in_the_first(tmp_path: Path):
    repo = _scope_repo(tmp_path, "public class SvcDTO {\n" + _SCOPE_USE + "}\n\nclass Holder {\n    static class UserDO {\n        public String name;\n    }\n}\n", {_Q: True})

    assert _whole(run_scan(repo, skip_comments=True)) == ["u (UserDO)"]


def test_a_nested_type_in_a_service_file_is_not_mistaken_for_same_named_pojos_elsewhere(tmp_path: Path):
    """服务类里自己嵌的 UserDO 不是任何一处同名的 POJO：打印它是干净的。本文件声明的类型是决定性的，不能因为自己包下没有它的定义
    就落到别的同名类上（第八轮第 6 条的回修带出来的误报）。"""
    repo = _scope_repo(tmp_path, "public class Svc {\n    static class UserDO {\n        public String name;\n    }\n\n" + _SCOPE_USE + "}\n", {_Q: False, "src/main/java/r/UserDO.java": True}, rel="src/main/java/p/Svc.java", pkg="p")

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_a_field_whose_type_is_shadowed_only_inside_a_method_still_links_the_imported_pojo(tmp_path: Path):
    """组合传递走的是同一条解析：HolderDTO 的字段是 import 的敏感 UserDO，HolderDTO 也跟着敏感。"""
    repo = _scope_repo(tmp_path, (
        "public class HolderDTO {\n    void g() {\n        class UserDO {\n            public String name;\n        }\n    }\n\n    private UserDO item;\n}\n"), {_Q: True})
    _write(repo, "src/main/java/p/Svc.java", "package p;\n\nimport p.dto.HolderDTO;\n\npublic class Svc {\n    void f(HolderDTO h) {\n        log.info(\"h={}\", h);\n    }\n}\n")

    assert _whole(run_scan(repo, skip_comments=True)) == ["h (HolderDTO)"]


@pytest.mark.parametrize("body", [
    "public class SvcDTO {\n    void f() {\n        class UserDO {\n            /** 身份证号 */\n            public String idCard;\n        }\n"
    "        UserDO u = new UserDO();\n        log.info(\"u={}\", u);\n    }\n}\n",                             # 局部类就在这个方法里：打印的是它
    "public class SvcDTO {\n    public static class UserDO {\n        /** 身份证号 */\n        public String idCard;\n    }\n"
    "    void f() {\n        UserDO u = new UserDO();\n        log.info(\"u={}\", u);\n    }\n}\n\nclass Holder {\n}\n",  # 成员类型所在的文件还有第二个顶层类
], ids=["local-class-in-scope", "member-with-second-top-level-class"])
def test_a_sensitive_type_declared_in_the_file_is_still_reported_when_its_scope_is_narrower(tmp_path: Path, body: str):
    """守卫：上面几条放宽的是「作用域外不再被它遮住」，作用域内打印它照样要报（import 的那个是干净的）。"""
    assert _whole(run_scan(_scope_repo(tmp_path, body, {_Q: False}), skip_comments=True)) == ["u (UserDO)"]


# ---- #5 / #8 / #10 merge-llm 的重放与去重 ------------------------------------------------------

_ITEM = {"file": "src/main/java/svc/New.java", "line": 7, "symbol": "New.card", "severity": "P2", "data_level": "C1", "reason": "疑似"}


def _llm(report) -> list[tuple]:
    return [(f.file, f.severity, f.data_level, f.verdict, f.verdict_reason) for f in report.findings if f.source == "llm"]


def _meta(repo: Path) -> ScanMeta:
    return ScanMeta("demo", "main", "full", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(repo))


def test_a_more_severe_re_report_inside_the_same_payload_is_adopted(tmp_path: Path):
    """#8 同一份载荷里同一个位置报了两次（先轻后重）：重的那个被当成「已存在」跳过，级别冻在轻的那个上。"""
    from slr.llm_bridge import merge_llm_results

    merged, _, added = merge_llm_results(ReportData(_meta(tmp_path), []), {"new_findings": [
        dict(_ITEM, severity="P1", data_level="C2"), dict(_ITEM, severity="P0", data_level="C3", reason="核实")]}, repo_path=tmp_path)

    assert (added, _llm(merged)) == (1, [("src/main/java/svc/New.java", "P0", "C3", "open", "")])


@pytest.mark.parametrize("order", [(("P0", "C3"), ("P1", "C2"))], ids=["severe-then-milder"])
def test_a_milder_re_report_never_lowers_the_level(tmp_path: Path, order):
    from slr.llm_bridge import merge_llm_results

    (first, second) = [dict(_ITEM, severity=s, data_level=d) for s, d in order]
    merged, _, _ = merge_llm_results(ReportData(_meta(tmp_path), []), {"new_findings": [first, second]}, repo_path=tmp_path)

    assert _llm(merged) == [("src/main/java/svc/New.java", "P0", "C3", "open", "")]


def test_a_payload_replayed_against_a_report_from_before_path_normalisation(tmp_path: Path):
    """#5 路径归一改变了发现 id 的算法：升级前的报告里 LLM 发现按原始拼法存路径、id 也按原始拼法算，重放时认不出是同一条，
    同一个位置多出一条活跃发现（仲裁掉一条另一条还在）。"""
    from slr.llm_bridge import merge_llm_results
    from slr.models import make_finding_id

    old_id = make_finding_id("LLM_SEMANTIC", "./src/main/java/svc/New.java", 7, "New.card")
    old = ReportData(_meta(tmp_path), [Finding(old_id, "LLM_SEMANTIC", "field", "P2", "C1", "", "medium", "./src/main/java/svc/New.java", 7, 7, "New.card", "r", "f", source="llm")])

    merged, _, added = merge_llm_results(old, {"new_findings": [dict(_ITEM, file="./src/main/java/svc/New.java")]}, repo_path=tmp_path)

    assert (added, _llm(merged)) == (0, [("src/main/java/svc/New.java", "P2", "C1", "open", "")])        # 路径顺手归一，id 不变
    assert merged.findings[0].id == old_id
    upgraded, _, _ = merge_llm_results(merged, {"new_findings": [dict(_ITEM, file="src/../src/main/java/svc/New.java", severity="P0", data_level="C3")]}, repo_path=tmp_path)
    assert _llm(upgraded) == [("src/main/java/svc/New.java", "P0", "C3", "open", "")]


def _legacy(raw: str, severity: str) -> Finding:
    return Finding(make_finding_id("LLM_SEMANTIC", raw, 7, "New.card"), "LLM_SEMANTIC", "field", severity, "C1", "", "medium", raw, 7, 7, "New.card", "r", "f", source="llm")


def test_an_old_report_that_already_holds_the_duplicate_ends_up_with_one_finding(tmp_path: Path):
    """#5 的另一种处境：升级前的版本已经重放过一次，报告里同一位置本来就躺着两条 LLM 发现（`./src/...` 一条、`src/...` 一条）。
    再合并时两条的路径都归一（id 不变），去重才并得成一条，留级别高的那条。"""
    from slr.llm_bridge import merge_llm_results

    old = ReportData(_meta(tmp_path), [_legacy("./src/main/java/svc/New.java", "P2"), _legacy("src/main/java/svc/New.java", "P1")])

    merged, _, added = merge_llm_results(old, {"new_findings": [dict(_ITEM)]}, repo_path=tmp_path)

    assert (added, _llm(merged)) == (0, [("src/main/java/svc/New.java", "P1", "C1", "open", "")])
    assert [f.id for f in merged.findings] == [make_finding_id("LLM_SEMANTIC", "src/main/java/svc/New.java", 7, "New.card")]


def test_an_adjudicated_duplicate_is_still_kept_as_an_audit_trail(tmp_path: Path):
    """守卫：两条里有一条已经仲裁过，它是审计痕迹，不并掉。"""
    from slr.llm_bridge import merge_llm_results

    adjudicated = _legacy("./src/main/java/svc/New.java", "P2")
    adjudicated.verdict, adjudicated.verdict_reason = "false_positive", "误报"
    old = ReportData(_meta(tmp_path), [adjudicated, _legacy("src/main/java/svc/New.java", "P1")])

    merged, _, added = merge_llm_results(old, {"new_findings": [dict(_ITEM)]}, repo_path=tmp_path)

    assert (added, _llm(merged)) == (0, [("src/main/java/svc/New.java", "P1", "C1", "open", ""), ("src/main/java/svc/New.java", "P2", "C1", "false_positive", "误报")])   # 活跃的排前面


def test_a_verdict_replayed_without_a_reason_keeps_the_stored_reason(tmp_path: Path):
    """#10 裁定重放时不带 reason，已存的复核意见被抹成空串；裁定换了说法却没给理由时才清掉（旧理由说的是另一个裁定）。"""
    from slr.llm_bridge import merge_llm_results

    finding = Finding("SLR-A", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "a/A.java", 3, 3, "U.pwd", "r", "f")
    first, _, _ = merge_llm_results(ReportData(_meta(tmp_path), [finding]), {"verdicts": [{"id": "SLR-A", "verdict": "confirmed", "reason": "核实：确实明文输出"}]})
    # 合并是原地修改的：三个分支各用一份深拷贝
    again, _, _ = merge_llm_results(copy.deepcopy(first), {"verdicts": [{"id": "SLR-A", "verdict": "confirmed"}]})
    changed, _, _ = merge_llm_results(copy.deepcopy(again), {"verdicts": [{"id": "SLR-A", "verdict": "false_positive"}]})
    replaced, _, _ = merge_llm_results(copy.deepcopy(again), {"verdicts": [{"id": "SLR-A", "verdict": "confirmed", "reason": "换了个说法"}]})

    assert (again.findings[0].verdict_reason, changed.findings[0].verdict_reason, replaced.findings[0].verdict_reason) == ("核实：确实明文输出", "", "换了个说法")


# ---- #9 多声明符里的 C 风格数组括号 -----------------------------------------------------------

@pytest.mark.parametrize("declaration, names", [
    ("private String name, idCardNo [ ];", ["name", "idCardNo"]),
    ("private String idCardNo [], password [ ], name;", ["idCardNo", "password", "name"]),
    ("private String idCardNo [][] , name;", ["idCardNo", "name"]),
    ("private String name, idCardNo [];", ["name", "idCardNo"]),            # 守卫：粘连的写法原来就认得
    ("private String idCardNo [], name;", ["idCardNo", "name"]),            # 守卫
], ids=["spaced-second", "spaced-middle", "glued-2d-second", "attached-second", "attached-first"])
def test_c_style_brackets_on_any_declarator_keep_their_field(declaration: str, names: list):
    """第七轮只修了第一个声明符：后面的声明符带空格的 `[ ]` 仍然整个被丢，C3 级字段从各项联动里消失。"""

    assert [f.name for f in parse_java_source("public class X {\n    " + declaration + "\n}")[0].fields] == names


def test_declarators_on_generated_forms():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from diff_corpus import fuzz_declarators

    bad = [(decl, names, got) for decl, names in fuzz_declarators()
           if (got := sorted(f.name for f in parse_java_source("public class X {\n    " + decl + "\n}")[0].fields)) != sorted(names)]

    assert bad == []


# ---- #13 旧勾选状态的形状 ----------------------------------------------------------------------

@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
@pytest.mark.parametrize("legacy, survives", [("null", False), ("[1, 2]", False), ("{broken", False), ('{"SLR-X1": true}', True)], ids=["null", "array", "broken-json", "valid"])
def test_only_a_well_formed_legacy_checked_state_is_adopted(tmp_path: Path, legacy: str, survives: bool):
    """迁移只验证了「能不能解析」：字符串 `null` 解析得了，却被搬进新 key、赋给了 state.checked，页面脚本一渲染就抛 TypeError、列表空白。"""
    finding = Finding("SLR-X1", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "a/A.java", 3, 3, "U.pwd", "r", "f")
    html = render_html(ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "WARN", repo_key="abc123def456"), [finding]))
    harness = tmp_path / "harness.js"
    harness.write_text(
        _STUB + "const store = { 'slr_checked_demo': " + json.dumps(legacy) + "}; globalThis.localStorage = { getItem: k => (k in store ? store[k] : null), setItem(k, v) { store[k] = String(v); } };\n"
        + "process.stdout.write = (() => { const orig = process.stdout.write.bind(process.stdout); return (t) => { if (!String(t).startsWith('[Jul')) orig(t); }; })();\n"
        + "(function(){ try {\n" + html.split("<script>", 1)[1].rsplit("</script>", 1)[0] + "\n"
        + "process.stdout.write(JSON.stringify({ok: true, checked: state.checked['SLR-X1'] === true, migrated: store['slr_checked_abc123def456'] !== undefined}));\n"
        + "} catch (e) { process.stdout.write(JSON.stringify({ok: false, error: e.constructor.name})); } })();\n", encoding="utf-8")

    result = subprocess.run([NODE, str(harness)], capture_output=True, text=True, timeout=30)

    assert result.returncode == 0 and json.loads(result.stdout) == {"ok": True, "checked": survives, "migrated": survives}


# ---- #12 文件系统编码不是 UTF-8 时，可显示名回不到原始字节 ------------------------------------------

_GBK_LOCALE = shutil.which("locale") is not None and "zh_cn.gbk" in subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.lower()


def _gbk_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANG", "LC_", "PYTHON"))}
    env.update(LANG="zh_CN.GBK", LC_ALL="zh_CN.GBK")
    return env


@pytest.mark.skipif(not _GBK_LOCALE, reason="需要 zh_CN.GBK 区域设置")
def test_display_names_round_trip_under_a_non_utf8_filesystem_encoding(tmp_path: Path):
    """进程的文件系统编码是 GBK 时，可显示名里的中文字符（按 UTF-8 读出来的）被按 GBK 编回去，回不到磁盘上的字节。"""
    script = tmp_path / "probe.py"
    script.write_text(
        "import os, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from slr.git_diff import real_rel, to_display_path\n"
        "ok = sys.getfilesystemencoding().lower().replace('-', '') != 'utf8'\n"
        "for raw in ('src/main/java/订单/CardDTO.java'.encode('utf-8'), 'src/main/java/中目/x.java'.encode('gbk'), b'src/a%b/Card.java'):\n"
        "    ok = ok and os.fsencode(real_rel(to_display_path(os.fsdecode(raw)))) == raw\n"
        "print('ROUND_TRIP_OK' if ok else 'BROKEN')\n", encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), str(Path(__file__).resolve().parents[1] / "scripts")], capture_output=True, text=True, env=_gbk_env())

    assert out.stdout.strip() == "ROUND_TRIP_OK"


@pytest.mark.skipif(not _GBK_LOCALE or shutil.which("java") is None, reason="需要 zh_CN.GBK 区域设置和真实 Checkstyle")
def test_a_utf8_directory_under_a_gbk_locale_is_still_scanned(tmp_path: Path):
    """同一个环境的端到端：UTF-8 中文目录名在 GBK 区域设置的机器上整个文件被记成 file_missing（原因还写成稀疏检出），所有检查都跳过了。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/订单/CardDTO.java", "package 订单;\n\n@lombok.Data\npublic class CardDTO {\n    private String pwd;\n}\n")
    out = tmp_path / "out"

    subprocess.run([sys.executable, str(SLR), "scan", "--repo", str(repo), "-o", str(out)], capture_output=True, text=True, errors="replace", env=_gbk_env())

    data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
    assert data["failures"] == []
    assert sorted(f["rule_id"] for f in data["findings"]) == ["FIELD_SENSITIVE", "POJO_MISSING_COMMENT", "TOSTRING_MISSING"]


def test_display_names_round_trip_under_utf8(tmp_path: Path):
    """守卫：UTF-8 环境下的往返（含非 UTF-8 字节的文件名、名字里字面的 %）不变。"""
    from slr.git_diff import real_rel, to_display_path

    for raw in (b"src/main/java/\xe8\xae\xa2/Card.java", b"src/caf\xe9/Card.java", b"src/a%b/Card.java", b"src/a%25b/Card.java", b"plain/A.java"):
        assert os.fsencode(real_rel(to_display_path(os.fsdecode(raw)))) == raw


# ---- #3 / #4 JVM 按区域设置解不了路径字节的文件 ---------------------------------------------------

import slr.scanners.comment_scan as cs  # noqa: E402

_CN = "src/main/java/用户模块/CnUserDO.java"
_ASCII = "src/main/java/dto/UserDO.java"
_UNDOCUMENTED = "package {pkg};\n\npublic class {name} {{\n    private String remark;\n}}\n"


def _fake_checkstyle_ascii_only(monkeypatch) -> list[list[str]]:
    """替身：像 LANG=C 下的真 JVM 一样只处理纯 ASCII 的路径，带非 ASCII 字节的直接忽略（不报错也没输出）。返回它收到的全部命令。"""
    cmds: list[list[str]] = []

    def run(cmd, **kw):
        cmds.append(cmd)
        usable = [a for a in cmd[4:] if a.endswith(".java") and a.isascii()]
        if not usable:
            return subprocess.CompletedProcess(cmd, 255, stdout="", stderr="Files to process must be specified, found 0.")
        lines = "".join(f"[ERROR] {f}:4:5: 缺少 Javadoc 。 [JavadocVariable]\n" for f in usable)
        return subprocess.CompletedProcess(cmd, 1 if lines else 0, stdout=lines, stderr="")

    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(cs.subprocess, "run", run)
    return cmds


def _comment_repo(tmp_path: Path, *rels: str) -> Path:
    repo = _plain_repo(tmp_path / "repo")
    for rel in rels:
        pkg, name = rel.split("/")[-2], rel.rsplit("/", 1)[-1][:-5]
        _write(repo, rel, _UNDOCUMENTED.format(pkg=pkg, name=name))
    return repo


def test_files_under_a_path_the_jvm_cannot_decode_are_checked_through_ascii_copies(tmp_path: Path, monkeypatch):
    """#3 LANG=C 的 JVM（Docker 常态）解不了中文目录名：以前每个文件都打不开，Checkstyle 报 found 0，记成 <checkstyle> 环境失败，
    scan 每次 exit 2；第八轮改成问 JVM 的字符集来预测、打不开的跳过并记一条 failure。现在不去猜 JVM 的编码——非 ASCII 路径的
    文件复制到纯 ASCII 的临时目录里去查：这个文件的注释检查照常产出，没有跳过记录，Checkstyle 打印的副本路径映射回原路径。"""
    repo = _comment_repo(tmp_path, _CN)
    _fake_checkstyle_ascii_only(monkeypatch)

    findings, failures = cs.scan_pojo_comments(repo, [_CN], None)

    assert [(f.file, f.line, f.symbol) for f in findings] == [(_CN, 4, "line:4")] and failures == []


def test_a_mixed_batch_checks_every_file_and_leaves_no_record(tmp_path: Path, monkeypatch):
    """#4 同一批里只要有 ASCII 路径的文件，Checkstyle 就正常退出，中文名文件的注释检查无声消失（failures 为空、退出码不变）。"""
    repo = _comment_repo(tmp_path, _CN, _ASCII)
    _fake_checkstyle_ascii_only(monkeypatch)

    findings, failures = cs.scan_pojo_comments(repo, [_ASCII, _CN], None)

    assert sorted(f.file for f in findings) == [_ASCII, _CN] and failures == []


def test_an_all_ascii_repo_makes_no_copies(tmp_path: Path, monkeypatch):
    """守卫：复制要多做一次文件 IO，纯 ASCII 的仓库（绝大多数）不动——直接把原路径交给 Checkstyle，不建临时目录。"""
    repo = _comment_repo(tmp_path, _ASCII)
    cmds = _fake_checkstyle_ascii_only(monkeypatch)
    monkeypatch.setattr(cs.tempfile, "mkdtemp", lambda **kw: (_ for _ in ()).throw(AssertionError("纯 ASCII 路径不该建临时目录")))

    findings, failures = cs.scan_pojo_comments(repo, [_ASCII], None)

    assert [f.file for f in findings] == [_ASCII] and failures == []
    assert [p for cmd in cmds for p in cmd[4:] if p.endswith(".java")] == [str((repo / _ASCII).resolve())]


@pytest.mark.skipif(shutil.which("java") is None or not shutil.which("readlink"), reason="需要真实 Checkstyle")
def test_a_java_whose_settings_probe_is_unreadable_does_not_silently_drop_non_ascii_files(tmp_path: Path):
    """第九轮第 3 条：第八轮的预测要靠 `java -XshowSettings:properties` 问出字符集，输出读不出来（包装器、老版本）或者字符集名
    Python 不认识时就什么都不预测、全部交给 Checkstyle——LANG=C 的 JVM 打不开的文件无声消失（failures=[]）。垫片模拟这种 java。"""
    repo = _comment_repo(tmp_path, _CN, _ASCII)
    real_java = Path(shutil.which("java")).resolve()
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "java").write_text(
        "#!/bin/sh\ncase \"$1\" in -XshowSettings:properties) echo \"Picked up _JAVA_OPTIONS: (none)\"; exit 0 ;; esac\n"
        f"exec {real_java} \"$@\"\n", encoding="utf-8")
    (shim / "java").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANG", "LC_", "PYTHON"))}
    env.update(LANG="C", LC_ALL="C", PATH=f"{shim}:{Path(real_java).parent}:/usr/bin:/bin")
    out = tmp_path / "out"

    proc = subprocess.run([sys.executable, "-B", str(SLR), "scan", "--repo", str(repo), "-o", str(out)], capture_output=True, text=True, errors="replace", env=env)

    data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
    assert proc.returncode == 0 and "Traceback" not in proc.stderr                 # 只有 P2，门禁不以 2 退出
    assert sorted(f["file"] for f in data["findings"] if f["rule_id"] == "POJO_MISSING_COMMENT") == [_ASCII, _CN]
    assert data["failures"] == []


@pytest.mark.skipif(shutil.which("java") is None, reason="需要真实 Checkstyle")
def test_scan_under_an_ascii_jvm_checks_non_ascii_paths_too(tmp_path: Path):
    """真 JVM + LANG=C：中文目录名和 ASCII 目录名各改一个 POJO。以前要么固定 exit 2（只有中文目录时），要么中文名那个文件漏检。"""
    repo = _comment_repo(tmp_path, _CN, _ASCII)
    out = tmp_path / "out"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANG", "LC_", "PYTHON"))}
    env.update(LANG="C", LC_ALL="C")

    proc = subprocess.run([sys.executable, str(SLR), "scan", "--repo", str(repo), "-o", str(out)], capture_output=True, text=True, errors="replace", env=env)

    data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
    assert proc.returncode == 0 and "Traceback" not in proc.stderr                 # 只有 P2，门禁不以 2 退出
    assert sorted(f["file"] for f in data["findings"] if f["rule_id"] == "POJO_MISSING_COMMENT") == [_ASCII, _CN]
    assert data["failures"] == [] and "[comment_scan]" not in proc.stderr
    assert not list(Path(tempfile.gettempdir()).glob("slr-checkstyle-*")), "副本目录查完要删掉"


# ---- 差分语料脚本本身 ------------------------------------------------------------------------

def test_diff_corpus_tool_runs(tmp_path: Path):
    """tests/diff_corpus.py 是回修时的差分门禁（同一批夹具跑两棵代码树逐用例比对）：至少得能跑，对照组得报对。"""
    tool = Path(__file__).resolve().parent / "diff_corpus.py"

    proc = subprocess.run([sys.executable, str(tool), "emit", "--tree", str(Path(__file__).resolve().parents[1]), "--work", str(tmp_path), "--only", "c01"],
                          capture_output=True, text=True, timeout=120)

    assert proc.returncode == 0, proc.stderr[-400:]
    assert [json.loads(row)["rule_id"] for row in json.loads(proc.stdout)["c01_plain"]["findings"]] == ["FIELD_COMMENT_SENSITIVE", "TOSTRING_MISSING"]
