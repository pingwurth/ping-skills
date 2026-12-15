# 流水线：抽取 → 生成 → 存储 → 保鲜 → 消费

## 一句话

能从代码推导的事实不写成散文，留在索引和确定性产物里；一个功能的全貌（接口、表、组件、主干流程、关联系统接口、中间件与应用场景）归成一张知识卡片，每条事实带证据；只有代码推不出来的东西（为什么这样设计、端到端怎么走、坑在哪）才写成叙事。后两层都带证据和过期检测。

## 九个部件各管什么

| 部件 | 回答的问题 | 为什么是它 |
|---|---|---|
| **CodeGraph**（`.codegraph/`） | 某个符号的代码、谁调它、改了会影响谁 | Rust 内核的 tree-sitter 索引，文件监听亚秒级跟上；符号带行范围、签名、注释、装饰器，HTTP 路由已抽成节点。所以它同时是检索层和 `kw.py` 的抽取源 |
| **Graphify**（`graphify-out/`） | 模块怎么分、哪些是枢纽、文档和代码怎么连 | Leiden 社区发现、god nodes、任意两点最短路；不返回源码、默认无向图，所以替代不了检索，只当地图 |
| **入口索引**（`knowledge/entries/`） | 某个入口的行为与调用链 | 按入口所属的类/文件成页，全部来自索引：入口清单、逐入口 L1 被调用方、深层可达、边界点、测试、契约、关联页。零 LLM |
| **知识卡片**（`knowledge/cards/`） | 某个功能的详细设计：从哪进、碰到哪些接口和表、和别的系统怎么来往、用了哪些中间件、主干怎么走 | 跨进程边界的链路（IPC、HTTP）索引推不出来，要 agent 读代码归拢；入口索引页的「边界点」按名字认出缓存、消息、远程客户端，是卡片的线索。登记表保证每条入口都有归宿；证据指纹只盯被引用的行段，内容变了才重写这张卡 |
| **代码模板**（`knowledge/template/`） | 要新增一个 Controller、Service、Mapper、PO……时照着什么写 | 第一层留给人工维护的模板（仅人工）；`roles/` 下每个模块每种角色一份：挑一个代表文件，把每种声明（类型 / 变量 / 函数）最多登记 3 条——只留声明头、名字换成占位符，文件头写同类全部文件的共识与变体。说明来自脚本统计的事实、人审过的补注 |
| **OpenWiki**（`openwiki/`） | 架构、端到端流程、已知的坑 | agent 写的叙事页，每条论断挂「证据路径 + 内容指纹」；指纹变了才重写该页；Markdown 入库，任何 agent 都读得了 |
| **依赖台账**（`knowledge/ledger.json`、`ledger.md`） | 一个功能依赖谁：调出哪些契约、读写哪些表、收发哪些主题、用了哪些缓存、属于哪个系统；谁提供契约、哪些功能碰到一张表 | 现有索引与登记表的一次 join，零 token；每条带证据行与来源。调用边是启发式的，它是线索不是结论 |
| **基础设施清单**（`knowledge/infra.json`、`infra.md`，可选） | 仓库里有哪些可复用的工具类 / 公共辅助函数、已引入哪些公共库；团队的推荐 / 禁用约定 | 零 LLM、无索引可跑的确定性扫描；人工约定写在 `infra-notes.md` 生效区，供 `code-implementer` 优先查复用 |
| **人工走查**（`knowledge/*.md`） | 某个已交付功能怎么实现的、交付坐标是什么 | 机器写不出来的决策与教训 |

入口是 `AGENTS.md` 里的路由块：什么问题去哪查。多家 agent 混用时，只有某个工具的 MCP 或本地库才读得到的知识等于不存在，所以正本都是入库的 Markdown 或 JSON。

## 依赖台账

**概念与关系的定义在技能自带的 `ontology/core.json`**，所有仓库共用一份：各栈的入口种类与角色经 `concept` 绑到本体的一类（入口按通道分 HTTP / RPC / 消息 / 定时 / 界面，角色分入口适配、业务逻辑、数据访问、数据载体、调出契约……），跨栈、跨仓库用同一套叫法。`$KW ontology` 看本仓库绑到了哪一类、哪些还没绑。

**台账是这份本体在这个仓库里的实例**，由 `$KW ledger` 算出来（`refresh --write` 在 render 之后、cards 之前重生成；有索引、有登记表才出）。两类节点：功能（来自登记表）和它依赖或归属的东西（契约、契约方法、表、主题、缓存、外部系统、系统、业务域、前端调到的后端接口）；每条边是「功能 →（关系）→ 东西」，带证据行与来源。

| 怎么用 | 做法 |
|---|---|
| 写卡前先看 | `$KW ledger --feature <功能 id>`：这个功能的全部依赖，每条带来源、第几层够到、证据行。卡片第 3、10、11 节（表、关联系统接口、中间件与应用场景）先照它列，再读代码补它没有的 |
| 谁调了这个契约 / 改这张表影响哪些功能 | 在 `knowledge/ledger.md` 里搜契约方法名、表名：「契约」表有每个方法的调用方功能，「数据表」表有每张表的读、写功能 |
| 系统之间怎么来往 | `ledger.md` 的「系统之间的调用」矩阵 |
| 哪些契约可能没人用 | `$KW ledger` 汇总里的三个数：没有功能调到（`unconsumed`）多半是调用方在没登记入口的代码里；无人调用（`unused`）是全仓库没有一条调用边、文本里也搜不到；调用边没连上（`unlinked`）是索引的盲区，不是没人用 |

读的时候记住三条：

- **来源**：`extracted` 是源码里明写的（注解、字面量）；`inferred` 是从功能的入口沿调用边可达推出来的。`depth` 是最浅第几层够到，等于 `wiki.json` 的 `call_depth` 的那些在最外一层，再深的链路看不到。
- **没列到的不等于没有**：调用边靠名字和类型解析，会漏。值是变量、方法调用的主题名、缓存名记成 `unresolved:<表达式>`，列在 `ledger.md` 末尾与 `--json` 的 `unresolved` 里。
- **每条边点开证据行核过才算数**：证据行就是调用处或注解所在的那一行。

### 工作区与跨仓库

多仓库共用一份人维护的 `kw-workspace.json`（用 `--workspace <文件>` 传入，或在各仓 `knowledge/wiki.json` 里写 `"workspace": "../kw-workspace.json"`）。`--workspace` 是当次调用的临时覆盖、优先于 `wiki.json`：长期用哪份就写进 `wiki.json`，免得这次带、下次不带。没有工作区的仓库也能在 `cards.json` 里写 `domain`（这时随便写，卡片索引照常按它分组），配上工作区后脚本会点名不在业务域清单里的那些：

- **`domains`（业务域）**：`id`、`display`、`aliases`、`packages`、`title_words`。功能在 `cards.json` 里声明 `"domain"`（`declared`），没声明的由台账按规则起草（`inferred`：入口文件严格过半落在 `packages` 里，或标题唯一命中），归不了的逐个点名。`$KW resolve <业务域>` 按域列出功能；卡片索引 `cards/index.md` 多一段「业务域 → 卡片」。各域的 id、显示名、别名不能跨域重名（按名字查业务域要恰好对一个，重名的工作区文件读进来就报错）。
- **`vocab`（受控词表）**：`{规范名: [别名…]}`。brief 把词表列给写卡人；卡片标签写了别名或词表外的词只提醒不拦。
- **`repos` 与 `identity`（跨仓库）**：单仓 `$KW ledger` 把本仓没提供方的契约按路由串对到其它仓库已提交的 `ledger.json`（标 `elsewhere`，不开别人的索引）；`$KW ledger --merge --workspace <文件> --write` 纯读各仓已提交的 JSON，在工作区旁写出合并视图 `workspace-ledger.json` / `workspace-ledger.md`，用 `identity` 把同名不同库的表/主题拆开。前端页面沿 ES `import` 匹配本地或跨仓后端路由产出 `fetches` 边。

### 架构治理规则与 CI 门禁

`$KW rules` 内置 6 种规则（参数写在工作区的 `rules` 节里）：`feature_has_domain`（未归业务域）、`contract_unused`（全仓库无人调用，只看 `unused`）、`contract_unresolved`（调出的契约在工作区无提供方）、`topic_one_sided`（单侧主题）、`table_multi_writer`（多系统或按 `scope: "domain"` 多业务域写同一张表）、`role_edges_denied`（禁止的角色间调用，默认 `[["adapter_in", "persistence"]]`）。

- **基线冻结**：存量仓库先 `$KW rules --repo .` 看全量，再 `$KW rules --repo . --freeze --write` 冻成 `knowledge/rules-baseline.json` 并提交；之后只报新增，有新增违规退出码 `1`，无新增退出码 `0`。
- **CI 用法**：前 5 种规则只读已提交的 `knowledge/ledger.json`（无需 CodeGraph 索引），CI 里直接跑 `python3 <技能目录>/scripts/kw.py rules --repo .`（多仓带 `--workspace <文件>`）即可拦截新增违规；没有 `.codegraph/` 时第 6 种 `role_edges_denied` 自动跳过，不会误删基线里已冻住的条目。

## 确定性边界

**确定性产物**（同样输入必得同样输出）：`entries.json`、`knowledge/entries/*.md`、`knowledge/template/**`（除 `NOTES.md`）、`AGENTS.md` 路由块、`knowledge/README.md`、`knowledge/cards/index.md`（卡片索引：盘上的卡决定了它）、`knowledge/ledger.json` 与 `ledger.md`（依赖台账）、`knowledge/infra.json` 与 `infra.md`（基础设施清单，启用后）。

输入只有四样：仓库代码、`knowledge/wiki.json`、`knowledge/template/NOTES.md` 生效区、`knowledge/infra-notes.md` 生效区（启用基础设施清单后）。产物里不含提交号和时间戳，内容没变文件就不变。

**非确定性产物**：`openwiki/*.md`（agent 写）、`knowledge/cards/*.md`（agent 写，开头带标签 `tags`，`evidence.json` 记着它引用的行段的指纹）、`NOTES.md` 的内容（人审过才算数）。

LLM 出现的四处：认识工作空间时补登记表缺口（写一份 `stacks/*.json`，只加数据不加代码）；起草补注（只能进草稿区）；写知识卡片（按需：登记表的默认提议是确定性的，功能怎么切、写哪几张由人定）；写 OpenWiki 叙事页。

## 存放约定

```
AGENTS.md                      knowledge-wiki 路由块（标记包裹）
CLAUDE.md                      有则加一行 @AGENTS.md
knowledge/
├── wiki.json                  配置（首次确认后生成，可手改）
├── cards.json                 功能登记表：功能 → 入口（默认提议由脚本出，可手改）
├── ledger.json  ledger.md     依赖台账（生成）：正本与人读的视图
├── infra.json  infra.md       基础设施清单（可选，生成）：正本与人读的视图；infra-notes.md 人工补注（只读生效区）
├── rules-baseline.json        治理规则基线（可选，`rules --freeze --write` 冻住，入库）
├── README.md                  层说明 + 走查索引（生成）
├── <主题>-实现走查.md           人工层
├── entries/                    entries.json + [tier/]<模块>/<组名>.md（生成；wiki.json 配了 tiers 才有 tier 一层）
├── cards/                     [tier/][模块/]<功能 id>.md（agent 写）+ evidence.json（指纹，脚本写）+ 问题清单.md（每批写卡发现的问题：脚本留位、agent 填）+ index.md（卡片索引：每张卡开头的标签与位置，脚本写）
└── template/                  NOTES.md（人写）+ README.md、manifest.json、roles/<模块>/<角色>.<扩展名>.tmpl（生成）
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
| 基础设施清单（启用后） | `$KW infra --write`（`refresh --write` 见到 `infra.json` 顺带重跑） | 秒级，零 token、无索引可跑 |
| 依赖台账 | `$KW ledger --write`（`refresh --write` 在 render 之后、cards 之前重生成；有索引与登记表才出） | 大仓库十来秒，零 token；连跑两遍第二遍零改动 |
| 知识卡片 | `$KW cards` 算出过期的卡（证据变了，或盖戳时记的依赖切片摘要与现在的台账对不上）；有才问用户要不要重写（SKILL.md 的「写卡」）；缺卡按需写 | 行号漂移脚本自动改；只重写证据内容变了的卡；卡片索引每次 `--write` 重写 |
| 叙事 | `$KW stale` 算出证据变了的页；有才唤起 agent | 只重写过期页 |

托管平台决定自动化上限：GitHub 可以接 OpenWiki 官方的 GitHub Actions 工作流；Gitee 等只能本地保鲜。`kw.py stack` 会识别并写进路由块。
