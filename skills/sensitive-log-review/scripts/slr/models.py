"""统一数据模型：Finding / FailureRecord / ScanMeta / ReportData。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}
VALID_SEVERITIES = frozenset(SEVERITY_ORDER)
VALID_CATEGORIES = frozenset({"log", "tostring", "field", "comment"})
VALID_VERDICTS = frozenset({"open", "confirmed", "false_positive", "waived"})
VALID_DATA_LEVELS = frozenset({"C3", "C2", "C1", "NONE"})


def atomic_write_text(path: Path, text: str) -> None:
    """先写同目录的临时文件再换名：读者不会读到半份，中途被杀也不留半份正式文件；写失败时不留临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")      # 带进程号：并行跑的两个进程互不覆盖对方的临时文件
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def make_finding_id(rule_id: str, rel_file: str, line: int, symbol: str) -> str:
    raw = f"{rule_id}|{rel_file}|{line}|{symbol}".encode("utf-8")
    return "SLR-" + hashlib.sha1(raw).hexdigest()[:10].upper()


def extract_snippet(lines: list[str], start_line: int, end_line: int, radius: int = 2) -> list[dict[str, Any]]:
    """提取带行号与高亮标记的源码上下文（1-indexed）。"""
    if not lines or start_line < 1:
        return []
    lo = max(1, start_line - radius)
    hi = min(len(lines), max(start_line, end_line) + radius)
    return [
        {
            "line": ln,
            "code": lines[ln - 1].rstrip("\r\n"),
            "hit": start_line <= ln <= max(start_line, end_line),
        }
        for ln in range(lo, hi + 1)
    ]


def validate_config_types(
    data: dict[str, Any],
    list_keys: tuple[str, ...],
    bool_keys: tuple[str, ...],
    source: str,
) -> None:
    """配置类型校验：列表键必须是字符串数组，布尔键必须是 JSON 布尔值。

    类型不对就拒绝：字符串曾被逐字符迭代、bool("false") 曾被当成 True，都会让规则静默失效。
    """
    for key in list_keys:
        value = data.get(key)
        if value is not None and not (isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)):
            raise ValueError(f"{source} 中 {key} 必须是不含空白项的字符串数组，现在是 {value!r}")      # 空白项会被编译成匹配任意调用的正则
    for key in bool_keys:
        value = data.get(key)
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"{source} 中 {key} 必须是 JSON 布尔值 true/false，现在是 {value!r}")


def split_lines(text: str) -> list[str]:
    """按 Java 行终止符（\n）切行，行号与 Checkstyle / IDE 一致。不能用 str.splitlines()：它还按 \f \v \u2028 等分行。"""
    return text.split("\n")


@dataclass
class Finding:
    id: str
    rule_id: str
    category: str          # log | tostring | field | comment
    severity: str          # P0 | P1 | P2
    data_level: str        # C3 | C2 | C1 | NONE
    data_category: str     # JR/T 0171 子类或空字符串
    confidence: str        # high | medium | low
    file: str              # 仓库相对路径（POSIX）
    line: int
    end_line: int
    symbol: str
    reason: str
    fix_suggestion: str
    snippet: list[dict[str, Any]] = field(default_factory=list)
    evidence: str = ""
    source: str = "rule"   # rule | llm
    verdict: str = "open"  # open | confirmed | false_positive | waived
    verdict_reason: str = ""

    @property
    def dedup_key(self) -> tuple[str, str, int, str]:
        return (self.category, self.file, self.line, self.symbol.lower())

    def is_active(self) -> bool:
        return self.verdict not in ("false_positive", "waived")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Finding:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class FailureRecord:
    step: str
    file: str
    reason: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FailureRecord:
        return cls(
            step=str(data.get("step", "")),
            file=str(data.get("file", "")),
            reason=str(data.get("reason", "")),
        )


@dataclass
class ScanMeta:
    repo: str
    branch: str
    mode: str              # diff | full
    timestamp: str
    duration_ms: int
    scanned_java_files: int
    scanned_pojo_files: int
    fail_on: list[str]
    gate_status: str       # PASS | BLOCKED | WARN
    llm_merged: bool = False
    version: str = "2.1.0"
    repo_root: str = ""
    config_note: str = ""   # 生效中的项目级配置（.slr.json）及其是否属于本次变更
    source_encoding: str = ""   # 项目声明的源码编码（.slr.json 的 source_encoding）；空 = 默认兜底
    repo_key: str = ""          # 仓库根路径的短哈希：报告页用它区分「已复核」勾选状态属于哪个仓库，本身看不出路径

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScanMeta:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class ReportData:
    meta: ScanMeta
    findings: list[Finding] = field(default_factory=list)
    failures: list[FailureRecord] = field(default_factory=list)
    pojo_summaries: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "meta": asdict(self.meta),
            "findings": [asdict(f) for f in self.findings],
            "failures": [asdict(e) for e in self.failures],
            "pojo_summaries": self.pojo_summaries,
        }

    def save(self, path: Path) -> None:
        atomic_write_text(path, json.dumps(self.to_dict(), ensure_ascii=False, indent=2))

    @classmethod
    def load(cls, path: Path) -> ReportData:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            meta=ScanMeta.from_dict(raw["meta"]),
            findings=[Finding.from_dict(f) for f in raw.get("findings", [])],
            failures=[FailureRecord.from_dict(e) for e in raw.get("failures", [])],
            pojo_summaries=list(raw.get("pojo_summaries", [])),
        )
