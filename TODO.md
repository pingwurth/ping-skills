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

## 自动保鲜机制

关于 knowledge 的自动保险机制你有什么建议吗？



先说原则，再给具体建议。这个技能的保鲜哲学是：确定性能算的交给引擎（零 token），要判断的才上 LLM/人，且只处理引擎报了嫌疑的。现有的自动保鲜已经覆盖四层（entries diff、卡片指纹+行号漂移、OpenWiki stale、doctor 链接检查），真正的缺口是走查层完全裸奔和触发靠人记得。建议按性价比排：

P0 · 走查接入卡片的指纹机制（填最大的洞）

走查引用代码也写 路径:L起-L止，而卡片的证据指纹机制（evidence.py 的 parse_refs/range_hash/apply_drift）已经在解析一模一样的格式。复用它：

- $KW walk --write：给走查盖戳（记引用行段的指纹到生成的 sidecar，人不改）；
- 之后 $KW stale/doctor 顺带报：走查 X 引用的 Y:L10-L20 内容变了 → 过期；
- 行号漂移像卡片一样自动改号，内容变了才报人。

改写成本：引擎几百行，复用现成机制。收益：「为什么」层从「链接没断就当没烂」变成「引用的代码真没变才有新鲜保证」。

P1 · 把「人记得跑 --refresh」变成事件驱动

两个现成出口，都不用新引擎：

- opt-in 的 git post-commit 钩子：跑一次只读的 kw.py entries（秒级、零 token），diff 非空就打一行「入口有变化，建议 /knowledge-wiki --refresh」。Graphify 钩子默认不装是对的（它重写地图太重），这个只读提醒够轻；
- CI 门禁：kw.py doctor / stale / cards 本来就有退出码契约，加一个 CI step 即可，过期就拦——敏感日志审查技能已经验证过这个模式。

P2 · 两个轻提醒

- doctor 把「地图未建/很旧」从信息行升为 warn（用 graphify-out/ 里最旧产物 vs 最新源文件的时间比一下，便宜的自发启发式）；
- --refresh 收尾报告加一行「走查 N 篇，其中 M 篇引用待盖戳」——没盖戳的不拦，但让债可见。

不建议做的

- 自动重写过期内容——过期是「嫌疑」不是「判决」，自动改会把人的「为什么」改成机器的复述，违背这层「人写」的定位；
- 定时全量重建 graphify-out/——重且没必要，地图按需重建的设计是对的。

要做的话 P0 一条就值得动手（有现成机制可复用、自检好写），P1 的钩子半小时的事。要我实施哪个？