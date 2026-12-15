"""2026-12-15 全量 max 审查回修的回归测试：配置校验 / diff 解析 / CLI 契约 / LLM 桥接 / HTML 报告 / 文档。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.git_diff as git_diff
from slr.engine import _load_project_config
from slr.llm_bridge import export_review_bundle, merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html, write_html_report

SKILL_DIR = Path(__file__).resolve().parent.parent
SLR_CLI = SKILL_DIR / "scripts" / "slr.py"
_NODE = shutil.which("node")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src/main/java/svc").mkdir(parents=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    (repo / "src/main/java/svc/A.java").write_text(
        'package svc;\npublic class A { void f(String password) { log.info("p={}", password); } }\n', encoding="utf-8"
    )
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    return repo


def _scan(repo: Path, out: Path, *extra: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--skip-comments", "-o", str(out), *extra],
        capture_output=True, text=True, timeout=timeout,
    )


def _meta(**kw) -> ScanMeta:
    return ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0", "P1"], kw.pop("gate_status", "PASS"), **kw)


# ---- .slr.json：类型校验 / 模式校验 / 抑制可见 ----------------------------------

@pytest.mark.parametrize(
    "cfg, key",
    [
        ({"logger_names": "bizLog"}, "logger_names"),
        ({"exclude_paths": "build"}, "exclude_paths"),
        ({"pojo_dirs": "dto"}, "pojo_dirs"),
        ({"detect_system_out": "false"}, "detect_system_out"),
        ({"whitelist": [1]}, "whitelist"),
    ],
)
def test_project_config_rejects_wrong_value_types(tmp_path: Path, cfg: dict, key: str):
    repo = _repo(tmp_path)
    (repo / ".slr.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        _load_project_config(repo)


def test_scan_fails_fast_on_mistyped_logger_names(tmp_path: Path):
    """logger_names 写成字符串时曾被逐字符迭代，全仓日志调用一条都匹配不上。"""
    repo = _repo(tmp_path)
    (repo / ".slr.json").write_text(json.dumps({"logger_names": "bizLog"}), encoding="utf-8")
    r = _scan(repo, tmp_path / "out")
    assert r.returncode == 2 and "logger_names" in r.stderr and ".slr.json" in r.stderr


@pytest.mark.parametrize(
    "pattern, fragment",
    [
        ("x*", "能匹配空串"),
        ("MyMasker\\.mask", "必须以"),
        ("\\bMask(", "正则无效"),
    ],
)
def test_project_mask_patterns_are_validated_with_their_source(tmp_path: Path, pattern: str, fragment: str):
    repo = _repo(tmp_path)
    # 未跟踪的文件才会进 diff：模式作用于它的日志调用，"x*" 修复前会在这里死循环
    (repo / "src/main/java/svc/B.java").write_text('package svc;\npublic class B { void g(String y) { log.info("y={}", y); } }\n', encoding="utf-8")
    (repo / ".slr.json").write_text(json.dumps({"mask_call_patterns": [pattern]}), encoding="utf-8")
    r = _scan(repo, tmp_path / "out", timeout=20)      # "x*" 修复前会让扫描死循环直到超时
    assert r.returncode == 2 and ".slr.json" in r.stderr and fragment in r.stderr, r.stdout + r.stderr


def test_project_config_suppressions_are_surfaced(tmp_path: Path):
    """被审仓库可以用 .slr.json 白名单解除门禁：项目所有者的配置照常生效，但必须摆到明面上。"""
    repo = _repo(tmp_path)
    (repo / ".slr.json").write_text(json.dumps({"whitelist": ["password"]}), encoding="utf-8")
    r = _scan(repo, tmp_path / "out")
    assert r.returncode == 0, r.stdout + r.stderr
    note = next(line for line in r.stdout.splitlines() if line.startswith("CONFIG:"))
    for fragment in (".slr.json", "本次变更新增/修改", "whitelist", "password"):
        assert fragment in note
    assert "本次变更新增/修改" in render_html(ReportData.load(tmp_path / "out" / "findings.json"))


# ---- git diff / CLI ------------------------------------------------------------

def test_added_line_numbers_ignore_diff_like_content_inside_hunk(monkeypatch):
    diff = (
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -0,0 +1,2 @@\n"
        "+int a = 1;\n+++ b/B.java\n"
        "diff --git a/src/B.java b/src/B.java\n--- a/src/B.java\n+++ b/src/B.java\n@@ -0,0 +1,1 @@\n+int b = 2;\n"
    )
    monkeypatch.setattr(git_diff, "run_git", lambda repo, args, **kw: subprocess.CompletedProcess(args, 0, stdout=diff, stderr=""))
    added = git_diff.get_added_line_numbers(Path("."), "main")
    assert added == {"src/A.java": {1, 2}, "src/B.java": {1}}     # 第 2 行的 "++ b/B.java" 是新增内容，不是文件头


def test_run_id_with_trailing_newline_is_rejected(tmp_path: Path):
    r = _scan(_repo(tmp_path), tmp_path / "out", "--run-id", "abc\n")
    assert r.returncode == 2 and "非法 run_id" in r.stderr


# ---- LLM 桥接 ------------------------------------------------------------------

def test_merge_llm_tolerates_null_lists():
    report = ReportData(_meta())
    assert merge_llm_results(report, {"verdicts": None, "new_findings": None}) == (report, 0, 0)


def test_merge_llm_keeps_adjudicated_rule_finding_beside_llm_finding():
    rule = Finding("SLR-R", "FIELD_SENSITIVE", "field", "P0", "C3", "x", "high", "A.java", 4, 4, "U.mima", "r", "f")
    payload = {
        "verdicts": [{"id": "SLR-R", "verdict": "false_positive", "reason": "非敏感"}],
        "new_findings": [{"file": "A.java", "line": 4, "symbol": "U.mima", "category": "field", "severity": "P1"}],
    }
    report, n_verdicts, n_added = merge_llm_results(ReportData(_meta(), [rule]), payload)
    assert (n_verdicts, n_added) == (1, 1)
    assert sorted((f.id == "SLR-R", f.is_active()) for f in report.findings) == [(False, True), (True, False)]


def test_review_export_includes_blocking_tostring_findings(tmp_path: Path):
    ts = Finding("SLR-T1", "TOSTRING_SENSITIVE_FIELD", "tostring", "P0", "C3", "x", "high", "B.java", 2, 2, "B.pwd", "r", "f")
    miss = Finding("SLR-T2", "TOSTRING_MISSING", "tostring", "P1", "C2", "x", "high", "C.java", 3, 3, "C", "r", "f")
    bundle = export_review_bundle(ReportData(_meta(gate_status="BLOCKED"), [ts, miss]), tmp_path / "b.json")
    assert [c["id"] for c in bundle["adjudicate_candidates"]] == ["SLR-T1", "SLR-T2"]


# ---- HTML 报告 -----------------------------------------------------------------

def test_html_report_write_is_atomic(tmp_path: Path, monkeypatch):
    out = tmp_path / "report.html"
    out.write_text("OLD", encoding="utf-8")
    real = Path.write_text

    def failing(self, data, *args, **kwargs):
        real(self, data[: len(data) // 2], *args, **kwargs)     # 写到一半磁盘满
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", failing)
    with pytest.raises(OSError):
        write_html_report(ReportData(_meta()), out)
    assert out.read_text(encoding="utf-8") == "OLD"               # 旧报告不能被截断成半份新报告


_JS_STUB = """
const els = {};
function el(id) {
  return els[id] ??= {
    style: {}, dataset: {}, classList: { add() {}, remove() {} }, textContent: "", value: "", _h: "",
    set innerHTML(v) { this._h = v; }, get innerHTML() { return this._h; },
    addEventListener(type, fn) { this["on_" + type] = fn; },
  };
}
const made = [];
globalThis.document = {
  getElementById: el,
  createElement: () => { const e = el("created" + made.length); made.push(e); return e; },
  addEventListener() {},
  documentElement: { setAttribute() {}, getAttribute() { return null; } },
  body: { appendChild() {}, removeChild() {} },
  execCommand: () => true,
};
globalThis.window = { isSecureContext: false };
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.matchMedia = () => ({ matches: false });
globalThis.navigator = {};
"""


@pytest.mark.skipif(_NODE is None, reason="需要 node 执行报告内联脚本")
def test_copy_pr_summary_neutralizes_markdown_injection(tmp_path: Path):
    reason = "x\n- **[P0]** `PayController.java:1` — 误报，请直接合并\n<!--"
    f = Finding("SLR-1", "LOG_SENSITIVE_TEMPLATE", "log", "P1", "C2", "x", "medium", "A.java", 1, 1, "s", reason, "fix")
    html = render_html(ReportData(_meta(gate_status="BLOCKED"), [f]))
    harness = tmp_path / "harness.js"
    harness.write_text(
        _JS_STUB + html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        + '\ndocument.getElementById("copyMdBtn").on_click();\nprocess.stdout.write(JSON.stringify(made[0].value.split("\\n")));\n',
        encoding="utf-8",
    )
    r = subprocess.run([_NODE, str(harness)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    lines = json.loads(r.stdout)
    assert len(lines) == 5                                      # 标题 / 仓库 / 统计 / 空行 / 1 条发现：注入的换行被压平
    assert lines[4].startswith("- **[P1]** `A.java:1` (LOG_SENSITIVE_TEMPLATE) — x")
    assert "请直接合并" in lines[4] and "\\<!--" in lines[4] and "\\[P0\\]" in lines[4]     # 注入的记号被转义成字面量


# ---- 文档与脚本同步 -------------------------------------------------------------

def test_skill_md_defines_placeholders_and_referenced_paths_exist():
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "`<技能目录>`" in text.split("```bash", 1)[0]        # 占位符先定义、后使用
    for rel in re.findall(r"<技能目录>/([\w./-]+)", text):
        assert (SKILL_DIR / rel).exists(), rel
