"""第四轮 max 审查：非 UTF-8 文件名处理（第三轮加的）留下的问题、Checkstyle 批处理的留痕，以及 LLM 导出包的原子写。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.git_diff as git_diff
import slr.scanners.comment_scan as cs
from slr.dictionary import load_catalog
from slr.engine import _load_project_config, deduplicate_and_sort, evaluate_gate, run_scan
from slr.java_parser import decode_java_source, parse_java_source
from slr.llm_bridge import export_review_bundle, merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html
from slr.scanners.comment_scan import _is_exempt_comment_line, scan_pojo_comments
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import _strip_balanced_calls, compile_mask_patterns, load_log_config, scan_logs

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SLR_CLI = SCRIPTS_DIR / "slr.py"
_ODD = b"caf\xe9.java"                              # 文件名里的 0xE9 不是 UTF-8
_ODD_DISPLAY = "src/main/java/svc/caf%e9.java"      # 报告里用的可显示名：坏字节写成 %XX
_LOG = b'class A { void f(String password) { log.info("p={}", password); } }\n'


def _git_repo(repo: Path, names: list[bytes]) -> None:
    """建一个 git 仓库：names 这些文件（原始字节路径，相对 src/main/java/svc）从空类改成带日志的类，于是进 diff。"""
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    pkg = os.fsencode(str(repo)) + b"/src/main/java/svc"
    for raw in names:
        os.makedirs(os.path.dirname(pkg + b"/" + raw), exist_ok=True)
        with open(pkg + b"/" + raw, "wb") as fh:
            fh.write(b"class A {}\n")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    for raw in names:
        with open(pkg + b"/" + raw, "wb") as fh:
            fh.write(_LOG)


# ---- 可显示名：一一对应、可逆、不靠进程内状态 ----------------------------------------

def test_display_names_are_reversible_and_never_collide():
    """坏字节写成 %XX：能写进 UTF-8 报告、能换回真实路径；名字里本来就有 %e9 字样的文件不会和它撞。"""
    odd = "caf" + chr(0xDCE9) + ".java"
    assert git_diff.to_display_path(odd) == "caf%e9.java" and git_diff.real_rel("caf%e9.java") == odd
    assert git_diff.to_display_path("caf%e9.java") == "caf%25e9.java" and git_diff.real_rel("caf%25e9.java") == "caf%e9.java"
    assert git_diff.to_display_path("src/A.java") == "src/A.java"


def test_display_name_is_resolved_without_process_state(tmp_path: Path):
    """先扫过 A 仓库（非 UTF-8 文件名），再扫名字里真有 U+FFFD 的 B 仓库：B 的文件不能被 A 留下的映射带偏。"""
    a = tmp_path / "a"
    _git_repo(a, [_ODD])
    b = tmp_path / "b"
    _git_repo(b, ["caf�.java".encode("utf-8")])

    assert [f.file for f in run_scan(a, skip_comments=True).findings] == [_ODD_DISPLAY]
    report_b = run_scan(b, skip_comments=True)
    assert [(f.rule_id, f.file) for f in report_b.findings] == [("LOG_SENSITIVE_VAR", "src/main/java/svc/caf�.java")]
    assert report_b.failures == []


def test_two_undecodable_names_that_fold_to_the_same_u_fffd_are_both_scanned(tmp_path: Path):
    a = tmp_path / "repo"
    _git_repo(a, [b"caf\xe9.java", b"caf\xea.java"])        # U+FFFD 方案下两个都显示成 caf�.java

    report = run_scan(a, skip_comments=True)
    assert sorted(f.file for f in report.findings) == ["src/main/java/svc/caf%e9.java", "src/main/java/svc/caf%ea.java"]


@pytest.mark.skipif(os.name == "nt", reason="Windows 文件名里不能有反斜杠")
def test_backslash_in_a_filename_is_not_turned_into_a_directory_separator(tmp_path: Path):
    """Linux 上反斜杠是合法的文件名字符：当成路径分隔符替换掉，文件就找不到了（diff 模式下被悄悄跳过）。"""
    repo = tmp_path / "repo"
    _git_repo(repo, [b"a\\b.java"])

    report = run_scan(repo, skip_comments=True)
    assert [(f.rule_id, f.file) for f in report.findings] == [("LOG_SENSITIVE_VAR", "src/main/java/svc/a\\b.java")], report.failures


def test_merge_llm_fills_the_snippet_for_an_undecodable_filename(tmp_path: Path):
    """merge-llm 是独立进程，带不走上一次扫描的映射：补漏发现的片段要按可显示名从磁盘找回文件。"""
    repo = tmp_path / "a"
    _git_repo(repo, [_ODD])
    rule = Finding("SLR-1", "FIELD_SENSITIVE", "field", "P1", "C3", "x", "high", _ODD_DISPLAY, 1, 1, "A.password", "r", "f")
    report = ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "PASS", repo_root=str(repo)), [rule])

    merged, _, _ = merge_llm_results(
        report, {"verdicts": [], "new_findings": [{"file": _ODD_DISPLAY, "line": 1, "symbol": "A.password", "severity": "P0"}]}
    )

    added = [f for f in merged.findings if f.source == "llm"]
    assert len(added) == 1 and any(s["line"] == 1 and "log.info" in s["code"] for s in added[0].snippet), added


# ---- Checkstyle：非 UTF-8 文件名、二分预算、整批失败 --------------------------------------

def _odd_pojo_repo(repo: Path) -> None:
    """一个健康的 DTO（缺字段注释）和一个非 UTF-8 文件名、同样缺注释的 DTO；都不提交，于是进 diff。"""
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    pkg = os.fsencode(str(repo)) + b"/src/main/java/dto"
    os.makedirs(pkg)
    with open(pkg + b"/GoodDTO.java", "wb") as fh:
        fh.write(b"package dto;\npublic class GoodDTO {\n    private String remark;\n}\n")
    with open(pkg + b"/caf\xe9DTO.java", "wb") as fh:
        fh.write(b"package dto;\npublic class OddDTO {\n    private String remark;\n}\n")


@pytest.mark.skipif(shutil.which("java") is None, reason="需要真实 Checkstyle")
def test_a_file_with_a_non_utf8_name_is_checked_through_an_ascii_copy_and_keeps_its_display_name(tmp_path: Path):
    """Checkstyle 打不开非 UTF-8 文件名（JDK 21 实测：直接忽略，不报错也没输出）。以前跳过并记一条 failure；现在复制到纯 ASCII 的
    临时文件里去查，发现落在可显示名上——带上真实路径里的代理字符，整份 findings.json / report.html 都写不出来。"""
    repo = tmp_path / "repo"
    _odd_pojo_repo(repo)

    findings, failures = scan_pojo_comments(repo, ["src/main/java/dto/caf%e9DTO.java", "src/main/java/dto/GoodDTO.java"], None)

    assert [(f.file, f.symbol) for f in findings] == [("src/main/java/dto/caf%e9DTO.java", "line:3"), ("src/main/java/dto/GoodDTO.java", "line:3")]
    assert failures == []
    json.dumps([f.file for f in findings], ensure_ascii=False).encode("utf-8")       # 能原样写进报告

    out = tmp_path / "out"
    r = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "-o", str(out)],
        capture_output=True, text=True, timeout=120,
    )
    assert (out / "findings.json").is_file() and (out / "report.html").is_file(), r.stdout + r.stderr
    data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
    assert sorted(f["file"] for f in data["findings"] if f["rule_id"] == "POJO_MISSING_COMMENT") == ["src/main/java/dto/GoodDTO.java", "src/main/java/dto/caf%e9DTO.java"]
    assert data["failures"] == [] and "[comment_scan]" not in r.stderr


def _fake_checkstyle(monkeypatch, bad: set[str] = frozenset(), *, fail_if_more_than: int | None = None) -> list[list[str]]:
    """假的 Checkstyle：命令里带坏文件就抛异常，健康文件各报一条「第 3 行缺 Javadoc」；
    fail_if_more_than 模拟只在大批量时失败（如内存不足退出 137）。返回收到的每条命令里的文件列表。"""
    cmds: list[list[str]] = []

    def run(cmd, **kwargs):
        files = [arg for arg in cmd if arg.endswith(".java")]
        cmds.append(files)
        if fail_if_more_than is not None and len(files) > fail_if_more_than:
            return subprocess.CompletedProcess(cmd, 137, stdout="", stderr="")
        if bad & {os.path.basename(f) for f in files}:
            return subprocess.CompletedProcess(cmd, 254, stdout="", stderr='Exception in thread "main" CheckstyleException: Failed to process')
        out = "".join(f"[ERROR] {f}:3:5: Missing a Javadoc comment. [JavadocVariable]\n" for f in files)
        return subprocess.CompletedProcess(cmd, 1 if files else 0, stdout=out, stderr="")

    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda: (True, "ok"))
    monkeypatch.setattr(cs.subprocess, "run", run)
    return cmds


def test_isolation_budget_runs_out_into_single_files_not_a_wholesale_skip(tmp_path: Path, monkeypatch):
    """二分预算用完时，剩下的子批不能整体跳过：那样健康文件的注释发现会悄悄丢掉。改成逐个文件跑，只跳过真正坏的。"""
    names = [f"F{i}.java" for i in range(24)]
    for name in names:
        (tmp_path / name).write_text("x\ny\nz\n", encoding="utf-8")
    monkeypatch.setattr(cs, "CHECKSTYLE_ISOLATION_RUNS", 1)
    _fake_checkstyle(monkeypatch, bad={"F5.java", "F19.java"})

    findings, failures = scan_pojo_comments(tmp_path, names, None)

    assert sorted(f.file for f in findings) == sorted(n for n in names if n not in ("F5.java", "F19.java"))
    assert sorted(e.file for e in failures) == ["F19.java", "F5.java"]


def test_batch_that_only_fails_at_scale_leaves_a_trace(tmp_path: Path, monkeypatch):
    """整批跑不起来（内存不足）、拆小后全部成功：结果完整，但报告里要留一条记录，不能像什么都没发生。"""
    names = [f"G{i}.java" for i in range(8)]
    for name in names:
        (tmp_path / name).write_text("x\ny\nz\n", encoding="utf-8")
    _fake_checkstyle(monkeypatch, fail_if_more_than=4)

    findings, failures = scan_pojo_comments(tmp_path, names, None)

    assert len(findings) == 8
    assert [(e.step, e.file) for e in failures] == [("comment_scan", "<batch>")]
    assert "拆小批重跑后完成" in failures[0].reason and "137" in failures[0].reason


# ---- LLM 导出包 ----------------------------------------------------------------------

def test_interrupted_bundle_write_leaves_no_half_file(tmp_path: Path, monkeypatch):
    """写到一半被打断（CI 取消）：不能留下半份 llm-review-input.json，让下一步读到截断的候选列表。"""
    target = tmp_path / "llm-review-input.json"
    report = ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "PASS"), [])
    real_write_text = Path.write_text

    def broken_write_text(self: Path, data: str, *args, **kwargs):
        if self.name.startswith("llm-review-input"):
            self.write_bytes(data.encode("utf-8")[:30])        # 只落下一半
            raise OSError("disk full")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", broken_write_text)

    with pytest.raises(OSError):
        export_review_bundle(report, target)
    assert not target.exists()


# ---- 配置边界 / 编码名 ------------------------------------------------------------------

def test_source_encoding_that_raises_other_unicode_errors_is_rejected_cleanly(tmp_path: Path):
    """punycode 这类文本编解码器对探测串抛的是 UnicodeError 的别的子类：要按「不是可用编码」拒绝并指出配置键，
    而不是带着一句没头没尾的错误退 2。"""
    cfg = tmp_path / ".slr.json"
    cfg.write_text(json.dumps({"source_encoding": "punycode"}), encoding="utf-8")
    with pytest.raises(ValueError, match="source_encoding"):
        _load_project_config(tmp_path, cfg)


def test_config_values_with_undecodable_characters_are_rejected_at_the_boundary(tmp_path: Path):
    """`.slr.json` 里写了 \\ud800 这种孤立代理字符：能通过 json.loads 和类型校验，一路带到存盘才炸——
    整份 findings.json / report.html 都出不来。要在读配置时就拒绝。"""
    cfg = tmp_path / ".slr.json"
    cfg.write_text('{"whitelist": ["user\\ud800name"]}', encoding="utf-8")

    with pytest.raises(ValueError, match="whitelist"):
        _load_project_config(tmp_path, cfg)

    repo = _plain_repo(tmp_path / "repo")
    (repo / ".slr.json").write_text('{"whitelist": ["user\\ud800name"]}', encoding="utf-8")
    r = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "-o", str(tmp_path / "out")],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 2 and "whitelist" in r.stderr and "Traceback" not in r.stderr, r.stdout + r.stderr


def _plain_repo(repo: Path) -> Path:
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    return repo


# ---- ASCII 标准输出 ----------------------------------------------------------------------

def test_ascii_stdout_does_not_turn_a_finished_scan_into_a_crash(tmp_path: Path):
    """PYTHONIOENCODING=ascii / C locale 的 CI：CONFIG 行和「错误 / 警告」行里的中文不能把进程打成回溯 + 退出码 1
    （那会被 CI 当成门禁 BLOCKED）。"""
    repo = _plain_repo(tmp_path / "repo")
    (repo / ".slr.json").write_text(json.dumps({"whitelist": ["password"]}), encoding="utf-8")
    bad = repo / "src/main/java/svc/Bad.java"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"class Bad {\n    // " + b"\xff" * 12 + b"\n}\n")        # 解不开的源码：stderr 上会有一条中文「警告」

    r = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--skip-comments", "-o", str(tmp_path / "out")],
        capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )

    assert "Traceback" not in r.stderr, r.stderr
    assert r.returncode == 0 and "CONFIG:" in r.stdout and "[source_decode]" in r.stderr, r.stdout + r.stderr


# ---- 工作区里没有的 diff 文件 -------------------------------------------------------------

def test_diff_listed_file_missing_from_the_worktree_is_recorded(tmp_path: Path):
    """稀疏检出 / 部分克隆：diff 里有这个文件、工作区里没有。不能既不出发现也不留记录，--strict 下还退 0。"""
    repo = _plain_repo(tmp_path / "repo")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "checkout", "-q", "-b", "feature"], check=True)
    target = repo / "src/main/java/svc/A.java"
    target.parent.mkdir(parents=True)
    target.write_bytes(_LOG)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "add A"], check=True, capture_output=True)
    subprocess.run([*git, "update-index", "--skip-worktree", "src/main/java/svc/A.java"], check=True)   # 稀疏检出的底层机制
    target.unlink()

    report = run_scan(repo, skip_comments=True)

    assert report.findings == []
    assert [(e.step, e.file) for e in report.failures] == [("file_missing", "src/main/java/svc/A.java")]


# ---- 去重：审计痕迹与来源 ------------------------------------------------------------------

def _at(ident: str, **kw) -> Finding:
    fields = {"rule_id": "R", "category": "field", "severity": "P1", "data_level": "C2", "data_category": "", "confidence": "high",
              "file": "A.java", "line": 4, "end_line": 4, "symbol": "U.pwd", "reason": "r", "fix_suggestion": "f"}
    fields.update(kw)
    return Finding(ident, fields.pop("rule_id"), fields.pop("category"), fields.pop("severity"), fields.pop("data_level"),
                   fields.pop("data_category"), fields.pop("confidence"), fields.pop("file"), fields.pop("line"),
                   fields.pop("end_line"), fields.pop("symbol"), fields.pop("reason"), fields.pop("fix_suggestion"), **fields)


def test_open_verdict_with_a_reason_is_kept_as_an_audit_record():
    """LLM 对一条发现给了 open + 理由（看过、留了意见）：是审计痕迹，不能被同位置的另一条发现挤掉。"""
    reasoned = _at("SLR-A", verdict="open", verdict_reason="疑似拼音命名，建议人工确认")
    other = _at("SLR-B", rule_id="LLM_SEMANTIC", severity="P0", source="llm")
    assert sorted(f.id for f in deduplicate_and_sort([reasoned, other])) == ["SLR-A", "SLR-B"]


def test_llm_finding_never_displaces_a_rule_finding_at_the_same_position():
    """LLM 补漏项和规则发现落在同一位置：各留各的。否则把 LLM 那条判成误报之后，规则的确定性发现也跟着消失，门禁翻成 PASS。"""
    rule = _at("SLR-R", rule_id="FIELD_COMMENT_SENSITIVE", symbol="U.acctNo")
    llm = _at("SLR-L", rule_id="LLM_SEMANTIC", severity="P0", source="llm", symbol="U.acctNo")

    assert sorted(f.id for f in deduplicate_and_sort([rule, llm])) == ["SLR-L", "SLR-R"]
    llm.verdict = "false_positive"
    assert evaluate_gate(deduplicate_and_sort([rule, llm]), ["P0", "P1"], include_llm=True) == "BLOCKED"


def test_duplicates_from_the_same_source_still_collapse():
    stricter = _at("SLR-1", rule_id="FIELD_SENSITIVE", severity="P0")
    other_rule = _at("SLR-2", rule_id="FIELD_COMMENT_SENSITIVE")
    assert [f.id for f in deduplicate_and_sort([other_rule, stricter])] == ["SLR-1"]
    llm_a = _at("SLR-3", rule_id="LLM_SEMANTIC", source="llm")
    llm_b = _at("SLR-4", rule_id="LLM_SEMANTIC", source="llm", severity="P0")
    assert [f.id for f in deduplicate_and_sort([llm_a, llm_b])] == ["SLR-4"]


# ---- 同名 POJO ---------------------------------------------------------------------------

def _module_repo(repo: Path) -> None:
    """两个模块各有一个 UserDO：a 的有敏感字段，b 的干净。各自有一个持有它的 DTO 和一句打印该 DTO 的日志。"""
    _plain_repo(repo)
    files = {
        "a/src/main/java/a/UserDO.java": "package a;\npublic class UserDO {\n    /** 身份证号 */\n    private String idCard;\n}\n",
        "a/src/main/java/a/AHolderDTO.java": "package a;\npublic class AHolderDTO {\n    private UserDO user;\n}\n",
        "a/src/main/java/a/AService.java": 'package a;\npublic class AService {\n    void f(AHolderDTO h) { log.info("done {}", h); }\n}\n',
        "b/src/main/java/b/UserDO.java": "package b;\npublic class UserDO {\n    private String name;\n}\n",
        "b/src/main/java/b/HolderDTO.java": "package b;\npublic class HolderDTO {\n    private UserDO user;\n}\n",
        "b/src/main/java/b/BService.java": 'package b;\npublic class BService {\n    void f(HolderDTO h) { log.info("done {}", h); }\n}\n',
        "c/src/main/java/c/UsesB.java": "package c;\nimport b.UserDO;\npublic class UsesB {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n",
    }
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _whole_pojo_symbols(report) -> list[str]:
    return sorted(f"{f.file}:{f.symbol}" for f in report.findings if f.rule_id == "LOG_WHOLE_POJO")


def test_same_named_pojos_in_different_packages_do_not_cross_contaminate(tmp_path: Path):
    """两个模块各有一个 UserDO：a 的有敏感字段，b 的干净。b 模块里持有自己那个 UserDO 的类不能被联动成敏感。"""
    repo = tmp_path / "repo"
    _module_repo(repo)

    report = run_scan(repo, skip_comments=True)

    assert _whole_pojo_symbols(report) == ["a/src/main/java/a/AService.java:h (AHolderDTO)"], _whole_pojo_symbols(report)


def test_same_named_pojo_is_picked_by_the_importing_file(tmp_path: Path):
    """第三个模块引用同名 POJO：按它自己 import 的是哪个包来认；通配 import 也算；什么都不 import 才分不清（取并集）。"""
    repo = tmp_path / "repo"
    _module_repo(repo)
    extra = {
        "c/src/main/java/c/UsesA.java": "package c;\nimport a.UserDO;\npublic class UsesA {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n",
        "c/src/main/java/c/UsesStar.java": "package c;\nimport a.*;\npublic class UsesStar {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n",
        "c/src/main/java/c/SamePackage.java": "package a;\npublic class SamePackage {\n    void f(UserDO u) { log.info(\"u={}\", u); }\n}\n",
    }
    for rel, text in extra.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    report = run_scan(repo, skip_comments=True)

    assert _whole_pojo_symbols(report) == [
        "a/src/main/java/a/AService.java:h (AHolderDTO)",
        "c/src/main/java/c/SamePackage.java:u (UserDO)",
        "c/src/main/java/c/UsesA.java:u (UserDO)",
        "c/src/main/java/c/UsesStar.java:u (UserDO)",
    ], _whole_pojo_symbols(report)


def test_same_named_classes_in_one_file_keep_both_sensitive_sets():
    """一个文件里两个同名类（不同外部类里的嵌套 Meta）：后一个不能把前一个的敏感字段覆盖掉。"""
    src = (
        "class NotifyReq {\n    static class Meta {\n        /** 身份证号 */\n        private String idCard;\n    }\n}\n"
        "class Holder {\n    class Meta {\n        /** 银行卡号 */\n        private String bankCardNo;\n    }\n}\n"
    )

    _, sensitive, _ = scan_pojo_fields("A.java", src.split("\n"), parse_java_source(src), load_catalog(), set())

    assert sensitive["Meta"] == {"idCard", "bankCardNo"}


# ---- 日志扫描：类型索引与脱敏模式 ---------------------------------------------------------

def _log_hits(src: str, config: dict | None = None, pojo: dict | None = None) -> list[tuple[str, str]]:
    return sorted((f.rule_id, f.symbol) for f in scan_logs("A.java", src, load_catalog(), config or load_log_config(), pojo or {}))


@pytest.mark.parametrize("condition", ["MAX < cnt && lim > x", "MAX < cnt || lim > x", "MAX < cnt ? a : b > x"])
def test_comparison_in_a_condition_does_not_register_a_clean_variable(condition):
    """`if (MAX < cnt && lim > x)` 里的 x 不是 `TypeName var` 声明。当成干净声明，会盖掉 x 真实的污点，这行日志就不报了。"""
    src = (
        "class A { void f(String pwd) {\n"
        "        String x = String.valueOf(pwd);\n"
        f"        if ({condition}) {{ log.info(\"v={{}}\", x); }}\n"
        "    } }"
    )
    assert _log_hits(src) == [("LOG_SENSITIVE_VAR", "x<-pwd")], condition


def test_generic_type_arguments_are_still_recognised():
    """收紧 `<...>` 里允许出现的字符，不能把真正的泛型声明弄丢。"""
    src = (
        "class A { void f() {\n"
        "        Map<String, List<Map<String, @Size(max = 8) UserDO>>> m = x; log.info(\"m={}\", m);\n"
        "        List<? extends UserDO> wild = y; log.info(\"w={}\", wild);\n"
        "    } }"
    )
    hits = _log_hits(src, pojo={"UserDO": {"idCard"}})
    assert [symbol for rule, symbol in hits if rule == "LOG_WHOLE_POJO"] == ["m (UserDO)", "wild (UserDO)"]


def test_mask_pattern_alternative_without_a_call_parenthesis_is_rejected():
    """`maskId|maskName\\s*\\(`：第一支不带括号也过了校验（只看了整串结尾）。剥离时从 maskId 一路吃到下一个右括号，
    把中间的明文密码一起抹掉。"""
    with pytest.raises(ValueError, match="第 1 项"):
        compile_mask_patterns(["maskId|maskName\\s*\\("], ".slr.json")
    assert compile_mask_patterns(["(?:maskId|maskName)\\s*\\(", "maskA\\s*\\("], ".slr.json")     # 括号组里的 | 不是顶层分支


def test_stripping_never_starts_from_a_match_that_is_not_a_call():
    """剥离的入口兜底：匹配到的位置不是 `(` 就不剥，也不能原地死循环。"""
    loose = re.compile("maskId")
    assert _strip_balanced_calls("maskId && userPassword + parse(x)", loose) == "maskId && userPassword + parse(x)"
    # 这个模式绕过了加载期校验（有一支不带括号）：带括号的那支照剥，不带的不剥，也不死循环
    assert _strip_balanced_calls("a mask(x) b maskId && c(y)", re.compile(r"mask\(|maskId")) == "a   b maskId && c(y)"


# ---- 解析器：注解之间的注释、拼接的说明、常量说明 --------------------------------------------

@pytest.mark.parametrize("comment", ["// 用户姓名(明文)", "/** 用户姓名(明文) */"])
def test_comment_between_two_annotations_is_still_collected(comment):
    """注解和注解之间夹着的注释也是这个字段的注释：向上找注释时要先认出它，不能越过它跳到更上面。"""
    src = f'public class U {{\n    @NotNull\n    {comment}\n    @Column(name = "x")\n    private String name;\n}}\n'
    assert parse_java_source(src)[0].fields[0].comment == "用户姓名(明文)"


@pytest.mark.parametrize("value", ['"客户卡号"', '"客户卡号" + "（必填）"', '"客户卡号" + Constant.SUFFIX'])
def test_description_joined_by_plus_still_marks_the_field(value):
    """说明文字是编译期常量拼接：至少第一段字面量要认出来，否则靠注释识别出的敏感字段整个丢失。"""
    src = f"public class U {{\n    @Schema(description = {value})\n    private String khh;\n}}\n"
    assert parse_java_source(src)[0].fields[0].comment == "客户卡号"


def test_description_pointing_to_a_constant_still_exempts_the_comment_check():
    """`@Schema(description = FIELD_DESC)`：说明文字不在这里，取不到字面量，但字段确实有文档，不能报「缺注释」；
    只有 `hidden = true` 这种没有任何说明的注解不算文档。"""
    def exempt(annotation: str) -> bool:
        lines = ["package dto;", "public class GoodDTO {", f"    {annotation}", "    private String remark;", "}"]
        return _is_exempt_comment_line(lines, 4)

    assert exempt("@Schema(description = FIELD_DESC)")
    assert exempt('@ApiModelProperty("备注")')
    assert not exempt("@ApiModelProperty(hidden = true)")


# ---- 解码：截断的 UTF-16、无 BOM 的 UTF-32 --------------------------------------------------

_UTF16LE = "class A {\n    // 备注\n}\n".encode("utf-16-le")


_UTF16_TEXT = "class A {\n    // 备注\n}\n"
_UTF32LE = _UTF16_TEXT.encode("utf-32-le")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (_UTF16LE, _UTF16_TEXT),
        (_UTF16LE[:-1], _UTF16_TEXT[:-1]),                        # 截掉了最后一个字节
        (_UTF32LE, _UTF16_TEXT),
        (_UTF32LE.decode("utf-32-le").encode("utf-32-be"), _UTF16_TEXT),
    ],
)
def test_utf16_and_utf32_sources_decode_without_nul_garbage(raw, expected):
    """解出来带 NUL 说明解成了乱码（Java 源码里不会有 NUL）：规则在这样的文本上必然失效，不能当成正常文件继续扫。"""
    text, replaced = decode_java_source(raw)
    assert "\x00" not in text
    assert (text, replaced) == (expected, False)


# ---- LLM 桥接：重报升级、category、报告里的本机路径 -------------------------------------------

def test_llm_re_report_with_the_same_id_adopts_the_higher_severity(tmp_path: Path):
    """第 1 轮补的是 P2，第 2 轮核实后按 P0 重报同一位置：只打一行警告然后丢弃，门禁就停在 WARN。"""
    meta = ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(tmp_path))
    first, _, _ = merge_llm_results(ReportData(meta, []), {"new_findings": [
        {"file": "src/A.java", "line": 3, "symbol": "user", "reason": "疑似", "severity": "P2"}]}, repo_path=tmp_path)
    second, _, added = merge_llm_results(first, {"new_findings": [
        {"file": "src/A.java", "line": 3, "symbol": "user", "reason": "确认是银行卡号", "severity": "P0", "data_level": "C3"}]}, repo_path=tmp_path)

    assert len(second.findings) == 1 and added == 0
    assert (second.findings[0].severity, second.findings[0].data_level, second.findings[0].reason) == ("P0", "C3", "确认是银行卡号")
    assert second.meta.gate_status == "BLOCKED"


def test_llm_re_report_does_not_touch_an_adjudicated_finding(tmp_path: Path):
    meta = ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(tmp_path))
    item = {"file": "src/A.java", "line": 3, "symbol": "user", "reason": "x", "severity": "P2"}
    first, _, _ = merge_llm_results(ReportData(meta, []), {"new_findings": [item]}, repo_path=tmp_path)
    adjudicated, _, _ = merge_llm_results(first, {"verdicts": [{"id": first.findings[0].id, "verdict": "false_positive", "reason": "误报"}]})

    again, _, _ = merge_llm_results(adjudicated, {"new_findings": [{**item, "severity": "P0"}]}, repo_path=tmp_path)

    assert (again.findings[0].verdict, again.findings[0].severity) == ("false_positive", "P2")


def test_review_bundle_schema_declares_the_category_key(tmp_path: Path):
    """合并时会读 new_findings 的 category（默认 field）：导出给 LLM 的格式说明里得写出来，否则补漏发现全被归成「敏感字段」。"""
    bundle = export_review_bundle(ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "PASS"), []), tmp_path / "b.json")

    assert bundle["expected_output_schema"]["new_findings"][0]["category"] == "field|log|tostring|comment"


def test_report_html_does_not_embed_the_local_repo_root(tmp_path: Path):
    """report.html 是拿去分享的：不该带着扫描机的绝对路径。findings.json 里要留——merge-llm 靠它读源码片段。"""
    meta = ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "PASS", repo_root="/home/someone/work/bank-repo")

    html = render_html(ReportData(meta, []))

    assert "/home/someone/work/bank-repo" not in html
    report = ReportData(meta, [], [])
    report.save(tmp_path / "findings.json")
    assert ReportData.load(tmp_path / "findings.json").meta.repo_root == "/home/someone/work/bank-repo"
