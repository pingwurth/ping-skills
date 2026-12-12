"""generic_office 生成器（xlsx/docx 模板填充）单测。

依赖 openpyxl / python-docx 时才会跑（缺库时整文件 skip 并明示原因，绝不静默通过）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from rp.generators import resolve_generator
from rp.generators.base import GenerateContext
from rp.generators.generic_office import DocxGenerator, XlsxGenerator
from rp.gitdiff import ChangedFile
from rp.rules import MaterialRule
from rp.templates import TemplateMatch

openpyxl = pytest.importorskip("openpyxl", reason="离线包未安装 openpyxl")
docx_mod = pytest.importorskip("docx", reason="离线包未安装 python-docx")


def _ctx(tmp_path: Path, tpl: Path, out_dir: Path) -> GenerateContext:
    return GenerateContext(
        repo=tmp_path,
        branch="feat/x",
        base_ref="main",
        base_sha="a" * 40,
        head_sha="b" * 40,
        material=MaterialRule(id="release_note", name="发布说明", format="xlsx"),
        item_state={"matched_files": ["src/a.py"], "reasons": ["r1"]},
        changed_files=[ChangedFile(path="src/a.py", status="M", added_count=3, removed_count=1)],
        template_path=tpl,
        output_dir=out_dir,
    )


def _make_xlsx_template(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "分支：{{branch}}"
    ws["B2"] = "未命中占位符 {{unknown_key}} 原样保留"
    wb.save(path)


def _make_docx_template(path: Path) -> None:
    doc = docx_mod.Document()
    doc.add_paragraph("分支：{{branch}}")
    table = doc.add_table(rows=1, cols=1)
    table.rows[0].cells[0].text = "物料：{{material_name}}"
    doc.save(str(path))


def test_xlsx_generator_fills_cells(tmp_path: Path) -> None:
    tpl = tmp_path / "release_note.xlsx"
    out_dir = tmp_path / "out"
    _make_xlsx_template(tpl)

    result = XlsxGenerator().run(_ctx(tmp_path, tpl, out_dir))

    assert result.auto_complete and result.output_files
    out = result.output_files[0]
    assert out.name == "release_note.xlsx" and out.is_file()
    ws = openpyxl.load_workbook(out).active
    assert ws["A1"].value == "分支：feat/x"  # 命中的被替换
    assert ws["B2"].value == "未命中占位符 {{unknown_key}} 原样保留"
    assert "{{" not in str(result.summary)


def test_docx_generator_fills_paragraphs_and_tables(tmp_path: Path) -> None:
    tpl = tmp_path / "release_note.docx"
    out_dir = tmp_path / "out"
    _make_docx_template(tpl)

    result = DocxGenerator().run(_ctx(tmp_path, tpl, out_dir))

    out = result.output_files[0]
    assert out.name == "release_note.docx" and out.is_file()
    doc = docx_mod.Document(str(out))
    assert "分支：feat/x" in doc.paragraphs[0].text
    assert doc.tables[0].rows[0].cells[0].text == "物料：发布说明"


def test_resolve_generator_dispatches_by_suffix(tmp_path: Path) -> None:
    mat = MaterialRule(id="release_note", name="发布说明", format="xlsx")
    for suffix, cls in ((".xlsx", XlsxGenerator), (".docx", DocxGenerator)):
        tpl = TemplateMatch(
            material_id=mat.id,
            path=tmp_path / f"release_note{suffix}",
            display_path=f".release-prep/templates/release_note{suffix}",
            source="project",
            is_text=False,
        )
        gen, label = resolve_generator(tmp_path, mat, tpl)
        assert isinstance(gen, cls)
        assert label == "builtin:generic_office"


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    tpl = tmp_path / "release_note.xlsx"
    out_dir = tmp_path / "out"
    _make_xlsx_template(tpl)
    ctx = _ctx(tmp_path, tpl, out_dir)
    ctx.dry_run = True

    result = XlsxGenerator().run(ctx)

    assert result.output_files == [] and not result.auto_complete
    assert result.extracted_data["branch"] == "feat/x"
    assert not out_dir.exists() or not any(out_dir.iterdir())
