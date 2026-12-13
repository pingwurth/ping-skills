# design-doc-writer · 知识卡关联第二轮 max 复审（2026-12-05）

- **范围**：工作区未提交改动（`git diff HEAD -- design-doc-writer/`，8 个文件）+ 新文件 `scripts/dd/cards.py`、`tests/test_cards.py`
- **审查**：`/code-review max`（6 个 finder 角度 → 逐条对抗验证 → 补漏 sweep），约 58 分钟，`--max-findings all`
- **主会话复核**：报 14 条，**14/14 属实**——11 条在临时库用真实子进程复现（Python 3.12.11，一次性脚本 `/tmp/dd-verify-20261205/verify.py`），3 条读码确认（#5 #11 #14）
- **基线**：复核时 `python3 -m pytest tests/` → 311 passed + 7 skipped（复核期间没有改代码）；回修后 321 passed + 7 skipped
- **状态**：当日回修——#1 与其余 10 条已修，#4 只补文档，#5 / #14 不改（见文末「处理结果」）

审查原报 4 important + 1 pre_existing + 9 nit。复核后 #2（第二跳能自愈）、#3（触发冷门）、#4（口径问题）三条 important 降级，真正与文档承诺有出入的是 #1。

| # | 位置 | 问题 | 复核后 |
|---|---|---|---|
| 1 | `dd/cards.py:279` | 待确认的候选被一次零命中重查覆盖成 none/zero-hit，关卡放行 | 属实，修不修待定 |
| 2 | `dd/questions.py:107`、`dd/confirm.py:97`、`:157` | 三处 intake 拒绝的 next_step 仍指向 `phase analyzing` | 属实，能自愈 |
| 3 | `dd/cards.py:102` | 索引链接含 `%00` 时 `resolve()` 抛 ValueError | 属实，冷门 |
| 4 | `dd/lifecycle.py:190` | `kb-scan --ref` 接受库外路径并原样落账 | 属实，口径问题 |
| 5 | `dd/ledger.py:363` | `kb.cards` 形状漂移时所有子命令 exit 2，指引说的修法走不通 | 属实（既有设计） |
| 6 | `dd/cards.py:235` / `:206` | 指引说「命中 tag 见 status」，status 候选行不印命中 | 属实 |
| 7 | `dd/cards.py:335` | `--use` 不认索引里的反引号 id | 属实 |
| 8 | `dd/cards.py:52` | `clean_tags` 不按归一化去重 | 属实 |
| 9 | `dd/cards.py:220` | 索引「现在有但读不出」时 status 说「目标库没有知识卡索引」 | 属实 |
| 10 | `dd/cards.py:202` / `:218` | phase=done 时 status 仍指路 `cards --tags` | 属实 |
| 11 | `dd/ledger.py:520` | `PHASE_GUIDE["intake"]` 是死代码 | 属实 |
| 12 | `dd/cards.py:86` | 表格中途一行丢了行首 `|`，后面的卡静默消失 | 属实 |
| 13 | `tests/test_cards.py:478` | 第二条断言空转 | 属实 |
| 14 | `dd/lifecycle.py:165` | `init` / `status` / `phase` 把索引读两遍 | 属实，纯性能 |

## 逐条

路径都相对 `design-doc-writer/scripts/`（#13 相对 `tests/`）。

### 1 零命中重查清掉待确认候选（cards.py:279）

- 复现：`cards --tags 员工档案` → exit 1，pending [hrm-employee]；`cards --tags 新词甲,新词乙` → exit 0，`kb.cards = {status: none, reason: zero-hit, candidates: []}`；`phase analyzing` → exit 0。
- `_lookup` 在索引可用时无条件写 `kb.cards`；`cards_gate` 只对 `NO_INDEX_REASONS`（no-index / index-unusable）重新把关，zero-hit 算做过。上一轮回修第 2 条管的是「索引不可用时重查不覆盖」，这里是「索引可用、新 tag 零命中」。
- 口径：SKILL.md:71 写「候选卡没经用户确认时，从任何阶段进 analyzing 都会被拒」，字面上候选被重查清空后就不适用了；按「重查替换」的设计它也自洽。
- 若修：上次是 pending 而本次零命中 → 保留原 pending 记录（仍 exit 1），清除只能显式 `cards --none --because`。

### 2 intake 拒绝仍指向 phase analyzing（questions.py:107、confirm.py:97、confirm.py:157）

- 复现（有索引、phase=intake）：`q-add …` exit 2，next_step「先 dd.py phase analyzing 进入分析阶段…」→ 照做 exit 2「知识卡关联未完成…」。这第二条的 next_step 指向 `cards --tags`，所以第二跳回到正轨，不是死锁；1b 输入物确认会在关卡放行后由 `intake_guide` 给出。`confirm` 与 `reopen` 在 intake 下的拒绝同样指路 `phase analyzing`。
- 与该行自己的注释「指引必须可直接执行」不符，和上一轮第 3 条（`kb-scan --ref`）是同一类。
- 修法：三处 `next_` 改走 `intake_guide`（与 `kb-scan` 在 intake 下的做法一致）。

### 3 链接含 NUL（cards.py:102）

- 复现：索引一行 `[x](a%00b.md)` → `dd.py init --feature f3` 打印「init 完成」后 exit 2「未预期异常：lstat: embedded null character in path … 这是 bug 请回报」。台账已落盘，丢的是索引报告与指引。
- `load_index` 只包了 `read_text`；`(base / rel).resolve()` 对内嵌 NUL 抛 ValueError。`cards` / `status` / `phase analyzing` 与 intake 下的 `kb-scan` 读到同一份索引时同样中招。
- 修法：`rel` 含 `\x00` 按坏行跳过并计入提醒。

### 4 kb-scan --ref 接受库外路径（lifecycle.py:190）

- 复现：`kb-scan --ref /tmp/…/prd.md` → exit 0，`kb.ref_docs = [{path: /tmp/…/prd.md, source: manual}]`；`--ref ../x.md` → 存成原样的 `../x.md`（相对谁没有定义）。
- `_manual_entries` 对 `--standards` / `--context` 一直是这个行为（12-10 起），本变更让 `--ref` 复用它；SKILL.md:69、DESIGN.md:58 写的是「仓库内路径」。
- 口径：路径是用户（经 LLM）自己敲的，「拿它探仓库外有没有某个文件」的顾虑基本不成立；代价是绝对路径换机器失效。要拦只拦 `--ref`（别动 `--standards` / `--context`）；不拦就在文档写明库外路径原样登记。

### 5 台账形状漂移时指引走不通（ledger.py:363，既有设计）

- 读码确认：所有子命令都先 `load_ledger`，`init` 对已存在的台账走恢复模式 → 同样被拒，没有任何子命令能绕过校验重写 `kb.cards`。文案里的「备份后重新 init」实际要求先把台账文件移走。
- 可改文案（「把台账文件移走后重新 init，问题与历史会丢」），或不动。

### 6 status 不印命中 tag（cards.py:235 / 206）

- 复现：pending 后 `dd.py status` 的候选行是 `hrm-employee 员工档案详情（匹配度 4）knowledge/cards/backend/hrm-employee.md`，命中的 tag 只出现在 `cards --tags` 的输出和 `--json` 信封里。
- 修法：候选行补上命中（`_hit_text` 现成），比让 LLM 重跑一次省。

### 7 --use 不认反引号 id（cards.py:335）

- 复现：`cards --use` 带反引号的 hrm-employee → exit 2「未知卡片 id … （可选：hrm-employee、…）」；不带反引号正常。`load_index` 把索引 id 的反引号剥了（99 行），`_settle` 的 `want` 没剥。
- 修法：`want` 里每个 id 也去反引号。

### 8 clean_tags 不按归一化去重（cards.py:52）

- 复现：`cards --tags MQ,mq` → 「提取 tag（2）：MQ、mq」「未命中 tag（1）：mq（…有同义写法可并上重查）」；`kb.cards.tags` 也留两个变体。
- 修法：按 `norm_tag` 去重、保首个。

### 9 索引读不出时说成没有（cards.py:220）

- 复现：没有索引时查过一次（reason=no-index）→ 之后写出一份非 UTF-8 的索引 → `dd.py status`「关联知识卡：无（目标库没有知识卡索引；…）」。
- 修法：这个分支看 `load_index` 现在的结果，读不出就提示重跑 `kw.py cards --write`。

### 10 done 阶段仍指路 cards（cards.py:202 / 218）

- 复现：phase=done、之后才有索引 → `dd.py status`「未检索（…3 张卡）→ dd.py cards --tags」→ 照做 exit 2「phase=done 已终态」。
- 修法：done 时去掉尾巴（或改成「如需修订先 reopen」）。

### 11 PHASE_GUIDE["intake"] 是死代码（ledger.py:520）

- 读码确认：`_guide` 与 `cards._next` 在 intake 下一律被 `intake_guide` 截获（它对 intake 的每种状态都返回非 None）；`_phase_guide` 的其余调用点（confirm.py:57 / 143 / 144）都到不了 intake。本次 diff 改写的这段文案不会出现在任何输出里，测试也没有引用。
- 修法：删掉该条目，或在 `_phase_guide` 上注明 intake 走 `intake_guide`。

### 12 表格静默截断（cards.py:86）

- 复现：三行卡的索引，第二行丢了行首 `|` → `init` 报「1 张卡、4 个标签」，没有提醒，后两张卡不可见。
- 修法：表格结束于非空、非标题行时补一条「疑似截断，重跑 kw.py cards --write」的提醒。

### 13 空转断言（tests/test_cards.py:478）

- 复现：`refused(dd, "cards", "--feature", "tiny", "--tags", "人")` 的 exit 2 来自「特性 'tiny' 的台账不存在」，没走到 `clean_tags`；同一校验在活跃特性上确实生效（「--tags 里没有够 2 个字的 tag（人）」）。
- 修法：去掉 `--feature tiny`。

### 14 索引读两遍（lifecycle.py:165）

- 读码确认：`cmd_init` 先 `load_index` 打印索引报告，随后 `_guide → intake_guide → cards_gate` 再读一遍；`status` 与 `phase` 的 no-op 分支在没做关联时同样。量级是毫秒级。

## 处理结果（2026-12-05，用户定：10 条全修、#1 修、#4 只补文档、#5 / #14 不改）

每条一条用例 `tests/test_cards.py::test_review2_NN_*`：先在未修引擎上跑出红（10 条恰红，修掉空断言的那条原用例保持绿），修完全绿；再在隔离副本里逐条还原修复，恰好对应的用例变红（#9 与 #10 的 218 行落在同一个 diff hunk 里，另做了两次单独还原）。自检 311→321 绿 + 7 skip。

| # | 改法 | 用例 |
|---|---|---|
| 1 | `_lookup`：上次是 pending 而本次零命中 → 不写 `kb.cards`、不记 history，词表照打，exit 1 并指回候选；清除只能 `cards --none --because` | `test_review2_01` |
| 2 | q-add / confirm / reopen 在 intake 下的 `next_` 改用 `cards.intake_guide`（与 status 同源） | `test_review2_02` |
| 3 | 链接含 NUL 按坏行跳过（计入「文件不存在」那条提醒） | `test_review2_03` |
| 4 | 只补文档：SKILL.md 1b、DESIGN.md、cli.md 写明库外路径不拦、按原样登记、绝对路径换机器失效 | — |
| 6 | status 候选行补上命中 | `test_review2_06` |
| 7 | `--use` 的 id 去反引号 | `test_review2_07` |
| 8 | `clean_tags` 按归一化后的形式去重 | `test_review2_08` |
| 9 | reason 是 no-index / index-unusable 而索引现在读不出：说「现在索引在但不可用」，带上 `index_problem` 的提醒 | `test_review2_09` |
| 10 | phase=done 时 status 不再指路 `cards --tags`，改提示 reopen | `test_review2_10` |
| 11 | 删掉 `PHASE_GUIDE["intake"]`，表上注明 intake 的指引只出自 `cards.intake_guide` | `test_review2_11` |
| 12 | 表格结束于非空、非标题行时提醒「多半丢了行首竖线」 | `test_review2_12` |
| 13 | 去掉空转断言里的 `--feature tiny`，改为断言真实的报错 | `test_review_07`（原用例） |

文档同步：SKILL.md（1a 禁止推进、1b 库外路径）、DESIGN.md（设计决策两条 + 已知边界）、references/cli.md（`kb-scan` 与 `cards` 的清洗 / 重查 / `--use` 口径）。没做的：#5（台账形状漂移的指引文案）、#14（索引读两遍，毫秒级）。

仍然保持的设计：重查有命中时照旧替换待确认的候选（新候选仍要用户确认）；已确认的关联被重查覆盖（原本就有提醒）。
