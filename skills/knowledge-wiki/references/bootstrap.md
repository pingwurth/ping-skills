# 引导脚本：逐阶段做什么、给用户看什么、停下来等什么

每个确认点：把脚本的输出**原样**贴给用户（可以加一句你的判断），提出需要裁决的具体问题，等明确答复。用户说"都用默认"才算同意默认值。

## 阶段 0 · 预检

```bash
"$KW" doctor --repo . --preflight
```

有 FAIL 就停：安装命令在脚本输出里，原样给用户。仓库不是 git 根：问用户真正的根在哪，后面都用它。

## 阶段 1 · 认识工作空间（确认点 ①）

```bash
"$KW" stack --repo .
```

你要做的：

1. **看结构**：`ls` 一级目录，对照模块表（模块 = 含清单文件的目录）。未识别的模块按脚本输出的提示办：只有 TS/JS 的问用户一句「这些不扫入口行不行」，其余的读两三个文件判断是什么框架。
2. **补登记表缺口**：有代码但没有任何栈命中的目录，读两三个文件判断是什么框架。是登记表里没有的栈，就照 `stacks/` 里现有文件的格式新写一份 `stacks/<栈>.json`（识别依据、入口种类、兜底正则、默认角色），然后重跑。**只加数据，不改 `kw.py`。**
3. **角色**：代码模板按「模块 × 角色」各一份。脚本列出登记表默认角色在各模块的命中数，对照这个仓库的分层看合不合。该有模板却没人认的（脚本单列了「没归角色的文件」），在 `wiki.json` 的 `roles` 里加一条——按目录、类型名后缀或注解认；叫法不同的，用同一个 `id` 覆盖默认角色。例：芋道的 `XxxDO`、`XxxVO` 默认角色就认；六边形架构里的 `*Store`、`*Repository` 端口要自己加。
4. **分档（tiers，跨栈仓库必配）**：仓库同时有 UI 栈和服务栈（前端 + 后端）时，脚本会打印一份 `tiers` 提议（`id`/`display`/`match`；前后端的栈都在同一个模块里时给不出，会提示你按目录结构手写）——不配的话前端页面组和后端模块混在一个平级目录里。手改时记住：按序匹配、末档兜底；裸模块名要单独列出（`"app"` 与 `"app/**"` 都写）；有独立 BFF/网关层的仓库可再加一档。单栈仓库不用配，但要在确认点提一句「单栈，不分档」；跨栈仓库决定不分档的，写 `"tiers": []`（脚本不再提议，重建时原样保留）。**改了 tiers 要重跑 `entries --write` 再 `pages --write`**——档位记在 entries.json 的组上，只重跑 pages 不会挪目录。

给用户看：技术栈、模块表、角色表、提议的分档、你建议的增删、已有知识源的处置表。**停下等确认。**

确认后：

```bash
"$KW" stack --repo . --write      # 已存在则先 --force，再按确认结果手改 knowledge/wiki.json
```

`wiki.json` 的字段：`stacks`、`modules`、`ignore_globs`、`call_depth`（默认 3）、`language`、`host`、`tiers`（跨前后端的仓库必配，见阶段 1 第 4 步；单栈仓库不配）；`roles`（可选：仓库自己的角色，`id` 相同的覆盖登记表的默认角色，其余追加）；`extra_entries`（可选：用户点名的入口，见阶段 2）；`scan`（可选：按仓库给某个栈补页面扫描的 glob，见阶段 2）；`suspect_ignore`（可选：核实过不用管的「疑似漏识别」文件，见阶段 2）；`workspace`（可选：跨仓库 `kw-workspace.json` 路径）；`infra`（可选：基础设施清单的 `include_globs` / `exclude_globs`）。

## 阶段 2 · 扫描功能入口（确认点 ②）

```bash
codegraph init -y .                        # 已有 .codegraph/ 就跳过；看一眼 codegraph status。上万个文件的仓库要等十几分钟，先告诉用户
"$KW" entries --repo .             # 只看不写
```

给用户看：总数、按栈与种类的分布、"落在容器函数体内"的条数、"疑似漏识别"的文件。

- **容器函数**：Fastify 的路由文件、Go 的 `New()` 这类——路由注册在外层函数里，回调没有被索引。调用链按文件级算是预期行为，照实说。
- **疑似漏识别**：像入口文件却一条都没扫出来的。打开看一眼，是真的漏了就补兜底正则或登记表；核实过、认得下不用管的（抽象基类、接口定义、demo），把路径写进 `wiki.json` 的 `suspect_ignore`（glob 列表），重跑就不再报——不然每次重跑都要人再判一遍。个别文件一时补不了登记表、或用户直接点名的，往 `wiki.json` 的 `extra_entries` 加一条：`{"file": "路径", "kind": "http_route"}`（指目录用 `glob`；要点到某个函数加 `symbol`，索引里找不到该符号就按整文件登记），重跑 `$KW entries` 与 `$KW pages`——它不再出现在「疑似漏识别」里，往下照常归功能、出索引页。
- **前端页面**：`page_route` 是路由表里的页面，`page_file` 是没被路由引用的页面组件——后端菜单动态下发路由的后台、按目录约定路由的 uni-app 都靠它，数量大是正常的。抽看几个：不是页面的（对话框、子组件）在 `wiki.json` 的 `scan` 里给这个仓库补 `page_file_skip_glob`（如 `{"ts-react": {"page_file_skip_glob": ["**/Modal.tsx"]}}`），漏了的页面补 `page_file_glob`，重跑——全局登记表不为一家仓库改。
- **一条入口都没有**：栈没认全，或路由的写法登记表不支持，照输出里的提示补 `stacks/*.json`。
- **索引器没解析的源文件**：目录名正好是索引器的默认忽略名（`vendor`、`out` 任意层级均跳过；`build` 在 CodeGraph 1.6.7 起 `src/` 之下自动放行，其余位置仍跳过）时它不进去，这些文件没有调用链。输出里给了 `.gitignore` 的取反行，问用户要不要加：加完跑 `codegraph sync`，重跑 `entries`。

索引不可用时 `kw.py` 会自动走兜底正则并在输出里说明；没有兜底定义的入口种类会被跳过并点名。**停下等确认**，然后：

```bash
"$KW" entries --repo . --write
```

## 阶段 3 · 入口索引

```bash
"$KW" pages --repo .
"$KW" pages --repo . --write
```

抽看几页再继续：一个 Java Controller、一个 BFF 路由文件、一个 Tauri command 文件；有前端就再看一个路由表页和一个页面文件页。检查：入口清单对不对、位置链接点得开、调用链像不像话。不对就回到阶段 1 调配置或登记表，不要手改索引页。

## 阶段 4 · 功能登记（确认点 ③）

入口索引是按文件分的；知识卡片按功能分——一个功能一张详细设计（接口、表、组件、主干流程图、关联系统接口、中间件与应用场景）。这一阶段只切功能、落登记表；写卡按需，走 SKILL.md 的「写卡」。怎么切、登记表的写法、卡片的状态与保鲜见 [cards.md](cards.md)。

```bash
"$KW" cards --repo .              # 没有登记表：打印默认提议（第一档里一个索引页一个功能）
"$KW" cards --repo . --by package # 按规则切的草案（模块 × 域；--by route 按路由路径），加 --write 落盘
"$KW" cards --repo . --write      # 落盘 knowledge/cards.json
```

你要做的：

1. **提议功能怎么切**：默认提议只适合入口组个位数的小仓库；模块多于几个的先跑 `--by package` 出草案，读入口清单上的现有注释，按用户能做的事拆分或合并（`commands/session.rs` 里常混着新建、模板、回收站、执行）。给用户看一张表：功能、入口数、入口名、为什么这么切。
2. **停下等确认**，再改 `knowledge/cards.json`。`$KW cards` 报「没归功能的入口」时逐条定：立卡，或写进 `skip` 并给理由。
3. **问这次写哪几张**：登记表里的功能不必都有卡，缺卡不算没做完。把功能表和规模给用户看（每张是一次深度探索），用户点了哪几张，就走「写卡」（`--card <功能 id>`）；一张都不写也行，以后随时 `/knowledge-wiki --card <功能>` 补。登记表定稿后跑一次 `$KW cards --write`：缺卡的清单落在 `knowledge/cards/缺卡清单.md`；卡片索引 `knowledge/cards/index.md` 要等写出第一张卡、盖戳之后才有。
4. **依赖台账**（有索引的仓库，不需要确认）：登记表落盘后 `"$KW" ledger --repo .` 出第一份，加 `--write` 落 `knowledge/ledger.json` 与人读的 `ledger.md`（以后 `refresh --write` 重生成）。把汇总里值得看的给用户：「无人调用」的契约方法（是线索不是结论——调用边是启发式的，先自己搜一遍再说）、「本仓库没有提供方」的（契约在别的仓库，或经 url 直连外部）、「没解出来的」（主题名、缓存名是变量或方法调用）。写卡之前它是第 3、10、11 节的起点材料，见 [pipeline.md](pipeline.md) 的「依赖台账」。

## 阶段 5 · 代码模板（确认点 ④ ⑤）

```bash
"$KW" template --repo .             # 只看不写：模块 × 角色的表、没归角色的文件
```

把「模块 × 角色」表和「没归角色的文件」给用户看，按 [template.md](template.md) 过确认点 ④（哪类加角色、哪类不用管，由用户定）和 ⑤（README 的「还没有说明的角色模板」，用户点了才起草补注）。这一关可能要来回几轮：改 `wiki.json` 或 `NOTES.md` → 重跑 → 再看报告。

**基础设施清单（可选，零索引可跑）**：团队需要公共工具与公共库复用清单（供 `code-implementer` 优先查复用）时，在本阶段顺带跑 `"$KW" infra --repo .` 预览、确认后 `--write` 落 `knowledge/infra.json`、`knowledge/infra.md` 与人工补注文件 `knowledge/infra-notes.md`（以后 `refresh --write` 见到 `infra.json` 会自动跟着更新）。

## 阶段 6 · 接线（确认点 ⑥）

```bash
"$KW" render --repo .              # 逐文件出 diff
```

会动的东西：`AGENTS.md`（追加在文末的标记块里，原有内容不动）、`CLAUDE.md`（已有且没引用 `AGENTS.md` 时：原先的入口小节还在就只补一行指针，首次接线在文末追加一小节）、`.gitignore`（补两行）、`openwiki/INSTRUCTIONS.md`、`.openwikiignore`、`knowledge/README.md`（这三个的第一行还是 kw 写的抬头，就每次都按当前配置重生成；想自己维护哪个，把那个文件第一行的抬头改掉——哪怕只改后半句——`render` 就不再碰它）。仓库有 Makefile 且用户要，加 `--makefile` 带上 `wiki-*` 目标（`KW` 写成 `$(HOME)/…`，不写本机绝对路径）。仓库还没有 `CLAUDE.md` 的加 `--claude-md`：建一个只有 `@AGENTS.md` 指针的——Claude Code 只读 `CLAUDE.md`，没有它不会加载路由块。

把 diff 给用户看，**停下等确认**，然后加 `--write`。

## 阶段 7 · 叙事层（确认点 ⑦）

`openwiki/INSTRUCTIONS.md` 已经把规矩写好（语言、范围、相对链接、不抄代码事实）。调 `openwiki` skill：没有 `openwiki/` 就 init，有就 update。

OpenWiki init 还会往 `AGENTS.md` 末尾追加一个英文的 `OPENWIKI` 块、在 `.github/workflows/` 下写一份每日定时工作流：前者给用户看一眼 diff（是它自己写的，与 kw 的路由块并列），后者托管不在 GitHub 时删掉。

先告诉用户规模再开始：新仓库大约十几页、首轮是长会话；已有仓库看 `$KW stale` 报了几页过期。**停下等确认。**

省力路径：`openwiki/` 曾在这个仓库的 git 历史里存在（被删掉、或这轮是从零重来），就以那时的页面与 Claims 为底稿——逐页核对证据仍指向现在的代码后重新提交，比从零研究加写作快一个量级；`$KW stale` 会点名「上次更新之后改过哪些源文件」，语义过期的页多半就在那里。

跑完后 `$KW doctor`：链接检查应当干净（OpenWiki 若写了根绝对路径，让它改成相对路径再重跑）。

## 阶段 8 · 存储（确认点 ⑧）

```bash
git status --short
```

只挑本技能产生的文件列给用户（入库清单见 SKILL.md 的阶段表）：

- 不入库：`.codegraph/`、`graphify-out/`、`knowledge/cards/子代理回报.md`（写卡时子 agent 回报的草稿，填完问题清单就删；留着没删也不要提交）

**停下等确认**，然后按明确路径 `git add`，提交信息用 `docs(wiki): …`。仓库里有别人未提交的改动时不要顺手带上。

## 阶段 9 · 演练

```bash
"$KW" doctor --repo .
"$KW" stale --repo .
"$KW" cards --repo .
```

缺卡照 SKILL.md 的规矩 7 报给用户，再给用户一段"以后怎么用"：

> 改代码前看 `AGENTS.md` 的路由表。某个入口的行为查 `knowledge/entries/`；要动某个功能先读它在 `knowledge/cards/` 的卡（有哪些卡见 `knowledge/cards/index.md`，能按标签反查）；谁调了哪个契约、改一张表影响哪些功能，查 `knowledge/ledger.md`，或 `kw.py ledger --feature <功能>` 看一个功能的依赖（带证据行，点开核过才算数）；要新增一个 Controller、Service 或别的同类文件，照 `knowledge/template/` 里所属角色的模板写。切片交付后说「更新 wiki」。要给某个功能写卡、重写过期的卡，说「给 X 写张卡」（`/knowledge-wiki --card X`）。要给模板补说明，告诉我，我起草后你审。

## 已有一半的仓库怎么修

先 `$KW doctor`，阶段 1 照走，其余按 doctor 指的点重做，不用全跑（各项的修法见 [refresh.md](refresh.md) 的体检表）。体检表之外还有两样：

- `openwiki` 可执行文件不在 → 阶段 0 的装法；MCP 条目在 `~/.claude.json`。
- OpenWiki 上次是 `interrupted`、证据大量过期 → 阶段 7 用 update 模式续跑；续不上就向用户说明成本，由用户决定继续还是退役 `openwiki/`。

## 中断恢复（会话断了 / 上下文被压缩后续跑）

先重读 SKILL.md 与本文件，再空跑体检与卡片，从磁盘产物推断走到哪一步——进度物化在文件里，不在对话里：

```bash
"$KW" doctor --repo .
"$KW" cards --repo .
```

| 磁盘上有什么 | 说明进行到 |
|---|---|
| 无 `knowledge/wiki.json` | 阶段 1 之前，从头走 |
| 有 `wiki.json`，无 `knowledge/entries/entries.json` | 停在确认点 ② 前 |
| 有 entries，无 `knowledge/cards.json` | 阶段 3/4 之间 |
| `cards.json` 是脚本提议、未经手改（一页一功能的默认提议，或 `--by` 的规则草案） | 停在确认点 ③，功能还没切，重新提议并问用户 |
| `cards.json` 已定稿 | 阶段 4 已过；卡写没写、缺几张看 `$KW cards` 与缺卡清单——缺卡不拦，按需走「写卡」补 |
| 无 `knowledge/template/` | 阶段 5 之前（卡是否齐全与走到哪一步无关） |
| 有 template，`AGENTS.md` 没有 knowledge-wiki 路由块 | 阶段 6 之前 |
| 路由块在，无 `openwiki/` | 阶段 7 之前 |
| 都齐，未提交 | 阶段 8 |

判据原则：确认点是否已过，只看磁盘产物；没有产物就当未确认，重新问用户——冗余但安全。

## 排障

| 现象 | 处理 |
|---|---|
| `CodeGraph 索引缺表/缺列` | CodeGraph 版本与引擎预期不符。`kw.py` 会对路由类入口自动用兜底正则；索引页与模板需要索引，先 `codegraph init -y`，仍不行就按 DEVELOPERS.md 更新适配层 |
| 索引页里某入口"索引里没有解析出调用" | CodeGraph 没解析出这条调用边，属索引覆盖问题；在索引页里如实呈现，不要脑补 |

卡片与登记表的排障见 [write-card.md](write-card.md)「排障」，模板的见 [template.md](template.md)，体检各项的见 [refresh.md](refresh.md)。
