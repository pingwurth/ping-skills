---
name: test-case-generator
description: 基于需规/设计文档与真实代码生成测试案例，经两轮正交复核（需规反向追溯 + 代码实证与对抗边界）并由人工审核确认，输出可直接喂给 smoke-tester 的 Confirmed Markdown 用例集。用于："生成测试案例"、"写测试用例"、"根据需规和代码出测试案例"、"整理冒烟测试用例"、"核对需规与代码偏差"。不要触发于：写 JUnit 单元测试代码（用 java-unit-test-generator / batch-unit-test-generator）、直接对活环境执行冒烟测试（用 smoke-tester）、写设计文档（用 design-doc-writer）、代码审查（用 diff-review / function-bug-finder）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 测试案例生成 skill

一句话：**LLM 读需规与真实代码写用例、跑两轮正交复核；`scripts/tc.py` 管台账、复核次序、13 项确定性门禁与确认指纹；人工是偏差仲裁与确认的唯一拍板者。** 流程 = 恢复检查 → 登记需规与代码范围（init）→ 调研并写初版 Draft（偏差单列待仲裁）→ 第一轮复核（需规追溯）→ 第二轮复核（代码实证与对抗边界）→ 门禁校验与人工审阅确认（confirm）→ 移交 `smoke-tester`。

引擎与产物目录（设一次，全技能统一）：
- `TC="python3 <技能目录>/scripts/tc.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/test-case-generator"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$TC <子命令> --repo <目标仓库> -o "$OUT_DIR"`。

## 产物目录硬约束（必读）

- **所有技能执行产物与测试案例文档**（台账 `features/<slug>.json`、`active`、`tc.log` 及默认用例文档 `cases/<slug>.md`）默认统一写入 `<WORKSPACE>/docs/agentspace/test-case-generator/`（即 `"$OUT_DIR"`；用户明确指定别处落盘时通过 `init --out` 覆盖）。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `--repo <目标仓库>` 指定目标代码库，并在每次命令显式传 `-o "$OUT_DIR"`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/test-case-generator`，也支持 `TC_OUTPUT_DIR` 覆盖）。
- 汇报或移交 `smoke-tester` 前核对脚本输出的 `产物目录:` 必须等于 `<WORKSPACE>/docs/agentspace/test-case-generator`；若不一致须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。

## 权威优先级

冲突时以高者为准：**tc.py 实际行为（退出码 / 门禁结果） > `references/` > 本 SKILL.md > 自行判断**。脚本拒绝的推进不要绕过；发现文档与脚本行为不一致时，以脚本为准并向用户报告。

## 产物文件

| 路径 | 由谁产生 | 说明 |
|---|---|---|
| `<WORKSPACE>/docs/agentspace/test-case-generator/features/<slug>.json` | tc.py | 按特性隔离的台账（`active` 记活跃特性），**禁止手编**，只能经 tc.py 子命令修改 |
| `<WORKSPACE>/docs/agentspace/test-case-generator/tc.log` | tc.py | 详细执行日志，追加写 |
| `<WORKSPACE>/docs/agentspace/test-case-generator/cases/<slug>.md` | LLM / 人工 | 测试案例本体（默认路径，可用 `init --out` 覆盖）；确认后由 `tc.py confirm` 盖章 `状态: Confirmed` |

## 硬约束（全程有效，逐条编号）

1. **绝不修改目标库业务代码**。只允许写：`<WORKSPACE>/docs/agentspace/test-case-generator/` 下的测试案例 Markdown 文档、台账与日志（或经用户通过 `init --out` 显式指定的用例路径）。
2. **需规与代码冲突绝不擅自选边站**：发现需规与代码不一致、代码有未写进需规的隐含约束、或需规未实现时，**必须**登记进 `## 需规与代码偏差仲裁` 并标为 `待仲裁`，交由人工裁决；严禁盲从代码把缺陷写成预期结果，也严禁无视代码编造不存在的路由与字段。
3. **两轮正交复核不可跳过、不可颠倒**：必须先完成第一轮（需规反向追溯，`review --round 1`），再完成第二轮（真实代码实证与对抗边界，`review --round 2`）；两轮缺一不可，否则 `confirm` 直接拒绝。
4. **冒烟与非冒烟、可自动与 MANUAL 严格分层**：短信/邮件/第三方支付回调/定时任务等不可自动化的用例必须标 `执行方式: MANUAL` 且 `冒烟: 否`；冒烟用例禁止依赖非冒烟或 `MANUAL` 用例；每个 `HTTP` 冒烟用例必须附可执行的 ` ```smoke-http ` JSON 规约块。
5. **绝不把真实密码或 live token 写入用例文档**：只写逻辑角色名（如 `admin`/`user`），由 `smoke-tester` 的本地 `env.json` / 环境变量注入。
6. **Draft → Confirmed 只有一个通道**：人工审阅并清零全部 `待仲裁` 项、重跑 `$TC check --strict` 全过且获得用户明确批准后，执行 `$TC confirm --because "<用户原话摘要>"`；已确认文档改动前必须先 `$TC reopen --reason "<原因>"`，否则正文指纹漂移触发 `confirmed-drift` FAIL。
7. **台账只经 tc.py 子命令修改**，禁止手编 `<WORKSPACE>/docs/agentspace/test-case-generator/` 下的 JSON。

## 阶段 0 — 恢复检查（每次会话首先执行）

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/test-case-generator"
$TC status --repo <repo> -o "$OUT_DIR" [--feature <slug>]
```

- 有台账 → 按输出里的 `next_step` 续跑（`draft / review-2 / reviewed / done` 各有明确下一步）。
- 没有台账（exit 2）→ 全新流程，从阶段 1 开始。需规路径或代码范围未给全就先向用户要齐。

## 阶段 1 — 登记输入与知识库探测（init）

- **LLM 做**：确认特性名（ASCII slug，如 `role-manage`）、需规/设计文档路径（支持 `design-doc-writer` 文档或普通 PRD `.md`）、目标代码范围（后端接口/服务目录 + 前端路由/页面目录，尽量精准缩小范围），必要时指定 `--out` 落点。
- **脚本做**：
  ```bash
  $TC init --feature <slug> --spec <doc...> --scope <path...> [--out "$OUT_DIR/cases/<slug>.md"] [--accept-draft --because "<原话>"] --repo <repo> -o "$OUT_DIR"
  ```
  校验需规文档状态（头部显式标为 Draft 时默认拦截，须用户明确同意并带 `--accept-draft --because`）、校验 `--out` 位于产物目录或仓库内、`--scope` 位于仓库内（`--spec` 与 `--ref` 优先给仓库内相对路径，库外只读参考路径允许按原样登记并输出跨机提示）、自动探测知识库（`.codegraph/`、`.repowise/`、`knowledge/cards/index.md`、`openwiki/` 等）。已确认（`done`）的特性禁止直接 `--reset`，须先 `reopen`。
- 有补充参考文档时可用 `$TC kb-scan --ref <doc...> --repo <repo> -o "$OUT_DIR"` 登记。

## 阶段 2 — 事实调研与初版 Draft 生成

- **调研顺序**：先读需规文档全文，拆解每条验收条款（`R01, R02...`）；再按探测到的知识库（或直接读 `--scope` 代码）查清真实接口路由、HTTP 方法、请求/响应字段、业务错误码、鉴权/权限注解、状态机流转、前端页面路由与表单校验、数据删除/清理接口。
- **落笔**：严格按 [references/case-format.md](references/case-format.md) 骨架与 [references/example.md](references/example.md) 质量标杆写出 `"$OUT_DIR/cases/<slug>.md"`（头部 `格式版本: 1`、`状态: Draft`）。
- 写完先跑 `$TC check --feature <slug> --repo <repo> -o "$OUT_DIR"`，修掉所有结构级 FAIL（此时 `review-rounds` 与 `待仲裁` 为 WARN，进入复核）。

## 阶段 3 — 第一轮复核：需规反向追溯与完备性审查（review --round 1）

按 [references/review-rubric.md](references/review-rubric.md) 第一轮清单执行——**逐条拿着需规反查用例**，揪出漏测条款、含糊预期、等价类注水重复和需规歧义；修订 `test-cases.md` 并在 `## 复核记录` 记入第一轮结论后落账：

```bash
$TC review --round 1 --summary "<本轮补齐/删改/标出偏差的具体结论>" --feature <slug> --repo <repo> -o "$OUT_DIR"
```

## 阶段 4 — 第二轮复核：真实代码实证与对抗边界审查（review --round 2）

按 [references/review-rubric.md](references/review-rubric.md) 第二轮清单执行——**逐条拿着真实代码反查用例**，核验每一处路径/字段/错误码/权限注解，补齐前端拦住但后端必须直测的 `HTTP` 异常/越权/状态机/幂等用例，收紧冒烟集依赖与清理动作；修订 `test-cases.md` 并在 `## 复核记录` 记入第二轮结论后落账：

```bash
$TC review --round 2 --summary "<本轮代码实证修正与新增对抗边界结论>" --feature <slug> --repo <repo> -o "$OUT_DIR"
```

## 阶段 5 — 严格门禁与人工审核确认（check → confirm）

1. 运行严格校验：
   ```bash
   $TC check --strict --feature <slug> --repo <repo> -o "$OUT_DIR"
   ```
   修掉除「待人工裁决的偏差项」以外的全部 FAIL/WARN。
2. **呈现给用户审核**：
   - 突出列出 `## 需规与代码偏差仲裁` 中的每一条 `待仲裁` 项及建议裁决；
   - 汇报总用例数、冒烟子集清单（UI 条数 / HTTP 条数 / 排除的 MANUAL 条数）以及用例文档路径，请用户审阅（用户可直接编辑 Markdown 或口头给出修改与仲裁意见）。
3. 按用户意见修改文档并更新仲裁状态后，若文档正文发生改动需重跑 `$TC review --round 2 --summary "<按人工仲裁同步复验结论>" --repo <repo> -o "$OUT_DIR"` 刷新复核指纹，再跑 `$TC check --strict` 直到 0 FAIL，最后在用户明确确认后盖章：
   ```bash
   $TC confirm --because "<用户确认原话摘要>" --feature <slug> --repo <repo> -o "$OUT_DIR"
   ```
   确认后向用户给出交付路径及衔接 `smoke-tester` 的启动命令。已确认文档如需再改，先 `$TC reopen --reason "<原因>" --repo <repo> -o "$OUT_DIR"`。

## 命令速查

```bash
tc.py status [--feature <slug>]
tc.py init --feature <slug> --spec <doc...> --scope <path...> [--out <md>] [--accept-draft --because "<原话>"] [--reset]
tc.py kb-scan [--feature <slug>] [--ref <doc...>]
tc.py review --round <1|2> --summary "<复核结论>" [--feature <slug>]
tc.py check [--strict] [--feature <slug>]
tc.py confirm --because "<用户确认原话>" [--feature <slug>]
tc.py reopen --reason "<重开原因>" [--feature <slug>]
# 全局参数（子命令前后均可传）：--repo <path>（默认 CWD）、-o/--output-dir <path>（默认 <当前工作空间>/docs/agentspace/test-case-generator）、--log <path>、--feature <slug>
```

## 脚本退出码总表

| 退出码 | 含义 | 处置 |
|---|---|---|
| 0 | 门禁全 PASS / 确认完成 / 查询正常完成 | 按 `next_step` 推进或移交 `smoke-tester` |
| 1 | **正常流转信号，非失败**（未到终态、Draft 需规待放行、门禁有 FAIL、复核未完） | 按 `next_step` 处理后继续 |
| 2 | 执行异常（参数错 / 台账缺失或损坏 / 路径越界 / IO 错误） | 读错误信息修正，禁止手改台账 |

所有子命令 stdout = 人类可读摘要 + **末行唯一一条** `next_step: <指令>`；详细日志写 `--log`（默认 `<out_dir>/tc.log`）。

## Reference map

| 需要 | 读 |
|---|---|
| `test-cases.md` 完整骨架、`smoke-http` / `smoke-cleanup` JSON 规约、13 项门禁码速查 | [references/case-format.md](references/case-format.md) |
| 第一轮（需规追溯）与第二轮（代码实证 + 对抗边界）正交复核清单 | [references/review-rubric.md](references/review-rubric.md) |
| 完整达标范例（含 UI + HTTP + MANUAL + 仲裁表，直接过全门禁） | [references/example.md](references/example.md) |
