# knowledge-wiki 在 step-by-step 的跑查记录（2026-11-29）

> 2026-11-29 21:36–23:04，新版引擎（tiers / roles / cards.json 登记表）在这个仓库的第一次冷启动。全程零提交，产物留在 step-by-step 的工作区。
>
> **2026-11-30 更新**：下面 6 个 P1 已全部修复并补了回归，经过与实测见第 6 节。

## 0. 一页结论

- **能跑通**：阶段 0–9 全部走完。确定性部分（阶段 1–6）合计约 6 秒、零 token；真仓库与一次性克隆的产物逐字节一致；`doctor` 终态 0 项失败、1 项提醒（缺卡 27 张）。
- **6 个会改变结果或给出假安稳的 bug**：
  1. `repo_files` 带着结尾换行去调 `git ls-files`，必然失败后静默退回 `os.walk`——所有 git 仓库的“代码全集”都混进了被忽略的文件（本仓库多 33 个，含 3 个 `.env`）。
  2. `.openwikiignore` 是“建过一次就不再覆盖”，`doctor` 不查漂移——bootstrap.md 要求加的 `.codegraph/**` 在已有该文件的仓库里落不了地。这次是手工删掉旧文件才让新忽略项生效的。
  3. `kw stale` 只认 `repo-file-v1` 证据；这次登记的 403 条证据里 332 条（82%）是 `repo-lines-v1`，被忽略。克隆里实测：往被引用的行段内插一行，`stale` 仍报“没有过期页”。
  4. `template` 说“没归角色的目录，文件多的在前”，实际先按模块名排再截断，确认点 ④ 看不到 Java 服务的分层目录（281 个文件）。
  5. 叙事层一页都没有时，`doctor` / `stale` 报 ok。
  6. `render --makefile` 把本机绝对路径写进 Makefile。
- 引擎自检 `selftest` 278 项全绿，上面 6 条一条都没拦住。

## 1. 靶场状态与跑查方式

| 项 | 情况 |
|---|---|
| 分支 / HEAD | `main` @ `4a9c373 knowledge test`，工作区干净 |
| 上一次落地 | `33e2e30`（旧版引擎：无 tiers / roles，模板层是 `template/infra/`，卡片是“一页一卡”128 张） |
| 这次起点 | `4a9c373` 把 `openwiki/`、`knowledge/` 整个删了，但接线还在：`AGENTS.md` 路由块与 OpenWiki 块、`CLAUDE.md` 的 `@AGENTS.md`、`.openwikiignore`（旧内容 15 行）、`Makefile` 的 `wiki-*` 目标 |
| 已有索引 | `.codegraph/codegraph.db` 472 MB（2,980 文件 / 113,305 节点） |
| 已有知识源 | `.qoder/repowiki/`（261 个入库文件）、`.repowise/`（本地） |
| 工具 | Python 3.12.11、Node 25.8.1、codegraph 1.6.2、graphify 0.9.103、openwiki（Ink 界面，非 TTY 下 `--help` 即崩） |

跑查方式：

- 每条 `kw.py` 命令经 `/tmp/kw-dogfood-20261129/kwlog` 包装：记开始时间、耗时、退出码，原样输出落文件（真仓库 40 份、克隆 40 份）。
- 技能规定八个确认点必须停。阶段 1–6 是零 token 的确定性步骤，所以先在一次性共享克隆（`git clone --shared` 到 `/tmp/kw-dogfood-20261129/wt`，拷索引库）里彩排，带着真实数字回到确认点；用户回「都按推荐」后在真仓库正式跑，并与克隆对拍。
- 叙事层以 `4a9c373^` 的 16 页与 243 条 Claims 为底稿（那是验收过的版本），逐页核对后走完整的 init 生命周期重新登记。

## 2. 过程记录

### 耗时

| 步骤 | 耗时 | 备注 |
|---|---|---|
| `doctor --preflight` | 0.09 s | |
| `doctor` | 冷 4.61 s / 热 0.82 s | 冷是 472 MB 索引库的冷读；热的构成 = `open_graph` 0.46 s（全量装载 10 万节点）+ `repo_files` 0.24 s（`os.walk` 2.4 万文件；走 git 应为 0.004 s） |
| `stack --write` | 0.69 s | 8 栈、39 模块 |
| `entries --write` | 2.24 s | 635 条入口 / 129 页 |
| `pages --write` | 0.83 s | 129 页，1.7 MB |
| `cards`（空跑 / `--write`） | 0.65–0.87 s | 28 个功能 |
| `template --write` | 1.52 s | 115 份模板，1.2 MB |
| `render --write` | 0.13 s | 新增 3 个文件 |
| 登记表分派脚本 | <1 s | 28 个功能、16 条 skip、0 处问题 |
| 写一张卡（`vip-growth`） | 约 15 分钟，25 次工具调用 | 238 行、90 多个证据链接、4 张图 |
| 叙事层（init，16 页 / 243 条 Claims） | 18 分钟，36 次 MCP 调用 | 以旧页为底稿 |
| `selftest` | 5.5 s | 278 通过 |
| 全程墙钟 | 87 分钟 | 含等确认的 6 分钟；其余是我读代码核实的时间 |

### 阶段 0 · 预检与体检

`doctor --preflight` 六项 ok。完整体检指对了坏的两层（配置、入口索引），但路由块指向的目录全不存在仍是 `[ ok ]`（见 B8）。缺配置时 `entries / pages / cards / template / render` 一律退出码 3、一句话指路，一致。

### 阶段 1 · `stack`（确认点 ①）

- 栈 8 个（比上一轮多了 ts-react），模块 39 个，未识别 12 个：都是库、配置或生成物，不补栈。
- `packages/rest-contract` 是 openapi-generator 产物（`.openapi-generator/FILES` 列了 229 个），引擎的生成物识别没认出来（B12）。
- 克隆对拍量出 B1：真仓库 2,634 个文件、克隆（纯 git 视野）2,601 个，差的 33 个全是被 git 忽略的文件；`packages/contracts/dist/generated/**` 是未入库的构建产物，却被报成“入库生成物目录”。
- 按裁决写入 `wiki.json`：`tiers` = frontend（`apps`）/ backend（其余）；`ignore_globs` 34 条（四组新忽略 + 副本迁移树 + 本地索引目录）；`roles` 6 个 java-spring 分层角色（纯 glob）。

### 阶段 2 · `entries`（确认点 ②）

635 条入口、129 张索引页（后端 96 页 / 前端 33 页）。“疑似漏识别” 3 处核实后都是按文件名的误报。前端没有路由库，22 条全是 `page_file` 是对的，但里面混着不是页面的组件（B15、B16）。迁移入口从彩排时的 124 条降到 67 条（忽略了 `infra/sql/prod/**/migrations/**` 这棵副本树）。

### 阶段 3 · `pages`

抽看 Java Controller、BFF 路由、Tauri command、前端页面、Go、Python、gRPC、启动类、迁移、proto 页，结构一致、可用。“处理方法”列被签名挤掉函数名（B6），Fastify 前缀没拼进触发词（B7）。

### 阶段 4 · 功能登记（确认点 ③）

- 默认提议只覆盖第一档（33 个功能全在 frontend），后端 530 条入口只字未提（B11）。
- 按提案写了一次性分派脚本（`/tmp/kw-dogfood-20261129/make_registry.py`，照 cards.md 第 4 步用 `entry_index` / `ref_of` / `check_registry`）：28 个功能、16 条 skip、0 处问题。脚本自己出过四回错（漏了三个路由容器、漏了一个视图、模块名比对写错），前三回由 `KeyError` 当场暴露，第四回由 `uncovered` 报出 139 条。
- 迁移按文件名归功能猜错了两处（`V5__vip_messaging.sql`、`V6__vip_first_order.sql` 不是增长功能的），是写卡读迁移时才发现的（B32）。

### 阶段 5 · `template`（确认点 ④⑤）

- 角色方案 B：115 份模板，覆盖 662 / 803 个代码文件（默认角色是 81 份、366 个）。
- 与现有角色重叠的文件只报不抢（`application/*Service.java` 仍归 `service`），重叠报告每行几十个文件路径，可读性差（B37）。
- 补注（确认点 ⑤）这次没做：81→115 份模板的说明全是 `TODO(文档)`。

### 阶段 6 · `render`（确认点 ⑥）

- 新增 `openwiki/INSTRUCTIONS.md`、`knowledge/README.md`、`.openwikiignore`；`AGENTS.md` 路由块与上一轮字节相同。
- `.openwikiignore` 是先 `rm` 掉旧文件再由 `render` 重建的（B2 的绕行）。新旧差异：`**/build/**` 一条变成按模块的 13 条，新增 22 条。
- `INSTRUCTIONS.md` 的“模块”清单列了已被忽略的 `tools/poc-inert`、`tools/scaffolds/*`（B10）。
- 没带 `--makefile`：带上会触发 B5。
- 对拍：把真仓库的 `wiki.json`、`cards.json` 拷进克隆重跑，259 个文件里只有 `knowledge/README.md`（多两篇走查的索引）与克隆那份没更新的 `INSTRUCTIONS.md`（B2 又复现一次）不同。

### 写卡 · `vip-growth`

| 步 | 结果 |
|---|---|
| `resolve` | 对上一个功能，卡：缺卡 |
| `cards --brief` | 222 行 / 43 KB；八成篇幅是“上游调用点”，大半是测试调用（B25） |
| 探索 | codegraph 2 次、读代码约 10 次；读迁移时发现登记表两处错归 |
| 写卡 | 238 行，九节齐全，4 张 Mermaid 图 |
| 自查 | 两处引用超过 80 行、设计文档行号数偏了 3 行，提交前自己改掉 |
| `kw cards` | 「待盖戳」，说明列空白，退出码 1（正常） |
| 验图 | 4 张都能解析。本机没有 `mmdc`，走了 playwright + 本地 HTTP + CDN 导入（B33） |
| 第一次盖戳 | 被拦：我给同目录走查文档写的相对路径少了一级，引擎报「过期：指向的行段已不存在」。校验门起作用了 |
| 第二次盖戳 | 成功，`evidence.json` 记指纹，问题清单留「待补」 |
| 记发现 | 4 行：1 条已登记的延期（端点无调用方，S7 走查 #43 / S7-T08）、3 条文档过期 |
| `doctor` | 「1 张都新鲜；缺卡 27 张」 |

### 阶段 7 · 叙事层（OpenWiki init）

- `openwiki_begin` 把 `kw render` 写的 `INSTRUCTIONS.md` 整份读成 `wikiGoal`，接线是通的；B10 的模块清单也原样进了 OpenWiki 的目标。
- 计划沿用上一轮验收过的 16 页分类；队列顺序由 OpenWiki 定，与提交顺序不同。
- 每页：旧页剥掉 OpenWiki 自己的生成字段（`verified` / `sources` / `generated`）后落盘，核对后提交 Claims。16 页全部一次通过，没有触发过证据校验失败。
- 动了 5 页：`auth`（DPoP jti 去重保留期变了）、`overview`（“已知问题”里写的 Python 2 语法错误已被 `a4dd2ec` 修掉）、`billing`（加卡片指引）、`quickstart` 与 `docs-and-progress`（`knowledge/` 的结构变了）。这 5 处都是对着“上一轮落地之后改过的 5 个源文件”逐个核出来的，技能里没有这一步的提示（B34）。
- Claims 243 条（旧 243 − 去重 1 − 失效 1 + 新增 2）。
- `finish` 返回 `complete`。
- OpenWiki 在 init 时往仓库写了 `.github/workflows/openwiki-update.yml`（每日定时、`contents: write`）；仓库托管在 gitee，它永远不会触发，已按技能文档的建议删除（B30）。

### 阶段 8 · 存储

未提交。入库清单：` M .openwikiignore`（+21 −1）、`?? knowledge/`（257 个文件，3.1 MB）、`?? openwiki/`（39 个文件，684 KB）。两篇人工走查已从 `4a9c373^` 恢复到 `knowledge/` 根目录。

### 阶段 9 · 演练

`doctor`：0 项失败、1 项提醒（缺卡 27 张）。`stale`：「证据 71 条，已变 0 条」——只看了 403 条里的 71 条（B29）。`cards`：退出码 0。

## 3. 问题清单

### P1 · 会改变结果，或给出假安稳

| # | 现象 | 位置 | 证据 | 修法 |
|---|---|---|---|---|
| B1 | `repo_files` 永远走 `os.walk` 兜底：`rev-parse` 的输出带着结尾换行传给 `git -C`，`ls-files` 必然失败，stderr 被吞 | `util.py:188-191` | `fatal: cannot change to '…step-by-step\n'`；4,106（git）vs 24,422（walk）；多出的 33 个里有 3 个 `.env` 和 `.claude/settings.local.json` | `top = top.strip()`（一行）；selftest 加一条“被 `.gitignore` 忽略的文件不进代码全集” |
| B2 | `.openwikiignore`、`openwiki/INSTRUCTIONS.md` 是 `create_only`，没有漂移检测 | `render.py:80-81,115,124` | 放回旧文件后 `render --write` 报“未变 4”，22 条新忽略项传不过去；克隆里 `INSTRUCTIONS.md` 配置变了也不更新 | 文件头是 kw 的生成标记就每次重生成；`doctor` 加 WARN：`.openwikiignore` ≠ `wiki.json` 的 `ignore_globs` |
| B29 | `kw stale` 只认 `repo-file-v1`，OpenWiki 现在写的 `repo-lines-v1` 被忽略 | `stale.py:31` | 403 条证据里 332 条是 `repo-lines-v1`；克隆里往 `model.py#L24-L36` 内插一行，`stale` 数字不变，`doctor` 仍报「没有过期页」 | 按版本串里的首尾行哈希比对（`repo-lines-v1:sha256:<文件哈希>:<base64>` 里带 `firstSelectedLineHash` / `lastSelectedLineHash`） |
| B3 | `template` 的“没归角色的目录”声称“文件多的在前”，实际先按模块名排，再截前 25 条 | `template.py:138`、`:278-279` | 确认点 ④ 看不到 billing(88) / content(72) / identity(66) / execution(55)… 共 281 个文件 | 全局按 `(-len(fs), 模块, 目录)` 排 |
| B4 | 叙事层一页都没有，`doctor` / `stale` 却报 ok | `stale.py:53`、`doctor.py:204-213` | `render --write` 后：`[ ok ] OpenWiki 上次状态 未知`、`[ ok ] 叙事层证据 没有过期页` | `exists` 要看有没有页面或运行元数据 |
| B5 | `render --makefile` 把本机绝对路径写进 Makefile | `render.py:22` | 会把 Makefile 现有的 `KW ?= $(HOME)/.agents/…` 改成 `/home/ping/.agents/…` | 回到 `$(HOME)/…` |

### P2 · 不报错，但让确认点看不全或看错

| # | 现象 | 位置 | 说明 |
|---|---|---|---|
| B6 | 索引页“处理方法”列被签名挤掉函数名 | `pages.py:169` | Go 页只剩 `(w http.ResponseWriter, r *http.Request) error`；brief 里是「入口｜签名」两列，索引页应照此 |
| B7 | Fastify 路由前缀没拼进触发词 | `entries.py` / `routes.py` | `GET /entitlements` 实际是 `/v1/vip/entitlements`（前缀在 `server.ts:49`） |
| B8 | `doctor` 看不出“接线悬空” | `doctor.py:227-251` | 路由块指向的目录都不存在，仍报 `[ ok ]` |
| B9 | 确认点 ① 的材料不全 | `stacks.py:180-299` | “没归角色的文件”只有计数；不读已有 `wiki.json`，`--force` 会冲掉手改；“待确认”不含 tiers / 已有知识源 / 本地索引目录；`.qoder/repowiki/` 不提示；脚手架与 PoC 当成真实模块 |
| B10 | `wiki.json` 的 `modules` 是 `stack --write` 那一刻的快照 | `stacks.py:288`、`render.py:118` | `INSTRUCTIONS.md` 的“模块”列出已忽略和没代码的模块，并被 `openwiki_begin` 原样读入 `wikiGoal` |
| B11 | 默认功能提议只覆盖第一档，且不明说 | `cards.py:158-159` | 后端 530 条入口只字未提 |
| B12 | 生成物目录识别漏掉 openapi-generator | `stacks.py:38-52` | 229 个生成文件在 `src/models/`、`src/apis/`，精确清单在 `.openapi-generator/FILES` |
| B13 | `cards --write` 首次落盘与第二次写入不一致 | `cards.py` | `window` 16 → 17（同名入口 `begin_orb_drag` 两条） |
| B14 | `doctor` 把“还没有登记表”说成“未启用”，药方绕过确认点 ③ | `doctor.py:184` | |
| B15 | 没有针对单仓库的入口扫描覆盖项 | `wiki.json` 只读 9 个键 | `page_file_skip_glob` 只能改全局登记表；没法按仓库关掉某类入口 |
| B16 | 多窗口 Tauri 的“窗口 → 根组件”认不出 | `stacks/ts-react.json` | 四个窗口入口和 `nav.ts` 的视图切换都没有对应入口种类 |
| B17 | 跨档功能的卡片落在哪一档，取决于登记表里哪条入口排在前面 | `cards.py:101` | 调整 `entries` 顺序就会让卡片“放错位置” |
| B18 | 加了任意一个纯 glob 角色后，所有模块都开始报“没参与” | `roles.py:264-266` | |
| B30 | OpenWiki init 在非 GitHub 托管的仓库里也写定时工作流，`doctor` 不提示 | 技能流程 | `.github/workflows/openwiki-update.yml`，`contents: write`，每日 cron；技能文档只在“已有一半的仓库”里提了一句建议删 |
| B31 | 叙事层从零重建没有省力路径的指引 | 技能流程 | 16 页从零研究加写作是数小时级；以 git 历史里的旧页为底稿 18 分钟完成，但技能没提这条路 |
| B32 | 写卡的起点材料有两处不足 | `brief.py`、登记表 | brief 不给“卡片目录到仓库根”的相对前缀（我把走查文档的路径写少了一级）；迁移按文件名归功能会猜错（V5、V6），brief 里带着错归的入口 |
| B33 | 验图没有引擎支持，流程重且留痕 | 技能流程 | 要 `mmdc`，或 playwright + 本地 HTTP + 从 CDN 导入；playwright 会在会话 cwd 的仓库里落一个未忽略的 `.playwright-mcp/`（这次落在 ping-skills，已清） |
| B34 | 没有“上一轮叙事层落地之后源码改了什么”的提示 | 技能流程 | 两处语义过期（`overview` 的已知问题已被修掉、DPoP jti 口径变了）是对着 5 个改动文件手工核出来的 |

### P3 · 小 / 外观

| # | 现象 | 位置 |
|---|---|---|
| B19 | `doctor` 名称列按字符数补位：CJK 行错位，长名顶破列宽 | `doctor.py:264` |
| B20 | 入口名列表截在半个词上，没有省略号 | `stack` / `cards` 输出 |
| B21 | `.kts` 算 Kotlin | `util.py:91` |
| B22 | `ignore_globs` 写入冗余项 | `stacks.py:186` |
| B23 | `INSTRUCTIONS.md` 的“候选主题”按（栈, 模块）排，根模块显示成 `.` | `render.py:108-113` |
| B24 | `cards` 的表格已逐行写“缺卡”，文末又把名字列一遍 | `cards.py` |
| B25 | brief 的“上游调用点”里测试和生产的调用方没分开 | `brief.py` |
| B26 | 退出码约定（0/1/2/3）没在 SKILL.md 写全 | 文档 |
| B27 | `KW_VERSION` 一直是 `0.1.0`，`doctor` 认不出旧版引擎留下的产物 | `util.py:17` |
| B28 | `selftest` 278 全绿，P1 的 6 条一条没拦住 | `selftest.py` |
| B35 | 没盖戳的卡证据链接指向不存在的文件时，状态叫「过期」 | `cards.py` |
| B36 | 「28 个功能、732 条入口」把共用的入口重复计数（去重是 635） | `cards.py` |
| B37 | 角色重叠报告每行几十个文件路径 | `template.py` |
| B38 | cards.md 说默认提议只适合入口组个位数的小仓库、不要照抄；但没有登记表时 `cards --write` 会直接把它落盘，`doctor` 开的药方也是这一条（同 B14） | `cards.md:40`、`cards.py` |

## 4. 可优化点

| # | 优化 | 为什么 |
|---|---|---|
| O1 | `stack --write` 默认把存在的本地索引目录写进 `ignore_globs` | bootstrap.md 阶段 1 第 6 步是每次冷启动都要靠 LLM 记住的坑；这次靠手工绕过 B2 才落地 |
| O2 | `wiki.json` 缺失而 `.openwikiignore` 带 kw 生成头时，把它的 glob 导回来 | 上一轮对 `tools/` 的处置随 `wiki.json` 丢了 |
| O3 | `stack` 检测已有知识源并提示处置；仓库同时有 UI 栈和服务栈时给出 tiers 提议 | 现在只写在文档里 |
| O4 | `doctor` 按需装载索引 | 热耗时里占 55% |
| O5 | 索引页、模板在 `.gitattributes` 里标 `linguist-generated` | 3.1 MB 生成物进 PR diff |
| O6 | 同内容文件去重或标注 | 两棵同内容的迁移树（这次手工忽略了一棵） |
| O7 | `/healthz`、`/metrics`、`app_main` 给默认归宿或默认 skip | 这次手写了 16 条 |
| O8 | `template --json` 或 `--full` | 确认点 ④ 靠空跑输出裁决，完整报告要 `--write` 后才进 README |
| O9 | 11 份 `app_main.java.tmpl` 合并成一份 | 骨架相同 |
| O10 | 索引页“测试”一节按公共符号连到的测试都算 | 噪音大 |
| O11 | 叙事层的省力路径：`openwiki/` 在 git 历史里存在时，提示以它为底稿重建 | 18 分钟对比数小时 |
| O12 | 阶段 7 之前打印“上一轮叙事层之后改过的源文件” | 语义过期只靠人记得去核 |
| O13 | 登记表分派时给出迁移文件的头注释 | 比按文件名猜准 |
| O14 | brief 打印相对路径前缀；`cards` 在盖戳前也查不带行号的相对链接 | 这次各错了一处 |

## 5. 没覆盖到的

- `--map`（graphify 地图）：`doctor` 仍是“未建”。
- `--refresh` 的增量路径（入口有增删、卡过期、叙事页过期时的表现）。B29 的实测是在克隆里手动插行做的，不是走 `--refresh`。
- 派子 agent 写卡的路径（这次一张卡是主会话自己写的）。
- 模板补注（确认点 ⑤）：没有起草任何 NOTES。
- 角色重叠的 `preempt` / `coexist` 裁决：这次保持“只报不抢”。
- `codegraph init`：索引已有，没重建。
- `render --makefile`：因 B5 没跑。

原始日志、克隆、分派脚本都在 `/tmp/kw-dogfood-20261129/`，重启即失。

## 6. 修复记录（2026-11-30）

用户：“按推荐顺序修，每条补回归。”六条全修，`selftest` 从 278 项到 310 项（新增回归断言 20 条），隔离克隆与共享工作区各跑一遍都是 310 项全绿；`~/.agents/skills/knowledge-wiki` 已同步。之后又追加了 `detect_host` 回归的修复（见本节末）。**未提交。**

| # | 修了什么 | 改动 | 回归（`selftest.py` 里的断言） | 实测 |
|---|---|---|---|---|
| B1 | `repo_files` 先 `strip()` 再传给 `git -C`；git 仓库真正走 `git ls-files`，目录遍历只留给非 git 目录 | `util.py` 3 行 | 1 条：临时 git 仓里已跟踪、未跟踪未忽略、被忽略三类文件，只返回前两类 | 真仓库 `stack`：文件 2636 → 2630，不再把未入库的 `dist/` 报成“入库生成物目录”；`entries` 空跑零变化 |
| B2 | `.openwikiignore` 与 `openwiki/INSTRUCTIONS.md` 的第一行抬头还在就每次重生成；用户改了抬头才归用户。`doctor` 用同一条 `plan_render` 比对，落后于配置就提醒 | `render.py`、`doctor.py` | 6 条：改了配置没重跑时提醒、重跑后不再提醒、跟着配置重生成、改了抬头的不覆盖也不催、存成 GBK 的不覆盖、认抬头不触发截断告警 | 克隆里改 `wiki.json` 不重跑 → 两项都提醒；`render --write` 后两份文件都带上新忽略项、提醒消失 |
| B29 | `stale` 认 `repo-lines-v1`：原地首尾行对得上即新鲜，对不上按首尾行加上下文哈希找原文搬到了哪；格式不认识的计入 `unsupported` 单独报 | `stale.py`、`doctor.py` | 8 条：计入比对、载荷不补位、行内改了、上方插行、只改上下文、挪位置又改内容、文件没了、格式不认识 | 真仓库 `stale`：证据 71 → 403 条、已变 0；克隆里往被引用的行段内插一行 → 立刻列出 `architecture/ai-services.md` |
| B3 | `unroled_rows` 跨模块按文件数从多到少排 | `template.py` | 3 条：函数的顺序、12 模块 × 4 目录截前 25 条留下的确实是最大的 25 个、空跑报告那一节的顺序 | 真仓库空跑报告：19、14、14、9、7、7、6、6… |
| B4 | 叙事层存在与否看有没有页面（或 Claims、上次更新的元数据），不看目录在不在 | `stale.py`、`doctor.py` | 1 条：只有 render 写出的说明文件时体检说“里还没有页面”，不说“没有过期页” | 克隆里挪走全部叙事页 → `[ -- ] OpenWiki openwiki/ 里还没有页面（只有说明文件）` |
| B5 | Makefile 里 `KW ?= $(HOME)/…`；技能不在家目录下才写绝对路径 | `render.py` | 1 条：家目录下的技能写成 `$(HOME)/…`，不含本机绝对路径 | 克隆里 `render --write --makefile`：Makefile 零改动（旧代码会把 `$(HOME)/…` 改成 `/home/ping/…`） |

文档同步：`references/bootstrap.md`（阶段 6）、`references/pipeline.md`、`references/refresh.md`（体检表加了三行）、`DEVELOPERS.md`（六条设计说明）。

### 修复过程中我自己出的错（都是验收时抓出来的）

1. **B29 在真仓库上误报 188 条。** OpenWiki 写的 base64 不补 `=`，Python 的 `b64decode` 直接抛错，被 `except` 吃掉后当成过期。我的回归夹具是用 Python 自己的 `b64encode` 造的（带补位），逆向格式时又恰好抽到一条长度是 4 的倍数的样本——自检全绿，到真仓库上 332 条行段证据里 188 条被误判。补位修复之后，回归夹具改成照 OpenWiki 的写法不补位，并强制造出长度不是 4 的倍数的载荷。
2. B1 的回归用例自己把 `.gitignore` 覆盖成了 `x = 1`：红是红了，修完还红，查了一轮才发现是用例的错。
3. 把“改文件”和“跑自检”放进同一批工具调用，自检抢在改动落盘之前跑了。
4. `kw_owned` 传 `cap=4096` 读抬头，撞上并发会话新加的截断告警，每次体检往 stderr 喊一句“超过 0MB”。改成只读第一行，并补了回归。
5. B5 的回归期望值漏拼了 `/scripts/kw.py`；隔离克隆放在 `/tmp` 下时“写成 `$(HOME)/…`”的分支根本走不到——克隆挪到了家目录下的缓存里。

教训：**用自己造的夹具验证对第三方格式的解析，等于只验证了自己的理解**。逆向出来的格式，要拿真实数据全量对拍一次再信。

### 并发：同一工作区里有另一个会话在同时改

修到一半发现 `codegraph.py`、`evidence.py`、`scan.py`、`skeleton.py`、`cards.py`、`pages.py`、`entries.py`、`template.py` 以及仓库的 `CLAUDE.md` 出现了不是我做的改动——是用户并行开的另一个会话（`/code-review max` 报 28 条并全部回修）。两边在 `util.py`、`render.py`、`doctor.py`、`stale.py`、`selftest.py` 里交错编辑，它在我的 `stale` 实现上补了一处（原地首尾行匹配不要求上下文），我也读到过它的半成品把自检弄红的那几分钟。

怎么相安无事的：共享工作区里只用带“读后未变”校验的编辑，不整文件覆写、不 `git stash`；每处编辑前重读；红绿验证放到一个“HEAD + 共享工作区当前快照”的隔离克隆里做（脚本 `/tmp/kw-dogfood-20261129/mkiso.py`），这样失败只会来自我自己刚加的东西。B1 修复时我在共享工作区里做过一次 `git stash push -- util.py` 又立刻 pop，当时对方还没开始改那个文件，没有造成影响，但这种操作在共享工作区里不该再有。

### 追加：`detect_host` 的回归（2026-11-30 上午）

用户：“把 detect_host 的回归也修了，补回归。”

- **现象**：并发会话为了不让路径里的字样干扰（`git@github.com:acme/gitee-mirror.git` 应是 github），把判断改成“主机名按 `.` 拆开后有一段等于 key”。副作用是三种写法掉成 `other`：镜像域名 `git@gitee199.com:…`（真仓库的远端就是它）、不带用户名的 scp 写法 `github.com:o/r.git`、路径里带 `@` 的 `https://github.com/owner/repo@v1.git`——后两个是读那段代码时发现的。那次改动没有配套的回归用例，只有一条“无远端时 = none”。
- **修法**：抽出纯函数 `util.host_key(地址)`。有协议的按 `//` 后面的授权段取主机名（去掉用户信息与端口），scp 写法按「用户@主机:」取；主机名拆段后，等于 key、或是 key 加一串数字（镜像域名）就算。`detect_host` 只剩一行。
- **回归**：3 条断言——真 git 远端设成 `git@gitee199.com:…` 得 gitee、设成路径带 gitee 字样的 github 地址得 github；15 种地址写法的纯函数对照（含端口、IPv6、本地路径、`file://`、空值）。修复前红 1 条（gitee199）。
- **实测**：真仓库 `stack` 恢复“托管：gitee”；`render` 空跑零改动。自检 310 → 313。

### 顺带发现的两个问题（来自并发会话的改动）

- `detect_host` 改成只看主机名之后，`git@gitee199.com:shiping5/step-by-step.git` 认不出 gitee 了：真仓库 `stack` 显示“托管：other”。已有 `wiki.json` 的 `host` 字段不受影响，新建的会写成 `other`。**已于当日上午修复，见上一小节。**
- `read_text` 的截断告警在 `cap` 小于 1MB 时显示“超过 0MB，只按前 0MB 算”（`cap // 1024 // 1024` 取整成 0）。**已于当日上午修复，见下一小节。**

### 追加：截断告警的噪声与文案（2026-11-30 上午）

用户：“把截断告警的文案也修了。”量下来问题比文案大。

- **现象**：告警对所有带 `cap` 的调用都触发，而那些调用是故意只读文件开头的（认生成物目录、认栈各读前 8KB，看卡片抬头读前 4KB）。源文件比 8KB 长是常态，于是真仓库 `stack` 空跑一次往 stderr 刷 299 行、`cards` 1 行，句句是“后面的行号与行段指纹不准”——对这些调用方根本不成立。文案上又按整除取 MB，写成“超过 0MB，只按前 0MB 算”。只改文案的话，会变成刷 299 行“超过 8KB”。
- **修法**：只在默认上限（`READ_CAP`，4MB）上提醒——那才是“要整个文件却被悄悄截断、行号和行段指纹会失准”的情形；显式给了 `cap` 的调用方知道自己只要一部分，不提醒。单位由 `_size` 写（4MB、8KB、多少字节）。
- **回归**：3 条断言——显式小上限不喊；默认上限提醒一次且写的是“超过 4MB，只按前 4MB 算”、不含“0MB”；临时仓里放一个比 8KB 长的源文件，`stack` 空跑认出栈且 stderr 为空。修复前红 2 条，小夹具把真仓库那行噪声原样复现。
- **实测**：真仓库九条空跑命令（`stack`、`entries`、`pages`、`cards`、`template`、`render`、`doctor`、`stale`、`resolve`）的 stderr 全部为 0 行。自检 313 → 316。

并发会话那两处问题到此都已修复。

## 7. P2 / P3 修复（2026-11-30，完成）

用户：「把并发会话剩下的 P2、P3 也修了。」中间关机暂停过一次（断点文件留档），当日上午收口。`selftest` 从 278 项到 **347 项全绿**，每批都走过红证（中和后红、恢复后绿）；真仓库九条空跑命令 rc=0、stderr 全空。**未提交**，安装副本已同步。

**修了（带回归）**：B6 处理方法列名字在前、B7 Fastify 注册处前缀拼进触发词、B8 接线悬空提醒、B9 stack 读已有配置（--force 保留手改键、本地索引默认忽略、tiers 提议、知识源提示、脚手架点名）、B10 INSTRUCTIONS 模块清单按忽略项过滤、B11 默认提议明说只盖第一档、B12 openapi-generator 清单、B13 提议与登记表计数口径一致、B14「还没登记功能」不劝人直接 --write、B15 wiki.json 的 scan 按仓库补页面扫描 glob、B17 功能可声明 tier、B18 没认栈的模块不报「没参与」、B19 名称列按显示宽度对齐、B20 截断带省略号、B21 .gradle.kts 不算 Kotlin、B22 默认项盖住的生成物目录不单列、B23 根模块显示（仓库根）、B24 缺卡只点名一次、B26 退出码写进 SKILL.md、B27 KW_VERSION 升 0.2.0 且 doctor 比对、B28 各 P1 均有回归、B30 非 GitHub 托管的定时工作流提醒、B32 brief 给相对前缀与文件型入口注释、B34 stale 点名上次更新之后改过什么、B35 未盖戳的卡不说「过期」、B36 入口去重计数、B37 重叠报告截断、B38 同 B14。

**不修（有理由）**：B16 窗口根组件（要加新的入口 source；实际痛点由 B15 覆盖）；B25（upstream 早已分流测试）；B33 验图引擎化（要浏览器；流程与落痕提醒写进 write-card.md）。

**收尾时发现的两个小坑（已修）**：`git diff` 看不见未跟踪新文件（changed_since 补 `ls-files --others`）；git 对中文路径的引号转义让 `knowledge/` 前缀过滤失效（`core.quotepath=false`）。

**真仓库待办**：跑一次 `/knowledge-wiki --refresh`——entries 因前缀拼接有 99 条内容变化、INSTRUCTIONS 的模块清单会更新、`kw_version` 全部升到 0.2.0。
