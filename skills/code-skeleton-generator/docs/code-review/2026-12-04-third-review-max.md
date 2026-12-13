# code-skeleton-generator 第三轮复审报告（max，2026-12-04）

- 怎么审的：第二轮 29 条回修之后再跑一轮 `/code-review max code-skeleton-generator`（中途会话断过一次，代理续跑完成）。6 个 finder 角度 → 去重 → 逐条机械验证（真 CLI + 钉死版本工具链，15 条复现）→ 补漏扫描。
- 结果：21 条 = 9 important + 12 nit。主会话抽查 6 条全部属实。
- **处置：当日 21 条全部回修**，每条一个用例（`tests/test_review_fixes3.py`，先红后绿；R7 与 R8 并成 `_added_lines` 一处修）。全套 **136 条用例绿**；改完在芋道克隆上复核过真 mvn、ArchUnit 全量、`.pinned`。

## important（9 条，全部回修）

| # | 位置 | 问题 | 怎么修的 | 用例 |
|---|---|---|---|---|
| 1 | `_TS_ERR_RE` | tsconfig 设 `pretty: true` 时 tsc 输出格式不匹配，真类型错落进可放行的 ERROR | tsc 任务带 `--pretty false`；解析先剥 ANSI、两种形状都认 | `test_T1` |
| 2 | `compile_jobs` | 没有 vue-tsc 时回退纯 tsc，`.vue` 从未被查却 PASS | 该根有 `.vue` 而无 vue-tsc → 不建任务、点名（SKIPPED） | `test_T2` |
| 3 | `compile_jobs` | 计划文件在 tsconfig include 之外时 tsc 不看它，exit 0 照样算已验证 | 任务带 `--listFiles`，成功后核对计划文件真在输出里 | `test_T3` |
| 4 | `arch_gate` | 不核对每个计划类真进了范围，缺的静默缩小检查 | SCOPE 与计划条数对账，**只拦「少了」**——嵌套类的顶层名跟外层同一个，本来就一起进、多了不算错 | `test_T4` |
| 5 | `cmd_plan` | 重新登记计划不清 waived/classes，旧放行自动套新计划 | 一并清 | `test_T5` |
| 6 | `_design_status` | 状态行写成小写、中文「草稿」、加粗时绕过草稿门禁 | 头部区第一个状态行说了算；值不认识一律按 Draft | `test_T6` |
| 7 | `shape_gate` | 对 modify 文件整文件扫，历史「自动生成，勿手改」头卡死交付 | 只查 git diff 新增行（与 R26 的 TODO 收集同一套 `_added_lines`） | `test_T7` |
| 8 | `collect_todos` | git 空输出（untracked / 已提交 / 非 git 仓库）时 modify 文件的 TODO 静默清零 | diff 给不出 → 回退整文件 | `test_T8` |
| 9 | `_kill_tree` | Windows 上超时只杀直接子进程，孙进程握管道 → `communicate()` 永久挂起 | Windows 用 `taskkill /T /F`；communicate 加 30 秒兜底 | `test_T9`（Linux 看护） |

## nit（12 条，全部回修）

| # | 位置 | 问题 | 怎么修的 | 用例 |
|---|---|---|---|---|
| 10 | `compile_jobs` | 测试源（`src/test/`）计划文件不被编译却按已验证计 | 点名进 notes（SKIPPED） | `test_T10` |
| 11 | `compile_gate` | 纯登记式计划编译 SKIPPED，只能靠误导性放行收工 | 没有要编译的文件 = 「不涉及」（PASS） | `test_T11` |
| 12 | `cmd_check` | `--waive` 给不可放行 / 不需要放行的关卡也记账，status 显示假「已放行」 | 只给真转成 WAIVED 的关卡记账 | `test_T12` |
| 13 | `arch_gate` | ArchGate 的单行 `ERROR\t` 协议从没被解析（死代码），原因埋进尾巴 | 先认 ERROR 行再判 SUMMARY | `test_T13` |
| 14 | `_blocked_hint` | SKIPPED 指引让人中途 `init --reset`，照做即毁掉已批准计划 | 提示改成装工具 / `--waive` | `test_T14` |
| 15 | `node_toolchain` | ESLint 工具链只查文件存在，钉子升级后旧缓存永不刷新 | 工具链目录写 `.pinned`（manifest sha256），不匹配不算装 | `test_T15` |
| 16 | `load_rules` | checkstyle 项缺 name 时裸 KeyError，被告知「修脚本」 | 形状校验，配置错误按配置报 | `test_T16` |
| 17 | `load_rules` | 顶层拼错节（`{"TS": …}`）静默忽略 | 顶层未知节报错 | `test_T17` |
| 18 | `OVERRIDE_KEYS` | `metric` / `source` 可覆盖但运行时没人读 | 从白名单删掉 | `test_T18` |
| 19 | `local-rules.mjs` | `stub-only` 对象形态 `{max: 0}` 被 falsy 吞回 2 | `first?.max ?? 2` | `test_T19` |
| 20 | `ArchGate.java.tpl` | 以 Impl 结尾的接口 / 枚举被当具体实现类误报 | `isInterface() / isEnum()` 跳过 | `test_T20` |
| 21 | `test_contract.py` | 阈值只对硬编码字典锁，markdown 数字列可静默漂移 | 解析 coding-rules.md 的阈值列（`≤ N / < N / 不超过 N` 语境）与 rules.json 对账 | `test_T21` |

## 回修中自己带进来又当场改掉的一处

SCOPE 对账第一遍写成「不等于就报错」——嵌套类的顶层名跟外层同一个，芋道全量计划下进范围的类（410）**多于**计划文件数（371），对账会误报 ERROR。改成只拦「少了」，并在用例里加了嵌套类的对照（真仓库复核也验证了：410 > 371 不拦，违规计数与第二轮一致）。

## 回修带出来的两处旧用例口径更新

- `test_16a`（第一轮 R16）：放行记录不再对 FAIL 关卡记账——断言从「记录了但不生效」改为「不记账」。
- `test_27`（第一轮 R27）：SKIPPED 提示不再含 `--compile-cmd`（跟着 R14 从 hint 里删了），断言改为「装构建工具」。

## 真仓库复核（芋道克隆）

- 真 `mvn compile -pl …/yudao-module-system-server -am`：5.1 秒 PASS。
- ArchUnit 小计划（6 文件，含一个带嵌套类的 VO）：PASS，SCOPE 7 ≥ 6 不拦。
- 全量 371 文件：2.6 秒，SCOPE 410（嵌套类跟进）不拦；存量违规 SRP-8 28、DIP-1 54、DIP-2 41、BASE-5 1——与第二轮一致，Impl 接口豁免没漏报也没误报（存量里没有以 Impl 结尾的接口）。
- ESLint 工具链 `.pinned` 写上后 `node_toolchain` OK（先装后钉的顺序 bug 在自举时抓到并修掉）。
