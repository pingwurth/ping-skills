"""Static contract for diff-review: the text its prompt files duplicate must stay in sync."""
import re
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
ALL_THREE = ("recall-conventions", "xhigh", "max")
ALL_FOUR = ("low",) + ALL_THREE
INLINE_PAIR = ("recall-conventions", "xhigh")

# Blocks that recipes carry as verbatim copies: a fix applied to one copy only is a silent drift.
# Each entry is (block name, regex, the recipes that must agree).
BLOCKS = [
    ("phase 0", r"## Phase 0.*?(?=## Phase 1)", ALL_THREE),
    ("angles A-C", r"### Angle A.*?(?=### Angle [DEF])", ALL_THREE),
    ("conventions angle", r"Find the instruction files.*?rules these files state\.\n", ALL_THREE),
    ("severity and summary rules", r"`severity` is one of:.*?when one fits better\)\.", ALL_THREE),
    ("inline verify", r"## Phase 2 — Verify inline.*?(?=## Phase 3|## Output)", INLINE_PAIR),
]
# The same rules stated in recipes that wrap their lines differently (prose vs bullets): they must agree word for word.
def _flex(sentence: str) -> str:
    return r"\s+".join(re.escape(word) for word in sentence.split())


SENTENCES = [
    ("unwalkable step", _flex(
        "A step this repo's source cannot settle (a library's or the environment's behaviour) "
        "caps the candidate at PLAUSIBLE — name that step."), ALL_THREE),
    ("boundary input", _flex(
        "When the candidate is about a loop, a bound or a parser, a drop also names the boundary "
        "input you checked it against (the empty input, its last character or element)"), ALL_THREE),
    ("report fallback", _flex("(SKILL.md §6's JSON fallback when the tool is unavailable)"), ALL_FOUR),
    ("closing rule", _flex(
        "Once the tool call has carried them, do not also print the findings as text, and do not "
        "create or publish an artifact of the review — the tool call is the report."), ALL_FOUR),
    ("conventions rules", r"Only flag a documented violation.*?report can cite it\.", ALL_THREE),
    ("conventions shape", r"Conventions/smell candidates use.*?forces a cut\.", ALL_THREE),
]
# recipe file -> the level(s) that SKILL.md's "Recipe default caps" line lists for it
CAP_OWNERS = {
    "low": "low",
    "recall-conventions": "medium/high",
    "xhigh": "xhigh",
    "max": "max",
}


def recipe(name):
    return (SKILL / "recipes" / f"{name}.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("block, pattern, recipes", BLOCKS, ids=[b[0] for b in BLOCKS])
def test_shared_block_is_identical_in_every_recipe(block, pattern, recipes):
    found = {name: re.search(pattern, recipe(name), re.S) for name in recipes}
    assert all(found.values()), f"{block} is missing from a recipe"
    copies = {match.group(0) for match in found.values()}
    assert len(copies) == 1, f"{block} drifted between recipes"


@pytest.mark.parametrize("block, pattern, recipes", SENTENCES, ids=[s[0] for s in SENTENCES])
def test_shared_sentence_agrees_word_for_word(block, pattern, recipes):
    found = {name: re.search(pattern, recipe(name), re.S) for name in recipes}
    assert all(found.values()), f"{block} is missing from a recipe"
    copies = {" ".join(match.group(0).split()) for match in found.values()}
    assert len(copies) == 1, f"{block} drifted between recipes"


@pytest.mark.parametrize("name", ALL_THREE)
def test_verified_recipes_have_no_finding_floor(name):
    """A finding floor would push a verifier to keep weak candidates, so the verifying recipes carry none."""
    text = recipe(name)
    assert "Target **at least" not in text, f"recipes/{name}.md brought back a finding floor"
    assert "no verify" not in text, f"recipes/{name}.md claims it does not verify"


def test_recipe_caps_match_skill_md():
    caps_line = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("Recipe default caps")[1]
    caps = {level: n for levels, n in re.findall(r"(\w+(?:/\w+)?) ≤(\d+)", caps_line) for level in levels.split("/")}
    for name, levels in CAP_OWNERS.items():
        expected = {caps[level] for level in levels.split("/")}
        stated = set(re.findall(r"at most \*\*(\d+) (?:entries|findings)\*\*", recipe(name)))
        assert stated == expected, f"recipes/{name}.md states {sorted(stated)}, SKILL.md says {sorted(expected)}"
