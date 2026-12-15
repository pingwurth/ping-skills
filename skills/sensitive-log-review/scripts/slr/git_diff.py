"""Git 变更范围与新增行号提取（git -C + 30s 超时 + -z 防路径转义 + 区分未跟踪与纯重命名）。"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

GIT_TIMEOUT_SECONDS = 30
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9._/@~^{}-]+$")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def validate_ref(ref: str) -> str:
    if not ref or ref.startswith("-") or not _SAFE_REF_RE.match(ref):
        raise ValueError(f"非法 Git 分支/引用名: {ref!r}")
    return ref


def run_git(repo: Path, args: list[str], *, text: bool = True) -> subprocess.CompletedProcess:
    cmd = ["git", "-C", str(repo), "-c", "core.quotepath=false", *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        timeout=GIT_TIMEOUT_SECONDS,
    )


def resolve_repo(repo_path: Path) -> Path:
    resolved = repo_path.resolve()
    if not resolved.is_dir():
        raise ValueError(f"目录不存在: {resolved}")
    proc = run_git(resolved, ["rev-parse", "--show-toplevel"])
    if proc.returncode != 0:
        raise ValueError(f"不是有效的 Git 仓库: {resolved}")
    return Path(proc.stdout.strip()).resolve()


def resolve_default_branch(repo: Path, requested: str | None) -> str:
    if requested:
        ref = validate_ref(requested)
        if run_git(repo, ["rev-parse", "--verify", "--quiet", ref]).returncode != 0:
            raise ValueError(f"Git 引用不存在: {ref}")
        return ref
    # 1. 优先尝试远端默认分支符号引用
    sym = run_git(repo, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    if sym.returncode == 0 and sym.stdout.strip():
        candidate = sym.stdout.strip()
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    # 2. 常见默认分支（绝不静默回退到 HEAD~1）
    for candidate in ("origin/main", "main", "origin/master", "master"):
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    raise ValueError("无法自动探测对比基准分支（未找到 origin/HEAD、main 或 master），请通过 --branch 显式指定")


def resolve_diff_base(repo: Path, base_ref: str) -> str:
    """解析与 HEAD 的共同祖先（merge-base），避免分支落后主干时把主干新提交反向计入本分支改动。"""
    proc = run_git(repo, ["merge-base", base_ref, "HEAD"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return base_ref


def get_changed_java_files(repo: Path, base_ref: str) -> tuple[list[str], set[str]]:
    """返回 (变更 .java 相对路径列表, 未跟踪 .java 相对路径集合)。"""
    diff_base = resolve_diff_base(repo, base_ref)
    proc = run_git(
        repo,
        ["diff", "--name-only", "--diff-filter=ACMR", "-z", diff_base, "--"],
        text=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git diff 失败: {err}")
    raw = proc.stdout.decode("utf-8", errors="replace")
    files = [p.replace("\\", "/") for p in raw.split("\0") if p and p.endswith(".java")]

    untracked_set: set[str] = set()
    untracked = run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"], text=False)
    if untracked.returncode == 0:
        for p in untracked.stdout.decode("utf-8", errors="replace").split("\0"):
            if p and p.endswith(".java"):
                norm = p.replace("\\", "/")
                untracked_set.add(norm)
                if norm not in files:
                    files.append(norm)
    return sorted(files), untracked_set


def get_added_line_numbers(repo: Path, base_ref: str) -> dict[str, set[int]]:
    """一次 git diff -U0 批量提取每个 .java 文件的新增/修改行号集合（1-indexed）。"""
    diff_base = resolve_diff_base(repo, base_ref)
    proc = run_git(
        repo,
        ["diff", "-U0", "--diff-filter=ACMR", diff_base, "--", "*.java"],
        text=True,
    )
    if proc.returncode != 0:
        raise ValueError(f"git diff -U0 失败: {proc.stderr.strip()}")

    added: dict[str, set[int]] = {}
    current_file: str | None = None
    hunk_lines_left = 0
    for line in proc.stdout.splitlines():
        if hunk_lines_left > 0 and line[:1] in (" ", "+", "-"):
            hunk_lines_left -= 1               # hunk 内的行：内容形如 "++ b/x.java" 的新增行不是文件头
            continue
        if line.startswith("+++ b/"):
            current_file = line[6:].replace("\\", "/")
            added.setdefault(current_file, set())
        elif line.startswith("@@ ") and current_file is not None:
            m = _HUNK_RE.match(line)
            if not m:
                continue
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            new_count = int(m.group(4)) if m.group(4) is not None else 1
            hunk_lines_left = old_count + new_count
            start = int(m.group(3))
            count = new_count
            if count > 0:
                added[current_file].update(range(start, start + count))
    return added


def is_path_changed_since(repo: Path, base_ref: str, rel_path: str) -> bool:
    """路径相对 base_ref 有差异（含未提交改动），或是未跟踪的新文件 → True。"""
    if run_git(repo, ["diff", "--quiet", base_ref, "--", rel_path]).returncode == 1:
        return True
    return bool(run_git(repo, ["ls-files", "--others", "--exclude-standard", "--", rel_path]).stdout.strip())
