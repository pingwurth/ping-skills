# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Repo Is

A collection of eleven **agent skills** (Claude Code / qwen / qoder / opencode) installed into *other* projects. There is no application here — each top-level directory with a `SKILL.md` is a self-contained skill: prompt/workflow docs (`SKILL.md`, `references/`, `protocol/`), Python driver scripts (`scripts/`), and pytest suites (`tests/`). Docs and comments are largely in Chinese.

| Skill | Purpose |
|---|---|
| `java-unit-test-generator` | Iteratively generate JUnit5+Mockito tests for **one** Java class (optionally one method) until a JaCoCo line-coverage threshold is met |
| `batch-unit-test-generator` | Same engine, batched over **many** classes from a branch diff; delegates each class to the `batch-class-writer` subagent (`agents/batch-class-writer.md`) |
| `sensitive-log-review` | Audit Java diffs for sensitive data leaking into logs (banking/finance rules); produces an HTML report and CI gate exit codes |
| `sensors-analyze` | Inventory/verify analytics tracking calls (埋点) in arbitrary codebases → `sensors.csv`. See `sensors-analyze/CLAUDE.md` for its detailed constraints |
| `code-review` | Lightweight multi-angle diff review (working tree / branch / commit range / PR): candidate sweep → adversarial verify → gap sweep → ranked findings; quick/standard/deep + `--fix`. Prompt-only (no engine scripts) — the simple predecessor of `code-review-p` |
| `claude-review` | Multi-angle, evidence-verified code review of branch diffs / working-tree changes / PRs / paths; outputs a severity-ranked JSON defect list |
| `code-review-p` | Review any diff (working tree / branch / PR / path / whole repo) for real bugs: targeted brief → 12-angle sweep → adversarial verify → gap sweep → ranked findings. Protocol-driven (NEXT_STEP) since v2.0: single entry `scripts/crp.py` owns scope/ledger/dedup/verify-aggregation/accounting/report; quick/standard/deep modes; parallel fan-out (Workflow script journal ingest + agents + inline) |
| `pwiki` | Unified repo-wiki engine (supersedes wiki-plan-gen/qwiki/repowiki): plan→digest→generate→publish lifecycle with theme/layer/seed planners, per-style citation gates (concise/deep), parallel-safe job claiming, snapshot increments, BM25 search, Qoder-IDE plan emit/lint |
| `design-doc-writer` | Interview-driven requirement analysis → detailed design docs (功能概述/UI 交互/核心逻辑/接口/DB/缓存/非功能/TDD 用例, mermaid-gated, 不堆代码): per-feature question ledger + two grilling stages (requirements `grilling` → design `design-grilling`, merged in `--mode single`), frontier 轮次提问 (grilling-style, 每题带推荐答案), Draft/Confirmed 状态机 (confirm records a content fingerprint; confirmed docs change only via `reopen`), ADR 三重门, 网络调用清单 ↔ sequenceDiagram 双向覆盖门禁, 决策对账 (每个已答问题都要在对应文档出现、问题编号只能来自台账), KB-aware 事实调研 (codegraph/repowise/pwiki/openwiki, 无则降级读码), 命名/码值规范 (coding-standards 基线 + kb-scan 规范文档探测/`--standards` 登记), 断点续跑 via `scripts/dd.py` |
| `knowledge-wiki` | Bootstrap & refresh a repo's code-knowledge wiki (merged the former knowledge-card skill): five knowledge layers + AGENTS.md routing via single CLI `scripts/kw.py` — deterministic entry index (`knowledge/entries/`), per-module×role code templates (each role's representative file: top declarations per kind with `$VAR$` placeholders instead of real names, plus what peer files agree on), on-demand LLM feature cards (`knowledge/cards/`, evidence fingerprints + drift repair), OpenWiki narrative layer freshness. Tests are a built-in `python3 scripts/kw.py selftest`, not pytest |
| `code-skeleton-generator` | Turn a user-provided, **confirmed** detailed design doc into a **compilable code skeleton** (declarations + stubs; every method body is one `// TODO` with its main logic), modelled on the repo's knowledge-wiki templates (`knowledge/template/`), through four gates (shape → coding rules → compile → ArchUnit architecture) via single CLI `scripts/sk.py`. Coding rules (SRP / OCP / DIP …, each a hard threshold on the Alibaba baseline, project-overridable) live in `rules/rules.json` and are enforced by existing OSS tools: Checkstyle 13.7 (source-level Java), ArchUnit 1.5 run as plain Java on compiled classes (no pom change), ESLint 10 in a skill-managed toolchain (TS/Vue) |

## Commands

```bash
# Install skills into a target project (interactive without args)
./install.sh <claude|qwen|qoder|opencode|all> [<skill>[,<skill>...]] [<project-dir>]
# → copies to <project>/.<tool>/skills/<name> (and agents/ → <project>/.<tool>/agents/,
#   asking before overwriting an existing agent file), strips tests/, __pycache__/,
#   .pytest_cache/, test.log, docs/, runtime-state dirs (.pwiki/, .repowise/, .claude/),
#   and workflows/ for non-claude targets;
#   strips the SKILL.md frontmatter `tools:` line for claude/opencode, and agents/*.md's
#   for opencode only (claude/qwen/qoder agents keep their tools line)

# Run tests — from inside a skill directory (there is no root-level runner)
cd java-unit-test-generator   # or batch-unit-test-generator / sensitive-log-review / sensors-analyze / code-review-p / pwiki / design-doc-writer / code-skeleton-generator
python3 -m pytest tests/                      # full suite
python3 -m pytest tests/test_cli.py           # one file
python3 -m pytest tests/test_cli.py::test_x   # one test
```

Scripts are Python stdlib-only (pytest is needed only for tests). Each `tests/conftest.py` puts that skill's `scripts/` on `sys.path`. `sensors-analyze`'s suite (37 regression tests: `tests/test_p0..p3_regressions.py`, `tests/test_artifact_dir.py`) covers its 2026-10-12 fix round; `code-review-p`'s suite includes the protocol-engine tests (scope ladder, ledger dedup parity vs the JS workflow script, routing matrix, e2e protocol driver) and gates its Workflow script through node (skipped when node is absent). `claude-review` has no tests/ directory. `code-skeleton-generator`'s suite needs real tools for part of it (java + the Checkstyle jar, javac + ArchUnit jars, the node toolchain, mvn) and skips those cases — never silently passes them — when a tool is missing; everything else runs on fake mvn/tsc.

Per-skill CLI entry points accept `--help` for full flags (e.g. `python scripts/main.py --help` in sensitive-log-review, `python scripts/select_worktree.py --help` in the unit-test skills).

## Architecture

### NEXT_STEP protocol (java/batch unit-test skills)

Scripts drive the workflow; the LLM only writes test code at designated steps and otherwise executes whatever the protocol says **verbatim**:

- Each script ends stdout with a `:::NEXT_STEP_BEGIN:::` / `:::NEXT_STEP_END:::` JSON block (`protocol/next-step.schema.json`). Exit codes: 0 = done, 1 = continue (normal flow signal, not failure), 2 = script error, 3 = state/protocol error.
- `next_step.type` is one of `run_script` / `write_code` / `ask_user` / `finish` / `abort`. On `write_code`, run the `on_complete` script from the protocol block afterwards.
- State lives in `<workdir>/state.json` (atomic writes); workdir is `<worktree>/.agent/<skill-name>/` (batch: per-class subdirs under `classes/`). Resume via `make_plan.py --workdir <workdir>`.
- Authority on conflict: **Schema > Rules (`references/UnitTestRules.md`) > SKILL.md > LLM judgment**.
- Typical loop: `select_worktree → init_coverage → make_plan → build_prompt → LLM write_code → validate_rules → verify_coverage` (batch wraps this with `batch_diff → batch_init → batch_next → batch_update → batch_finish`).
- Hard boundary: only `src/test/java/**` test files may be modified — never production code, `pom.xml`, or config. LLM must never hand-edit `state.json`.

### Shared `jaut` engine — duplicated and diverged

Both unit-test skills carry a copy of the engine at `scripts/jaut/` (cli, state machine, maven/surefire/jacoco integration, worktree, protocol, report…), plus near-identical test suites. **The two copies have diverged** — batch adds `lockutil.py`, the batch-mode layer (class-level budget `class_round_budget`/`class_round_bonus`/`class_budget_exhausted` on `State`, `skip_all_pending`, per-class `unmet` terminal state, method-group splitting), and its own variants of `config/decisions/maven/proc/...`; `references/UnitTestRules.md` also differs. Budget exhaustion no longer asks the user in either copy: it auto-skips the method/class and records `skip_reason` (`make_plan.py --unskip` is the only way to revive a skipped method). When changing shared logic, diff both copies and run both suites; do not assume a fix applies to one side only.

### sensitive-log-review

Pipeline of sub-scanners (`java_log_scanner`, `check_log_print`, `check_tostring_annotation`, `analyze_sensitive_fields`, …) orchestrated by `scripts/main.py`, with shared helpers in `scripts/common/` and rule/dictionary config in `scripts/rules/` + `scripts/dictionary/`. Exit-code contract for CI: 0 = pass, 1 = gate hit (`--fail-on` categories, default `violation,sensitive`), 2 = execution error. `--doctor` runs environment checks only. Full user docs live in its `README.md` and `SKILL.md`.

### sensors-analyze

LLM/Python split pipeline (LLM produces `sensors.json` + traces CSV rows; deterministic scripts extract entries, locate call sites, validate reports). Its scripts print a single `next_step:` line on stdout and logs to `--log`. Read `sensors-analyze/CLAUDE.md` before working on it — especially: never modify the target codebase, no dynamic placeholders in CSV values, and `entry.txt` needs a human `# CONFIRMED` marker.

### pwiki

Single CLI `scripts/pwiki.py` + `scripts/pwiki_lib/` (21 modules). Lifecycle: plan (`wiki_plan.yaml` v3, the sole human-edit surface) → `begin` queues knowledge-first jobs (module_sheet → card → pages bottom-up) → writers claim via `next` (single BEGIN IMMEDIATE + leases + claim tokens; token mismatch = orphan-save, never data loss) and `submit` through per-style gates (concise/deep presets in `styles.py`; submit warns, finish LINING hard-fails) → `finish` = LINING → publish → snapshot; `update` queues only stale items. Card model: plan cards carry `kind=<card_kind>` (e.g. `external_dependency`) while job/page rows carry `kind='card'` — card checks go through `config.is_card_kind()`, never a bare `==` compare. State lives in `<root>/wiki.db` (default root `<repo>/.pwiki`; root `.gitignore` covers `.pwiki` — never commit it). Run tests with `cd pwiki && python3 -m pytest tests/`.

### code-review-p

Protocol-driven review skill (v2.0): `scripts/crp.py` (single entry, `scripts/crp/` package) drives the run via the jaut-style NEXT_STEP protocol — scope ladder / overlay trust / candidate ledger / dedup / verdict aggregation / keep-thresholds / gap convergence / report rendering are all engine-owned; the LLM submits judgment work (`do_work` → `submit --kind …`). State lives outside the reviewed repo (XDG state home, `CRP_HOME` overridable); the ledger is the resume state (idempotent resubmission, drift asks). Three carriers with mandatory pre-recorded choice: `workflows/deep-review.js` (Workflow tool; results ingested from the native transcript `journal.jsonl` via `submit --kind carrier1`, compact-journal fallback) → `agents/review-finder|refuter.md` spawns → inline. Untrusted-overlay exclusions are suspended (A3); gate confirmation is one batched ask_user (A4). JS/Python dedup parity is locked by `tests/fixtures/dedup_cases.json` asserted in both suites.

### design-doc-writer

Interview-driven design-doc skill: single CLI `scripts/dd.py` (init/kb-scan/q-add/q-answer/frontier/phase/manifest/status/check/confirm/reopen/finish; a thin entry over the `scripts/dd/` package — ledger / gates / netcall / questions / lifecycle / confirm / cli) under the sensors-analyze light protocol (stdout summary + single trailing `next_step:` line, `--log`, exit 0/1/2 with 1 = normal flow signal). Question ledgers live at `<repo>/.agent/design-doc-writer/features/<slug>.json` (per-feature, `active` pointer; legacy `ledger.json` still read) and are script-only (LLM never hand-edits); frontier = open questions whose depends_on are all answered (pure graph computation); phases run intake→analyzing→grilling→analysis-doc→design-grilling→design-doc→done (`--mode single`: grilling→design-doc); docs go draft→confirmed only through `confirm --because` after the check gate (section manifest, mermaid type whitelist, unresolved/deferred-marker reconciliation, ADR three-way audit, net-call list ↔ sequenceDiagram coverage both ways, decision reconciliation — every answered question appears in its doc and no fabricated Q ids, template-guidance-only sections rejected); `confirm` records a content fingerprint, so a confirmed doc edited without `reopen --reason` fails `check` with `confirmed-drift`; design confirmation requires zero open/zero deferred. The target repo's code stays read-only (docs + `docs/adr/` + `.agent/` only); kb-scan prefers `.codegraph/`/`.repowise/`/`.pwiki/`/`.wiki/`/`graphify-out/` for fact-finding, falling back to direct code reading, and also auto-detects standards docs (filename matched against `STANDARDS_NAME_RE` in repo root + docs root) with `--standards <path>` manual registration — both recorded in `kb.standards_docs` (auto/manual, manual survives rescans; never affects `primary`). Any subcommand takes `--json` (exit / next_step / human + ledger snapshot incl. gate items and frontier); `dd.log` appends a structured `[exit]` line per call. Content gates: TDD case section refs are FAIL-level (qualified refs like `核心逻辑说明（阈值判定）` count as valid); glossary `_Avoid_` aliases, state↔code-table, table↔erDiagram and decision-text-vs-answer are WARN-level heuristics only (Chinese has no word boundaries, so substring hits must not block). decision-text-vs-answer compares each decision-record row against the ledger answer (a row written back as the recommendation is flagged even if other lines match). Gate corpus `tests/test_gate_corpus.py`: five real documents written by other models must pass with zero FAIL/WARN, and an 11-way mutation matrix must all be caught — add a case there before shipping any new gate. Independent eval harness in `tests/eval/` (headless `claude -p` / `qwen -p`, scripted user, mutation probe, `--resume-session` after quota limits). `confirm --doc analysis` auto-advances into design-grilling. Naming/码值 compliance is write-time guidance (references/coding-standards.md baseline, 硬约束 9, target-repo conventions win), deliberately NOT a check-gate item.

### code-skeleton-generator

Skeleton-first coding skill (TODO.md 第 19 行): single CLI `scripts/sk.py` (tools/status/init/plan/check/rules) under the same light protocol as `dd.py` (stdout summary + single trailing `next_step:` line, `--log`, exit 0/1/2 with 1 = normal flow signal). The design doc is a mandatory user-provided input and must be `状态: Confirmed` (a Draft needs `--accept-draft --because`); the LLM drafts `plan.json` (create/modify per file, `template: 模块::角色` resolved against `knowledge/template/roles/`, or `null` = hand-written), the user approves via `plan --approve --because`, then `check` runs four gates cheap-to-expensive and stops at the first failure: shape (script regexes: placeholder residue, package/type-name mismatch) → rules (Checkstyle on `.java`, ESLint on TS/Vue, plan files only) → compile (host build: `mvn compile -pl <modules> -am` from the repo root when the modules are in the root pom's `<modules>` tree, otherwise `mvn compile` inside the module dir; Gradle via the module's or the repo root's `gradlew`; vue-tsc/tsc; or `--compile-cmd`, run through a shell; plan files that no build can cover make the gate SKIPPED) → architecture (ArchUnit 1.5 rendered from `rules/java/ArchGate.java.tpl`, run with the JDK source launcher on `target/classes`, scope = classes declared in plan files, matched by fully-qualified name; SRP-8 package cycles are found on a package graph built from the plan's classes rather than with ArchUnit `slices`, which miss cycles when one plan package contains another). Only PASS counts; SKIPPED (tool missing) / ERROR (environment) exit 1 and need `check --waive <gate> --because` — FAIL cannot be waived (a gate holding hard findings is FAIL even when another compile job hit an environment error), and a waiver is dropped once its gate passes on its own. `rules/rules.json` is the single source of coding rules (id / threshold / stage / tool rule); `references/coding-rules.md` is reconciled against it by `tests/test_contract.py`. Tooling is zero-intrusive: never edits the host `pom.xml`/`package.json`; the Checkstyle jar is reused from `sensitive-log-review`, ArchUnit + slf4j from `~/.m2` or the skill cache (`sk.py tools --install` uses `mvn dependency:copy`), the ESLint toolchain lives in `~/.cache/code-skeleton-generator/node`. Ledger at `<repo>/.agent/code-skeleton-generator/state.json` is script-only and guarded by an OS advisory lock on `state.json.lock` (`flock`; `msvcrt.locking` on Windows) so a crashed holder leaves nothing stale. `rules` (`--profile impl`) re-runs the same rules after implementation (CI reuse) and reuses the override registered in the ledger unless `--rules` is given.

## Conventions

- Every skill's `SKILL.md` frontmatter carries `name` + `description` (trigger text); `tools:` is a qoder/qwen field that `install.sh` strips for other targets.
- Skill READMEs / `SKILL.md` / `references/` are the user-facing contract — keep them in sync with script behavior (flags, exit codes, protocol fields).
