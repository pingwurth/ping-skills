"""第六轮 max 审查的回归测试：六条 important 都是第五轮回修没修干净的地方，另有四条旧问题和三条小问题。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest

import slr.engine as engine
from slr.dictionary import load_catalog
from slr.engine import _load_project_config, run_scan
from slr.git_diff import to_display_path
from slr.llm_bridge import _normalised_path, merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html
from slr.scanners.log_scan import load_log_config, scan_logs
from slr.java_parser import parse_java_source
from test_ensure_checkstyle import ensure, skill  # noqa: F401  (fixture：jar 目录、SHA256 基线、下载命令替身)
from test_fourth_review import _LOG, _plain_repo
from js_harness import NODE, run_report_js

_SENSITIVE = "package {pkg};\npublic class UserDO {{\n    /** 身份证号 */\n    private String idCard;\n}}\n"
_CLEAN = "package {pkg};\npublic class UserDO {{\n    private String name;\n}}\n"


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _whole(report) -> list[str]:
    return sorted(f.symbol for f in report.findings if f.rule_id == "LOG_WHOLE_POJO")


# ---- important：第五轮回修带出来的 ------------------------------------------------------

def test_scan_of_a_repo_under_a_non_utf8_directory_still_writes_its_report(tmp_path: Path):
    """第五轮让 resolve_repo 认得了含非 UTF-8 字节的仓库路径，但这个路径带着代理字符进了 meta.repo_root：
    扫描跑完、存盘时才崩，findings.json / report.html 一个都没写出来。"""
    base = os.fsencode(str(tmp_path)) + b"/caf\xe9"
    repo = Path(os.fsdecode(base)) / "repo"
    _plain_repo(repo)
    (repo / "src/main/java/svc").mkdir(parents=True)
    (repo / "src/main/java/svc/A.java").write_bytes(_LOG)

    report = run_scan(repo, skip_comments=True)
    report.save(tmp_path / "findings.json")
    render_html(report)

    loaded = ReportData.load(tmp_path / "findings.json")
    assert [f.rule_id for f in loaded.findings] == ["LOG_SENSITIVE_VAR"]
    merged, _, _ = merge_llm_results(loaded, {"verdicts": [], "new_findings": [
        {"file": "src/main/java/svc/A.java", "line": 1, "symbol": "A.password", "severity": "P0"}]})
    added = [f for f in merged.findings if f.source == "llm"]
    assert added and added[0].snippet, added                         # repo_root 换得回真实路径


def test_a_qualified_reference_to_a_clean_same_named_pojo_is_not_reported(tmp_path: Path):
    """写明了包名的干净同名类：按包分开的索引里只有「有敏感字段的定义」，干净的那个包不在里面，
    于是退回并集视图，干净的 b.UserDO 也被报了。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "a/src/main/java/a/UserDO.java", _SENSITIVE.format(pkg="a"))
    _write(repo, "b/src/main/java/b/UserDO.java", _CLEAN.format(pkg="b"))
    _write(repo, "c/src/main/java/c/Svc.java", (
        'package c;\npublic class Svc {\n    void f(b.UserDO clean, a.UserDO sensi) {\n        log.info("{} | {}", clean, sensi);\n    }\n}\n'))

    report = run_scan(repo, skip_comments=True)

    assert _whole(report) == ["sensi (UserDO)"], _whole(report)


def test_var_initialised_with_a_qualified_constructor_keeps_the_package():
    """`var x = new b.UserDO()`：从 new 推断类型时包名被丢掉，干净的 b.UserDO 被当成并集里的那个。"""
    src = (
        "class S {\n    void f(Object o) {\n"
        "        var other = new b.UserDO();\n        var mine = new a.UserDO();\n"
        "        var castClean = (b.UserDO) o;\n        var castSensitive = (a.UserDO) o;\n"
        '        log.info("{} | {} | {} | {}", other, mine, castClean, castSensitive);\n'
        "    }\n}\n"
    )

    findings = scan_logs("A.java", src, load_catalog(), load_log_config(), {"UserDO": {"idCard"}}, None,
                         pojo_by_package={"UserDO": {"a": {"idCard"}, "b": set()}})

    assert sorted(f.symbol for f in findings if f.rule_id == "LOG_WHOLE_POJO") == ["castSensitive (UserDO)", "mine (UserDO)"]


def test_quote_parity_survives_an_escaped_backslash_before_the_closing_quote():
    """`"C:\\"`（转义的反斜杠后面紧跟收尾引号）：按「删掉 \\" 再数引号」会把奇偶性数反——
    真的行尾注释被丢掉，字符串里的 // 反倒被当成注释。"""
    real_comment = 'class U {\n    private String path = "C:\\\\"; // 密码\n}\n'
    assert parse_java_source(real_comment)[0].fields[0].comment == "密码"
    in_literal = 'class U {\n    private String path = "C\\\\", remark = "//密码"\n            ;\n}\n'
    fields = parse_java_source(in_literal)[0].fields
    assert [(f.name, f.comment) for f in fields] == [("path", ""), ("remark", "")]


def test_config_keys_with_undecodable_characters_are_rejected(tmp_path: Path):
    """对象键里的孤立代理字符没人查：照样进 config_note，扫描跑完才在存盘时炸。"""
    cfg = tmp_path / ".slr.json"
    cfg.write_text('{"a\\ud800b": []}', encoding="utf-8")

    with pytest.raises(ValueError):
        _load_project_config(tmp_path, cfg)


def test_uncomparable_config_note_does_not_expose_the_machine_s_paths(tmp_path: Path, monkeypatch):
    """收尾的 git 调用挂了会走 _uncomparable_note：那里原样写着 --config 的绝对路径（含仓库根在本机的位置）。"""
    repo = _plain_repo(tmp_path / "repo")
    (repo / ".slr.json").write_text('{"whitelist": []}', encoding="utf-8")

    def _timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 30)

    monkeypatch.setattr(engine, "_project_config_note", _timeout)
    note = run_scan(repo, full_scan=True).meta.config_note

    assert "无法比对" in note and ".slr.json" in note and str(repo) not in note, note


# ---- 旧问题 ------------------------------------------------------------------------------

def test_a_symlink_loop_does_not_abort_the_scan(tmp_path: Path):
    """指向自己的 .java 符号链接（坏掉的合并残留）：resolve() 抛 RuntimeError，整次扫描的结果都没了。"""
    repo = _plain_repo(tmp_path / "repo")
    (repo / "src/main/java/svc").mkdir(parents=True)
    (repo / "src/main/java/svc/A.java").write_bytes(_LOG)
    os.symlink("Loop.java", repo / "src/main/java/svc/Loop.java")

    report = run_scan(repo, skip_comments=True)

    assert [f.rule_id for f in report.findings] == ["LOG_SENSITIVE_VAR"]


def test_an_explicit_import_shadows_the_same_package_type(tmp_path: Path):
    """单类型 import 遮蔽同包的同名类（JLS 6.4.1）：先认自己的包会把 import 进来的敏感类弄丢。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "a/src/main/java/a/entity/UserDO.java", _CLEAN.format(pkg="a.entity"))
    _write(repo, "b/src/main/java/b/entity/UserDO.java", _SENSITIVE.format(pkg="b.entity"))
    _write(repo, "a/src/main/java/a/entity/Service.java", (
        "package a.entity;\nimport b.entity.UserDO;\npublic class Service {\n    void f(UserDO user) { log.info(\"u={}\", user); }\n}\n"))

    assert _whole(run_scan(repo, skip_comments=True)) == ["user (UserDO)"]


def test_imports_inside_comments_do_not_count(tmp_path: Path):
    """注释掉的旧 import 被当成真的，还按文本顺序盖掉后面的真实 import。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "b/src/main/java/b/UserDO.java", _CLEAN.format(pkg="b"))
    _write(repo, "c/src/main/java/c/UserDO.java", _SENSITIVE.format(pkg="c"))
    _write(repo, "d/src/main/java/d/UsesClean.java", (
        "package d;\nimport b.UserDO;\n/* 旧接线：\nimport c.UserDO;\n*/\n"
        "public class UsesClean {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n"))
    _write(repo, "d/src/main/java/d/UsesSensitive.java", (
        "package d;\nimport c.UserDO;\n/* 旧接线：\nimport b.UserDO;\n*/\n"
        "public class UsesSensitive {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n"))

    report = run_scan(repo, skip_comments=True)

    assert _whole(report) == ["u (UserDO)"] and {f.file for f in report.findings if f.rule_id == "LOG_WHOLE_POJO"} == {
        "d/src/main/java/d/UsesSensitive.java"}


def test_a_dangling_symlink_at_the_jar_path_only_warns(skill, capsys):
    """jar 的位置上是个悬空符号链接（或目录）：is_file() 为 False，link() 却报 EEXIST → 无限递归、反复下载，
    最后 RecursionError 退出 1。"""
    jar, install, calls = skill
    os.symlink(jar.parent / "missing.jar", jar)
    install({"wget": 0, "curl": 0})

    code = ensure.main()
    out = capsys.readouterr().out

    assert code == 0 and "[WARN]" in out and len(calls) <= 2, (code, len(calls))


# ---- 报告与 LLM 合并的小问题 -------------------------------------------------------------

@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_a_confirmed_verdict_without_a_reason_is_still_marked_reviewed(tmp_path: Path):
    """`{"verdict": "confirmed"}` 不带 reason 是合法载荷：卡片得标「已复核」，不然和没看过的一模一样。"""
    finding = ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "WARN"), [
        Finding("SLR-A", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "a/A.java", 3, 3, "U.pwd", "r", "f", verdict="confirmed")])
    html = run_report_js(render_html(finding), 'process.stdout.write(JSON.stringify({card: document.getElementById("listRoot").innerHTML}));', tmp_path)["card"]

    assert "已复核" in html and "确认成立" in html


def test_a_confirmed_llm_finding_still_adopts_a_more_severe_re_report(tmp_path: Path):
    """LLM 发现已经被裁定「确认」（P2），之后同一位置按 P0 重报：级别被冻结在 P2。"""
    meta = ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(tmp_path))
    item = {"file": "src/A.java", "line": 3, "symbol": "user", "reason": "疑似", "severity": "P2"}
    first, _, _ = merge_llm_results(ReportData(meta, []), {"new_findings": [item]}, repo_path=tmp_path)
    fid = first.findings[0].id
    confirmed, _, _ = merge_llm_results(first, {"verdicts": [{"id": fid, "verdict": "confirmed", "reason": "看过，是"}]})

    again, _, _ = merge_llm_results(confirmed, {"new_findings": [{**item, "severity": "P0", "reason": "核实是银行卡号"}]}, repo_path=tmp_path)

    assert (again.findings[0].severity, again.meta.gate_status) == ("P0", "BLOCKED")


def test_windows_drive_paths_are_made_repo_relative():
    r"""`C:\work\repo\src\A.java` 不以 / 开头：没被换成仓库相对路径，同一位置又多出一个 id，还把机器目录带进报告。"""

    assert _normalised_path(r"C:\work\repo\src\A.java", PureWindowsPath("C:/work/repo")) == "src/A.java"
def test_cli_scan_of_a_repo_under_a_non_utf8_directory_writes_artifacts(tmp_path: Path):
    base = os.fsencode(str(tmp_path)) + b"/caf\xe9"
    repo = Path(os.fsdecode(base)) / "repo"
    _plain_repo(repo)
    (repo / "src/main/java/svc").mkdir(parents=True)
    (repo / "src/main/java/svc/A.java").write_bytes(_LOG)
    out = tmp_path / "out"

    r = subprocess.run([sys.executable, str((Path(__file__).resolve().parent.parent / "scripts") / "slr.py"), "scan", "-r", str(repo), "-b", "main", "--skip-comments", "-o", str(out)],
                       capture_output=True, timeout=120)

    assert r.returncode in (0, 1) and b"Traceback" not in r.stderr, r.stderr
    assert (out / "findings.json").is_file() and (out / "report.html").is_file()
    assert "src/main/java/svc".encode() + b"/A.java" in (out / "report.html").read_bytes()


def test_a_char_literal_holding_a_quote_does_not_flip_the_parity():
    src = "class U {\n    private char q = '\"'; // 备注\n}\n"

    assert parse_java_source(src)[0].fields[0].comment == "备注"


def test_a_directory_at_the_jar_path_only_warns(skill, capsys):
    jar, install, calls = skill
    jar.mkdir()
    install({"wget": 0, "curl": 0})

    code = ensure.main()
    out = capsys.readouterr().out

    assert code == 0 and "[WARN]" in out and "不是一个普通文件" in out and len(calls) == 1


def test_a_symlink_loop_is_recorded_as_an_unresolvable_link(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")
    (repo / "src/main/java/svc").mkdir(parents=True)
    os.symlink("Loop.java", repo / "src/main/java/svc/Loop.java")

    report = run_scan(repo, skip_comments=True)

    assert [(e.step, e.file) for e in report.failures] == [("file_missing", "src/main/java/svc/Loop.java")]
    assert "符号链接" in report.failures[0].reason


def test_a_javadoc_commented_import_does_not_count(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "b/src/main/java/b/UserDO.java", _CLEAN.format(pkg="b"))
    _write(repo, "c/src/main/java/c/UserDO.java", _SENSITIVE.format(pkg="c"))
    _write(repo, "d/src/main/java/d/UsesClean.java", (
        "package d;\nimport b.UserDO;\n/** 旧接线：\n * import c.UserDO;\n */\n"
        "public class UsesClean {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n"))

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_the_same_package_still_wins_over_a_wildcard_import(tmp_path: Path):
    """顺序改成「逐项 import → 自己的包 → 通配 import」之后：通配 import 仍然遮不住同包的类型。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "a/src/main/java/a/UserDO.java", _CLEAN.format(pkg="a"))
    _write(repo, "x/src/main/java/x/UserDO.java", _SENSITIVE.format(pkg="x"))
    _write(repo, "a/src/main/java/a/Svc.java", "package a;\nimport x.*;\npublic class Svc {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n")

    assert _whole(run_scan(repo, skip_comments=True)) == []


def test_qualified_names_through_the_engine_for_vars_and_holder_fields(tmp_path: Path):
    """和上面两条同一个误报家族的另外两个入口，都走完整的 run_scan（用引擎真实产生的索引，不手搭数据）：
    `var x = new b.UserDO()`、强转，以及持有者 DTO 的字段类型写全限定名。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "a/src/main/java/a/UserDO.java", _SENSITIVE.format(pkg="a"))
    _write(repo, "b/src/main/java/b/UserDO.java", _CLEAN.format(pkg="b"))
    _write(repo, "c/src/main/java/c/HolderCleanDTO.java", "package c;\npublic class HolderCleanDTO {\n    private b.UserDO other;\n}\n")
    _write(repo, "c/src/main/java/c/HolderSensDTO.java", "package c;\npublic class HolderSensDTO {\n    private a.UserDO mine;\n}\n")
    _write(repo, "c/src/main/java/c/Svc.java", (
        "package c;\npublic class Svc {\n    void f(Object o, HolderCleanDTO hc, HolderSensDTO hs) {\n"
        "        var other = new b.UserDO();\n        var castClean = (b.UserDO) o;\n        var mine = new a.UserDO();\n"
        '        log.info("{} | {} | {} | {} | {}", other, castClean, mine, hc, hs);\n'
        "    }\n}\n"))

    report = run_scan(repo, skip_comments=True)

    assert _whole(report) == ["hs (HolderSensDTO)", "mine (UserDO)"], _whole(report)


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_merge_llm_survives_paths_that_cannot_be_resolved(tmp_path: Path, absolute: bool):
    """第 7 条点名的另外两处（都在 merge-llm，入口是 LLM 写进载荷的路径）：新发现的文件、按绝对路径写的文件
    指向解析不了的符号链接时，合并不能崩——读不到代码就没有片段，发现照样合并、路径照样归一。"""
    repo = _plain_repo(tmp_path / "repo")
    (repo / "src/main/java").mkdir(parents=True)
    os.symlink("Loop.java", repo / "src/main/java/Loop.java")
    meta = ScanMeta("demo", "main", "full", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(repo))
    item = {"file": str(repo / "src/main/java/Loop.java") if absolute else "src/main/java/Loop.java",
            "line": 1, "symbol": "Loop.x", "severity": "P2", "reason": "疑似"}

    merged, _, _ = merge_llm_results(ReportData(meta, []), {"new_findings": [item]}, repo_path=repo)

    assert [(f.file, f.source, f.snippet) for f in merged.findings] == [("src/main/java/Loop.java", "llm", [])]
