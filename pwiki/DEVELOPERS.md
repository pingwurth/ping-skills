# DEVELOPERS.md — 维护 pwiki 引擎

改引擎前先读 SKILL.md(行为契约); 冲突时权威链:
**styles.py 预设 / 门禁行为 > references/ > SKILL.md > LLM 判断**。

## 代码地图(pwiki_lib/)

| 模块 | 职责 | 移植来源 |
|---|---|---|
| `config.py` | 常量单一事实源 + Ctx 工作区解析(SUPPRESS 双位旗标) | qwiki 45-207/919-980 |
| `util.py` | git/die/info/哈希/文件名 | qwiki |
| `yamlite.py` | 往返 YAML 子集(**勿简化** — 18 实战 bug 的 1-3 号修复在此) | qwiki 258-494 原样 |
| `db.py` | SQLite v3 + 事务认领(claim/lease) + glossary/reconcile 表 | qwiki 497-912 + 新 |
| `i18n.py` | locale 表: sheet 身份=slug, 显示名/提示词查表 | qwiki 中文表参数化 |
| `scan.py` | 确定性清单 + expand_scope | repowiki scan_repo 全量 |
| `modules.py` | 模块分解 + D1 断言 + 注册表转换 + depends_on 播种(aliases 数据化) | repowiki detect_modules + qwiki seed_depends_on |
| `corpus.py` | 证据池原语 + D4/D12 分层 + D13 裁剪 | repowiki plan_wiki 62-495 |
| `themes.py` | 18 主题包(数据化)+ check gate + 卡片规划 + plan.md 评审门 | repowiki plan_wiki 498-2044 |
| `planner.py` | plan v3 IO/校验/种子/路径映射/进度 + cmd_plan/validate | qwiki plan 半边 |
| `layers.py` | Qoder 分层递归规划器 | qwiki 2390-2693 |
| `digest.py` | 共享摘要 + 活术语表(--extra 走 D11) | qwiki+repowiki digest |
| `styles.py` | STYLE_PRESETS 唯一真源(文档同源测试锁定) | 新 |
| `gates.py` | 双严重度门禁 + D18/D23 修复 + 发布树验证器 | qwiki 2082-2281 + repowiki validate_wiki |
| `engine.py` | begin/next/submit/fail/skip/regenerate/pause/status/finish | qwiki cmd_* + 认领 |
| `publish.py` | DB→文件 + 索引 + Qoder 元数据 + 链接规范化 + 导入剥注入 | qwiki 3487-3763 + repowiki render |
| `snapshot.py` | 快照/陈旧矩阵/风格漂移/基线刷新 | qwiki cmd_update + 修复 |
| `search.py` | BM25(title×3/headings×2/中文单字/短语加成) | qwiki 原样 |
| `reconcile.py` | D22 改名零 LLM(内链在 DB 草稿与盘上文本里按改名映射跟进) / D7 卡片重写排队(--all 一个 run 装全部冲突卡; run 没发布该卡时记录回到待处理) | orchestration 散文 → 代码 |
| `qoderplan.py` | Qoder wiki_plan.yaml emit/lint(字节vs字符上限) | wiki-plan-gen 契约 |
| `cli.py` | argparse 树 + 所有权表派发(改命令不改这里) | 新 |

分层规则: db.py 唯一开 SQLite; 全部状态变更走短 BEGIN IMMEDIATE;
wiki_plan.yaml 唯一人工面; work/ 可再生; 门禁在 submit 不改内容,
注入只在导出层且永不写回 DB(bug10 自毒防线)。

## D 教训保留地图(改动对应模块时先看它保住了什么)

D1 模块覆盖断言(modules.decompose 退出非零) · D2 services 包(≥3 服务模块)
· D3 路径锚定目录(themes) · D4 生成物排除(corpus.is_generated)
· D5 每 sheet 模块目录一份 _module.yaml(publish; Qoder 导出元数据, 引擎 validate 按 plan kind 区分 sheet/卡, 不读此文件) · D6 近邻源修复(themes)
· D7 卡片冲突(reconcile) · D8 骨架声明vs现状(modules+themes 提示子句)
· D9 瘦叶补种(themes.make_leaves) · D10 fail-fast(cli 前置)
· D11 digest 覆写/--extra(digest) · D12 证据分层+theme_declined(corpus+themes)
· D13 兄弟分歧四件套(corpus) · D14 负面断言双验证(writer 报告必填)
· D15 引用分档(styles.cites_band) · D16 知识层引用(styles→gates)
· D17 渲染先于校验(publish 先写 _module.yaml 再 validate --content)
· D18 机械章节来源修复(gates.fix_section_sources) · D19 typo 守卫(publish._d19_guard)
  - r5 批②样式戳口径: 有效样式链全站统一 job/行戳 > run > plan > ctx
    (submit/finish 同序; export db_to_file、D22 改名落盘、validate、update
    漂移复检一律按行自己的盖章渲染/复检 —— 注入侧与剥除侧永不分叉);
    模块提及检查严重度走预设键 module_mention(deep=error, concise=warn);
    发布骨架由 init/begin/update 落位(Ctx.ensure_publish_tree), D19 只剩
    漂移检测职责, 全新 workspace 首次 finish 无需 --yes。
· D20 AI 目录非产品源(scan.IGNORE_DIRS) · D21 pack 锚定(themes, 框架例外=aliases 目标)
· D22 title_check(writer 报告→reconcile; 改名后指向旧路径的内链按改名
  映射**原地改写** —— DB 草稿与行更新同事务, 盘上兄弟页只动那几条链接,
  手改文件的其余内容不碰) · D23 行数口径+差一钳位(gates)
· D24 arch-notes 须验证(digest 证据规则节)。

qwiki 18 实战 bug 的落点: yamlite(1-3) · planner.page_path_for(4 嵌套序)
· snapshot(5 untrack≠delete) · modules._pom_dep_artifacts(6 注释) /
_imported_names(7 多段) / aliases(8 多形态) · cli._add_common(9 SUPPRESS)
· publish compose_export_content(10 LINING 不落库注入) · planner.module_dir_name
(11 同名目录回退) · gates.strip_code_fences(12) / lint_mermaid(13 哨兵)
· gates.rowget(14) · publish 孤儿 _module.yaml 清理(15) · engine finish 计数取
发布层(16) · scan marker 可见性(17) · publish.normalize_links(18)。

## 2026-11-08 max 审查回修(63 条, 报告文件已随 2026-11 清理移除)

三条 P0 与一个根因簇: regenerate 双分支补派生 path; 卡片判定统一走
`config.is_card_kind()`(计划侧 kind=<种类> / 行侧 kind='card' 两形态);
publish 的 kept 规则改为"已发布 ∩ 计划 − 本次重跑完成"—— 重跑失败保留
上一版, `--prune` 才清扫计划外孤儿。其余: 门禁 Row/dict 归一(meta)、
i18n 发射集中(TOC_SECTION_RE 含 Contents)、preset 键接管风格内联比较
(size_hard/export/sheets)、ctx 缓存(branch/commit/partition/file_sha)、
cite_lines 记忆化、active_run 集合从 config.ACTIVE_RUN_STATES 派生。
回归测试: tests/test_review_fixes.py(17 例)。

## 并发模型(本引擎的头号修复)

- `claim_jobs`: 单 BEGIN IMMEDIATE 事务内先回收过期租约再原子认领
  (UPDATE…WHERE rowid=(SELECT…LIMIT 1)); 并发 next 串行化在写锁上。
  租约默认 30 分钟, `init --style deep` 的工作区 60 分钟(deep 页写作
  更慢; config `lease_minutes` 显式配置优先), submit 不顺延。
- submit/fail/skip 带 `--claim` 令牌匹配; 失配 → 孤儿稿存
  work/orphan-submits/ + run_log, exit 3(同一页只留最近 `ORPHAN_KEEP`=5
  份, 按 mtime 轮转 —— 卡死的重交循环曾把该目录堆到上百 MB)。
  set_job_state 的 UPDATE 带
  claim_token 条件并核 rowcount —— 令牌在检查与写入之间被换走也如实报失配。
- 省略 --claim = 单写便利模式, **仅限首次认领(attempts=1)**: 重认领后
  行内令牌可能属于别的 writer, 省略即拒(稿件存孤儿稿) —— 过期 writer
  曾借便利模式顶掉在写 writer 的稿。
- regenerate 取消旧 run 前先挡: 有"已完成未发布"的其他 job 时要求 --force
  (搁置量如实播报+入 run_log)。fail/skip 对 completed 同样要 --force。
- pause/cancel/regenerate 在有租约时拒绝(--force 强撤, 在制稿件走孤儿稿)。
- **LINING 窗口全封闭**(r5 P8/P15): finish 的 LINING/发布窗口内, cancel
  (含 --force)/pause/regenerate --force/fail/skip 一律拒绝 —— publish/
  snapshot 从不复查 run 状态, 曾在被取消的 run 下完整发布并把基线记到
  CANCELLED run 头上。取消类写入本身带 CANCELABLE_RUN_STATES 前置(守卫
  与 UPDATE 之间被 finish 抢先置 LINING 时如实报错)。卡死的 LINING 恢复
  路径永远是重跑 `pwiki finish`(接受 LINING 前置)。
- LINING 被拒 job 置回 pending 与 DOCUMENT_FAILED 落态同装一个事务:
  分开写时活着的 finish 在整个循环期间都是"LINING 且 pending>0", 与
  入口崩溃恢复分支要认的残局无法区分, 并发的第二个 finish 会把它误标
  DOCUMENT_FAILED。循环中途被 kill 则事务整体回滚, run 留在 LINING 且
  无 pending, 重跑 finish 即可; 守卫式落态落空(并发 finish 已终写)同样
  整体回滚 —— 被拒 job 的 pending 标记不留在已终态的 run 上。
- submit 终写 = complete_job_guarded 单事务: busy 集 = LINING + 全部终态
  (唯 DOCUMENT_FAILED 可修复重交); summary/key_topics 随终写同事务落行
  (其后裸自动提交曾被竞争 finish 快照成永久空摘要)。
- 建 run 走 create_run_guarded: 检查+插入同一 BEGIN IMMEDIATE —— 并发
  begin 的输家被吸收, 不再叠出双活动 run。
- 回收只发生在下一次 claim 里, 永不定时触发。

## 2026-11-26 性能视角 max 审查回修(26 条: 17 修 + 9 量过不修)

实测口径(合成 60 模块 × 80 文件仓库, 81 页 × 40 引用): 引擎单命令都在秒级
以内 —— 一轮 wiki 的耗时大头是协议形态(每页两轮 LLM 往返), 不是引擎。

修了什么: `plan --themes` 2.15s→1.33s(path_match 模式侧记忆化 + 通配模式
编译一次 + 全池命中集按模式预计算, corpus); themes 规划器补顶层上限(溢出
根页下挂 —— 曾 61 个 module-deep 根页 > max_top_articles, 自产计划过不了
begin); LINING 拒绝单事务落态(见并发模型); D22 改名跟进兄弟页入链;
`reconcile --all` 的卡片冲突一个 run 装完; compose-cache 合并而非整体替换
(多分支交替 finish 曾零命中); join_confined 对含 `..` 的路径整体真实解析
(`符号链接/../x` 逃逸); snapshot 瞬时读失败沿用旧基线行(曾掉基线 → 下轮
假 sources_changed 整页重写); `modules` 手工合并走三路口径(显式清空不再
被分解结果盖回, 基线键 `module:<id>`); update 的引用集只抽一遍;
_fence_spans 记忆化; 孤儿稿每页留最近 5 份; 其余小项(yamlite 无 '#' 快
路径 / 轻消费方走 published_paths·published_styles / normalize_links 索引
键去排序 / seed_depends_on 不为已播种模块展开 scope)。
回归测试: tests/test_review_fixes11.py(28 例)。

量过不修的 9 条见"已知取舍"。另有一处未列入本轮的实测热点: `update` 约一半
时间在 expand_scope 的重复目录遍历(81 页 × 作用域目录, 1256 次展开), 改它要
把目录树展开改成一次全仓遍历 + 前缀索引, 风险与收益待单独评估。

## 2026-11-26 第十一轮 max 审查回修(25 条: 21 修 + 4 量过不修)

范围含第十轮未提交的回修, 14 条落在其改动行上 —— 多为两个新特性的尾巴
(D22 改名跟进、themes 顶层上限)。

**D22 改名跟进重做**(7 条): 不再"盘上 == 旧路径集合成的结果才重合成", 改
为按改名映射原地改写那几条链接。`_relink_drafts` 把 DB 草稿与行更新放在
同一事务里改写(曾只改盘上文件: 下次 finish 从草稿重合成, 把死链原样写
回); `_relink_siblings` 只改写盘上兄弟页的那几条链接(手改文件不再整页
跳过, 合成漂移不再挡路, 用不到风格兜底链; 每条改名只读一次全分区行、只
合成被搬的文件)。`normalize_links` 加 `renamed_only`(只动靠改名映射才
解析到的链接)与旧 basename 兜底(裸文件名链接; 排在正常解析之后, 只多
解析原来解析不到的)。改名批处理: 未提交的计划改动在事务复查撞车 /
中途异常(含 Ctrl-C)时整份还原; 计划随各项的事务**即时落盘**(一个原子
yaml 写 —— 曾连它也拖到批末: 批内后续项出错时前面已 applied 的改名停在
旧标题, 其间并发的 begin/update 还按旧标题的计划排队), 全树索引重写仍
只在批末做一次且进 finally; 单条 `--apply` 不再重复收尾(第十轮引入)。

**D7 卡片冲突的后路**: 记录排队时把消费它的 run 记进
`payload.rewrite_run`; 该 run 被取消、或收尾时这张卡没发布, 记录回到待
处理(`reconcile_pending` 是只读视图, `status` 同口径; 升级前已 applied
的旧记录没有这个键, 不受影响)。

**其余正确性**: 孤儿稿轮转不把刚写出的那份算进候选(1s 粒度文件系统的
mtime 平局曾删掉已报给 writer 的稿); corpus 全池命中集只对本语料路径
生效(外来 pool 条目回退逐个求值, 结果不再随缓存冷暖漂移); path_match
去掉只作用于路径侧的 normcase(Windows 上含 `/` 的通配模式全失配);
dirty_signature 并入未跟踪文件的 (路径, size, mtime)(wiki 自身产物除
外); compose-cache 键带分区前缀(同 page id 的分区不再互清); themes
顶层上限换父前查树深, 无位留根时在规划阶段告警(`cap_top_roots`); 旧版
init 写死的 `lease_minutes=30` 在 deep 工作区重跑 init 时迁到 60, 仍是
30 的 deep 工作区 `begin` 时给提示; 读不到的跟踪文件在 finish/update
报出来(含 chmod 000 这种不改 size/mtime、走基线短路的)。

**性能**: `_plan_cards` 的非白名单依赖先在"文件名像包装模块"的候选里
找命中, 找不到不读一个字(300 依赖 × 3000 文件实测 `_plan_cards`
630ms→422ms, 全池 grep 304 次→4 次); compose-cache 的 commit/脏签名
整轮只求一次(非 git 仓库曾每页 fork 一次 git); add_feature_leaf 的同目录
伴生文件一次分桶。
回归测试: tests/test_review_fixes12.py(20 例)。

量过不修的 4 条见"已知取舍"(cite_lines 缓存 / 索引工件重建 / 文本缓存
逐出策略 / BM25)。

## 测试

```bash
cd pwiki && python3 -m pytest tests/ -q     # 全套(595; 各轮回修只增不减; 各轮回修记录见本文对应小节)
python3 -m pytest tests/test_db.py::test_claim_atomic_no_duplicate_under_threads -q
```

口径: tests/gitrepo.py 造 fixture(行数已知便于精确引用);
test_e2e 含并行 writer(线程)、增量、重风格、崩溃自愈;
test_styles 断言 references/validation.md ⊆ STYLE_PRESETS(文档防漂移)。
修 bug 必须带回归测试(qwiki DEVELOPERS 纪律的延续)。

## 已知取舍

- BM25 每查询全语料现算, 无持久索引(刻意的离线简单性; 0.29MB 语料
  实测 16ms, 外推 9MB ≈0.5s/次; 2026-11-26 第十一轮按大仓库外推重提,
  维持)。
- finish 每次对全部 completed 页重跑 LINING(85 页 × 40 引用 ≈0.3s):
  发布前最后一道闸 —— 跳过未变页会让两次 finish 之间被改动的引用文件
  逃过门禁。
- cite_lines 的行数缓存只在进程内, 每个 CLI 步骤冷读一遍(实测约
  20µs/文件 + 19ms/MB: 3000 文件 58ms; 外推 1 万文件/数百 MB 的 deep 轮
  finish 约 6s)。持久化要给 file_hash 表加 lines 列并把 ctx 接进 gates
  (schema 演进 + 失效), 待大仓库有 live 基准再评估。
- publish_run 尾部无条件重建索引工件(_index.yaml / repowiki-metadata
  .json / generation-state.json): 实测 309 页约 35ms、1009 页约 100ms
  (每页 3 个源)。工件里的 run_id/generated_at 逐次变化, 跳过要另备一套
  输入签名, 不值当。
- page_job 历史行(含稿体)不清理(审计留痕; 约每百页一轮 5MB);
  skipped_page_ids 走覆盖索引, 60 轮 × 130 job 实测 <1ms。
- 没有 `submit` 批量接口: 每页两轮往返是协议形态, `next --batch N` 已有;
  新接口待单独拍板。
- themes 的 grep 文本缓存有 64MB 帽: 超帽的大仓库里探测器会重读未缓存
  文件(内存上限的既定取舍)。不改 LRU 逐出: 各 spec 按同一顺序循环扫描
  全池, 缓存小于语料时 LRU 的命中率归零(每次访问都在上一轮被逐出),
  现策略至少让先入帽的那部分恒热。
- 单 locale/分区; 字符串已参数化但非多语言并行生成。
- 卡片 scope 的全仓 glob('**')不进跟踪集(会整仓哈希); 具体文件仍覆盖。
- snapshot 与 qwiki DB 不互迁(新 root 新库)。
