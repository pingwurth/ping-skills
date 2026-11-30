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
| **路径不越界** | 写盘前校验目标落在该落的地方：索引页只在 `knowledge/entries/` 之下、卡片只在 `knowledge/cards/` 之下、模板只在仓库根之下 |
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
    ├── pages      入口索引页（knowledge/entries/）、OpenAPI 与 proto 索引、cmd_pages                    ← scan、stacks、util
    ├── evidence   卡片证据的解析与指纹：过没过期、行号漂移                                              ← util
    ├── brief      卡片的起点材料：入口表、上游调用点、要读的索引页                                        ← entries、pages、scan、util
    ├── cards      功能登记表（knowledge/cards.json）、状态表、cmd_cards                                  ← brief、entries、evidence、findings、stacks、util
    ├── resolve    定目标：把用户点的功能对到登记表上，cmd_resolve                                        ← cards、evidence、util
    ├── findings   问题清单（knowledge/cards/问题清单.md）：盖戳时留「待补」位、报出没填的卡                  ← util
    ├── skeleton   去函数体（含单文件组件）、注释拼装、补注解析                          ← routes、scan、util
    ├── roles      角色：读角色、顶层类型扫描、圈同类、选代表、统计共识与变体              ← codegraph、scan、util
    ├── template   模板组装（模块 × 角色）、README、cmd_template                  ← roles、skeleton、stacks、util
    ├── stale      OpenWiki 证据指纹比对、cmd_stale                              ← util
    ├── doctor     链接检查与体检、cmd_doctor                                     ← codegraph、cards、evidence、stale、util
    ├── render     接线文件、cmd_render                                           ← stacks、util
    ├── fixtures   自检用的样例与夹具仓文件（纯数据，没有逻辑）                     ← 无
    ├── selftest   自检、cmd_selftest                                             ← 除 render 外的全部（`cli` 延迟引入它，它又引 `cli.main`）
    └── cli        argparse 与分发                                                 ← 各命令模块
```

- 命令行入口始终是 `scripts/kw.py`，文档与 Makefile 目标里的路径都指它；不要直接引包里的模块来跑。
- `cli` 对 `selftest` 是延迟引入（自检要调用 `main` 本身），除此之外没有互相依赖的模块。
- 被别的模块用到的名字不带下划线；带下划线的只在模块内用。

## 3. 改代码的规矩

- **改哪个模块，就跑一遍自检**：`python3 scripts/kw.py selftest`，约 3 秒。
- **新增子命令**：在职责所属的模块里写 `cmd_<名字>`，到 `cli.py` 注册；在 `selftest.py` 里补一条用例。
- **改生成逻辑**：先确认它不破坏确定性——同一份输入连跑两遍，`git diff` 必须为空。
- **改 `codegraph.py`**：CodeGraph 升级后表结构若变了，自检会先红；只改这一处的 `REQUIRED_COLUMNS` 与查询，不要在别处迁就。`Graph(conn)` 的加载也在 `sqlite3.Error → IndexUnavailable` 的守护之内：`codegraph sync` 正写库时读方会撞上 database is locked，逃出去就是裸堆栈，兜底正则接不上。
- **改 `scan.py` 的 `code_chars`**：语言相关的词法规则（正则字面量、生命周期）只在对应语言生效，调用方必须传 `lang`，自检里各有一条用例。块注释不改变正则判定——注释前后的记号说了算（`return /* c */ /}/.test(x)` 是正则，`foo /* c */ / 2` 是除号）；别在遇到注释时把上一个记号清掉，那会把前一种弄错。
- **读要写回去的文件**（接线文件、卡片、问题清单）：用 `util.read_exact`，不要用 `util.read_text`。问题清单连只读的路径（`pending_findings`）也用 `read_exact`：宽容解码会把「（待补）」变成替换符，没填的行就被当成已填。人写的只读输入（`NOTES.md`）同理：不是 UTF-8 就给一句话。
- **`wiki.json` 里手改的字段解析不了要抛 `KwError`**：`call_depth` 走 `util.call_depth`，别在各处直接 `int(…)`——裸 `ValueError` 会让 pages / template / brief 一起堆栈退出。

## 4. 几个不直观的设计

**词法按语言走。** `code_chars` 的调用方都传 `lang`（`lang_of` 的取值）：ts / vue 连正则字面量一起跳过（`/}/`、`/\//`；判定与 `routes.tokens()` 一致——`(,=:[!&|?{;` 或 `return` 这类关键字后面的 `/` 开的是正则，看的是上一个非空白记号——字符，或一个完整的标识符：空白与换行都截断标识符，所以 `foo` 不带分号换行后接 `return /}/`，关键字仍是 `return`；`=>` 后面的也算（`>` 不在集合里，回头看再前一个记号是不是 `=`）。`return /}/`、`= /}/g` 都算；同一行里闭合才算）；只有 rust 把 `'a` 当生命周期，别的语言单引号包起来的是字符串（TS 的 `'/ping'`、Python 的 `'('`）；反引号字符串只在 ts / vue / go 里跨行（JS 的模板串、Go 的原始串），其余情况到行尾截断。不传 `lang` 是旧规矩（不认正则、生命周期规则对所有语言生效），新代码不要依赖。函数体落在正则或字符串里的括号上，骨架就会留下半截业务代码。（`scan.py`、`skeleton.py`）

**接线文件原样读、只动标记块。** `AGENTS.md` 这些文件是别人的，写回去时行尾要原样：CRLF 的文件接线之后还是 CRLF（新加的块跟着用它的行尾；`util.eol_of` 按多数行算，LF 为主混了一行 CRLF 的算 LF，CRLF 为主、末行被 LF 工具追加过的算 CRLF）。`AGENTS.md` 里有 start 标记却找不到它后面的 end 标记（被手改坏了）时报错、退出码 3，不追加第二份——那样页面上会有两张路由表，而且每次刷新都留着第一份的陈旧内容；start 之前出现过 end 标记的原文（文档里引用了它）不算。doctor 对路由块用同一条判定：有 start 没 end 记失败项，不报 ok 再开一张兑现不了的药方。`CLAUDE.md` 的指针只认 `@AGENTS.md` 独占一行、且不在 ``` 围栏里（`util.agents_pointer`；只按真换行分行，只有 CR 的也认），render 与 doctor 用同一个判定：体检提醒了缺指针，`render --write` 就补得上——标记独占一行、在围栏外的那一节还在、只是指针行被手删的，只把这一行补回标记后面（`util.bare_line`），不再追加一节；标记只在围栏里当示例的，指针落到文末新追加的一节，不往围栏里插。接线文件（`AGENTS.md`、`CLAUDE.md`、`.gitignore`）读不了时 render 停下，doctor 报「读不了」失败项、照 `read_exact` 的原话写明是「不是 UTF-8」还是「没有读权限」；`.openwikiignore`、`openwiki/INSTRUCTIONS.md` 第一行的抬头被用户改过时同样归用户：render 不去读，它们是什么编码都不该拦住接线。（`render.py`、`doctor.py`、`util.read_exact`）

**证据链接是转义过的。** 索引页的链接经 `md_path` 转义（括号、空格、中文），卡片模板要求照这种写法引，所以 `parse_refs` 先解码再找文件——原样就找得到的文件（文件名里本来就带 `%20` 字样）不解码，所以它要 `root`，`apply_drift` 传的是同一个；doctor 的链接检查（`check_links`）也是这条规矩，不然卡片说新鲜、体检说目标不存在。反引号写法里直接写原路径，可以带空格，不能跨行；一格反引号里夹着散文塞了两处引用的不算证据。修行号漂移（`apply_drift`）按出现位置逐处改：同一行段的链接与反引号两种写法都改到，两条证据前后互换时也不会把刚改好的那一处再改回去。卡片的 front matter 容得下 BOM 与 CRLF。（`evidence.py`）

**功能 id 只出 ASCII。** 默认提议把组名折成 `[a-z0-9-]`（中文目录折成连字符）；名字全折没了还重名的（纯中文的组名）带短哈希。否则 `--write` 落盘的登记表过不了自己的 `ID_RE`，下一次 `cards --write` 整张被拒。（`cards.py`）

**入口 id 重了就编号。** 同一条触发在同一文件里出现不止一次（同路径的两条路由、重载的方法），第二条起加 `#2`，按排好的顺序编（行号小的在前），不看索引里的插入顺序——索引重建后裸 id 与 `#2` 不对调。编号跨组统一：入口 id 里没有栈与组，两个栈认下同一条入口时 id 也会重，`diff_entries` 与登记表的 `covered` 都是按 id 折叠的，重了就静默吞掉一条。id 里不放行号：放了行号，行一漂移就成了「新增 + 移除」，`diff_entries` 的 moved 没法算。（`entries.py`）

**函数体 = 范围内最后闭合的一对花括号。** 函数体总是节点范围里最后闭合的，所以不用管签名长什么样。闭括号不在节点末行、也没有 `=>` 的，当作无函数体的声明；Go 的接口方法既没有函数体也没有分号（`type Store interface { Get(…) (T, error) }`），同样算声明，不进「未能去除」。（`skeleton.py`）

**注解处理器生成的成员没有源码。** Lombok 的 `@Data` 让索引给 `equals`、`hashCode`、getter、setter 建了节点，可每个节点只占一行，那一行是字段或类的声明，连参数表都没有。没有函数体可去，也不该催人补注释：这类节点单列成 `generated`，不进「未能去除」和「缺注释」。同理，节点的行范围伸到文件外面是索引过期，单列成 `stale` 并提示 `codegraph sync`，不崩。（`skeleton.py`）

**容器函数。** 路由所在的外层函数（Fastify 路由插件、Go 的 `New()`）不按节点去函数体，否则路由注册表会一起没了；它里面的回调用 `_callback_edits` 去体。判定：路由行晚于外层函数的函数体起始行。已建节点的函数，自己的函数体括号在 `skip` 集合里，回调扫描不再碰。（`entries.py`、`skeleton.py`）

**行号。** 替换与插入的行号都按原文算，合成一次自底向上的应用；同一位置先替换、后插入。嵌套的替换只留最外层。（`skeleton.py`）

**入口扫描先索引、后正则补。** 索引会漏个别路由（某些 Python 装饰器写法），所以同文件 ±3 行内没有索引结果的，用兜底正则补一条，来源标 `regex`。（`entries.py`）

**入口归模块认出的栈。** 索引的 `route` 节点只带语言，而前端路由与 BFF 路由都是 TS。`wiki.json` 里模块的 `stacks`（`stack --write` 写的）认出了哪些栈，入口就只记到它们名下；带清单文件却一个栈都没认出的模块不归任何栈，被挡下的候选入口随「疑似漏识别」点名（`why: unowned`），不悄悄消失；没有清单文件的目录不限。同一个包里混着两个同语言的栈时再看内容：文件导入的是哪个框架（登记表的 `imports`）、谁的路由表或兜底正则对得上那一行——但只有当能解释它的栈正是这个模块认出的栈时才据此排除。登记表加了新栈，要 `stack --write --force` 重生成模块。（`entries.py`）

**模块认栈看三样：清单、代码里的导入、上层。** 只看清单会漏掉两类模块：依赖从上层继承的（芋道的 `*-server` 模块，pom 里只有内部 starter），和根本没写依赖的子包。所以登记表带 `code_detect` 的栈再扫代码文件开头 8 KB（`from 'hono'`、`@RestController`），带 `code_exts` 的按扩展名算（有 `.vue` 文件的模块就是 Vue 的）；自己的清单没声明依赖的包继承最近一层认出了栈的上层模块。证据不截断——清单文件在大仓库里有几百个，以前只看前 60 个，排在后面的模块认不出来（给模块认栈用全量，给人看的截到 60 处）。（`stacks.py`）

**兜底正则与索引结果按路径去重。** 同文件 ±3 行内有索引结果算重复，但触发词（路径）对得上才算：索引漏了相邻的一条路由时，正则补的那条不能被吞掉；触发词不取路径的（Java 注解行）按位置算。（`entries.py`）

**接收者不限的兜底正则只扫导入了框架的文件。** Express、Hono、Koa 的接口写成 `谁.get("/x")`，接收者什么名字都有，正则只能不限接收者；可不限的话会撞上前端的接口封装（`api.get("/users")`）。所以这几个栈的入口带 `require_import`：没有导入对应框架的文件不扫。索引只给 `app.`、`router.` 这类接收者建路由节点，别的靠这条正则。（`entries.py`）

**索引器默认不进叫 `build`、`vendor`、`out` 的目录。** 这是 CodeGraph 的内置忽略（任何语言、任何层级，只对 JVM 的 `src/*/java/**/build/` 放行），里面的页面它不解析，没有符号也没有调用边。`entries` 把代码全集里落在这些目录里的源文件点出来，并给出该加进仓库根 `.gitignore` 的取反行（`!**/src/views/**/build/`）——取反是唯一的放行办法，加完跑 `codegraph sync`。（`entries.py`）

**页面路由的栈不认领 `.ts` / `.js` 里的路由节点**，除非自己的路由表或兜底正则对得上那一行，或文件是登记表 `route_file_glob` 列的文件路由（Next 的 `app/**/route.*`）。索引把 `app.all("…")` 这类也当成路由节点，不设这道闸，Vue 的栈会把同一个包里别的框架的接口记成页面。（`entries.py`）

**页面路由按页面文件登记。** 登记表带 `"handler_path": true` 的入口种类（`ts-react`、`ts-vue` 的 `page_route`）是页面路由：处理函数一栏写页面文件的路径，调用链从页面文件的根节点出发（`.vue` 的组件节点是整个文件，不在 `FUNC_KINDS` 里；别的文件取名字等于导入标识符或文件名的顶层函数，再没有取最靠前的）。页面组件名常与文件名相同（`index`），接口处理器都叫 `GET`、`POST`，拿名字登记功能会重名，所以用路径。找页面文件依次看：路由对象里的组件 → 索引给的边（React Router 是 `references`，Vue Router 是 route→组件 的 `calls`）→ 登记表带 `"file_route": true` 时路由节点自己所在的文件（Nuxt、Next 的文件路由）。别的栈不走这条路，Fastify 的具名处理函数照旧按函数名登记。索引里没有这个页面文件的根节点时（解析失败，或默认导出是匿名箭头函数），入口带一份按导入串找到的直接依赖（`imports`），索引页没有调用链就列它。（`entries.py`、`pages.py`）

**路由表自己也读一遍。** 索引对 Vue Router 的对象字面量路由表漏得多（Vue 2 的 `.js` 只认出零头），漏掉的多半也没解析出懒加载的组件。登记表带 `"table": true` 时，`routes.py` 按记号流把 `table_glob`（不写就用兜底正则的 `file_glob`）范围内的文件再读一遍：数组里的对象（前一个记号是 `[` 或 `,`）带 `path` 键的算路由，子路由拼上父路径（`children`、umi 的 `routes` 都一样）；注释里的、模板串动态拼的、`redirect` 的目标对象里的都不算，同一行写几条也各自算。索引没有的补上（来源标 `table`）；组件按路由对象里的 `import('…')`、`require(['…'])`、顶部的字符串（umi 的 `component: './user/login'`，按登记表的 `component_base` 从那个目录算）或导入进来的标识符找到文件，认 tsconfig / jsconfig 的 `paths`，没配置时 `@/` 指所在包的 `src/`。`meta.title` 或路由名写进 `title`，索引页的入口清单多一列「标题」。只有带 `component` 的才算入口：纯跳转的、只用来分组的不算。（`routes.py`、`entries.py`）

**没挂路由的页面组件也登记。** 后端菜单动态下发路由的后台（芋道）、按目录约定路由的 uni-app，路由表里看不到大多数页面。登记表的 `page_file_glob` 列出页面文件的约定（`**/src/views/**/index.vue`、`**/pages-*/**/*.vue` …），`page_file_skip_glob` 排除其中的子组件目录；没被任何路由引用的按文件登记成 `page_file` 入口，调用链同样从页面文件出发。两个栈都认的（Vue 与 uni-app）归 `page_file_glob` 更少的那个。（`entries.py`）

**栈自带的忽略约定。** 登记表的 `ignore_globs`（uni-app 的 `**/uni_modules/**`）由 `stack` 并入忽略项，这些目录不再算模块。`build/` 不在默认忽略项里：只有带 Gradle 构建文件的模块下的 `build/` 才是产物目录，由 `stack` 按模块加进去——前端的 `build/` 是构建脚本，`src/views/**/build/` 是页面。（`stacks.py`）

**疑似漏识别对页面路由多一道筛。** `router/index.ts` 多半只是 `createRouter`：页面路由的栈要求文件里出现路由的写法才报。（`entries.py`）

**认栈的规则每条都看。** `detect` 的证据同时用来给模块认栈；第一条规则在别的模块命中了就停，后一条规则命中的模块（Nuxt 与 Vue 混着的仓库）会被当成未识别。（`stacks.py`）

**未识别的模块按形态分。** 只有 TS/JS 的多半是内部库、构建或 lint 配置，没有入口可扫，确认一句就好；带页面文件或别的语言的才要读代码。（`stacks.py`）

**单文件组件的骨架。** `.vue` 的「函数体」是三样东西：`<template>`、`<style>` 各折成一行 TODO；`<script setup>` 的顶层语句只留导入、类型声明、`defineProps` 这类组件声明和函数（函数另由节点去体），其余整段丢掉，只在中断处留一行 TODO——语句的边界按 JS 记号流数括号，字符串、注释、正则里的不算；选项式组件（`export default {…}`）保留整个选项对象，靠去方法体与回调体，索引不建节点的 `watch` 处理器、对象里的方法也去。节点范围连带外层对象收尾（`},`）的，函数体之后只剩收括号也算认得出。（`skeleton.py`）

**当实参传入的表达式体回调也去体。** `(c) => c.text(…)`、`req -> service.handle(…)` 就是处理函数本身，留着等于留业务代码；以前按「装配」保留。只认实参位置的（参数表前面是 `(` 或 `,`），顶层语句、对象属性、类型声明里的箭头（`() => void`、`() => import('…')`）是装配或类型，不动。（`skeleton.py`）

**索引页慢在「这个文件是不是测试」。** 每页几千条调用边都要问一遍，`is_test` 按路径缓存，各页共用。（`pages.py`）

**默认提议的功能 id 不重名，也不带通用目录名。** 组名重名就一级一级往上带父目录（三个 `commands.rs`、几百个 `index.vue`），带到不重名为止；`src`、`views`、`pages` 不进 id（`web-antd-crm-product-index`，不是 `web-antd-src-views-crm-product-index`），去掉后分不开的（`views/x` 与 `pages/x`）再带回来。（`cards.py`）

**问题清单靠脚本留位。** 「每批写卡都把发现记下来」是流程要求，只写在说明里会被忘。所以盖戳时由脚本在 `knowledge/cards/问题清单.md` 文末追加一节，给这一批每张卡留一行「（待补）」；agent 核对完把这一行换成真话。`cards` 解析清单里的表格：首列是卡片 id、第二列是空的或「（待补）」就算没记，退出码 1。只算盖过戳的卡——没盖戳的卡要到盖戳时才得到它那一行。清单不是 UTF-8 时，读（`pending_findings`）与写（`open_section`）两条路径都报「读不了」：只读那条放宽的话，没填的行会被当成已填，`cards` 与体检给出没事的假结论。只有 CR 的旧式行尾在读与写两条路径上都先统一成 LF（`util.cr_to_lf`：`(?m)^## ` 数不出批号，按 `\n` 分行会把整个文件当成一行，只认得出第一行的待补）。（`findings.py`）

**缺卡不拦，但要留痕。** 卡片按需写（SKILL.md 的「写卡」）：登记表里有这个功能、还没有卡是常态，所以不算没做完。检查不删：`cards` 把缺卡的功能点名列出，`--write` 时写 `knowledge/cards/缺卡清单.md`（一行一个功能；没有缺卡就删，免得留一份过期的），体检把它当提醒、点名（体检只在 FAIL 时才非零）。退出码只看过期、开头不对、待盖戳、入口没归功能、卡放错了位置或没写 `card:`、问题清单没填。（`cards.py`、`doctor.py`）

**体检的「仓库根」问的是用户指的目录。** `cmd_doctor` 先把 `--repo` 上升到 git 顶层再体检，所以要把原路径传给 `doctor(at=…)`——拿上升后的根去比，这项永远通过，在子目录里跑也报 ok。是不是根由 `git rev-parse --show-prefix` 说了算（在顶层是空的）：拿路径字符串硬比，macOS 上大小写敲得不一样就误报。（`doctor.py`）

**`.gitignore` 里有没有这一项，认等价写法。** `/.codegraph/`、`**/.codegraph/`、`**/.codegraph/**`、`.codegraph/**/`、`.codegraph/`、`.codegraph` 是同一项；不然体检报假提醒、`render` 再追加一行语义相同的。（`util.gitignored`）

**找漂移的行段有上限。** `find_window` 逐窗口重哈希，行数 × 行段超过 400 万就不找了、当过期——宽引用在大文件里要跑上几分钟。说明里写明是「太宽没找」而不是「内容变了」，给的数是这个文件里做得到的（80 与「上限 ÷ 文件行数」取小）：六万行的文件里 80 行的引用也会超上限，照一句「收窄到 80 行」做了还是过期。不用整卡重写——引用收窄、行号对上，重新盖戳就恢复。真遇到再换滚动哈希。（`evidence.py`）

**入口索引读坏了就是读坏了。** `util.entry_groups` 按 `GROUP_SHAPE` / `ENTRY_SHAPE` 校验：组与入口的每个键都在、类型也对（`cmd_entries` 写的就是这些）。下游各命令都是直接下标取，手改瘦身过的文件在这里拦下、抛 `KwError`，各命令给一句话，doctor 记失败项、不再同时提醒「0 条入口」或让人去跑 `pages --write`。各处开的药方都是「先运行 `kw.py entries --write` 重生成」，所以这条命令自己不能被坏文件绊倒：上次的索引读不了就当没有、直接重建。形状齐全但 `entries` 为空的组也拒——`build_page` 会取第一条入口，空组越界。索引页只写 `knowledge/entries/` 之下：手改过的 `page` 指向别的文件（`AGENTS.md`）时 `pages --write` 先全查、一个字节不动，和卡片的越界闸同款。（`util.py`、`doctor.py`、`entries.py`、`pages.py`）

**`.tmpl` 后缀。** 模板文件保持代表文件的扩展名（`controller.java.tmpl`），再加后缀，构建与 lint 都不会把它当源码，不必为它改每个仓库的工具配置。

**模板的单位是「模块 × 角色」。** 一个模块里同一种角色的文件风格统一，合成一份模板：挑一个代表文件抽骨架，文件头写同类全部文件的共识与变体（类注解几个里几个、注入什么、函数注解与返回类型的分布、代表里没有的写法带出处）。不合成占位符骨架（不同文件的写法拼不到一起，也不保证能编译），也不由 LLM 手写。只看顶层类型：嵌在类里的 record（写在 Service 里的 Command、Result）跟着外层走。（`roles.py`、`template.py`）

**认角色靠一次很轻的源码扫描，只做 Java / Kotlin。** CodeGraph 不给 Java 的 record 建类型节点（一个 36 个 record 的包，索引里一个都没有），靠索引认不了声明形式与类型名后缀。所以 `type_decls` 只认顶格的类型声明，注解取声明行开头的和上方紧挨着的注解行：参数折行时续行在声明的正上方，向上数括号要先把这一行的净深度算进去；一行里既有注解又有上一个类型声明的（Kotlin 的 `@Service class Foo`）不是注解行。TS、Go、Python、Rust 的角色靠路径和入口种类认。语言不属于所在模块认出的栈的文件不参与，只按模块记个数（多半是还没登记的栈）。测试、生成物、被忽略的路径不参与。（`roles.py`）

**索引的签名各语言写法不同。** Java 是「返回类型 (参数)」，TS / Python / Rust 是「(参数): 类型」「(参数) -> 类型」，Go 是「(参数) 类型」或「(参数) (多值)」。`_sig_parts` 按最外层括号切开（字符串里的括号不算），`_ret_type` 再按语言取返回类型；当成同一种写法解析，Java 的返回类型会读成参数。注解：Java、Python 在索引的 `decorates` 引用里，Rust 的属性在节点的 `decorators` 列，TS、Go 没有——所以这两类角色只列位置、命名、返回类型和入口方法。（`roles.py`）

**角色 id 相同就覆盖，否则追加。** 登记表给默认角色；`wiki.json` 的 `roles` 里 `id` 相同的顶替默认角色（原地），其余排在该栈默认角色后面，所以默认角色优先认。一个模块认出了几个栈、它们都定义了某个角色（Vue 与 uni-app 的 `page`）时，排在前面的栈说了算。栈没认出来、认法不认识、正则写错，都在读角色时报一句话，不静默忽略（`tiers` 的 `match` 写成别的名字会静默全归兜底档，是前车之鉴）。（`roles.py`）

**入口种类记在处理函数所在的文件上。** 角色的一种认法是「这个文件有哪种入口」（`entry_kind`）。页面路由声明在路由表里、处理函数是页面组件：记到路由表上，路由表文件就成了「页面」，页面组件反倒没有任何入口种类——路由挂上的 `.vue` / `.tsx` 页面全部落进「没归角色」。所以 `build_template` 把每条入口的种类与触发词记到 `handler_id` 所在的文件上，没有处理函数的才记在入口文件上；代表文件里的容器函数同理按入口自己的文件找。（`template.py`）

**同名角色留第一个栈的定义；`.nvue` 也是 vue。** 一个模块认出几个栈、它们都定义了 `page` 时，合并要用 `setdefault`——字典推导式会留第一个栈的槽位、却拿最后一个栈的定义覆盖，和「排在前面的栈说了算」正相反。`SKELETON_LANG` 里要有 `.nvue`：栈登记表承诺了它，`lang_of` 不认的话 `assign_roles` 在 `lang is None` 处把文件整个丢掉——不进角色、不进没归角色、也不计数，模板覆盖率虚高。（`roles.py`、`util.py`）

**扫描顶层类型时，`@` 开头的行不一定有注解名。** 合并冲突残留的光杆 `@`、`@ )` 都会走到「记行号」那一步，注解列表还是空的就 IndexError——每个 .java / .kt 文件都要过这一遍，`stack` 与 `template` 一起崩。所以只为本行实际找到的每个名字各记一次行号（顺带治好一行多注解只记最左的那个）；找之前先只留代码部分（`_code_only`：字符串的内容抹掉、`//` 与 `/*` 起的注释截掉）——注解行尾常跟一句说明（`@DS(x) // 再开启 @Transactional 事务`），参数里也常有带 @ 的字符串（`@PreAuthorize("@ss.hasPermission(…)")`），那里面的 @X 不是注解，不然会被计进「类注解」，证据还会指到一行其实没有它的代码上；剥泛型要剥到稳定为止，`Registry<Map<String, Integer>>` 里的 `Map` 不是继承。（`roles.py`）

**旧清单要在写新清单之前读。** `template --write` 靠上一份 `manifest.json` 找出不再产出的文件；写在读之前，读到的就是新清单，过期产物永远删不掉（原来就是这样，自检没盖到）。删除只限 `knowledge/template/` 之内、且不是 `NOTES.md` 的文件。（`template.py`）

**补注有两种键。** `### 模块::角色` 渲染在模板文件头；`### 路径::符号` 只对代表文件里的符号生效。同类其它文件上的符号补注不丢，附在模板末尾；这两种之外的才报「对不上符号」。（`template.py`、`skeleton.parse_notes`）

**证据指纹盯行段，不盯整文件。** 卡片里的每个证据链接（`相对路径#L起-L止`，或反引号里的 `路径:L起-L止`）指向一段行，指纹是这段行的内容哈希。整文件哈希在几页叙事上够用，但一张卡会引用几十个文件，共享的大文件每次切片都变，按整文件算就会每次全部过期。行段之外的变化不会触发，所以模板要求证据取最小行段。（`evidence.py`）

**行号漂移与过期分开判。** 同一位置的行段哈希变了，先在文件里找一段同样行数、哈希相同的窗口（多处命中取离原位置最近的）：找得到是漂移，`--write` 时改掉卡片里的行号；找不到才是过期。指纹里还存着卡片正文的哈希：正文变了（agent 重写过）就重新盖戳，不再跟旧指纹比。（`evidence.py`）

**登记表认入口的四种写法。** 入口名、`文件名::入口名`、`文件路径::入口名`、文件路径（只收没有处理函数的入口）。裸入口名命中多个文件算歧义；同一个文件里重名（按平台各写一份的命令）不算。不同目录下还有同名文件时（多模块仓库的 `UserController.java`），「文件名::入口名」本身就有歧义、报错里会提示，要写全路径，`ref_of` 与 `resolve` 的建议这时直接给全路径；仓库根下的文件写成 `./main.rs::入口名`——不带目录的话，它的全路径与文件名是同一个写法，分不开。兜底正则扫出来的入口没有处理函数名，所以 `cards` 要有 CodeGraph 索引。（`cards.py`）

**上游调用点靠名字。** brief 把入口名当整词在别的代码文件里找（`invoke("命令名")`、路由路径字面量），再沿 `calls` 边往上找调用方。入口名是常见词时会很吵，所以只是线索，不是结论。（`brief.py`）

**定目标先认准的、再认模糊的。** `kw.py resolve <词>` 依次认功能 id → 入口（名字、`文件名::入口名`、文件路径、HTTP 路由）→ 标题或 id 里的词 → 入口里的词。HTTP 路由不进登记表的字典（兜底正则扫出来的入口没有处理函数名），所以在这里按触发词再认一次，只报路由那一条，不带上同一个处理函数的别的路由。退出码 0 = 每个词都对上一个功能，1 = 有要用户点的（对上好几个、入口没归功能、没找到）。新登记的建议写法一律带文件名（`qualified_ref`）：以后别处出现同名入口，登记表也不会因此写坏。登记表、入口索引读不了时转成 `KwError`，由 `cli` 打成一句话、退出码 3。（`resolve.py`）

**git 仓库里代码全集走 `git ls-files`。** `util.repo_files` 曾把 `rev-parse --show-toplevel` 的输出原样（带结尾换行）传给 `git -C`，`ls-files` 必败而 stderr 被吞，于是所有 git 仓库都静默退回 `os.walk`：被 `.gitignore` 忽略的构建产物、`.env` 全进了代码全集，文件数与模块表跟着虚高，没入库的 `dist/` 也被当成「入库生成物目录」。现在先 `strip()`；目录遍历只留给不是 git 仓库的目录。（`util.py`）

**两个生成物抬头还在，就跟着配置走。** `.openwikiignore` 与 `openwiki/INSTRUCTIONS.md` 以前「建过一次就归用户」：`wiki.json` 里新加的忽略项永远传不到 OpenWiki（`.openwikiignore` 是它唯一的忽略清单），`doctor` 也不查。现在只看第一行——仍是 kw 写的抬头就每次重生成（只读第一行来认抬头，按字节比内容，读不出编码也重生成）；用户改了抬头才归用户，`render` 不读、不动、如实报「归用户维护、没动 N 个」。`doctor` 用同一条 `plan_render` 比对，落后于配置就提醒。（`render.py`、`doctor.py`）

**叙事层指纹两种都比。** OpenWiki 的证据有 `repo-file-v1`（整文件 sha256）与 `repo-lines-v1`（行段）两种，后者在真实仓库里占八成——只认前者等于 `stale` 基本是盲的。`repo-lines-v1:sha256:<首行哈希>:<base64>` 的 base64 **不补 `=`**（先补位才解得开），里面只有首行、末行与前后各几行上下文的哈希：原地首尾行对得上就是新鲜；对不上就在文件里找原文搬到了哪，首尾行加上下文都对上才算找到（行号漂移不算过期）；找不到才是过期。行段中间的行改了而首尾没动看不出来——指纹里没存，OpenWiki 自己也只存这些。版本格式不认识的证据计入 `unsupported` 单独报，不混进「证据 N 条」：没比对过，不能当成没过期。（`stale.py`）

**叙事层建没建看页面，不看目录。** `render --write` 一跑就写出 `openwiki/INSTRUCTIONS.md`，光看目录在不在会把「一页都没生成」当成已建，`doctor` 与 `stale` 跟着说「没有过期页」。现在要有说明文件以外的页面、Claims 或上次更新的元数据才算存在；只有说明文件时报「里还没有页面」。（`stale.py`、`doctor.py`）

**没归角色的目录跨模块按文件数排。** 控制台只列前 25 条、README 列前 150 条；以前先按模块名、再在模块内排序，模块名靠后的大目录会被截掉，确认点 ④ 看不见它们。（`template.unroled_rows`）

**Makefile 里不写本机绝对路径。** 技能装在家目录下时 `KW ?= $(HOME)/…`，别的机器、别的用户名也能用；装在家目录之外才写绝对路径。（`render._kw_make_ref`）

**托管方只看主机名，但镜像域名也要认。** `util.host_key` 按两种写法取主机名：带协议的取 `//` 之后、第一个 `/ ? #` 之前的授权段（去掉用户信息与端口，所以路径里的 `@` 不在其中）；scp 写法取「用户@」之后、`:` 之前，不带用户名的 `github.com:o/r.git` 也取得到，本地路径取不到。主机名按 `.` 拆开后，有一段等于 key（`git@ssh.github.com`），或是 key 带一串数字的镜像域名（`gitee199.com`），就算该托管方。只在整条地址里找字样不行——`git@github.com:acme/gitee-mirror.git` 会被当成 gitee；只认「等于 key 的那一段」也不行——`gitee199.com` 会掉成 other，用户真实的远端就是它。（`util.py`）

**读文件有上限，只在默认上限上提醒。** `util.read_text` 默认最多读 4MB（`READ_CAP`）。按行号取内容的调用方（索引页、模板、卡片的行段指纹）在超过 4MB 的文件上，后半截的行号会全错，所以读到了默认上限就往 stderr 提醒一次，单位由 `_size` 写（4MB、8KB）——不能按整除取 MB，上限不到 1MB 时会写成「超过 0MB」。显式给了 `cap` 的调用方本来就只要开头（认生成标记、认栈、看卡片抬头各读前 8KB / 4KB），不提醒：源文件比 8KB 长是常态，见文件就喊的话，真实仓库 `stack` 空跑一次要刷 299 行。（`util.py`）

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
- `roles`：这个栈的默认角色（代码模板按「模块 × 角色」各出一份）。六种认法：`annotations` / `extends` / `suffix` / `decl`（靠顶层类型扫描，只做 Java / Kotlin）、`glob`、`entry_kind`；一个角色的 `match` 里任一条成立就算，列表顺序就是优先级。仓库自己的叫法写在 `wiki.json` 的 `roles` 里（带 `stack`，`id` 相同的覆盖默认角色，其余追加），不用回来改登记表。不出骨架的语言（proto、sql）不配。

加完跑 `python3 scripts/kw.py selftest`，并在 `fixtures.py` 的夹具仓里补一个最小样例、在 `selftest.py` 里补断言。

## 6. 自检

```bash
python3 scripts/kw.py selftest
```

- 去函数体用例（`selftest.py` 的 `_t_skeleton`）：五种语言加两种单文件组件（`<script setup>`、选项式），用手写的节点范围，不依赖 CodeGraph；正则字面量、跨行模板串、单引号字符串、自闭合块各有一条。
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
