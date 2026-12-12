"""Confirmed test-cases.md 消费端解析与冒烟拓扑规划（与 test-case-generator 格式契约严格对齐）。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import re

from .common import FENCE_RE, SmError, parse_fences, parse_header_meta

H2_RE = re.compile(r"^##\s+(.+?)\s*$")
H3_RE = re.compile(r"^###\s+(.+?)\s*$")
TC_HEADING_RE = re.compile(r"^(TC-\d+)\s*[:：]\s*(.+?)\s*$")
FIELD_RE = re.compile(r"^-\s+(?:\*\*)?([^:*：]+?)(?:\*\*)?\s*[:：]\s*(.*)$")
TC_ID_RE = re.compile(r"\bTC-\d+\b")
HTTP_ENTRY_RE = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/\S+)$")
UI_ENTRY_RE = re.compile(r"^(?:/\S*|https?://\S+)$")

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
class SmokeCase:
    tc_id: str
    title: str
    priority: str
    smoke: bool
    exec_mode: str
    role: str
    source: str
    precondition: str
    depends_on: list[str]
    entry: str
    steps: str
    expected: str
    cleanup: str
    http_spec: dict | None = None
    cleanup_spec: dict | None = None
    line_no: int = 0


@dataclass
class SmokePlan:
    title: str
    status: str | None
    format_version: str | None
    pending_conflicts: list[str]
    runnable: list[SmokeCase] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith(r"\|"):
        s = s[:-1]
    return [p.replace(r"\|", "|").strip() for p in re.split(r"(?<!\\)\|", s)]


def _is_sep_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.strip()) for c in cells)


def _find_pending_conflicts(lines: list[str], states: list[bool]) -> list[str]:
    """扫描章节内全部包含 `裁决状态` 列的表格（不在第一张表处停止，避免术语表遮蔽仲裁表）。"""
    pending: list[str] = []
    n = len(lines)
    i = 0
    while i < n:
        if not states[i] and "|" in lines[i] and i + 1 < n and not states[i + 1] and "|" in lines[i + 1]:
            hdr = _split_table_row(lines[i])
            sep = _split_table_row(lines[i + 1])
            if len(hdr) >= 2 and _is_sep_row(sep):
                i += 2
                has_status_col = "裁决状态" in hdr
                while i < n and not states[i] and "|" in lines[i]:
                    vals = _split_table_row(lines[i])
                    if has_status_col and vals and not _is_sep_row(vals):
                        row = {hdr[k]: (vals[k] if k < len(vals) else "") for k in range(len(hdr))}
                        if row.get("裁决状态", "").strip() == "待仲裁":
                            pending.append(row.get("编号", "").strip() or f"L{i+1}")
                    i += 1
                continue
        i += 1
    return pending


def _parse_case(tc_id: str, title: str, line_no: int, lines: list[str], states: list[bool]) -> SmokeCase:
    cur_key: str | None = None
    buf: dict[str, list[str]] = {}
    marker_len = 0
    marker_char = ""
    cur_fence_lang = ""
    for line, in_fence in zip(lines, states):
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
            norm_k = FIELD_ALIASES.get(m.group(1).strip())
            if norm_k:
                cur_key = norm_k
                val = m.group(2).strip()
                buf[cur_key] = [val] if val else []
                continue
            if cur_key not in ("steps", "expected"):
                cur_key = None
                continue
        if cur_key is not None and line.strip():
            buf.setdefault(cur_key, []).append(line.strip())

    fields = {k: "\n".join(v).strip() for k, v in buf.items()}
    dep_raw = fields.get("depends_on", "")
    deps = [] if dep_raw in ("", "无", "-", "None", "none") else list(dict.fromkeys(TC_ID_RE.findall(dep_raw)))

    http_spec: dict | None = None
    cleanup_spec: dict | None = None
    _, blocks, _ = parse_fences(lines)
    for lang, blines, _ in blocks:
        if lang == "smoke-http":
            try:
                obj = json.loads("\n".join(blines).strip())
                if not isinstance(obj, dict):
                    raise ValueError("必须为 JSON 对象")
                http_spec = obj
            except ValueError as e:
                raise SmError(f"{tc_id} 的 smoke-http 块非法：{e}", "回到 test-case-generator 修正该用例")
        elif lang == "smoke-cleanup":
            try:
                obj = json.loads("\n".join(blines).strip())
                if not isinstance(obj, dict):
                    raise ValueError("必须为 JSON 对象")
                cleanup_spec = obj
            except ValueError as e:
                raise SmError(f"{tc_id} 的 smoke-cleanup 块非法：{e}", "回到 test-case-generator 修正该用例")

    return SmokeCase(
        tc_id=tc_id,
        title=title,
        priority=fields.get("priority", "").strip(),
        smoke=fields.get("smoke", "").strip() == "是",
        exec_mode=fields.get("exec_mode", "").strip().upper(),
        role=fields.get("role", "").strip() or "anonymous",
        source=fields.get("source", "").strip(),
        precondition=fields.get("precondition", "").strip(),
        depends_on=deps,
        entry=fields.get("entry", "").strip().strip("`"),
        steps=fields.get("steps", "").strip(),
        expected=fields.get("expected", "").strip(),
        cleanup=fields.get("cleanup", "").strip(),
        http_spec=http_spec,
        cleanup_spec=cleanup_spec,
        line_no=line_no,
    )


def _topo_sort(cases: list[SmokeCase]) -> list[SmokeCase]:
    by_id = {c.tc_id: c for c in cases}
    order_idx = {c.tc_id: idx for idx, c in enumerate(cases)}
    indeg: dict[str, int] = {c.tc_id: 0 for c in cases}
    adj: dict[str, list[str]] = {c.tc_id: [] for c in cases}

    for c in cases:
        for dep in c.depends_on:
            if dep not in by_id:
                raise SmError(
                    f"冒烟用例 {c.tc_id} 依赖了不在可执行冒烟集中的用例 `{dep}`",
                    "确认依赖用例也标为 `冒烟: 是` 且非 MANUAL 后重跑",
                )
            adj[dep].append(c.tc_id)
            indeg[c.tc_id] += 1

    ready = deque(sorted((cid for cid, d in indeg.items() if d == 0), key=lambda x: order_idx[x]))
    ordered: list[SmokeCase] = []
    while ready:
        cur = ready.popleft()
        ordered.append(by_id[cur])
        newly = []
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                newly.append(nxt)
        for nxt in sorted(newly, key=lambda x: order_idx[x]):
            ready.append(nxt)

    if len(ordered) != len(cases):
        raise SmError("冒烟用例依赖存在环，无法拓扑排序", "在 test-cases.md 中消除循环依赖后重跑")
    return ordered


def parse_smoke_plan(text: str) -> SmokePlan:
    lines = text.splitlines()
    states, _, unclosed = parse_fences(lines)
    if unclosed:
        raise SmError("用例文档存在未闭合的代码围栏", "修正 Markdown 围栏后重试")
    meta = parse_header_meta(text)

    h2_pos: list[tuple[int, str]] = []
    for i, (line, in_fence) in enumerate(zip(lines, states)):
        if not in_fence:
            m = H2_RE.match(line.strip())
            if m:
                h2_pos.append((i, m.group(1).strip()))

    sec_map: dict[str, tuple[int, list[str], list[bool]]] = {}
    dup_sections: list[str] = []
    for idx, (pos, title) in enumerate(h2_pos):
        end = h2_pos[idx + 1][0] if idx + 1 < len(h2_pos) else len(lines)
        if title in sec_map and title not in dup_sections:
            dup_sections.append(title)
        sec_map.setdefault(title, (pos + 2, lines[pos + 1 : end], states[pos + 1 : end]))

    for critical_sec in ("需规与代码偏差仲裁", "测试案例清单"):
        if critical_sec in dup_sections:
            raise SmError(
                f"用例文档中 `## {critical_sec}` 章节重复出现，存在被覆盖风险",
                "合并重复章节并通过 `tc.py check --strict` 后重试",
            )

    pending_conflicts: list[str] = []
    if "需规与代码偏差仲裁" in sec_map:
        _, clines, cstates = sec_map["需规与代码偏差仲裁"]
        pending_conflicts = _find_pending_conflicts(clines, cstates)

    if "测试案例清单" not in sec_map:
        raise SmError("用例文档缺少 `## 测试案例清单` 章节", "确认输入文件符合 test-case-generator 输出格式")

    start_line, clines, cstates = sec_map["测试案例清单"]
    h3_pos: list[tuple[int, str]] = []
    for i, (line, in_fence) in enumerate(zip(clines, cstates)):
        if not in_fence:
            m = H3_RE.match(line.strip())
            if m:
                h3_pos.append((i, m.group(1).strip()))

    all_cases: list[SmokeCase] = []
    seen: set[str] = set()
    for idx, (pos, heading) in enumerate(h3_pos):
        end = h3_pos[idx + 1][0] if idx + 1 < len(h3_pos) else len(clines)
        m_tc = TC_HEADING_RE.match(heading)
        if not m_tc:
            continue
        tc_id, tc_title = m_tc.group(1), m_tc.group(2).strip()
        if tc_id in seen:
            raise SmError(f"用例编号重复：{tc_id}", "修正重复用例编号后重试")
        seen.add(tc_id)
        all_cases.append(_parse_case(tc_id, tc_title, start_line + pos, clines[pos + 1 : end], cstates[pos + 1 : end]))

    if not all_cases:
        raise SmError("`## 测试案例清单` 中未解析到任何 `### TC-NNN:` 用例", "检查用例文档格式后重试")

    runnable_raw: list[SmokeCase] = []
    skipped: list[dict] = []
    for c in all_cases:
        if c.smoke:
            if c.exec_mode == "MANUAL":
                raise SmError(
                    f"{c.tc_id} 标为冒烟但执行方式为 MANUAL（不可自动化）",
                    "在 test-cases.md 中将其 `冒烟` 改为 `否` 或补齐自动化方式后重试",
                )
            if c.exec_mode not in ("UI", "HTTP"):
                raise SmError(f"{c.tc_id} 执行方式非法 `{c.exec_mode}`", "仅支持 UI / HTTP / MANUAL")
            if c.exec_mode == "HTTP":
                if not HTTP_ENTRY_RE.match(c.entry):
                    raise SmError(f"{c.tc_id} HTTP 入口非法 `{c.entry}`（须为 `METHOD /path`）", "修正入口格式后重试")
                if c.http_spec is None:
                    raise SmError(f"{c.tc_id} 缺少 ` ```smoke-http ` JSON 规约块", "补齐 smoke-http 块后重试")
            elif c.exec_mode == "UI":
                if not UI_ENTRY_RE.match(c.entry):
                    raise SmError(
                        f"{c.tc_id} UI 入口非法 `{c.entry}`（须以 `/` 或 `http(s)://` 开头）",
                        "修正入口格式后重试",
                    )
            runnable_raw.append(c)
        else:
            reason = "MANUAL 不可自动化" if c.exec_mode == "MANUAL" else "非冒烟用例（冒烟=否）"
            skipped.append({"tc_id": c.tc_id, "title": c.title, "exec_mode": c.exec_mode, "reason": reason})

    if not runnable_raw:
        raise SmError("用例文档中没有任何 `冒烟: 是` 的可执行用例", "确认至少有 1 条冒烟用例后重试")

    ordered = _topo_sort(runnable_raw)
    return SmokePlan(
        title=meta["title"] or "冒烟测试",
        status=meta["status"],
        format_version=meta["format_version"],
        pending_conflicts=pending_conflicts,
        runnable=ordered,
        skipped=skipped,
    )
