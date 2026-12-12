"""rca/<slug>.md 脚手架渲染与确定性解析器（必备章节、候选表、源码定位与修复白名单）。"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from .common import parse_fences

REQUIRED_SECTIONS = (
    "故障现象与复现证据",
    "候选根因排查",
    "确认根因",
    "最小修复方案",
)

# `path/to/file.py:42`、`path/file.py:L42`、`path/file.py#L42`、`Dockerfile:7`（扩展名可省）、`C:\\src\\a.py:12`（盘符）
_LOC_RE = re.compile(
    r"(?<![A-Za-z0-9_/:.\\#-])((?:[A-Za-z]:)?[A-Za-z0-9_.\-/\\]+?)(?::L?|#L)(\d+)(?![A-Za-z0-9_])"
)
_FIELD_RE = re.compile(r"^-\s+(?:\*\*)?([^:*：]+?)(?:\*\*)?\s*[:：]\s*(.*)$")
_SEP_ROW_RE = re.compile(r"^[\s|:\-]+$")
_BOLD_RE = re.compile(r"^\*\*(.+)\*\*$", re.S)


@dataclass
class CandidateRow:
    cid: str
    theory: str
    prediction: str
    verdict: str
    line: int


@dataclass
class SourceLocation:
    path: str
    line_no: int
    doc_line: int


@dataclass
class RcaDoc:
    text: str
    sections: list[str] = field(default_factory=list)
    section_bodies: dict[str, str] = field(default_factory=dict)
    candidates: list[CandidateRow] = field(default_factory=list)
    locations: list[SourceLocation] = field(default_factory=list)
    allowed_files: list[str] = field(default_factory=list)
    # 白名单里写坏了的条目（通配符等）的说明，由门禁原样报出
    scope_errors: list[str] = field(default_factory=list)
    root_cause: str = ""
    fix_idea: str = ""
    regression_plan: str = ""


def render_rca_scaffold(
    slug: str,
    symptom: str,
    evidence_refs: list[str],
    smoke_info: dict | None = None,
) -> str:
    ev_line = "、".join(f"`{r}`" for r in evidence_refs) if evidence_refs else "`<完成 bd.py repro 后填入证据路径>`"
    lines = [
        f"# {slug} 故障排查与根因分析",
        "",
        "## 故障现象与复现证据",
        f"- 现象描述: {symptom}",
        f"- 复现证据: {ev_line}",
    ]
    if smoke_info:
        lines.append(
            f"- 冒烟现场: `{smoke_info['tc_id']}` {smoke_info['title']}（状态: {smoke_info['status']}，"
            f"方式: {smoke_info['exec_mode']}，入口: `{smoke_info['entry']}`）"
        )
        if smoke_info.get("verdict_reason"):
            lines.append(f"- 冒烟判定原因: {smoke_info['verdict_reason']}")
        if smoke_info.get("source"):
            lines.append(f"- 用例代码溯源: {smoke_info['source']}")
    lines.extend(
        [
            "",
            "## 候选根因排查",
            "| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |",
            "|---|---|---|---|",
            "| C1 | <填写第一条候选根因> | 若成立则 <填写可观测结果> | 待排查 |",
            "| C2 | <填写第二条候选根因> | 若成立则 <填写可观测结果> | 待排查 |",
            "",
            "> 排查结论以判定词开头：证实 / 确认（成立）或 排除 / 否定 / 不成立（排除），至少一行证实。",
            "",
            "## 确认根因",
            "- 源码定位: `<path/to/file:line>`",
            "- 因果链: <结合复现证据与代码调用链说明直接原因与根本原因>",
            "",
            "## 最小修复方案",
            "- 允许修改文件: `<path/to/file>`",
            "- 修复思路: <只改必要位置，避免顺手重构>",
            "- 回归验证计划: <说明复现命令转绿与关联回归单测>",
            "",
        ]
    )
    return "\n".join(lines)


def _split_row(s: str) -> list[str]:
    """按未转义的竖线切分表格行，并把单元格里的 \\| 还原成 |。"""
    cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s.strip())]
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    return cells


def _extract_paths(raw: str, errors: list[str]) -> list[str]:
    """从允许修改文件字段值提取路径列表（支持反引号、逗号、顿号、分号、空白分隔）。"""
    backticked = re.findall(r"`([^`]+)`", raw)
    tokens = backticked if backticked else re.split(r"[,，、;；]+", raw)
    out: list[str] = []
    for tok in tokens:
        text = _BOLD_RE.sub(r"\1", tok.strip()).strip("`").strip()
        if not text or text in ("无", "-", "none", "N/A"):
            continue
        if text.startswith("<") and text.endswith(">"):
            continue
        if not backticked and re.search(r"\s", text):
            # 不按空白硬拆：带空格的路径拆开就是两个不存在的文件，后面只会报成越界
            errors.append(f"白名单条目 `{text}` 含空格：请用反引号逐个包住路径（如 `src/my file.py`）")
            continue
        text = re.sub(r"[:#]L?\d+$", "", text)   # 从源码定位行抄来的 `a.py:L3` / `a.py#L3` 锚点去掉
        if not text:
            continue
        if any(ch in text for ch in "*?["):
            errors.append(f"白名单条目 `{text}` 含通配符：请逐个列出具体文件路径（不支持目录或通配）")
            continue
        if text not in out:
            out.append(text)
    return out


def _parse_locations(val: str) -> list[tuple[str, int]]:
    spans = re.findall(r"`([^`]+)`", val)
    out: list[tuple[str, int]] = []
    for text in spans if spans else [val]:
        for m in _LOC_RE.finditer(re.sub(r"https?://\S+", "", text)):
            path = m.group(1).replace("\\", "/")
            path = re.sub(r"^\.{1,2}/", "", path).lstrip("/")
            # IP / 版本号 / 时间这类「纯数字加点」的形状不是文件
            if re.fullmatch(r"[\d.]+", path):
                continue
            key = (path, int(m.group(2)))
            if key not in out:
                out.append(key)
    return out


def parse_rca_doc(text: str) -> RcaDoc:
    lines = text.splitlines()
    states, _, _ = parse_fences(lines)
    doc = RcaDoc(text=text)

    cur_sec: str | None = None
    sec_lines: dict[str, list[tuple[int, str]]] = {}

    for idx, (line, in_fence) in enumerate(zip(lines, states), 1):
        if in_fence:
            continue
        s = line.strip()
        if s.startswith("## ") and not s.startswith("### "):
            cur_sec = s[3:].strip()
            doc.sections.append(cur_sec)
            sec_lines.setdefault(cur_sec, [])
            continue
        if cur_sec is not None:
            sec_lines[cur_sec].append((idx, line))

    for sec, rows in sec_lines.items():
        doc.section_bodies[sec] = "\n".join(ln for _, ln in rows)

    # 1. 候选根因表
    for doc_line, raw in sec_lines.get("候选根因排查", []):
        s = raw.strip()
        if not s.startswith("|") or _SEP_ROW_RE.match(s):
            continue
        cells = _split_row(s)
        if len(cells) < 4:
            continue
        cid = cells[0]
        if cid in ("编号", "ID", "序号", "候选"):
            continue
        doc.candidates.append(
            CandidateRow(cid=cid, theory=cells[1], prediction=cells[2], verdict=cells[3], line=doc_line)
        )

    # 2. 确认根因：源码定位只认「源码定位」字段（因果链里的 IP:端口、版本号不算）
    seen_locs: set[tuple[str, int]] = set()
    for doc_line, raw in sec_lines.get("确认根因", []):
        fm = _FIELD_RE.match(raw.strip())
        if not fm:
            continue
        key = fm.group(1).strip()
        val = fm.group(2).strip()
        if "因果" in key or "根因说明" in key:
            doc.root_cause = val
        elif "定位" in key or "位置" in key:
            for path, line_no in _parse_locations(val):
                if (path, line_no) not in seen_locs:
                    seen_locs.add((path, line_no))
                    doc.locations.append(SourceLocation(path=path, line_no=line_no, doc_line=doc_line))

    # 3. 最小修复方案
    in_files_list = False
    for _, raw in sec_lines.get("最小修复方案", []):
        s = raw.strip()
        fm = _FIELD_RE.match(s)
        if fm:
            key = fm.group(1).strip()
            val = fm.group(2).strip()
            in_files_list = False
            if "允许修改" in key or "修改文件" in key or "修复范围" in key:
                in_files_list = True
                for p in _extract_paths(val, doc.scope_errors):
                    if p not in doc.allowed_files:
                        doc.allowed_files.append(p)
            elif "修复思路" in key or "修改方案" in key:
                doc.fix_idea = val
            elif "回归" in key:
                doc.regression_plan = val
        elif in_files_list and re.match(r"^\s+[-*]\s+", raw):
            item_val = re.sub(r"^\s+[-*]\s+", "", raw).strip()
            for p in _extract_paths(item_val, doc.scope_errors):
                if p not in doc.allowed_files:
                    doc.allowed_files.append(p)
        elif s and not s.startswith("#"):
            in_files_list = False

    return doc
