"""SLR 核心编排引擎：全仓 POJO 索引 → 字段/注解/日志/注释扫描 → 去重排序 → 门禁判定。"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from slr.dictionary import load_catalog
from slr.git_diff import (
    get_added_line_numbers,
    get_changed_java_files,
    is_path_changed_since,
    resolve_default_branch,
    resolve_diff_base,
    resolve_repo,
)
from slr.java_parser import JavaClassInfo, parse_java_file, read_java_text
from slr.models import (
    SEVERITY_ORDER,
    FailureRecord,
    Finding,
    ReportData,
    ScanMeta,
    split_lines,
)
from slr.pojo_config import is_pojo_file, is_test_java_file, load_pojo_config
from slr.scanners.comment_scan import scan_pojo_comments
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import compile_mask_patterns, load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring

_SIMPLE_TYPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9_$]*)\b")
_PROJECT_CONFIG_NAME = ".slr.json"
_CONFIG_LIST_KEYS = (
    "whitelist", "blacklist", "en_us_whitelist", "mask_call_patterns",
    "logger_names", "pojo_dirs", "pojo_suffixes", "exclude_paths",
)
_CONFIG_BOOL_KEYS = ("detect_system_out", "detect_print_stack_trace")


def _load_project_config(repo: Path, config_path: Path | None = None) -> dict[str, Any]:
    """加载项目级配置覆盖（默认 <repo>/.slr.json，或 --config 显式路径）。"""
    path = config_path if config_path is not None else (repo / _PROJECT_CONFIG_NAME)
    if config_path is not None and not path.is_file():
        raise FileNotFoundError(f"指定的配置文件不存在: {path}")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"项目配置文件格式错误（需为 JSON 对象）: {path}")
    # 类型不对就拒绝：字符串曾被逐字符迭代、bool("false") 曾被当成 True，都会让规则静默失效
    for key in _CONFIG_LIST_KEYS:
        value = data.get(key)
        if value is not None and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ValueError(f"项目配置 {path} 的 {key} 必须是字符串数组，现在是 {type(value).__name__}")
    for key in _CONFIG_BOOL_KEYS:
        value = data.get(key)
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"项目配置 {path} 的 {key} 必须是 JSON 布尔值 true/false，现在是 {value!r}")
    return data


def _is_excluded_path(rel: str, exclude_patterns: list[str]) -> bool:
    for pat in exclude_patterns:
        p = pat.strip().replace("\\", "/")
        if not p:
            continue
        if rel == p or rel.startswith(p.rstrip("/") + "/") or fnmatch.fnmatch(rel, p):
            return True
    return False


def _record_class_relations(
    classes: list[JavaClassInfo],
    pojo_interfaces: set[str],
    impl_to_interfaces: dict[str, set[str]],
    class_field_types: dict[str, list[tuple[str, str]]],
) -> None:
    for cls in classes:
        if cls.kind == "interface":
            pojo_interfaces.add(cls.name)
            continue
        if cls.kind == "enum" or cls.is_spring_bean_only:
            continue
        if cls.parents:
            impl_to_interfaces.setdefault(cls.name, set()).update(cls.parents)
        for f in cls.fields:
            if f.is_static:
                continue
            for t in _SIMPLE_TYPE_RE.findall(f.type_name):
                if t != cls.name:
                    class_field_types.setdefault(cls.name, []).append((f.name, t))


def _propagate_nested_pojo_sensitivity(
    pojo_sensitive_index: dict[str, set[str]],
    pojo_interfaces: set[str],
    impl_to_interfaces: dict[str, set[str]],
    class_field_types: dict[str, list[tuple[str, str]]],
    max_hops: int = 3,
) -> None:
    """将敏感度沿领域接口实现（Impl->Interface）与字段组合（Outer->FieldType）最多传递 3 跳。"""
    # 1. 实现类敏感 -> 仓内领域 POJO 接口敏感（如 AlipayPayClientConfig -> PayClientConfig）
    for cls_name, parents in impl_to_interfaces.items():
        if cls_name not in pojo_sensitive_index:
            continue
        for parent in parents:
            if parent in pojo_interfaces:
                pojo_sensitive_index.setdefault(parent, set()).update(pojo_sensitive_index[cls_name])

    # 2. 组合字段类型敏感 -> 外层 POJO 敏感（如 PayChannelDO.config: PayClientConfig）
    for _ in range(max_hops):
        changed = False
        for cls_name, ftypes in class_field_types.items():
            for fname, ftype in ftypes:
                if ftype in pojo_sensitive_index:
                    tag = f"{fname}({ftype})"
                    bucket = pojo_sensitive_index.setdefault(cls_name, set())
                    if tag not in bucket:
                        bucket.add(tag)
                        changed = True
        if not changed:
            break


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
    """按 (category, file, line, symbol) 去重：活跃项优先于非活跃项，再按严重度择优；已仲裁项不参与去重。"""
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
    """根据活跃发现与 --fail-on 规则计算门禁状态：BLOCKED / WARN / PASS。"""
    fail_set = {s.strip().upper() for s in fail_on if s.strip()}
    active = [f for f in findings if f.is_active() and (include_llm or f.source == "rule")]
    if any(f.severity.upper() in fail_set for f in active):
        return "BLOCKED"
    if active:
        return "WARN"
    return "PASS"


def _project_config_note(repo: Path, config_file: Path, proj_cfg: dict[str, Any], compare_ref: str) -> str:
    """把生效中的项目配置摆到明面上：.slr.json 能白名单掉发现，不能让它静默生效。"""
    note = f"项目配置 {config_file}"
    try:
        rel = config_file.resolve().relative_to(repo).as_posix()
    except ValueError:                       # 仓库外的 --config：由调用方给定，不比对 diff
        rel = None
    if rel is not None and is_path_changed_since(repo, compare_ref, rel):
        note += " 本次变更新增/修改（请评审其中的豁免项）"
    return note + ": " + " | ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in proj_cfg.items())


def run_scan(
    repo_path: Path,
    *,
    branch: str | None = None,
    full_scan: bool = False,
    fail_on: list[str] | None = None,
    skip_comments: bool = False,
    include_tests: bool = False,
    config_path: Path | None = None,
) -> ReportData:
    t0 = time.monotonic()
    repo = resolve_repo(repo_path)
    fail_levels = fail_on if fail_on is not None else ["P0", "P1"]
    proj_cfg = _load_project_config(repo, config_path)
    config_file = config_path if config_path is not None else repo / _PROJECT_CONFIG_NAME
    exclude_paths = [str(p) for p in proj_cfg.get("exclude_paths", []) if str(p).strip()]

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

    if not include_tests:
        java_files = [rel for rel in java_files if not is_test_java_file(rel)]
    if exclude_paths:
        java_files = [rel for rel in java_files if not _is_excluded_path(rel, exclude_paths)]

    catalog = load_catalog(
        extra_whitelist=set(proj_cfg.get("whitelist", [])),
        extra_blacklist=set(proj_cfg.get("blacklist", [])),
        extra_en_us_whitelist=set(proj_cfg.get("en_us_whitelist", [])),
    )
    log_cfg = load_log_config()
    if proj_cfg.get("mask_call_patterns"):
        compile_mask_patterns(proj_cfg["mask_call_patterns"], str(config_file))     # 报错指向真正的来源文件
        log_cfg["mask_call_patterns"] = list(log_cfg.get("mask_call_patterns", [])) + list(proj_cfg["mask_call_patterns"])
    if proj_cfg.get("logger_names"):
        log_cfg["logger_names"] = list(dict.fromkeys(list(log_cfg.get("logger_names", [])) + list(proj_cfg["logger_names"])))
    if "detect_system_out" in proj_cfg:
        log_cfg["detect_system_out"] = bool(proj_cfg["detect_system_out"])
    if "detect_print_stack_trace" in proj_cfg:
        log_cfg["detect_print_stack_trace"] = bool(proj_cfg["detect_print_stack_trace"])

    pojo_dirs, pojo_suffixes = load_pojo_config()
    if proj_cfg.get("pojo_dirs"):
        pojo_dirs = pojo_dirs | frozenset(str(d).strip().lower() for d in proj_cfg["pojo_dirs"] if str(d).strip())
    if proj_cfg.get("pojo_suffixes"):
        extra_sufs = [str(s).strip().lower() for s in proj_cfg["pojo_suffixes"] if str(s).strip()]
        pojo_suffixes = tuple(dict.fromkeys((*pojo_suffixes, *extra_sufs)))

    pojo_files = [
        rel for rel in java_files
        if is_pojo_file(repo / rel, repo, pojo_dirs, pojo_suffixes)
    ]
    changed_pojo_set = set(pojo_files)

    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    pojo_sensitive_index: dict[str, set[str]] = {}
    pojo_interfaces: set[str] = set()
    impl_to_interfaces: dict[str, set[str]] = {}
    class_field_types: dict[str, list[tuple[str, str]]] = {}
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
        lines = split_lines(source)
        file_added = _file_added_lines(rel)

        f_findings, sens_map, summaries = scan_pojo_fields(rel, lines, classes, catalog, file_added)
        findings.extend(f_findings)
        for cname, sfields in sens_map.items():
            pojo_sensitive_index.setdefault(cname, set()).update(sfields)
        _record_class_relations(classes, pojo_interfaces, impl_to_interfaces, class_field_types)
        pojo_summaries.extend(summaries)

        # 仅当该 POJO 有真实新增行（或全量/未跟踪）时才检查 @ToString，且按类区间过滤未改动内部类
        if file_added is None or len(file_added) > 0:
            findings.extend(scan_tostring(rel, lines, classes, catalog, sens_map, added_lines=file_added))

    # 1b. diff 模式下补充索引仓库内未变更 POJO，确保 LOG_WHOLE_POJO 联动生效
    if mode == "diff" and java_files:
        for rel in _collect_all_java_files(repo):
            if rel in changed_pojo_set or (not include_tests and is_test_java_file(rel)):
                continue
            if exclude_paths and _is_excluded_path(rel, exclude_paths):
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
            _, sens_map, _ = scan_pojo_fields(rel, split_lines(source), classes, catalog, added_lines=set())
            for cname, sfields in sens_map.items():
                pojo_sensitive_index.setdefault(cname, set()).update(sfields)
            _record_class_relations(classes, pojo_interfaces, impl_to_interfaces, class_field_types)

    _propagate_nested_pojo_sensitivity(pojo_sensitive_index, pojo_interfaces, impl_to_interfaces, class_field_types)

    # 2. 日志扫描（全部变更 Java 文件）
    for rel in java_files:
        abs_path = repo / rel
        if not abs_path.is_file():
            continue
        try:
            source = read_java_text(abs_path)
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
        repo_root=str(repo),
        config_note=(
            _project_config_note(repo, config_file, proj_cfg, resolve_diff_base(repo, base_ref) if mode == "diff" else "HEAD")
            if proj_cfg else ""
        ),
    )
    return ReportData(meta=meta, findings=findings, failures=failures, pojo_summaries=pojo_summaries)
