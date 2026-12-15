# 保鲜、体检、地图

`KW="python3 <技能目录>/scripts/kw.py"`（本技能 SKILL.md 所在目录，按实际加载路径代入），全程 `--repo <仓库>`。

## `--refresh`：保鲜

目标：确定性层零 token 重算，agent 写的层只重写证据变了的东西。按顺序：

```bash
"$KW" doctor --repo .                 # 1. 先体检
"$KW" refresh --repo .                # 2. 保鲜预演（不写）：这一轮入口的增减——移除的每条去哪了、哪几页挪了家——和对登记表、卡片、依赖台账的影响
                                      #    加 --sync 会先同步 CodeGraph 索引（已有索引跑 codegraph sync，否则 init -y）；
                                      #    加 --check 只检不写、有漂移退出码 1；加 --json 输出结构化摘要（供 hook / CI 使用）
"$KW" refresh --repo . --sync --write #    确认后：先同步索引，再依次重生成 entries → pages → template → [infra] → render → ledger
                                      #    （已有 knowledge/infra.json 时顺带重跑 infra；有索引与登记表才出 ledger），
                                      #    再跑一遍 cards --write（盖戳、自动改行号漂移、把指向已挪走索引页的链接改指过去）；
                                      #    卡有问题、入口没归功能或问题清单没填退出码 1
"$KW" stale --repo .                  # 3. 叙事层：有过期页、或有没比对过的退出码 1
```

1. 体检有 FAIL：先修（回到 bootstrap.md 对应阶段），修不了就告诉用户卡在哪，不要继续。
2. 把 `refresh` 的预演给用户看：入口新增 / 移除了多少，「移除的 N 条去哪了」逐条的解释（还在、只是换了类；源码里还在、只是规则不再认；源码里没了），以及对登记表与卡片的影响。
   - **登记表会写错**（认不出、同名散在多个文件）：先照预演改 `knowledge/cards.json`——端点换了个类来应答的，写成路由最省事（`GET /rpc-api/system/dept/get`，见 [cards.md](cards.md)）；再空跑一遍 `refresh` 核对，然后才 `--write`。带着这些错误硬重生成要加 `--force`（默认 `--write` 会停下，一个文件不写）。
   - **会有入口没归功能**：写进去之后再按第 4 条问用户立卡还是写进 `skip`。
   - **卡的入口索引页链接会断**：说了 `cards --write` 会自动改指的不用管；说「要手改」的，写完按第 4 条手改链接。
   - 模板那一项照旧：如果「没归角色的文件」里多了一大类，照 template.md 的闭环问用户裁决（加角色还是不用管）。
   - **依赖台账变了**（「对依赖台账的影响：新增 N 条边，移除 M 条；依赖切片变了的功能 K 个」）：写过卡的功能切片变了，`--write` 之后 `cards` 会把那张卡报成「过期——依赖台账变了」（卡里引用的代码没动，依赖的对象增减了）。把清单给用户看，问这次要不要核（不用整卡重写：`$KW ledger --feature <id>` 看现在有哪些，照它核第 3、10、11 节，处置见 [write-card.md](write-card.md)「重写一张卡」）。`0 / 0 / 0` 不用提。
3. `template` 之后如果「没归角色的文件」里多了一大类，照 template.md 的闭环问用户裁决（加角色还是不用管）；「还没有说明的角色模板」要不要起草补注，也问用户。用户点名要模板的文件/目录，照 template.md 加纯 `glob` 角色重跑。
4. `cards` 报了过期的卡：把清单给用户看，问这次重写哪几张，点中的走 SKILL.md 的「写卡」（重写、盖戳、填问题清单都在那里）；说明里写「依赖台账变了」的不用整卡重写，按上面第 2 条处置；说明里写「N 处指向已经挪走的页，--write 自动改指」的已经被 `--write` 改掉了，不用管。说明里点名「入口索引页链接」、要你把链接改指到现在的页面的，是旧页对不到新页（端点换了类来应答）：不用问，手改链接、`--write` 重新盖戳（老骨架的卡改完还要补上第 10、11 节才盖得上）。说明里写「老骨架」的不拦、不用问：那是加第 10、11 节之前写的卡，下次重写或改到它时补，用户想现在补就走 [write-card.md](write-card.md) 的「补两节」。说明里写「缺标签」的同样不拦、不用问：那是加 `tags` 之前盖的戳，只缺开头一行标签，下次改到它时补，用户想现在补就走 [write-card.md](write-card.md) 的「补标签」。这一步的 `--write` 顺带重写卡片索引 `knowledge/cards/index.md`（每张卡开头的标签与位置）：手挪、手删过卡的，索引在这一步跟上。缺卡的清单（`knowledge/cards/缺卡清单.md`）原样列给用户——哪几个功能还没有卡，要写哪张说一声——不要主动补，也不要只报个数；有入口没归功能：问用户立卡还是写进 `skip`，照 [cards.md](cards.md) 改登记表；报了「认不出的入口」是入口没了（代码里删掉了），把那个名字从登记表里删掉再 `--write`。没启用知识卡片（体检那一项是 `skip`）就跳过。盖戳之后报「问题清单待填」：把这次重写的卡的发现填进 `knowledge/cards/问题清单.md`（重写的卡先翻它以前的行，逐条复核记 `仍在` 或 `已修`），填完再往下。
5. `stale` 退出码 1 有两种，处置不同。有页的证据变了（或页面文件不在了而 claims 还在）：调 `openwiki` skill 用 update 模式。有没比对过的（指纹格式不认识、指向不允许的路径、claims 读不了或形状坏了、内容页缺少 claims）：不重跑 openwiki，把那几句原样告诉用户——那部分没比对过，不能说叙事层不用动；claims 读不了的先修好文件（`git checkout` 恢复，或查编码是否非 UTF-8、JSON 语法与读权限）再重跑，缺 claims 的页和指纹格式不认识的修不了，要不要重写这些页由用户定。退出码 0 就不碰叙事层。`stale` 另外报「工作区另有 N 个未提交的文件」时，先告诉用户：叙事层 update 要等 wiki 产物提交之后跑才返回 noop，否则 OpenWiki 会把它们当成改过的路径进 planning。
6. 最后 `doctor`：它提醒的缺卡、老骨架、缺标签原样列给用户。把改动按明确路径提交（提交前让用户过一眼清单；有缺卡时 `knowledge/cards/缺卡清单.md` 一起入库）。`knowledge/` 里人维护的部分与状态文件（`wiki.json`、`cards.json`、`cards/`、`template/NOTES.md`、`template/manifest.json`）值得入库：每次 `--write` 都有 diff 可看、能回滚；入口索引页与角色模板是大宗生成物，重生成就有。依赖台账 `ledger.json` / `ledger.md` 也入库：它是给人和别的工具读的正本（CI 里的治理规则、跨仓库对齐读的都是提交上去的那份），`refresh --write` 重生成。

没有过期页、入口没变、卡片都新鲜时，整个流程不花一个 token。

## `--doctor`：体检项含义

| 检查项 | FAIL 时 | WARN 时 |
|---|---|---|
| 工具（git / codegraph / graphify / openwiki / Node） | 给安装命令 | — |
| `knowledge/wiki.json`、`entries.json` | 对应阶段没跑：`stack --write`、`entries --write`；`entries.json` 坏了（读不了、不是合法 JSON，或被手改得缺键）：重跑 `entries --write`，它会把坏文件当没有、直接重建；`wiki.json` 读不了（没有读权限、该是文件的地方是目录）：先照说明里的原因修好；手改坏了（JSON 坏了、键的形状不对，如 `tiers` 写成字符串、列表清成 `null`）：改回去，或 `stack --write --force` 重建 | — |
| 仓库根 | `--repo` 指的不是 git 仓库根（体检是上升到 git 顶层之后做的）：在真正的仓库根重跑 | — |
| CodeGraph 索引 | 没有 `.codegraph/`，或表结构与引擎预期不符：`codegraph init -y` | 状态不是 complete（索引未建完），或「索引与文件对得上」检测到已删除、已修改未同步、新增未索引源文件：`codegraph sync`（或 `kw.py refresh --sync`） |
| 入口索引 | — | 索引要的页数和盘上不一致：`pages --write`；`knowledge/entries/` 下有读不了的子目录时同样提醒（里面的页没清点，修好权限再查） |
| 代码模板 | `manifest.json` 读不了、不是合法 JSON，或 `files` 不是路径列表（被手改坏）：`template --write` | manifest 里有产物不在盘上：`template --write` |
| 基础设施清单 | — | `infra.json` / `infra.md` 落后于当前代码或补注（也可能是读不了、不是 UTF-8）：`infra --write`；代码全集列不出时照实说这项没查。`skip` = 未启用（可选层）：需要复用清单时 `infra --write` |
| 知识卡片 | 登记表坏了，或登记表 / `evidence.json` 读不了 | 过期、有入口没归功能、登记表写错（认不出的入口、拼错的档……`kw.py cards` 看是哪几处），或有卡的发现没记进问题清单：`kw.py cards` 看是哪几张；缺卡会点名提醒（按需写，不拦），清单在 `knowledge/cards/缺卡清单.md`；老骨架的卡（加第 10、11 节之前写的，只缺这两节）同样点名提醒、不拦；缺标签的卡（加 `tags` 之前盖的戳，只缺开头一行标签）也一样；`skip` = 没启用 |
| 卡片索引 | — | `knowledge/cards/index.md` 落后于盘上的卡（卡片手挪、手删、改了开头的标签没跑 `--write`，或索引被手改）：`kw.py cards --write`。手删了卡没重写的话，索引里留着死链，「链接检查」那一项会 FAIL |
| 卡片目录读不了 | — | `knowledge/cards/` 下有读不了的子目录（权限或符号链接）：里面的卡没进索引与孤儿检查，修好权限再 `kw.py cards --write` |
| OpenWiki | — | 上次是 `interrupted` / `failed`：用 update 模式续跑 |
| `openwiki/` 里还没有页面 | — | `-- ` 且写着「只有说明文件」：`render` 写出了说明文件，但叙事层一页都没生成，不算已建（接着走引导流程的阶段 7） |
| 叙事层证据 | — | 有页的证据指纹变了：`stale` 看是哪几页。整文件与行段两种指纹都比对；页面文件不在了（claims 还在）也提醒；有没比对过的证据（指纹格式不认识、指向不允许的路径）、内容页缺少 claims、或 claims 读不了与形状坏了时同样提醒——那部分没比对过，不能当成没过期。这几种 `stale` 都退出码 1：靠退出码判断的脚本不会把它读成「叙事层不用动」 |
| 引擎版本 | — | 入口索引 / 代码模板是旧版 kw 写的（`kw_version` 对不上）：各层的规则可能变了，`entries --write`、`pages --write`、`template --write` 重生成一遍 |
| AGENTS.md 指向不存在的层 | — | 路由块在，它指向的 `knowledge/entries/`、`openwiki/` 却不在（删过一半的仓库）：新会话会被指到空处——接着走完引导流程，或先把对应的块删掉。`openwiki/` 要目录整个没了才算，只有说明文件、还没 init 不算悬空 |
| OpenWiki 定时工作流 | — | 仓库里有 `.github/workflows/openwiki-update.yml` 而托管不在 GitHub：它永远不会触发，删掉，保鲜走本地 `--refresh` |
| `.openwikiignore`、`openwiki/INSTRUCTIONS.md`、`knowledge/README.md` | — | 落后于当前状态：前两个跟着 `wiki.json` 与入口走；README 是走查页的目录，`knowledge/` 下增删了走查页、或改了它们开头的「是什么 / 交付坐标」——没重跑 `render` 就提醒：`render --write`。文件读不了时如实提醒，先修好它。三个文件的第一行只要不是 kw 写的那种抬头（改过就算，哪怕只改了后半句），就归用户维护，不提醒也不覆盖 |
| 接线文件渲染 | 模板与代码对不上，三个生成物的新内容算不出来（模板里有未登记的占位符、模板第一行没登记在 `render.py` 的 `KW_HEADS` 里）：照那句话改模板或 `render.py`，`render --write` 也会停在这里 | — |
| 地图 | — | `-- ` 表示没建：`graphify extract --code-only` |
| `.gitignore` | — | 缺 `.codegraph/` 或 `graphify-out/`：`render --write` |
| AGENTS.md 路由块 | 有 start 却没有 end 标记（被手改坏了）、路由块有两段拼在一起、或文件尾还开着一个没闭合的围栏（真块被围栏吞了，认不出标记在哪）——`render` 都会拒绝写入：先手工补上 end 标记 / 删掉旧的那段 / 补上闭合的围栏 | 缺：`render --write`。路由块上下方用行内代码或正文提到标记原文不算坏，render 只认独占一行、在围栏外的标记 |
| `AGENTS.md` / `CLAUDE.md` / `.gitignore` 读不了 | 照说明里的原因修（「不是 UTF-8」先转码，「没有读权限」先改权限）再 `render --write`——render 遇到它也会停 | — |
| CLAUDE.md 指针 | — | `CLAUDE.md` 里没有 `@AGENTS.md` 独占一行：`render --write` |
| 项目 MCP（codegraph） | — | `-- ` 表示 `.mcp.json` 里没配；新会话里看不到 `codegraph_explore` 再加 |
| 工作区 | 工作区文件读不了或形状坏了（仓库 id 重复 / 带冒号、两个 id 指向同一目录、业务域 id 拼错等）：照说明修 `kw-workspace.json`（或 `wiki.json` 的 `workspace` 指的文件） | — |
| 治理规则 | 台账或基线读不了：先 `kw.py ledger --write`、修 `knowledge/rules-baseline.json` | 有新增违规（相对冻住的基线）：`kw.py rules` 看明细，处置完或确认存量后 `--freeze --write` 重冻；有发现但还没冻基线：先空跑看量再冻 |
| 链接检查 | 有根绝对路径、目标不存在、或越出仓库的链接（`..` 归一越界、符号链接指到仓库外——越界的不探不读，直接报）；目标解析不了（权限、符号链接环）也按目标不存在报（链接文字是一张图时查外层的目标，图片本身不查） | 锚点对不上（跨页的、同页的 `#x` 都查）；有读不了的子目录（权限或符号链接）时同样提醒：里面的链接没查，不能当成没问题 |

只体检、不动手：把表给用户，逐项说原因和修法，等用户说要修再修。

## `--map`：地图

```bash
graphify extract <仓库> --code-only    # 只写 graph.json，产物在 graphify-out/，不入库
graphify cluster-only <仓库>           # 社区划分与 GRAPH_REPORT.md（要调模型；没有模型环境加 --no-label 留占位）
graphify god-nodes                    # 枢纽
graphify query "<问题>" --budget 4000  # BFS 遍历；默认 2,000 token 在大仓库里只够看几个节点
```

`graphify query` 的名字有歧义时退出码 3，按输出里的提示写成 `路径::符号`。

拿到社区划分和 god nodes 后，对照 `openwiki/` 的架构页：

- 社区跨了页面上写的模块边界 → 这条边界值得在架构页里解释；
- god nodes 里有架构页没提到的东西 → 提议补；
- 都对得上 → 告诉用户地图与叙事一致。

提议的页面改动先给用户看，同意后走 `openwiki` skill 改，不要直接编辑 `openwiki/*.md`（会破坏证据指纹）。

Graphify 的钩子默认不装（它会在每次提交后重写 `graphify-out/`）；地图是按需重建的。

## 自动保鲜接入（Agent Hook 与 CI）

**边界**：`knowledge/` 是入库资产，**不要用本地 `post-commit` 自动跑 `--write`**（会把工作区弄脏并引发多分支合并冲突）。本地只做只读提醒，确定性层的自动写盘放 CI 主干后置任务，LLM 层（卡片 / OpenWiki）按需顺带或低频汇总处理。

### 1. 编程 Agent 会话启动只读提醒

底层统一调用 `kw.py refresh --repo . --check --json`（只读、零 LLM，同时返回确定性漂移与 OpenWiki 过期页），无漂移时保持静默，有漂移时输出一行摘要注入会话上下文。

- **Claude Code / Qwen Code / Qoder**：三者共用同一套 `hooks.SessionStart` JSON 协议，按工具放到对应项目的 `.claude/settings.json`、`.qwen/settings.json` 或 `.qoder/settings.json`（用户级则放 `~/.<tool>/settings.json`；项目级 hook 需信任目录或审批生效）：

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup",
        "hooks": [
          {
            "type": "command",
            "command": "python3 -c 'import json,subprocess,sys; r=subprocess.run([sys.executable,\"<kw.py 绝对路径>\",\"refresh\",\"--repo\",\".\",\"--check\",\"--json\"],capture_output=True,text=True); d=json.loads(r.stdout) if r.stdout.startswith(\"{\") else {}; ow=d.get(\"openwiki\",{}).get(\"stale_pages\",[]); rs=d.get(\"reasons\",[]); (rs or ow) and print(\"[knowledge-wiki] 检测到知识库漂移:\", \",\".join(rs), (f\"openwiki过期:{len(ow)}页\" if ow else \"\"), \"→ 按需运行 /knowledge-wiki --refresh\")' 2>/dev/null || true",
            "timeout": 15
          }
        ]
      }
    ]
  }
}
```

- **OpenCode**：不走 `settings.json`，改用零依赖插件 `.opencode/plugins/kw-freshness.js`（全局放 `~/.config/opencode/plugins/`），无需安装 `@opencode/plugin`（装不上的非 JS 仓库也能直接加载）；同时兼容 V2（`setup` + `ctx.location.directory` + `ctx.session.hook("context", ...)`）与 V1（`server` + `experimental.chat.system.transform`）：

```js
import { execFileSync } from "node:child_process"

const KW = "<kw.py 绝对路径>"

function checkDrift(dir) {
  try {
    const out = execFileSync("python3", [KW, "refresh", "--repo", dir, "--json"], {
      encoding: "utf-8",
      timeout: 15000,
    })
    const d = JSON.parse(out)
    const rs = d.reasons || []
    const ow = (d.openwiki && d.openwiki.stale_pages) || []
    if (!rs.length && !ow.length) return ""
    return "[knowledge-wiki] 检测到知识库漂移: " + rs.join(", ")
      + (ow.length ? " openwiki过期:" + ow.length + "页" : "")
      + " → 按需运行 /knowledge-wiki --refresh"
  } catch {
    return ""
  }
}

export default {
  id: "kw-freshness",
  async setup(ctx) {
    const dir = (ctx && ctx.location && ctx.location.directory) || process.cwd()
    const notice = checkDrift(dir)
    if (!notice) return
    await ctx.session.hook("context", (event) => {
      event.system.push({ type: "text", text: notice })
    })
  },
  async server({ directory } = {}) {
    const notice = checkDrift(directory || process.cwd())
    if (!notice) return {}
    return {
      "experimental.chat.system.transform": async (_input, output) => {
        output.system.push(notice)
      },
    }
  },
}
```

### 2. CI 自动保鲜（GitLab CI / GitHub Actions 通用）

- **业务 MR / PR 门禁**：跑 `python3 "$KW" rules --repo .`（前 5 条纯 JSON，无需 CodeGraph 索引），守住架构红线。
- **主干合入后 / 夜间定时刷新（确定性层）**：

```yaml
# .gitlab-ci.yml 示例（仅在主干合入或定时流水线运行；有改动时提 MR，不直推业务分支）
wiki-refresh:
  rules:
    - if: '$CI_PIPELINE_SOURCE == "schedule"'
    - if: '$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH'
  script:
    - python3 "$KW_PATH" refresh --repo . --sync --check && exit 0 || true
    - python3 "$KW_PATH" refresh --repo . --write
    - git diff --quiet knowledge/ AGENTS.md .openwikiignore openwiki/INSTRUCTIONS.md && exit 0
    # 此处用团队既有 bot 凭据提交到 chore/wiki-refresh 分支并创建 MR
```

