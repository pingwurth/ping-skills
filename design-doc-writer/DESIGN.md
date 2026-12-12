# DESIGN.md — 技法来源与设计决策（内部文档，非用户契约）

## 技法来源（Source → Taken → Changed）

| 来源 | 取了什么 | 改了什么 |
|---|---|---|
| mattpocock `grilling`（~/.agents/skills/grilling） | 设计树 + frontier 轮次制；每题编号+推荐答案+`---` 分隔；事实自查/决策问用户；frontier 清零后还需用户确认 shared understanding | frontier 从"模型当场判断"改为 dd.py 依 depends_on 纯图算法计算；问题落盘进台账（原版只活在对话里，"Every other grilling skill leaves the session in your head"） |
| mattpocock `domain-modeling`（grill-with-docs 的实际落盘方） | ADR 三重准入门（难逆转/无上下文会困惑/真实权衡）；NNNN-slug 编号；"一个 ADR 可以只有一段"；CONTEXT.md 术语表格式（`**术语**:` + `_Avoid_:`） | ADR 收进本技能的 docs/adr/ 与决策表联动（check 做 ADR↔文档三向对账）；术语表并入需求分析文档一节而非独立 CONTEXT.md（设计文档特性天然单特性作用域） |
| Meta muse-code `grill-and-record`（泄露存档） | Draft/Final 两态；已定决策立即落盘不攒批；未决显式标注；仅用户显式接受才转 Final；中断保全绝不自动回滚；遵循目标库既有文档位置 | Draft→Final 变为 Draft→Confirmed 且只能走 `dd.py confirm --because`（脚本门禁 + 审计留痕）；落盘对象从决策记录扩为两份文档 |
| Hermes `grill-me` v2.0.0 | 提问维度三分支（Understanding/Technical/Edge）+ Pitfalls 清单 | 扩为 12 个 dimension 枚举（+ui/data-model/api/compat/cache/nonfunc/release/ops），每个带跳过条件，与 q-add 校验、manifest 章节联动 |
| 本仓库 `sensors-analyze` | 轻协议风格：stdout 末行唯一 `next_step:`、日志走 --log、退出码契约（1=正常流转信号）、占位符禁令、人工确认关卡、utils 的 stderr 重定向模式 | 产物目录统一迁至 `<WORKSPACE>/docs/agentspace/design-doc-writer/` |

grill-with-docs 原版"一行委托另一个 skill"的架构被其官方文档记载为不可靠（skill 委托 skill 常加载失败），故本技能把全部关键指令内联。

## 设计决策

- **按 feature 隔离台账（向后兼容旧 `ledger.json`）**：新台账存 `<WORKSPACE>/docs/agentspace/design-doc-writer/features/<slug>.json`，`active` 记录当前活跃特性，支持 `--feature <slug>` 全局切换；同一特性重复 `init` 仍进入恢复模式绝不重置，不同特性独立隔离不互相锁死；存量单文件 `ledger.json` 无需迁移仍可无缝读写。
- **enabled 而非 required**：章节清单用 enabled 开关（manifest 可翻转），门禁只校验启用章节——项目形态差异（有无 UI/缓存/灰度）靠开关表达，不靠多套模板；小特性另提供 `--mode single` 轻量单文档模式（跳过 `analysis-doc`，只交付 `design.md`）。
- **H2 精确标题匹配**：章节完整性门禁以 `MANIFEST_DEFAULTS` 常量为单一事实源 + `test_templates.py` 断言模板文件同步，双保险防漂移；不用 HTML 注释标记（不污染用户文档）。
- **design 确认零 open 零 deferred（严格）**：延期问题要么答掉（`q-answer --answer`），要么裁剪掉（`q-answer --drop --reason` 归档进 IN/OUT，不再阻塞下游与门禁）。详细设计里藏未决决策是"谎言工厂"——写下的每个行为都没有隐藏分支。
- **frontier 动态计算、round 只是快照**：q-add 时记结构深度（排序展示用）；frontier 每次实时按 status 算（`answered`/`dropped` 均视为前置已决，重答/延期/裁剪会改变可问集合但 round 不变）。单轮超过 6 题给分批软提示（不强截）。
- **单一围栏解析 + 轻量代码堆砌 WARN**：`_parse_fences` 统一支撑围栏配平、标题/状态行隔离、顶层 mermaid 提取与非 mermaid 超长代码块 WARN（>15 行提醒硬约束 5）；外层 ```` ````markdown ```` 内嵌套的示例围栏不再误判；stdlib 无 mermaid 语法解析器，mmdc 仍留待后续。
- **kb.primary 是默认建议不是强制**：偏好序 `codegraph > repowise > knowledge-wiki > openwiki > pwiki > wiki > graphify` 只是缺省，SKILL.md 明示 LLM 可按问题性质改用任一可用源。
- **显式审计 `reopen` 通道**：`phase` 仍不可直接离开 `done`、`manifest` 仍锁定已确认文档，但经 `dd.py reopen --reason` 可显式解除锁定、原子回写文档状态行为 `Draft`（重开 `analysis` 时连锁降级已确认的 `design` 保持不变量），打通评审打回修订与回流改清单两个闭环。
- **命名/码值规范走 references 与调研面而非门禁**：markdown 表格里的标识符无法与目标库惯例可靠机械比对，误报会侵蚀门禁可信度，故 check 不校验命名，三件套代替——references/coding-standards.md 基线（write-time 指引 + SKILL.md 硬约束 9）、kb-scan 规范文档探测（覆盖 repo 根、`docs/` 及 `docs/` 非隐藏直接子目录，排除 `design`/`adr` 产出目录）与 `--standards` 登记（kb.standards_docs 入台账可断点续跑，手动项重扫保留；不参与 primary 评选）、question-dimensions 把命名惯例定性为"先查的事实"。
- **脚本级双阶段拷问（`design-grilling` + 防空过 `--reason`）**：`full` 模式在 `analysis-doc` 确认后强制进入 `design-grilling`，专门压测架构/接口/DB/缓存/非功能/并发边界（`stage=design`），`analysis-doc` 不再直通 `design-doc`；若逐维度自查确无新增设计问题，须向用户确认后通过 `dd.py phase design-doc --reason` 审计留痕放行（防空过）；`run_checks` 对 `design` 同样校验 `phase in (design-doc, done)` 堵死跳过 `design-grilling` 直走 `confirm` 的后门，同时兼容旧台账已在 `design-doc` 的存量场景；`--mode single` 保持单轮 `grilling → design-doc`。
- **`grill-with-docs` 缺失纪律内化与 `CONTEXT.md` 只读基线**：把 `domain-modeling` 四大主动拷问动作（术语挑刺 / 模糊词收紧 / 具象场景压测 / 代码现实对质）、`grilling` 动态扩树与非阻塞查事实、以及 `ADR-FORMAT.md` 七类标尺内化进契约文档；`kb-scan` 自动探测根 `CONTEXT.md` / `CONTEXT-MAP.md`（含解析仓库内相对 `.md` 链接）并支持 `--context` 手动登记，存入 `kb.context_docs` 作为只读挑刺基线；拍板术语仍落盘到 `requirements-analysis.md`「术语表」，严守硬约束 1 不改目标库根目录文件。

- **已确认文档内容指纹**：`confirm` 时记正文 sha256（围栏外状态行置空、行尾归一——状态行随 confirm/reopen 流转、autocrlf 检出都不算内容改动）；`check` / `confirm` / `finish` 对已 confirmed 的文档比对，漂移即 FAIL `confirmed-drift`，重跑 confirm 不能把静默改动盖成已确认，只能 `reopen` 后修订重确认——硬约束 2「已确认文档只能经 reopen 修订」从口头约定变成门禁。旧台账已确认文档没有指纹：WARN `fingerprint-missing`，reopen 重确认后受保护。
- **网络调用门禁的宽认**：参与方 id↔别名双向映射（箭头写哪边都算）；```` ``` ```` 与 `~~~` 围栏等价；类型列 `DB` / `Database` / `MySQL` / `数据库`、`Cache` / `Redis` 都按类型认（提示语说「补充 Cache/Redis 目标」，匹配口径跟上）。门禁仍只保证「清单 ⊆ 时序图」，清单本身列没列全靠人。
- **ADR 编号绑定问题**：重答带 `--adr` 沿用原编号（决策表里的 `ADR-NNNN` 引用不失效），换 slug 时在台账落盘成功后给旧文件改名；`--no-adr` / `--defer` / `--drop` 清除分配时点名已落盘的文件（门禁此后不再对账它，不删就是孤儿）。
- **批次文件进产物目录 `batch/`**：单题 CLI 参数经 shell 会被展开反引号和 `$()`，含这类字符的文本一律走 `--batch`，文件放 `<WORKSPACE>/docs/agentspace/design-doc-writer/batch/`（硬约束 1 的写入范围内；题干入库后不能改）。
- **dd.log 追加写**：`history[]` 只记成功的状态变更，失败现场（未预期异常的栈）靠日志留痕，`mode="w"` 会被下一次调用清空；与 sensors-analyze 镜像的有意差异见 `scripts/utils.py` docstring。
- **决策对账（`decision-coverage` / `decision-dangling`）**：台账里每个已答问题都要在对应文档出现——需求问题进需求分析文档的决策表，设计问题进详细设计文档的「决策与 ADR 索引」，`--mode single` 只有设计文档就全归它；反过来，文档里出现的问题编号必须来自台账。待确认文档缺了或多了一律 FAIL，已 confirmed 的只 WARN（含旧台账存量，要改得先 reopen）。这是门禁从「验结构」往「验实质」迈的一步，也是唯一能机械验证的实质：用户拍过的板没在交付物里丢，也没有凭空多出来。
- **模板指引不算内容（`section-skeleton`）**：章节里只有纯括号指引、「**标签**：（说明）」或没有数据行的空表，按没写处理。doc-templates.md 的设计骨架因此每种 shape 都补了示例行，`test_templates.py` 锁定「骨架替换掉 H1 / H3 的刻意占位后原样过全部门禁」；`<特性名>`、`<子域 N：…>` 与 `……` 一样进门禁占位符。
- **网络调用清单双向对账（`net-call-unlisted`）**：mermaid 图里画了却没登记的中间件 FAIL——时序图只看参与方名（消息文字里提到不算），架构总览等其余图看整段图源；只在行文里提到才 WARN。信号词按 ASCII 边界匹配（紧贴汉字也认），正文与围栏内全扫。旧实现只扫围栏外正文，而且图里出现过的词会被抑制——图里画了却没登记的漏列从不报警。清单写 id、图里用别名（或反过来）算已登记。
- **批次读 stdin + 带 id 修订**：`--batch -` 配 `<<'EOF'` heredoc，shell 不展开任何字符；q-add 批次条目带 `id` 表示修订该 open 问题（编号不变，`q-edit` 入 history），已答 / 延期 / 裁剪的不许改。新增与修订共用一套字段校验（`_write_question_fields`）。
- **reopen 回位**：从设计阶段（design-grilling / design-doc / done）重开 analysis 时台账记 `reopen_return`，重新 confirm 后直接回到原阶段（design-doc 且仍有延期问题时退到 design-grilling）。答掉延期问题后同步标注 = reopen → 改 → confirm，confirm 自带门禁。
- **引擎按职责拆包**：`scripts/dd.py` 是不到 40 行的薄入口，实现在 `scripts/dd/`——`ledger`（常量单一事实源、台账读写、frontier）/ `gates`（围栏、指纹、章节与决策对账）/ `netcall`（网络调用对账）/ `questions`（q-add / q-answer / frontier）/ `lifecycle`（init、kb-scan、phase、manifest、status）/ `cards`（知识卡索引解析、tag 检索、确认落账、intake 关卡）/ `confirm`（check、confirm、reopen、finish）/ `cli`。拆分是纯搬运：端到端探针对旧单文件逐字节对拍零差异；`test_ledger.py` 锁定入口薄、单模块 ≤700 行、纯 stdlib；`dd/__init__.py` 再导出测试与外部取用的面。
- **门禁输出带文档前缀**：两份文档一起检时每行标 `[analysis]` / `[design]`（台账级 ADR 对账那行不带），只检一份时不加。真跑一遍时两份文档的 `[PASS] sections-ok` 挨着出现，分不清哪条是哪份的。
- **拷问纪律每轮在场**：`frontier` 列出问题后固定带一行纪律提醒（动态扩树、术语挑刺、模糊词、代码对质），不靠 LLM 记得去读 `references/question-dimensions.md`。
- **q-add / q-answer 自带 frontier**：拷问阶段这两个命令收尾时直接打印一行 frontier 与下一步，next_step 相应改成「直接开问」或「清零后求确认」；单独的 `dd.py frontier` 只在查看时用。真跑一遍 22 条命令里有 5 条是 frontier。
- **机器可读出口 `--json`**：任何子命令带 `--json`，stdout 是一个信封（exit / next_step / human + 台账快照：phase、docs、questions、frontier、items），人类可读文本进 `human`。实现上不重构各命令的打印，入口统一捕获；门禁项与 frontier 由 `run_checks` / `_frontier_state` 留在模块级变量里。argparse 错误仍是记录在案的例外（无信封）。
- **内容一致性门禁**：能机械对账的五项。无歧义的一项按「待确认 FAIL、已确认 WARN」——TDD 用例的「对应设计章节」必须是本文档真实标题（`tc-section-dangling`，标题后带括号补注也算对上）；靠启发式的四项只 WARN——术语表 `_Avoid_` 别名在正文复活（`glossary-avoid`：中文没有词边界，别名是常用词时子串命中拦不住，评分复盘时实测会误伤「价格同步」，所以不拦）、状态图的状态应出现在某张码值表（`state-code-mismatch`）、「数据库设计」定义的表应出现在 erDiagram（`er-table-missing`，只查这个方向：ER 里的既有表不会被本文档重定义）、决策表某行的文本与台账答案几乎不重叠（`decision-fidelity`，字符二元组 Jaccard < 0.15；「按推荐」这类没有自己措辞的答案不比）。
- **日志留结构化收尾**：`dd.log` 每次调用追加一行 `[exit] 码 fail=[…] warn=[…] next=…`，评估脚本与排障靠它复盘门禁失败史。
- **`references/cli.md`**：命令速查、`--json` 字段、每个子命令的注意点从 SKILL.md 搬到这里；SKILL.md 只留流程与纪律（15.1 KB，最初 16.9 KB）。next_step 实时给出下一条命令，所以参数不必常驻。
- **独立评估 `tests/eval/`**：合成仓库 + 两份需求 + 用户剧本；用 `claude -p`（stream-json）起无头会话，模型要提问时输出 `<<<ASK>>>` 块，脚本按剧本作答后续跑同一会话；结束后从台账、`git status`、`dd.log`、工具调用流里机械判分，`--judge` 另起只看文档的会话按评分表打分。安装时不带走。
- **门禁语料 `tests/test_gate_corpus.py`**：独立评估里别家模型真实写出的两份设计文档（原样存在 `tests/fixtures/real_docs/`）必须零 FAIL 零 WARN；再在它们上面做 11 种「写错了会是什么样」的变异，逐条断言门禁抓得住。新门禁上线前的自查落在这里：先过语料，再谈上线。语料第一天就抓到一个洞——声明「无网络调用」会让反向对账短路，图里画了 Kafka 照样放行（已修：没有清单也过反向对账）。
- **内容门禁只留一条硬拦**：TDD 用例的章节引用（标题后带括号补注也算对上）。术语别名降成 WARN——中文没有词边界，别名是常用词时（`_Avoid_` 列了「价格」而特性叫「价格同步」）子串命中拦不了；`question-dimensions.md` 同步要求常用词别收进 `_Avoid_`。
- **confirm analysis 自动进入 design-grilling**：需求分析确认完下一步一定是设计拷问，省掉一条 `phase` 命令；从设计阶段 reopen 回来的仍回原阶段。`phase` 的 `--reason` 校验挪到 no-op 返回之前——已在该阶段时带 `--reason` 也要被拒。
- **门禁诱发的套话**：评审在两次评估里都点出「像是为了过门禁补出来的说明」（固定的图前引导句与图后「结论：」、编出来的术语别名、解释自己为什么改表头 / 没写 ADR）。这些不是门禁要求，是范例和风格规约的句式被照抄：范例与骨架里去掉固定句式、风格规约改成「让读者知道图回答什么就行」、模板明说别在文档里解释自己、没有自然别名就不写 `_Avoid_`；评审提示加了 naturalness 分与 boilerplate 清单，用来量效果。
- **决策一致性看每一条决策记录**：`decision-fidelity` 对「问题编号独占一格」的表格行逐行比对台账答案——索引行被写成推荐答案、正文别处还写着用户的决策时，只看最像的那一行会放过这种自相矛盾（变异探针抓到的）。
- **设计拷问清零后先回填范围**：设计阶段的决策常会加配置键、新表、新调用方，已确认的需求分析文档的「范围 IN/OUT」会过时。SKILL.md 阶段 4.5 要求 frontier 清零后先对照、有出入就 `reopen --doc analysis` 回填再重新 confirm（独立评估的评审点出过这个缺口）。
- **独立评估结果（2026-12-04）**：claude（glm-5.2）与 qwen（qwen4-max）各 3 次，含 9770 个文件的 yudao-cloud 与 ping-skills 两个真实仓库，7 次全部跑完：零越界写入、终检零 FAIL 零 WARN、都读了 SKILL.md 与全部 references；命令数 12–22；变异探针在每份产出上适用 8–10 条全部抓住。评审点出的剩余问题都是内容级的设计缺陷（自相矛盾的接口声明、状态机与清理时序对不上），门禁管不了，要靠评审。
- **门禁码速查**：`references/doc-templates.md` 末尾的表解释全部 FAIL / WARN 码；`test_templates.py` 锁定脚本里出现的每个码都在表里。
- **完整范例 `references/example.md`**：小特性「订单导出」的两份文档 + ADR，测试锁定零 FAIL 零 WARN；LLM 落笔前通读，对齐详略程度。- init 路径校验：文档 / ADR 目录路径按写法（normpath）或真实落点（resolve）任一在目标库内即放行，文档须 `.md`——硬约束 1 的脚本兜底（`confirm` / `reopen` 会按台账路径回写文件）；`docs` 是指向库外的符号链接属于仓库自己的布局，不拦。
- **知识卡关联在 intake 收尾（阶段 1.5，不新增 phase）**：目标库有 knowledge-wiki 的卡片索引 `knowledge/cards/index.md` 时，LLM 只做两件语义活（从需求提 tag、复判候选卡是否真相关），其余全归脚本——解析索引（只信落在 `knowledge/cards/` 内且文件存在的链接）、归一化（NFKC / casefold / 去分隔符）、精确 + 双向包含匹配、按匹配度排序截断到 10 张、只读卡片头 40 行抽「一句话」组装复判档案，零命中时列出词表让 LLM 对着它再提一次。脚本管高召回，弱相关交给 LLM 复判过滤，所以不给英文子串加词边界（那会挡掉 `MQ ~ RocketMQ` 这类真命中）。候选经用户确认（`cards --use / --none --because`）落 `kb.cards`（`none` 带 `reason`：no-index / index-unusable / zero-hit / rejected）。进 `analyzing` 由脚本把关：候选没确认，从哪条边进都拒（重查会清空已确认的关联；零命中的重查则不清待确认的候选——换一组 tag 没命中不等于用户否决，清除只能 `--none`）；没做关联——或因索引不可用记了无关联、索引现在可用了——只拦 `intake → analyzing`，回流边上的旧台账不强制补做。没有可用索引时不拦，重查也不覆盖已有记录，读不出只提醒，关卡不会变成死锁。放 intake 而不是 analyzing：它是输入物，且 analyzing 不问用户、首个 q-add 就推进到 grilling。intake 的指引只有一个出处（`cards.intake_guide`）：q-add / confirm / reopen 在 intake 下被拒时也给它，与 `status` 的 next_step 同源，照着做不会连着两条都被拒。
- **补充参考文档进台账**：intake 收尾固定问一次「还有要补充的说明或文档吗」，用户给的仓库内路径经 `kb-scan --ref` 登记（复用规范文档 / 术语表那条手动登记路径），存 `kb.ref_docs`，重扫保留——续跑后 LLM 仍知道有过补充文档。越出目标库的路径不拦（`--standards` / `--context` 同一行为）：路径是用户自己给的，谈不上「被诱导去探仓库外有没有某个文件」；代价是绝对路径换机器失效，所以口径仍是优先给库内相对路径。链接与口头说明不进台账。

## 已知边界

- confirm 无法验证"用户真的说过确认"——与 sensors-analyze 的 `# CONFIRMED` 同信任级别：靠 SKILL.md 硬约束 + `--because` 审计留痕。
- openwiki 可用性只能靠 `kb-scan --openwiki` 自报（脚本无法探测 MCP），漏报只影响台账记录完整性，不挡流程。
- 复杂度估算是粗估（按箭头与端点 token 计数），只用于 WARN 提醒拆图。
- 门禁验的仍是可机械比对的东西：章节有实质内容、决策与网络调用对账、图型与复杂度。写得对不对、方案好不好，脚本判断不了。
- 知识卡检索是字面匹配：需求写「用户」而索引写「后台账号」这类同义词不命中，靠「多给同义说法」和「零命中时列词表重查一次」补。只认 `index.md`——索引落后于卡片、被手改坏（读不出、表格中途断掉、坏链接）、老版本知识库有卡没索引，都按无关联处理（只提醒重跑 `kw.py cards --write`）；宽标签不降权，标题与卡片 id 不参与匹配；候选超过 10 张时低分的看不到（输出会说明）。
- 知识卡关卡只能验证「做过并留了 `--because`」，验证不了用户真的确认过（与 `confirm` 同一信任级别）；「输入物确认问过没有」脚本验不了，与 shared-understanding 确认同一信任级别；需求原文、链接与口头补充仍只存在于对话里。
