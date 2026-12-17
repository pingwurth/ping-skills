#!/usr/bin/env python3
"""确保 Checkstyle jar 就位：已存在且 SHA256 校验通过则跳过；已存在但校验不过只提示、不覆盖；缺失则 wget → curl 下载到技能目录。

拿不到（两个命令都不存在或都失败、下载后 SHA256 不符、目录不可写）或已有 jar 校验不过时只打印一行 [WARN] 并以 0 退出：
POJO 注释检查由 scan 自动跳过，不中断技能流程。
"""

from __future__ import annotations

from pathlib import Path

# Checkstyle jar 下载地址（Checkstyle 官方 GitHub 发布件；内网不通时换成镜像地址；留空 = 不下载，直接提示跳过）
CHECKSTYLE_URL = "https://github.com/checkstyle/checkstyle/releases/download/checkstyle-13.7.0/checkstyle-13.7.0-all.jar"
# 下载后保存的目录：技能目录下的 scripts/checkstyle/（技能目录 = 本脚本所在 scripts/ 的上一级），按脚本自身位置算、不受当前目录影响
CHECKSTYLE_DIR = Path(__file__).resolve().parent.parent / "scripts" / "checkstyle"
# 下载后保存的文件名。目录 + 文件名必须与引擎查找的路径一致（slr/scanners/comment_scan.py 的 CHECKSTYLE_JAR），否则下载了 scan 也用不上
CHECKSTYLE_FILENAME = "checkstyle-13.7.0-all.jar"

import contextlib
import os
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import slr.scanners.comment_scan as cs  # noqa: E402

DOWNLOAD_TIMEOUT = 300  # 单个下载命令的最长秒数


def _download(url: str, dest: Path) -> str:
    """先 wget、再 curl（不存在或失败都顺延到下一个）。→ 空串 = 成功，否则是各次尝试的失败原因。"""
    # -O / -o 把落盘路径写死：两个工具都不会按 URL 或响应头自己起名
    attempts = (
        ("wget", ["wget", "-nv", "-T", "30", "-t", "2", "-O", str(dest), url]),
        ("curl", ["curl", "-fsSL", "--connect-timeout", "30", "-o", str(dest), url]),
    )
    reasons: list[str] = []
    for name, cmd in attempts:
        if shutil.which(name) is None:
            reasons.append(f"{name} 不存在")
            continue
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, errors="replace", timeout=DOWNLOAD_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            reasons.append(f"{name} 超时（{DOWNLOAD_TIMEOUT}s）")
            continue
        if proc.returncode == 0:
            return ""
        err_lines = [ln.strip() for ln in proc.stderr.splitlines() if ln.strip()]
        detail = f"：{err_lines[-1][:120]}" if err_lines else ""
        reasons.append(f"{name} 退出码 {proc.returncode}{detail}")
    return "；".join(reasons)


def ensure_checkstyle() -> str:
    """→ 打印给用户的一行结果；任何"拿不到"都是 [WARN]，调用方照常继续。"""
    jar = CHECKSTYLE_DIR / CHECKSTYLE_FILENAME
    if jar.is_file():
        # 已存在的 jar 也要过 SHA256：截断/被替换的坏 jar 不能报 OK。按既定取舍不自动覆盖已有文件，只提示
        ok, msg = cs.verify_checkstyle_jar()
        if ok:
            return f"[OK] Checkstyle jar 已存在: {jar}"
        if not cs.CHECKSTYLE_SHA256.is_file():
            # 这种情况「删 jar 重跑」是个死循环：重跑 → 下载 → 没基线照样校验不过 → 被丢弃
            return f"[WARN] {msg}，无法校验已有的 {jar}—— 请从技能安装包恢复该基线文件；本次做不了 POJO 注释检查"
        return f"[WARN] Checkstyle jar 已存在但校验没通过（{msg}），不自动覆盖—— 请删除它后重跑本脚本；本次做不了 POJO 注释检查"
    if not CHECKSTYLE_URL:
        return f"[WARN] 未配置下载地址（{Path(__file__).name} 开头的 CHECKSTYLE_URL），跳过 POJO 注释检查"
    # 先下到临时文件、成功才换名：半截文件留在正式路径上，下次会被当成"已存在"
    part = jar.with_name(f"{jar.name}.{os.getpid()}.part")
    try:
        jar.parent.mkdir(parents=True, exist_ok=True)
        reason = _download(CHECKSTYLE_URL, part)
        if not reason:
            # 先校验临时文件、再上正式路径：正式路径上只会出现校验过的内容，并发跑着的 scan 不会读到坏 jar
            ok, verify_msg = cs.verify_checkstyle_jar(part)
            if ok:
                try:
                    os.link(part, jar)          # 只在 jar 不存在时成功：别的进程抢先装好的 jar 不能被我这份覆盖
                except OSError:                 # FileExistsError = 位置被占了；别的 OSError = 文件系统不支持硬链接
                    if jar.is_file():           # 已被别的进程装好：按「已存在」处理，校验它的、不动它
                        return ensure_checkstyle()
                    if os.path.lexists(jar):
                        # 位置上是个目录 / 悬空的符号链接：装不进去，也不能在这里递归（is_file() 永远是 False，会无限重下）
                        reason = f"{jar} 的位置上不是一个普通文件（目录 / 悬空的符号链接），装不进去—— 请删除它后重跑本脚本"
                    else:
                        os.replace(part, jar)   # 退回换名，但仍然「只在 jar 不存在时才装」
                else:
                    return f"[OK] Checkstyle jar 已下载: {jar}"
            if jar.is_file():                 # 我这份是坏的，但别的进程已经装好了：按「已存在」处理，校验它的、不动它
                return ensure_checkstyle()
            if not reason:                         # 位置被占的那条提示已经写好了，别被「校验没通过」盖掉
                reason = f"已下载到 {jar}，但引擎校验没通过，已丢弃（{verify_msg}）"
    except OSError as exc:
        reason = f"无法写入 {jar.parent}: {exc}"
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
    skipped = "本次做不了 POJO 注释检查，已跳过，其余审查照常进行"
    return f"[WARN] Checkstyle jar 取不到（{reason}）—— {skipped}"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        # PYTHONIOENCODING=ascii / C locale 的 CI：中文结果不能把进程打成回溯 + 退出码 1，下面的「永远 0 退出」就落空了
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    print(ensure_checkstyle())
    return 0  # 拿不到也算正常结束：非 0 退出码会让调用方中断流程


if __name__ == "__main__":
    raise SystemExit(main())
