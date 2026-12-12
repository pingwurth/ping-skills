"""投产物料生成器插件基类与数据契约。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..gitdiff import ChangedFile
from ..rules import MaterialRule


@dataclass
class GenerateContext:
    """传递给生成器脚本的确定性上下文（由核心引擎准备，插件只读消费）。"""

    repo: Path
    branch: str
    base_ref: str
    base_sha: str
    head_sha: str
    material: MaterialRule
    item_state: dict[str, Any]
    changed_files: list[ChangedFile]
    template_path: Path
    output_dir: Path
    dry_run: bool = False
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class GenerateResult:
    """生成器产出结果。"""

    output_files: list[Path]
    summary: str
    extracted_data: dict[str, Any] = field(default_factory=dict)
    auto_complete: bool = True


class BaseGenerator:
    """
    自定义物料生成器基类。

    扩展方式（放到 `<repo>/.release-prep/generators/<material_id>.py`）：
    1. 继承 BaseGenerator 并实现 extract(ctx) 与 render(ctx, data)；
    2. 或仅在模块内定义顶层函数 extract(ctx) 与 render(ctx, data)。
    """

    material_id: str = ""

    def extract(self, ctx: GenerateContext) -> dict[str, Any]:
        """第一阶段：解析代码/diff，提取待填入模板的结构化数据。"""
        raise NotImplementedError("子类必须实现 extract(ctx)")

    def render(self, ctx: GenerateContext, data: dict[str, Any]) -> GenerateResult:
        """第二阶段：将提取的数据填入模板文件并写入 output_dir。"""
        raise NotImplementedError("子类必须实现 render(ctx, data)")

    def run(self, ctx: GenerateContext) -> GenerateResult:
        data = self.extract(ctx)
        if ctx.dry_run:
            return GenerateResult(
                output_files=[],
                summary="dry-run 模式：仅完成数据提取，未写入目标文件",
                extracted_data=data,
                auto_complete=False,
            )
        return self.render(ctx, data)
