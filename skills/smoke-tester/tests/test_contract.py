"""契约自锁：SKILL.md / references 与 sm.py CLI 一致，env-template 合法，全文档禁用「假设」。"""
from __future__ import annotations

import json
from pathlib import Path

from sm.cli import build_parser
from sm.safety import validate_env_config

SKILL_ROOT = Path(__file__).resolve().parent.parent
BANNED_WORD = "假设"


def test_all_subcommands_documented_in_skill_md():
    skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    parser = build_parser()
    sub_actions = [a for a in parser._actions if getattr(a, "choices", None) and isinstance(a.choices, dict)]
    assert sub_actions
    cmds = set(sub_actions[0].choices.keys())
    for cmd in cmds:
        assert f"sm.py {cmd}" in skill_md, f"SKILL.md 缺少子命令说明：{cmd}"


def test_env_template_is_valid():
    tpl = json.loads((SKILL_ROOT / "references" / "env-template.json").read_text(encoding="utf-8"))
    norm = validate_env_config(tpl)
    assert norm["env_name"] == "test"
    assert "127.0.0.1" in norm["allow_hosts"]


def test_no_banned_hedge_word_in_docs():
    doc_files = [SKILL_ROOT / "SKILL.md", *sorted((SKILL_ROOT / "references").glob("*.md"))]
    for p in doc_files:
        text = p.read_text(encoding="utf-8")
        assert BANNED_WORD not in text, f"{p.relative_to(SKILL_ROOT)} 出现了禁用提示词"
