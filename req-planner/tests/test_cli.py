"""rq.py 端到端生命周期测试（init / impact / review / check / confirm / drift / reopen / status）。"""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from fixtures import PLAN_DRAFT, setup_repo
from rq.cli import run_argv
from rq import ledger as ledger_mod

OUT_REL = Path("ws") / "docs" / "agentspace" / "req-planner"


@pytest.fixture(autouse=True)
def _isolate_cwd_and_env(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("RQ_OUTPUT_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


def _out(tmp: Path) -> Path:
    return tmp / OUT_REL


def _run(capsys, tmp: Path, argv: list[str]) -> tuple[int, str]:
    code = run_argv(["-o", str(_out(tmp))] + argv)
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert lines and lines[-1].startswith("next_step: "), f"末行必须为 next_step:\n{out}"
    return code, out


def _fill_review(tmp: Path, repo: Path) -> None:
    """把评审脚手架里全部待澄清结论填成有结论。"""
    state = json.loads((_out(tmp) / "features" / "order-export.json").read_text(encoding="utf-8"))
    p = Path(state["review_doc"])
    p = p if p.is_absolute() else repo / p
    text = p.read_text(encoding="utf-8")
    text = text.replace("待澄清", "已确认：按运营现有对账口径执行")
    p.write_text(text, encoding="utf-8")


def _write_plan(tmp: Path, repo: Path, text: str = PLAN_DRAFT) -> Path:
    state = json.loads((_out(tmp) / "features" / "order-export.json").read_text(encoding="utf-8"))
    p = Path(state["plan_doc"])
    p = p if p.is_absolute() else repo / p
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _init_and_impact(capsys, tmp: Path) -> Path:
    repo = setup_repo(tmp)
    code, _ = _run(capsys, tmp, ["init", "--repo", str(repo), "--feature", "order-export", "--prd", "docs/prd/order-export.md"])
    assert code == 1
    code, out = _run(capsys, tmp, ["impact", "--repo", str(repo)])
    assert code == 1
    assert "命中功能 1 个" in out and "命中模块 2 个" in out, out
    return repo


def test_full_lifecycle(capsys, tmp_path: Path):
    repo = _init_and_impact(capsys, tmp_path)

    # 未闭环的评审不能提交
    code, out = _run(capsys, tmp_path, ["review", "--submit", "--summary", "初步澄清了主要口径", "--repo", str(repo)])
    assert code == 1 and "FAIL" in out

    _fill_review(tmp_path, repo)
    code, _ = _run(capsys, tmp_path, ["review", "--submit", "--summary", "全部问题已与运营确认口径", "--repo", str(repo)])
    assert code == 1

    # 计划未写出：strict check FAIL
    code, out = _run(capsys, tmp_path, ["check", "--strict", "--repo", str(repo)])
    assert code == 1 and "plan-missing" in out

    plan = _write_plan(tmp_path, repo)
    code, out = _run(capsys, tmp_path, ["check", "--repo", str(repo)])
    assert code == 0, out

    code, out = _run(capsys, tmp_path, ["confirm", "--because", "用户确认按此拆解推进", "--repo", str(repo)])
    assert code == 0 and "Confirmed" in out
    assert "状态: Confirmed" in plan.read_text(encoding="utf-8")

    # 确认后被改动 → confirmed-drift
    plan.write_text(plan.read_text(encoding="utf-8").replace("导出任务编排", "导出任务编排（改）"), encoding="utf-8")
    code, out = _run(capsys, tmp_path, ["check", "--repo", str(repo)])
    assert code == 1 and "confirmed-drift" in out

    # reopen 回 Draft
    code, _ = _run(capsys, tmp_path, ["reopen", "--reason", "范围调整需重拆", "--repo", str(repo)])
    assert code == 1
    assert "状态: Draft" in plan.read_text(encoding="utf-8")
    code, out = _run(capsys, tmp_path, ["status", "--repo", str(repo)])
    assert code == 1 and "阶段: split" in out


def test_init_requires_feature(capsys, tmp_path: Path):
    repo = setup_repo(tmp_path)
    code, out = _run(capsys, tmp_path, ["init", "--repo", str(repo), "--prd", "docs/prd/order-export.md"])
    assert code == 2 and "--feature" in out


def test_init_missing_prd(capsys, tmp_path: Path):
    repo = setup_repo(tmp_path)
    code, out = _run(capsys, tmp_path, ["init", "--repo", str(repo), "--feature", "x", "--prd", "docs/prd/nope.md"])
    assert code == 2 and "不存在" in out


def test_prd_changed_rerun_impact_refreshes(capsys, tmp_path: Path):
    repo = _init_and_impact(capsys, tmp_path)
    (repo / "docs" / "prd" / "order-export.md").write_text(
        (repo / "docs" / "prd" / "order-export.md").read_text(encoding="utf-8") + "\nR03 支持按仓庘认维度导出。\n",
        encoding="utf-8",
    )
    code, out = _run(capsys, tmp_path, ["impact", "--repo", str(repo)])
    assert code == 1 and "有改动" in out


def test_no_kb_still_produces_questions(capsys, tmp_path: Path):
    repo = setup_repo(tmp_path, with_kb=False)
    code, _ = _run(capsys, tmp_path, ["init", "--repo", str(repo), "--feature", "order-export", "--prd", "docs/prd/order-export.md"])
    code, out = _run(capsys, tmp_path, ["impact", "--repo", str(repo)])
    assert code == 1 and "未读取到" in out
    state = json.loads((_out(tmp_path) / "features" / "order-export.json").read_text(encoding="utf-8"))
    assert state["impact"]["questions"], "无知识库时仍须产出 PRD 缺口强制问题"


def test_output_dir_env_override(capsys, tmp_path: Path, monkeypatch):
    repo = setup_repo(tmp_path)
    alt = tmp_path / "alt-out"
    monkeypatch.setenv("RQ_OUTPUT_DIR", str(alt))
    prev = ledger_mod._ACTIVE_OUT_DIR
    ledger_mod._ACTIVE_OUT_DIR = None
    try:
        code = run_argv(["init", "--repo", str(repo), "--feature", "order-export", "--prd", "docs/prd/order-export.md"])
        capsys.readouterr()
        assert code == 1
        assert (alt / "features" / "order-export.json").is_file()
    finally:
        ledger_mod._ACTIVE_OUT_DIR = prev
