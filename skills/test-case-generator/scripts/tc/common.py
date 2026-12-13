"""基础工具：原子写、跨平台台账锁、日志、围栏解析与状态头解析。"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import time
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

from . import SKILL_NAME

EXIT_OK = 0
EXIT_FLOW = 1
EXIT_ERR = 2

LOG = logging.getLogger(SKILL_NAME)

FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
STATUS_KEY_RE = re.compile(r"^(?:\*\*)?(?:状态|Status)(?:\*\*)?\s*[:：]\s*(.+?)\s*$")
FORMAT_VER_RE = re.compile(r"^(?:\*\*)?(?:格式版本|Format-Version)(?:\*\*)?\s*[:：]\s*(.+?)\s*$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class TcError(Exception):
    """可控的协议/输入错误，携带下一步修复指引。"""

    def __init__(self, message: str, hint: str = "修正参数或按提示处理后重试") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def next_step(msg: str) -> None:
    print(f"next_step: {msg}")


def setup_logging(log_path: Path, create_dirs: bool = True) -> None:
    LOG.handlers.clear()
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    if create_dirs:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.parent.is_dir():
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(fh)
    else:
        LOG.addHandler(logging.NullHandler())


def atomic_write_text(path: Path, text: str) -> None:
    """原子写：同目录临时文件 + fsync + os.replace；异常时清理临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp-{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def sha256_text(text: str) -> str:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def review_body_sha256(text: str) -> str:
    """计算用于复核一致性的正文指纹（仅剥离头部状态行，任意正文改动都会触发指纹变化）。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    states, _, _ = parse_fences(lines)
    kept: list[str] = []
    in_header = True
    for line, in_fence in zip(lines, states):
        if in_header and not in_fence:
            stripped = line.strip()
            if stripped.startswith("## "):
                in_header = False
            elif STATUS_KEY_RE.match(stripped):
                continue
        kept.append(line)
    return hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()


def _lock_fd(fd: int) -> bool:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    if msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    return True


@contextlib.contextmanager
def ledger_lock(lock_path: Path):
    """非阻塞咨询锁；进程崩溃后内核自动释放，无陈旧锁问题。"""
    if not lock_path.parent.is_dir():
        yield None
        return
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError:
        yield None
        return
    try:
        if not _lock_fd(fd):
            raise TcError(
                f"另一个 tc.py 正在修改台账（{lock_path.name} 已锁定）",
                "等待另一进程完成后重试",
            )
        yield lock_path
    finally:
        os.close(fd)


def validate_slug(slug: str) -> str:
    if not SLUG_RE.match(slug):
        raise TcError(
            f"非法特性名 '{slug}'（仅允许小写字母、数字、._-，且以字母或数字开头，长度 1-64）",
            "改用合规的 --feature 名称后重试，如 order-export",
        )
    return slug


def rel_inside(repo: Path, raw_path: str, label: str = "路径") -> str:
    """要求路径严格落在 repo 内，返回 POSIX 相对路径。"""
    repo_res = repo.resolve()
    p = Path(raw_path)
    full = p.resolve() if p.is_absolute() else (repo_res / p).resolve()
    try:
        return full.relative_to(repo_res).as_posix()
    except ValueError:
        raise TcError(
            f"{label}越出目标仓库：{raw_path}",
            f"请提供位于目标仓库（{repo_res}）内的路径",
        )


def parse_fences(lines: list[str]) -> tuple[list[bool], list[tuple[str, list[str], int]], bool]:
    """CommonMark 近似围栏解析器（``` 与 ~~~）。

    返回 (in_fence_per_line, blocks, unclosed)：
    - in_fence_per_line: 每行是否处于围栏内（含开闭行）；
    - blocks: (lang_lower, content_lines, start_line_1based)；
    - unclosed: 是否存在未闭合顶层围栏。
    """
    states: list[bool] = []
    blocks: list[tuple[str, list[str], int]] = []
    marker_len = 0
    marker_char = ""
    cur_lang = ""
    cur_lines: list[str] = []
    cur_start = 0
    for idx, line in enumerate(lines, 1):
        s = line.strip()
        m = FENCE_RE.match(s)
        if marker_len == 0:
            if m:
                states.append(True)
                marker_len = len(m.group(1))
                marker_char = m.group(1)[0]
                info = m.group(2).strip()
                cur_lang = info.split()[0].lower() if info else ""
                cur_lines = []
                cur_start = idx
            else:
                states.append(False)
        elif (
            m
            and m.group(1)[0] == marker_char
            and len(m.group(1)) >= marker_len
            and not m.group(2).strip()
        ):
            states.append(True)
            blocks.append((cur_lang, cur_lines, cur_start))
            marker_len = 0
            marker_char = ""
            cur_lang = ""
            cur_lines = []
            cur_start = 0
        else:
            states.append(True)
            cur_lines.append(line)
    unclosed = marker_len > 0
    if unclosed:
        blocks.append((cur_lang, cur_lines, cur_start))
    return states, blocks, unclosed


def parse_header_meta(text: str) -> dict:
    """解析首个 H2（围栏外）之前的头部区状态与格式版本。

    与 code-skeleton-generator 口径一致：头部区只要出现 Draft 或不认识的值即按 Draft/INVALID 拦。
    """
    lines = text.splitlines()
    states, _, _ = parse_fences(lines)
    title = ""
    statuses: list[tuple[str, int]] = []
    format_ver: str | None = None
    for idx, (line, in_fence) in enumerate(zip(lines, states), 1):
        if in_fence:
            continue
        stripped = line.strip()
        if stripped.startswith("## "):
            break
        if stripped.startswith("# ") and not title:
            title = stripped[2:].strip()
            continue
        m_st = STATUS_KEY_RE.match(stripped)
        if m_st:
            raw_val = m_st.group(1).strip().strip("*`")
            statuses.append((raw_val, idx))
            continue
        m_fv = FORMAT_VER_RE.match(stripped)
        if m_fv and format_ver is None:
            format_ver = m_fv.group(1).strip().strip("*`")
    status_val: str | None = None
    status_line = 0
    if statuses:
        status_line = statuses[0][1]
        vals = [v for v, _ in statuses]
        if all(v == "Confirmed" for v in vals):
            status_val = "Confirmed"
        elif any(v == "Draft" for v in vals):
            status_val = "Draft"
        else:
            status_val = f"INVALID({vals[0]})"
    return {
        "title": title,
        "status": status_val,
        "status_line": status_line,
        "status_count": len(statuses),
        "format_version": format_ver,
    }


def rewrite_status_line(text: str, target_status: str) -> str:
    """只改头部区（首个 H2 之前、围栏外）的状态行。"""
    lines = text.splitlines(keepends=True)
    raw_lines = [ln.rstrip("\r\n") for ln in lines]
    states, _, _ = parse_fences(raw_lines)
    replaced = False
    out: list[str] = []
    in_header = True
    for raw, full, in_fence in zip(raw_lines, lines, states):
        if in_header and not in_fence:
            stripped = raw.strip()
            if stripped.startswith("## "):
                in_header = False
            elif STATUS_KEY_RE.match(stripped):
                nl = "\r\n" if full.endswith("\r\n") else ("\n" if full.endswith("\n") else "")
                out.append(f"状态: {target_status}{nl}")
                replaced = True
                continue
        out.append(full)
    if not replaced:
        raise TcError(
            "头部区未找到可改写的 `状态: Draft/Confirmed` 行",
            "在文档首个 H2 之前补上 `状态: Draft` 后重试",
        )
    return "".join(out)
