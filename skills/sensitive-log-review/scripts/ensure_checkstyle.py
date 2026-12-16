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
            try:
                os.link(part, jar)              # 只在 jar 不存在时成功：别的进程抢先装好的 jar 不能被我这份覆盖
            except FileExistsError:
                return ensure_checkstyle()      # 已被别的进程装好：按「已存在」处理，校验它的、不动它
            except OSError:                     # 文件系统不支持硬链接：退回换名
                os.replace(part, jar)
            ok, verify_msg = cs.verify_checkstyle_jar()
            if ok:
                return f"[OK] Checkstyle jar 已下载: {jar}"
            jar.unlink(missing_ok=True)
            reason = f"已下载到 {jar}，但引擎校验没通过，已丢弃（{verify_msg}）"
    except OSError as exc:
        reason = f"无法写入 {jar.parent}: {exc}"
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
    skipped = "本次做不了 POJO 注释检查，已跳过，其余审查照常进行"
    return f"[WARN] Checkstyle jar 取不到（{reason}）—— {skipped}"


def main() -> int:
    print(ensure_checkstyle())
    return 0  # 拿不到也算正常结束：非 0 退出码会让调用方中断流程


if __name__ == "__main__":
    raise SystemExit(main())
