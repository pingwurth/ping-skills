"""性能 / SQL 专项扫描器（循环查库/RPC、循环不变量、同分支重复执行、无分页查询、左模糊 LIKE、事务内 RPC）。"""

from __future__ import annotations

import re
from typing import Any

from psr.config import ReviewConfig
from psr.models import Finding, extract_snippet, make_finding_id
from psr.parser import (
    JavaLoopInfo,
    JavaMethodInfo,
    JavaTypeInfo,
    annotation_simple_name,
    build_line_starts,
    extract_java_loops,
    extract_mybatis_blocks,
    find_matching_delim,
    mask_sql,
    offset_to_line,
    split_ident_tokens,
    split_lines_lf,
)

_CALL_RE = re.compile(r"(?<![.\w$])(?:this\s*\.\s*)?([A-Za-z_$][\w$]*)\s*\.\s*([A-Za-z_$][\w$]*)\s*\(")
_METHOD_REF_RE = re.compile(r"(?<![.\w$])(?:this\s*\.\s*)?([A-Za-z_$][\w$]*)\s*::\s*([A-Za-z_$][\w$]*)")
_LOOP_HEAVY_NEW_RE = re.compile(
    r"\b(?:Pattern\s*\.\s*compile\s*\(|new\s+(?:ObjectMapper|SimpleDateFormat|Gson|RestTemplate)\s*\()"
)
_SLEEP_RE = re.compile(r"\bThread\s*\.\s*sleep\s*\(")
_UNBOUNDED_JAVA_RE = re.compile(
    r"(?<![.\w$])(?:this\s*\.\s*)?([A-Za-z_$][\w$]*)\s*\.\s*(?:"
    r"selectList\s*\(\s*(?:null|new\s+(?:Lambda)?QueryWrapper\s*(?:<[^>]*>)?\s*\(\s*\)|Wrappers\s*\.\s*(?:emptyWrapper|lambdaQuery|query)\s*\(\s*\))\s*\)"
    r"|findAll\s*\(\s*\)"
    r")"
)
_LEADING_LIKE_RE = re.compile(
    r"\bLIKE\s+(?:['\"]%|concat\s*\(\s*['\"]%)",
    re.IGNORECASE,
)
_SQL_BOUNDED_RE = re.compile(
    r"\b(?:LIMIT|OFFSET|ROWNUM|FETCH\s+FIRST|TOP\s+\d+|COUNT\s*\(|SUM\s*\(|AVG\s*\(|MAX\s*\(|MIN\s*\(|EXISTS\s*\()",
    re.IGNORECASE,
)
_SINGLE_ID_WHERE_RE = re.compile(
    r"\bWHERE\b(?![^;]*\bOR\b)[^;]*\b(?:\w+\.)?id\s*=\s*(?:#\{|\?)",
    re.IGNORECASE,
)
_BOUNDED_ID_TOKENS = frozenset({
    "page", "paged", "paging", "count", "exists", "total", "sum", "check", "one", "first", "top", "single",
})
_BOUNDED_ID_PAIRS = frozenset({("by", "id"), ("by", "key"), ("by", "code"), ("by", "pk")})
_TOP_NUM_TOKEN_RE = re.compile(r"^top\d+$")
_XML_TAG_RE = re.compile(r"<[^>]+>")
_XML_PAGE_INCLUDE_RE = re.compile(r'<include\b[^>]*refid\s*=\s*["\'][^"\']*(?:page|limit)[^"\']*["\']', re.IGNORECASE)
_AFTER_COMMIT_RE = re.compile(r"\b(?:registerSynchronization|afterCommit|afterCompletion)\b")
_SINGLE_STMT_BRANCH_RE = re.compile(r"^(?:if\s*\(|else\b|case\b[^:]*->|default\s*->)")
_IGNORE_RECEIVERS = frozenset({
    "this", "super", "System", "Math", "Objects", "Collections", "Arrays", "Optional",
    "Stream", "Collectors", "String", "Integer", "Long", "BigDecimal", "LocalDate",
    "LocalDateTime", "Instant", "Duration", "List", "Map", "Set", "log", "logger",
    "LOG", "LOGGER", "Assert", "Assertions", "StringUtils", "CollUtil", "CollectionUtils",
    "BeanUtils", "BeanUtil", "StrUtil", "ObjectUtil", "DateUtil", "NumberUtil",
})
_ASSIGN_RE = re.compile(r"\b([a-z_$][\w$]*)\s*(?:=(?!=)|\+=|-=|\*=|/=|\+\+|--)")
_MUTATE_ARG_RE = re.compile(r"\b([a-z_$][\w$]*)\s*\.\s*(?:set|add|put|remove|clear|append|push|pop)[A-Z0-9_]\w*\s*\(")
_VAR_TYPE_LOCAL_RE = re.compile(r"\b([A-Z][A-Za-z0-9_$]*)(?:\s*<[^>;{]*>)?\s+([a-z_$][\w$]*)\s*(?:[=,;)])")
_IDENT_TOKEN_RE = re.compile(r"\b([a-z_$][\w$]*)\b")


def _line_hit(line: int, added_lines: set[int] | None) -> bool:
    return added_lines is None or line in added_lines


def _span_hit(start_line: int, end_line: int, added_lines: set[int] | None) -> bool:
    if added_lines is None:
        return True
    return any(ln in added_lines for ln in range(start_line, end_line + 1))


def _ends_with_any(name: str, suffixes: tuple[str, ...]) -> bool:
    return any(name.endswith(s) and len(name) > len(s) - 1 for s in suffixes)


def _is_db_receiver(recv: str, type_map: dict[str, str], cfg: ReviewConfig) -> bool:
    if recv in _IGNORE_RECEIVERS:
        return False
    if recv in cfg.db_receiver_names or _ends_with_any(recv, cfg.db_receiver_suffixes):
        return True
    declared_type = type_map.get(recv, "")
    if declared_type and (declared_type in cfg.db_receiver_names or _ends_with_any(declared_type, cfg.db_receiver_suffixes)):
        return True
    return False


def _is_rpc_receiver(recv: str, type_map: dict[str, str], cfg: ReviewConfig) -> bool:
    if recv in _IGNORE_RECEIVERS:
        return False
    if recv in cfg.rpc_receiver_names or _ends_with_any(recv, cfg.rpc_receiver_suffixes):
        return True
    declared_type = type_map.get(recv, "")
    if declared_type and (declared_type in cfg.rpc_receiver_names or _ends_with_any(declared_type, cfg.rpc_receiver_suffixes)):
        return True
    return False


def _is_mq_receiver(recv: str, type_map: dict[str, str], cfg: ReviewConfig) -> bool:
    if recv in cfg.mq_receiver_names:
        return True
    declared_type = type_map.get(recv, "")
    return declared_type in cfg.mq_receiver_names


def _is_batch_method(method_name: str, cfg: ReviewConfig) -> bool:
    low = method_name.lower()
    return any(m in low for m in cfg.batch_method_markers)


def _is_duplicate_candidate_receiver(recv: str, class_fields: dict[str, str], cfg: ReviewConfig) -> bool:
    if recv in _IGNORE_RECEIVERS:
        return False
    if recv in cfg.duplicate_static_receivers:
        return True
    if _ends_with_any(recv, cfg.duplicate_receiver_suffixes):
        return True
    if recv in class_fields:
        ftype = class_fields[recv]
        if ftype in cfg.duplicate_static_receivers or _ends_with_any(ftype, cfg.duplicate_receiver_suffixes):
            return True
        if _is_db_receiver(recv, class_fields, cfg) or _is_rpc_receiver(recv, class_fields, cfg):
            return True
    return False


def _is_read_method(method_name: str, cfg: ReviewConfig) -> bool:
    if method_name in ("equals", "hashCode", "toString", "getClass", "size", "isEmpty", "length"):
        return False
    low = method_name.lower()
    for wp in cfg.duplicate_write_prefixes:
        if low.startswith(wp.lower()):
            return False
    for rp in cfg.duplicate_read_prefixes:
        if method_name == rp or low.startswith(rp.lower()):
            return True
    return False


def _is_write_method(method_name: str, cfg: ReviewConfig) -> bool:
    low = method_name.lower()
    return any(low.startswith(wp.lower()) for wp in cfg.duplicate_write_prefixes)


def _build_finding(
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
    sev = severity_override or spec.severity
    conf = confidence_override or spec.confidence
    el = end_line or line
    return Finding(
        id=make_finding_id(rule_id, rel_file, line, symbol),
        rule_id=rule_id,
        category=spec.category,
        severity=sev,
        confidence=conf,
        file=rel_file,
        line=line,
        end_line=el,
        symbol=symbol,
        reason=reason,
        fix_suggestion=spec.fix_hint,
        snippet=extract_snippet(lines, line, el),
        evidence=evidence,
    )


def _is_bounded_block_id(block_id: str) -> bool:
    """按驼峰/下划线词元边界判断 MyBatis block id 是否属于分页/聚合/单条查询，避免子串误豁免。"""
    toks = split_ident_tokens(block_id)
    if any(t in _BOUNDED_ID_TOKENS or _TOP_NUM_TOKEN_RE.match(t) for t in toks):
        return True
    for i in range(len(toks) - 1):
        if (toks[i], toks[i + 1]) in _BOUNDED_ID_PAIRS:
            return True
    return False


def _innermost_loop_for_pos(loops: list[JavaLoopInfo], pos: int) -> JavaLoopInfo | None:
    containing = [lp for lp in loops if lp.body_start <= pos < lp.body_end]
    if not containing:
        return None
    return min(containing, key=lambda lp: lp.body_end - lp.body_start)


def _scan_method_loops(
    rel_file: str,
    source: str,
    masked: str,
    lines: list[str],
    line_starts: list[int],
    method: JavaMethodInfo,
    type_map: dict[str, str],
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    if method.body_start < 0:
        return findings

    loops = extract_java_loops(source, masked, line_starts, method.body_start + 1, method.body_end)
    if not loops:
        return findings

    seg = masked[method.body_start + 1:method.body_end]
    base_off = method.body_start + 1

    # 1. 循环内 DB / RPC 调用（含方法引用 mapper::selectById）
    seen_pos: set[int] = set()
    for regex in (_CALL_RE, _METHOD_REF_RE):
        for m in regex.finditer(seg):
            abs_pos = base_off + m.start()
            if abs_pos in seen_pos:
                continue
            loop = _innermost_loop_for_pos(loops, abs_pos)
            if loop is None:
                continue
            recv, mname = m.group(1), m.group(2)
            call_line = offset_to_line(line_starts, abs_pos)
            if not (_line_hit(call_line, added_lines) or _line_hit(loop.header_line, added_lines)):
                continue

            if cfg.is_enabled("PERF_LOOP_DB_CALL") and _is_db_receiver(recv, type_map, cfg):
                if loop.is_partition_loop and _is_batch_method(mname, cfg):
                    continue
                seen_pos.add(abs_pos)
                findings.append(
                    _build_finding(
                        cfg,
                        "PERF_LOOP_DB_CALL",
                        rel_file,
                        lines,
                        call_line,
                        f"{recv}.{mname}",
                        f"在 {loop.kind} 循环（第 L{loop.header_line} 行）内调用数据库方法 {recv}.{mname}()，存在 N+1 性能风险",
                        evidence=f"method={method.name}, loop={loop.kind}@L{loop.header_line}",
                    )
                )
            elif cfg.is_enabled("PERF_LOOP_RPC_CALL") and _is_rpc_receiver(recv, type_map, cfg):
                if loop.is_partition_loop and _is_batch_method(mname, cfg):
                    continue
                seen_pos.add(abs_pos)
                findings.append(
                    _build_finding(
                        cfg,
                        "PERF_LOOP_RPC_CALL",
                        rel_file,
                        lines,
                        call_line,
                        f"{recv}.{mname}",
                        f"在 {loop.kind} 循环（第 L{loop.header_line} 行）内发起远程调用 {recv}.{mname}()，高并发下会放大 RT 并拖垮下游",
                        evidence=f"method={method.name}, loop={loop.kind}@L{loop.header_line}",
                    )
                )

    # 2. 循环内重复构造高开销对象（Pattern.compile / new ObjectMapper / SimpleDateFormat / Gson / RestTemplate）
    if cfg.is_enabled("PERF_LOOP_INVARIANT"):
        for m in _LOOP_HEAVY_NEW_RE.finditer(seg):
            abs_pos = base_off + m.start()
            loop = _innermost_loop_for_pos(loops, abs_pos)
            if loop is None:
                continue
            call_line = offset_to_line(line_starts, abs_pos)
            if not (_line_hit(call_line, added_lines) or _line_hit(loop.header_line, added_lines)):
                continue
            expr = re.sub(r"\s+", " ", m.group(0)).rstrip("(").strip()
            findings.append(
                _build_finding(
                    cfg,
                    "PERF_LOOP_INVARIANT",
                    rel_file,
                    lines,
                    call_line,
                    expr,
                    f"在 {loop.kind} 循环（第 L{loop.header_line} 行）内重复执行高开销构造 {expr}()，每次迭代均会重复编译/初始化",
                    evidence=f"method={method.name}, loop={loop.kind}@L{loop.header_line}",
                )
            )

    return findings


def _dominates(prev_path: tuple[int, ...], cur_path: tuple[int, ...]) -> bool:
    return len(prev_path) <= len(cur_path) and cur_path[:len(prev_path)] == prev_path


def _normalize_args(raw_args: str) -> str:
    return re.sub(r"\s+", "", raw_args.strip())


def _extract_arg_idents(masked_args: str) -> set[str]:
    return {m.group(1) for m in _IDENT_TOKEN_RE.finditer(masked_args) if m.group(1) not in ("true", "false", "null", "new")}


def _scan_duplicate_calls(
    rel_file: str,
    source: str,
    masked: str,
    lines: list[str],
    line_starts: list[int],
    method: JavaMethodInfo,
    class_fields: dict[str, str],
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """检测同一方法有效支配路径上相同操作（查询/RPC/序列化）重复执行（分支隔离 + 写操作/重赋值失效）。"""
    if not cfg.is_enabled("PERF_DUPLICATE_CALL") or method.body_start < 0:
        return []

    findings: list[Finding] = []
    # 按顶层语句和花括号维护分支路径栈，确保 if / else / switch / catch 互斥分支不串扰
    branch_seq = 0
    path_stack: list[int] = [0]
    # signature -> list of (path_tuple, first_line, receiver, arg_idents)
    seen_calls: dict[tuple[str, str, str], list[tuple[tuple[int, ...], int, str, set[str]]]] = {}
    reported_lines: set[int] = set()

    body_s = method.body_start + 1
    body_e = method.body_end
    stmt_start = body_s
    i = body_s
    paren = 0

    def process_statement(s_idx: int, e_idx: int, cur_path: tuple[int, ...], *, ended_by_semi: bool = False) -> None:
        nonlocal seen_calls, branch_seq
        seg_masked = masked[s_idx:e_idx]
        if not seg_masked.strip():
            return

        # 跳过循环头（while/for 条件内每次迭代求值，不算同路径重复）
        stripped = seg_masked.lstrip()
        if re.match(r"^(?:for|while)\s*\(", stripped):
            return

        # 无花括号单语句 if/else 或 Java 14+ 箭头 switch 分支（case ... -> stmt;）使用独立临时子路径
        eff_path = cur_path
        if ended_by_semi and _SINGLE_STMT_BRANCH_RE.match(stripped):
            branch_seq += 1
            eff_path = cur_path + (branch_seq,)

        # 记录本语句内的所有调用，按源码顺序处理（先查后失效）
        events: list[tuple[int, str, Any]] = []
        for m in _CALL_RE.finditer(seg_masked):
            events.append((s_idx + m.start(), "call", m))
        for m in _ASSIGN_RE.finditer(seg_masked):
            events.append((s_idx + m.start(), "assign", m.group(1)))
        for m in _MUTATE_ARG_RE.finditer(seg_masked):
            events.append((s_idx + m.start(), "assign", m.group(1)))
        events.sort(key=lambda x: x[0])

        # 检测是否是 `var = call(...)`：等号左边的赋值目标在调用之后才生效，不影响本次调用判断
        for abs_pos, kind, payload in events:
            if kind == "assign":
                var_name = str(payload)
                for sig in list(seen_calls.keys()):
                    kept = [rec for rec in seen_calls[sig] if var_name not in rec[3]]
                    if kept:
                        seen_calls[sig] = kept
                    else:
                        del seen_calls[sig]
                continue

            m_call = payload
            recv, mname = m_call.group(1), m_call.group(2)
            lp = s_idx + m_call.end() - 1
            rp = find_matching_delim(masked, lp, "(", ")", limit=body_e)
            if rp == -1:
                continue

            if _is_write_method(mname, cfg):
                for sig in list(seen_calls.keys()):
                    kept = [rec for rec in seen_calls[sig] if rec[2] != recv]
                    if kept:
                        seen_calls[sig] = kept
                    else:
                        del seen_calls[sig]
                continue

            if not _is_duplicate_candidate_receiver(recv, class_fields, cfg):
                continue
            if not _is_read_method(mname, cfg):
                continue

            raw_args = source[lp + 1:rp]
            masked_args = masked[lp + 1:rp]
            if "->" in masked_args or "::" in masked_args:
                continue
            norm_args = _normalize_args(raw_args)
            arg_idents = _extract_arg_idents(masked_args)
            call_line = offset_to_line(line_starts, abs_pos)
            sig = (recv, mname, norm_args)

            prior = seen_calls.get(sig, [])
            dom = next((rec for rec in prior if _dominates(rec[0], eff_path)), None)
            if dom is not None and dom[1] != call_line:
                first_line = dom[1]
                if call_line not in reported_lines and (_line_hit(call_line, added_lines) or _line_hit(first_line, added_lines)):
                    reported_lines.add(call_line)
                    disp_args = raw_args.strip()
                    if len(disp_args) > 48:
                        disp_args = disp_args[:45] + "..."
                    findings.append(
                        _build_finding(
                            cfg,
                            "PERF_DUPLICATE_CALL",
                            rel_file,
                            lines,
                            call_line,
                            f"{recv}.{mname}",
                            f"方法 {method.name}() 内第 L{call_line} 行与第 L{first_line} 行重复执行相同操作 {recv}.{mname}({disp_args})，中间未见相关写入或参数变更",
                            evidence=f"first_call=L{first_line}, duplicate_call=L{call_line}, method={method.name}",
                        )
                    )
            else:
                seen_calls.setdefault(sig, []).append((eff_path, call_line, recv, arg_idents))

    while i < body_e:
        ch = masked[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{" and paren == 0:
            process_statement(stmt_start, i, tuple(path_stack), ended_by_semi=False)
            branch_seq += 1
            path_stack.append(branch_seq)
            stmt_start = i + 1
        elif ch == "}" and paren == 0:
            process_statement(stmt_start, i, tuple(path_stack), ended_by_semi=False)
            if len(path_stack) > 1:
                path_stack.pop()
            stmt_start = i + 1
        elif ch == ";" and paren == 0:
            process_statement(stmt_start, i + 1, tuple(path_stack), ended_by_semi=True)
            stmt_start = i + 1
        elif ch == ":" and paren == 0:
            head = masked[stmt_start:i].lstrip()
            if re.match(r"^(?:case\b|default\b)", head):
                if len(path_stack) > 1:
                    path_stack.pop()
                branch_seq += 1
                path_stack.append(branch_seq)
                stmt_start = i + 1
        i += 1
    process_statement(stmt_start, body_e, tuple(path_stack), ended_by_semi=False)
    return findings


def _scan_tx_remote_calls(
    rel_file: str,
    source: str,
    masked: str,
    lines: list[str],
    line_starts: list[int],
    type_info: JavaTypeInfo,
    method: JavaMethodInfo,
    type_map: dict[str, str],
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    if not cfg.is_enabled("PERF_TX_REMOTE_CALL") or method.body_start < 0:
        return []
    class_tx = any(annotation_simple_name(a) == "Transactional" for a in type_info.annotations)
    method_tx = any(annotation_simple_name(a) == "Transactional" for a in method.annotations)
    if not method_tx and not (class_tx and method.visibility == "public"):
        return []
    class_hdr_end = offset_to_line(line_starts, type_info.body_start)
    tx_annot_hit = (
        (method_tx and _span_hit(method.annot_start_line, method.start_line, added_lines))
        or (class_tx and method.visibility == "public" and _span_hit(type_info.start_line, class_hdr_end, added_lines))
    )

    seg = masked[method.body_start + 1:method.body_end]
    base_off = method.body_start + 1

    # 识别 afterCommit / registerSynchronization 回调区间予以豁免
    exempt_spans: list[tuple[int, int]] = []
    for m_ac in _AFTER_COMMIT_RE.finditer(seg):
        abs_ac = base_off + m_ac.start()
        lp = masked.find("(", abs_ac, method.body_end)
        if lp != -1:
            rp = find_matching_delim(masked, lp, "(", ")", limit=method.body_end)
            if rp != -1:
                exempt_spans.append((lp, rp))
        ob = masked.find("{", abs_ac, method.body_end)
        if ob != -1 and ob - abs_ac < 80:
            cb = find_matching_delim(masked, ob, "{", "}", limit=method.body_end)
            if cb != -1:
                exempt_spans.append((ob, cb))

    def in_exempt(pos: int) -> bool:
        return any(s <= pos <= e for s, e in exempt_spans)

    findings: list[Finding] = []
    for m in _CALL_RE.finditer(seg):
        abs_pos = base_off + m.start()
        if in_exempt(abs_pos):
            continue
        recv, mname = m.group(1), m.group(2)
        if not (_is_rpc_receiver(recv, type_map, cfg) or _is_mq_receiver(recv, type_map, cfg)):
            continue
        call_line = offset_to_line(line_starts, abs_pos)
        if not (_line_hit(call_line, added_lines) or tx_annot_hit):
            continue
        kind_label = "MQ 发送" if _is_mq_receiver(recv, type_map, cfg) else "远程 HTTP/RPC 调用"
        findings.append(
            _build_finding(
                cfg,
                "PERF_TX_REMOTE_CALL",
                rel_file,
                lines,
                call_line,
                f"{recv}.{mname}",
                f"@Transactional 方法 {method.name}() 事务内直接执行{kind_label} {recv}.{mname}()，外部超时或回滚易引发长事务与数据不一致",
                evidence=f"method={method.name}@L{method.start_line}",
            )
        )

    for m_sl in _SLEEP_RE.finditer(seg):
        abs_pos = base_off + m_sl.start()
        if in_exempt(abs_pos):
            continue
        call_line = offset_to_line(line_starts, abs_pos)
        if not (_line_hit(call_line, added_lines) or tx_annot_hit):
            continue
        findings.append(
            _build_finding(
                cfg,
                "PERF_TX_REMOTE_CALL",
                rel_file,
                lines,
                call_line,
                "Thread.sleep",
                f"@Transactional 方法 {method.name}() 内调用 Thread.sleep()，会长时间占用数据库连接与行锁",
                evidence=f"method={method.name}@L{method.start_line}",
            )
        )

    return findings


def scan_java_perf(
    rel_file: str,
    source: str,
    masked: str,
    line_starts: list[int],
    types: list[JavaTypeInfo],
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> tuple[list[Finding], list[dict[str, Any]]]:
    """扫描单个 Java 文件的性能/SQL 规则，并收集事务热点供 AI 复核。"""
    lines = split_lines_lf(source)
    findings: list[Finding] = []
    hotspots: list[dict[str, Any]] = []

    for tinfo in types:
        class_fields = {f.name: f.type_name for f in tinfo.fields}
        class_tx = any(annotation_simple_name(a) == "Transactional" for a in tinfo.annotations)
        class_hdr_end = offset_to_line(line_starts, tinfo.body_start)
        class_tx_hit = class_tx and _span_hit(tinfo.start_line, class_hdr_end, added_lines)
        for method in tinfo.methods:
            if method.body_start < 0:
                continue
            # 合并类字段类型 + 方法参数类型 + 局部变量类型
            type_map = dict(class_fields)
            for p in method.params:
                type_map[p.name] = p.type_name
            seg_masked = masked[method.body_start + 1:method.body_end]
            for m_vt in _VAR_TYPE_LOCAL_RE.finditer(seg_masked):
                type_map.setdefault(m_vt.group(2), m_vt.group(1))

            findings.extend(_scan_method_loops(rel_file, source, masked, lines, line_starts, method, type_map, cfg, added_lines))
            findings.extend(_scan_duplicate_calls(rel_file, source, masked, lines, line_starts, method, class_fields, cfg, added_lines))
            findings.extend(_scan_tx_remote_calls(rel_file, source, masked, lines, line_starts, tinfo, method, type_map, cfg, added_lines))

            # Java 侧无界查询（selectList(null) / findAll()）
            if cfg.is_enabled("PERF_UNBOUNDED_QUERY"):
                base_off = method.body_start + 1
                for m_ub in _UNBOUNDED_JAVA_RE.finditer(seg_masked):
                    recv = m_ub.group(1)
                    if not (_is_db_receiver(recv, type_map, cfg) or recv.endswith("Service")):
                        continue
                    call_line = offset_to_line(line_starts, base_off + m_ub.start())
                    if not _line_hit(call_line, added_lines):
                        continue
                    expr = re.sub(r"\s+", " ", m_ub.group(0)).strip()
                    findings.append(
                        _build_finding(
                            cfg,
                            "PERF_UNBOUNDED_QUERY",
                            rel_file,
                            lines,
                            call_line,
                            expr,
                            f"调用 {expr} 拉取全表记录且无分页/条数上限，表数据膨胀后易触发慢查询或 OOM",
                            evidence=f"method={method.name}",
                        )
                    )

            # 收集变更的 @Transactional 写方法摘要（同时支持方法级与类级 @Transactional）供 LLM 深挖跨方法 RPC/锁问题
            method_tx = any(annotation_simple_name(a) == "Transactional" for a in method.annotations)
            is_tx_method = method_tx or (class_tx and method.visibility == "public" and method.return_type != "<init>")
            if is_tx_method:
                if _span_hit(method.annot_start_line, method.end_line, added_lines) or class_tx_hit:
                    hotspots.append({
                        "kind": "transactional_method",
                        "file": rel_file,
                        "line": method.start_line,
                        "symbol": f"{tinfo.name}.{method.name}",
                        "note": "@Transactional 变更方法，供复核是否存在跨方法 RPC、长事务或自调用失效",
                    })

    return findings, hotspots


def scan_mybatis_xml_perf(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """扫描 MyBatis Mapper XML 中的无分页查询与左通配 LIKE。"""
    lines = split_lines_lf(source)
    findings: list[Finding] = []
    blocks = extract_mybatis_blocks(source)
    if not blocks:
        return findings

    for blk in blocks:
        if blk.tag != "select":
            continue
        if not _span_hit(blk.start_line, blk.end_line, added_lines):
            continue

        # 1. 左通配 LIKE '%...'（按 body_start_line + 相对换行精确计算行号，兼容多行 <select ...> 开始标签）
        if cfg.is_enabled("PERF_LEADING_WILDCARD_LIKE"):
            body_lines = blk.clean_body.split("\n")
            for idx, bline in enumerate(body_lines):
                if _LEADING_LIKE_RE.search(bline):
                    ln = blk.body_start_line + idx
                    if _line_hit(ln, added_lines):
                        findings.append(
                            _build_finding(
                                cfg,
                                "PERF_LEADING_WILDCARD_LIKE",
                                rel_file,
                                lines,
                                ln,
                                blk.block_id,
                                f"MyBatis <select id=\"{blk.block_id}\"> 包含左通配 LIKE '%...'，将导致 B+Tree 索引失效触发全表扫描",
                                evidence=f"xml_block={blk.block_id}",
                            )
                        )

        # 2. 无分页/无上限 SELECT
        if cfg.is_enabled("PERF_UNBOUNDED_QUERY"):
            if _is_bounded_block_id(blk.block_id) or _XML_PAGE_INCLUDE_RE.search(blk.clean_body):
                continue
            plain_sql = _XML_TAG_RE.sub(" ", blk.clean_body)
            if not re.search(r"\bSELECT\b", plain_sql, re.IGNORECASE):
                continue
            if _SQL_BOUNDED_RE.search(plain_sql) or _SINGLE_ID_WHERE_RE.search(plain_sql):
                continue
            findings.append(
                _build_finding(
                    cfg,
                    "PERF_UNBOUNDED_QUERY",
                    rel_file,
                    lines,
                    blk.start_line,
                    blk.block_id,
                    f"MyBatis <select id=\"{blk.block_id}\"> 缺少 LIMIT/分页上限且非聚合或主键单行查询，存在大表拉爆内存风险",
                    evidence=f"xml_block={blk.block_id}@L{blk.start_line}-L{blk.end_line}",
                    end_line=min(blk.end_line, blk.start_line + 4),
                )
            )

    return findings


def scan_sql_perf(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """扫描独立 .sql 文件中的左通配 LIKE（仅针对变更行）。"""
    if not cfg.is_enabled("PERF_LEADING_WILDCARD_LIKE"):
        return []
    lines = split_lines_lf(source)
    clean = mask_sql(source, mask_strings=False)
    line_starts = build_line_starts(source)
    findings: list[Finding] = []
    for m in _LEADING_LIKE_RE.finditer(clean):
        ln = offset_to_line(line_starts, m.start())
        if not _line_hit(ln, added_lines):
            continue
        findings.append(
            _build_finding(
                cfg,
                "PERF_LEADING_WILDCARD_LIKE",
                rel_file,
                lines,
                ln,
                "LIKE '%...'",
                "SQL 语句使用左通配 LIKE '%...'，无法走普通索引前缀匹配",
            )
        )
    return findings
