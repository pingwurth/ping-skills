"""变更风险专项扫描器（DDL 破坏性操作/无 WHERE 写 SQL、DDL 锁表与滚动发布风险、对外 API 破坏性变更）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from psr.config import ReviewConfig
from psr.models import Finding, extract_snippet, make_finding_id
from psr.parser import (
    JavaMethodInfo,
    JavaTypeInfo,
    annotation_simple_name,
    build_line_starts,
    extract_annotation_paths,
    extract_mybatis_blocks,
    mask_sql,
    offset_to_line,
    parse_java_source,
    split_lines_lf,
    split_top_level,
)

# ── DDL / 写 SQL（锚定语句开头，避免误命中 CREATE TABLE 中的 ON UPDATE/DELETE）──
_DROP_OBJ_RE = re.compile(r"^\s*DROP\s+(?:TABLE|DATABASE|SCHEMA)\b(?:\s+IF\s+EXISTS)?\s+([A-Za-z0-9_`.\"]+)", re.IGNORECASE)
_TRUNCATE_RE = re.compile(r"^\s*TRUNCATE\s+(?:TABLE\s+)?([A-Za-z0-9_`.\"]+)", re.IGNORECASE)
_ALTER_DROP_COL_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+([A-Za-z0-9_`.\"]+)[^;]*?\bDROP\s+(?:COLUMN\s+)?(?!INDEX\b|KEY\b|PRIMARY\b|FOREIGN\b|CONSTRAINT\b|PARTITION\b)([A-Za-z0-9_`]+)",
    re.IGNORECASE | re.DOTALL,
)
_UPDATE_NO_WHERE_RE = re.compile(r"^\s*UPDATE\s+(?:LOW_PRIORITY\s+|IGNORE\s+)?([A-Za-z0-9_`.\"]+)\b[^;]*?\bSET\b", re.IGNORECASE | re.DOTALL)
_DELETE_NO_WHERE_RE = re.compile(r"^\s*DELETE\s+(?:LOW_PRIORITY\s+|QUICK\s+|IGNORE\s+)?FROM\s+([A-Za-z0-9_`.\"]+)", re.IGNORECASE)
_WHERE_RE = re.compile(r"\bWHERE\b", re.IGNORECASE)
_XML_WHERE_TAG_RE = re.compile(r"<where\b", re.IGNORECASE)

_ALTER_TABLE_RE = re.compile(r"^\s*ALTER\s+TABLE\s+([A-Za-z0-9_`.\"]+)", re.IGNORECASE)
_ADD_COL_NOT_NULL_RE = re.compile(
    r"\bADD\s+(?:COLUMN\s+)?([A-Za-z0-9_`]+)\s+[^,;()]+(?:\([^)]*\))?[^,;]*\bNOT\s+NULL\b",
    re.IGNORECASE,
)
_HAS_DEFAULT_RE = re.compile(r"\b(?:DEFAULT|AUTO_INCREMENT|GENERATED\s+ALWAYS)\b", re.IGNORECASE)
_ONLINE_DDL_RE = re.compile(r"\b(?:ALGORITHM\s*=\s*(?:INPLACE|INSTANT)|LOCK\s*=\s*NONE|CONCURRENTLY)\b", re.IGNORECASE)
_CREATE_INDEX_RE = re.compile(r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+([A-Za-z0-9_`.\"]+)", re.IGNORECASE)

# ── 对外 API 破坏性变更 ──
_CONTROLLER_ANNOTS = frozenset({"RestController", "Controller"})
_RPC_API_ANNOTS = frozenset({"FeignClient", "DubboService", "GrpcService"})
_MAPPING_HTTP_MAP = {
    "GetMapping": ("GET",),
    "PostMapping": ("POST",),
    "PutMapping": ("PUT",),
    "DeleteMapping": ("DELETE",),
    "PatchMapping": ("PATCH",),
}
_REQ_METHOD_RE = re.compile(r"RequestMethod\.(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)")
_JSON_PROP_RE = re.compile(r'@(?:\w+\.)*JsonProperty\s*\(\s*(?:value\s*=\s*)?"([^"]+)"')
_API_FILE_SUFFIX_RE = re.compile(r"(?:Controller|Api|Facade|Endpoint|FeignClient|Client)\.java$")
_DTO_FILE_SUFFIX_RE = re.compile(r"(?:ReqVO|RespVO|Request|Response|DTO|Dto|VO|Vo)\.java$")


def _span_hit(start_line: int, end_line: int, added_lines: set[int] | None) -> bool:
    if added_lines is None:
        return True
    return any(ln in added_lines for ln in range(start_line, end_line + 1))


def _make_finding(
    cfg: ReviewConfig,
    rule_id: str,
    rel_file: str,
    lines: list[str],
    line: int,
    symbol: str,
    reason: str,
    evidence: str = "",
    *,
    end_line: int | None = None,
    severity_override: str | None = None,
    confidence_override: str | None = None,
) -> Finding:
    spec = cfg.rule(rule_id)
    el = end_line or line
    return Finding(
        id=make_finding_id(rule_id, rel_file, line, symbol),
        rule_id=rule_id,
        category=spec.category,
        severity=severity_override or spec.severity,
        confidence=confidence_override or spec.confidence,
        file=rel_file,
        line=line,
        end_line=el,
        symbol=symbol,
        reason=reason,
        fix_suggestion=spec.fix_hint,
        snippet=extract_snippet(lines, line, el) if lines else [],
        evidence=evidence,
    )


def _split_sql_statements(masked_sql: str) -> list[tuple[int, int, str]]:
    """按分号切分已遮罩的 SQL 语句，返回 (start_offset, end_offset, stmt_text)。"""
    stmts: list[tuple[int, int, str]] = []
    start = 0
    for m in re.finditer(r";", masked_sql):
        end = m.start()
        chunk = masked_sql[start:end]
        if chunk.strip():
            lead = len(chunk) - len(chunk.lstrip())
            stmts.append((start + lead, end, chunk.strip()))
        start = m.end()
    tail = masked_sql[start:]
    if tail.strip():
        lead = len(tail) - len(tail.lstrip())
        stmts.append((start + lead, len(masked_sql), tail.strip()))
    return stmts


def scan_sql_change_risks(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
    *,
    has_lock_sev_override: bool = False,
) -> tuple[list[Finding], list[dict[str, Any]]]:
    """扫描 .sql 文件中的破坏性 DDL、无 WHERE 写 SQL 及锁表/滚动发布风险。"""
    lines = split_lines_lf(source)
    masked = mask_sql(source, mask_strings=True)
    line_starts = build_line_starts(source)
    findings: list[Finding] = []
    hotspots: list[dict[str, Any]] = []

    for s_off, e_off, stmt in _split_sql_statements(masked):
        s_line = offset_to_line(line_starts, s_off)
        e_line = offset_to_line(line_starts, max(s_off, e_off - 1))
        if not _span_hit(s_line, e_line, added_lines):
            continue

        # 1. 破坏性 DDL / 无 WHERE 写 SQL（P0）
        if cfg.is_enabled("CHG_DDL_DESTRUCTIVE"):
            m_drop = _DROP_OBJ_RE.search(stmt)
            if m_drop:
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_DDL_DESTRUCTIVE",
                        rel_file,
                        lines,
                        s_line,
                        f"DROP {m_drop.group(1)}",
                        f"DDL 包含破坏性删除操作 {m_drop.group(0).strip()}，直接执行将不可逆丢失对象与数据",
                        end_line=min(e_line, s_line + 3),
                    )
                )
                continue

            m_trunc = _TRUNCATE_RE.search(stmt)
            if m_trunc:
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_DDL_DESTRUCTIVE",
                        rel_file,
                        lines,
                        s_line,
                        f"TRUNCATE {m_trunc.group(1)}",
                        f"SQL 包含 TRUNCATE {m_trunc.group(1)}，会清空整表且无法通过事务回滚",
                        end_line=min(e_line, s_line + 2),
                    )
                )
                continue

            m_dcol = _ALTER_DROP_COL_RE.search(stmt)
            if m_dcol:
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_DDL_DESTRUCTIVE",
                        rel_file,
                        lines,
                        s_line,
                        f"{m_dcol.group(1)}.{m_dcol.group(2)}",
                        f"ALTER TABLE {m_dcol.group(1)} 直接 DROP 列 {m_dcol.group(2)}，滚动发布期间旧版本代码读写将立刻报错且数据不可逆丢失",
                        end_line=min(e_line, s_line + 3),
                    )
                )

            m_del = _DELETE_NO_WHERE_RE.search(stmt)
            if m_del and not _WHERE_RE.search(stmt):
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_DDL_DESTRUCTIVE",
                        rel_file,
                        lines,
                        s_line,
                        f"DELETE {m_del.group(1)}",
                        f"DELETE FROM {m_del.group(1)} 缺少 WHERE 条件，将删除整表数据",
                        end_line=min(e_line, s_line + 2),
                    )
                )
                continue

            m_upd = _UPDATE_NO_WHERE_RE.search(stmt)
            if m_upd and not _WHERE_RE.search(stmt):
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_DDL_DESTRUCTIVE",
                        rel_file,
                        lines,
                        s_line,
                        f"UPDATE {m_upd.group(1)}",
                        f"UPDATE {m_upd.group(1)} 缺少 WHERE 条件，将全表覆写数据",
                        end_line=min(e_line, s_line + 2),
                    )
                )
                continue

        # 2. DDL 锁表与滚动发布风险
        if cfg.is_enabled("CHG_DDL_LOCK_RISK"):
            m_alt = _ALTER_TABLE_RE.search(stmt)
            if m_alt:
                tbl = m_alt.group(1)
                # 2a. ADD COLUMN NOT NULL 无 DEFAULT -> P1 阻断（滚动发布旧代码插入必报错）
                not_null_hit = False
                for m_nn in _ADD_COL_NOT_NULL_RE.finditer(stmt):
                    # 按顶层逗号切分当前列子句，避免 DECIMAL(16,2) 括号内逗号截断后续 DEFAULT
                    tail_slice = stmt[m_nn.start():].split(";", 1)[0]
                    col_clause = split_top_level(tail_slice, ",")[0]
                    if not _HAS_DEFAULT_RE.search(col_clause):
                        not_null_hit = True
                        sev = None if has_lock_sev_override else "P1"
                        findings.append(
                            _make_finding(
                                cfg,
                                "CHG_DDL_LOCK_RISK",
                                rel_file,
                                lines,
                                s_line,
                                f"{tbl}.{m_nn.group(1)}",
                                f"ALTER TABLE {tbl} 新增 NOT NULL 列 {m_nn.group(1)} 但未指定 DEFAULT 值，滚动发布期间旧版本写入将直接失败",
                                evidence="kind=ADD_NOT_NULL_NO_DEFAULT",
                                end_line=min(e_line, s_line + 3),
                                severity_override=sev,
                                confidence_override="high",
                            )
                        )
                # 2b. 未显式声明在线 DDL 算法/锁策略 -> P2 启发式提示
                if not not_null_hit and not _ONLINE_DDL_RE.search(stmt):
                    findings.append(
                        _make_finding(
                            cfg,
                            "CHG_DDL_LOCK_RISK",
                            rel_file,
                            lines,
                            s_line,
                            f"ALTER {tbl}",
                            f"ALTER TABLE {tbl} 未显式声明 ALGORITHM=INPLACE/INSTANT 或 LOCK=NONE，大表执行存在锁表阻塞与缺少回滚预案风险",
                            evidence="kind=ALTER_NO_ONLINE_HINT",
                            end_line=min(e_line, s_line + 3),
                        )
                    )
                hotspots.append({
                    "kind": "ddl_migration",
                    "file": rel_file,
                    "line": s_line,
                    "symbol": f"ALTER {tbl}",
                    "note": "DDL 变更语句，供复核表规模、锁表窗口及配套回滚 SQL",
                })
                continue

            m_idx = _CREATE_INDEX_RE.search(stmt)
            if m_idx and not _ONLINE_DDL_RE.search(stmt):
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_DDL_LOCK_RISK",
                        rel_file,
                        lines,
                        s_line,
                        f"INDEX {m_idx.group(1)}",
                        f"CREATE INDEX {m_idx.group(1)} 未声明 CONCURRENTLY 或 ALGORITHM=INPLACE/LOCK=NONE，大表建索引可能阻塞写入",
                        evidence="kind=CREATE_INDEX_LOCK",
                        end_line=min(e_line, s_line + 2),
                    )
                )

    return findings, hotspots


def scan_mybatis_xml_change_risks(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """扫描 MyBatis XML <update>/<delete> 无 WHERE 条件的破坏性写 SQL。"""
    if not cfg.is_enabled("CHG_DDL_DESTRUCTIVE"):
        return []
    lines = split_lines_lf(source)
    findings: list[Finding] = []
    for blk in extract_mybatis_blocks(source):
        if blk.tag not in ("update", "delete"):
            continue
        if not _span_hit(blk.start_line, blk.end_line, added_lines):
            continue
        if _XML_WHERE_TAG_RE.search(blk.clean_body):
            continue
        plain_sql = re.sub(r"<[^>]+>", " ", blk.clean_body)
        masked = mask_sql(plain_sql, mask_strings=True)
        if _WHERE_RE.search(masked):
            continue
        if blk.tag == "delete" and _DELETE_NO_WHERE_RE.search(masked):
            findings.append(
                _make_finding(
                    cfg,
                    "CHG_DDL_DESTRUCTIVE",
                    rel_file,
                    lines,
                    blk.start_line,
                    blk.block_id,
                    f"MyBatis <delete id=\"{blk.block_id}\"> 缺少 WHERE 条件或 <where> 标签，存在误删全表风险",
                    end_line=min(blk.end_line, blk.start_line + 4),
                )
            )
        elif blk.tag == "update" and _UPDATE_NO_WHERE_RE.search(masked):
            findings.append(
                _make_finding(
                    cfg,
                    "CHG_DDL_DESTRUCTIVE",
                    rel_file,
                    lines,
                    blk.start_line,
                    blk.block_id,
                    f"MyBatis <update id=\"{blk.block_id}\"> 缺少 WHERE 条件或 <where> 标签，存在全表误更新风险",
                    end_line=min(blk.end_line, blk.start_line + 4),
                )
            )
    return findings


def _is_external_api_surface(rel_file: str, types: list[JavaTypeInfo]) -> bool:
    for t in types:
        if t.has_annotation(_CONTROLLER_ANNOTS) or t.has_annotation(_RPC_API_ANNOTS):
            return True
    if _API_FILE_SUFFIX_RE.search(rel_file) or _DTO_FILE_SUFFIX_RE.search(rel_file):
        return True
    norm = "/" + rel_file.replace("\\", "/").lower()
    return any(seg in norm for seg in ("/controller/", "/api/", "/facade/", "/feign/", "/vo/", "/dto/"))


def _extract_controller_endpoints(tinfo: JavaTypeInfo) -> dict[tuple[str, str], JavaMethodInfo]:
    """提取 Controller 的 (HTTP_METHOD, normalized_path) -> method 映射。"""
    base_paths = [""]
    for a in tinfo.annotations:
        if annotation_simple_name(a) == "RequestMapping":
            base_paths = extract_annotation_paths(a)
            break

    endpoints: dict[tuple[str, str], JavaMethodInfo] = {}
    for m in tinfo.methods:
        for a in m.annotations:
            sname = annotation_simple_name(a)
            if sname in _MAPPING_HTTP_MAP:
                http_methods = _MAPPING_HTTP_MAP[sname]
            elif sname == "RequestMapping":
                found = tuple(sorted(set(_REQ_METHOD_RE.findall(a))))
                http_methods = found if found else ("ANY",)
            else:
                continue
            for bp in base_paths:
                for mp in extract_annotation_paths(a):
                    full = "/" + "/".join(seg for seg in (bp.strip("/"), mp.strip("/")) if seg)
                    for hm in http_methods:
                        endpoints[(hm, full)] = m
    return endpoints


def _wire_field_name(field_name: str, annotations: list[str]) -> str:
    for a in annotations:
        m = _JSON_PROP_RE.search(a)
        if m:
            return m.group(1)
    return field_name


def _is_dto_type(rel_file: str, tinfo: JavaTypeInfo) -> bool:
    if tinfo.kind not in ("class", "record"):
        return False
    if tinfo.has_annotation(_CONTROLLER_ANNOTS) or tinfo.has_annotation(_RPC_API_ANNOTS):
        return False
    if _DTO_FILE_SUFFIX_RE.search(rel_file):
        return True
    if re.search(r"(?:ReqVO|RespVO|Request|Response|DTO|Dto|VO|Vo)$", tinfo.name):
        return True
    norm = "/" + rel_file.replace("\\", "/").lower()
    return any(seg in norm for seg in ("/vo/", "/dto/"))


def _is_rpc_interface(rel_file: str, tinfo: JavaTypeInfo) -> bool:
    if tinfo.has_annotation(_RPC_API_ANNOTS):
        return True
    return tinfo.kind == "interface" and bool(re.search(r"(?:Api|Facade|Client|Service)$", tinfo.name) or "/api/" in ("/" + rel_file.lower()))


def scan_java_breaking_api(
    rel_file: str,
    old_source: str,
    new_source: str | None,
    cfg: ReviewConfig,
) -> list[Finding]:
    """对比基线版本与当前版本 Java 文件，识别对外 API/契约破坏性变更。"""
    if not cfg.is_enabled("CHG_BREAKING_API"):
        return []

    _, _, old_types = parse_java_source(old_source)
    if not old_types or not _is_external_api_surface(rel_file, old_types):
        return []

    # 1. 整文件被删除
    if new_source is None:
        surface_names: list[str] = []
        for ot in old_types:
            if ot.has_annotation(_CONTROLLER_ANNOTS) and _extract_controller_endpoints(ot):
                surface_names.append(f"Controller {ot.name}")
            elif _is_rpc_interface(rel_file, ot) and ot.methods:
                surface_names.append(f"API {ot.name}")
            elif _is_dto_type(rel_file, ot) and any(not f.is_static for f in ot.fields):
                surface_names.append(f"DTO/VO {ot.name}")
        if not surface_names:
            return []
        return [
            _make_finding(
                cfg,
                "CHG_BREAKING_API",
                rel_file,
                [],
                1,
                Path(rel_file).stem,
                f"整文件删除了对外接口/契约定义（{', '.join(surface_names[:3])}），将直接导致现有调用方失败",
                evidence="change=FILE_DELETED",
            )
        ]

    _, _, new_types = parse_java_source(new_source)
    new_lines = split_lines_lf(new_source)
    new_by_name = {t.name: t for t in new_types}
    findings: list[Finding] = []

    for idx, ot in enumerate(old_types):
        nt = new_by_name.get(ot.name)
        if nt is None and len(old_types) == 1 and len(new_types) == 1:
            nt = new_types[0]

        # 类型整体消失
        if nt is None:
            has_contract = (
                (ot.has_annotation(_CONTROLLER_ANNOTS) and bool(_extract_controller_endpoints(ot)))
                or (_is_rpc_interface(rel_file, ot) and bool(ot.methods))
                or (_is_dto_type(rel_file, ot) and any(not f.is_static for f in ot.fields))
            )
            if has_contract:
                findings.append(
                    _make_finding(
                        cfg,
                        "CHG_BREAKING_API",
                        rel_file,
                        new_lines,
                        1,
                        ot.name,
                        f"对外 API/契约类 {ot.name} 在本次变更中被删除或重命名，破坏向后兼容性",
                        evidence="change=TYPE_REMOVED",
                    )
                )
            continue

        # 2. Controller 端点变更
        if ot.has_annotation(_CONTROLLER_ANNOTS):
            old_eps = _extract_controller_endpoints(ot)
            new_eps = _extract_controller_endpoints(nt)
            for (hm, path), old_m in old_eps.items():
                if (hm, path) not in new_eps:
                    findings.append(
                        _make_finding(
                            cfg,
                            "CHG_BREAKING_API",
                            rel_file,
                            new_lines,
                            nt.start_line,
                            f"{hm} {path}",
                            f"Controller {ot.name} 删除或修改了既有对外端点 {hm} {path}（原方法 {old_m.name}），属于破坏性变更",
                            evidence=f"old_method={old_m.name}@L{old_m.start_line}",
                        )
                    )
                else:
                    new_m = new_eps[(hm, path)]
                    old_req_params = {p.name for p in old_m.params if p.is_required_request_param}
                    old_all_params = {p.name for p in old_m.params}
                    for np in new_m.params:
                        if np.is_required_request_param and np.name not in old_req_params and np.name not in old_all_params:
                            findings.append(
                                _make_finding(
                                    cfg,
                                    "CHG_BREAKING_API",
                                    rel_file,
                                    new_lines,
                                    new_m.start_line,
                                    f"{hm} {path}:{np.name}",
                                    f"端点 {hm} {path} 新增必填参数 {np.name}（{np.type_name}），旧版调用方未传该参数将 400 报错",
                                    evidence=f"method={new_m.name}",
                                )
                            )

        # 3. @FeignClient / *Api / *Facade 接口签名变更
        if _is_rpc_interface(rel_file, ot):
            old_sigs = {
                (m.name, tuple(p.type_name for p in m.params)): m
                for m in ot.methods
                if m.visibility == "public" and not m.is_static and m.return_type != "<init>"
            }
            new_sigs = {
                (m.name, tuple(p.type_name for p in m.params)): m
                for m in nt.methods
                if m.visibility == "public" and not m.is_static and m.return_type != "<init>"
            }
            for sig, old_m in old_sigs.items():
                if sig not in new_sigs:
                    sig_str = f"{sig[0]}({', '.join(sig[1])})"
                    findings.append(
                        _make_finding(
                            cfg,
                            "CHG_BREAKING_API",
                            rel_file,
                            new_lines,
                            nt.start_line,
                            f"{ot.name}.{sig[0]}",
                            f"对外接口 {ot.name} 删除或变更了方法签名 {sig_str}，将破坏调用方编译/RPC 契约",
                            evidence=f"old_sig={sig_str}",
                        )
                    )
                else:
                    new_m = new_sigs[sig]
                    if new_m.return_type != old_m.return_type:
                        findings.append(
                            _make_finding(
                                cfg,
                                "CHG_BREAKING_API",
                                rel_file,
                                new_lines,
                                new_m.start_line,
                                f"{ot.name}.{sig[0]}",
                                f"对外接口 {ot.name}.{sig[0]}() 返回类型由 {old_m.return_type} 变更为 {new_m.return_type}，属于破坏性变更",
                                evidence=f"return={old_m.return_type}->{new_m.return_type}",
                            )
                        )

        # 4. Request / Response DTO / VO 字段变更
        if _is_dto_type(rel_file, ot):
            old_fields = {
                _wire_field_name(f.name, f.annotations): f
                for f in ot.fields
                if not f.is_static
            }
            new_fields = {
                _wire_field_name(f.name, f.annotations): f
                for f in nt.fields
                if not f.is_static
            }
            for wname, old_f in old_fields.items():
                if wname not in new_fields:
                    findings.append(
                        _make_finding(
                            cfg,
                            "CHG_BREAKING_API",
                            rel_file,
                            new_lines,
                            nt.start_line,
                            f"{ot.name}.{wname}",
                            f"对外 DTO/VO {ot.name} 删除或重命名字段 {wname}（原类型 {old_f.type_name}），可能破坏序列化/反序列化契约",
                            evidence=f"old_field={old_f.type_name} {old_f.name}@L{old_f.line}",
                        )
                    )
                else:
                    new_f = new_fields[wname]
                    if new_f.type_name != old_f.type_name:
                        findings.append(
                            _make_finding(
                                cfg,
                                "CHG_BREAKING_API",
                                rel_file,
                                new_lines,
                                new_f.line,
                                f"{ot.name}.{wname}",
                                f"对外 DTO/VO {ot.name} 字段 {wname} 类型由 {old_f.type_name} 变更为 {new_f.type_name}，存在契约不兼容风险",
                                evidence=f"field_type={old_f.type_name}->{new_f.type_name}",
                            )
                        )

    return findings
