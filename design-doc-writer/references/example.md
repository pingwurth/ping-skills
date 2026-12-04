# 完整范例：订单导出（小特性，full 模式，shape=api）

两份文档和一条 ADR 原样就能通过 dd.py 的全部门禁（零 FAIL、零 WARN，由 `tests/test_templates.py` 锁定）。写文档前通读一遍，对齐详略程度，尤其是三件事：

- 每个已答问题都能在文档里找到出处（需求问题在决策表，设计问题在决策与 ADR 索引），没有凭空写出的决策行。
- 网络调用清单与 sequenceDiagram 一一对应，图里画的中间件都登记了。
- 章节里是实质内容，不是照抄的模板指引。
- 读起来像写给同事的文档：不解释自己为什么调整了模板，不为凑格式写套话。

台账里有 6 个问题：Q001~Q004 是需求拷问（`stage=requirements`），Q005~Q006 是设计拷问（`stage=design`）。Q001 过了 ADR 三重门（难逆转 / 无上下文会困惑 / 真实权衡）。

## 需求分析文档（docs/design/order-export/requirements-analysis.md）

````markdown
# 订单导出 需求分析

状态: Draft

> 让运营自助导出订单明细，不再找开发跑 SQL；10 万行以内的导出 5 分钟内可下载。

## 背景与目标

运营每周要给财务提供订单明细，目前靠开发手工导出，平均等待半天，占用研发人力。

可度量目标：
- 运营自助完成导出，全程不需要研发介入
- 10 万行以内的导出 5 分钟内可下载

## 范围：IN 与 OUT

| IN（本期做） | OUT（明确不做 / 后续迭代） |
|---|---|
| 按时间范围与订单状态筛选后导出 CSV | Excel / PDF：需求方只有一位运营，先验证使用频率（Q003） |
| 异步生成、站内下载 | 定时订阅推送：没有明确需求方 |

## 现状与事实调研

知识库模式：primary 为 codegraph。以下事实来自 codegraph_explore 与直接读码。

- 事实：`src/jobs/` 已有 3 个异步任务，统一经 `JobRunner` 提交与领取（出处：codegraph_explore `JobRunner`）
- 事实：订单表 `t_order` 已有 `created_at`、`status` 列及对应索引（出处：`schema/order.sql`）
- 事实：对象存储已有 `ObjectStorageClient.put()`，按租户分目录（出处：直接读码）

## 术语表

**导出任务**:
一次异步生成导出文件的生命周期单元，从创建到进入终态。
_Avoid_: 导出 job（工程师口语里的叫法）

**导出文件**:
导出任务成功后落在对象存储里的一个 CSV 对象。

## 决策表

| 问题ID | 问题 | 决策 | 依据 | ADR |
|---|---|---|---|---|
| Q001 | 同步导出还是异步任务 | 异步任务 | 数据量可达 10 万行，同步必超网关 30s 超时 | ADR-0001 |
| Q002 | 本期支持哪些格式 | 仅 CSV | 运营只做二次统计，表格软件可直接打开 | — |
| Q003 | Excel / PDF 要不要做 | 裁出本期范围 | 需求方只有一位运营，先看使用频率 | — |
| Q004 | 导出文件保留多久 | 24 小时 | 含订单金额，缩短留存降低泄露面 | — |

## 未决与延期

本期无延期问题；Q003 的取舍见「范围：IN 与 OUT」。
````

## 详细设计文档（docs/design/order-export/design.md）

````markdown
# 订单导出 详细设计

状态: Draft

## 功能概述

本特性让运营按条件发起订单明细导出，系统异步生成 CSV 文件供站内下载。

- 特性点：发起导出、查询进度、下载文件、过期清理
- 架构总览：

```mermaid
flowchart TD
    U[运营人员] --> API[导出 API]
    API --> DB[(订单库)]
    API --> JOB[JobRunner 队列]
    JOB --> W[导出任务 Worker]
    W --> DB
    W --> OSS[(对象存储)]
```

## 核心逻辑说明

### 网络调用清单

| 调用方 | 目标（participant） | 类型 | 调用说明 |
|---|---|---|---|
| ExportService | MySQL | DB | 创建导出任务、查询订单明细、回写任务状态 |
| ExportWorker | ObjectStorage | 对象存储 | 上传导出文件 |

本特性不使用缓存（进度以任务表为准），异步领取复用既有 JobRunner。

### 创建导出任务

运营发起导出时，API 只校验条件并落库任务，文件随后异步生成：

```mermaid
sequenceDiagram
    participant U as 运营人员
    participant API as 导出 API
    participant DB as MySQL
    U->>API: POST /api/v1/export-tasks
    API->>DB: 校验时间范围并 INSERT t_export_task
    DB-->>API: taskId
    API-->>U: 返回 taskId（状态 PENDING）
```

接口立即返回 taskId，不等文件生成。

### 执行导出任务

```mermaid
sequenceDiagram
    participant W as ExportWorker
    participant DB as MySQL
    participant OSS as ObjectStorage
    W->>DB: 领取 PENDING 任务并查询订单明细
    W->>OSS: 上传 CSV 文件
    W->>DB: 回写任务状态与文件路径
```

文件路径只在 DONE 时写入，FAILED 的任务没有可下载文件。

### 导出任务状态机

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING: Worker 领取
    RUNNING --> DONE: 文件上传成功
    RUNNING --> FAILED: 失败且重试满 3 次
    DONE --> EXPIRED: 保留 24 小时后清理
```

EXPIRED 是文件被清理后的终态，任务记录保留以便审计。

## 接口设计

| 接口名 | 方法与路径 | 入参 | 出参 | 错误码 |
|---|---|---|---|---|
| 创建导出任务 | POST /api/v1/export-tasks | startTime, endTime, status[] | taskId | 400 / 409 |
| 查询导出任务 | GET /api/v1/export-tasks/{taskId} | taskId | status, downloadUrl | 404 |
| 下载导出文件 | GET /api/v1/export-tasks/{taskId}/download | taskId | 文件流 | 404 / 410 |

签名：`ExportTaskVO createExportTask(ExportCreateCmd cmd)`

## 数据库设计

**t_export_task**

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | BIGINT | PK | |
| tenant_id | BIGINT | IDX | 租户 |
| status | TINYINT | | 码值见下表 |
| file_path | VARCHAR(512) | | 对象存储路径，DONE 后写入 |
| created_at | DATETIME | | |

| 码值 | 枚举名 | 含义 | 备注 |
|---|---|---|---|
| 0 | PENDING | 待处理 | 初始态，创建即入 |
| 1 | RUNNING | 处理中 | Worker 领取时置入 |
| 2 | DONE | 已完成 | 文件可下载，保留 24 小时 |
| 3 | FAILED | 失败 | 终态；重试满 3 次置入 |
| 4 | EXPIRED | 已过期 | 终态；文件已清理 |

```mermaid
erDiagram
    T_EXPORT_TASK {
        bigint id PK
        bigint tenant_id
        tinyint status
        varchar file_path
        datetime created_at
    }
```

迁移：新增表 t_export_task；t_order 不改动。

## 非功能性设计

**容量**：每天导出任务不超过 1 万次，单次最多 10 万行。

**性能**：创建任务接口 P99 不超过 200ms；文件生成走异步，不占请求线程。

**安全**：仅本租户可查询与下载；下载地址在文件过期后返回 410。

**可观测**：导出成功率与平均耗时埋点；失败率超过 5% 告警。

## TDD 测试用例

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 正常创建导出 | 订单存在 | 创建任务 | 返回 taskId，状态 PENDING | 核心逻辑说明 |
| TC-002 | 边界：无匹配订单 | 时间范围内无订单 | 任务执行 | 直接 DONE，文件只有表头 | 核心逻辑说明 |
| TC-003 | 异常：重试耗尽 | 上传连续失败 3 次 | 第 3 次失败后 | 终态 FAILED，触发告警 | 核心逻辑说明 |
| TC-004 | 越权下载 | 任务属于其他租户 | 下载 | 404，不返回文件地址 | 非功能性设计 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| ADR-0001 | 导出走异步任务 | Q001 |
| — | 任务领取复用 JobRunner，不引入新队列 | Q005 |
| — | 导出任务独立建表 t_export_task | Q006 |
````

## ADR-0001（docs/adr/0001-async-export.md）

````markdown
# 导出走异步任务

数据量可达 10 万行，同步导出必超网关 30s 超时，所以走异步任务：接口只创建任务并立即返回，文件由 Worker 生成后供站内下载。日后再有人想把导出改回同步接口，先看这里。
````
