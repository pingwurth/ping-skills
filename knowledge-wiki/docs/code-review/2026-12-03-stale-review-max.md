# stale.py 审查报告（/code-review max，第二轮）

- **日期**：2026-12-03
- **审查对象**：`knowledge-wiki/scripts/kw/stale.py`，**HEAD 4e0d110 的版本**（282 行、8 个顶层函数）。工作区这个文件与 HEAD 一致，安装副本 `~/.agents/skills/knowledge-wiki` 也一致。第一轮是 2026-12-02（19 条，当天回修 18 条，已提交），那一轮的清单没有落成报告文件。
- **连带核对**：`doctor.py:308`（唯一的外部调用方）、`selftest.py` 的 `_repo_stale`（行号按审查时的工作区）、`references/refresh.md`、`DEVELOPERS.md` 4.7、装机源码 `~/.local/share/openwiki/dist/claims/evidence/repository/resolver.js`
- **方法**：6 个查找角度 + 主审查 agent 逐行扫描 → 每个非直观候选用执行核验（口径类拿装机 resolver.js 当 oracle，finder 用 node 实测；崩溃 / 假新鲜 / 假过期类在 /tmp 夹具上跑真实的 `openwiki_stale` / `changed_since`；Windows 路径类按 `PureWindowsPath` 语义验证，本机没有 Windows）→ 差距扫描
- **主会话复核**：4 条 important 都复核了——#1 对上了 `resolver.js:74`、`:442` 与两个哈希值，#2 对上了 `resolver.js:252-256`，#3 重跑了 `PureWindowsPath` 拼接，#4 读代码即见；另外在两个 yudao 克隆（`~/.cache/kw-yudao-20261130/wt`、`wt2`）上只读量了 #5、#13、#16 的发生率（见表里的「主会话」）。其余各条是审查代理在夹具上复现的，行号与代码逐条对过，没有逐条重跑。
- **结果**：**26 条经验证的发现（4 important + 2 pre_existing + 20 nit）。没有回修，仓库里除本报告外没有新增或改动任何文件。**

## 结论：需不需要重构？

- **结构性重构：不需要。** 282 行、8 个顶层函数、没有模块级可变状态。分层是一条直线：哈希助手（`_is_block` / `_file_hash`）→ `lines_fresh`（一条行段证据还作不作数）→ `openwiki_stale`（扫 claims、汇总）→ git 助手（`changed_since` / `untracked_files`）→ `cmd_stale`（拼输出、定退出码）。外部调用方只有 `doctor.py:308` 一处，接口稳定。拆文件只是挪位置。
- **整洁性重构：不需要专门一轮。** 没有重复的逻辑块；最长的 `openwiki_stale`（L83-183）是「claims 文件 → claim → evidence」三层循环加汇总，读得下来。本轮 26 条没有一条是整洁性问题。
- **要修的是口径与边界**：4 条 important 都是点状问题，各配一条先红后绿的 selftest 用例即可。
- **和第一轮的关系**：#1、#2 都是「照 resolver 对齐」的收尾——第一轮把 `lines_fresh` 的读文件口径对齐了，`_file_hash` 还留在原始字节上；第一轮留档记的口径就是「多处命中再比上下文」，代码却写成了每个候选都强求上下文。

## important 4 条

| # | 位置 | 缺陷 | 修法 |
|---|---|---|---|
| 1 | `stale.py:31` `_file_hash` | **整文件证据对含非 UTF-8 字节的文件永远判过期。** 这里对原始字节取 sha256，OpenWiki 的 `repo-file-v1` 是对 utf8 解码后的文本取（`resolver.js:74` `readFile(physicalPath, "utf8")` → `:442` `createHashedVersion("repo-file-v1", source)`），坏字节先换成 U+FFFD。重写页面也治不好——OpenWiki 重 capture 的还是解码哈希。实测 `b'hello \xff world\n'`：resolver 写 `d64b7027…`，`_file_hash` 算 `282cf323…`。GBK / Latin-1 源文件被整文件引用即触发：`openwiki_begin` 是 noop（OpenWiki 认为新鲜），`kw stale` 每次退出码 1 | 与 `lines_fresh` 同口径：解码（`replace`）后的文本取哈希；要保住 1MB 分块就用 `codecs` 的增量解码器。配一条 selftest |
| 2 | `stale.py:74` `lines_fresh`（`at(i, True)`） | **行段原样幸存且全文唯一、但前后 ≤3 行上下文改过时误报过期。** 重定位对每个候选都强求上下文哈希对上；resolver 对唯一内容命中直接判新鲜，上下文只在多处命中时消歧（`resolver.js:252-256`）。例：引用 `#L4-L5`，删掉上方两行 → 行段还在、全文唯一 → resolver 判新鲜，这里判过期。OpenWiki 视角 noop，`kw stale` 每次点名，直到某次重写让证据重 capture。docstring L44-45 与 `DEVELOPERS.md` 4.7 把从严规则写成了口径 | 先收集「首行 + 整段」命中的候选，恰好一个即新鲜，多于一个再用上下文消歧；同步改两处文档 |
| 3 | `stale.py:121` | **Windows 上越界资源能读仓库外的文件。** 守卫只查 `rel.is_absolute()` 或 `'..' in parts`；Windows 的根相对路径 `/x`、`%5Cx` 与跨盘符相对路径 `c:x.rs` 都不算绝对。实测 `PureWindowsPath('D:/repo') / '/x'` 得 `D:\x`，`target` 落到仓库外，`is_file` / `_file_hash` 照读——正是注释要防的「拿它探仓库外有没有某个文件」。POSIX 不受影响 | 复用 `evidence._outside`（`evidence.py:116`，它的 docstring 就写着「stale 同一条规矩」）；顺手补 #11 的三条 |
| 4 | `stale.py:116` | **`resource` 缺失 / 非字符串 / 解析失败的证据条目被静默跳过。** `str(ev.get('resource', ''))` 凑出 `'None'` 或空串，`RES` 不匹配就 `continue`，evidence / unsupported / bad_claims 都不记。实测 `{"resource": null, "version": "repo-file-v1:…"}` → `{evidence: 0, stale: 0, unsupported: 0, bad_claims: []}`，输出「没有过期页」退出 0；doctor 的叙事层证据行同样记 ok | `resource` 不是非空字符串、或以 `repo://` 开头却解析失败时计入 unsupported；外链照旧跳过 |

## pre_existing 2 条

| # | 位置 | 缺陷 | 修法 |
|---|---|---|---|
| 5 | `stale.py:150` | **反向的 lost_pages 没人管**：claims 在、页面丢了会报 `lost_pages`；页面在、claims 丢了照样「没有过期页」退出 0——这一页的事实一条都没核过，docstring L86 却说「没比对过、或缺了页，都不能当成没过期」。实测 `openwiki/x/p.md` 在、`.claims` 空 → 退出 0（claims 被同步工具误删、或 OpenWiki 没跑完时就是这个状态）。**主会话**：审查给的修法（对所有 `.md` 做差）不能照做——两个 yudao 克隆都是 7 页对 5 个 sidecar，没有 sidecar 的 `index.md` 与 `architecture/index.md` 是零 claim 的导航页，本来就没有 | 拿 `.page-manifest.json` 的 `pages` 键与 sidecar 做差：manifest 列了、sidecar 没了才算丢 |
| 6 | `stale.py:167` | `has_page` 用的 `rglob` 正是 L93 注释弃用的那个盲区：读不了的子目录被静默跳过（实测 3.12 返回空）。页面全在某个读不了的子目录里、claims / last-update / manifest 又都没有时 → 「叙事层还没建」退出 0 | 与 claims 同款 `os.walk(onerror=…)`，或对 base 直接 `listdir` 探测 |

## nit 20 条

| # | 位置 | 缺陷 | 修法 |
|---|---|---|---|
| 7 | `stale.py:161`、`:174` | `.last-update.json` 与 `.page-manifest.json` 按普通 utf-8 读，claims 却用了 `utf-8-sig`（L104）。带 BOM 时 `json.loads` 失败被吞：前者把 failed / interrupted 降级成「未知」，后者 `heads` 清空——refresh.md 里「上次是 interrupted / failed 用 update 模式续跑」的药方永不触发 | 两处 `read_text` 改 `encoding='utf-8-sig'` |
| 8 | `stale.py:60` | 退化跨度能凑出新鲜：`#L2-L1`（end<start）时 `end-start+1` 与 `selectedLineCount: 0` 相等、通过非负检查，`at()` 对空切片取 sha256——整段哈希是空串哈希 `e3b0c4…` 时判新鲜。OpenWiki 写不出这种证据，触发需手工伪造 | 计数下限提到 1，或直接拒绝 end<start 的跨度 |
| 9 | `stale.py:144` | `#L` 后跟超过 4300 位数字时 `int()` 触发 Python 的整数串上限 `ValueError`，`openwiki_stale` 没包——裸栈退出 1，CI 读成「有过期页」 | 两个 `int()` 包进 try（→ unsupported），或 RES 限制跨度位数 |
| 10 | `stale.py:126` | 分发顺序不对称：resource 带 `#L` 跨度而 version 是 `repo-file-v1` 时，跨度被静默忽略、按整文件哈希比；只在 L1 加一个 import → 过期，而同一段写成 `repo-lines-v1` 本该新鲜，白跑一轮 refresh。镜像组合（`repo-lines-v1` 无跨度）却大声计入 unsupported | 混搭形状计入 unsupported，或按跨度走行段比对 |
| 11 | `stale.py:121` | 与 resolver 的安全闸还差三条：OpenWiki 拒 `.git/**`、`openwiki/**`（大小写不敏感）与符号链接（`lstat` + `realpath`，抛 `EvidenceSecurityError`）；这里照读照比。原文件换成同内容的软链 → OpenWiki 报错、这里判新鲜 | 修 #3 时一起补 |
| 12 | `stale.py:237` | unsupported 与 bad_claims 只有全局计数，不落到页：受影响的页在 `pages[]` 与文本表里显示「证据 0 / 过期 0」，定位不到是哪几页 | `pages` 行加 unsupported / bad 维度，或消息里点名前 10 页 |
| 13 | `stale.py:196` | `_SHA` 只查十六进制形状、不查是不是提交：git 解引用时 refname 优先于缩写哈希，`util.run` 又吞了 stderr——manifest 的 gitHead 撞上 hex 命名的分支 / 标签时，`changed_since` 拿它当基线默默算错（选项注入本身仍被挡住）。草稿仓实测：tag `7ed27a9` 指向另一个提交 → 返回 `[]`。**主会话**：真实 manifest 里的 gitHead 是 40 位完整提交号（两个克隆都是），要撞上得有同名 ref，现实里碰不到 | 传给 git 前先 `git rev-parse --verify '<head>^{commit}'`，认不出走既有的 None 分支 |
| 14 | `stale.py:244` | `heads` 为空（manifest 缺失、损坏、被 BOM 弄坏）时整段「上次更新之后改过什么」无声消失：三种「算不出」各有句子，第四种没有 | 补 else 分支：「没记录统一的 gitHead：算不出，重写时逐页对着现状核」 |
| 15 | `stale.py:97` | `os.walk` 默认不跟符号链接：`.claims` 下的符号链接目录整个被跳过，`onerror` 也不响。实测 `.claims/linked -> 外部目录`（内含带过期证据的 p.json）→ claims 0、stale 0、「没有过期页」退出 0 | 把 `is_symlink` 的目录名记进 bad_claims（点名、不读） |
| 16 | `stale.py:19` | 文件名里字面带 `#L5` 时被当跨度解析：`repo://notes a#L5` 拆成路径 `notes a` + 跨度，整文件证据算 missing、永远过期（前提是 OpenWiki 写资源时不给 `#` 编码）。**主会话**：两个克隆各 92 条带跨度的资源里没有一条路径带 `#`，OpenWiki 怎么编码没有数据 | 与 OpenWiki 的资源编码对拍确认；必要时先试整段再试拆分 |
| 17 | `stale.py:204` | `counts()` 用 `startswith` 匹配 `.openwikiignore` 与 `OPENWIKI_WORKFLOW` 两个全名，`.openwikiignore.bak`、`openwiki-update.yml.orig` 也被当成本技能产物静默剔出「改过的源文件」 | 两项改精确相等，目录前缀保留 |
| 18 | `stale.py:206` | 文件名带非 UTF-8 字节时，`git -z` 的原始字节被 `util.run` 的 `errors='replace'` 折成 U+FFFD：清单点名一个磁盘上没有的路径，`ignore_globs` 也永远匹配不上 | 根因在 `util.run`：`-z` 输出用 surrogateescape 解码 |
| 19 | `stale.py:56` | 元数据校验比 resolver 松：6 字段 meta（缺 `firstSelectedLineHash`）、未知多余字段、before/after>3 都放行。真 resolver 对拍：缺 `firstSelectedLineHash` 的 meta 要重写，这里走原地快路径判新鲜。只影响手改过的 sidecar | 对齐 7 字段与范围校验，不合规按 unsupported |
| 20 | `stale.py:19` | 跨度语法比 resolver 松：`#L5-7`（第二个 L 可省）、`#L05`、`#L0` 都被接受并照比；OpenWiki 只认 `^L([1-9]\d*)(-L([1-9]\d*))?$` | 收紧到 `[1-9]\d*(-L[1-9]\d*)?`，不匹配走 unsupported |
| 21 | `stale.py:60` | 跨度与元数据行数打架时这里直接判过期，OpenWiki 把 `#L` 当提示、按元数据的 `selectedLineCount` 重定位——手改短了资源跨度的证据，resolver 判新鲜、这里判过期（保守方向；selftest 把现行行为钉成了预期） | 要对齐就按 meta 计数走重定位；保持现状也行，docstring 注明是刻意从严 |
| 22 | `stale.py:230` | `--repo` 敲错或指向非 git 目录时平静地「叙事层还没建」退出 0——与合法未建分不开；doctor 对同样输入有明确的 FAIL | openwiki 不存在且 root 不是 git 顶层时给一句提示并退非 0 |
| 23 | `stale.py:261` | 「不含 openwiki/、knowledge/、接线文件与 wiki.json 忽略的文件」没列全：`counts()` 还滤掉 `BUILTIN_IGNORE` 与 `DEFAULT_IGNORE`（`.codegraph/`、`node_modules`、`dist`、`target`…）。只改了 `ui/dist` 与 `api/target` 下的文件 → 不打印「改过 N 个源文件」 | 句尾补「与默认忽略项」 |
| 24 | `selftest.py:4146` | stale 的 CRLF 字节精确口径（换行符变了 = 过期）没有 stale 侧用例钉住；将来谁加回换行归一化，全绿通过、CRLF 检出的仓库整体翻转 | `_repo_stale` 补两条：行段内改 CRLF → 过期；行段外 → 不影响 |
| 25 | `references/refresh.md:23` | 仍把「另存为不带 BOM 的 UTF-8」当 claims 读不了的药方，但 claims 早已按 `utf-8-sig` 读——BOM 不再致病，照方抓药会误诊（真因是 GBK 内容、坏 JSON 或权限） | 药方改成「查编码（非 UTF-8）/ JSON / 权限」 |
| 26 | `selftest.py:4346` | `_repo_stale` 里的 `LINE_CACHE.clear()` 是死代码：stale.py 直读文件、不经过 `util.file_lines` | 删掉 |

## 已知的取舍（没有重复上报）

第一轮留档的四条：`existing_config` 对坏 `wiki.json` 给 `{}`（doctor 已把它报成 FAIL）；`ls-files` 在 `changed_since` 与 `cmd_stale` 各跑一遍（有 `shortcut:` 注释）；行段证据整读、不设 4MB 上限；重定位多处命中也判新鲜（OpenWiki 判歧义，比我们严；docstring 已登记）。

## 没查的

- 没做整仓 fuzz 对拍（对拍都换成了定向用例）。
- git 对 rename 检测时 `-z --name-only` 输出旧 / 新路径的确切形状没查（对结论没影响，两个名字都算改过）。
- Windows 上没有实机验证。

## 修的顺序（如果要修）

1. #1、#2：照 resolver 对齐，各配一条先红后绿的 selftest（#2 要同步改 docstring 与 `DEVELOPERS.md` 4.7）。
2. #3 + #11：复用 `evidence._outside`，补 `.git/`、`openwiki/`、符号链接三条。
3. #4：缺 resource 的条目计入 unsupported。
4. 其余攒着顺手清；#5 按主会话的修正做（对 manifest 的页集合，不是对所有 `.md`）。
