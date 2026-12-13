"""运行环境与规则集自检（doctor）。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from psr.config import (
    DEFAULT_RULES_FILE,
    REVIEW_RUBRIC_FILE,
    build_config,
    compile_path_pattern_check,
)
from psr.git_diff import resolve_repo


def run_doctor(repo_path: Path, config_path: Path | None = None) -> int:
    ok_all = True

    def report(level: str, name: str, detail: str) -> None:
        nonlocal ok_all
        if level == "FAIL":
            ok_all = False
        print(f"[{level}] {name}: {detail}")

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    report("OK" if sys.version_info >= (3, 9) else "FAIL", "Python", py_ver)

    git_bin = shutil.which("git")
    report("OK" if git_bin else "FAIL", "Git", git_bin or "未找到 git")

    resolved_repo: Path | None = None
    if git_bin:
        try:
            resolved_repo = resolve_repo(repo_path)
            report("OK", "Repo", str(resolved_repo))
        except (ValueError, OSError) as exc:
            report("WARN", "Repo", str(exc))

    for label, path in (
        ("default-rules.json", DEFAULT_RULES_FILE),
        ("review-rubric.md", REVIEW_RUBRIC_FILE),
    ):
        report("OK" if path.is_file() else "FAIL", label, str(path))

    try:
        cfg = build_config(resolved_repo, config_path)
        compile_path_pattern_check(cfg.public_path_patterns)
        enabled_n = sum(1 for r in cfg.rules.values() if r.enabled)
        report("OK", "Rules Parse", f"loaded {len(cfg.rules)} rules ({enabled_n} enabled)")
    except Exception as exc:
        report("FAIL", "Rules Parse", str(exc))

    return 0 if ok_all else 2
