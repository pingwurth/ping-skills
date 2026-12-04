# UML 图规约（mermaid 内嵌 markdown）

## 选型表：哪种逻辑用哪种图

| 逻辑类型 | 图型 | 例 |
|---|---|---|
| 流程/编排/分支判定 | `flowchart TD` | 请求处理主流程、审批流 |
| 跨模块/跨系统调用时序 | `sequenceDiagram` | 前端↔API↔任务↔存储 的协作 |
| 领域模型/类型关系 | `classDiagram` | 聚合根与值对象 |
| 状态机/生命周期 | `stateDiagram-v2` | 订单状态、任务状态机 |
| 数据库表关系 | `erDiagram` | 表间外键与基数 |

明确不用 mindmap / gantt / pie / gitGraph 承载逻辑设计（check 门禁图类型白名单会 FAIL）。

## 风格规约

- **图前一句引导**：这张图回答什么问题（"下图说明导出任务从创建到终态的状态流转"）。
- **图后一句结论**：读者该从中带走什么（"失败最多重试 3 次后终态 FAILED"）。
- 节点 id 用 ascii（`A`、`SVC`、`T_TASK`），**标签用中文**：`A[异步任务]`。
- 相关角色/阶段用 `subgraph` 分组；flowchart 主方向 `TD`（步骤多而窄优于宽而扁）。
- 单张 sequenceDiagram 参与方建议 ≤8；超过按子流程拆分为多张 `sequenceDiagram`，**禁止合并或省略任何网络调用参与方（关联系统接口、远程 RPC/HTTP、数据库、Redis、MQ 等中间件）**。
- 边上标注关键条件/事件（`RUNNING --> FAILED: 失败(重试≤3)`）。

## 网络调用必画规约（dd.py check 硬门禁）

- **全量覆盖**：设计中涉及的每一项外部网络调用（关联系统接口、远程 RPC/HTTP、数据库、Redis、MQ、对象存储等中间件）都必须先登记在 `## 核心逻辑说明` 下的 `### 网络调用清单` 表，并在至少一张 `sequenceDiagram` 中作为独立 `participant` 且带真实调用箭头体现；缺漏即门禁 FAIL。
- **参与方对齐**：清单的「目标」列须与 `sequenceDiagram` 中的 `participant <id>` 或 `as <名称>` 一致。
- **标准示例**：

```mermaid
sequenceDiagram
    participant API as 导出 API
    participant SVC as ExportService
    participant ORD as OrderAPI
    participant DB as MySQL
    participant REDIS as Redis
    participant MQ as Kafka
    API->>SVC: 创建导出任务
    SVC->>ORD: 查询订单明细 (RPC)
    ORD-->>SVC: 订单数据
    SVC->>DB: INSERT t_export_task
    SVC->>REDIS: SET export:progress:{id}
    SVC-)MQ: 发送导出任务事件
    SVC-->>API: taskId
```

## 复杂度上限（与 dd.py check WARN 阈值一致）

- 单图 ≤15 节点、≤25 边（脚本粗估，超限 WARN 不 FAIL）。
- 超限就拆：一个子域一张图，每张图只回答一个问题。
- 一份设计文档至少核心逻辑节配一张图；全是文字的核心逻辑说明通常意味着没想清楚。

## 与"不堆砌代码"的边界

- 接口设计：表格 + 一行签名，不写实现体。
- 数据库设计：表结构表格 + erDiagram，不贴整段 DDL（索引/字符集等关键约束写进表格说明列）。
- 算法必要处可用 ≤10 行伪代码 + 一句说明；除此之外禁止出现实现代码（check 门禁会对 >15 行的非 mermaid 代码块发 `code-block-long` WARN）。
- 判断标准：文档是给"要实现的人"看的契约，不是实现本身——看图能懂意图，看表能懂边界。
