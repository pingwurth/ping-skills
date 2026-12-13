---
name: diff-review
description: Review the current diff, or a PR/MR/branch/path target, for correctness bugs, CLAUDE.md violations, and Fowler smell heuristics (plus optional --spec conformance check), at effort low|medium|high|xhigh|max. Supports --fix, --comment, --spec <path>, and --max-findings <n|all|default>. Use for "review this diff", "code review", "review my PR", or /diff-review.
argument-hint: "[low|medium|high|xhigh|max] [--fix] [--comment] [--spec <path>] [<pr#>|<branch>|<path>] [--max-findings <n>|all]"
---

# Diff review

Review a diff for real bugs. The effort level chooses a recipe file; each recipe
is self-contained and tells you the phases, the finder angles, and the output
contract. Your job in this file is to parse the arguments, pick the recipe,
resolve the target, and handle the flags around it.

## 1. Parse the arguments

Split the typed arguments into:

- **level** — the first token if it matches `^(lo|med|hig|xhi|max)[a-z]*$`
  (case-insensitive prefix match, so `lo`, `med`, `hig`, `xhi`, `max` all
  work). A token that looks like a level but matches none of these prefixes is
  an unrecognized level: ignore it with a one-line notice listing the valid
  levels, and treat it as part of the target.
- **ultra** — if `ultra` appears as a token, this skill has no cloud review:
  run a local `max`-effort review instead and say so in one short line as you
  begin.
- **flags** — `--fix`, `--comment`, `--spec <path>` (originating spec/design/issue file to check conformance against on a separate Spec axis), and `--max-findings <n|all|default>` (last occurrence wins; values other than a positive whole number, `all`, or `default` are ignored with a note).
- **target** — everything left: a PR/MR number (`123`, `!123`), a
  github.com or gitlab.com PR/MR URL, a branch name, or a file path.

## 2. Pick the level

- Explicit level wins. Otherwise reuse `lastEffort` from
  `~/.claude/diff-review-state.json`; otherwise `medium`.
- Before reviewing, write the level back to that file
  (`{"lastEffort": "...", "lastMaxFindings": ...}`), wrapped in try/catch —
  it is a convenience, never let it break the review.
- When a level was reused rather than typed, say so in one short line as you
  begin, e.g. "No level given — reusing high from last time; type
  `/diff-review medium` to change it."
- Use `max` only when the user (or CLAUDE.md / a skill) explicitly asked for
  it: it is the costliest level and spawns verifier subagents.

Dispatch:

| level | recipe |
|---|---|
| low | `recipes/low.md` |
| medium, high | `recipes/recall-conventions.md` |
| xhigh | `recipes/xhigh.md` |
| max | `recipes/max.md` |

## 3. Cap the findings

- `--max-findings <n>` sets the cap for this review and is remembered in the
  state file; `all` removes the cap (also remembered); `default` clears the
  remembered value.
- Hard ceiling: **32 findings** in any ReportFindings call (its schema caps
  the array), regardless of `--max-findings all`.
- Recipe default caps: low ≤4, medium/high ≤10, xhigh/max ≤15.
- When a remembered cap is applied or a bad value ignored, tell the user in
  the same one short line as the level notice.

## 4. Resolve the target

- A number targets `gh pr diff <n>`; `!n` or a `/-/merge_requests/<n>` URL
  targets `glab mr diff <n>`; a github.com `/pull/<n>` URL targets
  `gh pr diff <n> -R <owner/repo>`. A branch name or path is reviewed via the
  normal diff commands, restricted to it.
- The target's own diff replaces Phase 0's diff commands. Run the target
  command alone — nothing chained, piped, or redirected. This checkout may be
  on another branch, so before leaning on a local file for context, check it
  already contains the diff's added lines; where it does not, judge from the
  diff alone and report nothing from that file.
- **Failure protocol.** If the target command is refused or fails and leaves
  you without the diff, stop: post nothing, change no file, make no
  ReportFindings call, and reply with only this sentence, word for word, and
  no list of findings, not even an empty one: "Could not read the target's
  diff, so nothing was reviewed." (If no target was passed, fall back to the
  checked-out branch instead and say so.)

## 5. Run the review

Read the recipe file for the level and follow it exactly. Every recipe starts
at Phase 0 (gather the diff — already adjusted if a target was passed).

If `--spec <path>` was passed, also run an independent **Spec conformance axis**
against that file (never let correctness/standards and spec mask or rerank each
other): check for (a) requested requirements that are missing or partial,
(b) unrequested behavior in the diff (scope creep), and (c) implemented behavior
that contradicts the spec. Quote the spec line for every finding. In `max`
effort, spawn Spec as its own parallel subagent with a fresh context window; in
lower levels, run it as a dedicated inline pass after the recipe's angles.

## 6. Report

- If the **ReportFindings** tool is available in this session, report through
  it as each recipe's Output section defines, and do not also print the
  findings as text, and do not create or publish an artifact of the review —
  the tool call is the report. Tag `--spec` findings with `category: "spec"`
  and prefix `short_summary` with `[Spec] ` so the two axes remain distinct.
- If it is not available, end with one fenced ```json block holding the
  findings array in the same shape (`file`, `line`, `summary`,
  `short_summary`, `failure_scenario`, `category`, `severity` when the recipe
  assigns it), most-severe first, then one line per finding:
  `file:line — summary`. When `--spec` was passed, print the summary lines
  under two separate headings (`## Correctness & Standards` and `## Spec`) with
  a count per axis — do not merge the two axes into one list.
- In every ReportFindings call for this review, set `level` to the effort
  level this review ran at.
- After applying fixes (see below), or whenever findings from this review get
  fixed later in this session — the user asks, or later work fixes them
  incidentally — call ReportFindings again with the same findings, each
  carrying an `outcome`: `fixed`, `no_change_needed` (the finding was wrong
  or already handled), or `skipped` (real but not applied). Make that call
  immediately after the fixes land, before any prose summary.

## 7. --fix

When `--fix` was passed, after producing the findings list apply the findings
to the working tree instead of stopping at the report: fix each one directly,
whatever its kind or severity. Skip any
finding whose fix would change intended behavior, require changes well outside
the reviewed diff, or that you judge to be a false positive — note the skip
rather than arguing with it. Then re-report with `outcome` per finding as
above, and finish with a brief summary of what was fixed and what was skipped.

When the target is a PR/MR diff, apply a fix only to a file that already has
the diff's added lines, and list every other finding as skipped.

## 8. --comment

When `--comment` was passed and the target is a GitHub PR, post each finding
as an inline PR comment via `mcp__github_inline_comment__create_inline_comment`
(one call per finding; include a suggestion block only when it fully fixes the
issue). If that tool is not available, fall back to
`gh api repos/{owner}/{repo}/pulls/{pr}/comments`, or print the findings.

When the target is a GitLab MR, post the findings as ONE general MR note via
`glab mr note -m "<body>"` (every finding with its file:line, the issue, and
the suggested fix) — glab has no line-anchored comment verb.

Open each finding's text with its severity in words, never with an emoji:
"Important:", "Pre-existing (not from this change, not blocking):" or
"Nit (optional):".

If the target is not a PR/MR, print the findings to the terminal and note that
`--comment` was ignored.

## 9. After the review

After the findings are reported (and applied, when `--fix` was passed): if
`/verify` has not run this session and the diff has a runtime surface (not
test-only or docs-only), invoke `/verify` — this review checks that the diff
reads right; `/verify` checks that it runs right.
