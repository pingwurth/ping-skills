---
name: sensitive-log-review
description: 审查 Java 变更代码是否存在敏感信息泄露到日志的风险（银行金融业 JR/T 0171-2020 合规）。单进程高精度引擎支持脱敏函数豁免、安全表达式豁免、多行日志 diff 匹配、@ToString 与中文注释初筛、可选 LLM 语义复核合并，生成全新交互式单文件 HTML 报告与 CI 退出码。
---

# 敏感信息日志审查 (SLR v2)

面向银行/金融业 Java 项目的敏感日志与 POJO 合规审查技能：
- **CI 确定性模式**：纯 Python 标准库单进程运行，零 AI 依赖，返回明确退出码 `0/1/2`。
- **AI 增强模式**：在确定性扫描后导出低/中置信待仲裁项与变更 POJO 摘要，由 LLM 做误报仲裁与语义补漏，合并回同一份 `findings.json` 并重渲染 HTML 报告。

## 快速开始

```bash
# 1. 增量 Diff 扫描（默认自动探测 main/master）
python3 scripts/slr.py scan -r <项目根目录> -o <输出目录>

# 2. 指定基准分支或全量扫描
python3 scripts/slr.py scan -r . -b develop -o ./slr-out
python3 scripts/slr.py scan -r . --full-scan -o ./slr-out

# 3. 环境自检（Python / Git / Java / Checkstyle SHA256 / 规则词典）
python3 scripts/slr.py doctor -r .
```

## AI 语义复核与误报仲裁（可选增强）

在 AI 会话中执行完 `scan` 后，可按以下步骤做语义复核并将结论合并进同一份 HTML 报告：

```bash
# 1. 导出待复核包（仅含 low/medium 置信待仲裁项 + 变更 POJO 字段与注释）
python3 scripts/slr.py review-export -o <输出目录>
```

2. 读取 `<输出目录>/llm-review-input.json` 并对照 `scripts/rules/sensitive-data-classification.md`：
   - 对 `adjudicate_candidates` 逐条判断是 `confirmed` 还是 `false_positive`（给出简短中文依据）。
   - 对 `pojo_summaries` 识别规则未覆盖的拼音/缩写/无意义命名敏感字段，写入 `new_findings`。
3. 将结果写为 JSON 文件后执行合并与重渲染：

```bash
python3 scripts/slr.py merge-llm --input <llm-result.json> -o <输出目录>
```

## 退出码契约

| 退出码 | 含义 | 说明 |
|-------|------|------|
| `0` | 通过 | 未触发 `--fail-on` 门禁（状态为 `PASS` 或 `WARN`） |
| `1` | 门禁拦截 | 命中 `--fail-on` 指定的严重级别（默认 `P0,P1`，仅计活跃的规则发现） |
| `2` | 执行错误 | 参数/Git/规则错误，或开启 `--strict` 时存在解析失败文件 |

## 核心检测维度与准确性机制

1. **日志输出合规性（`LOG_SENSITIVE_VAR` / `LOG_JSON_SERIALIZE` / `LOG_WHOLE_POJO`）**：
   - 自动豁免脱敏函数包裹（`MaskUtil.mask*`、`desensitize*`、`StringUtils.overlay`、`encrypt*` 等，可在 `scripts/rules/log-scanner.json` 扩展）。
   - 自动豁免安全元数据表达式（`.length()`、`.size()`、`!= null`、`StringUtils.isEmpty(...)`、`Objects.nonNull(...)`）。
   - 多行日志按 `[start_line, end_line]` 区间与 `git diff` 新增行号求交集，避免漏报。
   - 联动本仓库 POJO 敏感字段索引，识别整对象打印敏感 POJO。
2. **POJO `@ToString` 检查（`TOSTRING_SENSITIVE_FIELD` / `TOSTRING_MISSING`）**：
   - 类作用域注解解析（多类/内部类不串位）+ 驼峰词元拆分。
   - 自动识别手写 `toString()`、`@ToString(exclude=...)` 与字段级 `@ToString.Exclude` / `@JsonIgnore`。
3. **POJO 字段敏感性与中文注释初筛（`FIELD_SENSITIVE` / `FIELD_COMMENT_SENSITIVE` / `FIELD_UNQUALIFIED`）**：
   - 词元/词边界匹配 JR/T 0171 规则（消除 `interfaceName`→`face`、`ipAddress`→`address` 等裸子串误报）。
   - 确定性中文注释关键词初筛，无 LLM 也能抓出带注释的拼音/无意义命名敏感字段。
4. **POJO 文档注释检查（`POJO_MISSING_COMMENT`）**：
   - 复用 Checkstyle 13.7.0（SHA256 校验），仅对变更行输出 `P2` 提示。

## 产物说明

所有产物写入 `-o/--output-dir`（或环境变量 `SLR_OUTPUT_DIR`，默认系统临时目录 `sensitive-log-review/`，支持 `--run-id` 并行隔离）：
- `findings.json`：结构化审查结果（唯一数据源）
- `report.html`：单文件自包含交互式 HTML 报告（零外部依赖，支持浅/深色主题、多维筛选、风险/文件双视图、代码上下文高亮、一键复制 PR Markdown 摘要）
- `llm-review-input.json`（可选）：`review-export` 导出的紧凑待复核包
