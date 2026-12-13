# 工具：自举、零侵入与排障

## 用了哪些工具

| 工具 | 版本（钉死） | 许可 | 查什么 | 从哪来 |
|---|---|---|---|---|
| Checkstyle | 13.7.0（`-all` jar） | LGPL-2.1+ | Java 源码级规矩：体量、嵌套、命名、import 卫生、Javadoc、骨架形态 | 先复用 `sensitive-log-review` 技能自带的那份 jar；没有再取到技能缓存 |
| ArchUnit | 1.5.1（唯一依赖 slf4j-api 2.0.19） | Apache-2.0 | Java 字节码级规矩：分层方向、面向接口、包间无环、标准输出、字段注入 | 技能缓存；宿主 `~/.m2` 里已有同版本就直接用 |
| ESLint | 10.16.0（+ typescript-eslint 8.74.0、vue-eslint-parser 10.5.1、typescript 5.9.3） | MIT | TS / Vue 的规矩 | 技能自管的工具链目录 |
| 宿主的构建 | 不限 | — | 编译关卡：`mvn compile`、`gradle compileJava`、`vue-tsc --noEmit` / `tsc --noEmit`，或 `--compile-cmd` | 宿主仓库自己 |

版本、坐标与 sha256 都在 `rules/rules.json` 的 `tools` 里。

## 零侵入是怎么做到的

- **不改宿主的构建文件**：`pom.xml`、`package.json`、eslint 配置一律不碰，也不往宿主仓库写测试。
- **只查计划内的文件与类**：Checkstyle / ESLint 只送检计划里的文件；ArchUnit 只把计划里的类划进检查范围（按「包名.类名」对，不同包里的同名类混不到一起）。存量代码不进范围，所以不需要给老代码做基线。
- **规则配置是渲染出来的**：`sk.py` 按 `rules/rules.json`（加上项目覆盖）渲染 Checkstyle 配置、ESLint flat config 与 `ArchGate.java`，放在 `<WORKSPACE>/docs/agentspace/code-skeleton-generator/gen/` 和工具链目录里，不落进宿主的源码树。
- **ArchUnit 用的是 Plain Java 用法**：`java -cp archunit.jar:slf4j-api.jar ArchGate.java <编译产物目录> …`，JDK 的源码启动器直接跑，不产出 class 文件。
- **ESLint 的配置写在工具链目录**（插件从同目录的 `node_modules` 解析），cwd 用宿主根目录，文件给绝对路径；行内 `eslint-disable` 关掉，宿主自己的 eslint 配置不读。DIP-1 的目录匹配按送检文件所在的 package 根展开，前端代码在子目录（`yudao-ui/xxx/src/...`）里也查得到。

## 自举

```bash
sk.py tools              # 自检：每样工具在不在、在哪
sk.py tools --install    # 把缺的装到 ~/.cache/code-skeleton-generator/
```

- `tools --install` 装得了的是三个 jar（Checkstyle、ArchUnit、slf4j-api）和 ESLint 工具链；java、mvn、node 要自己装，自检时会分开说。
- jar 用 `mvn dependency:copy` 取——先用仓库的 `mvnw`，再用 PATH 上的 mvn；走宿主 `settings.xml` 里的私服与镜像，内网有私服就能取；取回来校验 sha256。
- ESLint 工具链：把 `rules/ts/package.json` 拷进工具链目录，在那里跑 `npm install --omit=dev --no-audit --no-fund`，并把 manifest 的 sha256 写进 `.pinned`——钉子升级后旧缓存不再算「已装」，`tools --install` 会重装。
- 装不上的逐项说明，退出码 1；对应关卡会 SKIPPED。

目录位置默认 `~/.cache/code-skeleton-generator/`；设了 `XDG_CACHE_HOME` 就在 `$XDG_CACHE_HOME/code-skeleton-generator/`；`SK_HOME` 优先于两者。

## 环境变量

| 变量 | 作用 |
|---|---|
| `SK_HOME` | 技能缓存目录（jar 与 ESLint 工具链）；不设时看 `XDG_CACHE_HOME`，再不行才是 `~/.cache/code-skeleton-generator` |
| `SK_OUTPUT_DIR` | 覆盖默认执行产物目录（不传 `-o` 时优先于 `<当前工作空间>/docs/agentspace/code-skeleton-generator`） |
| `XDG_CACHE_HOME` | Linux 桌面常见：设了它，缓存就在 `$XDG_CACHE_HOME/code-skeleton-generator/`（`sk.py tools` 的表里会写出实际位置） |
| `SK_CHECKSTYLE_JAR` / `SK_ARCHUNIT_JAR` / `SK_SLF4J_JAR` | 直接指定现成的 jar（内网机器可以从别处拷） |
| `MAVEN_REPO_LOCAL` | 本地 Maven 仓库位置（默认 `~/.m2/repository`），ArchUnit 会先看这里 |

## 内网 / 离线

| 情况 | 怎么办 |
|---|---|
| 私服能访问 | `sk.py tools --install` 照常工作 |
| 完全离线 | 在有网的机器上跑一次 `sk.py tools --install`，把整个缓存目录拷到目标机器的同一个位置（两台机器都设了 `XDG_CACHE_HOME` 的话是 `$XDG_CACHE_HOME/code-skeleton-generator/`，否则是 `~/.cache/code-skeleton-generator/`；拿不准就看 `sk.py tools` 表里写的位置）；或用三个 `SK_*_JAR` 环境变量指向现成的 jar |
| ESLint 工具链装不上 | 同上拷目录（含 `node_modules`）；TS / Vue 的规矩关卡否则会 SKIPPED |

SKIPPED 不算过：`check` 会以退出码 1 停下，补上工具，或由用户明确同意后 `check --waive <关卡> --because "<原话>"` 放行（放行记录进台账）。放行只管「没法查」的 SKIPPED 与 ERROR；FAIL 是真查出了问题，放行不了。关卡以后自己过了，之前的放行记录自动作废。

## 排障

| 现象 | 多半是 | 怎么办 |
|---|---|---|
| 规矩 SKIPPED：没找到 Checkstyle jar 或 java | 敏感日志审查技能没装、缓存也没取 | `sk.py tools --install` |
| 规矩 SKIPPED：JDK 太旧 | Checkstyle 13.7.0 的字节码要 JDK 21 | 换 JDK 21，或设 `SK_CHECKSTYLE_JAR` 指向旧版 Checkstyle 并同步改 `rules.json` 里的版本与 sha256 |
| 规矩 SKIPPED：没找到 ESLint 工具链 | node 没装，或缓存与当前 `rules/ts/package.json` 的钉子不一致 | `sk.py tools --install`（需要 node 与 npm；钉子不一致时会重装） |
| 规矩 FAIL：某个文件报 PARSE，Checkstyle 解析不了 | 这个 Java 文件有语法错误 | 修它；其余文件的发现照常列在同一个清单里 |
| 规矩 ERROR：有文件没被 ESLint 检查 | 配置没生效 | 看 `gen/eslint.log` 与工具链目录里的 `eslint.config.*.mjs` |
| 编译 SKIPPED：没找到 mvn / mvnw | 没装 Maven | 装上，或 `sk.py check --compile-cmd "<命令>"` 指定编译命令（记进台账；`tools --install` 装不了 mvn） |
| 编译 SKIPPED：没找到 vue-tsc / tsc | Vue 2 项目没有类型检查器 | `.vue` 只过了语法解析；要真编译就 `sk.py check --compile-cmd "npm run build"` |
| 编译 SKIPPED：TS / Vue 文件上面没有 package.json | 计划里的文件不属于任何一个前端包 | 挪到包里，或 `sk.py check --compile-cmd "<命令>"` 指定编译命令 |
| 编译 SKIPPED：有 .vue 但没有 vue-tsc | 纯 tsc 不解析 `.vue`，装了它任务也会过——技能不建这种任务 | 装 vue-tsc，或 `sk.py check --compile-cmd "<命令>"` 指定前端构建 |
| 编译 SKIPPED：计划文件不在 tsconfig 程序里 | include / exclude 之外的文件 tsc 根本不看；`.js` / `.jsx` 要开了 allowJs / checkJs 才进程序（任务带 `--listFiles` 核对，一并点名） | 把文件挪进 include、开 allowJs / checkJs，或改 tsconfig |
| 编译 SKIPPED：测试源文件 | `src/test/` 下的计划文件不在编译范围（本技能本就不该写测试） | 从计划里去掉 |
| 编译 ERROR：依赖拉不下来 | 私服 / 镜像 / 网络不通，或离线模式 | 修 Maven 环境；日志在 `gen/compile-N.log` |
| 编译 ERROR：超过 N 秒没编完 | 大仓库首次 `-am` 很慢 | `check --timeout 1800`，或先把依赖模块 install 一遍；超时的进程树会被整个杀掉 |
| 编译 ERROR：另有 N 条编译错误不在本次文件里 | 既有代码编不过 | 修环境或既有代码；骨架是否可编译没法单独验证 |
| 架构 ERROR：还没有编译产物 | 编译关卡没过就到了架构关卡，或输出目录不常规 | 先过编译；自定义输出目录用 `check --classes <目录>` 指定，`check --classes ""` 清除 |
| 架构 ERROR：一个类都没有 / 计划内的类一个都不在编译产物里 | `--classes` 指错了目录，或编译输出不在常规位置 | 对上输出目录再来；ArchGate 遇到空导入会直接报错，不会把「什么都没查到」当成通过 |
| 架构 FAIL 报第 0 行 | 字段上的依赖没有行号 | 看说明里的字段名 |
| `--compile-cmd` 的输出没有落到文件上 | 自定义命令打的错误不是 Maven / javac / tsc 的格式 | 这种情况只会得到 PASS 或 ERROR，完整的输出在 `gen/compile-N.log` |

### Maven 怎么选编译方式

- 模块在仓库根 pom 的 `<modules>` 聚合树里（直接或逐层列到）：从仓库根跑 `mvn compile -pl <模块> -am`。带 `-am` 是因为依赖模块在 `~/.m2` 里的旧 jar 会把编译结果带偏。
- 模块不在聚合树里（根上没有 pom，或根 pom 没列它）：到模块目录里跑 `mvn compile`，不带 `-pl`，依赖从 `~/.m2` 拿。
- 每个任务都优先用仓库的 `mvnw`。宿主 pom 若把 Checkstyle / PMD / SpotBugs 绑在 compile 上，编译命令会带上对应的 skip 参数。
- Maven 任务只问「编不编得过」：跳过 Checkstyle / PMD / SpotBugs / Javadoc 插件和 enforcer（`-Denforcer.skip=true`），validate 阶段的规矩不归编译关卡管。

### Gradle 怎么选

模块目录里有 `gradlew` 就用它；没有就用仓库根的 `gradlew`，任务名带模块路径（`:mod-a:compileJava`）；都没有才找 PATH 上的 `gradle`。

## 台账锁

`init` / `plan` / `check` 改台账时会给 `<out_dir>/state.json.lock`（默认 `<WORKSPACE>/docs/agentspace/code-skeleton-generator/state.json.lock`）上一个系统级的咨询锁（Windows 上是 `msvcrt.locking`，其余平台是 `flock`）。另一个 sk.py 正拿着锁时直接报错退出码 2，不排队。锁跟着进程走：进程一退出（哪怕被 kill -9）系统就放锁，不会留下陈旧锁，也不用去删那个文件（它是个空文件，删了反倒有竞争）。

## 以后可以接的工具

- **PMD 7**：认知复杂度（CognitiveComplexity）、GodClass、CPD 重复代码只有它有。接法：`rules.json` 的 `tools` 加坐标，`sk.py` 加一个跑 `pmd check -f json` 的关卡函数。
- **ArchUnit 固化成仓库常驻的 JUnit 架构测试**：要往 pom 加 test 依赖，首版没做；需要的话在收工时加一步生成 `ArchitectureTest.java`，由用户决定。
- **sonarjs / jscpd**：TS 的认知复杂度与重复代码。
