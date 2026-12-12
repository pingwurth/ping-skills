"""12 项确定性门禁与分级放行规则单元测试。"""
from __future__ import annotations

from pathlib import Path

from bd.gates import evaluate_approval_risk, run_gates
from bd.git_guard import capture_baseline


def _valid_rca(ev: str = "evidence/demo/repro-01.log", loc: str = "src/calc.py:2", files: str = "`src/calc.py`") -> str:
    return (
        "# demo 故障排查与根因分析\n\n"
        "## 故障现象与复现证据\n"
        "- 现象描述: 除数为 0 时抛出 ZeroDivisionError\n"
        f"- 复现证据: `{ev}`\n\n"
        "## 候选根因排查\n"
        "| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |\n"
        "|---|---|---|---|\n"
        "| C1 | 入参类型错误 | 若成立则报 TypeError | 排除：异常为 ZeroDivisionError |\n"
        "| C2 | 未校验除数为 0 | 若成立则 b=0 直接触发除零 | 证实：src/calc.py:2 直接执行 a / b |\n\n"
        "## 确认根因\n"
        f"- 源码定位: `{loc}`\n"
        "- 因果链: divide 未拦截 b == 0 分支导致除零异常。\n\n"
        "## 最小修复方案\n"
        f"- 允许修改文件: {files}\n"
        "- 修复思路: b == 0 时返回 0。\n"
        "- 回归验证计划: 重跑 test_divide_zero 转绿。\n"
    )


def _base_state(repo: Path, mode: str = "cmd") -> dict:
    return {
        "case": "demo",
        "phase": "rca",
        "rca_doc": "rca/demo.md",
        "baseline": capture_baseline(repo),
        "repro": {
            "status": "recorded",
            "mode": mode,
            "evidence_files": ["evidence/demo/repro-01.log"],
            "repro_tests": [],
        },
        "allowed_files": [],
        "verification": None,
    }


def _codes(items) -> set[str]:
    return {g.code for g in items if g.level == "FAIL"}


def test_valid_rca_passes_and_low_risk_auto_approves(git_repo: Path):
    state = _base_state(git_repo)
    items, _, _, allowed = run_gates(git_repo, state, _valid_rca(), stage="rca")
    assert items == []
    assert allowed == ["src/calc.py"]

    need, reasons = evaluate_approval_risk(state, allowed)
    assert not need
    assert reasons == []


def test_risk_escalation_rules(git_repo: Path):
    state = _base_state(git_repo)
    # 超过 3 个文件
    need, reasons = evaluate_approval_risk(state, ["a.py", "b.py", "c.py", "d.py"])
    assert need and any("超过自动放行阈值" in r for r in reasons)

    # 高危配置路径
    need2, reasons2 = evaluate_approval_risk(state, ["application.yml"])
    assert need2 and any("高危" in r for r in reasons2)

    # 无本地复现降级模式
    state_deg = _base_state(git_repo, mode="unreproducible")
    need3, reasons3 = evaluate_approval_risk(state_deg, ["src/calc.py"])
    assert need3 and any("降级" in r for r in reasons3)


def test_rca_gate_failures(git_repo: Path):
    state = _base_state(git_repo)

    # 1. 未闭合围栏 + 禁用词 + 缺复现
    state_no_repro = dict(state, repro=None)
    bad_txt = _valid_rca() + f"\n```python\n# {chr(0x5047) + chr(0x8BBE)} 这里没闭合\n"
    codes = _codes(run_gates(git_repo, state_no_repro, bad_txt, stage="rca")[0])
    assert {"fence-unclosed", "banned-word", "repro-missing"} <= codes

    # 2. 行号越界与不存在的文件
    codes_loc = _codes(run_gates(git_repo, state, _valid_rca(loc="src/calc.py:999"), stage="rca")[0])
    assert "rca-location" in codes_loc
    codes_missing = _codes(run_gates(git_repo, state, _valid_rca(loc="src/nope.py:1"), stage="rca")[0])
    assert "rca-location" in codes_missing

    # 3. 候选只有 1 条 / 未引用证据 / 路径越出仓库
    short_rca = (
        "# demo\n## 故障现象与复现证据\n- 无引用\n"
        "## 候选根因排查\n| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |\n|---|---|---|---|\n"
        "| C1 | 唯一候选 | 若成立则挂 | 证实 |\n"
        "## 确认根因\n- 源码定位: `src/calc.py:1`\n"
        "## 最小修复方案\n- 允许修改文件: `../outside.py`\n"
    )
    codes_short = _codes(run_gates(git_repo, state, short_rca, stage="rca")[0])
    assert {"rca-sections", "rca-candidates", "rca-scope"} <= codes_short


def test_premature_edit_and_scope_creep_and_verify_stale(git_repo: Path):
    state = _base_state(git_repo)
    # 定位前偷改生产代码
    (git_repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0\n", encoding="utf-8")
    codes = _codes(run_gates(git_repo, state, _valid_rca(), stage="rca")[0])
    assert "premature-edit" in codes

    # 进入 fix 后越界修改未在白名单的 helper.py
    state["phase"] = "fix"
    state["allowed_files"] = ["src/calc.py"]
    (git_repo / "src" / "helper.py").write_text("def fmt(x):\n    return x\n", encoding="utf-8")
    codes_ver = _codes(run_gates(git_repo, state, _valid_rca(), stage="verify")[0])
    assert "scope-creep" in codes_ver

    # 跳过 verify 直接 finish
    codes_fin = _codes(run_gates(git_repo, state, _valid_rca(), stage="finish", strict=True)[0])
    assert "verify-stale" in codes_fin
