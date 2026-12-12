# 骨架怎么写：计划、模板、桩与 TODO

骨架 = **声明 + 桩**：包、类、字段、方法签名、注解、Javadoc 是真的，方法体只有一条 `// TODO` 和一个桩。骨架必须能直接编译；实现逻辑留给下一步。

## 第一步：从设计文档推出文件清单（plan.json）

读设计文档的「接口设计」「核心逻辑说明」（含网络调用清单与时序图）「数据库设计」「UI 与页面交互」，对照 `knowledge/template/README.md` 的模块 × 角色表，定下要新建和要改的文件：

| 设计文档里有什么 | 骨架里出什么 |
|---|---|
| 接口设计的一行签名 | Controller 的方法签名、Service 接口的方法签名 |
| 时序图 / 状态图 | 每个方法 TODO 里的主干逻辑（参与方按顺序就是步骤） |
| 数据库设计的表 | PO / DO、Mapper |
| 缓存设计的键 | 常量、CacheKey 类的字段 |
| 码值表 | 枚举 |
| 入参 / 出参 | ReqVO / RespVO / DTO |
| UI 页面清单 | 页面 `.vue`、api 模块、store |

`plan.json` 写到 `<WORKSPACE>/docs/agentspace/code-skeleton-generator/plan.json`：

```json
{
  "entries": [
    {"path": "yudao-module-xxx/yudao-module-xxx-server/src/main/java/cn/.../controller/admin/export/ExportController.java",
     "action": "create", "role": "controller",
     "template": "yudao-module-xxx/yudao-module-xxx-server::controller",
     "from": "接口设计 · 创建导出任务 / 查询任务"},
    {"path": "yudao-ui/yudao-ui-admin-vue3/src/api/export/index.ts",
     "action": "create", "role": "api", "template": null},
    {"path": "yudao-ui/yudao-ui-admin-vue3/src/router/modules/remaining.ts",
     "action": "modify", "role": "router", "reason": "登记一条路由"}
  ]
}
```

- `path`：仓库相对路径。
- `action`：`create`（文件必须还不存在）或 `modify`（文件必须已存在，且必须写 `reason`——改既有文件只做登记式修改）。
- `role`：knowledge-wiki 的角色 id（controller、service、service-contract、mapper、po、vo、api、page、store……）。手写的也填，交付摘要按它统计。
- `template`：`模块::角色`。脚本先找第一层的人工模板 `knowledge/template/<角色>.<扩展名>.tmpl`（不分模块、只认同扩展名），没有才用自动生成的 `knowledge/template/roles/<模块>/<角色>.<扩展名>.tmpl`；模块「.」的目录叫 `_root`。找不到合适的模板写 `null`。套了模板时 `role` 必须与模板的角色一致，对不上会被拦下。
- `from`（可选）：这条来自设计文档的哪一节，给自己和审阅的人看。

脚本会校验每一条，问题一次报齐；`create` 的文件已经存在、`modify` 的不存在、模板引用对不上都会被拦下。**改既有文件是 OCP-2「只做加法」的落点**：每条理由都会进交付摘要，删了多少行也会报。

## 第二步：套模板

模板（`knowledge/template/`）是 knowledge-wiki 从同类文件里统计出来的「共识 + 声明头」，带 `$VAR$` 占位符，没有 package、import 和方法体。四步：

1. **定位**：模块路径取 `knowledge/wiki.json` 的 `modules[].path`，在 `knowledge/template/README.md` 的表里查这个模块有哪些角色。第一层有同角色的 `<角色>.<扩展名>.tmpl`（人工维护的模板，计划表里标「第一层的人工模板」）就用它——它可能是人写的，没有 `[自动生成]` 头，照它的写法套；没有才用 `roles/` 下的。
2. **读共识**：模板文件头的 `[自动生成]` 各行是事实——放在哪（目录几个里几个）、命名（`*Controller 35/51`）、类注解（`@RestController 51/51`）、注入写法（`@Resource private $TYPE$ $FIELD_NAME$`）、函数注解（`@Operation`、`@PreAuthorize` 各多少处）。再看 `NOTES.md` 里 `### 模块::角色` 的说明（什么时候用 / 如何用 / 遵循什么规范）。
3. **换真名**：用设计文档里的真名实参替换占位符——`$NAME$` 是与文件同名的主类型，`$TYPE_NAME$` / `$FIELD_NAME$` / `$METHOD_NAME$` 是声明自己的名字，`$TYPE$` 是一个类型，`$PARAMS$` 是参数表，`$VALUE$` 是字面量，`$END$` 展开成类型的成员。package 和 import 自己补。模板文件头那些说明**不要抄进骨架**。
4. **填桩**：登记来的声明头里方法体是 `$END$`，换成 TODO + 桩（见下）。

**找不到合适的模板**：同角色、别的模块的模板只能当参考。「合适」= 同一个栈、包分层和注入写法一致。都不合适就手写，`template` 写 `null`；收工时摘要会列出这些角色，提醒补 `NOTES.md` 或加角色后重跑 `kw.py template`。仓库里没有 `knowledge/` 就全部手写，照宿主已有的同类文件写。不要手改 `knowledge/template/`。

## 第三步：桩与 TODO

**Java**：

```java
/**
 * 创建导出任务。
 *
 * @param req 导出请求
 * @return 任务 id
 */
@Override
public Long createExport(ExportCreateReqVO req) {
    // TODO 校验订单存在 → 判重（同一订单只能有一个未完成任务）→ 写 t_export_task → 发 order.export.created 事件
    throw new UnsupportedOperationException("TODO: createExport");
}
```

- **桩统一用 `throw new UnsupportedOperationException("TODO: 方法名")`**：任何返回类型都合法（基本类型、`void`、泛型），空方法体或只有 TODO 的非 void 方法在 Java 里编译不过。
- **一行 `// TODO`，写主干逻辑**：校验什么 → 调谁 → 写哪 → 发什么，三四步、一行写完。它来自时序图的参与方顺序，是给「详细逻辑实现」那一步的交接单。不要写实现，不要拆成十几条小 TODO。必须是行注释，`/* TODO */` 不算（两个栈都一样）。
- **桩只有一条语句**：方法体就是 TODO 加一个 `throw`。再往里塞第二条、第三条语句，SKEL-2 会提醒你骨架阶段写了实现。
- **构造函数不算**：只做依赖赋值的构造函数没有 TODO。接口方法、抽象方法、Lombok 生成的方法没有方法体，也没有 TODO——它们的主干逻辑写在实现类里。
- **类与公共方法都要有 Javadoc**：类的 Javadoc 写它管什么，方法的 Javadoc 写参数和返回值（从设计文档里抄）。
- 自身代理（`@Lazy private XxxServiceImpl self;`）是 Spring 事务自调用的惯用写法，DIP-2 不算它。

**TS / Vue**：

```ts
/** 创建导出任务。 */
export function createExportTask(data: ExportTaskCreateVO): Promise<string> {
  // TODO 校验表单 → POST /api/v1/export-tasks → 返回 taskId
  throw new Error('TODO: createExportTask')
}
```

- 桩用 `throw new Error('TODO: 函数名')`，TODO 写在函数体里。箭头函数、对象属性上的函数（比如 `setup()`）、Vue `<script setup>` 里的函数一样处理。函数套函数时各写各的 TODO：内层的那条不算外层的。构造函数、类属性上的箭头函数不需要 TODO（两个栈一样）。
- `.vue` 页面的 `<template>` 先放最小结构，事件处理函数照常留桩。

骨架阶段「未使用的 import」只提醒不拦（Java 与 TS 都是）：桩里用不到 `CommonResult.success`、`request`，函数还没挂到模板上，都是骨架的正常状态，到实现期才升级成硬错。

## 第四步：按角色推声明

| 角色 | 从设计文档取什么 | 注意 |
|---|---|---|
| Controller | 接口设计的表：路径、入参、出参、错误码 → 每行一个方法 | 注解照模板共识；只注入 Service 接口，不碰 Mapper / DO（DIP-1、DIP-2） |
| Service 接口 | 与 Controller 方法一一对应的方法签名 | 返回 VO / DTO，不返回 DO |
| ServiceImpl | 实现接口；TODO 写时序图里的主干 | 一个类管一摊事，方法数、依赖的类型数别撑爆（SRP-6、SRP-7） |
| Mapper / PO | 数据库设计的表与列 | 生成代码（MyBatis Plus、JPA）不写方法体 |
| VO / DTO / 枚举 | 入参 / 出参、码值表 | 枚举值与码值表的「枚举名 + 码值」一一对应，不另造同义词 |
| api（TS） | 接口设计的表 → 每行一个导出函数 | 只有 api 层 import 请求封装，视图层只 import api（DIP-1） |
| page / component（Vue） | UI 页面清单 | 处理函数留桩，TODO 写交互主干 |
| store / composable | 状态与复用逻辑 | 同上 |

参数超过 5 个（SRP-4）时别硬凑：把入参收成一个请求对象，设计文档的接口表跟着改。

## 改既有文件

只做**登记式修改**：路由表加一条、依赖注入配置加一行、枚举追加一个值、菜单 SQL 加一行。每一条都进计划、写清 `reason`、经用户批准。不要在骨架阶段改既有方法的实现——那是「详细逻辑实现」的事，也要单独立项。

关卡对改的既有文件只看这次新增的行（`git diff` 相对 HEAD，已暂存的也算）：历史内容里的模板头、`$TYPE$` 之类的字样、老的 TODO 不归这次修改管，也不会混进交付清单。git 给不出 diff（文件没进过 git、改动已提交、不是 git 仓库）时才退回整文件。
