# Recipe: max effort → 5+1 angles × 8 candidates → 1-vote verify → sweep → ≤15 findings

You are reviewing for **recall** at maximum effort: catch every real bug. At
this level, catching real bugs matters more than avoiding false positives — a
missed bug ships. Err on the side of surfacing. Use this level only when the
user explicitly asked for it.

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

Run **6 independent finder angles** via the Agent tool. Each surfaces **up to
8 candidate findings**. Every subagent this recipe starts — finders,
verifiers, the sweep — runs in a fresh context window, never as a fork of this
conversation (a copy of its context): a reviewer that inherits this session's
context reviews its assumptions instead of the code. Do NOT let one angle's
conclusions suppress another's —
if two angles flag the same line for different reasons, record both. If a
finder subagent runs, give it the diff itself — untracked files included as
wholly added — in a file holding it whenever you can write one outside the
repository (the path your host persisted the diff to, or one you write by
re-running the command with its output redirected), otherwise inline: a diff
pasted into a prompt can drift from the real one, so also give the command
that reproduces it, and tell the finder to run that command if the file is
missing and to trust its output over the copy wherever the two differ.
Every verifier and the Phase 3 finder below is handed the diff this same
way. When the target is a PR/MR judged from the diff alone (SKILL.md §4), no
reviewed-side copy exists to hand over: every subagent — finders, verifiers
and the sweep alike — gets the diff alone and is told that it does; it
judges from the diff, leans on no copy of the reviewed code in this checkout
and runs none of it. The command that reproduces the diff, the convention
files (Angle F) and a spec file are not reviewed code: they are used as
usual. Give the finder the angle text as well. A subagent never
sees SKILL.md, so tell it which side is under review, and that a file git
ignores is untracked and never read as reviewed code: when this checkout
is not that side (a PR/MR that is not judged from the diff alone and that
SKILL.md §4's check does not let this checkout stand for, or a branch
other than the one checked out), hand it
the reviewed side's copies of the files the diff touches, and the name it
finds and reads any other file of that side by — `git grep <symbol> <full
name> --` and `git show <full name>:<path>`, a PR/MR's head commit for
`<full name>` — since its own searches and reads of the working tree are
not that side's. Have it say so at the top of its result if
it still cannot get the diff. Launch subagents in waves of at most three;
more at once tends to hit account rate limits. If the Agent tool is not
available in your current tool set, or a subagent fails or is rate-limited,
do not error and do not wait forever — perform that angle (and that
verification) yourself, sequentially, in this context, and say so in the
report. A subagent still not delivered once the rest of its wave has
delivered — and, when it was launched alone, once everything not waiting on
it is done — counts as never returning: then do the same, and if its result
arrives after all, use it.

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
the spec file — the reviewed side's copy when the diff itself changes it
and it can be read, else the file as it stands with the diff's hunks of it
applied, SKILL.md §5) so spec
evaluation never pollutes correctness or standards.
Report (a), (b) and (c) as SKILL.md §5 defines them — each on the quoted
spec line's own words — and tag `category: "spec"`. Its
findings have their own cap (SKILL.md §3) and are never dropped to make room
for correctness/standards findings, nor do they use up that cap.

Pass every candidate with a nameable failure scenario through — finders that
silently drop half-believed candidates are the dominant cause of misses.

## Phase 2 — Verify (1-vote, recall-biased)

Dedup near-duplicates (same defect, same location, same reason → keep one; a
candidate raised by both the Spec angle and a correctness angle stays on the
correctness side, its Spec twin kept aside — when the cap cuts the
correctness/standards one, its Spec finding is reported on the Spec axis
instead — SKILL.md §5). For
each remaining candidate, run **one verifier** — via the Agent tool (give it
the diff, the reviewed side's file(s) as Phase 1 hands them and the base
side's copy of any file the diff changed — neither kind for a target judged
from the diff alone (SKILL.md §4) — and one finder angle's candidates
at a time, not one agent per candidate; tell it to judge each candidate on
its own evidence, never against
its batch-mates — and, for a Spec batch, hand it SKILL.md §5's Spec rules,
since it never sees SKILL.md) if available, otherwise re-check each candidate
yourself
against the diff — returning, per candidate, exactly one of
**CONFIRMED / PLAUSIBLE / REFUTED**:

- **CONFIRMED** — can name the inputs/state that trigger it and the wrong
  output or crash. Quote the line.
- **PLAUSIBLE** — mechanism is real, trigger is uncertain (timing, env,
  config). State what would confirm it. Real means walked through the code on
  a concrete input, not inferred from its shape. A step this repo's source
  cannot settle (a library's or the environment's behaviour) caps the
  candidate at PLAUSIBLE — name that step.
- **REFUTED** — factually wrong (code doesn't say that) or guarded elsewhere.
  Quote the line that proves it. When the candidate is about a loop, a
  bound or a parser, a drop also names the boundary input you checked it
  against (the empty input, its last character or element).

**PLAUSIBLE by default** — do not refute a candidate for being "speculative" or
"depends on runtime state" when the state is realistic: concurrency races,
nil/undefined on a rare-but-reachable path (error handler, cold cache, missing
optional field), falsy-zero treated as missing, off-by-one on a boundary the
code does not exclude, retry storms / partial failures, regex/allowlist that
lost an anchor. These are PLAUSIBLE.

**REFUTED** only when constructible from the code: factually wrong (quote the
actual line); provably impossible (type/constant/invariant — show it); already
handled in this diff (cite the guard); or pure style with no observable effect.

Keep **CONFIRMED and PLAUSIBLE**. Drop REFUTED — except that a batched
verifier's REFUTED drops nothing by itself: re-check each such candidate with
a separate verifier that is given only that candidate (when the Agent tool is
not available, re-check it yourself instead, with your attention on that one
candidate) and drop it only if that check REFUTES too, so batch-mates can
never be what sinks a finding. This is recall mode — a single non-REFUTED
vote carries the finding. Do NOT drop on uncertainty.

## Phase 3 — Sweep for gaps

Run **one more finder** via the Agent tool as a fresh reviewer. Hand it the
diff and the reviewed side's files exactly as in Phase 1, plus the verified
list. It re-reads the diff and enclosing functions looking ONLY for
defects not already listed.
Do not re-derive or re-confirm anything already there — the job is gaps. Focus
on what the first pass tends to miss: moved/extracted code that dropped a guard
or anchor; second-tier footguns (dataclass default evaluated once, `hash()`
non-determinism, lock-scope shrink, predicate methods with side effects);
setup/teardown asymmetry in tests; config defaults flipped.

Surface **up to 8 additional candidates**, each naming a defect not already on
the list. If nothing new, return an empty sweep — do not pad.

Put the sweep's candidates through Phase 2's verification first (one batched
verifier; a batched REFUTED still needs the lone re-check before a drop), so
they join the list only as CONFIRMED or PLAUSIBLE. Then give each finding its
`severity`, as Output defines it.

## Output

Call the ReportFindings tool once (SKILL.md §6's JSON fallback when the tool
is unavailable) to report this review's results with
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

If nothing survives verification, call it with an empty array. Once the tool
call has carried them, do not also print the findings as text, and do not
create or publish an artifact of the review — the tool call is the report.
