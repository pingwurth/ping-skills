"""LLM 语义复核桥接：导出待复核包（review-export）与合并仲裁/补漏（merge-llm）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from slr import java_parser
from slr.git_diff import real_rel
from slr.engine import deduplicate_and_sort, evaluate_gate
from slr.java_parser import read_java_text
from slr.models import (
    SEVERITY_ORDER,
    VALID_CATEGORIES,
    VALID_DATA_LEVELS,
    VALID_SEVERITIES,
    VALID_VERDICTS,
    Finding,
    ReportData,
    atomic_write_text,
    extract_snippet,
    make_finding_id,
    split_lines,
)

MAX_POJO_SUMMARIES = 50
MAX_ADJUDICATE = 100
_HIGH_CONF_ADJUDICABLE_RULES = frozenset({
    "LOG_SENSITIVE_VAR", "LOG_JSON_SERIALIZE", "FIELD_SENSITIVE",
    "TOSTRING_SENSITIVE_FIELD", "TOSTRING_MISSING",      # 阻断门禁的 @ToString 发现同样要有仲裁路径
})


def export_review_bundle(report: ReportData, out_path: Path) -> dict[str, Any]:
    """导出紧凑的 LLM 待复核包：高危阻断项 + 低/中置信语义项（排除机械 P2 项）+ 变更 POJO 摘要。"""
    raw_cands = [
        f for f in report.findings
        if (f.source == "rule" or f.rule_id == "LLM_SEMANTIC")      # LLM 补的发现同样要有仲裁出口
        and f.verdict == "open"
        and not (f.severity == "P2" and f.rule_id in ("TOSTRING_MISSING", "POJO_MISSING_COMMENT"))
        and (
            f.confidence in ("low", "medium")
            or (f.severity in ("P0", "P1") and f.rule_id in _HIGH_CONF_ADJUDICABLE_RULES)
        )
    ]
    raw_cands.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.file, f.line, f.rule_id))
    adjudicate_total = len(raw_cands)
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
        for f in raw_cands[:MAX_ADJUDICATE]
    ]
    total_pojos = len(report.pojo_summaries)
    truncated = max(0, total_pojos - MAX_POJO_SUMMARIES)
    bundle = {
        "repo": report.meta.repo,
        "branch": report.meta.branch,
        "adjudicate_candidates": adjudicate,
        "adjudicate_total": adjudicate_total,
        "adjudicate_truncated": max(0, adjudicate_total - MAX_ADJUDICATE),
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
                    "category": "field|log|tostring|comment",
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
    atomic_write_text(out_path, json.dumps(bundle, ensure_ascii=False, indent=2))
    return bundle


def _parse_positive_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        n = int(val)
    except (ValueError, TypeError):
        return None
    return n if n >= 1 else None


def _load_snippet_for_llm(repo_root: Path | None, rel_file: str, line: int, cache: dict[str, list[str]]) -> list[dict[str, Any]]:
    if repo_root is None or not repo_root.is_dir():
        return []
    if rel_file not in cache:
        try:
            root_resolved = repo_root.resolve()
            target = (root_resolved / real_rel(rel_file)).resolve()      # rel_file 是可显示名：非 UTF-8 文件名要先换回真实路径
            target.relative_to(root_resolved)
            cache[rel_file] = split_lines(read_java_text(target)) if target.is_file() else []
        except (OSError, ValueError):
            cache[rel_file] = []
    return extract_snippet(cache[rel_file], line, line)


def merge_llm_results(
    report: ReportData,
    llm_payload: dict[str, Any],
    *,
    repo_path: Path | None = None,
) -> tuple[ReportData, int, int]:
    """将 LLM 仲裁与补漏合并到 ReportData，返回 (更新后的 ReportData, 仲裁数, 新增数)。"""
    effective_repo = repo_path or (Path(report.meta.repo_root) if report.meta.repo_root else None)
    # merge-llm 是独立进程：按 scan 记下的项目编码读源码片段，否则声明了编码的仓库会解成乱码
    java_parser.FALLBACK_ENCODINGS = tuple(dict.fromkeys((report.meta.source_encoding or "gb18030", "gb18030")))
    file_lines_cache: dict[str, list[str]] = {}
    by_id = {f.id: f for f in report.findings}
    verdict_count = 0
    for item in llm_payload.get("verdicts") or []:       # 显式 null 当空列表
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
    known_ids = {f.id for f in report.findings}
    for item in llm_payload.get("new_findings") or []:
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
        data_level = str(item.get("data_level", "C2")).upper()
        if data_level not in VALID_DATA_LEVELS:        # LLM 输出不可信：不合法的级别回落到 C2
            data_level = "C2"
        snippet = _load_snippet_for_llm(effective_repo, rel_file, line, file_lines_cache)
        new_id = make_finding_id("LLM_SEMANTIC", rel_file, line, symbol)
        if new_id in known_ids:        # 同一份结果合两次、或 payload 里自己重复：不重复计入，先前仲裁过的状态也保留
            prev = by_id.get(new_id)
            if prev is not None and prev.source == "llm" and prev.verdict == "open" \
                    and SEVERITY_ORDER[severity] < SEVERITY_ORDER.get(prev.severity, 9):
                # 同一位置核实后重报且更严重：采纳更高的级别和它的依据，不能让第一轮的级别一直冻结
                prev.severity = severity
                prev.data_level = data_level
                prev.reason = str(item.get("reason", prev.reason))
                prev.fix_suggestion = str(item.get("fix_suggestion", prev.fix_suggestion))
                continue
            print(f"警告: 跳过已存在的 LLM 发现: {new_id} ({rel_file}:{line})", file=sys.stderr)
            continue
        known_ids.add(new_id)
        report.findings.append(
            Finding(
                id=new_id,
                rule_id="LLM_SEMANTIC",
                category=category,
                severity=severity,
                data_level=data_level,
                data_category=str(item.get("data_category", "LLM 语义识别")),
                confidence="medium",
                file=rel_file,
                line=line,
                end_line=line,
                symbol=symbol,
                reason=str(item.get("reason", "LLM 语义复核发现敏感字段")),
                fix_suggestion=str(item.get("fix_suggestion", "请核实该字段并采取脱敏或 @ToString 白名单防护。")),
                snippet=snippet,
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
