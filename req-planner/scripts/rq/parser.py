"""plan/<slug>.md 确定性解析器：头部状态、必备章节、SF 块字段。"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from .common import parse_fences, parse_header_meta

REQUIRED_SECTIONS = (
    "影响面摘要",
    "子特性拆解",
    "不涉及范围",
)

SF_HEADING_RE = re.compile(r"^###\s+(SF-\d+)\s*[:：]\s*(.+?)\s*$")
FIELD_RE = re.compile(r"^-\s+(?:\*\*)?([^:*：]+?)(?:\*\*)?\s*[:：]\s*(.*)$")
VALID_GRADES = {"高", "中", "低"}
REQUIRED_SF_FIELDS = ("范围", "依赖", "风险", "复杂度", "验收口径")


@dataclass
class SfBlock:
    sf_id: str
    title: str
    line: int
    fields: dict[str, str] = field(default_factory=dict)


@dataclass
class PlanDoc:
    text: str
    meta: dict
    sections: list[str] = field(default_factory=list)
    sfs: list[SfBlock] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)

    @property
    def sf_ids(self) -> list[str]:
        return [s.sf_id for s in self.sfs]


def parse_excluded(lines_with_fence: list[tuple[str, bool]]) -> list[str]:
    """「## 不涉及范围」章节下以 - 开头的模块条目（取第一段反引号内或冒号前的文本）。"""
    out: list[str] = []
    in_sec = False
    for line, in_fence in lines_with_fence:
        s = line.strip()
        if in_fence:
            continue
        if s.startswith("## "):
            in_sec = s[3:].strip().startswith("不涉及范围")
            continue
        if in_sec and s.startswith("- "):
            body = s[2:].strip()
            m = re.match(r"`([^`]+)`", body) or re.match(r"([^:：]+)", body)
            if m:
                out.append(m.group(1).strip())
    return out


def parse_plan_doc(text: str) -> PlanDoc:
    lines = text.splitlines()
    states, _, _ = parse_fences(lines)
    doc = PlanDoc(text=text, meta=parse_header_meta(text))
    cur: SfBlock | None = None
    for idx, (line, in_fence) in enumerate(zip(lines, states), 1):
        s = line.strip()
        if in_fence:
            continue
        if s.startswith("## ") and not s.startswith("### "):
            doc.sections.append(s[3:].strip())
            cur = None
            continue
        m = SF_HEADING_RE.match(s)
        if m:
            cur = SfBlock(sf_id=m.group(1), title=m.group(2), line=idx)
            doc.sfs.append(cur)
            continue
        if cur is not None:
            fm = FIELD_RE.match(s)
            if fm:
                cur.fields[fm.group(1).strip()] = fm.group(2).strip()
    doc.excluded = parse_excluded(list(zip(lines, states)))
    return doc
