"""基础工具：原子写、权限 0600 凭据落盘、台账锁、围栏/状态头解析、变量替换与脱敏。"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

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
VAR_RE = re.compile(r"\{\{([A-Za-z0-9_.-]+)\}\}")

SENSITIVE_HEADER_KEYS = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-auth-token",
    "x-access-token",
    "x-api-key",
    "proxy-authorization",
}
SENSITIVE_BODY_KEYS = {"password", "passwd", "pwd", "secret", "token", "accesstoken", "refreshtoken", "apikey"}


class SmError(Exception):
    """可控输入/环境/协议错误，携带 next_step 修复指引。"""

    def __init__(self, message: str, hint: str = "按提示修正后重试") -> None:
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


def atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    """原子写；mode 非空时（如 0o600）以受限权限创建临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp-{os.getpid()}"
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp, flags, mode if mode is not None else 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None and os.name == "posix":
            os.chmod(tmp, mode)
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
            raise SmError(
                f"另一个 sm.py 正在修改运行台账（{lock_path.name} 已锁定）",
                "等待另一进程完成后重试",
            )
        yield lock_path
    finally:
        os.close(fd)


def parse_fences(lines: list[str]) -> tuple[list[bool], list[tuple[str, list[str], int]], bool]:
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
            statuses.append((m_st.group(1).strip().strip("*`"), idx))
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
        "format_version": format_ver,
    }


def extract_dotted(data: Any, path: str) -> tuple[bool, Any]:
    """按点路径（如 data.items.0.id）提取嵌套值。"""
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


def render_template(obj: Any, variables: dict[str, Any]) -> tuple[Any, list[str]]:
    """递归替换 {{VAR}}，返回 (替换结果, 缺失变量名列表)。"""
    missing: list[str] = []

    def _sub_str(s: str) -> str:
        def repl(m: re.Match[str]) -> str:
            key = m.group(1)
            if key in variables and variables[key] is not None:
                return str(variables[key])
            if key not in missing:
                missing.append(key)
            return m.group(0)

        return VAR_RE.sub(repl, s)

    def _walk(val: Any) -> Any:
        if isinstance(val, str):
            return _sub_str(val)
        if isinstance(val, list):
            return [_walk(x) for x in val]
        if isinstance(val, dict):
            return {(_sub_str(k) if isinstance(k, str) else k): _walk(v) for k, v in val.items()}
        return val

    return _walk(obj), missing


def redact_value(val: Any, secrets: list[str] | None = None, key_hint: str = "") -> Any:
    """递归脱敏：屏蔽敏感头/字段以及所有已知密码与 token 原文。"""
    secret_list = [s for s in (secrets or []) if isinstance(s, str) and len(s) >= 4]
    norm_key = re.sub(r"[^a-z0-9]", "", key_hint.lower())
    if key_hint.lower() in SENSITIVE_HEADER_KEYS or norm_key in SENSITIVE_BODY_KEYS:
        return "***REDACTED***"
    if isinstance(val, str):
        out = val
        for sec in secret_list:
            out = out.replace(sec, "***REDACTED***")
        return out
    if isinstance(val, list):
        return [redact_value(x, secret_list) for x in val]
    if isinstance(val, dict):
        return {k: redact_value(v, secret_list, key_hint=str(k)) for k, v in val.items()}
    return val


def _try_number(val: Any) -> tuple[bool, int | float]:
    if isinstance(val, bool):
        return False, 0
    if isinstance(val, (int, float)):
        return True, val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, 0
        try:
            return True, int(s)
        except ValueError:
            try:
                return True, float(s)
            except ValueError:
                return False, 0
    return False, 0


def values_equal_loose(actual: Any, expected: Any) -> bool:
    """统一业务码与 json_equals 比较：严格区分 bool 与数字，允许字符串数字与数字等价（如 "0" == 0、"101" == 101）。"""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if actual == expected:
        return True
    if isinstance(actual, (int, float, str)) and isinstance(expected, (int, float, str)):
        ok_a, num_a = _try_number(actual)
        ok_e, num_e = _try_number(expected)
        if ok_a and ok_e:
            return num_a == num_e
    return False


def parse_int_strict(val: Any, field_name: str, min_val: int | None = None) -> int:
    """严格解析整型配置/状态码（拒绝 bool / 非数字串 / None），错误时抛出明确 SmError。"""
    if isinstance(val, bool) or val is None:
        raise SmError(f"{field_name} 必须是整数（当前：{val!r}）", f"修正 {field_name} 为合法整数后重试")
    if isinstance(val, int):
        res = val
    elif isinstance(val, str) and val.strip() and re.match(r"^-?\d+$", val.strip()):
        res = int(val.strip())
    else:
        raise SmError(f"{field_name} 必须是整数（当前：{val!r}）", f"修正 {field_name} 为合法整数后重试")
    if min_val is not None and res < min_val:
        raise SmError(f"{field_name} 不能小于 {min_val}（当前：{res}）", f"调整 {field_name} 后重试")
    return res
