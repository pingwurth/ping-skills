---
name: req-planner
description: 需求规划与拆解（站位在 design-doc-writer 之前）：吃原始需求/PRD，联动 knowledge-wiki 依赖台账与知识卡确定性计算跨模块/跨仓影响面，对 PRD 做漏洞质疑准入评审，产出带依赖 DAG、风险/复杂度分级与验收口径的子特性 WBS 拆解，每个子特性可直接移交 design-doc-writer。用于："需求拆解"、"拆 WBS"、"评估需求影响面"、"PRD 评审"、"需求规划"、"这个需求要拆成几个特性"。不要触发于：写详细设计文档（用 design-doc-writer）、生成测试案例（用 test-case-generator）、直接写代码（用 code-implementer）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 需求规划与拆解 skill

一句话：**`scripts/rq.py` 确定性计算影响面并强制 PRD 缺口问题清单；LLM 与用户逐题澄清后写拆解计划；脚本守 12 项门禁（强制问题闭环、SF 模式、依赖 DAG、禁绝对人天、覆盖/排除对账）与确认指纹；每个 SF 移交 design-doc-writer。**

流程 = 登记_PRD（init）→ 影响面 + 评审脚手架（impact）→ 逐题澄清（人）→ 提交评审（review --submit）→ 写拆解计划（LLM 草拟、人拍板）→ 门禁校验（check）→ 确认盖章（confirm）→ 逐 SF 移交 `design-doc-writer`。

引擎与产物目录（设一次，全技能统一）：
- `RQ="python3 <技能目录>/scripts/rq.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/req-planner"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$RQ <子命令> --repo <目标仓库> -o "$OUT_DIR"`

## 产物目录硬约束（必读）

- **所有执行产物**（台账 `features/<slug>.json`、`active`、`rq.log`、影响面 `impact/<slug>.md`、评审 `review/<slug>.md`、拆解计划 `plan/<slug>.md`）默认统一写入 `<WORKSPACE>/docs/agentspace/req-planner/`（支持 `RQ_OUTPUT_DIR` 覆盖）。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `--repo <目标仓库>` 指定目标代码库，并在每次命令显式传 `-o "$OUT_DIR"`。
- 目标仓库业务代码只读，本技能不写任何业务文件。

## 权威优先级

冲突时以高者为准：**rq.py 实际行为（退出码 / 门禁结果） > `SKILL.md` > 自行判断**。脚本拒绝的推进不要绕过；发现文档与脚本行为不一致时，以脚本为准并向用户报告。

## 子命令

| 命令 | 作用 |
|---|---|
| `rq.py status` | 查看台账与中断恢复下一步（退出码 0=已确认 / 1=进行中） |
| `rq.py init --feature <slug> --prd <路径> [--ref <路径>…] [--reset]` | 登记_PRD（sha256 落账）、探测 knowledge-wiki 三件套 |
| `rq.py impact` | 确定性影响面计算（`knowledge/ledger.json` × `kw-workspace.json` 词表 × `knowledge/cards/index.md` × PRD），生成 `impact/<slug>.md` 与带强制问题的 `review/<slug>.md` 脚手架 |
| `rq.py review --submit --summary "…"` | 全部问题有结论后登记评审，进入拆解阶段 |
| `rq.py check [--strict]` | 12 项确定性门禁（下表）；strict 与 confirm 同口径 |
| `rq.py confirm --because "用户原话"` | 盖章 `状态: Confirmed` + 正文指纹，登记子特性清单 |
| `rq.py reopen --reason "…"` | 重开已确认拆解（计划回退 Draft，指纹作废） |

退出码：0 = 完成，1 = 流程进行中（正常信号），2 = 输入/协议错误。每条命令 stdout 末行输出 `next_step: <下一步>`。

## 三份产物的分工

| 文档 | 作者 | 内容 |
|---|---|---|
| `impact/<slug>.md` | rq.py（勿手改） | 命中功能卡、命中模块、上下游一跳、跨仓端点、生成口径 |
| `review/<slug>.md` | rq.py 脚手架 + LLM 与用户澄清 | 问题清单表：Q-A 强制问题（脚本生成，**不可删**，不适用也要写结论）+ Q-B 自由问题；结论列不得留「待澄清/待定」 |
| `plan/<slug>.md` | LLM 草拟、用户拍板 | 影响面摘要（必须引用 impact 文档）+ `### SF-NN: 标题` 子特性块 + 不涉及范围 |

## 拆解计划格式（check 门禁依据）

```markdown
# <slug> 需求拆解计划

状态: Draft

## 影响面摘要

见 impact/<slug>.md 与 review/<slug>.md（一句话概括命中面）。

## 子特性拆解

### SF-01: <名称>
- 范围: <模块/仓库路径，逗号分隔；新领域写「新增」>
- 依赖: <SF 编号，可多个或「无」>
- 风险: 高|中|低
- 复杂度: 高|中|低
- 验收口径: <可验证的具体口径，不得是占位符>

## 不涉及范围

- <模块>: <原因>
```

## 拆解策略：垂直切片 vs Expand–Contract

- **常规新需求 → 垂直切片**：每个 `SF-NN` 尽量切出“窄而完整”的端到端竖切片（贯通必要表/接口/逻辑/页面与验收闭环），避免按技术分层横切导致单个 SF 无法独立验收；每片体量控制在一次详细设计与实现会话可消化。
- **广域机械重构 → Expand–Contract 三阶段**（如重命名公共库表字段、改造共享 DTO/RPC 契约、大面积替换基础组件，单次改动爆炸半径覆盖多模块导致任何垂直切片都无法独立编译通过）：不硬切垂直切片，改按三阶段建 DAG：
  1. **Expand（扩展，`SF-01`）**：并行新增新形态并保留旧形态兼容，确保仓内现有调用方零破坏；
  2. **Migrate（分批迁移，`SF-02..SF-N`，均依赖 `SF-01`）**：按爆炸半径（模块/包/服务）分批迁往新形态，每批独立保持编译与测试绿灯；
  3. **Contract（收缩，末项，依赖全部迁移批次）**：确认无旧调用方残留后删除旧形态与兼容层。

## 12 项门禁（check / confirm）

| 码 | 级别 | 检查 |
|---|---|---|
| fence-unclosed | FAIL | 评审/计划文档代码围栏未闭合 |
| header-status | FAIL | 头部缺 `状态:` 行或值非法 |
| review-questions | FAIL | Q-A 强制问题被删、结论为空或待澄清 |
| plan-missing | FAIL | 拆解计划未写出（strict / split 阶段） |
| plan-sections | FAIL | 缺必备章节或影响面摘要未引用 impact 文档 |
| sf-schema | FAIL | SF 编号须从 SF-01 连续；五字段（范围/依赖/风险/复杂度/验收口径）齐全 |
| sf-grade | FAIL | 风险、复杂度只允许 高/中/低 |
| sf-acceptance | FAIL | 验收口径过短或含 TODO/TBD/FIXME |
| sf-deps-dag | FAIL | 依赖指向不存在的 SF 或存在依赖环 |
| scope-coverage | WARN | 影响面直接命中模块未被任何 SF 覆盖且未在不涉及清单 |
| no-abs-effort | FAIL | 含绝对人天/工时承诺——只做风险/复杂度分级，不拍脑袋承诺人天 |
| confirmed-drift | FAIL | 确认后正文被改动，须 reopen 重确认 |

## 移交 design-doc-writer

confirm 后逐个 SF 启动设计：`dd.py init --feature <slug>-sf01 …`（feature 名沿用 SF 编号便于追溯）。SF 的验收口径与范围字段直接作为设计的输入约束。

## LLM 行为红线

- 不代答 Q-A 问题的结论——结论必须来自用户或 PRD 原文，LLM 只整理。
- 不在拆解计划里写人天/工时数字（门禁会拦），工期沟通用风险/复杂度分级表达。
- PRD 在 init 后被改动的，重跑 `rq.py impact` 刷新影响面与强制问题，不要手改 impact 文档。
