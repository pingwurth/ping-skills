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
    ("diff alone", _flex(
        "A PR/MR judged from the diff alone (SKILL.md §4) has no reviewed-side copy to read: every read "
        "of code this recipe asks for — an enclosing function, a caller, a callee — is then a read of "
        "the diff's own lines, and a candidate is checked only against what the diff shows."), INLINE_PAIR),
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
FIX = ("## 7. --fix", "## 8.")
COMMENT = ("## 8. --comment", "## 9.")
AFTER = ("## 9. After the review", None)  # the last section: it runs to the end of the file
SECTIONS = (PARSE, PICK, CAP, RESOLVE, RUN, REPORT, FIX, COMMENT, AFTER)


def skill_section(bounds) -> str:
    text = skill_text().split(bounds[0])[1]
    return text.split(bounds[1])[0] if bounds[1] else text


def test_every_section_of_skill_md_has_its_own_bounds():
    """Three pins searched the whole SKILL.md because no bounds existed for §7–§9: a sentence moved
    into the wrong section — or left nowhere but there — stayed green."""
    assert [bounds[0] for bounds in SECTIONS] == re.findall(r"(?m)^## \d+\. .+$", skill_text()), \
        "the section bounds no longer cover every section of SKILL.md, in order"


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


def test_a_pr_mr_judged_from_the_diff_alone_is_judged_so_in_both_layers():
    """§4 ended "judge from the diff alone and report nothing from that file" while §5 said "judge the
    candidates by reading". For the same target — a PR/MR judged from the diff alone — one layer read
    as a zero-finding review and the other as a review that reads."""
    resolve = skill_section(RESOLVE)
    assert "report nothing from that file" not in resolve, "§4 reads as 'report no finding for that file' again"
    assert re.search(_flex("judge that file from the diff alone: a finding may rest on the diff, never on this "
                           "checkout's copy of the file"), resolve), \
        "§4 lost how a file whose reviewed copy cannot be read is judged"


def test_a_pr_mr_head_commit_is_named_by_the_host_and_not_by_a_git_ref():
    """`git ls-remote origin refs/merge-requests/<n>/head` was written down as printing an MR's head
    commit. GitLab drops that ref once the MR is merged or closed: measured on gitlab.com, 17,453
    head refs advertised for 284,548 MRs, the ref of !1, !100, !1000 and !10000 among those gone.
    The empty print — or a failed command — then read as "not in this repository": the user's own
    merged MR, head commit local, was judged from the diff alone with no line, and /verify was
    skipped for a reason that was false. So the head commit is what the host's CLI prints, the probe
    lives in §4 where it is first needed, and a commit no command names is its own case."""
    assert "ls-remote" not in skill_text(), "a PR/MR's head commit is taken from a git ref again"
    resolve = skill_section(RESOLVE)
    named = _flex("A PR: `gh pr diff <n>` (`-R <owner/repo>` when the URL names another repo), then `gh pr view <n> "
                  "--json headRefOid -q .headRefOid` (`-R` likewise), which prints its head commit. An MR: `glab mr "
                  "diff <n>`, then `glab mr view <n> --output json`, whose `sha` is its head commit. `git cat-file -e "
                  "<head commit>` exits 0 when this repository has that commit")
    assert re.search(named, resolve), \
        "§4 no longer reads a PR/MR's head commit with the target's own commands, before any file is read"
    unnamed = _flex("A PR/MR whose head commit is not in this repository, or that neither command above names, is "
                    "judged from the diff alone as a whole")
    assert re.search(unnamed, resolve), "§4 has no case for a head commit that no command names"


def test_judged_from_the_diff_alone_is_one_key_that_every_layer_shares():
    """Three keys disagreed. §4's first step took this checkout's copy whenever it holds the diff's
    added lines — true of main after a squash merge — while §5, §9 and the max recipe keyed the same
    PR on its head commit, which a squash merge leaves unlocal: the file was read here and judged
    unread there, and /verify was skipped for "no tree of the reviewed side". §4's ladder governed
    files the diff changes only, so callers and callees were free to be read from a checkout of the
    other side; and its escape named the non-local head as the only impossibility, leaving a file a
    branch renamed with no rule."""
    resolve = skill_section(RESOLVE)
    whole = _flex("as a whole: nothing in this checkout is read as its reviewed code, callers and callees alike — "
                  "convention files and a `--spec` file are not reviewed code")
    assert re.search(whole, resolve), \
        "§4 lets a PR/MR judged from the diff alone lean on this checkout, or read its callers from here"
    never = _flex("a PR/MR is never leaned on unless this checkout's whole tree is its head commit's tree, all of "
                  "it on the disk (`git diff <head commit>` with no path prints nothing, `git status --porcelain` "
                  "prints nothing, `git config --get core.sparseCheckout` prints nothing or `false`) — otherwise, its "
                  "reviewed "
                  "side is the tree of its head commit, and every file of it is read there (`git show <head "
                  "commit>:<path>`)")
    assert re.search(never, resolve), \
        "§4 lets a PR/MR's reviewed copy be this checkout as it finds it: real runs read — one tried to run — a " \
        "checkout on the strength of a tree they had not compared whole with the head commit; or it lets a sparse " \
        "checkout stand, whose files are not on the disk"
    ignored = _flex("A file git ignores is untracked: it is in neither tree, so it is never read as reviewed "
                    "code")
    assert re.search(ignored, resolve), \
        "§4 lets an ignored file pass for reviewed code: neither check command lists one, so a caller search " \
        "in this checkout could anchor a finding to a file the reviewed side does not have — or, read without " \
        "\"untracked\", puts a tracked file that matches an ignore rule outside the review scope"
    left_out = _flex("when that commit is the one checked out, the uncommitted changes are no part of it, and one "
                     "line says so")
    assert re.search(left_out, resolve), \
        "§4 leaves it unsaid that a PR/MR reviewed at its head commit leaves the uncommitted changes out"
    callers = _flex("A caller or a callee is searched for and read where the changed file was read: in this checkout "
                    "when the check above let its copy stand, otherwise on the reviewed side — `git grep <symbol> "
                    "<name> --` finds it there and `git show <name>:<path>` reads it, with the name the changed file "
                    "was read by in place of `<name>`")
    assert re.search(callers, resolve), \
        "§4's ladder governs the changed file only: a branch not checked out has its callers searched for and " \
        "read in a stale checkout"
    assert re.search(_flex("Only when that is impossible — a file the reviewed side no longer has is one case — "
                           "judge that file from the diff alone"), resolve), \
        "§4 narrows what makes the reviewed side's copy impossible to read"
    said = _flex("one line says so, as \"Reviewed from the diff alone: the PR/MR's head commit could not be used "
                 "here.\"")
    assert re.search(said, resolve), \
        "§4 lets a PR/MR be judged from the diff alone in silence, or lets its line claim more than it knows"
    run = skill_section(RUN)
    assert re.search(_flex("a PR/MR's head commit (§4) in place of `<full name>`"), run), \
        "§5 unpacks a PR/MR's head commit without pointing at where §4 names it"
    assert re.search(_flex("A PR/MR judged from the diff alone (§4) has no tree of its reviewed side here, so "
                           "nothing is unpacked or run for it"), run), \
        "§5 keys unpacking on something other than §4's state"
    assert re.search(_flex("or the target is a PR/MR judged from the diff alone (§4: it has no tree of the reviewed "
                           "side to run), skip it"), skill_section(AFTER)), \
        "§9 keys /verify on something other than §4's state"
    no_fix = _flex("When the target is a PR/MR judged from the diff alone (§4), apply no fix and list every finding "
                   "as skipped. For any other PR/MR diff, apply a fix only to a file of this checkout that already "
                   "has the diff's added lines (it is read to be fixed, not leaned on)")
    assert re.search(no_fix, skill_section(FIX)), \
        "§7 lets its two sentences both hold for one target: a squash-merged PR's files hold the added lines"


def test_the_failure_protocol_counts_only_the_commands_that_read_the_diff():
    """The head commit's commands sit in the target's read list now. Read literally, "every command
    above for the target is refused or fails" made a failed `gh pr diff` unrecognisable as long as
    `gh pr view` printed a sha: neither arm of the protocol held, no diff was there to review, and the
    executor hung between the two. `git cat-file -e` exiting 1 is an answer, not a failure."""
    resolve = skill_section(RESOLVE)
    assert re.search(_flex("every command above that reads the target's diff is refused or fails"), resolve), \
        "§4's failure protocol still counts the head commit's commands"
    assert re.search(_flex("or the commands that read it all print an empty diff and list no file"), resolve), \
        "§4's failure protocol still counts what the head commit's commands print"
    assert "every command above for the target" not in resolve, \
        "§4's failure protocol is worded over every command again"
    assert re.search(_flex("for a PR/MR's head commit that no command above names, the line §4 asks for above is "
                           "that line"), resolve), \
        "§4 lets a failed head-commit command cost the user two lines for one thing"


def test_a_spec_file_the_diff_changes_has_one_reading_for_a_pr_mr_judged_from_the_diff_alone():
    """§4 exempts a `--spec` file from "nothing in this checkout is read as its reviewed code"; §5 said
    a spec file the diff itself changes is read in the reviewed side's copy, which such a PR/MR does
    not have. Left there, the Spec axis ran against the checkout's pre-change spec or against the
    diff's hunks alone — two different bases for the same findings."""
    spec = _flex("Read the spec file as it stands — only when the diff itself changes it, read the reviewed side's "
                 "copy (§4), or, when that copy cannot be read (a PR/MR judged from the diff alone is one case), the file "
                 "as it stands with the diff's hunks of it applied on top")
    assert re.search(spec, skill_section(RUN)), \
        "§5 leaves a spec file the diff changes with two readings for a PR/MR judged from the diff alone"
    hand_over = _flex("given the diff and the spec file — the reviewed side's copy when the diff itself changes it "
                      "and it can be read, else the file as it stands with the diff's hunks of it applied, SKILL.md §5")
    assert re.search(hand_over, recipe("max")), \
        "recipes/max.md's Angle G hands over a copy that cannot exist, or the spec without its change"


@pytest.mark.parametrize("name", INLINE_PAIR)
def test_inline_recipes_read_no_reviewed_code_for_a_pr_mr_judged_from_the_diff_alone(name):
    """The exception lived in SKILL.md and the max recipe only. The inline recipes — medium is the
    default level — kept unconditional orders: read the enclosing function for each hunk, grep for
    the callers, read the enclosing code, callers and callees you need. One sentence ahead of the
    angles covers every read the recipe asks for, the sweep's included."""
    phase1 = section(recipe(name), "## Phase 1", "### Angle A")
    every_read = _flex("A PR/MR judged from the diff alone (SKILL.md §4) has no reviewed-side copy to read: every "
                       "read of code this recipe asks for — an enclosing function, a caller, a callee — is then a "
                       "read of the diff's own lines, and a candidate is checked only against what the diff shows.")
    assert re.search(every_read, phase1), f"recipes/{name}.md orders code read for a PR/MR that has none to read"


def test_subagents_get_the_diff_alone_and_nothing_wider_for_a_pr_mr_judged_from_the_diff_alone():
    """A subagent never sees SKILL.md, so the rule for a PR/MR judged from the diff alone could not
    reach it, while the recipe promised reviewed-side copies that do not exist: the subagents read
    this checkout's copies — the wrong side. The rule was then too wide and not followed through:
    "trusts nothing in this checkout's files and runs nothing" contradicted the recipe's own orders
    to run the command that reproduces the diff and to read the convention files and a spec file;
    and a few words on, the general order to hand over reviewed-side copies, and Phase 2's base-side
    copies, still named every PR/MR."""
    text = recipe("max")
    phase1 = section(text, "## Phase 1", "### Angle A")
    rule = _flex("When the target is a PR/MR judged from the diff alone (SKILL.md §4), no reviewed-side copy "
                 "exists to hand over: every subagent — finders, verifiers and the sweep alike — gets the diff "
                 "alone and is told that it does; it judges from the diff, leans on no copy of the reviewed code "
                 "in this checkout and runs none of it. The command that reproduces the diff, the convention "
                 "files (Angle F) and a spec file are not reviewed code: they are used as usual.")
    assert re.search(rule, phase1), \
        "recipes/max.md hands subagents copies that cannot exist for a PR/MR judged from the diff alone"
    assert "trusts nothing in this checkout's files" not in text, \
        "recipes/max.md forbids a subagent this checkout's convention and spec files again"
    hand_over = _flex("when this checkout is not that side (a PR/MR that is not judged from the diff alone and "
                      "that SKILL.md §4's check does not let this checkout stand for, or a branch other than the "
                      "one checked out), hand it the reviewed side's copies of the files the diff touches, and the name it finds "
                      "and reads any other file of that side by — `git grep <symbol> <full name> --` and `git show "
                      "<full name>:<path>`, a PR/MR's head commit for `<full name>` — since its own searches and "
                      "reads of the working tree are not that side's")
    assert re.search(hand_over, phase1), \
        "recipes/max.md lets a subagent read a PR/MR from this checkout (a checked-out PR head with uncommitted " \
        "changes is not the PR), or leaves a subagent to search and read callers in a stale working tree, or " \
        "judges the checkout by a condition of its own that §4's check answers differently (a sparse checkout " \
        "holds the head commit's tree in its index and not on the disk)"
    told = _flex("A subagent never sees SKILL.md, so tell it which side is under review, and that a file git "
                 "ignores is untracked and never read as reviewed code: when this checkout is not that side")
    assert re.search(told, phase1), \
        "recipes/max.md keeps §4's rule about ignored files from the subagents, which search this checkout " \
        "themselves whenever it is the reviewed side"
    verify = _flex("give it the diff, the reviewed side's file(s) as Phase 1 hands them and the base side's copy of "
                   "any file the diff changed — neither kind for a target judged from the diff alone (SKILL.md §4) — "
                   "and one finder angle's candidates at a time")
    assert re.search(verify, text), \
        "recipes/max.md hands a verifier copies that a target judged from the diff alone does not have"
    assert re.search(_flex("Hand it the diff and the reviewed side's files exactly as in Phase 1, plus the "
                           "verified list"), text), \
        "recipes/max.md hands the sweep reviewed-side files without Phase 1's exception"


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
    assert "notice lines §1–§4 ask for" in skill_section(RESOLVE), \
        "§4's notice lines are not covered by the failure protocol"
    assert re.search(_flex("A left-out line (§6) is said to the user before posting and goes into no comment and no "
                           "note"), skill_section(COMMENT)), \
        "§8 lost where the left-out line goes for one of the two hosts"


def test_comment_on_another_target_keeps_the_report_where_section_6_puts_it():
    """§8 told the executor to print the findings to the terminal for a target that is not a PR/MR,
    while §6 forbids printing them as text once ReportFindings has carried them. The end of the
    fallback chain, "print the findings", went the same way twice over: when its condition held, §6's
    JSON fallback had already printed them, and read as §6's own fallback it never held."""
    comment = skill_section(COMMENT)
    assert "print the findings" not in comment, "§8 prints the findings as text again"
    assert re.search(_flex("If the target is not a PR/MR, `--comment` changes nothing: the findings are reported as "
                           "§6 has it, and, when a report is made, one line says `--comment` was ignored"), comment), \
        "§8 says --comment was ignored even where the failure protocol allows one sentence only"


def test_a_failed_post_falls_back_and_is_reported_by_count():
    """§8's `gh api` fallback keyed on the inline-comment tool being missing: a tool that is listed
    and then fails on a call — an MCP error, a rate limit — never reached it. Its failure line said
    "the comments were not posted" while five of seven had been: a re-run would post those five
    twice."""
    comment = skill_section(COMMENT)
    assert re.search(_flex("If that tool is not available or a call fails, fall back to `gh api "
                           "repos/{owner}/{repo}/pulls/{pr}/comments` for that finding and the rest"), comment), \
        "§8 lets a failed inline-comment call end without the `gh api` fallback"
    assert re.search(_flex("When a finding cannot be posted on either host — after any fallback — one line says how "
                           "many findings were posted and how many were not"), comment), \
        "§8 reports a failed post as all-or-nothing, or counts a call the fallback recovered as a failure"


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
    assert re.search(_flex("a PR/MR's head commit (§4) in place of `<full name>`"), run), \
        "§5 leaves a PR/MR without a tree to unpack, or names its head commit without §4"
    assert not re.search(_flex("repository (`git archive <full name>"), text), \
        "§5 offers one unpack command for every target kind again"
    assert re.search(_flex("`gh pr diff` and `glab mr diff` do not fetch that commit"), run), \
        "§5 lost that the diff commands do not bring a PR/MR's head commit here"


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
    rule = _flex("`lastMaxFindings` is the value read at the start — none, so no such key, when nothing was read — "
                 "unless `--max-findings` was typed with a value §1 does not ignore and that is not `default`: then "
                 "that value; `default` itself leaves no such key (§3)")
    assert re.search(rule, pick), "§2 lets the write-back drop, guess or keep the remembered cap"


def test_the_last_kept_max_findings_value_wins():
    """“Last occurrence wins” and “other values are ignored” read two ways for `--max-findings 30
    --max-findings oops`: no cap typed, or 30 — two reports and two state files from one command line."""
    parse = skill_section(PARSE)
    assert re.search(_flex("the last occurrence whose value is a positive whole number, `all` or `default` wins; "
                           "every other value is ignored with a note, and when no occurrence is left it is as if "
                           "none had been typed"), parse), "§1 leaves the precedence of several --max-findings open"
    assert "last occurrence wins;" not in parse, "§1 states the precedence the ambiguous way again"


def test_the_cap_notice_covers_a_remembered_all_and_always_has_a_line():
    """§2 has a line in two cases: no level typed, or a level typed with a mistyped level word left
    out — and the second says only that. Joined to "the same one short line as the level notice", the
    cap notice had nowhere to go when a level was typed. And "a remembered cap is applied" skipped a
    remembered `all`, which removes the cap rather than applying one."""
    cap = skill_section(CAP)
    assert re.search(_flex("When a remembered cap (a number or `all`) is applied or a bad value ignored"), cap), \
        "§3 leaves a remembered `all` out of the notice"
    assert re.search(_flex("tell the user in one short line: joined to §2's level notice when no level was typed, "
                           "and in a line of its own otherwise (§2's line for a level typed says only what it "
                           "left out)"), cap), \
        "§3 leaves the cap notice with no line to sit in when a level was typed"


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


def test_a_head_commit_is_told_local_by_cat_file_e(repo):
    """§4 tells a PR/MR's head commit local by `git cat-file -e <head commit>`: exit 0 only in a
    repository that has the object, whatever command named it — never for a commit that is not here,
    nor for no commit at all (what an empty `headRefOid` or `sha` would hand it)."""
    elsewhere = repo.parent / "elsewhere"
    _git(repo, "clone", "-q", f"file://{repo}", str(elsewhere), check=True)
    (repo / "later.txt").write_text("l\n")
    _git(repo, "add", "-A", check=True)
    _git(repo, "commit", "-qm", "later", check=True)
    head = _out(_git(repo, "rev-parse", "HEAD"))
    assert _git(repo, "cat-file", "-e", head).returncode == 0
    assert _git(repo, "show", f"{head}:later.txt").stdout == "l\n", \
        "the file at a commit is read by `git show <commit>:<path>`"
    assert _git(elsewhere, "show", f"{head}:later.txt").returncode != 0, "a repository without the commit cannot read it"
    assert _git(elsewhere, "cat-file", "-e", head).returncode != 0, "the control repo must lack the new commit"
    assert _git(elsewhere, "cat-file", "-e", _out(_git(elsewhere, "rev-parse", "HEAD"))).returncode == 0, \
        "the control repo must still answer for a commit it has"
    for repo_here in (repo, elsewhere):
        assert _git(repo_here, "cat-file", "-e", "").returncode != 0


def test_a_caller_is_searched_for_on_the_reviewed_side(repo):
    """§4's rule for callers rests on this: `git grep <symbol> <name> --` searches a side that is not
    checked out, while the same search over the checkout knows nothing of what that side defines."""
    _git(repo, "checkout", "-q", "-b", "with-caller", check=True)
    (repo / "side").mkdir()
    (repo / "side" / "lib.py").write_text("def side_only():\n    return 1\n")
    (repo / "side" / "caller.py").write_text("from side.lib import side_only\n\nprint(side_only())\n")
    _git(repo, "add", "-A", check=True)
    _git(repo, "commit", "-qm", "a caller on a side that is not checked out", check=True)
    _git(repo, "checkout", "-q", "main", check=True)
    hit = _git(repo, "grep", "-l", "side_only", "refs/heads/with-caller", "--", "side")
    assert hit.returncode == 0 and sorted(hit.stdout.split()) == [
        "refs/heads/with-caller:side/caller.py", "refs/heads/with-caller:side/lib.py"]
    # the same search by bare commit id, the only name a PR/MR's head commit has
    head = _out(_git(repo, "rev-parse", "refs/heads/with-caller"))
    by_commit = _git(repo, "grep", "-l", "side_only", head, "--", "side")
    assert by_commit.returncode == 0 and sorted(by_commit.stdout.split()) == [
        f"{head}:side/caller.py", f"{head}:side/lib.py"]
    assert _git(repo, "grep", "-l", "side_only", "--", "side").returncode != 0, \
        "the fixture must keep that caller off the checked-out side"


def test_a_checkout_stands_for_a_pr_mr_only_when_its_whole_tree_is_the_head_commit_s(repo):
    """§4 lets a PR/MR lean on this checkout only when `git diff <head commit>` (no path) and
    `git status --porcelain` both print nothing and `git config --get core.sparseCheckout` prints
    nothing or `false`. The tree, whole and on the disk: a real run compared the diff's paths alone,
    found them equal and was about to run a checkout whose other files it had not compared; under a
    sparse checkout the first two commands pass while files of that tree are not on the disk."""
    _git(repo, "checkout", "-q", "-b", "pr", "main", check=True)
    (repo / "pricing.py").write_text("def price():\n    return 1\n")
    _git(repo, "add", "-A", check=True)
    _git(repo, "commit", "-qm", "pr head", check=True)
    head = _out(_git(repo, "rev-parse", "HEAD"))

    def whole_tree_is_the_head_s():
        return _git(repo, "diff", head).stdout == "" and _git(repo, "status", "--porcelain").stdout == ""

    assert whole_tree_is_the_head_s(), "the control: the head commit checked out in a clean tree stands"
    # merged into a main that had nothing else: another commit is checked out, the tree is the same
    _git(repo, "checkout", "-q", "-b", "merged", "main", check=True)
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr", check=True)
    assert _out(_git(repo, "rev-parse", "HEAD")) != head, "the control needs another commit checked out"
    assert whole_tree_is_the_head_s(), "a merge commit's tree can be the PR head's tree"
    # one more file since: the PR's own paths still compare equal, the tree does not
    (repo / "CLAUDE.md").write_text("rule\n")
    _git(repo, "add", "-A", check=True)
    _git(repo, "commit", "-qm", "a rule on main", check=True)
    assert _git(repo, "diff", head, "--", "pricing.py").stdout == "", \
        "the control: the PR's paths alone still compare equal"
    assert "CLAUDE.md" in _git(repo, "diff", head).stdout and not whole_tree_is_the_head_s(), \
        "a tree that differs outside the diff's paths must not stand"
    _git(repo, "checkout", "-q", "pr", check=True)
    tracked = repo / "pricing.py"
    good = tracked.read_text()
    for changed in ("def price():\n    return 2\n", None):  # modified; deleted
        if changed is None:
            tracked.unlink()
        else:
            tracked.write_text(changed)
        assert not whole_tree_is_the_head_s(), "a modified or deleted tracked file must not stand"
        if changed is not None:
            _git(repo, "add", "-A", check=True)
            assert not whole_tree_is_the_head_s(), "a staged change must not stand"
        tracked.write_text(good)
        _git(repo, "add", "-A", check=True)
    assert whole_tree_is_the_head_s(), "the control: restored, the tree stands again"
    (repo / "gift.py").write_text("def free_items(qty):\n    return qty // 10 + 1\n")
    assert _git(repo, "diff", head).stdout == "", \
        "the control: `git diff <head commit>` alone does not see an untracked file"
    assert not whole_tree_is_the_head_s(), "an untracked file keeps the checkout from standing"
    # ... and what neither command sees: once git ignores it, the file is still on disk, in neither tree
    (repo / ".git" / "info" / "exclude").write_text("gift.py\n")
    assert _git(repo, "check-ignore", "-q", "gift.py").returncode == 0, "the control: git now ignores it"
    assert whole_tree_is_the_head_s() and (repo / "gift.py").exists(), \
        "a file git ignores must stay invisible to both commands: that is why §4 names it"
    (repo / "gift.py").unlink()
    assert whole_tree_is_the_head_s()
    # ... while a tracked file stays in both trees whatever rule its path matches: that is what keeps
    # "a file git ignores" to untracked files, and `git ls-files -- <path>` is how the two are told apart
    (repo / ".git" / "info" / "exclude").write_text("pricing.py\n")
    assert _git(repo, "check-ignore", "-q", "pricing.py").returncode != 0, \
        "the control: git does not call a tracked file ignored, whatever rule its path matches"
    assert _out(_git(repo, "ls-files", "--", "pricing.py")) == "pricing.py" and whole_tree_is_the_head_s() and \
        _git(repo, "show", f"{head}:pricing.py").returncode == 0
    (repo / ".git" / "info" / "exclude").write_text("")
    # ... and a sparse checkout: the first two commands see the head commit's tree and a clean status while a
    # file of it is not on the disk; only `git config --get core.sparseCheckout` says so
    assert _out(_git(repo, "config", "--get", "core.sparseCheckout")) == "", "the control: no sparse checkout"
    _git(repo, "config", "core.sparseCheckout", "true", check=True)
    (repo / ".git" / "info" / "sparse-checkout").write_text("/*\n!/pricing.py\n")
    _git(repo, "read-tree", "-mu", "HEAD", check=True)
    assert not (repo / "pricing.py").exists(), "the control: the sparse checkout keeps pricing.py off the disk"
    assert whole_tree_is_the_head_s(), "the control: the first two commands alone let a sparse checkout stand"
    assert _out(_git(repo, "config", "--get", "core.sparseCheckout")) == "true"
    # switched off again, the key is not removed but set to false: the check has to take `false` as well,
    # or every repository that once used a sparse checkout could never lean on its checkout
    _git(repo, "sparse-checkout", "disable", check=True)
    assert (repo / "pricing.py").exists() and _out(_git(repo, "config", "--get", "core.sparseCheckout")) == "false"
    assert whole_tree_is_the_head_s()
    _git(repo, "checkout", "-q", "main", check=True)
    assert not whole_tree_is_the_head_s(), "a main without the PR's commits must not stand"
    missing = _git(repo, "diff", "1" * 40)
    assert missing.returncode != 0 and missing.stdout == "", \
        "a head commit that is not in the repository fails the check instead of printing nothing"


def test_the_repository_summary_names_the_check_that_lets_a_checkout_stand():
    """CLAUDE.md's `### diff-review` paragraph restates §4 in the user's words, and nothing else reads
    it: on 2026-12-19 a review of four wording edits found its trigger wider than SKILL.md's. The
    sentence on where a PR/MR is read names §4's three check commands and no other."""
    summary = SKILL.parents[1] / "CLAUDE.md"
    if not summary.is_file():
        pytest.skip("not inside the repository that documents the skill")
    paragraph = summary.read_text(encoding="utf-8").split("### diff-review", 1)[1]
    sentence = paragraph.split("a PR/MR is read at its head commit", 1)[1].split("(`gh pr diff`", 1)[0]
    for phrase in ("its whole tree is that commit's tree", "all of it on the disk",
                   "`git diff <head commit>` with no path", "`git status --porcelain`",
                   "`git config --get core.sparseCheckout` prints nothing or `false`", "ignored files aside"):
        assert phrase in sentence, f"the summary's PR/MR sentence no longer says {phrase!r}"
    for stale in ("rev-parse HEAD", "clean tree", "checked out in"):
        assert stale not in sentence, f"the summary still says {stale!r}: the check §4 no longer makes"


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
