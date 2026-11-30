---
name: knowledge-wiki
description: >-
  Bootstrap and keep fresh a repository's code knowledge wiki — AGENTS.md routing, deterministic entry scanning into an entry index (knowledge/entries/) and code templates (one per module × role: the representative file's top declarations with JetBrains-style placeholders instead of real names, plus what its peers agree on),
  LLM-written feature cards (knowledge/cards/: detailed design per feature, with evidence fingerprints),
  an OpenWiki narrative layer, a hand-written knowledge/ layer, a CodeGraph index and a Graphify
  map. Also writes or rewrites one card per feature the user names (feature id, entry name or a
  word from the title): interfaces, tables, components, main flows, an evidence link on every fact,
  stamped and logged. Use when the user arrives at a new repository and wants a knowledge base or onboarding,
  or asks to initialize, refresh, health-check or map an existing one, or to write a card: "搭建代码知识库",
  "初始化 wiki", "给这个仓库做 onboarding", "生成入口索引", "生成代码模板/脚手架", "更新 wiki",
  "保鲜", "wiki 体检", "未归类文件", "补注", "生成知识卡片", "写知识卡片", "给 X 写张卡",
  "重写 X 的卡片", "补卡", "这张卡过期了".
argument-hint: "[path|<功能…>] [help] [--refresh|--doctor|--map] [--card <功能…>] [--entry <路径…>] [--template <路径…>]"
---

# /knowledge-wiki

把一个仓库的代码知识搭成五个知识层、一份真源、一个入口，并且能确定性地保鲜：

| 层 | 在哪 | 谁产出 |
|---|---|---|
| 入口 | `AGENTS.md` 的 `knowledge-wiki` 路由块 | `kw.py render` |
| 入口索引 | `knowledge/entries/`：每个功能入口所属的类/文件一页，带调用链与证据 | `kw.py entries` + `pages`（零 LLM） |
| 知识卡片 | `knowledge/cards/`：一个功能一张详细设计（接口、表、组件、主干流程图），每条事实带证据 | agent 按需写（「写卡」一节）；`kw.py cards` 管名单与指纹 |
| 代码模板 | `knowledge/template/`：每个模块每种角色一份模板（Controller、Service、Mapper……），代表文件里每种声明（类型 / 变量 / 函数）最多登记 3 条、名字换成占位符，加同类的共识与变体 | `kw.py template`（零 LLM）；说明来自 `NOTES.md` |
| 叙事 | `openwiki/`：架构、流程、坑，每条论断带证据指纹 | `openwiki` skill（agent 写） |
| 人工 | `knowledge/*.md`：人写的实现走查 | 人 |
| 索引 | `.codegraph/`（检索与抽取源）、`graphify-out/`（地图），不入库 | CodeGraph、Graphify |

引擎：`KW=<技能目录>/scripts/kw.py`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入；下同）。用法：`python3 "$KW" <子命令> --repo .`。
下面写 `$KW` 的地方都指 `python3 "$KW"`。

## 模式

| 用户说 | 做什么 |
|---|---|
| 新仓库、搭知识库、初始化（无参数） | 走「引导流程」，八个确认点逐个停 |
| 裸参数一个词（不是已存在的目录） | 当作功能 id：`$KW resolve <词>` 认得出就走「写卡」（与 `--card` 同一条路）；是已存在的目录才按 `[path]` 走引导/体检 |
| `--refresh`、更新 wiki、保鲜 | 走 [references/refresh.md](references/refresh.md) |
| `--doctor`、体检 | 跑 `$KW doctor`，按表逐项说明并提议修法，不动手 |
| `--map`、地图 | 重建 Graphify 地图并对照叙事页，见 refresh.md |
| `--card <功能…>`、写卡、补卡、重写某张卡 | 走「写卡（按需）」一节（用户点名哪个功能才写；只说「补卡」不点名，就先列缺卡、过期的卡让用户点） |
| `--entry <路径…>`、用户点名某段代码/文件/目录，要它进入口索引 | 确认是真入口后往 `wiki.json` 的 `extra_entries` 加一条（`file` 或 `glob` 二选一，加 `kind`，可带 `symbol`、`trigger`），重跑 `$KW entries --write`、`$KW pages --write`（[references/bootstrap.md](references/bootstrap.md) 阶段 2） |
| `--template <路径…>`、用户点名某文件/目录，要代码模板 | 往 `wiki.json` 的 `roles` 加一条 `glob` 角色认领它，重跑 `$KW template`。点名的文件已有角色（已有模板）时输出会点名重叠：问用户**覆盖**（角色写 `"overlap": "preempt"`，点名的先认）还是**共存**（`"coexist"`，两份模板并存），写进 wiki.json 再 `--write`（[references/template.md](references/template.md)） |
| `help`、`--help`、用法、怎么用 | 把上面的「模式」表原文转述给用户，停 |

## 不可破的规矩

1. **确定性第一**：扫描、入口索引、模板、接线全由脚本产出。同样输入跑两遍必须字节相同——不要手改生成物，改输入（`knowledge/wiki.json`、`NOTES.md`）再重跑。
2. **LLM 只做四件事**：认识工作空间（补登记表缺口）、起草补注、写知识卡片（按需，见「写卡」）、写 OpenWiki 叙事页。其余一律交给 `$KW`。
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
| 1 认识 | `$KW stack` → 确认后 `$KW stack --write` | 看目录结构；登记表里没有的栈补一份 `stacks/*.json`；看默认角色在各模块的命中数，仓库自己的叫法写进 `wiki.json` 的 `roles`；跨前后端的仓库提议 `tiers` 分档（前端/后端，入口索引按档分目录，必配）；已有知识源逐个问处置 | **① 技术栈、模块、扫描器、角色、分档** |
| 2 抽取 | `codegraph init -y .`（已有索引则跳过）→ `$KW entries` → `$KW entries --write` | 按栈与种类报数量；列出"疑似漏识别"的文件并判断真伪 | **② 入口清单** |
| 3 入口索引 | `$KW pages` → `$KW pages --write` | 抽看 3 页（Java 一个 Controller、一个 BFF 路由文件、一个 Tauri command 文件） | — |
| 4 功能登记 | `$KW cards` → `$KW cards --write` → 改登记表 → 用户点了要写的卡就走「写卡」 | 看默认提议，提议功能怎么切，给用户功能表和规模，问这次写哪几张 | **③ 功能怎么切、这次写哪几张** |
| 5 模板 | `$KW template` → `$KW template --write` | 把「模块 × 角色」表和「没归角色的文件」给用户看，见 [references/template.md](references/template.md) | **④ 角色表与没归角色的文件**；**⑤ 补注草稿审阅** |
| 6 接线 | `$KW render` → `$KW render --write`（有 Makefile 且用户要就加 `--makefile`） | 逐文件给用户看 diff | **⑥ 接线文件** |
| 7 叙事 | 调 `openwiki` skill（没有 `openwiki/` 用 init，有则 update） | 先告知预计页数；生成的规矩已写进 `openwiki/INSTRUCTIONS.md` | **⑦ 叙事层规模** |
| 8 存储 | `git status --short` | 列出入库清单；`openwiki/`、`knowledge/`、`AGENTS.md`、`CLAUDE.md`、`.gitignore`、`.openwikiignore` | **⑧ 提交** |
| 9 演练 | `$KW doctor`、`$KW stale`、`$KW cards`（空跑） | 给用户一张"以后怎么用"的说明 | — |

**已有一半的仓库**（已有 `openwiki/`、`.qoder/repowiki`、`knowledge/` 等）：先 `$KW doctor` 看哪层坏了；对每个已有知识源问「纳入 / 忽略 / 移出版本库」，只重做坏的那层，其余阶段照走但确认点可以合并。已有 `knowledge/cards.json` 的，阶段 4 只剩把 `$KW cards` 报的「没归功能的入口」归位；缺卡与过期的卡按需走「写卡」。

**会话中断 / 上下文被压缩后恢复**：重读本文件，跑 `$KW doctor` 与 `$KW cards`（空跑），按 [references/bootstrap.md](references/bootstrap.md) 的「中断恢复」从磁盘产物推断走到哪一步再继续。进度物化在文件里，不在对话里。

## 功能登记那一关的要点

细节在 [references/cards.md](references/cards.md)。写卡见下一节：用户点名哪个功能就走「写卡」（定目标、登记新功能、写卡、校验、盖戳、填问题清单都在那里）。

- **功能怎么切（确认点 ③）**：登记表 `knowledge/cards.json` 回答「什么算一个功能」。脚本打印的「一组一功能」只是小仓库兜底；你要按实际结构提案——统计（模块 → 子域）分布，按用户能做的事切：大模块拆子域、小模块一模块一功能、前端页面并进对应后端功能、路由入口逐条按组件路径分派。把功能表给用户看：功能、入口数≈、为什么这么切。**停下等确认**，确认后用一次性脚本（import `kw.cards` 的 `entry_index`/`ref_of`/`check_registry`；用 `python3 -B` 跑——技能目录里不留 `__pycache__`）生成登记表，校验零问题才写。细节与实测坑见 [references/cards.md](references/cards.md)。
- **每条入口都要有归宿**：`$KW cards` 会报「没归功能的入口」。立卡就加进 `features`，不立就写进 `skip` 并给理由。孤儿卡（登记表里已经没有这个功能）只点名、不自动删，确认无用的手工删。
- **这次写哪几张**：登记表里的功能不必都有卡，缺卡不算没做完。把规模给用户看（每张是一次深度探索），用户点了哪几张就走「写卡」写；一张都不写也行，以后随时 `/knowledge-wiki --card <功能>` 补。登记表定稿后跑一次 `$KW cards --write`，缺卡的清单落在 `knowledge/cards/缺卡清单.md`。

## 写卡（按需）

给用户点名的功能写知识卡片。一张卡 = 一个功能的详细设计：从哪进、碰到哪些接口和表、主干怎么走；每条事实带证据链接，必要的主干逻辑配图。卡片、登记表、指纹、问题清单都在仓库的 `knowledge/` 下，各在哪、谁写见 [references/cards.md](references/cards.md)。

**前置**：仓库走完上面的阶段 0–4——有 `knowledge/wiki.json`、`knowledge/entries/entries.json`、`knowledge/cards.json` 和 CodeGraph 索引。缺哪个就先去跑它，停下。不在仓库根执行时：`kw.py` 一律带 `--repo <仓库>`，`codegraph_explore` 带 `projectPath`。

| 步 | 做什么 | 停 |
|---|---|---|
| 1 定目标 | `$KW resolve <用户点的功能>…`：对到登记表上的功能，报出卡现在的状态 | 对上好几个功能：列出来让用户点 |
| 2 登记 | 功能不在登记表里才做：加进 `knowledge/cards.json`，`$KW cards` 确认没有「认不出的入口」 | 范围是你猜的（哪些相邻入口算同一个功能），或拿不准并进已有功能还是新立一项：问用户 |
| 3 起点 | `$KW cards --brief <id>`：入口表、上游调用点、要读的索引页、落盘路径与开头的 front matter | — |
| 4 写卡 | 照 [templates/card.md](templates/card.md) 探索、写卡。一张自己写；多张每张派一个子 agent（说明在 [references/card-agent-brief.md](references/card-agent-brief.md)） | 仓库里还没有一张卡：写完给用户看样式 |
| 5 校验 | `$KW cards`：这一张是「待盖戳」、「说明」一列空白；图能解析（见 [references/write-card.md](references/write-card.md)「验图」）；写卡的人报的发现逐条对着代码核过 | — |
| 6 盖戳 | `$KW cards --write`：记指纹，并在问题清单里给这批卡留「待补」的行 | — |
| 7 记发现 | 把核过的发现填进 `knowledge/cards/问题清单.md`（没有就写「没有新发现」），`$KW cards` 不再报「问题清单待填」 | — |
| 8 收尾 | `$KW doctor`；把缺卡原样告诉用户——登记表里还有哪些功能没有卡（`$KW cards` 会点名列出，清单在 `knowledge/cards/缺卡清单.md`） | — |

**用户怎么点**

- 点名的卡是「新鲜」的：先告诉用户（证据都没变），问要不要重写；说了要才写。
- 点名的卡是「缺卡」「过期」「开头不对」：直接写，不用再问。
- 没点名，只说「补卡」「写卡」「重写过期的卡」：`$KW cards` 把缺卡、过期的卡列出来让用户点。每张是一次深度探索，不要替用户挑；说「全部」才全写，一批不超过六张。
- 一次点了几个：每个走一遍第 2–5 步，最后一起盖戳、记发现。
- 没点名，也没有缺卡、过期的卡：告诉用户现在没有要写的，要写就请他点名——重写哪张，或给哪个还没登记的入口立卡。他明确说「随便写一张试试」时，挑一个还没登记的**单入口**功能（范围不用猜），收尾时说明是你挑的、不想要怎么撤。
- **会话中断 / 上下文被压缩后恢复**：`$KW cards` 空跑报什么补什么——「待盖戳」的先校验再盖戳，「问题清单待填」的从 `knowledge/cards/子代理回报.md` 取回报核对；回报文件不在就问子 agent（或重写那张卡）。

**写卡的规矩**（接上面的「不可破的规矩」）

1. **只写四样**：`knowledge/cards.json`（登记新功能）、卡片、问题清单、`knowledge/cards/子代理回报.md`（子 agent 回报的草稿，填完问题清单就删，不入库）。不提交，用户要提交时只 `git add` 明确路径。
2. **盖戳由主会话统一做**：写卡的子 agent 不跑 `--write`。没盖戳的卡不会在问题清单里留位，`$KW cards` 退出码 1。校验、验图、核发现、通读都在盖戳之前做完：盖戳之后再改一个字都要重新盖戳，而每次重新盖戳都会在问题清单里多留一行待补。
3. **发现核过才记**：「没接进」「没调用方」「没实现」这类否定性结论，先到定义处全文搜一遍再写。

定目标每种结果怎么办、登记新功能、派子 agent、重写卡、问题清单的写法与排障，都在 [references/write-card.md](references/write-card.md)。

## 模板那一关的要点

- **角色表**（确认点 ④）：模板按「模块 × 角色」各一份。把表和「没归角色的文件」给用户看（长的先按目录归并），由用户裁决：加角色（改 `wiki.json` 的 `roles`）还是不用管；改完重跑 `$KW template --write`。用户点名的文件/目录也走这里（加纯 `glob` 角色认领，见 [references/template.md](references/template.md)）。
- **补注**（确认点 ⑤）：README 的「还没有说明的角色模板」列着缺说明的角色，键可以直接抄。用户同意后才由你起草，**只写进 `NOTES.md` 的草稿区**；用户审过，你再按指示把条目挪进生效区。
- 起草前先读代表文件的源码、模板文件头的共识与变体、登记的声明；写不出「什么时候用」就留空，不要编。

## 快速参考

```
$KW stack [--write]        认识工作空间：栈、模块、角色；--write 生成 knowledge/wiki.json
$KW entries [--write]      扫描功能入口，写 knowledge/entries/entries.json，与上次做差
$KW pages [--write]        生成入口索引页（内容没变的文件不重写）
$KW cards [--by package|route] [--write]        知识卡片：功能登记表、状态与证据指纹；过期、开头不对、待盖戳、入口没归功能、卡放错位置或问题清单没填退出码 1；缺卡不拦，但点名列出，--write 时记进 knowledge/cards/缺卡清单.md
$KW cards --brief <id>     一个功能的 brief（给 agent 写卡用的起点材料）
$KW resolve <词>…          把用户点的功能对到登记表上：功能 id、入口名、HTTP 路由，或标题 / 入口名里的词（写卡第 1 步）
$KW template [--write]     生成代码模板（模块 × 角色各一份，每种声明最多登记 3 条、占位符写法）+ README（占位符表、没归角色的文件、还没有说明的模板）
$KW stale                  OpenWiki 证据指纹比对，列出过期页（有过期退出码 1）
$KW doctor [--preflight]   体检
$KW render [--write]       接线：AGENTS 路由块、CLAUDE.md 指针、.gitignore、OpenWiki 说明、knowledge/README
$KW selftest               自检（临时目录里搭夹具仓）
```

所有命令默认只看不写，`--write` 才落盘。`wiki.json` 是所有生成器的输入：栈、模块、忽略路径、调用链深度、`roles`（可选：覆盖或追加登记表的默认角色）、`extra_entries`（可选：用户点名的入口，`file`/`glob` 二选一加 `kind`，可带 `symbol`/`trigger`，重跑 `entries --write` 生效）、`scan`（可选：按仓库给某个栈补页面扫描的 glob——`{"ts-react": {"page_file_skip_glob": ["**/Modal.tsx"]}}`，弹窗、子组件不算页面，不用改全局登记表，重跑 `entries --write` 生效），另有 `suspect_ignore`（可选：核实过、认得下不用管的「疑似漏识别」文件，glob 列表，重跑就不再报），另有 `tiers`（按模块路径把入口索引分档，如前端/后端，目录变成 `knowledge/entries/<档>/<模块>/`；按序匹配、末档兜底；裸模块名要单独列出，如 `"app"` 与 `"app/**"` 都写）。跨前后端的仓库 `tiers` 是必配项，引导阶段 1 就要提议。`knowledge/cards.json` 是功能登记表：`tiers`（给哪几档的入口立卡）、`features`（功能 → 入口，可带 `"tier": "<档 id>"` 显式声明跨档功能的卡落在哪一档——不声明时跟着第一条入口，调整 entries 顺序卡片就会「放错位置」）、`skip`（不立卡的入口与理由）。

退出码：0 = 没事；1 = 有要人裁决或要修的（`cards` 的过期/待盖戳/没归功能、`stale` 的过期页、`resolve` 的对上好几个、`doctor` 的 FAIL 项）；2 = 没给要处理的输入（裸跑、`resolve` 没带词、参数不认识）；3 = 脚本自己出问题（缺配置、文件读不了、登记表写错）——一句话说明下一步，不裸崩。

## Reference map

| 需要 | 读 |
|---|---|
| 五个知识层各自职责、为什么选这些工具、保鲜怎么运转 | [references/pipeline.md](references/pipeline.md) |
| 逐阶段引导脚本、已有半成品的修复路径、排障 | [references/bootstrap.md](references/bootstrap.md) |
| 功能怎么切、卡片的状态与保鲜、排障 | [references/cards.md](references/cards.md) |
| 写卡的细节：定目标的每种结果、登记新功能、派子 agent、重写卡、问题清单 | [references/write-card.md](references/write-card.md)；派给写卡子 agent 的说明在 [references/card-agent-brief.md](references/card-agent-brief.md) |
| 模板怎么生成、补注流程、闭环裁决 | [references/template.md](references/template.md) |
| 体检项含义、保鲜流程、地图模式 | [references/refresh.md](references/refresh.md) |
| 新增一个技术栈、改引擎 | [DEVELOPERS.md](DEVELOPERS.md) |
