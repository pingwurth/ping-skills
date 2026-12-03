# roles.py 审查报告（/code-review max）

按你上次的选择报全部发现（`--max-findings all`）；传 `--max-findings default` 回到常规上限。

- **日期**：2026-12-02
- **审查对象**：`knowledge-wiki/scripts/kw/roles.py`（598 行、25 个函数；工作区版本与基线 commit `4e0d110` 相同，没有未提交改动）。连带核对了调用方与被调方：`template.py`（`build_template` / `role_template` / `report`）、`stacks.py`（`cmd_stack` / `_report` / `load_registry` / `open_context`）、`skeleton.py`（`file_decls` / `_generated` / `_note_of` / `in_file`）、`scan.py`（`code_chars` / `node_doc`）、`codegraph.py`（`N` / `decorates_of` / `_parse_deco`）、`util.py`（`load_config` / `file_lines` / `lang_of`）
- **方法**：6 个角度并行 finder。账户级 429 限流打断了主 agent 和 E、Conventions 两个 finder；A、B、C、D 四个交卷 31 条候选（转录留在磁盘上，直接读出来汇总）。E 与 Conventions 两个角度、去重、验证、收尾 sweep 由主会话就地补做，没有另派核验代理。**标「已实测」的每一条都是对着当前代码跑出来的**：合成输入直接调函数；真实数据用当前引擎在 yudao 克隆 `~/.cache/kw-yudao-20261130/wt` 上只读跑（13,089 个文件、8,068 个 Java 文件、312 份角色模板）。
- **基线**：自检 739 通过 / 0 失败
- **结果**：**33 条经验证的发现**（6 important + 2 pre_existing + 25 nit），另驳回 5 条候选。**2026-12-02 深夜全部回修**，见「回修」一节。

## 结论：需不需要重构？

- **结构性重构：不需要。** 四段职责各管一件事（顶层类型解析 L42–189 / 读角色 L192–255 / 归位 L258–369 / 选代表与共识 L372–597），没有循环依赖，25 个函数里 22 个不到 35 行。33 条没有一条是「结构不对」造成的：它们是代码对真实索引的假设错了（#1、#3）、认法的正则语义（#2）、Kotlin 的两个解析漏洞（#5、#6）和 record 节点少一个字段（#4）。
- **整洁性重构：不需要专门一轮。** 死代码只有一处 import、一个参数（#32）。
- **回修时值得顺手做的两处**（背后都有缺陷）：
  1. `_code_only` / `_paren_delta` / `_sig_parts` / `_split_params` 是四个各写一遍的引号状态机，只有 `_code_only` 认转义引号——#10、#14 的根因。抽一个共用的「跳过字符串字面量」步骤。
  2. `role_facts` 108 行、12 个计数器，是文件里唯一的长函数。前端三行（L579–595）和「代表里没有的写法」（L566–578）各自成段，可以各抽成一个函数。可选。
- 不建议现在动的：顶层类型解析（`type_decls` / `record_decls`）放在 `roles.py` 里、被 `skeleton.py` 反向 import。方向是别扭，但搬去 `scan.py` 要动 selftest 的 import，收益只是观感。

## 回修（2026-12-02 深夜，33 条全部回修）

**先对拍再动手**：改之前用当时的引擎在四个仓库上只读抓了 `build_template` 的全部产物与 `stack --json`（`wt` / `yudao-cloud` / `step-by-step` / `wt2`），改完再抓一遍逐份比。差异逐类归因过，没有归不上类的。

**修了什么**

- Lombok（#1）：`skeleton._generated` / `in_file` 挪到 `scan.py`（`generated_member` / `in_file`，skeleton 改为引用），`role_facts` / `pick_representative` 只看行范围在文件里、源码里真有的函数；`marks_of` 只对 Rust 把节点的 `decorators` 列当属性读。
- 认法（#2、#19–#23）：`suffix` 改成「以它结尾」（`VO` / `VO$` / `.*VO$` 都成立）；角色对象只认六个键，用户自己的两条角色 `id` 相同报错（`stack` 的报告里点名后一条、留前一条）；`kind` / `overlap` 写在非纯 glob 的角色上报错；`decl`、`entry_kind` 校验取值，`annotations` 认 `@X` 与限定名；几个点名的 glob 角色按配置顺序认；`_role` 的报错拆成三句。
- 顶层类型（#5、#6、#9、#10、#13–#18）：`enum class` / `fun interface` / `@interface` / 反引号名字各归各的种类；向上扫描不越过上一个声明；注解名统一走 `_ann_names`（抹字符串与注释、剥掉括号里的内容，四处同一个口径）；声明头取到第一个不在括号里的 `{` / `;`；`where` 不算继承，Kotlin 主构造带括号的参数也抹得干净；record 头不设 40 行上限；第 1 行带 BOM 不挡声明；`_paren_delta` 改成按 `_code_only` 算，`_sig_parts` / `_split_params` 认转义引号。
- record（#4）：`record_decls` 收文件路径写进节点。
- 共识统计（#11、#24–#30）：`_share` 的「其它」不占上限、也不让「等 N 项」数它；注入丢掉修饰词、全大写后缀归类、分母只数走进这段的文件；前端三行按文件数、注释里的不算（`_js_code`）；字段注解用 `VAR_KINDS`（挪到 `util`）；过期节点不进共识；`_ret_type` 看括号后面有没有 `->` / `:` 再决定取哪边。
- 调用方（#7、#8、#31）：`stack` 的报告与 `--json` 带「没参与」；`file_decls` 的去重名单用 `TYPE_KINDS`；登记表里的栈没写 `entry_exts` 读进来就报一句。
- 死代码（#32）、文档（#33）：`DEVELOPERS.md` 4.3（签名与注解、认法校验、新增「代表文件怎么挑」、补注、没参与、自检用例）、`references/template.md`（角色键、认法表、前端三行）。

**没照审查建议原样做的**

- #9：审查报告第一版写的「非注解行把深度带到负数处停下」是错的（多行注解参数的收尾行正是这样的行，那样改会丢 `@RequestMapping`），当场改成「深度还是负数时遇到的 `@` 行不算」，试修跑过才留下。
- #3：选代表的「写法」里带上方法注解之后，形状几乎两两不同——芋道 92 份换人的模板里 56 份是形状分打平、靠「有注释的符号多 / 函数数接近中位数 / 路径」分出高下。要不要换成更粗的形状（比如按每种注解在同类里的出现率）是设计问题，这轮没动。
- #22：`entry_kind` 的词表 = 登记表各栈 entries 的 kind ∪ {`page_file`} ∪ `wiki.json` 里 `extra_entries` 的 kind。词表不是闭合的，写错的名字报一句、不再静默。
- #16：反引号名字在认角色这头认了；`record_decls` 造的节点名字去了反引号，`file_decls` 那头仍不登记带反引号的 record / object（与从前一样，不是回归）。
- 结论里那两处「顺手做」：没有抽共用的引号状态机（`_paren_delta` 改用 `_code_only` 之后，只剩 `_sig_parts` / `_split_params` 各补两行）；`role_facts` 没拆。

**验证**

- **自检**：739 → 765（新加 26 条：`_t_roles_fix` 19、`_t_roles_fix_calls` 3、登记表 1、`stack` 2、`template` 1）。隔离副本上回修前的引擎跑同一份自检：739 通过 / **25 失败**，全是新用例（`_t_roles_fix_calls` 里两条共用一次崩溃）。
- **对拍（只读，不写盘）**：

  | 仓库 | 模板 | 逐字相同 | 有差异 | 代表换人 | 不变的 |
  |---|---|---|---|---|---|
  | `wt`（芋道克隆） | 312 → 312 | 148 | 164 | 92 | 路径集合、覆盖 8851 文件、没归角色 1096、重叠、补注 |
  | `yudao-cloud` | 312 → 312 | 148 | 164 | 92 | 同上（覆盖 8850） |
  | `wt2` | 312 → 312 | 148 | 164 | 92 | 同上 |
  | `step-by-step` | 115 → 115 | 97 | 18 | 6 | 覆盖 662、没归角色 141、20 条重叠 |

  差异逐类归因（三个芋道仓库数字相同）：函数注解 / 字段注解 140 处只是去掉了 `#[lombok]`；返回类型 84 处只少不多（生成的 getter / setter 不数了：`po` 从 `void 562、String 288…` 变成 `Map 2、void 2`）；前端三行 16 处计数只减不增（`directive.js` 的「（相对路径）8」是 Javadoc 示例里的 import，新引擎不计注释）；「其它 N 项不足 X 个」10 处是被上限吞掉的那一行回来了；参数注解 4 处只少不多；其余是代表换人带来的。step-by-step（混合栈）18 处里：前端三行 14 处、注入的「其它」行 4 处，另有 4 处代表换人带来的。头没变、正文变了的模板：0 份。
  92 份换人的原因：51 份因为不数生成的成员，41 份因为写法里带上了方法注解；新代表在「写法相同的同类文件数」上 36 份高于旧代表、56 份持平（持平的按 docstring 的顺序分高下）。
- **`stack --json`**：四个仓库除版本号外只多了 `skipped`。step-by-step 里 22 个 `.mjs` 原来在 `stack` 的报告里看不见。
- **回修带进来、被对拍和自检抓到又修掉的两处**：① 剥括号时原位没留空格，索引签名里的 `@RequestParam("count")Integer count` 粘成了 `@RequestParamInteger`（对拍抓到）；② `role_facts` 的过滤最初对单行字段也套了「生成的成员」的判定，把真字段滤掉了（自检抓到）。

**状态**

- 未提交；`KW_VERSION` 0.3.7 → 0.3.8（模板内容变了，各仓库的产物要重生成）。
- **工作区混着并行会话的在途改动**（scan.py 那轮回修，动的是 `skeleton.py` / `selftest.py`）：两边合在一起自检 773 通过 / 0 失败（765 + 它的 8 条）。它的「record 键上的补注对成员也生效」那条用例，靠的是这里 #4 给 record 节点补上的路径。
- 对拍数字取自 23:50 的引擎（只含这轮的改动）。安装副本 `~/.agents/skills/knowledge-wiki` 没同步。

## important 6 条 —— 已回修

| # | 位置（审查时） | 缺陷 | 建议修法 |
|---|---|---|---|
| 1 | `roles.py:524`（连带 `:385`、`:486`） | **Lombok 生成的成员被当成一种写法**（已实测，真实数据）。`role_facts` 的节点循环不过滤索引给 Lombok 生成成员建的节点（`decorators = ["lombok"]`、只占一行、源码里没有；`skeleton.file_decls` 用 `_generated` 跳过它们），`marks_of` 又把 `node.deco` 一律写成 Rust 属性 `#[x]`。芋道克隆上用当前引擎跑：312 份模板里 311 份的同类含生成成员，**133 份**的事实行印着 `#[lombok]`（`yudao-common/dto` 的整行是 `函数注解：#[lombok] 164`，真注解被挤出 cap=8；另有 `字段注解：#[lombok] 7`），36 份在「代表里没有的写法」里带出处列它（`字段上 #[lombok] 3 处（…/AreaConvert.java:L20）`）；84 份的「返回类型」整行来自生成的 getter / setter（`po`：`void 9、Long 6、String 4…`，去掉后为空）；选代表的「写法」与「函数数」也含生成成员，去掉后 51 份的代表文件换人。`DEVELOPERS.md:205` 写「Rust 的属性在节点的 decorators 列」——真实索引里 Java 的这一列只有 `["lombok"]`（62,056 个节点，全是单行） | `role_facts` / `pick_representative` 跳过 `_generated` 成立的节点（把判定挪到 `scan.py` 或 `roles.py`，`skeleton` 改为引用，避免循环 import）；`marks_of` 只在 Rust 上把 `node.deco` 写成 `#[x]`（`#[derive]`、`#[tauri::command]` 要留）。改后 51 份模板的代表会换，先在克隆上对拍 |
| 2 | `roles.py:271` | **`suffix` 走 `re.fullmatch`，带 `$` 的写法永远匹配不上**（已实测）。`{"suffix": "VO$"}` 对 `UserVO` 是 None；同一种认法的 `extends` 走 `re.search`（L269），`ImplBase$` 能用。文档只写「正则」（`references/template.md:81`、`DEVELOPERS.md:373`）。登记表里的写法是 `.*VO$`、`.*DTO$`——前缀 `.*` 就是在绕它——克隆的 `wiki.json` 也是 `.*Api$`；人或 LLM 顺手写 `VO$`，文件静默落进「没归角色」，读角色时的校验（L218）只查语法。实测：Java 枚举 `UserType` + `suffix: "Type$"` → 没归角色，`extends: "Type$"` 认得出 | 改成「以它结尾」的匹配：去掉尾部 `$`、包一层 `(?:…)$`，`VO` / `VO$` / `.*VO$` 三种写法都成立，并在文档里写明。**注意**：现在不带锚点的 `"VO"` 只匹配全名就是 `VO` 的类型，改语义前对拍现有仓库 |
| 3 | `roles.py:385` | **选代表的「写法」里没有 Java 方法注解**（已实测）。docstring（L376）写「类声明的形式与类注解 + 每个函数上的注解组合」，形状只读 `n.deco`；Java / Kotlin / Python 的注解在 `decorates_of` 的结果里，`pick_representative` 连 `deco` 参数都不收（`template.py:134` 手里有 deco，传不进去）。实测：两个多数派文件（方法挂 `@Scheduled`、没注释）对一个少数派文件（`@EventListener`、有注释），选出的是少数派——正是 docstring 说加形状分要避免的那种当选 | 收 `deco`，形状里用 `marks_of(n, deco)`（会改变真仓库的代表，先对拍）；或者认可现在的形状（类注解 + 函数数 + 修饰词），把 docstring 改实 |
| 4 | `roles.py:174` | **record / object 上的补注挂不上**（已实测）。`record_decls` 造的节点 `path=""`，`N.key` 成了 `::Point`；`skeleton._note_of` 按键找补注，`### 路径::符号` 永远对不上，`build_template`（`template.py:141`）把它归进「没登记进模板的声明上的补注」——可它其实登记了。`DEVELOPERS.md`「补注有两种键」承诺补注渲染在登记声明上方。实测：`record Point` 登记了（键 `::Point`），`m/A.java::Point` 的补注没用上，同一个文件里类 Foo 的用上了 | `record_decls` 收文件路径（`file_decls` 知道）写进 `n.path` |
| 5 | `roles.py:47` | **Kotlin 的 `enum class` 被读成「叫 class 的 enum」**（已实测，合成输入）。`(class / record / interface / enum / object)\s+(\w+)` 在 `enum` 上先匹配，`class` 成了名字。实测：`enum class OrderStatus` + `suffix: "OrderStatus"` → 没归角色（Java 的 `public enum` 认得出）；「命名」事实对它恒空。`record_decls` 的 docstring 把它当已知怪癖记着，`type_decls` 和归角色这头的后果没人管 | 种类组里 `enum\s+class` 排在 `enum` 前面，名字取真正的标识符，种类归 `enum` |
| 6 | `roles.py:79` | **Kotlin 主构造参数里带括号时，参数类型被当成父类型**（已实测，合成输入）。抹主构造括号的 `re.sub(r"\([^()]*\)", "()", head)` 只抹最里一层，带函数类型参数或默认值调用的主构造抹不干净，兜底正则从第一个参数冒号一路截到行尾。实测：`class B(val g: (Long) -> Unit) : Base()` → `['Unit', 'Base']`；`class C(val m: Mapper = MapperImpl()) : Iface` → `['Mapper', 'MapperImpl', 'Iface']`。「继承/实现」事实印出参数类型，`extends` 认法会误认 | 括号从里往外剥到稳定（剥成空串而不是 `()`），或者只取最后一个深度为 0 的冒号之后的部分 |

> #5、#6 没能在真实数据上复核：芋道克隆里没有 `.kt` 文件，手头也没有 Kotlin 索引。

## pre_existing 2 条（不在 `roles.py` 里）—— 已回修

| # | 位置（审查时） | 缺陷 | 建议修法 |
|---|---|---|---|
| 7 | `stacks.py:375` | **`stack` 的报告丢掉「没参与」**（读代码确认，没有另跑）。`members, unroled, _, _ = assign_roles(...)`：语言不属于所在模块的栈的文件，在 `stack` 的报告与 `--json` 里都看不见（模块表的「主要语言」最多露一角），要到 `template` 阶段才报「没参与的文件 N 个（多半是还没登记的栈）」——确认栈正是 `stack` 阶段的事 | `cmd_stack` 的结果与 `_report` 带上一行没参与（模块、扩展名、个数） |
| 8 | `skeleton.py:296` | **去重名单少两种类型**（PLAUSIBLE）。`have` 只收 `CLASS_KINDS`，而 `TYPE_KINDS`（L22）还含索引侧的 `record` / `object`；索引哪天给它们建节点，同一条声明会登记两次（「登记 1 条（代表文件里共 2 个）」）。现在的 CodeGraph 不建，所以只是假设 | `have` 用 `TYPE_KINDS` |

## nit 25 条 —— 已回修

> 「已实测」的触发输入都写在缺陷栏里，回修时可以直接照着写红证。

| # | 位置（审查时） | 缺陷 | 建议修法 |
|---|---|---|---|
| 9 | `roles.py:139` | **向上扫描越过上一个声明的折行参数表**（已实测）。上一个顶层声明的头部以单独一行的 `)` 收尾、后面不空行就是注解行时，`)` 把深度带到 −1 却不触发停下条件，一路扫进它的参数表。实测：`public record Req(@NotEmpty String name,` / `    @Email String email)` / `@Controller` / `class FooController {` → `anns = ['Email', 'Controller']`，`Email` 的出处是第 2 行（record 的参数）。中间隔一个空行就没事 | 深度还是负数时遇到的 `@` 行不算类注解（它要么是嵌套的注解值、要么是别的声明参数表里的）：只有把深度带回 ≥ 0 的那个 `@` 行才算。**不能**改成「非注解行把深度带到负数处停下」——多行注解参数的收尾行（`produces = "…")`）正是这样的行，那样改会把 `@RequestMapping` 丢掉。这一条顺带治好 #10 的 ②。这条修法试修跑过：自检里 `type_decls` 的三组输入（`src` / `multi` / `deep`）结果不变，#9、#10 的 ②、嵌套两层的 `@Outer({ @Inner({…}) })` 都修好；记行号的 `at.setdefault` 要一起挪进这个条件 |
| 10 | `roles.py:115`、`:142`、`:531`（`L545` 同理） | **注解名从原始文本里捞，混进不是注解的 `@X`**（已实测；`L142` 那处在克隆上有 4 处）。四个地方口径不一：① L115 声明行自己的注解不抹字符串——`@Valid @PreAuthorize("@ss.hasPermission(1)") public class FooController {` → 多出 `hasPermission`，而 L142 对上方的行是先过 `_code_only` 的（它的 docstring 点名的正是这个例子）；② L142 上方行里嵌套的注解值单独成行时被当成类注解——`@JsonSubTypes({` / `    @JsonSubTypes.Type(value = Cat.class, …)` / `})` / `public abstract class Animal {` → 多出 `Type`，出处指向缩进的那行；克隆里有 4 处（如 `FileClientConfig.java`）；③ L531 参数注解对整段参数表 `findall`——`boolean check(@PreAuthorize("@ss.hasPermission('x')") String p)` → 多出 `ss.hasPermission`；④ L545 注入取参数里第一个 `@`，字符串里的排在前面就会顶掉真注解 | 四处统一：先 `_code_only` 抹字符串与注释，再用 L545 那个「连参数一起抹掉」的正则把注解参数剥掉，最后才取名。`role_facts` 的参数注解与注入共用 |
| 11 | `roles.py:475` | **`_share` 的「其它」行被 cap 切掉，「等 N 项」多算一行**（已实测）。「其它 N 项不足 X 个」先并进 `items` 再切 `[:cap]`。实测：`a=9…f=4, g=h=i=1`、cap=6、at_least=2 → `…、f 4/40、等 1 项`（3 个单次项凭空消失）；9 项达标 + 2 个单次项 → `等 4 项`（实际切掉 3 项） | 先切真条目，再在 cap 之外追加「其它 / 等」 |
| 12 | `roles.py:185` | **record 头超过 40 行就静默没有节点**（已实测）。`min(i + 40, …)` 窗口里找不到收尾的 `{` / `;` 时 `continue`，没有任何报告。实测：45 行的组件列表 → `[]`；30 行 → 有节点 | `code_chars` 遇到第一个顶层 `{` / `;` 就停，不必限 40 行；去掉上限，或者到文件尾还没有时报出来 |
| 13 | `roles.py:148` | **声明头的取法：遇到第一个 `{` 就截断，且只看 12 行**（已实测）。注解参数里的花括号也算：`@SuppressWarnings({"unused", "raw"}) public class FooController extends BaseController implements Bar {` → `supers = []`（注解另起一行就是 `['BaseController', 'Bar']`）；头部超过 12 行时后面的 implements 丢失：`class A extends B` + 20 行注释 + `implements Compat {` → `['B']`。克隆上前一种 0 处 | 从 `_DECL` 匹配的末尾起、按括号深度取到第一个顶层 `{` / `;`，不设行数上限 |
| 14 | `roles.py:52`（`:405`、`:438` 同理） | **四个引号状态机只有 `_code_only` 认转义引号**（已实测，触发条件很偏）。`_paren_delta` / `_sig_parts` / `_split_params` 遇到 `\"` 就把引号状态翻过来。实测（Angle A 的原例）：`@file:JvmName("Util")` / `package p` / `@Foo(x = "\") )")` / `class C {` → `_paren_delta` 把第三行数成 −1（实际 0），向上扫描不在 `package p` 停下，`anns = ['file', 'Foo']`，第 1 行的 `@file:` 被当成类注解 | 见「结论」第 1 条：共用一个跳过字符串的步骤 |
| 15 | `roles.py:79` | **Kotlin `where` 子句的类型参数上界被当成父类型**（已实测）。`class Repo<T> where T : BaseEntity {` → `supers = ['BaseEntity']`。Java 的 `T extends BaseEntity` 在泛型里，先被剥掉了，没事 | Kotlin 兜底之前先把 `where` 之后截掉 |
| 16 | `roles.py:47` | **Kotlin `fun interface` 与反引号名字不认**（已实测）。`fun interface Handler {` → `type_decls` 为空，靠声明认的条件全部落空，文件进「没归角色」；`class \`fun interface\`` 的名字过不了 `\w+` | 种类前允许 `fun\s+`；名字另认反引号形式 |
| 17 | `roles.py:47` | **Java 的 `@interface` 不认**（已实测）。`public @interface MyAnno {` → `type_decls` 为空，注解类型文件靠后缀 / 声明形式都认不出来。克隆里 0 处 | 种类组加 `@\s*interface` |
| 18 | `roles.py:112` | **第 1 行带 BOM 就认不出声明**（已实测）。`util.read_text` 不去 BOM，`﻿class Foo {` 过不了 `^` 锚定的 `_DECL`；`record_decls` 同理。只在声明就在第 1 行时发生（没有 package / import 的文件） | `file_lines` 读入时去掉开头的 `﻿`（要对其余消费方对拍），或者两个函数入口各去一次 |
| 19 | `roles.py:203` | **`_role` 的报错与检查对不上**（已实测）。① 忘写 id：报「角色 id 只许小写字母、数字、连字符、下划线」——id 是没有，不是不合法；② `_x` / `-x` 被拒，提示里却把连字符、下划线列为可用（首位要是字母或数字没说）；③ `match` 为空时报「每个角色要有 id 和非空的 match」，id 是另查的 | 拆成三句：缺 id / id 不合法（首位要是字母或数字）/ match 要是非空列表 |
| 20 | `roles.py:229-254` | **角色写错了不报**（已实测）。① 角色对象里不认识的键静默忽略：`overlapp`、`kinds`、`dispaly` 都不报——`DEVELOPERS.md:207` 说「都在读角色时报一句话，不静默忽略」；② 用户自己的两条角色 id 相同，后者静默盖掉前者 | 键只认 `id / display / stack / match / overlap / kind`，别的报一句；用户角色之间 id 重复报一句 |
| 21 | `roles.py:237` | **`kind: layer` 写在非纯 glob 角色上静默忽略**（已实测）。校验在纯 glob 分支里；同样的位置写 `overlap` 会报（L242）。`{"kind": "layer", "match": [{"suffix": "DO$"}]}` → 不报、也不是 layer，之后每次都报重叠 | 照 L242 给 `kind` 补同一句 |
| 22 | `roles.py:207-221` | **认法的取值不校验，写错就永远匹配不上**（已实测）。`{"decl": ["clas"]}`、`{"annotations": ["@Service"]}`（或写限定名）、不认识的 `entry_kind` 都照收。与 `_norm_globs` 那一段的理由相同：悄悄当作没写，改了一轮还以为生效了 | `decl` 的值限五种；`annotations` 去掉开头的 `@` 或者报一句 |
| 23 | `roles.py:315` | **两个栈下的点名 glob 角色按登记表顺序认，不按 `wiki.json` 的顺序**（已实测）。`free` 从 `role_map.values()` 来。实测：登记表 `alpha` 在 `zeta` 前，用户先写 `legacy`（zeta）后写 `api`（alpha），同时匹配的文件归了 `api`；点名角色互相撞也不进重叠报告 | `load_roles` 记下配置里的序号，`free` 按它排 |
| 24 | `roles.py:549` | **注入把参数修饰词当成类型**（PLAUSIBLE）。索引的签名保留参数上的 `final`，`words[0]` 就是 `final`。克隆里 95,531 个 Java 签名只有 1 个带 `final`，275 个构造器里 0 个 | 取类型之前丢掉 `MODS` 里的词 |
| 25 | `roles.py:462` | **`_type_key` 的全大写后缀不归类**（已实测）。`UserDAO` → `UserDAO`，`UserDto` → `*Dto`。「命名」事实（L505）有 `[A-Z]+$` 的兜底，这里没有：注入印成 `UserDAO 3/19` 而不是 `*DAO` | 照 L505 补兜底 |
| 26 | `roles.py:540`、`:552` | **注入的分母含贡献不了的文件**（已实测）。分子只数 `lang == "java" and f in decls` 的文件，分母是全部同类。实测：2 个带构造器的 Java 文件 + 1 个 `class K(val e: ESvc)` 的 Kotlin 文件 → `*Svc 2/5`，Kotlin 的构造注入完全没数 | 分母用真正走进这段的文件数；Kotlin 的主构造要不要一并统计由你定 |
| 27 | `roles.py:590-592` | **前端三行的计数单位不一样**（已实测）。导入来源按 import 语句数（3 条 → `v 3`），调用的封装按「文件里出现过这个子串」（一个文件调 5 次、注释里再 1 次 → `request 1`），`axios` 连 `import axios from 'axios'` 也算。三行挨着、都是「名字 个数」的样子 | 统一成按文件数，或者改标签写明单位；调用的封装只数代码行 |
| 28 | `roles.py:536` | **字段注解只认 `kind == "field"`**（已实测）。`skeleton` 登记变量用的是 `VAR_KINDS`（还有 variable / constant / property）。实测：TS 的 `property`（挂 `@Input`）→ 字段注解为空；Java 的 `constant` 同样不数 | 用 `util.VAR_KINDS` |
| 29 | `roles.py:524` | **过期节点照样进共识**（已实测）。`role_facts` 不按 `in_file` 过滤，而 `skeleton.in_file` 的 docstring 写「登记与共识统计都不认」。实测：行范围在 3 行文件之外的节点 → `函数注解 ['@Scheduled 1']`、`返回类型 ['Promise 1']`。报告会另提醒「索引过期」 | 跳过 `in_file` 不成立的节点；`pick_representative` 的 `node_doc` 循环同理 |
| 30 | `roles.py:427` | **`_ret_type` 对 Kotlin 套 Java 的口径**（PLAUSIBLE，没核实）。Kotlin 被当成「返回类型 (参数)」：签名若是 `fun foo(x: Int): String` → `fun`，若是 `foo(x: Int): String` → `foo`。手头没有 Kotlin 索引，自检也没有 Kotlin 签名的用例 | 拿一个 Kotlin 索引看签名长什么样，再决定走哪一支 |
| 31 | `roles.py:330` | **登记表里的栈没写 `entry_exts` 时，这个模块的文件全部进「没参与」**（已实测，配置是假设的）。提示语是「多半是还没登记的栈」，可它是登记了、少一个键。`load_registry` 不要求这个键 | `load_registry` 里少键报一句（`stacks.py`） |
| 32 | `roles.py:11`、`:466` | **死代码**（已实测）。`decorates_of` import 进来没用过（只在 L493 的 docstring 里出现）；`_share` 的 `pre` 参数没有调用方传（docstring 例子里的 `@` 是写在计数器的键上的） | 删 |
| 33 | `DEVELOPERS.md:205`、`references/template.md:81-82` | **文档与脚本不同步**。`DEVELOPERS.md:205` 说 TS、Go 的角色「只列位置、命名、返回类型和入口方法」，`role_facts`（L579–595）还给 JS / TS / Vue 出三行：导入来源、导出形式、调用的封装（自检 `:1961` 盖着），`SKILL.md` / `references/` / `DEVELOPERS.md` / `templates/` 里一处都没提。`template.md:82` 的 `decl` 取值少了 `object`；`:81` 的 `suffix` 没说匹配规则（见 #2）。违反 `CLAUDE.md:85`「keep them in sync with script behavior」 | `DEVELOPERS.md` 4.3 与 `template.md` 的认法表补上这几处 |

## 驳回的候选

| 来源 | 候选 | 驳回理由 |
|---|---|---|
| B | `roles.py:335`：只列 glob 角色的模块，文件三个桶都不进 | 有意为之：L333–334 的注释写了理由，自检 `:1887` 盯着；这些模块在 `stack` 阶段由 `unknown_modules` 报「未识别的模块」。B 说的「模块认出了零角色的栈」在登记表里只有 proto / sql-migration，它们的文件早一步在 `lang is None` 放下了 |
| B | `roles.py:363`：`unsupported_files` 的 `known` 并了整张登记表，与 docstring「本仓库认出的栈」不符 | `open_context`（`stacks.py:568`）已经按 `cfg["stacks"]` 过滤了登记表，传进来的就是本仓库的栈。`cmd_stack` 读整张登记表，但不调 `unsupported_files` |
| A | `roles.py:549`：Java 参数「常常」带修饰词 | 机制成立（留在 #24），「常常」不成立：95,531 个签名里 1 个 |
| 主 agent 的假设 | Python 的装饰器被写成 `#[x]` | 本机 CodeGraph 版本不成立：ping-skills 自己的索引里 Python 装饰器在 `decorates` 引用里（写成 `@x`），`decorators` 列对 Python 是空的。TS 的装饰器存在哪一列没能核实（手头没有带装饰器的 TS 索引） |
| E 的清单 | `where` / `tables` 的 KeyError 路径；`record:%d` 与索引 id 撞号；coexist 下统计双计 | 三处都核过：键的来源只有那三个标签；索引 id 是「种类:32 位十六进制」；`template.py:156` 按文件去重 |

四个 finder 另外验过、确认没问题的：排序用的 lambda 不捕获循环变量；`_LEADING_ANN` 不会灾难性回溯；`non-sealed` 分词正确；CRLF 全程容忍；`set().union(*[])` 有守卫；`pick_representative` 不会收到空列表（自检 `:4790` 盖着过期索引不崩）；`assign_roles` 四元组的两个调用方解包正确；`record_decls` 把 `N` 的 11 个槽都赋了值；`code_chars` 对 Kotlin 传 `"java"` 安全；`load_config` 会去掉模块路径的尾斜杠（`rel_path` 的切法不会错位）。

## 实测脚本

审查时的脚本在 `/tmp/kw-roles-review/`，回修的对拍脚本在 `/tmp/kw-roles-fix/`（`capture.py` 抓产物、`compare.py` 比、`explain.py` 归因、`reps.py` 看代表为什么换人；都是临时目录，重启会没）：`verify_synth.py`（合成输入，#2 的对照、#5、#9–#23、#26、#28、#31）、`verify_c1c3.py`（#3、#4）、`clone_check.py`（克隆只读，#1 与 #10 的真实数据）。触发输入都抄在上表的缺陷栏里，脚本丢了也能照着重写。

## 没查的

- **Kotlin 全线没有真实数据**：#5、#6、#15、#16 只有合成输入；#30 现在两种签名写法都认，但 CodeGraph 给 Kotlin 的签名到底长什么样仍没核实（手头没有 Kotlin 索引）。
- **TS 装饰器存在索引的哪一列**没能核实（手头没有带装饰器的 TS 索引）：`marks_of` 现在只对 Rust 读节点的 `decorators` 列，别的语言若往这一列放真装饰器，不会显示。
- Rust / Go / Python / TS 的事实行只在 step-by-step（混合栈）上对拍过：只有前端三行有差异。
- 没有另派核验代理：验证全在主会话里做，缺少「不带先入之见」的第二双眼睛。

## 发现清单（JSON）

[
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 524,
    "summary": "Java 模板的「函数注解 / 字段注解」事实行印着 #[lombok] N，真注解被挤出上限；「返回类型」整行来自 Lombok 生成的 getter / setter。role_facts 的节点循环（L524）与 pick_representative（L385）不过滤索引给 Lombok 生成成员建的节点，marks_of（L486）又把 node.deco 一律写成 Rust 属性。芋道克隆上用当前引擎实测：312 份模板里 133 份的事实行有 #[lombok]、36 份在「代表里没有的写法」里列它、84 份的返回类型变样、51 份去掉生成成员后代表换人。Fix: role_facts / pick_representative 跳过 _generated 成立的节点；marks_of 只在 Rust 上把 node.deco 写成 #[x]；改后在克隆上对拍。",
    "failure_scenario": "yudao-common 的 dto 角色：同类全是 @Data 的类 → 函数注解一整行是「#[lombok] 164」，@NotNull 等真注解不出现。",
    "severity": "important"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 271,
    "summary": "按类型名后缀认的角色认不出任何文件，文件静默落进「没归角色」。suffix 用 re.fullmatch（roles.py:271），带 $ 的写法（\"VO$\"）永远匹配不上；同一种认法的 extends 用 re.search，文档只写「正则」。实测：Java 枚举 UserType + suffix \"Type$\" → 没归角色；extends \"Type$\" 认得出。Fix: 改成「以它结尾」的匹配（去掉尾部 $、包一层 (?:…)$）并在文档写明；不带锚点的写法现在的语义是全名相等，改之前对拍。",
    "failure_scenario": "wiki.json 写 {\"id\": \"vo\", \"match\": [{\"suffix\": \"VO$\"}], \"stack\": \"java-spring\"} 覆盖默认的 vo 角色 → 所有 XxxVO 进「没归角色的文件」，没有任何报错。",
    "severity": "important"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 385,
    "summary": "选出的代表文件可能是同类里的少数派写法。pick_representative 的 docstring 说写法含「每个函数上的注解组合」，形状却只读 n.deco（L385），而 Java 的方法注解在 decorates_of 的结果里，函数也不收 deco 参数。实测：两个多数派文件（@Scheduled、无注释）对一个少数派文件（@EventListener、有注释），选了少数派。Fix: 收 deco 并在形状里用 marks_of(n, deco)（先对拍），或者把 docstring 改实。",
    "failure_scenario": "同类 3 个文件：A1、A2 的方法挂 @Scheduled 且没注释，B 的方法挂 @EventListener 且带 Javadoc → 代表选了 B，模板登记的是少数派的注解写法。",
    "severity": "important"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 174,
    "summary": "写在 record / object 上的补注不显示在登记声明上方，被归到「没登记进模板的声明上的补注」。record_decls 造的节点 path 为空（L174），N.key 成了「::名字」，skeleton._note_of 按键找不到。实测：record Point 登记了，「m/A.java::Point」的补注没用上，同文件类的补注用上了。Fix: record_decls 收文件路径写进 n.path。",
    "failure_scenario": "NOTES.md 生效区写「### svc/model/Version.java::Version」，Version 是 record → 模板里它上方没有补注，它出现在末尾「没登记进模板的声明上的补注」一节。",
    "severity": "important"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 47,
    "summary": "Kotlin 的枚举文件靠类型名后缀认不出角色，「命名」事实对它恒空。_DECL（L47）把 enum class X 读成 kind=enum、name=class。实测：enum class OrderStatus + suffix \"OrderStatus\" → 没归角色；Java 的 public enum 认得出。Fix: 种类组里 enum\\s+class 排在 enum 前，名字取真正的标识符，种类归 enum。",
    "failure_scenario": "a/OrderStatus.kt 写 enum class OrderStatus { PENDING }，角色认法是 suffix \"OrderStatus\" → 文件进「没归角色」。",
    "severity": "important"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 79,
    "summary": "Kotlin 类的「继承 / 实现」事实里出现参数类型，extends 认法会误认。_supers 抹主构造括号只抹最里一层（L79），带函数类型参数或默认值调用的主构造抹不干净，兜底正则从参数冒号截到行尾。实测：class B(val g: (Long) -> Unit) : Base() → ['Unit', 'Base']；class C(val m: Mapper = MapperImpl()) : Iface → 多出 Mapper、MapperImpl。Fix: 括号从里往外剥到稳定（剥成空串），或者只取最后一个深度为 0 的冒号之后的部分。",
    "failure_scenario": "Kotlin 类 class Foo(val cb: (Int) -> Unit) : BaseService() → 模板头「继承/实现」印出 Unit，extends 认法写到 Unit / Mapper 之类的名字会把它误认走。",
    "severity": "important"
  },
  {
    "file": "knowledge-wiki/scripts/kw/stacks.py",
    "line": 375,
    "summary": "kw.py stack 的报告里看不到「语言不属于所在模块的栈」的文件，要到 template 阶段才报。cmd_stack（stacks.py:375）把 assign_roles 的第三项丢掉了。Fix: cmd_stack 的结果与 _report 带上一行没参与（模块、扩展名、个数）。",
    "failure_scenario": "Java 模块里混进一个 helper.py → stack 的报告里既不在「没归角色的文件」、也没有别的提示；确认 wiki.json 之后 template 才报「没参与的文件 1 个」。",
    "severity": "pre_existing"
  },
  {
    "file": "knowledge-wiki/scripts/kw/skeleton.py",
    "line": 296,
    "summary": "索引若给 record / object 建节点，同一条声明会登记两次。file_decls 的去重名单只收 CLASS_KINDS（skeleton.py:296），TYPE_KINDS 还含 record / object。现在的 CodeGraph 不建这类节点，属假设情形。Fix: have 用 TYPE_KINDS。",
    "failure_scenario": "索引版本给 Kotlin 的 object 建了 kind=object 的节点 → 「登记 1 条（代表文件里共 2 个）」，写法分数的候选也翻倍。",
    "severity": "pre_existing"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 139,
    "summary": "类的注解里混进上一个声明的参数注解，出处指向别的类型。上一个顶层声明的头部以单独一行的右括号收尾、后面不空行就是注解行时，向上扫描不停下。实测：record Req 的折行参数表 + @Controller + class FooController → anns 里多出 Email，出处是 record 的第 2 行。Fix: 非注解行把深度从 ≥ 0 带到负数处停下。",
    "failure_scenario": "public record Req(@NotEmpty String name, /    @Email String email) / @Controller / class FooController { → FooController 的类注解是 ['Email', 'Controller']。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 115,
    "summary": "「类注解」「参数注解」里出现不是注解的 @X。四处口径不一：L115 声明行的注解不抹字符串（@PreAuthorize(\"@ss.hasPermission(1)\") → 多出 hasPermission）；L142 上方行里单独成行的嵌套注解值被当成类注解（@JsonSubTypes.Type → 多出 Type，克隆里有 4 处）；L531 参数注解对整段参数表取名；L545 注入取第一个 @。Fix: 四处统一——先 _code_only 抹字符串与注释，再把注解参数整个剥掉，最后取名。",
    "failure_scenario": "@JsonSubTypes({ /    @JsonSubTypes.Type(value = Cat.class, name = \"cat\") / }) / public abstract class Animal { → Animal 的类注解多出 @Type，出处指向缩进的那行。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 475,
    "summary": "「其它 N 项不足 X 个」被上限切掉，「等 N 项」多算一行。_share 把它并进 items 之后才切 [:cap]（roles.py:475）。实测：a=9…f=4、g=h=i=1、cap=6、at_least=2 → 「…、f 4/40、等 1 项」；9 项达标 + 2 个单次项 → 「等 4 项」（实际切掉 3 项）。Fix: 先切真条目，再在 cap 之外追加「其它 / 等」。",
    "failure_scenario": "注入一栏有 7 种达标、3 种只出现一次 → 模板头印「等 2 项」，读的人以为还有两种写法，其实是 1 种加一行汇总。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 185,
    "summary": "record / object 的头超过 40 行就没有节点，没有任何报告。record_decls 只在 40 行窗口里找收尾的 { 或 ;，找不到就 continue（roles.py:185）。实测：45 行的组件列表 → []；30 行 → 有节点。Fix: 不限 40 行（code_chars 遇到第一个顶层收尾符就停），或者到文件尾还没有时报出来。",
    "failure_scenario": "public record R( 后面 45 行带注解的组件，再 ) { → 模板里没有这个 record 的声明。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 148,
    "summary": "类的 extends / implements 可能整个丢失。声明头取「前 12 行里第一个 { 之前」（roles.py:148）：声明行上注解参数里的花括号也算，头超过 12 行后面的 implements 也不算。实测：@SuppressWarnings({\"unused\", \"raw\"}) public class FooController extends BaseController implements Bar { → supers 为空；class A extends B + 20 行注释 + implements Compat { → 只剩 B。Fix: 从 _DECL 匹配的末尾起按括号深度取到第一个顶层 { 或 ;，不设行数上限。",
    "failure_scenario": "同一个类，注解写在上一行时「继承/实现」有 BaseController、Bar，注解与 class 同行且带数组参数时是空的；extends 认法随之认不出。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 52,
    "summary": "四个引号状态机只有 _code_only 认转义引号。_paren_delta（L52）、_sig_parts（L405）、_split_params（L438）遇到反斜杠引号就把引号状态翻过来，深度与参数切分跟着错。实测（触发条件很偏）：@Foo(x = \"\\\") )\") 这一行让向上扫描越过 package 行，把第 1 行的 @file:JvmName 当成类注解。Fix: 共用一个跳过字符串字面量的步骤。",
    "failure_scenario": "@file:JvmName(\"Util\") / package p / @Foo(x = \"\\\") )\") / class C { → C 的类注解是 ['file', 'Foo']。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 79,
    "summary": "Kotlin where 子句里的类型参数上界被当成父类型。_supers 的 Kotlin 兜底（roles.py:79）从头截到行尾。实测：class Repo<T> where T : BaseEntity { → supers 为 ['BaseEntity']。Fix: 兜底之前先把 where 之后截掉。",
    "failure_scenario": "class Repo<T> where T : BaseEntity { → 「继承/实现」印出 BaseEntity，extends 认法写到它的会把不继承它的类认走。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 47,
    "summary": "Kotlin 的 fun interface 与反引号名字认不出。实测：fun interface Handler { → type_decls 为空，靠声明认的条件全部落空。Fix: 种类前允许 fun\\s+；名字另认反引号形式。",
    "failure_scenario": "Handler.kt 只有一个 fun interface Handler，角色认法是 suffix \"Handler\" → 文件进「没归角色」。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 47,
    "summary": "Java 的注解类型（@interface）认不出。实测：public @interface MyAnno { → type_decls 为空。克隆里 0 处。Fix: 种类组加 @\\s*interface。",
    "failure_scenario": "只含 public @interface MyAnno 的文件，靠 suffix / decl 的角色都认不出来。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 112,
    "summary": "第 1 行带 BOM 的文件认不出声明。util.read_text 不去 BOM，_DECL 是 ^ 锚定的（roles.py:112）。实测：\\ufeffclass Foo { → type_decls 为空，record_decls 同理。Fix: 读入时去掉开头的 \\ufeff（对其余消费方对拍），或者两个函数入口各去一次。",
    "failure_scenario": "没有 package / import 的 Kotlin 文件存成带 BOM、第 1 行就是 class Foo { → decl 为空，这个文件靠声明认的角色全认不出。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 203,
    "summary": "_role 的报错与检查对不上。实测：忘写 id 报「角色 id 只许小写字母、数字、连字符、下划线」；_x、-x 被拒而提示把连字符、下划线列为可用；match 为空时报「要有 id 和非空的 match」。Fix: 拆成三句——缺 id / id 不合法（首位要是字母或数字）/ match 要是非空列表。",
    "failure_scenario": "wiki.json 的角色漏了 id → 提示让人去找 id 里的非法字符，可 id 根本没写。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 229,
    "summary": "角色写错了不报。实测：角色对象里不认识的键（overlapp、kinds、dispaly）静默忽略；用户自己的两条角色 id 相同，后者静默盖掉前者。DEVELOPERS.md:207 说这类错误「都在读角色时报一句话，不静默忽略」。Fix: 键只认 id / display / stack / match / overlap / kind；用户角色之间 id 重复报一句。",
    "failure_scenario": "复制一条角色、忘了改 id → 只有后一条生效，前一条匹配到的文件进「没归角色」，没有一句提示。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 237,
    "summary": "kind: layer 写在非纯 glob 的角色上静默忽略。校验在纯 glob 分支里（roles.py:237），同一位置写 overlap 会报（L242）。实测：{\"kind\": \"layer\", \"match\": [{\"suffix\": \"DO$\"}]} → 不报、也不是 layer。Fix: 照 L242 给 kind 补同一句。",
    "failure_scenario": "用户想给一个按注解认的角色关掉重叠报告 → 每次跑都进「点名角色与现有角色重叠」清单。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 207,
    "summary": "认法的取值不校验，写错就永远匹配不上。实测：{\"decl\": [\"clas\"]}、{\"annotations\": [\"@Service\"]}、不认识的 entry_kind 都照收。Fix: decl 的值限五种；annotations 去掉开头的 @ 或者报一句。",
    "failure_scenario": "wiki.json 写 {\"annotations\": [\"@RestController\"]} → 这个角色一个文件也认不到，没有任何报错。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 315,
    "summary": "两个栈下的点名 glob 角色按登记表顺序认，不按 wiki.json 的顺序；点名角色互相撞也不进重叠报告。free 从 role_map.values() 来（roles.py:315）。实测：登记表 alpha 在 zeta 前，用户先写 legacy（zeta）后写 api（alpha）→ 文件归了 api。Fix: load_roles 记下配置里的序号，free 按它排。",
    "failure_scenario": "两条 glob 角色同时匹配 src/api/Old.ts，用户把想要的排在前面 → 归的是另一条，取决于登记表里栈的字母序。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 549,
    "summary": "注入一栏把参数修饰词当成类型。索引的签名保留参数上的 final，words[0] 就是 final（roles.py:549）。PLAUSIBLE：克隆里 95,531 个 Java 签名只有 1 个带 final。Fix: 取类型之前丢掉 MODS 里的词。",
    "failure_scenario": "构造器参数是 final QuotaService quotaService → 注入一栏出现 final。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 462,
    "summary": "注入一栏的全大写后缀不归类。_type_key 只认 [A-Z][a-z0-9]+$（roles.py:462），「命名」一栏（L505）另有全大写的兜底。实测：UserDAO → UserDAO，UserDto → *Dto。Fix: 照 L505 补兜底。",
    "failure_scenario": "同类 19 个类里 3 个注入 XxxDAO → 注入印成 UserDAO 1、OrderDAO 1，各不足 2 次被并进「其它」，而不是 *DAO 3。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 552,
    "summary": "注入一栏的分母含贡献不了的文件。分子只数带声明的 Java 文件，分母是全部同类（roles.py:552）。实测：2 个带构造器的 Java 文件 + 1 个 Kotlin 文件 → *Svc 2/5，Kotlin 的构造注入完全没数。Fix: 分母用真正走进这段的文件数。",
    "failure_scenario": "Java 与 Kotlin 混写的模块 → 注入一栏的 n/total 里 total 偏大。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 590,
    "summary": "前端三行的计数单位不一样。导入来源按 import 语句数，调用的封装按「文件里出现过这个子串」（roles.py:590-592），注释与 import 语句里的也算。实测：3 条 import → v 3；一个文件调 5 次 request → request 1。Fix: 统一成按文件数，或者改标签写明单位；调用的封装只数代码行。",
    "failure_scenario": "10 个文件里 3 个各 import 一次 request、其中一个调了 200 次 → 「调用的封装：request 3」，读起来像 3 次调用。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 536,
    "summary": "字段注解只数 kind 为 field 的节点，skeleton 登记变量用的 VAR_KINDS 还有 variable / constant / property（roles.py:536）。实测：TS 的 property（挂 @Input）→ 字段注解为空。Fix: 用 util.VAR_KINDS。",
    "failure_scenario": "Angular / class 风格的 Vue 组件里带装饰器的属性 → 模板头的「字段注解」是空的。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 524,
    "summary": "索引过期的节点照样进共识统计，出处行号伸在文件外面。role_facts 不按 in_file 过滤（roles.py:524），而 skeleton.in_file 的 docstring 写「登记与共识统计都不认」。实测：行范围在 3 行文件之外的节点 → 函数注解 ['@Scheduled 1']、返回类型 ['Promise 1']。Fix: 跳过 in_file 不成立的节点。",
    "failure_scenario": "文件改短了、索引没跟上 → 这个角色的函数注解、返回类型里仍算着已经删掉的方法。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 427,
    "summary": "Kotlin 的返回类型没核实过。_ret_type 把 kotlin 与 java 同样当成「返回类型 (参数)」（roles.py:427）。PLAUSIBLE：签名若是 fun foo(x: Int): String → fun，若是 foo(x: Int): String → foo；手头没有 Kotlin 索引。Fix: 拿一个 Kotlin 索引看签名长什么样，再决定走哪一支。",
    "failure_scenario": "Kotlin 仓库的返回类型一栏是清一色的 fun，或者全是函数名。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 330,
    "summary": "登记表里的栈没写 entry_exts 时，这个模块的文件全部进「没参与」，提示语却说「多半是还没登记的栈」（roles.py:330）。实测（配置是假设的）：栈 entry_exts 为空 → 该模块每个文件都记成没参与。Fix: load_registry 里少这个键报一句（stacks.py）。",
    "failure_scenario": "手写的 stacks/foo.json 忘了 entry_exts → 所有模块的文件都报「没参与的文件」，往「补登记表」的方向排查。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/scripts/kw/roles.py",
    "line": 11,
    "summary": "死代码：decorates_of import 进来没用过（roles.py:11，只在 L493 的 docstring 里出现）；_share 的 pre 参数没有调用方传（L466）。Fix: 删。",
    "failure_scenario": "无运行时影响；读代码的人会以为 role_facts 自己查了 decorates。",
    "severity": "nit"
  },
  {
    "file": "knowledge-wiki/DEVELOPERS.md",
    "line": 205,
    "summary": "文档与脚本不同步。DEVELOPERS.md:205 说 TS、Go 的角色「只列位置、命名、返回类型和入口方法」，role_facts（L579–595）还给 JS / TS / Vue 出导入来源、导出形式、调用的封装三行，各份文档里一处都没提；references/template.md:82 的 decl 取值少了 object，:81 的 suffix 没说匹配规则。违反 CLAUDE.md:85「Skill READMEs / SKILL.md / references / are the user-facing contract — keep them in sync with script behavior」。Fix: DEVELOPERS.md 4.3 与 template.md 的认法表补上这几处。",
    "failure_scenario": "CLAUDE.md（仓库根）Conventions 一节：keep them in sync with script behavior。读 DEVELOPERS.md 的人不知道前端模板头有这三行。",
    "severity": "nit"
  }
]
