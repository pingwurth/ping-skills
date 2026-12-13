---
name: perf-security-review
description: 性能 / SQL / 安全 / 变更风险专项审查技能（单进程纯 Python 标准库引擎 psr.py + 可选 LLM 仲裁 + 单文件交互 HTML 报告 + CI 退出码 0/1/2）。审查循环查库/N+1、相同操作重复执行、大表无分页、事务内 RPC、SQL 拼接/MyBatis ${}、跨语言硬编码密钥、危险反序列化/命令注入、Controller 缺鉴权、破坏性 DDL/锁表与对外 API 破坏性变更。用于："性能审查"、"SQL 审查"、"安全专项审查"、"检查 N+1"、"检查重复查询/相同操作重复执行"、"DDL 锁表检查"、"对外 API 破坏性变更检查"、"跑性能安全门禁"。不要触发于：敏感信息日志泄露（用 sensitive-log-review）、日常通用 PR 审查（用 diff-review）、单个函数三轮深度找 bug（用 function-bug-finder）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 性能 / SQL / 安全专项审查（PSR v1）

面向变更 diff 与基线审计的三大专项红线审查技能：
- **CI 确定性模式**：纯 Python 3 标准库单进程运行，零外部依赖、零 AI Token，输出 `findings.json` + 单文件交互 `report.html` 与明确退出码 `0/1/2`。
- **分层阻断口径**：默认 `--fail-on P0,P1` 仅阻断高置信确定性红线（SQL 注入、硬编码密钥、危险反序列化/命令注入、循环查库/RPC/重复构造、破坏性 DDL、NOT NULL 无默认值、对外 API 破坏性变更）；依赖项目上下文的启发式规则（重复执行、大表无分页、左模糊 LIKE、事务内 RPC、Controller 缺鉴权、通用 ALTER 锁表提示）默认定级 `P2`，可经 AI 仲裁确认升级或通过 `.psr.json` 升级阻断。
- **AI 增强模式**：`review-export` 导出待仲裁候选与高危热点（IDOR 写接口、`@Transactional` 方法、DDL 变更），由 LLM 复核真伪、升级真实高危或补充跨方法/业务语义缺陷，通过 `merge-llm` 合并回同一份 `findings.json` 与 `report.html` 并重算门禁。

## 产物目录硬约束（必读）

- `<WORKSPACE>` 指**编程 Agent 本次会话打开时的工作空间根目录**（多仓库工作空间下，绝不要替换成某个子工程根目录）。
- `<OUT_DIR>` 固定为 `<WORKSPACE>/docs/agentspace/perf-security-review`（需要并行隔离时通过 `--run-id <id>` 落入其子目录）。
- **所有执行产物与中间文件**（`findings.json`、`report.html`、`llm-review-input.json`、`llm-result.json`）**必须**写入 `<OUT_DIR>`；**禁止**写入 `/tmp`、目标仓库目录或其他位置。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `-r <目标仓库路径>` 指定目标，并在每次命令显式传 `-o "$OUT_DIR"`（目标仓库全程只读）。

## 快速开始

> 以下 `<PSR>` 表示技能目录内的 `scripts/psr.py`（安装到项目后通常为 `.claude/skills/perf-security-review/scripts/psr.py`）。

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/perf-security-review"

# 1. 增量 Diff 扫描（自动按 origin/HEAD、main、master 的 merge-base 对比，默认排除测试代码）
python3 <PSR> scan -r <目标仓库路径> -o "$OUT_DIR"

# 2. 指定基准分支、纳入测试文件、自定义配置或全量扫描
python3 <PSR> scan -r <目标仓库路径> -b develop -o "$OUT_DIR"
python3 <PSR> scan -r <目标仓库路径> --full-scan --include-tests --config .psr.json -o "$OUT_DIR"

# 3. 仅出报告不阻断（CI 观察期推荐）
python3 <PSR> scan -r <目标仓库路径> --fail-on "" -o "$OUT_DIR"

# 4. 环境与规则自检
python3 <PSR> doctor -r <目标仓库路径>

# 5. 从已有 findings.json 重新渲染 HTML 报告
python3 <PSR> render -o "$OUT_DIR"
```

- 项目级覆盖配置：在目标仓库根目录放置 `.psr.json`（或 `--config <路径>`），支持 `exclude_paths`、`disable_rules`、`severity_overrides`、`auth_annotations`、`public_path_patterns`、`db_receivers`、`rpc_receivers`、`mq_receivers`、`secret_whitelist`、`allow_order_by_dollar`、`include_tests`。配置中若含未知字段、未知规则 ID 或非法级别，脚本直接报错退出 `2`。

## AI 语义复核与误报仲裁（可选增强）

在 AI 会话中完成 `scan` 后，沿用同一个 `OUT_DIR` 执行语义复核并合并回同一份 HTML 报告：

```bash
# 1. 导出待复核包（低/中置信候选、P2 启发式项、可仲裁阻断项 + IDOR/事务/DDL 热点摘要）
python3 <PSR> review-export -o "$OUT_DIR"
```

2. 读取 `"$OUT_DIR/llm-review-input.json"` 并严格对照 `<技能目录>/scripts/rules/review-rubric.md`：
   - 对 `adjudicate_candidates` 逐条核对源码上下文，给出 `verdict`（`confirmed` / `false_positive` / `waived`）与中文 `reason`；对确认存在真实线上风险的 `P2` 项可传 `"severity": "P1"` 或 `"P0"` 升级进门禁。
   - 对 `hotspot_summaries` 读源码深挖静态规则难以覆盖的水平越权（IDOR）、跨方法 N+1、长事务、缓存击穿与 DDL 回滚缺口，将证据确凿的缺陷写入 `new_findings`（精确到 `file`、`line`、`symbol`，严禁编造行号）。
   - 若 `adjudicate_truncated > 0` 或 `hotspot_truncated > 0`，先复核前 100 条高优项，必要时直接分批阅读 `"$OUT_DIR/findings.json"`。
3. 将结果写入 `"$OUT_DIR/llm-result.json"`（禁止写入 `/tmp`）后执行合并与重渲染（自动回填源码上下文并将活跃 LLM 发现纳入最终门禁）：

```bash
python3 <PSR> merge-llm --input "$OUT_DIR/llm-result.json" -o "$OUT_DIR"
```

## 退出码契约

| 退出码 | 含义 | 说明 |
|---|---|---|
| `0` | 通过 | 未触发 `--fail-on` 门禁（状态 `PASS` 或 `WARN`） |
| `1` | 门禁拦截 | 存在命中 `--fail-on` 的活跃发现（默认 `P0,P1`；`scan` 仅计规则发现，`merge-llm` 纳入活跃 LLM 发现与仲裁升级项） |
| `2` | 执行错误 | 参数/Git 分支缺失/配置文件非法/规则加载失败/IO 异常，或开启 `--strict` 时存在解析失败文件 |

## 15 条内置规则概览

| 维度 | 规则 ID | 默认级别 | 说明 |
|---|---|---|---|
| `perf` | `PERF_LOOP_DB_CALL` | `P1` | 循环/流式遍历内调用 DB（豁免分片循环内批量方法） |
| `perf` | `PERF_LOOP_RPC_CALL` | `P1` | 循环/流式遍历内发起远程 HTTP/RPC（豁免分片批量接口） |
| `perf` | `PERF_LOOP_INVARIANT` | `P1` | 循环内重复构造 `Pattern.compile` / `ObjectMapper` / `SimpleDateFormat` / `Gson` / `RestTemplate` |
| `perf` | `PERF_DUPLICATE_CALL` | `P2` | 同一方法有效支配路径内重复执行相同查询/RPC/序列化（按 `if`/`else`/`switch` 分支隔离，遇写操作或参数重赋值失效） |
| `perf` | `PERF_UNBOUNDED_QUERY` | `P2` | MyBatis XML `<select>` 缺 `LIMIT`/分页（豁免聚合/单行主键/分页命名）或 Java `selectList(null)` / `findAll()` |
| `perf` | `PERF_LEADING_WILDCARD_LIKE` | `P2` | SQL / MyBatis XML 左通配 `LIKE '%...'` 导致索引失效 |
| `perf` | `PERF_TX_REMOTE_CALL` | `P2` | `@Transactional` 事务内直接调用 RPC/HTTP/MQ 或 `Thread.sleep`（豁免 `afterCommit`） |
| `security` | `SEC_SQL_INJECTION` | `P0`（`ORDER BY ${}` 为 `P1`） | MyBatis XML `${...}` 及 Java / Python / JS/TS 字符串拼接 SQL |
| `security` | `SEC_HARDCODED_SECRET` | `P0`（弱键名 `P2`） | 跨语言代码与 `.yml`/`.yaml`/`.properties`/`.xml`/`.env*` 中的硬编码密钥与凭据（自动豁免占位符与元数据后缀） |
| `security` | `SEC_UNSAFE_DESERIALIZATION` | `P0` | Java `ObjectInputStream`/`XMLDecoder`/`XStream`/Fastjson AutoType/SnakeYAML、Python `pickle`/`yaml.load`、JS `eval`/`new Function` |
| `security` | `SEC_COMMAND_INJECTION` | `P0` | Java `Runtime.exec`/`ProcessBuilder`、Python `os.system`/`subprocess(shell=True)`、JS `child_process.exec` 拼接变量 |
| `security` | `SEC_MISSING_AUTH` | `P2` | Spring Controller 映射方法在类与方法上均无显式鉴权注解（支持 `.psr.json` 扩展鉴权注解与公开路径） |
| `change` | `CHG_DDL_DESTRUCTIVE` | `P0` | `DROP TABLE`/`DROP DATABASE`/`DROP COLUMN`/`TRUNCATE` 以及无 `WHERE` 的 `UPDATE`/`DELETE` |
| `change` | `CHG_DDL_LOCK_RISK` | `P1`（`NOT NULL` 无默认）/ `P2`（一般锁表） | 滚动发布不兼容的 `ADD COLUMN ... NOT NULL` 无 `DEFAULT`，及缺 `ALGORITHM`/`LOCK`/`CONCURRENTLY` 的 `ALTER TABLE`/`CREATE INDEX` |
| `change` | `CHG_BREAKING_API` | `P1` | Diff 模式下对比基线：Controller 删改路径/HTTP 方法/新增必填参数、`@FeignClient`/`*Api` 删改签名、DTO/VO 删改字段、整文件删除对外 API |

## 产物说明与强制汇报要求

所有产物统一输出在 `<WORKSPACE>/docs/agentspace/perf-security-review/`（支持 `-o`、`PSR_OUTPUT_DIR`、`--run-id`）：
- `findings.json`：结构化审查结果（唯一事实源）
- `report.html`：单文件自包含交互式 HTML 报告（零外部依赖，浅/深色主题、级别/维度/来源多维筛选、100 条分页、风险/文件双视图、代码高亮、一键复制 PR Markdown 摘要）
- `llm-review-input.json` / `llm-result.json`（可选）：AI 复核导出与回流文件

每次执行完 `scan` / `review-export` / `merge-llm` / `render` 后：
1. 核对 CLI 输出的 `OUT_DIR:` 确实位于 `<WORKSPACE>/docs/agentspace/perf-security-review`（或其 `--run-id` 子目录）；若路径偏离，立即用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。
2. **必须在回复中明确列出输出目录以及每个生成或更新产物的完整绝对路径**（直接取自 CLI 打印的 `OUT_DIR:` / `JSON:` / `HTML:` / `BUNDLE:`），不得仅报统计数字而省略产物路径。
