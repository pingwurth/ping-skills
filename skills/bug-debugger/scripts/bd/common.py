"""基础工具：原子写、跨平台台账锁、日志、围栏解析、敏感信息脱敏与命令执行。"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import time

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

FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# 结尾用 \Z 而不是 $：$ 能匹配末尾换行之前的位置，编号里就会混进换行
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")

# 提示词禁用词：与 function-bug-finder 的 BANNED_PROMPT_WORDS 逐项一致（导出的避坑提案要并进它的知识库，
# 它不拦的词这里也不能拦）。用 chr 构造，免得这份源码自己命中。
BANNED_WORDS = (chr(0x5047) + chr(0x8BBE),)

# 密钥类键值：值可以带引号（引号里允许空格），也可以是不带引号的一串
_SECRET_VALUE = r"(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|[^\s\"',;&}\])\r\n]+)"
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization / Cookie：整段值屏蔽（Basic、Digest、Cookie 里本来就带空格与分号）
    (
        re.compile(r"(?i)([\"']?[A-Za-z0-9_.-]*(?:authorization|(?:set-)?cookie)[\"']?\s*[:=]\s*)[^\r\n]*"),
        r"\1<REDACTED>",
    ),
    (re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1<REDACTED>"),
    (
        re.compile(
            r"(?i)([\"']?[A-Za-z0-9_.-]*"
            r"(?:secret[_-]?key|private[_-]?key|signing[_-]?key|api[_-]?key|access[_-]?key"
            r"|password|passwd|pwd|secret|token)"
            r"[\"']?(?![A-Za-z0-9_])\s*[:=]\s*)" + _SECRET_VALUE
        ),
        r"\1<REDACTED>",
    ),
    (re.compile(r"(://[^:/@\s\"']+:)([^/@\s\"']+)(@)"), r"\1<REDACTED>\3"),
)


class BdError(Exception):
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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return sha256_bytes(norm.encode("utf-8"))


def sha256_file(path: Path) -> str | None:
    """文件内容的 SHA-256；文件不存在或读不了（权限、是目录）返回 None。"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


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
    """非阻塞咨询锁；进程崩溃后内核自动释放。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as exc:
        # 拿不到锁不能「无锁继续」：两个进程同时读改写台账，后写的会把先写的整份覆盖
        raise BdError(
            f"无法打开台账锁文件（{lock_path.name}）：{exc}",
            "检查产物目录权限后重试",
        )
    try:
        if not _lock_fd(fd):
            raise BdError(
                f"另一个 bd.py 正在修改台账（{lock_path.name} 已锁定）",
                "等待另一进程完成后重试",
            )
        yield lock_path
    finally:
        os.close(fd)


def validate_slug(slug: str) -> str:
    if not SLUG_RE.match(slug):
        raise BdError(
            f"非法排障编号 '{slug}'（仅允许小写字母、数字、._-，且以字母或数字开头，长度 1-64）",
            "改用合规的 --case 名称后重试，如 order-npe-fix",
        )
    return slug


def rel_inside(repo: Path, raw_path: str, label: str = "路径") -> str:
    """要求路径严格落在 repo 内，返回 POSIX 相对路径。"""
    repo_res = repo.resolve()
    p = Path(raw_path)
    full = p.resolve() if p.is_absolute() else (repo_res / p).resolve()
    try:
        rel = full.relative_to(repo_res).as_posix()
    except ValueError:
        raise BdError(
            f"{label}越出目标仓库：{raw_path}",
            f"请提供位于目标仓库（{repo_res}）内的路径",
        )
    if not rel or rel == ".":
        raise BdError(f"{label}不能指向仓库根目录本身：{raw_path}", "请指定具体文件路径")
    return rel


def parse_fences(lines: list[str]) -> tuple[list[bool], list[tuple[str, list[str], int]], bool]:
    """CommonMark 近似围栏解析器（``` 与 ~~~）。返回 (in_fence_per_line, blocks, unclosed)。"""
    states: list[bool] = []
    blocks: list[tuple[str, list[str], int]] = []
    marker_len = 0
    marker_char = ""
    cur_lang = ""
    cur_lines: list[str] = []
    cur_start = 0
    for idx, line in enumerate(lines, 1):
        m = FENCE_RE.match(line)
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


def has_banned_word(text: str) -> bool:
    return any(w in text for w in BANNED_WORDS)


def redact_secrets(text: str) -> str:
    """屏蔽常见密钥、密码与 Authorization/Cookie 头，避免排障日志泄露凭据。"""
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _coerce_text(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """超时后连子进程一起杀：shell=True 只杀 sh 的话，mvn/java 这些孙进程会继续跑并改写工作区。"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)   # 起进程时开了新会话，pid 就是进程组组长
    except OSError:
        proc.kill()


def run_shell_cmd(cmd: str, cwd: Path, timeout: int = 120) -> dict:
    """在目标目录执行命令，返回退出码与原始输出。

    返回的 stdout/stderr 是未脱敏的原文，只许留在内存里做特征匹配；打印、落盘、进台账一律用 redact_result。
    """
    t0 = time.monotonic()
    timed_out = False
    proc = subprocess.Popen(
        cmd,
        shell=True,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=(os.name != "nt"),
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = "", "（输出未取回：进程树未能及时结束）"
        timed_out = True
        exit_code = 124
        stderr = (stderr or "") + f"\n[TIMEOUT after {timeout}s]"
    duration_ms = int((time.monotonic() - t0) * 1000)
    return {
        "cmd": cmd,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "stdout": stdout,
        "stderr": stderr,
    }


def redact_result(res: dict) -> dict:
    """命令结果的脱敏副本：命令行与输出里的凭据都换成 <REDACTED>。"""
    return {
        **res,
        "cmd": redact_secrets(res["cmd"]),
        "stdout": redact_secrets(res["stdout"]),
        "stderr": redact_secrets(res["stderr"]),
    }


def tail_lines(text: str, limit: int = 30) -> str:
    lines = text.splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    return f"...（前略 {len(lines) - limit} 行，完整内容见证据日志）\n" + "\n".join(lines[-limit:])
