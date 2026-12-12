# 命令行参考（`scripts/dd.py`）

SKILL.md 只留流程与纪律；全部子命令、参数和机器可读输出都在这里。每个子命令跑完，stdout 末行的 `next_step` 就是下一条该执行的命令，所以通常不需要背参数。

## 子命令速查

```bash
dd.py init --feature <slug> [--shape web|api|backend|library] [--mode full|single] [--analysis-doc p] [--design-doc p] [--adrs-dir p]
dd.py kb-scan [--openwiki] [--standards <路径>] [--context <路径>] [--ref <路径>]
dd.py cards [--tags "<a,b,c>"] [--domain "<业务域>"] [--workspace <kw-workspace.json>] | --use <id,id> --because "<用户确认原话摘要>" | --none --because "<原话摘要>"   # 检索 / --use / --none 三选一
dd.py q-add --dimension <d> --title <t> --body <b> --recommendation <r> [--depends-on Q001] [--facts <t>] [--stage requirements|design] [--batch questions.json]
dd.py q-answer <QID> --answer "<决策>" [--adr --adr-slug <ascii>|--no-adr] | <QID> --defer --reason "<原因>" | <QID> --drop --reason "<原因>" | --batch answers.json
dd.py frontier                       # 单独查看用：exit 1 = 还有待办；拷问阶段 q-add / q-answer 已自带 frontier
dd.py phase <intake|analyzing|grilling|analysis-doc|design-grilling|design-doc|done> [--reason "<无新增设计问题理由>"]
dd.py manifest --enable ui,cache --reason "<t>" | --disable release --reason "<t>"   # --reason 每次必填
dd.py status                         # 中断恢复入口（多特性时列出其他特性）
dd.py check [--doc analysis|design|all] [--json]
dd.py confirm --doc <analysis|design> --because "<用户确认原话摘要>"
dd.py reopen [--doc analysis|design] --reason "<原因>"   # 审计重开已确认文档或 done 终态
dd.py finish
# 全局参数：--repo <path>（默认 CWD）、-o/--output-dir <path>（默认 <当前工作空间>/docs/agentspace/design-doc-writer）、--feature <slug>（默认当前活跃特性）、--log <path>；子命令前后均可传
```

- `init`：建台账；同特性已存在则进入恢复模式绝不重置；默认文档落在 `<out_dir>/design/<feature>/`、ADR 落在 `<out_dir>/adr/`，可通过 `--analysis-doc` / `--design-doc` / `--adrs-dir` 覆盖（路径须在产物目录或目标库内且文档为 `.md`）。
- `kb-scan`：探测知识库、规范文档、术语表；`--standards` / `--context` / `--ref` 登记的路径相对目标库根解析，重扫保留手动项（`--ref` = 补充参考文档，进 `kb.ref_docs`；它只重建探测项，`cards` 命令落的 `kb.cards` 原样保留）。越出目标库的路径不拦、按原样登记（绝对路径换台机器就失效，优先给库内相对路径）。
- `cards`：关联知识卡（intake 收尾）。`--tags` 检索 `<repo>/knowledge/cards/index.md` 并落账——tag 归一化（NFKC、casefold、去空白与 `- _ / · ・`）后相等算精确（权重 2），都 ≥ 2 字且互为子串算包含（权重 1）；卡片匹配度 = 权重和，按「匹配度 → 精确命中数 → id」排序，最多列 10 张候选，零命中时列出索引的标签词表（≤ 60 个）；exit 1 = 有候选待用户确认，exit 0 = 没有可用索引 / 零命中（已记 `none`；上次还有待确认的候选时例外，见下）。
  `--tags` 先清洗再探索引（去空白、按归一化后的形式去重、丢掉不足 2 个字的），有没有索引校验都一样；没有可用索引（不存在、读不出）时已有的记录原样保留，一次重查不会把它清掉；有可用索引时重新 `--tags` 会覆盖上次的候选与确认，唯一的例外是零命中的重查不清待确认的候选（仍 exit 1，清除只能 `--none`）——候选只能经用户确认落定。`--use` 以索引现有的卡为准（台账里的旧候选只补索引里已经没有、且文件还在的 id），只认这两处的 id（索引里的反引号写法照抄也认）；`--use` / `--none` 必带 `--because`。`kb.cards.reason` 记下 `none` 的缘由（`no-index` / `index-unusable` / `zero-hit` / `rejected`）。
  `--domain "<业务域>"`：按业务域找卡（可与 `--tags` 同给，也可单独给）——词是工作区业务域的 id / 显示名 / 别名，对上的卡取自索引的「## 业务域 → 卡片」一节与 `knowledge/cards.json` 里声明的 `domain`；每个域命中记 2 分，与 tag 命中相加。一个词对上几个业务域（工作区里 id / 显示名 / 别名跨域重名）时报歧义、exit 2，不按文件顺序取第一个。给过的业务域记在 `kb.cards.domain`（不混进 `tags`），status 的「提取 tag」后面带一句「业务域：…」，重查建议里照样带上 `--domain`。
  `--workspace <路径>`：工作区文件 `kw-workspace.json`（knowledge-wiki 的跨仓库配置）；不给时读目标库 `knowledge/wiki.json` 的 `workspace`。用它的 `vocab`（规范名 → 别名）双向展开 `--tags`：写了别名就并上规范名、写了规范名就并上别名（输出里「工作区词表展开：+…」），原词或它展开出的同义词命中任一就算这个原词命中；用它的 `domains` 认业务域的别名。显式给的路径读不出 → exit 2；从 `wiki.json` 找到的那份读不出只当没有工作区，不挡设计流程。
  关卡：候选没经用户确认，从哪条边进 `analyzing` 都被拒；「做过关联」只要求 `intake → analyzing`——没做过，或因索引不可用记了 `none` 而索引现在可用了，都被拒（明确 `--none` 的不算）。没有可用索引的仓库不拦；`phase=done` 后不可再改。
- `q-add`：`--batch` 接文件路径或 `-`（stdin）；批次条目带 `id` 表示修订该 open 问题（编号不变）。
- `q-answer`：`--answer` / `--defer --reason` / `--drop --reason` 三选一；`--adr --adr-slug` 分配 ADR（重答沿用原编号）；`--no-adr` 清除分配。
- `frontier`：拷问阶段 `q-add` / `q-answer` 已自带一行 frontier，一般只在单独查看时用。
- `phase`：`--reason` 只用于 full 模式 `design-grilling → design-doc` 且零新增设计问题时；已有设计问题时再传会被拒。
- `manifest`：`--reason` 每次必填；已 confirmed 文档的章节清单锁定，要改先 `reopen`。
- `check` / `confirm`：`confirm` 自带门禁（FAIL 逐项打印），复核修订稿时不必先跑 `check`。`confirm --doc analysis` 成功后直接进入设计拷问（design-grilling）；从设计阶段 `reopen` 回来的则回到原阶段。
- `q-add` / `q-answer`：拷问阶段收尾会自带一行 frontier 与下一步，一般不必再单独跑 `frontier`。
- `reopen`：省略 `--doc` 时优先重开 design，否则 analysis；重开 analysis 连锁降级已确认的 design；从设计阶段重开的，analysis 重新 confirm 后自动回到原阶段。

## 退出码（全部子命令一致）


| 退出码 | 含义 | 处置 |
|---|---|---|
| 0 | 完成 / 门禁全 PASS | 按 next_step 推进 |
| 1 | **正常流转信号，非失败**（frontier 有待办 / 知识卡候选待确认 / check 有 FAIL / confirm 被拒 / finish 未双确认） | 按 next_step 修复后重试 |
| 2 | 执行异常（参数错 / 台账缺失或损坏 / 非法状态流转 / IO 错误） | 读错误信息修正；台账问题只能用子命令修复 |


## 机器可读输出（`--json`）

任何子命令加 `--json`，stdout 就是一个 JSON 对象，人类可读文本不再直接打印：

| 字段 | 说明 |
|---|---|
| `cmd` / `exit` | 子命令名与退出码（含义同上表） |
| `next_step` | 下一步指令（与不带 `--json` 时末行相同） |
| `human` | 人类可读摘要原文 |
| `feature` / `phase` / `mode` / `docs` / `questions` | 台账快照；台账读不了（不存在、损坏）时省略 |
| `frontier` / `blocked` | 最近一次 frontier 计算：可问问题与被阻塞问题（等谁） |
| `items` | 最近一次门禁结果：每项 `level`（PASS / FAIL / WARN）、`code`、`doc`（analysis / design / null）、`msg`、`hint` |
| `cards` | 知识卡关联（台账里的 `kb.cards`，做过 `cards` 才有）：`status`（pending / confirmed / none）、`reason`（`none` 的缘由）、提取的 `tags`、`domain`（按业务域检索时给的词，没给过则省略）、`candidates[{id, title, path, score, hits[{tag, index, how}]}]`、`confirmed[{id, title, path}]` |

记录在案的例外：**argparse 参数错误**（拼错 flag / 缺失必填参数）发生在 `--json` 生效前——usage 打印到 stderr、stdout 为空、exit 2，不会有信封。
