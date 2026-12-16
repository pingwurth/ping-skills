"""第二轮 max 审查里 9 条旧 bug 的回归测试（首轮没改到的旧代码）。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import slr.git_diff as git_diff
from slr.dictionary import load_catalog
from slr.engine import _load_project_config, run_scan
from slr.java_parser import parse_java_source
from slr.scanners.comment_scan import _is_exempt_comment_line
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import build_safe_wrapper_re, load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    _commit(repo, "init")
    return repo


def _commit(repo: Path, message: str) -> None:
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", message], check=True, capture_output=True)


def _write(repo: Path, rel: str, content, encoding: str = "utf-8") -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding=encoding)
    return path


def _log_hits(src: str) -> list[tuple[str, str]]:
    return sorted((f.rule_id, f.symbol) for f in scan_logs("A.java", src, load_catalog(), load_log_config(), {}))


# ---- 1. 路径里带引号：git 会 C 转义，+++ 头匹配不上 --------------------------------

def test_added_lines_and_findings_survive_path_that_git_quotes(tmp_path: Path):
    repo = _git_repo(tmp_path)
    rel = 'src/main/java/dto/We"ird.java'
    _write(repo, rel, "package dto;\npublic class Weird {\n    private String name;\n}\n")
    _commit(repo, "base")
    _write(repo, rel, 'package dto;\npublic class Weird {\n    private String name;\n    private String payPwd;\n'
                      '    void f(String password) { log.info("pwd2={}", password); }\n}\n')

    assert git_diff.get_added_line_numbers(repo, "main")[rel] == {4, 5}
    findings = run_scan(repo, skip_comments=True).findings
    assert {(f.rule_id, f.severity) for f in findings} >= {("LOG_SENSITIVE_VAR", "P0"), ("FIELD_SENSITIVE", "P0")}


# ---- 2. 无 BOM 的 UTF-16 ---------------------------------------------------------

@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_utf16_without_bom_is_decoded(tmp_path: Path, encoding: str):
    repo = _git_repo(tmp_path)
    _write(repo, "src/main/java/svc/A.java", 'class A { void f(String password) { log.info("pwd={}", password); } }\n'.encode(encoding))
    report = run_scan(repo, full_scan=True, skip_comments=True)
    assert [(f.rule_id, f.severity) for f in report.findings] == [("LOG_SENSITIVE_VAR", "P0")]
    assert report.failures == []


# ---- 3. 类级字段污点跨方法误报 ----------------------------------------------------

_TAINTED_FIELD = 'private String msg = "pwd=" + password; private String password;'


def test_clean_local_or_param_shadows_tainted_field():
    clean_local = f"class Svc {{ {_TAINTED_FIELD} void b() {{ String msg = \"totally safe\"; log.info(\"{{}}\", msg); }} }}"
    clean_param = f"class Svc {{ {_TAINTED_FIELD} void b(String msg) {{ log.info(\"{{}}\", msg); }} }}"
    assert _log_hits(clean_local) == [] and _log_hits(clean_param) == []


def test_tainted_field_itself_is_still_reported():
    src = f"class Svc {{ {_TAINTED_FIELD} void dump() {{ log.info(\"{{}}\", msg); }} }}"
    assert [(r, s.split(",")[0]) for r, s in _log_hits(src)] == [("LOG_SENSITIVE_VAR", "msg<-password")]


# ---- 4. 多行 @ToString 的 diff 窗口 ------------------------------------------------

_MULTI_LINE_TOSTRING = (
    "package dto;\n"
    "@ToString(of = {\n"
    "    \"id\",\n"
    "    \"name\",\n"
    "    \"status\",\n"
    "    \"createTime\"})\n"
    "class UserVO {\n"
    "    private Long id;\n"
    "    private String name;\n"
    "    private String status;\n"
    "    private String createTime;\n"
    "    private String password;\n"
    "}\n"
)


def test_diff_line_in_upper_part_of_multiline_annotation_is_not_missed(tmp_path: Path):
    repo = _git_repo(tmp_path)
    _write(repo, "src/main/java/dto/UserVO.java", _MULTI_LINE_TOSTRING)
    _commit(repo, "base")
    _write(repo, "src/main/java/dto/UserVO.java", _MULTI_LINE_TOSTRING.replace("    \"id\",\n", "    \"password\",\n    \"id\",\n"))

    hits = [(f.rule_id, f.symbol, f.severity) for f in run_scan(repo, skip_comments=True).findings]
    assert ("TOSTRING_SENSITIVE_FIELD", "UserVO.password", "P0") in hits, hits


# ---- 5. 注解前面的参数里带右括号 ---------------------------------------------------

@pytest.mark.parametrize(
    "annotation",
    [
        '    @Schema(example = "(yuan)", description = "支付密码")\n',
        '    @Schema(example = "a, b)",\n            description = "支付密码")\n',
        '    @ApiModelProperty(example = "(yuan)", value = "支付密码")\n',
    ],
)
def test_doc_annotation_description_after_string_holding_paren_or_comma(annotation: str):
    src = "public class A {\n" + annotation + "    private String mima;\n}\n"
    classes = parse_java_source(src)
    field = classes[0].fields[0]
    assert field.comment == "支付密码" and field.has_doc_annotation
    findings, sens, _ = scan_pojo_fields("src/main/java/dto/A.java", src.split("\n"), classes, load_catalog())
    assert sens == {"A": {"mima"}}

    lines = annotation.rstrip("\n").split("\n") + ["    private String mima;"]
    assert _is_exempt_comment_line(lines, len(lines))                  # Checkstyle 注释检查同样认这段说明


def test_api_model_property_positional_value_still_works():
    src = 'public class A {\n    @ApiModelProperty("用户登录密码")\n    private String mima;\n}\n'
    assert parse_java_source(src)[0].fields[0].comment == "用户登录密码"


# ---- 6. safe_wrapper_methods 里的空白项 --------------------------------------------

def test_blank_safe_wrapper_entry_is_rejected(tmp_path: Path):
    cfg = tmp_path / "log-scanner.json"
    cfg.write_text(json.dumps({"safe_wrapper_methods": ["isEmpty", ""]}), encoding="utf-8")
    with pytest.raises(ValueError, match="safe_wrapper_methods"):
        load_log_config(cfg)
    with pytest.raises(ValueError, match="safe_wrapper_methods"):
        build_safe_wrapper_re([""])


# ---- 7. 手写 toString() 认项目扩展的脱敏函数 ----------------------------------------

_MANUAL_MASKED = (
    "class ManualMasked {\n"
    "    private String password;\n"
    "    public String toString() { return \"pwd=\" + CompanyDesens.protect(password); }\n"
    "}\n"
)


def test_manual_tostring_honours_project_mask_patterns():
    src = _MANUAL_MASKED
    classes, lines, catalog = parse_java_source(src), src.split("\n"), load_catalog()
    sens = {"ManualMasked": {"password"}}
    flagged = scan_tostring("A.java", lines, classes, catalog, sens)
    extended = {"mask_call_patterns": [r"\bCompanyDesens\.protect\s*\("]}
    assert [f.symbol for f in flagged] == ["ManualMasked.password"]                      # 不认识这个脱敏函数时照报
    assert scan_tostring("A.java", lines, classes, catalog, sens, log_config=extended) == []


# ---- 8. 项目 .slr.json 的 safe_wrapper_methods --------------------------------------

def test_project_safe_wrapper_methods_take_effect(tmp_path: Path):
    repo = _git_repo(tmp_path)
    svc = 'package svc;\npublic class Svc { void f(String password) { log.info("p={}", mySafe(password)); } }\n'
    _write(repo, "src/main/java/svc/Svc.java", svc)
    assert [f.rule_id for f in run_scan(repo, full_scan=True, skip_comments=True).findings] == ["LOG_SENSITIVE_VAR"]

    _write(repo, ".slr.json", json.dumps({"safe_wrapper_methods": ["mySafe"]}))
    assert run_scan(repo, full_scan=True, skip_comments=True).findings == []

    _write(repo, ".slr.json", json.dumps({"safe_wrapper_methods": "sanitize"}))
    with pytest.raises(ValueError, match="safe_wrapper_methods"):
        _load_project_config(repo)


# ---- 9. 修饰符跨行时的 static final 豁免 -------------------------------------------

def test_static_final_exemption_survives_split_modifiers():
    lines = ["    private", '    static final String DEFAULT_NAME = "x";']
    assert _is_exempt_comment_line(lines, 1) and _is_exempt_comment_line(lines, 2)
    assert not _is_exempt_comment_line(["    private String name;"], 1)


def test_checkstyle_line_at_top_of_multiline_schema_annotation_is_exempt():
    """Checkstyle 把注解算进变量声明、报在多行注解的第一行：说明文本在下面几行，也必须认。"""
    lines = [
        "    private Long bizId;",
        '    @Schema(description = "业务编号", requiredMode = Schema.RequiredMode.REQUIRED,',
        '                example = "123")',
        "    private String action;",
        "    private String bare;",
    ]
    assert _is_exempt_comment_line(lines, 2)
    assert _is_exempt_comment_line(lines, 4)                 # 字段自己的报告行：注解在上方，同样豁免
    assert not _is_exempt_comment_line(lines, 5)               # 紧随其后的无注释字段不能被上面的注解带过
