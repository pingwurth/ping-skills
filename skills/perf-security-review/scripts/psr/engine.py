"""性能 / SQL / 安全 / 变更风险统一扫描编排引擎。"""

from __future__ import annotations

import fnmatch
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from psr.config import build_config, has_severity_override, load_project_config
from psr.git_diff import (
    collect_all_scannable_files,
    collect_diff,
    is_test_file,
    read_file_at_ref,
    resolve_default_branch,
    resolve_repo,
)
from psr.models import (
    SEVERITY_ORDER,
    FailureRecord,
    Finding,
    ReportData,
    ScanMeta,
)
from psr.parser import parse_java_source
from psr.scanners.change_scan import (
    scan_java_breaking_api,
    scan_mybatis_xml_change_risks,
    scan_sql_change_risks,
)
from psr.scanners.perf_scan import (
    scan_java_perf,
    scan_mybatis_xml_perf,
    scan_sql_perf,
)
from psr.scanners.security_scan import (
    scan_java_security,
    scan_js_ts_security,
    scan_mybatis_xml_security,
    scan_python_security,
    scan_secrets,
)

_IS_MYBATIS_XML_RE = re.compile(r"<mapper\b|mybatis\.org/dtd", re.IGNORECASE)
_MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB，跳过超大生成文件防止卡死


def _is_excluded_path(rel_path: str, patterns: tuple[str, ...]) -> bool:
    norm = rel_path.replace("\\", "/")
    for pat in patterns:
        p = pat.replace("\\", "/").strip()
        if not p:
            continue
        if fnmatch.fnmatch(norm, p) or fnmatch.fnmatch("/" + norm, p):
            return True
        if p.endswith("/") and norm.startswith(p):
            return True
        if "/" not in p and p in norm.split("/"):
            return True
    return False


def _file_kind(rel_path: str) -> str:
    name = rel_path.rsplit("/", 1)[-1].lower()
    if name == ".env" or name.startswith(".env."):
        return "config"
    suf = Path(name).suffix.lower()
    if suf == ".java":
        return "java"
    if suf == ".xml":
        return "xml"
    if suf == ".sql":
        return "sql"
    if suf == ".py":
        return "python"
    if suf in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        return "js_ts"
    return "config"


def deduplicate_and_sort(findings: list[Finding]) -> list[Finding]:
    """按 dedup_key 去重（活跃发现优先于误报/豁免，同活跃态取更高严重度），再按严重度/文件/行号排序；已仲裁项不参与去重。"""
    best: dict[tuple, Finding] = {}
    for f in findings:
        # 已仲裁的发现是审计痕迹，按 id 各自保留，否则会被同位置的 LLM 补漏项挤掉
        key = (f.dedup_key, f.id) if f.verdict_reason else f.dedup_key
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
    """根据活跃发现与 --fail-on 计算门禁状态：BLOCKED / WARN / PASS。"""
    fail_set = {s.strip().upper() for s in fail_on if s.strip()}
    active = [f for f in findings if f.is_active() and (include_llm or f.source == "rule")]
    if any(f.severity.upper() in fail_set for f in active):
        return "BLOCKED"
    if active:
        return "WARN"
    return "PASS"


def _read_text_safe(abs_path: Path) -> str | None:
    if not abs_path.is_file():
        return None
    if abs_path.stat().st_size > _MAX_FILE_BYTES:
        return None
    raw = abs_path.read_bytes()
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8-sig", errors="replace")


def run_scan(
    repo_path: Path,
    *,
    branch: str | None = None,
    full_scan: bool = False,
    fail_on: list[str] | None = None,
    include_tests: bool = False,
    config_path: Path | None = None,
) -> ReportData:
    t0 = time.monotonic()
    repo = resolve_repo(repo_path)
    fail_levels = fail_on if fail_on is not None else ["P0", "P1"]
    proj_raw = load_project_config(repo, config_path)
    cfg = build_config(repo, config_path)

    effective_include_tests = include_tests or bool(cfg.include_tests)
    has_sql_sev_override = has_severity_override(proj_raw, "SEC_SQL_INJECTION")
    has_lock_sev_override = has_severity_override(proj_raw, "CHG_DDL_LOCK_RISK")

    deleted_files: list[str] = []
    renames: dict[str, str] = {}
    diff_base = ""

    if full_scan:
        base_ref = branch or "FULL_SCAN"
        target_files = collect_all_scannable_files(repo)
        untracked_set: set[str] = set()
        added_lines_map: dict[str, set[int]] | None = None
        mode = "full"
    else:
        base_ref = resolve_default_branch(repo, branch)
        diff = collect_diff(repo, base_ref)
        diff_base = diff.diff_base
        target_files = diff.changed_files
        deleted_files = diff.deleted_files
        renames = diff.renames
        untracked_set = diff.untracked_files
        added_lines_map = diff.added_lines_map
        mode = "diff"

    if not effective_include_tests:
        target_files = [rel for rel in target_files if not is_test_file(rel)]
        deleted_files = [rel for rel in deleted_files if not is_test_file(rel)]
    if cfg.exclude_paths:
        target_files = [rel for rel in target_files if not _is_excluded_path(rel, cfg.exclude_paths)]
        deleted_files = [rel for rel in deleted_files if not _is_excluded_path(rel, cfg.exclude_paths)]

    def file_added_lines(rel: str) -> set[int] | None:
        if added_lines_map is None or rel in untracked_set:
            return None
        return added_lines_map.get(rel, set())

    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    hotspots: list[dict[str, Any]] = []
    breakdown: dict[str, int] = {"java": 0, "xml": 0, "sql": 0, "python": 0, "js_ts": 0, "config": 0}

    for rel in target_files:
        abs_path = repo / rel
        try:
            source = _read_text_safe(abs_path)
        except OSError as exc:
            failures.append(FailureRecord("read", rel, str(exc)))
            continue
        if source is None:
            continue

        kind = _file_kind(rel)
        added = file_added_lines(rel)
        has_added = added is None or len(added) > 0

        # 1. diff 模式下对 Java API 契约文件做 base vs head 破坏性对比（纯删除行/重命名也必须检查）
        api_findings: list[Finding] = []
        if mode == "diff" and kind == "java" and rel not in untracked_set:
            old_rel = renames.get(rel, rel)
            try:
                old_src = read_file_at_ref(repo, diff_base, old_rel)
                if old_src is not None:
                    api_findings = scan_java_breaking_api(rel, old_src, source, cfg)
                    findings.extend(api_findings)
            except Exception as exc:
                failures.append(FailureRecord("api_diff", rel, str(exc)))

        # 纯重命名或仅删行文件不触发新增行扫描（避免把存量文件整篇重报，也不虚增扫描文件计数）
        if not has_added:
            if api_findings:
                breakdown[kind] = breakdown.get(kind, 0) + 1
            continue

        breakdown[kind] = breakdown.get(kind, 0) + 1

        # 2. 跨语言硬编码密钥扫描
        try:
            findings.extend(scan_secrets(rel, source, cfg, added))
        except Exception as exc:
            failures.append(FailureRecord("secret_scan", rel, str(exc)))

        # 3. 分语言/文件类型专项扫描
        try:
            if kind == "java":
                masked, line_starts, types = parse_java_source(source)
                p_find, p_hot = scan_java_perf(rel, source, masked, line_starts, types, cfg, added)
                s_find, s_hot = scan_java_security(rel, source, masked, line_starts, types, cfg, added)
                findings.extend(p_find)
                findings.extend(s_find)
                hotspots.extend(p_hot)
                hotspots.extend(s_hot)
            elif kind == "xml":
                if _IS_MYBATIS_XML_RE.search(source):
                    findings.extend(scan_mybatis_xml_perf(rel, source, cfg, added))
                    findings.extend(
                        scan_mybatis_xml_security(rel, source, cfg, added, has_sev_override=has_sql_sev_override)
                    )
                    findings.extend(scan_mybatis_xml_change_risks(rel, source, cfg, added))
            elif kind == "sql":
                findings.extend(scan_sql_perf(rel, source, cfg, added))
                c_find, c_hot = scan_sql_change_risks(
                    rel, source, cfg, added, has_lock_sev_override=has_lock_sev_override
                )
                findings.extend(c_find)
                hotspots.extend(c_hot)
            elif kind == "python":
                findings.extend(scan_python_security(rel, source, cfg, added))
            elif kind == "js_ts":
                findings.extend(scan_js_ts_security(rel, source, cfg, added))
        except Exception as exc:
            failures.append(FailureRecord(f"{kind}_scan", rel, str(exc)))

    # 4. diff 模式下检查整文件删除的 Java 对外 API / DTO
    if mode == "diff":
        for del_rel in deleted_files:
            if _file_kind(del_rel) != "java":
                continue
            try:
                old_src = read_file_at_ref(repo, diff_base, del_rel)
                if old_src is not None:
                    del_findings = scan_java_breaking_api(del_rel, old_src, None, cfg)
                    if del_findings:
                        breakdown["java"] = breakdown.get("java", 0) + 1
                        findings.extend(del_findings)
            except Exception as exc:
                failures.append(FailureRecord("api_delete", del_rel, str(exc)))

    findings = deduplicate_and_sort(findings)
    gate_status = evaluate_gate(findings, fail_levels, include_llm=False)
    duration_ms = int((time.monotonic() - t0) * 1000)

    meta = ScanMeta(
        repo=repo.name,
        branch=base_ref,
        mode=mode,
        timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        duration_ms=duration_ms,
        scanned_files=sum(breakdown.values()),
        file_breakdown=breakdown,
        fail_on=fail_levels,
        gate_status=gate_status,
        llm_merged=False,
        repo_root=str(repo),
    )
    return ReportData(
        meta=meta,
        findings=findings,
        failures=failures,
        hotspot_summaries=hotspots,
    )
