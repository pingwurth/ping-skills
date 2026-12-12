"""design-grilling 设计拷问阶段（脚本级双阶段拷问）+ 领域术语表只读基线 + 问题 stage 归属。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import dd as ddmod
from conftest import enter_design_doc, make_analysis, make_design, read_ledger, write_doc, write_ledger

SKILL_ROOT = Path(__file__).resolve().parent.parent


def _confirm_analysis(dd, grilling):
    assert dd("q-answer", "Q001", "--answer", "最小集")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "异步")[0] == 0
    write_doc(grilling, make_analysis())
    code, out = dd("confirm", "--doc", "analysis", "--because", "ok")
    assert code == 0, out
    assert "已进入 design-grilling" in out and read_ledger(grilling)["phase"] == "design-grilling"  # 确认后自动进入设计拷问，不再直奔 design-doc


# ---------- 1. 设计拷问：stage 自动归属 + 正常放行 ----------

def test_design_grilling_full_flow_with_design_question(dd, grilling):
    _confirm_analysis(dd, grilling)
    assert dd("phase", "design-grilling")[0] == 0
    code, out = dd("q-add", "--dimension", "data-model", "--title", "导出任务表独立还是复用？",
                   "--body", "b", "--recommendation", "独立表")
    assert code == 0, out
    q = read_ledger(grilling)["questions"][-1]
    assert q["id"] == "Q003" and q["stage"] == "design"  # 按阶段自动标 design
    assert read_ledger(grilling)["questions"][0]["stage"] == "requirements"

    code, out = dd("frontier")
    assert code == 1 and "Q003" in out and "--reason" not in out
    assert dd("q-answer", "Q003", "--answer", "独立表", "--adr", "--adr-slug", "export-task-table")[0] == 0
    code, out = dd("frontier")
    assert code == 0 and "phase design-doc" in out and "--reason" not in out  # 有设计问题，无需跳过理由
    code, out = dd("phase", "design-doc")
    assert code == 0 and read_ledger(grilling)["phase"] == "design-doc"

    # 设计阶段的 ADR 走同一套三向对账
    adr = grilling / "docs" / "agentspace" / "design-doc-writer" / "adr" / "0001-export-task-table.md"
    adr.parent.mkdir(parents=True, exist_ok=True)
    adr.write_text("# 导出任务独立建表\n\n数据量可达十万行，不污染既有任务表。\n", encoding="utf-8")
    index = "\n| ADR-0001 | 导出任务独立建表 | Q003 |\n"
    write_doc(grilling, make_design(extra=index), analysis=False)
    assert dd("check", "--doc", "design")[0] == 0


def test_design_doc_entry_requires_design_question_or_reason(dd, grilling):
    _confirm_analysis(dd, grilling)
    assert dd("phase", "design-grilling")[0] == 0
    code, out = dd("frontier")
    assert code == 0 and "--reason" in out  # 零设计问题：提示进入时须带 --reason
    code, out = dd("phase", "design-doc")
    assert code == 2 and "设计拷问" in out and "--reason" in out
    assert read_ledger(grilling)["phase"] == "design-grilling"
    code, out = dd("phase", "design-doc", "--reason", "已逐维度核查，用户确认无新增设计问题")
    assert code == 0, out
    led = read_ledger(grilling)
    assert led["phase"] == "design-doc"
    assert any(h["event"] == "design-grilling-skip" and "用户确认无新增设计问题" in h["detail"]
               for h in led["history"])


def test_design_doc_entry_blocked_by_open_or_deferred(dd, grilling):
    _confirm_analysis(dd, grilling)
    assert dd("phase", "design-grilling")[0] == 0
    assert dd("q-add", "--dimension", "api", "--title", "接口同步还是回调？",
              "--body", "b", "--recommendation", "回调")[0] == 0
    code, out = dd("phase", "design-doc", "--reason", "x")
    assert code == 2 and "open=1" in out
    assert dd("q-answer", "Q003", "--defer", "--reason", "等上游排期")[0] == 0
    code, out = dd("phase", "design-doc", "--reason", "x")
    assert code == 2 and "deferred=1" in out
    assert dd("q-answer", "Q003", "--drop", "--reason", "裁出范围")[0] == 0
    assert dd("phase", "design-doc")[0] == 0  # 裁剪也算设计拷问做过，无需 --reason


def test_confirm_design_blocked_until_design_doc_phase(dd, grilling):
    """绕开 phase design-doc 直接 confirm 设计文档：门禁 FAIL，台账与文档状态都不动。"""
    _confirm_analysis(dd, grilling)
    p = write_doc(grilling, make_design(), analysis=False)
    code, out = dd("confirm", "--doc", "design", "--because", "x")
    assert code == 1 and "design-grilling" in out
    assert read_ledger(grilling)["docs"]["design"]["status"] == "draft"
    assert dd("phase", "design-grilling")[0] == 0
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "design-grilling" in out
    enter_design_doc(dd)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    assert "状态: Confirmed" in p.read_text(encoding="utf-8")


def test_legacy_ledger_in_design_doc_passes_gate(dd, grilling):
    """存量台账已在 design-doc 且问题无 stage 字段：门禁与确认照常，不逼着回头补拷问。"""
    _confirm_analysis(dd, grilling)
    enter_design_doc(dd)
    write_doc(grilling, make_design(), analysis=False)
    led = read_ledger(grilling)
    for q in led["questions"]:
        q.pop("stage", None)
    led["kb"].pop("context_docs", None)
    write_ledger(grilling, led)
    assert dd("status")[0] == 0
    assert dd("check", "--doc", "all")[0] == 0
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    assert dd("finish")[0] == 0


def test_reopen_analysis_in_design_grilling_backflows_to_grilling(dd, grilling):
    _confirm_analysis(dd, grilling)
    assert dd("phase", "design-grilling")[0] == 0
    assert dd("reopen", "--doc", "analysis", "--reason", "需求范围调整")[0] == 0
    led = read_ledger(grilling)
    assert led["phase"] == "grilling" and led["docs"]["analysis"]["status"] == "draft"


def test_phase_reason_only_for_design_doc_skip(dd, grilling):
    _confirm_analysis(dd, grilling)
    code, out = dd("phase", "design-grilling", "--reason", "x")
    assert code == 2 and "--reason" in out
    assert dd("phase", "design-grilling")[0] == 0
    assert dd("q-add", "--dimension", "ops", "--title", "新增配置项？",
              "--body", "b", "--recommendation", "无")[0] == 0
    assert dd("q-answer", "Q003", "--answer", "无")[0] == 0
    # 已有设计问题时无需 --reason；此时再传会被拒绝（不留误导性的「跳过」审计）
    code, out = dd("phase", "design-doc", "--reason", "多余")
    assert code == 2 and "无需 --reason" in out
    assert read_ledger(grilling)["phase"] == "design-grilling"
    assert dd("phase", "design-doc")[0] == 0


# ---------- 2. q-add --stage 显式归属 ----------

def test_q_add_explicit_stage_and_batch_field(dd, grilling, tmp_path):
    assert dd("q-add", "--dimension", "technical", "--title", "同步还是异步（设计层）？",
              "--body", "b", "--recommendation", "异步", "--stage", "design")[0] == 0
    assert read_ledger(grilling)["questions"][-1]["stage"] == "design"
    batch = tmp_path / "qs.json"
    batch.write_text(json.dumps([
        {"dimension": "cache", "title": "缓存热点？", "body": "b", "recommendation": "缓存", "stage": "design"},
        {"dimension": "scope", "title": "范围？", "body": "b", "recommendation": "r"},
    ], ensure_ascii=False), encoding="utf-8")
    assert dd("q-add", "--batch", batch)[0] == 0
    stages = [q["stage"] for q in read_ledger(grilling)["questions"]]
    assert stages == ["requirements", "requirements", "design", "design", "requirements"]
    # --batch 与 --stage 互斥；非法 stage 报错
    assert dd("q-add", "--batch", batch, "--stage", "design")[0] == 2
    batch.write_text(json.dumps([{"dimension": "ops", "title": "t", "body": "b",
                                  "recommendation": "r", "stage": "bogus"}]), encoding="utf-8")
    code, out = dd("q-add", "--batch", batch)
    assert code == 2 and "stage" in out


def test_early_design_stage_question_satisfies_guard(dd, grilling):
    """需求拷问阶段已用 --stage design 问过的设计题，进入 design-doc 时无需 --reason。"""
    assert dd("q-answer", "Q001", "--answer", "最小集")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "异步")[0] == 0
    assert dd("q-add", "--dimension", "technical", "--title", "存储选型？",
              "--body", "b", "--recommendation", "复用现有库", "--stage", "design")[0] == 0
    assert dd("q-answer", "Q003", "--answer", "复用现有库")[0] == 0
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    assert dd("phase", "design-grilling")[0] == 0
    code, out = dd("phase", "design-doc")
    assert code == 0, out


# ---------- 3. 领域术语表只读基线 ----------

def test_detect_context_docs_follows_map_links_inside_repo_only(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src" / "billing").mkdir(parents=True)
    (repo / "src" / "billing" / "CONTEXT.md").write_text("# Billing\n", encoding="utf-8")
    (tmp_path / "secret.md").write_text("x", encoding="utf-8")  # 仓库外真实存在的文件：不得被登记
    (repo / "CONTEXT-MAP.md").write_text(
        "# Map\n\n- [Billing](./src/billing/CONTEXT.md)\n- [越界](../secret.md)\n"
        "- [缺失](./src/none/CONTEXT.md)\n- [网页](https://example.com/a.md)\n", encoding="utf-8")
    assert ddmod.detect_context_docs(repo) == ["CONTEXT-MAP.md", "src/billing/CONTEXT.md"]
    (repo / "CONTEXT.md").write_text("# 单上下文\n", encoding="utf-8")
    assert ddmod.detect_context_docs(repo) == ["CONTEXT-MAP.md", "CONTEXT.md", "src/billing/CONTEXT.md"]


def test_kb_scan_records_context_docs_without_affecting_primary(dd, booted):
    (booted / "CONTEXT.md").write_text("# 术语\n\n**订单**:\n一次下单。\n", encoding="utf-8")
    code, out = dd("kb-scan")
    assert code == 0, out
    led = read_ledger(booted)
    assert led["kb"]["context_docs"] == [{"path": "CONTEXT.md", "source": "auto"}]
    assert led["kb"]["primary"] is None  # 术语表不参与 primary 评选
    assert "领域术语表" in out and "挑刺" in out and "CONTEXT.md" in out


def test_kb_scan_context_manual_registration_survives_rescan(dd, booted):
    (booted / "docs").mkdir(exist_ok=True)
    (booted / "docs" / "glossary.md").write_text("# 术语\n", encoding="utf-8")
    code, out = dd("kb-scan", "--context", "docs/glossary.md")
    assert code == 0, out
    want = [{"path": "docs/glossary.md", "source": "manual"}]
    assert read_ledger(booted)["kb"]["context_docs"] == want
    assert dd("kb-scan")[0] == 0  # 重扫保留手动项
    assert read_ledger(booted)["kb"]["context_docs"] == want
    code, out = dd("status")
    assert code == 0 and "领域术语表" in out and "docs/glossary.md" in out
    code, out = dd("kb-scan", "--context", "nope.md")
    assert code == 2 and "--context" in out


def test_ledger_context_docs_and_stage_are_validated(dd, grilling):
    led = read_ledger(grilling)
    led["kb"]["context_docs"] = [{"source": "auto"}]
    write_ledger(grilling, led)
    code, out = dd("status")
    assert code == 2 and "context_docs" in out
    led["kb"]["context_docs"] = []
    led["questions"][0]["stage"] = "bogus"
    write_ledger(grilling, led)
    code, out = dd("status")
    assert code == 2 and "stage" in out


# ---------- 4. 契约接线（防文档与脚本漂移） ----------

def test_contract_docs_wire_design_grilling_and_domain_modeling():
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for kw in ("design-grilling", "--context", "phase design-doc --reason",
               "动态扩树", "领域建模四动作", "只读不改目标库"):
        assert kw in skill, f"SKILL.md 缺 {kw}"
    cli = (SKILL_ROOT / "references" / "cli.md").read_text(encoding="utf-8")   # 参数速查在 cli.md
    assert "--stage requirements|design" in cli
    m = re.search(r"dd\.py phase <([^>]+)>", cli)
    assert m and m.group(1).split("|") == ddmod.PHASES, "cli.md 阶段枚举与 dd.py PHASES 漂移"
    dims = (SKILL_ROOT / "references" / "question-dimensions.md").read_text(encoding="utf-8")
    for kw in ("设计拷问", "domain-modeling", "对照术语表挑刺", "收紧模糊词",
               "具象场景压测", "代码现实交叉核对", "静态问卷"):
        assert kw in dims, f"question-dimensions.md 缺 {kw}"
    tpl = (SKILL_ROOT / "references" / "doc-templates.md").read_text(encoding="utf-8")
    for kw in ("七类", "不收通用编程概念", "superseded by ADR-NNNN"):
        assert kw in tpl, f"doc-templates.md 缺 {kw}"
