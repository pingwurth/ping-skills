"""Contract for diff-review: the text its prompt files duplicate must stay in sync, and the git
behaviour its target classification relies on must hold on this machine."""
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
ALL_THREE = ("recall-conventions", "xhigh", "max")
ALL_FOUR = ("low",) + ALL_THREE
INLINE_PAIR = ("recall-conventions", "xhigh")
SWEEP_PAIR = ("xhigh", "max")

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
    ("spec twin kept aside", _flex(
        "when the cap cuts the correctness/standards one, its Spec finding is reported on the Spec "
        "axis instead — SKILL.md §5"), ALL_THREE),
    ("pass half-believed candidates through", _flex(
        "Pass every candidate with a nameable failure scenario through — finders that silently drop "
        "half-believed candidates are the dominant cause of misses."), ALL_THREE),
    ("sweep focus", _flex(
        "the diff and enclosing functions looking ONLY for defects not already listed. Do not "
        "re-derive or re-confirm anything already there — the job is gaps. Focus on what the first "
        "pass tends to miss: moved/extracted code that dropped a guard or anchor; second-tier "
        "footguns (dataclass default evaluated once, `hash()` non-determinism, lock-scope shrink, "
        "predicate methods with side effects); setup/teardown asymmetry in tests; config defaults "
        "flipped."), SWEEP_PAIR),
    ("smell baseline", _flex(
        "scan the diff against its 12 Fowler smell heuristics (repo standards override; skip tooling "
        "territory; smells are always `nit` judgement calls labeled `\"possible <Smell>\"`)."),
     ALL_THREE),
    ("sweep action", _flex(
        "Surface **up to 8 additional candidates**, each naming a defect not already on the list."),
     SWEEP_PAIR),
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


def skill_text() -> str:
    return (SKILL / "SKILL.md").read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    return text.split(start)[1].split(end)[0]


PARSE = ("## 1. Parse the arguments", "## 2.")
PICK = ("## 2. Pick the level", "## 3.")
CAP = ("## 3. Cap the findings", "## 4.")
RESOLVE = ("## 4. Resolve the target", "## 5.")
RUN = ("## 5. Run the review", "## 6.")
REPORT = ("## 6. Report", "## 7.")


def skill_section(bounds) -> str:
    return section(skill_text(), *bounds)


def test_base_target_is_named_in_every_list_of_target_kinds():
    """A commit-like token read as a branch reviews the range's complement silently, so the base must stay a named target kind."""
    text = skill_text()
    assert "<base>" in text.split("argument-hint:")[1].splitlines()[0], "argument-hint lost the base"
    assert "branch/base/path" in text.split("description:")[1].splitlines()[0], "description lost the base"
    assert "a base" in re.search(r"- \*\*target\*\*.*?(?=\n\n)", text, re.S).group(0), "§1 lost the base"
    parse = section(text, *PARSE)
    assert len(re.findall(_flex("branch, base or path"), parse)) == 4, "§1 calls a commit-like target a branch or a path again"
    resolve = section(text, *RESOLVE)
    assert "git diff <base>...HEAD" in resolve, "§4 lost how a base is read"
    scope = _flex("no target, a base, a path, or a branch whose tip HEAD is at")
    assert re.search(scope, resolve), "§4's working-tree scope lost the base"


def test_target_is_classified_in_a_fixed_order():
    """`git branch --list <token>` glob-matches short names: a full refname fell through to the
    base arm (the range's complement, silently), a glob path matched a branch, and git gives a
    bare name it shares with a tag to the tag — silently so under core.warnAmbiguousRefs=false.
    So §4 takes a local branch first, by its own full name, then classifies by the full name the
    bare token resolves to, and reads a branch by that name."""
    resolve = skill_section(RESOLVE)
    spans = {" ".join(span.split()) for span in re.findall(r"`([^`]+)`", resolve)}
    git_spans = {span for span in spans if span.startswith("git ")}
    assert not re.search(r"git (?:branch|tag|for-each-ref|show-ref|ls-remote)\b", " ".join(git_spans)), \
        "§4 classifies with an enumeration command again"
    assert {span for span in git_spans if span.startswith("git rev-parse")} == {
        "git rev-parse --verify --symbolic-full-name refs/heads/<token>",
        "git rev-parse --verify --symbolic-full-name <token>",
        "git rev-parse <full name>", "git rev-parse origin/HEAD", "git rev-parse HEAD",
    }, "§4 resolves a target with a probe other than these"
    assert resolve.index("symbolic-full-name refs/heads/<token>") < resolve.index("symbolic-full-name <token>"), \
        "§4 no longer looks a local branch up first"
    assert re.search(_flex("the first line that fits decides"), resolve), "§4 lost the order of its classification"
    assert resolve.index("refname is ambiguous") < resolve.index("Anything else it prints"), \
        "§4 lets the catch-all base line swallow the ambiguous case"
    assert re.search(_flex("another ref such as `ORIG_HEAD` or `refs/stash`"), resolve), "§4 lost the arm for other refs"
    assert "git rev-parse --abbrev-ref HEAD" not in resolve, "§4 compares branches by short name again"
    assert "symbolic-full-name HEAD" not in resolve, "§4 gates the working tree by branch names again"
    gate = _flex("`git rev-parse <full name>` and `git rev-parse HEAD` print the same commit")
    assert re.search(gate, resolve), "§4 lost the commit comparison that keeps a detached HEAD or a remote-tracking name in scope"
    assert "git diff origin/HEAD...<full name>" in resolve, "§4 lost the full-name branch read"
    fallback = _flex("When `origin/HEAD` does not resolve, `git diff main...<full name>`, then `git diff "
                     "master...<full name>` when `main` is no branch there")
    assert re.search(fallback, resolve), "§4 names a default branch for a target without saying how to find one"
    assert re.search(_flex("or by the bare token when no tag carries the name"), resolve), \
        "§4 reads an ambiguous name only as a tag again"
    assert "git diff origin/HEAD...<branch>" not in resolve, "§4 reads a branch by the bare token again"
    assert "git rev-parse <token>" not in resolve, "§4 resolves a bare token again: git gives it to a tag of the same name"
    assert "refs/tags/<token>" in resolve, "§4 lost how a name a tag shares is read"
    assert "Bare `HEAD` means a detached checkout" in resolve, "§4 lost the detached checkout"
    assert re.search(_flex("review it exactly as with no target, as if none had been passed"), resolve), \
        "§4 lost how a detached checkout is read"
    assert "recipe's Phase 0 commands" not in resolve, \
        "§4 points a detached checkout at a phase the recipes switch off for a named target"
    assert not re.search(_flex("bare `HEAD` on a detached checkout"), resolve), "§4 reads a detached HEAD as a base again"
    assert "git rev-parse origin/HEAD" in resolve, "§4 lost the default branch's tip"
    tip_switch = _flex("read it as a base, with the full name as `<base>`, and one line says so")
    assert re.search(tip_switch, resolve), "§4 switches a tip to a base read without saying so"
    assert "<remote>/<token>" in resolve, "§4 lost the retry for a branch that exists only on the remote"
    on_disk = _flex("(`ls -d <token>` and `git ls-files -- <token>` both come back empty)")
    assert re.search(on_disk, resolve), "§4 lets the remote retry take a path that is in the checkout or the index"
    assert "the first that has it wins" in resolve, "§4 lost the tie-break between remotes"
    assert "git merge-base <base> HEAD" in resolve, "§4 lost the notice for a base on another branch"
    assert re.search(_flex("holds spaces or glob characters in quotes"), resolve), "§4 lost the quoting of tokens with spaces or globs"


def test_a_quoted_path_with_glob_characters_is_disclosed_as_a_pattern():
    """Quotes stop the shell, not git: to git the pathspec is still a pattern, so a literal `f?txt`
    was reviewed together with the `f.txt` it matches, and no line said so. A glob typed on purpose
    must keep matching, which is why the fix is a disclosure and not `:(literal)`."""
    resolve = skill_section(RESOLVE)
    pattern = _flex("git takes a `<path>` that holds glob characters as a pattern, and every file "
                    "it matches is in scope, the untracked listing included")
    assert re.search(pattern, resolve), "§4 lost that git still reads a quoted glob path as a pattern"
    assert re.search(_flex("one line then says how many files are in scope"), resolve), \
        "§4 lets a glob path put files in scope without a line saying how many"
    assert not re.search(_flex("when the diff shows more than the path typed"), resolve), \
        "§4 keys the disclosure on the diff alone: the untracked listing glob-matches the same way"
    assert not re.search(r":\(literal\)", resolve), \
        "§4 switches glob paths to literal pathspecs: a glob typed on purpose would then match nothing"


def test_a_pr_head_that_is_not_local_is_judged_from_the_diff_in_both_layers():
    """§4 ended "judge from the diff alone and report nothing from that file" while §5 said "judge the
    candidates by reading". For the same target — a PR/MR whose head commit is not in this repository
    — one layer read as a zero-finding review and the other as a review that reads."""
    text = skill_text()
    assert "report nothing from that file" not in text, "§4 reads as 'report no finding for that file' again"
    assert re.search(_flex("judge from the diff alone: a finding may rest on the diff, never on this checkout's "
                           "copy of the file"), text), \
        "§4 lost how a file whose reviewed copy cannot be read is judged"


def test_subagents_get_the_diff_alone_for_a_pr_head_that_is_not_local():
    """A subagent never sees SKILL.md, so §5's rule for a PR/MR whose head commit is not in this
    repository could not reach it, while the recipe promised reviewed-side copies that do not exist:
    the subagents read this checkout's copies — the wrong side."""
    text = recipe("max")
    phase1 = section(text, "## Phase 1", "### Angle A")
    rule = _flex("When the target is a PR/MR whose head commit is not in this repository (SKILL.md §5), no "
                 "reviewed-side copy exists to hand over: every subagent — finders, verifiers and the sweep "
                 "alike — gets the diff alone and is told that it does; it judges from the diff, trusts "
                 "nothing in this checkout's files and runs nothing.")
    assert re.search(rule, phase1), \
        "recipes/max.md hands subagents copies that cannot exist for a PR head that is not local"
    assert re.search(_flex("give it the diff and the reviewed side's file(s) as Phase 1 hands them"), text), \
        "recipes/max.md hands verifiers reviewed-side files without Phase 1's exception"
    assert re.search(_flex("Hand it the diff and the reviewed side's files exactly as in Phase 1, plus the "
                           "verified list"), text), \
        "recipes/max.md hands the sweep reviewed-side files without Phase 1's exception"


def test_verify_skips_a_pr_head_that_is_not_local():
    """/verify would run this checkout's working tree: a side that a PR/MR whose head commit is not in
    this repository never had."""
    assert re.search(_flex("or the target is a PR/MR whose head commit is not in this repository (§5: there is no "
                           "tree of the reviewed side to run), skip it"), skill_text()), \
        "§9 lets /verify run for a PR head that is not local"


def test_path_by_path_advice_leaves_out_a_base():
    """A path target cannot carry a base or a branch along: re-running per path would silently
    review another range (since `origin/HEAD`, not since the base or the branch)."""
    report = skill_section(REPORT)
    splittable = _flex("no target, a directory path, a glob path matching several files, a detached `HEAD`, "
                       "a branch whose tip HEAD is at, or a tip read as a base")
    assert re.search(splittable, report), "§6 lost what path by path can re-read"
    assert not re.search(_flex("(no target, a path,"), report), "§6 offers path by path for a single-file path again"
    assert not re.search(_flex("no target, a base, a path"), report), "§6 offers path by path for a base again"
    assert re.search(_flex("a path target cannot carry a base or a branch along"), report), "§6 lost why"
    assert re.search(_flex("or a path that names or matches one file has no smaller scope to split into"), report), \
        "§6 lost that a path naming or matching one file cannot be split"
    assert re.search(_flex("Only when more than 32 survived, add how to go further"), report), \
        "§6 offers path by path for every cap again (noise when far fewer than 32 survived)"
    text = skill_text()
    assert "notice lines §1–§4 ask for" in text, "§4's notice lines are not covered by the failure protocol"
    both_hosts = _flex("A left-out line (§6) is said to the user before posting and goes into no comment and no note")
    assert re.search(both_hosts, text), "§8 lost where the left-out line goes for one of the two hosts"


def test_comment_on_another_target_keeps_the_report_where_section_6_puts_it():
    """§8 told the executor to print the findings to the terminal for a target that is not a PR/MR,
    while §6 forbids printing them as text once ReportFindings has carried them."""
    text = skill_text()
    assert "print the findings to the terminal" not in text, "§8 prints the findings as text again"
    assert "or print the findings" not in text, "§8 prints the findings as text as a --comment fallback again"
    assert re.search(_flex("when that cannot post either and the report tool §6 names is unavailable too, print "
                           "the findings"), text), "§8 lost when the last --comment fallback may print"
    assert re.search(_flex("When a post fails on either host and the findings were not printed in its place, one "
                           "line says that the comments were not posted"), text), \
        "§8 lets a failed post go unsaid when the report tool carries the findings"
    assert re.search(_flex("If the target is not a PR/MR, `--comment` changes nothing: the findings are reported as "
                           "§6 has it, and, when a report is made, one line says `--comment` was ignored"), text), \
        "§8 says --comment was ignored even where the failure protocol allows one sentence only"


def test_the_left_out_line_example_adds_up():
    """The example is copied verbatim: its headline must equal the per-axis counts it lists."""
    report = " ".join(skill_section(REPORT).split())
    example = re.search(r'"Left out by the cap of (\d+): (\d+) findings — (\d+) `nit`, (\d+) `pre_existing` '
                        r'on correctness/standards; (\d+) `important` on spec\."', report)
    assert example, "§6 lost its left-out line example"
    _cap, total, *counts = map(int, example.groups())
    assert sum(counts) == total, "§6's example headline does not equal the per-axis counts it lists"


def test_recipes_agree_with_the_report_on_max_findings_all():
    """§6 tells the user `--max-findings all` lifts the cap; a recipe that only ever lowers it
    would keep the report at its level default after the re-run."""
    for name in ALL_FOUR:
        text = recipe(name)
        assert re.search(_flex("(or the `--max-findings` cap; ceiling 32)"), text), f"recipes/{name}.md words the cap differently"
        assert "if lower" not in text, f"recipes/{name}.md caps `--max-findings all` below its level"
    report = skill_section(REPORT)
    advice = _flex("when a cap left them out, `--max-findings all` lifts it (up to 32)")
    assert re.search(advice, report), "§6 lost the advice the recipes' cap wording agrees with"
    assert re.search(_flex("Only when more than 32 survived"), report), "§6 offers `--max-findings all` for a ceiling cut again"


def test_low_recipe_lists_untracked_files_in_its_one_step():
    """low reads the diff in one step. Stated apart from that step, the untracked listing was
    skipped in 2 of 15 real runs: two real bugs in an untracked file were neither reported nor
    counted, and one run took a file the diff shows as new for the untracked one."""
    turn = section(recipe("low"), "## Turn 1 — read", "## Turn 2")
    for form in ("`git diff origin/HEAD...HEAD; git diff HEAD; git ls-files --others --exclude-standard`",
                 "`git diff main...HEAD; git diff HEAD; git ls-files --others --exclude-standard`"):
        assert re.search(_flex(form), turn), "recipes/low.md reads the diff without listing untracked files"
    assert re.search(_flex("a file the diff shows as new is not one of them"), turn), \
        "recipes/low.md lets a new file in the diff pass for the untracked one"
    assert re.search(_flex("the untracked listing included, wherever §4 puts the working tree in scope"), turn), \
        "recipes/low.md reads a target without listing untracked files"


@pytest.mark.parametrize("name", ALL_THREE)
def test_the_untracked_listing_is_not_gated(name):
    """In the three Phase-0 recipes the untracked listing sat inside "If there are uncommitted
    changes, or the range diff is empty, also run `git diff HEAD`". Read through `git diff HEAD`
    alone — empty for an untracked file — that gate skipped the one command that lists a new file:
    the miss low.md had in 2 of 15 real runs, fixed there first."""
    phase0 = section(recipe(name), "## Phase 0", "## Phase 1").rstrip()
    listing = _flex("the review often runs before the commit. Untracked new files are in scope whatever the two "
                    "diffs printed: no `git diff` shows them, so `git ls-files --others --exclude-standard` lists "
                    "them and each is reviewed as wholly added. Treat the diff and those files as the review scope.")
    match = re.search(listing, phase0)
    assert match, f"recipes/{name}.md lists untracked files only under the `git diff HEAD` gate"
    assert match.end() == len(phase0), f"recipes/{name}.md re-qualifies the untracked listing after its sentence"


def test_a_mistyped_level_is_the_target_only_when_something_of_that_name_exists():
    """§4 classifies every token, a missing one as a path. So "§4's classification gives it a
    kind" made the exception hold for every mistyped level: `/diff-review hihg` read a path
    `hihg` and stopped at the failure sentence instead of reviewing at the default level."""
    parse = skill_section(PARSE)
    exists = _flex("§4's classification makes it a branch or a base, or it is a path in the checkout or in the index")
    assert re.search(exists, parse), "§1 no longer says how a mistyped level's name is found to exist"
    assert "gives it a kind" not in parse, "§1 takes a kind from §4 for a token that does not exist"
    assert "git ls-files -- <token>" in parse, "§1 no longer counts the index"


def test_the_unpacked_tree_is_read_by_the_full_name():
    """`git archive dup` packs the tag's tree when a branch and a tag share the name: a finding
    on the branch side was then verified against a tree where the code does not exist. For every
    other target kind the full name was the base's own ref or nothing, so §5 now names the tree
    to copy: the working tree wherever it is in scope, a branch's or a PR/MR's head commit."""
    text = skill_text()
    assert re.search(_flex("`git archive <full name> | tar -x -C <scratch dir>`"), text), \
        "§5 unpacks the tree by a name other than the full one"
    assert "git archive <branch>" not in text, "§5 unpacks the tree by the bare token again"
    run = skill_section(RUN)
    assert re.search(_flex("a plain copy of the working tree wherever the working tree is in scope (§4)"), run), \
        "§5 lost the copy that carries the uncommitted changes"
    assert re.search(_flex("the tree at a base's own ref is the one from before the change"), run), \
        "§5 lets a base be unpacked by its own ref"
    assert re.search(_flex("the PR/MR's head commit in place of `<full name>` for a PR/MR"), run), \
        "§5 leaves a PR/MR without a tree to unpack"
    assert not re.search(_flex("repository (`git archive <full name>"), text), \
        "§5 offers one unpack command for every target kind again"
    assert re.search(_flex("`git ls-remote origin refs/pull/<n>/head` prints a PR's head commit, `git ls-remote "
                           "origin refs/merge-requests/<n>/head` an MR's"), run), \
        "§5 names no command that prints a PR/MR's head commit"
    assert re.search(_flex("it is in this repository when `git cat-file -e <head commit>` exits 0. `gh pr diff` "
                           "and `glab mr diff` do not fetch it. When it is not, nothing is unpacked or run: "
                           "the candidates are judged from the diff alone, as §4 reads it"), run), \
        "§5 lost how to tell whether that commit is local, or what happens when it is not"


def test_the_working_tree_gate_compares_commits_for_a_branch_at_the_tip_only():
    """`<full name>` is a branch's. Stated after the whole list "a base, a path, or a branch whose
    tip HEAD is at", the comparison could be read as gating base and path too, and `git diff HEAD`
    left out of a review of a base."""
    resolve = skill_section(RESOLVE)
    gate = _flex("when the target is a base or a path, or a branch whose tip HEAD is at "
                 "(`git rev-parse <full name>` and `git rev-parse HEAD` print the same commit")
    assert re.search(gate, resolve), "§4 lets the commit comparison be read as gating a base or a path"


def test_a_typed_head_on_an_attached_checkout_is_the_branch_checked_out():
    """On an attached checkout `HEAD` and `@` resolve to refs/heads/<branch>, so §4 takes them for
    that branch. Only the detached form was stated: `/diff-review HEAD` on the common checkout had
    no rule of its own, and ended at the failure sentence when HEAD sat at the default tip."""
    assert re.search(_flex("A typed `HEAD` or `@` that resolves to `refs/heads/<branch>` is that branch, "
                           "the one checked out here"), skill_section(RESOLVE)), \
        "§4 lost what a typed HEAD is on an attached checkout"


def test_the_state_file_is_read_first_and_written_last():
    """Locating the state file can need a command the user is asked to approve. Timed "once the
    diff is in hand" it landed between listing the untracked files and reading them, and one real
    run never read them: two real bugs were neither reported nor counted as left out."""
    pick = skill_section(PICK)
    assert re.search(_flex("Read it before anything else, before the diff"), pick), "§2 no longer reads the state file first"
    assert re.search(_flex("finding it out is worth at most one command"), pick), "§2 lets the search for the config directory go on"
    assert re.search(_flex("Write the level run back to that file only when the review is over"), pick), \
        "§2 writes the state file in the middle of the review again"
    assert "Once the diff is in hand (so a run that stops" not in pick, "§2 times the write-back at the diff again"
    rule = _flex("`lastMaxFindings` is the value read at the start — none, so no such key, when nothing was read "
                 "or `default` was typed — unless `--max-findings` was typed with a value §1 does not ignore: "
                 "then that value (§3)")
    assert re.search(rule, pick), "§2 lets the write-back drop, guess or keep the remembered cap"


def test_the_last_kept_max_findings_value_wins():
    """“Last occurrence wins” and “other values are ignored” read two ways for `--max-findings 30
    --max-findings oops`: no cap typed, or 30 — two reports and two state files from one command line."""
    parse = skill_section(PARSE)
    assert re.search(_flex("the last occurrence whose value is a positive whole number, `all` or `default` wins; "
                           "every other value is ignored with a note, and when no occurrence is left it is as if "
                           "none had been typed"), parse), "§1 leaves the precedence of several --max-findings open"
    assert "last occurrence wins;" not in parse, "§1 states the precedence the ambiguous way again"


def test_the_cap_notice_has_a_line_even_when_a_level_was_typed():
    """§2 says its notice line only when no level was typed. "In the same one short line as the level
    notice" then left a remembered cap, or an ignored bad value, unsaid whenever a level was typed."""
    assert re.search(_flex("When a remembered cap is applied or a bad value ignored, tell the user in the same one "
                           "short line as the level notice (§2) — or, when §2 has no line to say, in one short line "
                           "of its own"), skill_section(CAP)), "§3 leaves the cap notice with no line to sit in"


def test_the_left_out_line_names_no_finding():
    """Three of seven capped real runs listed the left-out findings despite "nothing else about
    them": the cap exists to keep the report short, and those findings are the unvetted rest."""
    report = skill_section(REPORT)
    assert re.search(_flex("nothing else about them, not their files, lines or what they are"), report), \
        "§6 lets the left-out line name findings again"


def test_a_defect_the_cap_cut_moves_to_the_spec_axis():
    """Each axis has its own cap so that neither masks the other. A defect found on both axes but
    cut from the correctness/standards report was reported on the Spec axis in one real run and
    dropped in another: its Spec finding takes its place there, every time."""
    run = skill_section(RUN)
    assert re.search(_flex("what the correctness/standards side reports (a crash that also breaks a requirement) "
                           "is left out of the Spec axis"), run), "§5 repeats a reported defect on the Spec axis"
    assert re.search(_flex("its Spec finding is reported instead, under the Spec axis's own cap"), run), \
        "§5 lets the correctness cap silence a Spec finding"
    assert "already reports" not in run, "§5 ties the Spec finding to what the cap may have cut"


def test_the_re_report_repeats_the_left_out_line_before_the_call():
    """Said only after the second ReportFindings call (one real run), the line reaches the user
    after a list that looks complete — the trap the line exists to prevent."""
    report = skill_section(REPORT)
    assert re.search(_flex("before any prose summary — and when the first report carried a left-out line, "
                           "say that line again before the call"), report), \
        "§6 no longer says where the repeated left-out line goes"


GIT = shutil.which("git")
GIT_FLOOR = (2, 32)  # `init -b` and the config-isolating GIT_CONFIG_GLOBAL / GIT_CONFIG_SYSTEM


def _git(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    """Runs git in `repo` with an identity, no config, no global excludes or attributes file and
    English messages of its own (a GIT_DIR from the caller would hijack it, a translated message
    would break the stderr the tests read, and git reads $XDG_CONFIG_HOME/git/ignore and
    git/attributes whatever the config files say)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "LANGUAGE"}
    env.update(LC_ALL="C", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    proc = subprocess.run([GIT, "-c", f"core.excludesFile={os.devnull}",
                           "-c", f"core.attributesFile={os.devnull}", *args],
                          cwd=repo, capture_output=True, text=True, env=env)
    assert not check or proc.returncode == 0, f"git {' '.join(args)}: {proc.stderr}"
    return proc


def _probe(repo: Path, token: str) -> subprocess.CompletedProcess:
    return _git(repo, "rev-parse", "--verify", "--symbolic-full-name", token)


def _out(proc: subprocess.CompletedProcess) -> str:
    return proc.stdout.strip()


def _archived(repo: Path, tree_ish: str, *leading: str) -> list:
    """The entries `git archive <tree_ish>` packs; `leading` are git options put before `archive`."""
    out = repo / ".git" / "unpacked.tar"
    _git(repo, *leading, "archive", "--format=tar", f"--output={out}", tree_ish, check=True)
    with tarfile.open(out, "r:") as tar:
        return tar.getnames()


@pytest.fixture
def repo(tmp_path):
    """main (m0, m1); feat/coupons; branch `dup` and tag `dup` at different commits; tag `v1` on
    main; origin/HEAD -> origin/main, with `origin` a configured remote; origin/only-remote with
    no local branch, but a path of that name on disk; origin/remote-only with nothing of that
    name in the checkout; a docs/ path."""
    if GIT is None:
        pytest.skip("git is not installed")
    version = re.search(r"(\d+)\.(\d+)", _git(tmp_path, "--version").stdout)
    if not version or tuple(map(int, version.groups())) < GIT_FLOOR:
        pytest.skip(f"git >= {'.'.join(map(str, GIT_FLOOR))} with a readable --version is needed")

    def commit(message):
        _git(tmp_path, "add", "-A", check=True)
        _git(tmp_path, "commit", "-qm", message, check=True)

    _git(tmp_path, "init", "-q", "-b", "main", check=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "d.txt").write_text("d\n")
    (tmp_path / "only-remote").write_text("a path, not a ref\n")
    commit("m0")
    (tmp_path / "b.txt").write_text("b\n")
    commit("m1")
    _git(tmp_path, "checkout", "-q", "-b", "feat/coupons", "main~1", check=True)
    (tmp_path / "coupon.py").write_text("k\n")
    commit("c2")
    _git(tmp_path, "checkout", "-q", "-b", "dup", "main~1", check=True)
    (tmp_path / "dup-branch.txt").write_text("branch side\n")
    commit("d3")
    _git(tmp_path, "checkout", "-q", "main", check=True)
    _git(tmp_path, "tag", "dup", "main", check=True)
    _git(tmp_path, "tag", "v1", "main", check=True)
    _git(tmp_path, "remote", "add", "origin", "https://example.invalid/none.git", check=True)
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "main", check=True)
    _git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main", check=True)
    _git(tmp_path, "update-ref", "refs/remotes/origin/feat/coupons", "feat/coupons", check=True)
    _git(tmp_path, "update-ref", "refs/remotes/origin/only-remote", "main~1", check=True)
    _git(tmp_path, "update-ref", "refs/remotes/origin/remote-only", "feat/coupons", check=True)
    _git(tmp_path, "remote", "add", "solo", "https://example.invalid/solo.git", check=True)
    _git(tmp_path, "tag", "solo", "main", check=True)  # a tag and a remote of the same name, no local branch
    _git(tmp_path, "update-ref", "refs/remotes/solo/HEAD", "main~1", check=True)
    _git(tmp_path, "update-ref", "ORIG_HEAD", "main~1", check=True)  # a ref outside the three namespaces
    return tmp_path


@pytest.mark.parametrize("token, full", [
    ("feat/coupons", "refs/heads/feat/coupons"),
    ("refs/heads/feat/coupons", "refs/heads/feat/coupons"),
    ("heads/feat/coupons", "refs/heads/feat/coupons"),
    ("origin/feat/coupons", "refs/remotes/origin/feat/coupons"),
    ("refs/remotes/origin/feat/coupons", "refs/remotes/origin/feat/coupons"),
    ("v1", "refs/tags/v1"),
    ("main~1", ""),
])
def test_probe_prints_the_full_ref_name_a_target_resolves_to(repo, token, full):
    """A full refname must land on its branch: it used to fall through to the base arm."""
    proc = _probe(repo, token)
    assert proc.returncode == 0, proc.stderr
    assert _out(proc) == full


def test_probe_facts_the_classification_relies_on(repo):
    sha = _out(_git(repo, "rev-parse", "main~1"))
    proc = _probe(repo, sha)
    assert proc.returncode == 0 and proc.stdout == "", "a commit id must print nothing"

    # HEAD and @ land on the branch checked out here
    here = _out(_git(repo, "rev-parse", "--symbolic-full-name", "HEAD"))
    assert here == "refs/heads/main"
    for token in ("HEAD", "@"):
        assert _out(_probe(repo, token)) == here

    # a branch and a tag sharing a name: the full-name lookup takes the branch with no warning to
    # rely on. The bare name goes to the tag — silently under core.warnAmbiguousRefs=false.
    exact = _probe(repo, "refs/heads/dup")
    assert _out(exact) == "refs/heads/dup" and exact.stderr == ""
    quiet = _git(repo, "-c", "core.warnAmbiguousRefs=false", "rev-parse", "--verify", "--symbolic-full-name", "dup")
    assert quiet.returncode == 0 and _out(quiet) == "refs/tags/dup" and quiet.stderr == ""
    assert "ambiguous" in _probe(repo, "dup").stderr
    by_full_name = _git(repo, "diff", "--stat", "origin/HEAD...refs/heads/dup")
    by_bare_name = _git(repo, "diff", "--stat", "origin/HEAD...dup")
    assert "dup-branch.txt" in by_full_name.stdout
    assert "dup-branch.txt" not in by_bare_name.stdout

    # the default branch's tip and origin/HEAD are one commit, with no diff against origin/HEAD
    assert _out(_probe(repo, "origin/HEAD")) == "refs/remotes/origin/main"
    tip = _git(repo, "rev-parse", "origin/HEAD").stdout
    assert _git(repo, "rev-parse", "origin/main").stdout == tip
    assert _git(repo, "diff", "--stat", "origin/HEAD...refs/remotes/origin/main").stdout == ""

    # a branch that exists only on the remote: its short name errors, its remote name resolves
    assert _probe(repo, "only-remote").returncode != 0
    assert _out(_probe(repo, "origin/only-remote")) == "refs/remotes/origin/only-remote"

    # a path, a glob and a missing name are errors, never a ref
    for token in ("docs", "docs/d.txt", "docs/*", "nosuch"):
        assert _probe(repo, token).returncode != 0, token


def test_an_ambiguous_name_need_not_be_a_tag(repo):
    """The ambiguity warning needs two refs outside refs/heads/ — a tag is only one way. With a
    top-level ref and a remote ref of the same name, `refs/tags/<token>` does not resolve while
    the bare token does: reading only by the tag's name ended in the failure sentence."""
    _git(repo, "update-ref", "refs/gw2", "HEAD", check=True)
    _git(repo, "update-ref", "refs/remotes/gw2", "HEAD", check=True)
    proc = _probe(repo, "gw2")
    assert proc.returncode == 0 and proc.stdout == "" and "ambiguous" in proc.stderr
    assert _git(repo, "rev-parse", "--verify", "refs/tags/gw2").returncode != 0, "the fixture holds a tag of that name"
    assert re.fullmatch(r"[0-9a-f]{40}\n", _git(repo, "rev-parse", "gw2").stdout), "the bare token must still resolve"


def test_a_base_on_another_branch_is_told_by_the_merge_base(repo):
    """`git diff <base>...HEAD` starts at the merge base: for an ancestor that is the base itself."""
    on_main = _git(repo, "rev-parse", "v1").stdout
    assert _git(repo, "merge-base", "v1", "HEAD").stdout == on_main
    elsewhere = _git(repo, "rev-parse", "refs/heads/feat/coupons").stdout
    assert _git(repo, "merge-base", "refs/heads/feat/coupons", "HEAD").stdout != elsewhere


def test_a_detached_head_is_reviewed_as_with_no_target(repo):
    """Bare `HEAD` on a detached checkout: `git diff HEAD...HEAD` is empty by construction, even
    when HEAD is ahead of origin/HEAD, so reading it as a base would drop the commits; the
    no-target read (origin/HEAD...HEAD plus the working tree) has them."""
    _git(repo, "checkout", "-q", "--detach", "feat/coupons", check=True)
    assert _out(_probe(repo, "HEAD")) == "HEAD"
    assert _out(_probe(repo, "@")) == "HEAD"
    assert "coupon.py" in _git(repo, "diff", "--stat", "origin/HEAD...HEAD").stdout, \
        "the fixture must put detached HEAD ahead of origin/HEAD"


def test_a_branch_that_exists_only_on_the_remote_is_reached_by_the_retry(repo):
    """`git remote` must list the remote, and nothing in the checkout may carry the short name:
    the retry `origin/<token>` is what turns it into a reviewable branch."""
    assert _out(_git(repo, "remote")).split() == ["origin", "solo"]
    assert _probe(repo, "remote-only").returncode != 0 and not (repo / "remote-only").exists()
    full = _out(_probe(repo, "origin/remote-only"))
    assert full == "refs/remotes/origin/remote-only"
    assert "coupon.py" in _git(repo, "diff", "--stat", f"origin/HEAD...{full}").stdout


def test_a_tracked_path_deleted_from_disk_stays_a_path(repo):
    """`ls -d` fails for a file deleted from the working tree, yet `git diff HEAD -- <path>` shows
    the deletion: the index check is what keeps such a path from the remote retry."""
    (repo / "docs" / "d.txt").unlink()
    assert not (repo / "docs" / "d.txt").exists()
    assert _out(_git(repo, "ls-files", "--", "docs/d.txt")) == "docs/d.txt"
    assert _probe(repo, "docs/d.txt").returncode != 0


def test_a_path_sharing_a_remote_only_branch_name_stays_a_path(repo):
    """The remote retry must not take a token that names something on disk: the path's changes
    would then be reviewed as that remote branch's instead, silently."""
    assert (repo / "only-remote").exists() and _probe(repo, "only-remote").returncode != 0
    assert _out(_probe(repo, "origin/only-remote")) == "refs/remotes/origin/only-remote"


def test_the_tip_comparison_takes_the_full_name(repo):
    """A bare name shared with a tag resolves to the tag's commit. The fixture puts that tag at the
    default branch's tip, so comparing the bare name with the tip would call the branch `dup` a tip
    when it is not; the full name resolves to the branch."""
    tip = _out(_git(repo, "rev-parse", "origin/HEAD"))
    assert _out(_git(repo, "rev-parse", "refs/tags/dup")) == tip, "the fixture must put the tag at the tip"
    assert _out(_git(repo, "rev-parse", "dup")) == tip
    branch = _out(_git(repo, "rev-parse", "refs/heads/dup"))
    assert branch != tip
    assert "dup-branch.txt" in _git(repo, "diff", "--stat", "origin/HEAD...refs/heads/dup").stdout
    assert _out(_git(repo, "rev-parse", "refs/remotes/origin/main")) == tip
    assert _git(repo, "diff", "--stat", "origin/HEAD...refs/remotes/origin/main").stdout == ""
    assert _out(_git(repo, "rev-parse", "--symbolic-full-name", "origin/HEAD")) == "refs/remotes/origin/main"


def test_a_tag_sharing_its_name_with_a_remote_is_the_tag(repo):
    """Why the ambiguity arm stays: a tag and a remote literally of the same name (so
    refs/remotes/<name>/HEAD exists) do warn on the bare name, and no local branch takes it."""
    assert _probe(repo, "refs/heads/solo").returncode != 0
    bare = _probe(repo, "solo")
    assert bare.returncode == 0 and bare.stdout == "" and "ambiguous" in bare.stderr
    assert _out(_probe(repo, "refs/tags/solo")) == "refs/tags/solo"


def test_a_ref_outside_the_three_namespaces_is_a_base(repo):
    """`ORIG_HEAD` resolves with exit 0 under no listed namespace: without a catch-all base line an
    executor improvises a branch read, which is the range's complement."""
    proc = _probe(repo, "ORIG_HEAD")
    assert proc.returncode == 0 and _out(proc) == "ORIG_HEAD" and proc.stderr == ""
    assert _out(_git(repo, "rev-parse", "ORIG_HEAD")) == _out(_git(repo, "rev-parse", "main~1"))
    assert _git(repo, "diff", "--stat", "ORIG_HEAD...HEAD").stdout.strip()


def test_an_archive_of_the_base_packs_the_tree_from_before_the_change(repo):
    """§5 copies the working tree wherever it is in scope: for a ref read as a base the only full
    name is the base's own, and `git archive` of it packs the tree from before the change while the
    reviewed side is HEAD. A branch is packed by its full name: its tag of the same name would pack
    the tag's tree."""
    assert "b.txt" in _archived(repo, "HEAD") and "b.txt" not in _archived(repo, "ORIG_HEAD")
    assert "dup-branch.txt" in _archived(repo, "refs/heads/dup")
    assert "dup-branch.txt" not in _archived(repo, "refs/tags/dup")


def test_a_quoted_glob_pathspec_still_matches_by_pattern(repo):
    """§4's disclosure rests on this: git matches a pathspec holding wildcard characters as a pattern
    in a diff and in the untracked listing alike, quotes or no quotes. A bracket in a literal name is
    matched literally first, so such a path still reviews its own file."""
    for name in ("fax.txt", "fbx.txt"):
        (repo / name).write_text("g\n")
    _git(repo, "add", "-A", check=True)
    _git(repo, "commit", "-qm", "globs", check=True)
    (repo / "fcx.txt").write_text("u\n")
    assert _out(_git(repo, "diff", "--name-only", "HEAD~1", "HEAD", "--", "f?x.txt")).split() == ["fax.txt", "fbx.txt"]
    assert _out(_git(repo, "ls-files", "--others", "--exclude-standard", "--", "f?x.txt")) == "fcx.txt"
    (repo / "app" / "[slug]").mkdir(parents=True)
    (repo / "app" / "[slug]" / "page.tsx").write_text("p\n")
    _git(repo, "add", "-A", check=True)
    assert _out(_git(repo, "ls-files", "--", "app/[slug]/page.tsx")) == "app/[slug]/page.tsx"


def test_the_working_tree_scope_is_gated_by_commits_not_names(repo):
    """Comparing names with `--symbolic-full-name HEAD` loses the working tree twice: on a detached
    checkout it prints bare `HEAD`, and a remote-tracking name never equals the local one."""
    assert _out(_git(repo, "rev-parse", "refs/heads/feat/coupons")) != "HEAD"
    _git(repo, "checkout", "-q", "--detach", "feat/coupons", check=True)
    assert _out(_git(repo, "rev-parse", "--symbolic-full-name", "HEAD")) == "HEAD"
    assert _out(_git(repo, "rev-parse", "refs/heads/feat/coupons")) == _out(_git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-q", "feat/coupons", check=True)
    assert _out(_git(repo, "rev-parse", "--symbolic-full-name", "HEAD")) == "refs/heads/feat/coupons"
    assert _out(_git(repo, "rev-parse", "refs/remotes/origin/feat/coupons")) == _out(_git(repo, "rev-parse", "HEAD"))
    assert _out(_git(repo, "rev-parse", "refs/heads/feat/coupons")) != _out(_git(repo, "rev-parse", "main"))


def test_a_global_excludes_or_attributes_file_cannot_reach_the_fixture(repo, monkeypatch, tmp_path_factory):
    """git reads $XDG_CONFIG_HOME/git/ignore and git/attributes (else the two under ~/.config/git)
    whatever GIT_CONFIG_GLOBAL says. On a host that ignores `*.txt`, `git add -A` staged no .txt
    file and 18 tests errored at the fixture's second commit; `*.txt export-ignore` drops b.txt
    from an archive of HEAD. Every pinned rev-parse behaviour held in both cases."""
    files = tmp_path_factory.mktemp("xdg") / "git"
    files.mkdir()
    (files / "ignore").write_text("*.txt\n", encoding="utf-8")
    (files / "attributes").write_text("*.txt export-ignore\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(files.parent))
    # controls: this git honours both files when a command names them (a later -c wins)
    named = _git(repo, "-c", f"core.excludesFile={files / 'ignore'}", "check-ignore", "new.txt")
    assert named.returncode == 0, "the control must show the ignore pattern matching a fixture name"
    assert "b.txt" not in _archived(repo, "HEAD", "-c", f"core.attributesFile={files / 'attributes'}"), \
        "the control must show the attribute hiding a fixture name from an archive"
    (repo / "new.txt").write_text("n\n")
    _git(repo, "add", "-A", check=True)
    assert _out(_git(repo, "ls-files", "--", "new.txt")) == "new.txt", \
        "a host's global excludes file still reaches the fixture"
    assert "b.txt" in _archived(repo, "HEAD"), "a host's global attributes file still reaches the fixture"


def test_recipe_caps_match_skill_md():
    caps_line = skill_text().split("Recipe default caps")[1]
    caps = {level: n for levels, n in re.findall(r"(\w+(?:/\w+)?) ≤(\d+)", caps_line) for level in levels.split("/")}
    for name, levels in CAP_OWNERS.items():
        expected = {caps[level] for level in levels.split("/")}
        stated = set(re.findall(r"at most \*\*(\d+) (?:entries|findings)\*\*", recipe(name)))
        assert stated == expected, f"recipes/{name}.md states {sorted(stated)}, SKILL.md says {sorted(expected)}"
