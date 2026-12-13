# 第二次复审报告（/code-review max，2026-12-03 晚）

- **日期**：2026-12-03（审查跑了约 100 分钟，当天回修完）
- **审查对象**：`knowledge-wiki/` 工作区未提交改动——[上一轮复审](2026-12-03-worktree-review-max.md) 14 条回修之后的状态（自检 881 绿）
- **方法**：技能自己跑了 6 个角度 → 17 个去重候选 → 对抗验证（8 条确认、1 条存疑、8 条驳回）→ 补漏 1 条，报 11 条。主会话在修复前的引擎副本上逐条复现（9 条代码类各有一个可执行的复现），回修时每条配了先红后绿的自检用例
- **结果**：**11 条全部属实，当日全部回修**（改 `codegraph.py` / `scan.py` / `roles.py` / `skeleton.py` / `selftest.py` / `DEVELOPERS.md` / `references/template.md`，引擎 +66 / −45 行、自检 +142 行，自检 881 → **897 绿**）。未提交，`KW_VERSION` 仍 0.3.9，安装副本没同步

## 回修

新的一节 `_t_rereview_fix`，16 条断言：11 条对应下面的发现，5 条是对照（防止修过头）。

| # | 严重度 | 位置 | 修法 |
|---|---|---|---|
| 1 | important | `codegraph.py` `_trusted` | 索引的 edges 表没有 `metadata` 列（`Graph._has_meta`）时照老的规矩：讲得通就信。指向 `route` 伪节点的照旧不进调用链。**这是对上一轮被驳回那条的收窄**——有 `metadata` 列、只是这条边上没置信度的，照旧归 `calls_weak`（刻意的噪声削减）；只有整列都没有的老索引才走老规矩 |
| 2 | important | `codegraph.py` `enclosing` | 跨装饰器的兜底只认「节点自己也落在读进来的那一段里」的（`n.start <= len(lines)`）：文件超过读入上限被截断时，截断的文本答不了它的声明块从哪开始 |
| 3 | important（重写带进来的回归） | `scan.py` `_lex` / `_quick` / `annot_block` / `source_doc` / `_block` | 第 1 行开头的 BOM 当空白：`_lex` 里算空白记号，`_quick` / `source_doc` / 块注释抬头判断先去掉它再看，注解原文不带它 |
| 4 | pre_existing | `scan.py` `_class` | 行尾是「三个双引号开头、后面还跟着东西」的没闭合串（文本块的收尾行前面还带着正文，如 `获得用户信息 """)`）也当作上面开下来的串，并进上面的注解一起认（javac 21 实测这种写法能编译） |
| 5 | pre_existing | `scan.py` `_block` | 从声明行往上收注解不设行数上限，跳过文本块也不再占额度；`_LOOKBACK` 只管声明块上方的说明注释 |
| 6 | pre_existing | `roles.py` `JS_EXTS` | 加 `.nvue`（uni-app 的页面，写法同 `.vue`），进前端共识的三行 |
| 7 | nit | `roles.py` `_decl_head` | 声明头只取代码：字符串、注释不留，注解串里的 `where` 不再把 `_supers` 的声明头切掉半截。**没照审查说的在 `_supers` 里抹**——声明头是多行拼成一行的，拼接之后 `//` 注释会把同一行后面的 `implements` 一起抹掉（现有用例「头超过 12 行也不截」当场变红），所以在拼之前按 `code_chars` 取 |
| 8 | nit | `roles.py` `head_end`、`skeleton.py` `role_decls` | 把 `record_decls` 里「声明头到名字之后第一个顶层 `{` 或 `;`」的扫描抽成 `head_end`，两处共用：类体按顶层的 `{` 算，头部行上注解里的花括号（`record Rec(@Format({1, 2}) int f) {`）不再把类体范围算塌 |
| 9 | nit（潜在） | `scan.py` `lex` | 加 `mid` 参数：从文件中间读起的（回扫的窗口、单独一行、`code_chars` 的节点行）开头的 `/` 按除号算；整份文本从头读的才算正则字面量（文件不会拿除号开头） |
| 10 | nit | `references/template.md`、`roles.py` 报错文案 | `entry_kind` 的词表写全：登记表各栈的 `entries`、引擎按 `page_file_glob` 生成的 `page_file`、`extra_entries` |
| 11 | nit | `DEVELOPERS.md`、`roles.py` 注释 | suffix 例子里能匹配内部类 `Foo$Dto` 的是 `\$Dto`；`Dto\$` 匹配的是以字面量 `Dto$` 结尾的名字 |

文档同步：`DEVELOPERS.md` 4.1（BOM、`/` 的判定、往上也不设上限、带正文的收尾行）、4.3（`.nvue` 同 `.vue`）、4.5（老索引的调用边）。

### 验证

- **红绿**：新自检节放到修复前的引擎副本上跑 → 886 通过 / **11 失败**（恰好每条发现一条，5 条对照是绿的）；修复后 897 通过 / 0 失败。
- **三仓库只读对拍**（旧引擎、新引擎前后脚各跑一遍，仓库状态前后未变）：

| 仓库 | 命令行 8 条只读命令 | 进程内索引页 | 进程内模板 | 全量节点（声明块 / 说明 / `body_start` / 括号流） | 类型声明表 | `enclosing` |
|---|---|---|---|---|---|---|
| 芋道 wt | 逐字节相同 | 1128 份相同 | 312 份相同 | 192,353 行相同 | 8,068 行相同 | 208,416 行相同 |
| 芋道 wt2 | 逐字节相同 | 1127 份相同 | 312 份相同 | 192,351 行相同 | 8,068 行相同 | 208,413 行相同 |
| step-by-step | 逐字节相同 | 129 份相同 | 115 份相同 | 101,339 行相同 | **1036 个文件不同** | 104,660 行相同 |

  step-by-step 的差异全部落在 `proto/gen/java`（protobuf 生成的类），而且全是「旧的比新的多一个名字」：旧引擎把声明头里的注释 `// @@protoc_insertion_point(protobuf_implements:com.sbs.ai.v1.AiEventEnvelope)` 里的类名算成了父接口（`AiEventEnvelope` 自己），新引擎不算——第 7 条的附带修正。入口索引、索引页、模板没有任何变化。
- **耗时**：去掉向上回扫的行数上限没有拖慢。芋道 wt：`entries` 6.6 → 6.6s、`template` 17.6 → 17.9s、全量节点 376.8 → 389.4s（+3%）；wt2 的全量节点 +1%；step-by-step 持平。

### 真实数据暴露面

三个仓库里，这些修掉的形态只有第 7 条有真实命中（上面那 1036 个文件）：

| 形态 | 芋道 wt / wt2 | step-by-step |
|---|---|---|
| 第 1 行带 BOM 的源文件 | 0 | 0 |
| 文本块收尾的三个双引号前面带正文 | 0 | 0 |
| 注解连写超过 60 行的块 | 0 | 0 |
| 类型声明行上注解串里带 `where` | 0 | 0 |
| `.nvue` 文件 | 0 | 0 |
| 超过读入上限（4MB）的文件 | 0 / 1（`tsWorker.js`，对拍无变化） | 0 |
| 老 `codegraph` 索引（edges 表没有 `metadata` 列） | 0 | 0 |

也就是说，除第 7 条外都只有合成用例覆盖——yudao 对拍对它们没有约束力（同前三轮的教训）。

## 被对抗验证驳回的 8 条（不用再看）

审查技能自己的验证阶段驳回的，主会话没有复核：`stale.py` 的收紧三连与 OpenWiki 自己的 `resource.js` / `resolver.js` 逐字节一致、所报的形态实际到不了；suffix / `call_depth` / ASCII 环视三处是有记录的刻意收紧。自检重写（5,673 行）是按用例说明对账审的（消失的 5 条各有更严的替代），没有逐行审。

## 临时脚本

都在 `/tmp/kw-rereview2/`（内存盘，重启即失）：`base/` 是修复前的工作区快照（旧引擎副本，红证与对拍基线都用它）、`repro.py`（9 条代码类发现的复现，`python3 repro.py <引擎目录>`）、`parity.py` + `run_both.sh`（三仓库只读对拍）、`compare.py`（差异汇总）。
