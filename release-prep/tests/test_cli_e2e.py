"""端到端 CLI 全流程与 SKILL.md / rules 契约锁测试。"""
from __future__ import annotations

import json
from pathlib import Path

from rp.cli import build_parser, main as rp_main
from rp.rules import load_ruleset

SKILL_ROOT = Path(__file__).resolve().parents[1]


def test_e2e_cli_flow_scan_add_done_undo_evidence_status_rules(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/e2e")
    r.write("src/main/java/com/acme/DemoController.java", "@RestController\nclass DemoController {}\n")
    r.commit("add controller")

    # 1) rules --init-project & --validate
    assert rp_main(["rules", "--init-project", "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()
    assert rp_main(["rules", "--validate", "--repo", str(r.path), "--json"]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["valid"] is True
    assert len(val_out["materials"]) == 8

    # 2) scan
    assert rp_main(["scan", "--repo", str(r.path), "--json"]) == 1
    scan_out = json.loads(capsys.readouterr().out)
    ids = {x["id"] for x in scan_out["unfinished"]}
    assert {"release_plan", "api_doc", "detail_design", "review_checklist"}.issubset(ids)

    # 3) add-item（语义补充）
    assert (
        rp_main(
            [
                "add-item",
                "--id",
                "admin_params",
                "--reason",
                "新增枚举开关需同步后台字典",
                "--file",
                "src/main/java/com/acme/DemoController.java",
                "--repo",
                str(r.path),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # 4) evidence
    assert rp_main(["evidence", "api_doc", "--repo", str(r.path), "--json"]) == 0
    ev = json.loads(capsys.readouterr().out)
    assert ev["material_id"] == "api_doc"
    assert any(f["path"].endswith("DemoController.java") for f in ev["files"])

    # 5) done + status + undo
    assert rp_main(["done", "api_doc", "--note", "Swagger已同步", "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()
    assert rp_main(["status", "--repo", str(r.path), "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert any(x["id"] == "api_doc" for x in st["done"])

    assert rp_main(["undo", "api_doc", "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()
    assert rp_main(["status", "--repo", str(r.path), "--json"]) == 0
    st2 = json.loads(capsys.readouterr().out)
    assert not any(x["id"] == "api_doc" for x in st2["done"])


def test_docs_and_cli_contract_lock():
    """锁定 SKILL.md / references 与 CLI 子命令及提示词规范一致。"""
    skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    rules_guide = (SKILL_ROOT / "references" / "rules-guide.md").read_text(encoding="utf-8")
    extending_md = (SKILL_ROOT / "references" / "extending.md").read_text(encoding="utf-8")

    # 提示词禁用词检查
    for name, content in (
        ("SKILL.md", skill_md),
        ("rules-guide.md", rules_guide),
        ("extending.md", extending_md),
    ):
        assert "假设" not in content, f"{name} 不得包含禁用词"

    # CLI 子命令全部在 SKILL.md 中有登记
    parser = build_parser()
    subparsers_action = next(a for a in parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict))
    for subcmd in subparsers_action.choices:
        assert subcmd in skill_md, f"CLI 子命令 {subcmd} 未出现在 SKILL.md 中"

    # 内置规则 8 项必全有效
    rs = load_ruleset()
    assert len(rs.materials) == 8
    assert rs.warnings == []


def test_workspace_agentspace_isolation_and_output_dir_flag(make_repo, tmp_path, capsys, monkeypatch):
    """独立工作空间执行 rp.py：RELEASE_TODO.md、state.json、rp.log 与生成物料全落入工作空间 docs/agentspace/release-prep/。"""
    r = make_repo(default_branch="main")
    r.write(".release-prep/templates/sql_scripts.sql", "-- {{branch}}\n")
    r.commit("add tpl")
    r.checkout_new("feat/ws-rp")
    r.write("db/V1__demo.sql", "CREATE TABLE t_demo (id BIGINT);\n")
    r.commit("add sql")

    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    ws_out = workspace.resolve() / "docs" / "agentspace" / "release-prep"
    monkeypatch.chdir(workspace)

    assert rp_main(["scan", "--repo", str(r.path), "--json"]) == 1
    scan_out = json.loads(capsys.readouterr().out)
    assert Path(scan_out["out_dir"]) == ws_out
    assert (ws_out / "RELEASE_TODO.md").is_file()
    assert (ws_out / "state.json").is_file()
    assert (ws_out / "rp.log").is_file()
    assert not (r.path / "RELEASE_TODO.md").exists()
    assert not (r.path / "docs" / "agentspace").exists()
    assert not (r.path / ".agent").exists()

    # 切到目标仓内部并显式传 -o 精准指向工作空间产物目录
    monkeypatch.chdir(r.path)
    assert rp_main(["generate", "sql_scripts", "--repo", str(r.path), "-o", str(ws_out), "--json"]) == 0
    gen_out = json.loads(capsys.readouterr().out)
    assert Path(gen_out["out_dir"]) == ws_out
    assert (ws_out / "release-artifacts" / "sql_scripts.sql").is_file()
    assert not (r.path / "release-artifacts").exists()
    assert not (r.path / "docs" / "agentspace").exists()
