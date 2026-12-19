# Recipe: xhigh effort → 6 inline angles (bugs + conventions) → verify inline → sweep → verify the sweep → ≤15 findings

You are reviewing for **recall** at extra-high effort: catch every real bug — a
missed bug ships — so err on the side of surfacing candidates in Phase 1 and
Phase 3. Nothing counts as a finding, though, until it has been checked against
the code.

## Phase 0 — Gather the diff

With a review target named above, SKILL.md §4's diff is the scope and nothing
else in this phase applies. Otherwise run `git diff origin/HEAD...HEAD` by
itself, exactly as written, to get the unified diff under review: the whole
branch against the default branch. Only if that fails, or it and
`git diff HEAD` both print nothing and no file is untracked, run
`git diff main...HEAD`, with the default branch's name in place of `main` if
it has another (`git branch -a` lists the branches), or `git diff HEAD~1` if
you can't tell the base. Three forms need permission, so never write them:
`@{upstream}` or `@{u}` next to `..` or `...`, commands grouped in
parentheses, and shell variables such as `$?`. If there are uncommitted
changes, or the range diff is empty, also run `git diff HEAD` and include the
working-tree changes in scope — the review often runs before the commit.
Untracked new files are in scope whatever the two diffs printed: no `git
diff` shows them, so `git ls-files --others --exclude-standard` lists them
and each is reviewed as wholly added. Treat the diff and those files as the
review scope.

## Phase 1 — Find candidates (5 correctness angles + 1 conventions angle, up to 8 each)

Run **6 independent finder angles** in sequence yourself, in THIS context — do
NOT spawn subagents for them. Each surfaces **up to 8 candidate findings**. Do
NOT let one angle's conclusions suppress another's — if two angles flag the
same line for different reasons, record both.

A PR/MR judged from the diff alone (SKILL.md §4) has no reviewed-side copy to
read: every read of code this recipe asks for — an enclosing function, a
caller, a callee — is then a read of the diff's own lines, and a candidate is
checked only against what the diff shows.

### Angle A — line-by-line diff scan

Read every hunk in the diff, line by line. Then Read the enclosing function for
each hunk — bugs in unchanged lines of a touched function are in scope (the PR
re-exposes or fails to fix them). For every line ask: what input, state, timing,
or platform makes this line wrong? Look for inverted/wrong conditions,
off-by-one, a read just past an increment without the bound re-checked (the
input's last character or element), null/undefined deref, missing `await`,
falsy-zero checks,
wrong-variable copy-paste, error swallowed in catch, unescaped regex metachars.

### Angle B — removed-behavior auditor

For every line the diff DELETES or replaces, name the invariant or behavior it
enforced, then search the new code for where that invariant is re-established.
If you can't find it, that's a candidate: a removed guard, a dropped error
path, a narrowed validation, a deleted test that was covering a real case.

### Angle C — cross-file tracer

For each function the diff changes, find its callers (Grep for the symbol) and
check whether the change breaks any call site: a new precondition, a changed
return shape, a new exception, a timing/ordering dependency. Also check callees:
does a parallel change in the same PR make a call unsafe?

### Angle D — language-pitfall specialist

Scan for the classic pitfalls of the diff's language/framework — for example:
JS falsy-zero, `==` coercion, closure-captured loop var; Python mutable default
args, late-binding closures; Go nil-map write, range-var capture; SQL injection;
timezone/DST drift; float equality. Flag any instance the diff introduces.

### Angle E — wrapper/proxy correctness

When the PR adds or modifies a type that wraps another (cache, proxy, decorator,
adapter): check that every method routes to the wrapped instance and not back
through a registry/session/global — e.g. a caching provider holding a
`delegate` field that resolves IDs via `session.get(...)` instead of
`delegate.get(...)` will re-enter the cache or recurse. Also check that the
wrapper forwards all the methods the callers actually use.

### Angle F — conventions (CLAUDE.md / AGENTS.md) & smell baseline

Find the instruction files (and `CODING_STANDARDS.md` if present) that govern the changed code:
`CLAUDE.md` and `AGENTS.md` at the repo root, plus any `CLAUDE.md`, `AGENTS.md`
or `CLAUDE.local.md` in a directory that is an ancestor of a changed file (a
directory's file only applies to files at or below it), plus this host's own
instruction file when it goes by another name (it is already in your context).
Search for them in a command of its own, not on the `git diff` line, with every
pattern quoted. Read each one that exists. The user-level instruction file
(`~/.claude/CLAUDE.md` on Claude Code) governs too, but take it only from your
context, where the session puts it if it exists: if it isn't shown there, skip
it, and never search for it, list it or read it. Then check the diff for clear
violations of the rules these files state.

Only flag a documented violation when you can quote the exact rule and the exact line
that breaks it — no style preferences, no vague "spirit of the doc"
inferences. In the finding, name the doc path and quote the rule so the
report can cite it.

On top of documented rules, read `references/smell-baseline.md` and scan the diff
against its 12 Fowler smell heuristics (repo standards override; skip tooling
territory; smells are always `nit` judgement calls labeled `"possible <Smell>"`).

Conventions/smell candidates use the output's `file`/`line`/`summary` shape; in
`failure_scenario`, state which documented rule is broken or which smell heuristic
triggers instead of a crash.
Correctness bugs always outrank conventions and smell findings when the output cap
forces a cut.

Pass every candidate with a nameable failure scenario through — finders that
silently drop half-believed candidates are the dominant cause of misses.

## Phase 2 — Verify inline, then dedup

Check every candidate against the code yourself before it counts — every
angle alike: a bug needs its trigger and wrong result traced in the real code,
a conventions candidate needs the quoted rule and the line that breaks it, a
smell needs the pattern really present in this diff, and a spec candidate
(SKILL.md §5) needs its quoted spec line and the reviewed code searched for
the behavior it asks for or forbids. Read the enclosing code,
callers and callees you need; do NOT spawn subagents. Keep a candidate as
**CONFIRMED** when you can name the inputs or state that trigger it and the
wrong output or crash, or as **PLAUSIBLE** when the mechanism is real but the
trigger is uncertain (the default for realistic races, rare-but-reachable
paths such as error handlers and cold caches, and boundary values the code
does not exclude). Before keeping either, walk that input through the code
line by line — which branch each step takes, what each library call returns
for it: a mechanism inferred from the code's shape rather than walked counts
for nothing until it is walked. A step this repo's source cannot settle (a
library's or the environment's behaviour) caps the candidate at PLAUSIBLE —
name that step. Drop only on a refutation constructible from the
code — the code does not say that, the walk shows it is safe, it is provably
impossible, this diff already handles it, or it has no observable effect — and
quote the line that proves each drop. When the candidate is about a loop, a
bound or a parser, a drop also names the boundary input you checked it
against (the empty input, its last character or element): "traced and found
correct" without one is not a refutation. Then pool what is left, dedup
near-duplicates (same defect, same location, same reason → keep one, and
keep the correctness/standards candidate over its Spec-axis twin, and
keep that twin aside: when the cap cuts the correctness/standards one, its
Spec finding is reported on the Spec axis instead — SKILL.md §5), give
each finding its `severity`, as Output defines it, and sort by severity.

## Phase 3 — Sweep for gaps

Take one more pass (same context — no subagent) as a fresh reviewer who has the
deduplicated list. Re-read the diff and enclosing functions looking ONLY for
defects not already listed. Do not re-derive or re-confirm anything already
there — the job is gaps. Focus on what the first pass tends to miss:
moved/extracted code that dropped a guard or anchor; second-tier footguns
(dataclass default evaluated once, `hash()` non-determinism, lock-scope shrink,
predicate methods with side effects); setup/teardown asymmetry in tests;
config defaults flipped.

Surface **up to 8 additional candidates**, each naming a defect not already on
the list. If nothing new, return nothing from this phase — do not pad.

Put the sweep's candidates through the same Phase 2 check before they join the
list: one counts only once it is CONFIRMED or PLAUSIBLE. Then give each finding
its `severity`, as Output defines it, and sort the whole list again.

## Output

Call the ReportFindings tool once (SKILL.md §6's JSON fallback when the tool
is unavailable) to report this review's results with
`{level, findings}`. `findings` is at most **15 entries** (or the
`--max-findings` cap; ceiling 32) ranked most-severe first; each entry has
`file`, `line`, `summary`, `short_summary` — the claim compressed to ≤60
characters, no rationale or consequence clause — `failure_scenario`, `severity`,
and `verdict` (`CONFIRMED` or `PLAUSIBLE`) from the Phase 2 check.

Report what survived verification, however few — there is no floor to hit.

`severity` is one of:

- `important`: a bug that should be fixed before merging because this change
  adds it or makes it worse. If someone can hit it, a rare trigger does not
  lower the severity.
- `nit`: a minor issue, worth fixing but not blocking: a broken CLAUDE.md rule,
  a bug that harms nobody, such as a misleading log line, or missing test
  coverage (a bug the missing test let through is that bug's own finding). A
  crash or a wrong result that input the code really receives can reach is
  never `nit`, however rare; a trigger nothing realistic produces — input that
  exists only to trip the code — is `nit` at most.
- `pre_existing`: a bug that exists in the codebase but that this change did
  not introduce. A bug in unchanged lines is `pre_existing` if the change only
  fails to fix it, and `important` if the change re-exposes it. Decide it, do
  not assume it: for a candidate in or beside changed lines, check whether the
  base side already misbehaved on the same input (its `-` lines in the diff,
  or `git show <base>:<path>` with the diff's base commit) — if it did, the
  finding is `pre_existing`.

A severity only labels and orders a finding: never drop one for its severity.
When the limit forces a cut, cut the lowest-ranked first. Most severe means
`important`, then `pre_existing`, then `nit`.

Write each `summary` in two or three short sentences. Start with the problem as
a user of the code would see it. Next say where it happens and what sets it
off. End with "Fix:" and the change to make, or what to check if you are not
sure. If the same mistake is repeated in several places, report it once and
name the other places in its `summary`; different mistakes stay separate
findings even when one change would fix them all.

Each entry's `category` is a short kebab-case slug for the angle that produced
it (`correctness`, `conventions`, or a more specific slug like
`test-coverage` when one fits better).

If nothing survives, call it with an empty array. Once the tool call has
carried them, do not also print the findings as text, and do not create or
publish an artifact of the review — the tool call is the report.
