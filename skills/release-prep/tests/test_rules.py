"""rules 模块测试：内置 8 项规则命中/排除、项目 TOML 合并覆写/新增、非法配置拦截。"""
from __future__ import annotations

import pytest

from rp.common import RpError
from rp.gitdiff import collect_diff
from rp.rules import evaluate_rules, glob_match, load_ruleset


def test_glob_match_double_star_zero_and_multi_depth():
    assert glob_match("init.sql", "**/*.sql")
    assert glob_match("db/v1/init.sql", "**/*.sql")
    assert not glob_match("db/v1/init.sql.bak", "**/*.sql")
    assert glob_match("src/main/java/OrderEntity.java", "**/*Entity.java")


def test_builtin_rules_have_eight_materials_and_validate():
    rs = load_ruleset()
    ids = [m.id for m in rs.materials]
    assert ids == [
        "release_plan",
        "db_design",
        "detail_design",
        "api_doc",
        "review_checklist",
        "sql_scripts",
        "config_center",
        "admin_params",
    ]
    always_ids = [m.id for m in rs.materials if m.always]
    assert always_ids == ["release_plan"]


def test_trivial_change_only_triggers_release_plan(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/readme-typo")
    r.write("README.md", "# demo\nfix typo\n")
    r.commit("fix typo")

    rs = load_ruleset(r.path)
    matches = evaluate_rules(rs, collect_diff(r.path))
    assert list(matches.keys()) == ["release_plan"]


def test_sql_and_entity_trigger_sql_db_design_and_linked_review(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/db")
    r.write("db/migration/V2__add_col.sql", "ALTER TABLE t_order ADD COLUMN fee INT;\n")
    r.commit("add sql")

    rs = load_ruleset(r.path)
    matches = evaluate_rules(rs, collect_diff(r.path))
    assert "release_plan" in matches
    assert "sql_scripts" in matches
    assert "db_design" in matches
    assert "review_checklist" in matches  # linked to sql_scripts
    assert "config_center" not in matches


def test_api_config_admin_detail_rules_trigger_accurately(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/full")
    r.write(
        "src/main/java/com/acme/OrderController.java",
        "@RestController\npublic class OrderController {\n  @PostMapping(\"/orders\")\n  @PreAuthorize(\"hasAuthority('order:create')\")\n  void create() {}\n}\n",
    )
    r.write("src/main/resources/application-prod.yml", "order:\n  timeout: 3000\n")
    r.commit("add api config permission")

    rs = load_ruleset(r.path)
    matches = evaluate_rules(rs, collect_diff(r.path))
    assert "api_doc" in matches
    assert "detail_design" in matches  # added *Controller.java
    assert "config_center" in matches
    assert "admin_params" in matches  # @PreAuthorize
    assert "sql_scripts" not in matches


def test_test_files_excluded_from_triggering_prod_materials(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/tests-only")
    r.write(
        "src/test/java/com/acme/OrderControllerTest.java",
        "class OrderControllerTest {\n  // CREATE TABLE fake_t (id INT);\n  // @PostMapping(\"/fake\")\n}\n",
    )
    r.commit("add unit test")

    rs = load_ruleset(r.path)
    matches = evaluate_rules(rs, collect_diff(r.path))
    assert list(matches.keys()) == ["release_plan"]


def test_project_rules_override_extra_and_add_new_material(make_repo):
    r = make_repo(default_branch="main")
    r.write(
        ".release-prep/rules.toml",
        """
[[materials]]
id = "review_checklist"
enabled = false

[[materials]]
id = "config_center"
  [materials.when]
  extra_path_globs = ["**/custom-cfg/**"]

[[materials]]
id = "canary_plan"
name = "灰度发布方案"
category = "发布管控"
format = "xlsx"
  [materials.when]
  path_globs = ["**/payment/**"]
""",
    )
    r.commit("add project rules")
    r.checkout_new("feat/pay")
    r.write("custom-cfg/env.ini", "k=v\n")
    r.write("src/payment/PayCore.java", "class PayCore {}\n")
    r.commit("change payment and custom cfg")

    rs = load_ruleset(r.path)
    matches = evaluate_rules(rs, collect_diff(r.path))
    assert "review_checklist" not in matches
    assert "config_center" in matches
    assert "canary_plan" in matches


def test_invalid_regex_and_bad_link_fail_validation(make_repo):
    r = make_repo(default_branch="main")
    r.write(
        ".release-prep/rules.toml",
        """
[[materials]]
id = "bad_rx"
name = "非法正则"
  [materials.when]
  diff_regex = ["[unclosed"]
""",
    )
    with pytest.raises(RpError, match="正则表达式非法"):
        load_ruleset(r.path)

    r.write(
        ".release-prep/rules.toml",
        """
[[materials]]
id = "bad_link"
name = "坏联动"
  [materials.when]
  linked_materials = ["nonexistent_id"]
""",
    )
    with pytest.raises(RpError, match="不存在的 id"):
        load_ruleset(r.path)


def test_todo_file_path_traversal_rejected(make_repo):
    r = make_repo(default_branch="main")
    r.write(
        ".release-prep/rules.toml",
        """
[settings]
todo_file = "../escape.md"
""",
    )
    with pytest.raises(RpError, match="越出允许目录范围"):
        load_ruleset(r.path)
