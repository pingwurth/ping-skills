# DESIGN.md — 技法来源与设计决策（内部文档，非用户契约）

## 技法来源（Source → Taken → Changed）

| 来源 | 取了什么 | 改了什么 |
|---|---|---|
| mattpocock `grilling`（~/.agents/skills/grilling） | 设计树 + frontier 轮次制；每题编号+推荐答案+`---` 分隔；事实自查/决策问用户；frontier 清零后还需用户确认 shared understanding | frontier 从"模型当场判断"改为 dd.py 依 depends_on 纯图算法计算；问题落盘进台账（原版只活在对话里，"Every other grilling skill leaves the session in your head"） |
| mattpocock `domain-modeling`（grill-with-docs 的实际落盘方） | ADR 三重准入门（难逆转/无上下文会困惑/真实权衡）；NNNN-slug 编号；"一个 ADR 可以只有一段"；CONTEXT.md 术语表格式（`**术语**:` + `_Avoid_:`） | ADR 收进本技能的 docs/adr/ 与决策表联动（check 做 ADR↔文档三向对账）；术语表并入需求分析文档一节而非独立 CONTEXT.md（设计文档特性天然单特性作用域） |
| Meta muse-code `grill-and-record`（泄露存档） | Draft/Final 两态；已定决策立即落盘不攒批；未决显式标注；仅用户显式接受才转 Final；中断保全绝不自动回滚；遵循目标库既有文档位置 | Draft→Final 变为 Draft→Confirmed 且只能走 `dd.py confirm --because`（脚本门禁 + 审计留痕）；落盘对象从决策记录扩为两份文档 |
| Hermes `grill-me` v2.0.0 | 提问维度三分支（Understanding/Technical/Edge）+ Pitfalls 清单 | 扩为 12 个 dimension 枚举（+ui/data-model/api/compat/cache/nonfunc/release/ops），每个带跳过条件，与 q-add 校验、manifest 章节联动 |
| 本仓库 `sensors-analyze` | 轻协议风格：stdout 末行唯一 `next_step:`、日志走 --log、退出码契约（1=正常流转信号）、占位符禁令、人工确认关卡、`.agent/<skill>/` 工作目录、utils 的 stderr 重定向模式 | 无 — 协议风格整体沿用 |

grill-with-docs 原版"一行委托另一个 skill"的架构被其官方文档记载为不可靠（skill 委托 skill 常加载失败），故本技能把全部关键指令内联。

## 设计决策

- **按 feature 隔离台账（向后兼容旧 `ledger.json`）**：新台账存 `<repo>/.agent/design-doc-writer/features/<slug>.json`，`active` 记录当前活跃特性，支持 `--feature <slug>` 全局切换；同一特性重复 `init` 仍进入恢复模式绝不重置，不同特性独立隔离不互相锁死；存量单文件 `ledger.json` 无需迁移仍可无缝读写。
- **enabled 而非 required**：章节清单用 enabled 开关（manifest 可翻转），门禁只校验启用章节——项目形态差异（有无 UI/缓存/灰度）靠开关表达，不靠多套模板；小特性另提供 `--mode single` 轻量单文档模式（跳过 `analysis-doc`，只交付 `design.md`）。
- **H2 精确标题匹配**：章节完整性门禁以 `MANIFEST_DEFAULTS` 常量为单一事实源 + `test_templates.py` 断言模板文件同步，双保险防漂移；不用 HTML 注释标记（不污染用户文档）。
- **design 确认零 open 零 deferred（严格）**：延期问题要么答掉（`q-answer --answer`），要么裁剪掉（`q-answer --drop --reason` 归档进 IN/OUT，不再阻塞下游与门禁）。详细设计里藏未决决策是"谎言工厂"——写下的每个行为都没有隐藏分支。
- **frontier 动态计算、round 只是快照**：q-add 时记结构深度（排序展示用）；frontier 每次实时按 status 算（`answered`/`dropped` 均视为前置已决，重答/延期/裁剪会改变可问集合但 round 不变）。单轮超过 6 题给分批软提示（不强截）。
- **单一围栏解析 + 轻量代码堆砌 WARN**：`_parse_fences` 统一支撑围栏配平、标题/状态行隔离、顶层 mermaid 提取与非 mermaid 超长代码块 WARN（>15 行提醒硬约束 5）；外层 ```` ````markdown ```` 内嵌套的示例围栏不再误判；stdlib 无 mermaid 语法解析器，mmdc 仍留待后续。
- **kb.primary 是默认建议不是强制**：偏好序 `codegraph > repowise > knowledge-wiki > openwiki > pwiki > wiki > graphify` 只是缺省，SKILL.md 明示 LLM 可按问题性质改用任一可用源。
- **显式审计 `reopen` 通道**：`phase` 仍不可直接离开 `done`、`manifest` 仍锁定已确认文档，但经 `dd.py reopen --reason` 可显式解除锁定、原子回写文档状态行为 `Draft`（重开 `analysis` 时连锁降级已确认的 `design` 保持不变量），打通评审打回修订与回流改清单两个闭环。
- **命名/码值规范走 references 与调研面而非门禁**：markdown 表格里的标识符无法与目标库惯例可靠机械比对，误报会侵蚀门禁可信度，故 check 不校验命名，三件套代替——references/coding-standards.md 基线（write-time 指引 + SKILL.md 硬约束 9）、kb-scan 规范文档探测（覆盖 repo 根、`docs/` 及 `docs/` 非隐藏直接子目录，排除 `design`/`adr` 产出目录）与 `--standards` 登记（kb.standards_docs 入台账可断点续跑，手动项重扫保留；不参与 primary 评选）、question-dimensions 把命名惯例定性为"先查的事实"。
- **脚本级双阶段拷问（`design-grilling` + 防空过 `--reason`）**：`full` 模式在 `analysis-doc` 确认后强制进入 `design-grilling`，专门压测架构/接口/DB/缓存/非功能/并发边界（`stage=design`），`analysis-doc` 不再直通 `design-doc`；若逐维度自查确无新增设计问题，须向用户确认后通过 `dd.py phase design-doc --reason` 审计留痕放行（防空过）；`run_checks` 对 `design` 同样校验 `phase in (design-doc, done)` 堵死跳过 `design-grilling` 直走 `confirm` 的后门，同时兼容旧台账已在 `design-doc` 的存量场景；`--mode single` 保持单轮 `grilling → design-doc`。
- **`grill-with-docs` 缺失纪律内化与 `CONTEXT.md` 只读基线**：把 `domain-modeling` 四大主动拷问动作（术语挑刺 / 模糊词收紧 / 具象场景压测 / 代码现实对质）、`grilling` 动态扩树与非阻塞查事实、以及 `ADR-FORMAT.md` 七类标尺内化进契约文档；`kb-scan` 自动探测根 `CONTEXT.md` / `CONTEXT-MAP.md`（含解析仓库内相对 `.md` 链接）并支持 `--context` 手动登记，存入 `kb.context_docs` 作为只读挑刺基线；拍板术语仍落盘到 `requirements-analysis.md`「术语表」，严守硬约束 1 不改目标库根目录文件。

## 已知边界

- confirm 无法验证"用户真的说过确认"——与 sensors-analyze 的 `# CONFIRMED` 同信任级别：靠 SKILL.md 硬约束 + `--because` 审计留痕。
- openwiki 可用性只能靠 `kb-scan --openwiki` 自报（脚本无法探测 MCP），漏报只影响台账记录完整性，不挡流程。
- 复杂度估算是粗估（按箭头与端点 token 计数），只用于 WARN 提醒拆图。
