"""post-commit hook 安全安装、保留原脚本、真实提交自动触发与卸载测试。"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from rp.hooks import MARKER_BEGIN, MARKER_END, hook_status, install_hook, uninstall_hook

RP_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rp.py"


def test_install_preserves_existing_hook_and_uninstall_cleans_only_block(make_repo):
    r = make_repo(default_branch="main")
    hook_file = r.path / ".git" / "hooks" / "post-commit"
    hook_file.write_text("#!/usr/bin/env sh\necho USER_ORIGINAL_HOOK\n", encoding="utf-8")
    if os.name != "nt":
        hook_file.chmod(hook_file.stat().st_mode | stat.S_IXUSR)

    res1 = install_hook(r.path, RP_SCRIPT)
    assert res1["action"] == "appended"
    text = hook_file.read_text(encoding="utf-8")
    assert "echo USER_ORIGINAL_HOOK" in text
    assert MARKER_BEGIN in text and MARKER_END in text

    # 幂等重装
    res2 = install_hook(r.path, RP_SCRIPT)
    assert res2["action"] == "updated"
    assert hook_file.read_text(encoding="utf-8").count(MARKER_BEGIN) == 1

    st = hook_status(r.path)
    assert st["installed"] is True
    assert st["has_other_content"] is True

    # 卸载只删标记块，原内容完好无损
    res3 = uninstall_hook(r.path)
    assert res3["action"] == "removed_block"
    remaining = hook_file.read_text(encoding="utf-8")
    assert "echo USER_ORIGINAL_HOOK" in remaining
    assert MARKER_BEGIN not in remaining


def test_real_git_commit_triggers_post_commit_hook_and_creates_todo(make_repo):
    r = make_repo(default_branch="main")
    install_hook(r.path, RP_SCRIPT)
    r.checkout_new("feat/hook-live")
    r.write("db/V10__init.sql", "INSERT INTO sys_dict VALUES (1, 'ok');\n")
    r.commit("commit with hook")

    todo_file = r.out_dir / "RELEASE_TODO.md"
    assert todo_file.is_file()
    content = todo_file.read_text(encoding="utf-8")
    assert "<!-- rp:id=sql_scripts -->" in content
    assert "<!-- rp:id=release_plan -->" in content

    # 干净卸载后删除空 hook 文件
    res = uninstall_hook(r.path)
    assert res["action"] == "removed_file"
    assert not (r.path / ".git" / "hooks" / "post-commit").exists()
