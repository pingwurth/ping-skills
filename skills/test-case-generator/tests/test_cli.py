"""tc.py 端到端生命周期测试（init / kb-scan / review 1->2 / check / confirm / drift / reopen / status）。"""
from __future__ import annotations

import os
from pathlib import Path
import pytest

from tc.cli import run_argv

SKILL_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_MD = SKILL_ROOT / "references" / "example.md"


@pytest.fixture(autouse=True)
def _isolate_cwd_and_env(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TC_OUTPUT_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


def _setup_project(tmp_path: Path, spec_status: str = "Confirmed") -> Path:
    (tmp_path / "docs" / "spec").mkdir(parents=True)
    (tmp_path / "docs" / "spec" / "role-manage.md").write_text(
        f"# 角色管理需规\n状态: {spec_status}\n\n## 功能需求\nR01 新增角色\n",
        encoding="utf-8",
    )
    (tmp_path / "backend").mkdir(parents=True)
    (tmp_path / "backend" / "role_controller.py").write_text("# role\n", encoding="utf-8")
    (tmp_path / "frontend" / "src" / "views" / "role").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "views" / "role" / "index.vue").write_text("<template/>\n", encoding="utf-8")
    (tmp_path / ".codegraph").mkdir()
    return tmp_path


def _run(capsys, argv: list[str]) -> tuple[int, str]:
    code = run_argv(argv)
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert lines and lines[-1].startswith("next_step: "), f"末行必须为 next_step:\n{out}"
    return code, out


def test_draft_spec_rejected_without_accept_flag(tmp_path: Path, capsys):
    repo = _setup_project(tmp_path, spec_status="Draft")
    code, out = _run(
        capsys,
        ["init", "--repo", str(repo), "--feature", "role-manage", "--spec", "docs/spec/role-manage.md", "--scope", "backend"],
    )
    assert code == 1
    assert "Draft" in out

    # 带 --accept-draft 但缺 --because 返回 2
    code2, _ = _run(
        capsys,
        ["init", "--repo", str(repo), "--feature", "role-manage", "--spec", "docs/spec/role-manage.md", "--scope", "backend", "--accept-draft"],
    )
    assert code2 == 2

    # 补齐 --because 放行
    code3, out3 = _run(
        capsys,
        [
            "init", "--repo", str(repo), "--feature", "role-manage",
            "--spec", "docs/spec/role-manage.md", "--scope", "backend",
            "--accept-draft", "--because", "用户明确同意基于草稿先出用例",
        ],
    )
    assert code3 == 1
    assert "已初始化特性" in out3


def test_full_lifecycle_and_confirmed_drift_reopen(tmp_path: Path, capsys):
    repo = _setup_project(tmp_path)
    # 0. 无台账 status -> exit 2
    code, _ = _run(capsys, ["--repo", str(repo), "status"])
    assert code == 2

    # 1. init（验证 --repo 放在子命令之前也能生效）
    code, out = _run(
        capsys,
        [
            "--repo", str(repo), "init",
            "--feature", "role-manage",
            "--spec", "docs/spec/role-manage.md",
            "--scope", "backend", "frontend/src/views/role",
        ],
    )
    assert code == 1
    assert "primary=codegraph" in out

    # 2. 写入带「待仲裁」的 Draft 文档
    out_doc = repo / "docs" / "agentspace" / "test-case-generator" / "cases" / "role-manage.md"
    out_doc.parent.mkdir(parents=True, exist_ok=True)
    draft_with_pending = EXAMPLE_MD.read_text(encoding="utf-8").replace(
        "| 以需规为准 | 保持 30 字符上限口径，对应边界用例预期拦截 |",
        "| 待仲裁 | - |",
    )
    out_doc.write_text(draft_with_pending, encoding="utf-8")

    # 未跑第一轮直接跑第二轮应拒绝
    code, out = _run(
        capsys,
        ["review", "--repo", str(repo), "--round", "2", "--summary", "跳过第一轮尝试"],
    )
    assert code == 2
    assert "先完成第一轮" in out

    # 第一轮 -> 第二轮复核
    code, _ = _run(
        capsys,
        ["review", "--repo", str(repo), "--round", "1", "--summary", "补齐越权与 MANUAL 分类，捞出 D01 偏差"],
    )
    assert code == 1

    code, _ = _run(
        capsys,
        ["review", "--repo", str(repo), "--round", "2", "--summary", "核对后端路由字段与错误码，补齐内置角色删除用例"],
    )
    assert code == 1

    # 仍有「待仲裁」时，confirm 必须拒绝（exit 1）
    code, out = _run(
        capsys,
        ["confirm", "--repo", str(repo), "--because", "用户看完了"],
    )
    assert code == 1
    assert "conflict-resolved" in out

    # 人工裁决完成，写回文档 -> 未重跑第 2 轮复核前 confirm 必须拦截（#6）
    out_doc.write_text(EXAMPLE_MD.read_text(encoding="utf-8"), encoding="utf-8")
    code, out = _run(capsys, ["check", "--strict", "--repo", str(repo)])
    assert code == 1
    assert "review-rounds" in out

    # 重跑第 2 轮复核刷新指纹 -> check --strict 全 PASS
    code, _ = _run(
        capsys,
        ["review", "--repo", str(repo), "--round", "2", "--summary", "按人工仲裁裁决更新 D01 并复验正文一致"],
    )
    assert code == 1
    code, out = _run(capsys, ["check", "--strict", "--repo", str(repo)])
    assert code == 0
    assert "全部 PASS" in out

    # 确认盖章
    code, out = _run(
        capsys,
        ["confirm", "--repo", str(repo), "--because", "用户审核通过，按 D01 以需规为准执行冒烟"],
    )
    assert code == 0
    assert "sm.py init --cases docs/agentspace/test-case-generator/cases/role-manage.md" in out
    assert "状态: Confirmed" in out_doc.read_text(encoding="utf-8")

    # Confirmed 终态禁止直接 init --reset 绕开 reopen（#28）
    code, out = _run(
        capsys,
        [
            "init", "--repo", str(repo), "--feature", "role-manage",
            "--spec", "docs/spec/role-manage.md", "--scope", "backend", "--reset",
        ],
    )
    assert code == 2
    assert "reopen" in out

    # status 应返回 exit 0
    code, out = _run(capsys, ["status", "--repo", str(repo)])
    assert code == 0
    assert "阶段: done" in out

    # 未经 reopen 直接篡改文档 -> check 报 confirmed-drift
    out_doc.write_text(out_doc.read_text(encoding="utf-8") + "\n<!-- tamper -->\n", encoding="utf-8")
    code, out = _run(capsys, ["check", "--repo", str(repo)])
    assert code == 1
    assert "confirmed-drift" in out

    # reopen 回退为 Draft -> 同步复核第 2 轮后重新 confirm 成功
    code, out = _run(capsys, ["reopen", "--repo", str(repo), "--reason", "补充一条边界用例"])
    assert code == 1
    assert "状态: Draft" in out_doc.read_text(encoding="utf-8")

    code, _ = _run(
        capsys,
        ["review", "--repo", str(repo), "--round", "2", "--summary", "reopen 修订后重新完成代码复验"],
    )
    assert code == 1

    code, _ = _run(capsys, ["confirm", "--repo", str(repo), "--because", "修订后再次确认"])
    assert code == 0
    assert "状态: Confirmed" in out_doc.read_text(encoding="utf-8")


def test_rerunning_round1_invalidates_round2_and_external_spec_warns(tmp_path: Path, capsys):
    """#6 & #26: 重跑 round 1 须清掉陈旧 round 2；库外 --spec 明确提示跨机风险。"""
    repo = _setup_project(tmp_path / "repo")
    ext_spec = tmp_path / "outside-spec.md"
    ext_spec.write_text("# 外部需规\n状态: Confirmed\n", encoding="utf-8")

    code, out = _run(
        capsys,
        ["init", "--repo", str(repo), "--feature", "ext", "--spec", str(ext_spec), "--scope", "backend"],
    )
    assert code == 1
    assert "位于目标仓库外" in out

    out_doc = tmp_path / "docs" / "agentspace" / "test-case-generator" / "cases" / "ext.md"
    out_doc.parent.mkdir(parents=True, exist_ok=True)
    out_doc.write_text(EXAMPLE_MD.read_text(encoding="utf-8"), encoding="utf-8")

    _run(capsys, ["review", "--repo", str(repo), "--round", "1", "--summary", "第一轮追溯完成"])
    _run(capsys, ["review", "--repo", str(repo), "--round", "2", "--summary", "第二轮代码复验完成"])
    code, out = _run(capsys, ["review", "--repo", str(repo), "--round", "1", "--summary", "需规变动重做第一轮"])
    assert code == 1
    assert "原有第二轮复核记录已自动失效" in out

    # 此时直接 confirm 必须因缺少第二轮复核而拒绝
    code, out = _run(capsys, ["confirm", "--repo", str(repo), "--because", "尝试跳过二轮"])
    assert code == 1
    assert "review-rounds" in out


def test_reset_corrupt_ledger_out_conflict_and_active_not_hijacked(tmp_path: Path, capsys):
    """二轮复审 #15, #16, #20: 损坏/旧版本台账可用 --reset 自救；多特性不能共享 --out；显式 --feature 不劫持 active。"""
    from tc.ledger import feature_path, get_active_feature

    repo = _setup_project(tmp_path)
    _run(
        capsys,
        ["init", "--repo", str(repo), "--feature", "alpha", "--spec", "docs/spec/role-manage.md", "--scope", "backend"],
    )
    # #16: beta 指向 alpha 占用的 --out 必须拒绝
    code_dup, out_dup = _run(
        capsys,
        [
            "init", "--repo", str(repo), "--feature", "beta",
            "--spec", "docs/spec/role-manage.md", "--scope", "backend",
            "--out", "docs/agentspace/test-case-generator/cases/alpha.md",
        ],
    )
    assert code_dup == 2
    assert "alpha" in out_dup

    # 正常 init beta -> active 变为 beta
    _run(
        capsys,
        ["init", "--repo", str(repo), "--feature", "beta", "--spec", "docs/spec/role-manage.md", "--scope", "backend"],
    )
    assert get_active_feature(repo) == "beta"

    # #20: 显式对 --feature alpha 执行 kb-scan 不得把 active 切回 alpha
    _run(capsys, ["kb-scan", "--repo", str(repo), "--feature", "alpha"])
    assert get_active_feature(repo) == "beta"

    # #15: 把 alpha 台账改成坏 version 99，--reset 必须能成功重建
    feature_path(repo, "alpha").write_text('{"version": 99}', encoding="utf-8")
    code_rst, out_rst = _run(
        capsys,
        [
            "init", "--repo", str(repo), "--feature", "alpha",
            "--spec", "docs/spec/role-manage.md", "--scope", "backend", "--reset",
        ],
    )
    assert code_rst == 1
    assert "旧台账损坏或版本不兼容" in out_rst


def test_kb_scan_adds_ref_doc(tmp_path: Path, capsys):
    repo = _setup_project(tmp_path)
    extra = repo / "docs" / "extra.md"
    extra.write_text("# 补充\n", encoding="utf-8")
    _run(
        capsys,
        ["init", "--repo", str(repo), "--feature", "f1", "--spec", "docs/spec/role-manage.md", "--scope", "backend"],
    )
    code, out = _run(capsys, ["kb-scan", "--repo", str(repo), "--ref", "docs/extra.md"])
    assert code == 0
    assert "docs/extra.md" in out


def test_workspace_agentspace_isolation_and_output_dir_flag(tmp_path: Path, capsys, monkeypatch):
    """独立工作空间执行 tc.py：台账、日志、默认用例文档全落入工作空间 docs/agentspace/test-case-generator/。"""
    target_repo = _setup_project(tmp_path / "service-repo")
    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    ws_out = workspace.resolve() / "docs" / "agentspace" / "test-case-generator"

    monkeypatch.chdir(workspace)
    code, _ = _run(capsys, ["status", "--repo", str(target_repo)])
    assert code == 2
    assert not ws_out.exists()

    code, out = _run(
        capsys,
        [
            "init", "--repo", str(target_repo), "--feature", "ws-role",
            "--spec", "docs/spec/role-manage.md", "--scope", "backend",
        ],
    )
    assert code == 1
    assert f"产物目录: {ws_out}" in out
    assert (ws_out / "features" / "ws-role.json").is_file()
    assert (ws_out / "tc.log").is_file()
    assert not (target_repo / "docs" / "agentspace").exists()
    assert not (target_repo / ".agent").exists()

    # 从目标仓子目录切入并传 -o 精准命中工作空间
    monkeypatch.chdir(target_repo / "backend")
    code, out = _run(capsys, ["status", "--repo", str(target_repo), "-o", str(ws_out)])
    assert code == 1
    assert str(ws_out / "cases" / "ws-role.md") in out
    assert not (target_repo / "backend" / "docs").exists()
