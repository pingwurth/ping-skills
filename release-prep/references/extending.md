# 模板与自动化生成器脚本扩展指南

`release-prep` 将“识别需要准备哪些物料”与“解析代码数据、填写模板并自动完成 TODO”彻底解耦。后续补充模板和自动化脚本时，**核心引擎零改动**，直接往扩展目录放文件即可生效。

## 一、目录与发现优先级

| 扩展点 | 项目级（优先，随项目维护） | Skill 内置（兜底，跨项目复用） |
|---|---|---|
| 规则集 | `<repo>/.release-prep/rules.toml` | `<skill>/rules/materials.toml` |
| 模板文件 | `<repo>/.release-prep/templates/` | `<skill>/templates/` |
| 生成器脚本 | `<repo>/.release-prep/generators/<id>.py` | `<skill>/scripts/rp/generators/<id>.py` |

一键初始化项目骨架：
```bash
python3 <skill>/scripts/rp.py rules --init-project --repo <repo>
```

## 二、安全边界

- `rp.py scan` / `status` / `rules` **只检查生成器文件名是否存在，绝不导入或执行目标仓库中的 Python 代码**。
- 仅在用户明确授权并执行 `rp.py generate <material_id>` 时，才校验脚本位于合法 `generators/` 目录内并按需加载执行。

## 三、生成器脚本接口契约

在 `.release-prep/generators/<material_id>.py` 中，采用任意一种写法即可被自动识别：

### 方式 A（推荐）：继承 `BaseGenerator`，分离「提取数据」与「填表渲染」

```python
from pathlib import Path
from typing import Any

from rp.generators.base import BaseGenerator, GenerateContext, GenerateResult


class Generator(BaseGenerator):
    material_id = "sql_scripts"

    def extract(self, ctx: GenerateContext) -> dict[str, Any]:
        """第一阶段：直接消费 ctx.changed_files 解析 SQL / Entity 变更。"""
        ddl_blocks: list[str] = []
        for f in ctx.changed_files:
            if f.path.endswith(".sql"):
                lines = [txt for _, txt in f.added_lines]
                if lines:
                    ddl_blocks.append(f"-- 来源: {f.path}\n" + "\n".join(lines))
        return {
            "branch": ctx.branch,
            "head_sha": ctx.head_sha[:7],
            "ddl_blocks": ddl_blocks,
        }

    def render(self, ctx: GenerateContext, data: dict[str, Any]) -> GenerateResult:
        """第二阶段：将提取的数据填入模板，写入 ctx.output_dir。"""
        tpl = ctx.template_path.read_text(encoding="utf-8")
        body = "\n\n".join(data["ddl_blocks"]) or "-- 请人工补充本次 SQL"
        content = tpl.replace("{{sql_body}}", body).replace("{{branch}}", data["branch"])

        ctx.output_dir.mkdir(parents=True, exist_ok=True)
        out_file: Path = ctx.output_dir / f"{ctx.material.id}.sql"
        out_file.write_text(content, encoding="utf-8")
        return GenerateResult(
            output_files=[out_file],
            summary=f"已汇总 {len(data['ddl_blocks'])} 处 SQL 变更到 {out_file.name}",
            extracted_data=data,
            auto_complete=True,  # 为 True 时引擎自动将对应 TODO 移入「已完成」区
        )
```

### 方式 B（极简函数式）：直接导出 `extract(ctx)` 与 `render(ctx, data)`

无需写类继承，只需在模块顶层定义 `def extract(ctx)` 和 `def render(ctx, data)` 两个函数即可。

### 方式 C（单函数入口）：直接导出 `generate(ctx)`

适用于不需要拆两阶段的极简脚本；注意 `--dry-run` 模式下适配器会直接跳过执行以保证绝不落盘，如需支持 `--dry-run` 数据预览请使用方式 A 或 B。

## 四、扩展 Excel（`.xlsx`）与 Word（`.docx`）填表脚本

内置的 `generic_office` 生成器已能对 `.xlsx` / `.docx` 模板做与纯文本同款的 `{{key}}` 占位符填充（遍历所有工作表单元格 / 正文与表格段落，保留样式），依赖 `openpyxl` / `python-docx`（离线安装跑技能目录下的 `./install.sh`）。仅当需要专用提取/填写逻辑时才写自定义生成器，可在模块内按需导入 `openpyxl` 或 `python-docx`；若运行环境未安装该包，`rp.py generate` 会自动捕获 `ModuleNotFoundError` 并打印清晰的安装提示。

```python
import openpyxl  # 可选依赖：仅加载本生成器时需要
from rp.generators.base import BaseGenerator, GenerateContext, GenerateResult


class Generator(BaseGenerator):
    material_id = "config_center"

    def extract(self, ctx: GenerateContext) -> dict:
        rows = []
        for f in ctx.changed_files:
            if f.path.endswith((".yml", ".yaml", ".properties")):
                for ln, txt in f.added_lines:
                    if ":" in txt or "=" in txt:
                        rows.append({"file": f.path, "line": ln, "raw": txt.strip()})
        return {"rows": rows}

    def render(self, ctx: GenerateContext, data: dict) -> GenerateResult:
        wb = openpyxl.load_workbook(ctx.template_path)
        ws = wb.active
        for row in data["rows"]:
            ws.append([row["file"], row["line"], row["raw"]])
        ctx.output_dir.mkdir(parents=True, exist_ok=True)
        out = ctx.output_dir / f"{ctx.material.id}.xlsx"
        wb.save(out)
        return GenerateResult(
            output_files=[out],
            summary=f"已写入 {len(data['rows'])} 条配置变更到 {out.name}",
            extracted_data=data,
            auto_complete=True,
        )
```

## 五、`GenerateContext` 可用字段一览

| 字段 | 类型 | 说明 |
|---|---|---|
| `repo` | `Path` | 目标 Git 仓库根目录 |
| `branch` | `str` | 当前分支名 |
| `base_ref` / `base_sha` / `head_sha` | `str` | 对比基线与当前提交 SHA |
| `material` | `MaterialRule` | 合并后的物料规则对象 |
| `item_state` | `dict` | 台账中该物料的命中原因、命中文件与正则片段 |
| `changed_files` | `list[ChangedFile]` | 本次 diff 全部文件的结构化增删行与行号（无需插件自己调 git） |
| `template_path` | `Path` | 解析到的模板文件绝对路径 |
| `output_dir` | `Path` | 输出目录绝对路径 |
| `dry_run` | `bool` | 是否为预览模式（`--dry-run` 时 `BaseGenerator.run` 自动跳过 `render`） |

## 六、调试生成器

```bash
# 仅跑 extract 预览提取出的结构化 JSON，不写文件也不改 TODO 状态
python3 <skill>/scripts/rp.py generate <id> --dry-run --json --repo <repo>

# 正式执行生成并自动标记 TODO 完成
python3 <skill>/scripts/rp.py generate <id> --repo <repo>

# 仅生成产物，暂不自动勾选 TODO
python3 <skill>/scripts/rp.py generate <id> --no-auto-done --repo <repo>
```
