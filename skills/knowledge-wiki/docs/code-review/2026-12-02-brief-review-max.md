# brief.py 审查报告（/code-review max）

- **日期**：2026-12-02
- **审查对象**：`knowledge-wiki/scripts/kw/brief.py`（195 行，工作区版本，基线 commit 583b2bf）
- **方法**：6 个角度（逐行 / 契约 / 跨文件 / 语言陷阱 / 渲染正确性 / CLAUDE.md 约定）并行 finder → 逐条对抗验证（真实 yudao 克隆实证 / finder 独立复现 / 对协作源码逐条核对）→ 收尾 sweep（4 候选，1 条 REFUTED 驳回）→ 输出确定性实证（同一 brief 连跑两次字节级一致）
- **结果**：**18 条经验证的发现**（4 important + 1 pre_existing + 13 nit）——**2026-12-02 当日 18 条全部回修**

## 结论：需不需要重构？

- **结构性重构：不需要。** 三个函数职责清楚（`upstream` 找上游、`head_note` 取文件头、`brief` 渲染），全部跨文件契约（调用点参数、feat/problems/ENTRY_SHAPE 形状、graph API、front matter 与 evidence 校验器、相对前缀算术、六处文档承诺）逐一验证一致。唯一值得顺手抽的小函数是路由正则的拼装（L37 与 L141 两缺陷同源），修 bug 顺带完成。
- **整洁性重构：不需要专门一轮。**

## important 4 条 —— 2026-12-02 当日已回修

> 红证：只还原 brief.py 后自检 598/4（新增 4 条断言全红）；修复后 **608 全绿**。yudao 克隆（~/.cache/kw-yudao-20261130/wt2）只读对拍 system-user / infra-file：断言式「没有出现」13 处降到 6 处，全部是被遮蔽/被挤掉的真实调用方浮出，无一处误报新增。

| # | 位置 | 缺陷 | 修复口径 |
|---|---|---|---|
| 1 | `brief.py:37` | **路由前缀遮蔽**：路由 alternation 短串排前且无右边界，`/system/user/update` 把 `/update-password`、`/update-status` 的前端调用行记到自己名下，长路由节反而断言「没有出现」（yudao 实证：`/update` 节 3 条命中 2 条是别的路由的） | 模式按长度降序排 + 每分支右边界 `(?![\w/-])` |
| 2 | `brief.py:141` | **占位符路由结构性搜不到**：`/user/{id}` 这类被 `re.escape` 后拿去前端搜具体路径，永远搜不到，却渲染成断言句（yudao 索引有 8 条这种 trigger） | 路由含 `{`/`:`/`$` 时改搜第一个占位符前的静态前缀（命中挂前缀名下、输出翻回原路由串；无静态前缀的不搜） |
| 3 | `brief.py:88` | **seeds 被 cap 挤掉**：沿可信调用边找到的跨工程调用方与同名文本噪声合并后才 `[:cap]`，常见入口名（execute、createUser）的 seed 被字母序靠前的 8 条文本命中静默挤掉，「不管在哪个工程都算」落空 | seed 行独立收集、不占 cap 名额（文本命中 `[:cap]` 后再并入 seed 行） |
| 4 | `brief.py:132` | **同名 handler 重复行**：两条路由落同一 handler 时入口表两行逐字相同（yudao `getSimpleUserList` 实测），agent 分不清是两个端点 | picked 里入口列的显示名重复时带上触发词（路由串） |

## pre_existing 1 条 —— 同日也已回修（口径与审查建议略有偏差）

| # | 位置 | 缺陷 | 修复口径 |
|---|---|---|---|
| 5 | `brief.py:17` | `UI_LANGS` 里的 `jsx`、`js` 是死键（`util.lang_of` 把 .js/.jsx/.tsx 全映射 `ts`）；真缺口是 `.svelte`/`.html` 不在 `SKELETON_LANG`，`lang_of` 返回 None 后被跳过——svelte 前端路由串永远不被搜 | **没有**按建议把 .svelte 加进 `util.SKELETON_LANG`：那会让 roles/template/entries 把 svelte 当源码整批接进来（没归角色点名、索引 suspect 刷屏），超出本缺陷的范围。改在 brief 这头认扩展名：`UI_LANGS`（死键清掉）换成 `UI_EXTS`（vue/nvue/ts/tsx/mts/cts/js/jsx/mjs/cjs/**svelte/html**），循环门对 UI 扩展名放行、`by_route` 按扩展名判 |

## nit 13 条 —— 2026-12-02 同日全部回修

> 修复后 **自检 631 全绿**（本轮新增 7 条用例）；纯函数级红证：老 `\b` 搜不到 `$helper`、老窗口认不出 proto 第 15 行注释、老 read_text 尾部带 U+FFFD、老扫描路径超 4MB 打告警——四个全红，新代码全绿。yudao 克隆对拍：render/doctor 零漂移（把 read_text/file_lines 单独还原成 HEAD 版对拍过），brief 上截断提示（如「另 128 处没列」）、路由措辞、完整 front matter 块全部生效、stderr 零输出。

| # | 位置 | 缺陷 | 修复口径 |
|---|---|---|---|
| 6 | `brief.py:88` | 每个入口名的命中 `[:cap]` 截断后不打招呼，20 处命中只列 8 行、看似全集 | upstream 多返回一个 `{入口名: 截掉数}`，brief 渲染「（同名文本命中只列了前面这些，另有 N 处没列）」 |
| 7 | `brief.py:83` | seed 去重按 (文件, 行) 精确相等，但名字扫描记调用行行号、seed 记所在函数起始行——同一调用方出两行、白占 cap 名额 | 按 (文件, enclosing 函数起始行) 去重（taken 集合） |
| 8 | `brief.py:135` | `own` 只排除入口登记的 e["file"]，不排除 handler 节点所在文件：页面路由型入口把自己组件文件的声明行当调用方 | own 并上 picked 各入口 handler 节点的 path（原 where 集合并入 own） |
| 9 | `brief.py:187` | 「登记表里这个功能的错」只用 startswith 匹配 unknown/ambiguous/bad_tier；dup/bad_id 记裸 fid 永远匹配不上；check_registry 算好的 feat["wrong"] 没用上 | 直接渲染 feat["wrong"]；dup/bad_id 按 id 点名（dup 补一句「--brief 只服务靠前的一条」） |
| 10 | `brief.py:119` | front matter 示例块整体缩进两格，front_id 锚定行首——照抄含缩进版本被判「开头不对」 | 给出带 --- 的完整块、行首不缩进（与真卡的 FRONT_RE 格式逐字一致） |
| 11 | `brief.py:155` | 名字只出现在测试文件时「别的文件里没有出现」与「测试里另有 N 处」自相矛盾；这句话对路由键不对词 | 有测试命中时改说「别的非测试文件里没有出现」；路由键改说「前端文件里没有出现这个路径串」 |
| 12 | `brief.py:36` | 入口名用 `\b…\b`，`$`/`#` 开头的名字（$helper、#parse）左边界永远不成立；与索引层 codegraph.py 口径不一致 | 换索引层同款 `(?<![\w$])…(?![\w$])` |
| 13 | `brief.py:138` | scope 取不到一级目录时 `or None` 兜底成全仓搜索，却仍承诺「在这个功能所在的工程里的出处」 | scope 为空时句子改说「全仓库里（入口在仓库根，圈不出更小的工程）」，不再虚假承诺 |
| 14 | `brief.py:98` | head_note 只在前 10 行找第一条注释（位置窗口，非注释行不腾位）：proto 的说明排在 10 行之外被报成没有 | 窗口放宽到 40 行（8192 字节上限不变） |
| 15 | `brief.py:67` | upstream 扫描走 read_text 默认 4MB 上限：超 4MB 源文件往 stderr 打「行号不准」告警（与 stdout 的 brief 交错误导） | file_lines 加 cap 参数（进缓存键），搜索路径显式传 SCAN_CAP 换静默；read_text 改 sentinel——只有缺省 cap 才告警 |
| 16 | `brief.py:122` | feat["title"] 自由文本原样进照抄块和 H1：含 ``` 或换行使抄出的卡过不了开头校验 | 写块前压掉换行、换走反引号（H1 与 front matter 同一处净化） |
| 17 | `brief.py:137` | graph 的 None 防护三处不一致（两处死守卫 + 三处裸解引用） | 认 cards 调用前已拦：删掉两处死守卫，docstring 写明 graph 必须非 None |
| 18 | `brief.py:98` | read_text 按 cap 切再 replace 解码，刀口落在多字节字符中间时内容尾部带 U+FFFD | util.read_text 截断时整只丢掉被刀口切断的末尾字符（按前导字节算期望长度，不够就回退） |

## 验证与遗留

- 修复涉及 `selftest.py`（累计新增 12 条用例：4 important + 7 nit + 1 pre_existing）与 `util.py`（read_text sentinel + 多字节回退、file_lines 加 cap 进缓存键——selftest 种 LINE_CACHE 假文件系统的 6 处键同步改三元组）。
- **自检 639 全绿**；render/doctor 在 yudao 克隆上对 util/brief 改动零漂移。
- 未做：全部未提交（工作区与并行会话 WIP 混）；已安装副本未同步本轮；KW_VERSION 未升（brief 是 stdout 按需输出、render/doctor 零漂移，无落盘产物要失效）；step-by-step 仓库对拍未跑。
