# knowledge-wiki 在 yudao-cloud 的跑查记录（2026-11-30）

> 2026-11-30 22:57 到 12-01 01:05，`KW_VERSION` 0.3.0（ping-skills `b25686c`，自检 384 绿）在 yudao-cloud 的第一次冷启动。全程零提交、不改引擎；产物留在 yudao-cloud 的工作区。
>
> 引擎用的是 `b25686c` 这一版：00:11 起另一个会话开始改工作区里的引擎（见第 2 节「并发」），之后的命令改用这一版的快照。

## 0. 一页结论

- **能跑通，而且比预想的快**：阶段 0–9 全部走完，四项加测（`--refresh` 演练、`--map`、补注起草、角色重叠）都做了，全程墙钟约 2 小时 10 分（计划里估的是 5–7 小时）。确定性部分每条命令 2–15 秒。
- **确定性成立**：同样输入跑两遍，1,469 个文件逐字节相同；在另一个路径下的一次性克隆里重跑，`knowledge/`、`openwiki/` 与真仓库逐字节相同。
- **规模**：2 个栈、94 个模块；入口 4,247 条 / 1,127 张索引页（18MB）；311 份模板；330 个功能，写了 3 张卡；叙事层 5 页、49 条 Claims、92 条证据；地图 99,834 个节点。
- **37 个问题：P1 2 个、P2 23 个、P3 12 个**。自检 384 项前后都绿，这 37 个一条都没拦住。P1 是：
  1. **Y9** 索引页的调用链把索引器的推断边当成事实。CodeGraph 在每条 `calls` 边上带着置信度与出处，`kw` 装图时只取了源、目标、种类。`UserController` 页「深层可达」49 个文件里 18 个来自 system 依赖不到的模块。
  2. **Y34** 盖戳时自动改行号漂移，只改了链接的锚点，没改链接文字里的行号。改完卡面写着旧行号，状态却是「新鲜」。
- **这个规模下最该先修的三类**：调用链的可信度（Y9）、给确认点看的材料太长（Y5、Y19、Y27）、功能登记这一步靠人写一次性脚本（Y28、Y29）。
- **加测的结论**：`--refresh` 链路是通的——入口差量、卡片过期与漂移、叙事页过期都报得准，两页过期叙事页走完 update 后 `stale` 回到 0；过程中又查出 4 个问题（Y32–Y35）。`--map` 能建（268 秒），但技能文档里的「对照社区划分」少了 `cluster-only` 一步（Y37）。
- **写卡顺带查出靶场仓库的 13 条真问题**，记在 yudao-cloud 的 `knowledge/cards/问题清单.md`：资料变更通知在两种部署形态下都接不上、精简接口无权限注解且返回手机号、生产初始化脚本里只有 system 与 infra 的建表语句等。

## 1. 靶场状态与跑查方式

| 项 | 情况 |
|---|---|
| 仓库 | `/home/ping/gitProjects/yudao-cloud`，芋道 Spring Cloud（Maven 多模块，JDK8 分支）+ `yudao-ui/yudao-ui-admin-vue2`（Vue 2.7 + Element UI） |
| 分支 / HEAD | `master` @ `6506fc0eb`，远端是 gitee 上游 `zhijiantianya/yudao-cloud` |
| 工作区 | 用户未提交的改动 31 行：`yudao-ui/` 下 4 个 README 删除、1 个修改（5 files，+328 −23）；未跟踪的前端源码 3,300 文件（1,970 个 .vue）、`yudao-ui/yudao.7z`、`.codegraph/` |
| 规模 | 已跟踪 9,770 文件（Java 8,068）；21 个业务模块 + `yudao-framework`（19 个 starter）+ gateway + server |
| 起点 | 根目录没有 `AGENTS.md` / `CLAUDE.md` / `knowledge/` / `openwiki/` / `.openwikiignore` / `Makefile`，纯冷启动 |
| 已有索引 | `.codegraph/codegraph.db` 983MB，11,258 文件 / 294,576 节点 / 577,606 边，状态 complete，codegraph 1.6.2 |
| 引擎 | 仓库版 `knowledge-wiki/scripts/kw.py`（与 `~/.agents/skills/knowledge-wiki` 逐文件相同）；开工前 `selftest` 384 通过、0 失败 |
| 工具 | Python 3.12.11、Node 25.8.1、codegraph 1.6.2、graphify 0.9.103、openwiki CLI；没有 `mmdc`、没有 `/usr/bin/time` |

跑查方式：

- 用户开工前定的四件事：产物落真仓库工作区、不提交；八个确认点全按推荐自动过，每处的输出要点、裁决与理由记在本文件第 2 节；写 3 张卡（1 张主会话、2 张并行子 agent）；叙事层只建 5 页左右；四项加测全做（`--refresh` 演练、`--map`、模板补注起草、角色重叠裁决）。
- 每条 `kw.py` 命令经 `/tmp/kw-yudao-20261130/kwlog` 包装：记耗时、退出码，stdout 与 stderr 分开落 `/tmp/kw-yudao-20261130/logs/`，汇总在 `times.tsv`。全程 `python3 -B` + `--repo`。
- 跑查期间不改引擎：遇到 bug 记下来（编号 `Y#`）、绕过去；绕不过去就停在那一步。
- 规划期做过一次只读预演（在内存里构造 `stack --write` 会写的配置、跑 `scan_entries`，不落盘），数字用来定范围；下文的数字都是正式跑出来的。
- 原始日志、克隆、分派脚本都在 `/tmp/kw-yudao-20261130/`，重启即失。

## 2. 过程记录

### 耗时

`kw.py` 共跑了 90 次（`times.tsv`），退出码 0 七十三次、1 十二次（都是约定的「有事要裁决」）、3 五次。

| 步骤 | 耗时 | 备注 |
|---|---|---|
| `doctor --preflight` | 0.06 s | 六项 ok |
| `doctor` | 热跑 1.6 s；克隆里冷跑 13.7 s | 每次全量装载 19.6 万个节点 |
| `stack` | 2.6–2.7 s | 4 次 |
| `entries` | 4.3–5.3 s | 10 次合计 41.5 s |
| `pages` | 10–15 s | 1,127 页；5 次合计 60.5 s |
| `template` | 8.9–10.8 s | 19 次合计 164.8 s（角色重叠演练、补注起草的反复重跑都在里面） |
| `render` | 3.5 s | 13 次合计 43.3 s |
| `cards` | 1.7 s；带 `--brief` 3.5–4.0 s | 23 次合计 49.2 s |
| `stale` | 0.1–0.4 s | 92 条证据 |
| `codegraph sync` | 18 s | 取反之后索引 44 个文件、1,348 个节点 |
| `graphify extract --code-only` | 268 s | 11,356 个文件；99,834 个节点、38 万条边、2,558 个社区；产物 590MB |
| 写卡 1（主会话） | 约 17 分钟 | 含验图、盖戳、记发现 |
| 写卡 2 / 写卡 3（两个子 agent 并行） | 16.3 分钟 / 21 分钟 | 57 次 / 37 次工具调用，15.3 万 / 14 万 token |
| 叙事层 init（5 页） | 研究与起草约 25 分钟，OpenWiki 生命周期约 7 分钟 | 起草与子 agent 写卡同时进行 |
| `--refresh` 演练（含两次 OpenWiki update、`--makefile`） | 约 20 分钟 | |
| `selftest` | 8.4 s / 14.5 s | 开工前、收尾后都是 384 通过 |
| 全程墙钟 | 约 2 小时 10 分 | 22:57 → 01:05 |

### 阶段 0 · 预检与体检

`doctor --preflight` 六项 ok（0.06 s）。完整体检在没配置的仓库上报 2 项失败（缺配置、缺入口索引）、2 项提醒，退出码 1，热跑 1.65 s。索引一项是「状态 complete，索引器版本 1.6.2」「索引与文件对得上」。提醒开的两张药方 `kw.py render --write` 在这个状态下跑不通，退出码 3（Y1）。

### 阶段 1 · `stack`（确认点 ①）

输出要点（空跑 2.62 s、167 行）：

- 栈 2 个：`java-spring`、`ts-vue`，依据各 60 处；模块 94 个；文件 13,073。
- 未识别的模块 3 个：`script/livekit-poc/mp-gateway`（只有 TS/JS）、`yudao-module-mp-api` 与 `yudao-module-report-api`（报「带页面文件或别的语言，读两三个文件判断是什么框架」，实为误报，Y2）。
- 角色命中：后端 60 多个模块上都有默认角色的命中（mes-server 一个模块就有 controller 127、mapper 136、service 134、vo 369）；前端 `api` 540、`component` 816、`store` 10、`router` 1。
- 没归角色的文件 3,708 个（前端 1,558、`yudao-framework/yudao-common` 61、各 starter 几十不等），全部写在一行里（Y5）。
- 提议 tiers 是 frontend / backend，但前端档的 `match` 列了 8 条，其中 6 条是嵌在前端模块下的子模块，被 `yudao-ui/yudao-ui-admin-vue2/**` 盖住（Y4）。
- `yudao-server` 只有 `controller 1`，启动类没归 `app_main`（Y6）。

裁决（自动过，按推荐）：

| 事 | 裁决 | 理由 |
|---|---|---|
| 技术栈与模块 | 认 | 两个栈、94 个模块与实际一致 |
| `script/livekit-poc/**` | 加进 `ignore_globs` | PoC，不扫入口 |
| `yudao-ui/yudao-ui-admin-vue2/public/**` | 加进 `ignore_globs` | 89 个第三方 js 静态库 |
| `mp-api` / `report-api` | 不补栈 | Maven 纯 API 子模块，是误报（Y2） |
| tiers | frontend(`yudao-ui/yudao-ui-admin-vue2`) / backend(其余) | 引擎提议的精简写法 |
| roles · java-spring | 加 `convert`（`.*Convert$`）、`feign-api`（`.*Api$`）、`enum`（`decl: enum`） | MapStruct 转换器、Feign 契约接口、枚举三类数量大、写法统一 |
| roles · ts-vue | 加 `util`、`view-part`、`directive`、`layout`、`plugin`（都是路径） | 默认角色只认 components / composables / store / api / router |
| 其余没归角色的 | 认下不管 | 各 starter 里的 Filter、Handler、AutoConfiguration，业务模块的 `framework/` 包 |
| 语言 | zh-CN | 默认 |

`stack --write`（2.71 s）写出 `knowledge/wiki.json`（94 个模块、9 条忽略项），按裁决手改后重跑 `stack`（2.63 s）：文件 12,965；没归角色的文件 3,708 → 1,741（前端 `view-part` 认了 1,272、`util` 45、`layout` 21、`directive` 9、`plugin` 6；`yudao-common` 里 `enum` 5、`feign-api` 7）。

重跑时多出一条「已有知识源（knowledge（本技能的 knowledge/））：逐个问用户纳入 / 忽略 / 移出版本库」（Y3）。

### 阶段 2 · `entries`（确认点 ②）

输出要点（空跑 4.33 s）：

- 索引已有：`codegraph status` 报 11,258 文件 / 294,576 节点 / 577,606 边、状态 complete，不跑 `codegraph init`。
- 入口 4,216 条 / 1,096 页。后端 757 页 / 3,673 条（http_route 3,601、scheduled 40、app_main 25、event_listener 7）；前端 339 页 / 543 条（page_file 338、page_route 205，205 条全在 `src/router/index.js` 一个入口组）。
- 入口说明：4,216 条里只有 53 条有（Y7）。
- 索引器没解析 44 个源文件：业务目录名正好是 CodeGraph 的默认忽略名（出库 `out`、供应商 `vendor`、`views/infra/build`、前端的 `build/`）。控制台只给前 8 行取反，全的 14 行要从 `--json` 取。
- 疑似漏识别 44 个文件，控制台只列 25 个。写脚本逐个读声明与注解分成三类：**31 个是真漏**（Y10）、6 个是抽象类 / 接口定义、7 个是 demo。
- Feign 契约接口 50 个成了入口页（127 条，全靠兜底正则，触发词是注解原文）；46 个 `*ApiImpl` 里只有 1 个成了入口组（Y12）。

裁决（自动过，按推荐）：

| 事 | 裁决 | 理由 |
|---|---|---|
| `.gitignore` 加 14 行取反 | 做 | 引擎给的取反行，逐条取自 `entries --json`；这些目录底下没有被别的规则忽略的产物 |
| `codegraph sync` | 做，**先把 983MB 的索引库备份到 `/tmp`** | sync 不可逆。备份是计划外多的一步，来自后台独立审查 |
| 31 个真漏的入口 | `wiki.json` 的 `extra_entries` 加 8 条 glob | 登记表这轮不改，走文档点名的轻量通路：`event_listener` 22 个（`ApplicationListener` 子类 18、Flowable 监听器 4）、`scheduled` 5 个（轮询 3、`QuartzJobBean` 1、`SmartLifecycle` 1）、自定义 kind `coap_resource` 4 个 |
| 6 个定义、7 个 demo | 忽略 | 抽象类与接口不是入口；demo 在 `listener/demo/` 下 |

结果：

- `.gitignore` 多 16 行（空行、一行注释、14 行取反）。`git status` 相对基线只多 ` M .gitignore` 与 `?? knowledge/`。
- `codegraph sync` 18 s：「Synced 44 changed files；Added 44 — 1,348 nodes；Resolved 4,824 pending references (29 unresolved)」。索引 11,258 → 11,302 文件、294,576 → 295,924 节点。取反这条通路是通的。
- 重跑 `entries`：「没有处理函数 12 → 0 条」，不再报「索引器没解析」；`MesMdVendorController` 的页名从 160 个字符的路径式变回类名式。入口数没变（那 44 个文件里没有入口）。
- 加 `extra_entries` 后：入口 4,247 条 / 1,127 页；「没有处理函数 31 条」（整文件登记，Y14）；疑似漏识别 44 → 13（Y11）。
- `entries --write`（4.49 s）：`entries.json` 4.7MB。

### 阶段 3 · `pages`

- 空跑 10.08 s，`--write` 11.06 s：1,127 页、18MB（后端 788 页 11MB，前端 339 页 2.1MB）。每页 27–1,597 行，中位 80 行：≤50 行 228 页、51–100 行 482 页、101–200 行 398 页、201–500 行 18 页、>500 行 1 页。
- 抽看 7 页：`UserController`（246 行）、`DeptApi`（Feign 契约）、`RedisStreamMessageCleanupJob`（scheduled）、`YudaoServerApplication`（启动类）、前端路由表页（1,597 行）、`views/system/user/index.vue`（page_file）、`CrmContractStatusListener`（manual）。
  - 入口清单是对的：HTTP 方法加路径拼出来了（`POST /system/user/create`），位置链接逐条能点开，相对前缀四级正确；前端路由表页带 `meta.title`（「知识文档分享」）。
  - 接口到实现是通的：`AdminUserService.createUser` 在 L1，`AdminUserServiceImpl` 在 L2–L3 的可达表里（CodeGraph 的 dynamic dispatch 链接）。
  - 调用链里混着按名字连错的边：`GET /system/user/page` 的被调方里有 mall 模块的 `BrokerageUserConvert.convertList`，「深层可达」49 个文件里 18 个来自 system 依赖不到的 bpm、erp、im、iot、mall（Y9）。
  - 「测试」一节列了 hrm、oa、ai、iot、mall、pms 九个别的模块的测试（同上一轮 O10，这个规模下更吵）。
  - 启动类页按源文件路径命名（Y15）；`@Scheduled` 的触发词不带时间表达式（Y16）；边界点把 CRM 合同（`contract`）当成 IPC 契约（Y17）；manual 页「处理方法」一列是空的反引号（Y18）。

### 阶段 4 · 功能登记（确认点 ③）

- 默认提议（空跑 1.77 s）：339 行、38KB，全是前端一页一功能；开头明说「只盖第一档（frontend）；其余 3704 条入口在别的档」。不落盘。
- 聚合分派用一次性脚本 `/tmp/kw-yudao-20261130/make_registry.py`（照 `references/cards.md` 第 4 步，`python3 -B`，入口一律经 `ref_of`，`check_registry` 零问题才写）。规则：

| 入口 | 归到哪 |
|---|---|
| 后端 `http_route` | `<模块短名>-<域路径>`：模块短名去掉 `yudao-module-` 与 `-api` / `-server` 后缀（mall 的四个子模块是 `mall-product` 等）；域取 `controller.(admin\|app).` 之后、类名之前的包段；Feign 契约接口取 `.api.` 之后那段，与同域控制器并成一个功能；控制器 ≤ 5 个的小模块（report、mall-statistics）一模块一功能 |
| `scheduled` / `event_listener` / manual | 类名里带着同模块某个功能的域名就并进去，否则进 `<模块短名>-background` |
| 前端 `page_file` / `page_route` | 逐条按页面文件路径：`views/<一级>/<二级>` 对得上同模块后端功能 id 的并进去（显式 `"tier": "backend"`）；对不上的立 `fe-<一级>-<二级>`；登录、布局、重定向、没解析出组件的路由归 `fe-shell` |
| `skip`（69 条） | 25 个启动类、20 个框架内部 `*CommonApi`、17 个单体启动器的默认控制器、7 个演示代码 |

- 脚本出了 5 回错才对：字符串格式少了一对括号、标题表取键时 `KeyError`、限定名是 `包名::类名` 而正则按点号匹配、域路径里带点、小模块规则的 id 拼成了 `report-report`。前四个被异常或 `check_registry`（`bad_id` 93 条）当场拦住，第五个没有任何检查拦住，是翻清单时看见的。上一轮同一个步骤也是四回。
- 结果：**330 个功能**（mes 60、前端独立 57、mall 28、oa 24、im 16、system 16、ai 15、hrm 15、infra 14、crm 13…；后端 273、前端 57；75 个功能只有 1–3 条入口，最大的 `hrm-salary` 84 条）、覆盖 4,175 条入口、`skip` 69 条；`cards.json` 211KB。标题取自前端路由的 `meta.title` 或控制器的 `@Tag(name)`，45 个取不到就用 id。
- `cards`（空跑 1.77 s）：「330 个功能、4175 条入口」，状态表 330 行全是缺卡。`cards --write`：缺卡清单 330 行、147KB（每行把该功能的入口名全列出来）。

### 阶段 5 · 模板（确认点 ④⑤）

- 空跑 8.9 s、153 行：默认角色加第一轮补的角色出 274 份模板、覆盖 8,278 个文件；没归角色的 1,668 个。
- 这一关改了两处角色：
  - `convert`：按后缀加的角色在 `stack` 里认到了 6 个文件，`template` 里一份模板都出不来——MapStruct 的 `@Mapper` 被默认的 `mapper` 角色先认走（Y8）。改成纯 glob `**/convert/**` 加 `"overlap": "preempt"`。
  - 加 `service-contract`（`.*Service$`）：576 个 `XxxService` 接口本来都「没归角色」，只有 573 个 `XxxServiceImpl` 归 `service`。
  - `util` / `view-part` / `layout` 写 `"overlap": "coexist"`：它们与默认的 `page` / `component` 按路径必然重叠，不写就每次都报重叠要人确认（Y23）。
- 改完：**311 份模板**、覆盖 9,842 个文件、没归角色 1,097 个（各 starter 里的 Filter / Handler / 策略、`views/im/**` 的 store 与 utils 之类，认下不管）。`--write` 9.4 s：314 个文件、2.6MB，平均 66 行、最长 1,240 行；README 714 行。
- 角色重叠演练（点名 `UserController.java`）四步都对：

| 步 | 结果 |
|---|---|
| 不写 `overlap` | 空跑报「点名角色与现有角色重叠：…UserController.java（现在归 controller）」；`--write` 零改动（只报不抢） |
| `"overlap": "preempt"` | 多出 `user-controller.java.tmpl`；`controller.java.tmpl` 的「同类」51 → 50 |
| `"overlap": "coexist"` | 两份并存，`controller` 回到 51，「覆盖文件」多 1 |
| 删掉角色 | 「删除过期 1」；产物回到 314 个文件 |

  `overlap` 写成别的值：退出码 3、一句话「overlap 要是 preempt（点名的先认）或 coexist（两份并存）」。
- 补注（⑤）：按 README「还没有说明的角色模板」挑了 5 个角色（mes 的 controller / service / mapper、前端的 api / page），读代表文件并用全模块的计数核实后起草，先进草稿区：报告「草稿区待审 5 条」，模板不变。挪进生效区后：模板文件头出现 `[补注]` 三行；符号级的键 `…MesCalCalendarController.java::getCalendarList` 落在登记的那条函数上方；故意写错的键 `no/such/File.java::foo` 被 README 的「对不上符号的补注」点名。
- 抽看的几份模板：mes 的 controller / service / mapper 文件头事实很足（`@PreAuthorize` 750、`@Transactional` 169、`@Lazy` 169、`BaseMapperX` 133/136）；system 的 mapper 与 controller 选错了代表（Y20）；前端的 api / page 模板几乎是空的（Y21）。

### 阶段 6 · 接线（确认点 ⑥）

- 空跑 3.5 s、152 行 diff：新增 `AGENTS.md`、`openwiki/INSTRUCTIONS.md`、`.openwikiignore`、`knowledge/README.md`，修改 `.gitignore`（加 4 行）。`CLAUDE.md` 没有被创建（`render.py:151` 只在它已存在时加指针，Y26）。
- `--write`：新增 4、修改 1。紧接着再空跑，`openwiki/INSTRUCTIONS.md` 又要改一行——「坑清单：（暂无…）」变成「根目录 AGENTS.md 里的约定与坑」，因为第一遍出计划时 `AGENTS.md` 还不存在。再 `--write` 一次才稳（未变 4 个）（Y24）。
- `INSTRUCTIONS.md` 69 行：模块一行列了 75 个路径，默认忽略项（`**/*.pb.go` 这些与本仓库无关的）逐条写进去，候选主题里露出伪栈名 `manual`（Y25）。`.openwikiignore` 11 条里没有 `knowledge/entries/**`、`knowledge/template/**`、`knowledge/cards/**`。
- `git status` 相对基线：多 ` M .gitignore`、`?? .openwikiignore`、`?? AGENTS.md`、`?? knowledge/`、`?? openwiki/`；`.codegraph/` 因为已被忽略不再出现。`yudao-ui/` 下你的改动逐字没动（`diff --stat` 仍是 5 files，+328 −23）。

### 写卡 1 · `system-user`（主会话）

| 步 | 结果 |
|---|---|
| `resolve system-user` | 「卡 knowledge/cards/backend/system-user.md：缺卡」，入口 32 条 |
| `cards --brief` | 351 行、**146.7KB**，其中「上游调用点」一节 133.6KB（91%），全是别的模块的同名方法（Y27） |
| 探索 | `codegraph_explore` 1 次（带 `projectPath`，动态分派链接把接口方法连到实现），读代码约 12 次 |
| 写卡 | 208 行、24.8KB，72 个证据链接、4 张 Mermaid 图（ER、组件、时序、状态） |
| `cards` | 「待盖戳」，说明列空白，退出码 1（正常）。为了看这一行要在 338 行输出里翻到第 324 行 |
| 验图 | 4 张都能解析（playwright + 本地 HTTP + CDN 导入 mermaid 11.4.1）；`.playwright-mcp/` 落在 ping-skills，收尾时删 |
| 盖戳 | `cards --write`：盖戳 1 张，问题清单留一行「待补」；`evidence.json` 记了 68 条指纹 |
| 记发现 | 2 行：① 资料变更通知接不上（`AdminUserProducer` 发的是进程内的 Spring 事件，监听方在 im 服务里，im 服务只依赖 `system-api`，单体启动器的 pom 里 im 是注释掉的）；② 账号、手机、邮箱的唯一性只靠先查后写，三个索引都不是唯一索引 |
| `doctor` | 0 项失败、1 项提醒（缺卡 329 张） |

- 盖戳之后又改了一次卡：写「相邻卡」时点了 `system-post`，翻登记表才发现芋道把 `PostController`、`PostApi` 放在 `dept` 包下，按包段切域的规则把它们并进了 `system-dept`，登记表里没有 `system-post`。改完要重新盖戳（Y28）。
- brief 给的两条线索在这个仓库上都不好用：「上游调用点」是同名方法的全文匹配；「现有说明」一列全空（Y7）。真正的上游（前端 `src/api/system/user.js` 里按 URL 调用的函数、`views/system/user/index.vue`）是自己按路由字符串搜出来的。

### 写卡 2、3（两个子 agent 并行）

| | 卡 2 `hrm-employee`（Feign 调用方） | 卡 3 `system-dept`（Feign 提供方，含岗位） |
|---|---|---|
| brief | 654 行、160.8KB；登记表 67 条入口 | 272 行、77KB；26 条入口 |
| 子 agent | 57 次工具调用、16.3 分钟、15.3 万 token | 37 次工具调用、21 分钟、14 万 token |
| 卡 | 273 行、42KB、102 个证据链接、4 张图 | 241 行、40KB、133 个证据链接、4 张图 |
| `cards` | 待盖戳，说明列空白 | 同 |
| 验图 | 4 张都能解析 | 同 |
| 回报的发现 | 5 条，逐条对着代码核过，全部成立 | 7 条，全部成立 |
| 问题清单 | 5 行 | 6 行（路由少写一个斜杠那条没记） |

- 两个子 agent 都守住了「只写一个文件」：`git status` 没有多出别的路径。回报先原文落进 `knowledge/cards/子代理回报.md`，核完填清单后删掉。
- 复核时把一条发现扩大了范围：子 agent 报「生产脚本里没有 hrm 的建表语句」，我查了全仓 `*.sql`——生产脚本里只有 system（各方言合计 288 张）与 infra（99 张）的建表语句，member、bpm、pay、mall、iot、mes、oa、pms、im、fms、wms、ai、hrm 都只在各模块的测试资源里（H2 语法）。
- 我改过一处：卡 2 的时序图把「发开通通知」那一跳的参与者标成 `AdminUserApi`，实际是 `NotifyMessageSendApi`，改了参与者的名字。
- 两个子 agent 都说 brief 的「上游调用点」整节是别的模块的同名方法，按交代略过了（Y27）。
- 三张卡一起盖戳（卡 1 盖戳后改过字，重新进了一趟清单，多出一行「没有新发现」）。问题清单合计 13 行真发现：`system-user` 2 行、`hrm-employee` 5 行、`system-dept` 6 行。
- 登记表在这一步又露出一处不足（Y29）：功能的标题取的是第一个控制器的 `@Tag`，`hrm-employee` 叫「员工档案详情」，实际覆盖整个员工域（67 条入口、12 个控制器、1600 行的服务实现）；按包段切出来的功能在 mes、hrm 这种大模块里仍然偏大。

**并发**：00:11 发现 ping-skills 工作区里的 `knowledge-wiki/scripts/kw/selftest.py` 被改了——是另一个会话在回修审查意见，不是这次跑查。为了让跑查前后用的是同一版引擎，从这一步起 `kw.py` 改用开工那一版（`b25686c`）的快照（`git archive` 到 `/tmp/kw-yudao-20261130/engine/`）；此前各步跑的时候工作区的引擎与 `b25686c` 逐文件相同。

### 阶段 7 · 叙事层（OpenWiki init，确认点 ⑦，限量 5 页）

- 调 `openwiki` skill，`openwiki_begin`（init，zh-CN）回到 planning；它读进去的 `wikiGoal` 就是 `openwiki/INSTRUCTIONS.md` 的全文（含那一行 75 个模块的长清单、伪栈名 `manual`，Y25），`languageChanged: true`。
- 计划 5 页：`quickstart.md`、`architecture/overview.md`、`architecture/request-flow.md`、`architecture/feign-rpc.md`、`architecture/system-module.md`。研究与起草是在两个子 agent 写卡的那段时间里做的（草稿放在 `/tmp`，每页 55–66 行，每条论断的行号先核过，89 条证据用脚本验了「文件在、行段不越界、首尾不是空行」），所以从 `begin` 到 `finish` 约 7 分钟。
- 队列顺序由 OpenWiki 定（feign-rpc → overview → request-flow → system-module → quickstart），与提交计划的顺序不同；5 页都一次提交通过。共 49 条 Claims、92 条证据。
- `finish` 返回 complete。产物 15 个文件、180KB：5 页、2 个生成的 `index.md`、5 份 `.claims/*.json`、`.last-update.json`、`.page-manifest.json`。OpenWiki 给每页的 front matter 补了 `verified`（带时间戳）与 `sources`。
- `doctor`：0 项失败，链接检查干净。提醒「OpenWiki 定时工作流：托管不在 GitHub…删掉它」——`openwiki_begin` 在 `.github/workflows/` 下写了 `openwiki-update.yml`（88 行，每日 8 点、`contents: write`），照提示删掉，提醒消失（上一轮 B30 的修复在这个仓库上生效）。
- OpenWiki 还往 `AGENTS.md` 文末追加了一个 `<!-- OPENWIKI:START -->` 块（10 行，英文）（Y31）。技能文档的阶段 6、7 都没提这两处落盘。
- `stale`：证据 92 条、已变 0、没有过期页，退出码 0；但多了一行「上次更新之后改过 3309 个源文件」（Y30）。
- `render` 空跑：未变 4 个。这次叙事层放在最后做，`INSTRUCTIONS.md` 没有再变（上一轮「OpenWiki 跑完之后再 render 会让证据过期」的教训没有重现）。

### 阶段 8 · 存储（确认点 ⑧）

没有提交。入库清单（都是本技能与 OpenWiki 的产物）：

| 路径 | 内容 | 规模 |
|---|---|---|
| `knowledge/entries/` | 入口索引页与 `entries.json` | 1,128 个文件、18MB |
| `knowledge/template/` | 311 份模板，加 README、NOTES、manifest | 314 个文件、2.6MB |
| `knowledge/cards/` | 3 张卡、登记表、指纹、问题清单、缺卡清单 | 6 个文件、324KB |
| `knowledge/wiki.json`、`knowledge/README.md` | 配置与各层说明 | |
| `openwiki/` | 5 页叙事、2 个索引、5 份 Claims、元数据、说明文件 | 15 个文件、180KB |
| `AGENTS.md` | kw 的路由块，加 OpenWiki 自己追加的块 | |
| `.openwikiignore` | 11 条忽略项 | |
| `.gitignore` | 多 20 行（14 行取反、kw 加的 4 行、2 行注释与空行） | |

不入库：`.codegraph/`（索引）、`graphify-out/`（地图，590MB、8,427 个文件）。

`git status` 从基线的 31 行变成 35 行：少了 `.codegraph/`（已被忽略），多了 ` M .gitignore`、`?? .openwikiignore`、`?? AGENTS.md`、`?? knowledge/`、`?? openwiki/`。`yudao-ui/` 下你的改动没动（仍是 5 个文件，+328 −23）。

回滚：`rm -rf knowledge openwiki graphify-out AGENTS.md .openwikiignore`，`git checkout -- .gitignore`（基线里它是干净的），再 `codegraph sync`。同步之前的索引库备份在 `/tmp/kw-yudao-20261130/codegraph.db.bak`（重启即失）。

### 阶段 9 · 演练与幂等性

- `doctor`：0 项失败、1 项提醒（缺卡 327 张）。`stale`：退出码 0，没有过期页。`cards`：退出码 0，「合计：缺卡 327、新鲜 3」。
- 幂等：对 `knowledge/`、`openwiki/`、`AGENTS.md`、`.openwikiignore`、`.gitignore` 的 1,469 个文件做 sha256 清单，按 `references/refresh.md` 的顺序把 `entries`、`pages`、`cards`、`template`、`render` 各再 `--write` 一遍，清单逐字节相同。
- 以后怎么用（照技能文档转述）：改代码前看 `AGENTS.md` 的路由表。某个入口的行为查 `knowledge/entries/`；要动某个功能先读它在 `knowledge/cards/` 的卡（现在只有 `system-user`、`system-dept`、`hrm-employee` 三张，其余 327 个功能的清单在 `knowledge/cards/缺卡清单.md`）；要新增一个 Controller、Service 或页面，照 `knowledge/template/` 里所属角色的模板写。切片交付后说「更新 wiki」。要给某个功能写卡、重写过期的卡，说「给 X 写张卡」。

### `--map`

- `graphify extract . --code-only`：268 秒，AST 抽取 11,356 个文件，3 个文件有语法错误、599 个文件抽不出符号（`pom.xml` 这类）。`graph.json` 99,834 个节点、38 万条边、2,558 个社区；`graphify-out/` 590MB。没有在仓库别处落文件，也没装钩子。
- `doctor` 的「地图」转 ok。`.openwikiignore` 里没有 `graphify-out/**`，但 `.gitignore` 里有，OpenWiki 按 git 清单取文件时看不到它，不构成问题。
- `graphify god-nodes --top 15`（5 秒）：前 13 名全是框架公共类型（`CommonResult` 4,478 条边、`PageResult` 3,433、`BaseMapperX`、`BaseDO`……），第 14 是 `AdminUserApi`（594）——唯一的跨服务契约，和叙事页「system 是底座」对得上。第 3 名 `service`、第 11 名 `_` 是抽错的节点。
- `graphify query`：默认 2,000 token 的预算在这个规模下只够看几个节点（`AdminUserApi` 一层就有 595 个，要 38,816 token 才列全）；名字有歧义时退出码 3，要写成 `路径::符号`。
- **文档缺一步**：`extract --code-only` 跑完不生成 `GRAPH_REPORT.md`，社区要再跑 `graphify cluster-only` 才有名字（要调模型，或 `--no-label` 留占位）。`references/refresh.md` 的「地图」只写了 extract、god-nodes、query，却说「拿到社区划分……对照架构页」（Y37）。这次没有做社区对照。

### `--refresh` 演练（一次性克隆）

克隆在 `~/.cache/kw-yudao-20261130/wt`：`git clone --shared`，补拷未跟踪的前端、`knowledge/`、`openwiki/`、接线文件、改过的 `.gitignore`；索引库用 sqlite 的在线备份取一致快照（2 秒）。全程用 `REPO=<克隆>` 跑同一份 `kwlog`。

**先对拍**：克隆里 `doctor`、`stale`、`cards` 的结果与真仓库相同，五个生成器各 `--write` 一遍零改动，`knowledge/`、`openwiki/`、`AGENTS.md` 与真仓库逐字节相同。

**`openwiki_begin`（update）没有返回 noop**：一进克隆什么都没改，OpenWiki 就报「上次更新之后改过 4,662 个路径」并进入 planning，5 页都挂进了更新窗口。清单里除了未跟踪的前端，还有 `knowledge/entries/**`、`knowledge/cards/**`——`kw` 自己的生成物（Y32）。提交了一个空计划把它收掉。

**改五处代码**（`/tmp/kw-yudao-20261130/drill-edit.py`），`codegraph sync` 两次共 32 秒：

| 改动 | 想验什么 |
|---|---|
| `UserController` 加一个接口、删一个接口 | 入口差量；卡片证据失效；登记表对不上 |
| `AdminUserMapper` 顶部插 3 行注释 | 行号漂移（原文还在） |
| `AdminUserServiceImpl` 第 107 行的注释改字 | 被引用行段的内容变了 |
| 网关端口 48080 → 48099 | 叙事页证据过期 |
| 新增一个页面 `views/system/user/preferences/index.vue` | 前端入口差量 |

**按 `references/refresh.md` 的 1–7 步走**：

| 步 | 结果 |
|---|---|
| 1 `doctor` | 退出码 0（提醒不拦）：「过期 1」「2 / 92 条证据已变：2 页要重写」 |
| 2 `entries --write` | 「新增 2，移除 1，内容变化 0，仅行号变化 0；新页 1」，准 |
| 3 `pages --write` | 「新写/改写 341」：多加了一个页面，前端模块里的 339 页全部被改写（Y33） |
| 4 `cards` | `system-user` 过期：「`UserController.java:L203-L229` 指向的行段已不存在」；「认不出的入口：system-user → getSimpleUserListByNickname」；新接口名 `getUserSummary` 与 `MpStatisticsController` 里的同名方法撞上，「同名入口散在多个文件：mp-statistics → …」；「3 条入口没归功能」。都报得准 |
| 4 改登记表后 | 在 `DeptMapper.java` 顶部再插 3 行：`system-dept`「新鲜 26 行号漂移 5 处，--write 自动改」。把卡 1 失效的那条证据改对后变「待盖戳」。`cards --write`：「盖戳 1 张，修行号漂移 5 处」 |
| 5 `template --write` | 新写/改写 4 |
| 6 `render --write` | `INSTRUCTIONS.md` 跟着入口数变了（543 → 544），改 1 |
| 7 `stale` | 退出码 1：「已变 2 条」，`architecture/system-module.md`、`quickstart.md` 两页过期。上面那行「上次更新之后改过…」把这次真改的 4 个文件列在最前 |
| OpenWiki update | `claimIssues` 与 `kw stale` 指的是同两条证据。一页原样确认（`confirmedClaimIds`），一页改了正文并修订论断（同一个 id）；`finish` 后 `stale` 回到 0。没动的页时间戳不变 |

- **盖戳改出来的错**：修行号漂移之后，卡 3 里那 5 处链接变成了「文字 `DeptMapper.java:L13-L35`、锚点 `#L16-L38`」。锚点对了，卡面上写的还是旧行号，状态却是「新鲜」（Y34）。
- **流程上的一个缺口**：入口被删之后 `cards --write` 会以退出码 3 停下（「登记表写错了」），漂移修复与盖戳都要等登记表改对。这是对的。但 `refresh.md` 第 4 步只写了「有入口没归功能：问用户立卡还是写进 skip」，没写「入口没了：从登记表里删掉这个名字」（Y35）；`doctor` 的「知识卡片」一行也看不出「登记表写错」这一类（Y36）。
- **`--makefile`**：没有 Makefile 时 `render --write --makefile` 退出码 3「没有 Makefile，无处加目标」。放一个只有 `help` 目标的 Makefile 后加上 `wiki-*` 六个目标，`KW` 写成 `$(HOME)/.cache/kw-yudao-20261130/engine/knowledge-wiki/scripts/kw.py`（引擎在家目录下，走的是 `$(HOME)` 分支）；再跑一遍零变化；`make wiki-stale` 能跑。

### 规划期苗头的核实结果

| # | 苗头 | 结果 |
|---|---|---|
| 1 | 入口说明只认 Javadoc | 成立，Y7 |
| 2 | 启动类没归 `app_main` | 成立，Y6 |
| 3 | 纯 API 子模块报未识别 | 成立，Y2 |
| 4 | tiers 提议不精简 | 成立，Y4 |
| 5 | 确认点 ①③ 的输出过长 | 成立，Y5、Y19 |
| 6 | 抽象监听器子类报漏识别 | 一半成立：它们其实是真漏了（注解在父类），Y10；剩下的定义与 demo 没处安放，Y11 |
| 7 | Feign 契约接口被当成服务端路由、调用链断在接口 | 一半成立：调用链没断（CodeGraph 的动态分派链接接到了实现），但触发词是注解原文、实现类没有自己的入口页，Y12 |
| 8 | 冷启动没有 `CLAUDE.md` 时 `render` 不建 | 成立，Y26 |
| 9 | `graphify-out/**` 不进 `.openwikiignore` | 事实成立，但不构成问题：`.gitignore` 里有它 |
| 10 | `stale` 把未跟踪文件算成「上次更新之后改过」 | 成立，Y30 |
| 11 | `script/livekit-poc` 没被当成 PoC 提示 | 不成立：它本来就走「未识别的模块」那条路报出来了 |
| — | 规划时没看到、跑起来才露出来的 | Y1、Y3、Y8、Y9、Y13、Y14、Y20–Y25、Y27、Y29、Y31–Y37 |

**并发**（收尾时补一句）：另一个会话到收尾时已经在工作区里改了 7 个引擎文件（`entries.py`、`routes.py`、`scan.py`、`selftest.py`、`skeleton.py`、`stale.py`、`util.py`，+535 −89）。这次跑查没有碰它们；开工前与收尾后的 `selftest` 都是在 `b25686c` 的快照上跑的，都是 384 通过。

## 3. 问题清单

### P1 · 会改变结果，或给出假安稳

| # | 现象 | 位置 | 证据 | 修法 |
|---|---|---|---|---|
| Y9 | 索引页的调用链把索引器的推断边当成事实。CodeGraph 在每条 `calls` 边上带着 `metadata.confidence`（0.9 / 0.65 / 0.4…）与 `provenance`（`heuristic` = 接口到实现这类动态分派链接），`kw` 装图时只取 `source, target, kind`，全丢了 | `codegraph.py:79-96` | `UserController` 页：`GET /system/user/page` 的被调方里有 mall 模块的 `BrokerageUserConvert.convertList`（库里这条边的 `confidence` 是 0.65、`refName` 是 `UserConvert.INSTANCE.convertList`）；「深层可达」49 个文件里 18 个来自 system 依赖不到的 bpm、erp、im、iot、mall。全量量过：3,601 个 http_route 处理函数的 12,859 条一级出边里，819 条置信度低于 0.9、123 条是 `heuristic`、293 条从一个业务模块连到另一个业务模块（其中 161 条置信度还是 0.9）。前端同样：`views/system/user/index.vue` 页的调用链连到 member、ai、erp、hrm 的组件 | 装图时把 `metadata` 与 `provenance` 一起读进来：置信度低于 0.9 的边、`heuristic` 边、跨「不可能有依赖」的模块的边，单列成「按名字推断，待核」或不进调用链；同一入口的多条边按置信度高的先留 |
| Y34 | 盖戳时自动改行号漂移，只改了链接的锚点，没改链接文字里的行号：卡面上写着旧行号，链接指向新位置，状态是「新鲜」 | `evidence.py:187-203`（`apply_drift` 对链接型引用只替换 `](路径#Lx)` 这一段） | 克隆里 `DeptMapper.java` 顶部插 3 行后 `cards --write` 报「修行号漂移 5 处」。改完的卡里这 5 处是「文字 `DeptMapper.java:L13-L35`、锚点 `#L16-L38`」「文字 `L21-L23`、锚点 `L24-L26`」。反引号写法的引用是对的（文字与行号一起换） | 链接型引用连方括号里的文字一起改：匹配扩到 `[名字:L起-L止](路径#L起-L止)` 整体，文字与锚点用同一对新行号 |

### P2 · 不报错，但让确认点看不全或看错

| # | 现象 | 位置 | 证据 | 修法 |
|---|---|---|---|---|
| Y2 | Maven 的纯 API 子模块被报成「未识别的模块 · 带页面文件或别的语言」，让人去读代码判断框架 | `stacks.py:180-187`、`stacks.py:206-211` | `yudao-module-mp-api/pom.xml` 的 `<parent>` 是 `yudao-module-mp`，唯一的依赖是内部的 `yudao-common`：子模块自己的清单里没有框架标记就不认栈，而「继承上层的栈」又要求子模块没声明任何依赖。同仓库的 `pay-api` 因为 pom 里写了 `spring-boot-starter-validation` 就认出来了 | 子模块声明了依赖但一个栈都没认出时，也继承最近的认出了栈的上层模块 |
| Y3 | `stack --write` 之后照文档重跑 `stack`，它把自己刚生成的 `knowledge/` 报成「已有知识源」，要问纳入 / 忽略 / 移出版本库 | `stacks.py:371-375` | 日志 `008-s1-stack-configured.out`「4. 已有知识源（knowledge（本技能的 knowledge/））」；`--write` 之前（005）没有这条。阶段 5 起文档本来就要求「改 wiki.json → 重跑」 | `knowledge/` 里有 `wiki.json` 就是本技能自己的产物，不进这条提示 |
| Y5 | 确认点 ① 的材料在这个规模下读不了：「没归角色的文件」把 70 多个模块的计数写在一行（2,869 个字符）；`--write` 把 167 行报告原样再印一遍 | `stacks.py:346-354`、`stacks.py:376-401` | `005-s1-stack.out`、`007-s1-stack-write.out`；配置后那一行仍有 60 多项 | 按数量取前 N 个模块，其余并成「另 M 个模块共 K 个」；`--write` 只报结果 |
| Y6 | 类注解一个都认不出：多行注解的参数里夹了 `//` 注释行 | `roles.py:114` | `YudaoServerApplication.java` 的 `@SpringBootApplication(scanBasePackages = {…}, excludeName = { // … })`：向上扫描在注释行上停下，25 个启动类里 1 个归不了 `app_main`。把文件里的注释行去掉再喂给 `type_decls`，就认出 `SpringBootApplication` | 向上扫描先看括号深度：还在注解参数里（深度为负）的注释行不算结束 |
| Y7 | 入口说明只认 Javadoc 与声明上方的注释，不认 Swagger 的 `@Operation(summary = …)` / `@ApiOperation(value = …)`。写卡的人从索引页与 brief 的「现有说明」一列拿不到需求线索 | `scan.py:195-217`（`node_doc` / `source_doc`） | 4,216 条入口里 4,163 条 `has_doc=False`；`UserController` 16 条入口只有 1 条有说明。芋道全系用 `@Operation(summary = "新增用户")` 写接口说明 | Java 的说明来源加一条：方法注解里的 `@Operation(summary)`、`@ApiOperation(value)`、`@Tag(name)`（类级，可当整页的副标题） |
| Y8 | 默认 `mapper` 角色靠 `@Mapper` 注解认，把 MapStruct 的转换器（也是 `@Mapper`）一并认走了，`mapper` 模板的同类里混着两种东西 | `stacks/java-spring.json:83-97`、`roles.py:307` | 84 个 `*Convert.java` 里 78 个归了 `mapper`（`convert` 角色只认到 6 个）；`mapper` 合计 713 个文件。按后缀加的 `convert` 角色排在默认角色后面，永远轮不到 | `mapper` 角色排除名字以 `Convert` 结尾的；或登记表加一个排在它前面的 `convert` 角色。本仓库的绕法是纯 glob 角色 `**/convert/**` 加 `"overlap": "preempt"` |
| Y10 | 继承与接口驱动的入口认不出：登记表只认方法上的注解。注解在父类、或靠实现某个接口进来的回调都不是入口 | `stacks/java-spring.json:176-247` | 31 个真漏的入口文件：`BpmProcessInstanceStatusEventListener` 的 18 个子类（`ApplicationListener`）、Flowable 的 `ExecutionListener` / `TaskListener` / `AbstractFlowableEngineEventListener` 4 个、Quartz `QuartzJobBean` 1 个、Californium `CoapResource` 4 个、`SmartLifecycle` 1 个。控制台把这些和抽象类、demo 混在一张 44 个的清单里，靠人眼分不开 | Java 的 `event_listener` 加一条按 `extends` / `implements` 认的来源（`ApplicationListener`、`ExecutionListener`、`TaskListener`、`JavaDelegate`、`QuartzJobBean`…）；注解在父类的方法，子类的覆写也算入口 |
| Y11 | 「疑似漏识别」没有「已核实、可忽略」的去处，每次重跑都要人工再判一遍 | `entries.py:668-683` | 核实并补了 `extra_entries` 之后还剩 13 个：6 个抽象类 / 接口定义（`TenantJob` 是注解类型、`AbstractRedisChannelMessageListener` 等）、7 个 demo（`listener/demo/` 下）。它们每次 `entries` 都会再报 | `wiki.json` 加一个 `suspect_ignore`（glob 加理由），报过并认下的不再列 |
| Y12 | Feign 契约接口页两处不对劲：路径是常量拼接时触发词只能是注解原文；服务端的实现类没有自己的入口页，RPC 提供方被记在 `-api` 模块名下 | `entries.py:393-423`、`entries.py:503-508`、`stacks/java-spring.json:177-186` | `DeptApi` 页的触发词是 `` `@GetMapping(PREFIX + "/get")` ``，实际路径是 `/rpc-api/system/dept/get`；46 个 `*ApiImpl`（都是 `@RestController`）只有 `IoTDeviceApiImpl` 成了入口组，而且它是因为实现类重复声明了注解，与契约页重复 | 触发词把 `PREFIX` 这类常量解出来（接口里的 `String PREFIX = …`）；带 `@FeignClient` 的接口不按服务端路由登记，入口归到实现类的方法上 |
| Y13 | 路由表一个入口组 205 条入口，一页 1,597 行；被路由到的页面没有自己的页，调用链全挤在路由表页里 | `pages.py:149-299` | `knowledge/entries/frontend/yudao-ui.yudao-ui-admin-vue2/src.router.index.md`：入口清单 210 行、调用链 1,355 行、边界点 47 行（上一轮 O19 的放大版） | 路由表页只留入口清单，每个被路由的页面各出一页放调用链；或入口超过 N 条的组按条截断调用链并点名 |
| Y14 | `extra_entries` 用 `glob` 时没法指定 `symbol`：命中的文件全是整文件入口，没有处理函数、没有调用链；自定义 kind 能用，但同类入口在汇总表里被拆成两行 | `entries.py:564-578` | 加了 8 条 glob 之后「没有处理函数 31 条」；汇总表里是 `java-spring event_listener 7` 与 `manual event_listener 22` 两行 | glob 条目也支持 `symbol`（按文件名或正则挑方法）；汇总表按 kind 合并、栈写在括号里 |
| Y19 | 确认点 ③ 的三样输出都是几百行，而且之后每次 `cards` 都重印一遍：默认提议、状态表、缺卡清单 | `cards.py:288-290`、`cards.py:355-358`、`cards.py:242-255` | 默认提议 339 行、38KB（只盖前端一档）；有了登记表后 `cards` 每次打印 330 行状态表，全是「缺卡」；缺卡清单 330 行、147KB，每行把该功能的入口名全列出来。`cards --write` 也是先印整张表再说结果 | 状态表只列有事的（过期、待盖戳、开头不对）与合计，缺卡的点名进缺卡清单；缺卡清单的「入口」列截到前几个并写「共 N 条」 |
| Y20 | 代表文件按「有注释的符号最多」选，选中的常是少数派，登记的写法不是同类的主流写法 | `roles.py:326-334`（`pick_representative`） | system-server 的 `mapper`：代表是 `SmsCodeRedisDAO`（`@Repository public class`，3/35），模板登记的就是它；32/35 的 `@Mapper interface … extends BaseMapperX` 没登记。system-server 的 `controller`：代表是 `OAuth2OpenController`，登记的 3 条函数全是 `@PermitAll` 的开放接口写法，`@PreAuthorize`（同类里 143 处）一条没有 | 挑「写法最能代表同类共识」的文件：按写法键给同类文件打分（覆盖最多同类写法、少用罕见写法），平手再比函数数与注释；至少保证登记的第一条函数是同类最常见的写法 |
| Y21 | 前端模板的信息量近零：文件头只有「放在哪」，正文是一两条空壳 | `roles.py`（`role_facts` 的共识只统计 Java 的注解与注入）、`skeleton.py` | `api.js.tmpl` 251 行：头 3 行事实，正文 `export function $METHOD_NAME$($PARAMS$) { $END$ }` 一条，其余 240 行是 539 个同类文件名。「都 `import request from '@/utils/request'`、每个函数 `return request({ url, method, params })`」这些真正的约定一条都没进去。`page.vue.tmpl` 登记的是 `$METHOD_NAME$() {}` 与 `async $METHOD_NAME$() {}` 两条 Options API 的方法壳 | 给 JS / TS / Vue 补一套共识事实：导入来源、导出形式、调了哪个封装（`request(`、`store.dispatch`、`emit(`）；Vue 页面记 `<template>/<script>/<style>` 结构、注册的子组件、`data` / `computed` / `methods` 的分布 |
| Y23 | 仓库自己的路径角色没法声明成「普通角色」：`wiki.json` 里只写 glob 的角色一律被当成「点名的」，与默认角色按路径必然重叠时每次 `template` 都报「跟用户确认后…」，不写 `overlap` 就一直问 | `roles.py:205-211`、`roles.py:306-316` | 给 ts-vue 补的 `util` / `view-part` / `layout`：第一遍空跑报 3 行重叠，`view-part` 一条就是 987 个文件（10 个加「另 977 个」）。它们是分层角色，不是点名某个文件 | 角色上加一个明确的类型（如 `"kind": "layer"`）当普通角色处理、按顺序认；或者重叠报告只对真正的点名角色（单个文件）出 |
| Y24 | `render --write` 在冷启动仓库上第一遍不稳定：第一遍建出 `AGENTS.md`，第二遍 `openwiki/INSTRUCTIONS.md` 才跟着变，要再跑一次才稳 | `render.py:176-177`（`pit` 看的是盘上此刻有没有 `AGENTS.md`，而出计划时它还没写） | 日志 037 → 038 → 039：第一遍「新增 4，修改 1」；紧接的空跑报「修改 openwiki/INSTRUCTIONS.md」，「坑清单：（暂无…）」变「根目录 AGENTS.md 里的约定与坑」；再写一次后「未变 4 个」。这中间 `doctor` 会报一条自己造成的「落后于当前配置」 | `pit` 按「这次计划之后 `AGENTS.md` 在不在」算 |
| Y26 | 冷启动仓库没有 `CLAUDE.md` 时，`render` 不建它：`AGENTS.md` 的路由块在 Claude Code 里不会被加载，`doctor` 也不提 | `render.py:151-162`、`doctor.py:292-295` | yudao-cloud 根目录没有 `CLAUDE.md`，跑完后只有 `AGENTS.md`；体检「CLAUDE.md 指针」一项因为文件不存在整个跳过。阶段 8 的入库清单里 `CLAUDE.md` 是空的 | 没有时问一句要不要建一个只含 `@AGENTS.md` 指针的 `CLAUDE.md`（`render --write --claude-md`）；`doctor` 把这一项报成提醒而不是跳过 |
| Y27 | brief 的「上游调用点」按入口名全文匹配。21 个业务模块同命名的仓库里，命中的几乎全是别的模块的同名方法；每行再带最多 12 个调用方的全路径 | `brief.py:17-58` | `system-user` 的 brief 146.7KB，这一节占 133.6KB：`### createUser` 下列的是 bpm 的 `getCreateUser`、member 的 `MemberUserServiceImpl.createUser`；真正的上游（前端 `src/api/system/user.js` 里打 `/system/user/create` 的函数、`views/system/user/index.vue`）不在里面。`hrm-employee` 的 brief 160.8KB、654 行 | 名字匹配先限定在本模块与依赖本模块契约的模块里；HTTP 入口的上游改成按路由字符串找前端的调用（`url: '/system/user/create'`）；每行的调用方最多列 3 个，其余写个数 |
| Y28 | 按包段切域会把「放在别的域的包下」的类并错：芋道把岗位的控制器与契约放在 `dept` 包下，`PostController`、`PostApi` 被并进了 `system-dept`。功能表要等到写卡的人翻代码才发现 | 分派规则（`references/cards.md:42`「后端取 `controller/admin/`、`job/`、`api/` 之后那一段」） | 登记表里没有 `system-post`；卡 1 初稿在「相邻卡」里点了它，盖戳后改掉，要重新盖戳 | 聚合提案的功能表给用户看时，按「每个功能里装了哪些控制器类」列出来（而不是只给入口数），一眼能看出并错的 |
| Y29 | 聚合分派没有量来兜底，大模块里切出来的功能仍然很大；功能的标题取第一个控制器的 `@Tag`，和内容对不上 | `cards.md:39-46`（只有「大模块拆子域、小模块一模块一功能」的定性说法） | `hrm-employee`：67 条入口、12 个控制器，标题「员工档案详情」，一张卡 273 行；最大的 `hrm-salary` 84 条入口。45 个功能取不到标题只能用 id | 分派规则加一条数量上限（一个功能超过 N 条入口或 M 个控制器就继续按下一级包段拆）；标题取功能里入口最多的那个控制器的 `@Tag` |
| Y30 | `stale` 的「上次更新之后改过 N 个源文件」把未跟踪的文件全算进去。工作区里有一大片没提交的目录时，这一行是 3,000 多个文件的清单，写页的人没法「对着现状核」 | `stale.py:145-156` | 00:21 的 `stale`：「上次更新之后改过 3309 个源文件…yudao-ui/yudao-ui-admin-uniapp/README.md、…、.github/workflows/openwiki-update.yml、yudao-ui/yudao-ui-admin-vue2/.dockerignore…」。叙事页是对着这个工作区写的，那 3,300 个前端文件并没有「在上次更新之后改过」；它还把 OpenWiki 自己刚写的定时工作流算了进去 | 另外数一下「不在上次更新的那个提交里的未跟踪文件」：数量大时只报一句「工作区有 N 个未跟踪文件（未提交），叙事页是按工作区写的」，前 10 个只列已跟踪文件的改动 |
| Y32 | wiki 产物没提交时，`openwiki_begin`（update）不会返回 noop：它把 `kw` 自己的生成物（`knowledge/entries/**` 一千多页、`knowledge/cards/**`、`knowledge/cards.json`）都算成「上次更新之后改过的路径」，进 planning、把所有页挂进更新窗口。`kw stale` 明明报「没有过期页」 | `render.py:186-187`（`.openwikiignore` 只写 `ignore_globs`）；`references/refresh.md` 第 7 步 | 刚做完 init、什么都没改的克隆里 `openwiki_begin`：`changedPathCount: 4662`、`phase: planning`、`pageUpdateWindows` 5 页全在。清单前几十条就是 `knowledge/entries/backend/…`。返回体把这些路径带八进制转义全量列了一遍，光这一个回包就几万 token | `render` 写 `.openwikiignore` 时默认带上 `knowledge/entries/**`、`knowledge/template/**` 与 `knowledge/cards/` 下的生成物（`缺卡清单.md`、`evidence.json`）；阶段 8 之后加一句「叙事层 update 要在提交之后跑才会 noop」 |
| Y33 | 「关联页 · 同模块」让一个模块里新增一页就改写全部页：每页末尾的「… 同模块另有 N 页」跟着变 | `pages.py:289-299` | 克隆里多加一个前端页面，`pages --write` 报「新写/改写 341」，其中 339 页是前端模块里与这次改动无关的页，diff 只有一行「同模块另有 326 页 → 327 页」 | 同模块清单不带会变的计数：固定列前 N 个按页名排序的，或把同模块清单挪到一张模块索引页里 |

### P3 · 小 / 外观

| # | 现象 | 位置 | 证据 | 修法 |
|---|---|---|---|---|
| Y1 | 没配置的仓库里，`doctor` 两条提醒开的药方 `kw.py render --write` 跑不通，退出码 3 | `doctor.py:261`、`doctor.py:269` | 日志 003、004：stderr「缺 knowledge/wiki.json：先运行 kw.py stack --repo <仓库> --write 生成配置」 | 缺配置时这两项报「未开始」而不是开药方 |
| Y4 | tiers 提议不精简：嵌在前端模块下的子模块各列两遍 | `stacks.py:364-370` | `005-s1-stack.out`：`match` 8 条，`…/src/components/parser` 等 3 个子模块被 `yudao-ui/yudao-ui-admin-vue2/**` 盖住 | 去掉被别的 match 盖住的条目 |
| Y15 | 启动类的入口页按源文件路径命名（又长、又和按类名命名的控制器页不一致），页标题也是路径 | `entries.py:398-407`（入口节点自己就是类时 `enclosing_class` 取不到，组键退回文件路径） | 25 张启动类页里 23 张路径超过 100 个字符：`…/src.main.java.cn.iocoder.yudao.module.mes.MesServerApplication.md` | 入口节点是类时组键就用这个类 |
| Y16 | `@Scheduled` 的触发词只有注解名，不带 cron / fixedRate | `entries.py:503-508` | `RedisStreamMessageCleanupJob` 页：触发词 `` `@Scheduled` ``，实际是 `@Scheduled(fixedDelay = …)` | 注解带参数时把参数附在触发词后面 |
| Y17 | 边界点按名字识别，把业务词 `contract`（CRM 合同）当成 IPC 契约 | `pages.py:23`（路径正则 `/(ipc|grpc|proto|contracts?)/`） | 前端路由表页的边界点里 28 条「IPC/契约」全是 `views/crm/contract/`、`api/hrm/employee/contract/` | 路径正则去掉 `contracts?`，或只在后端语言上生效 |
| Y18 | manual 页「处理方法」一列是一对空的反引号；「关联页」的链接文字是整条路径 | `pages.py:162` | `CrmContractStatusListener` 页：入口清单那一行是「触发词 = 文件名、处理方法 = 空反引号」；关联页 13 行，每行都是整条源文件路径 | 空的处理方法写「—」；链接文字用文件名 |
| Y22 | 「同类其它 N 个文件」的清单把模板撑得很长，绝大多数行是文件名 | `template.py:65-68` | `view-part.vue.tmpl` 1,240 行、`component.vue.tmpl` 725 行、mes 的 `vo.java.tmpl` 417 行；311 份模板平均 66 行，最长的几份里模板本身只占 30 来行 | 清单截到前 30 个，其余写「等共 N 个，完整清单见 README」 |
| Y25 | `openwiki/INSTRUCTIONS.md` 三处噪声：模块一行列 75 个路径（含 `sql/dm/flowable-patch-tests`）；与本仓库无关的默认忽略项逐条写进去；候选主题里露出伪栈名 `manual` | `render.py:177-184`、`render.py:108-111` | 日志 036：模块那一行约 2,000 个字符；「不写这些路径」里有 `**/*.pb.go`、`**/*_pb2.py`；候选主题有「manual · yudao-module-bpm/…：21 个入口」「java-spring · （仓库根）：7 个入口」 | 模块按一级模块聚合并说「共 N 个」；只写 `stack` 自己加的忽略项；`manual` 显示成「手工登记的入口」 |
| Y31 | OpenWiki init 的两处落盘，技能文档没提：往 `AGENTS.md` 文末追加一个英文的 `OPENWIKI` 块（与 kw 的路由块并列，两边对「什么时候查 wiki」的说法还不一样：kw 说改代码前按路由表查，OpenWiki 说不要在任务开始时搜索）；在 `.github/workflows/` 下写定时工作流（非 GitHub 托管要删，这条上一轮已写进 refresh.md） | `references/bootstrap.md` 阶段 6–7 | 00:14–00:21：`AGENTS.md` 末尾多了 10 行英文；`.github/workflows/openwiki-update.yml` 88 行 | 阶段 7 之后加一步：给用户看 `AGENTS.md` 的 diff，说明 OpenWiki 那一块是它自己写的、语言由 OpenWiki 定；`doctor` 加一条「两个块对 OpenWiki 的用法说法不一致」的提醒或直接合并 |
| Y35 | `--refresh` 的文档没有「入口没了怎么办」：入口被删之后登记表里留着旧名字，`cards --write` 以退出码 3 停下，文档第 4 步只写了「没归功能」的情形 | `references/refresh.md` 第 4 步、`references/cards.md` 排障 | 克隆里删掉 `getSimpleUserListByNickname` 之后：「登记表写错——认不出的入口：system-user → getSimpleUserListByNickname」 | 文档补一句：报「认不出的入口」就是入口没了，从登记表里删掉这个名字再 `--write` |
| Y36 | `doctor` 的「知识卡片」一行看不出「登记表写错」（认不出、同名有歧义）这一类，而它正是让 `cards --write` 退出码 3 的那一类 | `doctor.py:220-237`、`cards.py:223-240`（`cards_summary` 不返回 `wrong`） | 克隆里 `doctor` 写的是「330 张：过期 1、3 条入口没归功能」，同一个时刻 `cards` 还报着两条「登记表写错」 | `cards_summary` 把 `wrong` 的数量带出来，`doctor` 写成「登记表写错 N 条——kw.py cards 看是哪几条」 |
| Y37 | 「地图」的文档缺一步、也没说规模下的用法：`extract --code-only` 不生成社区报告，要再跑 `cluster-only`；`query` 的默认预算在这个规模下只够看几个节点，重名时退出码 3 | `references/refresh.md`「`--map`」一节 | yudao-cloud 上 `graphify extract` 的末行提示「next: run `graphify cluster-only`」；`graphify query AdminUserApi --budget 400` 只列出 595 个里的 7 个；`query TokenAuthenticationFilter` 退出码 3 | 文档补 `cluster-only`（说明要调模型，或 `--no-label`），`query` 的例子带上 `--budget` 与 `路径::符号` 的写法 |

## 4. 可优化点

| # | 优化 | 为什么 |
|---|---|---|
| O15 | 功能登记内置一份按规则分派的提案（模块 × 包段或路由前缀，带数量上限），一次性脚本只在规则不够时才写 | 两轮跑查里这一步都是最费事、最容易出错的：这次脚本改了 5 回才对，功能边界还有并错的（Y28、Y29） |
| O16 | 给确认点看的材料按规模分级：控制台前 N 条加合计，完整清单落文件 | 同一个毛病在四个地方出现：`stack` 的没归角色（Y5）、`cards` 的状态表与缺卡清单（Y19）、brief 的上游调用点（Y27）、`stale` 的改动清单（Y30） |
| O17 | 确定性生成物默认不进 OpenWiki 的视野 | `.openwikiignore` 只写了 `ignore_globs`，自己的 1,100 多页生成物被 OpenWiki 当成改过的源文件（Y32） |
| O18 | 前端角色补一套共识事实 | `api`、`page` 两份最大的模板几乎是空的，真正的约定一条没进去（Y21） |
| O19 | 入口说明多几个来源：Swagger 注解、注解参数、前端路由标题 | 这个仓库 98.7% 的入口在索引页与 brief 里没有说明（Y7、Y16） |
| O20 | 改一个模块时只重算那一个模块 | 这次每条命令都是全量（`pages` 15 秒、`template` 10 秒）；加 `--module` 过滤后日常保鲜会快很多，也能避开 Y33 那种整模块改写 |

## 5. 没覆盖到的

- `codegraph init` 从零建索引：真仓库已有索引，克隆里是拷库。索引重建之后入口是否字节一致，没有验。
- 过期卡的完整重写：演练里只把失效的那条证据改对，没有重新探索一遍。
- 派子 agent 写卡的上限（一批六张）与「一次点几个功能同写」：这次是两张并行、各走各的。
- `stack --force`、`--entry`、`--template` 两个点名模式、`resolve` 的多义词分支。
- 对话入口：这次是直接跑 `kw.py`，`--refresh`、`--doctor`、`--map` 三个模式在对话里怎么触发、怎么转述给用户，没有验。
- 模板补注的「用户审过」环节：按推荐自动过了；符号级补注只试了一条。
- 角色重叠只点名了单个文件；点名一整个目录、与现有角色大面积重叠的情形没有试。
- 地图的社区对照（见 Y37）、`graphify path` 与 `graphify explain`。
- OpenWiki：update 里删页、挪页、`deferUnplannedClaimIssues`；证据指向的文件被删掉的分支；页数多的叙事层。
- 写卡时被引擎拦下的几种情形都没有出现（子 agent 一次写对了）：「证据范围过大」「位置不对」「孤儿卡」。
- 新旧两版引擎混用：另一个会话正在改引擎，我用快照避开了；混用会不会出问题没有验。

## 6. 优化方案

37 个问题归成 19 个方案（F1–F19），按「先修会改变结果的，再修规模下看不清的」排成五批。规模：S 半天内带回归，M 一天上下，L 两三天。每个方案都要求先红后绿，并在 yudao 的一次性克隆上空跑一遍。

### 第一批 · 先修：会改变结果，或给出假安稳

| 方案 | 闭合 | 改动点 | 修法 | 验收 | 规模 |
|---|---|---|---|---|---|
| F1 | Y9 | `codegraph.py`（`_load`、`Graph`）、`pages.py`、`brief.py` | 装图时把 `edges.metadata`（`confidence`、`resolvedBy`）与 `provenance` 一起读进来。`Graph.calls` 只收置信度 ≥ 0.9 且不是 `heuristic` 的边，其余进 `calls_weak`。索引页的调用链只用强边，弱边另列一小节「按名字推断，待核」；`heuristic` 边（接口到实现）保留并注明 | 夹具造 0.9、0.65、`heuristic` 三种边，断言只有 0.9 的进调用链。yudao 克隆：`UserController.md` 的一级被调方里没有 `BrokerageUserConvert`，「深层可达」里没有 bpm、erp、im、iot、mall 的文件 | M |
| F2 | Y34 | `evidence.py`（`apply_drift`） | 链接型引用连方括号里的文字一起换：匹配扩到 `[名字:L起-L止](路径#L起-L止)` 整体 | 夹具：证据上方插行后 `--write`，断言文字里的行号等于锚点里的。yudao 克隆重走演练，卡 3 那 5 处文字是新行号 | S |
| F3 | Y24 | `render.py:176-177` | 「坑清单」那一行按「这份计划之后 `AGENTS.md` 在不在」算 | 夹具：冷启动仓首跑 `render --write` 后紧接空跑，断言零变化 | S |
| F4 | Y6 | `roles.py:100-126` | 向上扫描先看括号深度：还在注解参数里时，注释行不算结束 | 夹具：带注释行的多行注解能认出注解。yudao：`yudao-server` 多出 `app_main.java.tmpl` | S |

### 第二批 · 规模下确认点看得清

| 方案 | 闭合 | 改动点 | 修法 | 验收 | 规模 |
|---|---|---|---|---|---|
| F5 | Y5、Y19 | `stacks.py`、`cards.py` | 长清单统一成「前 N 条 + 另 M 个，完整清单看某文件」；`cards` 的状态表只列有事的行（过期、待盖戳、开头不对），缺卡点名交给缺卡清单；缺卡清单的入口列截到前 5 个 | 夹具造 300 个功能，`cards` 输出不超过 40 行。yudao：`stack`、`cards` 的输出都在 60 行以内 | M |
| F6 | Y27 | `brief.py`（`upstream`） | 名字匹配限定在本模块与依赖本模块契约的模块里；HTTP 入口的上游改成按路由字符串找前端调用；每行的调用方最多列 3 个 | 夹具：两个模块有同名方法时只列本模块的。yudao：`system-user` 的 brief 里出现 `src/api/system/user.js`，体积降到 20KB 以内 | M |
| F7 | Y32、Y30 | `render.py:186-187`、`stale.py:145-156`、`references/refresh.md` | `.openwikiignore` 默认带上 `knowledge/entries/**`、`knowledge/template/**` 与 `knowledge/cards/` 下的生成物；`stale` 把未跟踪文件单独数，量大时只报一句；文档说明叙事层 update 要在提交之后跑才会 noop | 夹具：`render --write` 后断言 `.openwikiignore` 含这三条；3,000 个未跟踪文件只回一句。yudao 克隆提交后 `openwiki_begin` 返回 noop | M |
| F8 | Y33 | `pages.py:289-299` | 「同模块」清单去掉会变的计数：固定列前 N 个按页名排序的，或挪到一张模块索引页 | 夹具：新增一页后 `pages --write` 只改写受影响的页 | S |

### 第三批 · 识别与内容质量

| 方案 | 闭合 | 改动点 | 修法 | 验收 | 规模 |
|---|---|---|---|---|---|
| F9 | Y7、Y16 | `scan.py`（`node_doc`）、`entries.py:503-508` | Java 的说明加注解来源：方法上 `@Operation(summary)`、`@ApiOperation(value)`，类上 `@Tag(name)`；`@Scheduled` 的触发词带上参数 | 夹具控制器用 `@Operation(summary)`，断言 `has_doc` 与文本。yudao：无说明的入口从 4,163 降到几百以内 | S |
| F10 | Y8 | `stacks/java-spring.json` | 在 `mapper` 前面加一个 `convert` 角色（`suffix: .*Convert$`） | 夹具：`@Mapper interface UserConvert` 归 `convert`。yudao：`convert` 模板从 4 个模块变到 20 个以上 | S |
| F11 | Y20 | `roles.py`（`pick_representative`） | 选代表时按「写法键盖住多少同类」打分，平手再比函数数与注释 | 夹具：32 个接口加 1 个有注释的类，代表选接口。yudao：system 的 `mapper` 模板登记的是 `@Mapper interface` | M |
| F12 | Y10、Y11 | `stacks/java-spring.json`、`entries.py`、配置读取 | `event_listener` 加一条按继承与实现认的来源；父类带注解的方法，子类的覆写也算入口；`wiki.json` 加 `suspect_ignore`，报过并认下的不再列 | 夹具各一条。yudao：疑似漏识别从 13 降到 0 | M |
| F13 | Y12 | `entries.py:393-423`、兜底触发词 | 带 `@FeignClient` 的接口不按服务端路由登记，入口挂到实现类的同名方法上；路径里的 `PREFIX` 常量解出来 | 夹具：契约与实现各一个，断言只有一页、挂在实现类名下、触发词是 `/rpc-api/…` | M |
| F14 | Y21 | `roles.py`（`role_facts`） | 给 JS、TS、Vue 补共识事实：导入来源、调了哪个封装（`request(`、`emit(`）、Vue 页面的结构与注册的子组件 | 夹具：`api` 角色的文件头出现「导入 `@/utils/request` N/N」 | M |
| F15 | Y2、Y3、Y26 | `stacks.py`、`render.py:151-162`、`doctor.py:292-295` | 子模块声明了内部依赖但没认出栈时，继承上层的栈；自己的 `knowledge/` 不算已有知识源；`render --write --claude-md` 可选创建只含指针的 `CLAUDE.md`，`doctor` 把「没有 CLAUDE.md」报成提醒 | 各一条夹具断言 | S |

### 第四批 · 功能登记与模板

| 方案 | 闭合 | 改动点 | 修法 | 验收 | 规模 |
|---|---|---|---|---|---|
| F16 | Y29、Y28、Y25 | `cards.py`（`cards --propose --by package\|route`）、`references/cards.md` | 内置按规则分派的草稿：模块 × 包段（或路由前缀），带数量上限（一个功能超过 N 条入口或 M 个控制器就继续往下拆）；标题取入口最多的控制器的 `@Tag`；同时打印「每个功能装了哪些控制器类」给人确认 | 夹具：三个模块各若干控制器，断言草稿零问题。yudao：草稿与这次的分派结果对拍，功能数在 330 上下 | L |
| F17 | Y23 | `roles.py:205-211`、`roles.py:306-316` | `wiki.json` 的角色加 `kind: layer`：当普通角色按顺序认，不进重叠报告 | 夹具：分层角色与默认角色路径重叠时不报重叠 | S |
| F18 | Y14 | `entries.py:564-578` | `extra_entries` 的 glob 支持 `symbol`；汇总表按 kind 合并，栈写在括号里 | 夹具各一条 | S |
| F19 | Y22 | `template.py:65-68` | 同类文件清单截到前 30 个 | 夹具：100 个同类时模板不超过 80 行 | S |

### 第五批 · 文案、文档与小项

Y1、Y4、Y13（路由表页拆分，M）、Y15–Y18、Y31、Y35–Y37。都是改一句话或一段文档，不必带回归，改完在 yudao 克隆上空跑看一眼输出。

### 对照与顺序

| 问题 | 方案 | 问题 | 方案 | 问题 | 方案 |
|---|---|---|---|---|---|
| Y1 | 第五批 | Y14 | F18 | Y27 | F6 |
| Y2 | F15 | Y15 | 第五批 | Y28 | F16 |
| Y3 | F15 | Y16 | F9 | Y29 | F16 |
| Y4 | 第五批 | Y17 | 第五批 | Y30 | F7 |
| Y5 | F5 | Y18 | 第五批 | Y31 | 第五批 |
| Y6 | F4 | Y19 | F5 | Y32 | F7 |
| Y7 | F9 | Y20 | F11 | Y33 | F8 |
| Y8 | F10 | Y21 | F14 | Y34 | F2 |
| Y9 | F1 | Y22 | F19 | Y35 | 第五批 |
| Y10 | F12 | Y23 | F17 | Y36 | 第五批（顺手并进 F5：`doctor` 那一行也只报有事的） |
| Y11 | F12 | Y24 | F3 | Y37 | 第五批 |
| Y12 | F13 | Y25 | 第五批 | Y13 | 第五批 |
| | | Y26 | F15 | | |

建议顺序：F2 → F3 → F4（三个小的，半天）→ F1（最值钱的一个）→ F7 → F5 → F6 → F8 → 第三批 → F16 → 其余。

### 实施时要知道的三件事

1. **另一个会话正在同一批文件上施工**（`entries.py`、`routes.py`、`scan.py`、`skeleton.py`、`stale.py`、`util.py`）。F1（`codegraph.py`）、F7（`stale.py`）、F13、F18（`entries.py`）与它有交集，开工前先看那边的进度，别同时改同一个文件。
2. **会改变生成物的方案要升 `KW_VERSION`**：F1、F7、F8、F10、F12、F13。升了之后 yudao-cloud 与 step-by-step 都要重跑一遍 `--refresh`。
3. **验收别拿真仓库做**。`~/.cache/kw-yudao-20261130/wt` 这个克隆带着索引和全套 wiki 产物，可以直接当回修的靶场。
