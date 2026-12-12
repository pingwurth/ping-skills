"""Git 基线探测与确定性 diff 采集解析。"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import RpError, norm_rel, sha256_text

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DEFAULT_BASE_CANDIDATES = ("origin/main", "main", "origin/master", "master")
GIT_TIMEOUT_SEC = 60
MAX_LINES_PER_FILE = 2000
MAX_TOTAL_LINES = 20000
MAX_UNTRACKED_BYTES = 2 * 1024 * 1024  # 2 MiB，防超大未跟踪文件耗尽内存

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_C_ESCAPES = {
    "a": b"\a",
    "b": b"\b",
    "f": b"\f",
    "n": b"\n",
    "r": b"\r",
    "t": b"\t",
    "v": b"\v",
    "\\": b"\\",
    '"': b'"',
}


@dataclass
class ChangedFile:
    path: str
    status: str  # A, M, D, R, C, T, U
    old_path: str = ""
    added_lines: list[tuple[int, str]] = field(default_factory=list)
    removed_lines: list[tuple[int, str]] = field(default_factory=list)
    added_count: int = 0
    removed_count: int = 0
    is_binary: bool = False
    truncated: bool = False
    _stream_hasher: Any = field(default=None, repr=False, compare=False)

    def feed_digest_line(self, sign: str, line_no: int, text: str) -> None:
        """增量更新完整行级哈希（不受行存储截断上限影响，防止 300+ 行碰撞）。"""
        if self._stream_hasher is None:
            self._stream_hasher = hashlib.sha256()
        self._stream_hasher.update(f"{sign}{line_no}:{text}\n".encode("utf-8", errors="replace"))

    def feed_digest_bytes(self, payload: bytes) -> None:
        if self._stream_hasher is None:
            self._stream_hasher = hashlib.sha256()
        self._stream_hasher.update(payload)

    def content_digest(self) -> str:
        """用于检测单文件改动是否继续变化的确定性摘要（覆盖全量变更行）。"""
        meta = f"{self.status}:{self.path}:{self.old_path}:{self.is_binary}:{self.added_count}:{self.removed_count}"
        if self._stream_hasher is not None:
            body_hex = self._stream_hasher.hexdigest()
            return sha256_text(f"{meta}\n{body_hex}")[:16]
        parts = [meta]
        for ln, txt in self.added_lines:
            parts.append(f"+{ln}:{txt}")
        for ln, txt in self.removed_lines:
            parts.append(f"-{ln}:{txt}")
        return sha256_text("\n".join(parts))[:16]


@dataclass
class DiffResult:
    repo: Path
    branch: str
    head_sha: str
    base_ref: str
    base_sha: str
    compare_mode: str  # three_dot | head_parent | initial_commit | working_tree
    files: list[ChangedFile]
    note: str = ""
    truncated: bool = False

    @property
    def truncated_files(self) -> list[str]:
        return [f.path for f in self.files if f.truncated]


def _git_exe() -> str:
    """仅从 PATH 解析 git，避免从当前目录误启动恶意同名文件。"""
    exe = shutil.which("git", path=os.environ.get("PATH", ""))
    if not exe:
        raise RpError("未在 PATH 中找到 git 可执行文件", "请确认已安装 git 并配置 PATH")
    return exe


def run_git(repo: Path, args: list[str], timeout: int = GIT_TIMEOUT_SEC) -> subprocess.CompletedProcess[bytes]:
    cmd = [_git_exe(), "-C", str(repo), "-c", "core.quotepath=false", *args]
    try:
        return subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RpError(f"git 命令执行超时 ({timeout}s): git {' '.join(args)}") from exc
    except OSError as exc:
        raise RpError(f"执行 git 失败: {exc}") from exc


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def resolve_repo(repo_arg: str | Path) -> Path:
    path = Path(repo_arg).resolve()
    if not path.exists():
        raise RpError(f"仓库路径不存在: {path}")
    res = run_git(path, ["rev-parse", "--show-toplevel"])
    if res.returncode != 0:
        raise RpError(
            f"目录不是有效的 Git 仓库: {path}",
            "请传入 Git 仓库目录（--repo <path>）",
        )
    return Path(_decode(res.stdout).strip()).resolve()


def _validate_ref_arg(ref: str) -> str:
    cleaned = ref.strip()
    if not cleaned:
        raise RpError("基线分支名不能为空")
    if cleaned.startswith("-"):
        raise RpError(f"非法的 Git 引用名（不能以 '-' 开头）: {cleaned}")
    return cleaned


def _rev_parse(repo: Path, ref: str) -> str | None:
    res = run_git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if res.returncode != 0:
        return None
    sha = _decode(res.stdout).strip()
    return sha or None


def _current_branch(repo: Path, head_sha: str) -> str:
    res = run_git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if res.returncode == 0:
        name = _decode(res.stdout).strip()
        if name:
            return name
    return f"HEAD@{head_sha[:7]}"


def resolve_base(
    repo: Path,
    explicit_base: str = "",
    config_base: str = "",
) -> tuple[str, str, str, str]:
    """解析基线，返回 (base_ref, base_sha, compare_mode, note)。"""
    head_sha = _rev_parse(repo, "HEAD")
    if not head_sha:
        raise RpError(
            "当前仓库尚无任何提交（HEAD 不存在）",
            "请先完成至少一次 git commit 后再运行扫描",
        )

    if explicit_base:
        ref = _validate_ref_arg(explicit_base)
        sha = _rev_parse(repo, ref)
        if not sha:
            raise RpError(f"指定的基线引用不存在: {ref}", "请通过 --base 指定有效分支或 commit")
        return _finalize_base(repo, ref, sha, head_sha, is_explicit=True)

    if config_base:
        ref = _validate_ref_arg(config_base)
        sha = _rev_parse(repo, ref)
        if not sha:
            raise RpError(
                f"规则配置 settings.base_branch='{ref}' 不存在或无法解析",
                "请修正 .release-prep/rules.toml 中的 base_branch，先 git fetch，或通过 --base 覆盖",
            )
        return _finalize_base(repo, ref, sha, head_sha, is_explicit=False)

    for cand in DEFAULT_BASE_CANDIDATES:
        sha = _rev_parse(repo, cand)
        if sha:
            return _finalize_base(repo, cand, sha, head_sha, is_explicit=False)

    raise RpError(
        "未找到默认基线分支（origin/main、main、origin/master、master）",
        "请通过 --base <分支名> 指定对比基线，或在 .release-prep/rules.toml 中设置 base_branch",
    )


def _finalize_base(
    repo: Path,
    ref: str,
    ref_sha: str,
    head_sha: str,
    is_explicit: bool,
) -> tuple[str, str, str, str]:
    """确定 merge-base；当 HEAD 与基线指向同一提交时优雅降级到 HEAD~1 或空树。"""
    if ref_sha == head_sha and not is_explicit:
        parent_sha = _rev_parse(repo, "HEAD~1")
        if parent_sha:
            return (
                f"{ref} (HEAD~1)",
                parent_sha,
                "head_parent",
                f"当前位于基线 {ref} 上，已自动降级对比最近一次提交 (HEAD~1..HEAD)",
            )
        return (
            f"{ref} (empty-tree)",
            EMPTY_TREE_SHA,
            "initial_commit",
            f"当前位于基线 {ref} 首次提交，已对比初始空树",
        )

    mb_res = run_git(repo, ["merge-base", ref, "HEAD"])
    if mb_res.returncode == 0:
        mb_sha = _decode(mb_res.stdout).strip()
        if mb_sha:
            return ref, mb_sha, "three_dot", ""

    # 无共同祖先时直接以 ref_sha 作为基线对比
    return ref, ref_sha, "three_dot", f"未找到与 {ref} 的共同祖先，已直接对比 {ref}..HEAD"


def _parse_name_status(raw: bytes) -> list[ChangedFile]:
    """解析 `git diff --name-status -M -z` 输出，兼容空格与中文文件名。"""
    tokens = raw.split(b"\x00")
    files: list[ChangedFile] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = _decode(tokens[i]).strip()
        i += 1
        if not tok:
            continue
        code = tok[0]
        if code in ("R", "C"):
            if i + 1 >= n:
                break
            old_p = norm_rel(_decode(tokens[i]))
            new_p = norm_rel(_decode(tokens[i + 1]))
            i += 2
            files.append(ChangedFile(path=new_p, status=code, old_path=old_p))
        else:
            if i >= n:
                break
            p = norm_rel(_decode(tokens[i]))
            i += 1
            files.append(ChangedFile(path=p, status=code))
    return files


def _unescape_git_cquote(raw: str) -> str:
    """还原 git diff 头部的 C-style 转义路径（含 \\"、\\\\、\\t 与 \\ooo 八进制字节）。"""
    s = raw.strip()
    if not (len(s) >= 2 and s[0] == '"' and s[-1] == '"'):
        return s
    inner = s[1:-1]
    buf = bytearray()
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in _C_ESCAPES:
                buf.extend(_C_ESCAPES[nxt])
                i += 2
                continue
            if i + 3 < n and all(c in "01234567" for c in inner[i + 1 : i + 4]):
                buf.append(int(inner[i + 1 : i + 4], 8))
                i += 4
                continue
        buf.extend(ch.encode("utf-8"))
        i += 1
    return buf.decode("utf-8", errors="replace")


def _strip_diff_prefix(raw_path: str) -> str:
    p = _unescape_git_cquote(raw_path)
    if p.startswith("a/") or p.startswith("b/"):
        p = p[2:]
    return norm_rel(p)


def _attach_patch_lines(files: list[ChangedFile], patch_text: str) -> tuple[bool, int]:
    """将 unified=0 diff 的增删行挂接到对应 ChangedFile，返回 (是否总截断, 已存行数)。"""
    by_path: dict[str, ChangedFile] = {f.path: f for f in files}
    by_old: dict[str, ChangedFile] = {f.old_path: f for f in files if f.old_path}

    cur: ChangedFile | None = None
    old_line = 0
    new_line = 0
    total_stored = 0
    global_truncated = False

    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            cur = None
            old_line = 0
            new_line = 0
            continue

        if line.startswith("rename to "):
            cand = norm_rel(_unescape_git_cquote(line[len("rename to ") :].strip()))
            if cand in by_path:
                cur = by_path[cand]
            continue

        if line.startswith("--- "):
            p_old = line[4:].strip()
            if p_old != "/dev/null":
                cand = _strip_diff_prefix(p_old)
                if cur is None and cand in by_path:
                    cur = by_path[cand]
                elif cur is None and cand in by_old:
                    cur = by_old[cand]
            continue

        if line.startswith("+++ "):
            p_new = line[4:].strip()
            if p_new != "/dev/null":
                cand = _strip_diff_prefix(p_new)
                if cand in by_path:
                    cur = by_path[cand]
            continue

        if line.startswith("Binary files ") or line.startswith("GIT binary patch"):
            if cur is not None:
                cur.is_binary = True
            else:
                m = re.match(r"^Binary files (.+) and (.+) differ$", line)
                if m:
                    p2 = _strip_diff_prefix(m.group(2))
                    p1 = _strip_diff_prefix(m.group(1))
                    target = by_path.get(p2) or by_path.get(p1)
                    if target is not None:
                        target.is_binary = True
            continue

        m_hunk = HUNK_RE.match(line)
        if m_hunk:
            old_line = int(m_hunk.group(1))
            new_line = int(m_hunk.group(3))
            continue

        if cur is None or cur.is_binary:
            continue

        if line.startswith("+") and not line.startswith("+++"):
            text = line[1:]
            cur.added_count += 1
            cur.feed_digest_line("+", new_line, text)
            if len(cur.added_lines) < MAX_LINES_PER_FILE and total_stored < MAX_TOTAL_LINES:
                cur.added_lines.append((new_line, text))
                total_stored += 1
            else:
                cur.truncated = True
                if total_stored >= MAX_TOTAL_LINES:
                    global_truncated = True
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            text = line[1:]
            cur.removed_count += 1
            cur.feed_digest_line("-", old_line, text)
            if len(cur.removed_lines) < MAX_LINES_PER_FILE and total_stored < MAX_TOTAL_LINES:
                cur.removed_lines.append((old_line, text))
                total_stored += 1
            else:
                cur.truncated = True
                if total_stored >= MAX_TOTAL_LINES:
                    global_truncated = True
            old_line += 1
        elif line.startswith(" "):
            old_line += 1
            new_line += 1

    return global_truncated, total_stored


def _collect_untracked(
    repo: Path,
    existing_paths: set[str],
    initial_stored: int = 0,
) -> tuple[list[ChangedFile], bool]:
    """仅在 --include-uncommitted 开启时采集未跟踪文件（带大小与总行数上限保护）。"""
    res = run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"])
    if res.returncode != 0:
        return [], False
    out: list[ChangedFile] = []
    total_stored = initial_stored
    any_truncated = False

    for raw in res.stdout.split(b"\x00"):
        p = norm_rel(_decode(raw))
        if not p or p in existing_paths:
            continue
        full = repo / p
        if not full.is_file():
            continue
        cf = ChangedFile(path=p, status="A")
        try:
            st = full.stat()
            if st.st_size > MAX_UNTRACKED_BYTES:
                cf.is_binary = True
                cf.truncated = True
                any_truncated = True
                with open(full, "rb") as fh:
                    head_chunk = fh.read(4096)
                cf.feed_digest_bytes(f"size={st.st_size}:".encode("ascii") + head_chunk)
                out.append(cf)
                continue
            data = full.read_bytes()
        except OSError:
            continue
        if b"\x00" in data[:4096]:
            cf.is_binary = True
            cf.feed_digest_bytes(data[:4096])
        else:
            lines = data.decode("utf-8", errors="replace").splitlines()
            cf.added_count = len(lines)
            for idx, txt in enumerate(lines, start=1):
                cf.feed_digest_line("+", idx, txt)
                if len(cf.added_lines) < MAX_LINES_PER_FILE and total_stored < MAX_TOTAL_LINES:
                    cf.added_lines.append((idx, txt))
                    total_stored += 1
                else:
                    cf.truncated = True
                    any_truncated = True
        out.append(cf)
    return out, any_truncated


def collect_diff(
    repo: Path,
    explicit_base: str = "",
    config_base: str = "",
    include_uncommitted: bool = False,
) -> DiffResult:
    """采集基线到 HEAD（或工作区）的完整确定性 diff。"""
    base_ref, base_sha, compare_mode, note = resolve_base(repo, explicit_base, config_base)
    head_sha = _rev_parse(repo, "HEAD")
    if not head_sha:
        raise RpError("当前仓库尚无任何提交（HEAD 不存在）", "请先完成至少一次 git commit 后再运行扫描")
    branch = _current_branch(repo, head_sha)

    if include_uncommitted:
        diff_args = [base_sha]
        compare_mode = "working_tree"
    else:
        diff_args = [base_sha, "HEAD"]

    ns_res = run_git(repo, ["diff", "--name-status", "-M", "-z", "--no-ext-diff", "--no-textconv", *diff_args])
    if ns_res.returncode != 0:
        raise RpError(f"git diff --name-status 失败: {_decode(ns_res.stderr).strip()}")
    files = _parse_name_status(ns_res.stdout)

    patch_res = run_git(
        repo,
        ["diff", "-M", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv", *diff_args],
    )
    if patch_res.returncode != 0:
        raise RpError(f"git diff 补丁读取失败: {_decode(patch_res.stderr).strip()}")
    global_truncated, stored_lines = _attach_patch_lines(files, _decode(patch_res.stdout))

    untracked_truncated = False
    if include_uncommitted:
        seen = {f.path for f in files}
        extra_files, untracked_truncated = _collect_untracked(repo, seen, initial_stored=stored_lines)
        files.extend(extra_files)

    files.sort(key=lambda item: item.path)
    is_truncated = global_truncated or untracked_truncated or any(f.truncated for f in files)
    return DiffResult(
        repo=repo,
        branch=branch,
        head_sha=head_sha,
        base_ref=base_ref,
        base_sha=base_sha,
        compare_mode=compare_mode,
        files=files,
        note=note,
        truncated=is_truncated,
    )
