# code-skeleton-generator 第二轮复审报告（max，2026-12-04）

- 怎么审的：第一轮 35 条全部回修之后再跑一轮 `/code-review max code-skeleton-generator`，39 分钟。
- 结果：29 条 = 7 important + 22 nit（gap sweep 补了 4 条）。其中几条是第一轮回修带进来的回归，见表里的「来源」列。
- **处置：当日 29 条全部回修**，每条一个用例（`tests/test_review_fixes2.py`，先红后绿；R20 与 R21、R23 与 R24 各并成一条）。全套 115 条用例绿；改完在芋道克隆上复核过真 mvn 编译、ArchUnit、包间无环。
- 跟审查建议不一样的地方见文末。

## important（7 条，全部回修）

| # | 位置 | 问题 | 怎么修的 | 来源 | 用例 |
|---|---|---|---|---|---|
| R1 | `local-rules.mjs` | TS 侧骨架形态规则把类的构造函数也当成方法，要一条 TODO；Java 侧和文档都写构造函数不算 | 构造函数、类属性上的箭头函数跳过（对象字面量里的函数照算） | 第一轮把 TS 侧改成 `Program:exit` 统一算时带进来的 | `test_R01` |
| R2 | `sk.py` 正则 | 编译错误的正则跨不过路径里的空格，带空格的仓库路径下真编译错被当成环境问题 | 文件名那段允许空格 | 初版就有 | `test_R02` |
| R3 | `cmd_plan` | `plan --approve --batch` 同时给时批准了旧计划、批次文件根本不读，退出码 0 | 两个参数互斥 | 初版就有 | `test_R03` |
| R4 | `run_eslint` | stderr 上有任何一行（Node 弃用告警）就让 JSON 解析失败，真违规被降成 ERROR | 只解析第一个完整的 JSON 值 | 初版就有 | `test_R04` |
| R5 | `compile_jobs` | 不在构建模块里的 Java 文件被静默丢掉，别的任务过了就 PASS | 逐个点名，编译关卡 SKIPPED | 第一轮只给 TS 补了，Java 漏了 | `test_R05` |
| R6 | `arch_gate` | 包名是包含关系时（`com.x` 与 `com.x.controller`）ArchUnit 的 `slices` 切不出基包里的类，环漏检 | 不用 `slices`：在计划类所在的包上自己建图找环 | 第一轮把切片模式改成「公共前缀」带进来的 | `test_R06` |
| R7 | `compile_gate` / `cmd_check` | 一个任务环境出错、另一个任务在计划文件上报编译错，整体落成 ERROR 后能被放行，击穿「FAIL 放行不了」 | 只要有硬发现就是 FAIL；带硬发现的关卡不放行 | 第一轮改成「按最坏状态汇总」带进来的 | `test_R07` |

## nit（22 条，全部回修）

| # | 位置 | 问题 | 怎么修的 | 用例 |
|---|---|---|---|---|
| R8 | `SKILL.md` | 架构关卡的说明写了「标准输出」，但那是实现期规矩，check 不查 | 改成注明只在 `rules --profile impl` 时查 | `test_R08` |
| R9 | `tooling.md` | 写「两个 jar」，实际三个 | 改 | `test_R09` |
| R10 | `ArchGate.java.tpl` | 自身代理豁免按简单名比，不同包的同名 Impl 被放过 | 按全限定名比 | `test_R10` |
| R11 | `rules.json` SKEL-1 | Java 侧把嵌套 lambda 里的 TODO 算给外层方法，TS 侧只归最内层 | Java 侧扣掉 lambda 与嵌套类里的 | `test_R11` |
| R12 | `sk.py` `_TOP_TYPE_RE` | 注解参数带嵌套括号时文件名检查被跳过 | 允许一层嵌套 | `test_R12` |
| R13 | `tooling.md` | 缓存目录认 `XDG_CACHE_HOME`，文档没写 | 补进环境变量表和离线拷贝说明 | `test_R13` |
| R14 | `ledger_lock` | 接管陈旧锁时无条件删文件，会删掉别人刚建好的活锁 | 换成系统级咨询锁（`flock` / `msvcrt.locking`），锁跟进程走，没有陈旧锁 | `test_R14` |
| R15 | `load_rules` | 覆盖文件里拼错的键被静默合并，阈值没变也不报错 | 键名白名单，拼错就报错 | `test_R15` |
| R16 | `detect_stacks` | `wiki.json` 的 `stacks` 是字符串时被拆成单字符 | 只认列表 | `test_R16` |
| R17 | `cmd_init` | `--rules` 存在性检查是死代码，报错还遮住「已有台账」的提示 | 调整检查顺序 | `test_R17` |
| R18 | `cmd_init` | 状态行全文取第一条，引文里的状态行会抢先 | 以 H1 下第一个非空行为准，头部区出现过 Draft 就按 Draft | `test_R18` |
| R19 | `resolve_template` | 角色名带通配符时静默解析到别的模板 | 拒绝通配符；解析改成精确比对 | `test_R19` |
| R20 | `run_checkstyle` | 重跑覆盖同一份日志，`PARSE` 指向的证据没了 | 每一遍各写各的日志 | `test_R20_R21` |
| R21 | `run_checkstyle` | 坏文件按裸子串识别，路径是别的计划文件后缀时误标 | 路径按边界匹配 | `test_R20_R21` |
| R22 | `cmd_rules` | 送检路径重复时误报「配置没生效」 | 去重 | `test_R22` |
| R23 | `compile_jobs` | `.kt` 文件在编译关卡里不提 | 点名说明，SKIPPED | `test_R23_R24` |
| R24 | `compile_jobs` | Maven 没跳过 enforcer，validate 阶段的失败被归成环境问题 | 加 `-Denforcer.skip=true` | `test_R23_R24` |
| R25 | `arch_gate` | 两个计划文件声明同一个类时，后写的把先写的挤出范围 | 当成计划错误，FAIL | `test_R25` |
| R26 | `collect_todos` | 改既有文件时把历史遗留的 TODO 也算进清单 | 只数 git diff 新增行上的 | `test_R26` |
| R27 | `collect_todos` | 只认行首 TODO，写在语句后面的漏了，清单少条目 | 行内也认 | `test_R27` |
| R28 | `cmd_check` | 先记 done 再写清单，清单写失败后台账已 done | 先写清单再记 done，写失败这一轮不算 | `test_R28` |
| R29 | `main` | `--repo` 拼错时 `rules` 也在别人目录里建 `.agent/` | 没有台账的 `rules` 也是只读探测 | `test_R29` |

## 跟审查建议不一样的三处

- **R6**：审查建议「逐段回退前缀，空了用 `(**)`」。那样只解决「基包的类不进切片」，而 `(**)` 把所有类都切成同一个顶层包，照样查不出环。改成在计划类所在的包上自己建图：基包和子包是两个节点，谁也不漏。
- **R10**：审查说数组形态 `XxxImpl[]` 也漏。实测 ArchUnit 对数组字段报的是「依赖了元素类型」，本来认得出，没漏；真正漏的是不同包的同名 Impl 被当成自身代理。
- **R14**：审查建议「把陈旧锁改名走再校验内容，或拿到锁后复读 pid」。换成系统锁更干净：进程一退出内核就放锁，陈旧锁和接管的竞争都不存在了。

## 回修中自己带进来又修掉的一处回归

包间无环第一遍改成「类与类之间的环」，漏了包级别的环（甲包的 A 类依赖乙包、乙包的 B 类依赖甲包，A 与 B 之间并没有环）。第一轮的旧用例当场拦下，改成按包建图后才过。

## 真仓库复核（芋道克隆）

- 真 `mvn compile -pl …/yudao-module-system-server -am`（带 enforcer skip）：13.5 秒通过。
- ArchUnit 在真 Spring 字节码上，跨 4 个包的 6 个类：PASS，没有误报环。
- 把 system 模块 371 个存量类全放进计划：2.7 秒，报出 28 条存量包环（`service.auth` 与 `service.oauth2` 互相依赖这类）、DIP-1 54 条、DIP-2 41 条——都是存量代码的事，小计划碰不到。
