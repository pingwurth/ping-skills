"""2026-12-04 二次评分回修回归（每条对应一处回修，旧引擎上先红后绿）：

- 决策对账 `decision-coverage` / `decision-dangling`：台账里每个已答问题都要在对应文档出现，
  文档里的问题编号必须来自台账；待确认文档缺了就 FAIL，已 confirmed 的只 WARN
- 章节只有模板指引 / 空表不算内容（`section-skeleton`）；骨架的尖括号占位照抄即 FAIL
- 批次 JSON 可读 stdin（`--batch -`）；q-add 批次条目带 id = 修订 open 问题
- reopen analysis 后重新 confirm 自动回到重开前的设计阶段
- 时序图里画了却没登记的中间件参与方（`net-call-unlisted`）在 test_net_call_gate.py；
  模板骨架与完整范例过门禁在 test_templates.py
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import (SKILL_ROOT, enter_design_doc, make_analysis, make_design, read_ledger,
                      write_doc, write_ledger)


def _answer_all(dd):
    assert dd("q-answer", "Q001", "--answer", "最小集")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "异步")[0] == 0


def _rewrite(p: Path, old: str, new: str) -> None:
    p.write_text(p.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def _boot_single(dd, repo, shape="api", feature="mini"):
    assert dd("init", "--feature", feature, "--shape", shape, "--mode", "single")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "scope", "--title", "范围？", "--body", "b",
              "--recommendation", "最小")[0] == 0
    assert dd("q-answer", "Q001", "--answer", "最小")[0] == 0
    assert dd("phase", "design-doc")[0] == 0


# ---------- 1. 决策对账 ----------

def test_decision_coverage_blocks_confirm_until_every_answered_question_is_in_doc(dd, grilling):
    _answer_all(dd)
    write_doc(grilling, make_analysis().replace("| Q002 | 问题 | 决策 | 依据 | — |", ""))  # 决策表漏了 Q002
    code, out = dd("check", "--doc", "analysis")
    assert code == 1 and "[FAIL] decision-coverage" in out and "Q002" in out
    assert dd("confirm", "--doc", "analysis", "--because", "x")[0] == 1
    write_doc(grilling, make_analysis())
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "decision-coverage-ok" in out


def test_decision_coverage_only_warns_on_already_confirmed_doc(dd, grilling):
    _answer_all(dd)
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    assert dd("phase", "design-grilling")[0] == 0
    # 确认之后又补答了一条需求问题：已确认文档改不了（要先 reopen），这里只 WARN
    assert dd("q-add", "--dimension", "edge", "--title", "导出失败要不要通知？", "--body", "b",
              "--recommendation", "站内信", "--stage", "requirements")[0] == 0
    assert dd("q-answer", "Q003", "--answer", "站内信")[0] == 0
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "[WARN] decision-coverage" in out and "Q003" in out


def test_decision_coverage_design_doc_full_and_single(dd, grilling, repo):
    # full：设计阶段的已答问题要进详细设计文档，需求阶段的已答问题不要求
    _answer_all(dd)
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    assert dd("phase", "design-grilling")[0] == 0
    assert dd("q-add", "--dimension", "cache", "--title", "进度要不要缓存？", "--body", "b",
              "--recommendation", "不缓存")[0] == 0
    assert dd("q-answer", "Q003", "--answer", "不缓存")[0] == 0
    assert dd("phase", "design-doc")[0] == 0
    write_doc(grilling, make_design(), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "[FAIL] decision-coverage" in out and "Q003" in out
    write_doc(grilling, make_design(extra="| — | 进度不缓存 | Q003 |"), analysis=False)
    assert dd("check", "--doc", "design")[0] == 0

    # single：只有设计文档，已答的需求问题也要能在里面找到
    _boot_single(dd, repo)
    write_doc(repo, make_design().replace("| — | 范围 | Q001 |", ""), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "[FAIL] decision-coverage" in out and "Q001" in out


def test_fabricated_question_id_in_doc_rejected(dd, grilling):
    _answer_all(dd)
    write_doc(grilling, make_analysis(extra="| Q009 | 没问过的问题 | 替用户做了决定 | 依据 | — |"))
    code, out = dd("check", "--doc", "analysis")
    assert code == 1 and "[FAIL] decision-dangling" in out and "Q009" in out


# ---------- 2. 模板指引不算内容 ----------

def test_section_with_only_template_guidance_is_not_content(dd, repo):
    _boot_single(dd, repo, shape="web")  # ui / cache 章节启用
    guided = make_design().replace(
        "## 缓存设计\n\n内容：缓存设计的实质内容。",
        "## 缓存设计\n\n（缓存什么 / 键规约 / TTL / 失效策略 / 一致性级别；无缓存层则停用本节）\n\n"
        "| 键 | TTL |\n|---|---|").replace(
        "## 非功能性设计\n\n内容：非功能性设计的实质内容。",
        "## 非功能性设计\n\n**容量**：（量级估算：QPS / 行数 / 存储增长）\n\n**性能**：（预算：接口 P99 ≤ x ms）")
    write_doc(repo, guided, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and out.count("[FAIL] section-skeleton") == 2
    assert "缓存设计" in out and "非功能性设计" in out and "section-empty" not in out
    # 补上实质内容就过；或者按提示停用该章节
    write_doc(repo, guided.replace(
        "（缓存什么 / 键规约 / TTL / 失效策略 / 一致性级别；无缓存层则停用本节）",
        "本特性不使用缓存，进度以任务表为准。"), analysis=False)
    assert dd("check", "--doc", "design")[0] == 1  # 非功能性设计仍是指引
    assert dd("manifest", "--disable", "nonfunc", "--reason", "小工具，无非功能要求")[0] == 0
    assert dd("check", "--doc", "design")[0] == 0


def test_skeleton_angle_bracket_placeholders_flagged(dd, repo):
    _boot_single(dd, repo)
    write_doc(repo, make_design().replace("# 特性 详细设计", "# <特性名> 详细设计"), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "[FAIL] placeholder" in out and "<特性名>" in out
    write_doc(repo, make_design().replace(
        "## 核心逻辑说明", "## 核心逻辑说明\n\n### <子域 1：如 创建导出任务主流程>"), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "<子域 N" in out


# ---------- 3. 批次读 stdin；带 id 的条目修订 open 问题 ----------

def test_batch_accepts_stdin_so_shell_never_expands_text(dd, grilling):
    code, out = dd("q-add", "--batch", "-", input=json.dumps(
        [{"dimension": "cache", "title": "进度要不要缓存？", "body": "含 `反引号` 与 $美元",
          "recommendation": "不缓存"}], ensure_ascii=False))
    assert code == 0 and "Q003" in out, out
    assert read_ledger(grilling)["questions"][2]["body"] == "含 `反引号` 与 $美元"
    assert dd("q-answer", "--batch", "-", input='[{"id": "Q003", "answer": "不缓存"}]')[0] == 0
    assert read_ledger(grilling)["questions"][2]["answer"] == "不缓存"
    assert dd("q-add", "--batch", "-", input="{bad")[0] == 2      # 不是合法 JSON
    assert dd("q-answer", "--batch", "-", input="{}")[0] == 2     # 不是数组
    assert dd("q-add", "--batch", "-", input="[]")[0] == 2        # 空数组
    # 人在终端手敲 `--batch -` 不该挂住等输入
    pty = pytest.importorskip("pty")
    import os
    import subprocess
    import sys

    from conftest import DD
    master, slave = pty.openpty()
    try:
        p = subprocess.run([sys.executable, str(DD), "q-add", "--batch", "-"], cwd=str(grilling),
                           stdin=slave, capture_output=True, text=True, timeout=10)
    finally:
        os.close(master)
        os.close(slave)
    assert p.returncode == 2 and "终端" in p.stdout and "heredoc" in p.stdout


def test_revise_open_question_through_batch_id(dd, grilling):
    code, out = dd("q-add", "--batch", "-", input=json.dumps(
        [{"id": "Q001", "title": "范围边界？", "body": "本期做 `导出` 与 $下载", "recommendation": "最小集"}],
        ensure_ascii=False))
    assert code == 0 and "修订：Q001" in out, out
    led = read_ledger(grilling)
    assert [q["id"] for q in led["questions"]] == ["Q001", "Q002"]  # 编号、状态都不变
    assert led["questions"][0]["status"] == "open" and led["questions"][0]["body"] == "本期做 `导出` 与 $下载"
    assert any(h["event"] == "q-edit" for h in led["history"])
    # 已答的、不存在的 id 不能修订；必填字段写空同样被拦
    assert dd("q-answer", "Q002", "--answer", "y")[0] == 0
    assert dd("q-add", "--batch", "-", input='[{"id": "Q002", "title": "x"}]')[0] == 2
    assert dd("q-add", "--batch", "-", input='[{"id": "Q999", "title": "x"}]')[0] == 2
    assert dd("q-add", "--batch", "-", input='[{"id": "Q001", "title": ""}]')[0] == 2
    assert dd("q-add", "--batch", "-", input='[{"id": "Q001", "depends_on": 5}]')[0] == 2
    assert dd("q-add", "--batch", "-", input='["Q001"]')[0] == 2
    # 修订能把依赖改成交互引用：成环被拦，台账一个字不动
    assert dd("q-add", "--dimension", "edge", "--title", "越权？", "--body", "b", "--recommendation", "拦")[0] == 0
    before = read_ledger(grilling)["questions"]
    code, out = dd("q-add", "--batch", "-", input=json.dumps(
        [{"id": "Q001", "depends_on": ["Q003"]}, {"id": "Q003", "depends_on": ["Q001"]}]))
    assert code == 2 and "成环" in out
    assert read_ledger(grilling)["questions"] == before
    # 只修订、没新增时不留空的 q-add 历史
    assert dd("q-add", "--batch", "-", input='[{"id": "Q003", "dimension": "security"}]')[0] == 2  # 维度枚举外


# ---------- 4. reopen analysis 后重新 confirm 回到重开前的设计阶段 ----------

def test_reopened_analysis_confirm_returns_to_previous_design_phase(dd, dd_json, grilling):
    _answer_all(dd)
    p = write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    # 从 design-grilling 重开：答掉延期问题后同步标注只需 reopen → 改 → confirm
    assert dd("phase", "design-grilling")[0] == 0
    env = dd_json("reopen", "--doc", "analysis", "--reason", "答掉延期问题后同步标注")
    assert env["exit"] == 0 and env["phase"] == "grilling"
    _rewrite(p, "内容：背景与目标的实质内容。", "同步后的目标。")
    env = dd_json("confirm", "--doc", "analysis", "--because", "二审")  # confirm 自带门禁，不必先 check
    assert env["exit"] == 0 and env["phase"] == "design-grilling"   # 重新 confirm 后回到重开前的阶段

    # 从 design-doc 重开：回到 design-doc
    assert dd("phase", "design-doc", "--reason", "无新增设计问题")[0] == 0
    assert dd("reopen", "--doc", "analysis", "--reason", "再改一次")[0] == 0
    assert dd("confirm", "--doc", "analysis", "--because", "三审")[0] == 0
    assert read_ledger(grilling)["phase"] == "design-doc"
    # 还有延期问题时不能直接回 design-doc（那里要求零 deferred）→ 回 design-grilling
    assert dd("q-add", "--dimension", "edge", "--title", "失败要不要重试？", "--body", "b",
              "--recommendation", "重试 3 次")[0] == 0
    assert dd("q-answer", "Q003", "--defer", "--reason", "稍后定")[0] == 0
    assert dd("reopen", "--doc", "analysis", "--reason", "x")[0] == 0
    _rewrite(p, "## 术语表", "- [延期:Q003] 稍后定\n\n## 术语表")
    assert dd("confirm", "--doc", "analysis", "--because", "y")[0] == 0
    assert read_ledger(grilling)["phase"] == "design-grilling"


def test_reopen_analysis_from_done_returns_to_design_doc(dd, grilling):
    _answer_all(dd)
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    enter_design_doc(dd)
    write_doc(grilling, make_design(), analysis=False)
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    assert dd("finish")[0] == 0
    assert dd("reopen", "--doc", "analysis", "--reason", "评审打回")[0] == 0
    assert dd("confirm", "--doc", "analysis", "--because", "二审")[0] == 0
    led = read_ledger(grilling)
    assert led["phase"] == "design-doc" and led["docs"]["design"]["status"] == "draft"
    # 字段坏了走结构非法
    led["reopen_return"] = "bogus"
    write_ledger(grilling, led)
    code, out = dd("status")
    assert code == 2 and "reopen_return 非法" in out


# ---------- 5. 契约接线 ----------

def test_docs_wire_second_round_gates_and_example():
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for kw in ("decision-coverage", "net-call-unlisted", "section-skeleton", "--batch -",
               "references/example.md", "自动回到", "门禁码速查", "question-dimensions.md"):
        assert kw in skill, f"SKILL.md 缺 {kw}"
    assert "net-call-unlisted" in (SKILL_ROOT / "references" / "mermaid-uml.md").read_text(encoding="utf-8")


def test_gate_output_labels_each_line_with_its_doc_when_both_are_checked(dd, grilling):
    """两份文档一起检时每行带 [analysis] / [design] 前缀；只检一份时不加（真跑一遍时反馈分不清哪条是哪份的）。"""
    _answer_all(dd)
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "[analysis]" not in out
    enter_design_doc(dd)
    write_doc(grilling, make_design(), analysis=False)
    code, out = dd("check", "--doc", "all")
    assert code == 0, out
    assert out.count("[analysis] ") >= 7 and out.count("[design] ") >= 7
    assert out.count("[analysis] ") + out.count("[design] ") == out.count("[PASS]")  # 台账级 ADR 对账那行不带前缀
