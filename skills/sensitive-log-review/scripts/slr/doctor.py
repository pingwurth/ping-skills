"""运行环境诊断（doctor）。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from slr.dictionary import (
    BLACKLIST_FILE,
    CORE_FILE,
    EN_US_DICT_FILE,
    EN_US_WHITELIST_FILE,
    EXTENDED_FILE,
    FIELD_RULES_FILE,
    RULES_DIR,
    WHITELIST_FILE,
    load_field_rules,
    load_word_set,
)
from slr.git_diff import resolve_repo
from slr.pojo_config import POJO_CONFIG_FILE
from slr.scanners.comment_scan import CHECKSTYLE_CONFIG, verify_checkstyle_jar
from slr.scanners.log_scan import LOG_SCANNER_CONFIG, load_log_config


def run_doctor(repo_path: Path) -> int:
    ok_all = True

    def report(level: str, name: str, detail: str) -> None:
        nonlocal ok_all
        if level == "FAIL":
            ok_all = False
        print(f"[{level}] {name}: {detail}")

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    report("OK" if sys.version_info >= (3, 10) else "FAIL", "Python", py_ver)

    git_bin = shutil.which("git")
    report("OK" if git_bin else "FAIL", "Git", git_bin or "未找到 git")
    if git_bin:
        try:
            root = resolve_repo(repo_path)
            report("OK", "Repo", str(root))
        except subprocess.SubprocessError as exc:      # git 超时 / 起不来：环境坏了，和「不是 git 仓库」不是一回事
            report("FAIL", "Repo", f"git 调用失败: {exc}")
        except (ValueError, OSError) as exc:
            report("WARN", "Repo", str(exc))

    java_bin = shutil.which("java")
    # 与 scan 对齐：缺 java 时只有变更里含需要做 POJO 注释检查的文件，scan 才以退出码 2 结束；doctor 一律报 FAIL，免得换一次变更就踩上
    report("OK" if java_bin else "FAIL", "Java", java_bin or "未找到 java：POJO 注释检查依赖 java，变更里有文件需要做 POJO 注释检查时 scan 以退出码 2 结束；只需日志审查可加 --skip-comments")
    cs_ok, cs_msg = verify_checkstyle_jar()
    report("OK" if cs_ok else "FAIL", "Checkstyle JAR", cs_msg)
    report("OK" if CHECKSTYLE_CONFIG.is_file() else "FAIL", "Checkstyle XML", str(CHECKSTYLE_CONFIG))

    for label, path in (
        ("log-scanner.json", LOG_SCANNER_CONFIG),
        ("sensitive-field-rules.json", FIELD_RULES_FILE),
        ("pojo.config", POJO_CONFIG_FILE),
        ("sensitive-data-classification.md", RULES_DIR / "sensitive-data-classification.md"),
    ):
        report("OK" if path.is_file() else "FAIL", label, str(path))

    # 词典文件必须存在且非空（防止 0 字节部署静默失效）
    for label, path, must_nonempty in (
        ("sensitive-core.txt", CORE_FILE, True),
        ("sensitive-extended.txt", EXTENDED_FILE, True),
        ("sensitive-words.blacklist", BLACKLIST_FILE, True),
        ("sensitive-words.whitelist", WHITELIST_FILE, False),
        ("en_US-large.txt", EN_US_DICT_FILE, True),
        ("en_US.whitelist", EN_US_WHITELIST_FILE, False),
    ):
        if not path.is_file():
            report("FAIL", label, f"文件缺失: {path}")
        else:
            try:
                words = load_word_set(path)
            except OSError as exc:                   # 读不了（权限 / 挂载坏了）：报 FAIL，doctor 的契约是只有 0 和 2
                report("FAIL", label, f"词典读不了: {path}（{exc}）")
                continue
            if must_nonempty and not words:
                report("FAIL", label, f"词典为空: {path}")
            else:
                report("OK", label, f"{len(words)} entries ({path})")

    try:
        rules = load_field_rules()
        load_log_config()
        report("OK", "Rules Parse", f"loaded {len(rules)} JR/T 0171 field rules")
    except Exception as exc:
        report("FAIL", "Rules Parse", str(exc))

    return 0 if ok_all else 2
