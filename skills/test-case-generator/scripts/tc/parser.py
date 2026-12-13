"""test-cases.md 确定性解析器（头部、必备章节、偏差表、追溯表、TC 块与 smoke-http 块）。"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re

from .common import FENCE_RE, parse_fences, parse_header_meta

REQUIRED_SECTIONS = (
    "测试范围与输入",
    "需规与代码偏差仲裁",
    "需求条款追溯矩阵",
    "环境与前置约定",
    "测试案例清单",
    "复核记录",
)

H2_RE = re.compile(r"^##\s+(.+?)\s*$")
H3_RE = re.compile(r"^###\s+(.+?)\s*$")
TC_HEADING_RE = re.compile(r"^(TC-\d+)\s*[:：]\s*(.+?)\s*$")
FIELD_RE = re.compile(r"^-\s+(?:\*\*)?([^:*：]+?)(?:\*\*)?\s*[:：]\s*(.*)$")
TC_ID_RE = re.compile(r"\bTC-\d+\b")
# 匹配形如 `src/api/role.ts:12`、`src/api/role.ts`、`RoleController.java:45-60` 的相对代码路径引用
CODE_REF_RE = re.compile(
    r"(?:`([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+)(?::L?\d+(?:-L?\d+)?)?`"
    r"|`([A-Za-z0-9_.-]+\.[A-Za-z][A-Za-z0-9]*):L?\d+(?:-L?\d+)?`"
    r"|(?<![A-Za-z0-9_./:-])([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+):L?\d+(?:-L?\d+)?)"
)

FIELD_ALIASES = {
    "优先级": "priority",
    "冒烟": "smoke",
    "执行方式": "exec_mode",
    "角色": "role",
    "来源": "source",
    "前置条件": "precondition",
    "依赖": "depends_on",
    "入口": "entry",
    "步骤": "steps",
    "预期结果": "expected",
    "清理": "cleanup",
}


@dataclass
class Section:
    title: str
    start_line: int
    end_line: int
    lines: list[str]
    fence_states: list[bool]


@dataclass
class TableRow:
    line_no: int
    cells: dict[str, str]


@dataclass
class TestCase:
    tc_id: str
    title: str
    line_no: int
    fields: dict[str, str] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)
    code_refs: list[str] = field(default_factory=list)
    http_spec: dict | None = None
    http_spec_error: str | None = None
    cleanup_spec: dict | None = None
    cleanup_spec_error: str | None = None


@dataclass
class ParsedDoc:
    title: str
    format_version: str | None
    status: str | None
    status_line: int
    status_count: int
    unclosed_fence: bool
    sections: dict[str, Section]
    duplicate_sections: list[str]
    conflicts: list[TableRow]
    conflict_has_table: bool
    conflict_missing_status_col: bool
    trace_rows: list[TableRow]
    trace_has_table: bool
    trace_missing_cols: bool
    cases: list[TestCase]
    duplicate_ids: list[str]
    bad_case_headings: list[tuple[int, str]]
    raw_lines: list[str]
    fence_states: list[bool]
    raw_text: str


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith(r"\|"):
        s = s[:-1]
    parts = re.split(r"(?<!\\)\|", s)
    return [p.replace(r"\|", "|").strip() for p in parts]


def _is_sep_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.strip()) for c in cells)


def parse_md_tables(section: Section | None) -> list[tuple[list[str], list[TableRow]]]:
    """扫描章节内的全部 Markdown 表格（不在第一张表处停止）。"""
    if section is None:
        return []
    tables: list[tuple[list[str], list[TableRow]]] = []
    n = len(section.lines)
    i = 0
    while i < n:
        line = section.lines[i]
        in_fence = section.fence_states[i]
        if in_fence or "|" not in line:
            i += 1
            continue
        if i + 1 < n and not section.fence_states[i + 1] and "|" in section.lines[i + 1]:
            hdr = _split_table_row(line)
            sep = _split_table_row(section.lines[i + 1])
            if len(hdr) >= 2 and _is_sep_row(sep):
                rows: list[TableRow] = []
                i += 2
                while i < n and not section.fence_states[i] and "|" in section.lines[i]:
                    vals = _split_table_row(section.lines[i])
                    if vals and not _is_sep_row(vals):
                        row_map = {
                            hdr[k]: (vals[k] if k < len(vals) else "")
                            for k in range(len(hdr))
                        }
                        rows.append(TableRow(line_no=section.start_line + i, cells=row_map))
                    i += 1
                tables.append((hdr, rows))
                continue
        i += 1
    return tables


def _select_tables_by_cols(
    sections_list: list[Section],
    required_any_cols: set[str],
) -> tuple[bool, bool, list[TableRow]]:
    """按表头列名筛选并合并目标表，返回 (存在任意表, 有表但缺目标列, 合并后的行)。"""
    all_tables: list[tuple[list[str], list[TableRow]]] = []
    for sec in sections_list:
        all_tables.extend(parse_md_tables(sec))
    if not all_tables:
        return False, False, []
    matched_rows: list[TableRow] = []
    matched_any = False
    for hdr, rows in all_tables:
        if any(c in required_any_cols for c in hdr):
            matched_any = True
            matched_rows.extend(rows)
    if not matched_any:
        return True, True, []
    return True, False, matched_rows


def _extract_code_refs(text: str) -> list[str]:
    refs: list[str] = []
    for m in CODE_REF_RE.finditer(text):
        p = m.group(1) or m.group(2) or m.group(3)
        if p and p not in refs:
            refs.append(p)
    return refs


def _parse_case_block(
    tc_id: str,
    title: str,
    start_line: int,
    lines: list[str],
    fence_states: list[bool],
) -> TestCase:
    tc = TestCase(tc_id=tc_id, title=title, line_no=start_line)
    cur_key: str | None = None
    buf: dict[str, list[str]] = {}
    # 同步跟踪当前围栏语言：smoke-http / smoke-cleanup 归专用字段，其余围栏（如步骤里的 json payload）保留进 steps/expected
    marker_len = 0
    marker_char = ""
    cur_fence_lang = ""
    for line, in_fence in zip(lines, fence_states):
        if in_fence:
            s = line.strip()
            fm = FENCE_RE.match(s)
            if marker_len == 0 and fm:
                marker_len = len(fm.group(1))
                marker_char = fm.group(1)[0]
                info = fm.group(2).strip()
                cur_fence_lang = info.split()[0].lower() if info else ""
                if cur_key in ("steps", "expected") and cur_fence_lang not in ("smoke-http", "smoke-cleanup"):
                    buf.setdefault(cur_key, []).append(line.rstrip())
            elif (
                marker_len > 0
                and fm
                and fm.group(1)[0] == marker_char
                and len(fm.group(1)) >= marker_len
                and not fm.group(2).strip()
            ):
                if cur_key in ("steps", "expected") and cur_fence_lang not in ("smoke-http", "smoke-cleanup"):
                    buf.setdefault(cur_key, []).append(line.rstrip())
                marker_len = 0
                marker_char = ""
                cur_fence_lang = ""
            else:
                if cur_key in ("steps", "expected") and cur_fence_lang not in ("smoke-http", "smoke-cleanup"):
                    buf.setdefault(cur_key, []).append(line.rstrip())
            continue

        m = FIELD_RE.match(line)
        if m:
            raw_k = m.group(1).strip()
            norm_k = FIELD_ALIASES.get(raw_k)
            if norm_k:
                cur_key = norm_k
                val = m.group(2).strip()
                buf[cur_key] = [val] if val else []
                continue
            # 标量字段（如 entry）遇未知顶层字段时停续写避免污染；steps/expected 中非别名行按正文续写避免静默截断
            if cur_key not in ("steps", "expected"):
                cur_key = None
                continue
        if cur_key is not None:
            stripped = line.strip()
            if stripped:
                buf.setdefault(cur_key, []).append(stripped)

    for k, vals in buf.items():
        tc.fields[k] = "\n".join(vals).strip()

    dep_raw = tc.fields.get("depends_on", "")
    if dep_raw and dep_raw not in ("无", "-", "None", "none"):
        tc.depends_on = list(dict.fromkeys(TC_ID_RE.findall(dep_raw)))

    src_raw = tc.fields.get("source", "")
    tc.code_refs = _extract_code_refs(src_raw)

    # 提取块内的 smoke-http 与 smoke-cleanup 围栏
    _, blocks, _ = parse_fences(lines)
    for lang, blines, _ in blocks:
        if lang == "smoke-http":
            raw_json = "\n".join(blines).strip()
            try:
                obj = json.loads(raw_json)
                if not isinstance(obj, dict):
                    tc.http_spec_error = "smoke-http 块必须是 JSON 对象"
                else:
                    tc.http_spec = obj
            except ValueError as e:
                tc.http_spec_error = f"smoke-http JSON 解析失败：{e}"
        elif lang == "smoke-cleanup":
            raw_json = "\n".join(blines).strip()
            try:
                obj = json.loads(raw_json)
                if not isinstance(obj, dict):
                    tc.cleanup_spec_error = "smoke-cleanup 块必须是 JSON 对象"
                else:
                    tc.cleanup_spec = obj
            except ValueError as e:
                tc.cleanup_spec_error = f"smoke-cleanup JSON 解析失败：{e}"
    return tc


def parse_cases_doc(text: str) -> ParsedDoc:
    lines = text.splitlines()
    fence_states, _, unclosed = parse_fences(lines)
    meta = parse_header_meta(text)

    # 切分 H2 章节（仅围栏外），保留所有重复章节以便门禁全量检出
    h2_positions: list[tuple[int, str]] = []
    for i, (line, in_fence) in enumerate(zip(lines, fence_states)):
        if in_fence:
            continue
        m = H2_RE.match(line.strip())
        if m:
            h2_positions.append((i, m.group(1).strip()))

    sections: dict[str, Section] = {}
    sections_all: dict[str, list[Section]] = {}
    duplicate_sections: list[str] = []
    for idx, (pos, title) in enumerate(h2_positions):
        end = h2_positions[idx + 1][0] if idx + 1 < len(h2_positions) else len(lines)
        body_start = pos + 1
        sec = Section(
            title=title,
            start_line=body_start + 1,
            end_line=end,
            lines=lines[body_start:end],
            fence_states=fence_states[body_start:end],
        )
        if title in sections and title not in duplicate_sections:
            duplicate_sections.append(title)
        sections.setdefault(title, sec)
        sections_all.setdefault(title, []).append(sec)

    conflict_has_table, conflict_missing_col, conflicts = _select_tables_by_cols(
        sections_all.get("需规与代码偏差仲裁", []),
        {"裁决状态"},
    )
    trace_has_table, trace_missing_cols, trace_rows = _select_tables_by_cols(
        sections_all.get("需求条款追溯矩阵", []),
        {"条款ID", "对应案例ID"},
    )

    cases: list[TestCase] = []
    seen_ids: set[str] = set()
    dup_ids: list[str] = []
    bad_headings: list[tuple[int, str]] = []

    for case_sec in sections_all.get("测试案例清单", []):
        h3_pos: list[tuple[int, str]] = []
        for i, (line, in_fence) in enumerate(zip(case_sec.lines, case_sec.fence_states)):
            if in_fence:
                continue
            m = H3_RE.match(line.strip())
            if m:
                h3_pos.append((i, m.group(1).strip()))
        for idx, (pos, heading) in enumerate(h3_pos):
            end = h3_pos[idx + 1][0] if idx + 1 < len(h3_pos) else len(case_sec.lines)
            line_no = case_sec.start_line + pos
            m_tc = TC_HEADING_RE.match(heading)
            if not m_tc:
                bad_headings.append((line_no, heading))
                continue
            tc_id, tc_title = m_tc.group(1), m_tc.group(2).strip()
            if tc_id in seen_ids and tc_id not in dup_ids:
                dup_ids.append(tc_id)
            seen_ids.add(tc_id)
            tc = _parse_case_block(
                tc_id=tc_id,
                title=tc_title,
                start_line=line_no,
                lines=case_sec.lines[pos + 1 : end],
                fence_states=case_sec.fence_states[pos + 1 : end],
            )
            cases.append(tc)

    return ParsedDoc(
        title=meta["title"],
        format_version=meta["format_version"],
        status=meta["status"],
        status_line=meta["status_line"],
        status_count=meta["status_count"],
        unclosed_fence=unclosed,
        sections=sections,
        duplicate_sections=duplicate_sections,
        conflicts=conflicts,
        conflict_has_table=conflict_has_table,
        conflict_missing_status_col=conflict_missing_col,
        trace_rows=trace_rows,
        trace_has_table=trace_has_table,
        trace_missing_cols=trace_missing_cols,
        cases=cases,
        duplicate_ids=dup_ids,
        bad_case_headings=bad_headings,
        raw_lines=lines,
        fence_states=fence_states,
        raw_text=text,
    )
