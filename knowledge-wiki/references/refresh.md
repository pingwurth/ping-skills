# 保鲜、体检、地图

`KW="python3 <技能目录>/scripts/kw.py"`（本技能 SKILL.md 所在目录，按实际加载路径代入），全程 `--repo <仓库>`。

## `--refresh`：保鲜

目标：确定性层零 token 重算，agent 写的层只重写证据变了的东西。按顺序：

```bash
"$KW" doctor --repo .            # 1. 先体检
"$KW" entries --repo . --write   # 2. 入口与上次做差
"$KW" pages --repo . --write     # 3. 只重写内容变了的入口索引页
"$KW" cards --repo . --write     # 4. 知识卡片：盖戳、自动改行号漂移；卡有问题（过期、开头不对、待盖戳、放错位置）、入口没归功能或问题清单没填退出码 1；缺卡不拦，但点名列出并记进缺卡清单
"$KW" template --repo . --write  # 5. 全量重生成（秒级）；看 README 的「没归角色的文件」「还没有说明的角色模板」
"$KW" render --repo . --write    # 6. 走查索引、路由块、OpenWiki 说明与 .openwikiignore（都按当前配置重生成）
"$KW" stale --repo .             # 7. 叙事层：有过期页退出码 1
```

1. 体检有 FAIL：先修（回到 bootstrap.md 对应阶段），修不了就告诉用户卡在哪，不要继续。
2. 把 `entries` 的差给用户看：新增、移除、内容变化、仅行号变化。
3. `template` 之后如果「没归角色的文件」里多了一大类，照 template.md 的闭环问用户裁决（加角色还是不用管）；「还没有说明的角色模板」要不要起草补注，也问用户。用户点名要模板的文件/目录，照 template.md 加纯 `glob` 角色重跑。
4. `cards` 报了过期的卡：把清单给用户看，问这次重写哪几张，点中的走 SKILL.md 的「写卡」（重写、盖戳、填问题清单都在那里）；说明里点名「入口索引页链接」的不用问，改指链接、`--write` 重新盖戳。缺卡的清单（`knowledge/cards/缺卡清单.md`）原样列给用户——哪几个功能还没有卡，要写哪张说一声——不要主动补，也不要只报个数；有入口没归功能：问用户立卡还是写进 `skip`，照 [cards.md](cards.md) 改登记表；报了「认不出的入口」是入口没了（代码里删掉了），把那个名字从登记表里删掉再 `--write`。没启用知识卡片（体检那一项是 `skip`）就跳过。盖戳之后报「问题清单待填」：把这次重写的卡的发现填进 `knowledge/cards/问题清单.md`（重写的卡先翻它以前的行，逐条复核记 `仍在` 或 `已修`），填完再往下。
5. `stale` 报了过期页：调 `openwiki` skill 用 update 模式；没报就不碰叙事层。`stale` 另外报「工作区另有 N 个未提交的文件」时，先告诉用户：叙事层 update 要等 wiki 产物提交之后跑才返回 noop，否则 OpenWiki 会把它们当成改过的路径进 planning。
6. 最后 `doctor`：它提醒的缺卡原样列给用户。把改动按明确路径提交（提交前让用户过一眼清单；有缺卡时 `knowledge/cards/缺卡清单.md` 一起入库）。

没有过期页、入口没变、卡片都新鲜时，整个流程不花一个 token。

## `--doctor`：体检项含义

| 检查项 | FAIL 时 | WARN 时 |
|---|---|---|
| 工具（git / codegraph / graphify / openwiki / Node） | 给安装命令 | — |
| `knowledge/wiki.json`、`entries.json` | 对应阶段没跑：`stack --write`、`entries --write`；`entries.json` 坏了（读不了、不是合法 JSON，或被手改得缺键）：重跑 `entries --write`，它会把坏文件当没有、直接重建；`wiki.json` 读不了（没有读权限、该是文件的地方是目录）：先照说明里的原因修好；手改坏了（JSON 坏了、键的形状不对，如 `tiers` 写成字符串、列表清成 `null`）：改回去，或 `stack --write --force` 重建 | — |
| 仓库根 | `--repo` 指的不是 git 仓库根（体检是上升到 git 顶层之后做的）：在真正的仓库根重跑 | — |
| CodeGraph 索引 | 没有 `.codegraph/`，或表结构与引擎预期不符：`codegraph init -y` | 状态不是 complete：索引在同步或上次没建完，重跑 `codegraph init` |
| 入口索引 | — | 索引要的页数和盘上不一致：`pages --write` |
| 代码模板 | `manifest.json` 读不了、不是合法 JSON，或 `files` 不是路径列表（被手改坏）：`template --write` | manifest 里有产物不在盘上：`template --write` |
| 知识卡片 | 登记表坏了，或登记表 / `evidence.json` 读不了 | 过期、有入口没归功能、登记表写错（认不出的入口、拼错的档……`kw.py cards` 看是哪几处），或有卡的发现没记进问题清单：`kw.py cards` 看是哪几张；缺卡会点名提醒（按需写，不拦），清单在 `knowledge/cards/缺卡清单.md`；`skip` = 没启用 |
| OpenWiki | — | 上次是 `interrupted` / `failed`：用 update 模式续跑 |
| `openwiki/` 里还没有页面 | — | `-- ` 且写着「只有说明文件」：`render` 写出了说明文件，但叙事层一页都没生成，不算已建（接着走引导流程的阶段 7） |
| 叙事层证据 | — | 有页的证据指纹变了：`stale` 看是哪几页。整文件与行段两种指纹都比对；另有「指纹格式不认识」的证据时也提醒——那部分没比对过，不能当成没过期 |
| 引擎版本 | — | 入口索引 / 代码模板是旧版 kw 写的（`kw_version` 对不上）：各层的规则可能变了，`entries --write`、`pages --write`、`template --write` 重生成一遍 |
| AGENTS.md 指向不存在的层 | — | 路由块在，它指向的 `knowledge/entries/`、`openwiki/` 却不在（删过一半的仓库）：新会话会被指到空处——接着走完引导流程，或先把对应的块删掉。`openwiki/` 要目录整个没了才算，只有说明文件、还没 init 不算悬空 |
| OpenWiki 定时工作流 | — | 仓库里有 `.github/workflows/openwiki-update.yml` 而托管不在 GitHub：它永远不会触发，删掉，保鲜走本地 `--refresh` |
| `.openwikiignore`、`openwiki/INSTRUCTIONS.md`、`knowledge/README.md` | — | 落后于当前状态：前两个跟着 `wiki.json` 与入口走；README 是走查页的目录，`knowledge/` 下增删了走查页、或改了它们开头的「是什么 / 交付坐标」——没重跑 `render` 就提醒：`render --write`。文件读不了时如实提醒，先修好它。前两个第一行抬头被改过的文件归用户维护，不提醒也不覆盖 |
| 地图 | — | `-- ` 表示没建：`graphify extract --code-only` |
| `.gitignore` | — | 缺 `.codegraph/` 或 `graphify-out/`：`render --write` |
| AGENTS.md 路由块 | 有 start 却没有 end 标记（被手改坏了，`render` 会拒绝写入）：先手工补上 end 标记 | 缺：`render --write` |
| `AGENTS.md` / `CLAUDE.md` / `.gitignore` 读不了 | 照说明里的原因修（「不是 UTF-8」先转码，「没有读权限」先改权限）再 `render --write`——render 遇到它也会停 | — |
| CLAUDE.md 指针 | — | `CLAUDE.md` 里没有 `@AGENTS.md` 独占一行：`render --write` |
| 项目 MCP（codegraph） | — | `-- ` 表示 `.mcp.json` 里没配；新会话里看不到 `codegraph_explore` 再加 |
| 链接检查 | 有根绝对路径或目标不存在的链接（链接文字是一张图时查外层的目标，图片本身不查） | 锚点对不上（跨页的、同页的 `#x` 都查） |

只体检、不动手：把表给用户，逐项说原因和修法，等用户说要修再修。

## `--map`：地图

```bash
graphify extract <仓库> --code-only    # 只写 graph.json，产物在 graphify-out/，不入库
graphify cluster-only <仓库>           # 社区划分与 GRAPH_REPORT.md（要调模型；没有模型环境加 --no-label 留占位）
graphify god-nodes                    # 枢纽
graphify query "<问题>" --budget 4000  # BFS 遍历；默认 2,000 token 在大仓库里只够看几个节点
```

`graphify query` 的名字有歧义时退出码 3，按输出里的提示写成 `路径::符号`。

拿到社区划分和 god nodes 后，对照 `openwiki/` 的架构页：

- 社区跨了页面上写的模块边界 → 这条边界值得在架构页里解释；
- god nodes 里有架构页没提到的东西 → 提议补；
- 都对得上 → 告诉用户地图与叙事一致。

提议的页面改动先给用户看，同意后走 `openwiki` skill 改，不要直接编辑 `openwiki/*.md`（会破坏证据指纹）。

Graphify 的钩子默认不装（它会在每次提交后重写 `graphify-out/`）；地图是按需重建的。
