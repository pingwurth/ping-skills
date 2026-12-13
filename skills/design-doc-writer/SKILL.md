---
name: design-doc-writer
description: 编写需求分析与详细设计文档。用于：根据用户需求/知识库/代码库深度调研后产出设计文档——功能概述、UI 与页面交互、核心逻辑、接口、数据库、缓存、非功能性设计、TDD 测试用例；先以问题台账按 frontier 轮次对需求与设计两阶段逐轮拷问（每题带推荐答案），用户决策后落盘需求分析文档与详细设计文档（复杂逻辑用 mermaid UML 表达，不堆砌代码），支持中断续跑。典型触发："写设计文档"、"详细设计"、"概要设计"、"需求分析文档"、"出技术方案"、"方案设计"、"design doc"。不要触发于：直接写代码实现、代码评审（用 diff-review）、生成仓库 wiki（用 knowledge-wiki）、单元测试生成、修改既有文档错别字等轻量编辑。
---

# 设计文档编写 skill

一句话：**LLM 负责调研、拷问、写文档；`scripts/dd.py` 负责问题台账、frontier 计算、文档门禁、原子落盘；用户是唯一决策者与确认者。** 流程 = 深度分析 → 需求拷问（grilling）→ 需求分析文档落盘并确认 → 设计拷问（design-grilling）→ 详细设计文档落盘并确认（`--mode single` 单文档模式合并为一次 grilling 后直达设计文档）。

引擎与产物目录（设一次，全技能统一）：
- `DD="python3 <技能目录>/scripts/dd.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/design-doc-writer"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$DD <子命令> --repo <目标仓库> -o "$OUT_DIR"`。

## 产物目录硬约束（必读）

- **所有技能执行产物与交付文档**（台账 `features/<slug>.json`、`active`、`dd.log`、`batch/`、默认的需求分析文档 `design/<feature>/requirements-analysis.md`、详细设计文档 `design/<feature>/design.md` 与 `adr/NNNN-<slug>.md`）默认统一写入 `<WORKSPACE>/docs/agentspace/design-doc-writer/`（即 `"$OUT_DIR"`；用户明确要求放别的路径时，再通过 `--analysis-doc` / `--design-doc` / `--adrs-dir` 显式覆盖）。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `--repo <目标仓库>` 指定目标代码库，并在每次命令中显式传 `-o "$OUT_DIR"`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/design-doc-writer`，也支持 `DD_OUTPUT_DIR` 覆盖）。
- 收尾或汇报前核对脚本输出的 `产物目录：` 必须等于 `<WORKSPACE>/docs/agentspace/design-doc-writer`；若不一致须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。

## 权威优先级

冲突时以高者为准：**dd.py 实际行为（退出码/门禁结果） > `references/` > 本 SKILL.md > 自行判断**。脚本拒绝的推进不要绕过；发现文档与脚本行为不一致时，以脚本为准并向用户报告。

## 参考文件（按需读）

| 文件 | 什么时候读 |
|---|---|
| `references/question-dimensions.md` | 分析与拷问阶段：提问维度、跳过条件、拷问纪律 |
| `references/coding-standards.md` | 调研命名/码值惯例，写接口与表设计 |
| `references/doc-templates.md` | 落笔之前：两份文档与 ADR 的骨架（H2 必须同文）、check 门禁码速查 |
| `references/example.md` | 落笔之前通读：小特性「订单导出」的完整两份文档 + ADR，原样过全部门禁 |
| `references/mermaid-uml.md` | 画图之前：图型选型、网络调用必画规约 |
| `references/cli.md` | 要查某个子命令的参数、或需要 `--json` 机器可读输出时 |

## 产物文件

| 路径 | 由谁产生 | 说明 |
|---|---|---|
| `<WORKSPACE>/docs/agentspace/design-doc-writer/features/<slug>.json` | dd.py | 按特性隔离的问题台账（`active` 记录活跃特性），**禁止手编** |
| `<WORKSPACE>/docs/agentspace/design-doc-writer/dd.log` | dd.py | 详细日志，追加写 |
| `<WORKSPACE>/docs/agentspace/design-doc-writer/batch/` | LLM | `--batch` 用的 JSON 文件 |
| `<WORKSPACE>/docs/agentspace/design-doc-writer/design/<feature>/requirements-analysis.md` | LLM | 需求分析文档（默认路径，init 可覆盖；`--mode single` 跳过） |
| `<WORKSPACE>/docs/agentspace/design-doc-writer/design/<feature>/design.md` | LLM | 详细设计文档（默认路径，init 可覆盖） |
| `<WORKSPACE>/docs/agentspace/design-doc-writer/adr/NNNN-<slug>.md` | LLM | ADR-lite（编号与路径由 dd.py 在 `q-answer --adr` 时分配） |

## 硬约束（全程有效，逐条编号）

1. **绝不修改目标库代码**。只允许写：`<WORKSPACE>/docs/agentspace/design-doc-writer/` 下的台账、日志、批次文件、设计/分析文档与 ADR（或经用户通过 `--analysis-doc` / `--design-doc` / `--adrs-dir` 显式指定的文档路径）。
2. **Draft → Confirmed 只有一个通道**：用户明确确认后执行 `dd.py confirm --doc <d> --because "<用户确认原话摘要>"`；门禁未过、frontier 未清、用户未表态，禁止推进。
   已确认文档或 `done` 终态的任何修订只能经 `dd.py reopen --reason "<原因>"`——confirm 时脚本记了正文指纹，之后正文一变 `check` 就 FAIL `confirmed-drift`，重跑 confirm 也盖不掉。
3. **台账只经 dd.py 子命令修改**，任何情况下不得手编台账 JSON。
4. **事实自己查，决策问用户**：能查到的事实绝不问用户；需要用户拍板的决策绝不替用户决定。每个问题都必须附推荐答案。
5. **文档不堆砌代码**：接口=表格+一行签名；数据库=表结构表格+erDiagram；禁止整段实现代码；伪代码仅算法必要处且 ≤10 行并附说明。
6. **未决必须显式标注**：`[未决:Qxxx]` / `[延期:Qxxx]`（check 与台账对账），不得静默假设。
7. **中断恢复一切从 `dd.py status` 开始**：有台账即按其 phase 续跑；**绝不重新 init 重置同特性、绝不回滚或删除已落盘内容**。
8. **ADR 三重门**：同时满足"难逆转 / 无上下文会困惑 / 真实权衡"才写 ADR（`q-answer --adr`）；一个 ADR 可以只有一段。
9. **命名与码值合规**：标识符与码值遵循 `references/coding-standards.md`，目标库既有规范与事实惯例优先；每个码值字段给全码值表。

## 阶段 0 — 恢复检查（每次会话首先执行）

`OUT_DIR="<WORKSPACE>/docs/agentspace/design-doc-writer"` 后执行 `$DD status --repo <repo> -o "$OUT_DIR" [--feature <slug>]`：有台账 → 按 phase 续跑（下一步见 status 的 next_step）；无台账（exit 2）→ 全新流程，从阶段 1 开始。

## 阶段 1 — intake（收集输入）

- **LLM 做**：收集需求描述、知识库位置、目标代码库路径；用户没给又查不到的信息**问用户**（文档落盘位置、是否用轻量化单文档 `--mode single`）——默认落在 `<WORKSPACE>/docs/agentspace/design-doc-writer/design/<feature>/`，含糊时给推荐项再问。
- **脚本做**：`$DD init --feature <slug> --repo <repo> -o "$OUT_DIR"` 建台账（参数见命令速查）。同特性已存在则进入恢复模式绝不重置；文档路径须在产物目录或目标库内且为 `.md`。建完顺带报告目标库有没有知识卡索引 `knowledge/cards/index.md`（有则下一步进阶段 1.5 的 1a）。
- **问用户**：需求来源与目标、期望文档位置、项目形态（web/api/backend/library）、文档模式（默认 full；小型方案可选 single）、团队规范文档位置（有则 `kb-scan --standards` 登记）。
- **禁止推进**：需求目标仍空白时不得进入分析。

## 阶段 1.5 — 关联知识卡与输入物确认（intake 收尾：`init` 之后、`phase analyzing` 之前，不新增 phase）

**1a 关联知识卡**——目标库有 `knowledge/cards/index.md` 才做；脚本高召回检索，LLM 复判，用户确认。

- **LLM 做**：从需求提取 3~8 个关键 tag——业务对象、动作、业务域的短词（如「员工档案、导入、人事」），需求点名的中间件也带上；复合词拆开、同义说法各给一个。
- **脚本做**：`dd.py cards --tags "a,b,c"`（可加 `--domain "<业务域>"` 按域查，或单独 `--domain`；目标库有 `kw-workspace.json` 时自动按词表展开别名，显式覆盖传 `--workspace`）检索并落账（算法见 `references/cli.md`）：列出候选卡的路径、一句话与命中 / 未命中的 tag，exit 1 = 有候选待确认；无索引或零命中自动记为无关联，直接进 1b（零命中时会列出索引词表：有贴切的词就并上重查一次）。
- **LLM 做**：对照需求逐张看候选卡的「一句话」（不够再读卡片头部）。相关 = 需求要新增 / 修改 / 复用的功能，或它的直接上下游；只用了同样的中间件不算。
- **问用户**：有相关的卡才问（格式见下）——逐张一句理由，排除的点名半句；用户点名索引里别的卡也可以加。确认后 `dd.py cards --use <id,id> --because "<原话摘要>"`；一张都不相关或被否决：`dd.py cards --none --because "<原话摘要>"`。

**1b 输入物确认**——每次都问，在 1a 定下来之后：按固定问句列出输入物清单（卡片一行照抄 `dd.py cards` 的输出）。用户给了文档路径：`dd.py kb-scan --ref <路径>` 登记（可多次）再进分析——优先给仓库内的相对路径，库外路径（绝对路径 / `../`）脚本不拦、按原样登记，换台机器就失效；补充材料带出新的业务对象时，并上原有 tag 重跑一次 1a。

- **禁止推进**：intake 阶段目标库有知识卡索引而没做 1a 时，`dd.py phase analyzing` 会被脚本拒绝；候选卡没经用户确认时，从任何阶段进 analyzing 都会被拒（回流时重查了 1a，也要先让用户确认；候选待确认时重查零命中不会清掉它们，仍 exit 1）。用户明确不要关联时用 `dd.py cards --none --because "<原话>"` 留痕放行。

提问格式（无编号 `❓`；没有相关的卡时只问第二个，第 3 项写「无」）：

```markdown
❓ **关联知识卡片** - **这几张知识卡片和本需求相关吗？**: 我从需求里提取的关键标签是「员工档案、导入、人事」，按标签在知识卡索引里检索到 2 张候选：

| 卡片 | 一句话 | 我的判断 |
|---|---|---|
| `hrm-employee` 员工档案详情 | 员工档案的建档、异动、离职、导入导出 | 相关：本需求要在员工档案上做批量导入 |
| `system-user` 管理员用户 | 后台账号的增删改查、导入导出 | 不相关：只是共用了「导入导出」标签 |

相关的卡片会作为事实调研的输入；卡片与代码不一致时以代码为准。

➡️ 推荐只关联 `hrm-employee`；要增减直接说卡片名

---

❓ **输入物确认** - **还有要补充的说明或文档吗？**: 没有的话，我就按下面这份输入物清单开始分析：

1. 需求：<一句话复述需求目标>
2. 目标代码库：`<repo>`
3. 关联知识卡片：`hrm-employee` 员工档案详情（`knowledge/cards/backend/hrm-employee.md`）——没有就写「无」
4. 已有的参考 / 规范 / 术语文档：<用户给过的路径>——没有写「无」（分析阶段 kb-scan 还会自动探测）
5. 文档模式与落点：`<full|single>` · `<WORKSPACE>/docs/agentspace/design-doc-writer/design/<feature>/`

➡️ 推荐不补充就直接开始：回「开始」即可
```

## 阶段 2 — 深度分析与问题识别（analyzing）

- **LLM 做**
  - `dd.py kb-scan` 探测知识库、规范文档、术语表（可带 `--openwiki`、`--standards <路径>`、`--context <路径>`、`--ref <路径>`）。
  - 它列出的**已确认关联知识卡**与**补充参考文档**先通读（卡片的接口 / 数据库表 / 关联等节），作为事实调研的起点。
  - 按台账 kb.primary 优先用知识库做事实调研（codegraph→`codegraph_explore`；repowise→`search_codebase`/`get_answer`；knowledge-wiki→`AGENTS.md` 与 `knowledge/`；openwiki→MCP 或直读 `openwiki/`；pwiki、`.wiki/`、graphify 同理）。**primary 只是默认建议**；无知识库则降级直接读码。
  - 探测到的规范文档与 `CONTEXT.md` 先通读；命名与码值惯例按 `references/coding-standards.md` 自查。
  - 对照 `references/question-dimensions.md` 的需求拷问维度识别问题。
- **脚本做**：`dd.py phase analyzing`（intake 唯一解锁命令；目标库有知识卡索引时，关联须已经用户确认或已记为无关联）→ `dd.py q-add` 提问（首个 q-add 自动进入 grilling）。
- **问用户**：不问——本阶段产出问题，不作答。
- **禁止推进**：没做过事实调研就提问；q-add 期间禁止写正式文档。**文本含反引号、`$`、引号或换行时一律走 `--batch`**（见命令速查）。

## 阶段 3 — 需求拷问（grilling）

- **LLM 做**（每轮）：`q-add` / `q-answer` 在拷问阶段会直接列出剩余 frontier（单独查看才用 `dd.py frontier`）→ 按 grilling 格式提问（单轮 3~6 题，超了分批）→ 等用户答复 → `dd.py q-answer` 入账（多题用 `--batch`；三重门全中才加 `--adr --adr-slug <ascii>`，分配路径后**立即**按 `references/doc-templates.md` 写该 ADR；暂不决定 `--defer --reason`，裁出范围 `--drop --reason`）→ **检视答案是否催生新分支**，`q-add` 挂 `depends_on` 扩树 → 循环到 frontier 清零 → 向用户复述理解、求确认（**frontier 清零不等于完成**）。
- **脚本做**：frontier = 前置依赖全部已决的 open 问题；q-add / q-answer 收尾自带一行 frontier 与下一步；`dd.py frontier` 另带一行拷问纪律提醒。
- **问用户**：每轮 3~6 题一次问完；事实类疑问不问用户，自己查（查到的记 `--facts`）。
- **禁止推进**：frontier 未清零且用户未确认理解前，不得进入 analysis-doc（单文档模式是 design-doc）。

拷问纪律（动态扩树、异步查事实不阻塞、领域建模四动作：对照术语表挑刺 / 收紧模糊词 / 具象场景压测 / 代码现实交叉核对）写在 `references/question-dimensions.md`，两轮拷问全程执行；本技能只读不改目标库 `CONTEXT.md`，拍板术语落盘到需求分析文档的 `## 术语表`。

提问轮格式（题与题之间用 `---` 分隔）：

```markdown
❓ **Q006** - **主列表分页还是无限滚动？**: 数据量与交互频率的考量……（可多段、可含选项）

➡️ 推荐分页：复用现有 List 组件，理由一句

---

❓ **Q007** - **……**: ……
```

**回流与修订**：
- 发现新问题：`dd.py q-add` 补录 + `dd.py phase grilling`（需求类）或 `dd.py phase design-grilling`（设计类）回流处理；**已写文档内容不回滚**，答完后增量更新受影响章节。
- 文档仍是 Draft 就直接改；**已是 Confirmed（含改 manifest、`done` 之后）只能先 `dd.py reopen [--doc analysis|design] --reason "<原因>"`**。
  改完直接 `dd.py confirm`（自带门禁，FAIL 逐项打印）；从设计阶段重开 analysis 的，重新 confirm 后**自动回到重开前的阶段**。

## 阶段 4 — 需求分析文档（analysis-doc；`--mode single` 跳过）

- **LLM 做**：按 `references/doc-templates.md` 骨架写，详略对齐 `references/example.md`。
  - H1 下第二行写 `状态: Draft`；每节是实质内容，不是照抄的括号指引（`section-skeleton` 会 FAIL）。
  - 决策表逐条登记**全部已答的需求问题**（`decision-coverage` 对账）；问题编号只能来自 `q-add`，`decision-dangling` 拦编造的行；延期问题在「未决与延期」节标 `[延期:Qxxx]`。
- **脚本做**：`dd.py check --doc analysis` 逐项 PASS/FAIL/WARN + 修复指引（门禁码含义见 doc-templates.md 末尾的门禁码速查），迭代到 exit 0。
- **问用户**：请用户审阅并**明确确认**，确认后 `dd.py confirm --doc analysis --because "<原话摘要>"`（confirm 会直接进入设计拷问）。
- **禁止推进**：check 未过或用户未确认时，confirm 会被脚本拒绝。

## 阶段 4.5 — 设计拷问（design-grilling；`--mode single` 跳过）

- **LLM 做**
  1. 需求分析 confirm 后自动进入本阶段（`dd.py phase design-grilling` 只在回流时用；analysis 未 confirmed 会被拦截）。
  2. **先处理分析阶段遗留的 deferred 问题**（答掉或 `--drop`）。答掉后需求分析文档的 `[延期:Qxxx]` 要同步改，而它已 Confirmed：`reopen --doc analysis --reason` → 改 → `confirm`，自动回到这里。赶在 `q-add` 设计问题之前做完，否则有 open 问题确认不了。
  3. 按 `references/question-dimensions.md` 的**设计拷问维度**做设计级事实调研并 `dd.py q-add`（自动标 `stage=design`），再按阶段 3 的格式逐轮拷问；架构级权衡走 `q-answer --adr`。
  4. **frontier 清零后先回填范围**：设计阶段的决策若改了范围、接口面或配置项（新增配置键、新表、新调用方），需求分析文档的「范围 IN/OUT」已经过时——`dd.py reopen --doc analysis --reason` 回填并重新 confirm（自动回到本阶段）。没有出入，再向用户复述完整设计理解求确认 → `dd.py phase design-doc`。
- **脚本做**：`full` 模式禁止 `analysis-doc → design-doc` 跳级；进 `design-doc` 前须零 open、零 deferred，且至少 1 条 `stage=design` 问题——确无新增设计问题时，经用户确认后带 `dd.py phase design-doc --reason "<理由>"` 留痕放行。
- **问用户**：只问设计级真取舍（技术选型、表结构与迁移、接口契约、缓存一致性、并发/异常/降级、容量安全与灰度）。
- **禁止推进**：设计拷问没走完，`check/confirm --doc design` 一律不通过。

## 阶段 5 — 详细设计文档（design-doc）

- **LLM 做**
  1. `dd.py phase design-doc`（`single` 模式由 `grilling` 直接进入）。
  2. 章节以台账 manifest 为准，不用的章节用 `dd.py manifest --disable <id> --reason ".."` 停用。
  3. 核心逻辑先列 `### 网络调用清单`：登记所有关联系统/远程接口/DB/Redis/MQ 等中间件调用，须在 `sequenceDiagram` 中 100% 体现；反过来，任何 mermaid 图里画了的中间件没登记也 FAIL（`net-call-unlisted`）。无网络调用且停用 db/cache 时写明「无网络调用」。
  4. 其余按 `references/doc-templates.md` 写：子域小节配 mermaid（选型见 `references/mermaid-uml.md`）、接口表格、表结构 + erDiagram + 码值表、TDD 用例表（TC-xxx，Given/When/Then）；
     「决策与 ADR 索引」逐条登记已答的设计问题（`single` 模式是全部已答问题，`decision-coverage` 对账）。
- **脚本做**：`dd.py check --doc design`（含前置：phase 已到 design-doc、analysis 已确认、台账零 open 零 deferred），迭代到 exit 0。
- **问用户**：请用户审阅确认。
- **禁止推进**：禁整段实现代码；门禁未过禁 confirm。

## 阶段 6 — 终确认与收尾

`$DD confirm --doc design --because "<用户确认原话摘要>" --repo <repo> -o "$OUT_DIR"` → `$DD finish --repo <repo> -o "$OUT_DIR"`（校验双文档 confirmed 后置 phase=done 并打印交付摘要）。最后向用户**逐文件汇报**产出完整路径与 Draft/Confirmed 状态，并核对产物均位于 `<WORKSPACE>/docs/agentspace/design-doc-writer/`（或用户显式指定的覆盖路径）。

## 命令与退出码（全部子命令一致）

| 退出码 | 含义 | 处置 |
|---|---|---|
| 0 | 完成 / 门禁全 PASS | 按 next_step 推进 |
| 1 | **正常流转信号，非失败**（frontier 有待办 / 知识卡候选待确认 / check 有 FAIL / confirm 被拒 / finish 未双确认） | 按 next_step 修复后重试 |
| 2 | 执行异常（参数错 / 台账缺失或损坏 / 非法状态流转 / IO 错误） | 读错误信息修正；台账问题只能用子命令修复 |

- 所有子命令 stdout = 人类可读摘要 + **末行唯一一条** `next_step: <指令>`；跑完一条，next_step 就是下一条该执行的命令。完整参数与机器可读输出见 `references/cli.md`。全局参数 `--repo`、`-o/--output-dir`、`--feature`、`--log`、`--json` 在子命令前后均可传。
- 记录在案的例外：**argparse 参数错误**（拼错 flag / 缺失必填参数）发生在日志重定向前——usage 打印到 **stderr**、stdout 为空、exit 2。只读 stdout 的驱动方对此应有兜底。

**批次**：题干、决策、理由里含反引号、`$`、引号或换行时**一律走 `--batch`**，别放进命令行参数（shell 会展开反引号和 `$()`）。JSON 写到 `<WORKSPACE>/docs/agentspace/design-doc-writer/batch/`，或 `--batch -` 读 stdin 配 `<<'EOF'` heredoc：

```bash
dd.py q-add --batch - <<'EOF'
[{"dimension": "cache", "title": "进度要不要缓存？", "body": "读多写少，键用 `progress:{id}`", "recommendation": "缓存 5 分钟"},
 {"id": "Q003", "title": "改好的题干：仍含 `反引号` 与 $符号"}]
EOF
```

带 `id` 的条目修订 open 问题（题干写坏了不必 drop 重加，编号不变）。重答带 `--adr` 沿用原编号（换 slug 时文件同步改名）；`--no-adr` / `--defer` / `--drop` 清除分配时脚本会点名要删的 ADR 文件。

dimension 枚举（与 references/question-dimensions.md 一致）：
`goal` `scope` `technical` `edge` `ui` `data-model` `api` `compat` `cache` `nonfunc` `release` `ops`
