"""契约自锁：SKILL.md / references 与 tc.py CLI 及门禁码保持一致，且全文档禁用「假设」。"""
from __future__ import annotations

from pathlib import Path

from tc.cli import build_parser
from tc.gates import GATE_CODES

SKILL_ROOT = Path(__file__).resolve().parent.parent
BANNED_WORD = "假设"


def test_all_subcommands_documented_in_skill_md():
    skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    parser = build_parser()
    sub_actions = [a for a in parser._actions if getattr(a, "choices", None) and isinstance(a.choices, dict)]
    assert sub_actions
    cmds = set(sub_actions[0].choices.keys())
    for cmd in cmds:
        assert f"tc.py {cmd}" in skill_md, f"SKILL.md 缺少子命令说明：{cmd}"


def test_all_gate_codes_documented_in_reference():
    fmt = (SKILL_ROOT / "references" / "case-format.md").read_text(encoding="utf-8")
    for code in GATE_CODES:
        assert f"`{code}`" in fmt, f"references/case-format.md 缺少门禁码：`{code}`"


def test_no_banned_hedge_word_in_docs():
    doc_files = [SKILL_ROOT / "SKILL.md", *sorted((SKILL_ROOT / "references").glob("*.md"))]
    for p in doc_files:
        text = p.read_text(encoding="utf-8")
        assert BANNED_WORD not in text, f"{p.relative_to(SKILL_ROOT)} 出现了禁用提示词"
