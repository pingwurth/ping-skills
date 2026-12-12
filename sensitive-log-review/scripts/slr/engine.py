"""SLR 核心编排引擎：全仓 POJO 索引 → 字段/注解/日志/注释扫描 → 去重排序 → 门禁判定。"""

from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path

from slr.dictionary import load_catalog
from slr.git_diff import (
    get_added_line_numbers,
    get_changed_java_files,
    resolve_default_branch,
    resolve_repo,
)
from slr.java_parser import parse_java_file
from slr.models import (
    SEVERITY_ORDER,
    FailureRecord,
    Finding,
    ReportData,
    ScanMeta,
)
from slr.pojo_config import is_pojo_file, load_pojo_config
from slr.scanners.comment_scan import scan_pojo_comments
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring


def _collect_all_java_files(repo: Path) -> list[str]:
    result: list[str] = []
    repo_resolved = repo.resolve()
    skip = {".git", "target", "build", "node_modules", ".idea", ".gradle"}
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for fn in filenames:
            if fn.endswith(".java"):
                try:
                    rel = Path(dirpath, fn).resolve().relative_to(repo_resolved).as_posix()
                except ValueError:
                    # 跳过指向仓库外部的符号链接，避免中止全量扫描
                    continue
                result.append(rel)
    return sorted(result)


def deduplicate_and_sort(findings: list[Finding]) -> list[Finding]:
    """按 (category, file, line, symbol) 去重：活跃项优先于非活跃项，再按严重度择优。"""
    best: dict[tuple[str, str, int, str], Finding] = {}
    for f in findings:
        key = f.dedup_key
        prev = best.get(key)
        if prev is None:
            best[key] = f
            continue
        f_rank = (0 if f.is_active() else 1, SEVERITY_ORDER.get(f.severity, 9))
        p_rank = (0 if prev.is_active() else 1, SEVERITY_ORDER.get(prev.severity, 9))
        if f_rank < p_rank:
            best[key] = f
    return sorted(
        best.values(),
        key=lambda x: (
            0 if x.is_active() else 1,
            SEVERITY_ORDER.get(x.severity, 9),
            x.file,
            x.line,
            x.rule_id,
        ),
    )


def evaluate_gate(findings: list[Finding], fail_on: list[str], *, include_llm: bool = False) -> str:
    """根据活跃发现与 --fail-on 规则计算门禁状态：BLOCKED / WARN / PASS。"""
    fail_set = {s.strip().upper() for s in fail_on if s.strip()}
    active = [f for f in findings if f.is_active() and (include_llm or f.source == "rule")]
    if any(f.severity.upper() in fail_set for f in active):
        return "BLOCKED"
    if active:
        return "WARN"
    return "PASS"


def run_scan(
    repo_path: Path,
    *,
    branch: str | None = None,
    full_scan: bool = False,
    fail_on: list[str] | None = None,
    skip_comments: bool = False,
) -> ReportData:
    t0 = time.monotonic()
    repo = resolve_repo(repo_path)
    fail_levels = fail_on if fail_on is not None else ["P0", "P1"]

    if full_scan:
        base_ref = branch or "FULL_SCAN"
        java_files = _collect_all_java_files(repo)
        untracked_set: set[str] = set()
        added_lines_map: dict[str, set[int]] | None = None
        mode = "full"
    else:
        base_ref = resolve_default_branch(repo, branch)
        java_files, untracked_set = get_changed_java_files(repo, base_ref)
        added_lines_map = get_added_line_numbers(repo, base_ref)
        mode = "diff"

    catalog = load_catalog()
    log_cfg = load_log_config()
    pojo_dirs, pojo_suffixes = load_pojo_config()

    pojo_files = [
        rel for rel in java_files
        if is_pojo_file(repo / rel, repo, pojo_dirs, pojo_suffixes)
    ]
    changed_pojo_set = set(pojo_files)

    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    pojo_sensitive_index: dict[str, set[str]] = {}
    pojo_summaries: list[dict] = []

    def _file_added_lines(rel: str) -> set[int] | None:
        if added_lines_map is None or rel in untracked_set:
            return None
        # 纯重命名/复制不在 added_lines_map 中 → 返回空集合（不重报存量代码）
        return added_lines_map.get(rel, set())

    # 1. 变更 POJO 字段 + @ToString 扫描
    for rel in pojo_files:
        abs_path = repo / rel
        if not abs_path.is_file():
            continue
        try:
            source, classes = parse_java_file(abs_path)
        except OSError as exc:
            failures.append(FailureRecord("pojo_parse", rel, str(exc)))
            continue
        lines = source.splitlines()
        file_added = _file_added_lines(rel)

        f_findings, sens_map, summaries = scan_pojo_fields(rel, lines, classes, catalog, file_added)
        findings.extend(f_findings)
        for cname, sfields in sens_map.items():
            pojo_sensitive_index.setdefault(cname, set()).update(sfields)
        pojo_summaries.extend(summaries)

        # 仅当该 POJO 有真实新增行（或全量/未跟踪）时才检查 @ToString
        if file_added is None or len(file_added) > 0:
            findings.extend(scan_tostring(rel, lines, classes, catalog, sens_map))

    # 1b. diff 模式下补充索引仓库内未变更 POJO，确保 LOG_WHOLE_POJO 联动生效
    if mode == "diff" and java_files:
        for rel in _collect_all_java_files(repo):
            if rel in changed_pojo_set:
                continue
            if not is_pojo_file(repo / rel, repo, pojo_dirs, pojo_suffixes):
                continue
            abs_path = repo / rel
            if not abs_path.is_file():
                continue
            try:
                source, classes = parse_java_file(abs_path)
            except OSError:
                continue
            _, sens_map, _ = scan_pojo_fields(rel, source.splitlines(), classes, catalog, added_lines=set())
            for cname, sfields in sens_map.items():
                pojo_sensitive_index.setdefault(cname, set()).update(sfields)

    # 2. 日志扫描（全部变更 Java 文件）
    for rel in java_files:
        abs_path = repo / rel
        if not abs_path.is_file():
            continue
        try:
            source = abs_path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            failures.append(FailureRecord("log_scan", rel, str(exc)))
            continue
        findings.extend(scan_logs(rel, source, catalog, log_cfg, pojo_sensitive_index, _file_added_lines(rel)))

    # 3. Checkstyle POJO 注释检查（过滤掉纯重命名无新增行的 POJO）
    comment_targets = [rel for rel in pojo_files if _file_added_lines(rel) is None or len(_file_added_lines(rel) or set()) > 0]
    if not skip_comments and comment_targets:
        c_findings, c_failures = scan_pojo_comments(repo, comment_targets, added_lines_map)
        findings.extend(c_findings)
        failures.extend(c_failures)

    findings = deduplicate_and_sort(findings)
    gate_status = evaluate_gate(findings, fail_levels)
    duration_ms = int((time.monotonic() - t0) * 1000)

    meta = ScanMeta(
        repo=repo.name,
        branch=base_ref,
        mode=mode,
        timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        duration_ms=duration_ms,
        scanned_java_files=len(java_files),
        scanned_pojo_files=len(pojo_files),
        fail_on=fail_levels,
        gate_status=gate_status,
    )
    return ReportData(meta=meta, findings=findings, failures=failures, pojo_summaries=pojo_summaries)
