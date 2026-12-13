"""公共基础能力：常量、异常、原子落盘、跨平台文件锁、路径校验、Git diff 行号口径与日志。"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SKILL_NAME = "code-implementer"
STATE_VERSION = 1
SKILL_HOME = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME

EXIT_OK = 0
EXIT_FLOW = 1
EXIT_ERR = 2

FEATURE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

LOG = logging.getLogger(SKILL_NAME)


class ImError(Exception):
    """执行异常（退出码 2）：参数错、台账损坏、路径越界、IO 错误。"""

    def __init__(self, msg: str, nxt: str = "按 SKILL.md 工作流修正后重试"):
        super().__init__(msg)
        self.msg = msg
        self.next_ = nxt


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > IM_OUTPUT_DIR > <当前工作空间>/docs/agentspace/code-implementer。"""
    if output_dir:
        return Path(output_dir).resolve()
    env_dir = os.environ.get("IM_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def work_dir(out_dir: Path | None = None) -> Path:
    return Path(out_dir).resolve() if out_dir is not None else resolve_output_dir()


def features_dir(out_dir: Path) -> Path:
    return out_dir / "features"


def active_path(out_dir: Path) -> Path:
    return out_dir / "active"


def feature_path(out_dir: Path, slug: str) -> Path:
    return features_dir(out_dir) / f"{slug}.json"


def prompts_dir(out_dir: Path, slug: str) -> Path:
    return out_dir / "prompts" / slug


def validate_slug(slug: str) -> str:
    s = (slug or "").strip().lower()
    if not FEATURE_RE.fullmatch(s):
        raise ImError(
            f"特性名 `{slug}` 非法：须为 1–64 位小写 ASCII 字母/数字/连字符/下划线，且以字母或数字开头",
            "改用如 `order-export` 的 ASCII slug 后重试",
        )
    return s


def next_step(msg: str) -> None:
    print(f"next_step: {msg}")


def setup_logging(log_path: Path, create_dirs: bool = True) -> None:
    LOG.handlers.clear()
    LOG.setLevel(logging.INFO)
    if create_dirs:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(fh)
    else:
        LOG.addHandler(logging.NullHandler())


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ImError(f"{what}读不了（{path}）：{e}", "修正文件内容或路径后重试")


def read_raw(path: Path) -> str:
    """原样读取文本（保留换行符不自动改写，按 \\n 切分与 git diff 行号同口径）。"""
    return path.read_bytes().decode("utf-8", errors="replace")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str | None:
    try:
        return sha256_bytes(path.read_bytes())
    except OSError:
        return None


def rel_inside(repo: Path, raw_path: str, what: str = "路径") -> str:
    """将路径归一到目标仓库内相对路径（POSIX 斜杠），越界即抛 ImError。"""
    if not raw_path or not str(raw_path).strip():
        raise ImError(f"{what}不能为空")
    repo_res = repo.resolve()
    p = Path(raw_path)
    cand = (p if p.is_absolute() else (repo_res / p)).resolve()
    try:
        rel = cand.relative_to(repo_res).as_posix()
    except ValueError:
        raise ImError(f"{what}越出目标仓库：{raw_path}", "请提供目标仓库内的相对路径")
    if rel in ("", "."):
        raise ImError(f"{what}不能指向仓库根目录本身：{raw_path}")
    return rel


def resolve_doc_path(repo: Path, raw_path: str, what: str = "文档") -> tuple[Path, str, bool]:
    """解析文档路径：允许仓库内路径（推荐）或库外只读参考路径；返回 (绝对 Path, 展示路径, 是否在仓内)。"""
    if not raw_path or not str(raw_path).strip():
        raise ImError(f"{what}路径不能为空")
    repo_res = repo.resolve()
    p = Path(raw_path)
    cand = (p if p.is_absolute() else (repo_res / p)).resolve()
    if not cand.is_file():
        raise ImError(f"{what}不存在：{raw_path}", "核对文件路径后重试")
    if cand.suffix.lower() != ".md":
        raise ImError(f"{what}必须是 .md 文件：{raw_path}", "请提供 Markdown 文档路径")
    try:
        rel = cand.relative_to(repo_res).as_posix()
        return cand, rel, True
    except ValueError:
        return cand, str(cand), False


@contextlib.contextmanager
def ledger_lock(out_dir: Path):
    """OS 建议锁：进程崩溃自动释放，不留陈旧锁文件。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    lp = out_dir / "state.lock"
    fh = open(lp, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def odd_breaks(repo: Path, rel: str) -> bool:
    """文件含孤立 \\r 或 Unicode 行分隔符时，工具行号与 git diff 行号会错位。"""
    try:
        raw = (repo / rel).read_bytes()
    except OSError:
        return False
    text = raw.decode("utf-8", errors="replace")
    return chr(0x2028) in text or chr(0x2029) in text or "\r" in text.replace("\r\n", "")


def git_head_sha(repo: Path) -> str | None:
    """返回当前 git HEAD 的提交哈希（用于冻结 modify 模式行级检查基准）；无 HEAD 或非 git 仓返回 None。"""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    val = (proc.stdout or "").strip()
    return val if proc.returncode == 0 and val else None


def git_head_file_sha256(repo: Path, rel: str) -> str | None:
    """计算 git HEAD 中指定文件的 blob SHA-256（与 sha256_file 同口径，用于识别已还原的 WIP 文件）。"""
    try:
        proc = subprocess.run(
            ["git", "show", f"HEAD:{rel}"],
            cwd=repo,
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return sha256_bytes(proc.stdout)


def git_added_lines(
    repo: Path,
    rel: str,
    base_ref: str | None = None,
    degraded: list[str] | None = None,
) -> set[int] | None:
    """返回相对 base_ref（默认 HEAD）的新增行号集合；非 git 仓、未入库或基线不可达时保守返回 None（整文件扫描）。"""
    if base_ref:
        try:
            proc = subprocess.run(
                ["git", "-c", "core.quotePath=off", "diff", "-U0", base_ref, "--", rel],
                cwd=repo,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            if degraded is not None:
                degraded.append(f"基线 {base_ref[:8]} 对比失败，已保守退回整文件扫描")
            return None
        if proc.returncode != 0:
            # 基线 commit 不可达（如 rebase/gc/shallow fetch）：绝不静默退回 HEAD 放过已提交改动，直接保守退回整文件扫描并上报
            if degraded is not None:
                degraded.append(f"冻结基线 {base_ref[:8]} 已不可达，modify 文件已保守退回整文件检查")
            return None
        if not proc.stdout:
            try:
                tracked = subprocess.run(
                    ["git", "ls-files", "--error-unmatch", "--", rel],
                    cwd=repo,
                    capture_output=True,
                    timeout=15,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            return set() if tracked.returncode == 0 else None
        added: set[int] = set()
        for line in proc.stdout.split("\n"):
            m = _HUNK_RE.match(line)
            if not m:
                continue
            start = int(m.group(1))
            count = 1 if m.group(2) is None else int(m.group(2))
            for ln in range(start, start + count):
                added.add(ln)
        return added

    for refs in (("HEAD",), ()):
        try:
            proc = subprocess.run(
                ["git", "-c", "core.quotePath=off", "diff", "-U0", *refs, "--", rel],
                cwd=repo,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            continue
        if not proc.stdout:
            try:
                tracked = subprocess.run(
                    ["git", "ls-files", "--error-unmatch", "--", rel],
                    cwd=repo,
                    capture_output=True,
                    timeout=15,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            return set() if tracked.returncode == 0 else None
        added = set()
        for line in proc.stdout.split("\n"):
            m = _HUNK_RE.match(line)
            if not m:
                continue
            start = int(m.group(1))
            count = 1 if m.group(2) is None else int(m.group(2))
            for ln in range(start, start + count):
                added.add(ln)
        return added
    return None


def git_dirty_files(repo: Path) -> set[str] | None:
    """列出当前工作区相对 HEAD 已修改/新增的仓库相对路径（禁用八进制转义以支持中文路径）。"""
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotePath=off", "status", "--porcelain=v1", "-uall"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out: set[str] = set()
    for raw in proc.stdout.splitlines():
        if len(raw) < 4:
            continue
        path_part = raw[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part.startswith('"') and path_part.endswith('"'):
            path_part = path_part[1:-1]
        out.add(path_part.replace("\\", "/"))
    return out


_JS_TS_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", ".vue"}
_REGEX_PREV_CHARS = frozenset("(=,:[!&|?;{}")


def _can_start_js_regex(raw: str, pos: int) -> bool:
    """判断 JS/TS 中位于 pos 的 `/` 是否可作为正则字面量起点（避免把 `/['\"]/` 误判成字符串起点）。"""
    j = pos - 1
    while j >= 0 and raw[j] in " \t":
        j -= 1
    if j < 0 or raw[j] == "\n":
        return True
    if raw[j] in _REGEX_PREV_CHARS:
        return True
    # return /.../、case /.../、typeof /.../ 等关键字后
    m = re.search(r"\b(?:return|case|throw|in|of|typeof|void|delete|yield|await)$", raw[: j + 1])
    return bool(m)


def mask_comments_and_strings(raw: str, ext: str = ".java", *, mask_strings: bool = True) -> str:
    """保留全部换行符，将注释（及可选字符串/正则字面量）替换为空格。

    防失步设计：
    - 三引号块字符串（Java 文本块 `\"\"\"` / Python `\"\"\"`/`'''`）按整体配对；
    - 单行引号（`\"` / `'`）绝不跨换行，彻底避免 JSX 文本撇号（Operator's）把后文整文件吃成字符串；
    - JS/TS/JSX/TSX 识别正则字面量（如 `/['\"]/`）不触发引号失步。
    """
    out: list[str] = []
    i, n = 0, len(raw)
    ext_l = ext.lower()
    is_py = ext_l == ".py"
    is_js = ext_l in _JS_TS_EXTS
    while i < n:
        ch = raw[i]
        nxt = raw[i + 1] if i + 1 < n else ""
        # 行注释
        if (not is_py and ch == "/" and nxt == "/") or (is_py and ch == "#"):
            while i < n and raw[i] != "\n":
                out.append(" ")
                i += 1
            continue
        # 块注释 /* ... */
        if not is_py and ch == "/" and nxt == "*":
            out.append(" ")
            out.append(" ")
            i += 2
            while i < n:
                if raw[i] == "*" and i + 1 < n and raw[i + 1] == "/":
                    out.append(" ")
                    out.append(" ")
                    i += 2
                    break
                out.append("\n" if raw[i] == "\n" else " ")
                i += 1
            continue
        if not mask_strings:
            out.append(ch)
            i += 1
            continue
        # JS/TS 正则字面量 /.../
        if is_js and ch == "/" and nxt not in ("/", "*") and _can_start_js_regex(raw, i):
            j = i + 1
            in_cls = False
            closed = False
            while j < n and raw[j] != "\n":
                c = raw[j]
                if c == "\\" and j + 1 < n and raw[j + 1] != "\n":
                    j += 2
                    continue
                if c == "[":
                    in_cls = True
                elif c == "]":
                    in_cls = False
                elif c == "/" and not in_cls:
                    closed = True
                    j += 1
                    break
                j += 1
            if closed:
                out.extend(" " * (j - i))
                i = j
                continue
        # 三引号块字符串（Java 文本块 """ / Python """ 或 '''）
        if ch in ('"', "'") and raw[i : i + 3] == ch * 3 and (is_py or ch == '"'):
            delim = ch * 3
            out.extend("   ")
            i += 3
            while i < n:
                if raw[i] == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if raw[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if raw[i : i + 3] == delim:
                    out.extend("   ")
                    i += 3
                    break
                out.append("\n" if raw[i] == "\n" else " ")
                i += 1
            continue
        # 反引号模板字符串（仅 JS/TS 可跨行）
        if is_js and ch == "`":
            out.append(" ")
            i += 1
            while i < n:
                c = raw[i]
                if c == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if raw[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if c == "`":
                    out.append(" ")
                    i += 1
                    break
                out.append("\n" if c == "\n" else " ")
                i += 1
            continue
        # 单行字符串字面量（绝不跨换行，防止 JSX 撇号或未闭合引号污染后续代码行）
        if ch in ('"', "'"):
            quote = ch
            # 预检同行内是否存在配对闭合引号；不存在（如 JSX <p>Operator's manual</p>）则按普通字符保留
            j = i + 1
            closed_line = False
            while j < n and raw[j] != "\n":
                if raw[j] == "\\" and j + 1 < n and raw[j + 1] != "\n":
                    j += 2
                    continue
                if raw[j] == quote:
                    closed_line = True
                    j += 1
                    break
                j += 1
            if closed_line:
                out.extend(" " * (j - i))
                i = j
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_fences(lines: list[str]) -> list[bool]:
    """逐行判断是否位于 Markdown 围栏代码块内（支持 ``` 与 ~~~，长度匹配防嵌套误判）。"""
    flags, _ = parse_fences_with_status(lines)
    return flags


def parse_fences_with_status(lines: list[str]) -> tuple[list[bool], int | None]:
    """返回 (每行是否在围栏内, 若 EOF 仍未闭合则为开围栏的 1-indexed 行号，否则 None)。"""
    in_fence = False
    fence_char = ""
    fence_len = 0
    open_line: int | None = None
    flags: list[bool] = []
    for idx, raw in enumerate(lines, 1):
        s = raw.lstrip()
        if not in_fence:
            m = re.match(r"^(`{3,}|~{3,})", s)
            if m:
                in_fence = True
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                open_line = idx
                flags.append(True)
                continue
            flags.append(False)
        else:
            flags.append(True)
            m = re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$", s)
            if m:
                in_fence = False
                fence_char = ""
                fence_len = 0
                open_line = None
    return flags, (open_line if in_fence else None)
