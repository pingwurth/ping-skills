# 全仓库复审报告（/code-review max，2026-12-03）

- **日期**：2026-12-03 13:00（审查跑了约 54 分钟）
- **审查对象**：整个仓库（路径目标 `.`），实际差异 = `knowledge-wiki/` 下 16 个文件的未提交改动（HEAD 4e0d110，`KW_VERSION` 0.3.7 → 0.3.9）+ 3 份未跟踪的审查报告。工作区自检 867 通过 / 0 失败
- **方法**：技能自己跑了 6 个角度 → 16 个去重候选 → 4 个核验 → 补漏 3 条，报 14 条；**主会话对 HEAD 与当前工作区逐条复现**（下表「复现」一栏是跑出来的），并量了真实仓库上的暴露面
- **结果**：**14 条全部属实，2026-12-03 14:06 全部回修**（用户说「14 条全部回修」，改在 `scan.py` / `roles.py` / `skeleton.py` / `codegraph.py` / `util.py` / `selftest.py` / `DEVELOPERS.md`，+235 / −47 行，自检 867 → **881 绿**）。其中 9 条落在 `scan.py` / `roles._js_code` / 文档——即本会话前两轮回修的文件（A B C D G 五条是回修带进来的回归），5 条在并行会话的文件里。复审驳回 1 条（`codegraph._trusted` 把没有置信度的旧边归 `calls_weak`：刻意如此）

## 回修

每条至少一条先红后绿的用例（新的一节 `_t_worktree_fix`，14 条断言；依赖图那条是常设的核对）。

| # | 修法 |
|---|---|
| A | `_block` 往下找声明行不再限定 61 行（声明行一定在节点范围里），`_LOOKBACK` 只管往上 |
| B | `_one` 往上找文本块开头的窗口放到 2 → 8 → 32 → 128 → 512 行；文档改成「正文再长（几百行以内）也整块收全」 |
| C | `_js_code(lines, lang)`：`.vue` 先用 `_vue_script` 只留 `<script>` 块（开标签跨行、单行块都认），模板正文不再参与词法 |
| D | `_line`：注解走完只剩 `,` `;` 的行算注解行（数组式注解的元素行），声明列跳过逗号 |
| E | `_annot_span` 找 `@Name(` 时把注释记号也抹成等长空格 |
| F | 正则名字前允许可选的作用目标：`@get:JsonProperty("age")` → `get:JsonProperty("age")` |
| G | `_doc_value` 在词法记号上找 `key = 字符串记号`，没有就取头一个字符串记号；不再对着原始参数串跑正则 |
| H | 更新记录：0.3.9 的那句改成「相对 0.3.8」，补 0.3.8 的条目（代表换人 92 / 312、内容有变 164 份） |
| I / J | `parse_notes`：结构只有两种——引擎自己的节头（`## 生效区` / `## 草稿区`）和带 `::` 的条目头，都不要求前面空行；别的 `#` 行一律是正文，「上一行是标题」只记真正的结构。不带 `::` 的 `###`、别的二级标题仍只在空行之后才算结构 |
| K | `_IMPORT_RE` 重新锚定第 0 列（Kotlin 无分号、as 别名、通配都还在） |
| L | 通配导入的兜底换成 `_loose_pkg`：目录等于包路径、或以 `/包路径` 结尾都算 |
| M | 依赖图：`codegraph ← scan、util`，`stacks ← codegraph、roles、util`，`stale ← evidence、render、stacks、util`；并加一条常设核对（图与实际的 import 逐个比） |
| N | `TEST_GLOBS` 加 `**/*.test.js`、`**/*.test.jsx` |

**回修时自己带进去又抓回来的一个 bug**：改写 `_annot_span` 的括号计数时把左括号本身也跳过了，深度从 0 起算，配平永远到不了 0，参数段一路吞到文本末尾——注解后面还跟着别的注解时（`@XxlJob("…")` 下面还有 `@TenantJob`），触发词变成 `@XxlJob("aiDramaSyncJob") @TenantJob`。14 条新用例全绿时它在：样本里目标注解都在块的末尾。是三个仓库的只读命令对拍抓到的（yudao 两个克隆的 `entries --json` 各差 38 条）。修掉并补了「注解后面还有注解」的合取。

### 验证

- **红绿**（隔离副本，基线 = 落地前重新拍的工作区快照——并行会话在这期间重排了 `selftest.py`）：修前引擎 + 新用例 **867 通过 / 14 失败**（恰好是新加的 14 条，无崩溃）→ 修后 **881 通过 / 0 失败**。落到工作区后 881 全绿，7 个文件与验证过的副本逐字节一致，ruff 通过。
- **三个真实仓库**（yudao 克隆 `wt`、`wt2`、`step-by-step`）× `stack` / `stack --json` / `entries --json` / `pages` / `doctor --json` / `template` 共 18 组输出逐字节相同；进程内算出 `template --write` 将写的全部内容（不落盘）三个仓库逐字节相同。
- **19.7 万个节点的函数级对拍**（修前 → 修后）只有 6 个节点变了：`IotAbstractDataSinkConfig`、`ThingModelDataSpecs` 两个类里 Lombok 生成的 `toString` / `equals` / `hashCode`——节点落在类声明行，上方是数组式注解 `@JsonSubTypes({ … }),`，正是 D 的修复效果；`annotation_doc`、`tag_of`、登记文本全仓库零变化。
- **`.vue` 只读 `<script>`**：yudao 1,971 个 `.vue` 的剥离结果都变了（模板行不再参与），导入来源 / 导出形式 / 封装调用三组事实因此不同的 0 个。
- **`NOTES.md`**：三个真实的 `NOTES.md` 解析结果不变。

## 落在本会话回修文件里的 9 条（回修前）

| # | 位置 | 缺陷 | 复现（HEAD → 现在） | 性质 | 真实数据 |
|---|---|---|---|---|---|
| A | `scan.py:497` `_block` | 注解连写超过 61 行（向下只看到 `s0 + 61`）：留头丢尾，丢的正是紧挨声明的那几条（`@GetMapping`、`@Scheduled`） | 68 行 `@Parameters`：HEAD 块的最后两条是 `})`、`@GetMapping("/v2/x")` → 现在 61 条，最后一条是 `@Parameter(p59)`，`@GetMapping` 不在块里 | **回归** | yudao 29,046 个注解在前的节点里连写 ≥ 20 行的 4 个，最长 52 行（测试类里带长 SQL 文本的注解）——未触发，但离上限不远 |
| B | `scan.py:453` `_one` | 文本块正文超过 62 行：收尾行落不进合并窗口，注解块直接为空；`DEVELOPERS.md` 却写「跨多少行都整块收全」 | 63 行正文、节点首行是声明：HEAD `annot_block` 给 60 行（部分） → 现在 `[]` | **回归**（空 + 文档说大话） | yudao 最长的文本块注解 52 行 |
| C | `roles.py:582` `_js_code` | `.vue` 整个文件按 ts 词法读，模板正文里一个落单的反引号让后面的内容全成了「字符串」——`<script>` 的导入 / 导出 / `request(` 全丢 | 模板行 `<p>价格以 \` 元为单位</p>`：现在 `_js_code` 后 5 行全空，导入来源 `[]`、封装 `[]`；HEAD 没有这个函数（按行正则，不受影响） | **回归**（上一轮把 `_js_code` 改建在词法器上带进来的） | yudao 1,971 个 `.vue` 里落单反引号 0 个；上一轮新旧对拍里封装计数只变了 1 个文件（正确的那个） |
| D | `scan.py:415` `_line` | 数组注解的元素行以逗号收尾（`@Parameter(...),`）被判成「注解带声明」：节点首行是签名时，上方的注解全丢 | `@GetMapping("/get")` + `@Parameters({ … }),` + 签名，节点首行 = 签名：HEAD 5 条（含 `@GetMapping`）→ 现在 `[]` | **回归**（只在「节点首行是签名」的索引形态下） | yudao 全量注解块差异里零触发 |
| E | `scan.py:675` `_annot_span` | 找 `@Name(` 时只抹了字符串、没抹注释：注释里提到的名字抢先；名字与括号之间夹注释时取不到参数 | `@Async /* see @Operation(summary = "old") */ @Operation(summary = "new")` → `annotation_doc` 给 `'old'`（HEAD 也是 `'old'`）；`@GetMapping/* v */("/x")` → 裸名字（HEAD 也解不出） | 原本就有，上一轮的修复没覆盖 | — |
| F | `scan.py:674` `_annot_span` | 正则不认 Kotlin 的作用目标 `@get:JsonProperty("age")`，而声明块扫描认、块里收得到 | HEAD 与现在都给裸名字 `'JsonProperty'` | 原本就有 | — |
| G | `scan.py:701` `_doc_value` | `key\s*=\s*"…"` 在原始参数串上找，会跨过别的参数的字符串边界 | `@Tag(description = "字段 name = ", name = "管理后台")`：HEAD `''` → 现在 `', name ='` | **回归**（空 → 垃圾） | — |
| H | `DEVELOPERS.md:347` | 0.3.9 的更新记录写「芋道克隆上…模板逐字节不变」，那是相对未提交的 0.3.8 工作区量的；没有 0.3.8 的条目，唯一能走的升级路径是 0.3.7 → 0.3.9 | 实测 yudao 模板产出 HEAD → 现在：312 份里 **171 份内容变了**（含 roles 那轮 92 份代表换人） | 文档与事实不符 | — |
| I | `skeleton.py:569` 说明文字 | docstring 写「正文里别的 # 开头的行照常收进条目」，实际紧跟条目标题、或紧跟空行的 `#` 行仍然被丢 | HEAD 与现在都是 `['- 普通', '', '- 更多']`（两条 `#` 行都没了） | 原本就有的限制 + 说明文字说大话（并行会话那轮写的，我上一轮又重复了一遍） | — |

## 并行会话文件里的 5 条（回修前）

| # | 位置 | 缺陷 | 复现 | 来源 |
|---|---|---|---|---|
| J | `skeleton.py:561` `parse_notes` | `## 草稿区` 紧跟正文、前面不空行：被并进正文，草稿区的补注进了生效区、当成生效的补注渲染到模板上 | HEAD：`bar` 在生效区、`qux` 在草稿区 → 现在 `bar: ['- bar 的说明', '## 草稿区']`，`qux: ['- 草稿正文']` 也在生效区，草稿区为空 | skeleton.py 那轮（「空行后才算结构」）。**上一轮复审我看到了这条的同类情况，判断「节头是引擎生成的、用户不会手写」而没动——这个判断不对** |
| K | `codegraph.py:40` `_IMPORT_RE` | 导入正则放宽成 `[ \t]*import … $`（为 Kotlin 无分号写法）之后，Java 文本块正文里缩进的 `import a.b.C;` 也算导入 → 不该可信的调用边混进可信层 | `_IMPORT_RE` 在文本块上匹配到 `com.deep.Deep`；`_uses` 从 `[]` 变 `['Deep']`（连带祖先）。HEAD 不匹配 | 当天上午 codegraph.py 那轮 |
| L | `codegraph.py:322` 通配导入兜底 | `loose_dir` 按文件所在目录建键，查找却用包路径：类型在 `flat/com/b/` 下时 `import com.b.*;` 解析不到（非通配的 `import com.b.Bean;` 解析得到） | `_uses`：通配 → 只有目录恰好等于包路径的 `Bean2`；非通配 → `Bean` | codegraph.py 那轮（新功能太窄，不是回归） |
| M | `DEVELOPERS.md:26` 模块依赖图 | `codegraph` 现在 import `scan`（`decl_top`）、`stale` import `evidence`（`_outside`），图里都没写；`stacks` 写了 `routes` 却没 import 它 | 逐个 import 核对：缺 2 处、多 1 处 | codegraph.py / stale.py 两轮 + 原有的 1 处不准 |
| N | `util.py:110` `TEST_GLOBS` | 漏了 Jest 最常见的 `**/*.test.js`、`**/*.test.jsx`（那一轮补了 `.spec.js` / `.spec.tsx`） | `matches("a/Foo.test.js")` HEAD 与现在都是 `False`；`.spec.js` 现在 `True` | 原本就漏 |

## 复审结论的更正

- E 里「HEAD 不会」只对字符串成立：注释里提到 `@Name(` 的情况 HEAD 同样取错（`annotation_doc` 给 `'old'`）。它不是回归，是上一轮的修复范围只有字符串。
- F、N 不是回归（HEAD 一样）；L 不是回归（HEAD 没有通配导入支持）。
- A、B、C、D、G 是**真正的回归**：都是本会话凌晨 / 上午两轮回修带进来的。共同点是触发形态在 yudao 上不存在，所以当时「yudao 上逐字节不变」的对拍结论对它们没有约束力。

## 遗留与临时脚本

- **并行会话 13:37 用某个格式化工具重排了 `selftest.py`**（Black / ruff 在常见行宽下都不是幂等的，没认出是哪个）：新增的 `_t_worktree_fix` 保持手写风格，它下次重排时会一起带走。
- **没动**：`# `/ `## ` 之外的 NOTES 结构问题；`codegraph` 导入只认顶格之后，Kotlin 脚本里缩进的 import（如果有这种写法）也不认了。

## 临时核对脚本

`/tmp/kw-scan-review2/repro3.py`、`repro3b.py`（14 条的复现）、`e2e10.py`（文本块导入端到端）、`blks.py` / `blks_cmp.py`（注解块全量差异：19.2 万节点，HEAD → 现在 29 个节点「少了注解」，逐个核对都是 HEAD 错收了上一个成员的注解或注释里的字样）。内存盘，重启即失。
