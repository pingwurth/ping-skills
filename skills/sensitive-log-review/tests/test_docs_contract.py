"""文档 ↔ 脚本同步：SKILL.md 必须写到每个 CLI 参数、规则 ID、项目配置键；report.html 浏览器端行为冒烟。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from js_harness import NODE, run_report_js
from slr.engine import _CONFIG_BOOL_KEYS, _CONFIG_LIST_KEYS
from slr.models import FailureRecord, Finding, ReportData, ScanMeta
from slr.report import render_html

SKILL_DIR = Path(__file__).resolve().parent.parent
SKILL_MD = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")


def test_skill_md_covers_cli_flags_and_subcommands():
    cli = (SKILL_DIR / "scripts" / "slr.py").read_text(encoding="utf-8")
    for short, long in re.findall(r'add_argument\(\s*(?:"-(\w+)",\s*)?"--([\w-]+)"', cli):
        assert f"--{long}" in SKILL_MD or (short and f"-{short} " in SKILL_MD), f"SKILL.md 未提到 --{long}"
    for command in re.findall(r'add_parser\("([\w-]+)"', cli):
        assert command in SKILL_MD, f"SKILL.md 未提到子命令 {command}"


def test_skill_md_covers_every_rule_id_and_project_config_key():
    code = "\n".join(p.read_text(encoding="utf-8") for p in (SKILL_DIR / "scripts").rglob("*.py"))
    rule_ids = set(re.findall(r'rule_id="([A-Z_]+)"', code)) | set(re.findall(r'make_finding_id\("([A-Z_]+)"', code))
    for rule_id in sorted(rule_ids):
        assert rule_id in SKILL_MD, f"SKILL.md 未提到规则 {rule_id}"
    for key in (*_CONFIG_LIST_KEYS, *_CONFIG_BOOL_KEYS, "source_encoding"):
        assert key in SKILL_MD, f"SKILL.md 未提到项目配置键 {key}"


_HANDLER_TAIL = """
const root = () => document.getElementById("listRoot").innerHTML;
const cards = html => (html.match(/class="card /g) || []).length;
const out = {};
out.kpis = document.getElementById("kpis").innerHTML;
out.meta = document.getElementById("metaRow").innerHTML;
out.fp = document.getElementById("fpBody").innerHTML;
out.fail = document.getElementById("failBody").innerHTML;
out.all = cards(root());
out.rawTag = /<script>/.test(root() + out.kpis + out.meta + out.fp + out.fail);
document.getElementById("searchInput").on_input({ target: { value: "cardNo" } });
out.search = cards(root());
document.getElementById("viewBtn").on_click({ target: { textContent: "" } });
out.fileView = root().includes("a/SLR-A.java (1)");
document.getElementById("themeBtn").on_click({});
out.themeCalls = document.getElementById("html").themed;
document.getElementById("searchInput").on_input({ target: { value: "" } });
document.on_click({ target: { id: "x", closest: s => s === "[data-sev]" ? { dataset: { sev: "P0" } } : null } });
out.p0 = [cards(root()), root().includes("sev-P0")];
document.on_change({ target: { classList: { contains: c => c === "chk" }, dataset: { id: "SLR-A" }, checked: true } });
out.checked = root().includes("card sev-P0 checked");
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_report_page_renders_and_every_handler_runs(tmp_path: Path):
    """报告页在 node + DOM 桩里整页跑一遍：首屏渲染、搜索、切视图、切主题、级别筛选、勾选已复核。"""
    meta = ScanMeta(
        "demo", "main", "diff", "2026-12-15 10:00:00", 3, 3, 1, ["P0", "P1"], "BLOCKED",
        config_note='项目配置 /r/.slr.json 本次变更新增/修改（请评审其中的豁免项）: whitelist=["password"]',
    )

    def finding(fid: str, rule: str, category: str, severity: str, **kw) -> Finding:
        return Finding(fid, rule, category, severity, "C2", "x", "high", f"a/{fid}.java", 3, 3, fid, f"泄露 cardNo <script>{fid}</script>", "修一下", **kw)

    findings = [
        finding("SLR-A", "LOG_SENSITIVE_VAR", "log", "P0"),
        finding("SLR-B", "FIELD_SENSITIVE", "field", "P1"),
        finding("SLR-C", "LLM_SEMANTIC", "field", "P2", source="llm"),
        finding("SLR-D", "LOG_WHOLE_POJO", "log", "P1", verdict="false_positive", verdict_reason="cardNo 非敏感"),
    ]
    findings[2].reason = "LLM 语义补漏 <b>手机号</b>"                 # 不含搜索词 cardNo
    failures = [FailureRecord("comment_scan", "<env>", "未找到 java <b>运行时</b>")]
    out = run_report_js(render_html(ReportData(meta, findings, failures)), _HANDLER_TAIL, tmp_path)

    assert out["all"] == 3 and out["rawTag"] is False                  # 3 条活跃发现；被审文本不得以原始标签进入页面
    assert "P0 阻断" in out["kpis"] and "已排除误报" in out["kpis"] and "3 / 1" in out["kpis"]
    assert "项目配置:" in out["meta"] and "whitelist" in out["meta"]
    assert "SLR-D" in out["fp"] and "cardNo 非敏感" in out["fp"]
    assert "未找到 java &lt;b&gt;" in out["fail"]
    assert out["search"] == 2 and out["fileView"] is True and out["themeCalls"] == 1
    assert out["p0"] == [1, True] and out["checked"] is True
