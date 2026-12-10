# code-skeleton-generator 第六轮复审报告（max，2026-12-06）

- 怎么审的：第五轮 13 条回修之后再跑一轮 `/code-review max code-skeleton-generator`（38 分钟；审的是分支 `chore/2026-12-05-skills` 相对 main 的改动加上工作区里第五轮的回修）。6 个 finder 角度 → 逐条验证（多数直接跑 `sk` 函数、真 ESLint 工具链、真 vue-tsc / tsc）→ 对照 HEAD 定严重度 → 补漏扫描。
- 结果：17 条 = 6 important + 6 pre_existing + 5 nit。
- 主会话复核：**17 条全部属实**——16 条在临时仓库里复现（真 ESLint、真 Checkstyle 各跑了孤 CR 那一种），1 条（#6 Windows 分隔符）本机没有 Windows、只对着代码认。
- **处置：2026-12-06 当日 17 条全部回修**，每条一个用例（`tests/test_review_fixes6.py`，编号同下表；修之前跑过一遍全红）。全套 **193 条用例绿**。

逐条怎么修的：

| # | 修法 |
|---|---|
| 1 | `_ODD_BREAK_RE` 补上孤 `\r`（`\r(?!\n)`）；第五轮 `V7b` 的 `\r` 用例改成真的孤 CR（`// head\rX`），CRLF 另列 |
| 2 | 新增 `_read_raw()`（`newline=""` 原样读）：`shape_gate`、`collect_todos`、`_odd_breaks` 都走它 |
| 3 | `_added_lines`：diff 有输出却没有 `@@`（git 判成二进制）也回 `None`，调用方整文件查 |
| 4 | `_line_of(m, lines, group)`：行号按包名（`group 1`）、类型名（`group "name"`）所在的行算 |
| 5 | 渲染改读项上的 `query` / `message`、没有再退到规矩级，两处都没有是 `SkError` 点名规矩；校验同样认两处（这份覆盖的 java 上、或底层规矩的 java 上） |
| 6 | 包根改用 `_slash(job.cwd, repo)`（与 `build_module` 同一口径） |
| 7 | `_header_lines()`：找第一个二级标题时跟踪围栏 |
| 8 | H1 只到本行为止（`_H1_RE` 不跨 `\r`、`\f`、`\v`、`\x85`、U+2028 / U+2029） |
| 9 | `_check_ts`：`eslint` / `skeleton_severity` 要是非空字符串，`opts` 是列表或对象；规矩级的 `severity` / `query` / `message` 同样查 |
| 10 | 顶层 `java` / `ts` 的值要与 rules.json 里同键同类型（列表里每一项都是非空字符串） |
| 11 | 对账把 `.js / .jsx / .mjs / .cjs` 也算进去：没在 `--listFiles` 清单里就是没被类型检查，SKIPPED 并点名；第四轮 `U1` 里「.js 不核」的断言跟着改 |
| 12 | 两种形状的文件名都去掉首尾空白 |
| 13 | 第五轮的 `V1a` / `V7b` 改挂 `@needs_eslint` |
| 14 | `cmd_check` 的关卡循环包进 `try`：中途抛异常时照常清掉没用上的放行、这一轮不计入修复轮次；`_drop_dead_waivers()` 两处共用 |
| 15 | 与前一种形状重叠在同一行的 pretty 匹配不收 |
| 16 | 「行号 + 空格」起头的文件名，盘上真有这个文件的照收 |
| 17 | 没冒号的状态行分两种：键加粗时值随便写；没加粗的放宽同义词（已定稿、通过评审、已评审 …）；散文照旧不算 |

跟审查建议不一样的地方：没有。#1 / #2 的根因是第五轮的探针造错了样本（`"\n\r\n"` 是 CRLF），这一轮的 `V7b` 用 `newline=""` 写盘、`\r` 后面不跟 `\n`，并且两条用例都在真 ESLint / 真 Checkstyle 上跑（工具缺失时 skip）。编译关卡的 #11 另用真 tsc 5.9.3 复核：没开 allowJs 时 `.js` 计划文件是 SKIPPED 并点名，开了以后它的类型错照样 FAIL。

## important（6 条）

| # | 位置 | 问题 | 复核 |
|---|---|---|---|
| 1 | `sk.py` `_ODD_BREAK_RE` | **第五轮 #7 的守卫漏了孤 `\r`**：ESLint 与 Checkstyle 都把孤 CR 当换行、git 不当，行号偏一行，规矩关卡照旧按行过滤，新增行上的硬发现被吞掉（`ESLint PASS（0 条）`）。第五轮的探针有缺陷：`"\n" + "\r" + "\n"` 其实是 CRLF，`V7b` 的 `"\r"` 用例同样造的是 CRLF | 复现：git 新增行 `[5]`，规矩关卡 PASS、零条；Checkstyle 把 git 第 6 行的方法报在第 7 行 |
| 2 | `shape_gate` / `collect_todos` / `_odd_breaks` | **第五轮 #7 的 `split("\n")` 没生效**：`Path.read_text()` 的通用换行把孤 `\r` 翻成 `\n`，引擎行号照样漂移——新增行上的占位符、TODO 落到「不是新增行」上 | 复现：git 新增行 `{2, 4}`，形态关卡 PASS，`collect_todos == []` |
| 3 | `_added_lines` | git 把文件判成二进制（任何位置有 NUL）时 diff 只有 `Binary files … differ`、没有 `@@`，函数返回空集「一行都没新增」而不是 `None`：形态、规矩、TODO 三处都按「没有新增行」处理 | 复现：`_added_lines == set()`，占位符不报 |
| 4 | `touched()` / `_line_of` | 声明记在正则匹配的**起点**：`_PACKAGE_RE` 的 `^\s*`、`_TOP_TYPE_RE` 的注解分隔 `\s+` 能跨过上面的空行 / 旧注解行——只新增声明那一行时 `touched()` 去查旧行，modify 的包名 / 类型名检查静默不触发 | 复现：git 新增行 `{3}`，形态关卡 PASS；控制组（没有空行）报 |
| 5 | `_check_style` / `render_checkstyle` | 校验要求 MatchXpath 的 `query` / `message` 写在**项**上，渲染却只读**规矩级**的：给 DIP-1 这类底层没有规矩级 query 的规矩加 MatchXpath 项 → `load_rules` 放行、渲染 `KeyError: 'query'`（退出码 2、「修脚本」）；给 SRP-6 这类底层有 query 的规矩在项上写 query → 被默默忽略 | 复现（两种形态） |
| 6 | 编译关卡 `--listFiles` 对账 | `root = str(job.cwd.relative_to(repo))` 用本地分隔符，`build_module()` 归一成 `/`：Windows 上多级包根永远对不上，include / exclude 对账不触发 | 代码走查（本机无 Windows） |

## pre_existing（6 条）

| # | 位置 | 问题 | 复核 |
|---|---|---|---|
| 7 | `_design_status` | 头部区在第一行 `^##\s` 处截断、不看围栏：前言里一个围栏块含 `## ` 就提前截断，围栏后的真状态行看不到 → 未标注 → Draft 文档直接放行 | 复现 |
| 8 | `_design_status` 的 H1 正则 | `.*$` 认 `\r`、`\f`、`\v`、`\x85`、U+2028 / U+2029：与 H1 同一个 `\n` 行、隔着这些字符的状态行被吞进标题 → 未标注（只有 CR 行尾的文档、`# 标题<U+2028>状态: Draft`） | 复现 |
| 9 | `load_rules` 的 ts 覆盖 | 只查了是不是对象：`{"eslint": null}` 放行，`render_eslint` 的 `.startswith` 裸崩 `AttributeError`（退出码 2，不点名覆盖文件） | 复现 |
| 10 | `load_rules` 顶层 `java` / `ts` | 只查键名不查值形状：标量被逐字符渲染——`controller_annotations: "@RestController"` 成了 `{"@", "R", "e", …}`，DIP-1 的识别静默失效 | 复现 |
| 11 | 编译关卡对账的 `owned` | 只核 `.ts / .tsx / .mts / .cts`（+ `.vue`）：计划里的 `.js` 在没开 allowJs 时 tsc 根本不看，编译关卡照样「通过」、一字不提（Kotlin、孤儿文件、测试源都有说明） | 复现（假 node 按输出形状；审查方用真 vue-tsc 验过） |
| 12 | `_TS_ERR_RE` | 不认前导空白（pretty 形态认）：自定义编译命令的输出被包了一层缩进时，文件键带着空格（`'  src/a.ts'`），对不上计划文件——真错误被算成「不在本次文件里」的可放行 ERROR | 复现 |

## nit（5 条）

| # | 位置 | 问题 | 复核 |
|---|---|---|---|
| 13 | `tests/test_review_fixes5.py` | `test_V1a` / `test_V7b` 要 ESLint 工具链，却只挂了 `@needs_node`：缓存为空或钉子升级后硬失败，不是 skip（CLAUDE.md 的约定是 skip） | 复现（`SK_HOME` 指向空缓存：2 条失败） |
| 14 | `cmd_check` | `--waive` 在跑关卡之前就落盘，清理死放行在关卡循环之后：中途抛异常 / Ctrl-C 会留下一条没跑成的关卡的放行记录（下次完整跑完会自愈） | 复现 |
| 15 | `_ts_errors` | 两种形状各扫各的、不查重叠：非 pretty 错误的说明里引了 pretty 形状的串，会多出一条文件名是整段前缀的假错误 | 复现 |
| 16 | `_GUTTER_RE` | 「数字 + 空格」开头的真实路径（`12 monkeys/a.ts`）被当成代码框行丢掉（第五轮 #13 的取舍） | 复现 |
| 17 | `_STATUS_LOOSE_RE` | 宽认形态只认一份白名单：`状态 已定稿`、`状态 通过评审`（无冒号）不算状态行 → 未标注放行，而有冒号的同值按 Draft 拦（第五轮 #8 的取舍） | 复现 |

## 观察

- **第五轮的两条修得不彻底**（#1、#2）：都是「先写探针再下结论」的那一步做错了——探针里 `"\n" + "\r" + "\n"` 看着是孤 CR，其实是 CRLF；`read_text()` 的通用换行又把真孤 CR 翻译掉了。写探针时要用 `newline=""` 写盘、并真的核对工具报的行号与 `text.count("\n")` 的差，不能只看「有没有报」。
- #3–#6 的机制来自第三、四轮的回修（`_added_lines`、`touched()`、对账、覆盖校验），第五轮没有碰；按相对 main 的口径算 important。
- 第六轮没有再报「重写函数丢了 HEAD 原有行为」的那一类（第四、五轮的主题）：#1 / #2 是新修的那一处自己没盖全，不是把旧行为改坏。
- 没测的：Windows 上的 #6（只对着代码认）、`taskkill` / 路径归一。
