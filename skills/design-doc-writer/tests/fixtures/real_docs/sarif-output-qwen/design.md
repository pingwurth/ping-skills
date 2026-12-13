# 敏感日志审查 SARIF 输出 详细设计

状态: Confirmed

## 功能概述

sensitive-log-review 目前只产出 HTML 报告，CI 无法把审查结果上传到 GitHub Code Scanning 做告警跟踪。本特性在 main.py 流水线末尾新增步骤9，把 8 类发现产物转换为一份 SARIF 2.1.0 JSON 文件（`sensitive-log-review.sarif`），与 HTML 报告同目录默认生成，供使用方 CI 经 `github/codeql-action/upload-sarif` 上传。

- 特性点 1：默认生成，零配置——沿用 `-o`/`--run-id`/`SLR_OUTPUT_DIR` 目录解析，不加新 CLI 开关
- 特性点 2：8 条固定规则 SLR001–SLR008，level 三档（error/warning/note），告警面与 HTML 报告一致，`--fail-on` 门禁口径与退出码契约不变
- 特性点 3：每条 result 带 partialFingerprints，容忍行号漂移，跨 commit 告警跟踪不断链
- 特性点 4：失败文件写为 SARIF 执行通知（warning），`[LLM]` 复核行与无法解析行不进 SARIF
- 特性点 5：SARIF 写盘失败与 HTML 一致计入执行错误（退出码 2）

交付边界（Q004）：SARIF 生成逻辑 + pytest 用例 + 本技能 SKILL.md/README 同步（含 upload-sarif 用法示例）；不新增 .github/workflows 文件，不改其它技能。

架构总览——步骤9 与步骤8 并列，同读产物清单目录，互不依赖：

```mermaid
flowchart TD
    MAIN[main.py 编排] --> SCAN[7 个扫描步骤<br/>4 链路并行]
    SCAN --> ART[产物清单目录<br/>log-print-violation.list 等]
    MAIN --> HTML[步骤8 HTML 报告]
    ART --> HTML
    MAIN --> SARIF[步骤9 SARIF 生成]
    ART --> SARIF
    SARIF --> OUT[sensitive-log-review.sarif]
    OUT --> CI[使用方 CI 上传<br/>upload-sarif]
```

## 核心逻辑说明

### 网络调用清单

无网络调用。本特性为纯本地文件读写（产物清单 → SARIF JSON），不涉及 DB/缓存/RPC/MQ；上传 GitHub Code Scanning 由使用方 CI 的 upload-sarif action 完成，不在本工具运行路径内。

### 步骤9 编排与失败语义

步骤9 在步骤8 之后串行执行（此时 `merge_failure_shards` 已产出 failed-files.list），复用 HTML 报告的 `StepResult` 失败语义：写盘失败 `fail()` 后追加进 `critical_errors`，main.py 以退出码 2 结束（Q003）。门禁判定、计数汇总均在步骤9 之前完成，SARIF 生成不影响退出码 0/1 的既有判定。

```mermaid
sequenceDiagram
    participant MAIN as main.py 编排
    participant GEN as generate_sarif_report
    participant SAR as common/sarif.py
    participant FS as 产物目录
    MAIN->>GEN: 步骤8 之后调用（携 failed_lines）
    GEN->>SAR: collect_findings(out_dir, root)
    SAR->>FS: 读 8 类发现产物清单
    FS-->>SAR: 清单行
    SAR-->>GEN: findings（已解析/过滤/去重）
    GEN->>SAR: build_sarif(findings, failed_lines)
    SAR-->>GEN: SARIF dict
    GEN->>FS: json.dump 写 sensitive-log-review.sarif
    GEN-->>MAIN: StepResult（写失败则 fail）
    MAIN->>MAIN: critical_errors 非空 → 退出码 2
```

`--doctor` 模式不执行审查流水线，步骤9 同样不运行；`print_result_table` 的产物列表追加 SARIF 文件一行，stdout 追加 `sarifResults: N` 展示行（仅展示，不是门禁键）。

### 产物到 SARIF 的映射与行解析

每条规则对应一个门禁计数键（顺序与 `GATE_KEYS` 一致），来源产物与行过滤如下——这就是 ruleId 的全码值表（Q005，ADR-0001）：

| ruleId | 类别（门禁键） | 来源产物 | 行过滤 / 解析 | level |
|---|---|---|---|---|
| SLR001 | violation | log-print-violation.list | tags 不含 `LOW:` 前缀的行 | error |
| SLR002 | low | log-print-violation.list + sensitive.results | 前者 tags 含 `LOW:` 的行；后者 `[LOW]` 前缀行 | note |
| SLR003 | tostring | miss-tostring-annotation.list | 全部行 | warning |
| SLR004 | tostring_sensitive | tostring-sensitive-violations.list | 全部行 | error |
| SLR005 | sensitive | sensitive.results | `[SENSITIVE]` 前缀行 | error |
| SLR006 | unqualified | unqualified.results | 全部行（`[UNQUALIFIED]` 前缀剥除后解析） | warning |
| SLR007 | miss_comments | pojo-miss-comments.txt | 仅 `[ERROR]` 开头的 checkstyle 行 | warning |
| SLR008 | analyze | analyze-sensitize.result | 排除 `[LLM]` 前缀行（Q006） | error |

level 码值引 SARIF 2.1.0 标准（result.level 枚举），不自造码值：

| 码值 | 含义 | 本特性用法 |
|---|---|---|
| error | 高置信问题 | SLR001/SLR004/SLR005/SLR008（默认门禁高置信类） |
| warning | 规范类问题 | SLR003/SLR006/SLR007 |
| note | 低置信提示 | SLR002（默认不拦截，CI 可按 level 过滤） |

行解析分三种形态，全部只认既有产物格式，不改任何扫描器：

1. 通用清单行（SLR001–SLR006）：复用 `common/text.py` 的 `parse_list_line`，得 (路径, 行号, tags, 内容)；sensitive.results / unqualified.results 先剥 `[SENSITIVE]`/`[LOW]`/`[UNQUALIFIED]` 前缀再解析。
2. analyze 行（SLR008）：格式 `{file}#{field}: {reason} (line {N})`，专用正则提取 file/field/reason/行号；`[LLM]` 行无行号，直接排除。
3. checkstyle 行（SLR007）：格式 `[ERROR] {path}:{line}:{col}: {msg}`，专用正则提取 path/line/msg，列号丢弃（SARIF region 只记 startLine）。

解析后统一处理：路径转仓库相对 uri（相对 `ctx.root`，反斜杠转正斜杠）；无法解析的行、根目录之外的路径一律跳过不生成 result（Q006）；同 (ruleId, uri, startLine, fingerprint) 的重复行只保留首条（`match_changed_files` 可能让同一行被多个变更文件重复命中）。message.text 由类别标题 + tags/命中词 + 内容组成，tag 细节保留在文本中不丢失。

### 指纹与执行通知

partialFingerprints 用内容哈希容忍行号漂移（Q007）：键 `slrFinding/v1`，值为 `sha256(ruleId + "\n" + uri + "\n" + content)` 的十六进制串；content 取产物行的内容部分（日志原文 / 字段名 / analyze 的 reason，不含行号），同一问题代码上下移动时指纹不变。

failed-files.list 的每行（`{步骤}\t{路径}\t{原因}`）转为一条 `invocations[0].toolExecutionNotifications` 通知：level=warning，message.text 为原始行内容，不作为代码发现（Q006）。`invocations[0].executionSuccessful` 取 `failed_lines` 为空与否——有失败文件即 false，上传后 CI 侧可见"哪些文件没查成"。

## 接口设计

新增纯函数模块 `scripts/common/sarif.py`（解析与构造，无 I/O 副作用之外的状态），main.py 只做编排与写盘，沿用 `generate_html_report` 的模式。CLI 无新增参数。

| 接口名 | 位置 | 入参 | 出参 | 错误语义 |
|---|---|---|---|---|
| collect_findings | common/sarif.py | out_dir: Path, root: Path | list[Finding] | 产物缺失视为空；无法解析行跳过 |
| build_sarif | common/sarif.py | findings: list[Finding], failed_lines: list[str] | dict（SARIF 2.1.0 文档） | 纯函数，无失败路径 |
| generate_sarif_report | main.py | ctx: Context, failed_lines: list[str] | StepResult（名称「步骤9: 生成SARIF报告」） | 写盘 OSError → fail → 退出码 2 |

签名：
`list[Finding] collect_findings(out_dir: Path, root: Path)`
`dict build_sarif(findings: list[Finding], failed_lines: list[str])`
`StepResult generate_sarif_report(ctx: Context, failed_lines: list[str])`

`Finding` 为 frozen dataclass：rule_id、level、uri、line、message、fingerprint 六字段。`common/paths.py` 新增常量 `SARIF_REPORT = "sensitive-log-review.sarif"`；`common/sarif.py` 定义 `SARIF_TOOL_VERSION = "1.0.0"` 与 8 条规则的静态注册表（ruleId/名称/level/来源产物），作为映射的单一数据源。

SARIF 文档骨架（字段契约，非实现代码）：

| 字段 | 取值 |
|---|---|
| version / $schema | `"2.1.0"` / `"https://json.schemastore.org/sarif-2.1.0.json"` |
| runs[0].tool.driver | name=`sensitive-log-review`，version=`SARIF_TOOL_VERSION`，rules=8 条（id/name/shortDescription.text 中文/defaultConfiguration.level） |
| runs[0].results[] | ruleId、ruleIndex、level、message.text、locations[0].physicalLocation（artifactLocation.uri 仓库相对 + region.startLine）、partialFingerprints |
| runs[0].invocations[0] | executionSuccessful、toolExecutionNotifications（失败文件，warning） |

使用方 CI 用法（写入 SKILL.md/README 的示例片段，不落本仓库 workflow 文件）：

```yaml
- name: 敏感日志审查
  run: python scripts/main.py -o sarif-out || test $? -eq 1
- name: 上传 SARIF
  if: always() && hashFiles('sarif-out/sensitive-log-review.sarif') != ''
  uses: github/codeql-action/upload-sarif@v3
  with:
    sarif_file: sarif-out/sensitive-log-review.sarif
```

退出码 1（门禁触发）放行上传，退出码 2（执行错误）中断且按文件存在性跳过上传。

## 非功能性设计

**容量与性能**：全量扫描产物行数量级 10^4；步骤9 为单遍线性解析 + 一次 `json.dump` 写盘，1 万行预算 1s 内完成，不引入网络等待；产物文件缺失按空处理，不重试。

**安全**：SARIF 含日志原文与字段名，暴露面与既有 HTML 报告相同——仅落本地产物目录/CI 工作区，本工具不外发；uri 用仓库相对路径，不泄露构建机绝对路径；JSON 经 `json.dump` 序列化转义，产物内容中的引号/控制字符不构成注入面。

**可观测**：stdout 计数区追加 `sarifResults: N`（仅展示）；写失败走既有 `执行错误:` stderr 汇总；失败文件经 toolExecutionNotifications 在 GitHub 侧可见。

**兼容**：退出码契约（0/1/2）、`--fail-on` 语义、8 个门禁键、既有产物文件名全部不变；独立运行的各子扫描脚本不受影响（SARIF 只由 main.py 生成）。

## TDD 测试用例

| 用例ID | 场景 | Given | When | Then | 对应设计章节 |
|---|---|---|---|---|---|
| TC-001 | 正常生成全类别 | 8 类产物各有样例行 | 执行 main.py | 生成 sensitive-log-review.sarif；results 覆盖 SLR001–SLR008，level 按码值表；version=2.1.0 | 产物到 SARIF 的映射与行解析 |
| TC-002 | 边界：产物全空 | 输出目录无任何发现产物 | 执行 main.py | SARIF 仍生成，results 为空数组，退出码 0 | 步骤9 编排与失败语义 |
| TC-003 | [LLM] 行排除 | analyze-sensitize.result 含 [LLM] 行与规则行 | collect_findings | 仅规则行生成 SLR008 result，[LLM] 行不出现 | 产物到 SARIF 的映射与行解析 |
| TC-004 | 无法解析行跳过 | 产物混入格式损坏行 | collect_findings | 损坏行跳过，其余行正常生成，不抛异常 | 产物到 SARIF 的映射与行解析 |
| TC-005 | 失败文件转通知 | failed-files.list 有 2 行 | build_sarif | toolExecutionNotifications 2 条 level=warning，results 不含对应条目，executionSuccessful=false | 指纹与执行通知 |
| TC-006 | 写盘失败退出码 2 | 输出目录不可写 | 执行 main.py | 步骤9 fail 计入执行错误，退出码 2，stderr 含「步骤9」 | 步骤9 编排与失败语义 |
| TC-007 | 指纹容忍行号漂移 | 同一日志内容行号从 10 变 20 | 两次 collect_findings | 两条 Finding 的 fingerprint 相同、line 不同 | 指纹与执行通知 |
| TC-008 | uri 仓库相对化 | 产物行为绝对路径（含反斜杠形态） | collect_findings | uri 为 POSIX 风格仓库相对路径；根外路径跳过 | 产物到 SARIF 的映射与行解析 |
| TC-009 | 门禁口径回归 | 仅低置信命中（low>0，其余 0） | 执行 main.py（默认 --fail-on） | 退出码 0；SARIF 中该条 level=note | 产物到 SARIF 的映射与行解析 |
| TC-010 | checkstyle 行解析 | pojo-miss-comments.txt 含 [ERROR] 行与噪声行 | collect_findings | 仅 [ERROR] 行生成 SLR007，startLine 取行号弃列号 | 产物到 SARIF 的映射与行解析 |
| TC-011 | 规则注册表一致 | 任意非空 findings | build_sarif | 每条 result 的 ruleId/ruleIndex 在 driver.rules 中存在且 level 与注册表一致 | 接口设计 |
| TC-012 | 重复行去重 | 同一清单行被两个变更文件重复命中 | collect_findings | 同 (ruleId, uri, startLine, fingerprint) 仅保留首条 | 产物到 SARIF 的映射与行解析 |

## 决策与 ADR 索引

| ADR | 标题 | 关联问题 |
|---|---|---|
| — | 全部类别进 SARIF：告警面与 HTML 报告一致（共 8 类），低置信 low 降级为 note 不拦截，CI 侧可按 level 过滤；--fail-on 门禁口径不变 | Q001 |
| — | 默认生成：新增步骤9 无条件输出 sensitive-log-review.sarif，沿用 -o/--run-id/SLR_OUTPUT_DIR 目录解析，文件名常量集中在 common/paths.py，不加 --sarif 开关 | Q002 |
| — | SARIF 写盘失败与 HTML 一致计入执行错误，退出码 2 | Q003 |
| — | 交付边界含测试与 SKILL.md/README 同步，不含 workflow 文件 | Q004 |
| ADR-0001 | 每发现类别一条规则（SLR001–SLR008）+ 三档 level：高置信门禁类 violation/sensitive/tostring_sensitive/analyze → error，规范类 tostring/unqualified/miss_comments → warning，低置信 low → note；tag 细节保留在 message 文本，ruleId 不随词典增删变化 | Q005 |
| — | [LLM] 行不进 SARIF；无法解析行跳过；失败文件写执行通知 | Q006 |
| — | partialFingerprints 用 ruleId+相对路径+内容哈希 | Q007 |
