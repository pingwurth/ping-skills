"""基础工具：常量、日志、原子写、跨平台文件锁、安全路径校验与围栏解析。"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Iterator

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

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
ANCHOR_TAG_RE = re.compile(r"<!--\s*rp:id=.*?-->")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")

SKILL_ROOT = Path(__file__).resolve().parents[2]
BUILTIN_RULES_PATH = SKILL_ROOT / "rules" / "materials.toml"
BUILTIN_TEMPLATES_DIR = SKILL_ROOT / "templates"

PROJECT_CONFIG_DIR = ".release-prep"
PROJECT_RULES_REL = f"{PROJECT_CONFIG_DIR}/rules.toml"
PROJECT_TEMPLATES_REL = f"{PROJECT_CONFIG_DIR}/templates"
PROJECT_GENERATORS_REL = f"{PROJECT_CONFIG_DIR}/generators"
DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME
_ACTIVE_OUT_DIR: Path | None = None


class RpError(Exception):
    """可控的输入/配置/执行错误，携带下一步修复指引。"""

    def __init__(self, message: str, hint: str = "请按提示修正参数或配置后重试") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


def now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def next_step(msg: str) -> None:
    print(f"next_step: {msg}")


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > RP_OUTPUT_DIR > <当前工作空间>/docs/agentspace/release-prep。"""
    if output_dir:
        return Path(output_dir).resolve()
    env_dir = os.environ.get("RP_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def agent_dir(repo: Path) -> Path:
    if _ACTIVE_OUT_DIR is not None:
        return _ACTIVE_OUT_DIR
    return repo / DEFAULT_OUTPUT_REL


def format_artifact_path(path: Path, repo: Path) -> str:
    """若路径位于 repo 内返回 POSIX 相对路径，否则返回绝对路径（跨仓库工作空间使用）。"""
    resolved = path.resolve()
    try:
        return resolved.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def resolve_todo_path(repo: Path, todo_file: str) -> Path:
    return safe_path_under(agent_dir(repo), todo_file, "settings.todo_file", forbid_root=True)


def resolve_artifacts_dir(repo: Path, output_dir_rel: str) -> Path:
    return safe_path_under(agent_dir(repo), output_dir_rel, "输出目录", forbid_root=True)


def state_path(repo: Path) -> Path:
    return agent_dir(repo) / "state.json"


def log_path(repo: Path) -> Path:
    return agent_dir(repo) / "rp.log"


def setup_logging(path: Path, create_dirs: bool = True) -> None:
    LOG.handlers.clear()
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    try:
        if create_dirs:
            path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_dir():
            fh = logging.FileHandler(path, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            LOG.addHandler(fh)
            return
    except OSError:
        pass
    LOG.addHandler(logging.NullHandler())


def atomic_write_text(path: Path, text: str) -> None:
    """原子写：同目录临时文件 + fsync + os.replace；失败自动清理临时文件。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.tmp-{os.getpid()}-{time.time_ns()}"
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
    except OSError as exc:
        raise RpError(f"写入文件失败 ({path}): {exc}", "请检查目录权限与磁盘空间") from exc


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """二进制原子写（保留原编码与行尾字节，不经 UTF-8 编解码）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.tmp-{os.getpid()}-{time.time_ns()}"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise RpError(f"写入文件失败 ({path}): {exc}", "请检查目录权限与磁盘空间") from exc


def atomic_write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"
    atomic_write_text(path, text)


@contextlib.contextmanager
def repo_lock(repo: Path) -> Iterator[None]:
    """跨平台排他锁，保护 state.json 与 RELEASE_TODO.md 并发写入安全。"""
    lock_file = agent_dir(repo) / "state.json.lock"
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_file, "a+", encoding="utf-8")
    except OSError as exc:
        raise RpError(f"无法打开台账锁文件 ({lock_file}): {exc}") from exc

    locked = False
    try:
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                locked = True
            elif msvcrt is not None:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                locked = True
        except OSError as exc:
            raise RpError(
                f"获取台账并发锁失败 ({lock_file}): {exc}",
                "可能有另一个 release-prep 进程正在写入，请稍后重试",
            ) from exc
        yield
    finally:
        if locked:
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                elif msvcrt is not None:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        fh.close()


def sha256_text(text: str) -> str:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def sanitize_inline_text(text: str) -> str:
    """拍平换行并剥离内嵌锚点，防止多行截断或向 Markdown 注入伪勾选行。"""
    flat = re.sub(r"[\r\n]+", " ", text)
    flat = ANCHOR_TAG_RE.sub("", flat)
    return flat.strip()


def norm_rel(path_str: str) -> str:
    """规范化已确认位于仓库内的相对路径为 POSIX 斜杠格式。"""
    s = path_str.replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def norm_repo_rel(repo: Path, path_str: str, label: str = "路径") -> str:
    """校验用户输入路径位于仓库内并返回规范化相对 POSIX 路径（支持仓库内绝对路径自动转相对）。"""
    raw_str = path_str.strip()
    if not raw_str:
        raise RpError(f"{label}不能为空")
    repo_resolved = repo.resolve()
    raw_path = Path(raw_str)
    if raw_path.is_absolute() or WIN_DRIVE_RE.match(raw_str):
        target = raw_path.resolve()
        try:
            rel = target.relative_to(repo_resolved)
        except ValueError as exc:
            raise RpError(
                f"{label}不能指向仓库外部路径: {path_str}",
                "请传入位于当前仓库内的相对路径（或仓库内的绝对路径）",
            ) from exc
        if target == repo_resolved:
            raise RpError(f"{label}不能指向仓库根目录本身: {path_str}")
        return rel.as_posix()

    target = safe_path_under(repo_resolved, raw_str, label=label, forbid_root=True)
    return target.relative_to(repo_resolved).as_posix()


def norm_artifact_path(repo: Path, path_str: str, label: str = "--artifact") -> str:
    """校验产出文件路径位于目标仓库或产物目录内，返回仓库相对路径（或跨工作空间绝对路径）。"""
    raw_str = path_str.strip()
    if not raw_str:
        raise RpError(f"{label}不能为空")
    repo_res = repo.resolve()
    out_res = agent_dir(repo).resolve()
    raw_path = Path(raw_str)
    if raw_path.is_absolute() or WIN_DRIVE_RE.match(raw_str):
        target = raw_path.resolve()
        if target in (repo_res, out_res):
            raise RpError(f"{label}不能指向根目录本身: {path_str}")
        if target.is_relative_to(repo_res) or target.is_relative_to(out_res):
            return format_artifact_path(target, repo_res)
        raise RpError(
            f"{label}不能指向仓库外部路径（须位于仓库或产物目录内）: {path_str}",
            f"请传入位于仓库或 {out_res} 内的路径",
        )
    # 相对路径优先按产物目录或仓库内解析（禁止越界穿越）
    cand_out = (out_res / raw_path).resolve()
    cand_repo = (repo_res / raw_path).resolve()
    if cand_out.is_relative_to(out_res) and cand_out != out_res and cand_out.exists():
        return format_artifact_path(cand_out, repo_res)
    if cand_repo.is_relative_to(repo_res) and cand_repo != repo_res:
        return cand_repo.relative_to(repo_res).as_posix()
    raise RpError(f"{label}越出允许目录范围: {path_str}")


def safe_path_under(
    base: Path,
    rel: str,
    label: str = "路径",
    forbid_root: bool = False,
) -> Path:
    """解析并校验相对路径严格位于 base 目录内，禁止路径穿越。"""
    if not rel or not rel.strip():
        raise RpError(f"{label}不能为空")
    cleaned = rel.strip()
    raw = Path(cleaned)
    if raw.is_absolute() or WIN_DRIVE_RE.match(cleaned):
        raise RpError(f"{label}必须为相对路径，不能是绝对路径: {rel}")
    base_resolved = base.resolve()
    target = (base_resolved / raw).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise RpError(f"{label}越出允许目录范围: {rel}") from exc
    if forbid_root and target == base_resolved:
        raise RpError(f"{label}不能指向根目录本身: {rel}", "请指定仓库内的具体子路径或文件名")
    return target


def parse_fences(lines: list[str]) -> list[bool]:
    """返回与 lines 等长的布尔列表，标记每行是否处于 Markdown 代码围栏内。"""
    in_fence = False
    fence_char = ""
    fence_len = 0
    states: list[bool] = []
    for line in lines:
        if not in_fence:
            m = FENCE_OPEN_RE.match(line)
            if m:
                marker = m.group(1)
                rest = m.group(2)
                # CommonMark: 反引号围栏 info string 不能包含反引号
                if marker[0] == "`" and "`" in rest:
                    states.append(False)
                    continue
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                states.append(True)
                continue
            states.append(False)
        else:
            states.append(True)
            stripped = line.lstrip(" ")
            indent = len(line) - len(stripped)
            if indent <= 3 and stripped.startswith(fence_char * fence_len):
                tail = stripped.rstrip()
                if tail and set(tail) == {fence_char} and len(tail) >= fence_len:
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
    return states


def load_toml_file(path: Path) -> dict[str, Any]:
    """读取 TOML 文件（Python 3.11+ 标准库 tomllib；3.10 自动尝试 tomli）。"""
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ModuleNotFoundError as exc:
            raise RpError(
                "当前 Python 版本低于 3.11 且未安装 tomli，无法解析 TOML 规则文件",
                "请升级到 Python 3.11+ 或运行技能目录下 ./install.sh 离线安装 tomli",
            ) from exc

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RpError(f"无法读取规则文件 {path}: {exc}") from exc

    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise RpError(
            f"规则文件 TOML 语法错误 ({path}): {exc}",
            "请检查括号、引号或单引号正则格式，修复后重跑 rules --validate",
        ) from exc

    if not isinstance(data, dict):
        raise RpError(f"规则文件根节点必须为表结构: {path}")
    return data
