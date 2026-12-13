"""状态存储(StateStore)与运行目录解析。

运行目录位于被审仓库之外(只读纪律):
    <runs-home>/<repo-slug>/<run-id>/
        state.json / state.json.lock / in/ / out/ / logs/ / prompts/

runs home 解析顺序: FBF_HOME/runs > (Windows: %LOCALAPPDATA%) >
XDG_STATE_HOME/function-bug-finder > ~/.local/state/function-bug-finder。
~/.cache 语义为"可随时清除", 断点续跑状态不能放那(XDG state 才是归宿)。

state.json 必须原子写入(临时文件 + os.replace + fsync), 避免半截状态破坏续跑。
加载委托 models.State.from_dict, 对缺失键填默认值。
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Optional

from . import config, gitops
from .logutil import module_logger
from .models import State

# msvcrt 用这两个 errno 表示「锁被别的进程占着」
_BUSY_ERRNOS = (errno.EDEADLK, errno.EACCES)


def _retry_while_busy(lock) -> None:
    """lock() 因锁被占用而失败就一直重试, 其余错误上抛。"""
    while True:
        try:
            lock()
            return
        except OSError as exc:
            if exc.errno not in _BUSY_ERRNOS:
                raise


if sys.platform == "win32":
    import msvcrt

    def _lock_file(fp) -> None:
        # LK_LOCK 重试 10 次(每次约 1 秒)后抛 OSError; 持锁方要跑十几秒时得接着等, 与 POSIX 的无限等待对齐
        _retry_while_busy(lambda: msvcrt.locking(fp.fileno(), msvcrt.LK_LOCK, 1))

    def _unlock_file(fp) -> None:
        msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)

    def _try_lock_file(fp) -> None:
        msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _lock_file(fp) -> None:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)

    def _unlock_file(fp) -> None:
        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)

    def _try_lock_file(fp) -> None:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


# 本线程已持有的运行锁(重入守卫; 线程作用域)。键用锁文件 inode, 取不到时回退路径。
import threading

_HELD = threading.local()


def _held_keys() -> set:
    if not hasattr(_HELD, "keys"):
        _HELD.keys = set()
    return _HELD.keys


def _lock_key(lock_path: Path, run_dir: Path):
    try:
        st = lock_path.stat()
        return ("ino", st.st_dev, st.st_ino)
    except OSError:
        return ("path", str(run_dir.resolve()))


def _lock_held(lock_path: Path) -> bool:
    """非阻塞探测锁文件当前是否被进程持有(仅供陈旧锁诊断, 探测后立即释放)。"""
    try:
        fp = open(lock_path, "a", encoding="utf-8")
    except OSError:
        return False
    try:
        try:
            _try_lock_file(fp)
        except OSError:
            return True
        _unlock_file(fp)
        return False
    finally:
        fp.close()


# --------------------------------------------------------------------------- #
# 目录解析
# --------------------------------------------------------------------------- #
def _os_base(fallback: str) -> Path:
    """Windows 用 %LOCALAPPDATA%, 其余按 XDG 或 ~/.local/<fallback>。"""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return Path.home() / ".local" / fallback


def runs_home() -> Path:
    """运行目录的根(见模块 docstring)。"""
    env = os.environ.get(config.HOME_ENV)
    if env:
        return Path(env) / "runs"
    if os.name == "nt":
        return _os_base("") / config.SKILL_NAME
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else _os_base("state")
    return base / config.SKILL_NAME


def knowledge_home() -> Path:
    """已学知识(用户批准合并的条目)的目录; 技能目录里的 knowledge/ 是基线种子。"""
    env = os.environ.get(config.HOME_ENV)
    if env:
        return Path(env) / config.KNOWLEDGE_SUBDIR
    if os.name == "nt":
        return _os_base("") / config.SKILL_NAME / config.KNOWLEDGE_SUBDIR
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else _os_base("share")
    return base / config.SKILL_NAME / config.KNOWLEDGE_SUBDIR


def repo_slug(cwd: str | Path) -> str:
    """仓库 slug: <顶层目录名>-<abs 顶层路径 sha1 前 8 位>。

    不同 checkout/worktree 得到不同 slug, 并行运行互不碰撞; 非 git 目录以 cwd 兜底。
    目录名只留 ASCII 安全字符: slug 会进运行目录路径, 而路径会进提示词。
    """
    root = gitops.repo_root(cwd) or Path(cwd).resolve()
    digest = hashlib.sha1(str(root).encode("utf-8", "surrogateescape")).hexdigest()[:8]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-.") or "repo"
    return f"{name}-{digest}"


def new_run_id() -> str:
    """run-id: fbf-<YYYYmmdd-HHMMSS>-<4hex>。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rand = secrets.token_hex(config.RUN_ID_RANDOM_HEX // 2)[:config.RUN_ID_RANDOM_HEX]
    return f"{config.RUN_ID_PREFIX}-{stamp}-{rand}"


def create_run_dir(cwd: str | Path, run_id: Optional[str] = None) -> Path:
    """创建新运行目录(含 in/out/logs/prompts 子目录), 返回其绝对路径。"""
    rid = run_id or new_run_id()
    run_dir = runs_home() / repo_slug(cwd) / rid
    for sub in (run_dir, run_dir / config.IN_SUBDIR, run_dir / config.OUT_SUBDIR,
                run_dir / config.LOGS_SUBDIR, run_dir / config.PROMPTS_SUBDIR):
        sub.mkdir(parents=True, exist_ok=True)
    return run_dir


def list_runs(cwd: str | Path) -> list[dict]:
    """列出 cwd 所在仓库的全部运行(新→旧), 只读轻量 meta 边车(旧运行回退 state.json)。

    损坏以 {run_id(目录名), corrupt: true} 出现, 不中断列举。
    """
    home = runs_home() / repo_slug(cwd)
    runs: list[dict] = []
    if not home.is_dir():
        return runs
    for run_dir in sorted(home.iterdir(), reverse=True):
        if not run_dir.is_dir():
            continue
        meta_file = run_dir / config.META_FILENAME
        state_file = run_dir / config.STATE_FILENAME
        if not meta_file.is_file() and not state_file.is_file():
            continue
        entry: dict = {"run_id": run_dir.name, "run_dir": str(run_dir)}
        src = meta_file if meta_file.is_file() else state_file
        try:
            with open(src, encoding="utf-8") as fp:
                data = json.load(fp)
            if not isinstance(data, dict):
                raise ValueError("非对象")
            done = data.get("done")
            if not isinstance(done, bool):
                done = data.get("phase") in ("done", "aborted")
            entry.update({"phase": data.get("phase", "?"), "target": data.get("target"),
                          "done": done, "updated_at": data.get("updated_at", "")})
        except (OSError, ValueError):
            entry["corrupt"] = True
            entry["done"] = False
        runs.append(entry)
    return runs


def resolve_run_dir(explicit: Optional[str], cwd: str | Path,
                    include_done: bool = False) -> Optional[Path]:
    """运行目录解析: 显式 --run-dir 优先; 否则取 cwd 最新未完成运行。

    include_done=True 时无未完成运行则回落最新已完成运行(resume/report/status
    的裸形式在运行完成后仍可用)。
    """
    if explicit:
        return Path(explicit).resolve()
    runs = list_runs(cwd)
    for entry in runs:
        if not entry.get("done") and not entry.get("corrupt"):
            return Path(entry["run_dir"])
    if include_done:
        for entry in runs:
            if not entry.get("corrupt"):
                return Path(entry["run_dir"])
    return None


@contextlib.contextmanager
def file_locked(lock_path: Path):
    """获取独占文件锁(跨进程), 保护 load → 修改 → save 的原子性。

    使用独立的 .lock 文件。POSIX 用 fcntl.flock, Windows 用 msvcrt.locking。
    锁文件常驻不删。同线程重入变 no-op。

    运行目录的 state.json 与用户级知识文件共用这一把实现(各有自己的 .lock 文件)。
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "a", encoding="utf-8")
    key = _lock_key(lock_path, lock_path.parent)
    keys = _held_keys()
    if key in keys:
        fp.close()
        yield
        return

    if lock_path.exists():
        try:
            lock_age = time.time() - lock_path.stat().st_mtime
            if lock_age > 24 * 3600 and _lock_held(lock_path):
                module_logger().warning(
                    f"锁文件 {lock_path} 超过 24 小时未刷新且仍被进程持有 "
                    f"(疑似挂起进程); 本进程将等待获锁")
        except OSError:
            pass

    try:
        _lock_file(fp)
        keys.add(key)
        try:
            try:
                os.utime(lock_path)
            except OSError:
                pass
            yield
        finally:
            keys.discard(key)
    finally:
        try:
            _unlock_file(fp)
        except OSError as exc:
            module_logger().warning(f"解锁失败(fd 可能从未上锁, POSIX 为 no-op): {exc}")
        finally:
            fp.close()


class StateStore:
    """围绕单个运行目录的状态读写。"""

    def __init__(self, run_dir: str | Path) -> None:
        self.run_dir = Path(run_dir)

    @property
    def path(self) -> Path:
        return self.run_dir / config.STATE_FILENAME

    def in_dir(self) -> Path:
        return self.run_dir / config.IN_SUBDIR

    def out_dir(self) -> Path:
        return self.run_dir / config.OUT_SUBDIR

    def prompts_dir(self) -> Path:
        return self.run_dir / config.PROMPTS_SUBDIR

    def ensure_layout(self) -> None:
        """确保 in/out/logs/prompts 子目录存在。"""
        for sub in (self.in_dir(), self.out_dir(), self.prompts_dir(),
                    self.run_dir / config.LOGS_SUBDIR):
            sub.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def locked(self):
        """state.json 旁边的 .lock 文件上的独占锁(语义见 file_locked)。"""
        with file_locked(self.path.with_name(config.STATE_FILENAME + ".lock")):
            yield

    def load(self) -> Optional[State]:
        """读取并反序列化状态; 文件缺失或损坏返回 None(绝不静默重建)。"""
        path = self.path
        if not path.is_file():
            return None
        try:
            with open(path, encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, ValueError) as exc:
            module_logger().warning(f"state.json 读取失败(损坏), 视为缺失: {path} ({exc})")
            return None
        if not isinstance(data, dict):
            module_logger().warning(f"state.json 结构非法(非对象): {path}")
            return None
        try:
            return State.from_dict(data)
        except (ValueError, TypeError) as exc:
            module_logger().warning(f"state.json 解析失败: {exc}")
            return None

    def save(self, state: State) -> None:
        """原子写入状态(tmp + fsync + os.replace), 并同步 meta 边车。"""
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(config.STATE_FILENAME + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(state.to_dict(), fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
        # 轻量 meta 边车: list_runs 只读这份小文件, 不解析完整 state.json
        meta = {"run_id": state.run_id, "phase": state.phase, "target": state.target,
                "done": state.is_done, "updated_at": state.updated_at}
        meta_path = path.with_name(config.META_FILENAME)
        meta_tmp = path.with_name(config.META_FILENAME + ".tmp")
        try:
            with open(meta_tmp, "w", encoding="utf-8") as fp:
                json.dump(meta, fp, ensure_ascii=False)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(meta_tmp, meta_path)
        except OSError:
            # 边车写失败必须删除 —— 陈旧 meta 会让 list_runs 误读; 删掉即回退 state.json
            try:
                meta_path.unlink(missing_ok=True)
                meta_tmp.unlink(missing_ok=True)
            except OSError as exc:
                module_logger().warning(f"meta 边车删除失败(陈旧 meta 可能残留): {exc}")
