"""通用纯文本模板填充生成器（开箱支持 .md / .sql / .txt / .csv / .yml 等模板）。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..common import atomic_write_text, now_iso, safe_path_under
from .base import BaseGenerator, GenerateContext, GenerateResult

PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")


def render_placeholders(template_text: str, mapping: dict[str, Any]) -> str:
    """安全替换 {{key}} 占位符；未命中键原样保留，不受大括号语法干扰。"""

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in mapping:
            val = mapping[key]
            if isinstance(val, list):
                return ", ".join(str(x) for x in val)
            return str(val)
        return match.group(0)

    return PLACEHOLDER_RE.sub(_replace, template_text)


class GenericTextGenerator(BaseGenerator):
    """无需编写专用脚本即可对纯文本模板做确定性变量填充。"""

    material_id = "*"

    def extract(self, ctx: GenerateContext) -> dict[str, Any]:
        matched_set = set(ctx.item_state.get("matched_files") or [])
        relevant = [f for f in ctx.changed_files if f.path in matched_set] if matched_set else ctx.changed_files

        file_lines = [
            f"- [{f.status}] {f.path} (+{f.added_count}/-{f.removed_count})"
            for f in relevant
        ]
        snippets = ctx.item_state.get("snippets") or []
        ev_lines = [
            f"- {s['path']}:{s['line']} ({s['sign']}) {s['text']}"
            for s in snippets
        ]
        reasons = ctx.item_state.get("reasons") or []

        return {
            "branch": ctx.branch,
            "base_ref": ctx.base_ref,
            "base_sha": ctx.base_sha[:7],
            "head_sha": ctx.head_sha[:7],
            "generated_at": now_iso(),
            "material_id": ctx.material.id,
            "material_name": ctx.material.name,
            "category": ctx.material.category,
            "format": ctx.material.format,
            "owner_hint": ctx.material.owner_hint,
            "reasons": "\n".join(f"- {r}" for r in reasons) if reasons else "- （无）",
            "changed_files": "\n".join(file_lines) if file_lines else "- （无变更文件）",
            "evidence_lines": "\n".join(ev_lines) if ev_lines else "- （无代码行级证据）",
            "changed_file_list": [f.path for f in relevant],
        }

    def render(self, ctx: GenerateContext, data: dict[str, Any]) -> GenerateResult:
        tpl_text = ctx.template_path.read_text(encoding="utf-8")
        rendered = render_placeholders(tpl_text, data)

        out_name = f"{ctx.material.id}{ctx.template_path.suffix}"
        out_path: Path = safe_path_under(ctx.output_dir, out_name, "生成物输出路径")
        atomic_write_text(out_path, rendered)
        return GenerateResult(
            output_files=[out_path],
            summary=f"已使用文本模板 {ctx.template_path.name} 生成 {out_path.name}",
            extracted_data=data,
            auto_complete=True,
        )
