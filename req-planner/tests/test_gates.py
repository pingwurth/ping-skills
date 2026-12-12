"""gates.py 单元测试：SF 模式、依赖 DAG、绝对人天、覆盖 WARN、强制问题闭环。"""
from __future__ import annotations

from pathlib import Path

from fixtures import PLAN_DRAFT, setup_repo
from rq.common import body_sha256
from rq.gates import run_gates
from rq.parser import parse_plan_doc


def _ledger(tmp_path: Path, hit_modules: list[str] | None = None, questions: list[dict] | None = None) -> dict:
    setup_repo(tmp_path)
    return {
        "feature": "order-export",
        "phase": "split",
        "impact": {
            "feature_hit_modules": hit_modules if hit_modules is not None else ["backend/order", "backend/file"],
            "questions": questions if questions is not None else [{"id": "Q-A01", "text": "异常流？"}],
        },
        "reviews": {"at": "x", "summary": "done", "doc_sha256": "x"},
        "confirmed": None,
    }


def _review_doc(*, unresolved: bool = False, drop_forced: bool = False) -> str:
    rows = []
    if not drop_forced:
        rows.append("| Q-A01 | PRD 未检出异常流相关表述 | 已确认：按现有补偿口径 | PRD 评审会 |")
    rows.append("| Q-B01 | 导出文件格式用 xlsx 还是 csv？ | 已确认：xlsx | 运营答复 |")
    if unresolved:
        rows.append("| Q-B02 | 大数据量是否分片？ | 待澄清 | - |")
    return "# 评审\n状态: Draft\n\n## 问题清单\n\n| 编号 | 问题 | 结论 | 依据 |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"


def _codes(items) -> list[str]:
    return [i.code for i in items if i.level == "FAIL"]


def test_clean_plan_and_review_pass(tmp_path: Path):
    items, plan = run_gates(_review_doc(), PLAN_DRAFT, _ledger(tmp_path))
    assert _codes(items) == []
    assert [s.sf_id for s in plan.sfs] == ["SF-01", "SF-02"]
    assert plan.excluded == ["frontend/web"]


def test_unresolved_or_missing_forced_question(tmp_path: Path):
    items, _ = run_gates(_review_doc(unresolved=True), PLAN_DRAFT, _ledger(tmp_path))
    assert "review-questions" in _codes(items)
    items, _ = run_gates(_review_doc(drop_forced=True), PLAN_DRAFT, _ledger(tmp_path))
    assert "review-questions" in _codes(items)


def test_dep_cycle_and_unknown_dep(tmp_path: Path):
    bad = PLAN_DRAFT.replace("### SF-01: 导出任务编排\n- 范围: backend/order\n- 依赖: 无",
                             "### SF-01: 导出任务编排\n- 范围: backend/order\n- 依赖: SF-02")
    items, _ = run_gates(_review_doc(), bad, _ledger(tmp_path))
    assert "sf-deps-dag" in _codes(items)
    unk = PLAN_DRAFT.replace("- 依赖: SF-01", "- 依赖: SF-09")
    items, _ = run_gates(_review_doc(), unk, _ledger(tmp_path))
    assert "sf-deps-dag" in _codes(items)


def test_absolute_effort_rejected(tmp_path: Path):
    bad = PLAN_DRAFT.replace("## 不涉及范围", "## 估时说明\n\n本拆解预计 12 人天。\n\n## 不涉及范围")
    items, _ = run_gates(_review_doc(), bad, _ledger(tmp_path))
    assert "no-abs-effort" in _codes(items)


def test_grade_and_schema(tmp_path: Path):
    bad = PLAN_DRAFT.replace("- 风险: 高", "- 风险: P0")
    items, _ = run_gates(_review_doc(), bad, _ledger(tmp_path))
    assert "sf-grade" in _codes(items)
    bad2 = PLAN_DRAFT.replace("- 复杂度: 中", "")
    items, _ = run_gates(_review_doc(), bad2, _ledger(tmp_path))
    assert "sf-schema" in _codes(items)


def test_short_acceptance_rejected(tmp_path: Path):
    bad = PLAN_DRAFT.replace(
        "- 验收口径: 对接 repo-b FileService 上传成功，失败自动重试一次并可人工触发补传。",
        "- 验收口径: 能用")
    items, _ = run_gates(_review_doc(), bad, _ledger(tmp_path))
    assert "sf-acceptance" in _codes(items)


def test_scope_coverage_warn_only(tmp_path: Path):
    # 命中模块未被覆盖且未排除 → WARN 不是 FAIL
    items, _ = run_gates(_review_doc(), PLAN_DRAFT, _ledger(tmp_path, hit_modules=["backend/order", "backend/other"]))
    warns = [i.code for i in items if i.level == "WARN"]
    assert "scope-coverage" in warns and "scope-coverage" not in _codes(items)
    # 排除后不再 WARN
    plan2 = PLAN_DRAFT.replace("- frontend/web: 本次不改前端入口，按钮复用存量组件",
                               "- frontend/web: 本次不改前端入口，按钮复用存量组件\n- backend/other: 仅读不写，无需改动")
    items, _ = run_gates(_review_doc(), plan2, _ledger(tmp_path, hit_modules=["backend/order", "backend/other"]))
    assert "scope-coverage" not in [i.code for i in items]


def test_missing_impact_link(tmp_path: Path):
    bad = PLAN_DRAFT.replace("见 impact/order-export.md 与 review/order-export.md", "见评审结论。")
    items, _ = run_gates(_review_doc(), bad, _ledger(tmp_path))
    assert "plan-sections" in _codes(items)


def test_confirmed_drift(tmp_path: Path):
    led = _ledger(tmp_path)
    led["confirmed"] = {"at": "x", "because": "y", "sha256": "z", "body_sha256": body_sha256(PLAN_DRAFT)}
    items, _ = run_gates(_review_doc(), PLAN_DRAFT, led)
    assert "confirmed-drift" not in _codes(items)
    led["confirmed"]["body_sha256"] = "0" * 64
    items, _ = run_gates(_review_doc(), PLAN_DRAFT, led)
    assert "confirmed-drift" in _codes(items)


def test_fence_unclosed_and_status_missing(tmp_path: Path):
    bad = PLAN_DRAFT + "\n```python\nprint(1)\n"
    items, _ = run_gates(_review_doc(), bad, _ledger(tmp_path))
    assert "fence-unclosed" in _codes(items)
    bad2 = PLAN_DRAFT.replace("状态: Draft\n", "")
    items, _ = run_gates(_review_doc(), bad2, _ledger(tmp_path))
    assert "header-status" in _codes(items)
