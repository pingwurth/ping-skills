"""git 只读操作封装(Phase 0 阶梯与漂移探测的唯一 git 通道)。

约定:
    - 一切 git 调用只读; 超时 GIT_TIMEOUT_SECONDS 秒。
    - 任何非零退出码或空输出都由调用方按"继续下降"处理, 本层不抛异常 ——
      run() 返回 (ok, stdout); 探测失败是阶梯的正常输入而非错误。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional

from . import config
from .logutil import module_logger


def _on_path(name: str) -> Optional[str]:
    """不带目录的可执行名只在 PATH 的目录里解析成绝对路径, 不搜当前目录; 找不到返回 None。

    Windows 的 CreateProcess 对不带目录的名字先搜父进程的当前目录: 宿主在被审仓库根下跑
    本脚本时, 仓库里放一个同名的 git.exe / gh.exe 就会顶替真的。shutil.which 在 Windows
    默认也先搜当前目录, 所以不能用它。找不到时也不退回裸名 —— 裸名在 Windows 一样会搜当前目录。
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
    return None


def run_argv(argv: list[str], cwd: str | Path) -> tuple[bool, str]:
    """执行任意只读子命令(git/gh 共用封装), 返回 (退出码是否为 0, stdout 去尾空白)。

    P6 回修: gh 探测原在 scope 手抄一份逐字相同的子进程封装 —— gitops.run
    的修复(如 c012 显式 utf-8/replace 防非 UTF-8 locale 崩)到不了副本;
    参数化 argv 后单一实现。
    """
    exe = _on_path(argv[0])
    if exe is None:                      # PATH 上没有: 不拿裸名去启动(Windows 会搜当前目录)
        module_logger().debug(f"{argv[0]} 不在 PATH 上, 未执行 cwd={cwd}")
        return False, ""
    try:
        proc = subprocess.run(  # c012: 显式 utf-8/replace —— locale 编码在非 UTF-8 环境会 strict 崩
            [exe, *argv[1:]], cwd=str(cwd), capture_output=True, text=True,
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


def porcelain_z(cwd: str | Path) -> list[dict]:
    """`git status --porcelain -z` 的结构化解析。

    -z 以 NUL 分隔记录, 可安全处理含空格/引号/非 ASCII 的路径(Windows 引号
    包裹问题); 每条记录 XY<sp>path 或 XY<sp>path<NUL>origpath(重命名)。
    F52 回修: 改走 run_argv —— 原版内联 subprocess.run 是 P6 docstring 自己
    记录的反模式(下一个 run_argv 级修复到不了这份副本); 行为不变
    (utf-8/replace、超时、失败返回空列表)。
    """
    ok, out = run_argv(["git", "status", "--porcelain", "-z", "-uall"], cwd)
    if not ok:
        return []
    entries: list[dict] = []
    fields = out.split("\0")
    i = 0
    while i < len(fields):
        rec = fields[i]
        if not rec:
            i += 1
            continue
        xy, path = rec[:2], rec[3:]
        entry = {"xy": xy, "path": path}
        # 重命名/拷贝记录后跟原始路径
        if xy and xy[0] in "RC" and path and i + 1 < len(fields) and fields[i + 1]:
            entry["orig_path"] = fields[i + 1]
            i += 1
        entries.append(entry)
        i += 1
    return entries


def untracked_files(cwd: str | Path) -> list[str]:
    """porcelain 中的 `??` 路径(git diff 不可见, Phase 0 必须显式累积)。"""
    return [e["path"] for e in porcelain_z(cwd) if e["xy"] == "??"]
