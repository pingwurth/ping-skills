# knowledge-wiki 开发者维护文档

> 维护对象：本技能所在目录（SKILL.md 之父目录，安装位置可变）。使用面文档见 `SKILL.md` 与 `references/`，本文面向改代码的人。

## 1. 硬约束（改动前自查）

| 约束 | 原因 |
|---|---|
| **仅标准库，Python ≥ 3.8** | 零依赖可移植；任何机器上拿来就跑 |
| **不执行仓库代码** | 外部命令只调 `git`（读文件清单、读远端）与工具版本探测 |
| **确定性** | 产物不带提交号与时间戳，全部稳定排序；同样输入两遍输出必须字节相同 |
| **CodeGraph 索引只读** | 以 `mode=ro` 打开；表结构不符抛 `IndexUnavailable`，路由类入口降级到兜底正则 |
| **默认只看不写** | 所有子命令要 `--write` 才落盘；产物只写 `knowledge/` 与接线文件 |
| **路径不越界** | 写盘前校验目标在仓库根之下 |
| **补注只读生效区** | 草稿区的内容不进模板，这是"LLM 写的东西必须经人审"的落点 |
| **模块单向依赖** | `util` 不依赖任何兄弟模块；对 CodeGraph 库表的依赖只在 `codegraph`；只有 `cli` 知道全部命令 |

## 2. 代码地图

```
scripts/
├── kw.py          入口（19 行）：设 sys.path、关掉字节码缓存，转调 kw.cli.main
└── kw/            包。「←」后面是它依赖的兄弟模块
    ├── util       常量、路径 glob、仓库文件清单、稳定输出、配置读写、错误类型      ← 无
    ├── codegraph  CodeGraph 只读适配层：N、Graph、open_graph、annotated_nodes     ← util
    ├── scan       括号匹配（跳注释与字符串）、声明块与注释定位                    ← util
    ├── routes     前端路由表：记号流、对象字面量路由表、导入串解析、pages.json             ← util
    ├── stacks     登记表、栈与模块识别、配置、各生成器共用的 open_context         ← codegraph、util
    ├── entries    扫描功能入口、归成入口组、与上次做差、cmd_entries              ← codegraph、routes、scan、stacks、util
    ├── pages      入口索引页（knowledge/entries/）、OpenAPI 与 proto 索引、cmd_pages                    ← scan、stacks、util
    ├── evidence   卡片证据的解析与指纹：过没过期、行号漂移                                              ← util
    ├── brief      卡片的起点材料：入口表、上游调用点、要读的索引页                                        ← entries、pages、scan、util
    ├── cards      功能登记表（knowledge/cards.json）、状态表、cmd_cards                                  ← brief、entries、evidence、findings、util
    ├── findings   问题清单（knowledge/cards/问题清单.md）：盖戳时留「待补」位、报出没填的卡                  ← util
    ├── skeleton   去函数体（含单文件组件）、注释拼装、补注解析                          ← routes、scan、util
    ├── template   模板组装、入口样板挑选、README、cmd_template                   ← skeleton、stacks、util
    ├── stale      OpenWiki 证据指纹比对、cmd_stale                              ← util
    ├── doctor     链接检查与体检、cmd_doctor                                     ← codegraph、stale、util
    ├── render     接线文件、cmd_render                                           ← stacks、util
    ├── fixtures   自检用的样例与夹具仓文件（纯数据，没有逻辑）                     ← 无
    ├── selftest   自检、cmd_selftest                                             ← 除 render、cli 外的全部
    └── cli        argparse 与分发                                                 ← 各命令模块
```

- 命令行入口始终是 `scripts/kw.py`，文档与 Makefile 目标里的路径都指它；不要直接引包里的模块来跑。
- `cli` 对 `selftest` 是延迟引入（自检要调用 `main` 本身），除此之外没有互相依赖的模块。
- 被别的模块用到的名字不带下划线；带下划线的只在模块内用。

## 3. 改代码的规矩

- **改哪个模块，就跑一遍自检**：`python3 scripts/kw.py selftest`，约 3 秒。
- **新增子命令**：在职责所属的模块里写 `cmd_<名字>`，到 `cli.py` 注册；在 `selftest.py` 里补一条用例。
- **改生成逻辑**：先确认它不破坏确定性——同一份输入连跑两遍，`git diff` 必须为空。
- **改 `codegraph.py`**：CodeGraph 升级后表结构若变了，自检会先红；只改这一处的 `REQUIRED_COLUMNS` 与查询，不要在别处迁就。

## 4. 几个不直观的设计

**函数体 = 范围内最后闭合的一对花括号。** 函数体总是节点范围里最后闭合的，所以不用管签名长什么样。闭括号不在节点末行、也没有 `=>` 的，当作无函数体的声明。（`skeleton.py`）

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

**未识别的模块按形态分。** 只有 TS/JS 的多半是内部库、构建或 lint 配置，没有入口可扫，确认一句就好；带页面文件或别的语言的才要读代码。多包仓库里自己没有入口、却被入口调到的包，模板 README 按模块归并，提议整包算基础设施（确认点 ④ 不用逐个文件裁决）。（`stacks.py`、`template.py`）

**单文件组件的骨架。** `.vue` 的「函数体」是三样东西：`<template>`、`<style>` 各折成一行 TODO；`<script setup>` 的顶层语句只留导入、类型声明、`defineProps` 这类组件声明和函数（函数另由节点去体），其余整段丢掉，只在中断处留一行 TODO——语句的边界按 JS 记号流数括号，字符串、注释、正则里的不算；选项式组件（`export default {…}`）保留整个选项对象，靠去方法体与回调体，索引不建节点的 `watch` 处理器、对象里的方法也去。节点范围连带外层对象收尾（`},`）的，函数体之后只剩收括号也算认得出。（`skeleton.py`）

**当实参传入的表达式体回调也去体。** `(c) => c.text(…)`、`req -> service.handle(…)` 就是处理函数本身，留着等于留业务代码；以前按「装配」保留。只认实参位置的（参数表前面是 `(` 或 `,`），顶层语句、对象属性、类型声明里的箭头（`() => void`、`() => import('…')`）是装配或类型，不动。（`skeleton.py`）

**索引页慢在「这个文件是不是测试」。** 每页几千条调用边都要问一遍，`is_test` 按路径缓存，各页共用。（`pages.py`）

**默认提议的功能 id 不重名，也不带通用目录名。** 组名重名就一级一级往上带父目录（三个 `commands.rs`、几百个 `index.vue`），带到不重名为止；`src`、`views`、`pages` 不进 id（`web-antd-crm-product-index`，不是 `web-antd-src-views-crm-product-index`），去掉后分不开的（`views/x` 与 `pages/x`）再带回来。（`cards.py`）

**问题清单靠脚本留位。** 「每批写卡都把发现记下来」是流程要求，只写在说明里会被忘。所以盖戳时由脚本在 `knowledge/cards/问题清单.md` 文末追加一节，给这一批每张卡留一行「（待补）」；agent 核对完把这一行换成真话。`cards` 解析清单里的表格：首列是卡片 id、第二列是空的或「（待补）」就算没记，退出码 1。只算盖过戳的卡——没盖戳的卡要到盖戳时才得到它那一行。（`findings.py`）

**缺卡不拦，但要留痕。** 卡片按需写（`knowledge-card` 技能）：登记表里有这个功能、还没有卡是常态，所以不算没做完。检查不删：`cards` 把缺卡的功能点名列出，`--write` 时写 `knowledge/cards/缺卡清单.md`（一行一个功能；没有缺卡就删，免得留一份过期的），体检把它当提醒、点名（体检只在 FAIL 时才非零）。退出码只看过期、开头不对、待盖戳、入口没归功能、问题清单没填。（`cards.py`、`doctor.py`）

**`.tmpl` 后缀。** 骨架保持原路径与原扩展名，再加后缀，构建与 lint 都不会把它当源码，不必为它改每个仓库的工具配置。

**证据指纹盯行段，不盯整文件。** 卡片里的每个证据链接（`相对路径#L起-L止`，或反引号里的 `路径:L起-L止`）指向一段行，指纹是这段行的内容哈希。整文件哈希在几页叙事上够用，但一张卡会引用几十个文件，共享的大文件每次切片都变，按整文件算就会每次全部过期。行段之外的变化不会触发，所以模板要求证据取最小行段。（`evidence.py`）

**行号漂移与过期分开判。** 同一位置的行段哈希变了，先在文件里找一段同样行数、哈希相同的窗口（多处命中取离原位置最近的）：找得到是漂移，`--write` 时改掉卡片里的行号；找不到才是过期。指纹里还存着卡片正文的哈希：正文变了（agent 重写过）就重新盖戳，不再跟旧指纹比。（`evidence.py`）

**登记表认入口的三种写法。** 入口名、`文件名::入口名`、文件路径（只收没有处理函数的入口）。裸入口名命中多个文件算歧义；同一个文件里重名（按平台各写一份的命令）不算。兜底正则扫出来的入口没有处理函数名，所以 `cards` 要有 CodeGraph 索引。（`cards.py`）

**上游调用点靠名字。** brief 把入口名当整词在别的代码文件里找（`invoke("命令名")`、路由路径字面量），再沿 `calls` 边往上找调用方。入口名是常见词时会很吵，所以只是线索，不是结论。（`brief.py`）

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
  "infra_globs": ["**/infrastructure/**"],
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
- `infra_globs` 只写真正的基础设施；`**/test/**` 这种会把所有测试都算进去，只写测试夹具所在的子目录。

加完跑 `python3 scripts/kw.py selftest`，并在 `fixtures.py` 的夹具仓里补一个最小样例、在 `selftest.py` 里补断言。

## 6. 自检

```bash
python3 scripts/kw.py selftest
```

- 去函数体用例（`selftest.py` 的 `_t_skeleton`）：五种语言加两种单文件组件（`<script setup>`、选项式），用手写的节点范围，不依赖 CodeGraph。
- 路由表用例（`_t_routes`）：记号流、对象字面量路由表、pages.json，不依赖索引。
- 夹具仓用例（`_t_repo`）：在临时目录搭一个十栈夹具仓（文件在 `fixtures.py`），先走无索引的兜底正则；本机有 `codegraph` 时再建一次真实索引，把 entries / pages / cards / template / render / stale / doctor 与行号漂移全走一遍。约 3 秒，跑完自动 `codegraph uninit` 并删目录。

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
