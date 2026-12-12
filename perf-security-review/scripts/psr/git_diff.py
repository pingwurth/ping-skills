"""Git 仓库与变更集提取（merge-base diff、重命名映射、删除文件集、新增行号、基线文件读取）。"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

GIT_TIMEOUT_SECONDS = 30
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9._/@~^{}-]+$")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

SCAN_EXTENSIONS = frozenset({
    ".java",
    ".xml",
    ".sql",
    ".yml",
    ".yaml",
    ".properties",
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".env",
    ".conf",
    ".ini",
    ".sh",
})

_SKIP_DIR_NAMES = frozenset({
    ".git",
    "node_modules",
    "target",
    "build",
    "dist",
    "out",
    ".gradle",
    ".idea",
    ".vscode",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "venv",
    "vendor",
    ".codegraph",
    ".repowise",
    ".pwiki",
})


@dataclass
class DiffSnapshot:
    base_ref: str
    diff_base: str
    changed_files: list[str] = field(default_factory=list)
    deleted_files: list[str] = field(default_factory=list)
    renames: dict[str, str] = field(default_factory=dict)          # new_rel -> old_rel
    untracked_files: set[str] = field(default_factory=set)
    added_lines_map: dict[str, set[int]] = field(default_factory=dict)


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
    sym = run_git(repo, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    if sym.returncode == 0 and sym.stdout.strip():
        candidate = sym.stdout.strip()
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    for candidate in ("origin/main", "main", "origin/master", "master"):
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    raise ValueError("无法自动探测对比基准分支（未找到 origin/HEAD、main 或 master），请通过 --branch 显式指定")


def resolve_diff_base(repo: Path, base_ref: str) -> str:
    """解析与 HEAD 的共同祖先（merge-base），避免分支落后主干时误报主干新增代码。"""
    proc = run_git(repo, ["merge-base", base_ref, "HEAD"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return base_ref


def is_scannable_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    if name == ".env" or name.startswith(".env."):
        return True
    if any(name.endswith(suf) for suf in (".min.js", ".min.cjs", ".min.mjs", ".bundle.js")):
        return False
    suffix = Path(name).suffix.lower()
    return suffix in SCAN_EXTENSIONS


def is_test_file(rel: str) -> bool:
    rel_posix = rel.replace("\\", "/")
    norm = "/" + rel_posix.lstrip("/").lower()
    if any(seg in norm for seg in ("/src/test/", "/test/", "/tests/", "/__tests__/", "/test-fixtures/", "/fixtures/")):
        return True
    orig_fname = rel_posix.rsplit("/", 1)[-1]
    fname_lower = orig_fname.lower()
    # Java 测试命名必须按原大小写匹配，避免误排 Edit.java / Submit.java / Latest.java / Audit.java
    if orig_fname.endswith(("Test.java", "Tests.java", "IT.java")):
        return True
    if fname_lower.startswith("test_") and fname_lower.endswith(".py"):
        return True
    if any(fname_lower.endswith(suf) for suf in (".test.js", ".test.ts", ".test.jsx", ".test.tsx", ".spec.js", ".spec.ts", ".spec.jsx", ".spec.tsx")):
        return True
    return False


def _unquote_git_path(raw_path: str) -> str:
    """还原 git diff +++ 头部中的 C-style 转义路径，并去掉含空格路径尾部的制表符。"""
    s = raw_path.rstrip("\t")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        buf = bytearray()
        i = 0
        n = len(inner)
        esc_map = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
        while i < n:
            if inner[i] == "\\" and i + 1 < n:
                nxt = inner[i + 1]
                if nxt in esc_map:
                    buf.append(esc_map[nxt])
                    i += 2
                    continue
                if nxt in "01234567" and i + 3 < n and all(c in "01234567" for c in inner[i + 1:i + 4]):
                    buf.append(int(inner[i + 1:i + 4], 8))
                    i += 4
                    continue
            buf.extend(inner[i].encode("utf-8"))
            i += 1
        s = buf.decode("utf-8", errors="replace")
    if s.startswith("b/"):
        s = s[2:]
    return s.replace("\\", "/")


def _parse_name_status_z(raw: bytes) -> tuple[list[str], list[str], dict[str, str]]:
    """解析 git diff --name-status -z -M 的 NUL 分隔输出。"""
    tokens = raw.decode("utf-8", errors="replace").split("\0")
    changed: list[str] = []
    deleted: list[str] = []
    renames: dict[str, str] = {}
    idx = 0
    n = len(tokens)
    while idx < n:
        status = tokens[idx]
        idx += 1
        if not status:
            continue
        code = status[0]
        if code in ("R", "C"):
            if idx + 1 >= n:
                break
            old_p = tokens[idx].replace("\\", "/")
            new_p = tokens[idx + 1].replace("\\", "/")
            idx += 2
            if new_p and is_scannable_file(new_p):
                changed.append(new_p)
                if code == "R" and old_p:
                    renames[new_p] = old_p
        else:
            if idx >= n:
                break
            path = tokens[idx].replace("\\", "/")
            idx += 1
            if not path or not is_scannable_file(path):
                continue
            if code == "D":
                deleted.append(path)
            elif code in ("A", "M", "T", "U"):
                changed.append(path)
    return changed, deleted, renames


def _parse_added_lines(diff_text: str) -> dict[str, set[int]]:
    added_map: dict[str, set[int]] = {}
    cur_file: str | None = None
    in_header = True
    for line in diff_text.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        if line.startswith("diff --git "):
            cur_file = None
            in_header = True
            continue
        if in_header and line.startswith("+++ "):
            target = line[4:]
            if target.strip() == "/dev/null":
                cur_file = None
            else:
                cur_file = _unquote_git_path(target)
                added_map.setdefault(cur_file, set())
            continue
        if cur_file is None:
            continue
        m = _HUNK_RE.match(line)
        if m:
            in_header = False
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            if count > 0:
                added_map[cur_file].update(range(start, start + count))
    return added_map


def collect_diff(repo: Path, base_ref: str) -> DiffSnapshot:
    diff_base = resolve_diff_base(repo, base_ref)
    proc = run_git(repo, ["diff", "--name-status", "-z", "-M", diff_base, "--"], text=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git diff 失败: {err}")

    changed, deleted, renames = _parse_name_status_z(proc.stdout)

    untracked_set: set[str] = set()
    ut = run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"], text=False)
    if ut.returncode == 0:
        for p in ut.stdout.decode("utf-8", errors="replace").split("\0"):
            norm = p.replace("\\", "/")
            if norm and is_scannable_file(norm):
                untracked_set.add(norm)
                changed.append(norm)

    changed_dedup = sorted(set(changed))
    deleted_dedup = sorted(set(deleted))

    added_map: dict[str, set[int]] = {}
    tracked_set = {f for f in changed_dedup if f not in untracked_set}
    if tracked_set:
        # 绝不传单边 pathspec 限制，否则 git diff -M 看不到旧路径会把纯重命名误判为整文件新增；包含 T/U 防止类型变更被漏扫
        dproc = run_git(
            repo,
            ["diff", "-U0", "-M", "--diff-filter=ACMRTU", diff_base, "--"],
            text=True,
        )
        if dproc.returncode != 0:
            err = (dproc.stderr or "").strip()
            raise RuntimeError(f"git diff -U0 失败: {err}")
        parsed = _parse_added_lines(dproc.stdout)
        for k, v in parsed.items():
            if k in tracked_set:
                added_map[k] = v

    return DiffSnapshot(
        base_ref=base_ref,
        diff_base=diff_base,
        changed_files=changed_dedup,
        deleted_files=deleted_dedup,
        renames=renames,
        untracked_files=untracked_set,
        added_lines_map=added_map,
    )


def collect_all_scannable_files(repo: Path) -> list[str]:
    """全量收集仓库内的可扫描文件，安全跳过指向仓库外的符号链接。"""
    root = repo.resolve()
    result: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES]
        cur = Path(dirpath)
        for fname in filenames:
            fp = cur / fname
            if fp.is_symlink():
                try:
                    fp.resolve().relative_to(root)
                except (OSError, ValueError):
                    continue
            try:
                rel = fp.relative_to(root).as_posix()
            except ValueError:
                continue
            if is_scannable_file(rel):
                result.append(rel)
    return sorted(result)


def read_file_at_ref(repo: Path, ref: str, rel_path: str) -> str | None:
    """通过 git show <ref>:<rel_path> 读取基线文件内容；不存在返回 None。"""
    proc = run_git(repo, ["show", f"{ref}:{rel_path}"], text=True)
    if proc.returncode != 0:
        return None
    return proc.stdout
