# knowledge-wiki 开发者维护文档

> 维护对象：本技能所在目录（SKILL.md 之父目录，安装位置可变）。使用面文档见 `SKILL.md` 与 `references/`，本文面向改代码的人。

## 1. 硬约束（改动前自查）

| 约束 | 原因 |
|---|---|
| **仅标准库，Python ≥ 3.8** | 零依赖可移植；任何机器上拿来就跑 |
| **不执行仓库代码** | 外部命令只调 `git`（读文件清单、读远端）与工具版本探测。例外仅两处：`refresh --sync` 会在目标仓库调 `codegraph sync`（无索引时 `init -y`）同步索引；`selftest` 在临时目录里 `git init` 一个夹具仓并调 `codegraph init / sync / uninit`，只碰那个临时目录 |
| **确定性** | 产物不带提交号与时间戳，全部稳定排序；同样输入两遍输出必须字节相同 |
| **CodeGraph 索引只读** | 以 `mode=ro` 打开；表结构不符抛 `IndexUnavailable`，路由类入口降级到兜底正则 |
| **默认只看不写** | 所有子命令要 `--write` 才落盘；产物只写 `knowledge/` 与接线文件 |
| **路径不越界** | 写盘前校验目标落在该落的地方：索引页只在 `knowledge/entries/` 之下、卡片只在 `knowledge/cards/` 之下、模板只在 `knowledge/template/` 之下；目标与基准都按解析后的路径比（`knowledge/` 是符号链接的仓库也写得进去） |
| **第一层是人工的** | `knowledge/template/` 第一层除 `README.md`、`manifest.json`、`NOTES.md`、`roles` 四个保留名之外全是人工维护的模板：`template --write` 在第一层只写 `README.md` 与 `manifest.json`，自动生成的模板只在 `roles/` 之下，删除、空目录清理、「不在清单里」的点名都只看 `roles/` |
| **要写回去的文件原样读** | 接线文件（`AGENTS.md`、`CLAUDE.md`、`.gitignore`、`Makefile`）、卡片、问题清单用 `util.read_exact` 读：行尾不翻译、UTF-8 严格解码。`util.read_text` 是给只读场景的，拿它的结果写回去会改坏别人的文件 |
| **补注只读生效区** | 草稿区的内容不进模板，这是"LLM 写的东西必须经人审"的落点 |
| **模块单向依赖** | `util` 不依赖任何兄弟模块；对 CodeGraph 库表的依赖只在 `codegraph`；只有 `cli` 知道全部命令 |
| **改入口识别规则要对拍** | 改了 `entries` 怎么认入口，在真实仓库上空跑 `kw.py refresh`（或 `entries`）：移除的入口每条都要说得清（「规则不再认」的是不是有意的要有人认），新旧引擎的扫描结果逐条比；真实仓库里见过的形态（父接口上的映射、契约的 default 方法、仓库外的监听接口）在自检里有固定的手写夹具 |

## 2. 代码地图

```
scripts/
├── kw.py          入口（19 行）：设 sys.path、关掉字节码缓存，转调 kw.cli.main
└── kw/            包。「←」后面是它依赖的兄弟模块
    ├── util       常量、路径 glob、仓库文件清单、稳定输出、配置与入口索引读取、错误类型      ← 无
    ├── ontology   本体（TBox）：ontology/core.json 的加载与形状校验、入口种类与角色的 concept 绑定（校验、汇总）   ← util
    ├── workspace  工作区：kw-workspace.json 的加载与校验、业务域匹配与查词、标签词表提醒、仓库清单解析              ← util
    ├── codegraph  CodeGraph 只读适配层：N、Graph、open_graph、annotated_nodes、decorates_of     ← scan、util
    ├── scan       词法（整个包只有这一套）、括号匹配与函数体定位、声明块、注解与说明文本、索引节点的行范围   ← util
    ├── routes     前端路由表：记号流、对象字面量路由表、导入串解析、pages.json             ← scan、util
    ├── stacks     登记表、栈与模块识别、配置、各生成器共用的 open_context、cmd_ontology         ← codegraph、ontology、roles、util
    ├── entries    扫描功能入口、归成入口组、与上次做差（移除的入口去哪了、页迁移）、cmd_entries、refresh 的影响预演     ← codegraph、roles、routes、scan、stacks、util
    ├── pages      入口索引页（knowledge/entries/）、OpenAPI 与 proto 索引、cmd_pages                    ← entries、scan、stacks、util
    ├── evidence   卡片证据的解析与指纹：过没过期、行号漂移；开头的标签（含词表提醒）；卡片索引的原料（card_index）；依赖台账的切片（盖戳记摘要、卡里提没提到）   ← ontology、util、workspace
    ├── brief      卡片的起点材料：入口表、上游调用点、依赖台账、要读的索引页、本仓库已有的标签、工作区词表与业务域        ← entries、evidence、ontology、pages、scan、util、workspace
    ├── cards      功能登记表（knowledge/cards.json）、状态表、卡片索引（knowledge/cards/index.md）、cmd_cards      ← brief、entries、evidence、findings、scan、stacks、util、workspace
    ├── resolve    定目标：把用户点的功能或业务域对到登记表上，cmd_resolve                                        ← cards、evidence、util、workspace
    ├── ledger     依赖台账：契约、表、主题、缓存、外部系统、前端调后端（fetches），跨仓库对齐与合并视图，ledger.md，cmd_ledger     ← brief、cards、entries、evidence、ontology、roles、routes、scan、stacks、util、workspace
    ├── rules      架构治理规则：6 种内置规则（前 5 种只读已提交 JSON，第 6 种用索引）、基线冻结（rules-baseline.json），cmd_rules   ← codegraph、entries、evidence、ontology、roles、stacks、util、workspace
    ├── findings   问题清单（knowledge/cards/问题清单.md）：盖戳时留「待补」位、报出没填的卡                  ← util
    ├── skeleton   声明登记：挑 top 3、换成占位符、补注解析                              ← roles、scan、util
    ├── roles      角色：读角色、顶层类型扫描、圈同类、选代表、统计共识与变体              ← codegraph、ontology、scan、util
    ├── template   模板组装（模块 × 角色）、README、cmd_template                  ← codegraph、roles、skeleton、stacks、util
    ├── infra      基础设施清单（knowledge/infra.json / infra.md / infra-notes.md），零索引可跑，cmd_infra  ← util
    ├── stale      OpenWiki 证据指纹比对、cmd_stale                              ← evidence、render、stacks、util
    ├── doctor     链接检查与体检、cmd_doctor                                     ← cards、codegraph、evidence、infra、render、rules、stacks、stale、util、workspace
    ├── render     接线文件、cmd_render                                           ← stacks、util
    ├── fixtures   自检用的样例与夹具仓文件（纯数据，没有逻辑）                     ← 无
    ├── selftest   自检、cmd_selftest                                             ← 除 render 外的全部（`cli` 延迟引入它，它又引 `cli.main`）
    └── cli        argparse 与分发                                                 ← 各命令模块
```

- 命令行入口始终是 `scripts/kw.py`，文档与 Makefile 目标里的路径都指它；不要直接引包里的模块来跑。
- `cli` 对 `selftest` 是延迟引入（自检要调用 `main` 本身），除此之外没有互相依赖的模块。
- 被别的模块用到的名字不带下划线；带下划线的只在模块内用。

### 2.1 子命令的执行顺序与交接物

十五个子命令不是流水线里先后执行的脚本（`refresh` 是唯一的例外，见下一段）：每次 `kw.py → cli.main → 某一个 cmd_*`，跑完进程就退出。子命令之间没有函数调用，全靠盘上的文件交接——上游的产物就是下游的输入。顺序由 SKILL.md 规定，代码里靠「缺上游就退出 3」钉死：没有 `wiki.json`，entries / pages / cards / ledger / template / render 都进不去；没有 `entries.json` 或索引，pages / cards / template 进不去；`ledger` 没有索引时退出 3（要调用边）。阶段号对应 SKILL.md「引导流程」的表；`==>` 是落盘的交接物，`读：` 只列这一步特有的输入（索引与源码各步都读）。

**`refresh` 是唯一按顺序起别的子命令的。** 保鲜的确定性部分收成一条命令：空跑先用 `entries.index_entries`（扫一遍、与上次比、算页迁移与移除的解释）、`cards.registry_impact` 和 `ledger.build` + `ledger.delta` 把这一轮对登记表、卡片与依赖台账的影响算给人看——登记表会写错几处（括号里是按盘上那份索引算的「现在」）、多少条入口没归功能、哪几张卡的入口索引页链接会断（其中几张 `--write` 能自动改指）、哪几张已有卡的功能换了落盘位置；台账会新增、移除多少条边，多少个功能的依赖切片变了（写过卡的功能要回头核第 10、11 节；有索引、有登记表时才算，缺一样这一步跳过）；`--write` 才依次起 `kw.py` 子进程（`entries → pages → template → [infra] → render → ledger → cards`，`infra` 在 `knowledge/infra.json` 存在时顺带重跑，`ledger` 有索引与登记表时才出——排在 `cards` 前面，卡片的状态表与盖戳看的才是这一轮的台账；每个仍是独立进程、靠盘上的文件交接，`PYTHONIOENCODING=utf-8` 保证输出解得开），每步只留汇总行，那一步非零就把它整段印出来。会让登记表多出「认不出 / 有歧义」的写法时 `--write` 停下、一个文件不写（退出码 1）：先照预演改 `cards.json`、空跑核对，确认要带着错误重生成才加 `--force`——体检那句「重跑 entries --write」以前等于把人直接带进体检变红。没有登记表时 `refresh` 不替人建（默认提议只适合入口组个位数的小仓库），也不跑 `cards`。（`cli.py`）

```
 0  doctor --preflight     只查工具与仓库根
 |
 1  stack --write         ==> knowledge/wiki.json
 |                         读：仓库文件、技能自带的 stacks/*.json、已有的 wiki.json（不开索引）
 |                         人改：tiers / roles / ignore_globs / extra_entries
 2  codegraph init -y .   ==> .codegraph/codegraph.db   外部工具建的索引，不入库，kw 只读
 |  entries --write       ==> knowledge/entries/entries.json
 |                         读：wiki.json；与上次的 entries.json 做差；没索引时退到兜底正则
 3  pages --write         ==> knowledge/entries/**/*.md
 |                         读：entries.json、OpenAPI / proto 文件
 4  cards --write         ==> knowledge/cards.json、knowledge/cards/缺卡清单.md、knowledge/cards/index.md
 |                         读：entries.json；只在还没有登记表时走这一步（落默认提议）
 5  template --write      ==> knowledge/template/roles/**.tmpl、README.md、manifest.json、NOTES.md
 |                         读：wiki.json、entries.json（按入口种类认角色）、NOTES.md 生效区
 5b infra --write         ==> knowledge/infra.json、knowledge/infra.md、knowledge/infra-notes.md（可选，零索引可跑）
 |                         读：仓库工具类源码、pom.xml/package.json、wiki.json（可选）、infra-notes.md 生效区
 6  render --write        ==> AGENTS.md 路由块、CLAUDE.md 指针、.gitignore、
 |                         openwiki/INSTRUCTIONS.md、.openwikiignore、knowledge/README.md
 |                         读：wiki.json、entries.json、技能的 templates/*.md（不需要索引）
 6b ledger --write        ==> knowledge/ledger.json、knowledge/ledger.md（依赖台账，见 4.10；refresh 里排在 cards 前面）
 |                         读：索引的调用边、entries.json、cards.json；没有索引或没有登记表时不出这一步
 7  openwiki skill (LLM)  ==> openwiki/**/*.md、openwiki/.claims/*.json
 |                         读：上一步写的 INSTRUCTIONS.md 与 .openwikiignore
 8  git add 明确路径后提交
 9  doctor / stale / cards 空跑：演练「以后怎么保鲜」
```

保鲜（`--refresh`）是阶段 2–6 的 `--write` 再跑一遍，收成了一条命令 `refresh`（空跑先出影响预演，`--write` 依次 `entries → pages → template → [infra] → render → ledger → cards`，`infra` 在 `knowledge/infra.json` 存在时顺带重跑，`ledger` 有索引与登记表时才出，每步一个子进程；前后照旧 `doctor`、`stale`、`doctor`）。原来的逐条写法：`doctor → entries → pages → cards → template → render → stale`（有过期页才唤起 openwiki）`→ doctor`。内容没变的文件不重写。

### 2.2 写卡：按需，LLM 在环里

```
 resolve <词> --> [功能没登记：手改 cards.json] --> cards --brief <id> --> agent 照 templates/card.md 写卡
 --> cards 空跑（状态应是「待盖戳」）--> cards --write 盖戳 --> agent 填 问题清单.md --> cards（不再报「待填」）--> doctor

   resolve         读 cards.json + entries.json + evidence.json + wiki.json（档的 id） ->  对到哪个功能、卡现在什么状态
                   （不开索引、不列仓库文件）
   cards --brief   读 entries.json + 索引 + 源码 + 盘上的卡片（已有的标签）                  ->  输出 brief，零 token
   agent           读 brief 指向的入口索引页，探索代码                                ->  写 knowledge/cards/…/<id>.md（开头带 tags）
   cards --write   读 卡片 + evidence.json + 问题清单.md                              ->  写 evidence.json、改卡片里漂移的行号、
                                                                                          问题清单留「待补」行、重写缺卡清单.md 与卡片索引 index.md

 卡的状态：缺卡 →（写卡）→ 待盖戳 →（--write）→ 新鲜 →（被引用的行段内容变了）→ 过期 →（重写）→ 待盖戳 …
           只是行号漂移：--write 自动改回；盖戳后又动了卡片：退回待盖戳；开头 / 各节 / 标签 / 证据链接不对：开头不对
           加节之前盖过戳、没再动过的老骨架卡：仍新鲜，说明里提醒（不拦）
           加 tags 之前盖的戳：同样新鲜、提醒「缺标签」；只改开头的 tags 行不算动过卡片（标签不进指纹）
```

### 2.3 一次调用里模块怎么被调到

```
stack     repo_files → stacks.load_registry(技能的 stacks/*.json) → detect_stacks → detect_modules → roles.assign_roles(只数命中) → 写
entries   open_context → entries.index_entries（scan_entries(codegraph.Graph、routes.route_table、scan.*) → apply_register_prefixes → read_index
          → moved_pages / chain_moves / explain_gone → diff_entries）→ 写
pages     open_context → openapi_index / proto_rpc_index → pages.build_page(graph.closure…) → 逐页写、删过期页
cards     open_context → cards.load_registry(cards.json) → 没有登记表：propose（默认提议 / --by 草案）
          有：check_registry → [--brief: brief.brief，读 evidence.card_index 列已有的标签] 或 evidence.inspect × N（带 cards.page_moves）→ index_stale → registry_impact（refresh 的影响预演）
          → --write：evidence.relink_pages（指向已挪走索引页的链接改指）→ evidence.apply_drift → findings.open_section → write_missing → write_index
template  open_context → roles.assign_roles(入口种类取自 entries.json) → pick_representative
          → skeleton.file_decls / role_decls（top 3 + 占位符）→ roles.role_facts → 写
render    repo_files + load_config → plan_render（拿技能的 templates/*.md 填空）→ 写
resolve   cards.load_registry → entry_groups → check_registry → evidence.load_evidence → report
stale     openwiki_stale（比对 .claims 指纹）→ changed_since（git diff）
doctor    工具 → 配置 → 索引 → 入口索引 → cards.cards_summary + cards.index_stale → openwiki_stale → plan_render（只比对）→ check_links
```

`open_context` 是 entries / pages / cards / template 共用的开场：`repo_files（git ls-files）→ load_config（wiki.json）→ stacks.load_registry（按 wiki.json 的 stacks 过滤）→ codegraph.open_graph`（只读打开索引，打不开给 `None`）。

按依赖分层、无环，改代码从下往上读：`util` ← `ontology / codegraph / scan / routes / evidence / findings / infra` ← `roles` ← `stacks / skeleton` ← `entries / template / render` ← `pages / stale` ← `brief` ← `cards` ← `ledger` ← `resolve / doctor` ← `cli` ← `selftest`。

## 3. 改代码的规矩

- **改哪个模块，就跑一遍自检**：`python3 scripts/kw.py selftest`，约 10 秒。哪一组半路崩了，只会丢它后面的用例，汇总行照出。
- **新增子命令**：在职责所属的模块里写 `cmd_<名字>`，到 `cli.py` 注册；在 `selftest.py` 里补一条用例。
- **改生成逻辑**：先确认它不破坏确定性——同一份输入连跑两遍，`git diff` 必须为空。
- **改 `codegraph.py`**：CodeGraph 升级后表结构若变了，自检会先红；只改这一处的 `REQUIRED_COLUMNS` 与查询，不要在别处迁就。`Graph(conn)` 的加载也在 `sqlite3.Error → IndexUnavailable` 的守护之内：`codegraph sync` 正写库时读方会撞上 database is locked，逃出去就是裸堆栈，兜底正则接不上。
- **改词法规则只改 `scan.lex` 一处**：括号匹配（`code_chars`）、声明头的记号（`skeleton.tokenize`）、声明块回扫（`scan._window`）都建在它上面。语言相关的规则（正则字面量、生命周期、原始串、`#` 注释）只在对应语言生效，调用方传 `lang`（`lang_of` 的取值）；Python 的 `#` 是注释、`//` 是整除，按 `lang` 自己判，没有 `hash_comment` 这个开关。块注释不改变正则判定——注释前后的记号说了算（`return /* c */ /}/.test(x)` 是正则，`foo /* c */ / 2` 是除号）；别在遇到注释时把上一个记号清掉，那会把前一种弄错。加一条规则就配一条用例（`_t_scan`），再拿真实源码量一遍「括号流不配平的文件数」：合法源码的括号流一定配平，词法器把串或注释读错了，那个文件的括号流就不配平（`~/.cargo` 的 2,716 个 Rust 文件：分叉时 97 个不配平，现在 0 个）。
- **glob 写错了报一句话**：`glob_regex` 把 `[...]` 里的内容原样拼进正则，`[z-a]`、`[9-0]` 这类倒序的范围编译不过——包成 `KwError` 点名是哪条 glob（cli 只接 `KwError`，裸 `re.error` 是栈回溯）。角色里 `extends` / `suffix` 的正则在读角色时也这么拦。
- **读要写回去的文件**（接线文件、卡片、问题清单）：用 `util.read_exact`，不要用 `util.read_text`。问题清单连只读的路径（`pending_findings`）也用 `read_exact`：宽容解码会把「（待补）」变成替换符，没填的行就被当成已填。人写的只读输入（`NOTES.md`）同理：不是 UTF-8 就给一句话。
- **`wiki.json` 里手改的字段解析不了要抛 `KwError`**：`call_depth` 走 `util.call_depth`，别在各处直接 `int(…)`——裸 `ValueError` 会让 pages / brief 一起堆栈退出。
- **往 stdout 打印给用户看的中文不用各自包编码错误**：`cli.main` 入口把 `sys.stdout` 设成 `errors="replace"`——非 UTF-8 的输出流（Windows 中文系统的 GBK 管道、重定向）碰到编不了的字符换成 `?`，不 `UnicodeEncodeError` 裸栈；stderr 本来就是 `backslashreplace`。

## 4. 几个不直观的设计
每条都是一个为什么，按主要归属的模块分组；跨模块的条目按主责归组，条目里照旧点名涉及的文件。


### 4.1 词法与声明登记（`scan` / `skeleton`）


**词法只有一套，按语言走。** 整个包只有 `scan.lex` 一个词法器，括号匹配（`code_chars`）与声明头的记号（`skeleton.tokenize`）都建在它上面——以前两处各写一套，已经分叉（Python 的 `'''`、Rust 的原始串只有后者认，JS 的正则字面量只有前者认）。调用方都传 `lang`（`lang_of` 的取值），规则按语言生效：ts / vue 连正则字面量一起跳过（`/}/`、`/\//`；`(,=:[!&|?{;` 或 `return` 这类关键字后面的 `/` 开的是正则，看的是上一个非空白记号——空白与换行都截断标识符，所以 `foo` 不带分号换行后接 `return /}/`，关键字仍是 `return`；`=>` 后面的也算；属性名叫关键字的（`obj.return / 2`）不算；同一行里闭合才算；从文件中间读起的（回扫的窗口、单独一行、节点行）前面是什么记号不明，开头的 `/` 按除号算，整份文本从头读的才算正则；表 `RE_AFTER` / `RE_WORDS` 与 `routes.tokens()` 共用），模板串的 `${…}` 里嵌模板串不闭合外层；Rust 的 `'a` 是生命周期、`r"…"` 与 `r#"…"#` 是原始串、普通字符串可以直接跨行、块注释可以嵌套；别的语言里单引号包起来的是字符串（TS 的 `'/ping'`、Python 的 `'('`），不传 `lang` 也一样；三引号串 Python 的两种都认，别的语言只认三个双引号（Java 文本块、Kotlin 原始串），里面转义的引号不闭合；反引号串只在 ts / vue / go 里跨行（JS 的模板串、Go 的原始串——Go 里反斜杠不是转义），其余情况到行尾就复位，别的语言里同一行上成对的当串（Kotlin 用反引号包起来的标识符）。Python 的 `#` 是行注释、`//` 不是（整除）：`def f(n: int = 10 // 3)` 的收尾冒号在 `//` 后面，当注释截掉的话这个函数静默不登记。第 1 行开头的 BOM 当空白：它不是空白字符，不去掉的话排在 `@` 前面，注解行被认成普通代码。函数体落在字符串或注释里的括号上，声明头就会取错位置——函数体进了模板。`code_chars` 是惰性的（8 行一段）：消费方停在哪儿，词法就算到哪儿。（`scan.py`）

**声明块怎么往上收。** `decl_top` 给模板层声明块的顶行，`annot_block` 给注解原文（`annot_text` / `annotation_doc` / `tag_of`、Feign 的映射注解都从它取），两个共用一套规则。以 `@` 开头的注解行（Rust 是 `#[`）直接跳过；别的行只有「收尾行 / 续行」才算——往上数到括号配平、并且落在注解行上（`@Parameters({` … `})`、参数折成两行的 `@Operation`）；数到的不是注解（Vue 的 `defineProps({` … `})`）就是上一个语句，走过的行都不算；上一个成员是边界，注解与声明写在同一行的（`@Deprecated public void a() {`）也是边界，但节点自己那一行上的注解要取；注解括号里的注释行是注解的一部分（`@KafkaListener(` 的参数里夹着说明注释）；没有收尾符的上一个成员（Kotlin 接口方法、Python 单行函数）也是边界。括号只数字符串、注释之外的（注解参数里的网址 `//`、`"[…]"` 不算），所以回扫要对真正要看的行过一遍词法——注解连写多少行都收全（往下找声明行、往上收注解都不设上限，跳过文本块也不占额度——从前各只看 61 行，连写更长的丢一头：往下的丢紧挨声明的那几条，往上的丢最上面的）；注解参数里的文本块（三个双引号串）正文再长（几百行以内）也整块收全：中间的行、收尾的行原文照收，声明行不会被吞进去，收尾的三个双引号前面还带着正文的收尾行（`获得用户信息 """)`，单独看像个没闭合的串）也并进上面的注解一起认；找 `@Name(` 只在代码里找，注解说明的字符串里提到的 `@GetMapping("/old")` 不算注解；空行、注释行、没有括号的普通代码看一眼就定，文本相同的行只算一次。别改成整份文件做词法：yudao 上 `template` 会慢一倍。（`scan.py`）

**函数体 = 范围内最后闭合的一对花括号。** 函数体总是节点范围里最后闭合的，所以不用管签名长什么样。闭括号不在节点末行、也没有 `=>` 的，当作无函数体的声明；Go 的接口方法既没有函数体也没有分号（`type Store interface { Get(…) (T, error) }`），同样算声明，原样登记。有花括号却定位不到函数体的宁可不登记：模板里只会有声明头，函数体一个字符都不进来。函数体从哪里开始由 `scan.body_start` 定：`("block", …)` 是最后闭合的那对花括号，`("arrow", 行, 列)` 是表达式体箭头函数顶层的 `=>`，`("colon", 行, 列)` 是 Python 形参表收尾的冒号（同一行后面可能就是函数体）。（`scan.py`、`skeleton.py`）

**注解处理器生成的成员没有源码。** Lombok 的 `@Data` 让索引给 `equals`、`hashCode`、getter、setter 建了节点，可每个节点只占一行，那一行是字段或类的声明，连参数表都没有。它们不是声明：不登记，只单列成 `generated` 计数。这个判定只对函数节点做——单行的字段长得一样，字段却要登记；也只对 Java / Kotlin 做——别的语言没有注解处理器，单行又没有括号的函数节点（`const f = x => x * 2`、Vuex 的 getter）是真声明，登记、进共识（芋道前端的 31 个函数节点曾被它丢掉）。同理，节点的行范围伸到文件外面是索引过期，单列成 `stale` 并提示 `codegraph sync`，不崩。（`skeleton.py`）

**只打印声明头。** 角色模板里每条声明只取声明头：注解行 + 签名，到函数体的 `{` 为止（Python 到参数表收尾的冒号），后面是 `$END$`。「不含业务代码」是结构保证，不靠扫描函数体：整份骨架时代的回调体、`<template>` / `<style>`、`<script setup>` 顶层语句、表达式体回调那几套去体逻辑都删了。有花括号却定位不到函数体（`_brace_body_edit` 给 None、又没有 `=>`）的宁可不登记；声明头没取完整（括号没配平，结果不以 `{` 结尾）的同样不登记。（`skeleton.py`）

**占位符怎么换。** `placeholderize` 按记号流走一遍：声明的名字换成 `$NAME$`（与文件同名）/ `$TYPE_NAME$` / `$FIELD_NAME$` / `$METHOD_NAME$`，找不到名字就不登记；字符串、数字换 `$VALUE$`；限定名（`a.b`、`a::b`，`tokenize` 先并成一个记号）整段换 `$TYPE$`；别的大写开头的标识符换 `$TYPE$`。保留：小写开头的（关键字、修饰词）、一两个字母的泛型参数（`T`、`K`、`E`）、按语言给的内置类型（`BUILTIN`）、注解 / 装饰器的名字（`@` 之后到 `(` 或换行为止）、Rust `#[…]` 里的名字；注解的参数里只留「`名 =`」的成员名与 true / false，其余换 `$VALUE$`（`RequestMethod.GET` 这种限定名整段只记一个）。参数表整段换 `$PARAMS$`，只收一次——Go 的多值返回 `(int, error)` 也是名字后的一组括号。名字之后紧跟标识符的 `<` 开的是泛型（`angle`）：`<T = string>` 里的 `=` 不是类型的右值、里面的逗号不是分隔——不数的话接口整条丢、类型别名残缺；record 与 Kotlin 主构造的括号是不是参数表，看名字到 `(` 之间有没有 `=` `:` `,` `;` 这类结构记号（`struct`）：`record Box<T>(…)`、`class Service @Inject constructor(…)` 是，`class Foo(val a: Int) : Base(a)` 里父类的不是。两个坑：数括号时 `{` 既在 `([{` 里又是「类型体到此为止」的终止符，先判终止符再数深度；参数表跳过之后要把深度减回去，否则后面的 `=`（Kotlin 表达式体）与 `{` 都认不出来。（`skeleton.py`）

**内置类型表按语言分开。** 同一个名字在这种语言里是内置、在那种语言里就是仓库自己的类型：Go 的大写 `Error` 是 `domain.Error`（内置的是小写的 `error`），Java 的 `Result` 多半是自己的枚举，Rust 的 `Result` 才是内置。只有一张合用的表时，Go 模板里会留下 `func … *Error`。（`skeleton.BUILTIN`）

**箭头函数的参数表是 `=>` 前那一组括号。** `export const x = useCallback(async (a) => {`：名字后的第一组括号是 `useCallback(`，按「名字后第一组」收会把后面整段吞掉。所以声明头以 `) => {` 结尾时，参数表取 `=>` 前紧挨着的那一组；别的函数才取名字后第一组。变量里函数类型的参数表（`onChange: (value: string) => void`）同理，按「右括号后面紧跟 `=>`」认。（`skeleton.py`）

**一行里有好几段声明时只取自己那一段。** 单行的类型体 `interface X { a: string }`、同一行上的几个字段 `private int x, y;`、单行类里的方法、主构造里的属性 `class Foo(val a: Int) : Base(a)`、单行枚举体：不截的话，成员登记到行尾，把后面的兄弟成员（真实名字）与 `}` 带进模板；函数成员则因为声明头不以 `{` 结尾整条静默丢掉，带单行成员的容器类型还会被当成「嵌在函数里」。`_own_span` 在这一行上取名字最外层的那处出现（Go 的接收者、构造参数里的类型名都不是声明处），往前找分界——`{ ( [` 之后直接包着名字的那一层、同层的 `;` 与 `,`、闭合回这一层的 `}`（前一个兄弟成员的体收尾），泛型 `<…>` 里的逗号不算——往后找收尾：`;` 与自己函数体的 `}`（从 own+1 闭合回 own 的那个）是自己的，算进来；闭合在自身深度的 `, ) ] }` 是别人的，不算——不然单行类体 `class Ok { void a() {…} void b() {…} }` 里 a 的段会伸到容器的收尾，把 b 的真实源码带进模板。截出来的那一段当一份独立声明照常走（递归一次）：声明上方的注解 / 属性行一起带进截出的段（不然同一行几个字段时上方的 `@Config` 静默丢掉）；TS 最后一个成员没写 `;` 的补上。「嵌在函数里」对起点更早的函数按行号判；与函数同行开始的按列判（`_same_line_nested`：名字在这一行的首次出现落在函数体花括号里才算）——单行函数体里的局部变量不登记，单行类体里的成员、record 组件（名字先出现在参数表里）照常登记。shortcut：比较运算符两侧不留空格（`a<b`）会被当成泛型。（`skeleton.py`）

### 4.2 入口扫描与认栈（`entries` / `routes` / `stacks`）


**入口扫描先索引、后正则补。** 索引会漏个别路由（某些 Python 装饰器写法），所以同文件 ±3 行内没有索引结果的，用兜底正则补一条，来源标 `regex`。（`entries.py`）

**兜底正则与索引结果按路径去重。** 同文件 ±3 行内有索引结果算重复，但触发词（路径）对得上才算：索引漏了相邻的一条路由时，正则补的那条不能被吞掉；触发词不取路径的（Java 注解行）按位置算。（`entries.py`）

**接收者不限的兜底正则只扫导入了框架的文件。** Express、Hono、Koa 的接口写成 `谁.get("/x")`，接收者什么名字都有，正则只能不限接收者；可不限的话会撞上前端的接口封装（`api.get("/users")`）。所以这几个栈的入口带 `require_import`：没有导入对应框架的文件不扫。索引只给 `app.`、`router.` 这类接收者建路由节点，别的靠这条正则。（`entries.py`）

**入口 id 重了就编号。** 同一条触发在同一文件里出现不止一次（同路径的两条路由、重载的方法），第二条起加 `#2`，按排好的顺序编（行号小的在前），不看索引里的插入顺序——索引重建后裸 id 与 `#2` 不对调。编号跨组统一：入口 id 里没有栈与组，两个栈认下同一条入口时 id 也会重，`diff_entries` 与登记表的 `covered` 都是按 id 折叠的，重了就静默吞掉一条。id 里不放行号：放了行号，行一漂移就成了「新增 + 移除」，`diff_entries` 的 moved 没法算。（`entries.py`）

**入口归模块认出的栈。** 索引的 `route` 节点只带语言，而前端路由与 BFF 路由都是 TS。`wiki.json` 里模块的 `stacks`（`stack --write` 写的）认出了哪些栈，入口就只记到它们名下；带清单文件却一个栈都没认出的模块不归任何栈，被挡下的候选入口随「疑似漏识别」点名（`why: unowned`），不悄悄消失；没有清单文件的目录不限。同一个包里混着两个同语言的栈时再看内容：文件导入的是哪个框架（登记表的 `imports`）、谁的路由表或兜底正则对得上那一行——但只有当能解释它的栈正是这个模块认出的栈时才据此排除。登记表加了新栈，要 `stack --write --force` 重生成模块。（`entries.py`）

**模块认栈看三样：清单、代码里的导入、上层。** 只看清单会漏掉两类模块：依赖从上层继承的（芋道的 `*-server` 模块，pom 里只有内部 starter），和根本没写依赖的子包。所以登记表带 `code_detect` 的栈再扫代码文件开头 8 KB（`from 'hono'`、`@RestController`），带 `code_exts` 的按扩展名算（有 `.vue` 文件的模块就是 Vue 的）；自己一个栈都没认出、上层有认出了栈的模块的包，跟着最近一层认出了栈的上层模块走。这一步不看清单声明了什么依赖：按「声明了依赖就不继承」分，只依赖内部包的 Maven API 子模块（芋道的 `*-api`）又会被报成「未识别的模块」；代价是用了登记表不认的框架的子模块也跟着上层，所以这些模块带 `inherited` 记号，报告在模块表下面点名。证据不截断——清单文件在大仓库里有几百个，以前只看前 60 个，排在后面的模块认不出来（给模块认栈用全量，给人看的截到 60 处；总数记在 `count` 里照实报——先截断再数的话，773 个 pom 的仓库也说「等 60 处」）。（`stacks.py`）

**认栈的规则每条都看。** `detect` 的证据同时用来给模块认栈；第一条规则在别的模块命中了就停，后一条规则命中的模块（Nuxt 与 Vue 混着的仓库）会被当成未识别。（`stacks.py`）

**未识别的模块按形态分。** 只有 TS/JS 的多半是内部库、构建或 lint 配置，没有入口可扫，确认一句就好；带页面文件或别的语言的才要读代码。（`stacks.py`）

**栈自带的忽略约定。** 登记表的 `ignore_globs`（uni-app 的 `**/uni_modules/**`）由 `stack` 并入忽略项，这些目录不再算模块。`build/` 不在默认忽略项里：只有带 Gradle 构建文件的模块下的 `build/` 才是产物目录，由 `stack` 按模块加进去——前端的 `build/` 是构建脚本，`src/views/**/build/` 是页面。（`stacks.py`）

**索引器默认不进叫 `build`、`vendor`、`out` 的目录。** 这是 CodeGraph 的内置忽略：`vendor`、`out` 任何语言、任何层级都跳过，`build` 在 1.6.7 起对 `src/` 之下自动放行（旧版只对 JVM 的 `src/*/java/**/build/` 放行）、其余位置仍跳过；跳过目录里的源码没有符号也没有调用边。`entries` 把代码全集里落在这些目录里且没进索引的源文件点出来，并给出该加进仓库根 `.gitignore` 的取反行（`src/` 之下如 `!**/src/views/out/`；跳过目录下面还有 `src/` 子目录时输出逐层收窄序列 `!app/build/` + `app/build/*` + `!app/build/src/`，只放行源码子目录而不放行构建产物）——取反是唯一的放行办法，加完跑 `codegraph sync`。（`entries.py`）

**页面路由的栈不认领 `.ts` / `.js` 里的路由节点**，除非自己的路由表或兜底正则对得上那一行，或文件是登记表 `route_file_glob` 列的文件路由（Next 的 `app/**/route.*`）。索引把 `app.all("…")` 这类也当成路由节点，不设这道闸，Vue 的栈会把同一个包里别的框架的接口记成页面。（`entries.py`）

**页面路由按页面文件登记。** 登记表带 `"handler_path": true` 的入口种类（`ts-react`、`ts-vue` 的 `page_route`）是页面路由：处理函数一栏写页面文件的路径，调用链从页面文件的根节点出发（`.vue` 的组件节点是整个文件，不在 `FUNC_KINDS` 里；别的文件取名字等于导入标识符或文件名的顶层函数，再没有取最靠前的）。页面组件名常与文件名相同（`index`），接口处理器都叫 `GET`、`POST`，拿名字登记功能会重名，所以用路径。找页面文件依次看：路由对象里的组件 → 索引给的边（React Router 是 `references`，Vue Router 是 route→组件 的 `calls`）→ 登记表带 `"file_route": true` 时路由节点自己所在的文件（Nuxt、Next 的文件路由）。别的栈不走这条路，Fastify 的具名处理函数照旧按函数名登记。索引里没有这个页面文件的根节点时（解析失败，或默认导出是匿名箭头函数），入口带一份按导入串找到的直接依赖（`imports`），索引页没有调用链就列它。（`entries.py`、`pages.py`）

**路由表自己也读一遍。** 索引对 Vue Router 的对象字面量路由表漏得多（Vue 2 的 `.js` 只认出零头），漏掉的多半也没解析出懒加载的组件。登记表带 `"table": true` 时，`routes.py` 按记号流把 `table_glob`（不写就用兜底正则的 `file_glob`）范围内的文件再读一遍：数组里的对象（前一个记号是 `[` 或 `,`）带 `path` 键的算路由，子路由拼上父路径（`children`、umi 的 `routes` 都一样）；注释里的、模板串动态拼的、`redirect` 的目标对象里的都不算，同一行写几条也各自算。索引没有的补上（来源标 `table`）；组件按路由对象里的 `import('…')`、`require(['…'])`、顶部的字符串（umi 的 `component: './user/login'`，按登记表的 `component_base` 从那个目录算）或导入进来的标识符找到文件，认 tsconfig / jsconfig 的 `paths`，没配置时 `@/` 指所在包的 `src/`。`meta.title` 或路由名写进 `title`，索引页的入口清单多一列「标题」。只有带 `component` 的才算入口：纯跳转的、只用来分组的不算。（`routes.py`、`entries.py`）

**没挂路由的页面组件也登记。** 后端菜单动态下发路由的后台（芋道）、按目录约定路由的 uni-app，路由表里看不到大多数页面。登记表的 `page_file_glob` 列出页面文件的约定（`**/src/views/**/index.vue`、`**/pages-*/**/*.vue` …），`page_file_skip_glob` 排除其中的子组件目录；没被任何路由引用的按文件登记成 `page_file` 入口，调用链同样从页面文件出发。两个栈都认的（Vue 与 uni-app）归 `page_file_glob` 更少的那个。（`entries.py`）

**疑似漏识别对页面路由多一道筛。** `router/index.ts` 多半只是 `createRouter`：页面路由的栈要求文件里出现路由的写法才报。（`entries.py`）

**容器函数。** 路由所在的外层函数（Fastify 路由插件、Go 的 `New()`）自己不是处理函数：回调没有被索引，入口索引页把它标成「容器函数」，调用链按文件级算。判定（`entries.resolve_route_handler`）：路由行晚于外层函数的函数体起始行（`scan.body_start`：花括号、`=>`；Python 是形参表收尾的冒号——装饰器参数里的花括号、上一行注释里的花括号不算）。路由没有列号，与函数体同一行的分不出先后，不算。（`entries.py`、`pages.py`）

**靠实现接口进来的回调按覆写认。** 监听器、任务类、Coap 资源的方法上没有注解、名字与父类相同：`source: "override"` 的入口种类限定 `file_glob`（`*Listener.java`、`*Job.java`…），沿祖先链（常隔着中间那个抽象基类）找祖先的**抽象**成员（抽象方法、接口里没给实现的方法），子类里覆写了它们的方法才算入口；挂着路由注解的方法不算（那是 http_route）。只认抽象成员是 0.3.4 收的口：从前「与祖先成员同名」就算，芋道 IoT 的轮询调度器继承一个抽象基类、基类里只有 `pollPoint` 是抽象的，覆写基类具体方法的三个模板步骤全成了「事件监听器」。抽象与否索引给不出（签名不带修饰词），`_abstract_member` 读声明原文——从节点起点（第一个注解所在行）到方法体的 `{` 或收尾的 `;`；读不了原文按「是」算，宁可多认。`Graph.members` 同时只返回类自己的成员：嵌套类的成员按行范围落在外层类里，从前被当成外层类的成员，嵌套类里同名的 getter 也跟着成了入口。（`entries.py`、`codegraph.py`、`stacks/java-spring.json`）

**Feign 契约不是服务端路由。** 带 `@FeignClient` 的接口（`-api` 模块里的 `XxxApi`）方法上的映射注解不是服务端路由：`source: "feign"` 把入口记在实现类（`@RestController` 的那个）的同名方法上，触发词用接口注解里的路径——常量一层层解（同一文件的 `PREFIX = ApiConstants.PREFIX + "/dept"` → `/rpc-api/system/dept/get`，`*Constants.java` 里的 `A.B` 按这个文件的 import 认是哪一份同名常量类）。FallbackFactory 这些也 implements 契约，但它们不是服务端，认 `@RestController`/`@Controller`。映射也常写在契约的父接口上（芋道的 `XxxApi extends XxxCommonApi`，后者在公共包里）：实现类的同名方法从祖先拿触发词，祖先一路往上找（防成环）、近的声明优先。契约里带映射、实现类又没覆写的 default 方法由契约自己应答（Spring MVC 找处理方法时连接口方法一起找；没起服务实测）：入口挂在声明它的接口节点上——页面是那个接口的，不在实现类上；每个契约只记一次（按成员节点去重，两个服务端实现类也只出一条），实现类覆写了的就只落实现类。不带斜杠的字面量（`@GetMapping("select")`）补成 `/select`。原来只认直接父接口的成员：芋道 `PermissionApiImpl` / `DictDataApiImpl` / `OperateLogApiImpl` 从 `*CommonApi` 继承的 5 个端点、`AdminUserApi` 的两个 default 方法（`select`、`select-list`）都不在索引里。方法上的注解靠 `scan.annot_block` 回收：只有注解的行即使以 `{` 结尾（`@Parameters({ … })` 这类数组式注解，芋道契约接口里常见）也不是边界——当成边界的话，上面的映射注解被挡在外面，触发词解不出来，实现类上少 39 个入口；注解和声明同一行的成员是边界（不然它的映射会算到下一个方法头上）。（`entries.py`、`scan.py`）

**仓库外的祖先也认。** `source: "override"` 的祖先链来自索引的 `extends` 边，边的目标不在索引里就被丢了：`implements ExecutionListener`（Flowable 的监听接口，类在依赖里）的类连边都没有。所以带 `external_members` 的规则把全部类节点过一遍，`_outer_listeners` 看声明原文（`roles.type_decls` 的 `supers`）里 extends / implements 了哪些仓库外的祖先、成员由登记表点名（`stacks/java-spring.json` 的 Flowable 三种），覆写了这些回调的出 `event_listener`——以前这类文件只能靠 `wiki.json` 的 `extra_entries` 手工登记整文件。点名的成员都是回调，不区分抽象与具体（`AbstractFlowableEngineEventListener` 的钩子是空实现）；没点名的成员（辅助方法）不算。形状在 `stacks._norm_members` 里核：成员写成单个字符串也认。（`entries.py`、`stacks.py`）

**移除的入口每条要有解释。** `entries.index_entries`（`cmd_entries` 与 `refresh` 共用）除了差值还算 `explain_gone`：上次有、这一轮没有的入口分三类——还在（处理函数或路由没变，换了文件、类、页）、源码里还在只是规则不再认它（索引里这个处理函数还在，或老位置上下还有映射注解）、源码里没了。空跑与 `--write` 都印前 25 条，`--json` 的 `gone` 是全量。改入口识别规则的验收见硬约束表。（`entries.py`）

**接口说明认注解。** 芋道这类仓库不在源码里写 Javadoc，说明全在 `@Operation(summary = "…")` / `@ApiOperation(value = "…")` 上：`node_doc` 在注释与 docstring 都没有时取注解里的那段；`@Tag(name = "…")` 写成索引页页头的「接口分组」；`annot_text` 取注解原文带参数（`@Scheduled(cron = "0 0 * * * ?")` 的时间表达式是定时入口最要紧的信息，太长的——启动类的包扫描——只留注解名）。注解原文按括号配平切到这一条为止：参数折行的并成一行，同一行上有几个注解时只取要的那个，字符串里的 `//` 不是注释，行尾注释去掉；`summary` / `name` 写在哪个位置都认，第一个位置参数也算，转义的引号还原。（`scan.py`、`entries.py`、`pages.py`）

**说明怎么取。** `node_doc` 依次看索引的 docstring、声明块上方的注释、接口说明注解。分隔线注释（线字符连成段、总数不少于三个：`── 小标题 ──` 两侧各两个也是线；散开的单个 `-`、`_` 不算，`max_retry_count`、`true - 增加；false - 减少`、`TODO--fix later` 是说明）与打包器的纯函数标记（`@__PURE__`、`@__NO_SIDE_EFFECTS__`——索引常把它收成 docstring）都不算说明：索引给的是它、或者注释里只有它，接着往下找。`/**`、`*/`、光杆的 `//` 剥掉注释符是空的，也不算有说明——挡不住后面的兜底，也不会让入口带上一个只有空白的「有说明」。只去掉块注释收尾的 `*/`（`**/` 的星号一并去掉）：说明结尾的 `/`、`*`（网址、通配符）留着。包在 `useCallback(…)` 这类调用里的箭头函数，索引的节点从回调那一行起：上一行括号没配平、又没开花括号的，说明写在那个语句的上方也算它的；上一行同时开了花括号的（`useEffect(() => {`）不算——那是块，节点是块里另起的声明。（`scan.py`）

**注册处的前缀与按仓库的扫描覆盖。** 登记表标了 `prefix_at_register` 的栈（ts-fastify）：路由文件里写的路径不带前缀，`register_prefixes` 从装配处的 `app.register(x, { prefix })` 加 import 解析找出每个路由文件的前缀（TS 的 `from "./x.js"` 指 `x.ts`），拼进触发词。第一个实参得是插件本身才算：一个导入进来的标识符（可以带限定：`ns.plugin`），外面至多包一层调用（`fp(routes, {…})`、点号调用头 `ns.wrap(routes)`——带限定的调用头多半是包装工具，内层实参排在候选前面；实参里的注释先剥掉，`register(routes /* 主路由 */, …)` 也认），或者现取的模块 `require("./x.js")` / `import("./x.js")`。几个候选都解析到库内文件时只认第一个（最可能的）：`adminRoutes(deps)` 的前缀挂工厂的路由文件，不挂 `deps` 的文件。导入的具名、默认、命名空间三种写法都认（`as` 后面才是本地名字），默认导入与具名导入写在一起（`import routes, { helper } from …`）两个名字都收。不对整个实参做单词扫描：动态 import 的路径串（`"./routes/things.js"` 里的 `routes`）、内联箭头函数里的标识符撞上某个导入进来的名字时，前缀会挂到无关的文件上，真正服务它的文件反倒没有前缀；箭头函数、function 表达式不算插件。同一个文件挂了几处就有几个前缀：触发词只带第一处，其余的点名（`--json` 的 `multi_prefix`）。前缀去掉尾斜杠再拼（Fastify 把 `/v2/` + `/things` 注册成 `/v2/things`），`/v2beta` 不算已经带了 `/v2`。`wiki.json` 的 `scan` 按栈补 `page_file_glob` / `page_file_skip_glob`——弹窗不是页面，全局登记表不为一家仓库改；写成单个字符串也认，列表里混进非字符串的项、别的形状都报一句话（悄悄滤掉、当作没补的话，改了一轮还以为生效了）。登记表里的 glob（页面的两个、`entry_file_glob`、`suspect_file_glob`、`route_file_glob`、`ignore_globs`、入口的 `file_glob`）同样在 `load_registry` 里归成列表，别的形状报一句话——不归的话字符串被逐字符当成 glob，带 `*` 的匹配所有文件。识别规则的形状同样在 `load_registry` 里查（`_norm_rules`）：`detect` 的规则缺 `file`、写成了对象，`code_detect` 的正则写错，都一句话点名——以前要到认栈时才以 KeyError / re.error 裸崩。（`entries.py`、`stacks.py`）

### 4.3 角色与代码模板（`roles` / `template`）


**模板的单位是「模块 × 角色」。** 一个模块里同一种角色的文件风格统一，合成一份模板：挑一个代表文件，把它每种声明（类型 / 变量 / 函数）最多登记 3 条、名字换成占位符，文件头写同类全部文件的共识与变体（类注解几个里几个、注入什么、函数注解与返回类型的分布、代表里没有的写法带出处）。登记的每一条都来自代表文件里的一条真实声明，只是把名字换掉；不从几个文件的写法里拼，也不由 LLM 手写。认角色时只看顶层类型：嵌在类里的 record（写在 Service 里的 Command、Result）跟着外层走；登记声明时它们也扫出来（`roles.record_decls`，只认索引不建节点的 record 与 object，节点带着文件路径——补注的键「路径::名字」靠它对上；别的种类索引里有）。（`roles.py`、`template.py`、`skeleton.py`）

**认角色靠一次很轻的源码扫描，只做 Java / Kotlin。** CodeGraph 不给 Java 的 record 建类型节点（一个 36 个 record 的包，索引里一个都没有），靠索引认不了声明形式与类型名后缀。所以 `type_decls` 只认顶格的类型声明，注解取声明行开头的和上方紧挨着的注解行：参数折行时续行在声明的正上方，向上数括号要先把这一行的净深度算进去；一行里既有注解又有上一个类型声明的（Kotlin 的 `@Service class Foo`）不是注解行。TS、Go、Python、Rust 的角色靠路径和入口种类认。语言不属于所在模块认出的栈的文件不参与，只按模块记个数（多半是还没登记的栈）。测试、生成物、被忽略的路径不参与。认得出是源码、引擎却没有登记器的语言（登记表声称认的 `.sql`、`.proto`）在 `lang is None` 那一关也被放下：不进角色、不进「没归角色」、不进「没参与」，三个桶都看不见，补 `stacks/*.json` 这张药方治不了它。不在 `assign_roles` 里改口径（「没参与」会混进 `.md`、`.json`），由 `unsupported_files` 按同一条「参不参与」的判据（`_sits_out`）单列一栏。种类的写法各归各的：Kotlin 的 `enum class` 是 `enum`、`fun interface` 是 `interface`，Java 的 `@interface` 是 `interface`，反引号名字去掉反引号；第 1 行带 BOM 不挡声明。类注解只认真挂在类上的：先抹字符串与注释（`_code_only`），再把括号里的内容剥掉（`_ann_names`）——声明行与上方行里字符串中的 `@`、注解参数里嵌套的注解值（`@JsonSubTypes({ @Type(…) })`）都不算；向上扫描时深度还是负数的 `@` 行也不算（它是上一个声明参数表里的，或是嵌套的注解值），上一个 record / 主构造的参数表以单独一行的右括号收尾、后面不空行时不再越界。声明头取到第一个不在括号里的 `{` / `;`（`_decl_head`）：注解参数里的花括号不算收尾，也没有 12 行的上限；撞到下一个顶格的类型声明就停——没有体的声明（Kotlin 的 `interface Marker`）等不到自己的收尾符，不能一路吞到文件尾、把别的类的继承记到它头上（`head_end` 同理，撞上就没有类体范围）。Kotlin 的 `where T : Base` 是类型参数的上界，不算继承。（`roles.py`、`template.py`）

**索引的签名各语言写法不同。** Java 是「返回类型 (参数)」，TS / Python / Rust 是「(参数): 类型」「(参数) -> 类型」，Go 是「(参数) 类型」或「(参数) (多值)」。`_sig_parts` 按最外层括号切开（字符串里的括号、转义引号都不算），`_ret_type` 看括号后面有没有 `->` / `:`：有就按括号后面取，没有（Java）按括号前面取——当成同一种写法解析，Java 的返回类型会读成参数；硬套 Java 的，Kotlin 会读成 `fun` 或函数名。注解：Java、Python 在索引的 `decorates` 引用里，Rust 的属性在节点的 `decorators` 列，TS、Go 没有——所以这两类角色只列位置、命名、返回类型和入口方法。**节点的 `decorators` 列只对 Rust 当属性读**（`marks_of`）：别的语言往这一列里放的不是写在源码上的东西——Lombok 生成的成员带着一个 `lombok` 标记，当成写法印出来就是 `#[lombok]`（芋道 312 份模板里 133 份的事实行有它）。注解处理器生成的成员（索引建了节点、源码里没有：`scan.generated_member`）与索引过期的节点（`scan.in_file`）不进共识统计，也不算选代表时的函数。字段注解数的是 `VAR_KINDS`（field / variable / constant / property），不只 field；注入的分母只数真走进「注入」这段的文件，参数上的 `final` 不是类型，全大写的后缀也归类（`UserDAO` 是 `*DAO`）。前端（JS / TS / Vue，`.nvue` 同 `.vue`）的角色另有三行：导入来源、导出形式、调用的封装，三行都数「有几个文件」，注释里的、跨行模板串正文里的 import / 调用不算（`_js_code` 建在公共词法器 `scan.lex` 上，`.vue` 只读 `<script>` 块——模板正文里落单的反引号不再让整个脚本被抹掉）。（`roles.py`）

**角色 id 相同就覆盖，否则追加。** 登记表给默认角色；`wiki.json` 的 `roles` 里 `id` 相同的顶替默认角色（原地），其余排在该栈默认角色后面，所以默认角色优先认。一个模块认出了几个栈、它们都定义了某个角色（Vue 与 uni-app 的 `page`）时，排在前面的栈说了算。栈没认出来、认法不认识、正则写错，都在读角色时报一句话，不静默忽略（`tiers` 的 `match` 写成别的名字曾静默全归兜底档，是前车之鉴，现在读配置时同样拦下）。角色对象只认 `id` / `display` / `stack` / `match` / `overlap` / `kind` / `concept` 七个键，别的键（多半是拼错了）报一句；用户自己的两条角色 `id` 相同也报一句（`stack` 的报告里点名后一条、留前一条）。`decl` 的值限 class / record / interface / enum / object，`entry_kind` 的值要是登记表或 `extra_entries` 里有的入口种类，`annotations` 写成 `@Service`、带包名的也认。`suffix` 是「以它结尾」：`VO`、`VO$`、`.*VO$` 三种写法都成立（从前是全名匹配，带 `$` 的永远匹配不上）；结尾的 `$` 是锚点才去掉——`Dto\$` 里的是字面量（内部类 `Foo$Dto` 的名字以它结尾），去掉就剩个落单的反斜杠，从前 `template` / `stack` 直接裸 `re.error`。几个点名的 glob 角色抢同一个文件时，按它们在 `wiki.json` 里的先后认。（`roles.py`）

**同名角色留第一个栈的定义；`.nvue` 也是 vue。** 一个模块认出几个栈、它们都定义了 `page` 时，合并要用 `setdefault`——字典推导式会留第一个栈的槽位、却拿最后一个栈的定义覆盖，和「排在前面的栈说了算」正相反。`SKELETON_LANG` 里要有 `.nvue`：栈登记表承诺了它，`lang_of` 不认的话 `assign_roles` 在 `lang is None` 处把文件整个丢掉——不进角色、不进没归角色、也不计数，模板覆盖率虚高。（`roles.py`、`util.py`）

**扫描顶层类型时，`@` 开头的行不一定有注解名。** 合并冲突残留的光杆 `@`、`@ )` 都会走到「记行号」那一步，注解列表还是空的就 IndexError——每个 .java / .kt 文件都要过这一遍，`stack` 与 `template` 一起崩。所以只为本行实际找到的每个名字各记一次行号（顺带治好一行多注解只记最左的那个）；找之前先只留代码部分（`_code_only`：字符串的内容抹掉、`//` 与 `/*` 起的注释截掉）——注解行尾常跟一句说明（`@DS(x) // 再开启 @Transactional 事务`），参数里也常有带 @ 的字符串（`@PreAuthorize("@ss.hasPermission(…)")`），那里面的 @X 不是注解，不然会被计进「类注解」，证据还会指到一行其实没有它的代码上；剥泛型要剥到稳定为止，`Registry<Map<String, Integer>>` 里的 `Map` 不是继承。（`roles.py`）

**top 3 怎么排。** 写法键 =（类别，类型的种类，注解集合，修饰词，是否公有 / 导出，名字前有无括号组），代表文件与同类文件用同一个 `shape_of` 算，否则对不上号。分数是同类文件里出现过这个键的文件数（`template.shape_files`，一次构建里每个文件的声明只算一遍）。排序：与文件同名的主声明最前 → 分数多的在前 → 公有 / 导出的在前 → 源码顺序，嵌在函数里的函数排在后面；写法相同的只留第一条，每类最多 `TOP_N` 条。修饰词必须进键：不带的话，私有静态辅助方法（注解集合也是空）会和构造函数同分，靠源码顺序挤进前三，`@ExceptionHandler` 反而落选。（`skeleton.py`、`template.py`）

**代表文件怎么挑。** `roles.pick_representative`：写法相同的同类文件最多的 → 有注释的符号多的 → 函数数接近中位数的 → 路径字典序。「写法」= 类声明的形式与类注解 + 每个函数上的注解组合（`marks_of`；Java / Kotlin / Python 的注解来自 `decorates_of`，所以 `build_template` 要把 deco 传进去——不传就只剩修饰词，类声明一样的文件全算同一种写法，落到「有注释的多」上）。注解处理器生成的成员、索引过期的节点不算函数。带上方法注解之后形状几乎两两不同：芋道 92 份换人的模板里 56 份形状分打平、靠后面的条件分出高下，36 份新代表的形状分更高——所以「有注释的符号多」仍是常见的决定因素。（`roles.py`、`template.py`）

**入口种类记在处理函数所在的文件上。** 角色的一种认法是「这个文件有哪种入口」（`entry_kind`）。页面路由声明在路由表里、处理函数是页面组件：记到路由表上，路由表文件就成了「页面」，页面组件反倒没有任何入口种类——路由挂上的 `.vue` / `.tsx` 页面全部落进「没归角色」。所以 `build_template` 把每条入口的种类与触发词记到 `handler_id` 所在的文件上，没有处理函数的才记在入口文件上。（`template.py`）

**旧清单要在写新清单之前读，删除要排在写盘之前。** `template --write` 靠上一份 `manifest.json` 找出不再产出的文件；写在读之前，读到的就是新清单，过期产物永远删不掉（原来就是这样，自检没盖到）。删除只限 `knowledge/template/roles/` 之内（第一层是人工的，见下一段；`NOTES.md` 不在里面，不必再特判）。清单是过期产物的唯一记录：先写新清单再删，中间一断（Ctrl-C、写盘失败）旧清单已经没了，过期产物永久留在盘上。清单读不了、被手改坏时当作没有（重生成不能反过来被它拦住），代价是那批产物对不了账、也不会被自动清——所以盘上不在清单里的模板每次都点名，只扫 `roles/`。删除与写盘的 `OSError` 转成 `KwError`：`cli` 只捕它，不转的话产物全部写完之后裸栈崩、汇总行不出，看着像写失败了。越界守卫两边都按解析后的路径比：只解析目标、不解析基准的话，`knowledge/` 是符号链接的仓库一条模板都写不出来（`pages` / `cards` 早就两边都解析）。（`template.py`）

**第一层是人工的。** `knowledge/template/` 第一层除四个保留名（`README.md`、`manifest.json`、`NOTES.md`、`roles`）之外全是**人工维护的模板**（仅人工：人写、人改，LLM / agent 不动），子目录同样算。`template --write` 在第一层只写 `README.md` 与 `manifest.json`：自动生成的模板只在 `roles/` 之下（自检锁住「`.tmpl` 产物都以 `roles/` 开头」）；删除与空目录清理只在 `roles/` 之内，旧清单被手改、列了第一层的文件也不删；「不在清单里」只扫 `roles/`——原来整目录 `rglob`，人工放的 `.tmpl` 会被报成「确认是旧产物就手动删」。`manual_templates` 把第一层的人工模板列进 README（路径、语言、字节数；保留名与点开头的文件不算，语言去掉 `.tmpl` 再认），汇总句带份数；目录列不了（权限）回 `None`，README 与汇总句照实说。它自己递归 `iterdir` 而不用 `rglob`：pathlib 的 glob 把 `PermissionError` 吞掉，列不了就成了「还没有」。规则本身写在 `template_readme` 的「目录规则」一节——README 每次重跑覆盖，规则只在这一处。代价：0.3.0 之前旧格式目录（`infra/`、`entries/`）不再自动清、也不点名。（`template.py`）

**补注有两种键。** `### 模块::角色` 渲染在模板文件头；`### 路径::符号` 只对代表文件里**登记进了模板**的声明生效，渲染在该声明上方并标明键（写类名则对该类里的声明生效）。没登记的——代表文件里的、同类其它文件上的——附在模板末尾，一条不丢；这两种之外的才报「对不上符号」。只有标题、没有正文的键不登记：算「有」的话统计说有、TODO 说没有，模板头还让人去写一个已经写了的键。四个数勾稽——角色级 + 符号级 + 对不上符号 = 生效区里有正文的键数（符号级只数用上了的）。record / object 的节点由 `roles.record_decls` 造、带着文件路径——不带的话键成了「::名字」，写在 record 上的补注永远挂不上，还会被当成「没登记进模板」。结构只有两种，都不要求前面空行——人改 `NOTES.md` 时漏个空行是常事，节头被并进正文的话草稿区的补注就进了生效区：引擎自己的节头（`## 生效区` / `## 草稿区`）、带 `::` 的条目头（`### 路径::符号`、`### 模块::角色`）。别的 `#` 开头的行一律是正文（粘进来的标题也是）；不带 `::` 的 `###` 标题、别的二级标题只在空行（或紧跟标题）之后才算结构；紧跟正文的别的二级标题往后再看一行——下一个非空行是带 `::` 的条目头、别的二级节头或文件尾，它就是漏了空行的节头（归档的补注不能就这样进生效区），后面是别的正文就是粘进来的标题。（`template.py`、`skeleton.parse_notes`）

**分层角色写 `kind: layer`。** `wiki.json` 的角色只写 glob 时被当成「用户点名的」：与默认角色按路径重叠就会每次报「跟用户确认」。分层角色（`**/utils/**` 这种）加 `"kind": "layer"`：按顺序认，撞上默认角色不报重叠。别的 kind 取值给一句话；`overlap` / `kind` 写在非纯 glob 的角色上也报一句。（`roles.py`）

**`.tmpl` 后缀。** 模板文件保持代表文件的扩展名（`controller.java.tmpl`），再加后缀，构建与 lint 都不会把它当源码，不必为它改每个仓库的工具配置。

**没归角色的目录跨模块按文件数排。** 控制台只列前 25 条、README 列前 150 条；以前先按模块名、再在模块内排序，模块名靠后的大目录会被截掉，确认点 ④ 看不见它们。（`template.unroled_rows`）

**点名角色与现有角色的重叠一行最多列 10 个文件**，更多就数个数；「没参与」只在模块真有栈认出的角色时报——模块一个栈都没认出来时角色表里只有点名的 glob 角色，报了也是噪声。重叠的裁决项（哪个文件、现在归谁、overlap 怎么写）README 里也有一份：要用户动手的事只印在控制台，终端一滚就没了。`kw.py stack` 的报告与 `--json`（`skipped`）也带「没参与」这一行——确认栈正是在那一步，不能等到 `template` 阶段才报；登记表里的栈没写 `entry_exts`，读进来就报一句（少了它，这个栈的模块里所有文件都成了「没参与」，提示语却指向「还没登记的栈」）。（`template.py`、`roles.py`、`stacks.py`）

**控制台与 README 是同一份报告的两种排版。** 汇总句、「没参与」的一句、没归角色的目录、还没说明的角色、点名角色的重叠都从 `template.report(stats)` 取。从前两个渲染端各算一遍（排序键逐字重复、汇总句两套措辞、没有测试比对两端），覆盖数双计、补注四个数不勾稽这类口径缺陷都活在这条缝里。（`template.py`）

**统计按文件算，不按角色累加。** `overlap: coexist` 下同一个文件属于两个角色，按角色累加的话覆盖数、生成成员、过期节点都双计。`scan_file` 让每个文件一次构建里只扫一遍，缓存里那一份同时供共识计数、登记与统计用。过期节点查的是同类的全部文件、不只代表：只扫代表的话，19 个同类里 18 个过期，`file_decls` 把它们的节点静默丢出共识统计（分母照算 19/19），报告还印「对不上 0 个」。超读入上限的文件另列一栏：后半截的节点越界不是索引过期，开 `codegraph sync` 这张药方是开错了。（`template.py`）

**`wiki.json` 的模块路径读的时候归一。** 手写成 `"svc/"` 或 `""`：`module_of` 匹配时去了尾斜杠、返回的却是原样，`rel_path` 又按裸 `len(路径) + 1` 切——`svc/src/a.java` 被切成 `rc/a.java`，产物路径带双斜杠。`stack --write` 自己只写 `.` 或不带斜杠的目录名，`load_config` 读的时候归一成同一种写法，所有命令一起好。（`util.py`）

**仓库根的目录别名要让路。** 模块 `.` 的模板目录叫 `_root`；真有个模块叫 `_root` 时两份模板写进同一个路径，后写的静默盖掉先写的——别名被占就再加一个下划线。（`template.py`）

### 4.4 知识卡片（`cards` / `evidence` / `findings` / `brief` / `resolve`）


**证据链接是转义过的。** 索引页的链接经 `md_path` 转义（括号、空格、中文），卡片模板要求照这种写法引，所以 `parse_refs` 先解码再找文件——原样就找得到的文件（文件名里本来就带 `%20` 字样）不解码，所以它要 `root`，`apply_drift` 传的是同一个；doctor 的链接检查（`check_links`）也是这条规矩，不然卡片说新鲜、体检说目标不存在。反引号写法里直接写原路径，可以带空格，不能跨行；一格反引号里夹着散文塞了两处引用的不算证据。修行号漂移（`apply_drift`）按出现位置逐处改：同一行段的链接与反引号两种写法都改到，两条证据前后互换时也不会把刚改好的那一处再改回去。卡片的 front matter 容得下 BOM 与 CRLF。证据是四元组（仓库相对路径、起、止、是不是链接），不带引用原文——那一位没有消费方，手工构造漂移时还得填占位空串。带 // 的协议开头（`https://…`、`ftp://…`）才是外部地址（`_external`）：只按协议开头一刀切的话，文件名里带冒号的（`weird:name.rs:L5-L6`）、Windows 绝对路径（`C:\src\a.rs`）也被丢掉——按「仓库里有这个文件才算」去豁免也不行：文件在盖戳之后被删，那条证据就悄悄退出引用、卡照常「新鲜」。不带 // 的留给后面的检查按坏链报。反引号路径先归一再当键：`src/./a.rs:L1-L1` 与 `src/a.rs:L1-L1` 是同一行，以前是两个键、指纹表存两份。（`evidence.py`）

**证据指纹盯行段，不盯整文件。** 卡片里的每个证据链接（`相对路径#L起-L止`，或反引号里的 `路径:L起-L止`）指向一段行，指纹是这段行的内容哈希。整文件哈希在几页叙事上够用，但一张卡会引用几十个文件，共享的大文件每次切片都变，按整文件算就会每次全部过期。行段之外的变化不会触发，所以模板要求证据取最小行段。行数按 `_nlines` 算：`file_lines` 按换行切开，以换行结尾的文件末尾多出一个空串，它不是一行——拿它当行数的话，指到 EOF 之后一行的引用能过边界检查、指纹算的是那个空串，不存在的行也盖戳成「新鲜」，漂移还会往它上面挪。（`evidence.py`）

**指纹表坏了的记录整张当作没有。** `evidence.json` 的一条记录 = {正文哈希, 指纹表}。`load_evidence` 原来只滤「值不是对象」的条目；指纹表本身是字符串、列表的（merge 留下的）留了下来，正文哈希对得上的卡走到指纹比对时 `AttributeError`，`cards` 整条命令报 traceback，后面所有卡都查不了。现在指纹表不是对象的、指纹不是字符串的记录（语义合并把一条指纹并成数组的；`_sane`）也整张丢掉——后者留下的话，卡与源码都没动也永远「过期」，拿它去比 sha256 永远不相等：这张卡回到「待盖戳」，`--write` 重新盖戳；老骨架的卡照「记录没了」处理（开头不对），与「`evidence.json` 丢了或坏了」同一条口径。（`evidence.py`）

**围栏里的不是证据，越出仓库的不读。** ``` 围栏里的是示例、贴的报错原文：`_refs` 匹配前先把围栏里（连同开、关围栏的行）抹成等长的空格（`_blank_fenced`），位置不动，所以 `parse_refs`、`apply_drift`、`heal_labels` 都不碰它——与 `dead_page_links`（外部地址与 `_refs` 同一个 `_external` 判法：像协议开头、其实落在 `knowledge/entries/` 里的照查）、体检的链接检查同一条规矩。节的标题也在抹过围栏的文本上找（`lost_sections`）：卡里嵌了一份骨架示例的，正文一节没写也过不了「开头不对」的闸——以前只看全文搜不搜得到标题，这样的空壳卡照样盖戳成「新鲜」。围栏没闭合的卡算「开头不对」（`util.open_fence`）：围栏延伸到文件尾，后面的证据全当围栏里的——不拦的话 `--write` 照盖，那一段引用的代码删了卡还是「新鲜」。以前照收：围栏里贴的行段一变，整张卡被判「过期」，正文里每条真证据都没动；照模板写在围栏里的示例路径解析不了，整张卡卡在「待盖戳」。同理，反引号里带 // 的外部地址（`` `https://…/a.rs:L40-L42` ``）不是证据，链接那边本来就不算；判法见 `_external`。越出仓库的证据（`_outside`：反斜杠先折成分隔符、归一之后是绝对路径（含 UNC、Windows 盘符——盘符相对的 `C:src` 也算，它在 Windows 上相对的是那个盘的当前目录；盘符在 Windows 上都算，别的平台只认后面还有分隔符的：名字第二个字符是冒号的文件 `c:x.rs` 在那儿是仓库里的普通文件，一律当盘符的话它就引不了）或还带 `..` 段的——反引号写法原样存路径，`a/../../x`、`a\..\..\x` 这样夹在中间的也算，只看开头它就绕过去了；不折反斜杠的话，这类拼法在 Linux 上只是个怪文件名、说明说成「行段已不存在」，Windows 上却读得到仓库外；链接里转义成 `%2E%2E` 的 `..` 也一样）只报、不读：`inspect` 只给没有毛病的卡算指纹，`_refs` 也不拿解码后的越界路径去探文件在不在——解码之后越界的直接用解码写法往下走，后面的检查才认得出它越界、说明才说得出「越出了仓库」（百分号编码的 `..%2F..` 也一样）——读了就能拿一张卡探仓库外有没有某个文件（`stale` 同一条规矩）。这种卡的说明写「…越出了仓库：证据只能指仓库里的文件」（`_bad_note`），不写「指向的行段已不存在」：文件在、行号也对，只是路径拼法不对，作者照旧提示去核对行段是白核对。路径里写了反斜杠的证据哪个平台都判坏链，说明里说清要写成 `/`：不折过去——反斜杠在 Markdown 里不是分隔符，折过去证据能过，卡面上的链接在 GitHub 上照样点不开；以前 Windows 上能盖戳，同一个仓库拿到 Linux 就报「行段已不存在」。（`evidence.py`）

**依赖变了也算过期。** 盖戳（`cards --write`）给每张卡多记一个 `ledger`：那一刻 `knowledge/ledger.json` 里这个功能的切片摘要（`features.<id>.digest`，只看依赖了哪些对象）。`inspect` 拿它对盘上的台账，对不上就是「过期：依赖台账变了」——卡里引用的代码一行没动，可别的服务加了一个契约、表换了读写方，第 3、10、11 节写的就不对了。判在证据之后：证据先过期的是普通的过期。加台账之前盖的卡没有这个键，只提醒「没记依赖台账摘要」，下次重新盖戳时补上；没有 `ledger.json` 的仓库（没索引、没登记表）老样子。台账里有、卡里一次都没提到的依赖（`evidence.unmentioned`：契约方法另认够长的简名与路由）同样只提醒——提到了不等于写对了。读台账的函数都在 `evidence`（`ledger_of`、`ledger_slice`）：`ledger` 模块自己 import 着 `cards`（要 `check_registry`），`cards` 再 import `ledger` 就成了环。`brief` 的「依赖台账」一节是同一份切片（按关系分组，每条带来源、深度、一处证据行，再加谁调了本功能提供的契约）；`refresh --write` 里台账排在 `cards` 前面，状态表与盖戳看的才是这一轮的台账。（`evidence.py`、`cards.py`、`brief.py`、`cli.py`）

**行号漂移与过期分开判。** 同一位置的行段哈希变了，先在文件里找一段同样行数、哈希相同的窗口（文件末尾多出的那个空串不算一行，见 `_nlines`）：恰好一处才是漂移，`--write` 时改掉卡片里的行号；找不到才是过期。**原文不止一处的例外**：单行的 `}`、`return;`、`@Override`（芋道 hrm-employee 卡里就有一条——建表脚本里 `"tenant_id" bigint NOT NULL…` 一行，全文 49 处），多行的一字不差的复制段（两个克隆里各有 3 条），都不认，当过期。原位置的内容变了，就近找一处同内容的顶上，等于拿一处无关的位置当证据，状态还是「新鲜」；以前只管单行，多行的照旧取最近的。按命中数分流（`find_window` 一次扫出全部位置、返回 `[起始行, …]`，不为区分再扫第二遍）：一处都对不上就是「内容变了」，照常重写；不止一处的说明里写的是怎么改，不是一句「内容变了」让人整卡重写。指纹里还存着卡片正文的哈希：正文变了（agent 重写过）就重新盖戳，不再跟旧指纹比。正文哈希算之前先归一行尾与开头的 BOM（`to_lf`）：同一个文件在 Windows 上保存、或 git autocrlf 检出不算改过——逐字节算的话换一次平台全部卡翻成「待盖戳」、退出码 1，重盖又翻回去；LF、无 BOM 的卡哈希不变，不用重盖。检查卡片与 `--write` 记指纹读的是同一份全文（`read_exact`）：以前检查按 4MB 截断，超长的卡两边哈希对不上，普通运行永远「待盖戳」、重盖又翻回去，4MB 之后的引用也没人查；读不了的卡（不是 UTF-8、没有权限）算「开头不对」，说明里是读不了的原因。旧引擎按字节存的哈希也认作盖过戳：不认的话，在 Windows 上盖过戳的九节老卡一升级就对不上号，翻成「开头不对」。`inspect` 的第二个返回值就是这张卡当下的证据表（与 `evidence_of` 同一个，键照卡片里现有的引用），盖不了戳的卡给空的、`--write` 靠「空」知道这张不盖——以前新鲜的卡另拼了一张按漂移后行号改过键的表，没有谁读它。（`evidence.py`）

**漂移时锚点与链接文字一起改。** 卡片模板把行号写了两遍：`[文件:L起-L止](路径#L起-L止)`。只改锚点的话卡面上留着旧行号、状态却是「新鲜」——`apply_drift` 认紧挨在链接前面、文字里带着这条证据旧行号的方括号（文件名带冒号，或只有行号），一起换。哪些方括号算「这条证据的」两处共用一个判法（`_template_label`）：纯行号 `[L2-L3]`，文件名 `[a.rs:L2-L3]`，或把仓库相对路径写全的 `[src/a.rs:L2-L3]`（分隔符是 / 还是 \ 都行），都要整个对上——只比结尾几个字的话 `xa.rs` 撞 `a.rs`，只比文件名的话 `models/user.rs` 撞 `src/user.rs`，这种交叉引用的行号照样被改；引的是别处行号的不动，前缀是别的文字的（`[历史位置:L9]`）、文件名与锚点对不上的（`[order.rs:L2-L2](src/a.rs#L2-L2)`）是有意的交叉引用，也不动——后者以前 `apply_drift` 只比行号，会把引着别的文件同号行段的文字改成引擎没核实过的行号（锚点照改），而 `heal_labels` 不动它、注释里还写着两边同一条口径。0.3.1 及之前修过的漂移只改了锚点，`cards --write` 对新鲜的卡顺手按锚点把文字改齐（`heal_labels`）：文字变了指纹重记，但不算新卡、不在问题清单里留位。标签与链接之间折了行的，改完把行尾的换行接回去（锚是向前看 `(?=\s*\Z)`：标签后面只剩空白就到链接了，同一行、折了行、中间空一行、LF、CRLF、只有 CR 都认；以前是裸 `$`，只认 `\n`，CRLF 的卡上折了行的标签永远配不上，空行隔开的也配不上——锚点改了、卡面留着旧行号，heal 也数成 0 处。尾巴不接回去的话丢了换行，每写一次卡就重排一次）；heal 落盘后同样清 `LINE_CACHE`——同一轮里后面的卡可能引用这张刚改过的卡。（`evidence.py`、`cards.py`）

**找漂移的行段有上限。** `find_window` 逐窗口重哈希，行数 × 行段超过 400 万就不找了、当过期——宽引用在大文件里要跑上几分钟。说明里写明是「太宽没找」而不是「内容变了」，给的数是这个文件里做得到的（80 与「上限 ÷ 文件行数」取小）：六万行的文件里 80 行的引用也会超上限，照一句「收窄到 80 行」做了还是过期。不用整卡重写——引用收窄、行号对上，重新盖戳就恢复。真遇到再换滚动哈希。（`evidence.py`）

**功能 id 只出 ASCII。** 默认提议把组名折成 `[a-z0-9-]`（中文目录折成连字符）；名字全折没了还重名的（纯中文的组名）带短哈希。否则 `--write` 落盘的登记表过不了自己的 `ID_RE`，下一次 `cards --write` 整张被拒。（`cards.py`）

**默认提议的功能 id 不重名，也不带通用目录名。** 组名重名就一级一级往上带父目录（三个 `commands.rs`、几百个 `index.vue`），带到不重名为止；`src`、`views`、`pages` 不进 id（`web-antd-crm-product-index`，不是 `web-antd-src-views-crm-product-index`），去掉后分不开的（`views/x` 与 `pages/x`）再带回来。（`cards.py`）

**登记表认入口的四种写法。** 入口名、`文件名::入口名`、`文件路径::入口名`、文件路径（只收没有处理函数的入口）。裸入口名命中多个文件算歧义；同一个文件里重名（按平台各写一份的命令）不算。不同目录下还有同名文件时（多模块仓库的 `UserController.java`），「文件名::入口名」本身就有歧义、报错里会提示，要写全路径，`ref_of` 与 `resolve` 的建议这时直接给全路径；仓库根下的文件写成 `./main.rs::入口名`——不带目录的话，它的全路径与文件名是同一个写法，分不开。兜底正则扫出来的入口没有处理函数名，所以 `cards` 要有 CodeGraph 索引。（`cards.py`）

**登记表可以给功能声明档。** `card_path(feature_id, picked, declared)`：跨档的功能不声明 `tier` 时落在哪一档取决于第一条入口——调整 `entries` 顺序卡片就会「放错位置」。提议与登记表两边的入口数都按「名字解析成入口、按入口 id 去重」算，落盘前后口径一致；入口名单截断带省略号，报错的清单截断带「…共 N」尾注。表头的入口数按去重算、共用的注明重复计了多少；缺卡只在状态列点名一次，含标题的完整清单在 `缺卡清单.md`——它与 `--write` 会写的内容逐字比过才说是最新的，手改过登记表之后报「还是旧的」，没跑过 `--write` 报「还没落盘」，都让人以状态表为准。声明的 `tier` 要是档的 id：字符串，且在 `wiki.json` 的 `tiers`（`check_registry` 的第三个参数）或入口组实际归的档里——体检、resolve 给的是 `tier_ids` 算出来的，没有 `wiki.json` 时它给空、按后者核。`wiki.json` 在但手改坏了，`tier_ids` 抛 `KwError`（先修配置，与 `cards` 命令对同一个坏配置的说法一致），不把它记成「登记表写错」算在 `cards.json` 头上。拼错了归「登记表写错」，卡落回入口自己那一档，不然会落出一个各处都不报的孤儿目录；`doctor` 把写错的处数报在「知识卡片」一项，`resolve` 在功能下面带一行。`entries` 里混进非字符串记「认不出」，也不留在 `refs` 里——缺卡清单拼「入口」列时 `join` 不到它；`entries` 整个写成标量同样记「认不出」并归空——不拦的话 `missing_rows` 对着标量 `join` 裸崩（int）或把字符串逐字符印进缺卡清单；`title` 不是非空字符串回落到 id。`features` 里混进非对象只记「缺 id」，不裸崩；`tier` 声明成空串同样报 `bad_tier`（`""` 不可能是档 id，放过去卡落在哪一档取决于 entries 顺序）。登记表顶层的 `tiers` 在 `load_registry` 核形状（档 id 的字符串列表）：写成字符串会被 `set()` 逐字符拆开，档一个都对不上、uncovered 静默归零，汇总表还印出一串字母；顶层 `tiers` 里拼错的档 id（不在 `wiki.json` 的 `tiers`、也不是入口组实际归的档）记 `bad_want`、同样拦 `--write`——放过去 uncovered 会被静默清零。`skip` 的理由要是字符串：`resolve` 把它直接拼进一句话，不是字符串就 TypeError 裸栈。登记表的 tiers 指定的档在入口索引里一条入口都没有（`entries.json` 早于 `wiki.json` 配档扫描）时报「先重跑 `entries --write`」，`--json` 里带 `entries_stale`——不然 uncovered 是空的、报告干净得像没事。`--json` 只输出、不落盘，与 `--write` 同用直接报错（与 `stack` 同一条：从前打出 JSON、退出码 0，却一个字不写）。（`cards.py`）

**定目标先认准的、再认模糊的。** `kw.py resolve <词>` 依次认功能 id → 入口（名字、`文件名::入口名`、文件路径、HTTP 路由）→ 标题或 id 里的词 → 入口里的词。带文件名的写法不分大小写也认：上一步刚教人「带上文件名再点」，不能因为大小写落空成「都没找到」、让人去重扫入口。HTTP 路由不进登记表的字典（兜底正则扫出来的入口没有处理函数名），所以触发词、入口名、带类名的入口名正好等于这个词的再认一次（不分大小写），只报那一条，不带上同一个处理函数的别的路由；触发词与别处的入口名同时命中的两个都要（`deploy` 不吞掉归着功能的 `Deploy`）。同名入口散在多个文件报歧义、让人带文件名再点；触发词正好是这个的除外——一条路由、一个注解在几个文件里各登记一次是常态，不是名字有歧义：有功能认领、或全在 `skip` 里，照常列出每一条的归宿，都没归功能才报歧义（不然起手把几个文件的入口并成一个功能），这时说「同一个触发词在几个文件里各登记了一条」、不说「同名入口」；歧义分支给的写法与起手同一套，登记表认不出（路径里带 `::`）的不列。入口显示成「还没归功能」而登记表里有冲着它来的写法（认不出的、同名散在多个文件的）时，先说「登记表写错了，先改它再重新点」，不给再登记一个功能的起手——这条入口可能本来就要归在其中一个功能里，照起手再登记一个就重了。冲没冲着它来（`_aimed`）：认得出的写法只按它对到的入口判——有歧义的写法对得到的是别的入口，不能因为名字像就算到这条头上；认不出的对不到入口，按写法本身判：带文件名的（`Foo.java::bar`）名字要像、文件也要对得上（不然别的类里同名的方法也算进来），裸入口名只比名字像不像（`difflib`，阈值 0.8，`read_asst` ↔ `read_asset`），文件路径要整个对得上；报的时候点名是哪条入口。不相干的错误不在这里报（`cards`、体检照报），不然登记表里一处陈旧的写法就把所有新入口的起手都挡了；`skip` 里的写法有歧义时同样不算盖住了谁（与 `check_registry` 同口径），几条写法盖住同一条入口时理由按写法的字母序取第一条、不看登记表里键的先后。退出码 0 = 每个词都只对一个功能，对上的入口也都归了功能（在不立卡的 `skip` 里也算），1 = 有要用户点的（对上好几个、入口没归功能、没找到），2 = 没给词（空词不算给了词，不报成「没找到」）。新登记的建议写法一律带文件名（`qualified_ref`）：以后别处出现同名入口，登记表也不会因此写坏；起手只收没归功能的入口（`skip` 里的另起一句提醒），登记表认不出的写法（路径里带 `::`）不给人抄；功能 id 的起手与 `cards` 的提议同一个折法（`_kebab`），仓库根下的文件一样剥扩展名（`main.rs` → `main`）。对上的功能至多列 12 个（每个都要读一次卡文件），功能 id 重复时带一行「登记表写错了」。入口索引、登记表、配置读不了的都抛 `KwError`，由 `cli` 打成一句话、退出码 3。（`resolve.py`）

**登记表可以按路由引用入口；提议的写法一律带文件名。** `entry_index` 多了第四本字典（触发词），`resolve_ref` 对不带 `::` 的写法依次认入口名、文件路径、触发词——登记表里写 `GET /rpc-api/system/dept/get` 就能引用一条 HTTP 路由（照入口索引页里的写法，区分大小写）：端点换了个类来应答时路由不变，登记表不用跟着改。同一条路由在几个文件里各登记了一次的算有歧义，话术说「路由在几个文件里各登记了一次」。`resolve` 里靠触发词命中的查询不走这本字典（`by_route` 认出来就清空，照旧走不分大小写那一步）：不然「触发词与别处入口名只差大小写」的那种会丢掉归着功能的那一个。提议（`propose_registry` / `propose_by`）与 `resolve` 的起手统一用 `stable_ref`：带处理函数的一律带文件名，不再因为是唯一同名就写裸名。已有的登记表不用迁移（裸名照旧认）。（`cards.py`、`resolve.py`）

**上游调用点靠名字。** brief 把入口名当整词在别的代码文件里找（`invoke("命令名")`、路由路径字面量），再沿 `calls` 边往上找调用方。入口名是常见词时会很吵，所以只是线索，不是结论。路由串到前端文件里搜有三条规矩：① 带占位符的路由（`/user/{id}`、`/user/:id`、`${…}`）搜不到整条，只搜第一个占位符前的静态前缀；右边界 `(?![\w/-])`（防 `/update` 吞掉 `/update-password`）只给不以 `/` 结尾的前缀——前缀以 `/` 结尾时后面跟的就是具体编号，加边界的话 `/user/5` 永远搜不到。② 前缀至少要有一段完整的路径：占位符在第一段的路由（`/{module}/list`）前缀只剩 `/`，搜它等于搜所有斜杠，不搜，brief 如实说「没搜」而不是「前端文件里没有出现」。③ 几条路由共用一个静态前缀时（`/user/{id}` 与 `/user/{id}/roles`）命中行再按整条路由对一遍（占位符处是一段不含斜杠、引号的串，行里的 `${id}` 当一段具体路径），对得上的只归匹配最长的那条；拼接串（`'/user/' + id`）哪条都对不上，几条都列，brief 点明分不清。沿调用边找到的调用方按 (文件, 所在函数) 去重去到底：同一个处理函数登记成两条入口、两个处理函数共用一个调用方，都只出一行。上游调用点只讲别的文件：入口登记的文件与处理函数所在的文件整个不算，同文件里的调用也不列。（`brief.py`）

**brief 给相对前缀与文件型入口的注释。** 卡片在 `knowledge/cards/` 下，写卡最常错的就是把到仓库根的相对路径写少一级——brief 直接给出前缀。前缀按卡片目录的路径段数出来（到仓库根 N 层、到 `knowledge/` 根 N−1 层）：`relpath` 会按启动目录和仓库所在的绝对路径算，层数跟着变。迁移、proto 这类没有处理函数的入口，把文件头第一行注释带进现有说明列（按文件名归功能容易猜错，写卡的人得看见它是什么）：只读前 8KB，去掉收尾的 `*/`，跳过 shebang。（`brief.py`）

**问题清单靠脚本留位。** 「每批写卡都把发现记下来」是流程要求，只写在说明里会被忘。所以盖戳时由脚本在 `knowledge/cards/问题清单.md` 文末追加一节，给这一批每张卡留一行「（待补）」；agent 核对完把这一行换成真话。`cards` 解析清单里的表格：首列是卡片 id，第二列是空的或「（待补）」、或者整行只剩卡片格，就算没记，退出码 1。行的写法从宽——认不出的行等于「已填」，正是要防的假结论：行首空白、卡片格的反引号 / `*` / `_` 装饰、链接 `[id](…)` 都认（链接文字不是 id 的仍认不出）；围栏里的行只是示例，不算。只算盖过戳的卡——没盖戳的卡要到盖戳时才得到它那一行。清单还没有、或者被清空了（0 字节、全空白、只剩 BOM）是同一回事：盖过戳的卡全算待填——空清单里一行待补都没有，不等于都填了。清单不是 UTF-8 时，读（`pending_findings`）与写（`open_section`）两条路径都报「读不了」：只读那条放宽的话，没填的行会被当成已填，`cards` 与体检给出没事的假结论。读路径把行尾全归一成 LF 再分行（`util.to_lf`：混合行尾里孤立的 CR 后面也是一行，不归一的话后一行的待补并进前一行）；写路径只把纯 CR 的旧式行尾统一成 LF（`util.cr_to_lf`），CRLF 的清单追加之后还是 CRLF。批号只数「## 第 N 批」、取最大值加一：人加的二级标题不占批号。文末还开着围栏时读、写两条路径都报一句话（`util.open_fence`）：围栏后面的内容渲染成代码块，人看不见——既不追加，也不把那后面的待补行当成没有。断掉的符号链接不当「还没有清单」：照没有处理的话 `--write` 会顺着链接把被指走的那份重新建出来。（`findings.py`）

**先留位、后动卡。** `cards --write` 里 `open_section` 排在改卡与落盘指纹之前：清单写不了（只读、文末围着栏）时什么都还没改。排在之后的话，戳已记、待补的行没留，下一遍 `cards` 就报「都填了」——这一批的记发现义务静默丢失。反过来留位成功、指纹没落盘，下一遍仍报「待盖戳」，重跑会多留一节重复的待补行：吵，但不丢。只有「待盖戳」的卡盖上戳才留行——`--write` 自己修行号漂移、改齐链接文字的重盖不留（那是脚本动的，没有新发现可记）。`util.write_if_changed` 写不了（只读、磁盘满）抛 `KwError`：下游只认它（cli 只捕它），调用点不用各自包 `OSError`。（`cards.py` / `util.py`）

**缺卡不拦，但要留痕。** 卡片按需写（SKILL.md 的「写卡」）：登记表里有这个功能、还没有卡是常态，所以不算没做完。检查不删：`cards` 把缺卡的功能点名列出，`--write` 时写 `knowledge/cards/缺卡清单.md`（一行一个功能；没有缺卡就删，免得留一份过期的），体检把它当提醒、点名（体检只在 FAIL 时才非零）。退出码只看过期、开头不对、待盖戳、入口没归功能、卡放错了位置或没写 `card:`、问题清单没填。位置不对、没写 `card:` 的卡由 `stray_cards` 认开头，认的时候显式给默认上限（`cap=READ_CAP`）：给小了（以前只读前 4KB），front matter 比它长的卡认不出是卡，既不算孤儿也不算位置不对，从报表里静默消失；不给的话，卡片目录里超过 4MB 的文件每次打一条与认卡头无关的截断提醒。（`cards.py`、`doctor.py`、`evidence.py`）

**标签：新卡必填，老卡只提醒，标签不进指纹。** 卡片开头的 front matter 多一行 `tags`（`templates/card.md` 硬规矩 10）：2–5 个主题词，每个不超过 30 个字，不带方括号、竖线与模板占位符〈〉，一行写完。`front_tags` 认一行：引号可有可无、中英文逗号都认，不带方括号的 `tags: a, b` 也认（同一个意思的两种写法不该一种是卡、一种不是卡），重复的只留第一个；`tags: []` 与多行的块列表取出空列表，没写这一行返回 `None`——`inspect` 与索引靠这个区分「老卡还没有标签」与「写了但写错」。`inspect` 里写了这一行就核（`tags_problem`：个数、太长、带括号竖线占位符，一起报），写错是「开头不对」；没盖过戳的卡必须有，`--legacy` 恢复时不要求（加标签之前的老卡才盖得回去）。占位符单列出来拦：把 brief 里那一行原样照抄的卡，去重之后只剩一个〈主题词〉，光报个数看不出为什么。`brief` 把这一行留在 front matter 块里由写卡的人填，并列出本仓库已有的标签（`KNOWN_CAP` 个封顶）——标签不收敛，反查就散成同义词。**`text_hash` 算之前抹掉开头里的 `tags` 行**（按整行抹：在第一行、最后一行时都不留下多余的换行）：只改标签不算改卡，老卡补一行标签不用重新盖戳、不在问题清单留行，九节的老卡也不因此要补两节；没有 `tags` 行的卡哈希与 0.3.11 一字不差（自检钉了常量），存量 `evidence.json` 不用重盖。只抹开头这一段里的，正文围栏里以 `tags:` 开头的行照旧算。盖过戳、没有 `tags` 行的卡与老骨架同类：新鲜、说明带 `TAG_NOTE`，`cards` 的说明列与合计行、`resolve`、体检的「知识卡片」行都带出来，warn 不 fail。（`evidence.py`、`brief.py`、`cards.py`、`doctor.py`）

**卡片索引是生成物，挂在 `cards --write` 上。** `knowledge/cards/index.md`（`INDEX_NAME`）：`card_index` 扫卡片目录里开头写着 `kind: feature_card` 的文件（与 `stray_cards` 同一个判法）→ `index_page` 一张一行（功能 id、标题、标签、从索引出发的相对链接，`md_path` 转义），文末「标签 → 卡片」反查（标签按码点排、卡片按路径排）。索引说的是盘上有什么，不看登记表：孤儿卡、放错位置的卡、还没盖戳的卡照列；问题清单、缺卡清单、索引自己不是卡；读不了的卡（不是 UTF-8、没有权限）标签取不出，认得出是卡的只列位置。`write_index` 在 `cards --write` 的收尾（没有登记表时的 `--write` 也重写）：卡片新增、修改之后索引必须跟上，不靠 agent 记得；没有卡就删，与缺卡清单同一条规矩。`index_stale` 只报不拦——空跑一行、`--json` 的 `index_stale`、体检的「卡片索引」行（warn，药方 `cards --write`）；什么时候会落后：卡片手挪、手删、改了开头的标签没跑 `--write`，索引被手改。索引不进 `.openwikiignore`：它是知识导航，叙事页可以指向它，卡片本身的改动本来就算 changed path。手删了卡没重写，索引里留着死链，由体检的链接检查报 FAIL（与 `knowledge/README.md` 同一行为），文档里写明手删之后要跑一次 `--write`。（`cards.py`、`evidence.py`、`doctor.py`）

**卡片状态把失效的入口索引页链接算进去。** 卡片开头「入口索引页」那行是不带行号的链接，不是证据，指纹管不到：索引页改名、合并之后（引擎的规则变了，或代码重构了）卡片照样「新鲜」，从前只有体检的链接检查报（芋道 3 张卡 5 处死链挂了一轮）。`evidence.dead_page_links` 找指向 `knowledge/entries/` 而页面不存在的链接：盖过戳的卡报「过期」、说明里点名是哪个（改指链接再盖戳即可，不用整卡重写）；没盖戳的报「待盖戳」、证据表给空，`--write` 不给它盖——盖了就是一张永远「新鲜」的坏链卡。围栏里的、指向别处的、外部链接不管。（`evidence.py`、`cards.py`）

**指向已挪走索引页的链接由 `--write` 自己改指。** `entries --write` 把消失的页 → 入口挪去的页记进 `entries.json` 的 `page_moves`（`moved_pages` 只认三种：同一文件同一处理函数换了页，触发词一点没变，或契约接口的页挪到了实现类的页——`DeptApi.md` → `DeptApiImpl.md`，页名正好差一个 `Impl` 后缀、每个方法名都在实现类的页上找得到（端点从契约接口改记到实现类的那一轮路由的写法也变了，前两种都对不上）；散到几页的、同名的实现在几页里的、路由也变了的不猜；`chain_moves` 接上以前的记录：A→B 之后 B 又挪到 C，A 直接指到 C，目标页没了的丢掉，条数不会越积越多）。`inspect` 里旧页都对得到新页的卡不算过期：状态照证据指纹算（新鲜就还是新鲜，行号漂移照常修），说明里只说 `--write 自动改指`；`--write` 先 `evidence.relink_pages` 再 `apply_drift`、重记指纹——引擎改的不算人动过，盖过戳没动的九节老卡不用为了改链接补第 10、11 节。链接文字等于旧页文件名的一起换成新页的，别的文字、锚点、围栏里的都不动。对不到新页的才「过期」要人手改，体检的链接检查也给这句话。以前这里是个死结：老卡改一个链接就成了「开头不对」。（`entries.py`、`evidence.py`、`cards.py`）

**后加的两节不拦老卡。** 第 10 节「关联系统接口」、第 11 节「中间件与应用场景」是后加的（`SECTIONS` 九节→十一节，`templates/card.md` 同步；自检拿 `lost_sections` 核模板骨架与 `SECTIONS` 对得上）。老骨架的卡——`evidence.json` 里有记录、正文哈希对得上——只认前 `OLD_COUNT` 节：状态照旧「新鲜」、退出码不变，说明里提醒「老骨架：缺第 10 节 …」（`cards` 的说明列与合计行、`resolve`、体检的「知识卡片」行都带出来；体检与缺卡同类，warn 不 fail）。放宽的依据只能是「记录里的正文哈希对得上」：没盖过、改过（哪怕一个字、只改一条链接）、`evidence.json` 丢了或坏了的卡都照新骨架——缺后两节就是「开头不对」。不能挪进 `--write` 按「这一轮盖过」判：漂移与 heal 都会在新鲜的卡上重盖，老卡修一次行号就会被要求补节。连带两处：`--json` 里新鲜的卡从此可能带 `note`；`cards` 的说明列把提醒与行号漂移拼在一起（原来有说明就不显示漂移，而 `--write` 会改这张卡，得让人看见）。`evidence.json` 丢了的时候用 `cards --write --legacy` 恢复：`inspect(legacy=True)` 把缺后两节的九节卡按老骨架对待，盖得了戳、盖完照常提醒补两节；默认不开——开到底的话新写的卡漏了两节也盖得上。收尾行说的是「这次盖了几张；其中缺后两节的九节卡是按老骨架盖的」：这个开关出场的场景里十一节的卡也一起重盖，不能把这次盖的全说成缺后两节的。`lost_sections` 按出现顺序核、围栏里的标题不算有：两节贴反、只把标题贴进代码块示例的，都还算缺；贴反了的另起一句点明是谁排到了谁后面（`_scan_sections`、`_misplaced`、`_sections_note`），不混进「标题没照模板」那一句——只说「第 3 节 不对」，第 3 节明明在、标题也对，作者去查一无所获；盖过戳的老卡后两节排到第 9 节前面时也不说「缺」。老骨架的合计（`cards` 的合计行、体检）只数说明以「老骨架」开头的卡：新鲜的卡还会带「节排反了」的说明，按「新鲜且带说明」数会把它说成「缺第 10、11 节」。只缺后两节的卡报「开头不对」时，说明里带一句 `cards --write --legacy` 这条恢复路（`LEGACY_HINT`；只缺一节的也只说「补上缺的节」，不说「补上这两节」——照字面做会重复补一节）：`resolve`、体检调 `inspect` 不带这个开关，以前只叫人补两节，写卡 agent 会去重写一张没病的卡。（`evidence.py`、`cards.py`、`doctor.py`）

**`cards --by package|route` 出规则草案。** 没有登记表时不必只看「一页一功能」的兜底：`package` 按「模块 × 域」（模块短名去掉全体后端模块共有的前缀、以及有同名兄弟才有的 `-server`/`-api` 后缀；不同路径下的同名模块——`a/core` 与 `b/core`——短名带父目录，剥后缀会与真实模块撞名的——`svc` 与 `svc-server`——不剥），`route` 按路由路径的前两段；前端按 `views/<一级>/<二级>`，认不出路由的（trigger 是文件路径、单段路由）与 `pages/**`、`app/**` 这类布局退到页面文件路径的目录段，不再全并进一个 `fe-shell`；中文目录折成连字符后撞名的（`fe-订单管理-list` 与 `fe-用户中心-list` 都折成 `fe-list`）加短哈希拆开；前端档不叫 `frontend` 时按「这一档的入口多半是页面文件（.vue/.tsx/.jsx）」推导（`_fe_tiers`），不静默走后端分支。每个功能带它装了哪些控制器类，切错了能看见。草案盖全部档，`tiers` 列全 `wiki.json` 的档——沿用默认提议的「只写第一档」的话，别的档的入口没归功能也不报。OpenWiki 说明里的模块按一级目录归并、忽略项只写本仓库自己加的、`manual` 写成「手工登记的入口」。（`cards.py`、`render.py`）

**补注与清单都有上限。** 缺卡清单的「入口」列每个功能最多 5 个名字、其余写「共 N 条」；`cards` 的缺卡行超过 12 张就不再逐行打印（有卡的和有毛病的照旧逐行）；默认提议最多 40 行；`stack` 的「没归角色的文件」按模块只列前 8 个。几百个功能、几十个模块的仓库里，这些本来会是一两千行的输出。（`cards.py`、`stacks.py`）

### 4.5 索引页与调用链（`pages` / `codegraph`）


**调用边按可信度分两层。** CodeGraph 给每条 `calls` 边带 `metadata.confidence`（0.9 / 0.65 / 0.4…）与 `provenance`（`heuristic` = 索引器合成的结构分派，如 `interface-impl`、同文件 `vue-handler`、`jsx-render`、`pinia-store`、`mybatis-java-xml`、`spring-event`）。装图时 `Graph.calls` 只收可信的：置信度读得出且不低于 `STRONG`（0.9）并讲得通——同一个文件、同一个工程（顶层目录）、或者 Java / Kotlin 调用方文件里提到过被调方所在的类（或它祖先：按包限定的导入、同包含默认包、往上一层工程里任何一个类型的祖先——接收方的类型常从泛型里推出来；导入语句只认顶格的，缩进写的多半在文本块、字符串里；名字贴着汉字注释也算提到（ASCII 名字不把汉字当名字字符），名字本身含汉字的仍按整词比；通配导入在非标准目录布局下按「所在目录 = 包路径」兜底；读不了调用方文件时一律当讲得通）——或者属于结构性的 `heuristic` 分派（指向 `route` 伪节点、`callback`/`event-emitter` 按名盲连、跨文件 `vue-handler` 都不进可信层）。老版本的 CodeGraph 建的索引没有 `metadata` 列，边上没有置信度可看：这时照老的规矩，讲得通就信——不然换上这版引擎，调用链一夜全空、退出码还是 0；只有 `heuristic` 的分派边例外，照样信：调用方文件里不会出现实现类的名字，按讲得通判必被拒，没有 `metadata` 也分不出按名盲连的，只能都信。其余的进 `calls_weak`：索引页的调用链只列可信的，弱边单独一行「按名字推断、待核」；`brief` 的上游调用点跟 `callers` 走（可信）。多模块仓库里同名方法成百上千（`get`、`create`、`convertList`），不分层的话一页「深层可达」里近半是别的模块的同名方法。注解两源合并：`annotated_nodes` 与 `decorates_of` 在装图的同一个只读事务里一起读 `unresolved_refs(decorates)`（外部注解）与 `edges(decorates)`（解析成功的仓库自定义注解），统一按最后一段简名归一。（`codegraph.py`、`pages.py`）

**索引页慢在「这个文件是不是测试」。** 每页几千条调用边都要问一遍，`is_test` 按路径缓存，各页共用。（`pages.py`）

**索引页的处理方法列名字在前。** `名字（签名）`：光给签名的话 Go 页整列都是 `(w http.ResponseWriter, …)`，认不出是哪个函数。（`pages.py`）

### 4.6 接线与体检（`render` / `doctor`）


**接线文件原样读、只动标记块。** `AGENTS.md` 这些文件是别人的，写回去时行尾要原样：CRLF 的文件接线之后还是 CRLF（新加的块跟着用它的行尾；`util.eol_of` 按多数行算，LF 为主混了一行 CRLF 的算 LF，CRLF 为主、末行被 LF 工具追加过的算 CRLF）。`AGENTS.md` 里有 start 标记却找不到它后面的 end 标记（被手改坏了）时报错、退出码 3，不追加第二份——那样页面上会有两张路由表，而且每次刷新都留着第一份的陈旧内容；start 之前出现过 end 标记的原文（文档里引用了它）不算。标记只认独占一行、在围栏外的（`render.unfenced_find`）：正文里、行内代码里提到标记原文的不算——路由块上下方用行内代码写一句「路由块是 `<!-- … -->` 到 `<!-- … -->`」既不会被当成要替换的那块，也不会被当成「第二处」；第二处 start 同样只认独占一行的，两段完整路由块拼在一起才拒绝。文件尾还开着围栏时（路由块上方的 ``` 或 ~~~ 没闭合，真块被围栏吞了）认不出标记在哪，这时追加的第二段也会落进围栏：`render` 报错、退出码 3、一个字不写（原先走「没有标记就追加」，每跑一遍多一整段），`doctor` 记失败项、写明先补围栏，不开「缺路由块」那张兑现不了的药方（`util.open_fence`）。doctor 对路由块用同一条判定：有 start 没 end 记失败项，不报 ok 再开一张兑现不了的药方。`CLAUDE.md` 的指针只认 `@AGENTS.md` 独占一行、且不在 ``` 围栏里（`util.agents_pointer`；只按真换行分行，只有 CR 的也认），render 与 doctor 用同一个判定：体检提醒了缺指针，`render --write` 就补得上——标记独占一行、在围栏外的那一节还在、只是指针行被手删的，只把这一行补回标记后面（`util.bare_line`），不再追加一节；标记只在围栏里当示例的，指针落到文末新追加的一节，不往围栏里插。围栏按长度配对、按字符配对（`util.fence_state`，正数是反引号围栏、负数是波浪线围栏；体检查链接、卡片的证据链接是同一条规矩）：``` 开的只能用 ``` 关、~~~ 开的只能用 ~~~ 关。四反引号块里引着 ``` 示例的，按「每行一翻」的老写法，块后面的标记行会被当成「那一节还在」，指针被补进围栏里——体检照样说缺，每跑一次 render 多补一行。体检比对路由块内容时两边先统一行尾（`util.to_lf`）：CRLF 的 AGENTS.md 里块是 render 按 CRLF 写的、模板读出来是 LF，不统一就永远「不一致」，`render --write` 又修不掉。接线文件（`AGENTS.md`、`CLAUDE.md`、`.gitignore`）读不了时 render 停下，doctor 报「读不了」失败项、照 `read_exact` 的原话写明是「不是 UTF-8」还是「没有读权限」；`.openwikiignore`、`openwiki/INSTRUCTIONS.md` 第一行的抬头被用户改过时同样归用户：render 不去读，它们是什么编码都不该拦住接线。（`render.py`、`doctor.py`、`util.read_exact`）

**冷启动没有 CLAUDE.md 时 `render --write --claude-md` 建一个**只含 `@AGENTS.md` 指针的：Claude Code 只读 CLAUDE.md，没有它就不会加载 AGENTS.md 的路由块。`doctor` 对「有路由块、没有 CLAUDE.md」提醒。（`render.py`、`doctor.py`）

**三个生成物第一行还是 kw 写的抬头，就跟着配置走。** `.openwikiignore`、`openwiki/INSTRUCTIONS.md`、`knowledge/README.md` 以前「建过一次就归用户」（README 则是无条件重生成）：`wiki.json` 里新加的忽略项永远传不到 OpenWiki（`.openwikiignore` 是它唯一的忽略清单）。现在只看第一行：与 `render.KW_HEADS` 里登记的抬头逐字相同（BOM、行尾空白不算）才归 kw，每次重生成（只读第一行来认抬头，按字节比内容，读不出编码也归用户）；用户改过第一行——哪怕只改了后半——或自己维护的文件恰好以同一抬头开头，就归用户，`render` 不读、不动、如实报「归用户维护、没动 N 个」。模板抬头的措辞改了，把新写法加进 `KW_HEADS`、旧写法留着：存量仓库里还是旧抬头的生成物才认得出来；新写法没登记时 `plan_render` 当场报错（重生成一次之后它就不在表里、被判成归用户，从此不再更新），自检也核三个模板的第一行都在表里。不用前缀匹配：用户只在第一行后半补了一句、或自己维护的文件恰好以同一抬头开头，都会被整份覆盖。`knowledge/README.md` 是走查页的目录：走查页增删、改了开头的「是什么 / 交付坐标」之后没重跑 render 就提醒（链接检查只抓得到被删的那一篇）；走查页是 CRLF 存的也取得出干净的值——行尾先统一，否则值带着回车进单元格，把表格行撑断。`doctor` 用 `plan_render(…, wiring=False)` 只算这三个文件的新内容：AGENTS.md 的路由块坏了，不该把它们的漂移行一起吞掉；模板出错（`KwError`）时报「接线文件渲染」失败项。三个文件读不了时如实提醒、不比对。（`render.py`、`doctor.py`）

**Makefile 里不写本机绝对路径。** 技能装在家目录下时 `KW ?= $(HOME)/…`，别的机器、别的用户名也能用；装在家目录之外才写绝对路径。（`render._kw_make_ref`）

**INSTRUCTIONS 的模块清单按忽略项过滤。** `render.code_areas`：`wiki.json` 的 `modules` 是 `stack --write` 那一刻的快照，照抄会把已忽略的脚手架、没代码的配置包列进 OpenWiki 的目标——只留按 `ignore_globs` 过滤后还有代码文件的模块。代码文件 = 模板层认的语言（`lang_of`），或扩展名在仓库所用栈的 `entry_exts` 里——只有迁移、proto 的模块也有入口、也进候选主题行，不能光从这一行掉出去；`modules` 写成字符串也认（与 `util.module_of` 同一口径）。候选主题行 `topic_lines`：入口多的在前，根模块显示成「（仓库根）」。（`render.py`）

**体检的「仓库根」问的是用户指的目录。** `cmd_doctor` 先把 `--repo` 上升到 git 顶层再体检，所以要把原路径传给 `doctor(at=…)`——拿上升后的根去比，这项永远通过，在子目录里跑也报 ok。是不是根由 `git rev-parse --show-prefix` 说了算（在顶层是空的）：拿路径字符串硬比，macOS 上大小写敲得不一样就误报。（`doctor.py`）

**`.gitignore` 里有没有这一项，认等价写法。** `/.codegraph/`、`**/.codegraph/`、`**/.codegraph/**`、`.codegraph/**/`、`.codegraph/`、`.codegraph` 是同一项；不然体检报假提醒、`render` 再追加一行语义相同的。（`util.gitignored`）

**体检的三张新药方。** 路由块在而它指向的层（`knowledge/entries/`、`openwiki/`）不在 → 「AGENTS.md 指向不存在的层」：删过一半的仓库里，新会话照着 AGENTS.md 走会被指到空处。`openwiki/` 这一半分两种：目录整个没了才算悬空——render 写路由块时一定写出 `openwiki/INSTRUCTIONS.md`，看路由块就知道是之后被删的；只认 OpenWiki 自己写进 AGENTS.md 的块（`<!-- OPENWIKI:START -->`）来作证的话，手粘的路由块、OpenWiki 改了标记写法，这一半永远不响。目录还在却一页都没有，是引导流程走到接线、还没 init 的样子，不算悬空，要那个块来作证。仓库里有 OpenWiki 的定时工作流而托管不在 GitHub → 提醒删掉：`openwiki_begin` 一 init 就写它，不管仓库托管在哪。名称列按显示宽度对齐（复用 `stacks.pad`）、列宽跟最长的一行走。（`doctor.py`）

**体检不能自己先崩。** doctor 是来报告坏状态的：它读的状态文件读不了（没有读权限、该是文件的地方是目录）或被手改坏形状时，要照实报一行，不能裸栈退出——退出码 1 还和「体检有失败项」撞在一起，脚本分不出。读 JSON 的加载器（`load_config`、`load_registry`、`load_evidence`）把 `OSError` 包成 `KwError`（下游只认 `KwError`），其余各处捕 `(OSError, ValueError)`。`manifest.json` 的 `files` 得是路径列表：缺了、写成字符串、混进数字都报失败并让人 `template --write`（以前混进数字是 `Path / r` 的 TypeError，缺了键反而报 ok「0 个产物」）；`template --write` 读旧清单时跳过非字符串的条目——体检开的药方，不能反过来被它绊倒。`.mcp.json` 的 `mcpServers` 不是对象时当作没接。目录本身不可读不在此列：Python 3.12 的 `Path.exists()` 自己会抛 `PermissionError`。（`doctor.py`、`util.py`、`cards.py`、`evidence.py`、`stale.py`、`template.py`）

**链接检查的认法跟 GitHub 走。** ⓪ 与证据解析同一条规矩：带 `//` 的才是外部地址（`evidence._external`）——像协议开头、带 `#L` 行号的证据链接目标不存在就照报坏链（其余像协议开头的 `mailto:` 照旧当外部地址跳过）；解码后的目标越出仓库的不去探（`evidence._outside`），探了就能拿一个页面探仓库外有没有某个文件。以前这里按「像协议开头」一律跳过，卡片说证据链接指空、体检却说这页干净。① 目标里成对的括号是路径的一部分：`LINK_RE` 以前截在第一个 `)`，`[a](订单(新).md)` 被当成目标 `订单(新`，体检误报「目标不存在」（硬失败），而 GitHub 上这个链接点得开——现在裸 `(` 不进第一段、括号只成对进（CommonMark 口径：括号不成对的本来就不是链接），只认一层，嵌套的 `a(b(c)).md` 照旧截断。② 链接文字是一张图（`[![徽章](b.svg)](page.md)`）：以前被当成「文字是 `![徽章`、目标是 `b.svg`」的链接，报的是图的路径，真正的目标没人查；现在 `LINK_RE` 不收以 `![` 起头的文字，`IMG_LINK_RE` 查外层的目标，图本身与纯图片一样不查。③ 同页锚点 `[x](#小节)` 以前不查（判定里要求有路径）；现在目标就是本页，标题按目标页读一次、缓存着比（本页的目录会指向同一页几十次）。④ 标题除了 ATX（`## X`）也认 setext（正文行 + 下一行 `===` / `---`，GitHub 两种都生成锚点）；围栏里的不算，YAML front matter（OpenWiki 的页都带）整个跳过——收尾那道 `---` 不是下划线。（`doctor.py`）

### 4.7 叙事层保鲜（`stale`）


**叙事层指纹两种都比。** OpenWiki 的证据有 `repo-file-v1`（整文件 sha256）与 `repo-lines-v1`（行段）两种，后者在真实仓库里占八成——只认前者等于 `stale` 基本是盲的。两种都按 OpenWiki 自己的 `resolver.js` / `resource.js` 口径：按 UTF-8 读、BOM 留着、解不了的字节换成替换字符（`repo-file-v1` 用增量解码器按 1MB 分块算，既不把大文件整读进内存，对 GBK / Latin-1 源文件也与 OpenWiki 同哈希）。`repo-lines-v1:sha256:<整段原文的哈希>:<base64url 的元数据>`：base64url **不补 `=`**（先补位才解得开，解码用 urlsafe 那一个），元数据严格校验 7 个字段（`selectedLineCount` 为 `1..MAX_SAFE_INTEGER` 整数、前后上下文行数 `0..3`、四个 64 位小写哈希），不合规判过期。每行连着自己的换行符（CRLF 的 `\r` 算在行里——换行符变了就是过期，OpenWiki 本体同样判），结尾的换行不多出一行，没有换行符的末行也不补。原地：`#L` 跨度与 `selectedLineCount` 一致且整段原文哈希对得上就是新鲜（行段外面的上下文行改了不算过期）；对不上就在文件里按 `selectedLineCount` 找原文搬到了哪——首行、末行与整段原文全文唯一命中即新鲜（行号漂移、上下文改了、或资源跨度写短都不算过期），多处命中再用前后上下文消歧，恰有一处对上才算新鲜，歧义或找不到都是过期。资源 URI 先按 `#` 拆路径与跨度再严格百分号解码（含字面 `#` 的文件名由 OpenWiki 编成 `%23`，不误拆），跨度只认 `L<正整数>[-L<正整数>]`（不含前导零、禁止 `end < start` 与超安全整数，也不让超长数字触发 `int()` 裸崩），带跨度却配 `repo-file-v1` 计入 `unsupported`；`resource` 缺失或非字符串、越界路径（复用 `evidence._outside`，盖住 Windows `/x`、`\x`、盘符与归一后 `..`）、`.git/` 与 `openwiki/` 前缀、以及目标本身或父目录经过符号链接，一律不读并计入 `unsupported`（按页统计、文本点名）。（`stale.py`）

**叙事层建没建看页面，不看目录。** `render --write` 一跑就写出 `openwiki/INSTRUCTIONS.md`，光看目录在不在会把「一页都没生成」当成已建，`doctor` 与 `stale` 跟着说「没有过期页」。现在用 `os.walk(onerror=…)` 扫 `openwiki/`（不走会静默跳过读不了子目录的 `rglob`）：要有说明文件以外的页面、Claims、读不了的目录或上次更新的元数据才算存在；只有说明文件时报「里还没有页面」。claims 还在、`openwiki/<页>.md` 没了的页记进 `lost_pages`（退出码 1、体检记 warn）；反向的内容页还在、claims 丢了的记进 `missing_claims`（排除 OpenWiki 保留导航页 `index.md` / `log.md` / `INSTRUCTIONS.md`，退出码 1、体检记 warn）。`--repo` 指向不存在的目录或既不是 git 仓库又没有 `openwiki/` 的目录时直接报 `KwError`（退出码 3），不平静退 0。（`stale.py`、`doctor.py`）

**claims 坏了要点名，不能崩、也不能消失。** sidecar 的形状被手改坏（`claims` / `evidence` 不是列表、条目不是对象）以前直接穿出 `TypeError`：`stale` 与 `doctor`（裸调 `openwiki_stale`）一起裸崩，退出码 1 还与「有过期页」撞车。读不了、不是 JSON、形状坏了的 claims 记进 `bad_claims`，文本与 `--json`（含每页的 `unsupported` / `bad` 字段）都点名；坏条目旁边的好证据照比。claims、`.last-update.json`、`.page-manifest.json` 全部按 `utf-8-sig` 读，Windows 编辑器存出的 BOM 不会把状态降级成「未知」或清空 `heads`。`.claims` 下读不了的目录与符号链接目录（`os.walk` 默认不进，不会响 `onerror`）都记进 `bad_claims`。这几类（`bad_claims`、`missing_claims`、`unsupported`）照样与「有过期页」分开报，但退出码同为 1（`_uncompared`）：输出文字说了不能当成没过期，靠退出码判断的脚本（体检、CI）也读不出「叙事层不用动」。处置不同——这类该修的是文件本身，未必是重跑 openwiki，refresh 的规矩是先修文件再重跑、修不了由用户定。（`stale.py`、`doctor.py`）

**算不出就说算不出。** 「上次更新之后改过什么」有四种算不出，各有一句、都让人逐页对着现状核：缺少或损坏的 `.page-manifest.json`（`heads` 为空）；`gitHead` 不是提交号；是提交号而 git 认不出（浅克隆、提交被重写后回收、不是 commit 对象、git 出错或超 120 秒——`changed_since` 先用 `git rev-parse --disambiguate` 绕开 hex 命名的同名 tag/分支再查 `cat-file -t == commit`）；各页写定在多个提交上（没有统一基线）。`untracked_files` 列不出来给 `None`，不与「没有未跟踪的文件」混为一谈（`changed_since` 因此也给 `None`，走上面的「算不出」）。两条 git 命令都带 `-z` 按 NUL 切并按 `surrogateescape` 解码：带换行或非 UTF-8 字节的文件名保住磁盘原路径、`ignore_globs` 匹配得上，终端打印时安全替换不可编码字符。`.last-update.json` 的值是 `null`（半截写盘）时写「未知」，不打出字面的 `None`。（`stale.py`、`doctor.py`、`util.py`）

**stale 点名「上次更新之后改过什么」。** `.page-manifest.json` 里各页的 `gitHead` 全部一致时，`changed_since` 用 `git diff --name-only` 加未跟踪文件算出之后动过的源文件（不含 `openwiki/`、`knowledge/`，精确排除 `.openwikiignore`、OpenWiki 写的定时工作流 `.github/workflows/openwiki-update.yml` 与 `render` 写的接线文件 `WIRED`——不误滤 `.bak` / `.orig`；也不含 `wiki.json` 的 `ignore_globs` 与默认忽略项盖住的文件，输出文案明确列出默认忽略项）。`gitHead` 只认提交对象：这个文件随仓库提交，原样传给 git 的话以 `-` 开头的内容会被当成选项（`--output=路径` 能写文件），hex 命名的 ref 也会劫持缩写提交号。——证据指纹没变的页，语义也可能过期，写页的人要知道对着什么核。没盖戳的卡链接指空时状态是「待盖戳」、毛病写进说明，不说「过期」——它没有可过的指纹；这时证据表给空，`cards --write` 靠它知道不给这张盖戳：盖了，假指纹进了 `evidence.json`，下一遍就成了「过期」，还在问题清单里留一行待补。（`stale.py`、`render.py`、`evidence.py`、`cards.py`）

### 4.8 配置与底层（`util`）


**入口索引读坏了就是读坏了。** `util.entry_groups` 按 `GROUP_SHAPE` / `ENTRY_SHAPE` 校验：组与入口的每个键都在、类型也对（`cmd_entries` 写的就是这些）。下游各命令都是直接下标取，手改瘦身过的文件在这里拦下、抛 `KwError`，各命令给一句话，doctor 记失败项、不再同时提醒「0 条入口」或让人去跑 `pages --write`。各处开的药方都是「先运行 `kw.py entries --write` 重生成」，所以这条命令自己不能被坏文件绊倒：上次的索引读不了就当没有、直接重建。形状齐全但 `entries` 为空的组也拒——`build_page` 会取第一条入口，空组越界。索引页只写 `knowledge/entries/` 之下：手改过的 `page` 指向别的文件（`AGENTS.md`）时 `pages --write` 先全查、一个字节不动，和卡片的越界闸同款。（`util.py`、`doctor.py`、`entries.py`、`pages.py`）

**wiki.json 的形状在读的时候核。** 下游各命令都是直接下标取、当列表用：`tiers` 写成 `["frontend"]`、列表清成 `null`（`"ignore_globs": null`）会让 entries / pages / template 裸崩出堆栈。`util.load_config` 把 `ignore_globs`、`stacks`、`modules`、`tiers`、`roles`、`extra_entries` 的形状核一遍，不对就一句话说清哪个键该是什么样（退出码 3）；`tiers` 的 `match` 写成单个 glob 也认，读进来归成列表，缺了或是空列表就报错（这样的档永远匹配不上，放行就静默全归兜底档）；`tiers` 的项必须有非空的 `id`——放行漏 id 的项，`tier_of` 会归进兜底的 `misc` 而 `tier_ids` 算出 `None`，入口目录与卡片目录各处对不上。`entry_groups` 同一条口径：`groups` 键被手改删掉的入口索引不静默当空表，照样给「重生成」那句话——空表会让体检开「补栈识别」的错药方。体检给坏配置记一项失败（别的命令都因此退出，体检不能只说 ok）；体检与 resolve 从 `cards.tier_ids` 拿档的 id，配置在却读不出时它抛 `KwError`（档名核不了要报成「先修配置」，不能记成「登记表写错」）；`existing_config` 把 `KwError` 吞成空配置，所以 `stack`——修复的入口——不被坏配置挡在门外。（`util.py`、`stacks.py`、`doctor.py`）

**git 仓库里代码全集走 `git ls-files`。** `util.repo_files` 曾把 `rev-parse --show-toplevel` 的输出原样（带结尾换行）传给 `git -C`，`ls-files` 必败而 stderr 被吞，于是所有 git 仓库都静默退回 `os.walk`：被 `.gitignore` 忽略的构建产物、`.env` 全进了代码全集，文件数与模块表跟着虚高，没入库的 `dist/` 也被当成「入库生成物目录」。现在先 `strip()`；目录遍历只留给不是 git 仓库的目录。是 git 仓库而 `ls-files` 失败（git 出错、大仓库超过 120 秒）时报一句话，不退回 `os.walk`：按目录遍历的范围与 git 的不同（被忽略的产物算进来），`--write` 会照另一个范围重写整份索引，下一次又换回来。唯一例外是体检：`doctor` 里这一处调用包了 try，失败只把「索引与文件对得上」记成一项 warn——体检的职责是给出全貌，不能自己先崩。同理「登记表写错」一项在入口索引缺失或为空时不报：每条入口都「认不出」是索引的事。（`util.py`、`doctor.py`）

**托管方只看主机名，但镜像域名也要认。** `util.host_key` 按两种写法取主机名：带协议的取 `//` 之后、第一个 `/ ? #` 之前的授权段（去掉用户信息与端口，所以路径里的 `@` 不在其中）；scp 写法取「用户@」之后、`:` 之前，不带用户名的 `github.com:o/r.git` 也取得到，本地路径取不到。主机名按 `.` 拆开后，有一段等于 key（`git@ssh.github.com`），或是 key 带一串数字的镜像域名（`gitee199.com`），就算该托管方。只在整条地址里找字样不行——`git@github.com:acme/gitee-mirror.git` 会被当成 gitee；只认「等于 key 的那一段」也不行——`gitee199.com` 会掉成 other，用户真实的远端就是它。（`util.py`）

**读文件有上限，只在默认上限上提醒。** `util.read_text` 默认最多读 4MB（`READ_CAP`）。按行号取内容的调用方（索引页、模板、卡片的行段指纹）在超过 4MB 的文件上，后半截的行号会全错，所以读到了默认上限就往 stderr 提醒一次，单位由 `_size` 写（4MB、8KB）——不能按整除取 MB，上限不到 1MB 时会写成「超过 0MB」。显式给了 `cap` 的调用方不提醒：多数本来就只要开头（认生成标记、认栈、看卡片抬头各读前 8KB / 4KB），源文件比 8KB 长是常态，见文件就喊的话，真实仓库 `stack` 空跑一次要刷 299 行；brief 的全文搜索也显式传 `SCAN_CAP`（等于 4MB 上限）换静默——它要的是文件的前 4MB 而不是开头，真在意超大文件的后半截再升级成分段搜。`Graph._source` 按默认上限读源文件，走同一个截断（`cut_utf8`）：刀口落在多字节字符中间时整只丢掉末尾字符，与 `file_lines` 看到的最后一个字符一致。（`util.py`、`brief.py`、`codegraph.py`）

**KW_VERSION 记在产物里，doctor 拿它比对。** `entries.json`、`manifest.json`、入口索引页的 `generated_by` 都带 `kw_version`；生成物的格式或规则变了就升 `KW_VERSION`——`doctor` 报「引擎版本」，点名重生成。0.2.0 之前的几轮改版（入口索引分层、角色模板、登记表）都没升过号，旧产物认不出新旧，0.2.0 起才算数。0.3.0：角色模板改成「每种声明登记 top 3 + 占位符」。0.3.1：登记的几处修正（单行体与同一行上的多段声明只取自己那一段、泛型默认值、泛型 / 带注解主构造的参数表、Python 的 `//`、同一行的测试模块）与注册处前缀的认法变了——0.3.0 写的入口索引与模板要重生成一遍。0.3.4：覆写只认祖先的抽象成员、只看类自己的成员，入口会少几条（芋道 IoT 的轮询调度器 6 条 → 1 条）；映射注解下面跟着 `@Parameters({ … })` 的契约方法，注解块收全了，实现类上多出入口（芋道 39 个）。0.3.7：模板报告的口径变了——过期节点查同类的全部文件，出不了模板的源文件、超过读入上限的文件、不在清单里的模板各自单列，覆盖数按文件去重，只有标题的补注键不算一条，控制台与 README 取同一份报告；0.3.6 写的模板与 README 要重生成一遍。0.3.8：角色认定改了——选代表时收 Java 方法的注解、record 节点带文件路径、Lombok 生成的成员不算声明、`suffix` 改成「以它结尾」、Kotlin 的 `enum class` 与主构造参数认得对——代表文件会换人：芋道克隆 312 份模板里 92 份换了代表、164 份内容有变，0.3.7 写的模板要重生成一遍。0.3.9：源码扫描的词法收成一套并补全（Rust 的原始串、跨行字符串、嵌套的块注释，Python 的 `'''`，JS 模板串的嵌套与「属性名叫关键字」的正则判定，Go 反引号串里的反斜杠），声明块的回扫重写（折行注解、注解括号里的注释、注解与声明同行，括号只数字符串外），注解原文与说明的取法修正；相对 0.3.8：芋道克隆上入口索引、索引页、模板逐字节不变，别的仓库的模板、入口触发表、说明可能变，升完各层重生成一遍。0.3.10：第二次、第三次复审的回修（清单在 `docs/code-review/`）——注解处理器生成成员的判定只对 Java / Kotlin 做（别的语言单行又没有括号的函数节点是真声明），老索引（只有 `provenance` 列）里 heuristic 的分派边照样进调用链，`.vue` 按块认脚本块、单行模板串里的 `import … from` 不算导入来源，声明头只取代码（注释里提到的类名不再当成父接口），长注解块、长文本块、第 1 行带 BOM 的源码收得全，record / object 的类体按顶层 `{` 算，`.nvue` 进前端共识；相对 0.3.9：芋道克隆上入口索引、索引页逐字节不变，312 份模板里 1 份换了代表（store），step-by-step 有 1036 个 protobuf 生成类的父接口少了一个假的；0.3.9 写的模板要重生成一遍。0.3.11：第四次复审的回修（清单在 `docs/code-review/`）——分隔线的认法改对（`── 小标题 ──` 两侧各两个线字符的又是分隔线，不再被当成说明），`/** 说明 **/` 收尾不多一个 `*`，包在 `useCallback(…)` 里的箭头函数取得到写在语句上方的 JSDoc，注解数组的最后一个元素与 `})` 同行时注解块不丢，Kotlin 没有体的类型声明不把别的类的继承记到自己头上，`NOTES.md` 里漏了空行的别的二级标题仍是节头（往后再看一行），JS 正则不跨行，`.vue` 的顶格只认第 0 列，含汉字的名字按整词比，`_source` 的截断刀口不劈开多字节字符，`stale` 的输出不怕非 UTF-8 文件名，`code_chars` 真按 8 行一段算；相对 0.3.10：芋道两个克隆与 step-by-step 的入口索引、索引页、模板逐字节不变（节点说明的变化都不落在登记进模板的声明上），别的仓库的模板里若有拿分隔线当说明的，重生成后会干净。`doctor` 取版本号先只看文件尾 4KB（`kw_version` 按字母序排在 `page_moves` 前面），尾窗没找见再整读兜底；整读的话入口索引一旦超过 4MB 就被 `read_text` 截掉，比对悄悄失效。0.3.12：卡片开头加 `tags`（新卡必填 2–5 个，老卡不拦只提醒；标签不进指纹，没有 `tags` 行的卡哈希不变），新增生成物 `knowledge/cards/index.md`（`cards --write` 重写，空跑与体检报它落后）；相对 0.3.11：入口索引、索引页、模板逐字节不变，三份接线模板（路由块、`knowledge/README.md`、OpenWiki 说明）各多一句指向索引，存量仓库 `render --write` 之后体检才不再提醒。（`util.py`、`doctor.py`）0.3.13：`knowledge/template/` 第一层留给人工维护的模板（仅人工）——`template --write` 在第一层只写 `README.md` 与 `manifest.json`，删除、空目录清理、「不在清单里」的点名都只看 `roles/`，README 多「目录规则」与「人工维护的模板（第一层）」两节；相对 0.3.12：模板逐字节不变，README 只多这两节与头部一句；接线模板 `templates/knowledge-README.md` 的 `template/` 一行改了口径（存量仓库 `render --write` 之后体检才不再提醒）。（`template.py`）0.3.14：Feign 契约的入口认到父接口与 default 方法——映射写在契约的父接口上时实现类的同名方法从祖先拿触发词，契约里带映射、实现类没覆写的 default 方法把入口挂在声明它的接口节点上（每个契约只记一次），不带斜杠的字面量补成 `/select`；相对 0.3.13：芋道 4292 → 4299 条入口（多的 7 条就是漏掉的那 7 个端点，其余逐条不变），多一页 `AdminUserApi.md`，模板一份没变。（`entries.py`）0.3.15：保鲜收成一条命令 `refresh`（空跑出影响预演：入口增减、移除的入口去哪了、页迁移、对登记表与卡片的影响；`--write` 依次重生成，会让登记表多出写错的写法时停下）；`entries.json` 多 `page_moves`，`cards --write` 据此自动改指卡片里指向已挪走索引页的链接（九节老卡不用补两节）；登记表可按 HTTP 路由引用入口，提议的写法一律带文件名；`source: override` 认仓库外的祖先（`external_members`，Flowable 监听器不用再手工登记）；相对 0.3.14：芋道 4299 → 4311 条入口（多的 12 条是 Flowable 监听器的回调），模板不变。（`cli.py`、`entries.py`、`cards.py`、`evidence.py`、`stacks.py`）0.3.16：复审回修（清单在 `docs/code-review/`）——页迁移与删除审计的触发词回退只对路由类的入口种类（cron 文本、祖先名+方法名会撞车，凭它认会把删掉的页错指到不相干的页），没有处理函数的入口改按文件本身对；删除审计分清「文件删掉了」与「入口删掉了或文件被忽略」；feign 祖先按广度认（同名方法近的声明优先）、忽略目录里的祖先不贡献触发词与 default 方法入口；嵌在别的类里的监听器类也认得出（`decl_supers` 允许缩进的声明）；`registry_impact` 不被手改坏的 `entries.json` 拦住（refresh 与单跑 `entries --write` 一样稳），refresh 的停止门比问题集不比总数（等量交换也停）、cards 步的汇总不再吞「缺卡 / 卡片索引落后」的提醒；卡片索引不覆盖手写的同名 `index.md`、位置单元格的链接文字转义竖线、自动改指写出的链接百分号编码、读不了的卡位置照列；brief 的标签建议池只收合规的；`resolve` 一个词只整读一遍 `page_moves`；`doctor` 的版本比对尾窗没找见时整读兜底、挪页提示说清只自动改功能卡；`manual_templates` 每一层都滤点文件；`external_members` 空对象合法（先什么都不收）。相对 0.3.15：正常仓库的入口索引、索引页、模板逐字节不变——变的是边角：撞车触发词的页迁移不再误记、忽略目录的 feign 祖先不再出入口、嵌套监听器多出入口。（`entries.py`、`cards.py`、`evidence.py`、`doctor.py`、`brief.py`、`resolve.py`、`template.py`、`stacks.py`、`roles.py`、`cli.py`）0.4.0：本体 + 依赖台账 + 卡片闭环 + 工作区与跨仓库 + 治理规则（P1–P6）——新增 `ontology/core.json`、`kw.py ontology`、`kw.py ledger`（含前端调后端 `fetches`、`belongs_to` 业务域、跨仓库 `elsewhere` 与 `--merge` 合并视图，`reach` 停在 `@FeignClient` 契约边界不穿进服务端实现写表）、`kw.py rules`（6 种内置规则 + `rules-baseline.json` 基线冻结，前 5 条纯读已提交 JSON 供 CI 无索引门禁）、`kw-workspace.json`（业务域、受控词表、跨仓库清单、`identity` 覆盖、规则参数）；`cards --write` 盖戳记台账切片摘要、索引追加「业务域 → 卡片」、`refresh --write` 链路改为 `entries → pages → template → render → ledger → cards`；`templates/agents-block.md` 与 `templates/knowledge-README.md` 新增台账与治理规则行（存量仓库 `render --write` 后体检不再提醒）。相对 0.3.16：入口索引、索引页、模板逐字节不变。（`ontology.py`、`ledger.py`、`workspace.py`、`rules.py`、`cards.py`、`evidence.py`、`brief.py`、`resolve.py`、`doctor.py`、`cli.py`、`stacks.py`、`roles.py`、`entries.py`、`scan.py`、`codegraph.py`、`util.py`）

**stack 读已有的 wiki.json。** 再跑 `stack` 时按它确认过的 `ignore_globs` 过滤——报出来的文件数、模块表、角色命中数才是之后各步看到的；`roles` 也计入命中数，且按 `existing_raw` 的原始解析取：配置形状坏了时，从前的预览不算用户的角色、落盘却留着，确认时看到的和写下去的不一样。`roles` 里有一条读不了的（`stack` 指着已删的栈、正则写错）也不挡报告：逐条读，坏的那条点名，好的照算；`--force` 原样留着坏的那条，所以写入结果里再点名一次——stack 是约定的修复入口（从前直接退出码 3、一个字不报）。读角色时 `extra_entries` 也按 `existing_raw` 带上：角色按 `entry_kind` 认仓库自己登记的入口种类时，`stack` 与 `template` 读的是同一份词表（从前 `stack` 只带 `modules` / `roles`，这种角色被当成坏的、命中被剔掉）。`--force` 只重建「扫出来的那几样」（栈、模块、忽略项、host），`tiers` / `roles` / `extra_entries` / `scan` / `suspect_ignore` / `call_depth` / `language` 原样保留——用户的裁决不该被重建冲掉（`suspect_ignore` 从前漏在保留清单外，核实过的「疑似漏识别」每重建一次就丢一次）；配置形状坏了（`existing_config` 给 `{}`）也一样保留：保留清单按 `existing_raw` 的原始解析取，不然 doctor 推荐的修复命令 `stack --write --force` 会静默丢光手改的键。`tiers` 写了列表（哪怕是空的 `[]`，「定了不分档」也是裁决）就算定过：重建时留着，不再替用户提议。`--json` 只输出、不落盘，与 `--write` 同用直接报错（从前打出 JSON、退出码 0，却一个字不写）。本地索引目录（`.codegraph` 等）一律进忽略、不看目录在不在——冷启动时 `.codegraph/` 到阶段 2 才建，而配置阶段 1 就写好了，等它出现再加就晚一步；`detect_generator_output` 按 `<包>/.openapi-generator/FILES` 清单认代码生成器的产物（目录名不叫 generated、文件头未必带标记，`detect_generated_dirs` 认不出）；包根自己的文件也算——openapi-generator 把 `pom.xml`、`runtime.ts` 列在包根，从前只看严格在包根之下的目录，它们留在代码全集里，生成的 `pom.xml` 还立出一个幻影模块——包根的文件全在清单里就整包写 `<包>/**`；已被默认项盖住的生成物目录不再单列；`*.gradle.kts` 是构建脚本不算 Kotlin 源码。「待确认」按需追加：界面端栈（登记表 `side: "client"`）与服务端栈同仓 → 提议 `tiers`（前端 = 只有界面端栈的模块；一个这样的模块都没有时给不出能用的提议——`match` 为空的写法读配置就报错——只提示按目录结构手写）；已有知识源（`.qoder/repowiki` 等）逐个提示处置；疑似脚手架 / PoC 的模块点名；没归角色的文件列最多的几处目录。（`stacks.py`）

### 4.9 本体（`ontology`）

**本体是数据，所有仓库共用一份。** `ontology/core.json` 声明台账概念（system、module、domain、feature、entry、contract、contract_method、topic、table、cache、external_system）、代码角色类（adapter_in、service、persistence、data、converter、client_out、worker、ui、config、bootstrap）、关系（关系名 → [起点概念, 终点概念]）、三种来源（extracted / inferred / declared）与规则种类。不上 OWL、推理器、图数据库：能干活的工业工具用的都是小 schema。`ontology.load` 读它并校验它自己的形状（关系的两端要是已声明的概念、三种来源都要有、规则种类不重复）；坏了是安装出了问题，抛一句话。（`ontology.py`）

**入口种类与角色靠 `concept` 绑到本体的一类。** `stacks/<栈>.json` 的每条入口规则、每个角色可以写 `"concept"`：入口种类绑台账概念——多数是 `entry` 再带一个 `channel`，启动类 `app_main` 绑 `system`、proto 服务绑 `contract`；角色绑代码角色类。引擎自己生成的 `page_file` 在 `ontology.ENGINE_BINDINGS` 里；`wiki.json` 的 `extra_entries` 与 `roles` 同样可以写。没写是合法的（绑定逐步补），`kw.py ontology` 把没绑的逐个点名；写了拼错，`stacks.load_registry` 与 `roles._role` 读进来就报一句话——悄悄放过去的话这类东西在台账里归不了类，也没人知道。同一种入口种类几个栈都绑了时先认出的栈说了算（`ontology.entry_binding`）。没写 `concept` 的角色，角色对象里不多这个键，产物与从前一字不差。（`stacks.py`、`roles.py`、`ontology.py`）

**通道只有绑到 `entry` 的才带。** 带了 `channel` 却绑在别的概念上，读进来就报：启动类没有通道。（`ontology.py`）

### 4.10 依赖台账（`ledger`）

**本体是 TBox，台账是 ABox。** `ontology/core.json` 说有哪些类东西、允许什么关系；`kw.py ledger` 把这个仓库里谁依赖谁按这套叫法算出来，落 `knowledge/ledger.json`（正本）与 `knowledge/ledger.md`（人读：概览、系统之间的调用、契约、主题、缓存、外部系统、数据表、前端调后端、跨仓库、业务域、没解出来的）。输入只有索引（调用边、成员、继承）、`entries.json`、`cards.json` 与源码文本，零 LLM。功能的边全是从登记表的功能出发算的，所以有索引、有登记表才出这一步；`refresh` 的链路里排在 `render` 之后、`cards` 之前。（`ledger.py`、`cli.py`）

**每个栈怎么认这些东西写在 `stacks/<栈>.json` 的 `facts` 里，是数据不是代码。** 引擎只有一个通用抽取器，配方怎么写见第 5 节；`stacks._norm_facts` 读登记表时校验形状，`rel` 必须是从 `feature` 指到该 `concept` 的关系。（`stacks.py`）

**事实一律读源码，索引只取结构和调用边。** 索引的注解表里没有 `@FeignClient`（带参数的多行注解），缓存注解也只收了一部分，所以契约、表名、主题、缓存都按 `scan.annot_block` / `annot_args` 读声明块原文。值是字面量就去引号，是常量引用解一层（与契约路由同一套 `entries._resolve`）；`entries.constant_value` 给了代码全集就还认 `import static a.b.C.NAME;` 和 import 点到的、名字不带 `Constants` 的类（芋道的 `RedisKeyConstants` 就是这两种写法，不认的话 32 处解不出来的值里 27 处是缓存名）；`import static a.b.C.*;` 之后的裸名也算——被星号导入的类里恰好一个定义了它才算它的，几个类都定义了同名常量不猜（`entries._widen`）。都不是（变量、方法调用、拼串）记成 `unresolved:<表达式>`，列进「没解出来的」，不猜。（`ledger.py`、`entries.py`）

**每条边带证据和来源。** 证据是 `[文件, 起, 止]`，最多三处，保持登记的次序——头一处是人最该去看的那一行，不按路径重排。来源两种：注解、字面量挂在功能自己的入口上（第 0 层）是 `extracted`；挂在沿调用边够到的方法上，归到这个功能名下是推出来的，是 `inferred`。读写表一律 `inferred`，读还是写是按方法名前缀分的。（`ledger.py`）

**功能的边从登记表的功能出发，沿可信调用边可达。** 入口处理函数是第 0 层，撞到的契约方法、挂着事实的方法都记到功能名下；功能自己的入口里「按契约应答」的（`source` 以 `feign` 结尾）是 `provides`。可达是台账自己的 `reach`，与 `Graph.closure` 差一处：接口方法 → 实现类里的方法是同一处调用的分发，不多算一层。索引里控制器 → 服务接口 → 实现各占一条边，算层的话 `call_depth: 3` 实际只剩两层，别的契约和表全挤在最外一层（芋道克隆上不算这一跳，调出边 136 → 236）。`Graph.closure` 没动，brief 的上游还在用它。**`reach` 停在 `@FeignClient` 契约接口**：走到契约成员之后只允许同契约内的 default 转调，不穿进服务端实现类——契约是跨进程边界，穿过去的代价是调 `FileApi` 的下游服务被算成直接写 `infra_file`，多系统写表规则全是假阳性（芋道 7 条 → 0）。`stats.depth` 按边数统计每个关系最浅第几层够到；最外一层占比大，就是 `call_depth` 该调了。（`ledger.py`）

**调用边是启发式的，所以有一道精度闸。** 索引按名字和类型连边，会把同类里不带接收者的调用（`getRoleList(ids)`）连到契约方法上：调出契约的证据行里必须是 `.方法名(`，一处都对不上就丢掉这条边、计入 `stats.dropped`。调用方是契约接口自己时例外——`default` 方法转调带路由的重载，不带接收者是对的。（`ledger.py`）

**契约按成员认，重载各记各的。** 契约方法是带映射注解的接口成员（`entries.member_triggers` 按成员节点算路由；不带路由的 default 方法、辅助方法不发请求，不算契约方法），同名的第二条起编号 `#2`。`entries.feign_triggers` 是它的按方法名包装（后一个盖掉前一个），入口索引一直用这个口径——所以重载的契约方法在入口索引里共用最后一个重载的路由。这是既有的问题，改它就是改入口索引的产物，要单独做并对拍。台账自己两处绕开：契约方法的路由按成员算；提供方（哪个入口应答哪个契约方法）先按入口的路由对，同名重载再按入口与接口方法的参数类型分（`_ptypes` 去掉注解、`final`、参数名）。（`ledger.py`、`entries.py`）

**不带路由的 default 重载算到带路由的同名成员上。** `FileApi.createFile(String)` 这种 default 方法转调带路由的 `createFile(…)`，外面调的是前者；索引里没有接口内部的转调边，外面调进来的边落在不带路由的成员上。所以功能够到契约接口的任何一个成员，都算调了同名的带路由成员（`_targets`）。少数索引连了内部边的（芋道 5 处）走 `_via_iface`：证据是「外面是谁调进来的那一行 + 接口里转调的几行」，上面没人调就不要这条边。（`ledger.py`）

**读写表不走调用边。** 框架基接口（MyBatis-Plus 的 `BaseMapper`）里的方法仓库里没有节点，索引按名字连到别处、置信度不到可信线。所以绑好表之后直接读调用处的文本：变量声明成绑了表的接口（`FooMapper fooMapper`）时，`fooMapper.insert(x)` 那一行就是一次写，方法名以 `write_prefixes` 开头算写、其余算读。这里与 `_called` 拼调用点正则都走 `_names_rx`：名字逐个转义，左边界不用 `\b`——Java / JS 的标识符可以带 `$`（`$http`），`\b` 在 `$` 前面永不成立，带 `$` 的变量会被整段漏掉。（`ledger.py`）

**「没有功能调到」不等于「没人调」，所以分三个数。** `stats.unconsumed` 是没有功能调到（光有人提供、没人调的也算）——调用方常在没登记入口的代码里（框架分发的策略、处理器、过滤器）或最外一层之外，芋道 54 个里多数是这样。`stats.unused` 是全仓库代码全集（不含测试）没有一条调用边指向它、文本里也搜不到 `.方法名(`，比前者强得多；都按方法名合并重载（索引按名字连边，第二个重载永远没有边；外面调 default 重载也算有人用）。`stats.unlinked` 是调用边一条都没有、文本里却有调用——索引没解析出来（同名的方法太多），不是没人用。治理规则的「契约没人用」只能拿 `unused`；`ledger.md` 也只给它标〔无人调用〕。（`ledger.py`）

**系统是有启动类入口的（模块, 类）。** 入口种类绑到 `system` 的那些入口（java-spring 的 `app_main`）给出系统节点，类名取文件名——启动类是类级入口，handler 写的是「包名::类名」。功能的 `part_of` 按入口所在模块逐级往上找最近的系统。提供方是入口级的事实，不看这条入口归不归功能：登记表把「框架内部的 RPC 契约」放进 `skip` 的，提供方照样记在契约方法上，「系统之间的调用」才连得起来。（`ledger.py`）

**每个功能带依赖切片的摘要。** `features.<id>.digest` 只看（关系, 对象）且排除 `belongs_to`（给仓库配工作区或归域不该让已盖戳的卡片过期），上面加了几行代码不算依赖变了；`ledger.delta` 拿这一轮对上一份 `ledger.json` 比，得出新增、移除的边与切片变了的功能。`refresh` 空跑的「对依赖台账的影响」就是它。（`ledger.py`、`cli.py`）

**前端调后端（`fetches`）。** 带界面入口（`entry / ui`）的功能，从页面文件沿 ES `import` 走 `call_depth` 层（复用 `routes.resolve_import`，认相对路径、`tsconfig`/`jsconfig` 别名与 `@/`），具名导入和 `* as ns` 按索引里的函数/常量范围收窄（避免导入同文件一个接口却误算全文件接口），再按 `brief.upstream` 的三条路由串规矩（静态前缀、长串优先带右边界、同前缀按整条路由消歧）匹配本仓库（以及工作区里其它仓库已提交的 `entries.json`）的 HTTP 路由，产出 `feature → entry:<route>` 的 `fetches` 边（`inferred`）。两条规矩：① 只有整文件可达的文件才排进队列走它自己的 import；先具名导入（只看那几个函数的范围）、后被默认导入拓宽成整文件的，拓宽时就排队——只在首访时排队的话，走不走取决于两条 import 的文本先后。② 对端仓库的 HTTP 入口按它自己的 `wiki.json` 认（`extra_entries` 里手登记的入口种类也算，`_http_routes`；合并视图的 `http_owners` 同一份），只拿栈登记表去认会漏掉对端手登记的入口。（`ledger.py`）

### 4.11 工作区与跨仓库（`workspace`）

**工作区是人维护的跨仓库共享配置。** `kw-workspace.json` 包含 `name`、`domains`（`id`、`display`、`aliases`、`packages`、`title_words`）、`vocab`（规范名 → 别名列表）、`repos`（仓库清单 `id`、`path`，相对工作区文件解析）、`identity`（跨仓库节点身份覆盖，如 `"repo-b:table:foo": "db_b.foo"`，把同名不同库的表或主题拆开）、`rules`（治理规则参数）。位置由 `--workspace` 给，或写在仓库 `wiki.json` 的 `workspace` 字段里（`--workspace` 优先，但只对当次调用生效——要长期用哪份就写进 `wiki.json`）；显式指了却读不了直接抛 `KwError`，不静默当没有。业务域的 id、`display`、别名**不能跨域重名**：按名字查业务域（`resolve`、design-doc-writer 的 `dd.py cards --domain`）靠的是恰好对一个，读进来就拦下；`lookup` 自己撞上几个域时也给 `None`、不按文件顺序取第一个。（`workspace.py`）

**业务域与词表都是提醒不拦。** `cards.json` 的功能可声明 `domain`（有工作区时必须是工作区里的业务域 id，否则 `check_registry` 报 `bad_domain`；没有工作区时随便写——不限字符集，写成显示名也行，台账与索引按声明的记，以后配上工作区会被点名）；没声明的功能在台账里按 `workspace.match_domain`（入口文件**严格**过半命中 `packages`、否则标题唯一命中 `display`/`aliases`/`title_words`，平票或冲突时不猜）推 `belongs_to`（`inferred`，声明的是 `declared`），归不了的进 `stats.no_domain`。`cards/index.md` 在有卡声明了 `domain` 时追加「业务域 → 卡片」（业务域的显示名取自工作区：`write_index` / `index_stale` 与同一次调用的 `--workspace` 用同一份，体检也传它自己的那份——不然按覆盖写出、按 `wiki.json` 的名字比，自己报自己「索引落后」）；`resolve` 在精确功能 id / 入口之后按 `workspace.lookup` 认业务域（id / 显示名 / 别名），恰好只对一个功能时退出码 0——与按功能 id 点名同一条契约；卡片标签对照 `vocab` 提醒规范名或不在词表里，不拦盖戳。（`workspace.py`、`cards.py`、`evidence.py`、`brief.py`、`resolve.py`、`doctor.py`）

**跨仓库对齐只读已提交的 JSON，不开别的仓库的索引。** 单仓 `ledger` 跑在带 `repos` 的工作区时，`elsewhere` 读其它仓库的 `knowledge/ledger.json`，把本仓库没有提供方的契约方法按路由串标注 `elsewhere: [仓库 id…]`（只标注、不进本仓库的边）。`kw.py ledger --merge --workspace <文件> [--write]` 纯读各仓库已提交的 `ledger.json` 与 `entries.json`，按 `identity` 归并主题与表、对齐跨仓库契约与前端调后端，在工作区文件旁写出 `workspace-ledger.json` 与 `workspace-ledger.md`。合并视图只认显式的 `--merge`，不靠「当前目录像不像知识库仓库」去猜：在仓库的子目录里跑 `ledger --workspace` 照别的子命令的规矩出本仓库的台账（猜错的代价是本仓库的台账没重写、却写出了合并视图，退出码还是 0）；非仓库目录里不带 `--merge` 报一句话指路（退出码 3）。（`ledger.py`、`cli.py`）

### 4.12 架构治理规则（`rules`）

**六种内置规则，不上通用规则语言。** 规则名锁定在 `ontology/core.json` 的 `rules` 里，参数从工作区的 `rules` 节读（写了不认识的规则名直接报错退出 3）：

- `feature_has_domain`：未归业务域的功能（`require_declared: true` 时只认登记表显式声明的）。
- `contract_unused`：契约方法无人调用——**只用 `stats.unused`**，绝不用 `unconsumed` 或 `unlinked`。
- `contract_unresolved`：被调出（`consumes`）的契约方法在工作区里找不到提供方（`provider`、`elsewhere` 和工作区其它仓库都对不上，排除 `@FeignClient` 显式带直连 `url` 的外部接口）。
- `topic_one_sided`：主题只有发布方或只有订阅方（跨仓库合并、尊重 `identity`，跳过 `unresolved:` 动态名）。
- `table_multi_writer`：一张表被多个系统（默认）或多个业务域（`scope: "domain"`）写（跨仓库合并、尊重 `identity`；`ledger.reach` 停在 `@FeignClient` 契约接口，不穿进服务端实现类污染调用方）。
- `role_edges_denied`：角色间禁止调用（默认 `[["adapter_in", "persistence"]]`，按角色 id 与本体 `concept` 双口径匹配；仅这一条需要 CodeGraph 索引，无索引时记进 `skipped`，不崩、不误删它已冻住的基线项）。

**参数写错了一律硬错。** 参数从工作区的 `rules` 节读，每条规则只认登记过的键（`rules.PARAMS`：`enabled` 哪条都能写且必须是布尔、`require_declared` 布尔、`scope` 取 `system` / `domain`、`pairs` 是 `[[源, 目标], …]`）；写了不认识的键、布尔位写成 `0` / `"false"` / `[]` 都报一句话、退出码 3——工作区是人手维护的文件，悄悄当成开着或用默认值会改变 CI 门禁的结果（以为关了的规则照跑）。

**基线冻结（`FreezingArchRule` 口径）。** 存量仓库先空跑看全量，再 `kw.py rules --freeze --write` 冻成 `knowledge/rules-baseline.json`（键用 `规则|目标`，不带行号）；之后 `kw.py rules` 只报新增，有新增退出码 1、无新增退出码 0。前五条只读已提交的 `ledger.json`，CI 无需建索引即可门禁。`doctor` 在存在 `ledger.json` 时加一行「治理规则」汇总。（`rules.py`、`doctor.py`、`cli.py`）

## 5. 新增一个技术栈

加一份 `stacks/<栈>.json`，不改代码：

```json
{
  "id": "my-stack",
  "display": "展示名",
  "detect": [{"file": "**/清单文件", "contains": "正则"}],
  "languages": ["索引里的语言名"],
  "entry_exts": [".xx"],
  "suspect_file_glob": ["*Controller.xx"],
  "roles": [{"id": "controller", "display": "Controller", "concept": "adapter_in", "match": [{"glob": ["**/*Controller.xx"]}]}],
  "entries": [
    {"kind": "http_route", "source": "route", "concept": "entry", "channel": "http", "group_by": "file",
     "fallback": {"file_glob": "**/src/**/*.xx", "pattern": "正则", "trigger": "{u1} {m2}"}}
  ]
}
```

- `detect` 或 `detect_any_file`：命中即认为有这个栈。`detect` 的证据同时用来给模块认栈，不限条数。
- `source` 取值：`route`（索引的 route 节点）、`decorator`（索引的 decorators 字段）、`annot`（索引的 decorates 引用，Java/Kotlin 注解）、`extends`（继承自匹配 `extends_pattern` 的类）、`feign`（`@FeignClient` 契约接口的服务端入口：记在实现类（`@RestController`）的同名方法上，触发词用接口（含祖先接口，近的声明优先）映射注解里的路径；契约里带映射、实现类没覆写的 default 方法由契约自己应答，入口挂在接口节点上）、`override`（实现接口 / 继承父类进来的回调：方法上没有注解、名字与祖先的**抽象**成员相同，按覆写认；`extends_pattern` 限定祖先名，`external_members` 点名仓库外祖先（框架监听接口）与它的回调成员）、`regex`、`file`、`pages_json`（uni-app、小程序的页面清单：`file_glob` 指定清单文件，`ext` 是页面文件的扩展名）。
- `side`：写 `"client"` 表示界面端 / 客户端栈（`ts-vue`、`ts-react`、`vue-uniapp`、`rust-tauri` 都写了）。`kw.py stack` 靠它提议 tiers：仓库同时认出了界面端与服务端的栈时，提议按「只有界面端栈的模块」分前端档、其余归后端档；不写按服务端算，新 UI 栈不写它就不会得到分档提议。
- 页面路由（`ts-react`、`ts-vue` 的 `page_route`）的开关：`"handler_path": true` 按页面文件登记处理函数；`"table": true` 另读一遍路由表（`table_glob` 另指范围，`component_base` 是字符串组件路径的起点目录）；`"file_route": true` 表示有文件约定路由（Nuxt、Next）；`route_file_glob` 列出约定路由的文件（Next 的 `app/**/route.*`）。
- `code_detect`：代码文件开头 8 KB 里出现就算这个栈的证据（导入语句、注解），只看 `entry_exts` 列的扩展名；`code_exts`：有这些扩展名的文件就算证据。写法是「模块用了什么」，不是「清单里写了什么」。
- `imports`：这个栈对应的包名（`express`、`hono`、`fastify`）。同一个包里混着几个同语言的框架时，按文件导入的包分；配合入口上的 `"require_import": true`，兜底正则只扫导入了这些包的文件。
- `page_file_glob` / `page_file_skip_glob`：页面文件约定（后端菜单动态下发路由、按目录约定路由的后台，路由表里看不到大多数页面）：前者列出页面文件的 glob（`**/src/views/**/index.vue`），后者排除其中的子组件目录；没被任何路由引用的按文件登记成 `page_file` 入口，两个栈都认的归 `page_file_glob` 更少的那个。（`entries.py`）
- `ignore_globs`：栈自带的忽略约定（第三方插件目录、构建产物），`stack` 并入提议。
- `group_by`：`class` / `file` / `dir`。
- `fallback`：索引不可用或漏扫时的正则，`file_glob` 可以写成一个数组；`trigger` 里 `{m1}`…`{m4}` 是捕获组，`{u1}` 是大写，`{line}`、`{file}` 是行内容与文件名。
- `concept` / `channel`：把入口种类、角色绑到本体（`ontology/core.json`，见 4.9）里的一类，跨栈共用一套叫法。入口种类绑台账概念：多数是 `entry` 再带一个通道（http / rpc / ipc / msg / job / ui / process），启动类绑 `system`、proto 服务绑 `contract`；角色绑代码角色类（`adapter_in`、`service`、`persistence`、`data`、`client_out`、`ui`…）。不写合法（`kw.py ontology` 会点名），拼错读进来报一句话。
- `roles`：这个栈的默认角色（代码模板按「模块 × 角色」各出一份）。六种认法：`annotations` / `extends` / `suffix`（以它结尾：`VO`、`VO$`、`.*VO$` 都行；结尾的 `$` 是锚点才去掉，`\$Dto` 匹配内部类 `Foo$Dto`，`Dto\$` 匹配以字面量 `Dto$` 结尾的名字）/ `decl`（靠顶层类型扫描，只做 Java / Kotlin）、`glob`、`entry_kind`；一个角色的 `match` 里任一条成立就算，列表顺序就是优先级。仓库自己的叫法写在 `wiki.json` 的 `roles` 里（带 `stack`，`id` 相同的覆盖默认角色，其余追加），不用回来改登记表。出不了声明登记的语言（proto、sql）不配。
- `facts`（可选）：依赖台账怎么认契约、表、主题、缓存、外部调用（见 4.10），是数据不是代码；不写这个栈就不出这些事实。

  ```json
  "facts": {
    "contract": {"on": "interface", "annotations": ["FeignClient"], "service": "name", "url": "url"},
    "persistence": {"extends": "Mapper|Dao|Repository", "generic": 0},
    "table": {"annotations": ["TableName"], "value": "value", "fallback": "snake_case"},
    "named": [{"concept": "topic", "rel": "subscribes", "annotations": {"KafkaListener": "topics", "RabbitListener": "queues"}}],
    "called": [{"concept": "topic", "rel": "publishes", "types": ["StreamBridge"], "methods": ["send"], "arg": 0}],
    "write_prefixes": ["insert", "update", "delete"]
  }
  ```

  - `contract`：哪种语法元素（`on`）的声明块上带 `annotations` 之一，就是调用契约；`service` / `url` 是 `@FeignClient` 上记服务名与直连地址的属性名。契约方法是它带映射注解的成员，路由沿用入口索引的算法（常量折叠），所以和服务端入口的触发词是同一个写法。
  - `persistence` + `table`：数据访问接口按声明头里 `extends` 的名字匹配 `extends`（正则）认，第 `generic` 个类型实参是实体类。实体上带 `table.annotations` 之一的取 `value` 属性（没写属性名就取第一个位置参数）当表名；没有注解按 `fallback`（`snake_case` / `class_name`）。
  - `named`：挂在注解上的事实。`annotations` 是「注解名 → 取哪个属性」（写成空串或不写，取第一个位置参数）；注解在方法上归这个方法，在类上归类里每个方法。注解名可以带包名前缀，比对用简名。
  - `called`：挂在调用上的事实。接收者的类型（按字段声明认）在 `types` 里、方法名在 `methods` 里（空列表是任意方法）才记；值取第 `arg` 个实参，`"arg": null` 只记「调了这一类客户端」，节点名是类型名。
  - `write_prefixes`：数据访问方法名以这些开头算写表，其余算读表。
  - `concept` 必须是本体里的台账概念，`rel` 必须是从 `feature` 指到它的关系；`named` / `called` 的每一条只管一个概念、一个关系。形状不对（关系与概念对不上、正则编不过、不认识的键），读登记表时就报一句话。

加完跑 `python3 scripts/kw.py selftest`，并在 `fixtures.py` 的夹具仓里补一个最小样例、在 `selftest.py` 里补断言。

## 6. 自检

```bash
python3 scripts/kw.py selftest
```

- 声明登记用例（`selftest.py` 的 `_t_decl`）：Java、Kotlin、Go、TS、Python、Rust 加两种单文件组件（`<script setup>`、选项式），用手写的节点范围，不依赖 CodeGraph。每条规则各有一条——箭头函数的参数表（含包在 `useCallback(…)` 里的）、注解参数、限定名、泛型参数、Rust 属性与生命周期、Kotlin 表达式体、按语言分开的内置类型表；top 3 的排序与去重、补注的落点、索引过期 / 匿名类 / Lombok 成员 / 嵌在函数里的变量各有几条；正则字面量、跨行模板串、单引号字符串里的括号各有一条。
- 路由表用例（`_t_routes`）：记号流、对象字面量路由表、pages.json，不依赖索引。
- 源码扫描用例（`_t_scan`）：各语言的字符串、注释、正则字面量与括号匹配，声明块回扫，注解原文，说明怎么取，路由在不在容器函数体内，用手写的文件与节点，不依赖索引。
- 角色用例（`_t_roles`）：顶层类型扫描（多行注解、限定名、record、Kotlin 的冒号）、读角色与六种报错、圈同类、选代表、统计共识与变体（各语言的签名写法），用手写的文件与节点，不依赖索引。2026-12-02 审查回修的用例在 `_t_roles_fix` / `_t_roles_fix_calls`：不换签名就验得了的放前者，签名跟着变的（`record_decls` 收路径、`pick_representative` 收 deco）放后者——回修前的引擎在后者是崩不是红，并进前者会吞掉它后面用例的红。
- 证据、登记表与定目标用例（`_t_evidence`、`_t_registry`、`_t_resolve`）：纯函数，不读仓库——转义过的链接、行号漂移的两种写法与前后互换、BOM / CRLF 的开头、同名文件的全路径写法、功能 id、入口 id、索引器取反行；定目标的每条分支（功能 id、入口、HTTP 路由、标题里的词）与新登记的起手。
- 标签与卡片索引用例（`_t_evidence` 末段、`_repo_card_lifecycle`）：`front_tags` 的几种开头、`tags_problem`、标签不进指纹（没有 `tags` 行的卡哈希钉成 0.3.11 算出来的常量）、新卡缺标签的六种「开头不对」、老卡缺标签的提醒与补一行标签后仍是新鲜；`card_index` / `index_page` / `write_index` / `index_stale`（中文目录与空格的链接转义、竖线转义、不是 UTF-8 的卡只列位置、手改与手删、最后一张卡没了索引跟着删、读不了不裸崩）；夹具仓里 `cards --write` 落索引、只改标签不重盖戳、手改索引与手删卡、孤儿卡进索引、brief 列出已有的标签、三份接线产物指向索引。
- 保鲜与登记表的零件（`_t_refresh_parts`）：页迁移（同一条路由换类、同一处理函数换页；散到两页不猜；接链）、移除的入口三类解释、登记表按路由引用与路由歧义的话术、`stable_ref`、链接自动改指（文字、锚点、围栏、CR 行尾）、`external_members` 的形状。调用边那组的末尾另有仓库外监听接口（`implements ExecutionListener`）的 `override` 入口。
- 夹具仓的 `refresh`（`_repo_refresh`，排在最后、跑完整棵 `knowledge/` 复原）：空跑只出预演；会让登记表多出「认不出」时 `--write` 停下；`page_moves` 进 `entries.json`、重写时留着；指向已挪走索引页的九节老卡 `--write` 之后照样新鲜；`--write` 五步各一行汇总。
- 夹具仓用例（`_t_repo`）：在临时目录搭一个十栈夹具仓（文件在 `fixtures.py`），先走无索引的兜底正则；本机有 `codegraph` 时再建一次真实索引，把 entries / pages / cards / template / render / stale / doctor、角色模板（旧 manifest 里的过期产物被清掉）与行号漂移全走一遍，十几秒。跑完自动 `codegraph uninit` 并删目录。
- 第一层的人工模板用例（`_t_manual_templates`、`_repo_template` 的 README 段、`_repo_template_edges` 开头）：`manual_templates` 认不认保留名与点文件、子目录、`.tmpl` 的语言、目录列不了；README 的「目录规则」与「人工维护的模板」两节；夹具仓第一层放一份人工模板、一个子目录、一个空目录，旧清单被手改列了它，`template --write` 两遍一个不动、不报「不在清单里」、第二遍零改动。
- 本体用例（`_t_ontology`，手写的数据，不依赖夹具仓与索引）：`core.json` 读得进来、每种关系的两端是已声明的概念、它自己的形状坏了逐条点名；没写 `concept` 合法、拼错报一句话且话里带着能选的、带通道却绑在 `entry` 之外读进来就报；13 个栈的入口规则都绑了；`entry_binding` 依次看栈登记表、引擎自己生成的 `page_file`、`wiki.json`；`kw.py ontology` 的输出与确定性。关系的名字写死在用例里——台账、卡片盖戳与治理规则都按名字取，改名就是改协议。
- 台账用例（`_t_ledger`，手搭的最小索引库 + 登记表，不依赖夹具仓与 codegraph）：契约读源码认、契约方法按成员算（重载各记各的、不带路由的 default 方法不算）、表绑定与数据访问调用（框架基接口里的方法没有节点也认得）、注解与调用上的事实（字面量、常量引用、static import、解不出来的记 `unresolved:`）、功能级的边与证据行、精度闸（错边丢掉并计数）、分发不多算一层、default 重载与接口内部的转调、提供方按参数类型分重载、三个「没人调」各是哪些、切片摘要与 `delta`、`ledger.md`、`facts` 配方的形状校验、`kw.py ledger` 的落盘 / 零改动 / `--feature` / 退出码。夹具里「只在测试里调」的那条调用边，测试文件要和被调方在同一个顶层目录——隔着顶层目录的调用边要调用方文件提得到被调方的类才算可信边（`codegraph._plausible`），那条用例才是真的在测「排除测试」。改台账的任何一条规矩先在这里变红；新规矩配一条用例，并拿旧引擎的隔离副本确认它恰好红。
- 工作区与跨仓库用例（`_t_workspace`，手搭双仓，不依赖夹具仓与 codegraph）：`kw-workspace.json` 形状校验与坏形状、`find` 优先级与坏文件报错、`match_domain` / `lookup` / `vocab_note`；登记表 `bad_domain`（有工作区验存在、无工作区验字符集）；台账 `belongs_to`（`declared` vs `inferred`、不进摘要不让卡过期、`no_domain`）、`fetches`（ES import + 具名导入收窄 + 本地与跨仓路由）、`elsewhere`；`resolve` 按业务域显示名与别名查；`cards --write` 词表提醒不拦与索引「业务域 → 卡片」；`brief` 带词表与业务域；`doctor` 查工作区；删 `.codegraph/` 后 `ledger --merge` 纯读已提交 JSON 对齐跨仓库契约、前端调后端、主题、按 `identity` 拆分/合并的表与业务域；仓库子目录里 `ledger --workspace`（不给 `--repo`）出本仓库台账、非仓库目录不带 `--merge` 退出码 3 指路；`cards --write --workspace` 的临时覆盖进得了索引且自己不报落后；业务域词只对一个功能时 `resolve` 退出码 0；夹具里带 `$` 的变量名（`$lm`、`$kt`）、先具名后被整文件导入拓宽的文件、对端 `extra_entries` 手登记的 HTTP 入口各有用例。
- 治理规则用例（`_t_rules`，不依赖夹具仓与 codegraph）：缺 `ledger.json` 退 3；6 条规则各自命中预期与反例（`unused` 不误报 `unconsumed`、跨仓提供方与带 `url` 外部客户端放行、跨仓主题合并与 `unresolved:` 跳过、按 `identity` 拆分同名表、`adapter_in → persistence` 抓 Controller 直调 Mapper）；`require_declared`、未知规则与写坏的规则参数（`enabled: 0`、拼错的键、越界的 `scope`、坏的 `pairs`）都报错退出 3、`enabled: false` 的规则不跑、`--write` / `--json` 的参数防呆；`--freeze` 预览与 `--freeze --write` 落盘/零改动/退出码 0；删 `.codegraph/` 模拟 CI 跳过 `role_edges_denied` 且保留它已冻住的基线；新增违规文本与 `--json` 同退 1、已消除项进 `resolved`、基线损坏退 3 且体检报 FAIL；`ledger.reach` 停在 `@FeignClient` 契约接口不穿进服务端实现写表。

- 2026-12-12 max 审查回修用例（`_t_review_fix`，手写的数据，不依赖夹具仓与索引）：brief 的依赖台账一节行数到上限后不再发空节头；`import static a.b.C.*;` 的裸名恰好一个类定义了才解、两个类都定义就不猜；`_names_rx` 认得带 `$` 的名字；业务域跨域重名读进来就拦、`lookup` 撞上几个域不猜；`match_domain` 严格过半；`.openwikiignore` 也忽略 `rules-baseline.json`。集成的那几条在 `_t_workspace` / `_t_rules` 里。
- 2026-12-14 max 审查回修用例（`_t_review_fix_20261214`，不依赖夹具仓与索引）：`stack --write --force` 保留 `workspace`/`infra`；`fence_state` CommonMark 关栏检查；`rules` 四条规则跳过非 dict 边；`evidence`/`findings` 超长数字串不裸崩；`indexer_skipped` 逐层收窄到 `src/` 子目录；`ledger_slice` 跳过缺 `rel`/`to` 的边；`pages --write` 删不掉过期页转 `KwError` 且不半写；`infra_drifted` 接住非 UTF-8 解码错与 `_extract_file_entry` 按 `\n` 计行号；`render` 对非 UTF-8 / 不可读生成物不裸栈。
- 2026-12-14 深度审查回修第二批用例（`_t_review_fix_20261214b`，不依赖夹具仓与索引）：`module_of` 根模块 "." 前缀长度算 0、不遮蔽单字符目录；坏的发行栈登记表 `load_registry` 点名报错不静默丢栈；`util.walk_tree`（os.walk + onerror，与 stale 的 claims 走查同口径）替代 doctor / evidence / pages / template 里的 `rglob`：读不了的子目录不假干净——链接检查点名 `unreadable-dir` 记 warn、卡片索引行尾带 `/` 点名且不出死链、`pages --write` 转 `KwError` 退 3 不半写；体检补「基础设施清单」漂移项（与 `refresh --check` 同一判定，非 UTF-8 记 warn、未启用记 skip）；AGENTS 路由块模板带 infra 行（docs↔模板契约）。

语法门槛（不得新于 3.8）这样查：

```bash
python3 -c "import ast,glob; [ast.parse(open(f).read(), feature_version=(3,8)) for f in glob.glob('scripts/kw/*.py')+['scripts/kw.py']]; print('ok')"
```

## 7. 常用命令

```bash
python3 scripts/kw.py --help
python3 scripts/kw.py selftest
python3 scripts/kw.py stack --repo <仓库>            # 只看不写
python3 scripts/kw.py ontology --repo <仓库>         # 本体与各栈的 concept 绑定；--all 列全部技术栈，--json 机器可读
python3 scripts/kw.py ledger --repo <仓库>           # 依赖台账（只看不写）：节点与边的数量、没人调 / 没提供方的契约方法、与上一份的比较
python3 scripts/kw.py ledger --repo <仓库> --feature <功能 id>   # 一个功能的依赖切片：调出谁、读写哪些表、收发哪些主题、用了哪些缓存，带证据行
python3 scripts/kw.py ledger --repo <仓库> --json    # 整份台账加 delta，给程序读（与 --write 不能同用）
python3 scripts/kw.py ledger --merge --workspace <文件> [--write]  # 跨仓库合并视图：纯读各仓已提交的 ledger.json，在工作区旁写出 workspace-ledger.json / .md
python3 scripts/kw.py rules --repo <仓库> [--workspace <文件>] [--freeze] [--write]  # 架构治理规则：前 5 条纯读已提交 JSON（CI 无需索引），有新增违规退 1
python3 scripts/kw.py infra --repo <仓库> [--json] [--write]       # 基础设施与公共工具清单（零索引可跑）：写 knowledge/infra.json 与 infra.md
python3 scripts/kw.py entries --repo <仓库> --json   # 机器可读
```
