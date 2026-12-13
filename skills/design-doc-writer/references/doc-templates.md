# 文档模板（H2 标题与 dd.py MANIFEST_DEFAULTS 严格同文，勿改标题文字）

两份文档都是 LLM 产出的用户可见交付物。共同规约：

- H1 标题下一行写状态行：`状态: Draft`（confirm 成功时 dd.py 自动同步为 `状态: Confirmed`；勿手改状态行）。confirmed 之后正文不得再改——dd.py 在 confirm 时记录正文指纹，改动即 check FAIL（`confirmed-drift`），要改先 `dd.py reopen`。
- 复杂逻辑用 mermaid 表达（选型见 `mermaid-uml.md`）；**禁止整段实现代码**；伪代码仅算法必要处且 ≤10 行并附一句说明。
- 未决问题显式标注 `[未决:Qxxx]`；延期问题标注 `[延期:Qxxx]`（check 门禁与台账对账）。
- 标识符命名与码值定义遵循 `coding-standards.md`（目标库规范文档/事实惯例优先于基线）；每个码值字段给全码值表（枚举名+码值+含义）。
- 已答问题逐条落进文档（dd.py check 对账 `decision-coverage`）：需求问题进需求分析文档「决策表」，设计问题进详细设计文档「决策与 ADR 索引」；`--mode single` 只有设计文档，全部已答问题都进它的索引。
- 骨架里的括号说明是写法指引，照抄留着不算内容（check `section-skeleton` 会 FAIL）：要么写出实质内容，要么 `dd.py manifest --disable <id>` 停用该章节。
- 括号说明是写给写作者看的：别抄进文档，也不必在文档里解释自己为什么改了表头、停用了哪节、为什么没写 ADR——读者要的是设计本身。
- 不出现任何占位符禁词（枚举见 dd.py `PLACEHOLDERS`，出现即门禁 FAIL）；所有示例省略号 `……` 落笔时必须替换为实质内容。

## 需求分析文档骨架（requirements-analysis.md）

````markdown
# <特性名> 需求分析

状态: Draft

> 一段话：这个特性解决什么问题、为谁解决、成功的样子。

## 背景与目标

（真实目标一段：为什么做这件事、不做会怎样）
可度量目标：
- 目标 1（可验证的度量，如：导出 10 万行 ≤ 30s）
- 目标 2

## 范围：IN 与 OUT

| IN（本期做） | OUT（明确不做 / 后续迭代） |
|---|---|
| …… | …… |

（OUT 项写清楚"为什么不做"；被裁剪出范围的延期问题也归档到这里）

## 现状与事实调研

（关键事实逐条列出，每条带出处；用了哪些知识库来源不必单独声明）
- 事实：src/jobs/ 已有 3 个同类异步任务（出处：codegraph / 直接读码）
- 事实：现有表 t_order 没有 export_state 列（出处：schema 目录）

## 术语表

（本特性引入或涉及的领域特有术语；一个概念只留一个规范词，其余进 Avoid；**不收通用编程概念**如 timeout/retry/error 等；没有自然别名就不写 `_Avoid_` 行，别名是常用词的（如「价格」）也别收；目标库已有 `CONTEXT.md` 时注明沿用或新增，不得与既有定义冲突）

**导出任务**:
一次异步生成导出文件的生命周期单元。
_Avoid_: 导出流水、export flow

**……**:
定义一句（定义它是什么，不定义它做什么）。
_Avoid_: 别名1、别名2

## 决策表

| 问题ID | 问题 | 决策 | 依据 | ADR |
|---|---|---|---|---|
| Q001 | 导出同步还是异步 | 异步任务 | 数据量可达 10 万行，同步必超时 | ADR-0001 |
| Q002 | …… | …… | 事实/权衡一句话 | — |

（台账里每条已答的需求问题都要有一行，dd.py check 对账；问题编号只能来自 dd.py q-add，凭空写的行会被拦下；过三重门的决策才有 ADR 列引用，其余写 —）

## 未决与延期

（延期问题逐条列出：影响面 + 何时必须回答）
- [延期:Q003] 是否支持 CSV 以外格式 —— 影响导出引擎接口抽象；上线前必须回答
````

## 详细设计文档骨架（design.md）

````markdown
# <特性名> 详细设计

状态: Draft

## 功能概述

（一段话说清本特性做什么；随后特性列表；最后一张架构总览图）
- 特性点 1 / 特性点 2 / 特性点 3

```mermaid
flowchart TD
    A[客户端] --> B[导出 API]
    B --> C[异步任务]
    C --> D[(对象存储)]
```

## UI 与页面交互

（页面/组件清单表 + 关键交互说明；无 UI 的项目在 manifest 停用本节）

| 页面/组件 | 作用 | 关键状态（加载/空/错误） | 权限 |
|---|---|---|---|
| 导出页 / ExportButton | 发起导出、轮询进度 | 加载：按钮禁用；空：提示无数据；错误：Toast 并可重试 | export:run |

关键交互（复杂交互配时序图）：

```mermaid
sequenceDiagram
    participant U as 用户
    participant P as 导出页
    participant A as 导出 API
    U->>P: 点击导出
    P->>A: 创建任务
    A-->>P: 任务 ID
    P->>P: 轮询状态
```

## 核心逻辑说明

（先列「网络调用清单」表——涉及的所有关联系统/远程接口/DB/Redis/MQ 等中间件必须登记并在下方 sequenceDiagram 中 100% 体现，dd.py check 强门禁对账；纯本地无网络调用且停用 db/cache 节时写明「无网络调用」。类型列写 `DB` / `Cache` / `RPC` / `MQ`，大小写不限，`MySQL` / `Redis` / `数据库` 这类写法也按类型认。随后按子域拆 H3 小节；每小节一张图 + 一段文字，让读者知道图回答什么、读完带走什么，不必套固定句式）

### 网络调用清单

| 调用方 | 目标（participant） | 类型 | 调用说明 |
|---|---|---|---|
| ExportService | MySQL | DB | 插入/更新导出任务状态 |
| ExportService | Redis | Cache | 写入任务进度缓存 |
| ExportService | OrderAPI | RPC | 查询订单明细 |

### <子域 1：如 创建导出任务主流程>

运营发起导出时，API 只落库任务，文件随后异步生成：

```mermaid
sequenceDiagram
    participant SVC as ExportService
    participant ORD as OrderAPI
    participant DB as MySQL
    participant REDIS as Redis
    SVC->>ORD: 查询订单明细
    ORD-->>SVC: 明细列表
    SVC->>DB: INSERT t_export_task
    SVC->>REDIS: SET export:progress:{id}
```

### <子域 2：如 导出任务状态机>

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING: 领取
    RUNNING --> DONE: 成功
    RUNNING --> FAILED: 失败(重试≤3)
```

## 接口设计

（每个接口一行表格 + 一行签名；禁止写实现体。非 HTTP 接口——CLI 参数、事件、函数——沿用这四列的含义改写表头，如「参数 | 取值 | 产物 | 错误码」；表头改了就行，不用在文档里说明）

| 接口名 | 方法与路径 | 入参 | 出参 | 错误码 |
|---|---|---|---|---|
| 创建导出任务 | POST /api/exports | orderId, format | taskId | 400/409 |

签名：`ExportTask createExport(String orderId, Format fmt)`

## 数据库设计

（表结构表格 + erDiagram + 索引与迁移说明；码值列给码值表，格式见 coding-standards.md）

**t_export_task**

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | BIGINT | PK | |
| order_id | BIGINT | IDX | |

```mermaid
erDiagram
    T_EXPORT_TASK ||--o{ T_EXPORT_FILE : produces
```

迁移：新增表 t_export_task；t_order 不改动。

## 缓存设计

（缓存什么 / 键规约 / TTL / 失效策略 / 一致性级别；无缓存层则停用本节）

缓存什么：导出任务进度（读多写少）。键 `demo:export:progress:{taskId}`；TTL 30 分钟；任务到终态后主动删除；进度允许落后一次轮询，一致性要求低。

## 非功能性设计

（容量按 QPS / 行数 / 存储增长估量级；性能给接口 P99 预算与慢路径规避；安全覆盖鉴权 / 越权 / 敏感数据 / 注入面；可观测给关键指标、日志与告警阈值）

**容量**：每天导出任务 ≤ 1 万次，单次 ≤ 10 万行。

**性能**：创建任务接口 P99 ≤ 200ms；文件生成走异步，不占请求线程。

**安全**：仅本租户可查询与下载；导出文件 24 小时后过期删除。

**可观测**：导出成功率与平均耗时埋点；失败率 > 5% 告警。

## 灰度与回滚

（开关 / 分级放量 / 回滚步骤 / 数据回滚；不适用则停用本节）

按租户白名单灰度开启；回滚即关闭开关，已创建的导出任务照常跑完，t_export_task 不回滚。

## TDD 测试用例

（TC-xxx 编号；覆盖核心路径 + 边界 + 异常；建议覆盖非功能场景；实现阶段先写这些用例再写实现）

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 正常创建导出 | 订单存在 | 创建任务 | 返回 taskId，状态 PENDING | 核心逻辑说明 |
| TC-002 | 边界：数据量为 0 | 订单无明细 | 创建任务 | 直接 DONE，文件为空 | 核心逻辑说明 |
| TC-003 | 异常：重试耗尽 | 任务失败 3 次 | 第 4 次执行 | 终态 FAILED，触发告警 | 核心逻辑说明 |

## 决策与 ADR 索引

（每个已答的设计问题一行、关联问题填 Q 编号——拷问时用户拍过的板都要能在文档里找到出处，dd.py check 对账；`--mode single` 下全部已答问题都在这里；没写 ADR 的行 ADR 列填 — 即可，不必解释为什么没写；一份 ADR 都没有时不建表也行，几行列表、每条设计决策带它的问题编号）

| ADR | 标题 | 关联问题 |
|---|---|---|
| ADR-0001 | 导出走异步任务 | Q001 |
| — | 导出任务表独立建表 | Q002 |
````

## ADR 模板（<out_dir>/adr/NNNN-slug.md，路径由 dd.py q-answer --adr 分配）

````markdown
# <短标题>

<1-3 句：上下文是什么、决定了什么、为什么。一个 ADR 可以只有这一段。>
````

可选段（确有价值才加；`Status` 可取 `proposed | accepted | deprecated | superseded by ADR-NNNN`）：

````markdown
Status: accepted

## Considered Options
- 方案 A：……（弃：……）
- 方案 B：……

## Consequences
- 正面：……
- 负面/代价：……
````

写 ADR 的准入三重门（全中才写，否则决策只进决策表）：**难逆转**（事后改主意代价大）/ **无上下文会困惑**（未来读者会问"为什么这么做"）/ **真实权衡**（存在真实备选且因具体理由选了它）。

常见够格写 ADR 的七类决策（标尺参考）：
- **架构形态**：如写模型事件溯源 + 读模型投影到关系库。
- **上下文/服务间集成模式**：如两模块走领域事件异步解耦而非同步 HTTP。
- **强锁定技术选型**：数据库、消息总线、鉴权方案、部署目标等更换成本极高的选型（普通工具库不写）。
- **边界与明确不做**：某类数据归属某模块、其他模块仅按 ID 引用等显式边界。
- **刻意偏离常规路径**：如手写 SQL 而不用 ORM——防止后来者误以为失误而"修回去"。
- **代码里看不出的外部约束**：合规要求、合作方 SLA 上限等硬约束。
- **非显而易见的被拒方案**：曾经认真评估并因细微原因否决的备选，防止半年后反复重提。

## check 门禁码速查

`dd.py check` 的每一行输出都是 `[级别] 码: 说明` 并带修复指引；码的含义汇总在这里（脚本里的码增减由测试锁定，这张表不会漂移）。

| 码 | 级别 | 含义 | 怎么修 |
|---|---|---|---|
| `section-missing` / `section-empty` / `section-skeleton` | FAIL | 缺章节 / 章节空白 / 只有模板指引或空表 | 按骨架补实质内容；确不需要就 `dd.py manifest --disable <id>` |
| `fence-imbalance` | FAIL | 代码围栏没闭合 | 补闭合围栏（与开启围栏同字符、不短于它） |
| `mermaid-type` / `mermaid-empty` | FAIL | 图型不在白名单 / 空图 | 换成 flowchart / sequenceDiagram / classDiagram / stateDiagram / erDiagram |
| `mermaid-none` / `mermaid-complex` / `code-block-long` | WARN | 设计文档没有图 / 单图超 15 节点或 25 边 / 非 mermaid 代码块超 15 行 | 核心逻辑配图；大图按子域拆；实现代码移出文档（接口用表格） |
| `placeholder` | FAIL | 占位符残留（dd.py `PLACEHOLDERS` 列表：待办类标记、模板省略号、`<特性名>` 这类尖括号占位） | 换成实质内容 |
| `unresolved-marker` / `deferred-marker` | FAIL | 文中有 `[未决:Qxxx]` / 设计文档里有 `[延期:Qxxx]` | 先 `q-answer` 答掉，或 `--drop` 裁剪 |
| `deferred-reconcile` | FAIL | 分析文档的延期标记与台账对不上 | 台账里延期的逐条 `[延期:Qxxx]` 标注；已答的删掉标记 |
| `decision-coverage` / `decision-dangling` | FAIL（已确认文档降为 WARN） | 已答问题没在文档出现 / 文档引用了台账没有的问题编号 | 决策表或「决策与 ADR 索引」补行；删掉编造的行 |
| `status-line` | FAIL | 状态行缺失或与台账不一致 | 别手改状态行；确认意图仍在时重跑 `confirm` 自愈 |
| `confirmed-drift` | FAIL | 已确认文档的正文被改过 | `dd.py reopen --doc <d> --reason` 后修订并重新 confirm |
| `fingerprint-missing` | WARN | 已确认文档没有内容指纹（旧台账） | reopen 后重新 confirm |
| `adr-ref` / `adr-file` | FAIL | 引用的 ADR 文件不存在 / 分配了 ADR 但文件没写、或没被任何决策表引用 | 按分配路径补写 ADR，并在决策表或索引里引用 |
| `net-call-table` / `net-call-db` / `net-call-cache` | FAIL | 缺网络调用清单表 / 启用了数据库、缓存章节却没有对应类型的条目 | 在 `### 网络调用清单` 补行 |
| `net-call-sequence` | FAIL | 清单里的目标没在 sequenceDiagram 里画出调用 | 作为独立 participant 画出调用箭头 |
| `net-call-unlisted` | FAIL | mermaid 图里出现了没登记的中间件 | 在清单补一行 |
| `net-call-hint` | WARN | 行文提到中间件，清单和图里都没有 | 是真实调用就登记并画出 |
| `tc-section-dangling` | FAIL（已确认文档降为 WARN） | TDD 用例的「对应设计章节」指向本文档没有的标题（标题后带括号补注也算对上） | 填本文档里真实的 H2 / H3 标题，多个用「、」分隔 |
| `glossary-avoid` | WARN | 术语表 `_Avoid_` 登记的别名又出现在正文（子串命中，常用词会误伤，所以只提醒） | 一个概念只用规范词；别名是常用词时别把它列进 _Avoid_ |
| `state-code-mismatch` | WARN | 状态图里的状态没出现在任何码值表 | 状态机与码值表用同一批枚举名 |
| `er-table-missing` | WARN | 「数据库设计」里定义的表没出现在 erDiagram | 表结构表格与图对齐 |
| `decision-fidelity` | WARN | 决策表某行的文本与台账答案几乎不重叠 | 核对是否写成了推荐答案、或把用户的改推荐写反 |
| `open-questions` / `design-prereq` / `design-grilling` | FAIL | 还有 open 问题 / 设计文档前置不满足（analysis 未确认、有 open 或延期、阶段不到位） | 按 next_step 回流处理 |
| `doc-missing` / `doc-read` | FAIL | 文档不存在 / 不是 UTF-8 | 按骨架创建，或另存为 UTF-8 |
