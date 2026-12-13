"""pytest 共享 fixture：将 scripts/ 加入 sys.path，并提供真实临时 git 仓库工厂。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable

import pytest

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def git_run(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return res.stdout.strip()


class GitRepoHelper:
    """便捷操作真实临时 git 仓库的测试助手。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.out_dir = path / "docs" / "agentspace" / "release-prep"

    def write(self, rel: str, content: str) -> Path:
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def write_bytes(self, rel: str, data: bytes) -> Path:
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def commit(self, msg: str = "commit") -> str:
        git_run(self.path, "add", "-A")
        git_run(self.path, "commit", "-m", msg)
        return git_run(self.path, "rev-parse", "HEAD")

    def checkout_new(self, branch: str) -> None:
        git_run(self.path, "checkout", "-b", branch)

    def git(self, *args: str) -> str:
        return git_run(self.path, *args)


@pytest.fixture
def make_repo(tmp_path: Path, monkeypatch) -> Callable[..., GitRepoHelper]:
    monkeypatch.delenv("RP_OUTPUT_DIR", raising=False)
    counter = {"n": 0}

    def _factory(default_branch: str = "main", initial_files: dict[str, str] | None = None) -> GitRepoHelper:
        counter["n"] += 1
        repo_dir = tmp_path / f"repo_{counter['n']}"
        repo_dir.mkdir(parents=True)
        git_run(repo_dir, "init", "-b", default_branch)
        git_run(repo_dir, "config", "user.name", "Test User")
        git_run(repo_dir, "config", "user.email", "test@example.com")
        helper = GitRepoHelper(repo_dir)
        files = initial_files or {"README.md": "# demo\n"}
        for rel, body in files.items():
            helper.write(rel, body)
        helper.commit("init")
        monkeypatch.chdir(repo_dir)
        return helper

    return _factory
