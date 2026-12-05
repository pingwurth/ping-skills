# code-skeleton-generator 第四轮复审报告（max，2026-12-05）

- 怎么审的：第三轮 21 条回修之后再跑一轮 `/code-review max code-skeleton-generator`（36 分钟；审的是 `1e959fa` 之后的第三轮改动 + `test_review_fixes3.py`）。6 个 finder 角度 → 去重（20 候选）→ 逐条机械验证（钉死 tsc 5.9.3、真 ArchUnit 1.5.1；3 条候选被驳回剔除）→ 补漏扫描。
- 结果：23 条 = 8 important + 2 pre_existing + 13 nit。主会话抽查 8 条全部属实。
- **处置：2026-12-05 当日 23 条全部回修**，每条一个用例（`tests/test_review_fixes4.py`，先红后绿；多条并修：U1+U8+U13、U3+U4 同一套 added 口径、U7+U9+U15 同一处校验与合并）。全套 **151 条用例绿**；改完在芋道克隆上复核（真 mvn 3.9s、371 文件全量 ArchUnit 计数与前两轮一致、对账不误报）。

## 修法摘要

| 条 | 怎么修的 |
|---|---|
| U1/U8/U13 | include 核对只收「像源文件路径的行」（错误行 resolve 出怪串不算）、整路径集合比对、`normcase` 归一（Windows 分隔符）、只核 tsc 管的扩展名（`.js` 不核）；`listed` 为空（工具没给清单）不乱报 |
| U2 | 退出非零时按「错误落在哪」分类：落在源码文件上（哪怕计划外）= 程序是好的，既有不计；全落在非源码上（tsconfig.json 的 TS5xxx）= 配置坏，ERROR |
| U3 | 形态关卡的结构性检查（package、类型名、`.vue` 的 script）只在声明本身是这次新增时报；旧 `.vue` 缺 script 只有没有新增内容时才报 |
| U4 | 规矩关卡对 modify 文件只报新增行上的发现（行 0 的文件级发现不报）；`rules_gate` 接受 `{path, action}`，check 传台账的计划条目 |
| U5 | 状态行：列表行（`* - +`、数字点）与引文跳过；`Status` 英文键、无冒号加粗的宽认形态也认；值**精确等于** `Confirmed` 才放行（小写/大写/残渣一律 Draft）；H1 正则 `[ 	]` 不跨行 |
| U6/U14 | 架构关卡过滤 `src/test/`、`package-info`、`module-info`（不进范围也不进对账分母），note 点名；全滤光后「不涉及」 |
| U7/U9/U15 | 覆盖文件校验补全（props 要 dict、parent 要 str、MatchXpath 项必带 query+message、`rules` 值形状）；`java`/`ts` 子字典**按键深合并**（只写 props 不再挤掉 checkstyle 绑定） |
| U16 | 编译 SKIPPED 的提示指回关卡说明（不再一律「装构建工具」） |
| U17 | 所有 note 不再出现「init 时用 --compile-cmd」（照做要 --reset，毁批准的计划） |
| U18 | ANSI 剥除扩到全部 CSI 序列 |
| U19 | Windows 的 taskkill 包 OSError 兜底 + proc.kill() 回退 |
| U20 | tooling.md 排障表 ESLint 行补回第三格 |
| U21 | T1/T2 挂 `needs_node`（conftest 新增 marker） |
| U22 | 删死代码 `_STATUS_RE` |
| U23 | `_added_lines` docstring 对齐实际代码（一律 None → 整文件） |

## 回修中带出来又当场改掉的两处

- include 核对第一遍只收「一行路径」没过滤形状：fake tsc 的**错误行**被 resolve 成怪串混进清单，`listed` 非空 → 计划文件误判 absent。改成只收源码后缀的行。
- U2 第一遍用「absent 全军覆没」判配置坏——工具没给 listFiles 时（错误行不是路径）`listed` 空，判不了。改成按「错误落在源码上还是配置上」分类。

## 两个旧用例的口径更新

- `test_compile_gate_skips_when_no_type_checker`：note 文案换成「自定义编译命令」（init 字样删了）。
- `test_27`：SKIPPED 提示断言换成「编译关卡说明」。
- 基准：136 用例全绿。**这轮大部分 important 是第三轮回修带进来的回归**——收敛在变慢，第三轮那批修改面太大。

## important（8 条）

| # | 位置 | 问题 | 复现 | 来源 |
|---|---|---|---|---|
| 1 | `_ts_errors` / include 核对 | 计划文件在 tsconfig 外的核对用**裸子串**：`src/a.ts` 被 `--listFiles` 列出的 `src/a.tsx` 前缀命中，漏检照旧 PASS——正是 R3 要堵的洞 | 真机 | R3 的实现 |
| 2 | `compile_gate` | tsconfig 本身有错（`TS5023` 不在计划文件上）时 exit≠0、`elif errs:` 分支把它当「既有代码」不计 → **关卡 PASS，实际一个文件都没被检查** | 真机 | R3 只覆盖了 exit 0 |
| 3 | `shape_gate` | added-lines 过滤只套在逐行占位符/模板头环上；**结构性检查（package 对目录、类型名对文件名、`.vue` 要有 `<script>`）仍整文件跑**：旧文件没有 `<script>` 或 package 不对时，一行登记式修改 FAIL 且放行不了 | 真机 | R7 只改了一半 |
| 4 | `rules_gate` + skeleton-rules.md | **规矩关卡把 modify 文件整份送检**（grep 证实 `added` 只在形态与 TODO 两处用）：给 900 行旧路由文件加一行，SRP-5 整文件超限 → FAIL 放行不了；文档「历史内容不归这次修改管」说过头了 | 真机 | R7 漏改的另一半 |
| 5 | `_STATUS_LINE_RE` | 列表行 `* 状态: Confirmed` 的 `*` 被 `\**` 当加粗吃掉 → 认成状态行；`_design_status` 取第一个匹配 → 真 `状态: Draft` 被抢先，**草稿门禁反向绕过**（HEAD 上同一个输入返回 Draft） | 主会话复现 | R6 重写带进来的回归 |
| 6 | SCOPE 对账 | 计划含 `src/test/java` 文件时编译关卡 SKIPPED（说得对），架构关卡却把测试源算进 `fq` → SCOPE 少了 → **ERROR「检查顶层类型名 / --classes」，两条建议都治不了** | 真 ArchUnit | R4 对账没过滤测试源 |
| 7 | `load_rules` 校验 | 新校验放过的形状照样裸崩：MatchXpath 项没有 query → 渲染时 KeyError「修脚本」；props 是 str → TypeError；parent 是 dict → 模块静默挂错父级；规矩级 `java.props` 根本没验 | 真机 | R16 校验不完整 |
| 8 | include 核对（Windows） | tsc 的 `--listFiles` 输出正斜杠路径（ts 5.9.3 源码证实），`Path.resolve()` 给反斜杠 → **Windows 上每个计划文件都报「不在 tsconfig 程序里」**，新验证整体失效 | 未复现（无 Windows） | R3 没归一化分隔符 |

## pre_existing（2 条）

| # | 位置 | 问题 |
|---|---|---|
| 9 | `load_rules` 浅合并 | 覆盖给了 `java`（或 `ts`）子字典会**整个替换**默认子字典：只写 `props` 就丢了 `checkstyle` 绑定，规矩静默不再执行而关卡 PASS；`skeleton_severity` 丢了 warn 变硬错。第三轮的新校验和文档加大了暴露面 |
| 10 | `_design_status` 的 H1 正则 | `\s+` 能跨行：首行恰好是个光杆 `#` 时把下一行的 `状态: Draft` 吞进伪 H1 → 未标注放行（HEAD 同样） |

## nit（13 条）

| # | 位置 | 问题 |
|---|---|---|
| 11 | `_design_status` | `**状态** Draft`（无冒号）、`Status: Draft`（英文）、表格行都认不出 → 未标注；与 SKILL.md 新文案「不认识的样子一律按 Draft 拦」矛盾（主会话复现） |
| 12 | `_design_status` | `状态: confirmed` 小写被接受为 Confirmed，与文档「小写按 Draft」矛盾——要么收紧要么改文档（主会话复现） |
| 13 | include 核对 | `mine` 用了 `exts.ts` 全集（含 `.js`）：allowJs:false 时 tsc 从不列 `.js` → 计划碰一个 `.js` 就 SKIPPED，诊断还是错的 |
| 14 | SCOPE 对账 | `package-info.java`（无注解时无 class）、`module-info.java`（ArchUnit 跳过）会让对账每轮 ERROR，两条建议都治不了 |
| 15 | `load_rules` | 顶层 `rules` 值是列表/字符串 → AttributeError 裸崩（主会话复现） |
| 16 | `_blocked_hint` | 编译关卡的 SKIPPED 提示一律「装上构建工具」：include 外、测试源、缺 vue-tsc 这三种 SKIPPED 不是缺工具，提示误导 |
| 17 | `compile_jobs` 的 note | 新 note 又写了「init 时用 --compile-cmd」——正是 R14 从 hint 里删掉的那句（照做要 --reset，毁批准的计划） |
| 18 | `_ts_errors` | ANSI 剥除只剥 SGR（`…m`），`\x1b[2K` 这类 CSI 留着粘在路径上 → 计划文件的错误被归成「既有代码」 |
| 19 | `_kill_tree` | Windows 分支的 taskkill 没有 OSError 兜底（POSIX 分支有）：taskkill 不在时超时结果丢失、exit 2「修脚本」 |
| 20 | tooling.md | 排障表是三列，重写的 ESLint 行只剩两格（「怎么办」单元格丢了），渲染错位（主会话复现） |
| 21 | `test_review_fixes3.py` | T1 / T2 后半依赖 PATH 上有 node，没有 skip 守卫：无 node 的机器上硬失败，违背「缺工具就 skip 不假过」的约定 |
| 22 | `_STATUS_RE` | 成了死代码（重写后没人用），留着 invites 改错地方 |
| 23 | `_added_lines` | docstring 说「看文件是否从未进过 git」，代码根本没查（一律 None → 整文件）——文档与代码不符 |

## 被驳回剔除的 3 条（记录在案）

- 源码读不了的 SCOPE 触发：形态关卡先 FAIL「文件不存在」，轮不到架构。
- `.pinned` 让离线旧缓存失效：是 R15 的既定设计，在线修复 + 文档都写了。
- `_added_lines` 对已提交文件整文件回退：是记录在案的保守设计，只剩 docstring 过期这一条 nit（#23）。

## 主会话抽查记录（8/8 属实）

`* 状态: Confirmed` 抢先 → Confirmed ✔；`**状态** Draft` → 未标注 ✔；`状态: confirmed` → Confirmed ✔；光杆 `#` 吞状态行 → 未标注 ✔；`rules_gate` 不用 `_added_lines` ✔；`rules` 值是列表 → AttributeError ✔；只覆盖 `props` 丢 checkstyle 绑定（渲染里没有 MethodLength）✔；`/repo/src/a.tsx` 子串命中 `/repo/src/a.ts` ✔；tooling.md 61 行两格 ✔。
