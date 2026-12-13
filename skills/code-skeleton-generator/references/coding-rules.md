# 编码规矩：每条原则一个硬指标，每个硬指标一个现成工具

本文件是人读的规矩条例；机器读的是 `rules/rules.json`（单一事实源），两边的规矩 ID 逐条对账（`tests/test_contract.py`）。改规矩先改 `rules.json`，再改这里。

## 怎么读这张表

- **原则**（单一职责、开闭、依赖倒置……）本身查不了；能查的是它的**硬指标**——一个数得出来的门槛。没有可靠硬指标的原则不设关卡，列在文末的「审查清单」里。
- **Java** 一列是 Checkstyle 或 ArchUnit 的规则名，**TS / Vue** 一列是 ESLint 规则名，`—` 表示该栈没有对应检查。
- **生效**：「骨架期起」= 搭骨架时就查，填实现时继续查；「实现期」= 对桩是空转，往骨架里填逻辑时才咬人（`sk.py rules --profile impl`）；「仅骨架期」= 只管骨架的形态。
- 默认阈值取自阿里规约；手册没给数字的取业界工具默认值，逐条标了来源。

## 规矩清单

| ID | 原则 | 硬指标（默认） | 来源 | Java | TS / Vue | 生效 |
|---|---|---|---|---|---|---|
| SRP-1 | 单一职责 | 函数 ≤ 80 行（不计空行、注释） | 阿里规约【推荐】 | Checkstyle MethodLength | max-lines-per-function | 实现期 |
| SRP-2 | 单一职责 | 圈复杂度 ≤ 10 | Checkstyle / PMD 默认值 | Checkstyle CyclomaticComplexity | complexity | 实现期 |
| SRP-3 | 单一职责 | 嵌套 ≤ 3 层（if / for / try 各算） | 阿里规约【强制】 | Checkstyle NestedIfDepth 等三个 | max-depth | 实现期 |
| SRP-4 | 单一职责 | 参数 ≤ 5 个 | 阿里手册无此数字，取团队常见值 | Checkstyle ParameterNumber | max-params | 骨架期起 |
| SRP-5 | 单一职责 | 文件 ≤ 750 行 | SonarSource S104 默认值 | Checkstyle FileLength | max-lines | 骨架期起 |
| SRP-6 | 单一职责 | 类与接口的方法数 ≤ 35（接口隔离随它一起管） | SonarSource S1448 默认值 | Checkstyle MatchXpath | — | 骨架期起 |
| SRP-7 | 单一职责 | 类依赖的类型数 ≤ 20 | Checkstyle ClassFanOutComplexity 默认值 | Checkstyle ClassFanOutComplexity | — | 骨架期起 |
| SRP-8 | 单一职责 | 计划内的 Java 包或 TS / Vue 模块之间没有循环依赖 | ArchUnit / 深度模块惯例 | ArchUnit（在计划内的类上找环） | 内置 TS 导入图（SRP-8，跳过 `import type`） | 骨架期起 |
| OCP-1 | 开闭原则 | 一个方法里 instanceof 分支 < 3（代理指标：改用多态 / 策略） | 代理指标 | Checkstyle MatchXpath | — | 实现期 |
| OCP-2 | 开闭原则 | 改既有文件必须逐个登记理由，并经用户批准计划 | 流程关卡（sk.py plan） | 计划登记 + 摘要列删除行数 | 同左 | 骨架期 |
| DIP-1 | 依赖倒置 | controller 不依赖数据访问层；其他类不依赖 controller。TS：视图 / 组件 / store 不直接 import axios、不反向依赖视图层；api 层不反向依赖视图与 store | Spring 分层惯例；注解名、包名、目录均可配 | **ArchUnit** | no-restricted-imports | 骨架期起 |
| DIP-2 | 依赖倒置 | 不依赖以 Impl 结尾的具体实现类（自身代理除外）；@Service 类必须实现接口 | 面向接口编程；后缀与注解可配 | **ArchUnit** | — | 骨架期起 |
| DIP-3 | 依赖倒置 | 不用字段注入 | 项目可选，默认关 | ArchUnit NO_CLASSES_SHOULD_USE_FIELD_INJECTION | — | 实现期 |
| DIP-4 | 依赖倒置 | TS / Vue 深度模块根目录（默认 `src/packages`、`packages`）下：包外代码与包内测试只能导入模块根目录入口文件，不得穿透导入子目录内部实现 | 项目可选，默认关：只适用于「模块根目录文件即入口」的深度模块布局 | — | 内置 TS 导入图（DIP-4） | 骨架期起 |
| BASE-1 | 阿里强制项 | 类 / 方法 / 常量 / 包 / 成员 / 参数按阿里规约命名 | 阿里规约【强制】 | Checkstyle TypeName 等 7 项 | @typescript-eslint/naming-convention | 骨架期起 |
| BASE-2 | 阿里强制项 | 不出现魔法值（注解里的数字、字段初值豁免；-1 / 0 / 1 / 2 豁免） | 阿里规约【强制】 | Checkstyle MagicNumber | — | 实现期 |
| BASE-3 | 阿里强制项 | 无未使用的 import、无 `*` 通配 import | 通用 | Checkstyle UnusedImports、AvoidStarImport | @typescript-eslint/no-unused-vars | 骨架期起 |
| BASE-4 | 阿里强制项 | 类与公共方法有 Javadoc（构造函数不要求） | 阿里规约【强制】 | Checkstyle MissingJavadocType、MissingJavadocMethod | — | 骨架期起 |
| BASE-5 | 阿里强制项 | 不直接用 `System.out` / `System.err` 打印 | 阿里规约【强制】 | ArchUnit NO_CLASSES_SHOULD_ACCESS_STANDARD_STREAMS | — | 实现期 |
| SKEL-1 | 骨架形态 | 有方法体的方法恰好一条 `// TODO`，写清主干逻辑 | 本技能 | Checkstyle MatchXpath | 本地规则 skeleton/todo-in-body | 仅骨架期 |
| SKEL-2 | 骨架形态 | 方法体语句 ≤ 2 条（TODO + 桩），超出只提醒 | 本技能 | Checkstyle MatchXpath（warning） | 本地规则 skeleton/stub-only（warn） | 仅骨架期 |

几条要知道的细节：

- **BASE-3 在骨架期只提醒（两个栈都是）**：桩里用不到的 import（`request`、`CommonResult.success`、还没挂到模板上的函数）是骨架的正常状态，到实现期才升级成硬错。
- **TS 的 BASE-1 不管常量全大写**：Vue 3 里 `const route = useRoute()` 是惯用写法，硬要 UPPER_CASE 全是误报。变量允许 camelCase / PascalCase / UPPER_CASE 三种。
- **DIP-3 默认关**：芋道这类仓库的事实惯例就是 `@Resource` 字段注入，硬要构造器注入会全军覆没。要开的团队在项目覆盖文件里打开。
- **ArchUnit 只查计划内的类**：存量代码不进检查范围，所以用不着 ArchUnit 的「冻结存量违规」；被依赖的存量类照样会被导入，注解信息是完整的。计划文件与类按「包名.类名」对，不同包里的同名类各查各的。字段上的依赖没有行号，报第 0 行。
- **SRP-5 两个栈都数物理行**（空行、注释都算），别一边数物理行一边跳过空行。
- **SKEL-1 两个栈都只认行注释**：`/* TODO */` 不算。嵌套函数、lambda 里的 TODO 归里层自己，外层函数要有自己的那条（两个栈一样）；构造函数与类属性上的箭头函数不算方法，不需要 TODO。
- **DIP-1 的「视图不得 import 视图」跟芋道的惯例相反**：芋道前端把页面辅助文件也放在 `views/` 下，存量页面 40 个里 17 个互相 import。新骨架照默认写（共用的小模块放 `components/` 或 `composables/`）；要跟存量保持一致的团队，把 `ts.view_banned_imports` 覆盖成只剩 `axios`。目录匹配按送检文件所在的 package 根展开，前端代码在子目录里也查得到。
- **SRP-8 在计划内的类所在的包之间找环**：节点是包，边是「甲包里有个计划类依赖乙包里的计划类」；只看计划里的类，跨包的环一定至少经过两个计划里的类。不用 ArchUnit 自带的 `slices`：它按包名切，包名是包含关系时（`com.x` 与 `com.x.controller`）基包里的类不进任何切片，环就漏了。计划内的类都在同一个包里时不涉及。在芋道 system 模块 371 个存量类上试过：2.7 秒，报出 28 条存量包环（`service.auth` 与 `service.oauth2` 互相依赖这类）。
- **TS / Vue 的架构关卡不依赖任何外部工具**：`sk.py` 自己解析计划内文件的 import（`.vue` 只看 `<script>` 块），建依赖图。相对路径与 `tsconfig.json` 里 `paths` 的前缀别名（没有配置时 `@/` 兜底指到 `src/`）能解析出来，npm 包与解析不了的别名不算边。SRP-8 只在**计划内的文件之间**找环，口径与 Java 侧一致：存量文件里的环、计划文件与存量文件构成的环都不查。`import type` / `export type` 与花括号里全是 `type` 成员的导入在编译期被擦除，不算边。
- **DIP-4 默认关**：它认的是「模块根目录的文件是入口、子目录（如 `lib/`）是私有实现、`tests/` 是测试」这一种布局，命中 `ts.deep_module_roots`（默认 `["src/packages", "packages"]`，可覆盖）下 `<根>/<模块名>/` 的文件才生效。入口在 `src/index.ts` 的常见 monorepo 布局打开后会满屏误报——别开。打开后：包外代码与模块自己的 `tests/`、`__tests__/` 只能导入模块根目录的入口文件；包内非测试文件之间自由互导。只看计划内文件作为导入方的边。

## Java 两套工具的分工

| | 查什么 | 跑在哪 | 什么时候跑 |
|---|---|---|---|
| Checkstyle 13.7.0 | 体量、嵌套、命名、import 卫生、Javadoc、骨架形态 | 源码 | 编译之前 |
| ArchUnit 1.5.1 | 分层方向、面向接口、包间无环、标准输出、字段注入 | 编译产物（字节码） | 编译之后 |

依赖方向交给 ArchUnit 而不是 Checkstyle 的 ImportControl：ImportControl 只看 import 语句，类型写成全限定名就漏了；ArchUnit 看的是真实的依赖（字段、参数、方法调用、注解），而且按注解认角色（`@RestController` 就是 controller），不依赖包名长什么样。TS 没有对应的字节码工具，import 方向用 ESLint 的 `no-restricted-imports` 按目录分块查。

## 目标库规范优先：项目覆盖文件

仓库有自己的规范文档或惯例时以仓库为准。`init --rules <文件>` 登记一个 JSON，只写要改的键：

```json
{
  "rules": {
    "SRP-1": { "max": 50 },
    "DIP-3": { "enabled": true },
    "BASE-4": { "enabled": false }
  },
  "java": {
    "persistence_packages": ["..dal..", "..repo.."],
    "impl_suffix": "Impl"
  },
  "ts": {
    "view_globs": ["src/pages/**"],
    "api_globs": ["src/services/api/**"]
  }
}
```

- `rules.<ID>`：改阈值（`max`）、开关（`enabled`）、生效阶段（`stages`）或工具规则（`java`、`ts`；checkstyle 项要是模块名或带 `name` 键的对象）。`metric` / `source` 运行时没人读，不许覆盖。
- `java`：ArchUnit 认角色用的注解名（`controller_annotations`、`service_annotations`、`persistence_annotations`）、包名（`persistence_packages`，ArchUnit 的 `..包名..` 写法）与实现类后缀。
- `ts`：哪些目录算视图层 / 接口层（`view_globs`、`api_globs`），各自禁止 import 什么（`view_banned_imports`、`api_banned_imports`，gitignore 风格），以及 DIP-4 深度模块根目录列表（`deep_module_roots`，默认 `["src/packages", "packages"]`）。顶层只认 `rules`、`java`、`ts` 三个节，写错（大小写、多余的节）直接报错。

`init` 还会把宿主自带的 lint 配置（`checkstyle*.xml`、`.eslintrc*`、`eslint.config.*` 等）列出来：本技能不替宿主跑它们，读一下有没有要照办的规矩，再决定覆盖哪些阈值。

## 审查清单（不设硬关卡）

下面这些没有可靠的静态检查，不在关卡里；代码评审时人工看：

- **里氏替换**：子类别加重前置条件、别削弱后置条件。没有工具查得了。
- **迪米特**：少写 `a.getB().getC().doX()`。PMD 的 LawOfDemeter 误报太多，不进基线。
- **开闭原则的本义**：「对扩展开放、对修改关闭」是变更层面的性质，静态查不了。OCP-1 / OCP-2 只是两条代理指标。
- **DRY**：重复代码用 PMD 的 CPD 或 jscpd 才查得了，首版没接。
- **认知复杂度**：SonarSource 的口径，Java 要 PMD、TS 要 sonarjs 才有，首版没接；SRP-2 的圈复杂度先顶着。
- **接口隔离**：胖接口没有业界公认的数字，随 SRP-6 一起管。

## 维护备注（改规矩的人看）

**加一条规矩**：`rules/rules.json` 的 `rules` 里加一项（`id`、`principle`、`metric`、`source`、`stages`、`max`、`java`、`ts`），本文件的表加一行，`tests/test_contract.py` 会盯着两边对账。`java.checkstyle` 填模块名（可以是个列表），`max` 自动变成模块的 `max` 属性；`java.archunit` 填 `ArchGate.java.tpl` 里的规则 id。`stages` 写 `skeleton` / `impl`：骨架期、实现期各查哪些由此决定。

**写 Checkstyle 的 MatchXpath 规则，三条坑（都踩过）**：

- 不支持 `ancestor::` 这类反向轴，一用就抛 `UnsupportedOperationException`；
- 属性节点只能写在谓词里（`./IDENT[@text='x']`），不能当路径的结果取；
- 注释的文字在子节点 `COMMENT_CONTENT` 上，`SINGLE_LINE_COMMENT` 自己的 `@text` 只是 `//`；
- 方法体的子节点是「语句 + 分号」各算一个（注释挂在语句上，不是方法体的直接子节点），数语句时 `SEMI` 和 `RCURLY` 都要排掉，不然「TODO + 两条语句」会被数成四条。

**写 ArchUnit 规则，三条坑（都踩过）**：

- 自定义 `ArchCondition` 只能挂在 `classes().that(..).should(..)` 上；挂 `noClasses()` 时条件会被取反，违规全被吞掉、静默通过；
- `that()` 一个类都没匹配到时默认抛错，每条规则都要 `allowEmptyShould(true)`；
- `GeneralCodingRules.*` 是现成的 `ArchRule`，直接当规则用，不能再塞进 `should()`；它的 `that()` 子句是「访问了标准流的类」，没人访问就是零匹配，同样要 `allowEmptyShould(true)`；
- 自身代理的豁免按「包名.类名」比，不按简单名：不同模块里各有一份 `XxxServiceImpl`，它们互相依赖是真的违规。数组字段（`XxxImpl[]`）ArchUnit 报的是「依赖了元素类型」，照样能认出来；
- `ClassFileImporter.importPaths` 指到不存在的目录不报错、只给空集合：ArchGate 遇到空导入必须自己喊出来，不然「什么都没查到」会被当成通过。

自己写的 ArchUnit 规则要在说明末尾带 ` @ 包名.类名`（违规所在的那个类；环上的每个类各报一条），`sk.py` 拿它把违规对回计划里的文件；库规则（标准输出、字段注入）没有这个标记，只能按说明里的 `(Xxx.java:行)` 对，同名类不止一个时会说归属不确定。
