# 会员积分记录导出 需求分析

状态: Confirmed

> 让内部运营/财务在管理后台自助把会员积分记录按条件导出为 Excel：几十万行量级异步生成，提交后 10 分钟内可在后台下载，不再找开发跑 SQL。

## 背景与目标

管理后台目前只有积分记录分页查询，运营做积分对账、活动复盘时需要把积分记录交给财务二次统计，只能找开发手工导数据，等待时间长且占用研发人力。数据量可达几十万行，同步导出会超时且有内存风险，因此要求异步生成、生成后在后台下载。

可度量目标：
- 运营自助完成导出，全程不需要研发介入
- 单次导出上界 100 万行，提交后 10 分钟内可下载
- 支撑内部运营低频使用：每天 ≤ 20 次导出

## 范围：IN 与 OUT

| IN（本期做） | OUT（明确不做 / 后续迭代） |
|---|---|
| 导出筛选复用分页页全部筛选（nickname/userId/bizType/title）并新增时间范围，与列表所见一致（Q001） | 前端页面代码：本仓 yudao-ui 仅 README 占位，前端由外部 admin-vue3 仓库另行实现，本期只交付交互设计说明（Q005） |
| 时间范围必填、最大跨度 1 年（Q003） | 高并发导出集群：低频场景（每天 ≤ 20 次）不需要（Q006） |
| 现有分页列表接口同步补上时间范围筛选，列表与导出同口径（Q002） | 跨管理员共享/代查导出任务：任务仅创建人可见、可下载（Q004） |
| 异步生成 Excel、任务列表查询与下载的后端接口（本仓 member 模块） | CSV / PDF 等其它格式：需求只提 Excel，无明确需求方 |

## 现状与事实调研

无知识库，以下事实均来自直接读码（路径相对仓库根）。

- 事实：积分记录表 `member_point_record`，DO 为 `MemberPointRecordDO`（extends BaseDO，字段 id/userId/bizId/bizType/title/description/point/totalPoint），租户拦截器自动注入 tenant_id（出处：`yudao-module-member/yudao-module-member-server/.../dal/dataobject/point/MemberPointRecordDO.java`）
- 事实：管理后台仅有 `GET /admin-api/member/point/record/page` 分页接口，无任何导出接口；member 全模块无 ExcelUtils 调用（出处：`.../controller/admin/point/MemberPointRecordController.java`）
- 事实：admin 分页 ReqVO 仅 nickname/userId/bizType/title 四个筛选，无时间范围；App 侧 `AppMemberPointRecordPageReqVO` 已有 `LocalDateTime[] createTime` + `betweenIfPresent` 写法可参照（出处：`.../controller/admin/point/vo/recrod/MemberPointRecordPageReqVO.java`、`.../dal/mysql/point/MemberPointRecordMapper.java`）
- 事实：全仓导出均为同步范式——`pageSize=PAGE_SIZE_NONE` 时 `BaseMapperX.selectPage` 走 selectList 全量进内存，再 `ExcelUtils.write` 一次性写响应流；几十万行照抄该范式有 OOM 风险，全仓无分批写 Excel、无异步导出任务先例（出处：`yudao-framework/yudao-spring-boot-starter-excel/.../ExcelUtils.java`、`yudao-framework/yudao-spring-boot-starter-mybatis/.../BaseMapperX.java`、`yudao-module-crm/.../CrmCustomerController.java` export-excel）
- 事实：Excel 引擎为 Apache Fesod 2.1.0-incubating（EasyExcel 后继，`FesodSheet.write/read`），非 EasyExcel/FastExcel（出处：`yudao-framework/yudao-spring-boot-starter-excel/pom.xml`、`yudao-dependencies/pom.xml`）
- 事实：member-server 未依赖 `yudao-spring-boot-starter-job`（XXL-Job 2.4.0）与 @Async 自动配置；已依赖 mq starter（Redis Stream）与 infra-api（出处：`yudao-module-member/yudao-module-member-server/pom.xml`）
- 事实：infra 文件服务 `FileApi.createFile(byte[], name, directory, type)` 经 Feign 上传返回文件 URL；`FileService` 另有流式 `createFile(InputStream, long, ...)`；存储后端 DB/LOCAL/FTP/SFTP/S3 由 infra_file_config 主配置决定；MIME 白名单含 xlsx（出处：`yudao-module-infra/yudao-module-infra-api/.../api/file/FileApi.java`、`.../service/file/FileServiceImpl.java`）
- 事实：member 的 `RpcConfiguration` Feign 白名单未注册 FileApi，用文件服务需追加（出处：`yudao-module-member-server/.../framework/rpc/config/RpcConfiguration.java`）
- 事实：积分记录错误码段 `1-004-008-000`，现仅 1 个码（POINT_RECORD_BIZ_NOT_SUPPORT），新码从 1_004_008_001 起（出处：`yudao-module-member-api/.../enums/ErrorCodeConstants.java`）
- 事实：积分记录现有权限串为 `point:record:query`（无 member: 前缀，全仓特例）；CRM 导出权限先例 `crm:customer:export`（出处：`MemberPointRecordController.java`、`CrmCustomerController.java`）
- 事实：仓库内唯一 member 建表脚本是 H2 测试脚本，`member_point_record` 仅主键、无 user_id/create_time 二级索引；生产 MySQL DDL 不在仓库（出处：`yudao-module-member-server/src/test/resources/sql/create_tables.sql`）
- 事实：`yudao-ui/` 下 5 个前端目录均只有 README 占位，管理后台前端（admin-vue3，Vue3 + element-plus）在外部独立仓库（出处：`yudao-ui/admin-vue3/README.md`）

## 术语表

**积分记录**:
会员一次积分变动的事实记录（`member_point_record`），含业务类型、变动积分与变动后总积分。
_Avoid_: 积分明细、积分流水

**导出任务**:
一次异步生成导出文件的生命周期单元，从创建到进入终态。
_Avoid_: 导出 job

**导出文件**:
导出任务成功后经 infra 文件服务存储、可在后台下载的一个 Excel 文件。

## 决策表

| 问题ID | 问题 | 决策 | 依据 | ADR |
|---|---|---|---|---|
| Q001 | 导出筛选条件口径 | 复用分页页全部筛选（nickname/userId/bizType/title）并新增时间范围，导出结果与列表所见一致 | 同口径、所见即所得，复用现有 ReqVO 字段改动最小 | — |
| Q002 | 时间范围筛选要不要同步补到分页列表 | 分页接口与导出共用同一套筛选（含时间范围），列表页同步补齐 | Mapper 加一个 betweenIfPresent(createTime) 即可，用户可先预览再导出 | — |
| Q003 | 时间范围是否必填、最大跨度 | 时间范围必填，单次导出最大跨度 1 年 | 满足按年对账场景，同时给数据量一个可预期上界 | — |
| Q004 | 导出任务可见范围 | 仅创建人可见、可下载 | 权限边界最简单，避免越权下载他人导出文件 | — |
| Q005 | 交付边界 | 本仓后端接口 + 异步导出能力；文档含前端页面/交互设计说明，前端代码由外部 admin-vue3 仓库另行实现 | 本仓 yudao-ui 仅 README 占位，前端改动无法在本仓落地 | — |
| Q006 | 使用频率与量级预期 | 内部运营低频使用：每天 ≤ 20 次、单次上界 100 万行、提交后 10 分钟内可下载 | 不建专门高并发导出集群 | — |

## 未决与延期

本期无延期问题；范围取舍见「范围：IN 与 OUT」。
