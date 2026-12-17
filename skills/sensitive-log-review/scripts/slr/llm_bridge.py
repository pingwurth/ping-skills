"""LLM 语义复核桥接：导出待复核包（review-export）与合并仲裁/补漏（merge-llm）。"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from pathlib import Path, PureWindowsPath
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
        except (OSError, ValueError, RuntimeError):     # RuntimeError：LLM 报的路径是指向自己的符号链接，Python 3.12 及以前 resolve() 会抛
            cache[rel_file] = []
    return extract_snippet(cache[rel_file], line, line)


_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _sanitize(value: Any) -> Any:
    """LLM 载荷里的孤立代理字符（JSON 的 \\ud800 转义就能写出来）换成 U+FFFD：原样留下的话，存盘时整份报告都写不出来。"""
    if isinstance(value, str):
        return _SURROGATE_RE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {k: _sanitize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize(v) for v in value]
    return value


def _normalised_path(raw: str, repo_root: Path | None) -> str:
    """LLM 写的路径各种拼法归一：反斜杠、开头的 ./、重复的 / 都去掉，仓库内的绝对路径换成仓库相对路径——
    否则同一个位置几种拼法几个 id，绝对路径还会把扫描机的目录结构带进拿去分享的报告。"""
    rel = re.sub(r"/{2,}", "/", raw.replace("\\", "/").strip())
    windows = re.match(r"[A-Za-z]:/", rel) is not None
    if (rel.startswith("/") or windows) and repo_root is not None:
        try:
            if windows:                            # 盘符开头的路径只在 Windows 上是绝对路径：按纯路径比较，不碰文件系统
                rel = PureWindowsPath(rel).relative_to(PureWindowsPath(str(repo_root))).as_posix()
            else:
                # realpath 而不是 Path.resolve()：路径是指向自己的符号链接时，3.12 及以前的 resolve() 抛 RuntimeError，归一就半途而废了
                rel = Path(os.path.realpath(rel)).relative_to(repo_root.resolve()).as_posix()
        except (ValueError, RuntimeError):
            pass                                   # 仓库外的路径（或者是个解析不了的符号链接）：不替 LLM 改写
    if rel and not rel.startswith("/") and not re.match(r"[A-Za-z]:/", rel):     # 还是绝对路径的（仓库外）不动
        rel = posixpath.normpath(rel)         # 仓库相对路径：开头的 ./、中间的 . 和 .. 段按字面折叠，几种拼法才是同一个位置、同一个 id
        if rel == "." or rel.startswith(".."):
            rel = ""                           # 只有 ./ 或 a/.. 的路径等于没给；爬出仓库的（..、../x.java）同理：调用方按「格式不完整」跳过
    return rel


def merge_llm_results(report: ReportData, llm_payload: dict[str, Any], *, repo_path: Path | None = None) -> tuple[ReportData, int, int]:
    """将 LLM 仲裁与补漏合并到 ReportData，返回 (更新后的 ReportData, 仲裁数, 新增数)。"""
    previous = java_parser.FALLBACK_ENCODINGS
    try:
        return _merge_llm_results(report, llm_payload, repo_path=repo_path)
    finally:
        java_parser.FALLBACK_ENCODINGS = previous      # 进程级状态：用完还原，不漏给同一进程里之后的解码


def _merge_llm_results(
    report: ReportData,
    llm_payload: dict[str, Any],
    *,
    repo_path: Path | None = None,
) -> tuple[ReportData, int, int]:
    llm_payload = _sanitize(llm_payload)
    effective_repo = repo_path
    if effective_repo is None and report.meta.repo_root:
        # repo_root 是可显示名，要换回真实路径；第五轮之前的 findings.json 存的是原始路径、没有 repo_key——
        # 那种路径里字面的 %hh 不能解码（pct%af 会被解成别的字符，指向不存在的目录）
        effective_repo = Path(real_rel(report.meta.repo_root) if report.meta.repo_key else report.meta.repo_root)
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
        reason = str(item.get("reason") or "").strip()
        target.verdict_reason = reason or (target.verdict_reason if verdict == target.verdict else "")   # 没给理由：同一个裁定沿用旧意见，换了裁定才清掉
        target.verdict = verdict
        verdict_count += 1

    added_count = 0
    # 升级前的产物按原始拼法存 LLM 发现的路径、id 也按原始拼法算：路径先归一（id 不变），同一位置躺着的重复才并得掉；
    # 再按「归一后的位置」建一张表，重放时才认得出是同一条
    llm_by_location: dict[tuple[str, int, str], Finding] = {}
    for f in report.findings:
        if f.source == "llm":
            f.file = _normalised_path(f.file, effective_repo)
            llm_by_location[(f.file, f.line, f.symbol)] = f
    for item in llm_payload.get("new_findings") or []:
        if not isinstance(item, dict):
            continue
        rel_file = _normalised_path(str(item.get("file", "")), effective_repo)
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
        prev = by_id.get(new_id) or llm_by_location.get((rel_file, line, symbol))
        if prev is not None:            # 同一份结果合两次、或 payload 里自己重复：不重复计入，先前仲裁过的状态也保留
            prev.file = rel_file        # 旧产物里的原始拼法顺手归一（id 不变）
            if prev.source == "llm" and prev.verdict in ("open", "confirmed") \
                    and SEVERITY_ORDER[severity] < SEVERITY_ORDER.get(prev.severity, 9):
                # 同一位置核实后重报且更严重：采纳更高的级别和它的依据，不能让第一轮的级别一直冻结
                prev.severity = severity
                offered = str(item.get("data_level") or "").strip().upper()
                if offered in VALID_DATA_LEVELS:       # 重报时没带（或带了不合法的）分类就沿用原来的：级别升上去了，JR/T 分类不能被缺省值降成 C2
                    prev.data_level = offered
                prev.reason = str(item.get("reason", prev.reason))
                prev.fix_suggestion = str(item.get("fix_suggestion", prev.fix_suggestion))
                continue
            print(f"警告: 跳过已存在的 LLM 发现: {prev.id} ({rel_file}:{line})", file=sys.stderr)
            continue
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
        by_id[new_id] = llm_by_location[(rel_file, line, symbol)] = report.findings[-1]
        added_count += 1

    report.findings = deduplicate_and_sort(report.findings)
    report.meta.llm_merged = True
    report.meta.gate_status = evaluate_gate(report.findings, report.meta.fail_on, include_llm=True)
    return report, verdict_count, added_count
