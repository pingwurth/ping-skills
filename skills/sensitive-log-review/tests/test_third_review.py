"""第三轮 max 审查的回归测试（混入坏字节的解码、Comparator 泛型等另一批见 test_diff_review_findings.py）。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.scanners.comment_scan as cs
from slr.dictionary import load_catalog
from slr.engine import _load_project_config, run_scan
from slr.java_parser import extract_doc_annotation_text, parse_java_source
from slr.llm_bridge import export_review_bundle, merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.scanners.comment_scan import _is_exempt_comment_line, scan_pojo_comments
from slr.scanners.log_scan import load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring


def _log_rules(src: str) -> list[str]:
    return sorted(f.rule_id for f in scan_logs("A.java", src, load_catalog(), load_log_config(), {}))


# ---- Checkstyle：单个坏文件不得拖垮整批 --------------------------------------------

@pytest.mark.skipif(shutil.which("java") is None, reason="需要真实 Checkstyle")
def test_checkstyle_bad_file_is_isolated_and_healthy_files_keep_findings(tmp_path: Path):
    """UTF-16 的 POJO 会让 Checkstyle 整批抛异常：只跳过它，同批健康文件的注释发现照常产出，也不算环境错误。"""
    dto = tmp_path / "src/main/java/dto"
    dto.mkdir(parents=True)
    (dto / "GoodDTO.java").write_text("package dto;\npublic class GoodDTO {\n    private String remark;\n}\n", encoding="utf-8")
    (dto / "U16DTO.java").write_bytes("package dto;\npublic class U16DTO {\n    private String remark;\n}\n".encode("utf-16"))

    findings, failures = scan_pojo_comments(
        tmp_path, ["src/main/java/dto/U16DTO.java", "src/main/java/dto/GoodDTO.java"], None
    )

    assert [(f.file, f.symbol) for f in findings] == [("src/main/java/dto/GoodDTO.java", "line:3")]
    assert [(e.step, e.file) for e in failures] == [("comment_scan", "src/main/java/dto/U16DTO.java")]


@pytest.mark.skipif(shutil.which("java") is None, reason="需要真实 Checkstyle")
def test_checkstyle_environment_failure_is_still_reported_once(tmp_path: Path, monkeypatch):
    """每个文件单独跑都失败才是环境坏了：记一条 <checkstyle>，不逐个空跑。"""
    cmds: list[list[str]] = []
    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda: (True, "ok"))
    monkeypatch.setattr(
        cs.subprocess, "run",
        lambda cmd, **kw: (cmds.append(cmd) or subprocess.CompletedProcess(cmd, 254, stdout="", stderr="boom")),
    )
    for name in "ABCDEFGH":
        (tmp_path / f"{name}.java").write_text("x", encoding="utf-8")
    findings, failures = scan_pojo_comments(tmp_path, [f"{name}.java" for name in "ABCDEFGH"], None)
    assert findings == [] and [(e.step, e.file) for e in failures] == [("comment_scan", "<checkstyle>")]
    assert len(cmds) == 4                                  # 整批 1 次 + 抽查 3 个文件


# ---- LLM 复核：补漏的发现也要能被仲裁 ---------------------------------------------

def test_open_llm_findings_can_be_adjudicated(tmp_path: Path):
    llm = Finding("SLR-L", "LLM_SEMANTIC", "field", "P0", "C3", "x", "medium", "A.java", 3, 3, "U.x", "r", "f", source="llm")
    report = ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0"], "BLOCKED", llm_merged=True), [llm])
    assert [c["id"] for c in export_review_bundle(report, tmp_path / "b.json")["adjudicate_candidates"]] == ["SLR-L"]
    merged, n_verdicts, _ = merge_llm_results(report, {"verdicts": [{"id": "SLR-L", "verdict": "false_positive", "reason": "误报"}]})
    assert n_verdicts == 1 and merged.meta.gate_status == "PASS"


# ---- 配置 / 文件名 -----------------------------------------------------------------

@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-32"])
def test_multibyte_source_encodings_are_accepted(tmp_path: Path, encoding: str):
    cfg = tmp_path / ".slr.json"
    cfg.write_text(json.dumps({"source_encoding": encoding}), encoding="utf-8")
    assert _load_project_config(tmp_path, cfg) == {"source_encoding": encoding}


@pytest.mark.skipif(sys.platform == "win32" or sys.getfilesystemencoding().lower() != "utf-8", reason="需要 UTF-8 文件系统")
def test_non_utf8_filename_is_scanned_not_silently_skipped(tmp_path: Path):
    """非 UTF-8 文件名：报告里用可显示名（坏字节写成 %XX），读文件时换回真实路径。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    pkg = os.fsencode(str(repo)) + b"/src/main/java/svc"
    os.makedirs(pkg)
    with open(pkg + b"/caf\xe9.java", "wb") as fh:
        fh.write(b"class A {}\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True, capture_output=True)
    with open(pkg + b"/caf\xe9.java", "wb") as fh:
        fh.write(b'class A { void f(String password) { log.info("p={}", password); } }\n')

    diff = run_scan(repo, skip_comments=True)
    assert [(f.rule_id, f.severity, f.file) for f in diff.findings] == [("LOG_SENSITIVE_VAR", "P0", "src/main/java/svc/caf%e9.java")]
    full = run_scan(repo, full_scan=True, skip_comments=True)
    assert [(f.rule_id, f.file) for f in full.findings] == [("LOG_SENSITIVE_VAR", "src/main/java/svc/caf%e9.java")]


# ---- 解析器 -------------------------------------------------------------------------

def test_javadoc_above_wrapped_annotation_is_collected():
    """折行注解的最后一行不以 @ 开头：向上找注释时要认出它，否则注解上方的 Javadoc 收不到。"""
    src = (
        "public class A {\n"
        "    /** 客户密码 */\n"
        '    @Column(name = "khmm",\n'
        "            nullable = false,\n"
        "            updatable = false)\n"
        "    private String khmm;\n"
        "}\n"
    )
    assert parse_java_source(src)[0].fields[0].comment == "客户密码"


def test_field_and_record_component_lines_ignore_same_named_annotation_attribute():
    src = (
        "public class A {\n"
        '    @Schema(name = "alias",\n'
        '            description = "昵称")\n'
        "    private String name;\n"
        '    @JsonProperty("name")\n'
        "    private String other;\n"
        "}\n"
        "record R(\n"
        '    @Schema(name = "alias",\n'
        '            description = "x")\n'
        "    String name,\n"
        "    int count) {}\n"
    )
    cls, rec = parse_java_source(src)
    assert [(f.name, f.line) for f in cls.fields] == [("name", 4), ("other", 6)]
    assert [(f.name, f.line) for f in rec.fields] == [("name", 11), ("count", 12)]


def test_api_model_property_notes_counts_as_documentation():
    assert extract_doc_annotation_text(['@ApiModelProperty(notes = "客户手机号")']) == "客户手机号"
    assert _is_exempt_comment_line(['    @ApiModelProperty(notes = "客户手机号，用于登录")', "    private String phone;"], 2)


def test_annotation_longer_than_ten_lines_is_still_exempt():
    lines = (
        ['    @Schema(description = "手机号",']
        + [f'            allowableValues = {{"v{i}",' for i in range(12)]
        + ['            example = "138")', "    private String mobile;"]
    )
    assert _is_exempt_comment_line(lines, 1) and _is_exempt_comment_line(lines, len(lines))


# ---- 日志扫描 / @ToString ----------------------------------------------------------

def test_json_serialization_of_a_scalar_getter_is_not_reported():
    scalars = (
        "class A { void f(Order order, Exception e) {\n"
        '        log.info("id={}", JSON.toJSONString(order.getId()));\n'
        '        log.info("m={}", JSON.toJSONString(e.getMessage()));\n'
        "    } }"
    )
    assert _log_rules(scalars) == []
    assert _log_rules('class A { void f(Order order) { log.info("o={}", JSON.toJSONString(order)); } }') == ["LOG_JSON_SERIALIZE"]
    # 取敏感字段的 getter 仍然是整对象序列化口径之外要报的那一类（另外还命中敏感变量，属既有规则）
    assert "LOG_JSON_SERIALIZE" in _log_rules('class A { void f(User user) { log.info("p={}", JSON.toJSONString(user.getPassword())); } }')


def test_explicit_empty_of_whitelist_is_not_treated_as_missing():
    empty = '@ToString(of = {})\nclass UserSecret {\n    private String password;\n}\n'
    assert scan_tostring("A.java", empty.split("\n"), parse_java_source(empty), load_catalog(), {"UserSecret": {"password"}}) == []
    implicit = '@Data\nclass UserSecret {\n    private String password;\n}\n'
    assert [f.rule_id for f in scan_tostring("A.java", implicit.split("\n"), parse_java_source(implicit), load_catalog(), {"UserSecret": {"password"}})] == ["TOSTRING_MISSING"]
