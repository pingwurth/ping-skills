# 性能 / SQL / 安全 / 变更风险 AI 语义复核口径

本文件供 AI 会话在 `psr.py review-export` 之后阅读 `llm-review-input.json` 并产出 `llm-result.json` 时对照使用。

## 一、对 `adjudicate_candidates` 的仲裁原则

每条候选必须给出明确结论 `verdict`（`confirmed` | `false_positive` | `waived`）和简短中文 `reason`；若确认成立且严重度需调整（如将 `P2` 启发式规则升级为 `P1` 阻断，或将特殊豁免场景降级），可附带 `severity`（`P0` | `P1` | `P2`）。

### 1. 性能 / SQL（`perf`）
- **`PERF_DUPLICATE_CALL`（相同操作重复执行）**：
  - 成立（建议维持 `P2` 或对热点/循环上游升 `P1`）：同一请求路径内重复查询同一 DB/Redis/RPC 或重复 JSON 反序列化，且中间无状态修改，完全可缓存到局部变量。
  - 误报（`false_positive`）：查询之间已通过别的方法间接修改了底层数据需要重读最新值，或受限于框架代理/重试逻辑有意重查。
- **`PERF_UNBOUNDED_QUERY`（大表无分页）**：
  - 成立（对业务流水表/用户表/订单表升 `P1`）：返回无上限列表，生产表规模随时间增长会导致慢 SQL 或 OOM。
  - 误报：配置表/字典表（天然几十条）、调用方明确走 MyBatis PageHelper / `IPage` 拦截器注入 `LIMIT`，或主键/唯一索引条件最多返回单条。
- **`PERF_TX_REMOTE_CALL`（事务内 RPC）**：
  - 成立（核心写事务调用外部 HTTP/第三方支付/慢 RPC 时升 `P1`）：超时会拉长 DB 事务与行锁持有时间，导致连接池打满。
  - 误报：只读短事务调用同机房极快只读元数据、已在 `afterCommit` 回调内、或实际并非外部网络调用（如本地内存 Client）。
- **`PERF_LOOP_DB_CALL` / `PERF_LOOP_RPC_CALL`**：
  - 成立：循环次数随用户/业务数据增长（`N` 不可控）。
  - 误报：循环明确固定为极小常数（如 2–3 次枚举值遍历），或已被分片批量调用。

### 2. 通用安全（`security`）
- **`SEC_MISSING_AUTH`（越权 / 缺鉴权）**：
  - 成立（写操作/敏感查询且无全局拦截器兜底时升 `P1`；若同时存在未校验数据归属的水平越权 IDOR 可升 `P0`）。
  - 误报：项目采用网关统一鉴权/全局 Interceptor/SecurityFilterChain 白名单机制，或确为无需登录的公开回调/健康检查接口（但需核查签名校验）。
- **`SEC_SQL_INJECTION`**：
  - `ORDER BY ${...}` 若上游已在 Java 代码中做严格白名单枚举映射，可判 `false_positive` 并说明映射位置；若直接透传前端字段名，确认 `P0`。
- **`SEC_HARDCODED_SECRET`**：
  - 仅在明确为假数据/文档示例/非敏感业务标识（如字段名为 `secretType`）时判 `false_positive`；真实环境密码、AK/SK、私钥、Token 均须 `confirmed` 且保持 `P0`。

### 3. 变更风险（`change`）
- **`CHG_DDL_LOCK_RISK`**：
  - MySQL 8.0 简单尾部 `ADD COLUMN ... NULL/DEFAULT` 可走 `INSTANT` 瞬时完成，若确认库版本支持可标 `waived`/`P2`；若涉及 `MODIFY COLUMN` 改类型/长度、大表加普通索引且未规划在线变更工具或缺少回滚脚本，确认并升 `P1`。
- **`CHG_BREAKING_API`**：
  - 若为内部重构且已证实全仓与跨仓调用方均已同步更新、或该接口尚未对外发布，可判 `waived` 并注明依据；否则维持 `P1` 阻断。

## 二、对 `hotspot_summaries` 的深度补漏（写入 `new_findings`）

静态正则无法完全覆盖的深层缺陷，按需补充到 `new_findings`（必须提供精确 `file`、`line`、`symbol`、`category`、`severity`、`reason`、`fix_suggestion`，**绝不编造文件或行号**）：
1. **水平越权（IDOR）**：更新/删除/查询单条业务数据时，仅凭前端传入的 `id` 直接查库操作，未校验 `userId`/`tenantId` 归属。
2. **跨方法 N+1 / 隐蔽重复执行**：循环体调用本类辅助方法，辅助方法内部再去查库/调 RPC；或同一请求链路在不同方法内反复查同一主数据。
3. **缓存穿透 / 击穿 / 双写不一致**：热点 Key 失效无互斥锁、空值不缓存导致穿透、先删缓存后更新 DB 引发脏读。
4. **并发与资源泄漏**：`@Transactional` 自调用失效、`Stream`/`Connection`/`InputStream` 未关闭、无界线程池 `Executors.newFixedThreadPool`/`newCachedThreadPool` 导致 OOM。

## 三、`llm-result.json` 输出格式

```json
{
  "verdicts": [
    {
      "id": "PSR-XXXXXXXXXX",
      "verdict": "confirmed",
      "severity": "P1",
      "reason": "订单表无上限全量拉取且无 PageHelper，数据增长后存在 OOM 风险"
    }
  ],
  "new_findings": [
    {
      "category": "security",
      "rule_id": "LLM_IDOR",
      "severity": "P1",
      "file": "src/main/java/com/example/OrderController.java",
      "line": 58,
      "symbol": "cancelOrder",
      "reason": "仅按请求参数 orderId 取消订单，未校验订单归属当前登录用户",
      "fix_suggestion": "在 Service 层校验 order.getUserId().equals(getLoginUserId()) 后再执行取消"
    }
  ]
}
```
