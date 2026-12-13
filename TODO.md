✔ 性能问题审查 & 是否有相同操作重复执行（`perf-security-review`，2026-12-12 建成：`scripts/psr.py` 纯标准库单进程引擎 + 15 条可配置规则 `.psr.json` + 可选 `review-export`/`merge-llm` AI 仲裁 + 单文件交互 HTML 报告 + CI 退出码 0/1/2；覆盖循环查库/RPC、循环内高开销构造、同分支重复执行、无分页查询/左模糊 LIKE、事务内 RPC、SQL 拼接/MyBatis `${}`、跨语言硬编码密钥、反序列化/命令注入、Controller 缺鉴权、破坏性 DDL/锁表与对外 API 破坏性变更）


## 知识库技能

- 入口 ✔
- 模板 ✔
- 知识卡 ✔

---

- 代码审查 + 多轮执行验证 ✔
- 整洁性重构 + 结构性重构 ✔

## 基于知识库的代码开发

✔ 需求规划与拆解（`req-planner`，路线图 M4，2026-12-12 建成：`scripts/rq.py` 轻协议引擎；联动 `knowledge/ledger.json`、`kw-workspace.json` 与 `knowledge/cards/index.md` 确定性计算跨模块/跨仓影响面，生成 PRD 缺口强制问题，12 项门禁校验子特性 SF 拆解 DAG/禁绝对人天/覆盖对账与 Confirmed 指纹，确认后逐 SF 移交 `design-doc-writer`；26 pytest 绿，待真实 PRD 试跑与 max 回修）

✔ 需求分析+设计（脚本实现：先探索知识库，发现关联文档，用户确认，询问是否需要补充文档）

✔ 代码骨架生成（TODO - 人工维护模板（仅人工）、验证效果）

✔ 详细逻辑实现（`code-implementer`，路线图 M1，2026-12-12 建成：`scripts/im.py` + `agents/impl-reviewer.md` + `kw.py infra` 基础设施清单 + 零复制桥接 `sk.py rules --json`；先审查既有规范与拆解详设 `D`/需规 `R` 原子义务账本 → 拆细与复用核查计划人审 → 按批注入详设/需规切片编写与最小编译 → 独立子代理两轮正交复核[Round 1 详设一致性、Round 2 需规全覆盖，含硬探针与盘面源码 `quote` 验真及偏差仲裁] → 5 道门禁多轮自动纠正与精修后 `delta-review` 增量复核；已完成两轮 max 审查 50 条全回修、36 pytest 绿，待样板仓实跑）

## 质量关卡
- 单元测试 ✔
- 代码审查
  - diff-review（主入口） & claude-review（归档） ✔（原 `code-review` / `code-review-p` 已移除）
  - function-bug-finder ✔（原 bug-finder，2026-12-11 建成）: 只收一个函数；三轮 = 固定审查项逐项排查 → 技术踩坑项逐项排查 （每项一个 subagent、严格串行，提示词直接断言函数问题很多）→ 终审（契约简报 + 7 角度 + 对抗验证 + 补漏）；调用链测绘后冻结文件清单；知识库 `knowledge/review-checklist.json`、`tech-pitfalls.json` 自动提议、收尾由用户批准；分类标签页 HTML 报告（固定模板）；流转与提示词组装全在 `scripts/fbf.py`
  - 投产准备自动复核 ✔（`release-prep`，原 custom-review：`scripts/rp.py`，基于 diff main/master + TOML 规则集生成根目录 `RELEASE_TODO.md`，未完成/已完成分区、指纹漂移复核、可选 post-commit 钩子、模板发现与 `extract→render` 生成器插件扩展）
- 测试案例 ✔（`test-case-generator`，by 需规+真实代码+两轮正交复核+偏差仲裁+13项门禁+Confirmed指纹，`scripts/tc.py`）
- 自动冒烟测试 ✔（`smoke-tester`，消费 Confirmed 用例，UI `agent-browser / playwright-mcp` + HTTP 混合冒烟、防打生产、自动登录、防假绿、熔断与 LIFO 清理，`scripts/sm.py`）
- 故障排查与修复 ✔（`bug-debugger`，路线图 M3，2026-12-13 完成两轮 max 审查 64 条全清、99 pytest 绿含与 `fbf`/`tc` 对拍，待真实项目试跑：`scripts/bd.py` 轻协议引擎，基线隔离防未定根因改码、`smoke-tester` FAIL 导入、实跑红灯复现 + 受控降级必补单测、12 项确定性门禁与分级放行、回归转绿与指纹防漂移，可选导出 `function-bug-finder` 避坑提案 JSON 与 `test-case-generator` 回归用例草案）
