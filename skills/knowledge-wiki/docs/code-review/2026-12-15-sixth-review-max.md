# 2026-12-15 第六轮深度审查（max）

对象：`skills/knowledge-wiki/` 全部引擎代码（~15k 行，不含 selftest）+ 文档契约。
方法：6 个并行审查组逐行细读（扫描/入口/路由、台账/证据/保鲜、卡片/模板/渲染、引擎/栈/骨架、基础设施/规则/体检/CLI、文档↔脚本契约），全部 P1 经代码核实，其中 3 条主会话亲手复现。
基线：`python3 scripts/kw.py selftest` **1198 通过 / 0 失败**；确定性（跨 PYTHONHASHSEED 两遍字节一致）、空跑默认、render 幂等、卡片状态机自修不留行等核心契约实测完好。2026-12-14 已修的 17 条（review-fix-1214 / 1214b）未重复报。

**结论：8 条 P1 + 24 条 P2。** 主链质量高，问题集中在「畸形输入防护不全」「启发式漏边」「个别路径与自述契约不一致」。

## P1（崩溃 / 静默错误结果 / 契约违反）

### P1-1 routes.py:47-51 —— 落单引号吞掉整张路由表
tokens 的引号分支无「到行尾未闭合不算串」护栏（scan.py `_string_end` 有，routes 没同步）。
复现（主会话亲手）：JSX 文本 `Don't panic` 里的 `'` 被当开引号，`'/b'` 及后续记号全被吞成垃圾串，路由表身份键丢失；端到端表现为子路由触发词从 `/user/profile` 退化成 `profile`、source 从 `table` 降 `regex`。
修法：单/双引号到行尾未闭合当标点（反引号模板串仍可跨行）。

### P1-2 stacks.py:431 —— cmd_stack 丢 git 顶层根
`files, _ = repo_files(root)`：文件清单相对 git 顶层，读盘却用传入子目录（`open_context:679` 是 `files, root =`，两处口径不一）。
复现（主会话亲手）：`--repo <仓库>/svc` 时 svc 自带 spring-boot pom 却 stacks 为空；`--write` 把错配置落进 `svc/knowledge/wiki.json`。
修法：改 `files, root = repo_files(root)`。

### P1-3 util.py:321-333 —— write_if_changed 非原子写
直接 `write_bytes` 原地截断，全库无 temp + `os.replace`。磁盘满 / Ctrl-C / 并发读会毁掉已提交的 ledger / baseline / entries（子代理 RLIMIT_FSIZE=20 复现：旧文件变半截）。
修法：同目录临时文件 + `os.replace`，失败清理临时文件；保留目标文件原有权限位。

### P1-4 rules.py:116 / doctor.py:374 —— 台账值形状未校验裸栈
`ledger_of`（evidence.py:592）只验顶层（edges/nodes/features 类型），`features:{"f1":"oops"}` → `f.get("domain")` AttributeError 裸栈、进程退 1，CI 门禁误读成「新增违规」。
修法：ledger_of 校验 features 值为 dict、stats（如有）为 dict，坏了给 None（与既有「形状坏了给 None」口径一致）。

### P1-5 infra.py:332-333 —— infra glob 配置无校验
`include_globs:5` → TypeError 裸栈（主会话亲手复现）；写成字符串按字符迭代 → 静默全收/全漏（主会话复现：`"src/lib/**"` 时 items 为空）。load_config 不查 infra 键。
修法：load_config 对 infra.include_globs / exclude_globs 加 `_strs` 校验（与 ignore_globs 同口径）。

### P1-6 codegraph.py:132,466 —— int() 未防 OverflowError
5000 位行号串经 SQLite INTEGER 亲和存成 REAL inf → `int(inf)` OverflowError，穿透 `open_graph` 的 `(sqlite3.Error, ValueError, TypeError)` 守护，裸 traceback 退 1（违约 3），承诺的 IndexUnavailable 降级失效。12-14 修了 evidence/findings 同类 int() 崩溃，这两处漏网。
修法：行号转换统一走守护助手（ValueError/TypeError/OverflowError → 0/过滤）。

### P1-7 stacks.py:369-374 —— 向上归栈遇无清单中间目录即断
`while mp in owner`：a/b 无清单时，a/b/c 的证据归不到 a，与注释「也归它上层带清单的目录」矛盾；继承兜底又排除根模块 → 中间层模块静默无栈、自有文件不出模板（子代理复现：根 pom + a/pom + a/b/c/pom，a 栈为空；给 a/b 补 pom 即恢复）。
修法：循环走满祖先链，仅在 `mp in owner` 时 add。

### P1-8 ledger.py:1278 + workspace.py:73-77 —— merge 静默丢整仓
workspace 校验不查重复 repo id（tiers 重复 id 却会拦），`loaded[rid]=od` 后者盖前者：两仓同 id 时 `--merge` 只剩后一仓的主题，repos 仍报两个 ok、rc0（子代理复现）。
修法：shape_problems 拦重复 repo id（与 tiers/domain 重名同口径，读进来就报错）。

## P2（24 条，按组）

**台账/保鲜**
- `ledger.py:43` IMP_RE 只认 `import…from`：fetches 不跟 barrel `export…from` 与裸 `import"./x"`（前端系统性漏边）。
- `ledger.py:706-715` 拓宽重排队不重展已按更深层排过的后继（queued 去重 + `d>=depth` 跳过）：漏边随 import 文本先后变。
- `ledger.py:727-731` 同行多路由只留最长匹配：`fetch("/api/user/7");fetch("/api/user/7/roles")` 一行只记 roles。
- `ledger.py:395` 方法自带任一 named 注解就不看类级：类 @RabbitListener + 方法 @Cacheable 漏 subscribes。
- `stale.py:272` has_page 只排除 instructions.md：仅 index.md/log.md 时假绿灯「叙事层不用动」rc0。

**卡片/渲染**
- `render.py:101,249` 纯 CR 文件追加段用 eol_of（纯 CR 返回 "\n"）混入 LF；指针修复分支却保 CR，两条路径口径不一。
- `cards.py:371` missing_page 标题只转义 `|` 不压换行：登记表标题含换行撑破缺卡清单表格（brief.py:244 有压空白口径可复用）。
- `cards.py:803` blocked 缺 `wrong` 析取项：登记表写错时空跑/--json 退 0、--write 才退 3（干跑当 CI 闸假绿；refresh --check 能拦）。

**引擎/栈**
- `codegraph.py:595-607` git status --porcelain 对含空格/引号路径 C 转义加引号，解析不去引号 → 新增文件漏报 added，refresh --check 假绿；且 selftest 从不写 indexed_at_commit，生产全走这条零覆盖路径。修：`--porcelain -z` 按 NUL 切。
- `codegraph.py:655` `p.read_bytes()` 无上限（引擎其余读盘 4MB 封顶）：512MB 稀疏文件实测 RSS +512MB，可 OOM。修：分块流式 sha256。
- `stacks.py:200` 合法 JSON 但非 dict/缺 id 仍静默丢整份登记表（1214b 只修了 JSON 解析失败）；id 为非字符串时 --write 的 sorted 混型 TypeError 裸崩。
- `stacks.py:68-73` _norm_rules 漏验 `extends_pattern`：坏正则到 entries.py:860 才 re.compile，re.error 裸崩。
- `stacks.py:440+648` ignore_globs 手写成字符串时 user=[]，--force 重建静默丢用户裁决（保留名单不含它）。
- `skeleton.py:373` 类型名与声明同名时占位符互换：`private Foo Foo;` → `private $FIELD_NAME$ $TYPE$;`，模板语法教反。

**基础设施/体检/CLI**
- `doctor.py:119` 链接含 %00 → unquote 出 NUL → `.resolve()` ValueError 裸栈崩全体检。
- `doctor.py:103-129` 无协议前缀的 `../../outside.md` 不走 `_outside` 闸：resolve/exists 探仓库外、md_headings 读外部标题（注释承诺「越出仓库的不去探」；可当外部内容 oracle）。
- `infra.py:304-324` 生效区解析不跳围栏：代码块示例里的 `## 草稿区` 截断解析，其后补注静默丢失；`##  生效区`（两空格）也静默失效。
- `infra.py:286-288` 子串认库：pom `<exclusions>` 里/注释里的 guava 被当「已引入公共库」。
- `infra.py:410` md 称「完整列表见 infra.json」但 json 截 24 条，>24 时承诺不实。
- `cli.py:117` argparse 错误（未知 flag/缺值）退 2 + 英文 usage，与 SKILL.md:145「2=没给要处理的输入、都会一句话说明下一步」冲突。

**文档漂移**
- `pipeline.md:31` 把第 11 节说成「表」（应为第 3、10、11 节；`bootstrap.md:81` 同族）。
- `refresh.md:37-63` 体检表缺 doctor 实际输出的「治理规则」（doctor.py:372-384）「工作区」（doctor.py:200-208）两行。
- `DEVELOPERS.md:462` source 取值枚举缺 `feign`/`override`（entries.py:817,854 已实现，§4.2 有详述）。
- `DEVELOPERS.md:466` `page_file_glob / page_file_skip_glob` 空弹头（行尾即冒号，无正文）。

## 核实无问题

确定性（跨进程、跨 PYTHONHASHSEED 字节一致）、退出码主路径（resolve 无词=2、--json+--write=3 等）、render LF/CRLF 幂等与块外人工内容保留、roles preempt/coexist、pages 先删后写与空表守卫、占位符规则、--force 保留 workspace/infra 键、坏 JSON 登记表点名、codegraph 1.6.7 索引 schema/置信度/毫秒 mtime 适配、install.sh allowlist、SKILL.md 快速参考全部子命令与 flag 同 cli.py 一致、refresh --write 重生成顺序、rules 6 种规则与基线冻结语义、卡片十一节标题与模板占位符。

## 修复优先级（本轮执行顺序）

P1-3（原子写，毁数据）→ P1-1 / P1-2（常见输入即触发）→ P1-4 / P1-5 / P1-6（裸栈违约）→ P1-7 / P1-8。P2 里 D4（CI 假绿）与 stale 假绿灯建议下一轮优先。

## 修复记录（2026-12-15 当日，8 条 P1 全部修复）

| # | 文件 | 修法 |
|---|---|---|
| P1-3 | `util.py` | `write_if_changed` 改同目录临时文件 + `os.replace`；失败清理临时文件、旧文件原样；保住目标原权限位；只读文件仍抛 KwError |
| P1-1 | `routes.py` | 单/双引号到行尾未闭合当标点（与 `scan._string_end` 同规矩）；反引号模板串仍可跨行 |
| P1-2 | `stacks.py` | `cmd_stack` 改 `files, root = repo_files(root)`，与 `open_context` 同口径 |
| P1-4 | `evidence.py` | `ledger_of` 校验 features 值为 dict、stats（如有）为 dict，坏了给 None |
| P1-5 | `util.py` | `load_config` 对 `infra.include_globs / exclude_globs` 加字符串列表校验（与 ignore_globs 同口径） |
| P1-6 | `codegraph.py` | `open_graph` 守护补 OverflowError（节点行号畸形仍整库降级 IndexUnavailable，保住既有用例锁定的契约）；`call_sites` 的边行号走 `_line_no` 逐条过滤 |
| P1-7 | `stacks.py` | `detect_modules` 向上归栈走满祖先链，仅在带清单的目录（owner 里有的）add |
| P1-8 | `workspace.py` | `shape_problems` 拦重复 repo id（与 tiers / domain 重名同口径，读进来就报错） |

回归：selftest 新增 `review-fix-1215` 批 13 条用例（含两条端到端：inf 行号降级 IndexUnavailable、call_sites 过滤 inf 保留好行号）。
验证：`python3 scripts/kw.py selftest` **1211 通过 / 0 失败**（基线 1198 + 新增 13）；三条主会话复现（stack 子目录、JSX 撇号、infra glob）修后全部转绿。
波折：P1-6 第一版把 `_load` 改成宽松转 0，破坏了既有用例「start_line 非整数 → IndexUnavailable」的契约（selftest 抓出），改回严格转换 + 扩守护元组——节点行号畸形整库降级、边行号畸形逐条过滤，两层口径分开。

## P2 回修记录（2026-12-15 当日第二批，24 条全部处置）

其中 4 条（B5 类级注解遮蔽、E5 越界探测、F2 refresh 体检表缺行、F3 DEVELOPERS source 枚举）已在同日另一次 max 审查回修（commit 4be8a44，review-fix-1215b，61 条）中修复，本轮核实不重复修。其余 20 条本轮修复：

| 条 | 文件 | 修法 |
|---|---|---|
| D4 porcelain 假绿（优先） | `codegraph.py` | diff/status 改 `-z` 按 NUL 切、路径原样不去引号不 strip；R/C 记录消费后随的原路径；selftest 补 indexed_at_commit 生产路径覆盖（含空格/引号/尾随空格新增、git mv 重命名、提交后新文件） |
| B6 stale 假绿灯（优先） | `stale.py` | has_page 按 RESERVED_PAGES 排除：仅 index.md/log.md 时「还没建」，不说「不用动」；内容页缺 claims 仍退 1 |
| B2 barrel/裸 import | `ledger.py` | 新增 EXP_RE（export…from）与 BARE_IMP_RE（副作用 import），imports_of 统一走 add() |
| B3 拓宽/降深不重展 | `ledger.py` | queued 集合改 expanded 深度表：更浅再到要重展，后继深度跟着变浅（终止性：展开深度严格递减） |
| B4 同行多路由 | `ledger.py` | 按匹配位置消歧：同一处取最长，一行两处调用各归各的路由 |
| C1 纯 CR 混 LF | `render.py` | 新增 `_eol()`：纯 CR 保 CR；_replace_block 与 CLAUDE.md/.gitignore 追加分支统一走它 |
| C2 缺卡清单撑破 | `cards.py` | missing_page 标题先压空白再转义竖线 |
| C3 干跑假绿 | `cards.py` | blocked 并入 wrong（第六个析取项）：登记表写错时空跑/--json 也退 1。**契约变更**：既有夹具用例锁定的「干跑退 0」同步改为退 1（与退出码契约「1=有要修的」、doctor/refresh --check 口径一致） |
| D5 read_bytes 无上限 | `codegraph.py` | graph_staleness 改 1MB 分块流式 sha256 |
| D6 登记表静默丢 | `stacks.py` | 合法 JSON 但非对象/缺 id/非字符串 id 点名 KwError（与坏 JSON 同口径） |
| D7 extends_pattern | `stacks.py` | load_registry 里校验字符串 + re.compile，坏正则点名不留到扫描时 |
| D9 ignore_globs 字符串 | `stacks.py` | 单个字符串也认（与 tiers.match 同口径），--force 不丢用户裁决 |
| D8 同名占位符互换 | `skeleton.py` | var/func 模式下名字后紧跟标识符的首次出现按类型跳过；**Go 除外**（var a, b Foo 类型在后，1215b 用例抓出第一版误伤） |
| E4 NUL 链接 | `doctor.py` | resolve 守护补 ValueError，按「目标解析不了（…非法字符）」报 finding |
| E6 生效区解析 | `infra.py` | fence_state 跳围栏；## / ### 后空格数不限 |
| E7 exclusions/注释 | `infra.py` | pom 先剥 XML 注释与 exclusions 段、gradle 剥注释再认库 |
| E9 措辞 | `infra.py` | 方法数超 24 时说「前 24 个见 infra.json，其余读源码」 |
| E8 argparse | `cli.py` | _ArgParser.error 抛 KwError：参数有误退 3 + 中文一句话（对齐用户改写后的 SKILL.md 契约「3=输入/上游/环境问题」）；没给子命令仍退 2 |
| F1 节号 | `pipeline.md` / `bootstrap.md` | 台账起点节号改「第 3、10、11 节」 |
| F4 空弹头 | `DEVELOPERS.md` | page_file_glob / page_file_skip_glob 补正文 |

回归：selftest 新增 `review-fix-1215c` 批 22 条用例（fetches 三组手搭夹具、porcelain/stale 要 git）。
验证：`python3 scripts/kw.py selftest` **1303 通过 / 0 失败**（两次全量跑 hash seed 不同，均绿）。
波折两条：D8 第一版 lookahead 误伤 Go  trailing-type 声明（1215b 既有用例抓出），加 lang != "go" 门；C3 与既有「干跑退 0」用例冲突，按退出码契约裁给 rc1 并同步该用例。
至此第六轮 8 P1 + 24 P2 全部处置完毕。
