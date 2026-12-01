# knowledge-wiki 开发者维护文档

> 维护对象：本技能所在目录（SKILL.md 之父目录，安装位置可变）。使用面文档见 `SKILL.md` 与 `references/`，本文面向改代码的人。

## 1. 硬约束（改动前自查）

| 约束 | 原因 |
|---|---|
| **仅标准库，Python ≥ 3.8** | 零依赖可移植；任何机器上拿来就跑 |
| **不执行仓库代码** | 外部命令只调 `git`（读文件清单、读远端）与工具版本探测。唯一的例外是 `selftest`：它在临时目录里 `git init` 一个夹具仓，并调 `codegraph init / sync / uninit`，只碰那个临时目录 |
| **确定性** | 产物不带提交号与时间戳，全部稳定排序；同样输入两遍输出必须字节相同 |
| **CodeGraph 索引只读** | 以 `mode=ro` 打开；表结构不符抛 `IndexUnavailable`，路由类入口降级到兜底正则 |
| **默认只看不写** | 所有子命令要 `--write` 才落盘；产物只写 `knowledge/` 与接线文件 |
| **路径不越界** | 写盘前校验目标落在该落的地方：索引页只在 `knowledge/entries/` 之下、卡片只在 `knowledge/cards/` 之下、模板只在 `knowledge/template/` 之下；目标与基准都按解析后的路径比（`knowledge/` 是符号链接的仓库也写得进去） |
| **要写回去的文件原样读** | 接线文件（`AGENTS.md`、`CLAUDE.md`、`.gitignore`、`Makefile`）、卡片、问题清单用 `util.read_exact` 读：行尾不翻译、UTF-8 严格解码。`util.read_text` 是给只读场景的，拿它的结果写回去会改坏别人的文件 |
| **补注只读生效区** | 草稿区的内容不进模板，这是"LLM 写的东西必须经人审"的落点 |
| **模块单向依赖** | `util` 不依赖任何兄弟模块；对 CodeGraph 库表的依赖只在 `codegraph`；只有 `cli` 知道全部命令 |

## 2. 代码地图

```
scripts/
├── kw.py          入口（19 行）：设 sys.path、关掉字节码缓存，转调 kw.cli.main
└── kw/            包。「←」后面是它依赖的兄弟模块
    ├── util       常量、路径 glob、仓库文件清单、稳定输出、配置与入口索引读取、错误类型      ← 无
    ├── codegraph  CodeGraph 只读适配层：N、Graph、open_graph、annotated_nodes、decorates_of     ← util
    ├── scan       括号匹配（跳注释、字符串、JS 的正则字面量）、声明块与注释定位                    ← util
    ├── routes     前端路由表：记号流、对象字面量路由表、导入串解析、pages.json             ← util
    ├── stacks     登记表、栈与模块识别、配置、各生成器共用的 open_context         ← codegraph、roles、routes、util
    ├── entries    扫描功能入口、归成入口组、与上次做差、cmd_entries              ← codegraph、routes、scan、stacks、util
    ├── pages      入口索引页（knowledge/entries/）、OpenAPI 与 proto 索引、cmd_pages                    ← entries、scan、stacks、util
    ├── evidence   卡片证据的解析与指纹：过没过期、行号漂移                                              ← util
    ├── brief      卡片的起点材料：入口表、上游调用点、要读的索引页                                        ← entries、pages、scan、util
    ├── cards      功能登记表（knowledge/cards.json）、状态表、cmd_cards                                  ← brief、entries、evidence、findings、scan、stacks、util
    ├── resolve    定目标：把用户点的功能对到登记表上，cmd_resolve                                        ← cards、evidence、util
    ├── findings   问题清单（knowledge/cards/问题清单.md）：盖戳时留「待补」位、报出没填的卡                  ← util
    ├── skeleton   声明登记：挑 top 3、换成占位符、补注解析                              ← roles、scan、util
    ├── roles      角色：读角色、顶层类型扫描、圈同类、选代表、统计共识与变体              ← codegraph、scan、util
    ├── template   模板组装（模块 × 角色）、README、cmd_template                  ← codegraph、roles、skeleton、stacks、util
    ├── stale      OpenWiki 证据指纹比对、cmd_stale                              ← render、stacks、util
    ├── doctor     链接检查与体检、cmd_doctor                                     ← codegraph、cards、evidence、render、stacks、stale、util
    ├── render     接线文件、cmd_render                                           ← stacks、util
    ├── fixtures   自检用的样例与夹具仓文件（纯数据，没有逻辑）                     ← 无
    ├── selftest   自检、cmd_selftest                                             ← 除 render 外的全部（`cli` 延迟引入它，它又引 `cli.main`）
    └── cli        argparse 与分发                                                 ← 各命令模块
```

- 命令行入口始终是 `scripts/kw.py`，文档与 Makefile 目标里的路径都指它；不要直接引包里的模块来跑。
- `cli` 对 `selftest` 是延迟引入（自检要调用 `main` 本身），除此之外没有互相依赖的模块。
- 被别的模块用到的名字不带下划线；带下划线的只在模块内用。

### 2.1 子命令的执行顺序与交接物

十个子命令不是流水线里先后执行的脚本：每次 `kw.py → cli.main → 某一个 cmd_*`，跑完进程就退出。子命令之间没有函数调用，全靠盘上的文件交接——上游的产物就是下游的输入。顺序由 SKILL.md 规定，代码里靠「缺上游就退出 3」钉死：没有 `wiki.json`，entries / pages / cards / template / render 都进不去；没有 `entries.json` 或索引，pages / cards / template 进不去。阶段号对应 SKILL.md「引导流程」的表；`==>` 是落盘的交接物，`读：` 只列这一步特有的输入（索引与源码各步都读）。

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
 4  cards --write         ==> knowledge/cards.json、knowledge/cards/缺卡清单.md
 |                         读：entries.json；只在还没有登记表时走这一步（落默认提议）
 5  template --write      ==> knowledge/template/roles/**.tmpl、README.md、manifest.json、NOTES.md
 |                         读：wiki.json、entries.json（按入口种类认角色）、NOTES.md 生效区
 6  render --write        ==> AGENTS.md 路由块、CLAUDE.md 指针、.gitignore、
 |                         openwiki/INSTRUCTIONS.md、.openwikiignore、knowledge/README.md
 |                         读：wiki.json、entries.json、技能的 templates/*.md（不需要索引）
 7  openwiki skill (LLM)  ==> openwiki/**/*.md、openwiki/.claims/*.json
 |                         读：上一步写的 INSTRUCTIONS.md 与 .openwikiignore
 8  git add 明确路径后提交
 9  doctor / stale / cards 空跑：演练「以后怎么保鲜」
```

保鲜（`--refresh`）是阶段 2–6 的 `--write` 再跑一遍：`doctor → entries → pages → cards → template → render → stale`（有过期页才唤起 openwiki）`→ doctor`。内容没变的文件不重写。

### 2.2 写卡：按需，LLM 在环里

```
 resolve <词> --> [功能没登记：手改 cards.json] --> cards --brief <id> --> agent 照 templates/card.md 写卡
 --> cards 空跑（状态应是「待盖戳」）--> cards --write 盖戳 --> agent 填 问题清单.md --> cards（不再报「待填」）--> doctor

   resolve         读 cards.json + entries.json + evidence.json                       ->  对到哪个功能、卡现在什么状态
                   （不开索引、不列仓库文件）
   cards --brief   读 entries.json + 索引 + 源码                                      ->  输出 brief，零 token
   agent           读 brief 指向的入口索引页，探索代码                                ->  写 knowledge/cards/…/<id>.md
   cards --write   读 卡片 + evidence.json + 问题清单.md                              ->  写 evidence.json、改卡片里漂移的行号、
                                                                                          问题清单留「待补」行、重写缺卡清单.md

 卡的状态：缺卡 →（写卡）→ 待盖戳 →（--write）→ 新鲜 →（被引用的行段内容变了）→ 过期 →（重写）→ 待盖戳 …
           只是行号漂移：--write 自动改回；盖戳后又动了卡片：退回待盖戳；开头 / 九节 / 证据链接不对：开头不对
```

### 2.3 一次调用里模块怎么被调到

```
stack     repo_files → stacks.load_registry(技能的 stacks/*.json) → detect_stacks → detect_modules → roles.assign_roles(只数命中) → 写
entries   open_context → entries.scan_entries(codegraph.Graph、routes.route_table、scan.*) → apply_register_prefixes → diff_entries → 写
pages     open_context → openapi_index / proto_rpc_index → pages.build_page(graph.closure…) → 逐页写、删过期页
cards     open_context → cards.load_registry(cards.json) → 没有登记表：propose（默认提议 / --by 草案）
          有：check_registry → [--brief: brief.brief] 或 evidence.inspect × N
          → --write：evidence.apply_drift → findings.open_section → write_missing
template  open_context → roles.assign_roles(入口种类取自 entries.json) → pick_representative
          → skeleton.file_decls / role_decls（top 3 + 占位符）→ roles.role_facts → 写
render    repo_files + load_config → plan_render（拿技能的 templates/*.md 填空）→ 写
resolve   cards.load_registry → entry_groups → check_registry → evidence.load_evidence → report
stale     openwiki_stale（比对 .claims 指纹）→ changed_since（git diff）
doctor    工具 → 配置 → 索引 → 入口索引 → cards.cards_summary → openwiki_stale → plan_render（只比对）→ check_links
```

`open_context` 是 entries / pages / cards / template 共用的开场：`repo_files（git ls-files）→ load_config（wiki.json）→ stacks.load_registry（按 wiki.json 的 stacks 过滤）→ codegraph.open_graph`（只读打开索引，打不开给 `None`）。

按依赖分层、无环，改代码从下往上读：`util` ← `codegraph / scan / routes / evidence / findings` ← `roles` ← `stacks / skeleton` ← `entries / template / render` ← `pages / stale` ← `brief` ← `cards` ← `resolve / doctor` ← `cli` ← `selftest`。

## 3. 改代码的规矩

- **改哪个模块，就跑一遍自检**：`python3 scripts/kw.py selftest`，约 10 秒。哪一组半路崩了，只会丢它后面的用例，汇总行照出。
- **新增子命令**：在职责所属的模块里写 `cmd_<名字>`，到 `cli.py` 注册；在 `selftest.py` 里补一条用例。
- **改生成逻辑**：先确认它不破坏确定性——同一份输入连跑两遍，`git diff` 必须为空。
- **改 `codegraph.py`**：CodeGraph 升级后表结构若变了，自检会先红；只改这一处的 `REQUIRED_COLUMNS` 与查询，不要在别处迁就。`Graph(conn)` 的加载也在 `sqlite3.Error → IndexUnavailable` 的守护之内：`codegraph sync` 正写库时读方会撞上 database is locked，逃出去就是裸堆栈，兜底正则接不上。
- **改 `scan.py` 的 `code_chars`**：语言相关的词法规则（正则字面量、生命周期）只在对应语言生效，调用方必须传 `lang`，自检里各有一条用例。块注释不改变正则判定——注释前后的记号说了算（`return /* c */ /}/.test(x)` 是正则，`foo /* c */ / 2` 是除号）；别在遇到注释时把上一个记号清掉，那会把前一种弄错。
- **读要写回去的文件**（接线文件、卡片、问题清单）：用 `util.read_exact`，不要用 `util.read_text`。问题清单连只读的路径（`pending_findings`）也用 `read_exact`：宽容解码会把「（待补）」变成替换符，没填的行就被当成已填。人写的只读输入（`NOTES.md`）同理：不是 UTF-8 就给一句话。
- **`wiki.json` 里手改的字段解析不了要抛 `KwError`**：`call_depth` 走 `util.call_depth`，别在各处直接 `int(…)`——裸 `ValueError` 会让 pages / brief 一起堆栈退出。

## 4. 几个不直观的设计
每条都是一个为什么，按主要归属的模块分组；跨模块的条目按主责归组，条目里照旧点名涉及的文件。


### 4.1 词法与声明登记（`scan` / `skeleton`）


**词法按语言走。** `code_chars` 的调用方都传 `lang`（`lang_of` 的取值）：ts / vue 连正则字面量一起跳过（`/}/`、`/\//`；判定与 `routes.tokens()` 一致——`(,=:[!&|?{;` 或 `return` 这类关键字后面的 `/` 开的是正则，看的是上一个非空白记号——字符，或一个完整的标识符：空白与换行都截断标识符，所以 `foo` 不带分号换行后接 `return /}/`，关键字仍是 `return`；`=>` 后面的也算（`>` 不在集合里，回头看再前一个记号是不是 `=`）。`return /}/`、`= /}/g` 都算；同一行里闭合才算）；只有 rust 把 `'a` 当生命周期，别的语言单引号包起来的是字符串（TS 的 `'/ping'`、Python 的 `'('`）；反引号字符串只在 ts / vue / go 里跨行（JS 的模板串、Go 的原始串），其余情况到行尾截断。不传 `lang` 是旧规矩（不认正则、生命周期规则对所有语言生效），新代码不要依赖。Python 走 `hash_comment=True`：`#` 是行注释，`//` 不是（整除）——`def f(n: int = 10 // 3)` 的收尾冒号在 `//` 后面，当注释截掉的话这个函数静默不登记；`skeleton.lex` 同一条规矩。函数体落在正则或字符串里的括号上，声明头就会取错位置——函数体进了模板。（`scan.py`、`skeleton.py`）

**函数体 = 范围内最后闭合的一对花括号。** 函数体总是节点范围里最后闭合的，所以不用管签名长什么样。闭括号不在节点末行、也没有 `=>` 的，当作无函数体的声明；Go 的接口方法既没有函数体也没有分号（`type Store interface { Get(…) (T, error) }`），同样算声明，原样登记。有花括号却定位不到函数体的宁可不登记：模板里只会有声明头，函数体一个字符都不进来。（`skeleton.py`）

**注解处理器生成的成员没有源码。** Lombok 的 `@Data` 让索引给 `equals`、`hashCode`、getter、setter 建了节点，可每个节点只占一行，那一行是字段或类的声明，连参数表都没有。它们不是声明：不登记，只单列成 `generated` 计数。这个判定只对函数节点做——单行的字段长得一样，字段却要登记。同理，节点的行范围伸到文件外面是索引过期，单列成 `stale` 并提示 `codegraph sync`，不崩。（`skeleton.py`）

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

**索引器默认不进叫 `build`、`vendor`、`out` 的目录。** 这是 CodeGraph 的内置忽略（任何语言、任何层级，只对 JVM 的 `src/*/java/**/build/` 放行），里面的页面它不解析，没有符号也没有调用边。`entries` 把代码全集里落在这些目录里的源文件点出来，并给出该加进仓库根 `.gitignore` 的取反行（`!**/src/views/**/build/`）——取反是唯一的放行办法，加完跑 `codegraph sync`。（`entries.py`）

**页面路由的栈不认领 `.ts` / `.js` 里的路由节点**，除非自己的路由表或兜底正则对得上那一行，或文件是登记表 `route_file_glob` 列的文件路由（Next 的 `app/**/route.*`）。索引把 `app.all("…")` 这类也当成路由节点，不设这道闸，Vue 的栈会把同一个包里别的框架的接口记成页面。（`entries.py`）

**页面路由按页面文件登记。** 登记表带 `"handler_path": true` 的入口种类（`ts-react`、`ts-vue` 的 `page_route`）是页面路由：处理函数一栏写页面文件的路径，调用链从页面文件的根节点出发（`.vue` 的组件节点是整个文件，不在 `FUNC_KINDS` 里；别的文件取名字等于导入标识符或文件名的顶层函数，再没有取最靠前的）。页面组件名常与文件名相同（`index`），接口处理器都叫 `GET`、`POST`，拿名字登记功能会重名，所以用路径。找页面文件依次看：路由对象里的组件 → 索引给的边（React Router 是 `references`，Vue Router 是 route→组件 的 `calls`）→ 登记表带 `"file_route": true` 时路由节点自己所在的文件（Nuxt、Next 的文件路由）。别的栈不走这条路，Fastify 的具名处理函数照旧按函数名登记。索引里没有这个页面文件的根节点时（解析失败，或默认导出是匿名箭头函数），入口带一份按导入串找到的直接依赖（`imports`），索引页没有调用链就列它。（`entries.py`、`pages.py`）

**路由表自己也读一遍。** 索引对 Vue Router 的对象字面量路由表漏得多（Vue 2 的 `.js` 只认出零头），漏掉的多半也没解析出懒加载的组件。登记表带 `"table": true` 时，`routes.py` 按记号流把 `table_glob`（不写就用兜底正则的 `file_glob`）范围内的文件再读一遍：数组里的对象（前一个记号是 `[` 或 `,`）带 `path` 键的算路由，子路由拼上父路径（`children`、umi 的 `routes` 都一样）；注释里的、模板串动态拼的、`redirect` 的目标对象里的都不算，同一行写几条也各自算。索引没有的补上（来源标 `table`）；组件按路由对象里的 `import('…')`、`require(['…'])`、顶部的字符串（umi 的 `component: './user/login'`，按登记表的 `component_base` 从那个目录算）或导入进来的标识符找到文件，认 tsconfig / jsconfig 的 `paths`，没配置时 `@/` 指所在包的 `src/`。`meta.title` 或路由名写进 `title`，索引页的入口清单多一列「标题」。只有带 `component` 的才算入口：纯跳转的、只用来分组的不算。（`routes.py`、`entries.py`）

**没挂路由的页面组件也登记。** 后端菜单动态下发路由的后台（芋道）、按目录约定路由的 uni-app，路由表里看不到大多数页面。登记表的 `page_file_glob` 列出页面文件的约定（`**/src/views/**/index.vue`、`**/pages-*/**/*.vue` …），`page_file_skip_glob` 排除其中的子组件目录；没被任何路由引用的按文件登记成 `page_file` 入口，调用链同样从页面文件出发。两个栈都认的（Vue 与 uni-app）归 `page_file_glob` 更少的那个。（`entries.py`）

**疑似漏识别对页面路由多一道筛。** `router/index.ts` 多半只是 `createRouter`：页面路由的栈要求文件里出现路由的写法才报。（`entries.py`）

**容器函数。** 路由所在的外层函数（Fastify 路由插件、Go 的 `New()`）自己不是处理函数：回调没有被索引，入口索引页把它标成「容器函数」，调用链按文件级算。判定：路由行晚于外层函数的函数体起始行。（`entries.py`、`pages.py`）

**靠实现接口进来的回调按覆写认。** 监听器、任务类、Coap 资源的方法上没有注解、名字与父类相同：`source: "override"` 的入口种类限定 `file_glob`（`*Listener.java`、`*Job.java`…），沿祖先链（常隔着中间那个抽象基类）找祖先的**抽象**成员（抽象方法、接口里没给实现的方法），子类里覆写了它们的方法才算入口；挂着路由注解的方法不算（那是 http_route）。只认抽象成员是 0.3.4 收的口：从前「与祖先成员同名」就算，芋道 IoT 的轮询调度器继承一个抽象基类、基类里只有 `pollPoint` 是抽象的，覆写基类具体方法的三个模板步骤全成了「事件监听器」。抽象与否索引给不出（签名不带修饰词），`_abstract_member` 读声明原文——从节点起点（第一个注解所在行）到方法体的 `{` 或收尾的 `;`；读不了原文按「是」算，宁可多认。`Graph.members` 同时只返回类自己的成员：嵌套类的成员按行范围落在外层类里，从前被当成外层类的成员，嵌套类里同名的 getter 也跟着成了入口。（`entries.py`、`codegraph.py`、`stacks/java-spring.json`）

**Feign 契约不是服务端路由。** 带 `@FeignClient` 的接口（`-api` 模块里的 `XxxApi`）方法上的映射注解不是服务端路由：`source: "feign"` 把入口记在实现类（`@RestController` 的那个）的同名方法上，触发词用接口注解里的路径——常量一层层解（同一文件的 `PREFIX = ApiConstants.PREFIX + "/dept"` → `/rpc-api/system/dept/get`，`*Constants.java` 里的 `A.B` 按这个文件的 import 认是哪一份同名常量类）。FallbackFactory 这些也 implements 契约，但它们不是服务端，认 `@RestController`/`@Controller`。方法上的注解靠 `scan._annot_block` 回收：以 `{` 结尾的行原本一概当成边界，`@Parameters({ … })` 这类数组式注解（芋道契约接口里常见）就把上面的映射注解挡在外面——触发词解不出来，实现类上少 39 个入口。`_annot_only` 区分「只有注解的行」与「注解和声明同一行的成员」，后者照样是边界（不然它的映射会算到下一个方法头上）。（`entries.py`、`scan.py`）

**接口说明认注解。** 芋道这类仓库不在源码里写 Javadoc，说明全在 `@Operation(summary = "…")` / `@ApiOperation(value = "…")` 上：`node_doc` 在注释与 docstring 都没有时取注解里的那段；`@Tag(name = "…")` 写成索引页页头的「接口分组」；`annot_text` 取注解原文带参数（`@Scheduled(cron = "0 0 * * * ?")` 的时间表达式是定时入口最要紧的信息，太长的——启动类的包扫描——只留注解名）。（`scan.py`、`entries.py`、`pages.py`）

**注册处的前缀与按仓库的扫描覆盖。** 登记表标了 `prefix_at_register` 的栈（ts-fastify）：路由文件里写的路径不带前缀，`register_prefixes` 从装配处的 `app.register(x, { prefix })` 加 import 解析找出每个路由文件的前缀（TS 的 `from "./x.js"` 指 `x.ts`），拼进触发词。第一个实参得是插件本身才算：一个导入进来的标识符（可以带限定：`ns.plugin`），外面至多包一层调用（`fp(routes, {…})`、点号调用头 `ns.wrap(routes)`——带限定的调用头多半是包装工具，内层实参排在候选前面；实参里的注释先剥掉，`register(routes /* 主路由 */, …)` 也认），或者现取的模块 `require("./x.js")` / `import("./x.js")`。几个候选都解析到库内文件时只认第一个（最可能的）：`adminRoutes(deps)` 的前缀挂工厂的路由文件，不挂 `deps` 的文件。导入的具名、默认、命名空间三种写法都认（`as` 后面才是本地名字），默认导入与具名导入写在一起（`import routes, { helper } from …`）两个名字都收。不对整个实参做单词扫描：动态 import 的路径串（`"./routes/things.js"` 里的 `routes`）、内联箭头函数里的标识符撞上某个导入进来的名字时，前缀会挂到无关的文件上，真正服务它的文件反倒没有前缀；箭头函数、function 表达式不算插件。同一个文件挂了几处就有几个前缀：触发词只带第一处，其余的点名（`--json` 的 `multi_prefix`）。前缀去掉尾斜杠再拼（Fastify 把 `/v2/` + `/things` 注册成 `/v2/things`），`/v2beta` 不算已经带了 `/v2`。`wiki.json` 的 `scan` 按栈补 `page_file_glob` / `page_file_skip_glob`——弹窗不是页面，全局登记表不为一家仓库改；写成单个字符串也认，列表里混进非字符串的项、别的形状都报一句话（悄悄滤掉、当作没补的话，改了一轮还以为生效了）。登记表里的 glob（页面的两个、`entry_file_glob`、`suspect_file_glob`、`route_file_glob`、`ignore_globs`、入口的 `file_glob`）同样在 `load_registry` 里归成列表，别的形状报一句话——不归的话字符串被逐字符当成 glob，带 `*` 的匹配所有文件。识别规则的形状同样在 `load_registry` 里查（`_norm_rules`）：`detect` 的规则缺 `file`、写成了对象，`code_detect` 的正则写错，都一句话点名——以前要到认栈时才以 KeyError / re.error 裸崩。（`entries.py`、`stacks.py`）

### 4.3 角色与代码模板（`roles` / `template`）


**模板的单位是「模块 × 角色」。** 一个模块里同一种角色的文件风格统一，合成一份模板：挑一个代表文件，把它每种声明（类型 / 变量 / 函数）最多登记 3 条、名字换成占位符，文件头写同类全部文件的共识与变体（类注解几个里几个、注入什么、函数注解与返回类型的分布、代表里没有的写法带出处）。登记的每一条都来自代表文件里的一条真实声明，只是把名字换掉；不从几个文件的写法里拼，也不由 LLM 手写。认角色时只看顶层类型：嵌在类里的 record（写在 Service 里的 Command、Result）跟着外层走；登记声明时它们也扫出来（`roles.record_decls`，只认索引不建节点的 record 与 object——Kotlin 的 `enum class` 会被正则读成「叫 class 的 enum」，别的种类不扫）。（`roles.py`、`template.py`、`skeleton.py`）

**认角色靠一次很轻的源码扫描，只做 Java / Kotlin。** CodeGraph 不给 Java 的 record 建类型节点（一个 36 个 record 的包，索引里一个都没有），靠索引认不了声明形式与类型名后缀。所以 `type_decls` 只认顶格的类型声明，注解取声明行开头的和上方紧挨着的注解行：参数折行时续行在声明的正上方，向上数括号要先把这一行的净深度算进去；一行里既有注解又有上一个类型声明的（Kotlin 的 `@Service class Foo`）不是注解行。TS、Go、Python、Rust 的角色靠路径和入口种类认。语言不属于所在模块认出的栈的文件不参与，只按模块记个数（多半是还没登记的栈）。测试、生成物、被忽略的路径不参与。认得出是源码、引擎却没有登记器的语言（登记表声称认的 `.sql`、`.proto`）在 `lang is None` 那一关也被放下：不进角色、不进「没归角色」、不进「没参与」，三个桶都看不见，补 `stacks/*.json` 这张药方治不了它。不在 `assign_roles` 里改口径（「没参与」会混进 `.md`、`.json`），由 `unsupported_files` 按同一条「参不参与」的判据（`_sits_out`）单列一栏。（`roles.py`、`template.py`）

**索引的签名各语言写法不同。** Java 是「返回类型 (参数)」，TS / Python / Rust 是「(参数): 类型」「(参数) -> 类型」，Go 是「(参数) 类型」或「(参数) (多值)」。`_sig_parts` 按最外层括号切开（字符串里的括号不算），`_ret_type` 再按语言取返回类型；当成同一种写法解析，Java 的返回类型会读成参数。注解：Java、Python 在索引的 `decorates` 引用里，Rust 的属性在节点的 `decorators` 列，TS、Go 没有——所以这两类角色只列位置、命名、返回类型和入口方法。（`roles.py`）

**角色 id 相同就覆盖，否则追加。** 登记表给默认角色；`wiki.json` 的 `roles` 里 `id` 相同的顶替默认角色（原地），其余排在该栈默认角色后面，所以默认角色优先认。一个模块认出了几个栈、它们都定义了某个角色（Vue 与 uni-app 的 `page`）时，排在前面的栈说了算。栈没认出来、认法不认识、正则写错，都在读角色时报一句话，不静默忽略（`tiers` 的 `match` 写成别的名字曾静默全归兜底档，是前车之鉴，现在读配置时同样拦下）。（`roles.py`）

**同名角色留第一个栈的定义；`.nvue` 也是 vue。** 一个模块认出几个栈、它们都定义了 `page` 时，合并要用 `setdefault`——字典推导式会留第一个栈的槽位、却拿最后一个栈的定义覆盖，和「排在前面的栈说了算」正相反。`SKELETON_LANG` 里要有 `.nvue`：栈登记表承诺了它，`lang_of` 不认的话 `assign_roles` 在 `lang is None` 处把文件整个丢掉——不进角色、不进没归角色、也不计数，模板覆盖率虚高。（`roles.py`、`util.py`）

**扫描顶层类型时，`@` 开头的行不一定有注解名。** 合并冲突残留的光杆 `@`、`@ )` 都会走到「记行号」那一步，注解列表还是空的就 IndexError——每个 .java / .kt 文件都要过这一遍，`stack` 与 `template` 一起崩。所以只为本行实际找到的每个名字各记一次行号（顺带治好一行多注解只记最左的那个）；找之前先只留代码部分（`_code_only`：字符串的内容抹掉、`//` 与 `/*` 起的注释截掉）——注解行尾常跟一句说明（`@DS(x) // 再开启 @Transactional 事务`），参数里也常有带 @ 的字符串（`@PreAuthorize("@ss.hasPermission(…)")`），那里面的 @X 不是注解，不然会被计进「类注解」，证据还会指到一行其实没有它的代码上；剥泛型要剥到稳定为止，`Registry<Map<String, Integer>>` 里的 `Map` 不是继承。（`roles.py`）

**top 3 怎么排。** 写法键 =（类别，类型的种类，注解集合，修饰词，是否公有 / 导出，名字前有无括号组），代表文件与同类文件用同一个 `shape_of` 算，否则对不上号。分数是同类文件里出现过这个键的文件数（`template.shape_files`，一次构建里每个文件的声明只算一遍）。排序：与文件同名的主声明最前 → 分数多的在前 → 公有 / 导出的在前 → 源码顺序，嵌在函数里的函数排在后面；写法相同的只留第一条，每类最多 `TOP_N` 条。修饰词必须进键：不带的话，私有静态辅助方法（注解集合也是空）会和构造函数同分，靠源码顺序挤进前三，`@ExceptionHandler` 反而落选。（`skeleton.py`、`template.py`）

**入口种类记在处理函数所在的文件上。** 角色的一种认法是「这个文件有哪种入口」（`entry_kind`）。页面路由声明在路由表里、处理函数是页面组件：记到路由表上，路由表文件就成了「页面」，页面组件反倒没有任何入口种类——路由挂上的 `.vue` / `.tsx` 页面全部落进「没归角色」。所以 `build_template` 把每条入口的种类与触发词记到 `handler_id` 所在的文件上，没有处理函数的才记在入口文件上。（`template.py`）

**旧清单要在写新清单之前读，删除要排在写盘之前。** `template --write` 靠上一份 `manifest.json` 找出不再产出的文件；写在读之前，读到的就是新清单，过期产物永远删不掉（原来就是这样，自检没盖到）。删除只限 `knowledge/template/` 之内、且不是 `NOTES.md` 的文件。清单是过期产物的唯一记录：先写新清单再删，中间一断（Ctrl-C、写盘失败）旧清单已经没了，过期产物永久留在盘上。清单读不了、被手改坏时当作没有（重生成不能反过来被它拦住），代价是那批产物对不了账、也不会被自动清——所以盘上不在清单里的模板每次都点名。删除与写盘的 `OSError` 转成 `KwError`：`cli` 只捕它，不转的话产物全部写完之后裸栈崩、汇总行不出，看着像写失败了。越界守卫两边都按解析后的路径比：只解析目标、不解析基准的话，`knowledge/` 是符号链接的仓库一条模板都写不出来（`pages` / `cards` 早就两边都解析）。（`template.py`）

**补注有两种键。** `### 模块::角色` 渲染在模板文件头；`### 路径::符号` 只对代表文件里**登记进了模板**的声明生效，渲染在该声明上方并标明键（写类名则对该类里的声明生效）。没登记的——代表文件里的、同类其它文件上的——附在模板末尾，一条不丢；这两种之外的才报「对不上符号」。只有标题、没有正文的键不登记：算「有」的话统计说有、TODO 说没有，模板头还让人去写一个已经写了的键。四个数勾稽——角色级 + 符号级 + 对不上符号 = 生效区里有正文的键数（符号级只数用上了的）。（`template.py`、`skeleton.parse_notes`）

**分层角色写 `kind: layer`。** `wiki.json` 的角色只写 glob 时被当成「用户点名的」：与默认角色按路径重叠就会每次报「跟用户确认」。分层角色（`**/utils/**` 这种）加 `"kind": "layer"`：按顺序认，撞上默认角色不报重叠。别的 kind 取值给一句话。（`roles.py`）

**`.tmpl` 后缀。** 模板文件保持代表文件的扩展名（`controller.java.tmpl`），再加后缀，构建与 lint 都不会把它当源码，不必为它改每个仓库的工具配置。

**没归角色的目录跨模块按文件数排。** 控制台只列前 25 条、README 列前 150 条；以前先按模块名、再在模块内排序，模块名靠后的大目录会被截掉，确认点 ④ 看不见它们。（`template.unroled_rows`）

**点名角色与现有角色的重叠一行最多列 10 个文件**，更多就数个数；「没参与」只在模块真有栈认出的角色时报——模块一个栈都没认出来时角色表里只有点名的 glob 角色，报了也是噪声。重叠的裁决项（哪个文件、现在归谁、overlap 怎么写）README 里也有一份：要用户动手的事只印在控制台，终端一滚就没了。（`template.py`、`roles.py`）

**控制台与 README 是同一份报告的两种排版。** 汇总句、「没参与」的一句、没归角色的目录、还没说明的角色、点名角色的重叠都从 `template.report(stats)` 取。从前两个渲染端各算一遍（排序键逐字重复、汇总句两套措辞、没有测试比对两端），覆盖数双计、补注四个数不勾稽这类口径缺陷都活在这条缝里。（`template.py`）

**统计按文件算，不按角色累加。** `overlap: coexist` 下同一个文件属于两个角色，按角色累加的话覆盖数、生成成员、过期节点都双计。`scan_file` 让每个文件一次构建里只扫一遍，缓存里那一份同时供共识计数、登记与统计用。过期节点查的是同类的全部文件、不只代表：只扫代表的话，19 个同类里 18 个过期，`file_decls` 把它们的节点静默丢出共识统计（分母照算 19/19），报告还印「对不上 0 个」。超读入上限的文件另列一栏：后半截的节点越界不是索引过期，开 `codegraph sync` 这张药方是开错了。（`template.py`）

**`wiki.json` 的模块路径读的时候归一。** 手写成 `"svc/"` 或 `""`：`module_of` 匹配时去了尾斜杠、返回的却是原样，`rel_path` 又按裸 `len(路径) + 1` 切——`svc/src/a.java` 被切成 `rc/a.java`，产物路径带双斜杠。`stack --write` 自己只写 `.` 或不带斜杠的目录名，`load_config` 读的时候归一成同一种写法，所有命令一起好。（`util.py`）

**仓库根的目录别名要让路。** 模块 `.` 的模板目录叫 `_root`；真有个模块叫 `_root` 时两份模板写进同一个路径，后写的静默盖掉先写的——别名被占就再加一个下划线。（`template.py`）

### 4.4 知识卡片（`cards` / `evidence` / `findings` / `brief` / `resolve`）


**证据链接是转义过的。** 索引页的链接经 `md_path` 转义（括号、空格、中文），卡片模板要求照这种写法引，所以 `parse_refs` 先解码再找文件——原样就找得到的文件（文件名里本来就带 `%20` 字样）不解码，所以它要 `root`，`apply_drift` 传的是同一个；doctor 的链接检查（`check_links`）也是这条规矩，不然卡片说新鲜、体检说目标不存在。反引号写法里直接写原路径，可以带空格，不能跨行；一格反引号里夹着散文塞了两处引用的不算证据。修行号漂移（`apply_drift`）按出现位置逐处改：同一行段的链接与反引号两种写法都改到，两条证据前后互换时也不会把刚改好的那一处再改回去。卡片的 front matter 容得下 BOM 与 CRLF。（`evidence.py`）

**证据指纹盯行段，不盯整文件。** 卡片里的每个证据链接（`相对路径#L起-L止`，或反引号里的 `路径:L起-L止`）指向一段行，指纹是这段行的内容哈希。整文件哈希在几页叙事上够用，但一张卡会引用几十个文件，共享的大文件每次切片都变，按整文件算就会每次全部过期。行段之外的变化不会触发，所以模板要求证据取最小行段。（`evidence.py`）

**行号漂移与过期分开判。** 同一位置的行段哈希变了，先在文件里找一段同样行数、哈希相同的窗口（多处命中取离原位置最近的）：找得到是漂移，`--write` 时改掉卡片里的行号；找不到才是过期。指纹里还存着卡片正文的哈希：正文变了（agent 重写过）就重新盖戳，不再跟旧指纹比。（`evidence.py`）

**漂移时锚点与链接文字一起改。** 卡片模板把行号写了两遍：`[文件:L起-L止](路径#L起-L止)`。只改锚点的话卡面上留着旧行号、状态却是「新鲜」——`apply_drift` 认紧挨在链接前面、文字里带着这条证据旧行号的方括号（文件名带冒号，或只有行号），一起换；引的是别处行号的不动。0.3.1 及之前修过的漂移只改了锚点，`cards --write` 对新鲜的卡顺手按锚点把文字改齐（`heal_labels`）：文字变了指纹重记，但不算新卡、不在问题清单里留位。heal 只认模板写法的标签——纯行号 `[L2-L3]`、或文件名与锚点文件对得上的 `[a.rs:L2-L3]`；前缀是别的文字的（`[历史位置:L9]`）是有意的交叉引用，与 `apply_drift` 的「引的是别处行号的不动」同一条口径，不改写。标签与链接之间折了行的，改完把行尾的换行接回去（`$` 锚匹配在换行之前，丢了它每写一次卡就重排一次）；heal 落盘后同样清 `LINE_CACHE`——同一轮里后面的卡可能引用这张刚改过的卡。（`evidence.py`、`cards.py`）

**找漂移的行段有上限。** `find_window` 逐窗口重哈希，行数 × 行段超过 400 万就不找了、当过期——宽引用在大文件里要跑上几分钟。说明里写明是「太宽没找」而不是「内容变了」，给的数是这个文件里做得到的（80 与「上限 ÷ 文件行数」取小）：六万行的文件里 80 行的引用也会超上限，照一句「收窄到 80 行」做了还是过期。不用整卡重写——引用收窄、行号对上，重新盖戳就恢复。真遇到再换滚动哈希。（`evidence.py`）

**功能 id 只出 ASCII。** 默认提议把组名折成 `[a-z0-9-]`（中文目录折成连字符）；名字全折没了还重名的（纯中文的组名）带短哈希。否则 `--write` 落盘的登记表过不了自己的 `ID_RE`，下一次 `cards --write` 整张被拒。（`cards.py`）

**默认提议的功能 id 不重名，也不带通用目录名。** 组名重名就一级一级往上带父目录（三个 `commands.rs`、几百个 `index.vue`），带到不重名为止；`src`、`views`、`pages` 不进 id（`web-antd-crm-product-index`，不是 `web-antd-src-views-crm-product-index`），去掉后分不开的（`views/x` 与 `pages/x`）再带回来。（`cards.py`）

**登记表认入口的四种写法。** 入口名、`文件名::入口名`、`文件路径::入口名`、文件路径（只收没有处理函数的入口）。裸入口名命中多个文件算歧义；同一个文件里重名（按平台各写一份的命令）不算。不同目录下还有同名文件时（多模块仓库的 `UserController.java`），「文件名::入口名」本身就有歧义、报错里会提示，要写全路径，`ref_of` 与 `resolve` 的建议这时直接给全路径；仓库根下的文件写成 `./main.rs::入口名`——不带目录的话，它的全路径与文件名是同一个写法，分不开。兜底正则扫出来的入口没有处理函数名，所以 `cards` 要有 CodeGraph 索引。（`cards.py`）

**登记表可以给功能声明档。** `card_path(feature_id, picked, declared)`：跨档的功能不声明 `tier` 时落在哪一档取决于第一条入口——调整 `entries` 顺序卡片就会「放错位置」。提议与登记表两边的入口数都按「名字解析成入口、按入口 id 去重」算，落盘前后口径一致；入口名单截断带省略号，报错的清单截断带「…共 N」尾注。表头的入口数按去重算、共用的注明重复计了多少；缺卡只在状态列点名一次，含标题的完整清单在 `缺卡清单.md`——它与 `--write` 会写的内容逐字比过才说是最新的，手改过登记表之后报「还是旧的」，没跑过 `--write` 报「还没落盘」，都让人以状态表为准。声明的 `tier` 要是档的 id：字符串，且在 `wiki.json` 的 `tiers`（`check_registry` 的第三个参数）或入口组实际归的档里——没给 `tiers` 的调用方（体检、resolve）按后者核，不能只有 `cards` 命令拦。拼错了归「登记表写错」，卡落回入口自己那一档，不然会落出一个各处都不报的孤儿目录；`doctor` 把写错的处数报在「知识卡片」一项，`resolve` 在功能下面带一行。`entries` 里混进非字符串记「认不出」，也不留在 `refs` 里——缺卡清单拼「入口」列时 `join` 不到它；`entries` 整个写成标量同样记「认不出」并归空——不拦的话 `missing_rows` 对着标量 `join` 裸崩（int）或把字符串逐字符印进缺卡清单；`title` 不是非空字符串回落到 id。`features` 里混进非对象只记「缺 id」，不裸崩；`tier` 声明成空串同样报 `bad_tier`（`""` 不可能是档 id，放过去卡落在哪一档取决于 entries 顺序）。登记表顶层的 `tiers` 在 `load_registry` 核形状（档 id 的字符串列表）：写成字符串会被 `set()` 逐字符拆开，档一个都对不上、uncovered 静默归零，汇总表还印出一串字母；顶层 `tiers` 里拼错的档 id（不在 `wiki.json` 的 `tiers`、也不是入口组实际归的档）记 `bad_want`、同样拦 `--write`——放过去 uncovered 会被静默清零。`skip` 的理由要是字符串：`resolve` 把它直接拼进一句话，不是字符串就 TypeError 裸栈。登记表的 tiers 指定的档在入口索引里一条入口都没有（`entries.json` 早于 `wiki.json` 配档扫描）时报「先重跑 `entries --write`」，`--json` 里带 `entries_stale`——不然 uncovered 是空的、报告干净得像没事。`--json` 只输出、不落盘，与 `--write` 同用直接报错（与 `stack` 同一条：从前打出 JSON、退出码 0，却一个字不写）。（`cards.py`）

**定目标先认准的、再认模糊的。** `kw.py resolve <词>` 依次认功能 id → 入口（名字、`文件名::入口名`、文件路径、HTTP 路由）→ 标题或 id 里的词 → 入口里的词。HTTP 路由不进登记表的字典（兜底正则扫出来的入口没有处理函数名），所以在这里按触发词再认一次，只报路由那一条，不带上同一个处理函数的别的路由。退出码 0 = 每个词都对上一个功能，1 = 有要用户点的（对上好几个、入口没归功能、没找到）。新登记的建议写法一律带文件名（`qualified_ref`）：以后别处出现同名入口，登记表也不会因此写坏。登记表、入口索引读不了时转成 `KwError`，由 `cli` 打成一句话、退出码 3。（`resolve.py`）

**上游调用点靠名字。** brief 把入口名当整词在别的代码文件里找（`invoke("命令名")`、路由路径字面量），再沿 `calls` 边往上找调用方。入口名是常见词时会很吵，所以只是线索，不是结论。（`brief.py`）

**brief 给相对前缀与文件型入口的注释。** 卡片在 `knowledge/cards/` 下，写卡最常错的就是把到仓库根的相对路径写少一级——brief 直接给出前缀。前缀按卡片目录的路径段数出来（到仓库根 N 层、到 `knowledge/` 根 N−1 层）：`relpath` 会按启动目录和仓库所在的绝对路径算，层数跟着变。迁移、proto 这类没有处理函数的入口，把文件头第一行注释带进现有说明列（按文件名归功能容易猜错，写卡的人得看见它是什么）：只读前 8KB，去掉收尾的 `*/`，跳过 shebang。（`brief.py`）

**问题清单靠脚本留位。** 「每批写卡都把发现记下来」是流程要求，只写在说明里会被忘。所以盖戳时由脚本在 `knowledge/cards/问题清单.md` 文末追加一节，给这一批每张卡留一行「（待补）」；agent 核对完把这一行换成真话。`cards` 解析清单里的表格：首列是卡片 id、第二列是空的或「（待补）」就算没记，退出码 1。只算盖过戳的卡——没盖戳的卡要到盖戳时才得到它那一行。清单不是 UTF-8 时，读（`pending_findings`）与写（`open_section`）两条路径都报「读不了」：只读那条放宽的话，没填的行会被当成已填，`cards` 与体检给出没事的假结论。只有 CR 的旧式行尾在读与写两条路径上都先统一成 LF（`util.cr_to_lf`：`(?m)^## ` 数不出批号，按 `\n` 分行会把整个文件当成一行，只认得出第一行的待补）。（`findings.py`）

**缺卡不拦，但要留痕。** 卡片按需写（SKILL.md 的「写卡」）：登记表里有这个功能、还没有卡是常态，所以不算没做完。检查不删：`cards` 把缺卡的功能点名列出，`--write` 时写 `knowledge/cards/缺卡清单.md`（一行一个功能；没有缺卡就删，免得留一份过期的），体检把它当提醒、点名（体检只在 FAIL 时才非零）。退出码只看过期、开头不对、待盖戳、入口没归功能、卡放错了位置或没写 `card:`、问题清单没填。（`cards.py`、`doctor.py`）

**卡片状态把失效的入口索引页链接算进去。** 卡片开头「入口索引页」那行是不带行号的链接，不是证据，指纹管不到：索引页改名、合并之后（引擎的规则变了，或代码重构了）卡片照样「新鲜」，从前只有体检的链接检查报（芋道 3 张卡 5 处死链挂了一轮）。`evidence.dead_page_links` 找指向 `knowledge/entries/` 而页面不存在的链接：盖过戳的卡报「过期」、说明里点名是哪个（改指链接再盖戳即可，不用整卡重写）；没盖戳的报「待盖戳」、证据表给空，`--write` 不给它盖——盖了就是一张永远「新鲜」的坏链卡。围栏里的、指向别处的、外部链接不管。（`evidence.py`、`cards.py`）

**`cards --by package|route` 出规则草案。** 没有登记表时不必只看「一页一功能」的兜底：`package` 按「模块 × 域」（模块短名去掉全体后端模块共有的前缀、以及有同名兄弟才有的 `-server`/`-api` 后缀；不同路径下的同名模块——`a/core` 与 `b/core`——短名带父目录，剥后缀会与真实模块撞名的——`svc` 与 `svc-server`——不剥），`route` 按路由路径的前两段；前端按 `views/<一级>/<二级>`，认不出路由的（trigger 是文件路径、单段路由）与 `pages/**`、`app/**` 这类布局退到页面文件路径的目录段，不再全并进一个 `fe-shell`；中文目录折成连字符后撞名的（`fe-订单管理-list` 与 `fe-用户中心-list` 都折成 `fe-list`）加短哈希拆开；前端档不叫 `frontend` 时按「这一档的入口多半是页面文件（.vue/.tsx/.jsx）」推导（`_fe_tiers`），不静默走后端分支。每个功能带它装了哪些控制器类，切错了能看见。草案盖全部档，`tiers` 列全 `wiki.json` 的档——沿用默认提议的「只写第一档」的话，别的档的入口没归功能也不报。OpenWiki 说明里的模块按一级目录归并、忽略项只写本仓库自己加的、`manual` 写成「手工登记的入口」。（`cards.py`、`render.py`）

**补注与清单都有上限。** 缺卡清单的「入口」列每个功能最多 5 个名字、其余写「共 N 条」；`cards` 的缺卡行超过 12 张就不再逐行打印（有卡的和有毛病的照旧逐行）；默认提议最多 40 行；`stack` 的「没归角色的文件」按模块只列前 8 个。几百个功能、几十个模块的仓库里，这些本来会是一两千行的输出。（`cards.py`、`stacks.py`）

### 4.5 索引页与调用链（`pages` / `codegraph`）


**调用边按可信度分两层。** CodeGraph 给每条 `calls` 边带 `metadata.confidence`（0.9 / 0.65 / 0.4…）与 `provenance`（`heuristic` = 接口→实现的动态分派）。装图时 `Graph.calls` 只收可信的：置信度不低于 `STRONG`（0.9），且被调方讲得通——同一个文件、同一个工程（顶层目录）、或者 Java 的调用方文件里提到过被调方所在的类（或它祖先：导入的、同包的、往上一层工程里任何一个类型的祖先——接收方的类型常从泛型里推出来）、或者被调方是索引器合成的接口→实现。其余的进 `calls_weak`：索引页的调用链只列可信的，弱边单独一行「按名字推断、待核」；`Graph.callees` 两层都给（找路由处理函数宁多勿漏）；`brief` 的上游调用点跟 `callers` 走（可信）。多模块仓库里同名方法成百上千（`get`、`create`、`convertList`），不分层的话一页「深层可达」里近半是别的模块的同名方法。（`codegraph.py`、`pages.py`）

**索引页慢在「这个文件是不是测试」。** 每页几千条调用边都要问一遍，`is_test` 按路径缓存，各页共用。（`pages.py`）

**索引页的处理方法列名字在前。** `名字（签名）`：光给签名的话 Go 页整列都是 `(w http.ResponseWriter, …)`，认不出是哪个函数。（`pages.py`）

### 4.6 接线与体检（`render` / `doctor`）


**接线文件原样读、只动标记块。** `AGENTS.md` 这些文件是别人的，写回去时行尾要原样：CRLF 的文件接线之后还是 CRLF（新加的块跟着用它的行尾；`util.eol_of` 按多数行算，LF 为主混了一行 CRLF 的算 LF，CRLF 为主、末行被 LF 工具追加过的算 CRLF）。`AGENTS.md` 里有 start 标记却找不到它后面的 end 标记（被手改坏了）时报错、退出码 3，不追加第二份——那样页面上会有两张路由表，而且每次刷新都留着第一份的陈旧内容；start 之前出现过 end 标记的原文（文档里引用了它）不算。doctor 对路由块用同一条判定：有 start 没 end 记失败项，不报 ok 再开一张兑现不了的药方。`CLAUDE.md` 的指针只认 `@AGENTS.md` 独占一行、且不在 ``` 围栏里（`util.agents_pointer`；只按真换行分行，只有 CR 的也认），render 与 doctor 用同一个判定：体检提醒了缺指针，`render --write` 就补得上——标记独占一行、在围栏外的那一节还在、只是指针行被手删的，只把这一行补回标记后面（`util.bare_line`），不再追加一节；标记只在围栏里当示例的，指针落到文末新追加的一节，不往围栏里插。围栏按长度配对（`util.fence_state`，体检查链接是同一条规矩）：四反引号块里引着 ``` 示例的，按「每行一翻」的老写法，块后面的标记行会被当成「那一节还在」，指针被补进围栏里——体检照样说缺，每跑一次 render 多补一行。体检比对路由块内容时两边先统一行尾（`util.to_lf`）：CRLF 的 AGENTS.md 里块是 render 按 CRLF 写的、模板读出来是 LF，不统一就永远「不一致」，`render --write` 又修不掉。接线文件（`AGENTS.md`、`CLAUDE.md`、`.gitignore`）读不了时 render 停下，doctor 报「读不了」失败项、照 `read_exact` 的原话写明是「不是 UTF-8」还是「没有读权限」；`.openwikiignore`、`openwiki/INSTRUCTIONS.md` 第一行的抬头被用户改过时同样归用户：render 不去读，它们是什么编码都不该拦住接线。（`render.py`、`doctor.py`、`util.read_exact`）

**冷启动没有 CLAUDE.md 时 `render --write --claude-md` 建一个**只含 `@AGENTS.md` 指针的：Claude Code 只读 CLAUDE.md，没有它就不会加载 AGENTS.md 的路由块。`doctor` 对「有路由块、没有 CLAUDE.md」提醒。（`render.py`、`doctor.py`）

**两个生成物抬头还在，就跟着配置走。** `.openwikiignore` 与 `openwiki/INSTRUCTIONS.md` 以前「建过一次就归用户」：`wiki.json` 里新加的忽略项永远传不到 OpenWiki（`.openwikiignore` 是它唯一的忽略清单），`doctor` 也不查。现在只看第一行——仍是 kw 写的抬头就每次重生成（只读第一行来认抬头，按字节比内容，读不出编码也重生成）；用户改了抬头才归用户，`render` 不读、不动、如实报「归用户维护、没动 N 个」。`doctor` 用同一条 `plan_render` 比对，落后于配置就提醒。`knowledge/README.md` 没有抬头这一说：它是走查页的目录，`plan_render` 每次都重生成，`doctor` 也拿它比对——走查页增删、改了开头的「是什么 / 交付坐标」之后没重跑 render 就提醒（链接检查只抓得到被删的那一篇，新写的、改了抬头的抓不到）；三个文件读不了时如实提醒、不比对。（`render.py`、`doctor.py`）

**Makefile 里不写本机绝对路径。** 技能装在家目录下时 `KW ?= $(HOME)/…`，别的机器、别的用户名也能用；装在家目录之外才写绝对路径。（`render._kw_make_ref`）

**INSTRUCTIONS 的模块清单按忽略项过滤。** `render.code_areas`：`wiki.json` 的 `modules` 是 `stack --write` 那一刻的快照，照抄会把已忽略的脚手架、没代码的配置包列进 OpenWiki 的目标——只留按 `ignore_globs` 过滤后还有代码文件的模块。代码文件 = 模板层认的语言（`lang_of`），或扩展名在仓库所用栈的 `entry_exts` 里——只有迁移、proto 的模块也有入口、也进候选主题行，不能光从这一行掉出去；`modules` 写成字符串也认（与 `util.module_of` 同一口径）。候选主题行 `topic_lines`：入口多的在前，根模块显示成「（仓库根）」。（`render.py`）

**体检的「仓库根」问的是用户指的目录。** `cmd_doctor` 先把 `--repo` 上升到 git 顶层再体检，所以要把原路径传给 `doctor(at=…)`——拿上升后的根去比，这项永远通过，在子目录里跑也报 ok。是不是根由 `git rev-parse --show-prefix` 说了算（在顶层是空的）：拿路径字符串硬比，macOS 上大小写敲得不一样就误报。（`doctor.py`）

**`.gitignore` 里有没有这一项，认等价写法。** `/.codegraph/`、`**/.codegraph/`、`**/.codegraph/**`、`.codegraph/**/`、`.codegraph/`、`.codegraph` 是同一项；不然体检报假提醒、`render` 再追加一行语义相同的。（`util.gitignored`）

**体检的三张新药方。** 路由块在而它指向的层（`knowledge/entries/`、`openwiki/`）不在 → 「AGENTS.md 指向不存在的层」：删过一半的仓库里，新会话照着 AGENTS.md 走会被指到空处。`openwiki/` 这一半分两种：目录整个没了才算悬空——render 写路由块时一定写出 `openwiki/INSTRUCTIONS.md`，看路由块就知道是之后被删的；只认 OpenWiki 自己写进 AGENTS.md 的块（`<!-- OPENWIKI:START -->`）来作证的话，手粘的路由块、OpenWiki 改了标记写法，这一半永远不响。目录还在却一页都没有，是引导流程走到接线、还没 init 的样子，不算悬空，要那个块来作证。仓库里有 OpenWiki 的定时工作流而托管不在 GitHub → 提醒删掉：`openwiki_begin` 一 init 就写它，不管仓库托管在哪。名称列按显示宽度对齐（复用 `stacks.pad`）、列宽跟最长的一行走。（`doctor.py`）

**体检不能自己先崩。** doctor 是来报告坏状态的：它读的状态文件读不了（没有读权限、该是文件的地方是目录）或被手改坏形状时，要照实报一行，不能裸栈退出——退出码 1 还和「体检有失败项」撞在一起，脚本分不出。读 JSON 的加载器（`load_config`、`load_registry`、`load_evidence`）把 `OSError` 包成 `KwError`（下游只认 `KwError`），其余各处捕 `(OSError, ValueError)`。`manifest.json` 的 `files` 得是路径列表：缺了、写成字符串、混进数字都报失败并让人 `template --write`（以前混进数字是 `Path / r` 的 TypeError，缺了键反而报 ok「0 个产物」）；`template --write` 读旧清单时跳过非字符串的条目——体检开的药方，不能反过来被它绊倒。`.mcp.json` 的 `mcpServers` 不是对象时当作没接。目录本身不可读不在此列：Python 3.12 的 `Path.exists()` 自己会抛 `PermissionError`。（`doctor.py`、`util.py`、`cards.py`、`evidence.py`、`stale.py`、`template.py`）

**链接检查的认法跟 GitHub 走。** ① 目标里成对的括号是路径的一部分：`LINK_RE` 以前截在第一个 `)`，`[a](订单(新).md)` 被当成目标 `订单(新`，体检误报「目标不存在」（硬失败），而 GitHub 上这个链接点得开——现在裸 `(` 不进第一段、括号只成对进（CommonMark 口径：括号不成对的本来就不是链接），只认一层，嵌套的 `a(b(c)).md` 照旧截断。② 链接文字是一张图（`[![徽章](b.svg)](page.md)`）：以前被当成「文字是 `![徽章`、目标是 `b.svg`」的链接，报的是图的路径，真正的目标没人查；现在 `LINK_RE` 不收以 `![` 起头的文字，`IMG_LINK_RE` 查外层的目标，图本身与纯图片一样不查。③ 同页锚点 `[x](#小节)` 以前不查（判定里要求有路径）；现在目标就是本页，标题按目标页读一次、缓存着比（本页的目录会指向同一页几十次）。④ 标题除了 ATX（`## X`）也认 setext（正文行 + 下一行 `===` / `---`，GitHub 两种都生成锚点）；围栏里的不算，YAML front matter（OpenWiki 的页都带）整个跳过——收尾那道 `---` 不是下划线。（`doctor.py`）

### 4.7 叙事层保鲜（`stale`）


**叙事层指纹两种都比。** OpenWiki 的证据有 `repo-file-v1`（整文件 sha256）与 `repo-lines-v1`（行段）两种，后者在真实仓库里占八成——只认前者等于 `stale` 基本是盲的。`repo-lines-v1:sha256:<首行哈希>:<base64>` 的 base64 **不补 `=`**（先补位才解得开），里面只有首行、末行与前后各几行上下文的哈希：原地首尾行对得上就是新鲜；对不上就在文件里找原文搬到了哪，首尾行加上下文都对上才算找到（行号漂移不算过期）；找不到才是过期。行段中间的行改了而首尾没动看不出来——指纹里没存，OpenWiki 自己也只存这些。版本格式不认识的证据计入 `unsupported` 单独报，不混进「证据 N 条」：没比对过，不能当成没过期。（`stale.py`）

**叙事层建没建看页面，不看目录。** `render --write` 一跑就写出 `openwiki/INSTRUCTIONS.md`，光看目录在不在会把「一页都没生成」当成已建，`doctor` 与 `stale` 跟着说「没有过期页」。现在要有说明文件以外的页面、Claims 或上次更新的元数据才算存在；只有说明文件时报「里还没有页面」。（`stale.py`、`doctor.py`）

**stale 点名「上次更新之后改过什么」。** `.page-manifest.json` 里各页的 `gitHead` 全部一致时，`changed_since` 用 `git diff --name-only` 加未跟踪文件算出之后动过的源文件（不含 `openwiki/`、`knowledge/`、`.openwikiignore`，与 `render` 写的接线文件 `WIRED`——引导流程里 `render --write` 之后、提交之前它们必然是改过的；也不含 `wiki.json` 的 `ignore_globs` 与默认忽略项盖住的文件——`.claude/CLAUDE.md` 改一行配置不该每次都算「源码变了」）。`gitHead` 只认提交号（十六进制）：这个文件随仓库提交，原样传给 git 的话以 `-` 开头的内容会被当成选项（`--output=路径` 能写文件）。指纹元数据里的计数字段不是整数（sidecar 被手改坏了）算过期，不裸崩；行数是负数的也算过期——负 count 会让首尾行断言负下标从文件尾取行，已损坏的证据可能被碰巧判成「新鲜」。gitHead 不是提交号（分支名、`HEAD`）时「改过哪些源文件」算不出来，`stale` 点名它——不点名的话与「什么都没改」分不开。——证据指纹没变的页，语义也可能过期，写页的人要知道对着什么核。没盖戳的卡链接指空时状态是「待盖戳」、毛病写进说明，不说「过期」——它没有可过的指纹；这时证据表给空，`cards --write` 靠它知道不给这张盖戳：盖了，假指纹进了 `evidence.json`，下一遍就成了「过期」，还在问题清单里留一行待补。（`stale.py`、`render.py`、`evidence.py`、`cards.py`）

### 4.8 配置与底层（`util`）


**入口索引读坏了就是读坏了。** `util.entry_groups` 按 `GROUP_SHAPE` / `ENTRY_SHAPE` 校验：组与入口的每个键都在、类型也对（`cmd_entries` 写的就是这些）。下游各命令都是直接下标取，手改瘦身过的文件在这里拦下、抛 `KwError`，各命令给一句话，doctor 记失败项、不再同时提醒「0 条入口」或让人去跑 `pages --write`。各处开的药方都是「先运行 `kw.py entries --write` 重生成」，所以这条命令自己不能被坏文件绊倒：上次的索引读不了就当没有、直接重建。形状齐全但 `entries` 为空的组也拒——`build_page` 会取第一条入口，空组越界。索引页只写 `knowledge/entries/` 之下：手改过的 `page` 指向别的文件（`AGENTS.md`）时 `pages --write` 先全查、一个字节不动，和卡片的越界闸同款。（`util.py`、`doctor.py`、`entries.py`、`pages.py`）

**wiki.json 的形状在读的时候核。** 下游各命令都是直接下标取、当列表用：`tiers` 写成 `["frontend"]`、列表清成 `null`（`"ignore_globs": null`）会让 entries / pages / template 裸崩出堆栈。`util.load_config` 把 `ignore_globs`、`stacks`、`modules`、`tiers`、`roles`、`extra_entries` 的形状核一遍，不对就一句话说清哪个键该是什么样（退出码 3）；`tiers` 的 `match` 写成单个 glob 也认，读进来归成列表，缺了或是空列表就报错（这样的档永远匹配不上，放行就静默全归兜底档）；`tiers` 的项必须有非空的 `id`——放行漏 id 的项，`tier_of` 会归进兜底的 `misc` 而 `tier_ids` 算出 `None`，入口目录与卡片目录各处对不上。`entry_groups` 同一条口径：`groups` 键被手改删掉的入口索引不静默当空表，照样给「重生成」那句话——空表会让体检开「补栈识别」的错药方。体检给坏配置记一项失败（别的命令都因此退出，体检不能只说 ok）；`existing_config` 把 `KwError` 吞成空配置，所以 `stack`——修复的入口——不被坏配置挡在门外。（`util.py`、`stacks.py`、`doctor.py`）

**git 仓库里代码全集走 `git ls-files`。** `util.repo_files` 曾把 `rev-parse --show-toplevel` 的输出原样（带结尾换行）传给 `git -C`，`ls-files` 必败而 stderr 被吞，于是所有 git 仓库都静默退回 `os.walk`：被 `.gitignore` 忽略的构建产物、`.env` 全进了代码全集，文件数与模块表跟着虚高，没入库的 `dist/` 也被当成「入库生成物目录」。现在先 `strip()`；目录遍历只留给不是 git 仓库的目录。是 git 仓库而 `ls-files` 失败（git 出错、大仓库超过 120 秒）时报一句话，不退回 `os.walk`：按目录遍历的范围与 git 的不同（被忽略的产物算进来），`--write` 会照另一个范围重写整份索引，下一次又换回来。唯一例外是体检：`doctor` 里这一处调用包了 try，失败只把「索引与文件对得上」记成一项 warn——体检的职责是给出全貌，不能自己先崩。同理「登记表写错」一项在入口索引缺失或为空时不报：每条入口都「认不出」是索引的事。（`util.py`、`doctor.py`）

**托管方只看主机名，但镜像域名也要认。** `util.host_key` 按两种写法取主机名：带协议的取 `//` 之后、第一个 `/ ? #` 之前的授权段（去掉用户信息与端口，所以路径里的 `@` 不在其中）；scp 写法取「用户@」之后、`:` 之前，不带用户名的 `github.com:o/r.git` 也取得到，本地路径取不到。主机名按 `.` 拆开后，有一段等于 key（`git@ssh.github.com`），或是 key 带一串数字的镜像域名（`gitee199.com`），就算该托管方。只在整条地址里找字样不行——`git@github.com:acme/gitee-mirror.git` 会被当成 gitee；只认「等于 key 的那一段」也不行——`gitee199.com` 会掉成 other，用户真实的远端就是它。（`util.py`）

**读文件有上限，只在默认上限上提醒。** `util.read_text` 默认最多读 4MB（`READ_CAP`）。按行号取内容的调用方（索引页、模板、卡片的行段指纹）在超过 4MB 的文件上，后半截的行号会全错，所以读到了默认上限就往 stderr 提醒一次，单位由 `_size` 写（4MB、8KB）——不能按整除取 MB，上限不到 1MB 时会写成「超过 0MB」。显式给了 `cap` 的调用方本来就只要开头（认生成标记、认栈、看卡片抬头各读前 8KB / 4KB），不提醒：源文件比 8KB 长是常态，见文件就喊的话，真实仓库 `stack` 空跑一次要刷 299 行。（`util.py`）

**KW_VERSION 记在产物里，doctor 拿它比对。** `entries.json`、`manifest.json`、入口索引页的 `generated_by` 都带 `kw_version`；生成物的格式或规则变了就升 `KW_VERSION`——`doctor` 报「引擎版本」，点名重生成。0.2.0 之前的几轮改版（入口索引分层、角色模板、登记表）都没升过号，旧产物认不出新旧，0.2.0 起才算数。0.3.0：角色模板改成「每种声明登记 top 3 + 占位符」。0.3.1：登记的几处修正（单行体与同一行上的多段声明只取自己那一段、泛型默认值、泛型 / 带注解主构造的参数表、Python 的 `//`、同一行的测试模块）与注册处前缀的认法变了——0.3.0 写的入口索引与模板要重生成一遍。0.3.4：覆写只认祖先的抽象成员、只看类自己的成员，入口会少几条（芋道 IoT 的轮询调度器 6 条 → 1 条）；映射注解下面跟着 `@Parameters({ … })` 的契约方法，注解块收全了，实现类上多出入口（芋道 39 个）。0.3.7：模板报告的口径变了——过期节点查同类的全部文件，出不了模板的源文件、超过读入上限的文件、不在清单里的模板各自单列，覆盖数按文件去重，只有标题的补注键不算一条，控制台与 README 取同一份报告；0.3.6 写的模板与 README 要重生成一遍。`doctor` 取版本号只看文件尾 4KB：`kw_version` 是这两个文件按字母序的最后一个顶层键，整读的话入口索引一旦超过 4MB 就被 `read_text` 截掉，比对悄悄失效。（`util.py`、`doctor.py`）

**stack 读已有的 wiki.json。** 再跑 `stack` 时按它确认过的 `ignore_globs` 过滤——报出来的文件数、模块表、角色命中数才是之后各步看到的；`roles` 也计入命中数，且按 `existing_raw` 的原始解析取：配置形状坏了时，从前的预览不算用户的角色、落盘却留着，确认时看到的和写下去的不一样。`roles` 里有一条读不了的（`stack` 指着已删的栈、正则写错）也不挡报告：逐条读，坏的那条点名，好的照算；`--force` 原样留着坏的那条，所以写入结果里再点名一次——stack 是约定的修复入口（从前直接退出码 3、一个字不报）。`--force` 只重建「扫出来的那几样」（栈、模块、忽略项、host），`tiers` / `roles` / `extra_entries` / `scan` / `suspect_ignore` / `call_depth` / `language` 原样保留——用户的裁决不该被重建冲掉（`suspect_ignore` 从前漏在保留清单外，核实过的「疑似漏识别」每重建一次就丢一次）；配置形状坏了（`existing_config` 给 `{}`）也一样保留：保留清单按 `existing_raw` 的原始解析取，不然 doctor 推荐的修复命令 `stack --write --force` 会静默丢光手改的键。`tiers` 写了列表（哪怕是空的 `[]`，「定了不分档」也是裁决）就算定过：重建时留着，不再替用户提议。`--json` 只输出、不落盘，与 `--write` 同用直接报错（从前打出 JSON、退出码 0，却一个字不写）。本地索引目录（`.codegraph` 等）一律进忽略、不看目录在不在——冷启动时 `.codegraph/` 到阶段 2 才建，而配置阶段 1 就写好了，等它出现再加就晚一步；`detect_generator_output` 按 `<包>/.openapi-generator/FILES` 清单认代码生成器的产物（目录名不叫 generated、文件头未必带标记，`detect_generated_dirs` 认不出）；包根自己的文件也算——openapi-generator 把 `pom.xml`、`runtime.ts` 列在包根，从前只看严格在包根之下的目录，它们留在代码全集里，生成的 `pom.xml` 还立出一个幻影模块——包根的文件全在清单里就整包写 `<包>/**`；已被默认项盖住的生成物目录不再单列；`*.gradle.kts` 是构建脚本不算 Kotlin 源码。「待确认」按需追加：界面端栈（登记表 `side: "client"`）与服务端栈同仓 → 提议 `tiers`（前端 = 只有界面端栈的模块；一个这样的模块都没有时给不出能用的提议——`match` 为空的写法读配置就报错——只提示按目录结构手写）；已有知识源（`.qoder/repowiki` 等）逐个提示处置；疑似脚手架 / PoC 的模块点名；没归角色的文件列最多的几处目录。（`stacks.py`）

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
  "roles": [{"id": "controller", "display": "Controller", "match": [{"glob": ["**/*Controller.xx"]}]}],
  "entries": [
    {"kind": "http_route", "source": "route", "group_by": "file",
     "fallback": {"file_glob": "**/src/**/*.xx", "pattern": "正则", "trigger": "{u1} {m2}"}}
  ]
}
```

- `detect` 或 `detect_any_file`：命中即认为有这个栈。`detect` 的证据同时用来给模块认栈，不限条数。
- `source` 取值：`route`（索引的 route 节点）、`decorator`（索引的 decorators 字段）、`annot`（索引的 decorates 引用，Java/Kotlin 注解）、`extends`（继承自匹配 `extends_pattern` 的类）、`regex`、`file`、`pages_json`（uni-app、小程序的页面清单：`file_glob` 指定清单文件，`ext` 是页面文件的扩展名）。
- 页面路由（`ts-react`、`ts-vue` 的 `page_route`）的开关：`"handler_path": true` 按页面文件登记处理函数；`"table": true` 另读一遍路由表（`table_glob` 另指范围，`component_base` 是字符串组件路径的起点目录）；`"file_route": true` 表示有文件约定路由（Nuxt、Next）；`route_file_glob` 列出约定路由的文件（Next 的 `app/**/route.*`）。
- `code_detect`：代码文件开头 8 KB 里出现就算这个栈的证据（导入语句、注解），只看 `entry_exts` 列的扩展名；`code_exts`：有这些扩展名的文件就算证据。写法是「模块用了什么」，不是「清单里写了什么」。
- `imports`：这个栈对应的包名（`express`、`hono`、`fastify`）。同一个包里混着几个同语言的框架时，按文件导入的包分；配合入口上的 `"require_import": true`，兜底正则只扫导入了这些包的文件。
- `page_file_glob` / `page_file_skip_glob`：
- `ignore_globs`：栈自带的忽略约定（第三方插件目录、构建产物），`stack` 并入提议。
- `group_by`：`class` / `file` / `dir`。
- `fallback`：索引不可用或漏扫时的正则，`file_glob` 可以写成一个数组；`trigger` 里 `{m1}`…`{m4}` 是捕获组，`{u1}` 是大写，`{line}`、`{file}` 是行内容与文件名。
- `roles`：这个栈的默认角色（代码模板按「模块 × 角色」各出一份）。六种认法：`annotations` / `extends` / `suffix` / `decl`（靠顶层类型扫描，只做 Java / Kotlin）、`glob`、`entry_kind`；一个角色的 `match` 里任一条成立就算，列表顺序就是优先级。仓库自己的叫法写在 `wiki.json` 的 `roles` 里（带 `stack`，`id` 相同的覆盖默认角色，其余追加），不用回来改登记表。出不了声明登记的语言（proto、sql）不配。

加完跑 `python3 scripts/kw.py selftest`，并在 `fixtures.py` 的夹具仓里补一个最小样例、在 `selftest.py` 里补断言。

## 6. 自检

```bash
python3 scripts/kw.py selftest
```

- 声明登记用例（`selftest.py` 的 `_t_decl`）：Java、Kotlin、Go、TS、Python、Rust 加两种单文件组件（`<script setup>`、选项式），用手写的节点范围，不依赖 CodeGraph。每条规则各有一条——箭头函数的参数表（含包在 `useCallback(…)` 里的）、注解参数、限定名、泛型参数、Rust 属性与生命周期、Kotlin 表达式体、按语言分开的内置类型表；top 3 的排序与去重、补注的落点、索引过期 / 匿名类 / Lombok 成员 / 嵌在函数里的变量各有几条；正则字面量、跨行模板串、单引号字符串里的括号各有一条。
- 路由表用例（`_t_routes`）：记号流、对象字面量路由表、pages.json，不依赖索引。
- 角色用例（`_t_roles`）：顶层类型扫描（多行注解、限定名、record、Kotlin 的冒号）、读角色与六种报错、圈同类、选代表、统计共识与变体（各语言的签名写法），用手写的文件与节点，不依赖索引。
- 证据、登记表与定目标用例（`_t_evidence`、`_t_registry`、`_t_resolve`）：纯函数，不读仓库——转义过的链接、行号漂移的两种写法与前后互换、BOM / CRLF 的开头、同名文件的全路径写法、功能 id、入口 id、索引器取反行；定目标的每条分支（功能 id、入口、HTTP 路由、标题里的词）与新登记的起手。
- 夹具仓用例（`_t_repo`）：在临时目录搭一个十栈夹具仓（文件在 `fixtures.py`），先走无索引的兜底正则；本机有 `codegraph` 时再建一次真实索引，把 entries / pages / cards / template / render / stale / doctor、角色模板（旧 manifest 里的过期产物被清掉）与行号漂移全走一遍，十几秒。跑完自动 `codegraph uninit` 并删目录。

语法门槛（不得新于 3.8）这样查：

```bash
python3 -c "import ast,glob; [ast.parse(open(f).read(), feature_version=(3,8)) for f in glob.glob('scripts/kw/*.py')+['scripts/kw.py']]; print('ok')"
```

## 7. 常用命令

```bash
python3 scripts/kw.py --help
python3 scripts/kw.py selftest
python3 scripts/kw.py stack --repo <仓库>            # 只看不写
python3 scripts/kw.py entries --repo <仓库> --json   # 机器可读
```
