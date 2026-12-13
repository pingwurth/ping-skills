---
name: improve-codebase-architecture
description: 扫描存量代码库寻找值得重构的深模块机会：先按 git log 热点与 knowledge-wiki 台账收敛范围，用删除测试识别浅模块与耦团，产出离线单文件交互 HTML 视觉报告（Before/After 对比），选中候选后逐轮拷问并支持 Design-It-Twice 并行接口对比。
disable-model-invocation: true
---

# 存量架构体检与深模块重构顾问（improve-codebase-architecture）

定位架构摩擦并提出**深化机会（deepening opportunities）**：把过度切碎的浅模块收拢成接口精炼、实现厚实的深模块，同时提升可测性与 AI 导航效率。

核心架构词汇与原则见 [references/codebase-design.md](references/codebase-design.md)（开始探索前必读）。

## 产物目录与只读边界

- 扫描与报告阶段**绝不修改目标业务代码**。
- 离线 HTML 报告统一写入 `<WORKSPACE>/docs/agentspace/improve-codebase-architecture/architecture-review-<YYYYMMDD-HHMMSS>.html`（`<WORKSPACE>` = 当前会话工作空间根目录），绝不污染目标代码库。

## 流程

### 1. 收敛范围并只读探索（YAGNI）

架构重构只在“还会继续改动”的区域回报最高，先定范围再看代码：

- **用户已点名模块 / 子系统 / 痛点**：直接聚焦该范围。
- **未点名范围**：跑 `git log --since="90 days ago" --name-only --pretty=format:` 统计近期高频变更热点，优先围绕热点模块展开（若变更过于分散再适度放宽）。
- **先读上下文底座**：若仓库存在 `GLOSSARY.md` / `CONTEXT.md`、`docs/adr/`、`knowledge/ledger.json` 或 `knowledge/cards/`，先通读以统一领域语言、避开已有硬决策，并从 `ledger.json` 优先定位高扇入/跨模块耦合热点（有 `.codegraph/` 时优先用 `codegraph_explore`）。
- **独立探索**：派发一个新鲜上下文的只读探索子代理（无子代理宿主则主会话顺序执行）走读目标范围，记录真实摩擦：
  - 理解一个业务概念必须在多个薄文件间反复跳转；
  - **浅模块**：接口复杂度几乎等于实现复杂度，只是透传参数；
  - 为写单测硬拆出孤立纯函数，真正出 bug 的编排逻辑却散落在调用方（缺乏**局部性**）；
  - 紧密耦合的模块跨**接缝**泄漏内部细节；
  - 无法经由公开接口测试、被迫 mock 内部协作者的耦团。
- 对每个疑似浅模块做**删除测试**：把它删掉后，复杂度是在调用方成倍扩散（说明有价值），还是直接消失/收拢（说明值得深化合并）？

### 2. 生成离线单文件交互 HTML 报告

将报告写入 `<WORKSPACE>/docs/agentspace/improve-codebase-architecture/architecture-review-<YYYYMMDD-HHMMSS>.html`，然后打印绝对路径告知用户。

**离线零依赖要求**：
- **禁止引用任何外网 CDN**（不加载 Tailwind CDN、Mermaid CDN 或外部字体），确保内网纯离线浏览器秒开；
- 使用纯内联 CSS（带 `prefers-color-scheme` 明暗主题变量、清晰卡片排版与强度过滤按钮）+ 轻量**内联 SVG** 为每个候选绘制 Before / After 结构对比图。

每张候选卡片必须包含：
- **涉及文件**：精确到仓库相对路径；
- **问题**：当前结构为何制造维护与测试摩擦；
- **深化方案**：大白话说明合并/重划接缝后变成什么形态；
- **收益**：围绕**杠杆**、**局部性**与**测试面改善**说明；
- **Before / After 对比图**：并排内联 SVG，直观展示“浅而碎”到“深而聚”的变化；
- **推荐强度徽章**：`强烈推荐` / `值得探索` / `备选`。
- **ADR 冲突提示**（仅当摩擦真实大到值得重审时）：明确标出“与 ADR-NNNN 冲突，建议重审理由：…”，不列纯理论冲突。

报告末尾附 **Top 1 首选推荐**（先改哪一个、为什么回报最高）。

使用 `GLOSSARY.md` 的业务词汇与 `references/codebase-design.md` 的架构词汇（**模块 / 接口 / 深度 / 接缝 / 适配器 / 杠杆 / 局部性**），不混用含糊的“组件/服务/边界”。

**此时不要提前铺陈具体接口代码**。落盘后直接问用户：“报告已生成（`<绝对路径>`），你想先深挖哪一个候选？”

### 3. 选中候选：拷问与 Design It Twice

用户选定候选后，逐轮（每轮聚焦当前前沿问题，每题附推荐答案）厘清约束、依赖分类（见 `references/codebase-design.md` 四类依赖）、接缝位置、外部可见行为以及哪些旧浅层单测应被新接口测试替代。

- 出现新核心业务概念或敲定模糊术语时，提醒用户同步更新 `GLOSSARY.md`。
- 用户以长期硬约束否决某个候选时，按 ADR 三重门（难逆转 + 无上下文会困惑 + 真实权衡）询问是否落一条 ADR，防止后续体检反复重提。
- 当接口设计存在多种可行形态时，按 [references/codebase-design.md](references/codebase-design.md) 的 **Design It Twice** 流程并行启动 3 个新鲜子代理给出截然不同的接口方案，按深度、局部性与接缝逐一对比并给出鲜明推荐。
- 方案拍板后，按规模移交 `design-doc-writer`（补完整详设）或 `code-skeleton-generator` / `code-implementer` 落地实施。
