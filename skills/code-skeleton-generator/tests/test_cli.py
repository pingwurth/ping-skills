"""CLI 契约：退出码 / next_step 末行 / 只读探测不建目录 / 工具自检与自举。"""
from __future__ import annotations

import sk as skm
import utils
from conftest import RULES


def _last(out: str) -> str:
    lines = out.rstrip().splitlines()
    assert lines, "stdout 是空的"
    return lines[-1]


def test_every_subcommand_ends_with_next_step(sk, repo, tmp_path):
    """没有台账的 status（exit 2）、tools、设计文档不存在的 init：stdout 末行都是 next_step:。"""
    code, out = sk("status", cwd=repo)
    assert (code, _last(out)) == (2, "next_step: 提供设计文档路径后先跑 `sk.py init --design <设计文档>`")
    code, out = sk("tools", cwd=repo, env={"SK_HOME": str(tmp_path / "cache")})
    assert code in (0, 1) and _last(out).startswith("next_step: ")
    code, out = sk("init", "--design", "nope.md", cwd=repo)
    assert code == 2 and _last(out).startswith("next_step: ") and "设计文档" in out


def test_read_only_probes_create_no_directories(sk, repo, tmp_path):
    """没有台账时 status / tools 只是探测：不在工作空间建产物目录。"""
    sk("status", cwd=repo)
    sk("tools", cwd=repo, env={"SK_HOME": str(tmp_path / "cache")})
    assert not (repo / ".agent").exists()
    assert not (repo / "docs" / "agentspace").exists()


def test_argparse_error_is_exit_2_with_empty_stdout(sk, repo):
    """拼错参数 / 缺必填参数：usage 走 stderr、stdout 为空、exit 2（协议记录在案的例外）。"""
    code, out = sk("rules", "--files", cwd=repo)                 # --files 缺值
    assert code == 2 and out == ""
    code, out = sk("init", cwd=repo)                             # --design 必填
    assert code == 2 and out == ""


def test_rules_requires_existing_files_inside_repo(sk, repo):
    (repo / "a.java").write_text("class A {}\n", encoding="utf-8")
    code, out = sk("rules", "--files", "b.java", cwd=repo)
    assert code == 2 and "文件不存在" in out
    code, out = sk("rules", "--files", "../outside.java", cwd=repo)
    assert code == 2 and "越出仓库" in out


def test_unexpected_exception_still_ends_with_next_step(capsys, monkeypatch, repo):
    """脚本自己的 bug：栈进日志，stdout 以 next_step 收尾、exit 2，不裸崩。"""
    def boom(args, repo_):
        raise RuntimeError("炸了")
    monkeypatch.setattr(skm, "cmd_status", boom)
    try:
        assert skm.main(["status", "--repo", str(repo)]) == 2
    finally:
        utils._restore_stderr()          # main 里把 stderr 重定向进了日志文件，测完还回去
    out = capsys.readouterr().out
    assert "未预期的异常" in out and out.rstrip().splitlines()[-1].startswith("next_step: ")


def test_tools_report_marks_missing_tools(monkeypatch, tmp_path):
    """技能目录、缓存、.m2 都指到空目录：checkstyle / archunit / eslint 工具链应标「缺」。"""
    monkeypatch.setattr(skm, "SKILL_HOME", tmp_path)
    monkeypatch.setenv("SK_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("MAVEN_REPO_LOCAL", str(tmp_path / "m2"))
    for key in ("SK_CHECKSTYLE_JAR", "SK_ARCHUNIT_JAR", "SK_SLF4J_JAR"):
        monkeypatch.delenv(key, raising=False)
    rows = {name: status for name, status, _ in skm.tools_report(RULES)}
    assert rows["checkstyle"] == "缺"
    assert rows["archunit + slf4j-api"] == "缺"
    assert rows["eslint 工具链"] == "缺"


def test_tools_install_without_mvn_and_node_reports_failures(sk, repo, tmp_path):
    """tools --install：没有 mvn / node 时逐项说明装不了，exit 1，不裸崩。"""
    code, out = sk("tools", "--install", cwd=repo, env={
        "SK_HOME": str(tmp_path / "cache"),                 # 技能缓存是空的
        "MAVEN_REPO_LOCAL": str(tmp_path / "m2"),          # ~/.m2 也是空的：archunit 只能靠 mvn 取
        "PATH": str(tmp_path / "empty-bin")})              # 没有 mvn / node / npm
    assert code == 1
    assert "archunit-1.5.1.jar：没有 mvn，装不了" in out and "eslint 工具链：没有 node / npm，装不了" in out
    assert _last(out).startswith("next_step: ")


def test_global_repo_flag_after_subcommand(sk, repo):
    """--repo 放在子命令后面也认（与 dd.py 一致）。"""
    code, out = sk("status", "--repo", str(repo), cwd=repo.parent)
    assert code == 2 and "没有台账" in out


def test_workspace_agentspace_isolation_and_output_dir_flag(sk, repo, tmp_path):
    """独立工作空间执行 sk.py 扫描另一目标仓：产物全落入工作空间 docs/agentspace/code-skeleton-generator/，目标仓零残留。"""
    import json
    from conftest import design_doc, entry

    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    doc = design_doc(repo)
    ws_out = workspace.resolve() / "docs" / "agentspace" / "code-skeleton-generator"

    code, out = sk("init", "--design", str(doc), "--repo", str(repo), cwd=workspace)
    assert code == 0, out
    assert f"产物目录：{ws_out}" in out
    assert (ws_out / "state.json").is_file()
    assert (ws_out / "sk.log").is_file()
    assert not (repo / "docs" / "agentspace").exists()
    assert not (repo / ".agent").exists()

    # 显式 -o 覆盖：哪怕从 repo 内部执行也精准读写工作空间产物目录
    plan_p = ws_out / "plan.json"
    plan_p.write_text(json.dumps({"entries": [entry("src/main/java/x/A.java", role="service")]}), encoding="utf-8")
    code, out = sk("plan", "--batch", str(plan_p), "--repo", str(repo), "-o", str(ws_out), cwd=repo)
    assert code == 0, out
    code, out = sk("plan", "--approve", "--because", "同意", "--repo", str(repo), "-o", str(ws_out), cwd=repo)
    assert code == 0, out
    code, out = sk("status", "--repo", str(repo), "-o", str(ws_out), cwd=repo)
    assert code == 0 and f"产物目录：{ws_out}" in out
    assert not (repo / "docs" / "agentspace").exists()
