"""工作区基线快照、增量变更检测、变更指纹、路径分类与调试探针残留扫描。

「本次排障的改动」= 当前工作区相对 init 基线真正变了的文件：排障前就有的脏改动不算，
排障产物目录与运行产物（缓存、构建输出）也不算。git 状态读不到时一律报「不可读」而不是当作没有改动。
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

from .common import BdError, sha256_file, sha256_text
from .ledger import work_dir

MAX_SCAN_BYTES = 32 * 1024 * 1024   # 调试残留扫描读入上限；超出的文件会明确提示「没扫」
MAX_WALK_FILES = 200000    # 非 git 目录一次遍历最多看多少个文件
MAX_TEST_FILES = 5000      # 非 git 目录测试文件快照最多记多少条

_TEST_DIR_PARTS = {"test", "tests", "__tests__", "spec", "specs"}
# 带显式测试后缀的文件：放在哪个目录都算测试（JS/Go/Ruby 的伴随测试惯例就是和生产文件并排）
_TEST_FILE_RES = (
    re.compile(r".*_test\.\w+$"),
    re.compile(r".*_spec\.(?:rb|js|ts)$"),
    re.compile(r".*(?:Test|Tests|IT|TestCase)\.(?:java|kt|groovy|cs|scala|php|rb)$"),
    re.compile(r".*\.(?:test|spec|cy)\.(?:[jt]sx?|mjs|cjs|vue)$", re.IGNORECASE),
)
# 只有显式登记（--repro-test）时才认的测试命名：test_ 前缀在测试目录外可能是生产代码（src/test_utils.py）
_TEST_PREFIX_RES = (re.compile(r"^tests?_.*\.\w+$", re.IGNORECASE),)

_HIGH_RISK_BASENAMES = {
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "dockerfile",
}
# docker-compose.yml / docker-compose.prod.yaml / compose.override.yml 这一类
_HIGH_RISK_PREFIXES = ("docker-compose", "compose.")
_HIGH_RISK_DIR_PARTS = {"common", "core", "shared", "framework", "migrations", "migration"}
_HIGH_RISK_FILE_RES = (
    re.compile(r"^application[^/]*\.(?:ya?ml|properties)$", re.IGNORECASE),
    re.compile(r"^requirements[^/]*\.txt$", re.IGNORECASE),
    re.compile(r"^[^/]*\.env(?:\..+)?$", re.IGNORECASE),   # .env、.env.local、prod.env、prod.env.local
    re.compile(r"^config\.[^/]+$", re.IGNORECASE),
    re.compile(r".*\.sql$", re.IGNORECASE),
)

# 运行产物：工具缓存目录出现在路径任意一层都算
_CACHE_DIR_PARTS = {
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".gradle",
    "node_modules", ".cache", ".vite", ".next", ".nuxt", ".output", ".turbo", ".parcel-cache",
    ".angular", ".svelte-kit",
}
# 运行产物：构建输出目录只认仓库顶层或一级模块目录下的同名目录，且只过滤没被 git 跟踪的文件
# （被跟踪的 build/ 下放的是源码，照常计入变更；进了修复白名单的文件和测试文件也照常计入）
_ROOT_ARTIFACT_DIRS = {
    "target", "build", "dist", "out", "bin", "obj", "coverage", "htmlcov", "logs",
    "allure-results", "allure-report", "test-results", "playwright-report", "blob-report", ".nyc_output",
}
_ARTIFACT_SUFFIXES = (".pyc", ".pyo", ".pyd", ".class", ".o", ".log")
_ARTIFACT_BASENAMES = {".ds_store", "thumbs.db", ".coverage"}

DEBUG_RESIDUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tagged-debug", re.compile(r"\[DEBUG-[A-Za-z0-9_-]*")),
    ("py-debugger", re.compile(r"\b(?:i?pdb\.set_trace|breakpoint)\s*\(")),
    ("js-debugger", re.compile(r"^\s*debugger\s*;?\s*$")),
    ("java-debug-print", re.compile(r'System\.out\.println\s*\(\s*"\[DEBUG')),
    ("js-debug-log", re.compile(r"""console\.log\s*\(\s*['"]\[DEBUG""")),
)


# --------------------------------------------------------------------------- #
# git 调用
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """跑一条 git 命令。git 不在 PATH 等 OSError 按 127 返回，交给调用方按「git 不可用」处理。"""
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def _git_toplevel(repo: Path) -> Path | None:
    proc = _git(repo, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    top = proc.stdout.strip()
    return Path(top) if top else None


def _git_head(repo: Path) -> str:
    proc = _git(repo, "rev-parse", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def git_status_error(repo: Path) -> str:
    """git status 失败的原因（给「状态不可读」的报错用）。"""
    proc = _git(repo, "status", "--porcelain")
    return (proc.stderr.strip() or f"git status 退出码 {proc.returncode}")[:300]


def _looks_like_git_repo(repo: Path) -> bool:
    """目录本身或任一上级有 .git（目录或文件）：这里本该是个 git 工作区。"""
    try:
        here = repo.resolve()
    except OSError:
        return False
    return any((cur / ".git").exists() for cur in (here, *here.parents))


def _path_set(proc: subprocess.CompletedProcess[str]) -> set[str] | None:
    """-z 输出的路径集合；命令失败返回 None（表示「不知道」，调用方据此不做过滤）。"""
    if proc.returncode != 0:
        return None
    return {p for p in proc.stdout.split("\0") if p}


def _tracked_set(repo: Path) -> set[str] | None:
    return _path_set(_git(repo, "ls-files", "-z"))


def _base_tree(repo: Path, base_head: str) -> set[str] | None:
    return _path_set(_git(repo, "ls-tree", "-r", "-z", "--name-only", base_head, "--", "."))


# --------------------------------------------------------------------------- #
# 路径分类
# --------------------------------------------------------------------------- #
_OUT_REL_CACHE: dict[tuple[str, str], str] = {}


def is_own_artifact(repo: Path, rel: str) -> bool:
    """排障产物目录（OUT_DIR）落在目标仓库内时，它自己的文件不算代码变更。"""
    key = (str(repo), str(work_dir(repo)))
    if key not in _OUT_REL_CACHE:
        try:
            out_rel = work_dir(repo).resolve().relative_to(repo.resolve()).as_posix()
        except (OSError, ValueError):
            out_rel = ""
        # -o 指到仓库根本身属于误用：这时不能把整个仓库都当成产物
        _OUT_REL_CACHE[key] = "" if out_rel == "." else out_rel
    out_rel = _OUT_REL_CACHE[key]
    if not out_rel:
        return False
    return rel == out_rel or rel.startswith(out_rel + "/")


def _cache_artifact(rel: str) -> bool:
    parts = [p.lower() for p in rel.replace("\\", "/").split("/")]
    if any(p in _CACHE_DIR_PARTS for p in parts[:-1]):
        return True
    name = parts[-1]
    return (
        name in _ARTIFACT_BASENAMES
        or name.startswith(".coverage.")
        or name.endswith(_ARTIFACT_SUFFIXES)
    )


def _root_artifact_prefix(rel: str) -> str | None:
    dirs = [p.lower() for p in rel.replace("\\", "/").split("/")[:-1]]
    if dirs and dirs[0] in _ROOT_ARTIFACT_DIRS:
        return dirs[0]
    if len(dirs) >= 2 and dirs[1] in _ROOT_ARTIFACT_DIRS:
        return "/".join(dirs[:2])
    return None


def _is_build_output(rel: str, tracked: set[str] | None, keep: set[str]) -> bool:
    """这个路径算不算「命令跑出来的构建产物」。

    进了修复白名单 / 复现测试的文件、测试文件，以及被 git 跟踪的文件都不算——它们要照常进变更集和指纹。
    """
    if _cache_artifact(rel):
        return rel not in keep
    if rel in keep or is_test_file(rel) or _root_artifact_prefix(rel) is None:
        return False
    # tracked 为 None 表示读不到跟踪清单：宁可不过滤
    return tracked is not None and rel not in tracked


def is_runtime_artifact(rel: str, tracked: set[str] | None = None) -> bool:
    """运行复现/回归命令产生的缓存与构建产物（不视为源码变更）。

    tracked 给出 git 跟踪文件集合时，构建输出目录下被跟踪的文件不算产物；不给（非 git 目录）时只认工具缓存。
    """
    if _cache_artifact(rel):
        return True
    if tracked is None or rel in tracked:
        return False
    return _root_artifact_prefix(rel) is not None


def is_test_file(rel: str) -> bool:
    """测试文件 = 测试目录下的文件，或带显式测试后缀的文件。

    测试目录外仅凭 test_ 前缀命名的文件（src/test_utils.py）不算：它可能是生产代码，改动要进白名单才放行。
    """
    norm = rel.replace("\\", "/")
    parts = norm.split("/")
    if any(p.lower() in _TEST_DIR_PARTS for p in parts[:-1]):
        return True
    name = parts[-1]
    return any(pat.match(name) or pat.match(name.lower()) for pat in _TEST_FILE_RES)


def is_test_named(rel: str) -> bool:
    """显式登记为复现测试时可以接受的命名：测试文件，或测试目录外的 test_*.py。"""
    if is_test_file(rel):
        return True
    name = rel.replace("\\", "/").rsplit("/", 1)[-1]
    return any(pat.match(name) for pat in _TEST_PREFIX_RES)


def is_high_risk_path(rel: str) -> bool:
    """判定是否触及高危配置/构建/DDL/跨模块公共底层路径。"""
    norm = rel.replace("\\", "/")
    parts = [p.lower() for p in norm.split("/")]
    name = parts[-1]
    if name in _HIGH_RISK_BASENAMES or (
        name.startswith(_HIGH_RISK_PREFIXES) and name.endswith((".yml", ".yaml"))
    ):
        return True
    if any(pat.match(name) for pat in _HIGH_RISK_FILE_RES):
        return True
    if any(p in _HIGH_RISK_DIR_PARTS for p in parts[:-1]):
        return True
    return False


# --------------------------------------------------------------------------- #
# 基线
# --------------------------------------------------------------------------- #
def _read_text_lines(path: Path) -> tuple[list[str] | None, bool]:
    """文本文件的全部行。(None, True) 表示超过扫描上限没读，(None, False) 表示不是文本或读不了。"""
    try:
        if not path.is_file():
            return None, False
        if path.stat().st_size > MAX_SCAN_BYTES:
            return None, True
        raw = path.read_bytes()
    except OSError:
        return None, False
    if b"\x00" in raw[:4096]:
        return None, False
    return raw.decode("utf-8", errors="replace").splitlines(), False


def _extract_debug_lines(text: str) -> list[str]:
    hits: list[str] = []
    for line in text.splitlines():
        for _, pat in DEBUG_RESIDUE_PATTERNS:
            if pat.search(line):
                hits.append(line.strip())
                break
    return sorted(set(hits))


def _debug_lines_of(path: Path) -> list[str]:
    lines, _too_large = _read_text_lines(path)
    return _extract_debug_lines("\n".join(lines)) if lines else []


def _empty_baseline() -> dict:
    return {
        "is_git": False,
        "head": "",
        "dirty": {},
        "debug_lines": {},
        "tracked_files": {},
        "test_files": None,
    }


def _parse_porcelain_z(
    repo: Path, toplevel: Path, keep: set[str] | None = None
) -> dict[str, tuple[str, str | None]] | None:
    """工作区状态 → 相对 repo 的 POSIX 路径 -> (status_xy, sha256_or_None)，已剔除排障产物与运行产物。

    git status 失败返回 None：调用方必须当作「状态不可读」，不能当成没有改动。
    """
    proc = _git(repo, "status", "--porcelain", "-z", "-uall", "--", ".")
    if proc.returncode != 0:
        return None
    keep = keep or frozenset()
    repo_res = repo.resolve()
    entries = proc.stdout.split("\0")
    rows: list[tuple[str, Path, str]] = []
    tracked: set[str] | None = None
    out: dict[str, tuple[str, str | None]] = {}
    i = 0
    while i < len(entries):
        rec = entries[i]
        i += 1
        if len(rec) < 4:
            continue
        xy = rec[:2]
        raw_path = rec[3:]
        # 重命名/复制在 -z 模式下后跟旧路径条目
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            if i < len(entries):
                i += 1
        full = Path(os.path.normpath(os.path.join(str(toplevel), raw_path)))
        try:
            rel = full.relative_to(repo_res).as_posix()
        except ValueError:
            continue
        if is_own_artifact(repo, rel):
            continue
        if _cache_artifact(rel) and rel not in keep:
            continue
        rows.append((rel, full, xy))
        if _root_artifact_prefix(rel) is not None and tracked is None:
            tracked = _tracked_set(repo)
    for rel, full, xy in rows:
        if _is_build_output(rel, tracked, keep):
            continue
        out[rel] = (xy, sha256_file(full) if full.is_file() else None)
    return out


def capture_baseline(repo: Path, allow_no_git: bool = False) -> dict:
    """拍摄排障前工作区基线，隔离排障开始前已有的未提交修改与其中早就存在的调试打印。

    目录里有 .git 但 git 用不了（容器 safe.directory、没装 git、.git 损坏）时不悄悄降级：
    默认报错；带 allow_no_git 才按非 git 目录继续，并把原因记进基线。
    """
    toplevel = _git_toplevel(repo)
    if toplevel is None:
        base = _empty_baseline()
        if not _looks_like_git_repo(repo):
            return base
        why = git_status_error(repo)
        if not allow_no_git:
            raise BdError(
                f"目标目录是 git 仓库但 git 不可用：{why}",
                '修复 git 环境后重试（安装 git；容器里执行 `git config --global --add safe.directory <仓库路径>`；'
                '或处理损坏的 .git）。确要按非 git 目录排障，加 `init --allow-no-git --because "<用户原话>"`',
            )
        base["git_unavailable"] = why
        return base
    status_map = _parse_porcelain_z(repo, toplevel)
    if status_map is None:
        raise BdError(
            f"git 状态不可读，无法拍摄基线：{git_status_error(repo)}",
            "处理占用 .git 的操作（如残留的 .git/index.lock、正在跑的 git 进程）后重试；读不到真实状态时不继续",
        )
    dirty: dict[str, str | None] = {}
    debug_lines: dict[str, list[str]] = {}
    repo_res = repo.resolve()
    for rel, (_, digest) in status_map.items():
        dirty[rel] = digest
        if digest is not None:
            lines = _debug_lines_of(repo_res / rel)
            if lines:
                debug_lines[rel] = lines
    return {
        "is_git": True,
        "head": _git_head(repo),
        "dirty": dirty,
        "debug_lines": debug_lines,
        "tracked_files": {},
        "test_files": None,
    }


# --------------------------------------------------------------------------- #
# 非 git 目录降级：只对白名单/复现测试做内容哈希，对测试文件做大小+mtime 快照
# --------------------------------------------------------------------------- #
def _walk_files(repo: Path):
    skip = _CACHE_DIR_PARTS | _ROOT_ARTIFACT_DIRS | {".git", ".svn", ".hg", ".idea"}
    seen = 0
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)
        for name in sorted(files):
            seen += 1
            if seen > MAX_WALK_FILES:
                return
            yield Path(root) / name


def snapshot_tracked_files(repo: Path, rel_paths: list[str]) -> dict[str, str | None]:
    """对指定文件拍内容哈希。"""
    return {rel: sha256_file(repo.resolve() / rel) for rel in rel_paths}


def snapshot_debug_lines(repo: Path, rel_paths: list[str]) -> dict[str, list[str]]:
    """记下这些文件此刻已有的调试打印行：之后扫描残留时，早就存在的不算本次留下的。"""
    out: dict[str, list[str]] = {}
    for rel in rel_paths:
        lines = _debug_lines_of(repo.resolve() / rel)
        if lines:
            out[rel] = lines
    return out


def snapshot_test_files(repo: Path) -> dict[str, str]:
    """仓库里全部测试文件的 size:mtime 快照（非 git 目录靠它发现修复期新写/改动的回归单测）。"""
    out: dict[str, str] = {}
    repo_res = repo.resolve()
    for path in _walk_files(repo_res):
        try:
            rel = path.resolve().relative_to(repo_res).as_posix()
            st = path.stat()
        except (OSError, ValueError):
            continue
        if is_own_artifact(repo, rel) or not is_test_file(rel):
            continue
        out[rel] = f"{st.st_size}:{st.st_mtime_ns}"
        if len(out) >= MAX_TEST_FILES:
            break
    return out


# --------------------------------------------------------------------------- #
# 增量变更
# --------------------------------------------------------------------------- #
def _diff_non_git(repo: Path, baseline: dict) -> dict[str, list[str]]:
    repo_res = repo.resolve()
    added: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    tracked = baseline.get("tracked_files") or {}
    for rel, base_h in sorted(tracked.items()):
        cur_h = sha256_file(repo_res / rel)
        if cur_h == base_h:
            continue
        if cur_h is None:
            deleted.append(rel)
        elif base_h is None:
            added.append(rel)
        else:
            modified.append(rel)
    base_tests = baseline.get("test_files")
    if base_tests is not None:
        cur_tests = snapshot_test_files(repo)
        for rel in sorted(set(base_tests) | set(cur_tests)):
            if rel in tracked or base_tests.get(rel) == cur_tests.get(rel):
                continue
            if rel not in base_tests:
                added.append(rel)
            elif rel not in cur_tests:
                deleted.append(rel)
            else:
                modified.append(rel)
    return {"added": added, "modified": modified, "deleted": deleted}


def _diff_git(
    repo: Path, baseline: dict, toplevel: Path, keep: set[str]
) -> dict[str, list[str]] | None:
    repo_res = repo.resolve()
    base_head = baseline.get("head") or ""
    cur_head = _git_head(repo)
    base_dirty: dict[str, str | None] = baseline.get("dirty") or {}
    cur_map = _parse_porcelain_z(repo, toplevel, keep)
    if cur_map is None:
        return None
    # 基线时有 HEAD、现在读不出来：仓库状态出了问题，不能当作「没动过」
    if base_head and not cur_head:
        return None

    added_set: set[str] = set()
    mod_set: set[str] = set()
    del_set: set[str] = set()

    # HEAD 动过（排障期间有过提交）：提交里的文件也要过一遍，但只留本次排障真正改了的
    if base_head and cur_head and base_head != cur_head:
        proc = _git(repo, "diff", "--name-status", "-z", base_head, cur_head, "--", ".")
        if proc.returncode != 0:
            return None
        base_tree: set[str] | None = None
        parts = proc.stdout.split("\0")
        idx = 0
        while idx + 1 < len(parts):
            st = parts[idx]
            p1 = parts[idx + 1]
            idx += 2
            if not st:
                continue
            if st[0] in ("R", "C") and idx < len(parts):
                p2 = parts[idx]
                idx += 1
                candidates = [(p1, "D"), (p2, "A")]
            else:
                candidates = [(p1, st[0])]
            for raw_p, code in candidates:
                full = Path(os.path.normpath(os.path.join(str(toplevel), raw_p)))
                try:
                    rel = full.relative_to(repo_res).as_posix()
                except ValueError:
                    continue
                if is_own_artifact(repo, rel) or (_cache_artifact(rel) and rel not in keep):
                    continue
                if (
                    rel not in keep
                    and not is_test_file(rel)
                    and _root_artifact_prefix(rel) is not None
                ):
                    if base_tree is None:
                        base_tree = _base_tree(repo, base_head)
                    if base_tree is not None and rel not in base_tree:
                        continue
                cur_h = sha256_file(full)
                # 排障前就脏、内容没再变的文件被一起提交了：不算本次改动
                if rel in base_dirty and cur_h == base_dirty[rel]:
                    continue
                if cur_h is None:
                    del_set.add(rel)
                elif code == "A" and rel not in base_dirty:
                    added_set.add(rel)
                else:
                    mod_set.add(rel)

    for rel in sorted(set(base_dirty) | set(cur_map)):
        if rel in cur_map:
            xy, cur_h = cur_map[rel]
            if rel not in base_dirty:
                if cur_h is None:
                    del_set.add(rel)
                elif xy == "??" or xy.startswith("A"):
                    added_set.add(rel)
                else:
                    mod_set.add(rel)
            elif cur_h != base_dirty[rel]:
                if cur_h is None:
                    del_set.add(rel)
                elif base_dirty[rel] is None:
                    added_set.add(rel)
                else:
                    mod_set.add(rel)
        else:
            # 原本脏、现在干净：盘上内容和基线不一样才是本次改动（还原或提交了）
            cur_h = sha256_file(repo_res / rel)
            if cur_h != base_dirty[rel]:
                if cur_h is None:
                    del_set.add(rel)
                else:
                    mod_set.add(rel)

    # 同一文件只归一类：当前不存在归删除，新增优先于修改
    for rel in list(mod_set):
        if rel in del_set or rel in added_set:
            mod_set.discard(rel)
    for rel in list(added_set):
        if rel in del_set:
            if (repo_res / rel).is_file():
                del_set.discard(rel)
            else:
                added_set.discard(rel)

    return {
        "added": sorted(added_set),
        "modified": sorted(mod_set),
        "deleted": sorted(del_set),
    }


def diff_since_baseline(
    repo: Path, baseline: dict, keep: set[str] | None = None
) -> dict[str, list[str]] | None:
    """计算相对 init 基线实际发生变化的文件集合（added / modified / deleted）。

    keep 里的路径（修复白名单、复现测试）永不当成运行产物。git 状态读不到时返回 None——调用方必须中止。
    """
    if not baseline.get("is_git"):
        return _diff_non_git(repo, baseline)
    toplevel = _git_toplevel(repo)
    if toplevel is None:
        return None
    return _diff_git(repo, baseline, toplevel, keep or frozenset())


def all_changed_files(diff_info: dict[str, list[str]]) -> list[str]:
    return sorted(set(diff_info["added"]) | set(diff_info["modified"]) | set(diff_info["deleted"]))


def compute_changes_fingerprint(repo: Path, baseline: dict, keep: set[str] | None = None) -> str:
    """本次排障全部变更文件的内容指纹（verify → finish 防二次偷改）；只看内容，不看 HEAD 在哪。"""
    diff_info = diff_since_baseline(repo, baseline, keep)
    if diff_info is None:
        raise BdError("git 状态不可读，无法计算变更指纹", "处理占用 .git 的操作后重试")
    repo_res = repo.resolve()
    parts = []
    for rel in all_changed_files(diff_info):
        digest = sha256_file(repo_res / rel)
        parts.append(f"{rel}:{digest or 'DELETED'}")
    return sha256_text("\n".join(parts))


# --------------------------------------------------------------------------- #
# 调试探针残留
# --------------------------------------------------------------------------- #
def _added_lines_from_git_diff(repo: Path, rel: str, base_head: str) -> list[str] | None:
    ref = base_head or "HEAD"
    proc = _git(repo, "diff", "--unified=0", ref, "--", rel)
    if proc.returncode != 0 or not proc.stdout:
        return None
    added: list[str] = []
    for line in proc.stdout.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    return added


def scan_debug_residue(
    repo: Path, baseline: dict, diff_info: dict[str, list[str]]
) -> tuple[list[dict], list[str]]:
    """扫描本次排障新增行中的残留调试探针；基线里早就存在的调试打印不算。

    返回 (残留列表, 因超过扫描上限而没扫的文件)——后者由门禁以 WARN 报出，不悄悄放过。
    """
    repo_res = repo.resolve()
    is_git = bool(baseline.get("is_git"))
    base_head = baseline.get("head") or ""
    base_debug = baseline.get("debug_lines") or {}
    findings: list[dict] = []
    too_large: list[str] = []

    candidates = sorted(set(diff_info["added"]) | set(diff_info["modified"]))
    for rel in candidates:
        full = repo_res / rel
        if not full.is_file():
            continue
        lines_to_scan: list[str] | None = None
        if is_git and rel not in diff_info["added"]:
            lines_to_scan = _added_lines_from_git_diff(repo, rel, base_head)
        if lines_to_scan is None:
            lines, oversize = _read_text_lines(full)
            if lines is None:
                if oversize:
                    too_large.append(rel)
                continue
            lines_to_scan = lines
        ignored = set(base_debug.get(rel) or [])
        for line in lines_to_scan:
            stripped = line.strip()
            if not stripped or stripped in ignored:
                continue
            for kind, pat in DEBUG_RESIDUE_PATTERNS:
                if pat.search(line):
                    findings.append({"file": rel, "kind": kind, "snippet": stripped[:120]})
                    break
    return findings, too_large
