"""安全闸门（防打生产、Host 白名单、重定向拦截）与跨技能契约解析一致性测试。"""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from sm.cli import run_argv
from sm.common import SmError
from sm.http_runner import send_http
from sm.parser import parse_smoke_plan
from sm.safety import validate_env_config

from mock_server import start_mock_server

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TC_EXAMPLE = REPO_ROOT / "test-case-generator" / "references" / "example.md"


def _run(capsys, argv: list[str]) -> tuple[int, str]:
    code = run_argv(argv)
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert lines and lines[-1].startswith("next_step: "), f"末行必须为 next_step:\n{out}"
    return code, out


def test_cross_skill_parity_with_tc_example():
    """直接解析 test-case-generator/references/example.md，验证跨技能契约零偏差。"""
    assert TC_EXAMPLE.is_file()
    confirmed = TC_EXAMPLE.read_text(encoding="utf-8").replace("状态: Draft", "状态: Confirmed", 1)
    plan = parse_smoke_plan(confirmed)
    assert plan.status == "Confirmed"
    assert plan.pending_conflicts == []
    ids = [c.tc_id for c in plan.runnable]
    assert set(ids) == {"TC-001", "TC-002", "TC-003", "TC-004"}
    # 拓扑序：TC-002 必须在 TC-003 之前
    assert ids.index("TC-002") < ids.index("TC-003")
    # TC-005（非冒烟）与 TC-006（MANUAL）均落入 skipped
    skipped_ids = {s["tc_id"] for s in plan.skipped}
    assert skipped_ids == {"TC-005", "TC-006"}


def test_init_blocks_draft_and_pending_conflicts(tmp_path: Path, capsys):
    draft_md = tmp_path / "cases.md"
    draft_md.write_text(TC_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    env_file = tmp_path / "env.json"
    env_file.write_text(
        json.dumps({"env_name": "test", "base_url": "http://127.0.0.1:8080"}),
        encoding="utf-8",
    )

    code, out = _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(draft_md), "--env", str(env_file), "--driver", "playwright-mcp"])
    assert code == 1
    assert "Draft" in out

    # 改为 Confirmed 但保留待仲裁 -> 仍拦截
    pending_md = tmp_path / "pending.md"
    pending_md.write_text(
        TC_EXAMPLE.read_text(encoding="utf-8")
        .replace("状态: Draft", "状态: Confirmed", 1)
        .replace("| 以需规为准 |", "| 待仲裁 |"),
        encoding="utf-8",
    )
    code2, out2 = _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(pending_md), "--env", str(env_file), "--driver", "playwright-mcp"])
    assert code2 == 1
    assert "待仲裁" in out2 or "D01" in out2


def test_prod_env_hard_blocked_and_non_local_requires_confirm():
    with pytest.raises(SmError, match="禁止对生产环境"):
        validate_env_config({"env_name": "prod", "base_url": "http://127.0.0.1:8080"})

    with pytest.raises(SmError, match="疑似生产地址|非本地"):
        validate_env_config({"env_name": "staging", "base_url": "https://test.example.com"})

    # 显式传 --allow-non-local --because 放行
    cfg = validate_env_config(
        {"env_name": "staging", "base_url": "https://test.example.com"},
        allow_non_local=True,
        because="用户确认 test.example.com 是隔离测试环境",
    )
    assert cfg["allow_hosts"] == ["test.example.com"]


def test_open_redirect_to_external_host_is_blocked():
    server, _, base = start_mock_server()
    try:
        with pytest.raises(SmError, match="白名单"):
            send_http("GET", f"{base}/api/open-redirect", allow_hosts=["127.0.0.1"])
    finally:
        server.shutdown()


def test_env_tampering_after_init_blocked_and_accept_draft_does_not_bypass_conflicts(tmp_path: Path, capsys):
    """#1 & #14: init 后篡改 env.json 必须被 auth 拦截；--accept-draft 不得顺带跳过待仲裁且 --allow-pending-conflicts 须带 --because。"""
    pending_md = tmp_path / "pending.md"
    pending_md.write_text(
        TC_EXAMPLE.read_text(encoding="utf-8")
        .replace("状态: Draft", "状态: Confirmed", 1)
        .replace("| 以需规为准 |", "| 待仲裁 |"),
        encoding="utf-8",
    )
    env_file = tmp_path / "env.json"
    env_file.write_text(
        json.dumps({"env_name": "test", "base_url": "http://127.0.0.1:8080"}),
        encoding="utf-8",
    )
    # --accept-draft 不能绕开 待仲裁
    code, out = _run(
        capsys,
        [
            "init", "--repo", str(tmp_path), "--cases", str(pending_md), "--env", str(env_file),
            "--driver", "playwright-mcp", "--accept-draft", "--because", "同意草稿",
        ],
    )
    assert code == 1
    assert "待仲裁" in out

    # --allow-pending-conflicts 缺 --because 必拒
    code2, _ = _run(
        capsys,
        [
            "init", "--repo", str(tmp_path), "--cases", str(pending_md), "--env", str(env_file),
            "--driver", "playwright-mcp", "--allow-pending-conflicts",
        ],
    )
    assert code2 == 2

    # 显式带 --allow-pending-conflicts --because 成功 init，随后篡改 env.json 到生产域名 -> auth 拦截（#1）
    code3, _ = _run(
        capsys,
        [
            "init", "--repo", str(tmp_path), "--cases", str(pending_md), "--env", str(env_file),
            "--driver", "playwright-mcp", "--allow-pending-conflicts", "--because", "已知偏差按现网冒烟",
        ],
    )
    assert code3 == 1

    env_file.write_text(
        json.dumps(
            {
                "env_name": "test",
                "base_url": "http://127.0.0.1:8080",
                "api_base_url": "https://www.example-prod.com",
                "allow_hosts": ["127.0.0.1", "www.example-prod.com"],
            }
        ),
        encoding="utf-8",
    )
    code4, out4 = _run(capsys, ["auth", "--repo", str(tmp_path)])
    assert code4 == 2
    assert "安全拦截" in out4 or "非本地" in out4

    # 改为本地但悄悄把 business_ok 翻成 false -> 同样被快照漂移拦截（#1）
    env_file.write_text(
        json.dumps({"env_name": "test", "base_url": "http://127.0.0.1:8080", "business_ok": False}),
        encoding="utf-8",
    )
    code5, out5 = _run(capsys, ["auth", "--repo", str(tmp_path)])
    assert code5 == 2
    assert "business_ok" in out5


def test_driver_auto_without_agent_browser_blocks_ui_and_limits_validated(tmp_path: Path, monkeypatch, capsys):
    """#24 & #25: 无 agent-browser 时 auto 不得放行 UI 用例；limits 非法类型报清晰 SmError。"""
    monkeypatch.setattr("sm.safety.shutil.which", lambda _: None)
    confirmed_md = tmp_path / "c.md"
    confirmed_md.write_text(TC_EXAMPLE.read_text(encoding="utf-8").replace("状态: Draft", "状态: Confirmed", 1), encoding="utf-8")
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"env_name": "test", "base_url": "http://127.0.0.1:8080"}), encoding="utf-8")

    code, out = _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(confirmed_md), "--env", str(env_file)])
    assert code == 2
    assert "浏览器驱动不可用" in out

    # limits 类型校验（#25）
    with pytest.raises(SmError, match="limits"):
        validate_env_config({"env_name": "test", "base_url": "http://127.0.0.1:8080", "limits": []})
    with pytest.raises(SmError, match="case_timeout_sec"):
        validate_env_config({"env_name": "test", "base_url": "http://127.0.0.1:8080", "limits": {"case_timeout_sec": "60秒"}})
    with pytest.raises(SmError, match="case_timeout_sec"):
        validate_env_config({"env_name": "test", "base_url": "http://127.0.0.1:8080", "limits": {"case_timeout_sec": True}})


def test_sm_parser_rejects_duplicate_h2_and_handles_multi_table_unknown_field_and_fence():
    """#7, #8, #9, #30: sm 解析器与 tc 对齐。"""
    base_md = TC_EXAMPLE.read_text(encoding="utf-8").replace("状态: Draft", "状态: Confirmed", 1)
    # 重复仲裁章节报错（#7）
    dup = base_md.replace("## 需规与代码偏差仲裁\n", "## 需规与代码偏差仲裁\n无偏差\n\n## 需规与代码偏差仲裁\n", 1)
    with pytest.raises(SmError, match="重复出现"):
        parse_smoke_plan(dup)

    # 仲裁表前有术语表 + 仲裁表有待仲裁（#8）
    gloss = base_md.replace(
        "## 需规与代码偏差仲裁\n",
        "## 需规与代码偏差仲裁\n| 术语 | 说明 |\n|---|---|\n| 角色 | 权限 |\n\n",
    ).replace("| 以需规为准 |", "| 待仲裁 |")
    plan = parse_smoke_plan(gloss)
    assert "D01" in plan.pending_conflicts

    # 未知字段 `- **备注**:` 不污染入口 + 步骤含 ```json 与顶格非别名 bullet 保留（#9, #30, 二轮 #7）
    with_note = base_md.replace(
        "- **入口**: `/system/role`\n- **步骤**:\n  1. 打开 `/system/role`，点击「新增角色」按钮",
        "- **入口**: `/system/role`\n- **备注**: 浏览器测试\n- **步骤**:\n  1. 打开 `/system/role`，点击「新增角色」按钮\n- 输入编码：abc 后确认\n```json\n{\"k\": \"v\"}\n```",
    )
    plan2 = parse_smoke_plan(with_note)
    tc1 = next(c for c in plan2.runnable if c.tc_id == "TC-001")
    assert tc1.entry == "/system/role"
    assert '{"k": "v"}' in tc1.steps
    assert "输入编码：abc 后确认" in tc1.steps
    assert "刷新列表" in tc1.steps


def test_format_version_env_shapes_and_status_traversal_rejected(tmp_path: Path, capsys):
    """二轮复审 #17, #19, #21: 拒绝未知格式版本、校验 login/accounts 形状、status 拦截 --run 路径穿越。"""
    # #17: 格式版本: 2 必须拒绝
    v2_md = tmp_path / "v2.md"
    v2_md.write_text(
        TC_EXAMPLE.read_text(encoding="utf-8")
        .replace("格式版本: 1", "格式版本: 2", 1)
        .replace("状态: Draft", "状态: Confirmed", 1),
        encoding="utf-8",
    )
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"env_name": "test", "base_url": "http://127.0.0.1:8080"}), encoding="utf-8")
    code, out = _run(capsys, ["init", "--repo", str(tmp_path), "--cases", str(v2_md), "--env", str(env_file), "--driver", "playwright-mcp"])
    assert code == 2
    assert "格式版本" in out

    # #19: login / accounts 非法形状报清晰 SmError
    with pytest.raises(SmError, match="login"):
        validate_env_config({"env_name": "test", "base_url": "http://127.0.0.1:8080", "login": "POST /login"})
    with pytest.raises(SmError, match="accounts"):
        validate_env_config({"env_name": "test", "base_url": "http://127.0.0.1:8080", "accounts": ["admin"]})
    with pytest.raises(SmError, match="accounts.admin"):
        validate_env_config({"env_name": "test", "base_url": "http://127.0.0.1:8080", "accounts": {"admin": "pwd"}})

    # #21: status --run ../../elsewhere 拦截路径穿越
    code_st, out_st = _run(capsys, ["status", "--repo", str(tmp_path), "--run", "../../elsewhere"])
    assert code_st == 2
    assert "非法 run_id" in out_st


def test_workspace_agentspace_isolation_and_output_dir_flag(tmp_path: Path, capsys, monkeypatch):
    """独立工作空间执行 sm.py：运行台账与日志全落入工作空间 docs/agentspace/smoke-tester/，目标仓零残留。"""
    target_repo = tmp_path / "service-repo"
    target_repo.mkdir()
    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    ws_out = workspace.resolve() / "docs" / "agentspace" / "smoke-tester"

    cases_md = workspace / "cases.md"
    cases_md.write_text(
        TC_EXAMPLE.read_text(encoding="utf-8")
        .replace("状态: Draft", "状态: Confirmed", 1),
        encoding="utf-8",
    )
    env_file = ws_out / "env.json"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(json.dumps({"env_name": "test", "base_url": "http://127.0.0.1:8080"}), encoding="utf-8")

    monkeypatch.chdir(workspace)
    code, out = _run(
        capsys,
        ["init", "--repo", str(target_repo), "--cases", str(cases_md), "--env", str(env_file), "--driver", "playwright-mcp"],
    )
    assert code == 1, out
    assert f"产物目录: {ws_out}" in out
    assert (ws_out / "active").is_file()
    assert (ws_out / "sm.log").is_file()
    assert not (target_repo / "docs").exists()
    assert not (target_repo / ".agent").exists()

    # 切到目标仓子目录并传 -o 精准读取工作空间台账
    monkeypatch.chdir(target_repo)
    code, out = _run(capsys, ["status", "--repo", str(target_repo), "-o", str(ws_out)])
    assert code == 1 and f"产物目录: {ws_out}" in out
    assert not (target_repo / "docs").exists()
