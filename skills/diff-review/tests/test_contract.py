"""Static contract for diff-review: the text its prompt files duplicate must stay in sync."""
import re
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
LEVELS = ("recall-conventions", "xhigh", "max")

# Blocks the three multi-angle recipes carry as verbatim copies: a fix applied to one copy only is a silent drift.
SHARED_BLOCKS = {
    "phase 0": r"## Phase 0.*?(?=## Phase 1)",
    "angles A-C": r"### Angle A.*?(?=### Angle [DEF])",
    "conventions angle": r"Find the instruction files.*?rules these files state\.\n",
    "severity and summary rules": r"`severity` is one of:.*?when one fits better\)\.",
}
# recipe file -> the level(s) that SKILL.md's "Recipe default caps" line lists for it
CAP_OWNERS = {
    "low": "low",
    "recall-conventions": "medium/high",
    "xhigh": "xhigh",
    "max": "max",
}


def recipe(name):
    return (SKILL / "recipes" / f"{name}.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("block", sorted(SHARED_BLOCKS))
def test_shared_block_is_identical_in_every_recipe(block):
    pattern = SHARED_BLOCKS[block]
    found = {name: re.search(pattern, recipe(name), re.S) for name in LEVELS}
    assert all(found.values()), f"{block} is missing from a recipe"
    assert len({match.group(0) for match in found.values()}) == 1, f"{block} drifted between recipes"


def test_recipe_caps_match_skill_md():
    caps_line = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("Recipe default caps")[1]
    caps = {level: n for levels, n in re.findall(r"(\w+(?:/\w+)?) ≤(\d+)", caps_line) for level in levels.split("/")}
    for name, levels in CAP_OWNERS.items():
        expected = {caps[level] for level in levels.split("/")}
        stated = set(re.findall(r"at most \*\*(\d+) (?:entries|findings)\*\*", recipe(name)))
        assert stated == expected, f"recipes/{name}.md states {sorted(stated)}, SKILL.md says {sorted(expected)}"
