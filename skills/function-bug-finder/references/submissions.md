# 提交物(submit 的八种 kind)

脚本掌握流转与提示词, 模型只负责产出提交物。每种提交的形状、校验与落账写在这里;
校验器在 `scripts/fbf/submits.py`, 两边由对账测试锁住。

## 通用规则

- **文件**: UTF-8。`brief` 是简报的 Markdown 原文; 其余七种是一个 JSON 对象
  (容忍外包一层 ` ```json ` 围栏)。子代理的输出原样保存, 不要改写、不要截断。
- **全有或全无**: 一处不合形状, 整份拒收(退出码 3), 消息列出每一处; 不截断、不
  静默修补。改好后重交。
- **禁用词**: 提交物里任何字符串含提示词禁用词, 整份拒收。说明文字换成
  「前提」「默认」「若……则」。仓库相对路径(`file`、`where`)例外: 照提示词里的遮蔽写法
  写、或写真实路径都收, 脚本落账前还原成真实路径。
- **幂等**: 同一步骤、字节相同的重投被吸收(返回当前下一步), 吸收前与 `resume` 一样
  先重算文件哈希(目标文件变了照样追问); 同一步骤换了内容则拒绝——那一步已经落账。
- **错序即拒**: 当前相位期待的提交种类只有一个(协议块 `next_step.submit` 给出的
  那个), `check` 还要带上 `--round` 与 `--item` 对上当前条目。
- **子代理失败**: 主会话把协议块 `next_step.context.on_fail` 里的形状写入输出文件
  后照样提交。失败的条目进覆盖页, 流程不停。
- **位置**: `file` 是仓库相对路径, 必须存在(仓库内指向仓库外的软链不算仓库里的文件);
  `line` 不超过文件行数。

## 候选的形状

`check` 与 `candidates` 里的每一条:

```json
{
  "file": "src/main/java/com/example/OrderService.java",
  "line": 19,
  "summary": "divide 没有传精度与舍入方式, 商除不尽时抛 ArithmeticException",
  "failure_scenario": "prices=[10.00], coupon=\"3\" → 接口 500",
  "evidence": "total = total.divide(new BigDecimal(coupon));",
  "confidence": 0.85,
  "severity": "P1",
  "category": "data",
  "via": "位置不在函数体内时必填: 目标函数如何受它影响"
}
```

`summary`、`failure_scenario`、`evidence` 都不能为空; `evidence` 逐字引用出问题的
代码行; `confidence` 在 [0,1]; `severity` 是 P0–P3; `category` 是固定枚举之一
(logic、boundary、data、time、concurrency、transaction、error-resource、io、security、
performance、contract)。位置不在函数体内(所在类的其它位置、调用链上、文件清单之外)
时 `via` 必填。单个子代理一次最多 8 条。

`examined` 是逐个核查过的位置, 每项 `{"where": "仓库相对路径:行", "note": "一句话结论"}`
(也接受纯位置字符串), 最多 200 项; 没有发现也要交, 空的 `examined` 不算查过——查得越认真
条数越多, 不要为了凑数删。位置与一句话结论会留在覆盖页与台账导出里(每个条目最多列 60 处)。

## chain — 调用链测绘

```json
{
  "anchor_range": {"start": 13, "end": 23},
  "summary": "3 到 8 行的链路摘要",
  "nodes": [{"label": "OrderService.cancel", "file": "…", "line": 13, "role": "anchor", "depth": 0, "note": ""}],
  "edges": [{"from": "OrderController.cancel", "to": "OrderService.cancel", "kind": "call"}],
  "depth_limited": [], "unresolved": [],
  "tech": [{"name": "mybatis-plus", "where": "pom.xml 与 OrderMapper"}]
}
```

`anchor_range` 从函数声明行到函数体收尾行, 必须包住定位到的声明行, 起始行附近要
出现函数名。`nodes` 至少一个, 其中恰有一个 `role=anchor` 且 `file` 是目标函数所在
文件; `note` 是不超过 600 字的字符串, `depth` 是 0 到 20 的整数(省略表示未知); `role` 取 entry、caller、anchor、callee、sibling、class-member、leaf、other;
标签唯一; `edges` 的两端都要是已有标签。落账后文件清单冻结(记内容哈希), 之后只能
追加。

## check — 清单项与踩坑项的排查(第一轮、第二轮)

```json
{
  "status": "found",
  "examined": [{"where": "…/OrderService.java:19", "note": "divide 缺精度"}],
  "candidates": [{"…": "候选的形状"}],
  "tech": [{"name": "redis", "where": "…/OrderService.java:40"}],
  "files_add": [{"file": "…/OrderMapper.java", "reason": "被调方在那里判空"}],
  "note": ""
}
```

`status` 取 `found`、`clean`、`agent_failed`: `clean` 时 `candidates` 为空;
`found` 时至少一条; `agent_failed` 时 `candidates` 为空且 `note` 说明卡在哪里。
`files_add` 把清单外的文件加进阅读范围(最多 10 个, 每个带理由)。提交命令带
`--round checklist|pitfalls --item <条目 id>`。

## stack — 技术栈盘点(主会话内联)

```json
{
  "items": [{"name": "mybatis-plus", "kind": "orm", "version": "3.5.7", "usage": "used",
             "evidence": "…/OrderMapper.java:18", "aliases": ["mp"], "declared_from": "pom.xml"}],
  "ignored": [{"name": "spring-boot-starter-test", "reason": "测试专用"}]
}
```

构建文件里声明的每条依赖、交回的每条技术线索都要交代: 归到某一项(名字或别名对上)
或进 `ignored` 并写理由。`usage=used` 的必须带 `evidence`。落账后脚本按技术名匹配
踩坑条目: 只给 `used` 的技术跑第二轮; 用到了却没有任何条目的技术进起草步骤。

## pitfalls — 起草踩坑项(主会话内联, 有缺口才经过)

```json
{"items": [{"id": "redisson-lock-watchdog", "tech": ["redisson"], "title": "一句话点名这个坑",
            "pitfall": "什么条件下会出什么错", "check": ["在代码里找什么、对照什么"],
            "category": "concurrency", "source": "文档名与章节", "versions": ""}]}
```

只给脚本列出的无条目技术起草; `id` 是小写字母数字加连字符(2–49 位), 不得与知识库或
本次提交里的其它条目重复; `check` 3 到 6 条; `source` 必填。没有拿得准的就交 `{"items": []}`。起草的
条目本轮即生效, 入库要等收尾时用户批准。

## brief — 契约简报(Markdown 原文)

恰好五个二级标题, 顺序与文字固定: `## 函数做什么`、`## 声明与怀疑`、`## 定向检查`、
`## 红线`、`## 角度优先级`。每节非空; 「定向检查」至少 3 条列表项; 不用一级标题; 代码围栏
成对闭合。模板见
[final-review.md](final-review.md) 的「brief」一节。

## candidates — 终审角度扫描与补漏

```json
{"angle": "A", "status": "found", "examined": [{"where": "…", "note": "…"}], "candidates": []}
```

`angle` 必须是当前待办的角度键(A、C、D、E、F、G、T; 补漏轮是 GAP)。字段规则同
`check`。

## verdicts — 对抗验证

```json
{"unit": "b-001",
 "votes": [{"id": "c003", "lens": "correctness", "verdict": "CONFIRMED",
            "evidence": "引用的代码行 + 判定依据", "severity": "P1"}]}
```

`unit` 是当前待办的验证单元; 单元里的每条候选恰一票, 整份提交; `lens` 等于本单元的
视角; `evidence` 不能为空。子代理失败:

```json
{"unit": "b-001", "status": "agent_failed", "note": "子代理怎么失败的", "votes": []}
```

## details — 收尾明细(主会话内联)

```json
{
  "details": [{"id": "c003", "title": "哪里 + 什么错(不超过 80 字)", "fix": "具体怎么改"}],
  "summary_bullets": ["3 到 5 条小结"],
  "open_questions": [], "residual_risks": [], "testing_gaps": [],
  "new_knowledge": [{"for": "checklist", "entry": {"id": "…", "title": "…", "category": "…", "source": "…", "statement": "…", "how": ["…"]}}]
}
```

每条成立的缺陷都要有 `title` 与 `fix`。`new_knowledge` 的 `entry` 形状同知识库条目
(踩坑项带 `pitfall`、`check`、`tech`), `id` 不得与知识库或本次提交里的其它条目重复; 没有可补的交空数组。
有提议时收尾会向用户追问一次, 批准后才写进用户级知识库。
