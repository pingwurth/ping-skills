"""git 通道: 可执行文件只按 PATH 解析(不搜当前目录), 失败不抛异常。

Windows 的 CreateProcess 对不带目录的可执行名先搜父进程的当前目录: 宿主在被审仓库根下
跑本脚本时, 仓库里放一个同名的 git / gh 就会顶替真的。本机是 POSIX, 只能锁住解析规则。
"""

from __future__ import annotations

from crp import gitops


def test_可执行文件只按PATH解析_不搜当前目录(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "bin").mkdir()
    for directory in (repo, tmp_path / "bin"):
        for name in ("git", "gh"):
            fake = directory / name
            fake.write_text(f"#!/bin/sh\necho {name}\n", encoding="utf-8")
            fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.chdir(repo)                              # 宿主就在被审仓库根下
    assert gitops._on_path("git") == str(tmp_path / "bin" / "git")
    assert gitops.run(["rev-parse"], repo) == (True, "git")
    assert gitops.run_argv(["gh", "pr", "view"], repo) == (True, "gh")     # gh 同样只认 PATH 上的
    assert gitops._on_path("bin/tool") == "bin/tool"      # 自带目录的不动
    monkeypatch.setenv("PATH", str(tmp_path / "not-on-disk"))
    assert gitops._on_path("gh") is None                            # PATH 上没有: 不退回裸名
    assert gitops.run_argv(["gh", "pr", "view"], repo) == (False, "")      # PATH 上没有: 由调用方按失败处理
