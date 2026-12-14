<!-- knowledge-wiki:start -->
## 知识库入口（什么问题去哪查）

| 要回答的问题 | 去哪 |
|---|---|
| 架构、端到端流程、已知的坑 | `openwiki_search` → `openwiki_read`；或从 `openwiki/quickstart.md` 读起 |
| 某个入口的行为与调用链 | `knowledge/entries/`：按入口所属的类/文件一页，自动生成；总索引 `knowledge/entries/entries.json` |
| 某个功能的详细设计（接口、表、组件、主干流程、关联系统接口、中间件） | `knowledge/cards/`：一个功能一张卡，agent 写、带证据指纹；功能与入口的对应见 `knowledge/cards.json`；已有哪些卡见 `knowledge/cards/index.md`（每张卡开头的标签与位置，文末按标签反查） |
| 某个功能和别的系统怎么来往（调了谁、被谁调）、用了哪些中间件（Redis、消息队列……）及用在哪 | 卡片的第 10、11 节；加节之前写的老卡可能还没补这两节，`kw.py cards` 会点名 |
| 谁调了这个契约、改这张表影响哪些功能、前端页面调了哪些后端接口 | 依赖台账 `knowledge/ledger.md`（正本 `knowledge/ledger.json`）；查单个功能用 `kw.py ledger --feature <功能 id>` |
| 有哪些可复用的工具类 / 公共辅助函数、已引入哪些公共库、团队推荐 / 禁用哪些写法 | 基础设施清单 `knowledge/infra.md`（正本 `knowledge/infra.json`，启用后才有）；人工约定在 `knowledge/infra-notes.md` 生效区；实现新功能前优先查它复用 |
| 架构治理规则（未归业务域、无人调用契约、无提供方契约、单侧主题、多系统写表、跨角色禁调） | `kw.py rules --repo .`（对照 `knowledge/rules-baseline.json`，只报新增违规；前 5 条只读已提交 JSON，CI 无需索引） |
| 写卡时发现的问题（哪些仍在、哪些已修） | `knowledge/cards/问题清单.md`：每批写卡后追加，一行一个问题，带位置 |
| 要新增一个 Controller、Service、页面……（模块里已有的同类文件） | `knowledge/template/`：每个模块每种角色一份模板，`roles/<模块>/<角色>.<扩展名>.tmpl`；文件头是同类的共识与变体，正文是代表文件里登记的声明（占位符写法，表见同目录 README），说明看文件头、登记的声明上方的补注与 `NOTES.md` |
| 符号、调用关系、改动影响面 | `codegraph_explore`（或 `codegraph callers` / `codegraph impact <符号>`） |
| 模块划分、枢纽、跨文档连接 | `graphify query` / `graphify god-nodes` / `graphify path`，图在 `graphify-out/` |
| 进度、需求 | 仓库自己的文档目录 |

**分层与规矩**

- `openwiki/`：叙事层，agent 生成，每条论断带证据指纹；别手改正文，过期靠 `--refresh` 重写。
- `knowledge/*.md`：人工层，人写的实现走查；开头写交付坐标（commit、需求出处、验证基线）。
- `knowledge/entries/`、`knowledge/template/`：确定性生成物，勿手改；要补说明只写 `knowledge/template/NOTES.md` 的生效区。
- `knowledge/infra.json`、`infra.md`（启用后）：确定性生成物，勿手改；推荐 / 禁用约定只写 `knowledge/infra-notes.md` 的生效区。
- `knowledge/cards/`：agent 写的功能卡片，每条事实带证据链接；过没过期看 `kw.py cards`。手改过要重新盖戳（`kw.py cards --write`）。
- `.codegraph/`、`graphify-out/`：本地索引，不入库。
- 代码里能查到的事实不要写成散文。

**保鲜**

- `/knowledge-wiki --refresh`：体检 → 重算入口索引、卡片状态与模板（零 token）→ 过期的卡和证据变了的叙事页才交 agent 重写。每个切片交付后跑一次。
- **改动顺带提醒**：读到已过期的卡片，或刚改完某功能代码准备收尾时，顺手提示用户是否趁上下文还在核一遍该卡（仅依赖台账变了只需核第 3、10、11 节）。
- `/knowledge-wiki --card <功能>`：给点名的功能写卡或重写（每张是一次深度探索）；只说「补卡」不点名，就先列缺卡、过期的卡让你点。还缺哪些卡见 `knowledge/cards/缺卡清单.md`（`kw.py cards --write` 生成）。
- `/knowledge-wiki --doctor`：只体检。
- {{automation}}
<!-- knowledge-wiki:end -->
