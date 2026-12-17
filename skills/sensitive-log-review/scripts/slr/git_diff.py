"""Git 变更范围与新增行号提取（git -C + 30s 超时 + -z 防路径转义 + 区分未跟踪与纯重命名）。"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

GIT_TIMEOUT_SECONDS = 30
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9._/@~^{}-]+\Z")     # \Z 而不是 $：$ 在结尾换行符前也能匹配，"main\n" 会被放过
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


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
    try:
        resolved = repo_path.resolve()
    except RuntimeError as exc:          # 指向自己的符号链接：Python 3.12 及以前 resolve() 会抛；路径明明在，不能说「目录不存在」
        raise ValueError(f"目录解析不了: {exc}") from None
    if not resolved.is_dir():
        raise ValueError(f"目录不存在: {resolved}")
    # 按字节读：仓库路径里有非 UTF-8 字节时，text=True 会把它换成 U+FFFD，后面的 git -C 全都失败
    proc = run_git(resolved, ["rev-parse", "--show-toplevel"], text=False)
    if proc.returncode != 0:
        raise ValueError(f"不是有效的 Git 仓库: {resolved}")
    return Path(os.fsdecode(proc.stdout.strip())).resolve()


def resolve_default_branch(repo: Path, requested: str | None) -> str:
    if requested:
        ref = validate_ref(requested)
        if run_git(repo, ["rev-parse", "--verify", "--quiet", ref]).returncode != 0:
            raise ValueError(f"Git 引用不存在: {ref}")
        return ref
    # 1. 优先尝试远端默认分支符号引用
    sym = run_git(repo, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    if sym.returncode == 0 and sym.stdout.strip():
        candidate = sym.stdout.strip()
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    # 2. 常见默认分支（绝不静默回退到 HEAD~1）
    for candidate in ("origin/main", "main", "origin/master", "master"):
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    raise ValueError("无法自动探测对比基准分支（未找到 origin/HEAD、main 或 master），请通过 --branch 显式指定")


def resolve_diff_base(repo: Path, base_ref: str) -> str:
    """解析与 HEAD 的共同祖先（merge-base），避免分支落后主干时把主干新提交反向计入本分支改动。"""
    proc = run_git(repo, ["merge-base", base_ref, "HEAD"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return base_ref


# 文件名 / 目录名里可能有非 UTF-8 字节（Linux 上合法）：原样放进报告，写 UTF-8 JSON 会出错。
# 扫描统一用「可显示名」——解不开的字节写成 %XX（字面的 % 写成 %25，保证一一对应），读文件时用 real_rel 换回去。
# 不用 U+FFFD：不同的坏名字会折叠成同一个显示名，分不清是哪个文件
_ESCAPED_BYTE_RE = re.compile(r"%[0-9a-f]{2}")


def to_display_path(real: str) -> str:
    """真实路径名 → 可显示名。"""
    text = os.fsencode(real).decode("utf-8", "surrogateescape")
    return "".join(
        f"%{ord(ch) - 0xDC00:02x}" if 0xDC80 <= ord(ch) <= 0xDCFF else "%25" if ch == "%" else ch
        for ch in text
    )


def real_rel(rel: str) -> str:
    """可显示名 → 真实路径名：对结果做 os.fsencode 得到磁盘上的原始字节。可显示名是按 UTF-8 读出来的，所以字面字符按 UTF-8 编回、
    %XX 还原成单字节（%25 → %），最后按进程自己的文件系统编码解成 str——进程不是 UTF-8 编码时（如 zh_CN.GBK）也回得到原字节。
    纯 ASCII、不带 % 的路径就是它本身，直接返回。"""
    if rel.isascii() and "%" not in rel:
        return rel
    raw = bytearray()
    i = 0
    while i < len(rel):
        m = _ESCAPED_BYTE_RE.match(rel, i)
        if m:
            raw.append(int(m[0][1:], 16))
            i = m.end()
        else:
            raw.extend(rel[i].encode("utf-8"))
            i += 1
    return os.fsdecode(bytes(raw))


def _display_rel(raw: bytes) -> str:
    """git 输出的路径字节 → 仓库相对可显示名。"""
    return _display_name(os.fsdecode(raw))


def _display_name(name: str) -> str:
    """真实路径名 → 可显示名。Windows 上把分隔符统一成 /；类 Unix 上反斜杠是合法的文件名字符，不能动。"""
    return to_display_path(name.replace("\\", "/") if os.name == "nt" else name)


def get_changed_java_files(repo: Path, base_ref: str) -> tuple[list[str], set[str]]:
    """返回 (变更 .java 相对路径列表, 按整个文件算新增的 .java 相对路径集合)。路径用可显示名，见 to_display_path。
    第二项是未跟踪的新文件和类型变了的文件（文件换成了符号链接，或反过来）：它们没有可比的行，diff 里的行号对不上内容。"""
    diff_base = resolve_diff_base(repo, base_ref)
    proc = run_git(
        repo,
        ["diff", "--name-only", "--diff-filter=ACMR", "-z", diff_base, "--"],
        text=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git diff 失败: {err}")
    # 按字节切分再转可显示名：直接按 UTF-8 解码会让非 UTF-8 文件名对不上磁盘上的文件
    files = [_display_rel(p) for p in proc.stdout.split(b"\0") if p and p.endswith(b".java")]

    # 类型变了的文件不在 ACMR 里（文件换成指向别处的符号链接，内容就全变了；悬空的由引擎记 file_missing），单列一次
    untracked_set: set[str] = set()
    replaced = run_git(repo, ["diff", "--name-only", "--diff-filter=T", "-z", diff_base, "--"], text=False)
    if replaced.returncode == 0:
        for p in replaced.stdout.split(b"\0"):
            if p and p.endswith(b".java"):
                norm = _display_rel(p)
                untracked_set.add(norm)
                if norm not in files:
                    files.append(norm)
    untracked = run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"], text=False)
    if untracked.returncode == 0:
        for p in untracked.stdout.split(b"\0"):
            if p and p.endswith(b".java"):
                norm = _display_rel(p)
                untracked_set.add(norm)
                if norm not in files:
                    files.append(norm)
    return sorted(files), untracked_set


_C_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, '"': 34, "\\": 92}


def _unquote_git_path(raw: str) -> str:
    """git 会把含引号 / 反斜杠 / 控制字符的路径做 C 转义并加引号（core.quotepath=false 也一样）：还原成原始路径。"""
    if len(raw) < 2 or not (raw.startswith('"') and raw.endswith('"')):
        return raw
    body = raw[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            out += ch.encode("utf-8")
            i += 1
            continue
        nxt = body[i + 1:i + 2]
        if nxt and nxt in "01234567":                # \\NNN = 原始字节
            j = i + 1
            while j < len(body) and j < i + 4 and body[j] in "01234567":
                j += 1
            out.append(int(body[i + 1:j], 8) & 0xFF)
            i = j
            continue
        out.append(_C_ESCAPES.get(nxt, 63))
        i += 2
    return os.fsdecode(bytes(out))


def _diff_header_path(raw: str) -> str | None:
    """`+++ ` 头里的路径 → 仓库相对路径；不是 b/ 侧（如 /dev/null）返回 None。"""
    path = _unquote_git_path(raw.strip())
    return _display_name(path[2:]) if path.startswith("b/") else None


def get_added_line_numbers(repo: Path, base_ref: str) -> dict[str, set[int]]:
    """一次 git diff -U0 批量提取每个 .java 文件的新增/修改行号集合（1-indexed）。"""
    diff_base = resolve_diff_base(repo, base_ref)
    # 按字节读：非 UTF-8 文件名经 text=True 会被换成 U+FFFD，和变更文件列表里的可显示名对不上
    # 前缀写死：仓库配了 diff.noprefix / mnemonicPrefix 时 `+++` 头没有 b/，新增行号表会整个是空的
    proc = run_git(
        repo, ["diff", "-U0", "--src-prefix=a/", "--dst-prefix=b/", "--diff-filter=ACMR", diff_base, "--", "*.java"], text=False,
    )
    if proc.returncode != 0:
        raise ValueError("git diff -U0 失败: " + proc.stderr.decode("utf-8", errors="replace").strip())

    added: dict[str, set[int]] = {}
    current_file: str | None = None
    hunk_lines_left = 0
    for raw_line in proc.stdout.split(b"\n"):         # 不用 splitlines()：它还按 \f \v 等分行，会把 hunk 窗口提前关掉
        line = os.fsdecode(raw_line)                            # 坏字节先保留成代理字符，文件头那一行再转成可显示名
        if hunk_lines_left > 0 and line[:1] in (" ", "+", "-"):
            hunk_lines_left -= 1               # hunk 内的行：内容形如 "++ b/x.java" 的新增行不是文件头
            continue
        if line.startswith("+++ "):
            current_file = _diff_header_path(line[4:])
            if current_file is not None:
                added.setdefault(current_file, set())
        elif line.startswith("@@ ") and current_file is not None:
            m = _HUNK_RE.match(line)
            if not m:
                continue
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            new_count = int(m.group(4)) if m.group(4) is not None else 1
            hunk_lines_left = old_count + new_count
            start = int(m.group(3))
            count = new_count
            if count > 0:
                added[current_file].update(range(start, start + count))
    return added


def is_path_changed_since(repo: Path, base_ref: str, rel_path: str) -> bool:
    """路径相对 base_ref 有差异（含未提交改动），或是未跟踪的新文件 → True。"""
    # 1 = 有差异；其他非 0（如 base_ref 不存在）说不清，按「有变更」处理：附注只会多提示一次评审
    if run_git(repo, ["diff", "--quiet", base_ref, "--", rel_path]).returncode != 0:
        return True
    return bool(run_git(repo, ["ls-files", "--others", "--exclude-standard", "--", rel_path]).stdout.strip())
