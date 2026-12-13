"""将 perf-security-review/scripts 加入 sys.path，并提供临时 Git 仓库辅助夹具。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def git_run(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def make_git_repo(tmp_path: Path):
    """工厂夹具：初始化一个含 main 分支的最小 Git 仓库。"""
    def _factory(name: str = "demo-repo", initial_files: dict[str, str] | None = None, branch: str = "main") -> Path:
        repo = tmp_path / name
        repo.mkdir(parents=True, exist_ok=True)
        git_run(repo, "init", "-b", branch)
        git_run(repo, "config", "user.email", "ci@example.com")
        git_run(repo, "config", "user.name", "CI Bot")
        files = initial_files if initial_files is not None else {"README.md": "# demo\n"}
        for rel, content in files.items():
            fp = repo / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        git_run(repo, "add", ".")
        git_run(repo, "commit", "-m", "init")
        return repo
    return _factory
