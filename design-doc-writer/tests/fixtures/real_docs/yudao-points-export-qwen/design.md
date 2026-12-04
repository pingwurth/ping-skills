# 会员积分记录导出 详细设计

状态: Confirmed

## 功能概述

运营在管理后台积分记录页按条件（时间范围必填，会员编号/昵称/业务类型/标题选填）发起导出，系统异步生成单个 Excel 文件，创建人在后台任务弹窗里查看进度并下载；文件保留 7 天后自动清理。

- 特性点：创建导出任务（每用户 1 个进行中）、Redis Stream 异步执行（id 游标分批 + Fesod 分批写）、本人任务分页与短时效下载、超时兜底与过期清理、分页列表补齐时间范围筛选
- 架构总览：

```mermaid
flowchart TD
    U[运营人员] --> FE[admin-vue3 积分记录页]
    FE --> API[member 导出接口]
    API --> DB[(MySQL)]
    API --> MQ[(Redis Stream)]
    MQ --> W[导出消费者]
    W --> DB
    W --> FILE[infra FileApi]
    J[member 定时任务] --> DB
    J --> FILE
```

## UI 与页面交互

前端在外部 admin-vue3 仓库（Vue3 + element-plus）照本节契约实现，本仓不交付前端代码。

| 页面/组件 | 作用 | 关键状态（加载/空/错误） | 权限 |
|---|---|---|---|
| 积分记录页（既有） | 筛选区新增时间范围选择器；顶部新增「导出」按钮，携带当前筛选打开弹窗 | 无导出权限时按钮隐藏（v-hasPermi） | point:record:query、point:record:export |
| 导出任务弹窗 ExportTaskDialog（新增） | 上半部：新建导出表单（回显当前筛选，时间范围必填）；下半部：本人任务列表（状态/行数/创建时间/失败原因/下载按钮） | 加载：列表 loading；空：提示暂无导出任务；错误：Toast 可重试；仅 DONE 行显示下载按钮，FAILED 行展示失败原因 | point:record:export |

关键交互：点击「导出」打开弹窗并立即拉取任务列表；提交新建表单后刷新列表，弹窗打开期间每 5 秒轮询任务分页接口，关闭即停止；点击下载先调下载地址接口，再用返回的 URL 打开下载。已有进行中任务时提交表单，后端报错「已有进行中的导出任务」，前端 Toast 提示。

## 核心逻辑说明

### 网络调用清单

| 调用方 | 目标（participant） | 类型 | 调用说明 |
|---|---|---|---|
| MemberPointExportTaskService | MySQL | DB | 创建/查询导出任务、COUNT 预检、分批查询积分记录、回写状态 |
| MemberPointExportTaskService | Redis | MQ | XADD 导出消息（stream key：member.point.export） |
| MemberPointExportConsumer | Redis | MQ | XREADGROUP 领取消息、XACK 确认 |
| MemberPointExportConsumer | MySQL | DB | CAS 领取任务、id 游标分批查询、回写 DONE/FAILED |
| MemberPointExportConsumer | FileApi | RPC | 新增 octet-stream 流式上传 RPC，返回文件 URL |
| MemberPointExportTaskService | FileApi | RPC | 既有 presignGetUrl 签发短时效下载地址 |
| MemberPointExportTaskJob | MySQL | DB | 超时兜底扫描、过期任务扫描与置 EXPIRED |
| MemberPointExportTaskJob | FileApi | RPC | 新增 deleteFileByUrl RPC 物理删除过期文件 |

本特性不使用缓存（任务进度以任务表为准）；异步通道复用 member 既有 mq starter（消费组、手动 ack、pending 超 5 分钟重投均已就绪），零新增依赖。

### 创建导出任务

接口只做校验与落库，文件随后异步生成，立即返回 taskId：

```mermaid
sequenceDiagram
    participant U as 运营人员
    participant API as MemberPointExportTaskService
    participant DB as MySQL
    participant MQ as Redis
    U->>API: 创建导出（时间范围必填，跨度≤1年）
    API->>DB: 查本人进行中任务数（creator + PENDING/RUNNING）
    API->>DB: COUNT 预检匹配行数（≤100万）
    API->>DB: INSERT member_point_export_task（PENDING，条件JSON）
    API->>MQ: XADD member.point.export（taskId）
    API-->>U: 返回 taskId
```

校验顺序：时间范围必填且跨度 ≤1 年 → 本人进行中任务数 <1 → COUNT ≤100 万行，任一不满足返回对应业务码。筛选条件（createTime/userId/nickname/bizType/title）以 JSON 存入 export_condition 列，执行时还原，保证与列表同口径。

### 执行导出任务

消费者按 id 游标分批查询、Fesod ExcelWriter 分批追加写临时文件，内存上界为单批 5000 行：

```mermaid
sequenceDiagram
    participant MQ as Redis
    participant W as MemberPointExportConsumer
    participant DB as MySQL
    participant FILE as FileApi
    MQ->>W: XREADGROUP 领取导出消息
    W->>DB: CAS 领取（仅 PENDING→RUNNING）
    loop id 游标分批，每批 5000 行
        W->>DB: SELECT member_point_record WHERE id>cursor LIMIT 5000
        W->>W: 昵称补齐 + Fesod 追加写临时文件
    end
    W->>FILE: octet-stream 流式上传临时文件
    FILE-->>W: 文件 URL
    W->>DB: 回写 DONE + file_url + row_count + finish_time
    W->>MQ: XACK 确认消息
```

要点：CAS 领取失败（任务非 PENDING）说明消息重投重复消费，直接 XACK 返回，保证幂等；nickname 筛选先经 MemberUserService 解析为 userIds 集合（复用现有分页逻辑，集合为空直接 DONE、0 行）；导出列与列表 RespVO 一致（记录编号/会员编号/昵称/业务编号/业务类型字典文本/标题/描述/变动积分/变动后积分/创建时间），Long 列注册字符串转换器防精度丢失；任一环节异常置 FAILED + fail_reason，仍 XACK（不自动重试，由用户重新发起）；临时文件用 FileUtils.createTempFile()，finally 中删除。

### 下载导出文件

member 侧完成鉴权后签发短时效地址，不暴露 infra 的免鉴权下载口作为入口：

```mermaid
sequenceDiagram
    participant U as 运营人员
    participant API as MemberPointExportTaskService
    participant DB as MySQL
    participant FILE as FileApi
    U->>API: GET download-url?id
    API->>DB: 查任务（creator=本人，否则按不存在返回）
    API->>FILE: presignGetUrl(fileUrl, 600秒)
    FILE-->>API: 预签名 URL（失败或不支持预签名则回退原 URL）
    API-->>U: 下载地址
```

状态校验：非 DONE 且非 EXPIRED 返回「任务未完成」；EXPIRED 返回「文件已过期清理」。预签名有效期 600 秒，回退语义与既有 presignGetUrlQuietly 一致。

### 兜底与过期清理

member 内 @Scheduled 定时任务（mq starter 已启用调度），低频场景无需引入新调度组件：

```mermaid
sequenceDiagram
    participant J as MemberPointExportTaskJob
    participant DB as MySQL
    participant FILE as FileApi
    J->>DB: RUNNING 且 update_time 超 30 分钟 → FAILED（超时兜底）
    J->>DB: 查 DONE 且 finish_time 超 7 天的任务
    J->>FILE: deleteFileByUrl(fileUrl) 物理删除
    J->>DB: 删除成功后置 EXPIRED
```

删除 RPC 失败的任务保持 DONE，下一轮重试，避免置 EXPIRED 后遗留孤儿文件；deleteFileByUrl 对不存在的 URL 幂等返回成功。超时兜底覆盖进程崩溃后永久卡死的任务；PENDING 任务的消息可靠性由 mq starter 的 pending 重投保障。

### 导出任务状态机

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING: 消费者 CAS 领取
    RUNNING --> DONE: 文件上传成功
    RUNNING --> FAILED: 执行异常 / 超 30 分钟兜底
    DONE --> EXPIRED: 完成满 7 天清理
```

FAILED、EXPIRED 为终态；任务记录不物理删除，保留审计。

## 接口设计

管理后台接口挂在既有 MemberPointRecordController 同域路径下，响应统一 CommonResult 包络（HTTP 200 + 业务码）；权限串沿用本模块 point:record:* 特例风格。

| 接口名 | 方法与路径 | 入参 | 出参 | 错误码 |
|---|---|---|---|---|
| 创建导出任务 | POST /admin-api/member/point/record/export | createTime[2] 必填、userId、nickname、bizType、title | taskId | 1_004_008_001 / 1_004_008_005 / 1_004_008_006 / 400 |
| 导出任务分页 | GET /admin-api/member/point/record/export/page | pageNo、pageSize（仅本人任务） | 分页：id、status、rowCount、failReason、createTime、finishTime | — |
| 获取下载地址 | GET /admin-api/member/point/record/export/download-url | id | url（600 秒时效） | 1_004_008_002 / 1_004_008_003 / 1_004_008_004 |
| 积分记录分页（既有，改） | GET /admin-api/member/point/record/page | 新增 createTime[2]，其余不变 | 不变 | — |

签名：`Long createExportTask(MemberPointRecordExportReqVO reqVO)`、`PageResult<MemberPointExportTaskRespVO> getExportTaskPage(PageParam pageParam)`、`String getExportFileUrl(Long id)`。三个新接口均 `@PreAuthorize("@ss.hasPermission('point:record:export')")`。

新增错误码（ErrorCodeConstants，沿用 1_004_008_xxx 段）：

| 码值 | 常量名 | 含义 |
|---|---|---|
| 1_004_008_001 | POINT_EXPORT_TASK_COUNT_LIMIT | 已有进行中的导出任务，请等待完成 |
| 1_004_008_002 | POINT_EXPORT_TASK_NOT_EXISTS | 导出任务不存在（含非本人任务，不泄露存在性） |
| 1_004_008_003 | POINT_EXPORT_TASK_NOT_DONE | 导出任务未完成，暂不可下载 |
| 1_004_008_004 | POINT_EXPORT_TASK_EXPIRED | 导出文件已过期清理 |
| 1_004_008_005 | POINT_EXPORT_TIME_SPAN_EXCEED | 导出时间跨度不能超过 1 年 |
| 1_004_008_006 | POINT_EXPORT_ROW_LIMIT | 导出数据超过 100 万行上限，请缩小时间范围 |

infra 侧 RPC 契约（FileApi 新增 2 个方法，member 的 RpcConfiguration 远程调用白名单追加 FileApi.class）：

| 接口名 | 方法与路径 | 入参 | 出参 | 错误码 |
|---|---|---|---|---|
| 流式上传文件（新增） | POST /rpc-api/infra/file/create-stream | query：name、directory、type；body：application/octet-stream 原始字节 | 文件 URL | infra 文件既有业务码 |
| 按 URL 删除文件（新增） | DELETE /rpc-api/infra/file/delete-by-url | url | Boolean（URL 不存在幂等返回 true） | infra 文件既有业务码 |
| 预签名下载地址（既有） | GET /rpc-api/infra/file/presigned-url | url、expirationSeconds | 预签名 URL | 失败回退原 URL |

签名：`CommonResult<String> createFileStream(String name, String directory, String type, InputStream content, long size)`（RPC 客户端需配置 octet-stream 编码器，infra 侧委托既有 FileService.createFile(InputStream, size, ...)）、`CommonResult<Boolean> deleteFileByUrl(String url)`（infra 侧 FileMapper 补按 URL 查询后委托既有 FileService.deleteFile）。

## 数据库设计

**member_point_export_task**（新增，member 库；审计列与租户列遵循 BaseDO 惯例）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | BIGINT | PK 自增 | |
| export_condition | VARCHAR(1024) | NOT NULL | 筛选条件 JSON：createTime 起止、userId、nickname、bizType、title |
| status | TINYINT | NOT NULL 默认 0 | 码值见下表 |
| row_count | INT | | 导出行数，DONE 时写入 |
| file_url | VARCHAR(1024) | | infra 文件 URL，DONE 时写入 |
| fail_reason | VARCHAR(512) | | FAILED 时写入 |
| finish_time | DATETIME | | 进入 DONE/FAILED 时写入，过期清理依据 |
| creator / updater | VARCHAR(64) | | BaseDO；creator 即任务归属人 |
| create_time / update_time | DATETIME | | BaseDO；update_time 兼作 RUNNING 超时判定依据 |
| deleted | BIT | | BaseDO 逻辑删除 |
| tenant_id | BIGINT | | 租户拦截器自动注入 |

status 码值表（初始态 PENDING；终态 FAILED、EXPIRED）：

| 码值 | 枚举名 | 含义 | 备注 |
|---|---|---|---|
| 0 | PENDING | 待处理 | 初始态，创建即入 |
| 1 | RUNNING | 生成中 | 消费者 CAS 领取时置入 |
| 2 | DONE | 已完成 | 文件可下载，保留 7 天 |
| 3 | FAILED | 失败 | 终态；执行异常或超 30 分钟兜底置入 |
| 4 | EXPIRED | 已过期 | 终态；文件已物理删除 |
| 5-9 | — | （预留） | 扩容用，不分配 |

索引：`idx_member_point_export_task_creator_status (creator, status)` 支撑每用户进行中计数与本人分页；`idx_member_point_export_task_status_finish_time (status, finish_time)` 支撑兜底与清理扫描。

**member_point_record**（既有，不改列，补二级索引）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | BIGINT | PK | 游标分批依据 |
| user_id | BIGINT | 新增索引 | 会员编号筛选 |
| biz_type | TINYINT | | 业务类型，字典 member_point_biz_type |
| point / total_point | INT | | 变动积分 / 变动后积分 |
| create_time | DATETIME | 新增索引 | 时间范围筛选 |

```mermaid
erDiagram
    MEMBER_POINT_EXPORT_TASK {
        bigint id PK
        varchar export_condition
        tinyint status
        varchar file_url
        datetime finish_time
    }
    MEMBER_POINT_RECORD {
        bigint id PK
        bigint user_id
        tinyint biz_type
        int point
        datetime create_time
    }
```

两表无外键：导出任务按 export_condition 查询积分记录，单向读取。

迁移：新增表 member_point_export_task；member_point_record 新增 `idx_member_point_record_tenant_create_time (tenant_id, create_time)`（时间范围必填，主扫描路径）与 `idx_member_point_record_user_id_create_time (user_id, create_time)`（指定会员时的高选择性路径）；H2 测试脚本 create_tables.sql 同步新表与索引；生产 MySQL DDL 不在仓库，上线时由 DBA 执行。

## 非功能性设计

**容量**：每天 ≤20 次导出；单文件 ≤100 万行（约 60MB）；7 天保留期存储峰值约 8.4GB，过期物理删除兜住增长。

**性能**：创建接口 P99 ≤500ms（含 COUNT 预检，走新增时间索引）；100 万行生成 ≤10 分钟（5000 行/批 × 200 批，游标查询恒走主键）；执行内存上界为单批 5000 行对象 + Fesod 流式写盘，临时文件上传后立即删除，不整文件驻留内存。

**安全**：租户拦截器隔离；任务仅创建人可见可下载，非本人按不存在返回（不泄露存在性）；三个新接口均校验 point:record:export 权限；下载地址 600 秒时效；导出文件含会员昵称与积分数据，7 天后物理删除。

**可观测**：创建/领取/完成/失败各环节记录 taskId、rowCount、耗时日志；超时兜底命中数与清理失败数接入既有日志告警，出现即说明有任务异常或 infra 删除链路故障。

## 灰度与回滚

无新增配置开关。灰度即权限点放量：先只给目标运营角色授予 point:record:export，验证后扩大授权。回滚：回收权限点、前端隐藏导出入口即可止血；新表与新接口独立，不影响既有积分记录查询；执行中的任务自然跑完，数据无需回滚。infra 新增的两个 RPC 为纯增量，回滚 member 侧后无调用方，可保留。

## TDD 测试用例

沿用 BaseDbUnitTest + H2 脚本、@MockBean 隔离 RPC 与消息发送的既有测试惯例。

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 正常创建导出 | 登录用户无进行中任务，条件匹配 100 行 | 创建导出 | 返回 taskId，任务 PENDING，发出导出消息 | 创建导出任务 |
| TC-002 | 重复提交拦截 | 本人已有 PENDING 任务 | 再次创建 | 报 1_004_008_001，不新增任务 | 创建导出任务 |
| TC-003 | 时间跨度超限 | createTime 跨度 13 个月 | 创建导出 | 报 1_004_008_005 | 创建导出任务 |
| TC-004 | 行数超限预检 | 条件匹配 100 万零 1 行 | 创建导出 | 报 1_004_008_006 | 创建导出任务 |
| TC-005 | 正常执行 | PENDING 任务，匹配 12000 行 | 消费消息 | DONE，rowCount=12000，file_url 非空，分 3 批查询 | 执行导出任务 |
| TC-006 | 边界：0 行匹配 | 时间范围内无记录 | 消费消息 | DONE，rowCount=0，文件仅表头 | 执行导出任务 |
| TC-007 | 重复消费幂等 | 任务已 RUNNING | 重投消息再次消费 | CAS 失败直接确认，不重复生成文件 | 执行导出任务 |
| TC-008 | 执行异常 | 上传 RPC 抛异常 | 消费消息 | FAILED + fail_reason，消息被确认 | 执行导出任务 |
| TC-009 | 越权下载 | 任务属于其他创建人 | 获取下载地址 | 报 1_004_008_002 | 下载导出文件 |
| TC-010 | 未完成下载 | 任务 RUNNING | 获取下载地址 | 报 1_004_008_003 | 下载导出文件 |
| TC-011 | 过期下载 | 任务 EXPIRED | 获取下载地址 | 报 1_004_008_004 | 下载导出文件 |
| TC-012 | 超时兜底 | RUNNING 且 update_time 距今 31 分钟 | 定时扫描 | 置 FAILED | 兜底与过期清理 |
| TC-013 | 过期清理 | DONE 且 finish_time 距今 8 天 | 定时清理 | 调 deleteFileByUrl 后置 EXPIRED；删除失败则保持 DONE | 兜底与过期清理 |
| TC-014 | 租户隔离 | 任务属于其他租户 | 分页/下载 | 查不到，报 1_004_008_002 | 非功能性设计 |
| TC-015 | 列表时间筛选 | 记录分布在范围内外 | 分页接口带 createTime | 仅返回范围内记录，与导出同口径 | 接口设计 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| ADR-0001 | 异步执行走 Redis Stream，复用 mq starter 零新增依赖 | Q007 |
| — | member 独立建表 member_point_export_task，不做通用导出中心 | Q008 |
| ADR-0002 | 单文件导出，新增 octet-stream 流式上传 RPC | Q009 |
| — | 下载走 member 侧接口，校验任务归属创建人与状态后调 FileApi.presignGetUrl 签发短时效下载地址，不支持预签名的存储回退原 URL 直链 | Q010 |
| — | 每用户 1 个进行中任务；失败不自动重试；30 分钟超时兜底；状态 CAS 幂等 | Q011 |
| — | 文件保留 7 天，过期置 EXPIRED 并调新增 deleteFileByUrl RPC 物理删除 | Q012 |
| — | 前端页内「导出」按钮 + 任务弹窗，打开期间 5 秒轮询（外部 admin-vue3 实现） | Q013 |
