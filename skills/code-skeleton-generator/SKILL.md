---
name: code-skeleton-generator
description: 把已确认的详细设计文档落成可直接编译的代码骨架。用于：用户给出设计文档后生成骨架代码（声明 + 桩，每个方法一条 TODO 写主干逻辑）、按知识库模板（knowledge/template/）起新文件、给新代码过编码规矩关卡（单一职责 / 开闭 / 依赖倒置等硬指标，Checkstyle + ArchUnit + ESLint）。典型触发："生成代码骨架"、"写骨架"、"根据设计文档生成代码"、"搭骨架"、"给这几个文件跑一下编码规矩"。不要触发于：需求分析与设计文档（用 design-doc-writer）、往骨架里填实现逻辑、代码评审（用 diff-review）、生成仓库 wiki（用 knowledge-wiki）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 代码骨架生成 skill

一句话：**LLM 读设计文档与模板写骨架；`scripts/sk.py` 管登记、计划、关卡、台账；用户是唯一决策者。** 流程 = 登记设计文档 → 文件计划（用户批准）→ 写骨架 → 四道关卡循环到全 PASS → 交付摘要 + 待实现清单。编码规矩的条例与阈值在 [references/coding-rules.md](references/coding-rules.md)，骨架怎么写在 [references/skeleton-rules.md](references/skeleton-rules.md)。

引擎与产物目录（设一次，全技能统一）：
- `SK="python3 <技能目录>/scripts/sk.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入，`$SK` 已含 `python3`）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/code-skeleton-generator"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$SK <子命令> --repo <目标仓库> -o "$OUT_DIR"`。

## 产物目录硬约束（必读）

- **所有技能执行产物与中间文件**（`state.json`、`plan.json`、`gen/`、`todos.md`、`sk.log` 等）**必须**写入 `<WORKSPACE>/docs/agentspace/code-skeleton-generator/`（即 `"$OUT_DIR"`）。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终通过 `--repo <目标仓库>` 指定目标仓，并在每次命令中显式传 `-o "$OUT_DIR"`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/code-skeleton-generator`，也支持 `SK_OUTPUT_DIR` 覆盖）。
- 汇报或收工前核对脚本输出的 `产物目录：` 必须等于 `<WORKSPACE>/docs/agentspace/code-skeleton-generator`；若不一致须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。

## 权威优先级

冲突时以高者为准：**sk.py 实际行为（退出码 / 关卡结果） > `references/` > 本 SKILL.md > 自行判断**。脚本拒绝的推进不要绕过；发现文档与脚本行为不一致时，以脚本为准并向用户报告。

## 产物文件

| 路径 | 由谁产生 | 说明 |
|---|---|---|
| `<WORKSPACE>/docs/agentspace/code-skeleton-generator/state.json` | sk.py | 台账（设计文档指纹、文件计划、阶段、放行记录），**禁止手编**，只能经 sk.py 子命令修改 |
| `<WORKSPACE>/docs/agentspace/code-skeleton-generator/plan.json` | LLM | 文件计划批次文件（用写文件工具生成，格式见 skeleton-rules.md） |
| `<WORKSPACE>/docs/agentspace/code-skeleton-generator/gen/` | sk.py | 渲染出来的规则配置与各工具的输出日志，排障时看这里 |
| `<WORKSPACE>/docs/agentspace/code-skeleton-generator/todos.md` | sk.py | 待实现清单，交给「详细逻辑实现」那一步 |
| `<WORKSPACE>/docs/agentspace/code-skeleton-generator/sk.log` | sk.py | 运行日志 |
| 计划里的文件（`<repo>` 下） | LLM | 骨架本体 |

## 硬约束（全程有效，逐条编号）

1. **设计文档必须由用户提供**，而且是已确认的（`状态: Confirmed`，或头部区一个状态行都没有的外部文档——状态行的值写成小写、中文「草稿」这类不认识的值一律按 Draft 拦，头部区出现过一个 Draft 就按 Draft；加粗、`Status` 键都认得；宁可多拦）。
2. **只写计划里的文件**。计划外的既有文件一个都不碰；`pom.xml`、`package.json`、构建配置一律不改，也不往宿主仓库写测试。
3. **计划先批后写**：`plan --batch` 的表原样给用户看，得到明确同意后 `plan --approve --because`，之后才能写文件、才能 `check`。
4. **骨架只写声明 + 桩 + 一条 TODO**：类 / 字段 / 方法签名 / 注解 / Javadoc，方法体是一条 `// TODO 主干逻辑` 加一个桩，不写实现。骨架必须能直接编译。
5. **模板只去 `knowledge/template/` 找**，找不到合适的自己写（计划里 `template` 写 `null`）；不手改 `knowledge/` 下的任何东西。
6. **关卡不 PASS 不收工**：形态 → 规矩 → 编译 → 架构逐道过；SKIPPED（没工具）和 ERROR（环境问题）都不算过，要么补工具，要么用户明确同意后 `check --waive <关卡> --because` 审计放行。FAIL 是真查出了问题，放行不了；关卡以后自己过了，之前的放行记录自动作废。
7. **改既有文件只做登记式修改**（路由表、依赖注入配置、枚举追加这类）：每一条都要在计划里写 `reason`，交付摘要会报它删了多少行。
8. **台账只经 sk.py 子命令修改**；构建与 lint 工具（mvn、tsc、Checkstyle、ArchUnit、ESLint）也只经 sk.py 调用，不自己手跑。
9. **目标库规范优先**：`init` 会列出宿主自带的 lint 配置和知识库模板里的惯例，规矩的默认阈值与它们冲突时，以目标库为准（项目覆盖文件见 coding-rules.md）。

## 阶段 0 — 恢复检查（每次会话首先执行）

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/code-skeleton-generator"
$SK status --repo <repo> -o "$OUT_DIR"
```

- 有台账 → 按输出里的 `next_step` 续跑（阶段 init / planned / approved / done 各有各的下一步）。
- 没有台账（exit 2）→ 全新流程，从阶段 1 开始。设计文档还没给就问用户要，**不要自己写**。

## 阶段 1 — 登记（init）

| | |
|---|---|
| LLM 做 | 向用户拿到设计文档路径；仓库里已有规范文档 / 自定义阈值就准备项目覆盖文件 |
| 脚本做 | `$SK init --design <doc> --repo <repo> -o "$OUT_DIR" [--compile-cmd ".."] [--rules <覆盖.json>]`：校验文档（必须是 `.md`、状态行）、记指纹、认栈（先 `knowledge/wiki.json`，再认构建文件）、认模板目录并列出第一层的人工模板、工具预检、列出宿主自带的 lint 配置 |
| 问用户 | 没有构建工具可用时编译命令是什么（`--compile-cmd`）；团队的规矩与默认阈值不一样时要不要覆盖 |
| 禁止推进 | 设计文档缺失或仍是 Draft（除非用户带 `--accept-draft --because` 明确同意） |

## 阶段 2 — 计划（plan）

| | |
|---|---|
| LLM 做 | 读设计文档（接口设计、核心逻辑、数据库、UI 各节）与 `knowledge/template/README.md`，将 `plan.json` 写到 `"$OUT_DIR/plan.json"`：每条 {path, action, role, template, reason, from}；执行 `$SK plan --batch "$OUT_DIR/plan.json" --repo <repo> -o "$OUT_DIR"` 校验；**把打印的计划表原样给用户看** |
| 脚本做 | 校验（create 的文件必须不存在、modify 的必须存在且写 reason、模板引用必须真在 `knowledge/template/` 里且角色与 `role` 一致、路径不越界）；`$SK plan --approve --because "<用户原话摘要>" --repo <repo> -o "$OUT_DIR"` 记批准 |
| 问用户 | 计划是否批准（文件清单、哪些套模板哪些手写、要改哪些既有文件） |
| 禁止推进 | 用户没明确批准；批准后改了计划，批准自动作废，要重新批 |

## 阶段 3 — 写骨架

按 [references/skeleton-rules.md](references/skeleton-rules.md)：读 `.tmpl` 文件头的共识与 `NOTES.md` 里该角色的说明 → 套模板或手写 → 每个有方法体的方法一条 TODO。写完直接进阶段 4。

## 阶段 4 — 关卡（check）

```bash
$SK check --repo <repo> -o "$OUT_DIR"          # 默认编译超时 900 秒，大仓库可 --timeout 1800
```

| 关卡 | 查什么 | 谁来查 |
|---|---|---|
| 形态 | 文件在且非空、没有残留的模板占位符与模板头、Java 的 package 与 public 类型名跟文件对得上、`.vue` 有 `<script>` | sk.py 自己 |
| 规矩 | 编码规矩的源码级部分（体量、命名、骨架形态、import 卫生、TS 的依赖方向） | Checkstyle（Java）、ESLint（TS / Vue） |
| 编译 | 骨架能不能直接编译 | 宿主自己的构建（Maven / Gradle / vue-tsc / tsc，或 `--compile-cmd`） |
| 架构 | 编码规矩的架构级部分：Java 分层方向、面向接口、包间无环（标准输出与字段注入是「实现期」规矩，只在 `sk.py rules --profile impl` 时查）；TS / Vue 计划内文件之间的循环依赖（SRP-8）与深度模块入口边界（DIP-4，项目可选、默认关） | ArchUnit（Java 编译产物）；TS / Vue 由 sk.py 自己解析 import 建图，不需要外部工具 |

便宜的先跑、先挂先停。**FAIL 就按清单修骨架再跑**（最多 8 轮，超过 `check --reset-rounds` 要先让人看）；SKIPPED / ERROR 先看 `gen/` 里的日志补环境，补不了再问用户是否放行。

两个边界：计划里没有要编译的文件（纯登记式修改）时编译关卡是「不涉及」，不算卡；`--waive` 只给真用上的关卡记账——关卡 PASS 或 FAIL（放行不了）时给了也不留记录。

几个容易误判的地方：某个 Java 文件语法坏了，规矩关卡把它单列成一条 `PARSE`，其余文件的发现照常报——修那个文件，不是修环境。计划里有文件压根没法编译（上面没有 `package.json` 的 TS、不在任何构建模块里的 Java）时，编译关卡是 SKIPPED，不是 PASS。自定义 `--compile-cmd` 打出的错误如果不是 Maven / javac / tsc 的格式，只会得到 PASS 或 ERROR，完整输出在 `gen/compile-N.log`。

## 阶段 5 — 收工

四道关卡全 PASS 时 check 自动置 done，打印交付摘要（新增 / 修改了哪些文件、模板套用与手写的角色、改既有文件删了多少行、TODO 数）并写 `todos.md`。向用户**逐文件汇报**，手写的角色提醒补 `NOTES.md` 或加角色后重跑 `kw.py template`；下一步是详细逻辑实现（`sk.py rules --profile impl` 复查时继续用同一份规矩）。

## 命令速查

```bash
sk.py tools [--install]                      # 工具自检；--install 把缺的装到 ~/.cache/code-skeleton-generator/
sk.py status                                 # 中断恢复入口
sk.py init --design <doc> [--compile-cmd ..] [--rules a.json] [--accept-draft --because ".."] [--reset]
sk.py plan --batch <plan.json>               # 登记并校验文件计划
sk.py plan --approve --because "<原话摘要>"   # 记录用户批准
sk.py check [--waive shape,rules,compile,arch --because ".."] [--timeout 秒] [--classes <target/classes>] [--compile-cmd "<命令>"] [--reset-rounds]
sk.py rules --files <a.java> <b.vue> [--modify-files <c.java>] [--profile skeleton|impl] [--rules a.json] [--compile [--compile-cmd ".."]] [--arch | --classes <target/classes>] [--skip-rules] [--json]
# check --classes "" 清除自定义的编译产物目录；--compile-cmd 记进台账、之后的 check 沿用，传 "" 清除
# （init 已建台账后再改编译命令走这里：init 要 --reset 才能重来，会作废已批准的计划）
# rules 不传 --rules 时沿用 init 登记的项目覆盖
# plan 的 --batch 与 --approve 不能同时给：先登记、给用户看过，再单独批准
# 全局参数：--repo <path>（默认 CWD）、-o/--output-dir <path>（默认 <当前工作空间>/docs/agentspace/code-skeleton-generator）、--log <path>；子命令前后均可传
```

## 脚本退出码总表（全部子命令一致）

| 退出码 | 含义 | 处置 |
|---|---|---|
| 0 | 完成 / 关卡全 PASS | 按 next_step 推进 |
| 1 | **正常流转信号，非失败**（设计文档是 Draft / 计划待批准 / 关卡有 FAIL、SKIPPED、ERROR / 修复轮次超限） | 按 next_step 处理后重试 |
| 2 | 执行异常（参数错 / 台账缺失或损坏 / IO 错误） | 读错误信息修正；台账问题只能用子命令修复 |

所有子命令 stdout = 人类可读摘要 + **末行唯一一条** `next_step: <指令>`；详细日志写 `--log`（默认 `<out_dir>/sk.log`）。记录在案的例外：**argparse 参数错误**发生在日志重定向前——usage 打印到 stderr、stdout 为空、exit 2。

## Reference map

| 需要 | 读 |
|---|---|
| 编码规矩每一条的硬指标、阈值来源、项目覆盖、不设关卡的原则 | [references/coding-rules.md](references/coding-rules.md) |
| 桩怎么写、TODO 主干逻辑怎么写、模板怎么套、plan.json 格式 | [references/skeleton-rules.md](references/skeleton-rules.md) |
| 工具自举、离线内网、关卡 SKIPPED / ERROR 排障 | [references/tooling.md](references/tooling.md) |
