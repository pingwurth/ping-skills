---
name: ask-ping
description: 不确定该用哪个 ping-skills 技能或工作流时调用：按你当前的研发阶段与目标，直接指路到最合适的技能、先后顺序与前置条件。
disable-model-invocation: true
---

# Ask Ping — ping-skills 场景路由器

团队研发全流程技能较多，不确定现在该唤哪个、该按什么顺序衔接时，由本技能直接指路。

**硬规则**：当你要向用户说明某个技能的具体参数、退出码或建议跳过某一步时，先读取当前工作区/Agent 目录下该技能的 `SKILL.md` 再作答，绝不凭印象编造参数；本页摘要仅用于定位与排程。

## 一条主干交付流（仓库摸底 → 投产复盘）

1. **`knowledge-wiki`**（可选底座，但显著提准）— 新接仓库或老仓无底座时，零 LLM 生成入口索引、代码模板、公共设施清单与依赖台账；重点业务模块按需写知识卡片。
2. **`req-planner`** — 拿到原始 PRD 后，联动 `knowledge-wiki` 确定性算跨模块/跨仓影响面、做 PRD 漏洞强制评审、产出带依赖 DAG 的 `SF-01..` 拆解计划（广域重构走 Expand–Contract）。
3. **`design-doc-writer`** — 针对单个特性或 `SF-NN`，先做事实调研与知识卡关联，再逐轮拷问澄清，落盘带 mermaid 与门禁校验的需求分析 + 详细设计 + ADR（小型改动用 `--mode single`）。
4. **`code-skeleton-generator`** — 消费 Confirmed 详设，按模板起可编译骨架，过四道关卡（形态 → Checkstyle/ESLint → 编译 → Java ArchUnit / TS·Vue 深度模块与环检查）。小改动可跳过骨架直入实现。
5. **`code-implementer`** — 拆详设/需规原子义务账本、查基础设施复用、按批写业务代码 → **先双轮独立子代理业务复核** → 再 5 道门禁精修。
6. **`java-unit-test-generator` / `batch-unit-test-generator`** — 单个 Java 类用前者，分支多类用后者，生成 JUnit5 + Mockito 单测（快速起稿或 JaCoCo 覆盖率闭环）。
7. **多维审查闸门**（按需组合）：
   - `diff-review`：日常分支/PR/MR 逻辑缺陷、规范与 Fowler 坏味道审查（支持 `--spec <详设>`、`--fix`、`--comment`）；
   - `perf-security-review`：性能/N+1/SQL/通用安全/锁表 DDL/对外 API 破坏性变更（含 CI 退出码）；
   - `sensitive-log-review`：金融/银行 Java 敏感信息进日志合规审计；
   - `function-bug-finder`：盯死**单个**核心复杂函数做三轮深度找 bug。
8. **`pr`** — 提 PR / MR 前生成含最小可视化摘要、Before/After 实证与单双向门/爆炸半径的合并说明。
9. **测试、冒烟与投产**：
   - `test-case-generator`（需规 + 代码双轮复核出 Confirmed 用例）→ `smoke-tester`（测试环境 UI + HTTP 自动冒烟）→ `release-prep`（按 diff 维护 `RELEASE_TODO.md` 投产清单）。
10. **`/retro`** — 需求交付或踩坑会话结束后复盘 AI 工程环境：把机械失误沉淀进确定性规则/Hook/CI，把导航与文档短板补齐。

## 四条高频切入支线（On-ramps）

- **刚接老仓 / 问“改这张表或接口影响谁”** → `knowledge-wiki`
- **自动冒烟出现 FAIL，要定位根因并最小修复** → `bug-debugger`（专用于承接 `smoke-tester` FAIL；单测失败不用它）
- **存量代码变糊、想挑最值当的重构切口** → `/improve-codebase-architecture`（按 git 热点扫描浅模块，出离线 HTML 对比报告，选中后再移交 `design-doc-writer`）
- **盘点或核对业务代码中的埋点上报** → `sensors-analyze`

## 五组最易混淆的技能辨析

- **审查 4 选 1**：日常 PR/分支看逻辑与规范用 `diff-review`（带 `--spec` 可对拍需求）；单函数往死里挖用 `function-bug-finder`；性能/SQL/通用安全/DDL/API 破坏变更用 `perf-security-review`；金融 Java 敏感日志用 `sensitive-log-review`。
- **测试 4 选 1**：写 Java JUnit 单测（单类 `java-unit-test-generator`，多类 `batch-unit-test-generator`）；出人审+冒烟用功能用例文档用 `test-case-generator`；打真实测试环境跑 UI+HTTP 冒烟用 `smoke-tester`。
- **需求规划 vs 详细设计**：粗 PRD 算影响面、评漏洞、拆多个 SF 用 `req-planner`；单特性深挖交互/接口/库表/逻辑落详设用 `design-doc-writer`。
- **骨架 vs 实现**：先卡死类结构/分层/编码规矩用 `code-skeleton-generator`；填业务实现并过双轮义务复核用 `code-implementer`。
- **架构体检 vs 知识库**：摸清现状结构与依赖建底座用 `knowledge-wiki`；找过度分层/浅模块/难测耦团并对比重构方案用 `/improve-codebase-architecture`。

## 上下文卫生提示

- 协议脚本技能（`req-planner`、`design-doc-writer`、`code-skeleton-generator`、`code-implementer`、`test-case-generator`、`smoke-tester`、`bug-debugger`、`release-prep`）均以 `<WORKSPACE>/docs/agentspace/<skill>/` 台账原子记录进度；**跨大阶段切换直接新开会话**，靠 `status` 断点续跑，不要在退化的长上下文里硬扛。
- 显式手动命令（`/ask-ping`、`/improve-codebase-architecture`、`/retro`）仅在用户输入 `/<名>` 时加载，不占日常会话上下文。

## 如何回复用户

1. 听完用户当前处境（若信息太模糊，先用 1–2 个聚焦问题确认目标与已有产物）。
2. 直接给出：
   - **推荐技能与先后顺序**（不堆用不上的环节）；
   - **怎么唤起**（自然语言话术或 `/命令`）；
   - **前置准备**（如是否需要 Confirmed 文档、测试环境 `env.json` 或 `codegraph` 索引）；
   - 如需跨会话切换，提醒何时开新窗。
3. 指路完毕停下等用户拍板，不越权直接启动重流程。
