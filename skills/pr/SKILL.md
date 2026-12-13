---
name: pr
description: 编写结构清晰的 PR / MR 说明：按改动形态选最小可视化摘要（伪代码/调用树/文件树/组件树/Mermaid/diff）、Before/After 实证证据，以及单向门/双向门与爆炸半径（Merge Danger）评估。用于："写 PR 描述"、"生成 MR 说明"、"总结这个 PR"、"准备提 PR/MR"。
metadata:
  credits:
    based_on: "show-me (Dex Horthy / Humanlayer) & pr (Matt Pocock, MIT)"
---

# PR / MR 说明编写（pr）

跳过寒暄与冗长铺垫，让审阅人在 30 秒内看懂**改了什么、凭什么信它能跑、合进去有多大风险**。

## 1. 先收集真实事实（绝不凭空编造）

1. 读取真实变更：`git log <base>..HEAD --oneline` 与 `git diff <base>...HEAD`（自动识别 `origin/HEAD` / `main` / `master`）。
2. 如当前工作区已存在以下产物，顺手吸收以提升准确度（不存在则跳过）：
   - `GLOSSARY.md` / `CONTEXT.md`：统一正文里的领域术语；
   - `knowledge/ledger.json`：核对受影响的下游模块与调用方（填进 Blast Radius）；
   - `<WORKSPACE>/docs/agentspace/perf-security-review/findings.json` 或 `release-prep/RELEASE_TODO.md`：核对是否含破坏性 DDL、对外契约变更或发版前置项（判定单向门/双向门）；
   - `<WORKSPACE>/docs/agentspace/smoke-tester/runs/` 或本次会话刚跑过的测试输出：作为 Evidence 原材料。

## 2. 输出模板

```markdown
## Summary

<选 1–2 种最契合本次改动的最小可视化 + 一两句点题>

## Evidence

- **Before:** <改动前的截图 / 失败测试 / 报错日志 / 行为>
- **After:** <改动后的截图 / 通过测试 / 冒烟结果 / 行为>

## Merge Danger

**Door:** <two-way（可低成本回滚） | one-way（不可逆或高成本回滚）>

<一句话说明判定理由；单向门写清回滚/止血前提>

**Blast Radius:** <Low / Medium / High — 一词定性>

<受影响的下游模块、调用方、库表或用户体验范围>
```

## 3. 各段写作纪律

### Summary — 选最小最直观的可视化

按变更本质挑选 1–2 种即可，绝不为炫技全堆上：

- **算法 / 业务分支逻辑** → 极简伪代码或控制流 `diff`：
  ```diff
   on(submitOrder)
  -  saveOrder()
  +  if duplicateTokenExists() -> return cachedOrder
  +  saveOrder()
  +  evictCartCache()
  ```
- **运行时调用链变动** → 调用树或调用树 `diff`（标注新增/删改节点）；
- **前端界面结构变动** → 组件树 `diff`（标出新增组件、状态与模块边界）；
- **目录整理 / 广域重构** → 浅层文件树 `diff`（每目录一句职责注释）；
- **跨模块 / 跨服务时序交互** → Mermaid `sequenceDiagram` 或 `flowchart`。

### Evidence — 只写实证，绝不捏造

- **S 级**：UI 视觉变动的 Before/After 截图或冒烟截图路径；
- **A 级**：真实执行的命令输出（单测、构建、接口返回、冒烟报告摘要）；
- 若本次会话尚未实际运行验证，**如实标注“待补运行证据”**并列出建议执行的验证命令，绝不伪造通过结果。

### Merge Danger — 替审阅人把风险说透

- **Two-way door（双向门）**：纯内部重构、开关保护的新接口、可秒级 `git revert` 且无数据破坏的改动。
- **One-way door（单向门）**：破坏性 DDL（删列/改类型/锁表）、不可逆数据迁移、对外公开 API/DTO/消息契约变更、核心鉴权或计费逻辑调整。
- **Blast Radius**：直指真实受影响范围（受波及模块、下游调用方、定时任务、缓存/兼容性风险）。

## 4. 交付方式

- 默认直接输出 Markdown 正文供用户复制或粘贴。
- 仅当用户明确要求创建/更新远端 PR/MR 时，**先将完整正文呈现给用户确认**，获同意后再调用 `gh pr create/edit` 或 `glab mr create/update`。
