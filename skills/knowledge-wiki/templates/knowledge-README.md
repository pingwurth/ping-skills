# knowledge/（索引由 `kw.py render` 生成，勿手改本页）

| 层 | 内容 | 谁写 | 怎么更新 |
|---|---|---|---|
| 根目录的 `*.md` | 已交付功能的实现走查 | 人 | 切片交付后新写一篇 |
| `entries/` | 入口索引：入口所属的每个类/文件一页，带调用链与证据；配了 `tiers` 时先按层（档）再按模块 | `kw.py` 生成，勿手改 | `/knowledge-wiki --refresh` |
| `cards/` | 知识卡片：一个功能一张，详细设计（接口、表、组件、主干流程、关联系统接口、中间件与应用场景），开头带标签；全部卡片的索引在 `cards/index.md`（标签与位置、按标签反查）；功能与入口的对应在 `cards.json`；写卡发现的问题在 `cards/问题清单.md`，还没写卡的功能在 `cards/缺卡清单.md` | agent 按模板写；`kw.py cards` 管名单、校验与证据指纹，盖戳时重写卡片索引 | 写卡、重写：`/knowledge-wiki --card <功能>`；状态与指纹：`/knowledge-wiki --refresh` |
| `template/` | 代码模板：每个模块每种角色一份（`roles/<模块>/<角色>.<扩展名>.tmpl`），文件头是同类的共识与变体，正文是代表文件里每种声明最多 3 条（占位符写法）；第一层其余位置放人工维护的模板（仅人工），规则见 `template/README.md` | `kw.py` 生成 `roles/`；第一层其余位置仅人工；说明只写 `template/NOTES.md` 的生效区 | 同上 |
| `infra.json`、`infra.md`、`infra-notes.md` | 基础设施清单：仓库内公共工具类/辅助函数与已引入公共库（`infra.json` 给程序与 `code-implementer` 读，`infra.md` 人读），合并 `infra-notes.md` 生效区的人工约定；无索引可跑 | `kw.py infra` 生成 `infra.json` / `infra.md`（勿手改）；`infra-notes.md` 由人维护 | `kw.py infra --write`；已存在 `infra.json` 时 `/knowledge-wiki --refresh` 顺带重生成 |
| `wiki.json` | 配置：栈、模块、忽略路径、调用链深度、角色（可选：覆盖或追加登记表的默认角色） | 首次确认后生成，可手改 | 改完重跑 |
| `ledger.json`、`ledger.md` | 依赖台账：功能调出哪些契约、读写哪些表、收发哪些主题、用了哪些缓存、前端调后端与业务域，系统之间的调用矩阵；每条带证据与来源（`ledger.md` 人读，`ledger.json` 给程序读）；没有索引或没有 `cards.json` 时不出 | `kw.py ledger` 生成，勿手改 | `/knowledge-wiki --refresh`；只看一个功能：`kw.py ledger --feature <功能 id>` |
| `rules-baseline.json` | 架构治理规则基线：冻结 6 种内置规则的存量违规，CI 里跑 `kw.py rules --repo .` 只拦新增（前 5 种规则只读已提交 JSON，无需索引；有新增违规退出码 1） | `kw.py rules --freeze --write` 生成，勿手改 | 存量清零或审定放行后重跑 `--freeze --write` |

## 写一篇走查的约定

1. 文件名 `<主题>-实现走查.md`，放在本目录根下。
2. 开头用引用块写清三件事：`**是什么**`、`**交付坐标**`（commit、需求出处）、`**验证基线**`。
3. 引用代码写成 `路径:L起-L止`，用相对链接。
4. 讲代码里看不出来的东西：为什么这样做、踩过的坑、规范的由来。

## 走查索引

| 文档 | 是什么 | 交付坐标 |
|---|---|---|
{{walkthroughs}}
