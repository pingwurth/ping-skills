# code-skeleton-generator 第五轮复审报告（max，2026-12-05）

- 怎么审的：第四轮 23 条回修之后再跑一轮 `/code-review max code-skeleton-generator`（28 分钟；审的是工作区未提交改动：第三、四轮回修 + `test_review_fixes3.py` / `test_review_fixes4.py`）。6 个 finder 角度（2 个被限流，由审查主线程补做并逐条真机验证）→ 逐条验证 → 补漏扫描。
- 结果：13 条 = 5 important + 1 pre_existing + 7 nit。
- 主会话复核：**13 条全部属实**——11 条本地复现（纯 Python 的直接调函数；编译关卡三条按 tsc 输出形状喂数），2 条（#4 SCOPE 计数、#6 数组接口）代码走查认可、未重跑 javac + ArchUnit。审查时全套 151 条用例绿。
- **处置：待定（用户尚未决定回修范围）。**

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
