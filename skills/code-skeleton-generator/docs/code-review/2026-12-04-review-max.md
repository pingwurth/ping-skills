# code-skeleton-generator 审查报告（max，2026-12-04）

- 怎么审的：`/code-review max code-skeleton-generator`，41 分钟；5 个 finder 角度 + 逐行通读 → 去重 → 机械验证（真 CLI、钉死版本的工具链）→ gap sweep。
- 结果：35 条 = 14 important + 21 nit。审查对象是全新的未跟踪目录，全部属于本次引入。
- **处置：2026-12-04 当日 35 条全部回修**，每条一个用例（`tests/test_review_fixes.py`，先红后绿；#10 并进 #9、#22 并进 #5、#26/#28 并进 #8、#32 并进 #30）。全套 88 条用例绿；改完在芋道克隆上复核过 Maven 任务选法、ArchUnit 圈范围、子目录前端的 DIP-1。
- 跟审查建议不一样的地方（4 处）见文末。

## important（14 条，全部回修）

| # | 位置 | 问题 | 怎么修的 | 用例 |
|---|---|---|---|---|
| 1 | `compile_jobs` | TS/Vue 文件上面没有 `package.json` 时既不编译也不出说明 | 没被任何 package 根覆盖的文件记进说明；说明非空时编译关卡不算过（SKIPPED），任务都过了也一样 | `test_01` |
| 2 | `render_eslint` | DIP-1 的目录只认仓库根下的 `src/views/**`，前端在子目录时静默不查 | 按送检文件所在的 package 根各展开一份目录匹配 | `test_02` |
| 3 | `arch_gate` | 包名没有公共前缀时 SRP-8 被静默关掉，说明还写错 | 没有公共段就按顶层包切片（`(**)`），环照样查；说明改对 | `test_03` |
| 4 | `run_checkstyle` | 一个语法坏的文件让整批中止，其余发现全丢、报成环境问题 | 识别中止，坏文件单列一条 `PARSE`（FAIL），其余文件重跑 | `test_04` |
| 5 | `_run` | `--compile-cmd` 没走 shell，带参数的命令一律 127 | 字符串命令经 shell | `test_05_and_22` |
| 6 | `compile_jobs` | Maven 永远在仓库根 `-pl … -am`，根 pom 没聚合这个模块时编不了 | 顺着根 pom 的 `<modules>` 走聚合树：在树里的从根 `-pl -am`，不在的到模块目录里 `compile` | `test_06` |
| 7 | `compile_jobs` | Gradle 不认仓库根的 `gradlew` | 模块里没有就用根的（任务名带模块路径），再没有才找 PATH 上的 gradle | `test_07` |
| 8 | `install_tools` | 全新机器上缓存目录还没建就让 mvn 进去跑 | 先建目录 | `test_08_26_28` |
| 9 | `local-rules.mjs` | 函数套函数时内层的 TODO 被算进外层 | 一条 TODO 只归最内层的函数（`Program:exit` 时统一算） | `test_09_10` |
| 10 | `local-rules.mjs` | TS 侧把块注释里的 TODO 也算上，与 Java 不一致 | 只认行注释 | `test_09_10` |
| 11 | `shape_gate` | 包级私有的类里嵌着 `public` 类时误报 | 只看文件第一个（顶格的）类型，而且只管 public 的 | `test_11` |
| 12 | `cmd_init` | 状态行只在前 10 行找，后面的 Draft 被放行 | 全文找 | `test_12` |
| 13 | `find_jar` | `~/…` 的 jar 候选被拼在技能目录后面，永远找不到 | 先展开再拼，绝对路径不再拼 | `test_13` |
| 14 | `install.sh` | 技能白名单没登记（命令行点名能装，交互菜单不列） | 加一行 | `test_14` |

## nit（21 条，全部回修）

| # | 位置 | 问题 | 怎么修的 | 用例 |
|---|---|---|---|---|
| 15 | `cmd_check` | 到轮次上限时先返回，刚传的 `--waive` / `--classes` 被丢掉 | 放行、目录先落盘，再判轮次 | `test_15` |
| 16 | `cmd_check` | 放行记录永不清除，之后的 FAIL 也被旧理由转成 WAIVED | 放行只管 SKIPPED / ERROR，FAIL 放行不了；关卡自己过了放行记录自动作废 | `test_16a` / `test_16b` |
| 17 | `cmd_check` | 读设计文档指纹没有 try，文档挪走后每次 exit 2 | 读不到只提醒，关卡照常跑 | `test_17` |
| 18 | `cmd_plan` | 不带参数掉进兜底异常 | 用法错误，exit 2 并说明要 `--batch` 或 `--approve` | `test_18` |
| 19 | `detect_stacks` | `dependencies` 是 null / 列表时崩掉 init | 认不出就跳过 | `test_19` |
| 20 | `_print_summary` | 改动一旦 `git add` 就不报删除行数 | 相对 HEAD 比，HEAD 不存在时退回只比工作区 | `test_20` |
| 21 | `cmd_rules` | 实现期复查不读台账里的项目覆盖 | 不传 `--rules` 时沿用台账登记的 | `test_21` |
| 22 | `compile_gate` | 自定义编译命令的输出不解析 | Maven / javac / tsc 三种格式都收，落到文件上是 FAIL | `test_05_and_22` |
| 23 | `cmd_check` | `check --classes` 一旦写进台账就清不掉 | `--classes ""` 清除 | `test_23` |
| 24 | `compile_gate` | 多任务时后面的 FAIL 盖掉前面的 ERROR | 按最坏状态汇总 | `test_24` |
| 25 | `arch_gate` | 计划文件按裸文件名对应类，同名类混成一个 | 按「包名.类名」圈范围；自写规则在说明末尾带来源类 | `test_25` |
| 26 | `install_tools` | 失败提示写错环境变量名 | 写 `SK_*_JAR` | `test_08_26_28` |
| 27 | `_blocked_hint` | 任何 SKIPPED 都让人 `tools --install` | 编译关卡另说：装构建工具或用 `--compile-cmd` | `test_27` |
| 28 | `install_tools` | 找 mvn 只看 PATH | 仓库的 `mvnw` 优先 | `test_08_26_28` |
| 29 | `rules.json` SKEL-2 | 多数了一条，Java 侧比 TS 侧严 | 排掉 `SEMI`（见文末） | `test_29` |
| 30 | `rules.json` SRP-5 | Java 数物理行、TS 跳过空行和注释 | 两栈都数物理行 | `test_30_and_32` |
| 31 | `main` | `--repo` 拼错时 plan / check 照样建出 `.agent/` | 没有台账的 plan / check 也是只读探测 | `test_31` |
| 32 | `run_eslint` | 唯一不落日志的封装 | 输出写 `gen/eslint.log` | `test_30_and_32` |
| 33 | `_run` | 超时只杀直接子进程，脚本起的孩子留下来 | 进程放进独立进程组，超时整组杀 | `test_33` |
| 34 | 台账 | 读写没有锁，并发时后写的盖掉先写的 | `state.json.lock`（进程号），持锁进程没了自动接管 | `test_34` |
| 35 | `cmd_rules` | 非 PASS 的提示不分情况 | FAIL / SKIPPED / ERROR 各说各的 | `test_35` |
| 36 | `references/tooling.md` | npm 的说法与实际不符 | 改成实际做法 | `test_36` |

## 跟审查建议不一样的四处

- **#29**：审查说多数了 `LCURLY`。实测 Checkstyle 的 AST 里 `LCURLY` 不是方法体的直接子节点，真正多数的是**分号**（每条语句「语句 + `SEMI`」各算一个，注释挂在语句上）。排掉的是 `SEMI`；用例按「TODO + 两条语句不提醒、三条才提醒」写。
- **#14**：审查说「装不了」。实际命令行点名能装，只是交互菜单走白名单不列它。加了一行，两种装法都通。
- **#16 的落点**：审查只要求「关卡过了就清掉放行」。多加了一条——放行只管 SKIPPED / ERROR，FAIL 放行不了。配套把「编译错全在本次文件之外」从 FAIL 改成 ERROR：那不是骨架的错，但骨架也没被证明可编译，该走放行而不是修骨架。
- **#4 的归类**：坏文件报成 `PARSE` 并计入 FAIL，不是 ERROR——语法错误要修骨架。

## 回修带来的口径变化（文档已同步）

- 自定义 `--compile-cmd` 走 shell，输出按 Maven / javac / tsc 格式解析；不是这三种格式的只会得到 PASS 或 ERROR。
- 放行语义见上；`check --classes ""` 清除自定义目录；`sk.py rules` 不传 `--rules` 时沿用台账登记的覆盖。
- `init` / `plan` / `check` 改台账时上锁。
- SRP-5 两栈都数物理行；SKEL-1 两栈都只认行注释，TS 侧函数套函数时各算各的。
- DIP-1 在子目录前端上生效后，芋道存量页面 40 个里 17 个撞「视图不得 import 视图」：这是芋道自己的惯例，`coding-rules.md` 里记了覆盖办法。
