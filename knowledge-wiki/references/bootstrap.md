# 引导脚本：逐阶段做什么、给用户看什么、停下来等什么

全程 `--repo <仓库>`，或在仓库根执行。先设：

```bash
KW=<技能目录>/scripts/kw.py   # <技能目录> = 本技能 SKILL.md 所在目录，按实际加载路径代入
```

每个确认点：把脚本的输出**原样**贴给用户（可以加一句你的判断），提出需要裁决的具体问题，等明确答复。用户说"都用默认"才算同意默认值。

## 阶段 0 · 预检

```bash
python3 "$KW" doctor --repo . --preflight
```

有 FAIL 就停，给出对应的安装命令：

| 缺什么 | 装法 |
|---|---|
| codegraph | `curl -fsSL https://raw.githubusercontent.com/colbymchenry/codegraph/main/install.sh \| sh` |
| graphify | `uv tool install graphifyy`（包名两个 y） |
| openwiki | `npm i -g openwiki`（Node ≥ 22.22） |

仓库不是 git 根：问用户真正的根在哪，后面都用它。

## 阶段 1 · 认识工作空间（确认点 ①）

```bash
python3 "$KW" stack --repo .
```

你要做的：

1. **看结构**：`ls` 一级目录，对照脚本列出的模块。模块 = 含清单文件的目录。未识别的模块脚本按形态分好了：只有 TS/JS 的多半是内部库或 lint 配置，没有入口可扫，问用户一句「这些不扫入口行不行」就好；带页面文件或别的语言的才要读两三个文件判断是什么框架。
2. **补登记表缺口**：有代码但没有任何栈命中的目录，读两三个文件判断是什么框架。是登记表里没有的栈，就照 `stacks/` 里现有文件的格式新写一份 `stacks/<栈>.json`（识别依据、入口种类、兜底正则、默认角色），然后重跑。**只加数据，不改 `kw.py`。**
3. **角色**：代码模板按「模块 × 角色」各一份。脚本列出登记表默认角色在各模块的命中数，对照这个仓库的分层看合不合。该有模板却没人认的（脚本单列了「没归角色的文件」），在 `wiki.json` 的 `roles` 里加一条——按目录、类型名后缀或注解认；叫法不同的，用同一个 `id` 覆盖默认角色。例：芋道的 `XxxDO`、`XxxVO` 默认角色就认；六边形架构里的 `*Store`、`*Repository` 端口要自己加。
4. **分档（tiers，跨栈仓库必配）**：仓库同时有 UI 栈和服务栈（前端 + 后端）时，**必须**提议 `wiki.json` 的 `tiers` 把入口索引按层分档，否则前端页面组和后端模块混在一个平级目录里。字段是 `id`/`display`/`match`（匹配模块路径的 glob 列表——**别写成 `paths`，写错了静默全归兜底档**）：

   ```json
   "tiers": [
     { "id": "frontend", "display": "前端", "match": ["yudao-ui/**"] },
     { "id": "backend",  "display": "后端", "match": ["**"] }
   ]
   ```

   按序匹配、末档兜底；裸模块名要单独列出（`"app"` 与 `"app/**"` 都写）。有独立 BFF/网关层的仓库可再加一档。**改了 tiers 要重跑 `entries --write` 再 `pages --write`**——档位记在 entries.json 的组上，只重跑 pages 不会挪目录。单栈仓库不用配，但要在确认点提一句「单栈，不分档」。
5. **已有知识源**：存在 `openwiki/`、`.qoder/repowiki/`、`knowledge/`、`.wiki/`、`.ua/` 时，逐个问用户「纳入 / 忽略 / 移出版本库」。过期又没有指纹机制的（如 Qoder 导出）建议移出。
6. **`ignore_globs` 带上本地索引目录**：`.codegraph/`、`graphify-out/`、`.claude/` 要加进 `wiki.json` 的 `ignore_globs`（它就是 `.openwikiignore` 的内容）。否则 OpenWiki 在生成期间检测到源码快照变化（codegraph 文件监听一直在写库），finish 后元数据永远停在 `interrupted`，`doctor` 一直提醒「需要重跑更新」——页面与证据实际都完好，纯假阳性。

给用户看：技术栈、模块表、角色表、提议的分档、你建议的增删、已有知识源的处置表。**停下等确认。**

确认后：

```bash
python3 "$KW" stack --repo . --write      # 已存在则先 --force，再按确认结果手改 knowledge/wiki.json
```

`wiki.json` 的字段：`stacks`、`modules`、`ignore_globs`、`call_depth`（默认 3）、`language`、`host`、`tiers`（跨前后端的仓库必配，见阶段 1 第 4 步；单栈仓库不配）；`roles`（可选：仓库自己的角色，`id` 相同的覆盖登记表的默认角色，其余追加）；`extra_entries`（可选：用户点名的入口，见阶段 2）；`scan`（可选：按仓库给某个栈补页面扫描的 glob，见阶段 2）；`suspect_ignore`（可选：核实过不用管的「疑似漏识别」文件，见阶段 2）。

## 阶段 2 · 扫描功能入口（确认点 ②）

```bash
codegraph init -y .                        # 已有 .codegraph/ 就跳过；看一眼 codegraph status。上万个文件的仓库要等十几分钟，先告诉用户
python3 "$KW" entries --repo .             # 只看不写
```

给用户看：总数、按栈与种类的分布、"落在容器函数体内"的条数、"疑似漏识别"的文件。

- **容器函数**：Fastify 的路由文件、Go 的 `New()` 这类——路由注册在外层函数里，回调没有被索引。调用链按文件级算是预期行为，照实说。
- **疑似漏识别**：像入口文件却一条都没扫出来的。打开看一眼，是真的漏了就补兜底正则或登记表；核实过、认得下不用管的（抽象基类、接口定义、demo），把路径写进 `wiki.json` 的 `suspect_ignore`（glob 列表），重跑就不再报——不然每次重跑都要人再判一遍。个别文件一时补不了登记表、或用户直接点名的，往 `wiki.json` 的 `extra_entries` 加一条：`{"file": "路径", "kind": "http_route"}`（指目录用 `glob`；要点到某个函数加 `symbol`，索引里找不到该符号就按整文件登记），重跑 `$KW entries` 与 `$KW pages`——它不再出现在「疑似漏识别」里，往下照常归功能、出索引页。
- **前端页面**：`page_route` 是路由表里的页面，`page_file` 是没被路由引用的页面组件——后端菜单动态下发路由的后台、按目录约定路由的 uni-app 都靠它，数量大是正常的。抽看几个：不是页面的（对话框、子组件）在 `wiki.json` 的 `scan` 里给这个仓库补 `page_file_skip_glob`（如 `{"ts-react": {"page_file_skip_glob": ["**/Modal.tsx"]}}`），漏了的页面补 `page_file_glob`，重跑——全局登记表不为一家仓库改。
- **一条入口都没有**：栈没认全，或路由的写法登记表不支持，照输出里的提示补 `stacks/*.json`。
- **没有被任何栈记下的候选入口**：输出里点了名（所在的模块没认出栈，或页面路由的栈不认这种写法）。多半是没登记的后端框架（NestJS 这类）的接口，或是该补 `page_file_glob` 的页面；读两三个文件确认后补 `stacks/*.json`，重跑；用户直接点名的走 `extra_entries`（见上）。
- **索引器没解析的源文件**：目录名正好是索引器的默认忽略名（`build`、`vendor`、`out`）时它不进去，这些文件没有调用链。输出里给了 `.gitignore` 的取反行，问用户要不要加：加完跑 `codegraph sync`，重跑 `entries`。

索引不可用时 `kw.py` 会自动走兜底正则并在输出里说明；没有兜底定义的入口种类会被跳过并点名。**停下等确认**，然后：

```bash
python3 "$KW" entries --repo . --write
```

## 阶段 3 · 入口索引

```bash
python3 "$KW" pages --repo .
python3 "$KW" pages --repo . --write
```

抽看几页再继续：一个 Java Controller、一个 BFF 路由文件、一个 Tauri command 文件；有前端就再看一个路由表页和一个页面文件页。检查：入口清单对不对、位置链接点得开、调用链像不像话。不对就回到阶段 1 调配置或登记表，不要手改索引页。

## 阶段 4 · 功能登记（确认点 ③）

入口索引是按文件分的；知识卡片按功能分——一个功能一张详细设计（接口、表、组件、主干流程图）。这一阶段只切功能、落登记表；写卡按需，走 SKILL.md 的「写卡」。登记表怎么写、卡片的状态与保鲜见 [cards.md](cards.md)。

```bash
python3 "$KW" cards --repo .              # 没有登记表：打印默认提议（第一档里一个索引页一个功能）
python3 "$KW" cards --repo . --write      # 落盘 knowledge/cards.json
```

你要做的：

1. **提议功能怎么切**：读各页入口清单上的现有注释，按用户能做的事拆分或合并（`commands/session.rs` 里常混着新建、模板、回收站、执行）。给用户看一张表：功能、入口数、入口名、为什么这么切。
2. **停下等确认**，再改 `knowledge/cards.json`。`$KW cards` 报「没归功能的入口」时逐条定：立卡，或写进 `skip` 并给理由。
3. **问这次写哪几张**：登记表里的功能不必都有卡，缺卡不算没做完。把功能表和规模给用户看（每张是一次深度探索），用户点了哪几张，就走「写卡」（`--card <功能 id>`）；一张都不写也行，以后随时 `/knowledge-wiki --card <功能>` 补。登记表定稿后跑一次 `$KW cards --write`：缺卡的清单落在 `knowledge/cards/缺卡清单.md`。

## 阶段 5 · 代码模板（确认点 ④ ⑤）

```bash
python3 "$KW" template --repo .             # 只看不写：模块 × 角色的表、没归角色的文件
```

把「模块 × 角色」表和「没归角色的文件」给用户看（长的先按目录归并），按 [template.md](template.md) 过确认点 ④：哪类加角色、哪类不用管，由用户定。改完重跑到剩下的都是用户认下不用管的，再 `--write`。接着是确认点 ⑤：README 的「还没有说明的角色模板」，用户点了才起草补注。这一关可能要来回几轮：改 `wiki.json` 或 `NOTES.md` → 重跑 → 再看报告。

## 阶段 6 · 接线（确认点 ⑥）

```bash
python3 "$KW" render --repo .              # 逐文件出 diff
```

会动的东西：`AGENTS.md`（追加在文末的标记块里，原有内容不动）、`CLAUDE.md`（已有且没引用 `AGENTS.md` 时：原先的入口小节还在就只补一行指针，首次接线在文末追加一小节）、`.gitignore`（补两行）、`openwiki/INSTRUCTIONS.md`、`.openwikiignore`、`knowledge/README.md`（这三个每次都按当前配置重生成；想自己维护前两个，把文件第一行的抬头改掉，`render` 就不再碰它）。仓库有 Makefile 且用户要，加 `--makefile` 带上 `wiki-*` 目标（`KW` 写成 `$(HOME)/…`，不写本机绝对路径）。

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

只挑本技能产生的文件，列给用户：

- 入库：`knowledge/`、`openwiki/`、`AGENTS.md`、`CLAUDE.md`、`.gitignore`、`.openwikiignore`、`Makefile`
- 不入库：`.codegraph/`、`graphify-out/`、`knowledge/cards/子代理回报.md`（写卡时子 agent 回报的草稿，填完问题清单就删；留着没删也不要提交）

**停下等确认**，然后按明确路径 `git add`，提交信息用 `docs(wiki): …`。仓库里有别人未提交的改动时不要顺手带上。

## 阶段 9 · 演练

```bash
python3 "$KW" doctor --repo .
python3 "$KW" stale --repo .
python3 "$KW" cards --repo .
```

把 `$KW cards`、`doctor` 报的缺卡原样列给用户：登记表里还有哪些功能没有卡（清单在 `knowledge/cards/缺卡清单.md`）。缺卡不算没做完，但不能不说。

给用户一段"以后怎么用"：

> 改代码前看 `AGENTS.md` 的路由表。某个入口的行为查 `knowledge/entries/`；要动某个功能先读它在 `knowledge/cards/` 的卡；要新增一个 Controller、Service 或别的同类文件，照 `knowledge/template/` 里所属角色的模板写。切片交付后说「更新 wiki」。要给某个功能写卡、重写过期的卡，说「给 X 写张卡」（`/knowledge-wiki --card X`）。要给模板补说明，告诉我，我起草后你审。

## 已有一半的仓库怎么修

1. `$KW doctor`：哪一项 FAIL/WARN 就是坏的那层。
2. 阶段 1 照走，重点是已有知识源的处置。
3. 其余按 doctor 指的点重做，不用全跑。典型几样：
   - `openwiki` 可执行文件不在 → 阶段 0 的装法；MCP 条目在 `~/.claude.json`。
   - OpenWiki 上次是 `interrupted`、证据大量过期 → 阶段 7 用 update 模式续跑；续不上就向用户说明成本，由用户决定继续还是退役 `openwiki/`。
   - 有 GitHub Actions 的 OpenWiki 工作流而托管不在 GitHub → 它不会触发，建议删掉，保鲜改走本地 `--refresh`。
   - 已有 `knowledge/cards.json` → 阶段 4 只剩 `$KW cards` 报出来的「没归功能的入口」，登记表不用重切；缺卡与过期的卡按需走「写卡」。

## 中断恢复（会话断了 / 上下文被压缩后续跑）

先重读 SKILL.md 与本文件，再空跑体检与卡片，从磁盘产物推断走到哪一步——进度物化在文件里，不在对话里：

```bash
python3 "$KW" doctor --repo .
python3 "$KW" cards --repo .
```

| 磁盘上有什么 | 说明进行到 |
|---|---|
| 无 `knowledge/wiki.json` | 阶段 1 之前，从头走 |
| 有 `wiki.json`，无 `knowledge/entries/entries.json` | 停在确认点 ② 前 |
| 有 entries，无 `knowledge/cards.json` | 阶段 3/4 之间 |
| `cards.json` 是脚本默认提议（一页一功能、未经手改） | 停在确认点 ③，功能还没切，重新提议并问用户 |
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
| 模板里没有想找的那个函数 / 类型 | 每种声明最多登记 3 条，写法相同的只留一条——没登记不等于没有。README 的表里有代表文件的链接；入口与路由看 `knowledge/entries/` |
| 模板的「没归角色的文件」很多 | 多半是按功能分的包，或 `@Component` 这类什么都装的注解。按目录归并后给用户看，由用户定加角色还是不用管 |
| 链接检查报根绝对路径 | 出在 `openwiki/`，是 agent 写页时的老习惯；让 OpenWiki 用相对路径重写该页 |
| `cards` 报没有可用的 CodeGraph 索引 | 登记表按入口名认入口，要索引。先 `codegraph init -y` |
| `cards` 报「认不出的入口」「同名入口散在多个文件」 | 登记表里的写法和 `knowledge/entries/entries.json` 对不上：照索引页里的入口名改；有歧义的写成「文件名::入口名」（不同目录下还有同名文件时写全路径） |
