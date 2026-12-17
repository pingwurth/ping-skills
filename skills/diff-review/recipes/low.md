# Recipe: low effort → 1 diff pass (bugs) → no verify → ≤4 findings

Follow this recipe exactly. It reviews for runtime-correctness bugs visible
from the diff hunks alone, in two turns, no subagents.

## Turn 1 — read

One step: read the diff, then every untracked file. With no target,
`git diff origin/HEAD...HEAD; git diff HEAD; git ls-files --others
--exclude-standard` covers committed, uncommitted and untracked changes; when
`origin/HEAD` does not resolve, run `git diff main...HEAD; git diff HEAD; git
ls-files --others --exclude-standard` instead, with the default branch's name
in place of `main` (`git branch -a` lists the branches). The last command
names the untracked new files: each is read in full and reviewed as wholly
added, since no `git diff` shows it — a file the diff shows as new is not one
of them. With a target, run each command SKILL.md §4 gives for it, alone —
the untracked listing included, wherever §4 puts the working tree in scope.
Skip test/fixture hunks (`test/`, `spec/`, `__tests__/`, `*_test.*`,
`*.test.*`, `fixtures/`, `testdata/`) — test-file changes are not reviewed at
this level. No subagents, and no full-file reads beyond the diff itself —
except what is itself the diff (an untracked new file) and the `--spec` file,
when SKILL.md §5 sends one.

## Turn 2 — findings

Flag runtime-correctness bugs visible from the hunk alone: inverted/wrong
condition, off-by-one, null/undefined deref where adjacent lines show the value
can be absent, removed guard, falsy-zero check, missing `await`,
wrong-variable copy-paste, error swallowed in a catch that should propagate.

Do **not** flag style, naming, perf, missing tests, or anything outside the
hunk.

## Output

Report at most **4 findings** (or the `--max-findings` cap; ceiling
32), most-severe first, in one ReportFindings call with `{level, findings}`
(SKILL.md §6's JSON fallback when the tool is unavailable) — each entry has `file`, `line`, `summary`, `short_summary` (≤60 characters),
`severity`, and `failure_scenario`.

Every entry's `severity` is one of `important` (a bug that this change adds or
makes worse, even if the trigger is rare), `pre_existing` (a bug that was there
before this change) or `nit` (a bug that harms nobody). That is also the order,
most severe first. Report a mistake repeated in several places once, and name
the other places. End each `summary` with "Fix:" and the change to make, or
what to check if you are not sure.

If nothing qualifies, call it with an empty findings array. Once the tool
call has carried them, do not also print the findings as text, and do not
create or publish an artifact of the review — the tool call is the report.
