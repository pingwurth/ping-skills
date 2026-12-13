"""init：设计文档必填与状态、认栈 / 模板 / 宿主 lint、重置、规矩覆盖文件。"""
from __future__ import annotations

import json

import sk as skm
from conftest import RULES, design_doc, state, write

DOC = "docs/design/export/design.md"


def test_design_doc_is_mandatory(sk, repo):
    code, out = sk("init", "--design", "nope.md", cwd=repo)
    assert code == 2 and "设计文档不存在" in out and "设计文档必须由用户提供" in out
    write(repo, "docs/design/export/design.txt", "不是 markdown")
    code, out = sk("init", "--design", "docs/design/export/design.txt", cwd=repo)
    assert code == 2 and "不是 .md" in out
    assert not skm.state_path(repo).exists()


def test_draft_design_needs_explicit_acceptance(sk, repo):
    design_doc(repo, status="Draft")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 1 and "Draft" in out and "dd.py confirm" in out
    assert not skm.state_path(repo).exists()
    code, out = sk("init", "--design", DOC, "--accept-draft", cwd=repo)
    assert code == 2 and "--because" in out
    code, out = sk("init", "--design", DOC, "--accept-draft", "--because", "用户说先用草稿搭", cwd=repo)
    assert code == 0
    assert state(repo)["design"]["status"] == "Draft"
    assert state(repo)["design"]["draft_accepted"] == "用户说先用草稿搭"
    assert "用户同意拿草稿开工" in out


def test_design_doc_without_status_line_is_accepted(sk, repo):
    """不是 design-doc-writer 产出的文档没有状态行：用户既然给了，就当已确认。"""
    design_doc(repo, status="")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0 and state(repo)["design"]["status"] == "未标注"


def test_init_records_stacks_templates_host_lint_and_digest(sk, repo):
    design_doc(repo)
    write(repo, "knowledge/wiki.json", json.dumps({"modules": [{"path": "a", "stacks": ["java-spring"]}]}))
    write(repo, "knowledge/template/roles/a/service.java.tmpl", "// 模板")
    write(repo, "knowledge/template/README.md", "# 代码模板")
    write(repo, ".eslintrc.js", "")
    write(repo, "config/checkstyle.xml", "")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0, out
    st = state(repo)
    assert st["stacks"] == ["java-spring"]
    assert st["template_dir"] == str(repo / "knowledge" / "template")
    assert st["host_lint_configs"] == [".eslintrc.js", "config/checkstyle.xml"]
    assert len(st["design"]["sha256"]) == 64 and st["phase"] == "init" and st["files"] == []
    assert "1 份" in out and ".eslintrc.js" in out


def test_init_lists_manual_templates_in_the_first_level(sk, repo):
    """第一层的人工模板（保留名之外直接放在那里的文件）列出来；子目录里的与 roles/ 下的不列，没有就照实说。"""
    design_doc(repo)
    write(repo, "knowledge/template/roles/a/service.java.tmpl", "// 自动")
    write(repo, "knowledge/template/README.md", "# 代码模板")
    write(repo, "knowledge/template/.notes", "")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0 and "第一层的人工模板：还没有" in out
    write(repo, "knowledge/template/service.java.tmpl", "// 人工")
    write(repo, "knowledge/template/api.ts.tmpl", "// 人工")
    write(repo, "knowledge/template/sub/x.vue.tmpl", "// 子目录里的")
    code, out = sk("init", "--design", DOC, "--reset", cwd=repo)
    assert code == 0, out
    line = next(l for l in out.splitlines() if l.startswith("第一层的人工模板："))
    assert line == "第一层的人工模板：api.ts.tmpl、service.java.tmpl（找模板时优先于 roles/ 下的同名角色）"


def test_stacks_detected_from_build_files_when_no_wiki(sk, repo):
    design_doc(repo)
    write(repo, "package.json", json.dumps({"dependencies": {"vue": "3"}}))
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0 and state(repo)["stacks"] == ["ts-vue"]
    assert "没有 knowledge/template/，骨架全部手写" in out


def test_init_twice_needs_reset(sk, repo):
    design_doc(repo)
    assert sk("init", "--design", DOC, cwd=repo)[0] == 0
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 1 and "已有台账" in out and "--reset" in out
    code, out = sk("init", "--design", DOC, "--reset", cwd=repo)
    assert code == 0 and state(repo)["phase"] == "init"


def test_rules_override_is_validated_and_applied(sk, repo, tmp_path):
    design_doc(repo)
    bad = write(tmp_path, "bad.json", json.dumps({"rules": {"SRP-99": {"max": 1}}}))
    code, out = sk("init", "--design", DOC, "--rules", str(bad), cwd=repo)
    assert code == 2 and "SRP-99" in out
    code, out = sk("init", "--design", DOC, "--rules", str(tmp_path / "missing.json"), cwd=repo)
    assert code == 2 and "覆盖文件读不了" in out
    good = write(tmp_path, "good.json", json.dumps({
        "rules": {"SRP-4": {"max": 3}, "DIP-3": {"enabled": True}},
        "java": {"persistence_packages": ["..repo.."]}}))
    code, out = sk("init", "--design", DOC, "--rules", str(good), cwd=repo)
    assert code == 0 and state(repo)["rules_file"] == str(good)
    rules = skm.load_rules(str(good))
    by_id = {r["id"]: r for r in rules["rules"]}
    assert by_id["SRP-4"]["max"] == 3 and by_id["SRP-3"]["max"] == 3      # 没覆盖的原样
    assert by_id["DIP-3"]["enabled"] is True and rules["java"]["persistence_packages"] == ["..repo.."]
    assert RULES is not rules and {r["id"]: r for r in RULES["rules"]}["SRP-4"]["max"] == 5   # 覆盖不污染基线
    xml = skm.render_checkstyle(rules, "impl")
    assert '<property name="id" value="SRP-4"/>\n      <property name="max" value="3"/>' in xml
    assert '<property name="id" value="SRP-1"/>\n      <property name="max" value="80"/>' in xml
