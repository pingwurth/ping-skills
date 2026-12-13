"""义务账本解析器：确定性拆解详设文档（D001..）与需规文档（R001..），防 LLM 复核跳段失忆。

- 围栏代码块感知（绝不把 ``` 里的 `##` 当章节切开）
- 既原生支持 design-doc-writer 标准文档结构，也兼容外部自由格式详设/PRD（按 H2/H3 章节、表格行与要点拆条并记录原文行号区间）
- 自动提取硬探针字面量（路由、表名、缓存键前缀、权限串、错误码、状态码、术语 _Avoid_ 禁用别名、OUT 项）
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import ImError, parse_fences_with_status, read_raw

_H2_RE = re.compile(r"^##\s+(.+?)\s*$")
_H3_RE = re.compile(r"^###\s+(.+?)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(.+?)\s*$")
_BOLD_LEAD_RE = re.compile(r"^\s*\*\*([^*]{1,40})\*\*\s*[:：]?\s*(.*)$")
_STATE_EDGE_RE = re.compile(r"^\s*([A-Za-z0-9_\[\]*]+)\s*-->\s*([A-Za-z0-9_\[\]*]+)(?:\s*:\s*(.+))?$")
_AVOID_RE = re.compile(r"^_Avoid_\s*[:：]\s*(.+)$", re.I)

# 硬探针字面量提取
_HTTP_VERB_ROUTE_RE = re.compile(r"\b(?:GET|POST|PUT|DELETE|PATCH)\s+(/[a-zA-Z0-9_./{}-]{2,})")
_API_ROUTE_RE = re.compile(r"(?<![A-Za-z0-9_.-])(/(?:api|admin-api|app-api|open-api|rpc|v\d+)(?:/[a-zA-Z0-9_.{}-]+)+)")
_BACKTICK_ROUTE_RE = re.compile(r"`(/[a-zA-Z][a-zA-Z0-9_.{}-]*(?:/[a-zA-Z0-9_.{}-]+)+)`")
_BARE_ROUTE_RE = re.compile(r"(?<![A-Za-z0-9_.-])(/[a-zA-Z][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_.{}-]+)+)")
_FS_ROOT_PREFIXES = ("/var/", "/etc/", "/tmp/", "/opt/", "/usr/", "/home/", "/data/", "/mnt/", "/proc/", "/dev/", "/logs/", "/root/")
_FILE_EXT_RE = re.compile(r"\.(?:csv|log|txt|json|xml|md|yml|yaml|sql|java|ts|tsx|js|jsx|py|go|pdf|xlsx|xls|docx|zip|tar|gz|png|jpg|html)$", re.I)
_SCOPE_IN_RE = re.compile(r"\bIN\b|本期", re.I)
_SCOPE_OUT_RE = re.compile(r"\bOUT\b|不做", re.I)
_TABLE_NAME_RE = re.compile(r"\b(t_[a-z][a-z0-9_]{2,}|sys_[a-z][a-z0-9_]{2,}|biz_[a-z][a-z0-9_]{2,})\b")
_CACHE_KEY_RE = re.compile(r"`([a-zA-Z0-9_-]+(?::[a-zA-Z0-9_-]+)+)(?::\{[^}]+\})?`")
_PERM_RE = re.compile(r"\b([a-z][a-z0-9_-]*:[a-z][a-z0-9_-]*(?::[a-z][a-z0-9_-]*)?)\b")
_SIG_LINE_RE = re.compile(r"^\s*签名\s*[:：]\s*`?([^`]+?)`?\s*$")
_TC_ID_RE = re.compile(r"\b(TC-\d+)\b")
_Q_ID_RE = re.compile(r"\b(Q\d{2,4})\b")
_ADR_ID_RE = re.compile(r"\b(ADR-\d{3,4})\b")


def _split_sections(text: str, doc_display: str = "") -> list[dict[str, Any]]:
    """围栏感知切分 Markdown H2 章节，保留精确起止行号（1-indexed）；任意未闭合围栏吞掉后续内容时立即报错拦截。"""
    lines = text.split("\n")
    fences, unclosed_line = parse_fences_with_status(lines)
    if unclosed_line is not None:
        tail_lines = [ln for ln in lines[unclosed_line:] if ln.strip()]
        if tail_lines:
            swallowed_h2 = [
                f"L{idx} `{ln.strip()}`"
                for idx, ln in enumerate(lines[unclosed_line:], unclosed_line + 1)
                if _H2_RE.match(ln)
            ]
            where = f"`{doc_display}` " if doc_display else ""
            detail = f"吞掉了后续章节（{', '.join(swallowed_h2[:5])}）" if swallowed_h2 else f"吞掉了末尾 {len(tail_lines)} 行正文/表格"
            raise ImError(
                f"文档 {where}第 {unclosed_line} 行的代码块围栏未闭合，{detail}，会导致相关义务项与探针静默丢失",
                "补齐未闭合的 ``` / ~~~ 围栏后重试",
            )
    sections: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for idx, (ln, in_fence) in enumerate(zip(lines, fences), 1):
        if not in_fence:
            m2 = _H2_RE.match(ln)
            if m2:
                if cur is not None:
                    cur["line_end"] = idx - 1
                    sections.append(cur)
                cur = {
                    "title": m2.group(1).strip(),
                    "line_start": idx,
                    "line_end": len(lines),
                    "lines": [],
                    "fences": [],
                }
                continue
        if cur is not None:
            cur["lines"].append((idx, ln))
            cur["fences"].append(in_fence)
    if cur is not None:
        cur["line_end"] = len(lines)
        sections.append(cur)
    return sections


def _parse_tables(sec: dict[str, Any]) -> list[dict[str, Any]]:
    """抽取章节内的全部 Markdown 表格（忽略围栏内文本）。"""
    tables: list[dict[str, Any]] = []
    rows_buf: list[tuple[int, list[str]]] = []
    headers: list[str] | None = None
    in_table = False

    def flush():
        nonlocal headers, rows_buf, in_table
        if headers and rows_buf:
            tables.append({"headers": headers, "rows": list(rows_buf)})
        headers = None
        rows_buf = []
        in_table = False

    lines = sec["lines"]
    fences = sec["fences"]
    i = 0
    while i < len(lines):
        lineno, raw = lines[i]
        if fences[i]:
            flush()
            i += 1
            continue
        s = raw.strip()
        if "|" in s and i + 1 < len(lines) and not fences[i + 1] and _TABLE_SEP_RE.match(lines[i + 1][1]):
            flush()
            headers = [c.strip() for c in s.strip("|").split("|")]
            in_table = True
            i += 2
            continue
        if in_table:
            if "|" in s and not s.startswith("#"):
                cells = [c.strip() for c in s.strip("|").split("|")]
                if any(c and c != "……" for c in cells):
                    rows_buf.append((lineno, cells))
                i += 1
                continue
            flush()
        i += 1
    flush()
    return tables


def _extract_probe_tokens(text: str, *, allow_bare_route: bool = False) -> list[dict[str, str]]:
    """从一条义务文本中抽取确定性硬探针字面量（路由、表名、缓存键前缀、权限串；排除文件系统路径与带扩展名路径）。"""
    tokens: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, val: str):
        v = val.strip()
        if not v or len(v) < 3 or (kind, v) in seen:
            return
        seen.add((kind, v))
        tokens.append({"kind": kind, "value": v})

    route_rxs = [_HTTP_VERB_ROUTE_RE, _API_ROUTE_RE, _BACKTICK_ROUTE_RE]
    if allow_bare_route:
        route_rxs.append(_BARE_ROUTE_RE)
    for rx in route_rxs:
        for m in rx.finditer(text):
            route = m.group(1).rstrip(".,;)`\"'")
            if route.startswith("//") or route.lower().startswith(_FS_ROOT_PREFIXES) or _FILE_EXT_RE.search(route):
                continue
            # 去掉末尾占位符段便于匹配静态前缀
            static = re.sub(r"/\{[^}]+\}.*$", "", route)
            if len(static) >= 4:
                add("route", static)

    for m in _TABLE_NAME_RE.finditer(text):
        add("table", m.group(1))

    for m in _CACHE_KEY_RE.finditer(text):
        add("cache_key", m.group(1))

    for m in _PERM_RE.finditer(text):
        val = m.group(1)
        if val.startswith(("http:", "https:", "mailto:", "status:", "todo:")):
            continue
        if any(val.startswith(p) for p in ("cache:", "redis:")):
            continue
        # 排除已作为 cache_key 收入的前缀
        if any(t["kind"] == "cache_key" and val in t["value"] for t in tokens):
            continue
        add("permission", val)

    return tokens


def _make_item(
    item_id: str,
    doc_kind: str,
    doc_path: str,
    section: str,
    category: str,
    text: str,
    line_start: int,
    line_end: int,
    kind: str = "MUST",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean = " ".join(text.split())
    item: dict[str, Any] = {
        "id": item_id,
        "doc_kind": doc_kind,
        "doc_path": doc_path,
        "section": section,
        "category": category,
        "kind": kind,  # MUST | OUT | AVOID | DEFERRED | NON_CODE
        "text": clean[:360],
        "line_start": line_start,
        "line_end": line_end,
        "probe_tokens": _extract_probe_tokens(clean, allow_bare_route=(category == "interface")) if kind == "MUST" else [],
    }
    if extra:
        item.update(extra)
    return item


def extract_design_obligations(doc_path: Path, doc_display: str) -> dict[str, Any]:
    """从详设文档确定性抽取 D001..D0nn 原子义务项与章节索引。"""
    text = read_raw(doc_path)
    sections = _split_sections(text, doc_display)
    items: list[dict[str, Any]] = []
    seq = 0

    def next_id() -> str:
        nonlocal seq
        seq += 1
        return f"D{seq:03d}"

    for sec in sections:
        title = sec["title"]
        tables = _parse_tables(sec)
        before_cnt = len(items)

        # 1. 接口设计：表格每行 + 签名行
        if "接口" in title:
            for tbl in tables:
                for lineno, cells in tbl["rows"]:
                    row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                    items.append(_make_item(next_id(), "design", doc_display, title, "interface", row_txt, lineno, lineno))
            for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                if not inf:
                    ms = _SIG_LINE_RE.match(raw)
                    if ms:
                        items.append(_make_item(next_id(), "design", doc_display, title, "signature", f"接口签名：{ms.group(1)}", lineno, lineno))

        # 2. 核心逻辑：网络调用清单 + H3 子域 + 状态机边
        elif "核心逻辑" in title or "流程" in title or "状态" in title:
            for tbl in tables:
                hdr_join = " ".join(tbl["headers"])
                if any(k in hdr_join for k in ("调用", "目标", "类型", "目标系统")):
                    for lineno, cells in tbl["rows"]:
                        row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                        items.append(_make_item(next_id(), "design", doc_display, title, "netcall", f"网络调用：{row_txt}", lineno, lineno))
            # H3 子域
            h3_blocks: list[tuple[str, int, int, list[str]]] = []
            cur_h3: tuple[str, int, list[str]] | None = None
            for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                if not inf:
                    m3 = _H3_RE.match(raw)
                    if m3:
                        if cur_h3 is not None:
                            h3_blocks.append((cur_h3[0], cur_h3[1], lineno - 1, cur_h3[2]))
                        cur_h3 = (m3.group(1).strip(), lineno, [])
                        continue
                if cur_h3 is not None and raw.strip():
                    cur_h3[2].append(raw.strip())
            if cur_h3 is not None:
                h3_blocks.append((cur_h3[0], cur_h3[1], sec["line_end"], cur_h3[2]))
            for h3_title, ls, le, body in h3_blocks:
                if "网络调用清单" in h3_title:
                    continue
                summary = "；".join(ln for ln in body if not ln.startswith("```") and not ln.startswith("participant"))[:280]
                items.append(_make_item(next_id(), "design", doc_display, f"{title} / {h3_title}", "core_logic",
                                        f"{h3_title}：{summary or '按子域流程实现'}", ls, le))
            # stateDiagram 状态迁移边
            in_state_diag = False
            for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                s = raw.strip()
                if inf and "stateDiagram" in s:
                    in_state_diag = True
                    continue
                if not inf:
                    in_state_diag = False
                    continue
                if in_state_diag:
                    me = _STATE_EDGE_RE.match(s)
                    if me:
                        lbl = f"（{me.group(3).strip()}）" if me.group(3) else ""
                        items.append(_make_item(next_id(), "design", doc_display, title, "state_transition",
                                                f"状态迁移：{me.group(1)} -> {me.group(2)}{lbl}", lineno, lineno))

        # 3. 数据库设计：每张表按其紧邻前置粗体表名归属 + 迁移要点
        elif "数据库" in title or "表设计" in title or "存储" in title:
            table_headings: list[tuple[int, str]] = []
            for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                if inf:
                    continue
                mb = _BOLD_LEAD_RE.match(raw)
                if mb and _TABLE_NAME_RE.search(mb.group(1)):
                    table_headings.append((lineno, mb.group(1).strip()))
                elif raw.strip().startswith(("迁移：", "迁移:", "索引：", "索引:")):
                    items.append(_make_item(next_id(), "design", doc_display, title, "db_migration", raw.strip(), lineno, lineno))
            for tbl in tables:
                cols = [r[1][0] for r in tbl["rows"] if r[1]]
                ls = tbl["rows"][0][0]
                le = tbl["rows"][-1][0]
                matched_name = ""
                for hline, hname in table_headings:
                    if hline < ls:
                        matched_name = hname
                    else:
                        break
                prefix = f"表 {matched_name} " if matched_name else "数据表 "
                items.append(_make_item(next_id(), "design", doc_display, title, "database",
                                        f"{prefix}字段/码值：{'、'.join(cols[:16])}", ls, le))

        # 4. 缓存设计
        elif "缓存" in title:
            for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                if inf:
                    continue
                s = raw.strip()
                if not s or s.startswith("（") or s.startswith(">"):
                    continue
                items.append(_make_item(next_id(), "design", doc_display, title, "cache", s, lineno, lineno))

        # 5. UI 与页面交互
        elif "UI" in title.upper() or "页面" in title or "交互" in title:
            for tbl in tables:
                for lineno, cells in tbl["rows"]:
                    row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                    items.append(_make_item(next_id(), "design", doc_display, title, "ui", row_txt, lineno, lineno))

        # 6. TDD 测试用例
        elif "TDD" in title.upper() or "测试用例" in title:
            for tbl in tables:
                for lineno, cells in tbl["rows"]:
                    row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                    tc_m = _TC_ID_RE.search(row_txt)
                    items.append(_make_item(
                        next_id(), "design", doc_display, title, "tdd_case", row_txt, lineno, lineno,
                        extra={"tc_id": tc_m.group(1)} if tc_m else None,
                    ))

        # 7. 决策与 ADR 索引
        elif "决策" in title or "ADR" in title.upper():
            for tbl in tables:
                for lineno, cells in tbl["rows"]:
                    row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                    q_m = _Q_ID_RE.search(row_txt)
                    adr_m = _ADR_ID_RE.search(row_txt)
                    extra = {}
                    if q_m:
                        extra["q_id"] = q_m.group(1)
                    if adr_m:
                        extra["adr_id"] = adr_m.group(1)
                    items.append(_make_item(next_id(), "design", doc_display, title, "decision", row_txt, lineno, lineno, extra=extra or None))

        # 8. 非功能性 / 灰度回滚 / 其它自由格式章节兜底（保证每个 H2 章节不漏！）
        if len(items) == before_cnt:
            if tables:
                for tbl in tables:
                    for lineno, cells in tbl["rows"]:
                        row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                        items.append(_make_item(next_id(), "design", doc_display, title, "general", row_txt, lineno, lineno))
            else:
                for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                    if inf:
                        continue
                    s = raw.strip()
                    if not s or s.startswith("（") or s.startswith(">"):
                        continue
                    mb = _BULLET_RE.match(raw)
                    mbold = _BOLD_LEAD_RE.match(raw)
                    if mb:
                        items.append(_make_item(next_id(), "design", doc_display, title, "general", mb.group(1), lineno, lineno))
                    elif mbold:
                        body = f"{mbold.group(1)}：{mbold.group(2)}".strip("：")
                        items.append(_make_item(next_id(), "design", doc_display, title, "general", body, lineno, lineno))
            if len(items) == before_cnt:
                non_empty = [ln.strip() for (_, ln), inf in zip(sec["lines"], sec["fences"]) if not inf and ln.strip() and not ln.strip().startswith("（")]
                if non_empty:
                    items.append(_make_item(next_id(), "design", doc_display, title, "section", " ".join(non_empty[:3]), sec["line_start"], sec["line_end"]))

    sec_index = [{"title": s["title"], "line_start": s["line_start"], "line_end": s["line_end"]} for s in sections]
    return {"doc_path": doc_display, "sections": sec_index, "items": items}


def extract_spec_obligations(
    spec_docs: list[tuple[Path, str]],
    design_fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从需规文档（requirements-analysis.md / 外部 PRD）确定性抽取 R001..R0mm；单文档模式由详设派生用户验收条款。"""
    items: list[dict[str, Any]] = []
    all_sections: list[dict[str, Any]] = []
    seq = 0

    def next_id() -> str:
        nonlocal seq
        seq += 1
        return f"R{seq:03d}"

    if not spec_docs and design_fallback is not None:
        # --single-doc 模式：优先从功能概述 / TDD / 决策 / UI / 接口派生端到端验收义务；
        # 若精简详设仅含核心逻辑/数据库/缓存，则兜底从全部详设义务派生（绝不空转或报不存在的“需规文档”错）
        preferred = [
            d for d in design_fallback.get("items", [])
            if d["category"] in ("tdd_case", "decision", "ui", "interface", "general", "section")
        ]
        source_items = preferred or list(design_fallback.get("items", []))
        for d in source_items:
            items.append(_make_item(
                next_id(), "spec-derived", d["doc_path"], d["section"], f"derived_{d['category']}",
                f"[单文档验收] {d['text']}", d["line_start"], d["line_end"],
                extra={"source_design_id": d["id"]},
            ))
        return {"docs": [design_fallback["doc_path"]], "mode": "single-doc", "sections": design_fallback.get("sections", []), "items": items}

    for doc_path, doc_display in spec_docs:
        text = read_raw(doc_path)
        sections = _split_sections(text, doc_display)
        for sec in sections:
            title = sec["title"]
            all_sections.append({"doc": doc_display, "title": title, "line_start": sec["line_start"], "line_end": sec["line_end"]})
            tables = _parse_tables(sec)
            before_cnt = len(items)

            # 1. 范围 IN / OUT（按词边界匹配；标题含 范围 或独立词 IN/OUT 且表头命中 IN/OUT 列即识别）
            if "范围" in title or _SCOPE_IN_RE.search(title) or _SCOPE_OUT_RE.search(title):
                for tbl in tables:
                    in_col = next((i for i, h in enumerate(tbl["headers"]) if _SCOPE_IN_RE.search(h)), None)
                    out_col = next((i for i, h in enumerate(tbl["headers"]) if _SCOPE_OUT_RE.search(h)), None)
                    for lineno, cells in tbl["rows"]:
                        if in_col is not None and in_col < len(cells) and cells[in_col] and cells[in_col] not in ("—", "-", "……"):
                            items.append(_make_item(next_id(), "spec", doc_display, title, "scope_in",
                                                    f"[IN 必实现] {cells[in_col]}", lineno, lineno, kind="MUST"))
                        if out_col is not None and out_col < len(cells) and cells[out_col] and cells[out_col] not in ("—", "-", "……"):
                            items.append(_make_item(next_id(), "spec", doc_display, title, "scope_out",
                                                    f"[OUT 禁越界] {cells[out_col]}", lineno, lineno, kind="OUT"))

            # 2. 术语表（收集 _Avoid_ 禁用别名给硬探针）
            elif "术语" in title:
                cur_term = ""
                for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                    if inf:
                        continue
                    mb = _BOLD_LEAD_RE.match(raw)
                    if mb:
                        cur_term = mb.group(1).strip()
                    ma = _AVOID_RE.match(raw.strip())
                    if ma:
                        aliases = [a.strip() for a in re.split(r"[、,，/]+", ma.group(1)) if a.strip()]
                        if aliases:
                            items.append(_make_item(
                                next_id(), "spec", doc_display, title, "glossary_avoid",
                                f"术语「{cur_term or '规范词'}」禁用别名：{'、'.join(aliases)}",
                                lineno, lineno, kind="AVOID", extra={"avoid_terms": aliases, "canonical": cur_term},
                            ))

            # 3. 决策表
            elif "决策" in title:
                for tbl in tables:
                    for lineno, cells in tbl["rows"]:
                        row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                        q_m = _Q_ID_RE.search(row_txt)
                        items.append(_make_item(
                            next_id(), "spec", doc_display, title, "spec_decision", row_txt, lineno, lineno,
                            extra={"q_id": q_m.group(1)} if q_m else None,
                        ))

            # 4. 未决与延期
            elif "延期" in title or "未决" in title:
                for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                    if inf:
                        continue
                    mb = _BULLET_RE.match(raw)
                    if mb:
                        items.append(_make_item(next_id(), "spec", doc_display, title, "deferred",
                                                f"[延期项勿擅自实现] {mb.group(1)}", lineno, lineno, kind="DEFERRED"))

            # 5. 背景与目标 / 外部 PRD 通用兜底
            if len(items) == before_cnt:
                if tables:
                    for tbl in tables:
                        for lineno, cells in tbl["rows"]:
                            row_txt = " | ".join(f"{h}={c}" for h, c in zip(tbl["headers"], cells) if c)
                            items.append(_make_item(next_id(), "spec", doc_display, title, "requirement", row_txt, lineno, lineno))
                else:
                    for (lineno, raw), inf in zip(sec["lines"], sec["fences"]):
                        if inf:
                            continue
                        s = raw.strip()
                        if not s or s.startswith("（") or s.startswith(">"):
                            continue
                        mb = _BULLET_RE.match(raw)
                        mbold = _BOLD_LEAD_RE.match(raw)
                        if mb:
                            items.append(_make_item(next_id(), "spec", doc_display, title, "requirement", mb.group(1), lineno, lineno))
                        elif mbold:
                            items.append(_make_item(next_id(), "spec", doc_display, title, "requirement",
                                                    f"{mbold.group(1)}：{mbold.group(2)}".strip("："), lineno, lineno))
                if len(items) == before_cnt:
                    non_empty = [ln.strip() for (_, ln), inf in zip(sec["lines"], sec["fences"]) if not inf and ln.strip() and not ln.strip().startswith("（")]
                    if non_empty:
                        items.append(_make_item(next_id(), "spec", doc_display, title, "section", " ".join(non_empty[:3]), sec["line_start"], sec["line_end"]))

    return {"docs": [d for _, d in spec_docs], "mode": "full", "sections": all_sections, "items": items}


def merge_supplement_obligations(
    ledger: dict[str, Any],
    raw_batch: dict[str, Any],
) -> tuple[int, int]:
    """支持对自由格式外部文档补充细化义务项（只增不删既有确定性条目，校验字段齐全）。"""
    if not isinstance(raw_batch, dict):
        raise ImError("补充义务批次文件必须是 JSON 对象")
    added_d, added_r = 0, 0
    ob = ledger["obligations"]

    for target_key, prefix, doc_kind in (("design", "D", "design"), ("spec", "R", "spec")):
        extra_list = raw_batch.get(target_key) or []
        if not isinstance(extra_list, list):
            raise ImError(f"`{target_key}` 必须是数组")
        cur_items = ob[target_key]["items"]
        seq = len(cur_items)
        default_doc = ob[target_key].get("doc_path") or (ob[target_key].get("docs") or [""])[0]
        for entry in extra_list:
            if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
                raise ImError(f"`{target_key}` 中存在缺少 `text` 的条目")
            seq += 1
            kind = str(entry.get("kind") or "MUST").upper()
            if kind not in ("MUST", "OUT", "AVOID", "DEFERRED", "NON_CODE"):
                raise ImError(f"非法义务类型 kind={kind}（允许 MUST/OUT/AVOID/DEFERRED/NON_CODE）")
            item = _make_item(
                f"{prefix}{seq:03d}",
                doc_kind,
                str(entry.get("doc_path") or default_doc),
                str(entry.get("section") or "补充条款"),
                str(entry.get("category") or "supplement"),
                str(entry["text"]),
                int(entry.get("line_start") or 1),
                int(entry.get("line_end") or entry.get("line_start") or 1),
                kind=kind,
            )
            cur_items.append(item)
            if prefix == "D":
                added_d += 1
            else:
                added_r += 1
    return added_d, added_r


def find_obligation(ledger: dict[str, Any], item_id: str) -> dict[str, Any] | None:
    ob = ledger.get("obligations") or {}
    for bucket in ("design", "spec"):
        for it in (ob.get(bucket) or {}).get("items", []):
            if it["id"] == item_id:
                return it
    return None
