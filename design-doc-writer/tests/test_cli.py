"""CLI 契约：退出码 / next_step 末行 / --log / kb-scan / 全局参数位置。"""
from __future__ import annotations

from conftest import enter_design_doc, make_analysis, make_design, read_ledger, write_doc


def test_every_subcommand_prints_next_step_last_line(dd, grilling, tmp_path):
    """沿完整流程走一遍：每步退出码符合预期，且 stdout 末行都是 next_step: 。

    退出码逐条断言（F1）：DDError 路径同样以 next_step 行结尾，只断言
    末行的话，流程前半段的状态机回归（exit 2）会静默通过。
    """
    steps = [
        (("frontier",), 1),                       # 有 open
        (("q-answer", "Q001", "--answer", "最小集"), 0),
        (("q-answer", "Q002", "--answer", "异步"), 0),
        (("frontier",), 0),                       # 全部已答 → 清零
        (("status",), 0),
        (("phase", "analysis-doc"), 0),
    ]
    for step, want_code in steps:
        code, out = dd(*step)
        assert code == want_code, (step, code, out)
        assert out, step
        last = out.rstrip().splitlines()[-1]
        assert last.startswith("next_step: "), f"{step}: 末行不是 next_step: {last!r}"
    write_doc(grilling, make_analysis())
    for step in (("check", "--doc", "analysis"),
                 ("confirm", "--doc", "analysis", "--because", "ok")):
        code, out = dd(*step)
        assert code == 0, (step, out)
        assert out.rstrip().splitlines()[-1].startswith("next_step: ")
    enter_design_doc(dd)  # design-grilling → design-doc（零新增设计问题，--reason 留痕）
    write_doc(grilling, make_design(), analysis=False)
    for step in (("check", "--doc", "design"),
                 ("confirm", "--doc", "design", "--because", "ok"),
                 ("finish",)):
        code, out = dd(*step)
        assert code == 0, (step, out)
        assert out.rstrip().splitlines()[-1].startswith("next_step: ")


def test_frontier_exit_codes(dd, grilling):
    assert dd("frontier")[0] == 1          # 有 open
    dd("q-answer", "Q001", "--answer", "x")
    assert dd("frontier")[0] == 1          # Q002 刚解锁仍 open
    dd("q-answer", "Q002", "--answer", "y")
    assert dd("frontier")[0] == 0          # 全清
    out = dd("frontier")[1]
    assert "shared-understanding" in out


def test_frontier_lists_blocked_and_deferred(dd, grilling):
    dd("q-answer", "Q001", "--defer", "--reason", "等排期")
    code, out = dd("frontier")
    assert code == 1
    assert "Q002" in out and "Q001" in out and "延期" in out


def test_global_repo_after_subcommand(dd, booted, tmp_path):
    """--repo 与 -o 允许出现在子命令之后（parents=SUPPRESS 合并）；在别的 cwd 也能精准定位产物目录。"""
    neutral = tmp_path.parent / "ddw-neutral-cwd"
    neutral.mkdir(exist_ok=True)
    out_dir = booted / "docs" / "agentspace" / "design-doc-writer"
    code, out = dd("status", "--repo", str(booted), "-o", str(out_dir), cwd=neutral)
    assert code == 0 and "phase: intake" in out


def test_workspace_agentspace_isolation_and_output_dir_flag(dd, tmp_path):
    """独立工作空间执行 dd.py：台账、日志、默认设计文档与 ADR 全落在工作空间 docs/agentspace/design-doc-writer/，目标仓零残留。"""
    target_repo = tmp_path / "service-repo"
    (target_repo / "src").mkdir(parents=True)
    (target_repo / "src" / "app.py").write_text("print('x')\n", encoding="utf-8")
    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    ws_out = workspace.resolve() / "docs" / "agentspace" / "design-doc-writer"

    # 未初始化时只读 status 不创建目录
    assert dd("status", "--repo", str(target_repo), cwd=workspace)[0] == 2
    assert not ws_out.exists()

    # init → q-add → q-answer --adr 全部落在 workspace 下，目标仓内无 docs/agentspace 也无 .agent
    code, out = dd("init", "--feature", "ws-demo", "--repo", str(target_repo), cwd=workspace)
    assert code == 0, out
    assert f"产物目录：{ws_out}" in out
    assert (ws_out / "features" / "ws-demo.json").is_file()
    assert (ws_out / "dd.log").is_file()
    assert not (target_repo / "docs" / "agentspace").exists()
    assert not (target_repo / ".agent").exists()

    # 从目标仓子目录执行时通过 -o "$OUT_DIR" 精准指向工作空间产物目录
    assert dd("phase", "analyzing", "--repo", str(target_repo), "-o", str(ws_out), cwd=target_repo / "src")[0] == 0
    assert dd(
        "q-add", "--dimension", "technical", "--title", "异步？", "--body", "b", "--recommendation", "异步",
        "--repo", str(target_repo), "-o", str(ws_out), cwd=target_repo / "src",
    )[0] == 0
    code, out = dd(
        "q-answer", "Q001", "--answer", "异步", "--adr", "--adr-slug", "async-job",
        "--repo", str(target_repo), "-o", str(ws_out), cwd=target_repo / "src",
    )
    assert code == 0 and str(ws_out / "adr" / "0001-async-job.md") in out
    assert not (target_repo / "src" / "docs").exists()


def test_log_file_gets_command_header(dd, booted):
    dd("status")
    log = booted / "docs" / "agentspace" / "design-doc-writer" / "dd.log"
    assert log.is_file()
    assert "[cmd] dd.py" in log.read_text(encoding="utf-8")


def test_kb_scan_detects_and_prioritizes(dd, booted):
    (booted / ".codegraph").mkdir()
    (booted / ".codegraph" / "db.sqlite").write_text("x", encoding="utf-8")
    (booted / ".repowise").mkdir()
    (booted / ".repowise" / "idx.bin").write_text("x", encoding="utf-8")
    (booted / ".pwiki").mkdir()  # 空目录 → 不可用
    code, out = dd("kb-scan", "--openwiki")
    assert code == 0
    assert "codegraph" in out and "repowise" in out
    assert "空目录" in out and "openwiki" in out
    led = read_ledger(booted)
    assert led["kb"]["primary"] == "codegraph"
    assert led["kb"]["openwiki_mcp"] is True
    kinds = [d["kind"] for d in led["kb"]["detected"]]
    assert kinds == ["codegraph", "repowise", "pwiki"]


def test_kb_scan_falls_back_to_direct_reading(dd, booted):
    code, out = dd("kb-scan")
    assert code == 0
    led = read_ledger(booted)
    assert led["kb"]["primary"] is None
    assert "降级" in out or "直接读码" in out


def test_kb_scan_prefers_repowise_when_no_codegraph(dd, booted):
    (booted / ".repowise").mkdir()
    (booted / ".repowise" / "x").write_text("x", encoding="utf-8")
    (booted / ".wiki").mkdir()
    (booted / ".wiki" / "home.md").write_text("# w\n", encoding="utf-8")
    assert dd("kb-scan")[0] == 0
    led = read_ledger(booted)
    assert led["kb"]["primary"] == "repowise"
    kinds = [d["kind"] for d in led["kb"]["detected"]]
    assert kinds == ["repowise", "wiki"]


def test_status_shows_phase_and_history(dd, grilling):
    code, out = dd("status")
    assert code == 0
    assert "phase: grilling" in out and "order-export" in out
    assert "Q001" in out and "q-add" in out
    assert "analysis" in out and "design" in out


def test_confirm_because_required_by_argparse(dd, grilling):
    code, out = dd("confirm", "--doc", "analysis")
    assert code == 2  # argparse required 缺失


def test_done_phase_rejects_writes(dd, grilling):
    from conftest import write_ledger
    led = read_ledger(grilling)
    led["phase"] = "done"
    write_ledger(grilling, led)
    assert dd("q-add", "--dimension", "scope", "--title", "t",
              "--body", "b", "--recommendation", "r")[0] == 2
    assert dd("q-answer", "Q001", "--answer", "x")[0] == 2
