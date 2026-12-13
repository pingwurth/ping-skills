---
name: retro
description: 对本次或指定编码会话做工程复盘：从翻车与耗时环节提炼面向 AI 环境的永久改进（确定性护栏/规范/导航指针/文档瘦身/工具效率/信息入口），按严重度排序呈现，修环境不修本次业务代码。
disable-model-invocation: true
---

# 会话工程复盘（retro）

复盘本次（或用户指定的）编码会话，**目标不是修本次业务代码，而是升级 AI 的工程环境**，让下一次同类任务少踩坑、少耗上下文、一次跑通。

## 步骤

### 1. 读取一手材料

- 默认复盘**当前会话**；若用户指定了历史会话或某次任务，读取对应会话记录及 `<WORKSPACE>/docs/agentspace/*/*.log`（只读）。
- 若涉及修改 `CLAUDE.md`、`AGENTS.md` 或技能提示词，先读 [references/writing-for-agents.md](references/writing-for-agents.md)。

### 2. 按七类扫描真实摩擦（绝不空想改进）

每条候选必须对应**本次会话真实观察到的摩擦、返工、漏查或耗时**，按以下七类排查：

1. **自动化护栏（Automated checks）**：
   - 先读仓库已有检查命令（`pom.xml`/`package.json` 的 lint/check/test、CI 工作流）以及 `ping-skills` 确定性门禁（`sk.py rules`、`psr.py`、`slr.py`、`kw.py rules`）；已有脚本未接线或静默失效本身就是高优发现。
   - **机械错误一律建确定性检查**：固定语法模式、禁用 API、导入边界、文件落点等违规，优先补到 Checkstyle/ESLint/ArchUnit/pre-push Hook/CI，而不是往文档里加一句口头提醒。无任何自动化护栏的仓库本身就是发现项。
2. **评审规范（Coding standards）**：
   - 仅把**确定性工具无法替代的判断类规范**写入 `CODING_STANDARDS.md` 或 `CLAUDE.md`，交由审查阶段（上下文压力最低的 `diff-review`）执行，而不是把长规范全塞给高上下文压力的实现阶段。
3. **导航与知识库（Navigation）**：
   - 本次找文件、查调用链或定位隐性依赖耗时长的地方，提出补充 `AGENTS.md` 导航指针、运行 `kw.py refresh`、补齐知识卡或重建 `codegraph` 索引的建议。
4. **指令文档瘦身与清废话（Steering & No-ops）**：
   - 检查项目与全局 `CLAUDE.md` / `AGENTS.md` / 技能文档中过长、过时、重复、或模型默认已能做到的无效句（no-ops），提出精准删减或渐进披露（下沉到参考文档）方案。
5. **工具经济性（Tool economy）**：
   - 指出高耗 token、反复失败或本可用一次确定性命令/图谱查询替代的低效工具调用。
6. **信息入口（Information access）**：
   - 指出会话中因缺少只读信息源而盲猜/折返的环节（如服务日志、只读测试查询、冒烟环境配置模板）。
7. **缺陷知识回流**：
   - 若暴露了可复发的函数级技术坑点或业务回归场景，提醒沉淀到 `function-bug-finder` 知识库或 `test-case-generator` 用例集。

### 3. 按严重度排序呈现并等待确认

按严重度从高到低输出候选清单，每条写清：
- **类别与严重度**（高 / 中 / 低）
- **观察到的摩擦**（本次会话具体哪里慢了、错在哪）
- **建议改动**（精确到目标文件、规则/门禁或删改点）
- **预期回报**（下一次如何省时间或防复发）

**停下等用户勾选**：未经用户同意，绝不擅自修改仓库配置、CI、Hook 或全局 `CLAUDE.md`。
