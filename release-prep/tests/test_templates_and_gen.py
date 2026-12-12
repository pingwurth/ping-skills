"""模板发现、通用文本填充、自定义生成器插件扩展与 scan 安全隔离测试。"""
from __future__ import annotations

import json

from rp.cli import main as rp_main


def test_default_has_no_templates_and_generates_only_todo(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/only-todo")
    r.write("db/v1.sql", "CREATE TABLE demo (id INT);\n")
    r.commit("add sql")

    rc = rp_main(["scan", "--repo", str(r.path), "--json"])
    assert rc == 1  # 有未完成项
    data = json.loads(capsys.readouterr().out)
    assert data["template_available"] == []
    assert (r.out_dir / "RELEASE_TODO.md").is_file()
    assert not (r.out_dir / "release-artifacts").exists()


def test_text_template_detected_and_generated_with_auto_done(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.write(
        ".release-prep/templates/sql_scripts.sql",
        "-- Branch: {{branch}}\n-- Files:\n{{changed_files}}\n-- Evidence:\n{{evidence_lines}}\n",
    )
    r.commit("add template")
    r.checkout_new("feat/sql-gen")
    r.write("db/V1__user.sql", "CREATE TABLE t_user (id BIGINT PRIMARY KEY);\n")
    r.commit("add user table")

    rc = rp_main(["scan", "--repo", str(r.path), "--json"])
    assert rc == 1
    scan_out = json.loads(capsys.readouterr().out)
    tpl_ids = [t["id"] for t in scan_out["template_available"]]
    assert "sql_scripts" in tpl_ids

    # dry-run 不写文件不改状态
    rc_dry = rp_main(["generate", "sql_scripts", "--repo", str(r.path), "--dry-run", "--json"])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["output_files"] == []
    assert dry_out["auto_completed"] is False

    # 正式生成并自动移入已完成区
    rc_gen = rp_main(["generate", "sql_scripts", "--repo", str(r.path), "--json"])
    assert rc_gen == 0
    gen_out = json.loads(capsys.readouterr().out)
    assert gen_out["auto_completed"] is True
    assert gen_out["output_files"] == ["docs/agentspace/release-prep/release-artifacts/sql_scripts.sql"]

    out_sql = (r.out_dir / "release-artifacts/sql_scripts.sql").read_text(encoding="utf-8")
    assert "-- Branch: feat/sql-gen" in out_sql
    assert "db/V1__user.sql" in out_sql

    todo_text = (r.out_dir / "RELEASE_TODO.md").read_text(encoding="utf-8")
    _, done_sec = todo_text.split("## 已完成", 1)
    assert "<!-- rp:id=sql_scripts -->" in done_sec
    assert "docs/agentspace/release-prep/release-artifacts/sql_scripts.sql" in done_sec


def test_custom_project_generator_plugin_not_executed_during_scan(make_repo, capsys):
    r = make_repo(default_branch="main")
    marker = r.path / "EXECUTED_MARKER.txt"
    r.write(".release-prep/templates/config_center.csv", "key,value\n")
    r.write(
        ".release-prep/generators/config_center.py",
        f"""
from pathlib import Path
from rp.generators.base import BaseGenerator, GenerateContext, GenerateResult

# 若模块在 scan 阶段被错误 import，该标记文件会被创建
Path({str(marker)!r}).write_text("imported", encoding="utf-8")

class Generator(BaseGenerator):
    material_id = "config_center"

    def extract(self, ctx: GenerateContext) -> dict:
        keys = []
        for f in ctx.changed_files:
            if f.path.endswith(".yml"):
                for ln, txt in f.added_lines:
                    if ":" in txt:
                        keys.append(txt.strip())
        return {{"keys": keys}}

    def render(self, ctx: GenerateContext, data: dict) -> GenerateResult:
        ctx.output_dir.mkdir(parents=True, exist_ok=True)
        out = ctx.output_dir / "config_center.csv"
        lines = ["line"] + data["keys"]
        out.write_text("\\n".join(lines) + "\\n", encoding="utf-8")
        return GenerateResult(
            output_files=[out],
            summary=f"提取 {{len(data['keys'])}} 条配置",
            extracted_data=data,
            auto_complete=True,
        )
""",
    )
    r.commit("add project generator")

    r.checkout_new("feat/cfg-plugin")
    r.write("src/main/resources/application-prod.yml", "feature_flag: true\n")
    r.commit("add prod config")

    # 1) scan 绝对不能 import 执行项目里的生成器
    rc_scan = rp_main(["scan", "--repo", str(r.path), "--json"])
    assert rc_scan == 1
    scan_data = json.loads(capsys.readouterr().out)
    assert not marker.exists(), "scan 阶段严禁加载执行目标仓库的生成器脚本"
    cfg_tpl = [t for t in scan_data["template_available"] if t["id"] == "config_center"][0]
    assert cfg_tpl["generator_name"] == "config_center"
    assert cfg_tpl["generator_source"] == "project"

    # 2) 用户确认后调用 generate 才执行自定义插件
    rc_gen = rp_main(["generate", "config_center", "--repo", str(r.path), "--json"])
    assert rc_gen == 0
    gen_data = json.loads(capsys.readouterr().out)
    assert marker.exists()
    assert gen_data["generator"] == "project:config_center"
    assert gen_data["auto_completed"] is True
    assert "feature_flag: true" in (r.out_dir / "release-artifacts/config_center.csv").read_text(encoding="utf-8")


def test_binary_template_without_generator_fails_cleanly_without_corrupting(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.write_bytes(".release-prep/templates/release_plan.xlsx", b"PK\x03\x04fake-xlsx")
    r.commit("add xlsx template")
    r.checkout_new("feat/bin-tpl")
    r.write("README.md", "changed\n")
    r.commit("change readme")

    rp_main(["scan", "--repo", str(r.path), "--json"])
    capsys.readouterr()

    rc = rp_main(["generate", "release_plan", "--repo", str(r.path), "--json"])
    assert rc == 2
    err = json.loads(capsys.readouterr().out)
    assert "无法解析 xlsx 模板" in err["error"]  # xlsx 有内置生成器：坏文件走解析失败而非"无生成器"
    assert not (r.out_dir / "release-artifacts").exists()
