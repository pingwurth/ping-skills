# 流水线：抽取 → 生成 → 存储 → 保鲜 → 消费

## 一句话

能从代码推导的事实不写成散文，留在索引和确定性产物里；一个功能的全貌（接口、表、组件、主干流程、关联系统接口、中间件与应用场景）归成一张知识卡片，每条事实带证据；只有代码推不出来的东西（为什么这样设计、端到端怎么走、坑在哪）才写成叙事。后两层都带证据和过期检测。

## 六个部件各管什么

| 部件 | 回答的问题 | 为什么是它 |
|---|---|---|
| **CodeGraph**（`.codegraph/`） | 某个符号的代码、谁调它、改了会影响谁 | Rust 内核的 tree-sitter 索引，文件监听亚秒级跟上；符号带行范围、签名、注释、装饰器，HTTP 路由已抽成节点。所以它同时是检索层和 `kw.py` 的抽取源 |
| **Graphify**（`graphify-out/`） | 模块怎么分、哪些是枢纽、文档和代码怎么连 | Leiden 社区发现、god nodes、任意两点最短路；不返回源码、默认无向图，所以替代不了检索，只当地图 |
| **入口索引**（`knowledge/entries/`） | 某个入口的行为与调用链 | 按入口所属的类/文件成页，全部来自索引：入口清单、逐入口 L1 被调用方、深层可达、边界点、测试、契约、关联页。零 LLM |
| **知识卡片**（`knowledge/cards/`） | 某个功能的详细设计：从哪进、碰到哪些接口和表、和别的系统怎么来往、用了哪些中间件、主干怎么走 | 跨进程边界的链路（IPC、HTTP）索引推不出来，要 agent 读代码归拢；入口索引页的「边界点」按名字认出缓存、消息、远程客户端，是卡片的线索。登记表保证每条入口都有归宿；证据指纹只盯被引用的行段，内容变了才重写这张卡 |
| **代码模板**（`knowledge/template/`） | 要新增一个 Controller、Service、Mapper、PO……时照着什么写 | 第一层留给人工维护的模板（仅人工）；`roles/` 下每个模块每种角色一份：挑一个代表文件，把每种声明（类型 / 变量 / 函数）最多登记 3 条——只留声明头、名字换成占位符，文件头写同类全部文件的共识与变体。说明来自脚本统计的事实、人审过的补注 |
| **OpenWiki**（`openwiki/`） | 架构、端到端流程、已知的坑 | agent 写的叙事页，每条论断挂「证据路径 + 内容指纹」；指纹变了才重写该页；Markdown 入库，任何 agent 都读得了 |
| **人工走查**（`knowledge/*.md`） | 某个已交付功能怎么实现的、交付坐标是什么 | 机器写不出来的决策与教训 |

入口是 `AGENTS.md` 里的路由块：什么问题去哪查。多家 agent 混用时，只有某个工具的 MCP 或本地库才读得到的知识等于不存在，所以正本都是入库的 Markdown 或 JSON。

## 确定性边界

**确定性产物**（同样输入必得同样输出）：`entries.json`、`knowledge/entries/*.md`、`knowledge/template/**`（除 `NOTES.md`）、`AGENTS.md` 路由块、`knowledge/README.md`、`knowledge/cards/index.md`（卡片索引：盘上的卡决定了它）。

输入只有三样：仓库代码、`knowledge/wiki.json`、`knowledge/template/NOTES.md` 生效区。产物里不含提交号和时间戳，内容没变文件就不变。

**非确定性产物**：`openwiki/*.md`（agent 写）、`knowledge/cards/*.md`（agent 写，开头带标签 `tags`，`evidence.json` 记着它引用的行段的指纹）、`NOTES.md` 的内容（人审过才算数）。

LLM 出现的四处：认识工作空间时补登记表缺口（写一份 `stacks/*.json`，只加数据不加代码）；起草补注（只能进草稿区）；写知识卡片（按需：登记表的默认提议是确定性的，功能怎么切、写哪几张由人定）；写 OpenWiki 叙事页。

## 存放约定

```
AGENTS.md                      knowledge-wiki 路由块（标记包裹）
CLAUDE.md                      有则加一行 @AGENTS.md
knowledge/
├── wiki.json                  配置（首次确认后生成，可手改）
├── cards.json                 功能登记表：功能 → 入口（默认提议由脚本出，可手改）
├── README.md                  层说明 + 走查索引（生成）
├── <主题>-实现走查.md           人工层
├── entries/                    entries.json + [tier/]<模块>/<组名>.md（生成；wiki.json 配了 tiers 才有 tier 一层）
├── cards/                     [tier/][模块/]<功能 id>.md（agent 写）+ evidence.json（指纹，脚本写）+ 问题清单.md（每批写卡发现的问题：脚本留位、agent 填）+ index.md（卡片索引：每张卡开头的标签与位置，脚本写）
└── template/                  NOTES.md（人写）+ README.md、manifest.json、roles/<模块>/<角色>.tmpl（生成）
openwiki/                      叙事层（OpenWiki 管理）+ INSTRUCTIONS.md（本技能给的定稿，跟着配置重生成）
.openwikiignore                本技能生成的忽略清单（跟着 wiki.json 重生成；改了第一行的抬头就归用户，不再覆盖）
.codegraph/  graphify-out/     本地索引，不入库
```

模板文件带 `.tmpl` 后缀：不让构建与 lint 把它当成源码，也不需要为它改每个仓库的工具配置。

## 保鲜怎么运转

| 层 | 触发 | 成本 |
|---|---|---|
| 索引 | CodeGraph 文件监听自动 | 无 |
| 入口索引、模板、接线 | `$KW entries/pages/template/render --write` | 秒级，零 token |
| 知识卡片 | `$KW cards` 算出过期的卡；有才问用户要不要重写（SKILL.md 的「写卡」）；缺卡按需写 | 行号漂移脚本自动改；只重写证据内容变了的卡；卡片索引每次 `--write` 重写 |
| 叙事 | `$KW stale` 算出证据变了的页；有才唤起 agent | 只重写过期页 |

托管平台决定自动化上限：GitHub 可以接 OpenWiki 官方的 GitHub Actions 工作流；Gitee 等只能本地保鲜。`kw.py stack` 会识别并写进路由块。
