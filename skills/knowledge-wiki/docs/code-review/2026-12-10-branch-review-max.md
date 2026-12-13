# 2026-12-10 分支 diff max 审查（338a8a4，KW 0.3.12→0.3.15）与回修

范围：`git diff main...HEAD -- knowledge-wiki/`（提交 338a8a4，约 2,950 行差异）。6 个查找角度 → 逐条对抗验证，
关键条目做了可执行复现（moved_pages 伪造、refresh 退 3、CARD_LINES 丢弃、manual_templates 点文件、doctor 尾窗仿真）
或对照真实 Flowable 7.2.0 jar（external_members 名称）。

结论：**19 条（3 important + 1 pre_existing + 15 nit），当日全部回修**；3 条候选验证后被驳回。回修后自检
1002 → **1022 绿**（+20 条新用例，隔离副本跑旧引擎 22 处红）；KW_VERSION 0.3.15 → **0.3.16**；芋道两个克隆只读对拍：
entries / cards / template 逐字节相同（wt2 的「没归功能」清单只换成 stable_ref 的带文件名写法，条数不变）、doctor 只多
预期的引擎版本提醒。

## 驳回的 3 条

- md_path 发现里「模块目录中的括号」触发：页面 / 模块片段已经 safe_name，只有原始 tier id 可达（另有专门一条覆盖）。
- 空触发子桶：extra_entries 的校验触发器非空。
- 0.3.13 之前的迁移顾虑：自动模板自 0.3.0 起一直在 `roles/` 下。

## 回修清单

| # | 位置 | 问题 | 修法 |
|---|---|---|---|
| 1 | `entries.py` moved_pages / explain_gone | (kind, trigger) 回退只对路由唯一：同 cron 的两条 `@Scheduled`、同接口的两个 `TaskListener` 实现会让删掉的页被幸存者「继承」，假映射进 `page_moves`、卡片被静默改指、删除审计误报「还在」 | 新增 `TRIGGER_UNIQUE = {http_route, grpc_method}`：触发词回退只对路由类；没有处理函数的入口改按 (kind, file) 对（文件型入口一条就是一个文件），不再凭文件名触发词 |
| 2 | `cards.py` registry_impact | 裸 `entry_groups(root)`：entries.json 手改坏了 refresh（含 `--write --force`）退 3，比它替代的手动序列更脆 | try/except KwError 当没有上一份（与 read_index 同口径） |
| 3 | `doctor.py` 版本检查 | 只读尾 4KB，`page_moves`（字母序在 kw_version 后）攒过 4KB 就把版本挤出尾窗，检查静默跳过 | 抽出 `written_by(path)`：尾窗没找见时整读兜底 |
| 4 | `cards.py` check_registry（pre_existing） | uncovered 建议仍用 `ref_of` 裸名——唯一的名以后撞了会变 ambiguous、cards --write 中断 | 改 `stable_ref`（与提议同源） |
| 5 | `cards.py` registry_impact | 停止门只比 unknown+ambiguous 总数，等量交换放行 → refresh --write 半途死在 cards，违背「一个文件不写」 | 比问题集（ref 级集合差） |
| 6 | `cli.py` CARD_LINES | 漏了「  缺卡 」「  卡片索引落后」前缀，refresh 的摘要静默丢掉这两句提醒 | 补进前缀表 |
| 7 | `doctor.py` check_links | 「cards --write 自动改指」提示对 openwiki/README 也触发，但 relink 只重写功能卡 | 提示改口：功能卡自动改指、本页要手改 |
| 8 | `brief.py` 标签建议池 | 不过 `tags_problem()`，坏标签（太长、占位符）荐给写卡 agent、再被 inspect 拦 | 抽出 `known_tags(root)` 只收合规卡 |
| 9 | `cards.py` write_index | 覆盖 `knowledge/cards/index.md` 无所有权检查，手写同名文件被静默替换 | 头部不是生成抬头（且非空）时 KwError 让人先改名 |
| 10 | `evidence.py` card_index | 无读权限的卡 read_text 返回 ""、整行静默消失，违背自身 docstring | OSError → 只列位置的行 |
| 11 | `entries.py` _still_declared | 只认 Mapping 注解，被忽略文件的 `@Scheduled` 被误报「源码里没了」 | explain_gone 按文件在不在分开说：「文件删掉了」vs「入口删掉了，或文件被 ignore_globs 忽略、不再索引」 |
| 12 | `resolve.py` feature_lines | 每个功能一次 `page_moves`（全量重读重校验 entries.json，yudao 4.75MB 每次 0.07s） | report 一词算一次传下去 |
| 13 | `evidence.py` relink_pages | 改指写出的链接不走 `md_path()`，tier id 带空格时写出引擎自己解析不了的链接 | 包上 `md_path` |
| 14 | `cards.py` index_page | 位置单元格链接文字不过 `_cell()`，卡路径带 `|` 拆表格且 doctor 不报 | `link()` 里统一过 `_cell` |
| 15 | `entries.py` feign 祖先 | 不对祖先接口做 `usable()`：忽略目录的 vendored 契约会贡献触发器与 default 方法入口 | 出队时检查 `usable` |
| 16 | `entries.py` feign 祖先 | LIFO 栈 DFS + setdefault 先写者胜，祖父映射压过直接父级（违背「近的优先」） | 改 `pop(0)` 广度 |
| 17 | `entries.py` _outer_listeners | `type_decls` 只认顶格声明，嵌套监听器类拿不到 external_members 识别、入口静默消失 | roles.py 新增 `decl_supers`（`_DECL_NESTED`，含缩进声明） |
| 18 | `template.py` manual_templates | 点文件过滤只在第一层，子目录的 `.DS_Store` 列进人工模板表与份数 | 每层都滤（RESERVED 仍只第一层） |
| 19 | `stacks.py` _norm_members | `external_members: {}` 报「要是对象」——写对了的人被说糊涂 | 空对象合法提前返回（先什么都不收） |

## 用例与红证

新增 20 条用例（selftest.py），隔离副本（HEAD 引擎 + 新 selftest，`brief.known_tags` / `doctor.written_by` 打旧口径垫片）
跑出 **22 处红**；回修后本仓自检 **1022 / 0**。存量用例只改了一处预期（explain_gone 的措辞分家）。

## 对拍

- `~/.cache/kw-yudao-20261130/wt`：entries --json / cards / template 逐字节相同；doctor 只多引擎版本 warn。
- `~/.cache/kw-yudao-20261130/wt2`：同上；cards 的「没归功能」清单换成 stable_ref 写法（59 条不变、裸名变带文件名，排序随之变），
  doctor 的版本行 0.3.15→0.3.16——均为预期变化。
