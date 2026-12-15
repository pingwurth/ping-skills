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
python3 <SLR> scan -r <目标仓库路径> --full-scan --include-tests --config .slr.json -o "$OUT_DIR"

# 3. 环境自检（Python / Git / Java / Checkstyle SHA256 / 规则词典）
python3 <SLR> doctor -r <目标仓库路径>
```

- 第 0 步输出 `[WARN]`（Checkstyle jar 取不到 / 未配置下载地址 / 已有 jar 校验不过）时：告知用户本次做不了 POJO 注释检查，**继续**后续步骤——`scan` 会自动跳过该环节并在报告 failures 中记录一条；不要重试下载，不要中止流程（已有 jar 校验不过时提示用户删除该 jar 后重跑第 0 步）。
- 若当前分支相对默认分支无 `.java` 变更（`files=0`），可通过 `-b <commit/branch>` 指定对比基线或使用 `--full-scan` 做基线审计。
- `doctor` 发现缺 Java、Checkstyle jar 缺失或 SHA256 基线校验不过时报 `[FAIL]` 并以 2 退出；缺 Java 时 `scan` 同样以 2 退出（只需日志审查可加 `--skip-comments`），jar 问题先回第 0 步。
- 项目级覆盖配置：在仓库根目录放 `.slr.json`（或传 `--config`），支持 `whitelist`、`blacklist`、`en_us_whitelist`、`mask_call_patterns`、`logger_names`、`pojo_dirs`、`pojo_suffixes`、`exclude_paths`（字符串数组）与 `detect_system_out`、`detect_print_stack_trace`（JSON 布尔值）。类型不对时 `scan` 直接以 2 退出，不会带着失效的规则继续扫。
- `mask_call_patterns` 的每一项必须以 `\s*\(` 结尾且不能匹配空串，否则日志扫描会死循环或剥掉无关参数，同样以 2 拒绝（报错指向真正的来源文件）。
- **项目配置能解除门禁**（白名单、`exclude_paths`）：生效中的配置会打印在 `CONFIG:` 行并显示在报告顶部；标注「本次变更新增/修改」时，先评审其中的豁免键，再信任门禁结果。

## AI 语义复核与误报仲裁（可选增强）

在 AI 会话中执行完 `scan` 后，继续使用同一个 `OUT_DIR="<WORKSPACE>/docs/agentspace/sensitive-log-review"` 做语义复核并合并回同一份 HTML 报告：

```bash
# 1. 导出待复核包（含高危阻断项 + 低/中置信语义项 + 变更 POJO 字段与注释，默认按上限截断并在 JSON 中标明 total/truncated）
python3 <SLR> review-export -o "$OUT_DIR"
```

2. 读取 `"$OUT_DIR/llm-review-input.json"` 并对照 `<技能目录>/scripts/rules/sensitive-data-classification.md`：
   - 对 `adjudicate_candidates` 逐条判断是 `confirmed` 还是 `false_positive`（给出简短中文依据）。
   - 对 `pojo_summaries` 识别规则未覆盖的拼音/缩写/无意义命名敏感字段，写入 `new_findings`。
   - 若 `adjudicate_truncated > 0` 或 `pojo_summaries_truncated > 0`，先复核高危前 100 项，必要时直接按模块分批阅读 `"$OUT_DIR/findings.json"`。
3. 将结果写入 `"$OUT_DIR/llm-result.json"`（禁止写到 `/tmp` 或其他目录）后执行合并与重渲染（自动按 `repo_root` 或 `-r` 为新增项填充源码片段，并把 LLM 发现纳入最终门禁）：

```bash
python3 <SLR> merge-llm --input "$OUT_DIR/llm-result.json" -o "$OUT_DIR"
```

## 退出码契约

| 退出码 | 含义 | 说明 |
|-------|------|------|
| `0` | 通过 | 未触发 `--fail-on` 门禁（状态为 `PASS` 或 `WARN`） |
| `1` | 门禁拦截 | 命中 `--fail-on` 指定的严重级别（默认 `P0,P1`；`scan` 仅计活跃规则发现，`merge-llm` 后纳入活跃 LLM 发现） |
| `2` | 执行错误 | 参数/Git/规则/Checkstyle 环境错误（java 缺失、Checkstyle 执行异常），或开启 `--strict` 时存在解析失败文件；Checkstyle jar 缺失或校验不过不算——只跳过 POJO 注释检查并记入 failures |

## 核心检测维度与准确性机制

1. **日志输出合规性（`LOG_SENSITIVE_VAR` / `LOG_JSON_SERIALIZE` / `LOG_WHOLE_POJO` / `LOG_SENSITIVE_TEMPLATE` / `LOG_HTTP_PAYLOAD`）**：
   - 自动豁免脱敏函数包裹（`MaskUtil.mask*`、`DesensitizedUtil.*`、`desensitize*`、`StringUtils.overlay`、`encrypt*` 等，排除 `decrypt`/`unmask`/`decode` 反向调用，可在 `.slr.json` 扩展）。
   - 自动豁免安全元数据表达式（`.length()`、`.size()`、`!= null`、`StringUtils.isEmpty(...)`、`Objects.nonNull(...)`、`is*/has*` 谓词）并区分成员访问（豁免 `session.getId()`、`model.getId()` 等安全 receiver）；接收者是字符串字面量的比较（如 `"Y".equals(pwd)`、`"lit".startsWith(cardNo)`）同样豁免。
   - 支持多行日志 diff 区间匹配、SLF4J 2.0 Fluent API（`log.atInfo().addArgument(...)`）、方法内 1 跳局部字符串污点传播与作用域隔离变量类型解析（含增强 for 元素、`var x = new Xxx()` 与 `List<SensitivePO>` 这类容器元素类型；`var` 只能从 `new Xxx(...)` / `(Xxx)` 强转推断类型）。
   - 联动全仓 POJO（含领域接口实现与嵌套字段 3 跳传递）识别整对象打印敏感 POJO，默认排除 `src/test/` 测试代码。
2. **POJO `@ToString` 检查（`TOSTRING_SENSITIVE_FIELD` / `TOSTRING_MISSING`）**：
   - 按类作用域与 diff 区间隔离检查，仅针对会生成字段输出的类（`@Data`/`@Value`/`@ToString`/`record`）与手写 `toString()` 泄露体告警（不误报无 Lombok 的普通类，也不把 `@JsonIgnore` 误当作 `@ToString.Exclude`）。
   - 命中标识符规则的敏感字段按规则级别定级（C3 → P0）；仅凭注释初筛识别的敏感字段与字段规则保持一致：置信度 medium、封顶 P1。
   - 自动识别 `@ToString(onlyExplicitlyIncluded = true)`、`@ToString(of = ...)`、`@ToString(exclude = ...)` 与字段级 `@ToString.Exclude`。
3. **POJO 字段敏感性与中文注释初筛（`FIELD_SENSITIVE` / `FIELD_COMMENT_SENSITIVE` / `FIELD_UNQUALIFIED`）**：
   - 支持带参注解（含 `{...}` 与多行注解）、多声明符与 Java `record` 解析；自动跳过 Spring 非 POJO Bean 与 `static` 常量；源码按 UTF-8 读取，非 UTF-8 文件回退 GB18030 解码（GBK 仓库的中文注释不会变成乱码）。
   - 词边界匹配 JR/T 0171 规则并过滤非敏感元数据后缀（`*Id`/`*Count`/`*Status`/`*Length` 等）；同步提取 Javadoc、行注释与 `@Schema(description)`/`@ApiModelProperty` 中文语义初筛。
4. **POJO 文档注释检查（`POJO_MISSING_COMMENT`）**：
   - 复用 Checkstyle 13.7.0（SHA256 校验、按文件数与命令行长度分批、异常后即停），自动豁免 `static final` 常量及已通过 `@Schema(description)`/`@ApiModelProperty` 说明的字段；jar 缺失时先由 `scripts/ensure_checkstyle.py` 下载，取不到则跳过本项。

## 产物说明与汇报要求（每次执行必做）

所有技能执行产物统一位于 `<WORKSPACE>/docs/agentspace/sensitive-log-review/`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/sensitive-log-review`，支持环境变量 `SLR_OUTPUT_DIR` 覆盖与 `--run-id` 并行隔离）：
- `findings.json`：结构化审查结果（唯一数据源）
- `report.html`：单文件自包含交互式 HTML 报告（零外部依赖，支持浅/深色主题、多维筛选、100 条分页、风险/文件双视图、代码上下文高亮、一键复制 PR Markdown 摘要）
- `llm-review-input.json`（可选）：`review-export` 导出的紧凑待复核包
- `llm-result.json`（可选）：AI 语义复核阶段写入的复核结论 JSON，供 `merge-llm` 合并

**强制汇报与路径核对规则**：每次执行完 `scan` / `review-export` / `merge-llm` / `render` 后：
1. 先核对 CLI 打印的 `OUT_DIR:` 确实等于 `<WORKSPACE>/docs/agentspace/sensitive-log-review`（或带 `--run-id` 的其子目录）；若不一致，禁止直接汇报，须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。
2. **必须在给用户的回复中明确列出输出目录以及每个生成或更新产物的完整绝对路径**（直接取 CLI 打印的 `OUT_DIR:` / `HTML:` / `JSON:` / `BUNDLE:` 路径），不得只给统计数字而省略产物路径。
