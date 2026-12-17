# Repository Guidelines

This repo is a collection of twenty-one **agent skills** (for Claude Code, Qwen, OpenCode, Codex, Grok, Qoder). There is no application — all skills live under `skills/<name>/`, each self-contained and installed into *other* projects via `./setup.sh` or `./install.sh`.

## Project Structure & Module Organization

Each skill lives at `skills/<name>/`:

| Skill | Purpose |
|---|---|
| `java-unit-test-generator/` | Generate JUnit5 + Mockito tests for one Java class until a JaCoCo coverage threshold is met |
| `batch-unit-test-generator/` | Same engine, batched over classes from a branch diff, via the `agents/batch-class-writer.md` subagent |
| `sensitive-log-review/` | Audit Java diffs for sensitive data leaking into logs; emits an HTML report and CI gate codes |
| `sensors-analyze/` | Inventory analytics tracking calls (埋点) into `sensors.csv` |
| `claude-review/` | Multi-angle, evidence-verified code review of branch diffs / working-tree changes / PRs / paths; severity-ranked JSON defect list |
| `diff-review/` | Effort-levelled diff review (low / medium / high / xhigh / max) of the working tree, the changes since a base commit, a branch, a path or a PR/MR: `SKILL.md` parses the arguments and dispatches to a self-contained recipe under `recipes/` (phases, finder angles, Fowler 12-smell baseline in `references/smell-baseline.md`, output contract); optional `--spec <path>` adds an isolated Spec conformance axis; findings via ReportFindings (else one fenced JSON block), `--fix` applies them, `--comment` posts PR/MR comments, `--max-findings` caps them. prompt-only, no scripts |
| `design-doc-writer/` | Interview-driven requirement analysis → detailed design docs (功能概述/UI/核心逻辑/接口/DB/缓存/非功能/TDD 用例, mermaid-gated): per-feature question ledger + frontier rounds via single CLI `scripts/dd.py`, Draft/Confirmed confirm gate with fingerprint/`reopen`, ADR triple gate, KB-aware fact-finding, intake-end knowledge-card association (`cards` by tag / `--domain` + `kw-workspace.json` alias expansion + user confirm) and ref-doc registration (`kb-scan --ref`), resumable |
| `knowledge-wiki/` | Bootstrap & refresh a repo code-knowledge wiki (KW 0.4.0, merged the former knowledge-card skill): five knowledge layers + shared ontology (`ontology/core.json`) + dependency ledger (`knowledge/ledger.json`/`ledger.md`) + cross-repo workspace (`kw-workspace.json`) + architecture governance rules (`kw.py rules`) + AGENTS.md routing via single CLI `scripts/kw.py` — entry index, per-module×role templates, on-demand feature cards with evidence fingerprints, OpenWiki freshness, one-command `refresh`; built-in `python3 scripts/kw.py selftest` instead of pytest |
| `code-skeleton-generator/` | Turn a user-provided, confirmed detailed design doc into a compilable code skeleton (declarations + stubs, one `// TODO` per method) using `knowledge/template/`; four gates (shape → coding rules → compile → architecture: Java ArchUnit + zero-dep TS/Vue import-graph `SRP-8` cycles & `DIP-4` deep-module boundary) via single CLI `scripts/sk.py`; rules live in `rules/rules.json` (Alibaba-baseline thresholds, project-overridable) and run on Checkstyle / ArchUnit / ESLint + built-in TS import graph without touching the host build files |
| `code-implementer/` | Implement confirmed detailed design + requirements specs + skeleton (`todos.md`) into full business logic via `scripts/im.py` + `agents/impl-reviewer.md`: rule review & atomic `D/R` obligation ledger, reuse planning (`knowledge/infra.json` from `kw.py infra`), batch slice coding, mandatory two-round independent review (design consistency + spec completeness with literal probe, disk quote verification & conflict arbitration) BEFORE 5-gate auto-fix (zero-copy `sk.py rules --json` bridge) and post-polish `delta-review` |
| `function-bug-finder/` | Find the bugs in **one function** (name or `Class.method` only) over three rounds — checklist items, tech pitfalls (one subagent each, strictly sequential), then a final review (contract brief → 7 angles → adversarial verify → gap loop) — and render a fixed-template HTML report with category tabs; knowledge files propose entries, the user approves them at the end |
| `test-case-generator/` | Generate Confirmed Markdown test cases from spec docs + real code with two mandatory orthogonal review rounds, spec-vs-code conflict arbitration, and 13 deterministic gates via `scripts/tc.py` |
| `smoke-tester/` | Execute hybrid UI (`agent-browser` / `playwright-mcp`) + HTTP (stdlib `urllib`) smoke tests from Confirmed test cases against an existing test environment with auto-login, anti-prod & anti-false-green guards, circuit breaker, and LIFO cleanup via `scripts/sm.py` |
| `release-prep/` | Automated release-readiness TODO checklist (`<WORKSPACE>/docs/agentspace/release-prep/RELEASE_TODO.md`) from `git diff` against `main`/`master` using a two-layer TOML ruleset, separated unfinished/completed sections with fingerprint drift review, optional `post-commit` hook, template discovery, and pluggable generators via `scripts/rp.py` |
| `req-planner/` | Requirement planning & WBS splitting (`scripts/rq.py`): deterministic cross-module/cross-repo impact surface over knowledge-wiki artifacts, forced PRD gap questions, SF-01.. DAG/grade/no-abs-effort gates, and Confirmed handoff to `design-doc-writer` |
| `perf-security-review/` | Specialist Performance / SQL / Security / Change-Risk audit (`scripts/psr.py`): pure stdlib single-process engine with 15 configurable rules (`.psr.json`), CI exit codes 0/1/2, optional `review-export`/`merge-llm` AI adjudication, and self-contained interactive HTML report under `<WORKSPACE>/docs/agentspace/perf-security-review/` |
| `bug-debugger/` | Evidence-driven debugging & minimal-fix engine (`scripts/bd.py`, roadmap M3): pre-debug git baseline isolation, `smoke-tester` FAIL import, red-repro runner (with post-red minimisation, perf baseline/bisect guidance & `references/hitl-loop.template.sh` interactive evidence collector) + controlled `--unreproducible` downgrade, 12 deterministic gates with tiered auto-approve/manual-approval release, whitelist `scope-creep` & `debug-residue` checks, `verify-stale` diff fingerprint, plus optional `function-bug-finder` pitfall JSON & `test-case-generator` regression case drafts |
| `ask-ping/` | User-invoked (`disable-model-invocation: true`) scenario router over all `ping-skills` workflows (prompt-only) |
| `improve-codebase-architecture/` | User-invoked (`disable-model-invocation: true`) legacy architecture deepening advisor: `git log` hotspots + `knowledge/ledger.json` + deletion test (`references/codebase-design.md`) → offline single-file HTML report (inline SVG Before/After) → grilling + Design-It-Twice (prompt-only) |
| `retro/` | User-invoked (`disable-model-invocation: true`) post-session engineering retrospective targeting AI environment upgrades across 7 categories + `references/writing-for-agents.md` (prompt-only) |
| `pr/` | Model-invoked PR/MR body generator: minimal visual Summary + Before/After Evidence + Merge Danger (one-way/two-way door + Blast Radius) (prompt-only) |

> 旧的 wiki-plan-gen / qwiki / repowiki 三个 skill 的目录**不在本仓库**(历史版本只在开发者机器的 ~/Downloads 与
> ~/.claude、~/.agents/skills 安装位), 不要再给它们加功能; 安装位的
> repowiki 仍带重叠触发词, wiki 类请求可能路由到旧引擎 —— 注意甄别。

Inside a skill: `SKILL.md` (triggers + workflow), `references/` and `protocol/` (rules, JSON schema), `scripts/` (Python drivers), `tests/` (pytest). Docs and comments are largely Chinese — keep them that way.

## Build, Test, and Development Commands

Run root setup tests from the repo root, and per-skill tests from inside `skills/<name>/`:

```bash
python3 -m pytest tests/test_setup.py          # setup.sh / install.sh / setup-helper.py
cd skills/sensitive-log-review                 # or any skill under skills/
python3 -m pytest tests/                       # full suite
python3 -m pytest tests/test_cli.py            # one file
python3 -m pytest tests/test_cli.py::test_x    # one test
cd skills/knowledge-wiki && python3 scripts/kw.py selftest  # built-in selftest (not pytest)
./setup.sh [--stage <name>] [--project <dir>] [--offline]   # full interactive setup
./install.sh <claude|qwen|qoder|opencode|codex|grok|all> [skill,skill] [project-dir]  # skills only
```

Scripts are Python 3 stdlib-only (pytest only for tests; `release-prep` is also stdlib-only on Python ≥ 3.11 and ships offline `vendor/` wheels + `skills/release-prep/install.sh` only for `tomli` on Python 3.8–3.10 and optional `.xlsx`/`.docx` generation); each `tests/conftest.py` adds that skill's `scripts/` to `sys.path`. Entry points support `--help`.

## Coding Style & Naming Conventions

- 4-space indent; prefer `from __future__ import annotations` and `pathlib` over `os.path`.
- `snake_case` for functions, modules, files; `PascalCase` for classes. Tests are `test_<subject>.py`.
- Keep scripts dependency-free and cross-platform; put shared helpers in `scripts/common/`.
- No linter or formatter is configured — match surrounding code and existing docstring style.

## Testing Guidelines

Use pytest, matching existing frameworks and conventions. Add focused tests beside related ones, name cases `test_<behavior>`, and cover failure paths, exit codes, and protocol `next_step` blocks. `sensors-analyze`'s suite is its `tests/test_p0..p4_regressions.py` + `tests/test_artifact_dir.py` (50 tests). `java-unit-test-generator`, `batch-unit-test-generator`, `sensitive-log-review`, `perf-security-review`, `bug-debugger`, `design-doc-writer`, `code-implementer`, `function-bug-finder`, `test-case-generator`, `smoke-tester`, `release-prep`, and `req-planner` also carry pytest suites; `knowledge-wiki` runs `python3 scripts/kw.py selftest`; `code-skeleton-generator` skips (never silently passes) the cases that need java / the Checkstyle jar / javac + ArchUnit jars / the node toolchain / mvn when they are missing; `claude-review` is prompt-only and has no `tests/` directory; `diff-review` is prompt-only too, with one contract suite (`tests/test_contract.py`) keeping its recipes' shared blocks, shared sentences and caps in sync and pinning, in a throwaway repo, the git behaviour its target classification relies on.

## Architecture & Agent Notes

- **Workspace artifact convention**: `sensitive-log-review`, `perf-security-review`, `bug-debugger`, `design-doc-writer`, `code-skeleton-generator`, `code-implementer`, `test-case-generator`, `smoke-tester`, `release-prep`, and `req-planner` write all execution artifacts by default to `<WORKSPACE>/docs/agentspace/<skill-name>/` (`Path.cwd()/docs/agentspace/<skill-name>`, overridable via `-o/--output-dir` or `<PREFIX>_OUTPUT_DIR`). Their `SKILL.md` workflows always pass `-o "$OUT_DIR"` explicitly to stay anchored on the Agent's workspace root.
- The unit-test skills drive scripts and an LLM through the **NEXT_STEP protocol**; exit codes: 0 = done, 1 = continue, 2 = script error, 3 = state/protocol error. On conflict: Schema > `references/UnitTestRules.md` > `SKILL.md` > judgment.
- The two unit-test skills each carry a copy of the `jaut` engine that **has diverged** — diff both and run both suites after shared changes.
- Only `src/test/java/**` may change; never production code, `pom.xml`, or a hand-edited `state.json`. Read `sensors-analyze/CLAUDE.md` before touching that skill.
- `design-doc-writer` keeps all outputs under `<WORKSPACE>/docs/agentspace/design-doc-writer/` (per-feature ledgers at `features/<slug>.json` with `active` pointer, `dd.log`, `batch/`, default `design/<feature>/{requirements-analysis,design}.md` and `adr/`; `-o`/`DD_OUTPUT_DIR` overridable) — ledgers are script-only, never hand-edited; docs move draft→confirmed solely through `dd.py confirm --because` after the check gate (recording a content fingerprint; confirmed docs change only via `reopen --reason`); target repo code is read-only.
- `knowledge-wiki` (KW 0.4.0) runs through `scripts/kw.py` (never hand-edit generated entries/templates/ledger/AGENTS blocks — edit `knowledge/wiki.json` or `NOTES.md` and re-run; first-level `knowledge/template/*.tmpl` is manual-only while auto templates live under `roles/`); never execute target repo code to inspect it; validate changes with `python3 scripts/kw.py selftest`.
- `code-skeleton-generator` keeps all artifacts (`state.json`, `plan.json`, `gen/`, `todos.md`, `sk.log`) under `<WORKSPACE>/docs/agentspace/code-skeleton-generator/` (`-o`/`SK_OUTPUT_DIR` overridable), only writes the files in its approved plan (`sk.py plan --approve --because`), and never edits the host `pom.xml`/`package.json`: coding rules run through Checkstyle / ESLint on the plan's files and through ArchUnit on the compiled classes declared by them; `SKIPPED` (tool missing) and `ERROR` (environment) are not passes — they exit 1 until fixed or waived with `check --waive <gate> --because`; FAIL cannot be waived, and a waiver is dropped once its gate passes on its own. `rules/rules.json` is the single source of rules; `references/coding-rules.md` is reconciled against it. The skill is also listed in `install.sh`'s `INSTALLABLE_SKILLS` allowlist — new skills must be added there.
- `code-implementer` keeps all artifacts (`features/<slug>.json`, `active`, `rules-brief-<slug>.md`, `reuse-plan.json`, `prompts/<slug>/`, `im.log`) under `<WORKSPACE>/docs/agentspace/code-implementer/` (`-o`/`IM_OUTPUT_DIR` overridable), reads upstream handoffs from `<WORKSPACE>/docs/agentspace/code-skeleton-generator/` and `<WORKSPACE>/docs/agentspace/design-doc-writer/`, and bridges zero-copy to `sk.py rules --profile impl --json`.
- `function-bug-finder` accepts only a function name, runs strictly sequential read-only subagents, and writes solely to its run dir outside the reviewed repo (XDG state home; `FBF_HOME` overrides) plus the user-level learned-knowledge files after the user's end-of-run approval; its dedup/aggregate semantics are asserted over the fixtures copied into `tests/fixtures/`, and its docs ↔ scripts contract (SKILL.md command surface, submissions, charters, knowledge seeds, the banned prompt word) is test-locked.
- `test-case-generator` keeps all outputs under `<WORKSPACE>/docs/agentspace/test-case-generator/` (`features/<slug>.json`, `active`, `tc.log`, and default `cases/<slug>.md` or `--out`; `-o`/`TC_OUTPUT_DIR` overridable); target business code is read-only. Both orthogonal review rounds (`review --round 1` then `2`) are mandatory, any `待仲裁` conflict blocks `confirm`, and `confirm --because` stamps a SHA-256 fingerprint (edits require `reopen --reason`).
- `smoke-tester` consumes Confirmed test-case docs via `scripts/sm.py`, keeps all state/evidence/reports under `<WORKSPACE>/docs/agentspace/smoke-tester/` (`-o`/`SM_OUTPUT_DIR` overridable; `env.json` and `0600` `sessions.json` must never be committed), and leaves target business code read-only. Production env names are hard-rejected, non-local targets need `--allow-non-local --because`, `allow_hosts` gates HTTP requests / 3xx redirects / UI URLs, `record` overrides false-green verdicts, and runs end with LIFO `cleanup` + `report`.
- `release-prep` manages `RELEASE_TODO.md`, `state.json`, `rp.log`, and user-approved `release-artifacts/` under `<WORKSPACE>/docs/agentspace/release-prep/` (`-o`/`RP_OUTPUT_DIR` overridable) solely through `scripts/rp.py` (never overwrite by hand so manual `[x]` checks, notes, and custom items survive). Default `scan` writes only the TODO checklist and never imports `.release-prep/generators/`; generation runs only via `rp.py generate <id>` after explicit user confirmation.

## Commit & Pull Request Guidelines

History uses short imperative subjects. Prefer imperative, scoped messages, e.g. `sensitive-log-review: fix log-print false positive`. PRs should describe the change, list affected skills, note which suites you ran, link issues, and include sample CLI output or a screenshot for behavior changes. Keep `README.md` and `SKILL.md` in sync with script flags and exit codes.
