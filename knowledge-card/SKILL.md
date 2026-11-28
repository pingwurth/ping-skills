---
name: knowledge-card
description: >-
  Write or rewrite knowledge cards on demand in a repository bootstrapped by the knowledge-wiki skill:
  one card per feature the user names (feature id, entry name or a word from the title) — a detailed
  design covering interfaces, tables, components and main flows, with Mermaid diagrams and an evidence
  link on every fact — saved under knowledge/cards/, then stamped and logged. Use when the user asks to
  generate, write, rewrite or fill in a card for a specific feature or entry: "生成知识卡片", "写知识卡片",
  "给 X 写张卡", "重写 X 的卡片", "补卡", "这张卡过期了".
argument-hint: "[<功能 id | 入口名 | 标题里的词> …]"
---

# /knowledge-card

给用户点名的功能写知识卡片，落在 knowledge-wiki 建好的知识库里。一张卡 = 一个功能的详细设计：从哪进、碰到哪些接口和表、主干怎么走；每条事实带证据链接，必要的主干逻辑配图。

卡片和它的登记表、指纹、问题清单都在仓库的 `knowledge/` 下，和 knowledge-wiki 同一套：

| 东西 | 在哪 | 谁写 |
|---|---|---|
| 功能登记表 | `knowledge/cards.json` | agent（登记新功能时才动） |
| 卡片 | `knowledge/cards/<档>/[<模块>/]<id>.md` | agent |
| 证据指纹 | `knowledge/cards/evidence.json` | `$KW cards --write`，勿手改 |
| 问题清单 | `knowledge/cards/问题清单.md` | 脚本留位，agent 填 |
| 缺卡清单 | `knowledge/cards/缺卡清单.md` | `$KW cards --write`；没有缺卡就删 |

**前置**：仓库走过 `/knowledge-wiki` 的阶段 0–4——有 `knowledge/wiki.json`、`knowledge/entries/entries.json`、`knowledge/cards.json` 和 CodeGraph 索引。缺哪个就先去跑它，停下。

```bash
KW=<knowledge-wiki 技能目录>/scripts/kw.py        # 引擎在 knowledge-wiki 里：brief、校验、盖戳、留位
R=<本技能目录>/scripts/resolve.py                  # 把用户点的功能对到登记表上
# <本技能目录> = 本 SKILL.md 所在目录；<knowledge-wiki 技能目录> 与本技能同级安装，均按实际加载路径代入
python3 "$KW" <子命令> --repo .                          # 不在仓库根就用 --repo <仓库>
```

## 流程

| 步 | 做什么 | 停 |
|---|---|---|
| 1 定目标 | `python3 "$R" --repo . <用户点的功能>…`：对到登记表上的功能，报出卡现在的状态 | 对上好几个功能：列出来让用户点 |
| 2 登记 | 功能不在登记表里才做：加进 `knowledge/cards.json`，`$KW cards` 确认没有「认不出的入口」 | 范围是你猜的（哪些相邻入口算同一个功能）：给用户看 |
| 3 起点 | `$KW cards --brief <id>`：入口表、上游调用点、要读的索引页、落盘路径与开头的 front matter | — |
| 4 写卡 | 照 [references/cards.md](references/cards.md) 探索、写卡。一张自己写；多张每张派一个子 agent | 仓库里还没有一张卡：写完给用户看样式 |
| 5 校验 | `$KW cards`：这一张是「待盖戳」、「说明」一列空白；图能解析；写卡的人报的发现逐条对着代码核过 | — |
| 6 盖戳 | `$KW cards --write`：记指纹，并在问题清单里给这批卡留「待补」的行 | — |
| 7 记发现 | 把核过的发现填进 `knowledge/cards/问题清单.md`（没有就写「没有新发现」），`$KW cards` 不再报「问题清单待填」 | — |
| 8 收尾 | `$KW doctor`；把缺卡原样告诉用户——登记表里还有哪些功能没有卡（`$KW cards` 会点名列出，清单在 `knowledge/cards/缺卡清单.md`） | — |

## 用户怎么点

- 点名的卡是「新鲜」的：先告诉用户（证据都没变），问要不要重写；说了要才写。
- 点名的卡是「缺卡」「过期」「开头不对」：直接写，不用再问。
- 没点名，只说「补卡」「写卡」「重写过期的卡」：`$KW cards` 把缺卡、过期的卡列出来让用户点。每张是一次深度探索，不要替用户挑；说「全部」才全写，一批不超过六张。
- 一次点了几个：每个走一遍第 2–5 步，最后一起盖戳、记发现。
- 没点名，也没有缺卡、过期的卡：告诉用户现在没有要写的，要写就请他点名——重写哪张，或给哪个还没登记的入口立卡。他明确说「随便写一张试试」时，挑一个还没登记的**单入口**功能（范围不用猜），收尾时说明是你挑的、不想要怎么撤。
- **会话中断 / 上下文被压缩后恢复**：`$KW cards` 空跑报什么补什么——「待盖戳」的先校验再盖戳，「问题清单待填」的从 `knowledge/cards/子代理回报.md` 取回报核对；回报文件不在就问子 agent（或重写那张卡）。

## 不可破的规矩

1. **只写四样**：`knowledge/cards.json`（登记新功能）、卡片、问题清单、`knowledge/cards/子代理回报.md`（子 agent 回报的草稿，填完问题清单就删，不入库）。不改源码和配置，不跑构建、测试、格式化；不提交，用户要提交时只 `git add` 明确路径。
2. **确定性的事交给脚本**：brief、校验、盖戳、留位、行号漂移都是 `$KW` 的事；agent 只探索代码、写卡、核对发现。
3. **盖戳由主会话统一做**：写卡的子 agent 不跑 `--write`。没盖戳的卡不会在问题清单里留位，`$KW cards` 退出码 1。校验、验图、核发现、通读都在盖戳之前做完：盖戳之后再改一个字都要重新盖戳，而每次重新盖戳都会在问题清单里多留一行待补。
4. **发现核过才记**：「没接进」「没调用方」「没实现」这类否定性结论，先到定义处全文搜一遍再写。
5. 卡里不写提交号、时间戳；核实不了的标「未核实」并写明查过的范围。
6. **缺卡要报**：缺卡不拦，但每次收尾——哪怕这次一张卡都没写——都要把缺的是哪几张说给用户，照 `$KW cards` 列的原样转述，不要只报个数。

## Reference map

| 需要 | 读 |
|---|---|
| 定目标的每种结果怎么办、登记新功能、写卡、派子 agent、重写卡、问题清单、排障 | [references/cards.md](references/cards.md) |
| 派给写卡的子 agent 的说明 | [references/card-agent-brief.md](references/card-agent-brief.md) |
| 九节骨架与写卡的硬规矩 | `<knowledge-wiki 技能目录>/templates/card.md` |
| 卡片的状态、证据指纹、`--write` 做了什么 | `<knowledge-wiki 技能目录>/references/cards.md` |
