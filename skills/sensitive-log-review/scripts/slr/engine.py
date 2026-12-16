"""SLR 核心编排引擎：全仓 POJO 索引 → 字段/注解/日志/注释扫描 → 去重排序 → 门禁判定。"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from slr.dictionary import load_catalog
from slr.git_diff import (
    get_added_line_numbers,
    get_changed_java_files,
    is_path_changed_since,
    real_rel,
    resolve_default_branch,
    resolve_diff_base,
    resolve_repo,
    to_display_path,
)
from slr import java_parser
from slr.java_parser import JavaClassInfo, decode_java_source, parse_java_file, parse_java_source
from slr.models import (
    SEVERITY_ORDER,
    FailureRecord,
    Finding,
    ReportData,
    ScanMeta,
    split_lines,
    validate_config_types,
)
from slr.pojo_config import is_pojo_file, is_test_java_file, load_pojo_config
from slr.scanners.comment_scan import scan_pojo_comments
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import compile_mask_patterns, load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring

_SIMPLE_TYPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9_$]*)\b")
_PROJECT_CONFIG_NAME = ".slr.json"
_SOURCE_DECODE_REASON = "哪种编码都解不开，部分字符已被替换：注释与日志模板规则对这个文件必然失效"      # 哪种编码都解不开都不能悄悄扫出「无发现」
_CONFIG_LIST_KEYS = (
    "whitelist", "blacklist", "en_us_whitelist", "mask_call_patterns",
    "logger_names", "safe_wrapper_methods", "pojo_dirs", "pojo_suffixes", "exclude_paths",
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
    validate_config_types(data, _CONFIG_LIST_KEYS, _CONFIG_BOOL_KEYS, f"项目配置 {path}")
    for key, value in data.items():
        # JSON 转义就能写出孤立代理字符：它能一路带到存盘，那时整份 findings.json / report.html 都写不出来
        for text in (value if isinstance(value, list) else [value]):
            if isinstance(text, str) and any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
                raise ValueError(f"项目配置 {path} 中 {key} 含无法编码的字符（孤立代理字符），请改成正常的 UTF-8 文本: {ascii(text)}")
    encoding = data.get("source_encoding")
    if encoding is not None and not (isinstance(encoding, str) and _is_codec(encoding)):
        raise ValueError(f"项目配置 {path} 中 source_encoding 必须是 Python 认得的编码名（如 gbk、big5），现在是 {encoding!r}")
    return data


def _is_codec(name: str) -> bool:
    try:
        # 探测串要换成任何文本编码都解得开的字节（utf-32 还要求码点不超上限）；空串走不到编解码器；
        # codecs.lookup 也认 hex / base64 / zlib 这类字节转换编解码器，bytes.decode 才会把它们拒掉
        b"\x00\x01\x00\x00".decode(name)
    except (LookupError, ValueError):            # UnicodeError / binascii.Error 都是 ValueError 的子类：punycode 抛的就不是 UnicodeDecodeError
        return False
    return True


def _is_excluded_path(rel: str, exclude_patterns: list[str]) -> bool:
    for pat in exclude_patterns:
        p = pat.strip().replace("\\", "/")
        if not p:
            continue
        if rel == p or rel.startswith(p.rstrip("/") + "/") or fnmatch.fnmatch(rel, p):
            return True
    return False


_PKG_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)
_IMPORT_RE = re.compile(r"^\s*import\s+(?!static\b)([\w.]+?)(\.\*)?\s*;", re.M)
_TYPE_CTX = tuple[str, dict[str, str], tuple[str, ...]]


def _type_context(source: str) -> _TYPE_CTX:
    """一个文件里「简单类名指哪个包」的线索：(自己的包, 逐项 import 的 类名 → 包, 通配 import 的包)。"""
    pkg = _PKG_RE.search(source)
    explicit: dict[str, str] = {}
    wildcards: list[str] = []
    for m in _IMPORT_RE.finditer(source):
        if m.group(2):
            wildcards.append(m.group(1))
        else:
            outer, _, simple = m.group(1).rpartition(".")
            explicit[simple] = outer
    return (pkg.group(1) if pkg else ""), explicit, tuple(wildcards)


def _pick_package(simple: str, packages, ctx: _TYPE_CTX) -> str | None:
    """简单类名在多个包里都有定义时，这个文件指的是哪一个：同包 → 逐项 import → 通配 import；都对不上返回 None。"""
    if len(packages) == 1:
        return next(iter(packages))
    pkg, explicit, wildcards = ctx
    return next((p for p in (pkg, explicit.get(simple), *wildcards) if p in packages), None)


def _record_class_relations(
    classes: list[JavaClassInfo],
    ctx: _TYPE_CTX,
    pojo_defs: dict[str, set[str]],
    pojo_interfaces: dict[str, set[str]],
    impl_to_interfaces: dict[tuple[str, str], list[str]],
    class_field_types: dict[tuple[str, str], list[tuple[str, str]]],
    class_ctx: dict[tuple[str, str], _TYPE_CTX],
) -> None:
    """记下仓内有哪些类（简单类名 → 包）以及类之间的关系，键是 (包, 类名)：不同模块里的同名类互不串线。"""
    pkg = ctx[0]
    for cls in classes:
        pojo_defs.setdefault(cls.name, set()).add(pkg)
        if cls.kind == "interface":
            pojo_interfaces.setdefault(cls.name, set()).add(pkg)
            continue
        if cls.kind == "enum" or cls.is_spring_bean_only:
            continue
        key = (pkg, cls.name)
        class_ctx[key] = ctx
        if cls.parents:
            impl_to_interfaces.setdefault(key, []).extend(cls.parents)
        for f in cls.fields:
            if f.is_static:
                continue
            for t in _SIMPLE_TYPE_RE.findall(f.type_name):
                if t != cls.name:
                    class_field_types.setdefault(key, []).append((f.name, t))


def _sensitivity(simple: str, ctx: _TYPE_CTX, pojo_defs: dict[str, set[str]], pojo_index: dict[str, dict[str, set[str]]]) -> set[str] | None:
    """simple 在 ctx 这个文件里指向的那个定义的敏感字段；分不清是哪个同名定义时取并集（宁多报不漏报）。"""
    packages = pojo_defs.get(simple)
    if not packages:
        return None
    by_pkg = pojo_index.get(simple, {})
    hit = _pick_package(simple, packages, ctx)
    tags = by_pkg.get(hit, set()) if hit is not None else set().union(*by_pkg.values())
    return tags or None


def _propagate_nested_pojo_sensitivity(
    pojo_defs: dict[str, set[str]],
    pojo_index: dict[str, dict[str, set[str]]],
    pojo_interfaces: dict[str, set[str]],
    impl_to_interfaces: dict[tuple[str, str], list[str]],
    class_field_types: dict[tuple[str, str], list[tuple[str, str]]],
    class_ctx: dict[tuple[str, str], _TYPE_CTX],
    max_hops: int = 3,
) -> None:
    """将敏感度沿领域接口实现（Impl->Interface）与字段组合（Outer->FieldType）最多传递 3 跳。
    简单类名在多个包里都有定义时，按引用方所在文件的包 / import 认它是哪一个；都对不上才取并集。"""
    # 1. 实现类敏感 -> 仓内领域 POJO 接口敏感（如 AlipayPayClientConfig -> PayClientConfig）
    for (pkg, cls_name), parents in impl_to_interfaces.items():
        own = pojo_index.get(cls_name, {}).get(pkg)
        if not own:
            continue
        for parent in parents:
            packages = pojo_interfaces.get(parent)
            if not packages:
                continue
            hit = _pick_package(parent, packages, class_ctx[(pkg, cls_name)])
            for target in ([hit] if hit is not None else packages):
                pojo_index.setdefault(parent, {}).setdefault(target, set()).update(own)

    # 2. 组合字段类型敏感 -> 外层 POJO 敏感（如 PayChannelDO.config: PayClientConfig）
    for _ in range(max_hops):
        changed = False
        for key, ftypes in class_field_types.items():
            for fname, ftype in ftypes:
                tags = _sensitivity(ftype, class_ctx[key], pojo_defs, pojo_index)
                if not tags:
                    continue
                tag = f"{fname}({ftype})"
                bucket = pojo_index.setdefault(key[1], {}).setdefault(key[0], set())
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
                    # 非 UTF-8 文件名用可显示名（坏字节写成 %XX），读文件时用 real_rel 换回去
                    rel = to_display_path(Path(dirpath, fn).resolve().relative_to(repo_resolved).as_posix())
                except ValueError:
                    # 跳过指向仓库外部的符号链接，避免中止全量扫描
                    continue
                result.append(rel)
    return sorted(result)


def deduplicate_and_sort(findings: list[Finding]) -> list[Finding]:
    """按 (category, file, line, symbol) 去重，同位置留严重度高的。已仲裁项（verdict 非 open）和 LLM 留了意见的发现是审计痕迹，
    按 id 各自保留；其余按来源（规则 / LLM）各自去重。"""
    best: dict[tuple, Finding] = {}
    for f in findings:
        # 审计痕迹按 id 各自保留；规则发现与 LLM 补漏项落在同一位置时也各留各的——
        # 否则把 LLM 那条判成误报，会连带抹掉规则的确定性发现
        key = (f.dedup_key, f.id) if f.verdict != "open" or f.verdict_reason else (f.dedup_key, f.source)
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


def _format_config_note(head: str, proj_cfg: dict[str, Any]) -> str:
    return head + ": " + " | ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in proj_cfg.items())


def _uncomparable_note(config_file: Path, proj_cfg: dict[str, Any], exc: Exception) -> str:
    return _format_config_note(f"项目配置 {config_file} 本次变更新增/修改状态无法比对（{exc}）", proj_cfg)


def _project_config_note(repo: Path, config_file: Path, proj_cfg: dict[str, Any], compare_ref: str) -> str:
    """把生效中的项目配置摆到明面上：.slr.json 能白名单掉发现，不能让它静默生效。"""
    note = f"项目配置 {config_file}"
    try:
        rel = config_file.resolve().relative_to(repo).as_posix()
    except ValueError:                       # 仓库外的 --config：由调用方给定，不比对 diff
        rel = None
    if rel is not None:
        note = f"项目配置 {rel}"              # 仓库内的配置写相对路径：报告是拿去分享的，不带着扫描机的目录结构
        try:
            changed = is_path_changed_since(repo, compare_ref, rel)
        except (subprocess.SubprocessError, OSError) as exc:   # 附注只是提示：git 超时 / 起不来不能让整个扫描白跑
            return _uncomparable_note(rel, proj_cfg, exc)
        if changed:
            note += " 本次变更新增/修改（请评审其中的豁免项）"
    return _format_config_note(note, proj_cfg)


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
    # 非 UTF-8 仓库（如 Big5）按项目声明的编码读，GBK 仍由内置兜底覆盖；每次扫描都重置，免得上一个仓库的设置残留
    java_parser.FALLBACK_ENCODINGS = tuple(dict.fromkeys((str(proj_cfg.get("source_encoding") or "gb18030"), "gb18030")))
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
    if proj_cfg.get("safe_wrapper_methods"):
        log_cfg["safe_wrapper_methods"] = list(dict.fromkeys(
            [*log_cfg.get("safe_wrapper_methods", []), *proj_cfg["safe_wrapper_methods"]]
        ))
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
    pojo_defs: dict[str, set[str]] = {}                           # 简单类名 → 定义它的包
    pojo_index: dict[str, dict[str, set[str]]] = {}              # 简单类名 → 包 → 敏感字段
    pojo_interfaces: dict[str, set[str]] = {}
    impl_to_interfaces: dict[tuple[str, str], list[str]] = {}
    class_field_types: dict[tuple[str, str], list[tuple[str, str]]] = {}
    class_ctx: dict[tuple[str, str], _TYPE_CTX] = {}
    pojo_summaries: list[dict] = []
    missing: set[str] = set()

    def _skip_missing(rel: str) -> None:
        """diff 列出的文件在工作区里没有（稀疏检出 / 部分克隆）：留一条记录，不能既不出发现也不吭声。"""
        if rel not in missing:
            missing.add(rel)
            failures.append(FailureRecord("file_missing", rel, "diff 里有这个文件、工作区里没有（稀疏检出 / 部分克隆），已跳过"))

    def _file_added_lines(rel: str) -> set[int] | None:
        if added_lines_map is None or rel in untracked_set:
            return None
        # 纯重命名/复制不在 added_lines_map 中 → 返回空集合（不重报存量代码）
        return added_lines_map.get(rel, set())

    # 1. 变更 POJO 字段 + @ToString 扫描
    for rel in pojo_files:
        abs_path = repo / real_rel(rel)
        if not abs_path.is_file():
            _skip_missing(rel)
            continue
        try:
            source, classes = parse_java_file(abs_path)
        except OSError as exc:
            failures.append(FailureRecord("pojo_parse", rel, to_display_path(str(exc))))
            continue
        lines = split_lines(source)
        ctx = _type_context(source)
        file_added = _file_added_lines(rel)

        f_findings, sens_map, summaries = scan_pojo_fields(rel, lines, classes, catalog, file_added)
        findings.extend(f_findings)
        for cname, sfields in sens_map.items():
            pojo_index.setdefault(cname, {}).setdefault(ctx[0], set()).update(sfields)
        _record_class_relations(classes, ctx, pojo_defs, pojo_interfaces, impl_to_interfaces, class_field_types, class_ctx)
        pojo_summaries.extend(summaries)

        # 仅当该 POJO 有真实新增行（或全量/未跟踪）时才检查 @ToString，且按类区间过滤未改动内部类
        if file_added is None or len(file_added) > 0:
            findings.extend(
                scan_tostring(rel, lines, classes, catalog, sens_map, added_lines=file_added, log_config=log_cfg)
            )

    # 1b. diff 模式下补充索引仓库内未变更 POJO，确保 LOG_WHOLE_POJO 联动生效
    if mode == "diff" and java_files:
        for rel in _collect_all_java_files(repo):
            if rel in changed_pojo_set or (not include_tests and is_test_java_file(rel)):
                continue
            if exclude_paths and _is_excluded_path(rel, exclude_paths):
                continue
            if not is_pojo_file(repo / rel, repo, pojo_dirs, pojo_suffixes):
                continue
            abs_path = repo / real_rel(rel)
            if not abs_path.is_file():
                continue
            try:
                source, replaced = decode_java_source(abs_path.read_bytes())
            except OSError:
                continue
            if replaced:
                failures.append(FailureRecord("source_decode", rel, _SOURCE_DECODE_REASON))
            classes = parse_java_source(source)
            ctx = _type_context(source)
            _, sens_map, _ = scan_pojo_fields(rel, split_lines(source), classes, catalog, added_lines=set())
            for cname, sfields in sens_map.items():
                pojo_index.setdefault(cname, {}).setdefault(ctx[0], set()).update(sfields)
            _record_class_relations(classes, ctx, pojo_defs, pojo_interfaces, impl_to_interfaces, class_field_types, class_ctx)

    _propagate_nested_pojo_sensitivity(pojo_defs, pojo_index, pojo_interfaces, impl_to_interfaces, class_field_types, class_ctx)
    flat_index = {name: set().union(*by_pkg.values()) for name, by_pkg in pojo_index.items() if any(by_pkg.values())}
    ambiguous = [name for name in pojo_index if len(pojo_defs.get(name, ())) > 1]

    def _pojo_view(source: str) -> dict[str, set[str]]:
        """日志扫描用的「简单类名 → 敏感字段」：没有同名类就是全局索引；有的话按这个文件的包 / import 挑出它真正引用的那个。"""
        if not ambiguous:
            return flat_index
        ctx = _type_context(source)
        view = dict(flat_index)
        for name in ambiguous:
            hit = _pick_package(name, pojo_defs[name], ctx)
            if hit is not None:
                if pojo_index[name].get(hit):
                    view[name] = pojo_index[name][hit]
                else:
                    view.pop(name, None)
        return view

    # 2. 日志扫描（全部变更 Java 文件）
    for rel in java_files:
        abs_path = repo / real_rel(rel)
        if not abs_path.is_file():
            _skip_missing(rel)
            continue
        try:
            source, replaced = decode_java_source(abs_path.read_bytes())
        except OSError as exc:
            failures.append(FailureRecord("log_scan", rel, to_display_path(str(exc))))
            continue
        if replaced:
            failures.append(FailureRecord("source_decode", rel, _SOURCE_DECODE_REASON))
        findings.extend(scan_logs(rel, source, catalog, log_cfg, _pojo_view(source), _file_added_lines(rel)))

    # 3. Checkstyle POJO 注释检查（过滤掉纯重命名无新增行的 POJO）
    comment_targets = [rel for rel in pojo_files if _file_added_lines(rel) is None or len(_file_added_lines(rel) or set()) > 0]
    if not skip_comments and comment_targets:
        c_findings, c_failures = scan_pojo_comments(repo, comment_targets, added_lines_map)
        findings.extend(c_findings)
        failures.extend(c_failures)

    findings = deduplicate_and_sort(findings)
    gate_status = evaluate_gate(findings, fail_levels)
    duration_ms = int((time.monotonic() - t0) * 1000)

    config_note = ""
    if proj_cfg:
        try:
            config_note = _project_config_note(
                repo, config_file, proj_cfg, resolve_diff_base(repo, base_ref) if mode == "diff" else "HEAD"
            )
        except (subprocess.SubprocessError, OSError) as exc:   # 收尾的 git 调用挂了：扫描结果照常出
            config_note = _uncomparable_note(config_file, proj_cfg, exc)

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
        source_encoding=str(proj_cfg.get("source_encoding") or ""),
        config_note=config_note,
    )
    return ReportData(meta=meta, findings=findings, failures=failures, pojo_summaries=pojo_summaries)
