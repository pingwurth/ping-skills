# 代码模板：模块 × 角色各一份

## 产物

```
knowledge/template/
├── NOTES.md        补注：人写（LLM 只能起草）。生效区才是输入
├── README.md       「模块 × 角色」的表 + 三份报告：没归角色的文件、还没有说明的模板、对不上符号的补注
├── manifest.json   产物清单；重跑时据此删掉过期的产物
└── roles/<模块>/<角色>.<扩展名>.tmpl     例：roles/services/billing-service/controller.java.tmpl
```

模板的单位是**模块 × 角色**：同一个模块里，同一种角色的文件（Controller、Service、Mapper、PO……）风格是统一的，合成一份；注解多种多样，总结在这一份里，用注释说明。新增同类文件时照着它写。

## 一份模板怎么来的

1. **认角色**：模块里的每个源文件按「模块认出的栈 → 该栈的角色顺序」归位，归第一个认它的角色。
2. **选代表**：有注释的符号最多 → 函数数最接近中位数 → 路径字典序。同类只有 1 个文件时它就是代表。
3. **抽骨架**：代表文件去掉函数体（保留声明、签名、注解、注释），函数体一律是 `TODO(实现): 骨架不含业务代码`。
4. **统计共识与变体**：从这个角色的全部文件统计，写进文件头的 `[自动生成]` 各行。
5. **拼说明**：角色级的补注渲染在文件头；同类其它文件列在末尾，那些文件上的补注也附在末尾。

同一份代码 + 同一份补注，必得同一份模板。全程零 LLM。

## 角色是数据

- 各栈的默认角色在登记表 `stacks/<栈>.json` 的 `roles` 里；仓库自己的叫法写进 `knowledge/wiki.json` 的 `roles`（带 `stack`）：`id` 相同的覆盖默认角色，其余排在该栈默认角色后面。
- **用户点名某文件/目录要模板**：在 `wiki.json` 的 `roles` 里加一条纯 `glob` 角色（`stack` 挑一个认识这种语言的栈），重跑 `kw.py template --write`。纯 `glob` 角色不受「语言的扩展名要在所在模块认出的栈里」的限制——所在模块没认出栈也一样认；语言不在任何登记表栈里的文件出不了骨架，只能补 `stacks/*.json`。
- **点名的文件已有角色**（已有模板）：`kw.py template` 会点名重叠（文件、它现在归哪个角色），停下问用户**覆盖**还是**共存**——覆盖在角色上写 `"overlap": "preempt"`（点名的先认，文件离开原角色），共存写 `"overlap": "coexist"`（两份模板并存，原角色的同类统计不变）；没写 overlap 时文件照归原角色，重叠只报不抢。
- 角色的形状与六种认法（任一条成立就算，列表顺序就是优先级）：

  ```json
  {"id": "controller", "display": "Controller", "stack": "java-spring",
   "match": [{"annotations": ["RestController", "Controller"]}]}
  ```

  | 认法 | 依据 |
  |---|---|
  | `annotations` | 顶层类型上的注解（Java / Kotlin） |
  | `extends` | 顶层类型 extends / implements 的名字（正则） |
  | `suffix` | 顶层类型名（正则） |
  | `decl` | 顶层类型的声明形式：class / record / interface / enum |
  | `glob` | 文件路径 |
  | `entry_kind` | 这个文件有哪种入口（读 `entries.json`） |

- 只有 Java / Kotlin 扫顶层类型（CodeGraph 不给 Java 的 record 建类型节点，所以靠一次很轻的源码扫描）。TS、Go、Python、Rust 的角色靠路径和入口种类认。
- 只看顶层类型：嵌在类里面的类型跟着外层走（写在 Service 里的 Command、Result 算 Service 角色）。
- 测试、生成物、被忽略的路径不参与。语言不属于所在模块认出的栈的文件只记个数（多半是还没登记的栈），不算「没归角色」。

## 模板长什么样

```java
// ============ 知识库·代码模板（自动生成，勿手改） ============
// 角色：Controller ｜ 模块：services/billing-service ｜ 同类 19 个
// 代表：src/main/java/com/sbs/billing/api/rest/VipQuotaController.java
// [自动生成] 放在哪：src/main/java/com/sbs/billing/api/rest 19/19
// [自动生成] 命名：*Controller 19/19
// [自动生成] 类注解：@RestController 19/19、@RequestMapping 19/19
// [自动生成] 注入：*Service 16/19、@Value 10/19、*Store 3/19
// [自动生成] 函数注解：@PostMapping 45、@GetMapping 31、@ExceptionHandler 23、@PatchMapping 1
// [自动生成] 参数注解：@RequestParam 51、@RequestHeader 42、@RequestBody 36、@PathVariable 35
// [自动生成] 代表里没有的写法：方法上 @PatchMapping 1 处（…/VipAdminController.java:L136）
// 说明（什么时候用 / 如何用 / 遵循什么规范）：写 knowledge/template/NOTES.md 的「### services/billing-service::controller」再重跑。

@RestController
@RequestMapping("/internal/v1/vip/quota")
public class VipQuotaController {
    // 代表文件的骨架：符号上方照旧是「补注 → 用法事实 → TODO(文档)」
}

// ─── 同类其它 18 个文件 ───
// …
// ─── 同类其它文件上的补注 ───      （有才出）
```

文件头的 `[自动生成]` 各行是事实，不是说明（没有内容的行不出）：

- **放在哪、命名、类型**：目录几个里几个、类型名后缀、class / record / interface / enum；
- **类注解、继承/实现**：每个几个里几个；
- **注入**（Java）：构造参数的类型名归类（`*Service`、`@Value`），只出现一次的并成「其它 N 项」；
- **函数注解、字段注解、参数注解、返回类型**：出现次数；Rust 的属性记成 `#[tauri::command]`；
- **入口方法**：靠入口种类认的角色（路由文件、页面），列 GET / POST 的分布；
- **代表里没有的写法**：同类的别的文件用过、代表文件没用上的，带出现次数和一个出处。

骨架不带编译能力，也不该被编译：`.tmpl` 后缀就是为了这个。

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
- 代表文件里某个符号的说明：键是 `### 仓库相对路径::符号名`（写类名则对全类生效）。已有注释的符号，补注以 `// [补注] …` 行注释追加；没有注释的写成该语言的文档注释。
- 同类其它文件上的符号补注不丢：附在该角色模板的末尾。
- 生成器只读**生效区**。LLM 起草的只能进**草稿区**；用户审过的才挪进生效区（原样剪贴）。挪之前不要动措辞。

### 起草补注的步骤（确认点 ⑤）

1. 把 README 的「还没有说明的角色模板」给用户看（按同类数排好序的）。问要不要起草、起草多少（建议先前 10 个角色）。
2. 每个角色：读代表文件的源码、模板文件头的共识与变体。三栏各写一两句，只写你能从代码与注释里核实的内容。核实不了的栏留空。
3. 追加进 `NOTES.md` 草稿区，键照抄清单。
4. 用户审阅后，按用户指示把通过的条目挪进生效区。
5. `python3 "$KW" template --repo . --write`，抽看两三个模板确认补注落在了文件头。

README 里「对不上符号的补注」是键写错了，或那个文件既不是哪个角色的代表、也不在哪个角色的同类里：告诉用户，由用户决定改键还是删条目。

## 闭环一：角色表与没归角色的文件（确认点 ④）

`template` 每次跑完会算：出得了骨架、却没有任何角色认领的文件，按模块与目录列出。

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

- **没能去掉函数体的节点**：宏、表达式体的边角。打开确认没有业务实现残留；有就把那个文件从角色里排除（加进 `ignore_globs`）。
- **索引与文件对不上的节点**：索引给的行范围伸到了文件外面。先跑 `codegraph sync` 再重跑。
- **没参与的文件**：语言不属于所在模块认出的栈（例：模块只认出了 Rust，里面的 `.tsx` 不参与）。栈登记齐了自然会归位。
