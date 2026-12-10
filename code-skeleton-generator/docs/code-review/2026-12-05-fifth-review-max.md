# code-skeleton-generator 第五轮复审报告（max，2026-12-05）

- 怎么审的：第四轮 23 条回修之后再跑一轮 `/code-review max code-skeleton-generator`（28 分钟；审的是工作区未提交改动：第三、四轮回修 + `test_review_fixes3.py` / `test_review_fixes4.py`）。6 个 finder 角度（2 个被限流，由审查主线程补做并逐条真机验证）→ 逐条验证 → 补漏扫描。
- 结果：13 条 = 5 important + 1 pre_existing + 7 nit。
- 主会话复核：**13 条全部属实**——11 条本地复现（纯 Python 的直接调函数；编译关卡三条按 tsc 输出形状喂数），2 条（#4 SCOPE 计数、#6 数组接口）代码走查认可、未重跑 javac + ArchUnit。审查时全套 151 条用例绿。
- **处置：2026-12-05 当日 13 条全部回修**，每条一个用例（`tests/test_review_fixes5.py`，编号同下表；修之前跑一遍，#6 以外的用例全红）。全套 **175 条用例绿**。#6 实测复现不了（写法照建议加固，见文末）；编译关卡的三条另用真 tsc 5.9.3 复核过。

逐条怎么修的：

| # | 修法 |
|---|---|
| 1 | `rules_gate` 过滤到新增行之后重算每个部件的状态（唯一的硬发现在历史行上 → PASS）；行 0 的发现（Checkstyle 的 PARSE）不随新增行过滤 |
| 2 | `--listFiles` 对账不再看退出码：既有代码有类型错误时照样对账，include 外的计划文件是 SKIPPED |
| 3 | `_design_status` 恢复 HEAD 的保守不变量：头部区出现过一个不是精确 Confirmed 的状态行就按 Draft；列表标记后是空格或 tab 都算列表行（`_STATUS_LIST_RE`） |
| 4 | ArchGate 的 SCOPE 改数「进了范围的不同顶层类」（嵌套类、匿名类跟着外层算一个），没进范围的计划类每个打一行 `MISS`；`arch_gate` 把名字写进说明 |
| 5 | 编译分诊用 `rules.json` 的 ts 扩展名（含 `.js`）判「错误落在源码上」 |
| 6 | 见文末：数组类那种依赖显式跳过，不再靠 JVM 描述符结尾的 `;` 碰巧不命中 |
| 7 | 引擎自己的行号只数 `\n`（`shape_gate`、`collect_todos`）；规矩关卡只在文件里有 U+2028 / U+2029（ESLint 当换行、git 不当，实测）时放弃按行过滤 |
| 8 | 宽认形态要求值像个状态值（Confirmed / Draft / 草稿 / 已确认 …），前言里的 `Status of this specification: …` 不再被当状态行 |
| 9 | 新增 `check --compile-cmd "<命令>"`（记进台账、之后的 check 沿用，传 `""` 清除）；`compile_jobs` 的提示与 `tooling.md` 的四行改指它；测试里的 `or True` 去掉 |
| 10 | 「通过」只写给真过了的关卡 |
| 11 | SKILL.md 硬约束 1 改成代码的真实行为（加粗、`Status` 键认得；拦的是不认识的值） |
| 12 | `node_toolchain` 读 `.pinned` 多接 `UnicodeDecodeError` |
| 13 | `_ts_errors` 两种形状统一走一处，代码框行（行号栏 + 空格 + 源码）不收 |

跟审查建议不一样的地方：

- **#6 实测复现不了**：ArchUnit 对数组字段给两种依赖——「depends on component type <X>」（目标是元素类型，接口 / 枚举判定是对的）与「has type <[LX;>」（目标是数组类）。审查说的后一种确实在数组类上判接口 / 枚举（永远 false），但它的名字是 JVM 描述符 `[Lcom.x.X;`，`elementName()` 的 `[]$` 剥不掉，名字判断本来就不命中——以 Impl 结尾的接口数组一直没被报过。仍然照建议的意图改了写法：数组类那种依赖显式 `continue`（不再靠 `;` 的巧合），`elementName` 按描述符剥（`getBaseComponentType`）；`test_V6` 是回归锁，修前修后都绿。第一遍照字面改成「名字与接口 / 枚举都判在 `getBaseComponentType` 上」，真跑 ArchUnit 才发现同一个字段会报两遍，已改回只判元素类型那一种。
- **#7 的规矩关卡**：审查点名的是 `\f`。实测 Checkstyle 13.7 与 ESLint 10 对 `\f`、`\v`、`\x85`、孤 `\r`、CRLF 的行号都与 git 一致，只有 U+2028 / U+2029 是 ESLint 多数一行——所以只对这两个字符放弃按行过滤；`\f` 照旧只看新增行（整文件查会把旧账卡在登记式修改上，正是第四轮修掉的问题）。
  - **更正（第六轮 #1）**：孤 `\r` 也要算——上面那句「与 git 一致」是探针造错了样本（`"\n" + "\r" + "\n"` 其实是 CRLF），真 ESLint 与真 Checkstyle 都把孤 CR 当换行、行号多一。已回修，见 `2026-12-06-sixth-review-max.md`。

## important（5 条）

| # | 位置 | 问题 | 复现 | 来源 |
|---|---|---|---|---|
| 1 | `sk.py:1133` `rules_gate` | modify 文件的发现过滤到新增行之后**没有重算部件状态**：唯一的硬发现在历史行上时，关卡报「ESLint FAIL（0 条）」——清单是空的、FAIL 又放行不了，`check` 死循环在「按上面的清单修骨架后重跑」。同一处过滤把行 0 的条目（Checkstyle 的 PARSE）整个丢掉，`SKILL.md` 承诺的「语法坏了单列一条 PARSE」对 modify 文件不再出现 | 主会话（状态不重算 + PARSE 被丢）；真 ESLint 工具链（审查） | 第四轮 U4 带进来的回归 |
| 2 | `sk.py:1348` 编译关卡 | `--listFiles` 对账只在 `code == 0` 时触发：既有代码有类型错误时 tsc 退非零，走「既有代码不计」分支，**include 外的计划文件照样拿到 PASS**——对账要堵的洞在失败输出里重新打开（退非零时 tsc 同样给出清单） | 主会话（按输出形状）；真 vue-tsc / tsc 5.9.3（审查） | 第四轮 U1/U8/U13 只覆盖了 exit 0 |
| 3 | `sk.py:700` `_design_status` | 重写后「第一个状态行说了算」，丢了 HEAD「头部区出现过 Draft 就按 Draft」的保守不变量——**草稿门禁反向绕过**。两个形态：前言行 + 陈旧的 `状态: Confirmed` 压在真 `状态: Draft` 之上；`*\t状态: Confirmed`（CommonMark 合法的 tab 列表标记，跳过逻辑只认字面 `* `）抢先 | 主会话（与 HEAD 对拍：HEAD=Draft，新=Confirmed） | 第四轮 U5 带进来的回归 |
| 4 | `sk.py:1508` SCOPE 对账 | 拿 ArchGate 的 `scope.size()`（JavaClasses 个数，嵌套类 / 匿名类各算一个）比 `len(fq)`（不同的「包名.类名」个数）：一个计划类的嵌套类能**顶替一个真缺失的计划类**，对账静默漏报 | 真 javac + ArchUnit 1.5（审查）；代码走查认可 | 第三轮对账的口径一直不对 |
| 5 | `sk.py:1363` 编译关卡分诊 | 「错误落在源码上」复用了对账的 `owned`（不含 `.js`）：allowJs / checkJs 项目里既有 `.js` 的类型错误全被归成「都不在源码文件上（多半 tsconfig 有错）」的 ERROR——诊断是错的（`rules.json` 的 ts 扩展名本来就含 `.js`），HEAD 上这种输出是过的 | 主会话（按输出形状） | 第四轮 U2 带进来的回归 |

## pre_existing（1 条）

| # | 位置 | 问题 |
|---|---|---|
| 6 | `ArchGate.java.tpl:123` | `!target.isInterface() && !target.isEnum()` 只问数组类型本身：依赖写成 `ConvertImpl[]` 时 `elementName()` 剥掉 `[]` 只用于名字比对，接口 / 枚举判定仍在数组类上做（永远 false）——以 Impl 结尾的接口数组照报 DIP-2。第四轮 T20 只测了标量字段 |

## nit（7 条）

| # | 位置 | 问题 |
|---|---|---|
| 7 | `sk.py:957` / `:1582` / `:1133` | 新增行过滤的行号空间不统一：`text.splitlines()` 也按 `\f`、`\v`、孤 `\r`、`\x85`、` /9` 断行，git hunk（和 `_line_of`）只数 `\n`——其后所有行号整体漂移，占位符检查被跳过、TODO 不进清单（主会话复现：`\f` 之后新增行 git=3、splitlines=4）。ESLint 自己的行计数（认 ` `）同理 |
| 8 | `sk.py:685` `_STATUS_LOOSE_RE` | 宽认形态把头部区任何 `Status …` / `状态 …` 的散文行都当状态行且第一个就定案：外部文档前言里一句 `Status of this specification: stable, see review record` 会把整份文档拦成 Draft（HEAD=Confirmed，新=Draft；主会话复现）。方向安全，但拦的是合法工作 |
| 9 | `tests/test_review_fixes4.py:159` + `sk.py:1269` + `references/tooling.md:64/65/67` | 断言以 `or True` 收尾永远为真；它本想锁住的文案还在：`compile_jobs` 的 note 仍写「（重新 init 时登记）」——正是第四轮 U17 从别处删掉的那类指引（`init` 遇到已有台账要求 `--reset`，作废已批准的计划）；`tooling.md` 三行同样建议 `init` 时给 `--compile-cmd` |
| 10 | `sk.py:1398` | 对账触发 SKIPPED 时 `failed` 仍为 False，说明开头拼上「通过」：「tsc --noEmit（fe） 通过；…；1 个计划文件不在 tsconfig 程序里」自相矛盾（主会话复现） |
| 11 | `SKILL.md:29` | 硬约束 1 说「加粗等不认识的样子一律按 Draft 拦」，代码其实认识加粗（`**状态**: Confirmed` 与 `状态: **Confirmed**` 都放行；主会话复现）。安全方向，但契约说过头 |
| 12 | `sk.py:496` `node_toolchain` | 读 `.pinned` 只兜 `OSError`：坏成非 UTF-8 字节时 `UnicodeDecodeError` 穿透，`init` / `tools` 裸崩（主会话复现） |
| 13 | `sk.py:1303` `_ts_errors` | pretty 形态的正则允许前导空白，会命中 pretty 输出**代码框里的源码行**（里面引用了错误形字符串），解析出文件名 `7   throw fmt('./cfg.ts` 的假错误，落进「源码上」分支（主会话复现）。tsc 任务已钉 `--pretty false`，只走自定义 `--compile-cmd` 的输出 |

## 观察

- 5 条 important 里 **3 条是第四轮回修带进来的回归**（#1 U4、#3 U5、#5 U2），另 2 条是前两轮修得不完整（#2、#4）。与第四轮报告的结论相同：重写函数时丢了 HEAD 上原有的行为（保守不变量、状态与清单同步）。
- 上轮已裁决为既定取舍的项（`.pinned` 让离线旧缓存失效、已提交文件整文件回退、只有删除的 modify 文件不查）本轮未再报。
- 没测的：Windows 上的 taskkill / 路径归一（仅代码走查）。
