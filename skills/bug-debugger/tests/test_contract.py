"""契约测试：SKILL.md ↔ bd.py 子命令对齐、frontmatter、语法解析与全目录零禁用词。"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

from bd.cli import build_parser
from bd.common import BANNED_WORDS

SKILL_ROOT = Path(__file__).resolve().parent.parent
SKILL_MD = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")


def test_all_subcommands_documented():
    parser = build_parser()
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    names = list(subs[0].choices.keys())
    assert names, "必须注册子命令"
    missing = [n for n in names if f"bd.py {n}" not in SKILL_MD]
    assert not missing, f"以下子命令未写入 SKILL.md：{missing}"


def test_skill_md_frontmatter_and_handoffs():
    assert SKILL_MD.startswith("---\n")
    head = SKILL_MD.split("---\n")[1]
    assert "name: bug-debugger" in head
    assert "description:" in head
    for target in ("smoke-tester", "function-bug-finder", "test-case-generator"):
        assert target in SKILL_MD, f"SKILL.md 须写清与 {target} 的上下游衔接"


def test_no_banned_prompt_words_anywhere_in_skill():
    hits: list[str] = []
    for path in [SKILL_ROOT / "SKILL.md", *sorted((SKILL_ROOT / "scripts").rglob("*.py"))]:
        txt = path.read_text(encoding="utf-8")
        if any(w in txt for w in BANNED_WORDS):
            hits.append(str(path.relative_to(SKILL_ROOT)))
    assert not hits, f"以下文件命中提示词禁用词：{hits}"


def test_all_python_files_parse_cleanly():
    for py in sorted(SKILL_ROOT.rglob("*.py")):
        ast.parse(py.read_text(encoding="utf-8"), filename=str(py))


def test_hitl_template_is_valid_and_refuses_unattended_runs():
    """HITL 采集模板：语法合法；没有终端时可读的 /dev/tty 就明确拒绝退出，
    绝不在无人值守下静默跑完（否则 verify 重跑抓不到报错特征会被误判成转绿）。"""
    import subprocess
    tpl = SKILL_ROOT / "references" / "hitl-loop.template.sh"
    assert subprocess.run(["bash", "-n", str(tpl)], capture_output=True).returncode == 0
    r = subprocess.run(
        ["bash", str(tpl), "/tmp/should-not-be-written.log"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 2 and "交互式终端" in r.stderr
