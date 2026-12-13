---
name: bug-debugger
description: 自动冒烟失败后的证据驱动故障排查与最小修复（路线图 M3）：专用于承接 smoke-tester 冒烟 FAIL 现场，由 scripts/bd.py 状态机与 12 项确定性门禁强制先实跑红灯复现、再写多候选根因证据链、按风险分级放行改码、最后实跑复现转绿与回归测试并锁死变更指纹，可选导出 function-bug-finder 避坑提案或 test-case-generator 回归用例草案。用于："冒烟失败排查"、"冒烟 FAIL 定位根因"、"导入冒烟报告排查并修复"、"修复冒烟失败的 bug"、"自动冒烟报错修复"。不要触发于：单元测试失败排查或补单测（单测场景不用本技能；补单测用 java-unit-test-generator / batch-unit-test-generator）、无症状的常规代码审查（用 diff-review / function-bug-finder）、整套冒烟执行（用 smoke-tester）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 故障排查与修复 skill（bug-debugger）

一句话：**`scripts/bd.py` 拍摄基线、实跑复现与回归命令并守 12 项防乱改门禁（未定根因不放行改码、无回归转绿与指纹一致不放行结单）；LLM 负责收敛复现、对比排查候选根因并实施最小修复。**

五步流转 = 登记现场（`init`）→ 实跑红灯复现（`repro`）→ 多候选根因证据链与分级放行（`rca --submit` / 必要时 `approve`）→ 最小修复（`fix`）→ 双轨回归转绿与指纹锁定（`verify`）→ 结单报告与可选知识回流（`finish` / `export`）。

引擎与产物目录（设一次，全程统一）：
- `BD="python3 <技能目录>/scripts/bd.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/bug-debugger"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$BD <子命令> --repo <目标仓库> -o "$OUT_DIR"`

## 产物目录硬约束（必读）

- **所有排障执行产物**（台账 `cases/<slug>.json`、`active`、`bd.log`、RCA 文档 `rca/<slug>.md`、脱敏证据 `evidence/<slug>/`、结单报告 `reports/<slug>.md`、回流草案 `exports/`）默认统一写入 `<WORKSPACE>/docs/agentspace/bug-debugger/`（支持 `BD_OUTPUT_DIR` 覆盖）。产物目录落在目标仓库内时，脚本不会把自己的产物算成代码变更。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `--repo <目标仓库>` 指定目标代码库，并在每次命令显式传 `-o "$OUT_DIR"`。
- 目标仓库内**仅允许**在进入 `fix` 阶段后修改已批准白名单中的文件（以及测试文件）；绝不手编 `<OUT_DIR>/cases/*.json`。

## 权威优先级

冲突时以高者为准：**`bd.py` 实际行为（退出码 / 门禁结果） > 本 SKILL.md > 自行判断**。门禁拦截不要绕过；发现文档与脚本行为不一致时，以脚本为准并向用户报告。

## 硬约束（全程有效）

1. **禁止未定位根因即修改生产源码（`premature-edit`）**：`init` 会拍摄目标仓库工作区基线（自动隔离排障前已有的脏改动，运行产物与构建输出不计入变更）；进入 `fix` 之前，除 `repro --repro-test <测试文件>` 显式登记的最小复现测试外，任何代码改动都会被拦截。`--repro-test` 只收测试文件：测试目录下的文件、带测试后缀的文件（`foo_test.py`、`foo.test.ts`、`FooTest.java`）或 `test_*.py`；`src/order_service.py` 这类生产代码会被拒收，测试目录外的 `test_*.py` 也不会被自动豁免（改动必须显式登记或进白名单）。排查期如加过临时调试探针，必须先还原回基线再 `rca --submit`。
   **非 git 目录**下降级为白名单哈希模式：只跟踪白名单、复现测试与测试文件，定位前改动的生产代码拦不住，也无法做全仓越界扫描——向用户说明这一限制。
   目录是 git 仓库但 git 用不了（容器 `safe.directory`、没装 git、`.git` 损坏）时 `init` 直接报错，须经用户确认 `init --allow-no-git --because "<原话>"` 才按非 git 目录继续；排障中途 git 状态读不了（如残留的 `.git/index.lock`）时，所有依赖变更集的命令一律中止，不会当成「没有改动」。进行中的任务 `init --reset` 会被未还原的改动拦住（重置会把它们洗成排障前就有的改动）。
2. **禁止口头宣称复现（`repro-missing`）**：默认由 `bd.py repro --cmd "<命令>"` 亲自实跑并断言红灯——命令须以非 0 退出码失败；给了 `--expect-error <正则>` 时以命中输出特征为准（退出码不限，用于命令本身返回 0 的故障），特征按原始输出匹配。确因环境/权限无法本地复现时，仅允许附静态证据并经用户确认 `--unreproducible --evidence <文件> --because "<用户原话>"` 降级放行。含凭据的复现命令与报错特征只落盘脱敏文本与指纹，`verify` 时须用 `--repro-cmd "<原命令>"` / `--expect-error "<原特征>"` 原样重传（指纹须一致）。登记过实跑红灯的任务不能再改成「无法复现」（`reopen --to rca` 后 `--unreproducible` 会被拒）。
3. **分级放行改码**：
   - 本地已实跑红灯 ∧ 最小修复白名单 ≤ 3 个文件 ∧ 未触及高危路径（构建/配置/DDL/公共核心目录）→ `rca --submit` 自动放行进入 `fix`；
   - 降级模式 / 修复超 3 文件 / 触及高危路径 / 传 `--require-approval` → 暂停于 `await_approval`，向用户汇报根因与风险后以 `bd.py approve --because "<用户原话>"` 放行（等待审批期间改动 RCA 白名单会被 `approve` 拦下，须重新 `rca --submit`）。`reopen --to fix` 只对已放行过修复的任务有效，不能拿它跳过审批。放行过修复后 `reopen --to rca` 再提交，白名单只增不减，不会丢掉 `scope --add` 批准过的扩围。
4. **禁止顺手重构越界改动（`scope-creep`）**：生产源码变更必须严格落在白名单内；确需增补文件须执行 `bd.py scope --add <path> --reason "<原因>"` 显式留痕（扩后超 3 文件或触高危路径同样须用户 `--because` 同意）。
5. **禁止跳过回归验证或验证后二次偷改（`verify-stale` / `debug-residue`）**：`bd.py verify` 亲自重跑**同一条**原复现命令断言转绿（`--repro-cmd` 只能原样重传、指纹须一致，换不成别的命令）并跑绿全部 `--regression-cmd`（`true`/`echo` 这类不执行检查的命令，以及 `|| true`、`; echo ok`、`| tee` 这类会吞掉退出码的命令，都会被拒收；没给 `--timeout` 时原复现命令沿用 `repro` 当时的超时；降级模式强制要求**新增或修改**回归测试文件且跑绿，删旧测试不算），清扫残留调试探针（`[DEBUG-`、`breakpoint()` 等），锁死变更指纹；验绿后若再次改码，必须重跑 `bd.py verify` 后才能 `finish`。
6. **排查文案禁止使用留余地的推诿词**：写 RCA 候选排查与导出提案时，直接列出可证伪的候选根因与预期表现（“若成立则…”），不要用含糊措辞；脚本 `banned-word` 门禁会拦截。

## 阶段 0 — 恢复检查（每次会话首先执行）

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/bug-debugger"
$BD status --repo <repo> -o "$OUT_DIR" [--case <slug>]
```

- 有台账 → 按末行 `next_step:` 续跑。
- 无台账（exit 2）→ 进入阶段 1。

## 阶段 1 — 登记现场与基线（init）

- **主路径：承接 `smoke-tester` 冒烟 FAIL 现场**：
  ```bash
  $BD init --case <slug> --from-smoke <WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id> [--smoke-tc TC-002] --repo <repo> -o "$OUT_DIR"
  ```
  脚本自动提取失败用例的判定原因、入口、代码溯源、接口响应、Console/Page Errors 与截图（`screenshots/<tc_id>.png`），落盘至 `evidence/<slug>/smoke-import.json` 并预填 `rca/<slug>.md`。
- **手工登记冒烟失败现象（无 `smoke-tester` 运行目录时）**：
  ```bash
  $BD init --case <slug> --symptom "<现象一句话>" [--evidence <日志或堆栈文件>] --repo <repo> -o "$OUT_DIR"
  ```

## 阶段 2 — 实跑红灯复现（repro）

- **默认（实跑红灯）**：优先构造秒级、确定性的最小复现命令或单测，由脚本亲自运行并落盘脱敏证据：
  ```bash
  $BD repro --case <slug> --cmd "<最小复现命令>" [--expect-error "<正则>"] [--repro-test <测试文件路径>] --repo <repo> -o "$OUT_DIR"
  ```
  复现不干净时可在 `rca` 阶段反复重跑 `repro`：历次红灯日志都留在证据清单里，RCA 脚手架的「复现证据」会跟着指向最新一份。
- **红灯后先最小化（Minimise）**：首次跑红后，逐项删减无关输入、前置步骤、配置与数据并重跑 `repro`，直到**去掉任一剩余条件都会转绿**。最小化后的现场直接缩小排查范围，也能原样沉淀为干净的回归用例。
- **性能/慢查询故障分支**：冒烟失败属于超时或明显变慢时，不靠盲目堆日志；先建立可重复的耗时基线（执行计划 `EXPLAIN`、接口/函数计时脚本或剖析采样），再逐段二分定位热点。
- **人机协作（HITL）证据采集**：若现场受图形验证码、人工扫码或强交互页面阻断而无法无人值守复现，复制 `references/hitl-loop.template.sh` 到 `"$OUT_DIR/evidence/<slug>/"` 定制交互采集步骤，请用户在自己终端执行并落盘结构化日志，再将该日志作为下面的 `--unreproducible --evidence <文件>` 证据入账（绝不把交互脚本传给 `bd.py repro --cmd`，否则 `verify` 无人值守重跑无 TTY 会造成假绿灯；受控降级仍强制要求在 `verify` 补齐可自动跑绿的回归测试）。
- **受控降级（仅限确无法本地复现）**：向用户说明已尝试的方式与阻断原因，获用户明确同意后执行：
  ```bash
  $BD repro --case <slug> --unreproducible --evidence <日志或堆栈文件> --because "<用户原话>" --repo <repo> -o "$OUT_DIR"
  ```

## 阶段 3 — 根因排查与证据链提交（rca → 可选 approve）

结合探测到的知识库（`.codegraph/` / `.repowise/` / `knowledge/cards/`）与源码，填写 `"$OUT_DIR/rca/<slug>.md"` 四个必备章节：
1. `## 故障现象与复现证据`（必须引用已落盘的证据文件名；章节为空同样不放行）
2. `## 候选根因排查`（至少 2 条对比候选，每条写明“若成立则…”证伪/证实预期；**排查结论以判定词开头**——`证实：` / `确认：` 或 `排除：` / `否定：` / `不成立`——至少一行证实，不留待排查/TBD；否定词打头、或跟在证实动词后面的「确认排除」「证实不成立」都算排除）
3. `## 确认根因`（`- 源码定位:` 写目标仓库内真实存在的 `path:line`，可多条；行号在提交时校验。另写因果链）
4. `## 最小修复方案`（`- 允许修改文件:` 逐个列出**具体文件**路径，不支持目录或通配符；再写修复思路与回归验证计划）

若排查过程中加过临时带标签日志（`[DEBUG-xxxx]`），先清理还原回基线，再提交门禁：

```bash
$BD rca --submit --case <slug> [--require-approval] --repo <repo> -o "$OUT_DIR"
```

- 低风险自动切入 `fix`；
- 命中高风险暂停 `await_approval` 时，把根因、影响文件与风险理由呈现给用户，获批准后执行：
  ```bash
  $BD approve --case <slug> --because "<用户批准原话>" --repo <repo> -o "$OUT_DIR"
  ```

## 阶段 4 — 最小修复与双轨验证（fix → verify）

- 仅修改已锁定的白名单文件（以及必要的回归测试文件）；确需扩充生产文件白名单时执行（只收具体文件，目录会被拒收）：
  ```bash
  $BD scope --case <slug> --add <path> --reason "<扩围原因>" [--because "<用户原话>"] --repo <repo> -o "$OUT_DIR"
  ```
- 完成修复并清理全部临时探针后，由脚本实跑原复现转绿与关联回归测试：
  ```bash
  $BD verify --case <slug> --regression-cmd "<单测/构建命令>" [--repro-cmd "<原复现命令>"] --repo <repo> -o "$OUT_DIR"
  ```
  `--repro-cmd` 只用于原复现命令含敏感信息（台账只存指纹）时原样重传，报错特征含敏感信息时同理用 `--expect-error` 重传。验证命令跑完后脚本会再审计一次工作区（命令自己写出的文件同样要过白名单）。
- 源自 `--from-smoke` 的排障，若已部署修复版本并重跑冒烟，可**追加**活环境验绿证据（不顶替脚本实跑）：
  ```bash
  $BD verify --case <slug> --regression-cmd "<回归命令>" --manual-verify --evidence <新的 runs/<run_id>> --because "<说明>" --repo <repo> -o "$OUT_DIR"
  ```
  证据须是重跑后的 smoke-tester 运行目录或 `state.json`，且同一用例结论为 `PASS`，否则拦截。

## 阶段 5 — 结单报告与可选知识回流（finish / export）

```bash
$BD finish --case <slug> [--export pitfall|test-case|all] --repo <repo> -o "$OUT_DIR"
```

- 结单产出 `"$OUT_DIR/reports/<slug>.md"`。
- RCA 提交通过后才允许导出；草案仅落盘到 `"$OUT_DIR/exports/"`（不自动改动下游目录），供用户审阅：
  - `<slug>-pitfall.json`：对齐 `function-bug-finder` `tech-pitfalls.json` 规范，润色后可用 `$BD export --validate <file> --repo <repo> -o "$OUT_DIR"` 复检；
  - `<slug>-tc.md`：对齐 `test-case-generator` 用例格式的回归用例块（预留编号 `TC-901`，并入目标用例集时顺延编号并同步追溯矩阵）。
- 已结单后若需继续调整，先执行 `$BD reopen --case <slug> --reason "<原因>" [--to rca|fix] --repo <repo> -o "$OUT_DIR"`。`--to rca` 重新定位时，已放行过的白名单修复不必回退（白名单外的改动仍会拦）；`--to fix` 只对已放行过修复的任务有效。

## 命令速查与退出码

| 命令 | 作用 |
|---|---|
| `bd.py status` | 查看台账状态与中断恢复 `next_step` |
| `bd.py init` | 登记故障现场（`--symptom` / `--from-smoke`）、拍基线、建 RCA 脚手架（非 git 目录自动降级，见硬约束 1） |
| `bd.py repro` | 实跑复现命令断言红灯（`--cmd`）或受控降级（`--unreproducible`） |
| `bd.py rca --submit` | 校验 RCA 证据链与防乱改门禁，分级放行或暂停审批 |
| `bd.py approve` | 批准高风险方案放行进入 `fix` |
| `bd.py scope --add` | 修复期显式扩充白名单并留痕 |
| `bd.py verify` | 审计 diff/白名单/探针残留，实跑复现转绿 + 回归测试，锁定变更指纹 |
| `bd.py check [--strict]` | 只读执行全部适用门禁（进入 fix 后不带 `--strict` 也照常审越界与漂移） |
| `bd.py finish` | 终态门禁 + 指纹防漂移校验，输出报告与可选回流草案 |
| `bd.py export` | 独立导出回流草案（`--kind`）或校验避坑提案（`--validate`） |
| `bd.py reopen` | 重开任务（回退 `rca` 或 `fix`），清空验证指纹；`--to fix` 须已放行过修复 |

退出码：`0` = 终态完成或验证全过；`1` = 正常流转信号（进行中 / 门禁拦截 / 等待审批）；`2` = 输入/协议/IO 错误。
