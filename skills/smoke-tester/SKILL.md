---
name: smoke-tester
description: 消费已人工确认（Confirmed）的 Markdown 测试案例集，对已有测试环境执行全自动登录、前后端混合冒烟（HTTP 接口直发 + agent-browser / playwright-mcp 浏览器 UI 冒烟）、防假绿校验、LIFO 数据清理并产出证据化冒烟报告。用于："跑冒烟测试"、"自动冒烟"、"执行测试案例"、"按这份用例做一轮冒烟"、"smoke test"。不要触发于：生成测试案例（用 test-case-generator）、编写 JUnit 单元测试（用 java-unit-test-generator）、静态代码审查（用 diff-review / claude-review / function-bug-finder）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 自动冒烟测试 skill

一句话：**`scripts/sm.py` 管安全闸门、拓扑调度、自动登录、HTTP 确定性执行、防假绿改判、熔断与 LIFO 清理；LLM 只按派发逐条驱动浏览器执行 UI 用例并交回证据。** 流程 = 环境与驱动探测（doctor）→ 登记 Confirmed 用例与环境配置（init）→ 自动登录（auth）→ 批量 HTTP 冒烟（run-http）↔ 逐条 UI 冒烟（next → 浏览器操作 → record）→ LIFO 数据清理（cleanup）→ 证据化报告（report）。

引擎与产物目录（设一次，全技能统一）：
- `SM="python3 <技能目录>/scripts/sm.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/smoke-tester"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$SM <子命令> --repo <目标仓库> -o "$OUT_DIR"`。

## 产物目录硬约束（必读）

- **所有技能执行产物与本地运行配置**（`env.json`、`sm.log`、`active`、`runs/<run_id>/state.json`、`sessions.json`、`evidence/`、`screenshots/`、`report.md`）**必须**写入 `<WORKSPACE>/docs/agentspace/smoke-tester/`（即 `"$OUT_DIR"`）。
- **禁止**将含账号/会话凭据的 `env.json` / `sessions.json` 提交入库。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `--repo <目标仓库>` 指定目标仓，并在每次命令中显式传 `-o "$OUT_DIR"`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/smoke-tester`，也支持 `SM_OUTPUT_DIR` 覆盖）。
- 汇报前核对脚本输出的 `产物目录:` 必须等于 `<WORKSPACE>/docs/agentspace/smoke-tester`；若不一致须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。

## 权威优先级

冲突时以高者为准：**sm.py 实际行为（退出码 / 安全拦截 / 防假绿改判） > `references/` > 本 SKILL.md > 自行判断**。脚本拒绝或改判的结论不要绕过；发现文档与脚本不一致时，以脚本为准并向用户报告。

## 产物文件（不污染业务代码）

| 路径 | 由谁产生 | 说明 |
|---|---|---|
| `<WORKSPACE>/docs/agentspace/smoke-tester/env.json` | 用户 / 本地配置 | 测试环境 URL、白名单、登录模板与逻辑角色映射（**禁止提交进 Git**，密码优先用 `password_env`） |
| `<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/state.json` | sm.py | 运行台账（拓扑队列、状态、变量、清理队列、熔断状态），**禁止手编** |
| `<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/sessions.json` | sm.py | 自动登录会话凭据（权限 `0600`），仅本机复用，日志与报告自动脱敏 |
| `<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/evidence/` | sm.py / LLM | 每条用例的脱敏请求/响应、控制台日志与截图引用 |
| `<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/screenshots/` | LLM（浏览器驱动） | UI 冒烟截图留证 |
| `<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/report.md` | sm.py | 最终证据化冒烟报告 |
| `<WORKSPACE>/docs/agentspace/smoke-tester/sm.log` | sm.py | 运行日志 |

## 硬约束（全程有效，逐条编号）

1. **绝不修改目标库业务代码，也绝不把 `env.json` / `sessions.json` 提交入库**。所有运行产物只写 `<WORKSPACE>/docs/agentspace/smoke-tester/`。
2. **只认 Confirmed 用例文档**：头部必须为 `状态: Confirmed` 且偏差表无 `待仲裁` 项；未确认草稿须 `--accept-draft --because` 放行，未仲裁偏差须单独 `--allow-pending-conflicts --because` 放行并记入台账。
3. **生产环境零容忍**：`env_name` 为 `prod/production/prd/live/online` 直接硬拒绝；非本地/非私网地址必须经用户明确确认并传 `--allow-non-local --because`；`init` 时冻结安全快照（`env_name`/URL/`allow_hosts`/`business_ok`/`login.endpoint`），后续任一子命令发现 `env.json` 关键配置被改动立即拦截；每次发包、3xx 重定向及 UI 入口 URL 均受 `allow_hosts` 白名单约束。
4. **绝不手写 curl 绕过 `sm.py run-http`**：HTTP 冒烟用例一律由 `sm.py run-http` 确定性执行、提取变量、脱敏留证并挂清理队列；LLM 只执行 `sm.py next` 派发的 UI 用例。
5. **严防假绿**：页面提示成功不等于通过；UI 用例必须同时采集 `console_errors`、`page_errors` 与关键 `network_requests`（含 HTTP 状态与业务码），由 `sm.py record` 二次核验（发现控制台报错 / 5xx / 非零业务码时脚本自动把 PASS 改判为 FAIL）。
6. **严控步数与熔断**：单条 UI 用例严格遵守 `max_steps_per_ui_case` 与 `case_timeout_sec`，绝不在同一报错界面无限重试；连续 `INFRA_ERROR` 达上限时脚本自动熔断，立刻进清理与报告。
7. **无论通过、失败还是熔断，收尾必须执行 `sm.py cleanup` 与 `sm.py report`**，不能把带 `SMOKE_<run_id>` 的测试数据静默留在环境里。

## 阶段 0 — 恢复检查与预检（status / doctor）

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/smoke-tester"
$SM status --repo <repo> -o "$OUT_DIR" [--run <run_id>]
```

- 有未完成运行 → 按 `next_step` 断点续跑。
- 全新运行 → 先跑驱动与环境预检：
  ```bash
  $SM doctor --env "$OUT_DIR/env.json" --repo <repo> -o "$OUT_DIR"
  ```
  若没有本地 `env.json`，按 [references/env-template.json](references/env-template.json) 向用户确认测试环境地址、登录接口与测试账号环境变量后落盘到 `"$OUT_DIR/env.json"`（确认 `docs/agentspace/` 不被提交进版本库）。

## 阶段 1 — 初始化冒烟计划（init）

```bash
$SM init --cases <WORKSPACE>/docs/agentspace/test-case-generator/cases/<slug>.md --env "$OUT_DIR/env.json" [--driver auto|agent-browser|playwright-mcp|none] [--allow-non-local --because "<原话>"] [--accept-draft --because "<原话>"] [--allow-pending-conflicts --because "<原话>"] --repo <repo> -o "$OUT_DIR"
```

脚本校验 Confirmed 状态、防打生产白名单、提取所有 `冒烟: 是` 的 `UI`/`HTTP` 用例并按 `依赖` 拓扑排序，生成唯一隔离前缀 `SMOKE_<run_id>`。

## 阶段 2 — 全自动登录（auth）

```bash
$SM auth --repo <repo> -o "$OUT_DIR"
```

按冒烟集涉及的全部逻辑角色调用测试环境登录接口（或读取 `token_env`），以 `0600` 权限落盘 `sessions.json`。若测试环境未关闭验证码、账号锁定或服务不可达，脚本直接报 `ENV_BLOCKED` 并将受影响用例标 `BLOCKED`，立即停止防死循环。

## 阶段 3 — 混合冒烟执行（run-http ↔ next/record）

按 `next_step` 交替推进，直到无 `PENDING` 用例或触发熔断：

1. **HTTP 冒烟（脚本全自动）**：
   ```bash
   $SM run-http --repo <repo> -o "$OUT_DIR"
   ```
   一次跑完当前所有依赖已满足的 HTTP 冒烟用例（含业务码防假绿、上游失败级联 `BLOCKED`、提取变量与自动挂清理）。
2. **UI 冒烟（逐条受控执行）**：
   - 取一条就绪 UI 用例：
     ```bash
     $SM next --repo <repo> -o "$OUT_DIR"
     ```
   - 严格按 [references/browser-driver.md](references/browser-driver.md) 使用 `agent-browser` CLI（优先）或 `playwright-mcp` 注入登录态、打开入口 URL、执行步骤、截图并采集控制台与关键接口响应，写出 `sm.py next` 指定的 `<evidence-input.json>`（位于 `"$OUT_DIR/runs/<run_id>/evidence/"`）；
   - 按 [references/verdict-rules.md](references/verdict-rules.md) 准确分类 `PASS | FAIL | BLOCKED | INFRA_ERROR` 后落账：
     ```bash
     $SM record --case <TC-ID> --verdict <PASS|FAIL|BLOCKED|INFRA_ERROR> --evidence <evidence-input.json> [--reason "<说明>"] --repo <repo> -o "$OUT_DIR"
     ```
   - 若有下游 HTTP 用例依赖该 UI 用例产出，下一跳 `next_step` 会自动切回 `sm.py run-http`。

## 阶段 4 — LIFO 数据清理与证据化报告（cleanup → report）

```bash
$SM cleanup --repo <repo> -o "$OUT_DIR"
$SM report --repo <repo> -o "$OUT_DIR"
```

- `cleanup` 按创建逆序调用全部已入队的删除接口，并汇报成功/失败计数；
- `report` 生成 `"$OUT_DIR/runs/<run_id>/report.md"`，向用户汇报四态统计（PASS / FAIL / BLOCKED / INFRA_ERROR）、报告完整路径、失败证据与原用例代码溯源、以及任何需要按 `SMOKE_<run_id>` 人工复核的未清理残留。

## 命令速查

```bash
sm.py doctor [--env <env.json>] [--driver auto|agent-browser|playwright-mcp|none] [--allow-non-local --because "<原话>"]
sm.py status [--run <run_id>]
sm.py init --cases <test-cases.md> --env <env.json> [--driver ...] [--accept-draft --because "<原话>"] [--allow-pending-conflicts --because "<原话>"] [--allow-non-local --because "<原话>"]
sm.py auth [--run <run_id>]
sm.py run-http [--run <run_id>]
sm.py next [--run <run_id>]
sm.py record --case <TC-ID> --verdict PASS|FAIL|BLOCKED|INFRA_ERROR --evidence <file.json> [--reason "..."] [--allow-console-error] [--expect-error-response]
sm.py cleanup [--run <run_id>]
sm.py report [--run <run_id>]
# 全局参数（子命令前后均可传）：--repo <path>（默认 CWD）、-o/--output-dir <path>（默认 <当前工作空间>/docs/agentspace/smoke-tester）、--log <path>、--run <run_id>
```

## 脚本退出码总表

| 退出码 | 含义 | 处置 |
|---|---|---|
| 0 | 预检通过 / 冒烟全部 PASS 并出报告 | 汇报结果 |
| 1 | **正常流转信号或门禁命中**（中间步骤待推进 / Draft 或未仲裁拦截 / 冒烟存在 FAIL、BLOCKED 或 INFRA_ERROR） | 按 `next_step` 处理或查看报告排障 |
| 2 | 执行异常（生产环境安全拦截 / 参数错 / 文件缺失 / JSON 损坏 / 驱动不可用） | 按错误与安全指引修正 |

所有子命令 stdout = 人类可读摘要 + **末行唯一一条** `next_step: <指令>`；详细日志写 `--log`（默认 `<out_dir>/sm.log`）。

## Reference map

| 需要 | 读 |
|---|---|
| 本地环境配置 `env.json` 模板与字段说明 | [references/env-template.json](references/env-template.json) |
| `agent-browser` / `playwright-mcp` 登录态注入、操作纪律与证据采集 JSON 格式 | [references/browser-driver.md](references/browser-driver.md) |
| PASS / FAIL / BLOCKED / INFRA_ERROR 四态分类与防假绿规则 | [references/verdict-rules.md](references/verdict-rules.md) |
