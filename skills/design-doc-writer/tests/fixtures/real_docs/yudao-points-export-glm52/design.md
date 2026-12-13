# 会员积分明细异步导出 详细设计

状态: Confirmed

## 功能概述

运营在管理后台（yudao-ui-admin-vue3）按时间范围（必填）与会员编号/昵称/业务类型/积分标题筛选会员积分明细，提交异步导出任务；member-server 进程内专用线程池分批流式生成 xlsx，上传 infra 文件服务；运营在「导出任务」列表页轮询进度并下载。

- 特性点：提交导出任务（校验 + 落库）、异步生成与上传（进度回写）、任务列表轮询与下载、每日清理兜底（挂起转失败、30 天过期删文件）
- 架构总览：

```mermaid
flowchart TD
    subgraph Admin 前端
        OP[运营人员]
    end
    subgraph member-server
        API[导出任务 API]
        EXE[导出执行器·专用线程池]
        JOB[清理 Job]
    end
    DB[(MySQL)]
    INFRA[infra 文件服务 FileApi]
    SYS[system 字典服务 DictDataApi]
    OP --> API
    API --> DB
    API --> EXE
    EXE --> DB
    EXE --> SYS
    EXE --> INFRA
    JOB --> DB
    JOB --> INFRA
    OP -.->|fileUrl 直接下载| INFRA
```

## UI 与页面交互

| 页面/组件 | 作用 | 关键状态（加载/空/错误） | 权限 |
|---|---|---|---|
| 积分明细页 | 新增时间范围筛选与「导出」按钮 | 提交成功：提示并引导去任务页；校验失败：Toast 展示业务错误（未完成任务存在/超行数上限）；无时间范围：按钮提交前拦截 | point:record:query（页面）+ point:record:export（导出按钮） |
| 导出任务列表页 | 任务历史、进度轮询、下载、删除、重新发起 | 加载：表格 loading；空：空态提示；执行中：状态列轮询刷新「执行中 45%（225,000/500,000）」；失败：红色状态 + 失败原因悬浮；已过期：下载按钮置灰 | point:export-task:query（页面）+ point:export-task:delete（删除按钮） |

关键交互（提交 → 轮询 → 下载闭环）：

```mermaid
sequenceDiagram
    participant U as 运营人员
    participant FE as 前端页面
    participant API as 导出任务 API
    participant DB as MySQL
    U->>FE: 填条件点击导出
    FE->>API: POST /member/point/record/export
    API->>DB: count 校验 + 未完成任务校验 + INSERT 任务
    API-->>FE: 任务编号
    FE-->>U: 提示已提交，跳转任务列表页
    loop 每 5 秒轮询（存在执行中任务时）
        FE->>API: GET /member/point/export-task/page
        API->>DB: 查询任务分页
        API-->>FE: 状态、进度、fileUrl
    end
    U->>FE: 点击下载
    FE-->>U: 用行内 fileUrl 直连 infra 文件服务下载
```

重新发起：前端取失败/过期任务行的 conditions JSON 反序列化为筛选条件，重新调创建接口（无专门接口）。

## 核心逻辑说明

### 网络调用清单

| 调用方 | 目标（participant） | 类型 | 调用说明 |
|---|---|---|---|
| 导出任务 API | MySQL | DB | count 上限校验、单用户未完成任务校验、INSERT 任务 |
| 导出执行器 | MySQL | DB | 游标分批读积分明细、按用户编号批量读昵称、回写进度与状态 |
| 导出执行器 | DictDataApi | RPC（Feign） | 业务类型字典 member_point_biz_type 翻译（工具层本地缓存 1 分钟） |
| 导出执行器 | FileApi | RPC（Feign） | createFile(byte[]) 上传 xlsx 返回访问 URL（ADR-0001） |
| xxl-job 调度中心 | 清理 Job | 调度 | 每日凌晨触发一次清理 |
| 清理 Job | MySQL | DB | 挂起任务转 FAILED、到期任务标 EXPIRED |
| 清理 Job | FileApi | RPC（Feign） | 物理删除到期文件（FileApi 增量 deleteFile） |

### 创建导出任务

接口同步完成三项校验后落库并提交线程池，全程不生成文件：

```mermaid
flowchart TD
    A[收到创建请求] --> B{时间范围必填校验}
    B -- 不通过 --> X1[参数校验失败]
    B -- 通过 --> C{该用户存在 PENDING / RUNNING 任务}
    C -- 存在 --> X2[EXPORT_TASK_PROCESSING_EXISTS]
    C -- 不存在 --> D{范围内 count 行数}
    D -- 大于 50 万 --> X3[EXPORT_TASK_COUNT_EXCEED]
    D -- 不超过 --> E[INSERT 任务 status=PENDING total_count=count]
    E --> F[提交专用线程池异步执行]
    F --> G[返回任务编号]
```

「该用户」取登录管理员编号（任务表 creator 审计列，不另设提交人列）；昵称条件先按 member_user 昵称模糊匹配出用户编号集合再计入 count，集合为空时 count 记 0、任务照样创建（生成空文件仅表头）。

### 异步生成 Excel

执行器按 id 倒序游标分批（每批 5000 行）流式追加写临时文件，避免整表载入内存：

```mermaid
sequenceDiagram
    participant EXE as 导出执行器
    participant DB as MySQL
    participant DICT as DictDataApi
    participant FILE as FileApi
    EXE->>DB: 更新状态 RUNNING
    loop 每批 5000 行，游标 id 小于上一批最小 id
        EXE->>DB: 分批查询积分明细
        EXE->>DB: 按批内用户编号批量查昵称
        EXE->>DICT: 翻译业务类型字典（命中本地缓存不发起远程调用）
        EXE->>EXE: 追加写入本地临时 xlsx
        EXE->>DB: 回写 exported_count 进度
    end
    EXE->>FILE: createFile(byte[] 文件内容)
    FILE-->>EXE: 返回文件访问 URL
    EXE->>DB: 更新状态 SUCCESS + file_url + file_size
    EXE->>EXE: 删除本地临时文件
```

任何一步抛异常：状态置 FAILED 并写 fail_reason，finally 中删除临时文件。Excel 列复用 `MemberPointRecordRespVO` 补 `@ExcelProperty` 注解（业务类型列用 `DictFormat("member_point_biz_type")` 字典翻译，与 system 模块导出惯例一致）；写出用 `ExcelUtils` 新增的「写 OutputStream」重载（放 yudao-spring-boot-starter-excel），不整表构造数据对象。生成期间租户上下文、字典翻译所需 Bean 由提交侧捕获并在线程内还原（复用 security starter 的 TransmittableThreadLocal 机制）。

### 导出任务状态机

```mermaid
stateDiagram-v2
    [*] --> PENDING: 创建（校验通过）
    PENDING --> RUNNING: 线程池开始执行
    RUNNING --> SUCCESS: 文件上传成功
    RUNNING --> FAILED: 生成或上传异常
    PENDING --> FAILED: 挂起超 30 分钟（清理 Job）
    RUNNING --> FAILED: 挂起超 30 分钟（清理 Job）
    SUCCESS --> EXPIRED: 满 30 天（清理 Job，文件已物理删除）
    FAILED --> EXPIRED: 满 30 天（清理 Job）
```

SUCCESS 与 EXPIRED 为可下载/不可下载的分界；FAILED 与 EXPIRED 均为终态，仅 EXPIRED 后记录继续保留（不再清理删除）。

### 每日清理

member-server 增加 yudao-spring-boot-starter-job 依赖并注册 `@XxlJob` handler（application.yaml 已有 executor 配置段），每天凌晨执行：

```mermaid
sequenceDiagram
    participant XXL as xxl-job 调度中心
    participant JOB as 清理 Job
    participant DB as MySQL
    participant FILE as FileApi
    XXL->>JOB: 每日凌晨触发
    JOB->>DB: 查 PENDING/RUNNING 且 update_time 超 30 分钟
    JOB->>DB: 置 FAILED，fail_reason=服务重启或执行超时
    JOB->>DB: 查 SUCCESS 且 create_time 满 30 天
    JOB->>FILE: deleteFile(file_url) 物理删除
    JOB->>DB: 置 EXPIRED
```

删除失败（文件已不存在等）仅记录告警日志，任务仍置 EXPIRED，下次清理不再重试删除（文件存储侧可按目录对账）。

## 接口设计

| 接口名 | 方法与路径 | 入参 | 出参 | 错误码 |
|---|---|---|---|---|
| 创建导出任务 | POST /member/point/record/export | MemberPointRecordExportReqVO：createTime（LocalDateTime[]，必填）、userId、nickname、bizType、title | CommonResult<Long> 任务编号 | 1_004_013_001 / 1_004_013_002 |
| 任务分页 | GET /member/point/export-task/page | PageParam 分页参数 + status 可选 | CommonResult<PageResult<MemberPointExportTaskRespVO>>：conditions、status、totalCount、exportedCount、fileUrl、fileSize、failReason、createTime | — |
| 删除任务 | DELETE /member/point/export-task/delete | id | CommonResult<Boolean> | 1_004_013_000 |
| 删除远程文件（FileApi 增量） | POST /rpc-api/infra/file/delete | url | CommonResult<Boolean> | 文件不存在时幂等成功 |

签名：`Long createPointRecordExport(MemberPointRecordExportReqVO reqVO)`；`PageResult<MemberPointExportTaskRespVO> getPointExportTaskPage(MemberPointExportTaskPageReqVO pageReqVO)`；`Boolean deletePointExportTask(Long id)`；`CommonResult<Boolean> deleteFile(String url)`。

创建接口挂 `@PreAuthorize("@ss.hasPermission('point:record:export')")` 与 `@ApiAccessLog(operateType = EXPORT)`；任务两个接口分别挂 `point:export-task:query`、`point:export-task:delete`。三个权限码与「导出任务」菜单随本特性出菜单 SQL（system_menu 插入，对齐仓库权限初始化惯例）。`deleteFile` 为 infra `FileApi` 的增量方法（按 url 查 FileDO 后复用 `FileService.deleteFile(id)` 删除存储与记录），供清理 Job 调用，不对前端开放。

错误码（member 模块 1_004_013 段，沿既有 ErrorCodeConstants 惯例）：

| 码值 | 常量 | 含义 |
|---|---|---|
| 1_004_013_000 | EXPORT_TASK_NOT_EXISTS | 导出任务不存在 |
| 1_004_013_001 | EXPORT_TASK_PROCESSING_EXISTS | 已有执行中的导出任务，请等待完成后再提交 |
| 1_004_013_002 | EXPORT_TASK_COUNT_EXCEED | 导出行数超过上限（50 万），请缩小时间范围 |

## 数据库设计

**member_point_export_task**（新增表，member 库；列风格与审计列对齐 BaseDO 惯例，含 tenant_id）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | bigint | PK，自增 | 任务编号，@KeySequence 沿用模块惯例 |
| conditions | varchar(1024) | NOT NULL | 提交时条件 VO 的 JSON 快照 |
| create_time_begin | datetime | NOT NULL | 冗余筛选起点（清理与列表展示用） |
| create_time_end | datetime | NOT NULL | 冗余筛选终点 |
| status | tinyint | NOT NULL | 任务状态，码值见下表 |
| total_count | int | NOT NULL DEFAULT 0 | 提交时 count 的总行数 |
| exported_count | int | NOT NULL DEFAULT 0 | 已写出行数（进度） |
| file_url | varchar(512) | | 文件访问 URL，SUCCESS 时写入 |
| file_size | bigint | | 文件字节数，SUCCESS 时写入 |
| fail_reason | varchar(512) | | 失败原因，FAILED 时写入 |
| creator/create_time/updater/update_time/deleted/tenant_id | — | BaseDO | 提交人取 creator（管理员编号） |

索引：`idx_export_task_creator_status (creator, status)` 支撑单用户未完成任务校验；`idx_export_task_status_time (status, update_time)` 支撑清理扫描。表仅保留 30 天滚动数据，量级万行以内，不做分区。

| 码值 | 枚举名 | 含义 | 备注（流向 / 触发 / 终态） |
|---|---|---|---|
| 0 | PENDING | 待执行 | 初始态，创建即入 |
| 1 | RUNNING | 执行中 | 线程池开始执行时置入 |
| 2 | SUCCESS | 已完成 | 文件可下载；满 30 天转 EXPIRED |
| 3 | FAILED | 失败 | 异常或挂起超时置入；满 30 天转 EXPIRED |
| 4 | EXPIRED | 已过期 | 终态；文件已物理删除，不可下载 |

枚举类 `MemberPointExportTaskStatusEnum`（member-api，implements ArrayValuable，风格对齐 MemberPointBizTypeEnum）。

```mermaid
erDiagram
    MEMBER_POINT_EXPORT_TASK {
        bigint id PK
        varchar conditions
        datetime create_time_begin
        datetime create_time_end
        tinyint status
        int total_count
        int exported_count
        varchar file_url
        bigint file_size
        varchar fail_reason
        varchar creator
        bigint tenant_id
    }
```

迁移：新增 member_point_export_task；member_point_record 增加索引 `idx_tenant_create_time (tenant_id, create_time)` 支撑时间范围扫描（现仅 H2 测试建表脚本，生产索引随本特性补）；member_user、system_menu 出菜单 SQL。无既有表结构变更，无回滚数据风险。

## 非功能性设计

**容量**：导出任务日均两位数以内，单任务 ≤ 50 万行（约 20-60MB xlsx）；任务表 30 天滚动保留，行数稳定在万级以内。

**性能**：创建接口含一次索引范围 count，P99 ≤ 1s；生成吞吐目标 50 万行 ≤ 5 分钟（分批 5000 行、批间回写一次进度、临时文件顺序写）；上传为内网服务间直连，60MB 在 Feign 默认超时内完成，超时按失败处理可重新发起。

**安全**：任务表与查询经租户插件自动隔离（tenant_id），越权访问按任务不存在处理；三个接口均有独立权限码；导出操作留操作日志（EXPORT 类型）审计；文件 URL 不可枚举，接受公开可达（需求决策 Q008），后续合规收紧时升级为 member 鉴权代理下载。

**可观测**：任务失败在列表对运营可见（fail_reason）；生成耗时与失败在服务日志输出任务编号维度的开始/结束/失败三条；失败率与平均耗时可由任务表统计，暂不建独立告警（任务量低，异常先以列表可见性兜底）。

**资源保护**：专用线程池（core 1 / max 2 / 无队列，超出直接走线程池拒绝并置 FAILED）限制单实例并发导出；行数硬上限 50 万防内存与文件体积失控；临时文件写系统临时目录并在 finally 删除。

## TDD 测试用例

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 正常创建 | 条件合法且范围内有 30 万行 | 创建任务 | 返回任务编号，状态 PENDING，total_count=300000 | 核心逻辑说明 |
| TC-002 | 时间范围缺失 | 请求不带 createTime | 创建任务 | 参数校验失败，不落库 | 接口设计 |
| TC-003 | 超行数上限 | 范围内 60 万行 | 创建任务 | 报 EXPORT_TASK_COUNT_EXCEED(1_004_013_002) | 核心逻辑说明 |
| TC-004 | 重复提交 | 该用户已有 PENDING 任务 | 再次创建 | 报 EXPORT_TASK_PROCESSING_EXISTS(1_004_013_001) | 核心逻辑说明 |
| TC-005 | 边界：范围内无数据 | 条件匹配 0 行 | 任务执行 | 状态 SUCCESS，文件仅表头，exported_count=0 | 核心逻辑说明 |
| TC-006 | 生成成功 | 50 万行数据 | 执行器跑完 | SUCCESS，file_url 与 file_size 写入，临时文件已删除 | 核心逻辑说明 |
| TC-007 | 上传失败 | FileApi 抛异常 | 执行器收尾 | FAILED 且 fail_reason 非空，临时文件已删除 | 核心逻辑说明 |
| TC-008 | 挂起兜底 | RUNNING 任务 update_time 超 30 分钟 | 清理 Job 执行 | 置 FAILED，fail_reason=服务重启或执行超时 | 核心逻辑说明 |
| TC-009 | 过期清理 | SUCCESS 任务超 30 天 | 清理 Job 执行 | FileApi.deleteFile 被调用，任务置 EXPIRED | 核心逻辑说明 |
| TC-010 | 越权删除 | 任务属其他租户 | 传入该任务 id 删除 | 按任务不存在处理（EXPORT_TASK_NOT_EXISTS） | 非功能性设计 |
| TC-011 | 字典翻译 | 明细含 bizType=1 | 生成文件 | 业务类型列输出「签到」 | 接口设计 |
| TC-012 | 进度回写 | 生成中 | 每批写完 | exported_count 递增，最终等于 total_count | 数据库设计 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| ADR-0001 | 导出文件经 FileApi byte[] 上传：先流式写本地临时文件，读回 byte[] 经 FileApi(Feign) 上传，完成后删临时文件；不动 FileApi 公共契约 | Q012 |
| — | 任务表 member_point_export_task 用 conditions JSON 列存条件 VO 原文 + 冗余 create_time_begin/create_time_end 两列，回显与重新发起直接反序列化 | Q011 |
| — | 3 个接口：export 创建 / export-task 分页与删除；重新发起不加接口，前端拿任务行条件 JSON 重新调创建 | Q013 |
| — | 挂起阈值 30 分钟转 FAILED；加 starter-job 依赖，@XxlJob 每日凌晨一次清理（挂起转失败、到期标已过期、物理删文件） | Q014 |
| — | 任务表存 total_count 与 exported_count，执行中每批更新一次，前端任务列表轮询 5s 展示进度百分比 | Q015 |
