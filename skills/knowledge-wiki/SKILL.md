---
name: knowledge-wiki
description: >-
  Bootstrap and keep fresh a repository's code knowledge wiki: AGENTS.md routing,
  a deterministic entry index (knowledge/entries/), per-module×role code templates
  (knowledge/template/), on-demand LLM feature cards (knowledge/cards/), an OpenWiki
  narrative layer, a dependency ledger (who calls which contract, who reads or writes
  which table, with evidence), plus doctor/refresh/map. Also writes or rewrites a named feature's
  card (interfaces, related-system interfaces, middleware usage, tables, components, main
  flows, an evidence link on every fact).
  Use when the user arrives at a new repository and wants a knowledge base or onboarding,
  or asks to initialize, refresh, health-check or map an existing one, or to write a card: "搭建代码知识库",
  "初始化 wiki", "给这个仓库做 onboarding", "生成入口索引", "生成代码模板/脚手架", "更新 wiki",
  "保鲜", "wiki 体检", "未归类文件", "补注", "生成知识卡片", "写知识卡片", "给 X 写张卡",
  "重写 X 的卡片", "补卡", "这张卡过期了", "依赖台账", "谁调了这个接口", "改这张表影响哪些功能".
argument-hint: "[path|<功能…>] [help] [--refresh|--doctor|--map] [--card <功能…>] [--entry <路径…>] [--template <路径…>]"
---

# /knowledge-wiki

把一个仓库的代码知识搭成六个知识层（基础设施清单是可选层）、一份真源、一个入口，并且能确定性地保鲜：

| 层 | 在哪 | 谁产出 |
|---|---|---|
| 入口索引 | `knowledge/entries/`：每个功能入口所属的类/文件一页，带调用链与证据 | `kw.py entries` + `pages`（零 LLM） |
| 知识卡片 | `knowledge/cards/`：一个功能一张详细设计（接口、表、组件、主干流程图、关联系统接口、中间件与应用场景），开头带标签，每条事实带证据；卡片索引在 `cards/index.md` | agent 按需写（「写卡」一节）；`kw.py cards` 管名单、标签与指纹 |
| 代码模板 | `knowledge/template/`：每个模块每种角色一份模板（Controller、Service、Mapper……） | `kw.py template`（零 LLM）；说明来自 `NOTES.md`。第一层其余位置放人工维护的模板（仅人工，LLM 不写不改不删），自动模板只在 `roles/` |
| 基础设施清单 | `knowledge/infra.json` + `knowledge/infra.md`：仓库内工具类/公共辅助函数与已引入公共库（供 `code-implementer` 优先查复用） | `kw.py infra`（零 LLM、无索引可跑）；团队推荐/禁用约定写在 `knowledge/infra-notes.md` 生效区 |
| 叙事 | `openwiki/`：架构、流程、坑，每条论断带证据指纹 | `openwiki` skill（agent 写） |
| 人工 | `knowledge/*.md`：人写的实现走查 | 人 |

卡片与接线产物的格式模板（卡片骨架、AGENTS 路由块、README……）在 `templates/`，脚本渲染时取用。之外的两个接线物：**入口**是 `AGENTS.md` 的 `knowledge-wiki` 路由块（`kw.py render` 产出）；**索引**是 `.codegraph/`（检索与抽取源）与 `graphify-out/`（地图，CodeGraph、Graphify 产出），不入库。代码模板里代表文件每种声明（类型 / 变量 / 函数）最多登记 3 条、名字换成占位符，加同类的共识与变体，细节见 [references/template.md](references/template.md)。

**依赖台账**（`knowledge/ledger.json`，人读的 `ledger.md`）是脚本从索引与源码 join 出来的事实，零 LLM：一个功能调出哪些契约、读写哪些表、收发哪些主题、用了哪些缓存、属于哪个系统，每条带证据行与来源（`extracted` 源码里明写 / `inferred` 沿调用边推得）。写卡先看它；问「谁调了这个契约」「改这张表影响哪些功能」也先查它。调用边是启发式的，它是带证据的线索，不是结论——没列到的不等于没有，下结论前点开证据行核。细节见 [references/pipeline.md](references/pipeline.md) 的「依赖台账」。

引擎（设一次，全技能统一）：`KW="python3 <技能目录>/scripts/kw.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入；下同）。用法：`$KW <子命令> --repo .`——`$KW` 已含 `python3`，直接执行。

本文件只管路由与骨架：进了哪个模式，先读该模式指向的 reference 再动手——流程细节、话术与排障都在那边。

## 模式

| 用户说 | 做什么 |
|---|---|
| 新仓库、搭知识库、初始化（无参数） | 走「引导流程」，八个确认点逐个停 |
| 裸参数一个词（不是已存在的目录） | 当作功能 id：`$KW resolve <词>` 认得出就走「写卡」（与 `--card` 同一条路）；是已存在的目录才按 `[path]` 走引导/体检 |
| `--refresh`、更新 wiki、保鲜 | 先跑 `$KW refresh`（空跑）看这一轮的影响，再按 [references/refresh.md](references/refresh.md) 走 |
| `--doctor`、体检 | 跑 `$KW doctor`，按表逐项说明并提议修法，不动手 |
| `--map`、地图 | 重建 Graphify 地图并对照叙事页，见 refresh.md |
| 谁调了谁、依赖、影响面（谁调了这个契约、改这张表影响哪些功能、某功能依赖什么、本仓库用的是什么概念） | `$KW ledger` 看汇总，`$KW ledger --feature <功能 id>` 看一个功能的依赖切片；契约方法名、表名在 `ledger.md` 里搜。要给程序读加 `--json`。把带证据行的结果原样给用户，说明里分清「没有功能调到」「无人调用」「调用边没连上」。本体与绑定用 `$KW ontology`；架构治理规则用 `$KW rules`（`--freeze --write` 冻基线） |
| `--card <功能…>`、写卡、补卡、重写某张卡 | 走「写卡（按需）」一节（用户点名哪个功能才写；只说「补卡」不点名，就先列缺卡、过期的卡让用户点） |
| `--entry <路径…>`、用户点名某段代码/文件/目录，要它进入口索引 | 确认是真入口后按下面「点名入口」登记，重跑生成（[references/bootstrap.md](references/bootstrap.md) 阶段 2） |
| `--template <路径…>`、用户点名某文件/目录，要代码模板 | 按下面「点名模板」加角色重跑（[references/template.md](references/template.md)） |
| `help`、`--help`、用法、怎么用 | 把上面的「模式」表原文转述给用户，停 |

- **点名入口**：往 `wiki.json` 的 `extra_entries` 加一条（`file` 或 `glob` 二选一，加 `kind`，可带 `symbol`、`trigger`），重跑 `$KW entries --write`、`$KW pages --write`。
- **点名模板**：往 `wiki.json` 的 `roles` 加一条 `glob` 角色认领它，重跑 `$KW template`。点名的文件已有角色（已有模板）时输出会点名重叠：问用户**覆盖**（角色写 `"overlap": "preempt"`，点名的先认）还是**共存**（`"coexist"`，两份模板并存），写进 wiki.json 再 `--write`。

## 不可破的规矩

1. **确定性第一**：扫描、入口索引、模板、接线全由脚本产出。同样输入跑两遍必须字节相同——不要手改生成物，改输入（`knowledge/wiki.json`、`NOTES.md`）再重跑。
2. **LLM 只做四件事**：认识工作空间（补登记表缺口）、起草补注（`NOTES.md` 里模板的说明，人定稿）、写知识卡片（按需，见「写卡」）、写 OpenWiki 叙事页。其余一律交给 `$KW`。
3. **八个确认点必须停**：把脚本输出原样给用户看，等明确同意再往下。不要替用户做裁决。
4. **只写 `knowledge/` 与接线文件**；不写任何索引库；提交只 `git add` 明确路径（仓库里可能有别人未提交的改动）。
5. **不执行仓库代码**：只用 `$KW`、`codegraph`、`graphify`、`openwiki` 这些工具，不跑构建、不跑测试来"了解"仓库。
6. **产物里不写提交号和时间戳**，内容没变文件就不变。
7. **缺卡要报**：登记表里有功能而没有卡不算错，但收尾时必须把缺的是哪几张告诉用户——`$KW cards` 会点名列出（清单在 `knowledge/cards/缺卡清单.md`），原样转述，不要只报个数。

## 引导流程（新仓库，或已有一半的仓库）

细节、话术与排障在 [references/bootstrap.md](references/bootstrap.md)。先设 `KW`，全程用 `--repo <仓库>` 或在仓库根执行。

| 阶段 | 命令 | 你要做的事 | 停 |
|---|---|---|---|
| 0 预检 | `$KW doctor --preflight` | 缺什么工具就给安装命令，停 | 缺工具 |
| 1 认识 | `$KW stack` → 确认后 `$KW stack --write` | 四步见 bootstrap.md 阶段 1：看结构、补栈、配角色、跨栈分档（跨前后端必配：`tiers` 把入口索引按前端/后端分层）；已有知识源的处置在脚本输出的「待确认」里 | **① 技术栈、模块、扫描器、角色、分档** |
| 2 抽取 | `codegraph init -y .`（已有索引则跳过）→ `$KW entries` → `$KW entries --write` | 按栈与种类报数量；列出"疑似漏识别"的文件并判断真伪 | **② 入口清单** |
| 3 入口索引 | `$KW pages` → `$KW pages --write` | 抽看 3 页（Java 一个 Controller、一个 BFF 路由文件、一个 Tauri command 文件） | — |
| 4 功能登记 | `$KW cards`（模块多时 `--by package` 出草案）→ `$KW cards --write` → 改登记表 → 用户点了要写的卡就走「写卡」 | 提议功能怎么切，给用户功能表和规模，问这次写哪几张 | **③ 功能怎么切、这次写哪几张** |
| 5 模板 | `$KW template` → `$KW template --write` | 把「模块 × 角色」表和「没归角色的文件」给用户看，见 [references/template.md](references/template.md) | **④ 角色表与没归角色的文件**；**⑤ 补注草稿审阅** |
| 6 接线 | `$KW render` → `$KW render --write`（有 Makefile 且用户要就加 `--makefile`；没有 `CLAUDE.md` 就加 `--claude-md`） | 逐文件给用户看 diff | **⑥ 接线文件** |
| 7 叙事 | 调 `openwiki` skill（没有 `openwiki/` 用 init，有则 update） | 先告知预计页数；生成的规矩已写进 `openwiki/INSTRUCTIONS.md` | **⑦ 叙事层规模** |
| 8 存储 | `git status --short` | 列出入库清单；`openwiki/`、`knowledge/`、`AGENTS.md`、`CLAUDE.md`、`.gitignore`、`.openwikiignore`、`Makefile`（用了 `--makefile` 才有） | **⑧ 提交** |
| 9 演练 | `$KW doctor`、`$KW stale`、`$KW cards`（空跑） | 给用户一张"以后怎么用"的说明 | — |

**已有一半的仓库**（已有 `openwiki/`、`.qoder/repowiki`、`knowledge/` 等）：先 `$KW doctor` 看哪层坏了；对每个已有知识源问「纳入 / 忽略 / 移出版本库」，只重做坏的那层，其余阶段照走但确认点可以合并。已有 `knowledge/cards.json` 的，阶段 4 只剩把 `$KW cards` 报的「没归功能的入口」归位；缺卡与过期的卡按需走「写卡」。

**会话中断 / 上下文被压缩后恢复**：重读本文件，跑 `$KW doctor` 与 `$KW cards`（空跑），按 [references/bootstrap.md](references/bootstrap.md) 的「中断恢复」从磁盘产物推断走到哪一步再继续。进度物化在文件里，不在对话里。

## 写卡（按需）

给用户点名的功能写知识卡片。一张卡 = 一个功能的详细设计：从哪进、碰到哪些接口和表、和别的系统怎么来往、用了哪些中间件、主干怎么走；每条事实带证据链接，必要的主干逻辑配图。卡片、登记表、指纹、问题清单都在仓库的 `knowledge/` 下，各在哪、谁写见 [references/cards.md](references/cards.md)。

**前置**：仓库走完上面的阶段 0–4——有 `knowledge/wiki.json`、`knowledge/entries/entries.json`、`knowledge/cards.json` 和 CodeGraph 索引。缺哪个就先去跑它，停下。不在仓库根执行时：`kw.py` 一律带 `--repo <仓库>`，`codegraph_explore` 带 `projectPath`。

| 步 | 做什么 | 停 |
|---|---|---|
| 1 定目标 | `$KW resolve <用户点的功能>…`：对到登记表上的功能，报出卡现在的状态 | 对上好几个功能：列出来让用户点 |
| 2 登记 | 功能不在登记表里才做：加进 `knowledge/cards.json`，`$KW cards` 确认没有「认不出的入口」 | 范围是你猜的（哪些相邻入口算同一个功能），或拿不准并进已有功能还是新立一项：问用户 |
| 3 起点 | `$KW cards --brief <id>`：入口表、上游调用点、依赖台账（这个功能调出 / 提供哪些契约、读写哪些表、收发哪些主题、用了哪些缓存，每条带证据行）、要读的索引页、落盘路径与开头的 front matter（`tags` 行由你填，brief 列了本仓库已有的标签） | — |
| 4 写卡 | 照 [templates/card.md](templates/card.md) 探索、写卡：第 3、10、11 节先照依赖台账写，再读代码补它没有的。一张自己写；多张每张派一个子 agent（说明在 [references/card-agent-brief.md](references/card-agent-brief.md)） | 仓库里还没有一张卡：写完给用户看样式 |
| 5 校验 | `$KW cards`：这一张是「待盖戳」、「说明」一列空白；图能解析（见 [references/write-card.md](references/write-card.md)「验图」）；写卡的人报的发现逐条对着代码核过；依赖台账里的依赖逐条点开证据行核过——写了的带证据，核过不成立的写了理由 | — |
| 6 盖戳 | `$KW cards --write`：记指纹与依赖台账切片摘要（之后台账变了这张卡会过期），重写卡片索引 `knowledge/cards/index.md`，并在问题清单里给这批卡留「待补」的行 | — |
| 7 记发现 | 把核过的发现填进 `knowledge/cards/问题清单.md`（没有就写「没有新发现」），`$KW cards` 不再报「问题清单待填」 | — |
| 8 收尾 | `$KW doctor`；按「不可破的规矩」第 7 条把缺卡原样告诉用户 | — |

**用户怎么点**

点名的每种结果怎么办（新鲜的问要不要重写、缺卡/过期/开头不对的直接写）、没点名时怎么办（列缺卡与过期的卡让用户点、不要替用户挑、说「全部」才全写、一批不超过六张、「随便写一张试试」挑单入口功能），见 [references/write-card.md](references/write-card.md) 的「定目标」表与「用户没点名时」——第 1 步本来就要读它。

- 一次点了几个：每个走一遍第 2–5 步，最后一起盖戳、记发现。
- **会话中断 / 上下文被压缩后恢复**：`$KW cards` 空跑报什么补什么——「待盖戳」的先校验再盖戳，「问题清单待填」的从 `knowledge/cards/子代理回报.md` 取回报核对；回报文件不在就问子 agent（或重写那张卡）；报「卡片索引落后」的加 `--write` 重写。

**写卡的规矩**（接上面的「不可破的规矩」）

1. **只写四样**：`knowledge/cards.json`（登记新功能）、卡片、问题清单、`knowledge/cards/子代理回报.md`（子 agent 回报的草稿，填完问题清单就删，不入库）。不提交，用户要提交时只 `git add` 明确路径。
2. **盖戳由主会话统一做**（盖戳 = `cards --write` 记证据指纹）：写卡的子 agent 不跑 `--write`。没盖戳的卡不会在问题清单里留位，`$KW cards` 退出码 1。校验、验图、核发现、通读都在盖戳之前做完：盖戳之后再改一个字都要重新盖戳，而手改之后重新盖戳，问题清单都会再多留一行待补（`--write` 自己修的行号漂移、自动改指的入口索引页链接不算改过，不留行）。
3. **发现核过才记**：「没接进」「没调用方」「没实现」这类否定性结论，先到定义处全文搜一遍再写。

定目标每种结果怎么办、登记新功能、派子 agent、重写卡、问题清单的写法与排障，都在 [references/write-card.md](references/write-card.md)。

## 快速参考

```
$KW stack [--write]        认识工作空间：栈、模块、角色；--write 生成 knowledge/wiki.json
$KW ontology [--all]      本体：概念、关系，与本仓库各栈的入口种类 / 角色绑到了哪一类、哪些还没绑（只看不写）
$KW ledger [--workspace <文件>] [--write]  依赖台账：契约、表、主题、缓存、前端调后端（fetches）、业务域；--feature <id> 看单功能切片，--merge 出跨仓库合并视图，--json 给程序读
$KW rules [--workspace <文件>] [--freeze [--write]]  架构治理规则：6 种内置规则 + 基线冻结（前 5 种只读已提交 JSON，CI 无需索引；有新增违规退出码 1）
$KW refresh [--workspace <文件>] [--sync] [--check] [--json] [--write] [--force]   保鲜：先出这一轮入口对登记表、卡片与依赖台账的影响（移除的入口逐条说去哪了）；
                                 --sync 先同步 CodeGraph 索引；--check 只检不写（有漂移退 1，供 hook / CI）；--json 出结构化摘要（含 OpenWiki 过期页）；
                                 --write 依次重生成 entries → pages → template → [infra] → render → ledger → cards
                                 （已有 knowledge/infra.json 时顺带重跑 infra；有索引与登记表才有 ledger），会让登记表多出「认不出」时停下
$KW entries [--write]      扫描功能入口，写 knowledge/entries/entries.json，与上次做差（移除的入口逐条说去哪了）
$KW pages [--write]        生成入口索引页（内容没变的文件不重写）
$KW cards [--workspace <文件>] [--by package|route] [--write]  知识卡片：功能登记表、业务域与词表提醒、状态与指纹、卡片索引（--legacy 只给 evidence.json 丢了之后用）
$KW cards --brief <id>     一个功能的 brief（给 agent 写卡用的起点材料）
$KW resolve [--workspace <文件>] <词>…  把用户点的功能或业务域对到登记表上（写卡第 1 步）
$KW template [--write]     生成代码模板（模块 × 角色各一份）+ README
$KW infra [--json] [--write]  基础设施清单：零索引扫描仓库工具类/公共库并合并 knowledge/infra-notes.md 生效区，写 knowledge/infra.json 与 infra.md
$KW stale                  OpenWiki 证据指纹比对，列出过期页（有过期或没比对过的退出码 1）
$KW doctor [--preflight]   体检
$KW render [--write]       接线：AGENTS 路由块、CLAUDE.md 指针、.gitignore、OpenWiki 说明、knowledge/README
$KW selftest               自检
```

所有命令默认只看不写，`--write` 才落盘。退出码：0 = 没事；1 = 有要人裁决或要修的（含治理规则的新增违规）；2 = 没给要处理的输入；3 = 输入、上游或环境有问题（缺配置、缺 CodeGraph 索引、文件读不了或形状坏了这类）——命令停下，都会一句话说明下一步，不裸崩。

配置字段不在本文件：`wiki.json` 见 [references/bootstrap.md](references/bootstrap.md)（阶段 1–2），`knowledge/cards.json` 见 [references/cards.md](references/cards.md)。

## Reference map

| 需要 | 读 |
|---|---|
| 六个知识层各自职责、为什么选这些工具、保鲜怎么运转；依赖台账从哪来、怎么读 | [references/pipeline.md](references/pipeline.md) |
| 逐阶段引导脚本、已有半成品的修复路径、排障 | [references/bootstrap.md](references/bootstrap.md) |
| 功能怎么切、卡片的状态与保鲜、排障 | [references/cards.md](references/cards.md) |
| 写卡的细节：定目标的每种结果、登记新功能、派子 agent、重写卡、问题清单 | [references/write-card.md](references/write-card.md)；派给写卡子 agent 的说明在 [references/card-agent-brief.md](references/card-agent-brief.md) |
| 模板怎么生成、补注流程、闭环裁决 | [references/template.md](references/template.md) |
| 体检项含义、保鲜流程、地图模式 | [references/refresh.md](references/refresh.md) |
| 新增一个技术栈、改引擎 | [DEVELOPERS.md](DEVELOPERS.md) |
