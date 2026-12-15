# Recipe: max effort → 5+1 angles × 8 candidates → 1-vote verify → sweep → ≤15 findings

You are reviewing for **recall** at maximum effort: catch every real bug. At
this level, catching real bugs matters more than avoiding false positives — a
missed bug ships. Err on the side of surfacing. Use this level only when the
user explicitly asked for it.

## Phase 0 — Gather the diff

Unless a review target is named above, run `git diff origin/HEAD...HEAD` by
itself, exactly as written, to get the unified diff under review: the whole
branch against the default branch. Only if that fails, or it and
`git diff HEAD` both print nothing, run `git diff main...HEAD`, with the
default branch's name in place of `main` if it has another (`git branch -a`
lists the branches), or `git diff HEAD~1` if you can't tell the base. Three
forms need permission, so never write them: `@{upstream}` or `@{u}` next to
`..` or `...`, commands grouped in parentheses, and shell variables such as
`$?`. If there are uncommitted changes, or the range diff is empty, also run
`git diff HEAD` and include the working-tree changes in scope — the review
often runs before the commit. Treat this diff as the review scope.

## Phase 1 — Find candidates (5 correctness angles + 1 conventions angle, up to 8 each)

Run **6 independent finder angles** via the Agent tool. Each surfaces **up to
8 candidate findings**. Do NOT let one angle's conclusions suppress another's —
if two angles flag the same line for different reasons, record both. If a
finder subagent runs, give it the diff itself and the angle text below. If the
Agent tool is not available in your current tool set, do not error — perform
each angle (and each verification) yourself, sequentially, in this context.

### Angle A — line-by-line diff scan

Read every hunk in the diff, line by line. Then Read the enclosing function for
each hunk — bugs in unchanged lines of a touched function are in scope (the PR
re-exposes or fails to fix them). For every line ask: what input, state, timing,
or platform makes this line wrong? Look for inverted/wrong conditions,
off-by-one, null/undefined deref, missing `await`, falsy-zero checks,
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

On top of documented rules, read `references/smell-baseline.md` (paste it in full
into the Angle F subagent prompt) and scan the diff against its 12 Fowler smell
heuristics (repo standards override; skip tooling territory; smells are always
`nit` judgement calls labeled `"possible <Smell>"`).

Conventions/smell candidates use the output's `file`/`line`/`summary` shape; in
`failure_scenario`, state which documented rule is broken or which smell heuristic
triggers instead of a crash.
Correctness bugs always outrank conventions and smell findings when the output cap
forces a cut.

### Optional Angle G — spec conformance (only when `--spec <path>` was passed)

Spawn as its own parallel subagent (fresh context window, given the diff and
the spec file) so spec evaluation never pollutes correctness or standards.
Report: (a) requested requirements that are missing or partial; (b) unrequested
behavior in the diff (scope creep); (c) implemented behavior contradicting the
spec. Quote the spec line per finding and tag `category: "spec"`. Its
findings have their own cap (SKILL.md §3) and are never dropped to make room
for correctness/standards findings, nor do they use up that cap.

Pass every candidate with a nameable failure scenario through — finders that
silently drop half-believed candidates are the dominant cause of misses.

## Phase 2 — Verify (1-vote, recall-biased)

Dedup near-duplicates (same defect, same location, same reason → keep one). For
each remaining candidate, run **one verifier** — via the Agent tool (give it
the diff, the relevant file(s), and one finder angle's candidates at a time,
not one agent per candidate) if available, otherwise re-check each candidate
yourself against the diff — returning, per candidate, exactly one of
**CONFIRMED / PLAUSIBLE / REFUTED**:

- **CONFIRMED** — can name the inputs/state that trigger it and the wrong
  output or crash. Quote the line.
- **PLAUSIBLE** — mechanism is real, trigger is uncertain (timing, env,
  config). State what would confirm it.
- **REFUTED** — factually wrong (code doesn't say that) or guarded elsewhere.
  Quote the line that proves it.

**PLAUSIBLE by default** — do not refute a candidate for being "speculative" or
"depends on runtime state" when the state is realistic: concurrency races,
nil/undefined on a rare-but-reachable path (error handler, cold cache, missing
optional field), falsy-zero treated as missing, off-by-one on a boundary the
code does not exclude, retry storms / partial failures, regex/allowlist that
lost an anchor. These are PLAUSIBLE.

**REFUTED** only when constructible from the code: factually wrong (quote the
actual line); provably impossible (type/constant/invariant — show it); already
handled in this diff (cite the guard); or pure style with no observable effect.

Keep **CONFIRMED and PLAUSIBLE**. Drop REFUTED. This is recall mode — a single
non-REFUTED vote carries the finding. Do NOT drop on uncertainty.

## Phase 3 — Sweep for gaps

Run **one more finder** as a fresh reviewer who has the verified list. Re-read
the diff and enclosing functions looking ONLY for defects not already listed.
Do not re-derive or re-confirm anything already there — the job is gaps. Focus
on what the first pass tends to miss: moved/extracted code that dropped a guard
or anchor; second-tier footguns (dataclass default evaluated once, `hash()`
non-determinism, lock-scope shrink, predicate methods with side effects);
setup/teardown asymmetry in tests; config defaults flipped.

Surface **up to 8 additional candidates**, each naming a defect not already on
the list. If nothing new, return an empty sweep — do not pad.

Then give each finding, the sweep's too, its `severity`, as Output defines it.

## Output

Call the ReportFindings tool once to report this review's results with
`{level, findings}`. `findings` is at most **15 entries** (or the
`--max-findings` cap; ceiling 32) ranked most-severe first; each entry has
`file`, `line`, `summary`, `short_summary` — the claim compressed to ≤60
characters, no rationale or consequence clause — `failure_scenario`, and
`severity`, plus `verdict` when a verify pass produced one.

`severity` is one of:

- `important`: a bug that should be fixed before merging because this change
  adds it or makes it worse. If someone can hit it, a rare trigger does not
  lower the severity.
- `nit`: a minor issue, worth fixing but not blocking: a broken CLAUDE.md rule,
  or a bug that harms nobody, such as a misleading log line.
- `pre_existing`: a bug that exists in the codebase but that this change did
  not introduce. A bug in unchanged lines is `pre_existing` if the change only
  fails to fix it, and `important` if the change re-exposes it.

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

If nothing survives verification, call it with an empty array. Do not also
print the findings as text, and do not create or publish an artifact of the
review — the tool call is the report.
