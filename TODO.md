性能问题审查
是否有相同操作重复执行


## 知识库技能

- 入口 ✔
- 模板 ✔
- 知识卡 ✔

---

- 代码审查 + 多轮执行验证 ✔
- 整洁性重构 + 结构性重构 ✔

## 基于知识库的代码开发

✔ 需求分析+设计（脚本实现：先探索知识库，发现关联文档，用户确认，询问是否需要补充文档）

✔ 代码骨架生成（TODO - 人工维护模板（仅人工）、验证效果）

- 详细逻辑实现（`多轮检查+自动纠正`） —— 规范条例清单，先审查现有代码规则，AI辅助人工编写：依据规范要求拆细，关键位置补注释，确定性极高的 `小方法 / 工具类 / 业务无关的逻辑` 先找可复用代码（`维护基础设施清单`），没有就直接实现

## 质量关卡
- 单元测试 ✔
- 代码审查
  - claude-review & diff-review & code-review-p ✔
  - function-bug-finder ✔（原 bug-finder，2026-12-11 建成）: 只收一个函数；三轮 = 固定审查项逐项排查 → 技术踩坑项逐项排查 （每项一个 subagent、严格串行，提示词直接断言函数问题很多）→ 终审（契约简报 + 7 角度 + 对抗验证 + 补漏）；调用链测绘后冻结文件清单；知识库 `knowledge/review-checklist.json`、`tech-pitfalls.json` 自动提议、收尾由用户批准；分类标签页 HTML 报告（固定模板）；流转与提示词组装全在 `scripts/fbf.py`
  - 投产准备自动复核 ✔（`release-prep`，原 custom-review：`scripts/rp.py`，基于 diff main/master + TOML 规则集生成根目录 `RELEASE_TODO.md`，未完成/已完成分区、指纹漂移复核、可选 post-commit 钩子、模板发现与 `extract→render` 生成器插件扩展）
- 测试案例 ✔（`test-case-generator`，by 需规+真实代码+两轮正交复核+偏差仲裁+13项门禁+Confirmed指纹，`scripts/tc.py`）
- 自动冒烟测试 ✔（`smoke-tester`，消费 Confirmed 用例，UI `agent-browser / playwright-mcp` + HTTP 混合冒烟、防打生产、自动登录、防假绿、熔断与 LIFO 清理，`scripts/sm.py`）
