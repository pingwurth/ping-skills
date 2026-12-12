# M3 故障排查与修复技能（`bug-debugger`）设计文档

状态: Implemented（2026-12-12 拍板并完成本体实现与 pytest 验证；待真实项目样本试跑 + max 审查回修）  
对应路线图：`docs/ping-skills-rollout-roadmap.html` 里程碑 **M3（故障排查与修复 · Debug / RCA）**

---

## 1. 定位与边界

### 解决的问题
仓库已覆盖需求拆解、设计、骨架、实现、单测、`test-case-generator` 与 `smoke-tester`，但缺少接住“单测失败 / `smoke-tester` FAIL / 运行异常报错现场”并形成**证据驱动最小修复与回归闭环**的独立技能。

本技能（`bug-debugger`，CLI：`scripts/bd.py`）仿 `tc.py` / `sm.py` / `rq.py` 轻协议风格、纯 Python 标准库实现，用脚本状态机和确定性门禁锁死两类高频失控：
1. **未定位根因即瞎改代码**：通过 `init` 工作区基线快照与 `rca` 前增量比对，硬拦截定因前的生产源码改动；
2. **口头宣称修好或跳过回归**：由脚本亲自执行复现与回归命令并落盘脱敏证据，结单时校验证明指纹未漂移。

### 与相邻技能的分工边界
- 不做无症状的静态代码审查（用 `diff-review` / `function-bug-finder`）；
- 不大面积补齐覆盖率单测（用 `java-unit-test-generator` / `batch-unit-test-generator`）；
- 不替代 `smoke-tester` 执行整套冒烟（本技能只消费其 FAIL 现场并完成本地修复与回归闭环，必要时引导重跑）。

### 已拍板的产品口径（2026-12-12）
1. **目录与 CLI 命名**：`bug-debugger/` + `scripts/bd.py`，执行产物默认落 `<WORKSPACE>/docs/agentspace/bug-debugger/`（优先级：`-o/--output-dir` > `BD_OUTPUT_DIR` > `Path.cwd()/docs/agentspace/bug-debugger`）。
2. **改码放行策略（分级放行）**：
   - **自动放行进入 `fix`**：本地已实跑红灯复现 **且** 最小修复白名单 ≤ 3 个文件 **且** 未触及高危路径；
   - **暂停人工审批（`await_approval`）**：命中以下任一条件时暂停，需用户确认后 `bd.py approve --because "<用户原话>"` 放行进入 `fix`：
     1. 走了 `--unreproducible` 受控降级（无本地红灯）；
     2. 最小修复范围 > 3 个文件；
     3. 触及高危路径（构建/依赖、配置与环境、DDL/数据库迁移、跨模块公共核心目录）；
     4. 用户显式传了 `--require-approval`。
3. **复现门禁口径（默认实跑红灯 + 受控降级）**：
   - 默认强制由 `bd.py repro --cmd "<命令>"` 亲自实跑确认红灯：命令须以非 0 退出码失败；给了 `--expect-error <regex>` 时以命中输出特征为准（退出码不限，用于命令本身返回 0 的故障）。含凭据的命令与特征只落盘脱敏文本与指纹；
   - 仅当确因环境/权限无法本地复现时，允许附静态现场证据（日志/堆栈/smoke 证据文件）+ 用户确认 `--unreproducible --because "<原话>"` 降级放行，但 `verify` 阶段**强制要求** diff 中包含新增/修改的回归测试文件并至少跑绿一条 `--regression-cmd`。

---

## 2. 目录结构与产物布局

### 技能源码目录（待建）
```text
bug-debugger/
├── SKILL.md                      # 触发说明、产物目录硬约束、五步工作流、命令速查与红线
├── scripts/
│   ├── bd.py                     # 薄入口（转发至 bd.cli.main）
│   └── bd/
│       ├── __init__.py           # SKILL_NAME = "bug-debugger", STATE_VERSION = 1
│       ├── common.py             # 原子写、跨平台文件锁、日志、next_step、围栏解析、脱敏、命令执行
│       ├── git_guard.py          # 工作区基线快照、相对基线增量 diff、变更指纹、调试残留扫描、高危/测试路径判定
│       ├── ledger.py             # 按 case 隔离的台账、active 指针、知识库探测、smoke-tester FAIL 现场导入
│       ├── rca.py                # rca/<slug>.md 脚手架渲染与确定性解析（候选/定位/修复白名单）
│       ├── gates.py              # 12 项确定性门禁（check / rca / verify / finish 共用）
│       ├── export.py             # 结单报告渲染 + function-bug-finder 避坑提案 JSON + test-case-generator 回归用例草案
│       └── cli.py                # argparse 与 10 个轻协议子命令（退出码 0/1/2）
└── tests/
    ├── conftest.py
    ├── test_git_guard.py
    ├── test_gates_and_rca.py
    ├── test_e2e_cli.py
    └── test_contract.py
```

### 运行产物目录（默认 `<WORKSPACE>/docs/agentspace/bug-debugger/`）
```text
<OUT_DIR>/
├── active                        # 当前活跃排障 slug
├── bd.log                        # 详细执行日志（追加写）
├── cases/<slug>.json             # 脚本独占台账（禁止手编）
├── rca/<slug>.md                 # 证据链与 RCA 文档（脚本生成脚手架 + LLM 填写）
├── evidence/<slug>/              # 脚本实跑落盘的脱敏日志与导入的 smoke 现场 JSON
├── reports/<slug>.md             # finish 产出的《故障排查与修复报告》
└── exports/                      # 可选下游回流草案（绝不静默写入下游仓库/全局目录）
    ├── <slug>-pitfall.json       # 对齐 function-bug-finder tech-pitfalls.json 契约
    └── <slug>-tc.md              # 对齐 test-case-generator case-format.md 契约
```

---

## 3. 五步状态机与轻协议 CLI

### 状态流转
```text
init ─▶ repro ─▶ rca ─┬─(低风险：本地红灯 ∧ ≤3 文件 ∧ 无高危路径)─▶ fix ─▶ verify ─▶ done (finish)
                      └─(高风险：降级 ∨ >3 文件 ∨ 含高危路径 ∨ --require-approval)─▶ await_approval ─(approve)─▶ fix
                                                                                              ▲
                                                                reopen (--to rca|fix) ────────┘
```

### 退出码与输出协议（对齐 `tc.py` / `sm.py` / `rq.py`）
- `0`：终态完成或门禁全通过；
- `1`：正常流转信号（未到终态 / 门禁拦截 / 等待审批）；
- `2`：输入/参数/台账损坏/路径越界/IO 错误；
- 每条命令 stdout = 简洁人类可读摘要 + 末行唯一一条 `next_step: <下一步指令>`；全量执行过程写 `bd.log`。
- `SKILL.md` 硬约束：禁止调脚本前 `cd` 进入目标仓库，始终 `--repo <目标仓库> -o "$OUT_DIR"`。

### 10 个子命令契约（均支持全局 `--repo`、`-o/--output-dir`、`--log`、`--case`）

| 命令 | 参数与职责 |
|---|---|
| `bd.py status` | 展示当前阶段、复现证据、白名单与中断恢复 `next_step`（0=done，1=进行中，2=无台账） |
| `bd.py init` | `--case <slug>` + (`--symptom "..."` 或 `--from-smoke <run_dir\|state.json> [--smoke-tc <TC-ID>]`) + `[--evidence <file>...] [--reset]`。拍摄仓库基线快照、探测知识库（`.codegraph/` / `.repowise/` / `knowledge/cards/index.md` / `openwiki/`）、落盘 `rca/<slug>.md` 脚手架。已 `done` 的 case 禁止直接 `--reset`，须先 `reopen`。 |
| `bd.py repro` | 正常：`--cmd "<shell>" [--expect-error <regex>] [--repro-test <path>...] [--timeout 120]`。脚本在 `--repo` 下实跑命令，脱敏保存 stdout/stderr 到 `evidence/<slug>/` 并断言红灯（非 0 退出码；给了 `--expect-error` 时以命中特征为准）；未复现返回 exit 1 拦截。`--repro-test` 只收测试文件（测试目录下的文件、带测试后缀的文件或 `test_*.py`）；测试目录外的 `test_*.py` 仅显式登记时才豁免，不会被自动当成测试。<br>降级：`--unreproducible --evidence <file>... --because "<用户原话>"`，核验静态证据文件存在后登记降级模式，推进至 `rca`。 |
| `bd.py rca` | `--submit [--require-approval]`。运行 RCA 与防乱改门禁：校验 `repro` 已完成、相对基线无未豁免的生产源码改动（`premature-edit`）、`rca/<slug>.md` 章节/候选/源码定位/修复白名单全部合规。通过后按分级规则直接切 `fix` 或切 `await_approval`。 |
| `bd.py approve` | `--because "<用户原话>"`。批准处于 `await_approval` 的高风险 RCA 方案，冻结修复白名单并进入 `fix`。 |
| `bd.py scope` | `--add <path>... --reason "<原因>" [--because "<用户原话>"]`。修复期确需增补生产文件白名单时的显式留痕通道；若扩完总数 > 3 或新增高危路径，强制要求 `--because`（用户确认）。 |
| `bd.py verify` | `[--regression-cmd "<shell>"...] [--repro-cmd "<原命令>"] [--expect-error "<原特征>"] [--manual-verify --evidence <smoke run_dir> --because "<说明>"] [--timeout N]`。校验 diff 非空、生产变更全在白名单内、无调试探针残留；降级模式强制存在**新增/修改**的测试文件且至少一条 `--regression-cmd` 转绿（`true`/`echo` 这类空命令，以及 `|| true`、`; echo ok`、`| tee` 这类会吞掉退出码的命令一律拒收）；正常模式由脚本重跑**同一条**原红灯命令断言转绿（没给 `--timeout` 时沿用 `repro` 当时的超时；`--repro-cmd` / `--expect-error` 只能原样重传且指纹须一致）。`--manual-verify` 只是补充证据：仅限 `--from-smoke` 导入的用例，证据须是重跑后的 smoke 运行目录且同一用例为 PASS，不顶替脚本实跑。命令跑完再审计一次工作区。全绿后记录变更指纹并切 `verified`。 |
| `bd.py check` | `[--strict]`。只读跑当前阶段全部适用门禁并打印明细，不修改台账。 |
| `bd.py finish` | `[--export pitfall\|test-case\|all]`。校验终态全部门禁且 `verified_diff_sha256` 未漂移，渲染 `reports/<slug>.md`，按需产出下游回流草案并自校验，台账切 `done`。 |
| `bd.py export` | `--kind pitfall\|test-case\|all` 或 `--validate <pitfall.json>`。独立产出或校验回流草案（供 LLM 补完细节后二次验真）。 |
| `bd.py reopen` | `--reason "<原因>" [--to rca|fix]`。重开已结单或需修正根因的 case，清空原确认/验证指纹；`--to fix` 只对已放行过修复（`fix_released_at`）的任务有效，不能用它跳过 `approve`。 |

---

## 4. 核心模块技术细节

### 4.1 `common.py`（复用 `req-planner/scripts/rq/common.py` 成熟模式）
- 沿用 `EXIT_OK=0 / EXIT_FLOW=1 / EXIT_ERR=2`、`BdError`、`atomic_write_text`（同目录临时文件 + `fsync` + `os.replace`）、跨平台 `ledger_lock`（`fcntl.flock` / `msvcrt.locking`）、`setup_logging`、`parse_fences`、`sha256_text`、`validate_slug`、`next_step`。
- `redact_secrets(text)`：落盘命令日志前自动屏蔽 `Bearer <tok>`、`Authorization: ...`、`password/token/secret/api_key` 赋值及 URL `user:pass@` 为 `<REDACTED>`。
- `run_shell_cmd(cmd, cwd, timeout)`：统一执行 shell 命令、捕获 stdout/stderr/exit_code/耗时、超时明确返回超时状态、stdout 仅输出尾部精炼摘要（如末尾 30 行），完整日志落盘 `evidence/<slug>/`。

### 4.2 `git_guard.py`（基线快照与脏工作区隔离）
1. **基线快照 `capture_baseline(repo)`**：
   - 检测 git 仓（`git rev-parse --is-inside-work-tree`）；
   - 记录 `head` 与 `git status --porcelain -z -uall` 中每一个已有修改/未跟踪文件的 `sha256`（已删除记 `None`），以及已有脏文件在基线时刻的行指纹（供残留扫描排除排障前原有行）。
   - **解决痛点**：开发刚改完代码未 commit 就触发单测/冒烟失败时，排障开始前已有的脏改动不会被误报为 `premature-edit` 或 `scope-creep`。
   - 非 git 目录降级：只对白名单、复现测试与测试文件做比对（测试文件按 size+mtime 快照，用于发现修复期新写的回归单测）；定位前改动的生产代码拦不住、也无法做全仓越界扫描——已在 SKILL.md 与结单报告中注明。排障产物目录（OUT_DIR）落在仓库内时不算代码变更；运行产物（`__pycache__`、`target/`、`build/` 等）只在未被 git 跟踪时才忽略。
2. **增量变更 `diff_since_baseline(repo, baseline)`**：
   - 仅返回相对基线内容真正发生变化、新增或删除的文件集合 `{added, modified, deleted}`。
3. **变更指纹 `compute_changes_fingerprint(repo, baseline)`**：
   - 对本次排障全部变更文件按路径排序拼接 `rel + ":" + sha256(content)` 求 SHA-256，供 `finish` 校验 `verify-stale`。
4. **路径判定**：
   - `is_test_file(rel)`：`tests/`、`test/`、`src/test/`、`__tests__/` 或文件名匹配 `test_*`、`*_test.*`、`*Test.*`、`*Tests.*`、`*.spec.*`、`*.test.*`。
   - `is_high_risk_path(rel)`：构建/依赖（`pom.xml`, `build.gradle*`, `package.json`, `pyproject.toml`, `requirements*.txt`）、配置/环境（`application*.yml/yaml/properties`, `*.env*`, `config.*`, `Dockerfile`, `docker-compose*`）、数据库迁移（`*.sql`, `migrations/`, `db/migration/`）、公共核心路径（`/common/`, `/core/`, `/shared/`, `/framework/`）。
5. **调试探针残留扫描 `scan_debug_residue(repo, baseline, changed_files)`**：
   - 仅扫描本次变更文件的新增行，拦截 `[DEBUG-`、`pdb.set_trace`、`ipdb.set_trace`、`breakpoint()`、`debugger;`、`System.out.println("[DEBUG`、`console.log("[DEBUG`。

### 4.3 `ledger.py` 与 `smoke-tester` 现场导入
- 对接 `smoke-tester/scripts/sm/cli.py` 与 `report.py` 的真实 `state.json` 字段：
  - `init --from-smoke <path>` 支持传入 `runs/<run_id>` 目录或 `state.json` 文件；
  - 读取 `cases` 列表中 `status == "FAIL"` 的条目（支持 `--smoke-tc <TC-ID>` 精确指定；多条 FAIL 且未指定时列出清单返回 exit 1 提示指定）；
  - 读取对应 `evidence_file`（同时兼容相对 `repo` 路径与绝对路径），提取 `tc_id`、`title`、`verdict_reason`、`entry`、`exec_mode`、`source`（原用例代码溯源）、`response`、`console_errors`、`page_errors`、`screenshot`，写入 `evidence/<slug>/smoke-import.json` 并预填 `rca/<slug>.md`。

### 4.4 `rca.py` 文档结构与 12 项确定性门禁（`gates.py`）

`rca/<slug>.md` 最小必备骨架：
```markdown
# <slug> 故障排查与根因分析

## 故障现象与复现证据
- 现象描述: ...
- 复现证据: `evidence/<slug>/<文件名>`

## 候选根因排查
| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |
|---|---|---|---|
| C1 | ... | 若成立则... | 排除：... |
| C2 | ... | 若成立则... | 证实：... |

## 确认根因
- 源码定位: `src/foo/bar.py:42`
- 因果链: ...

## 最小修复方案
- 允许修改文件: `src/foo/bar.py`
- 修复思路: ...
- 回归验证计划: ...
```

12 项确定性门禁码：

| 门禁码 | 级别 | 触发阶段 | 检查内容 |
|---|---|---|---|
| `fence-unclosed` | FAIL | rca / check / finish | RCA 文档存在未闭合代码围栏 |
| `repro-missing` | FAIL | rca / check / finish | 未完成红灯复现也未登记受控 `--unreproducible` |
| `premature-edit` | FAIL | rca / check | 进入 `fix` 前修改了非 `--repro-test` 豁免的生产源码 |
| `rca-sections` | FAIL | rca / check / finish | 缺少 4 个必备章节，或现象章节为空/未引用已落盘的证据文件 |
| `rca-candidates` | FAIL | rca / check / finish | 候选根因表少于 2 行、结论为空/含未决词（待定/待排查/TODO/TBD）、结论不以判定词开头（证实/确认 或 排除/否定/不成立；「确认排除」「证实不成立」算排除），或没有任何一行证实 |
| `rca-location` | FAIL | rca / check / finish | 「源码定位」字段未给出 `path:line`，或路径不在仓库内；文件存在与行号范围只在提交 RCA（`rca --submit` / `approve`）时校验，修复后不拿修复后的行数重判 |
| `rca-scope` | FAIL | rca / check / finish | 允许修改文件为空、不在仓库内或路径越界 |
| `scope-creep` | FAIL | verify / finish | 实际改动的生产文件超出 `allowed_files` 白名单 |
| `no-fix-diff` | FAIL | verify / finish | 相对基线无任何实质代码变更 |
| `debug-residue` | FAIL | verify / finish | diff 新增行残留调试探针标记 |
| `verify-stale` | FAIL | finish / check | 未执行 `verify`，或 `verify` 后代码变更指纹漂移，或降级模式缺少测试文件增量；进入 fix 后不带 `--strict` 的 `check` 也照常审 |
| `banned-word` | FAIL | rca / export / check | RCA 文档或导出避坑提案含提示词禁用词（与 `function-bug-finder/scripts/fbf/config.py` `BANNED_PROMPT_WORDS` 对齐） |

### 4.5 `export.py` 下游知识回流格式
1. **避坑提案 `exports/<slug>-pitfall.json`**：
   - 严格对齐 `function-bug-finder/scripts/fbf/knowledge.py::validate_entry("pitfalls", ...)`：
     - 外层：`{"version": 1, "pitfalls": [...]}`
     - 条目字段：`id`（`^[a-z0-9][a-z0-9-]{1,48}$`）、`title`（≤120）、`pitfall`（≤2000）、`check`（3–6 条非空字符串）、`category`（11 个合法枚举：`logic`/`boundary`/`data`/`time`/`concurrency`/`transaction`/`error-resource`/`io`/`security`/`performance`/`contract`）、`source`（≤600）、`tech`（非空数组）。
   - 内置同口径校验（含禁用词扫描），通过 `bd.py export --validate <file>` 验真；由用户确认后再手动或按需并入 `function-bug-finder`。
2. **回归测试案例 `exports/<slug>-tc.md`**：
   - 贴合 `test-case-generator/references/case-format.md` 格式，生成 `### TC-901: <标题>` 回归用例块（test-case-generator 只认数字编号；并入目标用例集时顺延编号），源自冒烟失败的排障沿用原入口与 `smoke-http` 规约；

---

## 5. 仓库集成同步清单（实现阶段执行）

1. `install.sh`：`INSTALLABLE_SKILLS` allowlist 追加 `"bug-debugger"`；
2. `CLAUDE.md`：技能表、产物目录约定句与架构说明补充 `bug-debugger`；
3. `AGENTS.md`：同步技能表与路由说明；
4. `README.md`：技能总览表补充 `bug-debugger`；
5. `TODO.md`：质量关卡补充 `bug-debugger` 条目。

---

## 6. 验证与验收计划（对应路线图 b3-1 / b3-2 / b3-3）

1. **pytest 自动化套件**（`cd bug-debugger && python3 -m pytest tests/`）：
   - `test_git_guard.py`：带初始脏工作区的基线快照、`premature-edit` 拦截、`--repro-test` 豁免测试且拒收生产文件、`scope-creep`、`debug-residue`、`verify-stale`。
   - `test_gates_and_rca.py`：12 项门禁正/反例（行号越界、候选 <2、高危路径、`≤3` vs `>3` 分级放行、禁用词拦截）。
   - `test_e2e_cli.py`：3 个完整端到端真实模拟现场：
     1. 单测失败现场（failing pytest → `repro` 真红 → `rca` 自动放行 → 最小修复 → `verify` 真绿 → `finish --export all`，且直接调用 `function-bug-finder/scripts/fbf/knowledge.py::validate_file("pitfalls", ...)` 断言 0 错误）；
     2. `smoke-tester` FAIL 现场（构造真实 `sm` `state.json` + `evidence/TC-002.json` → `init --from-smoke` → `--repro-test` → 高危路径触发 `await_approval` → `approve` → 修复 → `verify` → `finish`）；
     3. 受控降级现场（`--unreproducible --because` → 强制 `await_approval` → 未补单测被 `verify` 拦截 → 补单测转绿 → 事后改码触发 `verify-stale` → 重跑 `verify` → `finish`）。
   - `test_contract.py`：`SKILL.md` 覆盖全部 `bd.py` 子命令、frontmatter 完整、`bug-debugger/` 全目录静态扫描零禁用词。
2. **安装演练**：`./install.sh claude bug-debugger <tmp>` 与 `opencode` 演练零报错。
3. **实仓验收与审查（Day 4–5）**：拿 ≥3 个真实失败现场（含 `smoke-tester` FAIL）端到端跑通，并在征得用户同意后执行 `/code-review max` 回修。
