---
name: code-implementer
description: 把已确认的详细设计文档、需规文档与代码骨架（todos.md）落成完整业务实现代码。流程：规范条例审查与原子义务账本拆解 → 拆细与基础设施复用计划（人审批准）→ 按批注入详设/需规切片编写与最小编译闭环 → 独立子代理两轮正交复核（Round 1 代码 vs 详设一致性，Round 2 代码 vs 需规全覆盖，含硬探针与盘面源码 quote 验真）→ 多轮规范/编译/架构/既有测试回归自动纠正（零复制复用 sk.py --profile impl）→ 精修后增量复核收工。典型触发："实现详细逻辑"、"把骨架实现完"、"按设计文档写实现代码"、"填 TODO 实现"、"实现这个特性"。不要触发于：写需求分析与设计文档（用 design-doc-writer）、搭代码骨架（用 code-skeleton-generator）、生成单元测试（用 java-unit-test-generator / batch-unit-test-generator）、代码评审（用 diff-review）。
tools: Read, Write, Edit, Glob, Grep, Bash, Agent
---

# 详细逻辑实现 skill（code-implementer）

一句话：**LLM 负责按详设/需规写代码、拆细、补关键注释、查基础设施复用；`scripts/im.py` 管规范审查、D/R 义务账本、硬探针、双轮独立复核盘面验真与 5 道门禁自动纠偏；用户只在计划拍板与文档冲突仲裁时介入。**

核心顺序不可颠倒：**先写完能编 → 先做两轮独立业务复核（Round 1 详设一致性 → Round 2 需规全覆盖）→ 再做规范/架构多轮精修（若精修改码自动补跑增量复核）→ 收工交付**。

引擎与产物目录（设一次，全技能统一）：
- `IM="python3 <技能目录>/scripts/im.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/code-implementer"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$IM <子命令> --repo <目标仓库> -o "$OUT_DIR"`。

## 产物目录硬约束（必读）

- **所有技能执行产物与中间文件**（台账、`active`、`rules-brief-<slug>.md`、`reuse-plan.json`、`prompts/<slug>/`、`review-r*-result.json`、`im.log` 等）**必须**写入 `<WORKSPACE>/docs/agentspace/code-implementer/`（即 `"$OUT_DIR"`）。
- **禁止**在运行脚本前 `cd` 进入目标仓库；始终通过 `--repo <目标仓库>` 指定扫描/实现目标，并在每次命令显式传 `-o "$OUT_DIR"`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/code-implementer`，也支持 `IM_OUTPUT_DIR` 覆盖）。
- 汇报或收工前核对脚本输出的 `产物目录：` 必须等于 `<WORKSPACE>/docs/agentspace/code-implementer`；若不一致须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。

## 权威优先级

冲突时以高者为准：**im.py 实际行为（退出码 / 验真与门禁结果） > `references/` > 本 SKILL.md > 自行判断**。脚本拒收的复核结果与未通过的门禁绝不绕过。

## 产物文件

| 路径 | 由谁产生 | 说明 |
|---|---|---|
| `<WORKSPACE>/docs/agentspace/code-implementer/features/<slug>.json` | im.py | 特性实现台账（义务账本、批次进度、契约快照、复核结论与指纹），**禁止手编** |
| `<WORKSPACE>/docs/agentspace/code-implementer/active` | im.py | 当前活跃特性指针 |
| `<WORKSPACE>/docs/agentspace/code-implementer/rules-brief-<slug>.md` | im.py | 冻结的本次规范条例清单（目标库既有规范优先于基线） |
| `<WORKSPACE>/docs/agentspace/code-implementer/reuse-plan.json` | LLM | 拆细与基础设施复用计划（交 `im.py plan --batch` 校验） |
| `<WORKSPACE>/docs/agentspace/code-implementer/prompts/<slug>/` | im.py / LLM | 编写批次上下文切片 `batch-*-brief.md` 与独立复核 prompt / 结果 JSON（`review-r*-result.json`） |
| `<WORKSPACE>/docs/agentspace/code-implementer/im.log` | im.py | 运行日志 |
| 计划与 `amend` 白名单内的源码文件（`<repo>` 下） | LLM | 业务实现代码本体 |

## 硬约束（全程有效，逐条编号）

1. **绝不靠 `todos.md` 盲写**：`todos.md` 只是定位索引，真实依据是**详设文档 + 需规文档**；每批编写必须先读 `im.py next` 生成的 `batch-<id>-brief.md`（含详设与需规原文切片）。
2. **两轮复核必须在规范检查前完成，且不可跳过、不可颠倒**：先完成 Round 1（代码 vs 详设一致性），再完成 Round 2（代码 vs 需规全覆盖，不看详设独立倒查），全清零后才解锁 `check --stage full`。
3. **复核必须派独立新鲜上下文审查员（`impl-reviewer`）并经盘面验真**：按每批 ≤ 12 条义务项由只读子代理审查并提交带真实源码 `quote` 的 JSON；脚本读盘核验每条 `quote`，空口 `MATCH` 或无视 `[PROBE_MISS]` 会整批拒收。
4. **文档与现实冲突绝不擅自选边**：复核发现 `DOC_CONFLICT` 自动进偏差仲裁表标 `待仲裁`，必须由用户拍板后执行 `im.py resolve` 放行。
5. **复用优先、克制抽象**：确定性高的小方法/工具类/业务无关逻辑（日期/字符串/集合/拷贝/校验/加解密/脱敏/缓存/锁/HTTP 封装）先查 `knowledge/infra.md`（无 wiki 时 `im.py` 自动降级扫描）；计划声明了 `reuse` 的符号必须真实引用；确认无现成则直接写成私有小方法，不为单次调用硬造通用框架。
6. **只写白名单文件、绝不改构建配置、绝不代写新单测**：计划外文件、`pom.xml`/`package.json` 一律禁止修改；如确需新增辅助文件或调整公共契约签名，必须走 `im.py amend` 留痕。新单测留给 `batch-unit-test-generator` / `java-unit-test-generator`。
7. **禁止门禁作弊**：严禁新增 `@SuppressWarnings`、`CHECKSTYLE:OFF`、`eslint-disable`、`@ts-ignore`、`@ts-expect-error` 或空 `catch` 块来骗过检查。
8. **台账只经 `im.py` 子命令修改**，编码规矩/编译/架构关卡通过 `im.py` 零复制桥接同级 `code-skeleton-generator/scripts/sk.py` 执行。

## 阶段 0 — 恢复检查（每次会话首先执行）

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/code-implementer"
$IM status --repo <repo> -o "$OUT_DIR" [--feature <slug>]
```

有台账按输出末行 `next_step` 断点续跑；无台账（exit 2）从阶段 1 开始。

## 阶段 1 — 登记输入、审查规则与拆义务账本（`init`）

```bash
# 主路径：无缝衔接 code-skeleton-generator（自动读取 state.json + todos.md + 同目录 requirements-analysis.md）
$IM init --from-skeleton --repo <repo> -o "$OUT_DIR" [--feature <slug>] [--spec <需规.md>]

# 独立直入（未走骨架技能的迭代）
$IM init --feature <slug> --design <详设.md> --spec <需规.md> --files <f1 f2 ...> --repo <repo> -o "$OUT_DIR"
```

- 详设/需规若为 `Draft` 会被拦截（用户明确同意才加 `--accept-draft --because "<原话>"`）。
- 未提供且未自动发现需规文档时会拦截；确系 `--mode single` 单文档模式须用户确认 `--single-doc --because "<原话>"`（Round 2 转为详设反向用户场景验收，绝不跳过）。
- 若文档为自由格式外部 PRD/详设，可先 `$IM obligations --repo <repo> -o "$OUT_DIR"` 核对拆出条目，必要时将补充文件写入 `"$OUT_DIR/extra-obligations.json"` 再补 `$IM obligations --batch "$OUT_DIR/extra-obligations.json" --repo <repo> -o "$OUT_DIR"`。

## 阶段 2 — 拆细与基础设施复用计划（`plan`，唯一前置人工停点）

按 [references/reuse-guide.md](references/reuse-guide.md) 通读 `"$OUT_DIR/rules-brief-<slug>.md"`、`knowledge/infra.md`（如有）、详设与需规，将计划写到 `"$OUT_DIR/reuse-plan.json"`（划分编写批次、认领全部 TODO、对齐 `D/R` 义务、标注骨架缺口、拆细与关键注释位点、逐项登记 `reuse` 与 `implement_directly`）：

```bash
$IM plan --batch "$OUT_DIR/reuse-plan.json" --repo <repo> -o "$OUT_DIR"
# 把打印的计划表原样给用户看，获批后：
$IM plan --approve --because "<用户原话摘要>" --repo <repo> -o "$OUT_DIR"
```

## 阶段 3 — 按批次编写与最小编译闭环（`next` → 写代码 → `check --stage build`）

```bash
$IM next --repo <repo> -o "$OUT_DIR"                               # 生成 $OUT_DIR/prompts/<slug>/batch-<id>-brief.md（含详设+需规切片+复用清单）
# 按简报编写本批实现：清零骨架桩与 TODO、按规范拆细私有方法、关键位置补“为什么”注释
$IM check --stage build --batch <id> --repo <repo> -o "$OUT_DIR"   # 只跑 guard + compile，快速确认能编
```

所有批次 `build` 通过后，脚本自动推进至 `review-1`。

## 阶段 4 — 第一轮独立复核：代码 vs 详设一致性（`review-1`）

按 [references/review-rubric.md](references/review-rubric.md) 执行：

```bash
$IM probe --repo <repo> -o "$OUT_DIR"                                                      # 先跑确定性硬探针
$IM review-next --round 1 --repo <repo> -o "$OUT_DIR"                                      # 生成独立审查 prompt（≤12 条/批）
# 派只读子代理 impl-reviewer 读 prompt 并将 JSON 写到 $OUT_DIR/prompts/<slug>/review-r1-result.json（无子代理环境再降级主会话隔离读包）
$IM review-submit --round 1 --batch "$OUT_DIR/prompts/<slug>/review-r1-result.json" --repo <repo> -o "$OUT_DIR"  # 4 重盘面验真入账
```

- **每次提交前必先 `review-next`**：`review-submit` 强校验当前阶段与本轮已下发的 `active_batch_ids`，禁止跳过 `review-next` 或越阶段直接提交。
- **文档漂移门禁（`doc-drift`）**：`review-next` / `review-submit` / `check --stage full` / `finish` 均会复算详设与需规的 SHA-256 指纹；若文档在 `init` 后发生正文变更将拦截（exit 1），核对变更后须用 `init --reset` 重新拆解义务账本并对齐复核。
- **同轮次跨批与双向回检**：同一复核轮次内若后续批次修改了前批已验文件（或同 `plan` 批次同伴文件），过关前会自动重标脏前批 `MATCH` 项；Round 2 改码会自动标脏受影响的 Round 1 详设项，反之 Round 1 回检改码也会对称标脏受影响的 Round 2 需规项。
- `MISMATCH` / `MISSING`：修正代码后重跑 `review-next --round 1` 复验失败项直到清零；
- `DOC_CONFLICT`：呈现给用户裁决后执行 `$IM resolve --id <ID> --decision <code|doc|waive> --because "<原话>" --repo <repo> -o "$OUT_DIR"`（裁决 `code` 时会自动回退到对应复核阶段并标脏该项）；
- 全部清零并 0 待仲裁后自动锁指纹并解锁 `review-2`。

## 阶段 5 — 第二轮独立复核：代码 vs 需规全覆盖（`review-2`）

```bash
$IM review-next --round 2 --repo <repo> -o "$OUT_DIR"                                      # 独立于详设，直接拿需规倒查代码
# 派只读子代理 impl-reviewer 审查并将 JSON 写到 $OUT_DIR/prompts/<slug>/review-r2-result.json
$IM review-submit --round 2 --batch "$OUT_DIR/prompts/<slug>/review-r2-result.json" --repo <repo> -o "$OUT_DIR"
```

若本轮因补漏改动了代码，脚本比对 Round 1 指纹后会自动把受影响的 `Dxxx` 项标脏回检，确保修需规没有改坏详设。全清零后解锁 `polishing`。

## 阶段 6 — 规范与架构多轮检查 + 自动纠正（`check --stage full`）

按 [references/impl-rules.md](references/impl-rules.md) 运行完整 5 道门禁（`guard → rules → compile → arch → verify`）：

```bash
$IM check --stage full --repo <repo> -o "$OUT_DIR" [--test-cmd "<既有单测命令>"]
```

- 遇 `FAIL` 按清单修复后重跑（预算 8 轮；连续 2 轮同错未收敛自动熔断交人工）。
- `SKIPPED` / `ERROR` 须补工具或经用户同意后 `--waive <gates> --because "<原话>"`（仅限 `rules,compile,arch,verify`；`guard` 守卫与 `FAIL` 绝不可放行）。
- 若本阶段因拆细/重构改动了代码文件，脚本比对双轮复核快照后自动切入 `delta-review`，对受影响义务项执行一次轻量 `$IM review-next --round delta --repo <repo> -o "$OUT_DIR"` + `review-submit --round delta` 确认未改丢业务逻辑（多次精修改码会每次重新触发）。

## 阶段 7 — 终验交付（`finish`）

```bash
$IM finish --repo <repo> -o "$OUT_DIR"
```

校验双轮复核新鲜、0 待仲裁、代码指纹一致与 5 道门禁全 PASS，输出交付摘要（含产物目录路径）与下游单测/代码审查/更新 `kw.py infra` 交接指引。

## 命令速查

```bash
im.py status [--feature <slug>]
im.py init [--from-skeleton | --design <详设.md> --files <...>] [--spec <需规.md>] [--feature <slug>] [--rules <ov.json>] [--compile-cmd ".."] [--classes ".."] [--test-cmd ".."] [--accept-draft | --single-doc --because ".."] [--reset]
im.py obligations [--batch <extra.json>]
im.py plan --batch <reuse-plan.json> | --approve --because "<原话>"
im.py next
im.py probe
im.py review-next --round <1|2|delta>
im.py review-submit --round <1|2|delta> --batch <result.json>
im.py resolve --id <D/R-id> --decision <code|doc|waive> --because "<原话>"
im.py check [--stage build|full] [--batch <Bid>] [--waive <gates> --because ".."] [--compile-cmd ".."] [--classes ".."] [--test-cmd ".."] [--timeout 秒] [--reset-rounds]
im.py amend [--add-file <p> --reason ".."] [--contract-change ".." --because ".."] [--defer <Txxx> --because ".."] [--allow-suppress --because ".."]
im.py finish
# 全局参数（子命令前后均可传）：--repo <path>、-o/--output-dir <path>、--log <path>、--feature <slug>、--json
```

## 脚本退出码总表

| 退出码 | 含义 | 处置 |
|---|---|---|
| 0 | 完成 / 本步通过 | 按末行 `next_step:` 推进 |
| 1 | **正常流转信号，非失败**（Draft 待确认、文档指纹漂移 `doc-drift`、计划待批、存在偏差/待仲裁、门禁未过、同轮/双向回检或需 delta 复核） | 按 `next_step:` 修正、重同步或请示用户后重试 |
| 2 | 执行异常（参数错、复核盘面验真失败、台账缺失或损坏、路径越界） | 读错误明细修正后重跑 |

## Reference map

| 需要 | 读 |
|---|---|
| 规范清单、拆细/注释准则、5 道门禁与反作弊规则 | [references/impl-rules.md](references/impl-rules.md) |
| 基础设施复用核查边界与 `reuse-plan.json` 格式 | [references/reuse-guide.md](references/reuse-guide.md) |
| Round 1 详设一致性 / Round 2 需规全覆盖 / Delta 复核口径与 JSON 提交格式 | [references/review-rubric.md](references/review-rubric.md) |
