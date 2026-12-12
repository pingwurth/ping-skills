"""可选 git post-commit 钩子管理：shebang 校验、原字节/行尾保真、heredoc 感知标记块、跨平台 Python 回退。"""
from __future__ import annotations

import os
import re
import shlex
import stat
import sys
from pathlib import Path
from typing import Any

from .common import RpError, atomic_write_bytes
from .gitdiff import run_git

MARKER_BEGIN_B = b"# >>> release-prep-hook >>>"
MARKER_END_B = b"# <<< release-prep-hook <<<"
MARKER_BEGIN = MARKER_BEGIN_B.decode("ascii")
MARKER_END = MARKER_END_B.decode("ascii")

POSIX_SHELLS = {"sh", "bash", "dash", "ash", "zsh", "ksh", "mksh"}
HEREDOC_RE = re.compile(rb"<<(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z0-9_.-]+))")


def resolve_hooks_dir(repo: Path) -> Path:
    """通过 git rev-parse --git-path hooks 定位真实 hooks 目录（兼容 worktree 与 core.hooksPath）。"""
    res = run_git(repo, ["rev-parse", "--git-path", "hooks"])
    if res.returncode != 0:
        raise RpError("无法定位当前仓库的 git hooks 目录")
    raw = res.stdout.decode("utf-8", errors="replace").strip()
    path = Path(raw)
    if not path.is_absolute():
        path = (repo / path).resolve()
    return path


def _detect_eol(raw: bytes) -> bytes:
    return b"\r\n" if b"\r\n" in raw else b"\n"


def _check_shell_shebang(raw: bytes, rp_script: Path) -> None:
    """仅允许空文件、无 shebang 或 POSIX shell 钩子追加 sh 代码块，绝不破坏 Python/Perl/Ruby 钩子。"""
    if not raw.startswith(b"#!"):
        return
    first_line = raw.splitlines()[0][2:].strip().decode("utf-8", errors="replace")
    parts = first_line.split()
    if not parts:
        return
    cmd = Path(parts[0]).name.lower()
    if cmd == "env":
        # 跳过 env -S 等选项，找到真正的解释器名
        interp = ""
        for tok in parts[1:]:
            if tok.startswith("-"):
                continue
            interp = Path(tok).name.lower()
            break
    else:
        interp = cmd
    # 去掉 Windows 可能带的 .exe 后缀
    if interp.endswith(".exe"):
        interp = interp[:-4]
    if interp and interp not in POSIX_SHELLS:
        raise RpError(
            f"已有 post-commit 钩子使用非 POSIX shell 解释器 '{first_line}'，无法安全追加 shell 代码块",
            f"请在该钩子脚本中手动调用: python3 {rp_script.resolve()} scan --repo <repo> --quiet-hook",
        )


def _strip_block_bytes(raw: bytes) -> tuple[bytes, bool]:
    """
    字节级剥离顶层标记块：
    - 保留原文件编码（含非 UTF-8 注释）与原始行尾（CRLF / LF）；
    - 感知 shell heredoc（<<EOF ... EOF），避免误删用户脚本 heredoc 内的同名文本。
    """
    lines = raw.splitlines(keepends=True)
    out: list[bytes] = []
    in_block = False
    found = False
    heredoc_delim: bytes | None = None
    heredoc_strip_tabs = False

    for line in lines:
        stripped_eol = line.rstrip(b"\r\n")
        if in_block:
            if stripped_eol.strip() == MARKER_END_B:
                in_block = False
            continue

        if heredoc_delim is not None:
            out.append(line)
            cand = stripped_eol.lstrip(b"\t") if heredoc_strip_tabs else stripped_eol
            if cand == heredoc_delim:
                heredoc_delim = None
                heredoc_strip_tabs = False
            continue

        if stripped_eol == MARKER_BEGIN_B:
            in_block = True
            found = True
            continue

        out.append(line)
        # 跳过注释行后检测是否开启了 heredoc
        code_head = stripped_eol.lstrip(b" \t")
        if not code_head.startswith(b"#"):
            m = HEREDOC_RE.search(stripped_eol)
            if m:
                heredoc_strip_tabs = bool(m.group(1))
                heredoc_delim = m.group(2) or m.group(3) or m.group(4)

    result = b"".join(out)
    if found:
        # 仅清理因为剥离块而在末尾残留的多余空行
        while result.endswith((b"\r\n\r\n", b"\n\n")):
            result = result[:-2] if result.endswith(b"\r\n\r\n") else result[:-1]
    return result, found


def _has_meaningful_code(raw: bytes) -> bool:
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith(b"#"):
            continue
        return True
    return False


def _build_hook_block(rp_script: Path, eol: bytes, output_dir: Path | None = None) -> bytes:
    quoted_script = shlex.quote(str(rp_script.resolve()))
    py_hint = shlex.quote(sys.executable) if sys.executable else ""
    out_flag = f" -o {shlex.quote(str(output_dir.resolve()))}" if output_dir else ""
    lines = [
        MARKER_BEGIN,
        'RP_REPO="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"',
        'RP_PY=""',
        f'if [ -n {py_hint} ] && [ -x {py_hint} ]; then RP_PY={py_hint};',
        'elif command -v python3 >/dev/null 2>&1; then RP_PY="python3";',
        'elif command -v python >/dev/null 2>&1; then RP_PY="python";',
        'elif command -v py >/dev/null 2>&1; then RP_PY="py -3"; fi',
        f'if [ -n "$RP_PY" ] && [ -f {quoted_script} ]; then',
        f'  $RP_PY {quoted_script} scan --repo "$RP_REPO"{out_flag} --quiet-hook || true',
        "fi",
        MARKER_END,
    ]
    return eol.join(ln.encode("utf-8") for ln in lines)


def _ensure_executable(path: Path) -> None:
    if os.name == "nt":
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def hook_status(repo: Path) -> dict[str, Any]:
    hooks_dir = resolve_hooks_dir(repo)
    hook_file = hooks_dir / "post-commit"
    if not hook_file.is_file():
        return {
            "installed": False,
            "hook_path": str(hook_file),
            "has_other_content": False,
        }
    raw = hook_file.read_bytes()
    remaining, found = _strip_block_bytes(raw)
    return {
        "installed": found,
        "hook_path": str(hook_file),
        "has_other_content": _has_meaningful_code(remaining),
    }


def install_hook(repo: Path, rp_script: Path, output_dir: Path | None = None) -> dict[str, Any]:
    hooks_dir = resolve_hooks_dir(repo)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_file = hooks_dir / "post-commit"

    if hook_file.is_file():
        existing = hook_file.read_bytes()
        _check_shell_shebang(existing, rp_script)
        eol = _detect_eol(existing)
        block = _build_hook_block(rp_script, eol, output_dir=output_dir)
        cleaned, had_old = _strip_block_bytes(existing)
        if not cleaned.strip():
            content = b"#!/usr/bin/env sh" + eol + eol + block + eol
        else:
            sep = eol if cleaned.endswith((b"\n", b"\r\n")) else (eol + eol)
            content = cleaned + sep + block + eol
        action = "updated" if had_old else "appended"
    else:
        eol = b"\n"
        block = _build_hook_block(rp_script, eol, output_dir=output_dir)
        content = b"#!/usr/bin/env sh" + eol + eol + block + eol
        action = "created"

    atomic_write_bytes(hook_file, content)
    _ensure_executable(hook_file)
    return {
        "action": action,
        "hook_path": str(hook_file),
        "installed": True,
    }


def uninstall_hook(repo: Path) -> dict[str, Any]:
    hooks_dir = resolve_hooks_dir(repo)
    hook_file = hooks_dir / "post-commit"
    if not hook_file.is_file():
        return {
            "action": "noop",
            "hook_path": str(hook_file),
            "installed": False,
        }

    existing = hook_file.read_bytes()
    cleaned, found = _strip_block_bytes(existing)
    if not found:
        return {
            "action": "noop",
            "hook_path": str(hook_file),
            "installed": False,
        }

    # 若剥离后无任何非 shebang/空行内容，直接删除文件；否则保留用户原有全部字节
    non_shebang = [
        ln for ln in cleaned.splitlines()
        if ln.strip() and not ln.strip().startswith(b"#!")
    ]
    if not non_shebang:
        hook_file.unlink()
        return {
            "action": "removed_file",
            "hook_path": str(hook_file),
            "installed": False,
        }

    eol = _detect_eol(existing)
    out = cleaned if cleaned.endswith((b"\n", b"\r\n")) else (cleaned + eol)
    atomic_write_bytes(hook_file, out)
    _ensure_executable(hook_file)
    return {
        "action": "removed_block",
        "hook_path": str(hook_file),
        "installed": False,
    }
