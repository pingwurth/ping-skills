# 实现规范、拆细与 5 道门禁说明

## 1. 先审查既有代码规则，再动笔

`im.py init` 会自动收集以下规则源并冻结为 `<WORKSPACE>/docs/agentspace/code-implementer/rules-brief-<slug>.md`：
- `code-skeleton-generator` 登记的项目规矩覆盖文件（`rules_file`）
- 目标库自带 Lint 配置（`checkstyle*.xml`、`.eslintrc*`、`eslint.config.*`、`pmd-rules*.xml`、`.editorconfig` 等）
- `design-doc-writer` 台账登记的团队规范文档（`standards_docs`）与参考文档
- `knowledge/template/NOTES.md`、`AGENTS.md`、`CLAUDE.md`

**目标库既有规范优先于默认基线**；若默认阈值与目标库惯例冲突，通过 `init --rules <override.json>` 覆盖，绝不靠加抑制注释硬过。

## 2. 拆细与关键注释准则

- **按职责拆细**：不要把 4–5 步业务编排全塞进一个 `ServiceImpl` 方法里。遇到校验块、状态迁移判断、数据装配、外部响应映射时提前拆出清晰命名的私有小方法，天然满足：
  - `SRP-1` 函数 ≤ 80 行（不计空行与注释）
  - `SRP-2` 圈复杂度 ≤ 10
  - `SRP-3` 嵌套深度 ≤ 3 层（优先早返回 / guard clause 拍平嵌套）
  - `OCP-1` 方法内 `instanceof` 分支 < 3
- **关键位置补“为什么”注释**：
  - 必补位置：状态机迁移前置条件、事务边界与传播级别选择、分布式锁/幂等键与并发竞态兜底、非显然业务规则（如金额精度/取整规则/阈值来源）、外部 RPC 失败降级或补偿策略。
  - 不写废话注释：不要把 `order.setStatus(DONE)` 翻译成 `// 设置订单状态为完成`。

## 3. 五道门禁总览（`im.py check --stage full`）

所有门禁按「便宜 → 昂贵」串行，先挂先停：

| 顺序 | 关卡 | 执行方 | 核心检查项 |
|---|---|---|---|
| 1 | `guard`（守卫） | `im.py` | 骨架桩与 `// TODO` 清零；写入白名单（禁碰构建文件与计划外文件）；冻结公共契约签名无擅改；**防作弊**（禁新增 `@SuppressWarnings` / `CHECKSTYLE:OFF` / `eslint-disable` / `@ts-ignore` / 空 `catch`）；计划声明的 `reuse` 符号真实落地；复杂文件关键注释提醒（WARN） |
| 2 | `rules`（规矩） | 零复制调用 `sk.py rules --profile impl --json` | Checkstyle（Java）/ ESLint（TS/Vue）全套实现期规则（`BASE-3` 未使用 import 在实现期升级为硬错 FAIL） |
| 3 | `compile`（编译） | 零复制调用 `sk.py rules --compile --json` | Maven / Gradle / vue-tsc / tsc / `--compile-cmd` |
| 4 | `arch`（架构） | 零复制调用 `sk.py rules --arch --json` | ArchUnit 1.5：`DIP-1` 分层、`DIP-2` 面向接口、`DIP-3` 字段注入（可选）、`SRP-8` 包间无环、`BASE-5` 禁 `System.out`/`err` |
| 5 | `verify`（回归） | `im.py` | 仅运行受影响的**既有单测**防改坏存量（绝不代写新单测；无对应既有单测直接 PASS） |

## 4. 多轮自动纠正与熔断纪律

- 编写期每批 `check --stage build` 预算 **6 轮**；复核后 `check --stage full` 预算 **8 轮**。
- **连续 2 轮出现完全相同的硬失败指纹**即触发熔断停下，防止 AI 原地打转烧 token，由人工定位后再 `--reset-rounds` 继续。
- 仅 `SKIPPED`（缺工具/缺测试命令）与 `ERROR`（环境故障）可经用户同意后 `--waive <gate> --because "<原话>"`；`FAIL` 永不可放行。
- 精修阶段一旦修改了任何实现文件（相对双轮复核锁定快照指纹变化），自动切入 `delta-review` 轻量增量复核，确认重构未破坏业务逻辑。
