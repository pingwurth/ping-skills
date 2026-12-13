"""LLM 语义复核与误报仲裁桥接（review-export / merge-llm）。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from psr.config import REVIEW_RUBRIC_FILE, build_config
from psr.engine import deduplicate_and_sort, evaluate_gate
from psr.models import (
    VALID_CATEGORIES,
    VALID_SEVERITIES,
    VALID_VERDICTS,
    Finding,
    ReportData,
    extract_snippet,
    make_finding_id,
)
from psr.parser import split_lines_lf

_LLM_RULE_ID_RE = re.compile(r"^LLM_[A-Z0-9_]{2,48}$")

MAX_ADJUDICATE = 100
MAX_HOTSPOTS = 50
_ADJUDICABLE_HIGH_CONF_RULES = frozenset({
    "PERF_LOOP_DB_CALL",
    "PERF_LOOP_RPC_CALL",
    "SEC_SQL_INJECTION",
    "SEC_HARDCODED_SECRET",
    "CHG_BREAKING_API",
    "CHG_DDL_LOCK_RISK",
})


def export_review_bundle(report: ReportData, out_path: Path) -> dict[str, Any]:
    """导出给 AI 复核的紧凑待仲裁包：低/中置信发现、P2 启发式发现、可仲裁阻断项与高危热点摘要。"""
    all_candidates: list[dict[str, Any]] = []
    for f in report.findings:
        if not f.is_active():
            continue
        if f.confidence in ("low", "medium") or f.severity == "P2" or f.rule_id in _ADJUDICABLE_HIGH_CONF_RULES:
            all_candidates.append({
                "id": f.id,
                "rule_id": f.rule_id,
                "category": f.category,
                "severity": f.severity,
                "confidence": f.confidence,
                "file": f.file,
                "line": f.line,
                "symbol": f.symbol,
                "reason": f.reason,
                "evidence": f.evidence,
                "snippet": f.snippet,
            })

    adjudicate_total = len(all_candidates)
    adjudicate_slice = all_candidates[:MAX_ADJUDICATE]
    hotspot_total = len(report.hotspot_summaries)
    hotspot_slice = report.hotspot_summaries[:MAX_HOTSPOTS]

    bundle = {
        "meta": {
            "repo": report.meta.repo,
            "branch": report.meta.branch,
            "mode": report.meta.mode,
            "fail_on": report.meta.fail_on,
            "rubric_doc": str(REVIEW_RUBRIC_FILE),
        },
        "instructions": (
            "请对照 review-rubric.md：1) 对 adjudicate_candidates 逐条给出 verdict "
            "(confirmed/false_positive/waived)、reason，以及需要升降级时的可选 severity (P0/P1/P2)；"
            "2) 结合 hotspot_summaries 检查静态规则难以覆盖的水平越权 IDOR、跨方法 N+1、长事务与 DDL 回滚缺口，"
            "将确认的真实风险写入 new_findings（须提供精确 file/line/symbol，禁止编造）。"
        ),
        "adjudicate_total": adjudicate_total,
        "adjudicate_truncated": max(0, adjudicate_total - len(adjudicate_slice)),
        "adjudicate_candidates": adjudicate_slice,
        "hotspot_total": hotspot_total,
        "hotspot_truncated": max(0, hotspot_total - len(hotspot_slice)),
        "hotspot_summaries": hotspot_slice,
        "expected_output_schema": {
            "verdicts": [
                {"id": "PSR-...", "verdict": "confirmed|false_positive|waived", "severity": "P0|P1|P2 (可选)", "reason": "简短中文依据"}
            ],
            "new_findings": [
                {
                    "category": "perf|security|change",
                    "rule_id": "LLM_SEMANTIC",
                    "severity": "P0|P1|P2",
                    "file": "相对路径",
                    "line": 42,
                    "symbol": "符号或方法名",
                    "reason": "风险说明",
                    "fix_suggestion": "修复建议",
                }
            ],
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_path)
    return bundle


def _parse_line_range(val: Any) -> tuple[int, int] | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return (val, val) if val >= 1 else None
    s = str(val).strip()
    m = re.fullmatch(r"(\d+)(?:\s*[-~]\s*(\d+))?", s)
    if not m:
        return None
    lo = int(m.group(1))
    hi = int(m.group(2)) if m.group(2) else lo
    if lo < 1 or hi < lo:
        return None
    return lo, hi


def _read_repo_lines_safe(
    repo_root: Path | None,
    rel_file: str,
    cache: dict[str, list[str] | None],
) -> list[str] | None:
    """读取仓库内目标文件行列表；文件不存在或越界返回 None。"""
    if repo_root is None or not repo_root.is_dir():
        return None
    if rel_file not in cache:
        try:
            root_res = repo_root.resolve()
            target = (root_res / rel_file).resolve()
            target.relative_to(root_res)
            if not target.is_file():
                cache[rel_file] = None
            else:
                cache[rel_file] = split_lines_lf(target.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, ValueError):
            cache[rel_file] = None
    return cache[rel_file]


def merge_llm_results(
    report: ReportData,
    llm_payload: dict[str, Any],
    *,
    repo_path: Path | None = None,
) -> tuple[ReportData, int, int]:
    """合并 LLM 仲裁结果与新增语义发现，校验证据真实性并重算含 LLM 发现的最终门禁。"""
    if not isinstance(llm_payload, dict):
        raise ValueError("LLM 复核输入必须为 JSON 对象")

    by_id = {f.id: f for f in report.findings}
    verdict_count = 0
    for item in llm_payload.get("verdicts", []) or []:
        if not isinstance(item, dict):
            print(f"警告: 跳过非对象 verdict 条目: {item!r}", file=sys.stderr)
            continue
        fid = str(item.get("id", "")).strip()
        verdict = str(item.get("verdict", "")).strip().lower()
        if fid not in by_id:
            print(f"警告: verdict 中的发现 ID 不存在，已忽略: {fid!r}", file=sys.stderr)
            continue
        if verdict not in VALID_VERDICTS:
            print(f"警告: verdict 状态非法（{verdict!r}），已忽略 ID={fid}", file=sys.stderr)
            continue
        target = by_id[fid]
        target.verdict = verdict
        target.verdict_reason = str(item.get("reason", "")).strip()

        raw_sev = item.get("severity")
        if raw_sev is not None and str(raw_sev).strip():
            sev = str(raw_sev).strip().upper()
            if sev in VALID_SEVERITIES:
                target.severity = sev
            else:
                print(f"警告: verdict[{fid}] 的 severity 非法（{raw_sev!r}），保持原级别 {target.severity}", file=sys.stderr)
        verdict_count += 1

    effective_repo = repo_path or (Path(report.meta.repo_root) if report.meta.repo_root else None)
    repo_available = effective_repo is not None and effective_repo.is_dir()
    try:
        cfg = build_config(effective_repo if repo_available else None)
    except Exception:
        cfg = build_config()

    file_cache: dict[str, list[str] | None] = {}
    added_count = 0

    for item in llm_payload.get("new_findings", []) or []:
        if not isinstance(item, dict):
            print(f"警告: 跳过非对象 new_finding 条目: {item!r}", file=sys.stderr)
            continue
        rel_file = str(item.get("file", "")).replace("\\", "/").strip().lstrip("/")
        lrange = _parse_line_range(item.get("line"))
        symbol = str(item.get("symbol", "")).strip()
        if not rel_file or lrange is None or not symbol or ".." in Path(rel_file).parts:
            print(f"警告: 跳过格式不完整或路径非法的 LLM 发现: {item!r}", file=sys.stderr)
            continue

        start_line, end_line = lrange
        # 当目标仓库可访问时，强制校验文件真实存在且行号不越界，阻断幻觉位置
        snippet: list[dict[str, Any]] = []
        if repo_available:
            file_lines = _read_repo_lines_safe(effective_repo, rel_file, file_cache)
            if file_lines is None:
                print(f"警告: 跳过文件不存在或越界的 LLM 发现: {rel_file}:{start_line}", file=sys.stderr)
                continue
            if start_line > len(file_lines):
                print(
                    f"警告: 跳过行号越界的 LLM 发现: {rel_file}:{start_line}（文件仅 {len(file_lines)} 行）",
                    file=sys.stderr,
                )
                continue
            end_line = min(end_line, len(file_lines))
            snippet = extract_snippet(file_lines, start_line, end_line)

        # 校验 rule_id：仅允许 LLM_* 语义规则或当前已启用的内置规则，防止绕过 disable_rules 或编造规则 ID
        rule_id = str(item.get("rule_id", "LLM_SEMANTIC")).strip() or "LLM_SEMANTIC"
        if not _LLM_RULE_ID_RE.match(rule_id):
            if rule_id not in cfg.rules:
                print(f"警告: 跳过未知规则 ID 的 LLM 发现: {rule_id!r}（自定义语义规则请以 LLM_ 开头）", file=sys.stderr)
                continue
            if not cfg.is_enabled(rule_id):
                print(f"警告: 跳过已被项目配置禁用的规则 LLM 发现: {rule_id!r}", file=sys.stderr)
                continue

        raw_sev = item.get("severity")
        sev = str(raw_sev).strip().upper() if raw_sev is not None else ""
        if sev not in VALID_SEVERITIES:
            print(f"警告: LLM 发现缺少或包含非法 severity（{raw_sev!r}），降级为非阻断 P2", file=sys.stderr)
            sev = "P2"
        cat = str(item.get("category", "perf")).strip().lower()
        if cat not in VALID_CATEGORIES:
            print(f"警告: LLM 发现 category 非法（{cat!r}），归入 perf", file=sys.stderr)
            cat = "perf"

        new_fid = make_finding_id(rule_id, rel_file, start_line, symbol)
        new_finding = Finding(
            id=new_fid,
            rule_id=rule_id,
            category=cat,
            severity=sev,
            confidence="medium",
            file=rel_file,
            line=start_line,
            end_line=end_line,
            symbol=symbol,
            reason=str(item.get("reason", "LLM 语义复核发现风险")).strip(),
            fix_suggestion=str(item.get("fix_suggestion", "请结合业务与架构上下文进行整改")).strip(),
            snippet=snippet,
            evidence="LLM 语义复核新增",
            source="llm",
            verdict="confirmed",
            verdict_reason="LLM 语义复核确认",
        )
        # 重复执行 merge-llm 时用新条目替换同 ID / 同 dedup_key 的旧 LLM 发现，支持纠偏或降级
        report.findings = [
            existing for existing in report.findings
            if not (existing.source == "llm" and (existing.id == new_fid or existing.dedup_key == new_finding.dedup_key))
        ]
        report.findings.append(new_finding)
        added_count += 1

    report.findings = deduplicate_and_sort(report.findings)
    report.meta.llm_merged = True
    report.meta.gate_status = evaluate_gate(report.findings, report.meta.fail_on, include_llm=True)
    return report, verdict_count, added_count
