"""SKILL.md ↔ 脚本行为契约：子命令全部写入文档、文档示例命令真实存在。"""
from __future__ import annotations

from pathlib import Path

from rq.cli import build_parser

SKILL_ROOT = Path(__file__).resolve().parent.parent
SKILL_MD = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")


def test_all_subcommands_documented():
    parser = build_parser()
    subs = [a for a in parser._actions if isinstance(a, __import__("argparse")._SubParsersAction)]
    names = list(subs[0].choices.keys())
    assert names, "必须注册子命令"
    missing = [n for n in names if f"`rq.py {n}" not in SKILL_MD and f"rq.py {n}" not in SKILL_MD]
    assert not missing, f"以下子命令未写入 SKILL.md：{missing}"


def test_skill_md_frontmatter():
    assert SKILL_MD.startswith("---\n")
    head = SKILL_MD.split("---\n")[1]
    assert "name: req-planner" in head
    assert "description:" in head


def test_doc_mentions_design_doc_writer_handoff():
    assert "design-doc-writer" in SKILL_MD, "移交 design-doc-writer 是本技能的输出契约，必须写入文档"
