"""LLM 语义复核桥接：导出待复核包（review-export）与合并仲裁/补漏（merge-llm）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from slr.engine import deduplicate_and_sort, evaluate_gate
from slr.models import (
    VALID_CATEGORIES,
    VALID_SEVERITIES,
    VALID_VERDICTS,
    Finding,
    ReportData,
    make_finding_id,
)

MAX_POJO_SUMMARIES = 50


def export_review_bundle(report: ReportData, out_path: Path) -> dict[str, Any]:
    """导出紧凑的 LLM 待复核包：低/中置信待仲裁项 + 变更 POJO 字段与注释摘要。"""
    adjudicate = [
        {
            "id": f.id,
            "rule_id": f.rule_id,
            "severity": f.severity,
            "confidence": f.confidence,
            "file": f.file,
            "line": f.line,
            "symbol": f.symbol,
            "reason": f.reason,
            "snippet": f.snippet,
        }
        for f in report.findings
        if f.source == "rule" and f.verdict == "open" and f.confidence in ("low", "medium")
    ]
    total_pojos = len(report.pojo_summaries)
    truncated = max(0, total_pojos - MAX_POJO_SUMMARIES)
    bundle = {
        "repo": report.meta.repo,
        "branch": report.meta.branch,
        "adjudicate_candidates": adjudicate,
        "pojo_summaries": report.pojo_summaries[:MAX_POJO_SUMMARIES],
        "pojo_summaries_total": total_pojos,
        "pojo_summaries_truncated": truncated,
        "expected_output_schema": {
            "verdicts": [
                {"id": "SLR-...", "verdict": "confirmed|false_positive", "reason": "简短中文依据"}
            ],
            "new_findings": [
                {
                    "file": "相对路径.java",
                    "line": 12,
                    "symbol": "ClassName.fieldName",
                    "severity": "P0|P1|P2",
                    "data_level": "C3|C2|C1",
                    "data_category": "JR/T 0171 数据子类",
                    "reason": "判定依据（如拼音命名+注释语义）",
                    "fix_suggestion": "修复建议",
                }
            ],
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    return bundle


def _parse_positive_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        n = int(val)
    except (ValueError, TypeError):
        return None
    return n if n >= 1 else None


def merge_llm_results(report: ReportData, llm_payload: dict[str, Any]) -> tuple[ReportData, int, int]:
    """将 LLM 仲裁与补漏合并到 ReportData，返回 (更新后的 ReportData, 仲裁数, 新增数)。"""
    by_id = {f.id: f for f in report.findings}
    verdict_count = 0
    for item in llm_payload.get("verdicts", []):
        if not isinstance(item, dict):
            continue
        fid = str(item.get("id", "")).strip()
        verdict = str(item.get("verdict", "")).strip()
        if fid not in by_id:
            print(f"警告: 忽略未知的 finding id: {fid!r}", file=sys.stderr)
            continue
        if verdict not in VALID_VERDICTS:
            print(f"警告: 忽略非法 verdict {verdict!r} (id={fid})", file=sys.stderr)
            continue
        target = by_id[fid]
        target.verdict = verdict
        target.verdict_reason = str(item.get("reason", "")).strip()
        verdict_count += 1

    added_count = 0
    for item in llm_payload.get("new_findings", []):
        if not isinstance(item, dict):
            continue
        rel_file = str(item.get("file", "")).replace("\\", "/").strip()
        line = _parse_positive_int(item.get("line"))
        symbol = str(item.get("symbol", "")).strip()
        if not rel_file or line is None or not symbol:
            print(f"警告: 跳过格式不完整的 LLM 发现: {item!r}", file=sys.stderr)
            continue
        severity = str(item.get("severity", "P1")).upper()
        if severity not in VALID_SEVERITIES:
            severity = "P1"
        category = str(item.get("category", "field")).lower()
        if category not in VALID_CATEGORIES:
            category = "field"
        report.findings.append(
            Finding(
                id=make_finding_id("LLM_SEMANTIC", rel_file, line, symbol),
                rule_id="LLM_SEMANTIC",
                category=category,
                severity=severity,
                data_level=str(item.get("data_level", "C2")).upper(),
                data_category=str(item.get("data_category", "LLM 语义识别")),
                confidence="medium",
                file=rel_file,
                line=line,
                end_line=line,
                symbol=symbol,
                reason=str(item.get("reason", "LLM 语义复核发现敏感字段")),
                fix_suggestion=str(item.get("fix_suggestion", "请核实该字段并采取脱敏或 @ToString 白名单防护。")),
                evidence=str(item.get("evidence", "LLM semantic review")),
                source="llm",
                verdict="open",
            )
        )
        added_count += 1

    report.findings = deduplicate_and_sort(report.findings)
    report.meta.llm_merged = True
    report.meta.gate_status = evaluate_gate(report.findings, report.meta.fail_on, include_llm=True)
    return report, verdict_count, added_count
