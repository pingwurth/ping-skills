---
name: release-prep
description: 投产准备工作自动复核：通过分析当前分支相对 main/master 的 git diff 差异，按人易读易改的 TOML 规则集确定性生成/更新项目根目录的投产准备 TODO 清单（未完成与已完成分开列，保留手工勾选与二次变更复核提醒），并按需联动模板目录与可扩展生成器脚本自动产出物料。用于："投产准备复核"、"生成投产 todo 清单"、"检查发版需要准备哪些物料"、"commit 后更新上线清单"、"投产物料检查"、"安装投产清单 post-commit 钩子"。不要触发于：代码缺陷审查（用 diff-review / claude-review / function-bug-finder）、敏感日志审计（用 sensitive-log-review）、写设计文档（用 design-doc-writer）、写测试案例（用 test-case-generator）。
tools: Read, Write, Edit, Glob, Grep, Bash
---

# 投产准备工作自动复核 skill

一句话：**`scripts/rp.py` 确定性管基线探测、diff 匹配、规则合并、投产 `RELEASE_TODO.md` 状态合并与模板/生成器发现；LLM 只做脚本难穷举的轻量语义复核，并在发现可用模板时先征得用户同意再触发生成。**

引擎与产物目录（设一次，全技能统一）：
- `RP="python3 <技能目录>/scripts/rp.py"`（`<技能目录>` = 本 SKILL.md 所在目录，按实际加载路径代入）
- `OUT_DIR="<WORKSPACE>/docs/agentspace/release-prep"`（`<WORKSPACE>` = **编程 Agent 本次会话打开时的工作空间根目录**，多仓库工作空间下绝不要替换成某个子工程根目录）
- 用法：`$RP <子命令> --repo <目标仓库> -o "$OUT_DIR"`。

依赖：Python ≥ 3.11 核心零第三方依赖；Python 3.8~3.10 需 `tomli`；对 `.xlsx` / `.docx` 模板做占位符填充需 `openpyxl` / `python-docx`（跑 `tests/` 另需 `pytest`）。离线安装：`./install.sh`（只吃 `vendor/` 里的 wheel，不联网，缺了才装；`PYTHON=<解释器> ./install.sh` 换解释器）。

## 产物目录硬约束（必读）

- **所有技能执行产物**（`RELEASE_TODO.md`、`state.json`、`rp.log` 以及经用户同意生成的 `release-artifacts/` 投产物料）**必须**写入 `<WORKSPACE>/docs/agentspace/release-prep/`（即 `"$OUT_DIR"`）。
- **禁止**在调用脚本前 `cd` 进入目标仓库；始终用 `--repo <目标仓库>` 指定目标仓，并在每次命令中显式传 `-o "$OUT_DIR"`（未传 `-o` 时脚本默认取 `Path.cwd()/docs/agentspace/release-prep`，也支持 `RP_OUTPUT_DIR` 覆盖）。
- 汇报前核对脚本输出的 `out_dir` / `todo_file` 必须位于 `<WORKSPACE>/docs/agentspace/release-prep` 下；若不一致须用正确 `-o "$OUT_DIR"` 重跑并清理误写路径。

## 权威优先级

冲突时以高者为准：**`rp.py` 实际行为（退出码 / 输出 JSON） > `rules/materials.toml` 与项目 `.release-prep/rules.toml` > `references/` > 本 SKILL.md > 自行判断**。

## 产物文件

| 路径 | 由谁产生 | 说明 |
|---|---|---|
| `<WORKSPACE>/docs/agentspace/release-prep/RELEASE_TODO.md` | `rp.py` | 投产准备清单；严格分「待完成（未完成）」与「已完成」两区，另保留「自定义补充项」区。用户可直接勾选 `[x]` 或手写备注 |
| `<WORKSPACE>/docs/agentspace/release-prep/state.json` | `rp.py` | 引擎台账（记录证据指纹、完成提交与产物路径），**禁止手编** |
| `<WORKSPACE>/docs/agentspace/release-prep/rp.log` | `rp.py` | 详细运行日志 |
| `<WORKSPACE>/docs/agentspace/release-prep/release-artifacts/`（按需） | `rp.py generate` / LLM | 经用户明确同意后生成的投产物料文件 |
| `<repo>/.release-prep/`（可选） | 用户 / `rp.py rules --init-project` | 项目级扩展目录：`rules.toml`（规则覆盖与新增物料）、`templates/`（模板目录）、`generators/`（自定义解析与填表脚本） |

## 硬约束（全程有效）

1. **绝不修改目标仓库业务代码或 `.gitignore`**。只写 `<WORKSPACE>/docs/agentspace/release-prep/` 下的 `RELEASE_TODO.md`、`state.json`、`rp.log` 及经用户批准的 `release-artifacts/`（或用户显式请求执行 `rules --init-project` / `hook install` 时的对应文件）。
2. **绝不手写覆盖 `RELEASE_TODO.md` 或 `state.json`**。所有扫描、追加语义项、标记完成、撤销完成必须走 `rp.py` 子命令，防止弄丢用户已勾选的 `[x]`、备注或自定义补充项。
3. **默认只生成 TODO 清单，未经用户明确同意绝不生成物料文件**。只有当 `scan` 报告 `template_available` 非空时，才询问用户“是否需要帮你生成 `<物料名>`”。
4. **规则集是唯一判定基线**：需要增删物料或调整触发条件时，引导修改 `.release-prep/rules.toml`（或内置 `rules/materials.toml`）并用 `$RP rules --validate` 校验，不要靠口头记忆代替规则。
5. **安全隔离**：不要在 `scan` 阶段手动执行项目 `.release-prep/generators/` 中的脚本；仅在用户确认生成某物料后调用 `$RP generate <id>`。

## 标准工作流

### 阶段 1 — 确定性扫描并刷新投产 TODO 清单

```bash
OUT_DIR="<WORKSPACE>/docs/agentspace/release-prep"
$RP scan --repo <repo> -o "$OUT_DIR" --json
```

- 可选参数：`--base <ref>`（覆盖自动探测的 `main`/`master`）、`--include-uncommitted`（纳入尚未 commit 的工作区修改）、`--rules <path>`（指定临时规则文件）。
- 退出码：`0` = 全部已完成；`1` = 存在未完成项 / 可用模板 / 待语义复核候选（正常流程信号）；`2` = 参数、git 或规则配置错误。

### 阶段 2 — 轻量语义复核（仅核对 `semantic_candidates`）

查看阶段 1 JSON 输出中的 `semantic_candidates`（未确定性命中但配有 `semantic_hint` 的启用物料，如 `detail_design`、`admin_params`）以及 `changed_files`：

- 若本次变更文件与 diff 确实触及某候选物料的 `semantic_hint` 场景（可用 `$RP evidence <id> --repo <repo> -o "$OUT_DIR"` 或按需阅读关键 diff 核实），调用脚本落账：
  ```bash
  $RP add-item --id <material_id> --reason "<具体文件与判断依据>" --file <rel_path> --source llm --repo <repo> -o "$OUT_DIR"
  ```
- 若没有确凿证据命中，直接跳过，不硬塞无关条目。

### 阶段 3 — 向用户汇报投产 TODO 清单

向用户呈现简洁汇总：
- 对比分支与基线、变更文件总数、产物目录与 `RELEASE_TODO.md` 完整路径；
- **未完成项列表**（如有 `[代码已变更，需复核]` 项必须醒目置顶提醒）；
- **已完成项列表**；
- 如用户尚未启用自动触发且希望每次 `git commit` 自动更新清单，可提示运行 `$RP hook install --repo <repo> -o "$OUT_DIR"`（纯确定性脚本、零 token、绝不阻塞提交）。

### 阶段 4 — 检测模板并询问是否生成（仅当 `template_available` 非空）

- 若 `template_available` 为空：**直接结束**，不主动生成任何 Excel / Docx / SQL 文件。
- 若 `template_available` 非空：明确列出每个有模板的未完成物料名称与模板路径，询问用户：
  > 检测到以下未完成物料已有可用模板，是否需要我帮你生成：`<物料名1>（模板路径）`、`<物料名2>（模板路径）`？

### 阶段 5 — 按用户授权生成物料并自动完成 TODO 项

仅对用户明确同意的物料逐项执行：

1. **优先调用确定性生成器**：
   ```bash
   $RP generate <material_id> --repo <repo> -o "$OUT_DIR"
   ```
   - 若存在专用生成器脚本（`.release-prep/generators/<id>.py` 或内置）或为纯文本模板，脚本会自动完成「解析代码提取数据 → 填充模板写到 `"$OUT_DIR/release-artifacts/"` → 自动将对应 TODO 项移入已完成区」。
   - 可先带 `--dry-run` 预览提取的数据。
2. **二进制模板（`.xlsx` / `.docx`）尚无专用生成器时**：
   - 运行 `$RP evidence <material_id> --repo <repo> -o "$OUT_DIR" --json` 拿到结构化变更证据；
   - 告知用户该模板暂无专用填表脚本，可按 [references/extending.md](references/extending.md) 扩展 `.release-prep/generators/<id>.py`，或按用户意愿由 LLM 整理填表内容并写入 `"$OUT_DIR/release-artifacts/"`，完成后调用 `$RP done <material_id> --artifact <产物路径> --repo <repo> -o "$OUT_DIR"` 更新清单。

## 常用维护命令速查

| 场景 | 命令 |
|---|---|
| 查看当前进度与 hook 状态（只读） | `$RP status --repo <repo> -o "$OUT_DIR"` |
| 列出全部生效规则与模板/生成器挂载状态 | `$RP rules --list --repo <repo> -o "$OUT_DIR"` |
| 修改规则后校验语法与正则 | `$RP rules --validate --repo <repo> -o "$OUT_DIR"` |
| 初始化项目 `.release-prep/` 扩展目录骨架 | `$RP rules --init-project --repo <repo>` |
| 手动标记完成 / 撤销完成 | `$RP done <id> --repo <repo> -o "$OUT_DIR"` / `$RP undo <id> --repo <repo> -o "$OUT_DIR"` |
| 安装 / 卸载 / 查看 `post-commit` 钩子 | `$RP hook install\|uninstall\|status --repo <repo> [-o "$OUT_DIR"]` |

规则集详细字段与自定义方法见 [references/rules-guide.md](references/rules-guide.md)；模板制作与生成器插件脚本扩展见 [references/extending.md](references/extending.md)。
