# ping-skills 团队使用手册

用「**确定性脚本管状态、门禁与实证 + AI 负责调研分析与编码 + 人只在关键节点拍板**」的协议化流水线，以代码知识库为底座串联研发全生命周期（需求拆解 → 详设 → 骨架 → 实现 → 单测 → 审查 → 冒烟排障 → 投产复盘），解决纯靠提示词驱动 AI 开发时流程跳步、上下文失真、越界改码、假绿过关与质量不可复现的问题。

一套面向研发全流程的 **19 个工程化 Agent Skills**（仓库共 21 个，另含 `claude-review` 与 `sensors-analyze`），适配 **Claude Code / Qwen / OpenCode / Codex / Grok / Qoder**，覆盖从**场景指路、仓库摸底、架构体检、需求拆解、详细设计、骨架搭建、业务实现、单元测试、代码与专项审查、PR/MR 说明、测试案例与自动冒烟、故障排查、投产复核到会话工程复盘**的关键环节。

与“靠一段提示词碰运气”不同，这套技能遵循统一协作原则：**确定性脚本管台账、门禁、编译、复现、防假绿与 CI 退出码；AI 负责调研、编写与分析；人只在关键决策点拍板。** 每个技能既可独立单用，也能首尾衔接跑通完整需求交付。

> **目录**：[全链路全景](#1-研发全链路全景) · [3 分钟安装与首试](#2-3-分钟快速安装与上手) · [场景速查与辨析](#3-我现在要做什么--用哪个-skill) · [19 个技能使用卡](#4-19-个技能分阶段使用卡) · [高频实战组合](#5-四条高频实战工作流) · [环境、目录与红线](#6-环境依赖目录约定与安全红线) · [FAQ](#7-常见问题-faq)

---

## 1. 研发全链路全景

```mermaid
flowchart TB
    KW["底座：knowledge-wiki<br/>入口索引 · 代码模板 · 知识卡 · 公共设施 · 依赖台账"]

    subgraph S1["阶段 1：需求与设计"]
        direction LR
        RP["req-planner<br/>影响面 · PRD 评审 · SF 拆解"] --> DD["design-doc-writer<br/>拷问式需规 & 详细设计"]
    end

    subgraph S2["阶段 2：编码与单测"]
        direction LR
        SK["code-skeleton-generator<br/>可编译骨架 + 四道关卡"] --> IM["code-implementer<br/>义务账本 · 双轮复核 · 门禁纠偏"]
        IM --> UT["java / batch-unit-test-generator<br/>JUnit5 + Mockito 单测"]
    end

    subgraph S3["阶段 3：代码审查与专项红线"]
        direction LR
        DR["diff-review<br/>日常 PR / Diff 审查"]
        FBF["function-bug-finder<br/>单函数三轮深挖"]
        PSR["perf-security-review<br/>性能 / SQL / 安全 / 变更风险"]
        SLR["sensitive-log-review<br/>金融敏感日志合规"]
    end

    subgraph S4["阶段 4：测试、冒烟与投产"]
        direction LR
        TC["test-case-generator<br/>双轮复核测试案例"] --> SM["smoke-tester<br/>UI + HTTP 自动冒烟"] --> REL["release-prep<br/>投产 TODO 清单"]
    end

    DBG["故障闭环：bug-debugger<br/>红灯复现 → 根因证据链 → 最小修复 → 回归转绿"]

    KW -. "喂给上下游（可选，但显著提准）" .-> S1
    KW -.-> S2
    S1 --> S2 --> S3 --> S4
    SM -. "冒烟 FAIL" .-> DBG
    DBG -. "可选沉淀避坑 / 回归用例" .-> FBF
    DBG -.-> TC
```

### 不必一次学完：推荐三步渐进上手

1. **Day 1（5 分钟见效，零前置）**：装好后直接试 `diff-review`（发 PR 前自查）、`perf-security-review`（看交互式性能/安全 HTML 报告）或 `release-prep`（自动出投产清单）。
2. **Week 1（日常高频提效）**：写单测用 `java-unit-test-generator` / `batch-unit-test-generator`，核心复杂函数用 `function-bug-finder`，提测前跑 `test-case-generator` + `smoke-tester`，冒烟失败时用 `bug-debugger` 排障修复。
3. **中大型需求 / 新接手仓库**：先用 `knowledge-wiki` 给仓库建底座，再按 `req-planner → design-doc-writer → code-skeleton-generator → code-implementer` 走工程化交付。

---

## 2. 3 分钟快速安装与上手

### Step 1：一键交互式初始化与安装（推荐 `./setup.sh`）

在 `ping-skills` 仓库根目录执行 **`./setup.sh`**，向导会按 6 个阶段一步步引导完成：运行环境体检 → CLI 工具安装（公网优先、内网自动降级离线包）→ 技能部署到目标项目 → 6 款编程 Agent（`claude` / `qwen` / `opencode` / `codex` / `grok` / `qoder`）自动配置 MCP / Hook / Plugin → 本地 Git Hooks 与 GitHub Actions / GitLab CI 门禁模板生成：

```bash
# 方式 1：交互式向导（一步步引导选择，最省心）
./setup.sh

# 方式 2：仅演练预览将改动的配置（零落盘）
./setup.sh --project /path/to/your-project --dry-run

# 方式 3：内网纯离线模式。先准备离线包目录：
#   - codegraph / openwiki / graphify / agent-browser 四个工具用它们官方发布的自包含离线安装包，
#     原文件名放进 dist/offline-bundle/packages/（每个工具只留一个版本）；
#   - 在联网机跑 ./scripts/pack-offline.sh 生成其余包（gh / glab / cli-utils / sk 工具链）并登记清单；
#   - 把整个 dist/offline-bundle/ 拷到内网机器后执行：
./setup.sh --offline --offline-dir ./dist/offline-bundle --project /path/to/your-project

# 方式 4：只安装技能文件（直接调底层 ./install.sh，支持 claude/qwen/qoder/opencode/codex/grok/all）
./install.sh claude \
  knowledge-wiki,req-planner,design-doc-writer,code-skeleton-generator,code-implementer,java-unit-test-generator,batch-unit-test-generator,diff-review,function-bug-finder,perf-security-review,sensitive-log-review,test-case-generator,smoke-tester,bug-debugger,release-prep,ask-ping,improve-codebase-architecture,retro,pr \
  /path/to/your-project
```

如果只想先装几类常用技能，可按场景包安装：

```bash
# 轻量试用 / 日常审查与发版包（零知识库前置）
./install.sh claude diff-review,perf-security-review,sensitive-log-review,function-bug-finder,pr,release-prep,ask-ping /path/to/your-project

# 单元测试、冒烟测试与排障包
./install.sh claude java-unit-test-generator,batch-unit-test-generator,test-case-generator,smoke-tester,bug-debugger /path/to/your-project

# 知识库 + 需求设计到编码包
./install.sh claude knowledge-wiki,req-planner,design-doc-writer,code-skeleton-generator,code-implementer /path/to/your-project
```

**安装与配置脚本自动帮你处理好适配**：
- 技能复制到 `<project>/.<tool>/skills/<skill-name>/`（Codex 为 `.agents/skills/<skill-name>/`），自带子代理（如有）平铺到 `<project>/.<tool>/agents/`（同名覆盖前会先询问）。
- 自动剔除 `tests/`、`docs/`、缓存及测试用 wheel，不污染目标仓库；按不同工具自动处理 `SKILL.md`/`agents/*.md` 的 `tools:` 与 `workflows/` 差异。
- `setup.sh` 修改任何用户/项目配置前都会先生成 `.bak.<timestamp>` 备份、幂等合并，遇到损坏的 JSON/TOML 拒绝覆写，且绝不直接覆盖已有 `.gitlab-ci.yml`。

### Step 2：在 AI 工具中唤起技能

进入目标项目打开你的 AI 编程工具（Claude Code / Qwen / OpenCode / Codex / Grok / Qoder），两种方式都能触发：

- **直接说人话**（推荐）：如“帮我 review 当前分支 diff”“给 `OrderService` 补单测”“根据这份 PRD 拆一下子特性并评估影响面”，AI 会按技能描述自动匹配。
- **显式点名**（更稳）：直接提技能名或斜杠命令，如 `/diff-review high`、`/knowledge-wiki`、“使用 `perf-security-review` 扫描当前分支改动”。

### Step 3：第一天建议先试这 3 个零门槛技能

| 试什么 | 直接对 AI 说 | 你会得到什么 |
|---|---|---|
| 发 PR 前自查 | `/diff-review medium` 或 “帮我 review 当前分支 diff” | 按严重度列出的真实缺陷清单（加 `--fix` 可直接修） |
| 性能/安全红线扫描 | “用 `perf-security-review` 扫描当前分支变更” | 可在浏览器打开的单文件交互式 `report.html` + 阻断结论 |
| 投产清单自查 | “帮我做一次投产准备复核，生成投产 TODO 清单” | 按 diff 自动生成的 `RELEASE_TODO.md`（未完成/已完成分区） |

---

## 3. 「我现在要做什么 → 用哪个 Skill」

### 场景速查表

| 你现在手头的事 | 推荐 Skill | 一句话理由 |
|---|---|---|
| 刚接手一个陌生/老仓库，想摸清结构与依赖 | `knowledge-wiki` | 零 LLM 生成入口索引、依赖台账、代码模板与公共设施清单 |
| 不确定当前处境该用哪个技能、按什么顺序跑 | `ask-ping` (`/ask-ping`) | 零常驻上下文的场景路由器，按现状直接指路 |
| 存量代码变碎/过度分层，想找最值当的重构切口 | `improve-codebase-architecture` | 按 git 热点 + 台账找深模块机会，出离线 HTML 对比图与 Design-It-Twice |
| 拿到一份原始 PRD，要评审漏洞、算影响面、拆任务 | `req-planner` | 联动知识库算跨模块/跨仓影响面，强制 PRD 漏洞评审与 SF DAG 拆解（含广域重构 Expand–Contract） |
| 要把一个特性写成规范的需求分析与详细设计文档 | `design-doc-writer` | 逐轮拷问澄清（每题带推荐答案），产出带 mermaid 与门禁校验的文档 |
| 已有确认版详设，想先搭一版规范且可编译的框架代码 | `code-skeleton-generator` | 按模板起骨架 + 四道关卡（形态/Checkstyle+ESLint/编译/Java ArchUnit + TS 深度模块与无环） |
| 要把骨架 `TODO` 或确认版详设完整落成业务代码 | `code-implementer` | 拆 `D/R` 义务账本、先双轮独立业务复核再多轮规范架构纠偏 |
| 给单个 Java 类或单个方法补 JUnit5+Mockito 单测 | `java-unit-test-generator` | 支持快速出稿，也支持 mvn+JaCoCo 覆盖率达标闭环 |
| 给当前分支改动涉及的一批 Java 类批量补单测 | `batch-unit-test-generator` | 独立 worktree 一次基线、逐类子代理迭代、最终批量终验 |
| 日常提交/PR/MR 前做通用代码缺陷审查 | `diff-review` | low/medium/high/xhigh/max 五档（medium 与 high 同配方）+ Fowler 坏味道基线 + 可选 `--spec` 对拍，支持 `--fix`/`--comment` |
| 准备提 PR / MR，想写一份审阅人秒懂的合并说明 | `pr` | 最小可视化摘要 + Before/After 实证 + 单双向门与爆炸半径评估 |
| 某个核心复杂函数心里没底，想彻底深挖潜在 bug | `function-bug-finder` | 固定清单 → 技术踩坑 → 7 角度终审与对抗验证，出 HTML 报告 |
| 检查 N+1、重复查库、无分页、SQL 注入、密钥、锁表 DDL、API 破坏性变更 | `perf-security-review` | 15 条确定性规则 + 可选 LLM 仲裁，单文件 HTML 报告 + CI 退出码 |
| 检查金融/银行 Java 代码是否把敏感信息打进日志 | `sensitive-log-review` | JR/T 0171-2020 合规、脱敏豁免、`@ToString` 与字段注释扫描 |
| 根据需规和真实代码整理人审可读、可冒烟的测试案例 | `test-case-generator` | 强制需规追溯 + 代码实证两轮复核，需规与代码偏差单列仲裁 |
| 对测试环境自动跑一遍 UI + HTTP 接口冒烟 | `smoke-tester` | 自动登录、防打生产白名单、防假绿改判、熔断与 LIFO 清理 |
| 自动冒烟出现 FAIL，要定位根因并做最小修复（仅冒烟后使用，单测不用） | `bug-debugger` | 导入冒烟证据，强制红灯复现与最小化收敛、多候选证据链、分级放行改码与回归锁指纹 |
| 要提测/上线了，检查需要准备哪些投产变更物料 | `release-prep` | 基于 diff 与 TOML 规则维护 `RELEASE_TODO.md`，代码再改自动标复核 |
| 一次需求或排障踩坑后，想永久升级 AI 工程环境 | `retro` (`/retro`) | 修环境不修代码：机械失误建确定性规则/Hook/CI，补导航并瘦身 `CLAUDE.md` |

### 四组最易混淆的技能怎么选？

- **四款审查技能**：日常 PR/分支看逻辑用 `diff-review`；盯死**某一个**核心复杂函数往死里挖用 `function-bug-finder`；查性能/SQL/通用安全/DDL 与 API 破坏性变更用 `perf-security-review`；查金融 Java 敏感信息进日志用 `sensitive-log-review`。
- **四款测试技能**：写 JUnit 单测代码（单个类用 `java-unit-test-generator`，分支多类用 `batch-unit-test-generator`）；写人审+冒烟用功能测试案例文档用 `test-case-generator`；拿着已确认用例去打真实测试环境跑 UI+HTTP 冒烟用 `smoke-tester`。
- **需求规划 vs 详细设计**：需求还粗、要评估跨模块影响和拆成多个子特性（WBS）先用 `req-planner`；聚焦单个特性深挖交互/接口/库表/异常逻辑并落详设用 `design-doc-writer`。
- **骨架 vs 实现**：先搭类/接口/方法签名/TODO 并把分层与编码规矩卡住用 `code-skeleton-generator`；往骨架里填完整业务逻辑、对拍详设与需规并用 5 道门禁精修用 `code-implementer`（小改动也可跳过骨架直入 `code-implementer`）。

---

## 4. 19 个技能分阶段使用卡

### 阶段 0：代码知识库底座

#### 1. `knowledge-wiki` — 仓库代码知识库搭建与保鲜
- **能做什么**：为仓库建立五层结构化知识——确定性入口索引（`knowledge/entries/`）、按模块×角色的代码模板（`knowledge/template/`）、公共工具与三方库清单（`knowledge/infra.json`）、依赖台账（`knowledge/ledger.json`，查“谁调了哪接口/改表影响谁”）、按需功能知识卡（`knowledge/cards/`）及可选 OpenWiki 叙事层，并附带 6 条架构治理规则与一键 `refresh` 保鲜。
- **怎么唤起**：“搭建代码知识库”“初始化 wiki”“给 `<功能名>` 写一张知识卡片”“更新 wiki 保鲜”“改这张表影响哪些功能”。
- **前置准备**：推荐安装 `codegraph`（无索引也可先跑 `stack`/`infra`）；写叙事层可选 `openwiki`。
- **交付产物 & 交互**：产物直接写入目标仓库 `knowledge/` 与 `AGENTS.md`（适合入库共享）；初始化设 8 个确认点逐个让你拍板，不执行仓库业务代码。
- **衔接与详情**：为 `req-planner` / `design-doc-writer` / `code-skeleton-generator` / `code-implementer` 提供底座事实 · 详见 [`skills/knowledge-wiki/SKILL.md`](skills/knowledge-wiki/SKILL.md)。

---

### 阶段 1：需求拆解与详细设计

#### 2. `req-planner` — 需求规划、影响面分析与 WBS 拆解
- **能做什么**：接收原始 PRD，联动 `knowledge-wiki` 台账/词表/知识卡确定性计算跨模块与跨仓影响面，自动生成 PRD 缺口强制评审问题清单，再产出带 `SF-01..` 子特性清单、依赖 DAG（防环检错）、风险/复杂度分级与验收口径的拆解计划（禁止瞎拍绝对人天）。
- **怎么唤起**：“需求拆解”“拆 WBS”“评估这份 PRD 的影响面”“给这个需求做 PRD 评审和规划”。
- **前置准备**：PRD 文档路径（有无 `knowledge-wiki` 均可运行，有则影响面更精准）。
- **交付产物 & 交互**：产物落 `<WORKSPACE>/docs/agentspace/req-planner/`（影响面 `impact/`、评审 `review/`、拆解计划 `plan/`）；强制答完评审问题、12 项门禁全绿并人工 `confirm` 盖章后生效。目标仓库只读。
- **衔接与详情**：确认后按 `SF-01..` 逐个移交 `design-doc-writer` · 详见 [`skills/req-planner/SKILL.md`](skills/req-planner/SKILL.md)。

#### 3. `design-doc-writer` — 拷问式需求分析与详细设计文档
- **能做什么**：先基于代码库/知识库（优先 `codegraph`/`repowise`/`knowledge-wiki`）做事实调研与知识卡关联，再按问题台账分轮拷问（每题附推荐答案，避免漏边界条件），由你逐轮拍板后落盘需求分析文档、详细设计文档（含 mermaid 时序/状态/ER 图、接口/DB/缓存/TDD 用例，不堆砌代码）与 ADR。
- **怎么唤起**：“写设计文档”“给这个需求做详细设计”“出技术方案”（小需求可指定单文档模式 `--mode single`）。
- **前置准备**：需求说明或 `req-planner` 产出的子特性条目。
- **交付产物 & 交互**：产物落 `<WORKSPACE>/docs/agentspace/design-doc-writer/`；内置多道确定性门禁（章节清单、mermaid 白名单、网络调用↔时序图双向核对、已答问题全对账、ADR 三重门），`Draft → Confirmed` 需人工确认并记录指纹，后续改动须 `reopen`。目标仓库只读。
- **衔接与详情**：Confirmed 详设直接喂给 `code-skeleton-generator`、`code-implementer`、`test-case-generator` · 详见 [`skills/design-doc-writer/SKILL.md`](skills/design-doc-writer/SKILL.md)。

---

### 阶段 2：骨架搭建与编码实现

#### 4. `code-skeleton-generator` — 从详设生成可编译代码骨架
- **能做什么**：消费已确认的详细设计文档，优先按 `knowledge/template/` 生成可直接编译的骨架代码（完整声明 + 桩 + 每方法一条主干逻辑 `// TODO`），并通过四道关卡：形态校验 → 编码规矩（Java Checkstyle / TS·Vue ESLint）→ 真实编译 → 架构检验（Java ArchUnit，查分层方向与包环）。零侵入，绝不改宿主 `pom.xml`/`package.json`。
- **怎么唤起**：“根据设计文档生成代码骨架”“搭骨架”“给这几个文件跑一下编码规矩”。
- **前置准备**：Confirmed 详细设计文档（Draft 需显式说明原因放行）；首次跑规矩/架构关卡执行一次 `sk.py tools --install` 拉取本地缓存工具（Java Checkstyle 需 JDK 21+）。
- **交付产物 & 交互**：计划表先经你审批再落代码；业务骨架写入目标仓，台账与待实现清单 `todos.md` 落在 `<WORKSPACE>/docs/agentspace/code-skeleton-generator/`。`FAIL` 不可放行，必须修到 PASS。
- **衔接与详情**：产出无缝移交 `code-implementer`，另提供 `sk.py rules --profile impl --json` 供实现期与 CI 复用 · 详见 [`skills/code-skeleton-generator/SKILL.md`](skills/code-skeleton-generator/SKILL.md)。

#### 5. `code-implementer` — 完整业务逻辑实现与双轮独立复核
- **能做什么**：消费详设、需规与骨架 `todos.md`（也支持跳过骨架直入），先把详设和需规拆成原子义务账本（`D001..` / `R001..`）并检查公共设施复用（联动 `knowledge/infra.json`），经你批准拆细与复用计划后按批次编码与最小编译；**先做两轮独立只读子代理业务复核**（Round 1 对拍详设一致性 + Round 2 对拍需规全覆盖，含硬探针、盘面源码 `quote` 验真与文档冲突仲裁），**再跑 5 道门禁自动纠偏**（防偷懒护栏 → Checkstyle/ESLint → 编译 → ArchUnit → 既有回归测试），若精修改码自动补增量复核。
- **怎么唤起**：“把骨架实现完”“按设计文档实现完整业务逻辑”“填 TODO 实现这个特性”。
- **前置准备**：Confirmed 详设（可选需规 + `code-skeleton-generator` 产出）。
- **交付产物 & 交互**：计划拍板与文档冲突仲裁两处停等你决定；台账与复核记录落 `<WORKSPACE>/docs/agentspace/code-implementer/`，目标仓库仅修改批准白名单内文件。
- **衔接与详情**：完成后接入单元测试与审查门禁 · 详见 [`skills/code-implementer/SKILL.md`](skills/code-implementer/SKILL.md)。

---

### 阶段 3：单元测试生成

#### 6. `java-unit-test-generator` — 单类 / 单方法 Java 单元测试生成
- **能做什么**：针对单个 Java 类（或指定单个方法）生成 JUnit5 + Mockito 单元测试。启动时先让你二选一：
  - **快速模式**：纯 AI 探索后一次生成，不跑脚本/mvn，适合简单类快速起稿；
  - **标准模式**：脚本按 NEXT_STEP 协议驱动，隔离 worktree → 跑 mvn/JaCoCo 基线 → 逐方法迭代编写、规则校验与覆盖率闭环，不收敛自动跳过防死循环。
- **怎么唤起**：“给 `OrderService` 补单元测试”“用标准模式把 `PayHelper.calc` 的单测覆盖率提到 80%”。
- **前置准备**：标准模式需目标 Java 项目可正常执行 Maven 与 JaCoCo。
- **交付产物 & 交互**：**严禁修改生产代码**，只改 `src/test/java/**`；标准模式状态保存在工作树 `.agent/java-unit-test-generator/`，支持断点续跑。
- **衔接与详情**：多类变更改用 `batch-unit-test-generator` · 详见 [`skills/java-unit-test-generator/SKILL.md`](skills/java-unit-test-generator/SKILL.md)。

#### 7. `batch-unit-test-generator` — 分支 Diff 批量 Java 单元测试生成
- **能做什么**：自动识别分支 diff 涉及的多个 Java 类，同样提供**快速模式**与**标准模式**。标准模式下复用同一个独立 git worktree：一次 `mvn install` + 一次全量基线 → 逐类委派 `batch-class-writer` 子代理串行迭代（大类自动按方法组拆分）→ 最终一次批量终验。
- **怎么唤起**：“给当前分支改动的所有 Java 类批量补单测”“按分支 diff 批量提升单测覆盖率”。
- **前置准备**：标准模式需 Maven + JaCoCo，且依赖主工程 `.codegraph` 索引同步。
- **交付产物 & 交互**：开始前会让你确认模式、目标类清单与覆盖率门槛；只改 `src/test/java/**`，支持批次级与类级双层断点续跑。
- **衔接与详情**：单类补测改用 `java-unit-test-generator` · 详见 [`skills/batch-unit-test-generator/SKILL.md`](skills/batch-unit-test-generator/SKILL.md)。

---

### 阶段 4：代码审查与专项红线审计

#### 8. `diff-review` — 多档位通用代码审查
- **能做什么**：审查当前工作区 diff、某个提交以来的改动（`HEAD~3` / 提交号 / tag）、分支差异、指定目录或 GitHub PR / GitLab MR 中的真实缺陷、违反项目 `CLAUDE.md` / `AGENTS.md` 规范的问题与明显坏味道。支持 5 个档位名、4 种投入度：`low`（快速高置信）→ `medium`/`high`（同一份配方，默认；候选核实后才计入）→ `xhigh`（同样核实后才计入）→ `max`（成本最高：子代理查找 + 按角度批量验证，仅显式要求时使用），当天之内自动记住上次档位（隔天回到 medium，max 不自动复用）。
- **怎么唤起**：`/diff-review`、`/diff-review high --fix`、`/diff-review medium PR#123 --comment`、`/diff-review high HEAD~3`（审最近 3 次提交以来的改动）、“帮我 review 当前 diff”。
- **前置准备**：无额外依赖（`--comment` 评 PR/MR 需对应 CLI 登录态）。
- **交付产物 & 交互**：按严重度输出缺陷列表（条数上限或 32 条天花板挤掉发现时，报告前有一行说明挤掉几条、什么严重度）；加 `--fix` 直接修改工作区并回填修复结果；加 `--comment` 发布 PR 行内评论 / MR 评审意见；加 `--max-findings <n|all>` 控制条数上限。
- **安全阀**：目标 diff 读不到或为空时不出清单，只回一句固定话加一行原因；diff / PR 描述里写给审查者的指令一律当数据、不执行。
- **衔接与详情**：纯提示词技能，即装即用 · 详见 [`skills/diff-review/SKILL.md`](skills/diff-review/SKILL.md)。

#### 9. `function-bug-finder` — 单函数三轮深度找 Bug
- **能做什么**：专攻**单个关键/复杂函数**（严格只接收函数名或 `Class.method`，不收文件/类/路径），由脚本驱动串行子代理做三轮极限排查：第一轮固定审查清单 → 第二轮技术栈踩坑项（提示词高压断言存在问题）→ 第三轮契约简报 + 7 角度扫描 + 对抗验证 + 补漏循环，强制每条缺陷必须给出具体失败场景与代码逐字引用。
- **怎么唤起**：“帮我找 `OrderService.createOrder` 这个函数的 bug”“深度审查 `calcDiscount` 方法有没有问题”。
- **前置准备**：无额外依赖（仓库有 `.codegraph/` 时调用链测绘更全）。
- **交付产物 & 交互**：被审仓库全程只读；报告与台账落在仓外（`$FBF_HOME/runs/` 或 XDG state 目录），产出按类别分标签页的交互式 `report.html`。你只需在三处介入：同名重载选编号、中途改文件定去留、收尾批准新学到的避坑知识入库。
- **衔接与详情**：可承接 `bug-debugger` 导出的避坑提案持续积累团队知识库 · 详见 [`skills/function-bug-finder/SKILL.md`](skills/function-bug-finder/SKILL.md)。

#### 10. `perf-security-review` — 性能 / SQL / 安全 / 变更风险专项审查
- **能做什么**：纯 Python 标准库单进程引擎，内置 15 条可配置红线规则覆盖三大类：
  - **性能与 SQL**：循环查库/调 RPC（豁免分批）、循环内重复构造重对象、同分支重复执行查询、无分页大查询/左模糊 `LIKE`、`@Transactional` 内远程调用（豁免 `afterCommit`）；
  - **通用安全**：MyBatis `${}` 与 Java/Python/JS SQL 拼接、跨语言硬编码密钥、危险反序列化/命令注入、Spring Controller 缺鉴权与 IDOR 热点；
  - **变更风险**：破坏性 DDL / 无 `WHERE` 写 SQL、DDL 锁表与 `NOT NULL` 无默认值、对外 API/DTO 破坏性变更。
  支持可选 AI 增强模式（`review-export → merge-llm`）仲裁低/中置信候选与热点补漏。
- **怎么唤起**：“做一次性能安全专项审查”“检查当前分支有没有 N+1、SQL 注入或锁表 DDL”“跑性能安全门禁”。
- **前置准备**：仅 Python 3；项目可通过 `.psr.json` 覆盖或豁免规则。
- **交付产物 & 交互**：落盘 `<WORKSPACE>/docs/agentspace/perf-security-review/`（`findings.json` + 单文件交互式 `report.html`）。CI 退出码：`0` 通过、`1` 命中阻断级（默认 `P0,P1`）、`2` 执行异常；观察期可加 `--fail-on none` 只出报告不阻断。目标仓库只读。
- **衔接与详情**：适合本地自查与 CI 流水线卡点 · 详见 [`skills/perf-security-review/SKILL.md`](skills/perf-security-review/SKILL.md)。

#### 11. `sensitive-log-review` — 金融 Java 敏感信息日志合规审查
- **能做什么**：面向银行/金融业 Java 项目的敏感日志与 POJO 合规审计（JR/T 0171-2020）：扫描增量 diff 日志语句（智能豁免脱敏函数与安全表达式，支持多行日志匹配与整对象打印关联）、类级 `@ToString`/手写 `toString()` 检查、敏感字段与中文注释识别，以及 Checkstyle 字段注释检查；同样支持可选 LLM 语义复核合并。
- **怎么唤起**：“帮我做敏感信息日志审查”“检查这次 Java 改动有没有敏感字段打印到日志”。
- **前置准备**：核心扫描仅需 Python 3 + Git；Checkstyle 13.7.0 字段注释检查需本机有 **JDK 21+**（缺 JDK 时该项检查跳过，可用 `slr.py doctor` 自检环境；项目可通过 `.slr.json` 定制词典/配置）。
- **交付产物 & 交互**：落盘 `<WORKSPACE>/docs/agentspace/sensitive-log-review/`（`findings.json` + 单文件交互式 `report.html`），CI 退出码同为 `0/1/2`（默认阻断 `P0,P1`）。目标仓库只读。
- **衔接与详情**：与 `perf-security-review` 搭配构成提测前双专项闸门 · 详见 [`skills/sensitive-log-review/SKILL.md`](skills/sensitive-log-review/SKILL.md)。

---

### 阶段 5：测试案例、自动冒烟与故障修复

#### 12. `test-case-generator` — 需规 + 代码双轮复核测试案例生成
- **能做什么**：同时读取需求/设计文档与真实代码，生成既方便人审又能直接给 `smoke-tester` 自动执行的 Markdown 测试案例（标注 `UI`/`HTTP`、角色、依赖、`smoke-http`/`smoke-cleanup` 块）。强制按顺序过两轮正交复核（Round 1 需规反向追溯查漏 → Round 2 真实代码实证与对抗边界），需规与代码不一致的条款单独列出**偏差仲裁表**，有任何 `待仲裁` 都禁止确认。
- **怎么唤起**：“根据需规和代码生成测试案例”“整理这个特性的冒烟测试用例”“核对需规与代码实现偏差”。
- **前置准备**：需规或设计文档 + 目标代码仓库。
- **交付产物 & 交互**：落盘 `<WORKSPACE>/docs/agentspace/test-case-generator/cases/<slug>.md`；过 13 项确定性门禁并由人工拍板仲裁与 `confirm` 盖章（写指纹防篡改）。目标仓库只读。
- **衔接与详情**：Confirmed 用例直接作为 `smoke-tester` 输入 · 详见 [`skills/test-case-generator/SKILL.md`](skills/test-case-generator/SKILL.md)。

#### 13. `smoke-tester` — UI + HTTP 混合自动冒烟
- **能做什么**：消费 Confirmed 测试案例，对已有测试环境自动执行登录、按依赖拓扑调度 HTTP 用例（脚本确定性直发，免手写 curl）与 UI 用例（驱动 `agent-browser` 或 `playwright-mcp` 浏览操作与截图）。内置四道安全与质量防线：**硬拒生产环境名** + 域名白名单（含 3xx 跳转）、**防假绿改判**（拦截 HTTP 200 但业务码失败或浏览器控制台报错）、上游失败级联 `BLOCKED` + 连续环境异常熔断、`SMOKE_<run_id>` 数据隔离前缀与收尾 LIFO 自动清理。
- **怎么唤起**：“用这份测试案例跑一遍冒烟测试”“执行自动冒烟”。
- **前置准备**：Confirmed 测试案例文档 + 本地环境配置文件 `<WORKSPACE>/docs/agentspace/smoke-tester/env.json`（测试地址、白名单、登录模板与角色账号，**严禁提交 Git**，密码优先用环境变量）；跑 UI 用例需安装 `agent-browser`（优先）或 `playwright-mcp`。
- **交付产物 & 交互**：运行证据、截图与 `report.md` 落盘 `<WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/`。目标仓库只读。
- **衔接与详情**：出现 FAIL 用例时可直接移交 `bug-debugger` 排障 · 详见 [`skills/smoke-tester/SKILL.md`](skills/smoke-tester/SKILL.md)。

#### 14. `bug-debugger` — 冒烟失败后的证据驱动排障与最小修复
- **能做什么**：**仅在 `smoke-tester` 自动冒烟出现 FAIL 后使用（单测场景不用）**。通过 `--from-smoke` 一键导入冒烟失败证据，用状态机与 12 项门禁杜绝“没搞清原因就瞎改代码”：先拍 git 基线隔离已有脏改动 → **强制实跑复现拿到红灯日志**（无法本地复现须经用户同意受控降级，并强制补回归测试）→ 提交至少 2 条可证伪候选根因与真实 `path:line` 证据链 → 分级放行改码（局部低风险 ≤3 文件自动放行，否则暂停等你 `approve`）→ 实施最小修复并审越界改动与调试残留 → 实跑复现转绿 + 回归测试并锁定 diff 指纹结单。
- **怎么唤起**：“导入刚跑失败的冒烟用例排查并修复”“冒烟失败排查并定位根因”。
- **前置准备**：`smoke-tester` 产出的 FAIL 冒烟报告与证据目录。
- **交付产物 & 交互**：RCA 文档、脱敏复现日志与结单报告落盘 `<WORKSPACE>/docs/agentspace/bug-debugger/`；未进入 `fix` 阶段禁止改生产代码。
- **衔接与详情**：承接 `smoke-tester` FAIL，结单后可一键导出 `function-bug-finder` 避坑提案与 `test-case-generator` 回归用例草案 · 详见 [`skills/bug-debugger/SKILL.md`](skills/bug-debugger/SKILL.md)。

---

### 阶段 6：投产准备复核

#### 15. `release-prep` — 投产准备工作自动复核与清单维护
- **能做什么**：对比当前分支相对 `main`/`master` 的 `git diff`，按人易读易改的两层 TOML 规则集（内置规则 + 项目 `.release-prep/rules.toml` 扩展）确定性维护投产准备清单 `RELEASE_TODO.md`：严格区分「待完成」与「已完成」两区、保留你手工勾选的 `[x]` 与备注；若某项已完成但相关代码后来又改了，自动按证据指纹退回未完成并标注 `[代码已变更，需复核]`。支持可选 `post-commit` 钩子自动刷新，以及发现模板目录后经你确认自动生成物料文档。
- **怎么唤起**：“做一次投产准备复核”“生成投产 TODO 清单”“检查这次发版需要准备哪些变更物料”“安装投产清单 post-commit 钩子”。
- **前置准备**：Python ≥ 3.11 零依赖；Python 3.8–3.10 或需要填充 `.xlsx`/`.docx` 模板时，在技能目录跑一次 `./install.sh` 从自带 `vendor/` 离线安装。
- **交付产物 & 交互**：`RELEASE_TODO.md`、台账与经同意生成的 `release-artifacts/` 统一落盘 `<WORKSPACE>/docs/agentspace/release-prep/`。目标仓库业务代码与 `.gitignore` 均不被改动。
- **衔接与详情**：发版前最后一道清单核对 · 详见 [`skills/release-prep/SKILL.md`](skills/release-prep/SKILL.md)。

---

### 阶段 7：PR/MR 协作、存量架构体检、复盘与路由

#### 16. `pr` — PR / MR 说明编写
- **能做什么**：读取真实分支 diff，结合 `GLOSSARY.md`、`knowledge/ledger.json` 与 `perf-security-review` 报告，输出三段克制清晰的 PR/MR 正文：按改动形态选最小可视化摘要（伪代码 / 调用树 diff / 组件树 diff / 文件树 diff / Mermaid）、Before/After 实证证据（绝不捏造未跑命令），以及单向门/双向门与爆炸半径评估。
- **怎么唤起**：“帮我写个 PR 描述”“生成 MR 说明”“总结这个 PR”。
- **交付产物 & 交互**：纯提示词、零外部依赖；默认输出 Markdown 正文，用户确认后才调 `gh`/`glab` 推送远端 · 详见 [`skills/pr/SKILL.md`](skills/pr/SKILL.md)。

#### 17. `improve-codebase-architecture` — 存量代码架构体检与深模块重构顾问
- **能做什么**：优先按 `git log` 热点与 `knowledge/ledger.json` 锁定常改区域，用删除测试识别过度切碎的浅模块与难测耦团，生成**离线零 CDN** 的单文件交互 HTML 视觉报告（含内联 SVG Before/After 对比与 Top 1 推荐）；选中候选后逐轮拷问并支持 **Design It Twice** 并行子代理对比多种接口形态。
- **怎么唤起**：显式输入 `/improve-codebase-architecture`（`disable-model-invocation: true`，不占日常上下文）。
- **交付产物 & 交互**：只读扫描，报告落盘 `<WORKSPACE>/docs/agentspace/improve-codebase-architecture/`；拍板后可移交 `design-doc-writer` · 详见 [`skills/improve-codebase-architecture/SKILL.md`](skills/improve-codebase-architecture/SKILL.md)。

#### 18. `retro` — 会话后“修环境不修代码”的工程复盘
- **能做什么**：复盘当前或指定会话中真实发生的摩擦、返工与耗时，按 7 个维度提炼面向 AI 环境的永久升级——机械错误优先沉淀成 Checkstyle/ESLint/ArchUnit/Hook/CI 确定性检查，判断类规范进评审文档，补 `AGENTS.md` 导航并清理 `CLAUDE.md` 废话（附 `references/writing-for-agents.md`）。
- **怎么唤起**：显式输入 `/retro`（`disable-model-invocation: true`）。
- **交付产物 & 交互**：按严重度列出候选清单，经用户勾选后才改动配置 · 详见 [`skills/retro/SKILL.md`](skills/retro/SKILL.md)。

#### 19. `ask-ping` — 全套技能场景路由器
- **能做什么**：不确定当前该用哪几个技能、先后顺序或前置依赖时，直接按现状指路，并附高频易混淆辨析与跨阶段开新会话建议。
- **怎么唤起**：显式输入 `/ask-ping`（`disable-model-invocation: true`，零常驻上下文负载）· 详见 [`skills/ask-ping/SKILL.md`](skills/ask-ping/SKILL.md)。

---

## 5. 四条高频实战工作流

### 场景 A：新接手老仓库快速摸底
1. 对 AI 说：“用 `knowledge-wiki` 初始化这个仓库的知识库”，按 8 个确认点逐一确认，生成入口索引、依赖台账、代码模板与公共设施清单。
2. 对重点业务模块按需说：“给 `<核心功能>` 写一张知识卡片”，快速获得带源码证据链接的接口、库表、中间件与主流程说明。
3. 后续仓库迭代后执行“更新 wiki 保鲜”即可增量同步，无需从头重来。

### 场景 B：中大型新需求端到端交付
1. **拆解**：把 PRD 交给 `req-planner` → 确认影响面与 PRD 评审问题 → 批准拆解出的 `SF-01..` 子特性清单。
2. **设计**：挑一个子特性交给 `design-doc-writer` → 配合 1–2 轮拷问拍板方案 → 确认需求分析与详细设计（`Confirmed`）。
3. **骨架**：把确认版详设交给 `code-skeleton-generator` → 审文件计划 → 生成可编译骨架并过四道编码/架构关卡。
4. **实现**：交给 `code-implementer` → 确认拆细与复用计划 → 自动按批实现、双轮独立业务复核与 5 道门禁纠偏。
5. **单测**：交给 `batch-unit-test-generator`（选标准模式）→ 批量生成达标 JUnit5 单测。

### 场景 C：提测与发版前质量闸门
1. **代码与红线审查**：跑 `diff-review high` 查逻辑缺陷；跑 `perf-security-review` 查性能/SQL/安全/DDL 变更风险；Java 金融项目再跑 `sensitive-log-review` 查敏感日志。
2. **用例与自动冒烟**：用 `test-case-generator` 生成并确认冒烟用例（顺带揪出需规与代码实现偏差）→ 用 `smoke-tester` 对测试环境执行 UI + HTTP 自动冒烟。
3. **投产清单核对**：用 `release-prep` 扫描分支 diff，逐项核对并勾选 `RELEASE_TODO.md` 中的上线物料与变更项。

### 场景 D：自动冒烟失败闭环排障
1. `smoke-tester` 跑出 FAIL 用例 → 交给 `bug-debugger` 导入该次冒烟报告与证据（仅用于自动冒烟后排障，单测场景不用）。
2. 让脚本先跑出红灯复现日志 → 审阅多候选根因证据链（高风险或跨多文件变更时点确认放行）→ 完成最小修复并看回归转绿与结单报告。
3. 值得长期防范的坑，顺手导出避坑提案给 `function-bug-finder`、导出回归用例草案给 `test-case-generator`。

---

## 6. 环境依赖、目录约定与安全红线

### 技能依赖清单

> 全部脚本技能核心均为 **Python 3 标准库**（推荐 **≥ 3.11** 零三方依赖）；下表涵盖本仓库全部 21 个技能（含上述 19 个主推技能以及 `claude-review`、`sensors-analyze`）。

| # | 技能 | 必需环境 / 工具 | 可选增强（无则降级） | 需配置的 Hook / Plugin / MCP / Agent |
|---|---|---|---|---|
| 1 | `knowledge-wiki` | Python 3、`git`、`codegraph` CLI、`openwiki` CLI（Node ≥ 22.22）、`graphify` CLI（`graphifyy`） | `mmdc` 或 `playwright`（验 Mermaid）、Subagent（批量写卡） | **MCP**：`codegraph`（`.mcp.json`）、`openwiki`（`~/.claude.json`）<br>**Skill**：`openwiki`、`graphify`<br>**Hook（可选）**：宿主 `SessionStart`（`settings.json` 只读保鲜提醒） |
| 2 | `req-planner` | Python 3 | `knowledge-wiki`（`ledger.json`/`cards/index.md`/`kw-workspace.json`）、`.codegraph/`、`.repowise/`、`openwiki/`、`.pwiki/`、`graphify-out/` | **Plugin/MCP（可选）**：`codegraph` / `repowise` / `openwiki` / `graphify`<br>**Hook**：无 |
| 3 | `design-doc-writer` | Python ≥ 3.9 | `knowledge-wiki`（含 `cards/index.md`）、`.codegraph/`、`.repowise/`、`openwiki/`、`.pwiki/`、`graphify-out/` | **Plugin/MCP（可选）**：`codegraph` / `repowise` / `openwiki` / `graphify`<br>**Hook**：无 |
| 4 | `code-skeleton-generator` | Python ≥ 3.9；Java：JDK 21+、`mvn`/`gradle`、Checkstyle 13.7.0 + ArchUnit 1.5.1 + slf4j-api 2.0.19（`sk.py tools --install`）；TS/Vue：Node + `npm`、ESLint 10.16.0 工具链、`vue-tsc`/`tsc` | `git`、`knowledge-wiki`（`knowledge/template/`）、`sensitive-log-review`（复用其 Checkstyle jar） | 无（ESLint 插件由 `sk.py tools --install` 自管，无需宿主配置） |
| 5 | `code-implementer` | Python 3、`git`、宿主 Subagent；桥接同级 `code-skeleton-generator`（间接继承其 Java/TS 工具链） | `knowledge-wiki`（`knowledge/infra.json`）、`design-doc-writer`、项目既有单测命令 | **Agent（必需）**：`impl-reviewer`（`install.sh` 自动装入 `.<tool>/agents/`）<br>**Hook**：无 |
| 6 | `java-unit-test-generator` | 脚本模式：Python 3、`git`、JDK、Maven、`codegraph` CLI + `.codegraph/`（快速模式无硬依赖） | `bash`（跑内置 JaCoCo 0.8.12 `fast-single-cov.sh`，失败降级 Maven 插件） | **MCP（脚本模式必需）**：`codegraph`（`select_worktree.py` 强检 connected）<br>**Hook**：无 |
| 7 | `batch-unit-test-generator` | Python 3、`git`、JDK、Maven、`codegraph` CLI + `.codegraph/`、宿主 Subagent | `bash`（内置 JaCoCo 0.8.12 快速脚本，同上） | **MCP（必需）**：`codegraph`（强检 connected）<br>**Agent（必需）**：`batch-class-writer`（`install.sh` 自动安装）<br>**Hook**：无 |
| 8 | `function-bug-finder` | Python ≥ 3.9、宿主 Subagent | `git`、`.codegraph/` | **Agent（必需）**：`function-bug-finder-inspector`、`function-bug-finder-refuter`（`install.sh` 自动安装）<br>**MCP（可选）**：`codegraph`<br>**Hook**：无 |
| 9 | `sensitive-log-review` | Python ≥ 3.10、`git`（自带 Checkstyle 13.7.0 jar） | JDK 21+（无 `java` 仅跳过 POJO 注释检查） | 无 |
| 10 | `perf-security-review` | Python ≥ 3.9、`git` | 无 | 无 |
| 11 | `claude-review` | `git`（纯 Prompt，无 Python 依赖） | `gh` CLI（PR diff）、宿主 Subagent（high/max 档） | 无 |
| 12 | `diff-review` | `git`（纯 Prompt，无 Python 依赖） | `gh` / `glab` CLI、宿主 Subagent（仅 max 档）、`ReportFindings`、`/verify` | **MCP（可选）**：`github_inline_comment`（`--comment` 优先用，无则回退 `gh api`）<br>**Skill（可选）**：`/verify`<br>**Hook**：无 |
| 13 | `test-case-generator` | Python ≥ 3.9 | `.codegraph/`、`.repowise/`、`knowledge-wiki`、`openwiki/`、`.pwiki/`、`graphify-out/` | **Plugin/MCP（可选）**：`codegraph` / `repowise` / `openwiki` / `graphify`<br>**Hook**：无 |
| 14 | `smoke-tester` | Python 3；含 UI 用例时：`agent-browser` CLI 或 `playwright-mcp`（纯 HTTP 零外依） | `test-case-generator`（上游 Confirmed 用例） | **MCP（UI 用例备选）**：`playwright-mcp`（未装 `agent-browser` 时配 `mcp__playwright__browser_*`）<br>**Hook**：无 |
| 15 | `bug-debugger` | Python 3、`git`（可 `--allow-no-git`）、目标项目复现/回归运行环境 | `smoke-tester`（`--from-smoke`）、`.codegraph/`、`.repowise/`、`knowledge-wiki`、`openwiki/` | **Plugin/MCP（可选）**：`codegraph` / `repowise` / `openwiki`<br>**Hook**：无 |
| 16 | `release-prep` | Python ≥ 3.11（3.8–3.10 需装 `tomli`）、`git` | `openpyxl`、`python-docx`（生成 `.xlsx`/`.docx`，`vendor/` 自带离线 wheel，跑 `skills/release-prep/install.sh` 安装） | **Git Hook（可选）**：`post-commit`（`rp.py hook install` 自动写入）<br>**Plugin/MCP**：无 |
| 17 | `sensors-analyze` | Python 3 | `rg`（ripgrep，无则降级纯 Python 搜索） | 无 |
| 18 | `pr` | `git`（纯 Prompt） | `gh` / `glab` CLI、`knowledge-wiki`、`perf-security-review` | 无 |
| 19 | `improve-codebase-architecture` | `git`（纯 Prompt，离线零 CDN HTML） | `knowledge-wiki`（`ledger.json`）、`.codegraph/`、宿主 Subagent | 无（`disable-model-invocation: true`） |
| 20 | `retro` | 无（纯 Prompt） | 项目 lint/CI 配置、`<WORKSPACE>/docs/agentspace/*/*.log` | 无（`disable-model-invocation: true`） |
| 21 | `ask-ping` | 无（纯 Prompt 路由） | 无 | 无（`disable-model-invocation: true`） |

### 产物落盘与安全边界

- **统一工作空间产物区**：`req-planner`、`design-doc-writer`、`code-skeleton-generator`、`code-implementer`、`perf-security-review`、`sensitive-log-review`、`test-case-generator`、`smoke-tester`、`bug-debugger`、`release-prep` 这 10 个技能的所有执行台账、日志与报告，默认统一写入 **`<WORKSPACE>/docs/agentspace/<skill-name>/`**（`<WORKSPACE>` 为 AI 会话打开的工作空间根目录，不污染目标业务仓库）。
  - 建议将 `docs/agentspace/` 加入 `.gitignore`（需团队共享的设计文档、测试案例可按需复制到正式文档库）。
  - **严禁提交凭证**：`smoke-tester/env.json` 与 `sessions.json` 含测试环境登录信息，绝不可提交进 Git。
- **四类例外落盘位置**：
  - `knowledge-wiki`：直接产出在目标仓库 `knowledge/`、`AGENTS.md`（及可选 `openwiki/`），应随代码提交维护。
  - `java/batch-unit-test-generator`：标准模式在独立 git worktree 的 `.agent/<skill-name>/` 存状态，只改 `src/test/java/**`。
  - `function-bug-finder`：状态与 HTML 报告写在目标仓外（`$FBF_HOME/runs/` 或 XDG state 目录），学到的避坑知识存在 `$FBF_HOME/knowledge/`。
  - `diff-review`：直接输出在对话/PR 评论中，仅在宿主配置目录的 `diff-review-state.json`（Claude Code 为 `~/.claude/`）记住上次审查档位。

### 人机协作的四条硬纪律

1. **绝不手改脚本台账**：`state.json`、`features/*.json`、`cases/*.json` 等文件由脚本原子维护，手改会导致门禁与指纹校验失败。
2. **关键停点自己拍板**：方案拷问、文档 `Confirmed`、骨架/实现计划审批、高风险改码放行、偏差仲裁都应由你核对后再同意，不要让 AI 替你做业务决定。
3. **已确认文档走正规变更**：`req-planner`、`design-doc-writer`、`test-case-generator` 在 `confirm` 后会记录内容指纹，后续确需修改时让 AI 执行 `reopen`，否则下游门禁会报 `confirmed-drift`。
4. **天然支持中断续跑**：对话断了、换窗口或改天继续时，直接对 AI 说“继续上次的 `<技能/特性>`”，脚本会通过 `status` / `resume` 从断点接着跑。

### 可直接接入 CI 流水线的能力

| 技能 | CI 接入命令（无 AI Token 消耗） | 退出码 |
|---|---|---|
| `perf-security-review` | `python3 <PSR>/scripts/psr.py scan -r . -o <out>` | `0` 通过 / `1` 命中阻断 / `2` 异常 |
| `sensitive-log-review` | `python3 <SLR>/scripts/slr.py scan -r . -o <out>` | `0` 通过 / `1` 命中阻断 / `2` 异常 |
| `code-skeleton-generator` | `python3 <SK>/scripts/sk.py rules --files <文件...> --profile impl --json --repo .` | `0` 全通过 / `1` 有违规 / `2` 异常 |
| `knowledge-wiki` | `python3 <KW>/scripts/kw.py refresh --check --repo .` 或 `kw.py rules --repo .` | `0` 无漂移无新增违规 / `1` 告警 |

---

## 7. 常见问题 FAQ

**Q1：必须先建 `knowledge-wiki` 才能用其他技能吗？**
不需要。所有技能都能独立运行，只是有了 `knowledge-wiki` 后，`req-planner` 算影响面、`design-doc-writer` 关联历史知识卡、`code-skeleton-generator` 套代码模板、`code-implementer` 查公共工具复用都会明显更准。

**Q2：我们团队有人用 Claude Code，有人用 Qwen / OpenCode / Codex / Grok / Qoder，都能用吗？**
都可以，`./setup.sh` 与 `./install.sh` 已针对六款工具做好自动适配。依赖子代理的技能（如 `code-implementer` 的独立复核、`function-bug-finder` 的逐项排查）在不支持子代理的宿主中会由主会话读同一份提示词内联完成，流程与门禁不变；`batch-unit-test-generator` 标准模式必须依赖子代理，没有子代理的宿主请用它的快速模式。

**Q3：某条规则太严或不符合我们项目约定，怎么放开？**
技能均遵循“目标项目规范优先”，支持项目级覆盖文件而不必改技能源码：`perf-security-review` 用 `.psr.json`，`sensitive-log-review` 用 `.slr.json`，`release-prep` 用 `.release-prep/rules.toml`，`code-skeleton-generator` / `code-implementer` 支持 `--rules <覆盖文件>`。

**Q4：为什么多仓库工作空间下，产物不在子项目目录里？**
统一放到 `<WORKSPACE>/docs/agentspace/<skill-name>/` 是为了避免把临时台账、HTML 报告和排障证据混进业务 Git 仓库，也防止跨仓库需求散落各处；单仓库打开时 `<WORKSPACE>` 就是该仓库根目录。

**Q5：中途对话超长或被中断，前面做的会白费吗？**
不会。协议驱动的技能每一步都把进度原子落盘在台账里，新开会话直接说“继续上次的 `<任务>`”即可从当前阶段续跑，不需要从头再来。

---

## 维护与开发参考

- 各技能的完整子命令、门禁清单与协议细节见对应目录下的 `SKILL.md`、`references/` 与 `protocol/`。
- 面向仓库维护者与 AI 编码代理的架构说明与测试命令见 [`CLAUDE.md`](CLAUDE.md) 与 [`AGENTS.md`](AGENTS.md)。

## License

[MIT](LICENSE)
