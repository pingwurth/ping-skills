# 会员积分明细异步导出 需求分析

状态: Confirmed

> 让运营在管理后台按时间范围与会员等条件自助导出会员积分明细 Excel：数据量可达几十万行，异步生成，完成后在导出任务列表自助下载，全程不需要研发介入。

## 背景与目标

运营与财务需要周期性核对、归档会员积分流水。现状是管理后台积分明细只有分页查询、没有导出，且单表数据量大，运营只能找研发手工跑 SQL，等待以小时计并占用研发人力；随着积分记录持续增长，人工方式不可持续。

可度量目标：
- 运营自助完成积分明细导出，全程无研发介入
- 50 万行以内的导出任务 5 分钟内生成完毕并可供下载
- 导出条件与列表筛选一致（时间范围必填），运营零学习成本

## 范围：IN 与 OUT

| IN（本期做） | OUT（明确不做 / 后续迭代） |
|---|---|
| 积分明细页「导出」入口：时间范围（必填）+ 会员编号/昵称/业务类型/积分标题（可选），与列表共用一套查询条件 | 会员编号多值/批量筛选：现有列表筛选即单值，本期对齐不扩展 |
| 列表页同步补时间范围筛选 | 进行中任务的「取消」：分钟级任务等其自然结束即可，取消需线程中断与半成品文件清理，成本大于收益 |
| 异步生成 xlsx（8 列，与列表一致），分批流式写入，单次上限 50 万行 | 同步导出接口：仓库现有同步导出惯例在大数据量下必超时，本期只做异步 |
| 独立「导出任务」列表页：历史、状态、失败原因、删除、失败后「重新发起」 | member 鉴权代理下载：infra 文件 URL 不可枚举，接受现状；合规收紧时再升级 |
| 文件存 infra 文件服务并在任务列表提供下载链接；文件与任务记录保留 30 天，到期标「已过期」并清理 | CSV / PDF 等其它导出格式：需求只要 Excel |

## 现状与事实调研

知识库模式：kb-scan 未探测到任何知识库目录（.codegraph / .repowise / openwiki 等），降级直接读码；以下事实均出自仓库源码。

- 事实：积分明细表 `member_point_record`（`MemberPointRecordDO`）字段为 user_id / biz_type / title / description / point / total_point + BaseDO 审计列 + tenant_id；biz_type 码值对应枚举 `MemberPointBizTypeEnum`（1/2/11/12/13/21/22/23）与字典 `member_point_biz_type`（出处：yudao-module-member-server `dal/dataobject/point` 与 `enums/point`）
- 事实：管理端分页查询 `GET /member/point/record/page` 现有筛选 nickname / userId / bizType / title，无时间范围；排序按 id 倒序（出处：`MemberPointRecordPageReqVO`、`MemberPointRecordMapper`）
- 事实：仓库导出惯例为同步 `GET /export-excel` + `ExcelUtils.write`（Apache Fesod）+ 权限码 `xxx:export` + `@ApiAccessLog(operateType = EXPORT)`；全仓无异步导出先例（出处：system 模块 `LoginLogController` 等同步导出实现）
- 事实：`ExcelUtils` 仅提供写 HttpServletResponse 的方法，无写文件/输出流版本；Fesod 本身支持分批流式 doWrite（出处：yudao-spring-boot-starter-excel `ExcelUtils`）
- 事实：infra 文件服务提供 `FileApi`（Feign RPC）`createFile(byte[])` 返回访问 URL；下载接口 `GET /admin-api/infra/file/{configId}/get/**` 为 `@PermitAll`，但路径含毫秒时间戳 + 5 位随机数后缀、不可枚举（出处：infra `FileController`、`FileServiceImpl.generateUploadPath`）
- 事实：member-server 无 job starter（xxl-job / quartz）依赖；MQ starter 在依赖树但未配置任何 producer/consumer；member 的 `RpcConfiguration` 尚未启用 infra `FileApi`（出处：yudao-module-member-server `pom.xml`、`application.yaml`、`framework/rpc/config`）

## 术语表

**导出任务**:
一次异步生成积分明细 Excel 的生命周期单元，从提交到进入终态。
_Avoid_: 导出流水、导出 job

**导出文件**:
导出任务成功后存放在 infra 文件服务的一个 xlsx 文件，任务列表凭它提供下载链接。

**重新发起**:
以某任务的原始条件复制创建一个新导出任务的动作；原任务状态不变。
_Avoid_: 重试（原地重跑原任务的语义，本期不存在）

## 决策表

| 问题ID | 问题 | 决策 | 依据 | ADR |
|---|---|---|---|---|
| Q001 | 导出 Excel 包含哪些列 | 与列表一致共 8 列：用户编号、昵称、业务类型（字典翻译中文）、积分标题、积分描述、变动积分、变动后积分、发生时间 | 对齐列表页认知，运营无需对照两套字段 | — |
| Q002 | 导出筛选条件范围 | 与列表共用一套条件，新增 createTime 时间范围；列表页同步补时间筛选；会员编号保持单值 | 一套条件体系降低学习成本；多值本期无诉求 | — |
| Q003 | 任务管理形态 | 独立导出任务列表页（历史、状态、失败原因、删除、重新下载） | 多人使用、可重复下载是硬诉求，历史记录即审计凭据 | — |
| Q004 | 异步执行机制 | member-server 进程内专用线程池 + 任务表落库，不引入新中间件 | 几十万行、分钟级、低频，进程内够用；RocketMQ/xxl-job 需补配置与运维，收益不成比例 | — |
| Q005 | 重复提交处理 | 单用户存在未完成任务即拒绝再提交并提示；无未完成任务时重复条件允许新建 | 防止任务与文件存储被刷爆；时间范围内数据在变，幂等复用旧任务会给错数据 | — |
| Q006 | 单次导出行数上限 | 设 50 万行：提交时 count 校验、超限直接报错提示缩小条件；生成全程分批游标查询 + 流式写 | 覆盖「几十万行」诉求并防内存与文件体积失控 | — |
| Q007 | 时间范围是否必填 | 必填（create_time 起止都必传），其余条件可选 | 强制缩小扫描范围、命中时间索引、数据量可预期 | — |
| Q008 | 下载访问控制 | 接受 infra 公开 URL 下载（路径不可枚举即事实上的访问凭证），任务列表仅对有权限者展示 | 完全复用既有文件服务与下载惯例，零新增下载链路 | — |
| Q009 | 文件与任务记录保留期 | 统一保留 30 天：到期任务标「已过期」不可下载，文件由清理任务物理删除 | 防存储与任务列表无限膨胀；30 天覆盖运营归档周期 | — |
| Q010 | 任务取消与失败重跑 | 本期不做取消；失败任务「重新发起」= 以原条件复制新建任务 | 取消需线程中断与半成品清理、收益低；复制新建实现最简且历史可追溯 | — |

## 未决与延期

本期无延期问题；被裁剪项的取舍与理由见「范围：IN 与 OUT」。
