"""gitdiff 模块测试：基线自动探测、降级模式、中文路径、重命名、二进制与未提交变更。"""
from __future__ import annotations

import pytest

from rp.common import RpError
from rp.gitdiff import collect_diff


def test_auto_detect_main_and_three_dot(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/order")
    r.write("src/OrderService.java", "public class OrderService {\n  void pay() {}\n}\n")
    r.commit("add order service")

    diff = collect_diff(r.path)
    assert diff.branch == "feat/order"
    assert diff.base_ref == "main"
    assert diff.compare_mode == "three_dot"
    assert len(diff.files) == 1
    assert diff.files[0].path == "src/OrderService.java"
    assert diff.files[0].status == "A"
    assert diff.files[0].added_count == 3


def test_auto_detect_master(make_repo):
    r = make_repo(default_branch="master")
    r.checkout_new("feat/pay")
    r.write("db/init.sql", "CREATE TABLE t_pay (id BIGINT);\n")
    r.commit("add sql")

    diff = collect_diff(r.path)
    assert diff.base_ref == "master"
    assert [f.path for f in diff.files] == ["db/init.sql"]


def test_on_main_branch_falls_back_to_head_parent(make_repo):
    r = make_repo(default_branch="main")
    r.write("a.sql", "ALTER TABLE t ADD COLUMN x INT;\n")
    r.commit("alter table")

    diff = collect_diff(r.path)
    assert diff.compare_mode == "head_parent"
    assert "HEAD~1" in diff.base_ref
    assert [f.path for f in diff.files] == ["a.sql"]


def test_no_main_or_master_requires_explicit_base(make_repo):
    r = make_repo(default_branch="develop")
    r.checkout_new("feat/x")
    r.write("x.txt", "hi\n")
    r.commit("add x")

    with pytest.raises(RpError, match="未找到默认基线分支"):
        collect_diff(r.path)

    diff = collect_diff(r.path, explicit_base="develop")
    assert diff.base_ref == "develop"
    assert [f.path for f in diff.files] == ["x.txt"]


def test_flag_injection_base_rejected(make_repo):
    r = make_repo(default_branch="main")
    with pytest.raises(RpError, match="不能以 '-' 开头"):
        collect_diff(r.path, explicit_base="--output=/tmp/pwn")


def test_chinese_path_rename_and_binary(make_repo):
    r = make_repo(default_branch="main", initial_files={"旧名称.txt": "line1\nline2\n"})
    r.checkout_new("feat/misc")
    (r.path / "旧名称.txt").unlink()
    r.write("新名称.txt", "line1\nline2\nline3\n")
    r.write_bytes("assets/logo.bin", b"\x00\x01\x02\x03\x04PNG")
    r.commit("rename and binary")

    diff = collect_diff(r.path)
    by_path = {f.path: f for f in diff.files}
    assert "新名称.txt" in by_path
    assert "assets/logo.bin" in by_path
    assert by_path["assets/logo.bin"].is_binary is True
    assert by_path["新名称.txt"].added_count == 1


def test_empty_repo_without_commits_raises_friendly_error(tmp_path):
    empty = tmp_path / "empty_repo"
    empty.mkdir()
    import subprocess
    subprocess.run(["git", "-C", str(empty), "init", "-b", "main"], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with pytest.raises(RpError, match="尚无任何提交"):
        collect_diff(empty)


def test_include_uncommitted_captures_working_tree_and_untracked(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/wip")
    r.write("a.txt", "committed\n")
    r.commit("first")
    r.write("untracked.sql", "CREATE TABLE u (id INT);\n")

    diff_committed = collect_diff(r.path, include_uncommitted=False)
    assert [f.path for f in diff_committed.files] == ["a.txt"]

    diff_wip = collect_diff(r.path, include_uncommitted=True)
    assert sorted(f.path for f in diff_wip.files) == ["a.txt", "untracked.sql"]
