---
name: sensitive-log-review
description: 审查 Java 变更代码是否存在敏感信息泄露到日志的风险（银行金融业 JR/T 0171-2020 合规）。单进程高精度引擎支持脱敏函数豁免、安全表达式豁免、多行日志 diff 匹配、@ToString 与中文注释初筛、可选 LLM 语义复核合并，生成全新交互式单文件 HTML 报告与 CI 退出码。
---

# 敏感信息日志审查 (SLR v2)

面向银行/金融业 Java 项目的敏感日志与 POJO 合规审查技能：
- **CI 确定性模式**：纯 Python 标准库单进程运行，零 AI 依赖，返回明确退出码 `0/1/2`。
- **AI 增强模式**：在确定性扫描后导出低/中置信待仲裁项与变更 POJO 摘要，由 LLM 做误报仲裁与语义补漏，合并回同一份 `findings.json` 并重渲染 HTML 报告。

## 产物目录硬约束（必读）

- `<WORKSPACE>` 指**编程 Agent 本次会话打开时的工作空间根目录**（多仓库工作空间下，绝不要替换成某个子工程根目录）。
- `<OUT_DIR>` 固定为 `<WORKSPACE>/docs/agentspace/sensitive-log-review`（需要并行隔离时通过 `--run-id <id>` 落入其子目录）。
- **所有执行产物与中间文件**（`findings.json`、`report.html`、`llm-review-input.json`、`llm-result.json` 及任何临时 JSON）**必须**写入 `<OUT_DIR>`；**禁止**写入 `/tmp`、目标仓库目录或其他位置。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `-r <目标仓库路径>` 指定扫描目标，并在每次命令中显式传 `-o "$OUT_DIR"`（不要依赖隐式 `cwd`）。

## 快速开始

> 以下 `<技能目录>` 表示本 SKILL.md 所在的目录（即技能安装目录）；`<SLR>` 表示 `<技能目录>/scripts/slr.py`。

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/sensitive-log-review"

# 0. 确保 Checkstyle jar 就位（已存在且 SHA256 校验通过则跳过；已存在但校验不过只提示、不覆盖；缺失则 wget → curl 下载到技能目录；拿不到只提示，照常继续下一步）
python3 <技能目录>/scripts/ensure_checkstyle.py

# 1. 增量 Diff 扫描（自动按 origin/HEAD、main、master 的 merge-base 对比，默认排除 src/test）
python3 <SLR> scan -r <目标仓库路径> -o "$OUT_DIR"

# 2. 指定基准分支、纳入测试代码、指定覆盖配置或全量扫描
python3 <SLR> scan -r <目标仓库路径> -b develop -o "$OUT_DIR"
# --config 给的路径相对的是当前目录（SKILL.md 禁止 cd 进目标仓库），要指向目标仓库里的文件
python3 <SLR> scan -r <目标仓库路径> --full-scan --include-tests --config <目标仓库路径>/.slr.json -o "$OUT_DIR"

# 3. 环境自检（Python / Git / Java / Checkstyle SHA256 / 规则词典）
python3 <SLR> doctor -r <目标仓库路径>
```

- 第 0 步输出 `[WARN]`（Checkstyle jar 取不到 / 未配置下载地址 / 已有 jar 校验不过）时：告知用户本次做不了 POJO 注释检查，**继续**后续步骤——`scan` 会自动跳过该环节并在报告 failures 中记录一条；不要重试下载，不要中止流程（已有 jar 校验不过时按提示处理：SHA 不符就删除该 jar 后重跑第 0 步，基线文件缺失则从技能安装包恢复）。
- 若当前分支相对默认分支无 `.java` 变更（`files=0`），可通过 `-b <commit/branch>` 指定对比基线或使用 `--full-scan` 做基线审计。未跟踪的新文件、以及类型变了的文件（工作区里换成了符号链接，或反过来）按整体新增处理；纯重命名（内容不变）不重报存量问题。符号链接按它自己的路径算：发现归在 diff 列出的这个路径上（不归到它指向的文件），是不是 POJO 也看这个路径，内容读链接指向的文件；全量扫描时链接和它在仓库内的目标是同一份源码，只扫一次（留算得上 POJO 的那条路径；同一个文件的硬链接也一样）；打不开的链接各算各的，各记一条 failure。
- `doctor` 发现缺 Java、Checkstyle jar 缺失或 SHA256 基线校验不过时报 `[FAIL]` 并以 2 退出；缺 Java 时只有变更里含需要做 POJO 注释检查的文件，`scan` 才同样以 2 退出（只需日志审查可加 `--skip-comments`），jar 问题先回第 0 步。
- 项目级覆盖配置：在仓库根目录放 `.slr.json`（或传 `--config`），支持 `whitelist`、`blacklist`、`en_us_whitelist`、`mask_call_patterns`、`logger_names`、`safe_wrapper_methods`、`pojo_dirs`、`pojo_suffixes`、`exclude_paths`（字符串数组，不能含空白项）与 `detect_system_out`、`detect_print_stack_trace`（JSON 布尔值），以及 `source_encoding`（字符串：非 UTF-8 / GBK 仓库的源码编码，如 `big5`）。类型不对时 `scan` 直接以 2 退出，不会带着失效的规则继续扫。技能级默认值（`logger_names`、`mask_call_patterns`、`safe_wrapper_methods`、两个 detect 开关）在 `<技能目录>/scripts/rules/log-scanner.json`，同样做类型校验。
- `mask_call_patterns` 的每一项必须以 `\s*\(` 结尾且不能匹配空串，否则日志扫描会死循环或剥掉无关参数，同样以 2 拒绝（报错指向真正的来源文件）。
- **项目配置能解除门禁**（白名单、`exclude_paths`）：生效中的配置会打印在 `CONFIG:` 行并显示在报告顶部；标注「本次变更新增/修改」时，先评审其中的豁免键，再信任门禁结果。
- 失败或被跳过的检查会逐条打到 stderr：会让 `scan` 以 2 结束的记为 `错误: [阶段] 文件: 原因`，只跳过、不影响退出码的记为 `警告: ...`——不必打开报告就能知道发生了什么。常见的几类：diff 列出的文件在工作区里不存在（`file_missing`，稀疏检出 / 部分克隆）、Checkstyle 整批失败后拆小批重跑完成（`<batch>`）、解析不了的符号链接（悬空或成环）、非 ASCII 路径的文件复制到临时目录失败、跳过它的注释检查（很少见：文件刚被删、磁盘满；同批其余文件照常）。

## AI 语义复核与误报仲裁（可选增强）

在 AI 会话中执行完 `scan` 后，继续使用同一个 `OUT_DIR="<WORKSPACE>/docs/agentspace/sensitive-log-review"` 做语义复核并合并回同一份 HTML 报告：

```bash
# 1. 导出待复核包（含高危阻断项 + 低/中置信语义项 + 变更 POJO 字段与注释，默认按上限截断并在 JSON 中标明 total/truncated）
python3 <SLR> review-export -o "$OUT_DIR"
```

2. 读取 `"$OUT_DIR/llm-review-input.json"` 并对照 `<技能目录>/scripts/rules/sensitive-data-classification.md`：
   - 对 `adjudicate_candidates` 逐条判断是 `confirmed` 还是 `false_positive`（给出简短中文依据）。上一轮 `merge-llm` 合并进来的 `LLM_SEMANTIC` 发现只要还没裁定，也会出现在这里，同样要给出裁定。
   - 对 `pojo_summaries` 识别规则未覆盖的拼音/缩写/无意义命名敏感字段，写入 `new_findings`（每项带上 `category`：`field` / `log` / `tostring` / `comment`，不写按 `field` 算）。
   - 若 `adjudicate_truncated > 0` 或 `pojo_summaries_truncated > 0`，先复核高危前 100 项，必要时直接按模块分批阅读 `"$OUT_DIR/findings.json"`。
3. 将结果写入 `"$OUT_DIR/llm-result.json"`（禁止写到 `/tmp` 或其他目录）后执行合并与重渲染（自动按 `repo_root` 或 `-r` 为新增项填充源码片段，并把 LLM 发现纳入最终门禁）：

```bash
python3 <SLR> merge-llm --input "$OUT_DIR/llm-result.json" -o "$OUT_DIR"
```

- `merge-llm` 合并后门禁为 `BLOCKED` 时以 1 退出。已仲裁的发现、以及 LLM 留了意见的发现始终保留：判成误报 / 豁免的列在报告「已排除误报 / 仲裁记录」里，确认成立或留了意见的活跃发现在卡片上标「已复核」并显示复核意见；规则发现与 LLM 补漏项（规则 `LLM_SEMANTIC`，来源标「LLM 复核」）落在同一位置时各留各的——把 LLM 那条判成误报，不会连带抹掉规则的确定性发现。同一位置的 LLM 发现重报且更严重时采纳更高的级别（已判成误报 / 豁免的不动）。`new_findings` 里不合法的 `data_level` 回落为 `C2`。

## 退出码契约

下表适用于 `scan` 与 `merge-llm`；`review-export` / `render` / `doctor` 只有 `0`（成功）与 `2`（出错，或 `doctor` 有 `[FAIL]`）。

| 退出码 | 含义 | 说明 |
|-------|------|------|
| `0` | 通过 | 未触发 `--fail-on` 门禁（状态为 `PASS` 或 `WARN`） |
| `1` | 门禁拦截 | 命中 `--fail-on` 指定的严重级别（默认 `P0,P1`；`scan` 仅计活跃规则发现，`merge-llm` 后纳入活跃 LLM 发现） |
| `2` | 执行错误 | 参数 / Git / 规则 / 项目配置类型错误，Checkstyle 环境错误（变更里含需要做 POJO 注释检查的文件时 java 缺失、Checkstyle 执行异常），或开启 `--strict` 时 failures 非空（任何失败或被跳过的检查，包括 jar 缺失）；Checkstyle jar 缺失或校验不过、源码编码解不开本身不算——只跳过对应检查并记入 failures |

## 核心检测维度与准确性机制

1. **日志输出合规性（`LOG_SENSITIVE_VAR` / `LOG_JSON_SERIALIZE` / `LOG_WHOLE_POJO` / `LOG_SENSITIVE_TEMPLATE` / `LOG_HTTP_PAYLOAD` / `LOG_SENSITIVE_LOW`）**：
   - `LOG_SENSITIVE_LOW`（P2、低置信）：只命中低置信疑似敏感标识符时的提示项。打开 `detect_system_out` / `detect_print_stack_trace` 后另报 `LOG_SYSOUT`（`System.out/err` 直出）与 `LOG_STACK_TRACE`（`printStackTrace()`），均为 P2。
   - 自动豁免脱敏函数包裹（`MaskUtil.mask*`、`DesensitizedUtil.*`、`desensitize*`、`StringUtils.overlay`、`encrypt*` 等，排除 `decrypt`/`unmask`/`decode` 反向调用，可在 `.slr.json` 扩展）。
   - 自动豁免安全元数据表达式（`.length()`、`.size()`、`!= null`、`StringUtils.isEmpty(...)`、`Objects.nonNull(...)`、`is*/has*` 谓词）并区分成员访问（豁免 `session.getId()`、`model.getId()` 等安全 receiver）；接收者是字符串字面量的比较（如 `"Y".equals(pwd)`、`"lit".startsWith(cardNo)`）同样豁免。
   - 支持多行日志 diff 区间匹配、SLF4J 2.0 Fluent API（`log.atInfo().addArgument(...)`、`log.atLevel(Level.INFO).…`）、方法内 1 跳局部字符串污点传播（同名的干净局部变量 / 参数会遮蔽类级字段的污点，不跨方法误报；局部变量的普通再赋值也跟踪：`s = MaskUtil.mask(s)` 之后再打印不再报，变脏管到变量声明的作用域结束、变干净只在再赋值所在的块里算数；右边的括号、花括号嵌套多深都读得到——数组初始化器、switch 表达式的块、`new HashMap<>() {{ … }}` 这样的初始化块都算，匿名类体、lambda 体里的引用不算，和带初始化式的声明同一个口径；字段的再赋值不跟踪）。带初始化式的声明从初始化式里找来源时，只看花括号外面的表达式、数组初始化器（嵌套的也算）、switch 表达式的块和 case 的块（箭头式、冒号式），类型体里直接写在成员层的初始化块（`new HashMap<>() {{ put("k", password); }}` 是真脏），以及匿名类里重写的 `toString()` 的方法体（带 `throws` 的也算；打印这个对象走的就是它；`toString()` 写在匿名类的初始化块里、对象再赋给字段时不算——外面这个变量打印不出它，直接当数组元素创建的才算）；别的方法体、lambda 体、字段初始化式（不管右边是数组、lambda、switch 表达式还是再嵌一个匿名类）里的引用不算，打印这个对象打不出它们。多声明符里没有初始化式的那一截（`String s = "a", multi;`；第一个声明符没有初始化式的 `String a, b = …;`、`String a, b;` 也算）、try-with-resources 的资源声明（几个资源都算）同样跟踪。for / try 的括号里声明的变量只管到跟着的那个块结束，循环体没有花括号时到那条语句结束（`if (…) …; else …;` 的 `else` 臂也在同一条语句里）。switch 的模式变量（`case String s -> …`、`case String s: …`、带 `when` 守卫的也算）同样跟踪再赋值：箭头式的只管这个臂，冒号式的管到 `default` 标签为止。另外按作用域隔离变量类型解析（含增强 for 元素、`var x = new Xxx()` 与 `List<SensitivePO>` 这类容器元素类型；`var a = new Xxx[0]`、`var a = new Xxx[]{}` 是数组、推断不出元素类型、不报，`var a = new Xxx[]{x}` 按 `Xxx` 算；`var` 从 `new Xxx(...)`、`(Xxx)` 强转或按类名命名的取值器（`getUserVO()` / `getUserVOList()`）推断类型，`new Xxx(...)` 后面还接着取字段、调方法的和其余方法返回值一样推断不了）。整对象联动时，不同模块里的同名 POJO 按引用文件自己的声明 / import / 包区分（本文件声明的类型 → 逐项 import → 自己的包 → 通配 import；写全限定名 `com.a.UserDO` 或外层类限定 `OtherDTO.UserDO` 的以它为准——后者在 Java 里不受简单名 import 的遮蔽，其中的外层类名本身仍按这套规则认是哪个包的那个类；嵌套了几层的类 import 到哪一层就从哪一层写；外层类名小写开头也一样），不互相串线；都对不上才取并集。子类看得到父类型里的成员类型（`Svc extends Base` 里写 `Inner.UserDO`），静态导入的成员类型（`import static a.dto.Base.Inner`、`import static a.dto.Base.*`）和通配导入一个类的嵌套类（`import a.dto.Base.*`）也认；别的类里的嵌套类不 import、不继承就看不到。类体里裸写的简单名、POJO 的字段类型同样看得到继承来的成员类型；父类型是按整个文件记的，分不清是文件里哪个类型继承来的，所以它和同包 / 逐项 import 的同名类型不分手高下，两边都算（本文件自己声明的同名类型除外，以它为准）。同一个包里的顶层类和别的类里的嵌套类可以同名（`a.dto.UserDO` 和 `a.dto.HolderVO.UserDO`），索引按定义分开：写的是哪一个就按哪一个算，敏感字段不混在一起。本文件声明的类型和逐项 import 都是决定性的：指向的定义没进索引（仓库外的类、非 POJO 路径的文件里嵌的类）就是没有敏感字段，不会落到别的同名类上——哪怕全仓只有一个同名 POJO；写全限定名而包不在仓库里的同理。作用域盖不到整个文件的声明（局部类、嵌套类或别的顶层类的成员）分不清管不管得到这一处，取同名 POJO 的并集。
   - 联动全仓 POJO（含枚举、领域接口实现与嵌套字段 3 跳传递）识别整对象打印敏感 POJO，默认排除 `src/test/` 测试代码。`extends` / `implements` 写了限定名的（`implements com.ext.UserIF`）以它为准（`extends`、`implements` 各写了限定名时都按写的算）：指向仓库外的接口时，敏感度不会传给仓里的同名接口；父类型上带注解的（`implements @Anno UserIF`、`implements q.dto.@Anno UserIF`）照样认。
2. **POJO `@ToString` 检查（`TOSTRING_SENSITIVE_FIELD` / `TOSTRING_MISSING`）**：
   - 按类作用域与 diff 区间隔离检查，仅针对会生成字段输出的类（`@Data`/`@Value`/`@ToString`/`record`，枚举也在内：Lombok 的 `@ToString` 可以标在枚举上）与手写 `toString()` 泄露体告警（不误报无 Lombok 的普通类，也不把 `@JsonIgnore` 误当作 `@ToString.Exclude`）。
   - 命中标识符规则的敏感字段按规则级别定级（C3 → P0）；仅凭注释初筛识别的敏感字段与字段规则保持一致：置信度 medium、封顶 P1。
   - 自动识别 `@ToString(onlyExplicitlyIncluded = true)`、`@ToString(of = ...)`、`@ToString(exclude = ...)` 与字段级 `@ToString.Exclude`。
3. **POJO 字段敏感性与中文注释初筛（`FIELD_SENSITIVE` / `FIELD_COMMENT_SENSITIVE` / `FIELD_UNQUALIFIED`）**：
   - 支持带参注解（含 `{...}` 与多行注解；类头里——类型参数上、父类型上、record 组件上——带花括号实参的注解不会挡住类体和组件）、多声明符与 Java `record` 解析；自动跳过 Spring 非 POJO Bean 与 `static` 常量，枚举的实例字段按类的方式查（枚举常量不当字段）；源码按 UTF-8 读取；UTF-16（有无 BOM 均可，截掉最后一个字节也认）与无 BOM 的 UTF-32 直接识别，其他非 UTF-8 文件依次按 `.slr.json` 的 `source_encoding`、GB18030 兜底（GBK 仓库的中文注释不会变成乱码）；都解不开或解出来带 NUL 的文件记一条 `source_decode` failure，不会悄悄扫出「无发现」。兜底编码能解开但解错了（如 Big5 文件被 GB18030 解成乱码）没有信号，这类仓库必须在 `.slr.json` 里声明 `source_encoding`。
   - 词边界匹配 JR/T 0171 规则并过滤非敏感元数据后缀（`*Id`/`*Count`/`*Status`/`*Length` 等）；同步提取 Javadoc、行注释与 `@Schema(description)`/`@ApiModelProperty` 中文语义初筛（注解参数逐个解析：多行注解、前面参数的字符串里带括号或逗号都不影响）。
4. **POJO 文档注释检查（`POJO_MISSING_COMMENT`）**：
   - 复用 Checkstyle 13.7.0（SHA256 校验、按文件数分批，Windows 上另按命令行长度），自动豁免 `static final` 常量及已通过 `@Schema(description)`/`@ApiModelProperty` 说明的字段（修饰符跨行、多行注解同样认）；jar 缺失时先由 `scripts/ensure_checkstyle.py` 下载，取不到则跳过本项。Checkstyle 在个别文件上抛异常时二分重跑，只跳过让它抛异常的文件（failures 记一条指向该文件、不影响退出码的记录），同批其余文件照常检查；二分预算用完后剩下的逐个文件跑，只跳过真正坏的；只在大批量下才失败（如内存不足）、拆小后跑完的，留一条 `<batch>` 记录；错误没有点名文件且单个文件也跑不起来，才按「Checkstyle 执行异常」处理。JVM 按区域设置解码命令行参数，路径里有它解不了的字节时（`LANG=C` 的 CI 镜像遇到中文目录名、非 UTF-8 的文件名）Checkstyle 打不开这个文件，混在一批里还不报错；所以非 ASCII 路径的文件先原样复制到一个纯 ASCII 的临时目录里去查，发现落在原路径上，副本查完即删。`description` 指向常量（`@Schema(description = FIELD_DESC)`）的字段同样算有文档。

**已知限制**（下面这些不做检测或只有部分信号，命中时在汇报里说明）：

- `Arrays.toString(POJO 数组)` 这类包了一层的整对象输出会漏报：`Type[] name` 写法声明的变量，类型没进作用域表；带类型的数组局部变量（`String[] t = {...}`）也不在局部污点规则里（`var t = new String[]{...}` 在）。
- 枚举常量体里各自重写的 `toString()`（`OK { public String toString() { … } }`）不算枚举的 `toString()`：它打印枚举的敏感实例字段时 ToString 检查不报。
- lambda 当实参传给构造器或方法（`var r = new Thread(() -> password)`、`var s = wrap(() -> password)`）时，lambda 里的引用照旧算作变量的来源：结果从哪来看不出来，宁可多报。
- 源码既不是 UTF-8 也不是 GB18030 时会被兜底编码解成乱码，没有信号；这类仓库在 `.slr.json` 里声明 `source_encoding`。
- 字段声明分行写、分号在下一行时，那一行的行尾注释读不到（靠注释认出来的敏感字段会漏）。
- `.slr.json` 是符号链接时，「本次变更新增/修改」按它指向的目标文件比对，只重指符号链接本身不会提示。
- `scripts/rules/log-scanner.json` 里给豁免项（如 `mask_call_patterns`）写空列表不生效，会换回内置默认值。
- diff 模式下给全仓库建 POJO 索引时，打不开的未变更 POJO（如悬空的符号链接）被静默跳过，不留记录。
- Windows 上只做过字符串级验证，没有实跑。

## 产物说明与汇报要求（每次执行必做）

所有技能执行产物统一位于 `<WORKSPACE>/docs/agentspace/sensitive-log-review/`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/sensitive-log-review`，支持环境变量 `SLR_OUTPUT_DIR` 覆盖与 `--run-id` 并行隔离）：
- `findings.json`：结构化审查结果（唯一数据源）
- `report.html`：单文件自包含交互式 HTML 报告（零外部依赖，支持浅/深色主题、多维筛选、100 条分页、风险/文件双视图、代码上下文高亮、一键复制 PR Markdown 摘要，代码块之外的 Markdown / HTML 记号已转义）
- `llm-review-input.json`（可选）：`review-export` 导出的紧凑待复核包
- `llm-result.json`（可选）：AI 语义复核阶段写入的复核结论 JSON，供 `merge-llm` 合并

**强制汇报与路径核对规则**：每次执行完 `scan` / `review-export` / `merge-llm` / `render` 后：
1. 先核对 CLI 打印的 `OUT_DIR:` 确实等于 `<WORKSPACE>/docs/agentspace/sensitive-log-review`（或带 `--run-id` 的其子目录）；若不一致，禁止直接汇报，须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。
2. **必须在给用户的回复中明确列出输出目录以及每个生成或更新产物的完整绝对路径**（直接取 CLI 打印的 `OUT_DIR:` / `HTML:` / `JSON:` / `BUNDLE:` 路径），不得只给统计数字而省略产物路径。
