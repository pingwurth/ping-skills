# 规则集编写与扩展指南（`materials.toml` / `.release-prep/rules.toml`）

`release-prep` 用 **TOML** 维护“什么代码改动需要准备什么投产物料”的规则集：支持中文 `#` 注释、单引号字面量写正则无需双反斜杠转义、分块结构直观易改，且由 Python 3.11+ 标准库原生解析。

## 两层合并机制

引擎按以下顺序加载规则：

1. **内置基线**：`<skill>/rules/materials.toml`（预置 8 项默认物料：版本发布准备、数据库设计、详设文档、接口文档、评审检查清单、SQL 脚本、配置中心、后台管理系统参数变更）。
2. **项目级覆盖层（可选）**：`<repo>/.release-prep/rules.toml`（或命令行 `--rules <path>`）。

合并规则：
- 项目文件中出现**新 `id`** → 自动追加为新物料，无需改动任何 Python 代码。
- 项目文件中出现**已有 `id`** → 按字段级覆写内置定义；未写的字段自动继承内置默认值。
- 推荐通过 `rp.py rules --init-project --repo <repo>` 生成项目规则脚手架，修改后运行 `rp.py rules --validate --repo <repo>` 自检。

## 全局 `[settings]` 字段

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `todo_file` | string | `"RELEASE_TODO.md"` | TODO 清单相对产物目录（`<out_dir>`）的路径 |
| `output_dir` | string | `"release-artifacts"` | 自动生成投产物料相对产物目录（`<out_dir>`）的输出子目录 |
| `base_branch` | string | `""` | 默认对比基线分支；留空则自动探测 `origin/main → main → origin/master → master` |
| `default_exclude_globs` | list[str] | 内置列表 | 全局排除路径（替换内置列表） |
| `extra_exclude_globs` | list[str] | `[]` | 在内置全局排除列表上**追加**排除路径 |

## 物料 `[[materials]]` 字段

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `id` | 是 | string | 唯一标识（小写字母/数字开头，仅含 `a-z0-9_-`），同时用作默认模板名与生成器脚本名 |
| `name` | 新增必填 | string | 展示在 TODO 清单中的中文名称 |
| `category` | 否 | string | 分组标签，如 `设计更新`、`数据库`、`发布管控`、`配置与参数` |
| `format` | 否 | string | 物料格式标识，如 `xlsx`、`docx`、`sql`、`md` |
| `always` | 否 | bool | 为 `true` 时每次必选（如 `release_plan`） |
| `enabled` | 否 | bool | 默认 `true`；项目里设 `false` 即可关闭某内置物料 |
| `template` | 否 | string | 相对模板目录的模板文件名；省略则自动查找 `<id>.*` |
| `generator` | 否 | string | 专用生成器脚本名（不含 `.py`）；省略则自动查找 `<id>.py` |
| `owner_hint` | 否 | string | 建议责任角色提示 |
| `description` | 否 | string | 物料用途说明 |

## 触发条件 `[materials.when]` 字段

同一物料下配置了多个条件时为 **OR（任一满足即命中）**，`exclude_globs` 优先过滤不参与判断的文件：

| 字段 | 类型 | 说明 |
|---|---|---|
| `path_globs` / `extra_path_globs` | list[str] | 任意变更文件（增/改/删/重命名）路径命中 glob 即触发；`extra_*` 在内置规则上追加 |
| `added_file_globs` / `extra_added_file_globs` | list[str] | 仅匹配**新增**文件（`status == A`），适合控制“新模块/新服务触发详设” |
| `exclude_globs` / `extra_exclude_globs` | list[str] | 本物料专属排除路径（如测试文件、框架配置类） |
| `diff_regex` / `extra_diff_regex` | list[str] | 扫描有效变更文件的 `+`/`-` 变更行（跳过二进制文件）；推荐用单引号 `'...'` 避免转义 |
| `min_changed_files` | int | 过滤后有效变更文件数 `>= N` 时触发（`0` 表示不启用） |
| `min_changed_lines` | int | 过滤后新增+删除总行数 `>= N` 时触发（`0` 表示不启用） |
| `linked_materials` | list[str] | 联动触发：列表内任意物料命中时，本物料自动同步命中 |
| `semantic_hint` | string | 未确定性命中时提供给 LLM 的语义复核说明 |

## 常见自定义示例

### 1. 在内置规则上追加公司特定路径，不破坏原有规则

```toml
[[materials]]
id = "config_center"
  [materials.when]
  extra_path_globs = ["**/apollo-config/**", "**/diamond/**"]
  extra_diff_regex = ['@DiamondValue\b']
```

### 2. 把评审检查清单改成每次发版必选

```toml
[[materials]]
id = "review_checklist"
always = true
```

### 3. 新增一种自定义投产物料（如「灰度发布方案」）

```toml
[[materials]]
id = "canary_plan"
name = "灰度发布方案"
category = "发布管控"
format = "xlsx"
template = "canary_plan.xlsx"
generator = "canary_plan"
description = "核心支付与账务链路变更时准备分批放量与监控指标"

  [materials.when]
  path_globs = ["**/payment/**", "**/ledger/**", "**/settlement/**"]
  diff_regex = ['(?i)\b(payChannel|settleAmount|reconcile)\b']
  semantic_hint = "若涉及核心资金流转逻辑变更，需准备灰度方案"
```
