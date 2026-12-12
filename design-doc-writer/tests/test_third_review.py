"""2026-12-04 四轮优化（评分 9.1 后的「具体优化方案」全部落地）回归：

- 拷问纪律每轮提醒：frontier 输出带一行纪律，不靠 LLM 记得去读 references
- q-add / q-answer 在拷问阶段自带 frontier，省掉单独的 dd.py frontier
- 全局 `--json`：退出码、门禁项、frontier、阶段、next_step 都是结构化字段
- 内容一致性门禁：TDD 用例的对应章节必须存在、术语表 Avoid 别名不得复活（FAIL）；
  状态图 ↔ 码值表、表定义 ↔ erDiagram、决策文本 ↔ 台账答案（WARN）
"""
from __future__ import annotations

import json

from conftest import make_analysis, make_design, write_doc


def test_frontier_prints_discipline_reminder_every_round(dd, grilling):
    code, out = dd("frontier")
    assert code == 1 and "纪律：" in out and "depends_on" in out and "question-dimensions.md" in out
    # 没有 frontier 时不再提醒
    assert dd("q-answer", "Q001", "--answer", "a")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "b")[0] == 0
    code, out = dd("frontier")
    assert code == 0 and "纪律：" not in out


def test_q_add_and_q_answer_carry_frontier(dd, dd_json, grilling):
    """grilling 夹具：Q001 无依赖、Q002 依赖 Q001。拷问循环里不再需要单独的 dd.py frontier。"""
    code, out = dd("q-add", "--dimension", "edge", "--title", "越权？", "--body", "b", "--recommendation", "拦")
    assert code == 0 and "frontier（2）：Q001、Q003" in out and "被阻塞：Q002（等 Q001）" in out
    assert "frontier 现有 2 题" in out.splitlines()[-1]
    code, out = dd("q-answer", "Q001", "--answer", "最小集")
    assert code == 0 and "frontier（2）：Q003、Q002" in out
    assert out.splitlines()[-1].startswith("next_step: 把 2 题按 grilling 格式提问")
    env = dd_json("q-answer", "--batch", "-", input='[{"id": "Q002", "answer": "y"}, {"id": "Q003", "answer": "z"}]')
    assert env["exit"] == 0 and env["frontier"] == [] and env["blocked"] == []
    assert "dd.py phase analysis-doc" in env["next_step"]
    # 不在拷问阶段（analysis-doc）时保持原样，不附带 frontier
    assert dd("phase", "analysis-doc")[0] == 0
    dd("q-add", "--dimension", "edge", "--title", "补问？", "--body", "b", "--recommendation", "r")
    assert dd("phase", "grilling")[0] == 0
    env = dd_json("q-answer", "Q004", "--defer", "--reason", "稍后")
    assert env["exit"] == 0 and env["frontier"] == [] and "[延期:Qxxx]" not in env["next_step"]
    # ADR 分配的提醒仍在最前
    assert dd("q-add", "--dimension", "edge", "--title", "ADR 题？", "--body", "b", "--recommendation", "r")[0] == 0
    code, out = dd("q-answer", "Q005", "--answer", "a", "--adr", "--adr-slug", "x")
    assert code == 0 and out.splitlines()[-1].startswith("next_step: 立即按 references/doc-templates.md")


# ---------- --json：机器可读出口 ----------

def test_json_envelope_carries_items_phase_and_frontier(dd_json, grilling):
    env = dd_json("check", "--doc", "analysis")          # 文档缺失：门禁 FAIL
    assert env["exit"] == 1 and set(env) >= {"cmd", "exit", "next_step", "human", "feature", "phase",
                                              "mode", "docs", "questions", "items"}
    assert env["phase"] == "grilling" and env["docs"] == {"analysis": "draft", "design": "draft"}
    codes = {(i["level"], i["code"], i["doc"]) for i in env["items"]}
    assert ("FAIL", "doc-missing", "analysis") in codes and ("FAIL", "open-questions", "analysis") in codes
    assert all(set(i) == {"level", "code", "doc", "msg", "hint"} for i in env["items"])
    assert "== check（analysis） ==" in env["human"]      # 人类可读原文不丢
    env = dd_json("frontier")
    assert env["exit"] == 1 and [q["id"] for q in env["frontier"]] == ["Q001"]
    assert env["blocked"] == [{"id": "Q002", "waiting": ["Q001"]}]
    env = dd_json("q-answer", "--batch", "-", input='[{"id": "Q001", "answer": "a"}]')
    assert env["exit"] == 0 and [q["id"] for q in env["frontier"]] == ["Q002"] and "items" not in env
    assert env["questions"]["open"] == 1


def test_json_envelope_on_errors_and_argparse_exception(dd_json, booted):
    env = dd_json("phase", "done")                       # DDError：结构化地报出来
    assert env["exit"] == 2 and "非法阶段转移" in env["human"] and env["next_step"].startswith("合法边")
    env = dd_json("status", "--feature", "../evil")      # 参数校验失败同样走信封
    assert env["exit"] == 2 and "feature" not in env     # 台账读不了：快照只给能给的
    import subprocess
    import sys

    from conftest import DD
    p = subprocess.run([sys.executable, str(DD), "status", "--json", "--nope"],
                       cwd=str(booted), capture_output=True, text=True)
    assert p.returncode == 2 and p.stdout == "" and "usage" in p.stderr   # 记录在案的例外：argparse 错误不走信封


PROSE_GUIDANCE = ("请用户审阅", "已回到", "自动回到", "门禁全过", "保持 draft", "frontier 已清零")


def test_tests_do_not_assert_on_guidance_prose():
    """指引语句会随措辞调整而变：测试只断言结构化字段与门禁码，不对指引文案做正向子串匹配。"""
    import re
    from pathlib import Path

    from conftest import SKILL_ROOT
    offenders = []
    arrow = "\u21b3"
    for f in sorted((SKILL_ROOT / "tests").glob("test_*.py")):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if arrow in line and "assert" in line:      # 断言门禁项的修复指引文案
                offenders.append(f"{f.name}:{n}")
            for m in re.finditer(r'"([^"]+)" in (\w+)', line):   # 正向匹配指引语句（not in 不算）
                if m.group(1) in PROSE_GUIDANCE:
                    offenders.append(f"{f.name}:{n}")
    assert not offenders, offenders


# ---------- 内容一致性门禁 ----------

def _boot_single(dd, repo):
    assert dd("init", "--feature", "mini", "--mode", "single")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "scope", "--title", "范围？", "--body", "b", "--recommendation", "最小")[0] == 0
    assert dd("q-answer", "Q001", "--answer", "最小")[0] == 0
    assert dd("phase", "design-doc")[0] == 0


def _codes(env, level=None):
    return [i["code"] for i in env["items"] if level is None or i["level"] == level]


def test_tc_case_must_point_at_a_real_section(dd, dd_json, repo):
    _boot_single(dd, repo)
    tc = "## TDD 测试用例\n\n| 用例ID | 场景 | 对应设计章节 |\n|---|---|---|\n| TC-001 | 正常 | 接口设计 |\n| TC-002 | 越权 | 非功能性设计、不存在的章节 |"
    write_doc(repo, make_design().replace("## TDD 测试用例\n\n内容：TDD 测试用例的实质内容。", tc),
              analysis=False)
    env = dd_json("check", "--doc", "design")
    assert env["exit"] == 1 and "tc-section-dangling" in _codes(env, "FAIL")
    assert any("不存在的章节" in i["msg"] for i in env["items"])
    ok = tc.replace("非功能性设计、不存在的章节", "非功能性设计").replace("接口设计", "核心逻辑说明（阈值判定）")
    write_doc(repo, make_design().replace("## TDD 测试用例\n\n内容：TDD 测试用例的实质内容。", ok), analysis=False)
    env = dd_json("check", "--doc", "design")
    assert env["exit"] == 0 and "tc-section-dangling" not in _codes(env)   # 标题后带括号补注也算指到了


def test_avoid_alias_coming_back_only_warns(dd, dd_json, grilling):
    for q in ("Q001", "Q002"):
        assert dd("q-answer", q, "--answer", "x")[0] == 0
    glossary = "## 术语表\n\n**导出任务**:\n一次异步导出的生命周期。\n_Avoid_: 导出流水"
    bad = make_analysis().replace("## 术语表\n\n内容：术语表的实质内容。", glossary).replace(
        "内容：背景与目标的实质内容。", "导出流水不应再出现。")   # 别名在术语表之外的章节复活
    write_doc(grilling, bad)
    env = dd_json("check", "--doc", "analysis")
    # 只 WARN 不拦：中文没有词边界，别名是常用词时（「价格」之于「价格同步」）拦了就是误伤
    assert env["exit"] == 0 and "glossary-avoid" in _codes(env, "WARN")
    write_doc(grilling, bad.replace("导出流水不应再出现。", "导出任务不再走人工。"))   # 正文改回规范词
    assert dd_json("check", "--doc", "analysis")["exit"] == 0
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    # 详细设计沿用需求分析的术语表：别名在详细设计里复活只 WARN（术语表不是它自己写的）
    assert dd("phase", "design-grilling")[0] == 0
    assert dd("phase", "design-doc", "--reason", "无新增")[0] == 0
    write_doc(grilling, make_design(extra="这里又写成了导出流水。"), analysis=False)
    env = dd_json("check", "--doc", "all")
    assert env["exit"] == 0 and "glossary-avoid" in _codes(env, "WARN")
    assert any(i["doc"] == "design" and i["code"] == "glossary-avoid" for i in env["items"])


def test_heuristic_warns_state_er_and_decision_fidelity(dd, dd_json, repo):
    _boot_single(dd, repo)
    doc = make_design(extra=(
        "```mermaid\nstateDiagram-v2\n    [*] --> PENDING\n    PENDING --> DONE\n```\n\n"
        "| 码值 | 枚举名 | 含义 |\n|---|---|---|\n| 0 | PENDING | 待处理 |\n\n"
        "```mermaid\nerDiagram\n    T_EXPORT_TASK ||--o{ T_ORDER : 导出\n```"
    )).replace("## 数据库设计\n\n内容：数据库设计的实质内容。",               # 两张表，图里只有一张
               "## 数据库设计\n\n**t_export_task**\n\n**t_export_audit**").replace(
        "| — | 范围 | Q001 |", "| — | 走方案 A | Q001 |")
    # 把 Q001 的答案改成与文档行对不上的措辞（推荐是「最小」，用户答的是另一回事）
    assert dd("q-answer", "Q001", "--answer", "独立部署两个服务并各自建表")[0] == 0
    write_doc(repo, doc, analysis=False)
    env = dd_json("check", "--doc", "design")
    warns = {i["code"]: i["msg"] for i in env["items"] if i["level"] == "WARN"}
    assert env["exit"] == 0, env["human"]
    assert set(warns) == {"state-code-mismatch", "er-table-missing", "decision-fidelity"}, warns
    assert "DONE" in warns["state-code-mismatch"]
    assert "t_export_audit" in warns["er-table-missing"] and "t_export_task" not in warns["er-table-missing"]
    assert "Q001" in warns["decision-fidelity"]
    # 「按推荐」这类没有自己措辞的答案不比
    assert dd("q-answer", "Q001", "--answer", "按推荐")[0] == 0
    assert "decision-fidelity" not in _codes(dd_json("check", "--doc", "design"), "WARN")


def test_log_records_exit_code_and_gate_codes_per_command(dd, grilling):
    """dd.log 是追加写的：每次调用的退出码与当次门禁的 FAIL / WARN 码都留痕，评估脚本靠它复盘。"""
    code, out = dd("check", "--doc", "analysis")
    assert code == 1
    log = (grilling / "docs" / "agentspace" / "design-doc-writer" / "dd.log").read_text(encoding="utf-8")
    line = [l for l in log.splitlines() if "[exit] 1" in l][-1]
    assert "'doc-missing'" in line and "'open-questions'" in line and "next=按上述 FAIL" in line
