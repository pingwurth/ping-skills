# Recipe: low effort → 1 diff pass (bugs) → no verify → ≤4 findings

Follow this recipe exactly. It reviews for runtime-correctness bugs visible
from the diff hunks alone, in two turns, no subagents.

## Turn 1 — read

One tool call: read the unified diff. With no target,
`git diff origin/HEAD...HEAD; git diff HEAD` covers both committed and
uncommitted changes; when `origin/HEAD` does not resolve, run
`git diff main...HEAD; git diff HEAD` instead, with the default branch's name
in place of `main`. With a target, run its diff command alone. Skip test/fixture
hunks (`test/`, `spec/`, `__tests__/`, `*_test.*`, `*.test.*`,
`fixtures/`, `testdata/`) — test-file changes are not reviewed at this level.
No subagents, no full-file reads.

## Turn 2 — findings

Flag runtime-correctness bugs visible from the hunk alone: inverted/wrong
condition, off-by-one, null/undefined deref where adjacent lines show the value
can be absent, removed guard, falsy-zero check, missing `await`,
wrong-variable copy-paste, error swallowed in a catch that should propagate.

Do **not** flag style, naming, perf, missing tests, or anything outside the
hunk.

## Output

Report at most **4 findings** (or the `--max-findings` cap if lower, ceiling
32), most-severe first, in one ReportFindings call with `{level, findings}` —
each entry has `file`, `line`, `summary`, `short_summary` (≤60 characters),
`severity`, and `failure_scenario`.

Every entry's `severity` is one of `important` (a bug that this change adds or
makes worse, even if the trigger is rare), `pre_existing` (a bug that was there
before this change) or `nit` (a bug that harms nobody). That is also the order,
most severe first. Report a mistake repeated in several places once, and name
the other places. End each `summary` with "Fix:" and the change to make, or
what to check if you are not sure.

If nothing qualifies, call it with an empty findings array. Do not also print
the findings as text.
