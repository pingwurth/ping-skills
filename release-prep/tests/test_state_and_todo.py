"""state 与 RELEASE_TODO.md 分区渲染、手工勾选保留、二次变更复核与自定义区测试。"""
from __future__ import annotations

from rp.gitdiff import collect_diff
from rp.rules import evaluate_rules, load_ruleset
from rp.state import (
    load_state,
    merge_scan_into_state,
    parse_existing_todo,
    save_state,
    write_todo_file,
)


def _run_scan(repo_path):
    from rp.common import resolve_todo_path

    rs = load_ruleset(repo_path)
    diff = collect_diff(repo_path)
    matches = evaluate_rules(rs, diff)
    todo_path = resolve_todo_path(repo_path, rs.settings.todo_file)
    parsed = parse_existing_todo(todo_path)
    st = load_state(repo_path)
    merge_scan_into_state(st, rs, diff, matches, parsed)
    save_state(repo_path, st)
    todo_path, tpls = write_todo_file(repo_path, st, rs, custom_block=parsed.custom_block)
    return todo_path, st, tpls


def test_split_sections_preserve_manual_check_note_and_custom_block(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/cfg")
    r.write("src/main/resources/application.yml", "app:\n  mode: prod\n")
    r.commit("add config")

    todo_path, _, _ = _run_scan(r.path)
    text = todo_path.read_text(encoding="utf-8")
    assert "## 待完成（未完成）" in text
    assert "## 已完成" in text
    assert "<!-- rp:id=release_plan -->" in text
    assert "<!-- rp:id=config_center -->" in text

    # 用户手工勾选 config_center、添加备注并在自定义补充区手写一项
    edited = text.replace(
        "- [ ] **[配置与参数] 配置中心内容**（`xlsx`） <!-- rp:id=config_center -->",
        "- [x] **[配置与参数] 配置中心内容**（`xlsx`） <!-- rp:id=config_center -->\n  - 备注: 已发运维群确认",
    )
    edited += "\n- [ ] 联系 DBA 预约发版窗口\n"
    todo_path.write_text(edited, encoding="utf-8")

    # 再次运行 scan，验证已完成区与未完成区分开，且备注/自定义项完整保留
    todo_path, st, _ = _run_scan(r.path)
    assert st["items"]["config_center"]["status"] == "done"
    assert st["items"]["release_plan"]["status"] == "pending"

    new_text = todo_path.read_text(encoding="utf-8")
    pending_sec, done_sec = new_text.split("## 已完成", 1)
    assert "<!-- rp:id=release_plan -->" in pending_sec
    assert "<!-- rp:id=config_center -->" not in pending_sec
    assert "<!-- rp:id=config_center -->" in done_sec
    assert "已发运维群确认" in done_sec
    assert "联系 DBA 预约发版窗口" in new_text


def test_code_change_after_done_moves_item_back_for_review(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/sql")
    r.write("db/v1.sql", "CREATE TABLE t_a (id BIGINT);\n")
    r.commit("v1 sql")

    todo_path, _, _ = _run_scan(r.path)
    # 手工勾选 sql_scripts 完成
    txt = todo_path.read_text(encoding="utf-8")
    todo_path.write_text(
        txt.replace(
            "- [ ] **[数据库] SQL 脚本（DDL / DML）**（`sql`） <!-- rp:id=sql_scripts -->",
            "- [x] **[数据库] SQL 脚本（DDL / DML）**（`sql`） <!-- rp:id=sql_scripts -->",
        ),
        encoding="utf-8",
    )
    _, st1, _ = _run_scan(r.path)
    assert st1["items"]["sql_scripts"]["status"] == "done"

    # 提交完全无关文件改动：sql_scripts 保持已完成
    r.write("README.md", "# demo\nunrelated\n")
    r.commit("unrelated")
    _, st2, _ = _run_scan(r.path)
    assert st2["items"]["sql_scripts"]["status"] == "done"

    # 再次修改 SQL 文件：sql_scripts 必须回到待完成区并标 [代码已变更，需复核]
    r.write("db/v1.sql", "CREATE TABLE t_a (id BIGINT, name VARCHAR(64));\n")
    r.commit("add column")
    todo_path, st3, _ = _run_scan(r.path)
    assert st3["items"]["sql_scripts"]["status"] == "needs_review"
    new_text = todo_path.read_text(encoding="utf-8")
    pending_sec = new_text.split("## 已完成", 1)[0]
    assert "<!-- rp:id=sql_scripts -->" in pending_sec
    assert "[代码已变更，需复核]" in pending_sec

    # 用户复核后再次勾选 [x]，恢复到已完成区
    todo_path.write_text(
        new_text.replace(
            "- [ ] **[数据库] SQL 脚本（DDL / DML）**（`sql`） `[代码已变更，需复核]` <!-- rp:id=sql_scripts -->",
            "- [x] **[数据库] SQL 脚本（DDL / DML）**（`sql`） `[代码已变更，需复核]` <!-- rp:id=sql_scripts -->",
        ),
        encoding="utf-8",
    )
    _, st4, _ = _run_scan(r.path)
    assert st4["items"]["sql_scripts"]["status"] == "done"


def test_fenced_code_block_inside_custom_section_does_not_corrupt_checks(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/fence")
    r.write("README.md", "# updated\n")
    r.commit("update")

    todo_path, _, _ = _run_scan(r.path)
    txt = todo_path.read_text(encoding="utf-8")
    # 在自定义块内放带假锚点的代码块，确保不会污染主区块解析
    txt += "\n```markdown\n- [x] fake <!-- rp:id=release_plan -->\n```\n"
    todo_path.write_text(txt, encoding="utf-8")

    _, st, _ = _run_scan(r.path)
    assert st["items"]["release_plan"]["status"] == "pending"
