"""xlsx / docx 模板填充生成器（可选依赖 openpyxl / python-docx，仅 render 时才导入）。

与 generic_text 同一套 {{key}} 占位符与提取数据；缺库时报可控错误并指向离线安装。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..common import RpError, safe_path_under
from .base import BaseGenerator, GenerateContext, GenerateResult
from .generic_text import GenericTextGenerator, render_placeholders

# 模板后缀 → 生成器类；resolve_generator 按实际模板文件后缀分发（见 generators/__init__.py）
OFFICE_GENERATORS: dict[str, type["BaseGenerator"]] = {}


def _require(mod_name: str):
    try:
        return __import__(mod_name)
    except ModuleNotFoundError:
        raise RpError(
            f"生成 office 物料缺少可选依赖 '{mod_name}'",
            f"离线安装：运行技能目录下的 ./install.sh（吃 vendor/ 里的 wheel，不联网）；"
            f"或 pip install {mod_name} 后重试",
        ) from None


def _atomic_save(path: Path, save_fn) -> None:
    """office 库只会写整个文件：先写同目录临时文件再 os.replace，避免半截产物。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp-{os.getpid()}"
    try:
        save_fn(tmp)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


class XlsxGenerator(GenericTextGenerator):
    """遍历所有工作表的所有单元格做 {{key}} 填充，保留其余内容与样式。"""

    material_id = "*"

    def render(self, ctx: GenerateContext, data: dict[str, Any]) -> GenerateResult:
        openpyxl = _require("openpyxl")
        try:
            wb = openpyxl.load_workbook(ctx.template_path)
        except Exception as exc:
            raise RpError(
                f"无法解析 xlsx 模板 {ctx.template_path.name}: {exc}",
                "请确认模板是合法的 .xlsx 文件（不是 .xls、CSV 改名或损坏文件）",
            ) from exc
        hits = 0
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str):
                        rendered = render_placeholders(cell.value, data)
                        if rendered != cell.value:
                            cell.value = rendered
                            hits += 1
        out_path = safe_path_under(ctx.output_dir, f"{ctx.material.id}{ctx.template_path.suffix}", "生成物输出路径")
        _atomic_save(out_path, wb.save)

        return GenerateResult(
            output_files=[out_path],
            summary=f"已使用 xlsx 模板 {ctx.template_path.name} 填充 {hits} 个单元格，生成 {out_path.name}",
            extracted_data=data,
            auto_complete=True,
        )


class DocxGenerator(GenericTextGenerator):
    """遍历正文与表格的段落 run 做 {{key}} 填充，保留样式。"""

    material_id = "*"

    def render(self, ctx: GenerateContext, data: dict[str, Any]) -> GenerateResult:
        docx = _require("docx")
        try:
            doc = docx.Document(str(ctx.template_path))
        except Exception as exc:
            raise RpError(
                f"无法解析 docx 模板 {ctx.template_path.name}: {exc}",
                "请确认模板是合法的 .docx 文件（不是 .doc 或损坏文件）",
            ) from exc
        hits = 0
        # shortcut: 占位符被 Word 拆进多个 run 时不替换（重新在模板里连续输入即可），不值得做跨 run 合并
        paragraphs = list(doc.paragraphs)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    paragraphs.extend(cell.paragraphs)
        for para in paragraphs:
            for run in para.runs:
                if "{{" in run.text:
                    rendered = render_placeholders(run.text, data)
                    if rendered != run.text:
                        run.text = rendered
                        hits += 1
        out_path = safe_path_under(ctx.output_dir, f"{ctx.material.id}{ctx.template_path.suffix}", "生成物输出路径")
        _atomic_save(out_path, lambda p: doc.save(str(p)))

        return GenerateResult(
            output_files=[out_path],
            summary=f"已使用 docx 模板 {ctx.template_path.name} 填充 {hits} 处，生成 {out_path.name}",
            extracted_data=data,
            auto_complete=True,
        )


OFFICE_GENERATORS[".xlsx"] = XlsxGenerator
OFFICE_GENERATORS[".docx"] = DocxGenerator
