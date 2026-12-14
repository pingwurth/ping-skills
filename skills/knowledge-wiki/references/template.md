# 代码模板：模块 × 角色各一份

## 产物

```
knowledge/template/
├── NOTES.md        补注：人写（LLM 只能起草）。生效区才是输入
├── README.md       目录规则、人工维护的模板清单、「模块 × 角色」的表、占位符表、几份报告（没归角色的文件、还没有说明的模板、对不上符号的补注……），与控制台同一套数
├── manifest.json   产物清单；重跑时先据此删掉过期的产物，再写新的
├── <人工模板>       第一层其余的文件与目录：仅人工维护，生成器不写不改不删（例：统一响应.java.tmpl、自定义/）
└── roles/<模块>/<角色>.<扩展名>.tmpl     例：roles/services/billing-service/controller.java.tmpl
```

### 目录规则

第一层专门放**人工维护的模板**，自动生成的模板绝对不放这一层。这条界线由 `kw.py template --write` 的写盘代码保证，同时写进它生成的 `knowledge/template/README.md`（每次重跑覆盖，规则只在这一处）：

| 位置 | 谁维护 | `kw.py template --write` 对它做什么 |
|---|---|---|
| 第一层其余的文件与目录 | **仅人工**：人写、人改 | 不动——不写、不改、不删，只在 README 列出名字、语言与大小 |
| `roles/<模块>/<角色>.<扩展名>.tmpl` | 脚本自动生成，勿手改 | 重跑时重写；不再产出的按 `manifest.json` 清掉 |
| `README.md`、`manifest.json` | 脚本生成 | 每次重跑覆盖 |
| `NOTES.md` | 人写（LLM 只能往草稿区起草） | 只在缺失时建一份默认的，之后不动 |

- 自动生成的模板只落在 `roles/` 之下，永远不会写到第一层。
- 人工模板直接放在第一层，放子目录也行（第一层下的目录同样归人工）。文件名建议以 `.tmpl` 结尾，构建与 lint 不会把它当源码；别用上表四个保留名。从 `roles/` 复制出来改的，把文件头「自动生成，勿手改」那一行删掉。
- **LLM / agent 不在第一层写、改、删任何东西**；要给某类文件出自动模板，在 `wiki.json` 的 `roles` 里加角色（见下面「角色是数据」）。
- 删除、空目录清理、「不在清单里」的点名都只看 `roles/`：旧清单被手改、列了第一层的文件也不会删它。

模板的单位是**模块 × 角色**：同一个模块里，同一种角色的文件（Controller、Service、Mapper、PO……）风格是统一的，合成一份；注解多种多样，总结在这一份里，用注释说明。新增同类文件时照着它写。

## 一份模板怎么来的

1. **认角色**：模块里的每个源文件按「模块认出的栈 → 该栈的角色顺序」归位，归第一个认它的角色。
2. **选代表**：写法最能代表同类（类声明的形式、类注解、每个函数上的注解组合，在同类里最常见的）→ 有注释的符号最多 → 函数数最接近中位数 → 路径字典序。同类只有 1 个文件时它就是代表。
3. **挑声明**：代表文件里的声明分三类——类型（类、接口、枚举、结构体、record……）、变量（字段、常量、属性）、函数——每类最多登记 3 条，排法见下面「top 3 怎么排」。
4. **换占位符**：每条只取**声明头**（注解行 + 签名，到函数体为止），名字、类型、字面量换成占位符，见下面「占位符」。函数体一个字符都不进模板。
5. **统计共识与变体**：从这个角色的全部文件统计，写进文件头的 `[自动生成]` 各行。
6. **拼说明**：角色级的补注渲染在文件头；登记了的声明上的补注渲染在该声明上方；没登记的声明上的补注附在末尾。

同一份代码 + 同一份补注，必得同一份模板。全程零 LLM。

## 占位符

写法同 JetBrains 的 Live Template（`$VAR$`；JetBrains 新建类文件用的 `${NAME}` 在这里记作 `$NAME$`）。登记的声明里不出现仓库里的真实命名——类名、方法名、参数名、路由、字段类型、常量的值都没有。

| 占位符 | 含义 |
|---|---|
| `$NAME$` | 与文件同名的主声明（类、文件同名的导出、构造函数）的名字 |
| `$TYPE_NAME$` / `$FIELD_NAME$` / `$METHOD_NAME$` | 登记的类型 / 变量 / 函数自己的名字 |
| `$TYPE$` | 一个类型 |
| `$PARAMS$` | 整个参数表（空表保留 `()`） |
| `$VALUE$` | 字符串、数字字面量；变量的初值 |
| `$END$` | 函数体；类型的成员 |

保留下来的不是命名：

- 语言的关键字与修饰词（`public static final`、`export async`、`pub`）；
- 注解 / 装饰器 / Rust 属性的名字（`@RestController`、`@Transactional`、`#[tauri::command]`、`#[derive(…)]`）；注解的参数里只留「`名 =`」的成员名与 true / false；
- 语言自带的类型（`String`、`Map`、`Optional`、`Promise`、`Record`、`error`、`Option`、`str`……按语言各有一张表），以及一两个字母的泛型参数（`T`、`K`、`V`）。

别的一律换掉：`@GetMapping("/internal/v1/vip/quota")` → `@GetMapping("$VALUE$")`，`QuotaService quotaService` → `$TYPE$ $FIELD_NAME$`，限定名 `domain.Error`、`rusqlite::Result` 整段算一个 `$TYPE$`。同一个名字在这种语言里是内置、在那种语言里是仓库自己的类型（Go 的 `Error`、Java 的 `Result`），所以内置表按语言分开。

## top 3 怎么排

- **写法键** =（注解集合，修饰词，是否公有 / 导出，名字前有没有括号组即 Go 的接收者）。
- **分数** = 同类文件里出现过同注解 + 同修饰词声明的**文件数**。
- **顺序**：与文件同名的主声明最前 → 分数多的在前 → 公有 / 导出的在前 → 源码顺序；嵌在函数里的函数排在后面。
- 写法相同的只留第一条；每类最多 3 条。

例：`services/billing-service::controller` 的代表文件有 16 个函数，登记构造函数、`@ExceptionHandler` 方法、私有的静态辅助方法各一条——它们的写法在同类 19 个文件里最常见。

## 登记不了、不登记的

- 索引过期的节点（行范围伸到文件外面）、名字不是普通标识符的（匿名类）。
- 嵌在函数里的变量和类型（函数嵌在函数里的留着，排在后面）；Rust 内联测试模块里的。
- Lombok 生成的成员（`equals`、getter……）：索引建了节点，源码里没有。
- 定位不到声明头的（有花括号却找不到函数体在哪）：宁可不登记。
- 一行上有好几段声明时（单行的类型体 `interface X { a: string }`、同一行上的几个字段 `private int x, y;`、单行类里的方法），每条只取自己那一段——不带上同一行的兄弟成员，它们的名字照样不进模板。
- 源码里原有的注释、import、package 行、路由表这类写在函数体里的装配代码：都不进模板。入口与路由看 `knowledge/entries/`。

## 角色是数据

- 各栈的默认角色在登记表 `stacks/<栈>.json` 的 `roles` 里；仓库自己的叫法写进 `knowledge/wiki.json` 的 `roles`（带 `stack`）：`id` 相同的覆盖默认角色，其余排在该栈默认角色后面。角色只认 `id` / `display` / `stack` / `match` / `overlap` / `kind` / `concept` 七个键（`concept` 绑本体里的代码角色类，见 `$KW ontology`），别的键会报错；自己的两条角色 `id` 相同也报错（要改默认角色，就只留改的那一条）。
- **用户点名某文件/目录要模板**：在 `wiki.json` 的 `roles` 里加一条纯 `glob` 角色（`stack` 挑一个认识这种语言的栈），重跑 `kw.py template --write`。纯 `glob` 角色不受「语言的扩展名要在所在模块认出的栈里」的限制——所在模块没认出栈也一样认。栈还没登记的语言先补 `stacks/*.json`；SQL、Protobuf 这类语言登记表认得、模板引擎还没有登记器，栈认出来了也出不了模板——报告里单列「出不了模板的源文件」，不用管。
- **点名的文件已有角色**（已有模板）：`kw.py template` 会点名重叠（文件、它现在归哪个角色；控制台与 README 里都有），停下问用户**覆盖**还是**共存**——覆盖在角色上写 `"overlap": "preempt"`（点名的先认，文件离开原角色），共存写 `"overlap": "coexist"`（两份模板并存，原角色的同类统计不变）；没写 overlap 时文件照归原角色，重叠只报不抢。
- 角色的形状与六种认法（任一条成立就算，列表顺序就是优先级）：

  ```json
  {"id": "controller", "display": "Controller", "stack": "java-spring",
   "match": [{"annotations": ["RestController", "Controller"]}]}
  ```

  | 认法 | 依据 |
  |---|---|
  | `annotations` | 顶层类型上的注解（Java / Kotlin；写简单名，带 `@` 或包名也认） |
  | `extends` | 顶层类型 extends / implements 的名字（正则） |
  | `suffix` | 顶层类型名以它结尾（正则：`VO`、`VO$`、`.*VO$` 都行） |
  | `decl` | 顶层类型的声明形式：class / record / interface / enum / object |
  | `glob` | 文件路径 |
  | `entry_kind` | 这个文件有哪种入口（读 `entries.json`；种类是登记表各栈的 `entries`、引擎按 `page_file_glob` 生成的 `page_file`、或 `wiki.json` 的 `extra_entries` 里有的） |

- 只有 Java / Kotlin 扫顶层类型（CodeGraph 不给 Java 的 record 建类型节点，所以靠一次很轻的源码扫描）。TS、Go、Python、Rust 的角色靠路径和入口种类认。
- 只看顶层类型：嵌在类里面的类型跟着外层走（写在 Service 里的 Command、Result 算 Service 角色）。
- 测试、生成物、被忽略的路径不参与。语言不属于所在模块认出的栈的文件只记个数（多半是还没登记的栈），不算「没归角色」——`kw.py stack` 的报告里也有这一行「没参与的文件」。登记表认得、引擎还没有登记器的语言（`.sql`、`.proto`）另记一栏，也不算。

## 模板长什么样

```java
// ============ 知识库·代码模板（自动生成，勿手改） ============
// 角色：Controller ｜ 模块：services/billing-service ｜ 同类 19 个
// 代表：src/main/java/com/sbs/billing/api/rest/VipQuotaController.java
// [自动生成] 放在哪：src/main/java/com/sbs/billing/api/rest 19/19
// [自动生成] 命名：*Controller 19/19
// [自动生成] 类注解：@RestController 19/19、@RequestMapping 19/19
// [自动生成] 注入：*Service 16/19、@Value 10/19、*Store 3/19、其它 4 项不足 2 个
// [自动生成] 函数注解：@PostMapping 45、@GetMapping 31、@ExceptionHandler 23、@PatchMapping 1
// [自动生成] 代表里没有的写法：方法上 @PatchMapping 1 处（…/VipAdminController.java:L136）
// 说明（什么时候用 / 如何用 / 遵循什么规范）：写 knowledge/template/NOTES.md 的「### services/billing-service::controller」再重跑。
// 占位符（JetBrains Live Template 写法）：$NAME$ 与文件同名的主声明；…（占位符表见 README）

// ── 类型：登记 2 条（代表文件里共 7 个） ──

@RestController
@RequestMapping("$VALUE$")
public class $NAME$ {
    $END$
}

public record $TYPE_NAME$($PARAMS$) {
    $END$
}

// ── 变量：登记 1 条（代表文件里共 2 个） ──

private final $TYPE$ $FIELD_NAME$;

// ── 函数：登记 3 条（代表文件里共 16 个） ──

public $NAME$($PARAMS$) {
    $END$
}

private static Map<String, Object> $METHOD_NAME$($PARAMS$) {
    $END$
}

@ExceptionHandler($VALUE$)
public $TYPE$<Map<String, String>> $METHOD_NAME$($PARAMS$) {
    $END$
}

// ─── 同类其它 18 个文件 ───
// …
// ─── 没登记进模板的声明上的补注 ───      （有才出）
```

文件头的 `[自动生成]` 各行是事实，不是说明（没有内容的行不出）：

- **放在哪、命名、类型**：目录几个里几个、类型名后缀、class / record / interface / enum；
- **类注解、继承/实现**：每个几个里几个；
- **注入**（Java）：构造参数的类型名归类（`*Service`、`*DAO`、`@Value`），只出现一次的并成「其它 N 项」；
- **函数注解、字段注解、参数注解、返回类型**：出现次数；Rust 的属性记成 `#[tauri::command]`；Lombok 生成的 getter / setter 源码里没有，不计；
- **入口方法**：靠入口种类认的角色（路由文件、页面），列 GET / POST 的分布；
- **导入来源、导出形式、调用的封装**（JS / TS / Vue 的角色）：各数有几个文件（`vue`、`@/utils/request`、`request`、`axios`……），注释里的不算；
- **代表里没有的写法**：同类的别的文件用过、代表文件没用上的，带出现次数和一个出处。

模板不带编译能力，也不该被编译：`.tmpl` 后缀就是为了这个。

## 补注（NOTES.md）

```markdown
## 生效区

### services/billing-service::controller
- 什么时候用：BFF 调的内部接口，一个资源一个 Controller。
- 如何用：只注入 *Service；返回 ResponseEntity<Map<String, Object>>。
- 遵循什么规范：业务异常用类内 @ExceptionHandler 转成信封，不要在 Controller 里做业务裁决。

### services/billing-service/src/main/java/com/sbs/billing/infrastructure/persistence/BillingStore.java::find
- 什么时候用：按订单 id 读 billing.orders 的一行。
- …
```

- 整份模板的说明：键是 `### 模块路径::角色`，渲染在文件头。要写哪些，看 README 的「还没有说明的角色模板」，键可以直接抄。
- 某个符号的说明：键是 `### 仓库相对路径::符号名`（写类名则对该类里的符号生效）。**只对登记进了模板的声明生效**，渲染在该声明上方并标明键；没登记的（代表文件里的、同类其它文件上的）附在该角色模板的末尾，一条不丢。
- 生成器只读**生效区**。LLM 起草的只能进**草稿区**；用户审过的才挪进生效区（原样剪贴）。挪之前不要动措辞。
- 只有标题、没有正文的键不算一条：不算「有说明」，也不进统计。

### 起草补注的步骤（确认点 ⑤）

1. 把 README 的「还没有说明的角色模板」给用户看（按同类数排好序的）。问要不要起草、起草多少（建议先前 10 个角色）。
2. 每个角色：读代表文件的源码、模板文件头的共识与变体、登记的声明。三栏各写一两句，只写你能从代码与注释里核实的内容。核实不了的栏留空。
3. 追加进 `NOTES.md` 草稿区，键照抄清单。
4. 用户审阅后，按用户指示把通过的条目挪进生效区。
5. `"$KW" template --repo . --write`，抽看两三个模板确认补注落在了文件头。

README 里「对不上符号的补注」是键写错了，或那个文件既不是哪个角色的代表、也不在哪个角色的同类里：告诉用户，由用户决定改键还是删条目。

## 闭环一：角色表与没归角色的文件（确认点 ④）

`template` 每次跑完会算：能出模板、却没有任何角色认领的文件，按模块与目录列出。

你要做的：

1. 把「模块 × 角色」表和这份清单给用户看。清单长的，按目录归并再说，别把几百行原样甩出去。
2. 每一类给一个判断和理由，让用户裁决：
   - **加角色** → 在 `wiki.json` 的 `roles` 里加一条（按目录、后缀或注解认）；
   - **不用管** → 不出模板。
3. 改完重跑 `template --write`，直到剩下的都是用户明确认下不用管的。

常见的几种：`@Component` 这类什么都装的注解要不要单独成角色；按功能分的包（不是按层分的）要不要一个包一个角色。

## 闭环二：还没有说明的角色模板（确认点 ⑤）

见上面「起草补注的步骤」。

## 报告里还会出现的

控制台与 README 的汇总句是同一套（两边取同一份算好的报告），下面的数在两边一致。

- **索引与文件对不上的节点**：索引给的行范围伸到了文件外面（同类的全部文件都查，不只代表文件）。先跑 `codegraph sync` 再重跑。
- **超过读入上限的文件**：文件超过 4MB，只按前 4MB 算，后面的声明没登记。这不是索引过期，`codegraph sync` 治不了。
- **没参与的文件**：语言不属于所在模块认出的栈（例：模块只认出了 Rust，里面的 `.tsx` 不参与）。栈登记齐了自然会归位。
- **出不了模板的源文件**：登记表认得这种语言（本仓库认出的栈声称认这种扩展名），模板引擎还没有它的登记器（`.sql`、`.proto`）。栈登记齐了也出不了，不用管。
- **不在清单里的模板**：盘上有、`manifest.json` 没列的模板（旧清单读不了或被手改过留下的）。它们不会被自动清，确认是旧产物就手动删。
- **点名角色与现有角色重叠**：见上面「角色是数据」。
