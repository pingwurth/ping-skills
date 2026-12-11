"""git 只读操作封装(仓库定位、文件枚举的唯一 git 通道)。

约定:
    - 一切 git 调用只读; 超时 GIT_TIMEOUT_SECONDS 秒。
    - 任何非零退出码或空输出都由调用方处理, 本层不抛异常 ——
      run() 返回 (ok, stdout); 非 git 目录时调用方退化到 os.walk。
    - crp 副本里的 porcelain_z / untracked_files 没有带过来: 本技能用不到, 而
      `git status` 会顺带刷新被审仓库的 .git/index, 与「被审仓库只读」相抵。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional

from . import config
from .logutil import module_logger


def _on_path(name: str) -> str:
    """不带目录的可执行名只在 PATH 的目录里解析成绝对路径(找不到原样返回), 不搜当前目录。

    Windows 的 CreateProcess 对不带目录的名字先搜父进程的当前目录: 宿主在被审仓库根下跑
    本脚本时, 仓库里放一个同名的可执行文件就会顶替真的。shutil.which 在 Windows 默认也先搜
    当前目录, 所以不能用它。
    """
    if os.path.dirname(name):
        return name
    exts = [""]
    if os.name == "nt":      # PATHEXT 缺省值同 cmd.exe
        exts += [ext for ext in (os.environ.get("PATHEXT") or ".EXE;.CMD;.BAT").split(os.pathsep) if ext]
    for directory in os.get_exec_path():
        if directory in ("", "."):
            continue
        for ext in exts:
            candidate = Path(os.path.abspath(directory)) / (name + ext)
            if candidate.is_file() and ((ext and os.name == "nt") or os.access(candidate, os.X_OK)):
                return str(candidate)
    return name


def run_argv(argv: list[str], cwd: str | Path) -> tuple[bool, str]:
    """执行任意只读子命令(git/gh 共用封装), 返回 (退出码是否为 0, stdout 去尾空白)。

    P6 回修: gh 探测原在 scope 手抄一份逐字相同的子进程封装 —— gitops.run
    的修复(如 c012 显式 utf-8/replace 防非 UTF-8 locale 崩)到不了副本;
    参数化 argv 后单一实现。
    """
    try:
        proc = subprocess.run(  # c012: 显式 utf-8/replace —— locale 编码在非 UTF-8 环境会 strict 崩
            [_on_path(argv[0]), *argv[1:]], cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=config.GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        module_logger().debug(f"{argv[0]} 执行失败({exc}) cwd={cwd}")
        return False, ""
    return proc.returncode == 0, proc.stdout.strip()


def run(args: list[str], cwd: str | Path) -> tuple[bool, str]:
    """执行 git 子命令, 返回 (退出码是否为 0, stdout 去尾空白)。

    超时/可执行缺失一律视为失败(ok=False), 不抛异常。
    """
    return run_argv(["git", *args], cwd)


def is_git_repo(cwd: str | Path) -> bool:
    ok, _ = run(["rev-parse", "--is-inside-work-tree"], cwd)
    return ok


def repo_root(cwd: str | Path) -> Optional[Path]:
    """仓库顶层目录; 非 git 仓库返回 None。"""
    ok, out = run(["rev-parse", "--show-toplevel"], cwd)
    return Path(out) if ok and out else None


def head_sha(cwd: str | Path) -> Optional[str]:
    ok, out = run(["rev-parse", "HEAD"], cwd)
    return out if ok and out else None


def ls_files(cwd: str | Path) -> list[str]:
    """已跟踪 + 未跟踪(未被忽略)的文件路径; 非 git 仓库或失败返回空列表。"""
    ok, out = run(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd)
    if not ok:
        return []
    return [p for p in out.split("\0") if p]
