#!/usr/bin/env python3
"""dd.py — design-doc-writer 唯一 CLI 入口。

职责：问题台账（ledger.json，LLM 禁手编）、frontier 轮次计算、
文档门禁（章节完整性 / mermaid 规约 / 未决标记 / ADR 对账）、
Draft→Confirmed 状态机、原子落盘、断点续跑。

轻协议（对齐 sensors-analyze）：stdout = 人类可读摘要 + 末行唯一
`next_step: <指令>`；详细日志走 --log；退出码契约——
  0 = 完成 / 门禁全 PASS
  1 = 正常流转信号（frontier 有待办 / check 有 FAIL / confirm 被拒 / finish 未双确认）
  2 = 执行异常（参数错 / 台账缺失或损坏 / 非法状态流转 / IO 错误）

纯 stdlib。
"""
from __future__ import annotations

import argparse
import graphlib
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from utils import next_step, setup_logging

# ==================== 常量（单一事实源） ====================

SKILL_NAME = "design-doc-writer"
LEDGER_VERSION = 1
ARTIFACT_DIR = ".agent/design-doc-writer"
LEDGER_NAME = "ledger.json"  # 旧单台账兼容路径
FEATURES_DIR = "features"    # 多特性台账目录：<ARTIFACT_DIR>/features/<slug>.json
ACTIVE_NAME = "active"       # 当前活跃特性指针
LOG_NAME = "dd.log"

FEATURE_RE = re.compile(r"^[A-Za-z0-9_\-一-龥]+$")
MODES = ("full", "single")
STAGES = ("requirements", "design")
FRONTIER_SOFT_LIMIT = 6      # 单轮建议提问软上限（超限提示分批，不强截）

PHASES = ["intake", "analyzing", "grilling", "analysis-doc", "design-grilling", "design-doc", "done"]
# 合法阶段边（done 只能经 finish 进入，不在此表）
PHASE_EDGES = {
    "intake": {"analyzing"},
    "analyzing": {"grilling"},
    "grilling": {"analysis-doc", "analyzing"},
    "analysis-doc": {"design-grilling", "grilling"},
    "design-grilling": {"design-doc", "grilling"},
    "design-doc": {"design-grilling", "grilling"},
    "done": set(),
}

DIMENSIONS = [
    "goal", "scope", "technical", "edge",
    "ui", "data-model", "api", "compat", "cache", "nonfunc", "release", "ops",
]

# (doc, section_id, H2 标题, 默认启用) —— H2 标题与 references/doc-templates.md 严格同文
MANIFEST_DEFAULTS = [
    ("analysis", "background", "背景与目标", True),
    ("analysis", "scope", "范围：IN 与 OUT", True),
    ("analysis", "findings", "现状与事实调研", True),
    ("analysis", "glossary", "术语表", True),
    ("analysis", "decisions", "决策表", True),
    ("analysis", "open-questions", "未决与延期", True),
    ("design", "overview", "功能概述", True),
    ("design", "ui", "UI 与页面交互", True),
    ("design", "core-logic", "核心逻辑说明", True),
    ("design", "api", "接口设计", True),
    ("design", "db", "数据库设计", True),
    ("design", "cache", "缓存设计", False),
    ("design", "nonfunc", "非功能性设计", True),
    ("design", "release", "灰度与回滚", False),
    ("design", "tdd", "TDD 测试用例", True),
    ("design", "adr-index", "决策与 ADR 索引", True),
]
ALL_SECTION_IDS = {sid for _, sid, _, _ in MANIFEST_DEFAULTS}

# shape → 对默认清单的覆盖（未列出者保持 default）
SHAPE_PRESETS = {
    "web": {"cache": True},
    "api": {"ui": False},
    "backend": {"ui": False, "cache": True, "release": True},
    "library": {"ui": False, "db": False},
}

# 知识库探测（按优先级排序）：(kind, 目录名, 检索指引)
KB_SOURCES = [
    ("codegraph", ".codegraph", "codegraph MCP：codegraph_explore 一次拿到相关符号源码+调用路径"),
    ("repowise", ".repowise", "repowise MCP：search_codebase / get_answer / get_context"),
    ("knowledge-wiki", "knowledge", "knowledge-wiki：读 AGENTS.md 路由，查 knowledge/entries/ 入口索引、knowledge/template/ 代码模板、knowledge/cards/ 知识卡"),
    ("openwiki", "openwiki", "openwiki MCP 可用时 openwiki_search / openwiki_read；否则直接读 openwiki/ 下 markdown"),
    ("pwiki", ".pwiki", "pwiki：用 pwiki 技能检索（wiki.db / published wiki）；无检索入口时直接读发布目录 markdown"),
    ("wiki", ".wiki", "openwiki MCP 可用时 openwiki_search / openwiki_read；否则直接读目录内 markdown"),
    ("graphify", "graphify-out", "graphify：图查询（god nodes / query / path）"),
]

# 规范文档探测：repo 根、docs 根及其非隐藏直接子目录（排除 design/adr 产出目录）下的 .md，
# 命中文件名特征即列为规范文档。它是通读型输入而非检索引擎——不参与 primary 评选；
# 命名/码值以它优先于 references/coding-standards.md 的缺省基线（“部署手册”等运维文档不含
# 开发规范语素，刻意不命中）
STANDARDS_NAME_RE = re.compile(r"规范|标准|规约|开发手册|convention|standard|style[-_]?guide", re.I)
STANDARDS_EXACT_NAMES = {"contributing.md"}
STANDARDS_SKIP_SUBDIRS = {"design", "adr", "adrs"}

# 领域术语表探测（只读基线，不修改目标库根目录 CONTEXT.md；不参与 primary 评选）
CONTEXT_FILENAMES = ("CONTEXT.md", "CONTEXT-MAP.md")
CONTEXT_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+\.md)\)")

MERMAID_ALLOWED = {"flowchart", "graph", "sequencediagram", "classdiagram",
                   "statediagram", "erdiagram"}  # 图型首词小写并剥 `-v2` 等版本后缀后比对
MERMAID_ALIAS = {"graph": "flowchart"}  # 归一化报告用
MAX_NODES = 15       # 单图复杂度 WARN 阈值（与 references/mermaid-uml.md 一致）
MAX_EDGES = 25
MAX_CODE_LINES = 15  # 非 mermaid 代码块行数 WARN 阈值（硬约束 5：文档不堆砌代码，伪代码 ≤10 行）
SEQ_PARTICIPANT_RE = re.compile(r"^(?:participant|actor)\s+(\S+)(?:\s+as\s+(.+))?$", re.I)
SEQ_ARROW_RE = re.compile(r"^([^\s:<>\-]+)\s*(?:--?>>|--?>|--?x|--?\))\s*[+-]?([^\s:]+)\s*:")
NET_CALL_HINT_RE = re.compile(r"\b(Redis|Kafka|RocketMQ|RabbitMQ|Feign|gRPC|Elasticsearch)\b", re.I)

# 占位符禁词与配套匹配模式（按下标对齐）：词边界防误伤——
# “等待定时”“/TODOS” 等正常文本不命中（待定/TODO/TBD/FIXME 带边界；待补充/
# <占位 等词组本身就是占位短语，无需边界）；`……` 为模板省略号（doc-templates.md
# 承诺落笔时必须替换，两侧贴汉字的行文省略号不算）
PLACEHOLDERS = ["TODO", "TBD", "FIXME", "待补充", "待定", "<占位", "<动态", "……"]
PLACEHOLDER_RES = [
    re.compile(r"(?<![A-Za-z0-9_])TODO(?![A-Za-z0-9_])"),
    re.compile(r"(?<![A-Za-z0-9_])TBD(?![A-Za-z0-9_])"),
    re.compile(r"(?<![A-Za-z0-9_])FIXME(?![A-Za-z0-9_])"),
    re.compile(r"待补充"),
    re.compile(r"(?<![一-龥])待定(?![一-龥])"),
    re.compile(r"<占位"),
    re.compile(r"<动态"),
    re.compile(r"(?<![一-龥])……(?![一-龥])"),
]
# 全角/半角冒号等价接受（中文输入法自然形态，与 STATUS_LINE_RE 口径一致）
UNRESOLVED_RE = re.compile(r"\[未决[:：]Q\d+\]")
DEFERRED_RE = re.compile(r"\[延期[:：](Q\d+)\]")
ADR_REF_RE = re.compile(r"ADR-(\d{4})")
STATUS_LINE_RE = re.compile(r"^状态[:：]\s*(Draft|Confirmed)\s*$", re.M)
ADR_FILE_RE = re.compile(r"^(\d{4})-.*\.md$")

EXIT_OK, EXIT_FLOW, EXIT_ERR = 0, 1, 2

# ==================== 日志 / 协议输出（scripts/utils.py，镜像 sensors-analyze） ====================

LOG = logging.getLogger(SKILL_NAME)


# ==================== 错误类型 ====================


class DDError(Exception):
    """执行异常（exit 2）。next_ 可携带修复指引。"""

    def __init__(self, msg: str, next_: str | None = None):
        super().__init__(msg)
        self.msg = msg
        self.next_ = next_


# ==================== 台账 ====================


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def artifact_dir(repo: Path) -> Path:
    return repo / ARTIFACT_DIR


def legacy_ledger_path(repo: Path) -> Path:
    return artifact_dir(repo) / LEDGER_NAME


def feature_ledger_path(repo: Path, feature: str) -> Path:
    if not FEATURE_RE.fullmatch(feature):
        raise DDError(f"--feature 非法：{feature!r}（只允许字母/数字/_/-/中文，不含空格与斜杠）",
                      next_="换一个合法 slug 重试")
    return artifact_dir(repo) / FEATURES_DIR / f"{feature}.json"


def active_file_path(repo: Path) -> Path:
    return artifact_dir(repo) / ACTIVE_NAME


def read_active_feature(repo: Path) -> str | None:
    p = active_file_path(repo)
    if not p.is_file():
        return None
    try:
        val = p.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return val or None


def write_active_feature(repo: Path, feature: str) -> None:
    d = artifact_dir(repo)
    d.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(active_file_path(repo), feature + "\n")


def _legacy_feature_name(repo: Path) -> str | None:
    lp = legacy_ledger_path(repo)
    if not lp.is_file():
        return None
    try:
        data = json.loads(lp.read_text(encoding="utf-8"))
        feat = (data.get("project") or {}).get("feature")
        return feat if isinstance(feat, str) and feat else None
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return None


def list_feature_ledgers(repo: Path) -> list[tuple[str, Path]]:
    """列出目标库下全部特性台账 (feature_slug, path)，稳定排序（含旧 ledger.json 兼容）。"""
    found: dict[str, Path] = {}
    fdir = artifact_dir(repo) / FEATURES_DIR
    if fdir.is_dir():
        for p in sorted(fdir.iterdir()):
            if p.is_file() and p.suffix == ".json" and FEATURE_RE.fullmatch(p.stem):
                found[p.stem] = p
    leg = legacy_ledger_path(repo)
    if leg.is_file():
        lfeat = _legacy_feature_name(repo)
        if lfeat and lfeat not in found:
            found[lfeat] = leg
    return sorted(found.items(), key=lambda x: x[0])


def ledger_path(repo: Path, feature: str | None = None) -> Path:
    """解析目标台账路径（支持多特性隔离与旧 ledger.json 向后兼容）。"""
    if feature is not None:
        fp = feature_ledger_path(repo, feature)
        if fp.is_file():
            return fp
        if _legacy_feature_name(repo) == feature:
            return legacy_ledger_path(repo)
        return fp
    active = read_active_feature(repo)
    if active is not None:
        return ledger_path(repo, active)
    leg = legacy_ledger_path(repo)
    if leg.is_file():
        return leg
    existing = list_feature_ledgers(repo)
    if len(existing) == 1:
        return existing[0][1]
    return leg


def default_log_path(repo: Path) -> Path:
    return artifact_dir(repo) / LOG_NAME


def is_single_mode(ledger: dict) -> bool:
    return ledger.get("mode", "full") == "single"


def validate_ledger(data: object) -> list[str]:
    """结构校验，返回错误清单（空 = 合法）。

    覆盖所有后续会被解引用的字段（docs.*.path / manifest.sections 项形状 /
    kb / question.round·depends_on·adr / history 项）——部分损坏的台账必须在
    此拦下并走「台账结构非法」通道，而不是加载通过后以 KeyError/TypeError
    崩溃、被误报成引擎 bug。
    """
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["台账不是 JSON 对象"]
    if data.get("version") != LEDGER_VERSION:
        errs.append(f"version 应为 {LEDGER_VERSION}，实际 {data.get('version')!r}")
    if data.get("phase") not in PHASES:
        errs.append(f"phase 非法：{data.get('phase')!r}")
    if "mode" in data and data.get("mode") not in MODES:
        errs.append(f"mode 非法：{data.get('mode')!r}（合法：{'|'.join(MODES)}）")
    proj = data.get("project")
    if not isinstance(proj, dict) or not isinstance(proj.get("feature"), str) or not proj.get("feature"):
        errs.append("project.feature 缺失或非非空字符串")
    qs = data.get("questions")
    if not isinstance(qs, list):
        errs.append("questions 不是列表")
    else:
        for i, q in enumerate(qs):
            if not isinstance(q, dict):
                errs.append(f"questions[{i}] 不是对象")
                continue
            for k in ("id", "title", "status"):
                if not isinstance(q.get(k), str) or not q.get(k):
                    errs.append(f"questions[{i}].{k} 缺失")
            if q.get("status") not in ("open", "answered", "deferred", "dropped"):
                errs.append(f"questions[{i}].status 非法：{q.get('status')!r}")
            if q.get("dimension") not in DIMENSIONS:
                errs.append(f"questions[{i}].dimension 非法：{q.get('dimension')!r}")
            if "stage" in q and q["stage"] not in STAGES:
                errs.append(f"questions[{i}].stage 非法：{q['stage']!r}（合法：{'|'.join(STAGES)}）")
            if "round" in q and not isinstance(q["round"], int):
                errs.append(f"questions[{i}].round 非法：{q['round']!r}")
            deps = q.get("depends_on", [])
            if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
                errs.append(f"questions[{i}].depends_on 非法（须为问题 id 列表）")
            adr = q.get("adr")
            if adr is not None and (
                not isinstance(adr, dict)
                or not isinstance(adr.get("needed"), bool)
                or not isinstance(adr.get("path"), str) or not adr.get("path")
            ):
                errs.append(f"questions[{i}].adr 非法（须为 null 或含 needed/path）")
    docs = data.get("docs")
    if not isinstance(docs, dict):
        errs.append("docs 缺失")
    else:
        for d in ("analysis", "design"):
            dd = docs.get(d)
            if not isinstance(dd, dict) or dd.get("status") not in ("draft", "confirmed"):
                errs.append(f"docs.{d}.status 非法：{docs.get(d)!r}")
            elif not isinstance(dd.get("path"), str) or not dd.get("path"):
                errs.append(f"docs.{d}.path 缺失或非非空字符串")
    man = data.get("manifest")
    if not isinstance(man, dict) or not isinstance(man.get("sections"), list):
        errs.append("manifest.sections 缺失或非列表")
    else:
        for i, s in enumerate(man["sections"]):
            if (not isinstance(s, dict) or s.get("doc") not in ("analysis", "design")
                    or not isinstance(s.get("id"), str) or not s.get("id")
                    or not isinstance(s.get("title"), str) or not s.get("title")
                    or not isinstance(s.get("enabled"), bool)):
                errs.append(f"manifest.sections[{i}] 非法（须为 doc/id/title/enabled 对象）")
    kb = data.get("kb")
    if (not isinstance(kb, dict) or not isinstance(kb.get("detected"), list)
            or not isinstance(kb.get("openwiki_mcp"), bool)
            or not (kb.get("primary") is None or isinstance(kb.get("primary"), str))):
        errs.append("kb 非法（须含 detected 列表 / openwiki_mcp 布尔 / primary 字符串或 null）")
    # standards_docs / context_docs 可缺省（init 未填/旧台账）；存在则须为 path/source 对象列表
    for kb_key in ("standards_docs", "context_docs"):
        entries = kb.get(kb_key) if isinstance(kb, dict) else None
        if entries is not None and (
                not isinstance(entries, list)
                or any(not isinstance(e, dict)
                       or not isinstance(e.get("path"), str) or not e.get("path")
                       or e.get("source") not in ("auto", "manual") for e in entries)):
            errs.append(f"kb.{kb_key} 非法（须为含 path/source 的对象列表）")
    if not isinstance(data.get("adrs_dir"), str) or not data.get("adrs_dir"):
        errs.append("adrs_dir 缺失")
    hist = data.get("history")
    if not isinstance(hist, list):
        errs.append("history 不是列表")
    else:
        for i, h in enumerate(hist):
            if not isinstance(h, dict) or not isinstance(h.get("event"), str):
                errs.append(f"history[{i}] 非法（须含 event 字符串）")
    return errs


def load_ledger(repo: Path, feature: str | None = None) -> dict:
    p = ledger_path(repo, feature)
    if not p.is_file():
        hint = (f"台账不存在：{p}（先在目标库 init）" if feature is None
                else f"特性 {feature!r} 的台账不存在：{p}")
        others = list_feature_ledgers(repo)
        if others:
            names = "、".join(f for f, _ in others)
            nxt = f"已有特性：{names}（传 --feature <slug> 指定，或 dd.py init --feature <slug> 新建）"
        else:
            nxt = "收集需求/知识库/代码库信息后执行 dd.py init --feature <slug>"
        raise DDError(hint, next_=nxt)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise DDError(f"台账损坏，无法解析（须 UTF-8）：{p}（{e}）",
                      next_="台账只能经 dd.py 子命令修改；损坏时备份后重新 init") from e
    errs = validate_ledger(data)
    if errs:
        raise DDError("台账结构非法（" + "；".join(errs) + "）",
                      next_="台账禁止手编；只能用 dd.py 子命令修复，损坏时备份后重新 init")
    return data


def save_ledger(repo: Path, ledger: dict, path: Path | None = None) -> None:
    """原子写：同目录临时文件 + fsync + os.replace；失败清理临时文件。"""
    ledger["project"]["updated_at"] = now_iso()
    target = path or ledger_path(repo, ledger["project"]["feature"])
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f"{target.name}.tmp-{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ledger, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    """交付文档的原子写：临时文件 + fsync + os.replace；失败清理临时文件。"""
    tmp = path.parent / f"{path.name}.tmp-{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def add_history(ledger: dict, event: str, detail: str = "") -> None:
    ledger.setdefault("history", []).append({"at": now_iso(), "event": event, "detail": detail})


def q_by_id(ledger: dict) -> dict:
    return {q["id"]: q for q in ledger["questions"]}


def next_qid(ledger: dict) -> str:
    n = 0
    for q in ledger["questions"]:
        m = re.match(r"^Q(\d+)$", q["id"])
        if m:
            n = max(n, int(m.group(1)))
    return f"Q{n + 1:03d}"


def adrs_dir_path(repo: Path, ledger: dict) -> Path:
    return repo / ledger["adrs_dir"]


def scan_adr_files(repo: Path, ledger: dict) -> dict[str, Path]:
    """ADR 目录现有文件：编号→路径（文件名锚定解析）。单一实现，编号分配与
    ⑧b 引用核对共用，文件名约定变更只改这一处。"""
    files: dict[str, Path] = {}
    d = adrs_dir_path(repo, ledger)
    if d.is_dir():
        for p in sorted(d.iterdir()):
            m = ADR_FILE_RE.match(p.name)
            if m:
                files[m.group(1)] = p
    return files


def next_adr_number(repo: Path, ledger: dict) -> int:
    """下一个 ADR 编号 = max(文件系统已有编号, 台账已分配编号) + 1。

    台账侧占坑：文件由 LLM 落笔（建议性 next_step），写盘前编号只存在于
    ledger 中——不看台账会导致连续两次 --adr 都分到同一号（撞号）。
    """
    nums = set(scan_adr_files(repo, ledger))
    for q in ledger["questions"]:
        m = ADR_FILE_RE.match(Path((q.get("adr") or {}).get("path", "")).name)
        if m:
            nums.add(m.group(1))
    return max((int(n) for n in nums), default=0) + 1


# ==================== frontier（纯图算法） ====================


def compute_frontier(questions: list[dict]):
    """返回 (frontier, blocked)。

    frontier：status==open 且全部依赖已决（answered 或 dropped）的问题（按 round、id 排序）。
    blocked ：open 且存在未决（open 或 deferred）依赖的 (问题, [未决依赖])。
    """
    by_id = {q["id"]: q for q in questions}
    frontier: list[dict] = []
    blocked: list[tuple[dict, list[dict]]] = []
    for q in sorted(questions, key=lambda x: (x.get("round", 1), x["id"])):
        if q["status"] != "open":
            continue
        deps = [by_id[d] for d in q.get("depends_on", []) if d in by_id]
        pending = [d for d in deps if d["status"] not in ("answered", "dropped")]
        if not pending:
            frontier.append(q)
        else:
            blocked.append((q, pending))
    return frontier, blocked


def question_stats(ledger: dict) -> dict:
    stats = {"total": 0, "answered": 0, "open": 0, "deferred": 0, "dropped": 0, "adr": 0}
    for q in ledger["questions"]:
        stats["total"] += 1
        stats[q["status"]] += 1
        if (q.get("adr") or {}).get("needed"):
            stats["adr"] += 1
    return stats


# ==================== 门禁（check/confirm 共用） ====================


class Item:
    """一条门禁结果。level: PASS/FAIL/WARN。"""

    def __init__(self, level: str, code: str, msg: str, hint: str = ""):
        self.level, self.code, self.msg, self.hint = level, code, msg, hint


def _parse_fences(lines: list[str]) -> tuple[list[bool], list[tuple[str, list[str], int]], bool]:
    """单一真相的 CommonMark 近似围栏解析器。

    返回 (states, blocks, unclosed)：
    - states  : 逐行是否处于围栏内（开/闭围栏行记 True，标题/状态行等不匹配）；
    - blocks  : 顶层围栏块列表 (lang_lower, content_lines, start_line_1based)，
                外层围栏（如 ````markdown）内嵌套的 ```mermaid 属于外层块正文，
                不再被误当真实图或误判围栏不配平；悬开块以已读行一并纳入；
    - unclosed: 是否存在未闭合的顶层围栏。
    """
    states: list[bool] = []
    blocks: list[tuple[str, list[str], int]] = []
    marker_len = 0
    cur_lang = ""
    cur_lines: list[str] = []
    cur_start = 0
    for idx, line in enumerate(lines, 1):
        s = line.strip()
        m = re.match(r"^(`{3,})(.*)$", s)
        if marker_len == 0:
            if m:
                states.append(True)
                marker_len = len(m.group(1))
                info = m.group(2).strip()
                cur_lang = info.split()[0].lower() if info else ""
                cur_lines = []
                cur_start = idx
            else:
                states.append(False)
        elif m and len(m.group(1)) >= marker_len and not m.group(2).strip():
            states.append(True)
            blocks.append((cur_lang, cur_lines, cur_start))
            marker_len = 0
        else:
            states.append(True)
            cur_lines.append(line)
    unclosed = marker_len > 0
    if unclosed:
        blocks.append((cur_lang, cur_lines, cur_start))
    return states, blocks, unclosed


def _fence_states(lines: list[str]) -> list[bool]:
    return _parse_fences(lines)[0]


def _find_status_line(lines: list[str], states: list[bool]) -> int | None:
    """第一个围栏外的状态行下标；无则 None。"""
    for i, line in enumerate(lines):
        if not states[i] and STATUS_LINE_RE.match(line):
            return i
    return None


def _mermaid_blocks(text: str) -> list[list[str]]:
    """提取顶层 mermaid 围栏块的内容行（复用 _parse_fences）。"""
    _, blocks, _ = _parse_fences(text.splitlines())
    return [blines for lang, blines, _ in blocks if lang == "mermaid"]


def _mermaid_type(block: list[str]) -> str | None:
    for line in block:
        s = line.strip()
        if s and not s.startswith("%%"):  # 跳过 %% 注释与 %%{init:...}%% 指令
            return s.split()[0].lower().split("-")[0]  # stateDiagram-v2 → statediagram
    return None


ARROW_RE = re.compile(r"-->>|-->|->>|-\.->|==>|--\|>|\|\|--")  # 各图型常见边的粗集


def _complexity(block: list[str], mtype: str) -> tuple[int, int]:
    """粗估 (节点数, 边数)。仅用于 WARN 阈值，不追求精确。"""
    if mtype == "sequencediagram":
        actors, edges = set(), 0
        for line in block:
            s = line.strip()
            m = re.match(r"^(?:participant|actor)\s+(\S+)", s)
            if m:
                actors.add(m.group(1))
            edges += len(ARROW_RE.findall(s))
            m2 = re.match(r"^(\S+)\s*(?:-->>|->>|-->|->)", s)
            if m2:
                actors.add(m2.group(1))
        return len(actors), edges
    nodes, edges = set(), 0
    for line in block:
        s = line.strip()
        if not s or s.startswith(("%%", "classDef", "style", "class ")):
            continue
        hits = ARROW_RE.findall(s)
        edges += len(hits)
        if hits:
            for seg in ARROW_RE.split(s):
                tok = seg.strip().split("[")[0].split("(")[0].strip()
                for piece in tok.split():
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", piece):
                        nodes.add(piece)
    if not edges:  # 无边的图（纯节点清单）按非空行估
        body = [l for l in block if l.strip() and not l.strip().startswith("%%")]
        return max(len(body), 1), 0
    return len(nodes), edges


def _parse_net_call_table(section_lines: list[str], section_states: list[bool]) -> tuple[list[tuple[str, str]], bool]:
    """解析「核心逻辑说明」中的网络调用清单表，返回 ([(target, kind_lower), ...], explicit_none)。"""
    explicit_none = False
    entries: list[tuple[str, str]] = []
    i, n = 0, len(section_lines)
    while i < n:
        if section_states[i]:
            i += 1
            continue
        s = section_lines[i].strip()
        if "无网络调用" in s:
            explicit_none = True
        if s.startswith("|") and "目标" in s and "类型" in s and i + 1 < n:
            sep = section_lines[i + 1].strip()
            if sep.startswith("|") and re.fullmatch(r"[\|\-\s:]+", sep):
                headers = [c.strip() for c in s.strip("|").split("|")]
                t_idx = next((k for k, h in enumerate(headers) if "目标" in h), None)
                k_idx = next((k for k, h in enumerate(headers) if "类型" in h), None)
                i += 2
                while i < n and not section_states[i]:
                    row = section_lines[i].strip()
                    if not row.startswith("|"):
                        break
                    cols = [c.strip() for c in row.strip("|").split("|")]
                    if t_idx is not None and k_idx is not None and max(t_idx, k_idx) < len(cols):
                        target = cols[t_idx].strip("` ")
                        kind = cols[k_idx].strip("` ").lower()
                        if target and target != "-" and target != "—":
                            entries.append((target, kind))
                    i += 1
                continue
        i += 1
    return entries, explicit_none


def _extract_seq_interactions(blocks: list[tuple[str, list[str], int]]) -> tuple[set[str], set[str]]:
    """提取所有 sequenceDiagram 中有真实调用箭头的参与方集合（id 与 alias 小写）及仅声明集合。"""
    active: set[str] = set()
    declared: set[str] = set()
    for lang, block, _ in blocks:
        if lang != "mermaid" or _mermaid_type(block) != "sequencediagram":
            continue
        id_to_alias: dict[str, str] = {}
        touched_ids: set[str] = set()
        for raw in block:
            s = raw.strip()
            if not s or s.startswith("%%"):
                continue
            pm = SEQ_PARTICIPANT_RE.match(s)
            if pm:
                pid = pm.group(1).strip()
                alias = (pm.group(2) or "").strip()
                declared.add(pid.lower())
                if alias:
                    id_to_alias[pid.lower()] = alias.lower()
                    declared.add(alias.lower())
                continue
            am = SEQ_ARROW_RE.match(s)
            if am:
                touched_ids.add(am.group(1).strip().lower())
                touched_ids.add(am.group(2).strip().lower())
        for pid in touched_ids:
            active.add(pid)
            if pid in id_to_alias:
                active.add(id_to_alias[pid])
    return active, declared


def _check_net_calls(lines: list[str], states: list[bool], headings: dict[str, int],
                     blocks: list[tuple[str, list[str], int]], ledger: dict) -> list[Item]:
    """设计文档网络调用清单 ↔ sequenceDiagram 100% 覆盖硬门禁。"""
    enabled = {s["id"] for s in ledger["manifest"]["sections"] if s["doc"] == "design" and s["enabled"]}
    if "core-logic" not in enabled:
        return []
    core_title = next((t for d, sid, t, _ in MANIFEST_DEFAULTS if d == "design" and sid == "core-logic"), "核心逻辑说明")
    if core_title not in headings:
        return []
    start = headings[core_title] + 1
    end = len(lines)
    for k in range(start, len(lines)):
        if not states[k] and re.match(r"^#{1,2}\s", lines[k]):
            end = k
            break

    entries, explicit_none = _parse_net_call_table(lines[start:end], states[start:end])
    db_on, cache_on = "db" in enabled, "cache" in enabled
    if not entries:
        if explicit_none and not db_on and not cache_on:
            return [Item("PASS", "net-call-ok", "已声明无网络调用且未启用数据库/缓存章节")]
        need = "、".join([x for x, on in (("数据库", db_on), ("缓存", cache_on)) if on])
        extra = f"（当前已启用{need}章节）" if need else ""
        return [Item("FAIL", "net-call-table",
                     f"「{core_title}」缺少有效的「网络调用清单」表{extra}",
                     "按 references/doc-templates.md 补齐 ### 网络调用清单 表（含 目标/类型 列）；纯本地无网络调用且停用 db/cache 时写明「无网络调用」")]

    out: list[Item] = []
    kinds = {k for _, k in entries}
    if db_on and "db" not in kinds:
        out.append(Item("FAIL", "net-call-db",
                        "已启用「数据库设计」但网络调用清单缺少 DB 类型条目",
                        "在 ### 网络调用清单 补充 DB 目标并在 sequenceDiagram 中画出数据库调用"))
    if cache_on and "cache" not in kinds:
        out.append(Item("FAIL", "net-call-cache",
                        "已启用「缓存设计」但网络调用清单缺少 Cache 类型条目",
                        "在 ### 网络调用清单 补充 Cache/Redis 目标并在 sequenceDiagram 中画出缓存调用"))

    active, declared = _extract_seq_interactions(blocks)
    for target, _ in entries:
        t_norm = target.strip().lower()
        if t_norm not in active:
            if t_norm in declared:
                out.append(Item("FAIL", "net-call-sequence",
                                f"网络调用目标「{target}」在 sequenceDiagram 中仅声明了 participant 但无调用箭头",
                                f"在 sequenceDiagram 中补画与 {target} 的实际调用交互箭头"))
            else:
                out.append(Item("FAIL", "net-call-sequence",
                                f"网络调用目标「{target}」未在任何 sequenceDiagram 中体现",
                                f"在 sequenceDiagram 中将 {target} 作为独立 participant 并画出调用箭头（禁止折叠/省略）"))

    # 正文信号词提示（仅 WARN，防误杀纯术语提及）
    listed_blob = " ".join(f"{t} {k}" for t, k in entries).lower()
    prose = "\n".join(line for line, in_fence in zip(lines, states) if not in_fence)
    missed_hints = sorted({m.group(1) for m in NET_CALL_HINT_RE.finditer(prose)
                           if m.group(1).lower() not in listed_blob and m.group(1).lower() not in active})
    if missed_hints:
        out.append(Item("WARN", "net-call-hint",
                        f"正文提及 {'、'.join(missed_hints)} 但未出现在网络调用清单或 sequenceDiagram 中",
                        "若涉及真实网络调用请补充到 ### 网络调用清单 并在 sequenceDiagram 中体现"))

    if not any(i.level == "FAIL" for i in out):
        out.append(Item("PASS", "net-call-ok", f"网络调用清单全部 {len(entries)} 项已在 sequenceDiagram 中体现"))
    return out


def check_doc(repo: Path, ledger: dict, doc_key: str, confirm_mode: bool = False) -> tuple[list[Item], set[str]]:
    """对单份文档跑检查项 ①~⑧（⑨⑩ 由 run_checks 汇总层处理）。

    - 围栏代码块内的标题/状态行不参与判定（防引用模板骨架欺骗门禁）；
    - confirm_mode=True 时 ⑦ 只要求存在围栏外状态行——confirm 将强制同步为
      Confirmed，Draft↔Confirmed 漂移由重跑 confirm 自愈（严格对账归 check）；
    - 返回 (items, 文中出现的 ADR 引用号集合)（run_checks 全局对账 c 用）。
    """
    items: list[Item] = []
    doc = ledger["docs"][doc_key]
    path = repo / doc["path"]

    if not path.is_file():
        items.append(Item("FAIL", "doc-missing", f"文档不存在：{doc['path']}",
                          "按 references/doc-templates.md 骨架创建文档（H1 下第二行写 状态: Draft）"))
        return items, set()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        items.append(Item("FAIL", "doc-read", f"文档读取失败（须 UTF-8）：{e}"))
        return items, set()
    lines = text.splitlines()
    states, blocks, unclosed = _parse_fences(lines)

    # ① 章节完整性（H2 精确标题，且非空；围栏内的标题不算——引用的模板骨架不是正文）
    headings = {}
    for i, line in enumerate(lines):
        if states[i]:
            continue
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            headings.setdefault(m.group(1), i)
    sec_items: list[Item] = []
    n_enabled = 0
    for s in ledger["manifest"]["sections"]:
        if s["doc"] != doc_key or not s["enabled"]:
            continue
        n_enabled += 1
        if s["title"] not in headings:
            sec_items.append(Item("FAIL", "section-missing",
                                  f"缺少章节「## {s['title']}」",
                                  "章节标题须与 manifest 完全一致（dd.py MANIFEST_DEFAULTS 为单一事实源）"))
            continue
        j = headings[s["title"]]
        # 章节边界只认围栏外的 H1/H2：H3+ 子标题及其内容都算本章节实体
        nxt = len(lines)
        for k in range(j + 1, len(lines)):
            if not states[k] and re.match(r"^#{1,2}\s", lines[k]):
                nxt = k
                break
        if not "\n".join(lines[j + 1:nxt]).strip():
            sec_items.append(Item("FAIL", "section-empty", f"章节「{s['title']}」为空",
                                  "补充内容；确不需要该章节时先 dd.py manifest --disable <id>"))
    # 每个门都给结论：全过时发 PASS（SKILL.md 阶段 4 的逐项 PASS/FAIL/WARN）
    items.extend(sec_items or [Item("PASS", "sections-ok", f"启用章节全部齐全非空（{n_enabled} 项）")])

    # ② 代码围栏配平（与 _parse_fences 同口径：CommonMark 长度匹配，嵌套围栏不误报）
    if unclosed:
        items.append(Item("FAIL", "fence-imbalance",
                          f"存在未闭合的代码围栏（起始行 L{blocks[-1][2]}）", "补齐缺失的闭合围栏"))
    else:
        items.append(Item("PASS", "fence-ok", f"代码围栏配平（{len(blocks)} 个代码块）"))

    # ③④ 图类型白名单 + 复杂度（仅检顶层 mermaid 块）+ 非 mermaid 超长代码块 WARN（硬约束 5）
    mermaid_n = 0
    mm_items: list[Item] = []
    for lang, block, start_line in blocks:
        if lang != "mermaid":
            if len(block) > MAX_CODE_LINES:
                items.append(Item(
                    "WARN", "code-block-long",
                    f"第 L{start_line} 行起的代码块（{lang or '无语言标注'}）共 {len(block)} 行，超过 {MAX_CODE_LINES} 行上限",
                    "硬约束 5：文档不堆砌代码；接口用表格+一行签名，DB 用表结构+erDiagram，伪代码 ≤10 行",
                ))
            continue
        mermaid_n += 1
        t = _mermaid_type(block)
        if t is None:
            mm_items.append(Item("FAIL", "mermaid-empty", f"第 {mermaid_n} 张 mermaid 图为空"))
            continue
        if t not in MERMAID_ALLOWED:
            mm_items.append(Item("FAIL", "mermaid-type",
                                 f"第 {mermaid_n} 张图类型 `{t}` 不在白名单（flowchart/sequenceDiagram/classDiagram/stateDiagram/erDiagram）",
                                 "逻辑设计不用 mindmap/gantt/pie 等，按 references/mermaid-uml.md 改型"))
            continue
        shown = MERMAID_ALIAS.get(t, t)
        nodes, edges = _complexity(block, t)
        if nodes > MAX_NODES or edges > MAX_EDGES:
            mm_items.append(Item("WARN", "mermaid-complex",
                                 f"第 {mermaid_n} 张图（{shown}）粗估 {nodes} 节点/{edges} 边，超上限 {MAX_NODES}/{MAX_EDGES}",
                                 "拆分为多张图，每图只回答一个问题"))
    items.extend(mm_items)
    if mermaid_n and not any(i.level == "FAIL" for i in mm_items):
        items.append(Item("PASS", "mermaid-ok", f"{mermaid_n} 张 mermaid 图类型全部在白名单"))

    # ⑤ 未决/延期标记（全角/半角冒号等价）
    marker_items: list[Item] = []
    unresolved = UNRESOLVED_RE.findall(text)
    if unresolved:
        marker_items.append(Item("FAIL", "unresolved-marker",
                                 f"存在未决标记 {'、'.join(sorted(set(unresolved)))}",
                                 "未决问题必须先 q-answer 或裁剪出范围（写进 IN/OUT）"))
    doc_deferred = set(DEFERRED_RE.findall(text))
    if doc_key == "design":
        if doc_deferred:
            marker_items.append(Item("FAIL", "deferred-marker",
                                     f"设计文档不允许延期标记：{'、'.join(sorted(doc_deferred))}",
                                     "详细设计确认前延期问题必须答掉或裁剪出范围"))
    else:
        ledger_deferred = {q["id"] for q in ledger["questions"] if q["status"] == "deferred"}
        missing = ledger_deferred - doc_deferred
        dangling = doc_deferred - ledger_deferred
        if missing:
            marker_items.append(Item("FAIL", "deferred-reconcile",
                                     f"台账延期但文档未标注：{'、'.join(sorted(missing))}",
                                     "在「未决与延期」节逐条 [延期:Qxxx] 标注"))
        if dangling:
            marker_items.append(Item("FAIL", "deferred-reconcile",
                                     f"文档延期标记在台账中不存在或非延期：{'、'.join(sorted(dangling))}",
                                     "标记必须与台账 deferred 集合一一对应"))
    items.extend(marker_items or [Item("PASS", "markers-ok", "未决/延期标记与台账对账一致")])

    # ⑥ 占位符（词边界：等待定时 / TODOS 等正常文本不误伤）
    ph_hits = [w for w, pat in zip(PLACEHOLDERS, PLACEHOLDER_RES) if pat.search(text)]
    if ph_hits:
        items.append(Item("FAIL", "placeholder",
                          f"存在占位符残留：{'、'.join(ph_hits)}",
                          "所有占位符（含模板省略号 ……）替换为具体内容后才能确认"))
    else:
        items.append(Item("PASS", "placeholder-ok", "无占位符残留"))

    # ⑦ 状态行与台账一致（只认围栏外状态行）
    expect = "Confirmed" if doc["status"] == "confirmed" else "Draft"
    idx = _find_status_line(lines, states)
    if idx is None:
        items.append(Item("FAIL", "status-line", f"缺少状态行（H1 下应有 `状态: {expect}`）"))
    else:
        val = STATUS_LINE_RE.match(lines[idx]).group(1)
        if confirm_mode:
            items.append(Item("PASS", "status-ok", f"状态行存在（{val}），confirm 将同步为 Confirmed"))
        elif val != expect:
            items.append(Item("FAIL", "status-line",
                              f"状态行为 {val}，台账为 {doc['status']}（期望 {expect}）",
                              "状态行只能随 confirm 流转，勿手改漂移；确认意图仍在时重跑 confirm 可自愈同步"))
        else:
            items.append(Item("PASS", "status-ok", f"状态行 {val} 与台账一致"))

    # ⑧ ADR 对账（b：文档引用→文件存在；a/c 在 run_checks 汇总层做全局对账）
    adr_files = scan_adr_files(repo, ledger)
    refs = set(ADR_REF_RE.findall(text))
    ref_bad = [num for num in sorted(refs) if num not in adr_files]
    for num in ref_bad:
        items.append(Item("FAIL", "adr-ref",
                          f"文档引用 ADR-{num} 但 {ledger['adrs_dir']}/{num}-*.md 不存在",
                          "按分配路径补写 ADR 文件（references/doc-templates.md 的 ADR 模板）"))
    if not ref_bad:
        items.append(Item("PASS", "adr-ref-ok", f"文档 ADR 引用均有对应文件（{len(refs)} 处）"))

    if doc_key == "design":
        items.extend(_check_net_calls(lines, states, headings, blocks, ledger))
        if mermaid_n == 0 and any(
                s["doc"] == "design" and s["id"] == "core-logic" and s["enabled"]
                for s in ledger["manifest"]["sections"]):
            items.append(Item("WARN", "mermaid-none",
                              "设计文档没有任何 mermaid 图", "复杂逻辑应以图表达（硬约束 5）"))
    return items, refs


def run_checks(repo: Path, ledger: dict, which: str,
               confirm_doc: str | None = None) -> tuple[list[Item], bool]:
    """跑门禁。which: analysis|design|all（full 模式下 design 含 analysis 复检——确认后
    劣化的分析文档必须挡住 design 确认与 finish；single 模式只检 design）。返回 (items, has_fail)。

    confirm_doc：正在 confirm 的文档键——该文档的 ⑦ 状态行检查放宽为
    「存在即可」（confirm 会强制同步），其余文档仍严格对账。
    """
    items: list[Item] = []
    single = is_single_mode(ledger)
    if single:
        docs = ["design"]
    else:
        docs = ["analysis", "design"] if which in ("all", "design") else [which]
    stats = question_stats(ledger)

    refs_union: set[str] = set()
    for dk in docs:
        doc_items, refs = check_doc(repo, ledger, dk, confirm_mode=(dk == confirm_doc))
        items.extend(doc_items)
        refs_union |= refs
        # ⑨⑩ 前置
        if dk == "analysis" and which in ("analysis", "all"):
            if stats["open"] > 0:
                items.append(Item("FAIL", "open-questions",
                                  f"台账还有 {stats['open']} 个 open 问题",
                                  "frontier 清零（全部 q-answer / --defer / --drop）后才能确认分析文档"))
            else:
                items.append(Item("PASS", "open-ok", "台账 open 问题已清零"))
        if dk == "design":
            prereq_ok = True
            if not single and ledger["docs"]["analysis"]["status"] != "confirmed":
                items.append(Item("FAIL", "design-prereq",
                                  "分析文档尚未 confirmed",
                                  "先 check+confirm analysis，再 phase design-grilling 完成设计拷问后 phase design-doc"))
                prereq_ok = False
            if not single and ledger["phase"] not in ("design-doc", "done"):
                # 堵死后门：不经 phase design-doc（防空过守卫所在）直接 confirm 设计文档
                items.append(Item("FAIL", "design-grilling",
                                  f"设计文档门禁要求 phase 为 design-doc（当前 {ledger['phase']}）",
                                  "设计拷问完成并经用户确认后 dd.py phase design-doc（零新增设计问题带 --reason）"))
                prereq_ok = False
            if stats["open"] > 0 or stats["deferred"] > 0:
                items.append(Item("FAIL", "design-prereq",
                                  f"设计确认要求台账零 open 零 deferred（当前 open={stats['open']} deferred={stats['deferred']}）",
                                  "延期问题要么答掉（q-answer），要么裁剪掉（q-answer --drop --reason）"))
                prereq_ok = False
            if prereq_ok:
                ok_msg = ("前置满足：单文档模式、台账零 open 零 deferred" if single
                          else "前置满足：analysis 已确认、台账零 open 零 deferred")
                items.append(Item("PASS", "prereq-ok", ok_msg))

    # 未被检文档的 ADR 引用并入（全局对账 c 的口径是「任何决策表」）
    active_doc_keys = ("design",) if single else ("analysis", "design")
    for dk in active_doc_keys:
        if dk in docs:
            continue
        p = repo / ledger["docs"][dk]["path"]
        if p.is_file():
            try:
                refs_union |= set(ADR_REF_RE.findall(p.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError):
                pass

    # ⑧ 全局对账（不依赖 which，对台账里分配过的 ADR 负责；编号从文件名锚定解析，
    # 目录名里的年份片段（如 docs/2024-adr/0001-x.md）不得冒充编号）
    adr_audited = 0
    adr_audit_ok = True
    for q in ledger["questions"]:
        adr = q.get("adr") or {}
        if adr.get("needed") and q["status"] == "answered":
            adr_audited += 1
            p = repo / adr.get("path", "")
            num_m = ADR_FILE_RE.match(Path(adr.get("path", "")).name)
            if not p.is_file():
                items.append(Item("FAIL", "adr-file",
                                  f"{q['id']} 分配了 ADR 但文件不存在：{adr.get('path')}",
                                  "按 references/doc-templates.md 的 ADR 模板立即补写"))
                adr_audit_ok = False
            elif num_m and num_m.group(1) not in refs_union:
                items.append(Item("FAIL", "adr-ref",
                                  f"ADR-{num_m.group(1)}（{q['id']}）未被任何决策表引用",
                                  "在分析或设计文档的决策表/ADR 索引中补 ADR-NNNN 引用"))
                adr_audit_ok = False
    if adr_audited and adr_audit_ok:
        items.append(Item("PASS", "adr-audit-ok",
                          f"ADR 对账通过（{adr_audited} 项分配：文件存在且被引用）"))
    has_fail = any(i.level == "FAIL" for i in items)
    return items, has_fail


def render_items(items: list[Item]) -> None:
    for i in items:
        line = f"[{i.level}] {i.code}: {i.msg}"
        if i.hint:
            line += f"\n       ↳ {i.hint}"
        print(line)


# ==================== 各子命令（返回 (exit_code, next_step)） ====================


def _detect_docs_root(repo: Path) -> str:
    if (repo / "docs").is_dir():
        return "docs"
    if (repo / "doc").is_dir():
        return "doc"
    return "docs"


def detect_standards_docs(repo: Path) -> list[str]:
    """根目录、docs 根及 docs 下非隐藏直接子目录（排除 design/adr）中按文件名特征探测规范文档。"""
    docs_root = repo / _detect_docs_root(repo)
    scan_dirs: list[Path] = [repo, docs_root]
    if docs_root.is_dir():
        for sub in sorted(docs_root.iterdir()):
            if (sub.is_dir() and not sub.name.startswith(".")
                    and sub.name.lower() not in STANDARDS_SKIP_SUBDIRS):
                scan_dirs.append(sub)
    hits: list[str] = []
    for d in scan_dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if not p.is_file() or p.suffix.lower() != ".md":
                continue
            if p.name.lower() in STANDARDS_EXACT_NAMES or STANDARDS_NAME_RE.search(p.stem):
                hits.append(p.relative_to(repo).as_posix())
    return sorted(dict.fromkeys(hits))


def detect_context_docs(repo: Path) -> list[str]:
    """领域术语表（只读基线）：根 CONTEXT.md / CONTEXT-MAP.md，及 MAP 里指向仓库内现存 .md 的相对链接
    （越出仓库的链接不登记——登记了就能拿它探仓库外有没有某个文件）。"""
    hits = [name for name in CONTEXT_FILENAMES if (repo / name).is_file()]
    context_map = repo / "CONTEXT-MAP.md"
    if context_map.is_file():
        try:
            links = CONTEXT_LINK_RE.findall(context_map.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            links = []
        for raw in links:
            target = (repo / raw.strip()).resolve()
            # shortcut: 链接不做百分号解码，CONTEXT-MAP 里带空格的路径写不进来时用 kb-scan --context 手动登记
            if target.is_file() and target.is_relative_to(repo.resolve()):
                hits.append(target.relative_to(repo.resolve()).as_posix())
    return sorted(dict.fromkeys(hits))


def _agent_ignored(repo: Path) -> bool:
    """目标库 .gitignore 是否已忽略 .agent/（git 语义等价形都算：.agent、/.agent、**/.agent）。"""
    gi = repo / ".gitignore"
    if not (repo / ".git").exists():
        return True  # 非 git 仓库，不做提醒
    if not gi.is_file():
        return False
    for line in gi.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("!"):
            continue
        if s.rstrip("/") in (".agent", "/.agent", "**/.agent"):
            return True
    return False


def _brief_status(ledger: dict) -> str:
    stats = question_stats(ledger)
    drop_s = f" / dropped {stats['dropped']}" if stats["dropped"] else ""
    mode_s = "  mode: single" if is_single_mode(ledger) else ""
    doc_s = (f"文档 design={ledger['docs']['design']['status']}" if is_single_mode(ledger)
             else f"文档 analysis={ledger['docs']['analysis']['status']} design={ledger['docs']['design']['status']}")
    return (f"phase: {ledger['phase']}  feature: {ledger['project']['feature']}{mode_s}  "
            f"问题 {stats['total']}：answered {stats['answered']} / open {stats['open']} / "
            f"deferred {stats['deferred']}{drop_s}  {doc_s}")


def _print_overview(ledger: dict, stats: dict) -> None:
    """frontier 与 status 共用的台账概要头（单一实现，防两个恢复入口各说各话）。"""
    mode_s = "  mode: single" if is_single_mode(ledger) else ""
    drop_s = f" / dropped {stats['dropped']}" if stats["dropped"] else ""
    print(f"== design-doc-writer 台账 ==  phase: {ledger['phase']}  feature: {ledger['project']['feature']}{mode_s}")
    print(f"问题 {stats['total']}：answered {stats['answered']} / open {stats['open']} / "
          f"deferred {stats['deferred']}{drop_s}   ADR 已分配 {stats['adr']}")


PHASE_GUIDE = {
    "intake": "输入已收集则 dd.py phase analyzing 进入分析阶段，随后 dd.py kb-scan",
    "analyzing": "dd.py kb-scan 后按 primary 知识库做事实调研，对照 references/question-dimensions.md 逐维度 dd.py q-add",
    "grilling": "dd.py frontier 取本轮问题，按 grilling 格式一轮全问（建议每轮 3~6 题；编号+推荐答案+---），用户答复后 dd.py q-answer（支持 --batch）",
    "analysis-doc": "按 references/doc-templates.md 写需求分析文档（状态: Draft），dd.py check --doc analysis 迭代到 PASS，用户明确确认后 dd.py confirm --doc analysis --because \"<原话摘要>\"",
    "design-grilling": "对照 references/question-dimensions.md 的设计拷问维度 dd.py q-add 设计问题，dd.py frontier 取本轮问题按 grilling 格式提问，用户答复后 dd.py q-answer；frontier 清零并经用户确认后 dd.py phase design-doc（零设计问题时带 --reason）",
    "design-doc": "按模板写详细设计文档（接口表格化、复杂逻辑 mermaid、TDD 用例表；命名与码值遵循 references/coding-standards.md，目标库规范优先），dd.py check --doc design 迭代到 PASS",
    "done": "流程已完成：向用户逐文件汇报产出路径与状态（如需评审后修订请 dd.py reopen --reason \"<原因>\"）",
}


def _phase_guide(ledger: dict) -> str:
    return PHASE_GUIDE[ledger["phase"]]


def _arg_feature(args) -> str | None:
    return getattr(args, "feature", None)


def cmd_init(args, repo: Path) -> tuple[int, str]:
    feat = _arg_feature(args)
    if not feat:
        raise DDError("init 须提供 --feature <slug>", next_="执行 dd.py init --feature <slug>")
    if not FEATURE_RE.fullmatch(feat):
        raise DDError(f"--feature 非法：{feat!r}（只允许字母/数字/_/-/中文，不含空格与斜杠）",
                      next_="换一个合法 slug 重新 init")
    lp = ledger_path(repo, feat)
    if lp.is_file():
        ledger = load_ledger(repo, feat)
        write_active_feature(repo, feat)
        print("== 台账已存在（恢复模式，绝不重置） ==")
        print(_brief_status(ledger))
        print(f"台账：{lp}")
        return EXIT_OK, _phase_guide(ledger)

    root = _detect_docs_root(repo)
    analysis = args.analysis_doc or f"{root}/design/{feat}/requirements-analysis.md"
    design = args.design_doc or f"{root}/design/{feat}/design.md"
    adrs_dir = args.adrs_dir or f"{root}/adr"
    mode = args.mode

    preset = SHAPE_PRESETS[args.shape]
    sections = []
    for doc, sid, title, default in MANIFEST_DEFAULTS:
        enabled = False if (mode == "single" and doc == "analysis") else bool(preset.get(sid, default))
        sections.append({"doc": doc, "id": sid, "title": title, "enabled": enabled})
    reason = f"shape={args.shape} mode={mode} 预置（可用 dd.py manifest --enable/--disable 调整）"
    # 台账只存会被读回的字段：时间戳/缘由走 history[]（审计一致，无只写冗余）
    ledger = {
        "version": LEDGER_VERSION,
        "note": "本文件只允许经 scripts/dd.py 子命令修改，禁止手编",
        "mode": mode,
        "project": {"feature": feat, "updated_at": now_iso()},
        "phase": "intake",
        "kb": {"detected": [], "openwiki_mcp": False, "primary": None},
        "questions": [],
        "docs": {
            "analysis": {"path": analysis, "status": "draft", "confirmed_at": None, "because": None},
            "design": {"path": design, "status": "draft", "confirmed_at": None, "because": None},
        },
        "manifest": {"sections": sections, "reason": reason},
        "adrs_dir": adrs_dir,
        "history": [],
    }
    add_history(ledger, "init", f"feature={feat} shape={args.shape} mode={mode}")
    target = feature_ledger_path(repo, feat)
    save_ledger(repo, ledger, path=target)
    write_active_feature(repo, feat)

    print(f"== init 完成 ==  feature: {feat}  shape: {args.shape}  mode: {mode}")
    if mode == "full":
        print(f"分析文档（建议路径）：{analysis}")
    print(f"设计文档（建议路径）：{design}")
    print(f"ADR 目录：{adrs_dir}")
    print(f"台账：{target}")
    if not _agent_ignored(repo):
        print("提醒：.agent/ 尚未被 .gitignore 覆盖，建议添加（台账与日志不随仓库提交）")
    return EXIT_OK, ("dd.py phase analyzing 进入分析阶段，随后 dd.py kb-scan 探测知识库"
                     "（有 openwiki MCP 时加 --openwiki）")


def _manual_entries(repo: Path, ledger: dict, kb_key: str, paths: list[str] | None, flag: str) -> list[str]:
    """kb.<kb_key> 的手动登记项：既有手动项 + 本次 flag 新增（相对路径按目标库根解析）。"""
    manual = [e["path"] for e in (ledger["kb"].get(kb_key) or [])
              if e.get("source") == "manual" and e.get("path")]
    for p in paths or []:
        cand = Path(p)
        if not cand.is_file():
            cand = repo / p
        if not cand.is_file():
            raise DDError(f"{flag} 文件不存在：{p}（相对路径按目标库根解析）",
                          next_="确认路径后重试（可多次传以登记多个）")
        rp = cand.resolve()
        rel = rp.relative_to(repo).as_posix() if rp.is_relative_to(repo) else str(p)
        if rel not in manual:
            manual.append(rel)
    return manual


def cmd_kb_scan(args, repo: Path) -> tuple[int, str]:
    feat = _arg_feature(args)
    ledger = load_ledger(repo, feat)
    detected = []
    primary = None
    for kind, dirname, guide in KB_SOURCES:
        d = repo / dirname
        usable = d.is_dir() and any(d.iterdir())
        if d.is_dir():
            detected.append({"kind": kind, "detail": dirname + ("/" if usable else "（空目录）"),
                             "usable": usable})
        if usable and primary is None:
            primary = kind
    # 规范文档 / 领域术语表 = 自动探测 + 手动登记合并（本次新增；重扫保留既有手动项）
    std_manual = _manual_entries(repo, ledger, "standards_docs", args.standards, "--standards")
    ctx_manual = _manual_entries(repo, ledger, "context_docs", args.context, "--context")
    std_docs = ([{"path": p, "source": "auto"} for p in detect_standards_docs(repo)]
                + [{"path": p, "source": "manual"} for p in std_manual])
    ctx_docs = ([{"path": p, "source": "auto"} for p in detect_context_docs(repo)]
                + [{"path": p, "source": "manual"} for p in ctx_manual])
    ledger["kb"] = {
        "detected": detected,
        "openwiki_mcp": bool(args.openwiki),
        "primary": primary,
        "standards_docs": std_docs,
        "context_docs": ctx_docs,
    }
    add_history(ledger, "kb-scan", f"primary={primary} openwiki={bool(args.openwiki)}"
                + (f" standards={len(std_docs)}" if std_docs else "")
                + (f" context={len(ctx_docs)}" if ctx_docs else ""))
    save_ledger(repo, ledger)

    print("== kb-scan ==")
    guides = {k: g for k, _, g in KB_SOURCES}
    if detected:
        for d in detected:
            mark = "可用" if d["usable"] else "空目录（不可用）"
            print(f"  [{d['kind']}] {d['detail']} —— {mark}")
            if d["usable"]:
                print(f"      检索：{guides[d['kind']]}")
    else:
        dirs = "/".join(dn for _, dn, _ in KB_SOURCES)
        print(f"  未探测到任何知识库目录（{dirs}）")
    if args.openwiki:
        print("  [openwiki] MCP 自报可用：openwiki_search / openwiki_read")
    if std_docs:
        print(f"规范文档（{len(std_docs)}）：写两份文档前通读；命名/码值以它们为准，"
              "与 references/coding-standards.md 基线冲突时基线让位")
        for e in std_docs:
            print(f"  [{e['source']}] {e['path']}")
    else:
        print("规范文档：未探测到（团队有开发规范/SQL 规约时问用户路径，"
              "dd.py kb-scan --standards <路径> 登记，可多次）")
    if ctx_docs:
        print(f"领域术语表（{len(ctx_docs)}）：拷问前先通读，用户用词与既有定义冲突时当场挑明；"
              "本技能只读不改它，拍板术语落需求分析文档的术语表")
        for e in ctx_docs:
            print(f"  [{e['source']}] {e['path']}")
    else:
        print("领域术语表：未探测到 CONTEXT.md / CONTEXT-MAP.md"
              "（目标库另有术语表时 dd.py kb-scan --context <路径> 登记，可多次）")
    print(f"primary：{primary or '（无 → 降级直接读码）'}（默认建议，可按问题性质改用任一可用源）")
    nxt = ("按 primary 做事实调研，对照 references/question-dimensions.md 逐维度 dd.py q-add"
           if primary else "直接读码做事实调研，对照 references/question-dimensions.md 逐维度 dd.py q-add")
    if std_docs:
        nxt += "；规范文档先通读，命名与码值按 references/coding-standards.md（规范文档优先）"
    if ctx_docs:
        nxt += "；术语表先通读，拷问时对照既有定义挑刺"
    return EXIT_OK, nxt


def _add_one_question(ledger: dict, spec: dict) -> str:
    dim = spec.get("dimension", "")
    if dim not in DIMENSIONS:
        raise DDError(f"dimension 非法：{dim!r}（枚举见 SKILL.md / references/question-dimensions.md）",
                      next_="修正 dimension 后重试")
    for k in ("title", "body", "recommendation"):
        if not isinstance(spec.get(k), str) or not spec.get(k):
            raise DDError(f"问题缺少必填字段 {k}",
                          next_="每个问题都要有 title/body/recommendation（grilling：每题必附推荐答案）")
    by_id = q_by_id(ledger)
    deps_raw = spec.get("depends_on", []) or []
    if isinstance(deps_raw, str):
        deps_raw = [d.strip() for d in deps_raw.split(",") if d.strip()]
    for d in deps_raw:
        if d not in by_id:
            raise DDError(f"depends_on 引用不存在的问题：{d}", next_="依赖只能指向已存在的问题 id")
    qid = next_qid(ledger)
    deps = list(dict.fromkeys(deps_raw))
    if qid in deps:
        raise DDError("问题不能依赖自身")
    # stage 记问题属于哪一轮拷问（防空过守卫据此判断设计拷问是否真做过）；缺省按当前阶段推
    stage = spec.get("stage") or ("design" if ledger["phase"] in ("design-grilling", "design-doc") else "requirements")
    if stage not in STAGES:
        raise DDError(f"stage 非法：{stage!r}（合法：{'|'.join(STAGES)}）",
                      next_="修正 stage 后重试（需求拷问的问题填 requirements，设计拷问的填 design）")
    q = {
        "id": qid,
        "round": 1 + max([by_id[d]["round"] for d in deps], default=0),
        "stage": stage,
        "dimension": dim,
        "title": spec["title"],
        "body": spec["body"],
        "recommendation": spec["recommendation"],
        "depends_on": deps,
        "status": "open",
        "answer": None,
        "answered_at": None,
        "adr": None,
        "facts": spec.get("facts") or None,
    }
    ledger["questions"].append(q)
    # 防环校验由 cmd_q_add 在整批加完后做一次（依赖只允许指向现存 id，
    # 单加一个节点不可能成环；每问全量 DFS 是 O(B·(N+B)) 的无谓开销）
    return qid


def _assert_acyclic(ledger: dict) -> None:
    """graphlib 一次迭代遍历做防环（CycleError 自带完整环路径）。"""
    by_id = q_by_id(ledger)
    graph = {qid: [d for d in q.get("depends_on", []) if d in by_id] for qid, q in by_id.items()}
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError as e:
        raise DDError(f"依赖成环：{e.args[0]}", next_="检查 depends_on，依赖必须无环") from e


def cmd_q_add(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    if ledger["phase"] == "intake":
        # 指引必须可直接执行：kb-scan 不改阶段，只有 phase 命令能解锁 intake
        raise DDError("phase=intake，先完成输入收集（kb-scan 与事实调研）再提问",
                      next_="先 dd.py phase analyzing 进入分析阶段，再 dd.py kb-scan 做事实调研")
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态", next_="流程已完成；如需修订请先 dd.py reopen --reason \"<原因>\"，或 init 新特性")
    auto = False
    if ledger["phase"] == "analyzing":
        ledger["phase"] = "grilling"
        auto = True
        add_history(ledger, "phase", "analyzing→grilling（q-add 自动推进）")

    ids = []
    if args.batch:
        # 组合守卫：混传即报错，不再静默丢弃单问题参数
        if any([args.dimension, args.title, args.body, args.recommendation,
                args.depends_on, args.facts, args.stage]):
            raise DDError("--batch 与单问题参数（--dimension/--title/--body/"
                          "--recommendation/--depends-on/--facts/--stage）互斥",
                          next_="批量走 questions.json；单条提问去掉 --batch")
        try:
            batch = json.loads(Path(args.batch).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
            raise DDError(f"--batch 文件读取失败（须 UTF-8）：{e}", next_="检查 questions.json 路径与格式（对象数组，按依赖顺序排列）") from e
        if not isinstance(batch, list) or not batch:
            raise DDError("--batch 须为非空 JSON 数组", next_="检查 questions.json 格式")
        for spec in batch:
            ids.append(_add_one_question(ledger, spec))
    else:
        spec = {"dimension": args.dimension, "title": args.title, "body": args.body,
                "recommendation": args.recommendation, "depends_on": args.depends_on,
                "facts": args.facts, "stage": args.stage}
        ids.append(_add_one_question(ledger, spec))
    _assert_acyclic(ledger)  # 整批一次（含手编台账等异常输入的兜底）
    add_history(ledger, "q-add", "、".join(ids) + (f"（共 {len(ids)} 条）" if len(ids) > 1 else ""))
    save_ledger(repo, ledger)
    print(f"== q-add ==  新增：{'、'.join(ids)}" + ("（analyzing→grilling 自动推进）" if auto else ""))
    return EXIT_OK, "继续 q-add 直到问题识别完毕，然后 dd.py frontier 取本轮问题"


def _apply_one_answer(repo: Path, ledger: dict, spec: dict) -> tuple[str, str | None]:
    """将单条答复/延期/裁剪应用到内存中的 ledger，返回 (输出摘要, 新分配 ADR 路径或 None)。"""
    if not isinstance(spec, dict):
        raise DDError("回答项须为 JSON 对象", next_="检查 answers.json 数组元素格式")
    qid = spec.get("id")
    if not isinstance(qid, str) or not qid.strip():
        raise DDError("缺少问题 id", next_="每项须提供有效 id（如 Q001）")
    qid = qid.strip()

    answer = spec.get("answer")
    defer = bool(spec.get("defer"))
    drop = bool(spec.get("drop"))
    reason = spec.get("reason")
    adr = bool(spec.get("adr"))
    adr_slug = spec.get("adr_slug")
    no_adr = bool(spec.get("no_adr"))

    chosen = sum(1 for x in (bool(answer), defer, drop) if x)
    if chosen == 0:
        raise DDError(f"{qid} 须提供 --answer <决策>、--defer --reason <原因> 或 --drop --reason <原因>")
    if chosen > 1:
        raise DDError(f"{qid}：--answer / --defer / --drop 三者互斥")
    if (defer or drop) and (not isinstance(reason, str) or not reason.strip()):
        flag = "--defer" if defer else "--drop"
        raise DDError(f"{qid}：{flag} 须同时给 --reason")
    if adr and not answer:
        raise DDError(f"{qid}：--adr 只能搭配 --answer（先有决策才有 ADR）")
    if no_adr and not answer:
        raise DDError(f"{qid}：--no-adr 只能搭配 --answer（--defer/--drop 会自动清除 ADR 分配）")
    if adr and no_adr:
        raise DDError(f"{qid}：--adr 与 --no-adr 互斥")
    if reason and not (defer or drop):
        raise DDError(f"{qid}：--reason 仅搭配 --defer 或 --drop（作答的依据写在决策文本里）")
    if adr_slug and not adr:
        raise DDError(f"{qid}：--adr-slug 仅搭配 --adr")

    q = q_by_id(ledger).get(qid)
    if q is None:
        raise DDError(f"问题不存在：{qid}", next_="dd.py status 查看台账中的问题 id")

    if defer or drop:
        target_status = "deferred" if defer else "dropped"
        verb = "延期" if defer else "裁剪"
        repeat = q["status"] == target_status
        adr_cleared = bool((q.get("adr") or {}).get("needed"))
        q["status"] = target_status
        q["answer"] = None
        q["answered_at"] = None
        if adr_cleared:
            q["adr"] = None  # 决策撤回/裁剪：ADR 分配随之清除
        reason_s = reason.strip()
        add_history(ledger, "q-answer",
                    f"{qid} {verb}{'（重新' + verb + '）' if repeat else ''}：{reason_s}"
                    + ("；清除过期 ADR 分配" if adr_cleared else ""))
        summary = (f"{qid} → {target_status}（{reason_s}）"
                   + ("；已清除 ADR 分配" if adr_cleared else ""))
        return summary, None

    if not isinstance(answer, str) or not answer.strip():
        raise DDError(f"{qid}：--answer 须为非空字符串")
    re_answer = q["status"] == "answered"
    adr_note = ""
    assigned_adr: str | None = None
    if no_adr:
        if q.get("adr"):
            q["adr"] = None  # 决策不再需要 ADR：清除分配，防过期路径造成永久 adr-file FAIL
            adr_note = "  已清除 ADR 分配"
    elif adr:
        if not isinstance(adr_slug, str) or not re.fullmatch(r"[a-z0-9\-]+", adr_slug):
            raise DDError(f"{qid}：--adr-slug 须为小写 ascii（[a-z0-9-]）",
                          next_="例如 async-export-job")
        n = next_adr_number(repo, ledger)
        adr_path = f"{ledger['adrs_dir']}/{n:04d}-{adr_slug}.md"
        q["adr"] = {"needed": True, "path": adr_path}
        adr_note = f"  ADR 分配：{adr_path}"
        assigned_adr = adr_path
    q["status"] = "answered"
    q["answer"] = answer
    q["answered_at"] = now_iso()
    add_history(ledger, "q-answer",
                f"{qid} {'重答' if re_answer else '决策'}：{answer}"
                + (f"  adr={q['adr']['path']}" if q.get("adr") else ""))
    summary = f"{qid} → answered（{'重答，' if re_answer else ''}{answer}）{adr_note}"
    return summary, assigned_adr


def cmd_q_answer(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    if ledger["phase"] in ("intake", "analyzing"):
        raise DDError(f"phase={ledger['phase']}，问题作答发生在 grilling 及之后",
                      next_="先 q-add 识别问题进入 grilling")
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态",
                      next_="如需修订请先 dd.py reopen --reason \"<原因>\"")

    if args.batch:
        if any([args.id, args.answer, args.defer, args.drop, args.reason,
                args.adr, args.adr_slug, args.no_adr]):
            raise DDError("--batch 与单问题参数（id/--answer/--defer/--drop/--reason/--adr/--adr-slug/--no-adr）互斥",
                          next_="批量走 answers.json；单条作答去掉 --batch")
        try:
            batch = json.loads(Path(args.batch).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
            raise DDError(f"--batch 文件读取失败（须 UTF-8）：{e}",
                          next_="检查 answers.json 路径与格式（非空 JSON 对象数组）") from e
        if not isinstance(batch, list) or not batch:
            raise DDError("--batch 须为非空 JSON 数组", next_="检查 answers.json 格式")
        summaries: list[str] = []
        assigned_adrs: list[str] = []
        for spec in batch:
            s, ap = _apply_one_answer(repo, ledger, spec)
            summaries.append(s)
            if ap:
                assigned_adrs.append(ap)
        save_ledger(repo, ledger)
        print(f"== q-answer（批量 {len(summaries)} 条）==")
        for s in summaries:
            print(f"  {s}")
        if assigned_adrs:
            return EXIT_OK, (f"立即按 references/doc-templates.md 的 ADR 模板写 {'、'.join(assigned_adrs)}（一段即可），"
                             "再继续 dd.py frontier")
        return EXIT_OK, "继续处理 frontier：dd.py frontier"

    if not args.id:
        raise DDError("须提供问题 id 或 --batch <answers.json>",
                      next_="dd.py q-answer Q001 --answer \"<决策>\" 或 dd.py q-answer --batch answers.json")
    spec = {
        "id": args.id, "answer": args.answer, "defer": args.defer, "drop": args.drop,
        "reason": args.reason, "adr": args.adr, "adr_slug": args.adr_slug, "no_adr": args.no_adr,
    }
    summary, assigned_adr = _apply_one_answer(repo, ledger, spec)
    save_ledger(repo, ledger)
    print(f"== q-answer ==  {summary}")
    if args.defer:
        return EXIT_OK, "继续 dd.py frontier；延期问题会阻塞其下游，分析文档需 [延期:Qxxx] 标注"
    if args.drop:
        return EXIT_OK, "已裁剪问题（不再阻塞下游与门禁）；继续 dd.py frontier"
    if assigned_adr:
        return EXIT_OK, (f"立即按 references/doc-templates.md 的 ADR 模板写 {assigned_adr}（一段即可），"
                         "再继续 dd.py frontier")
    return EXIT_OK, "继续处理 frontier：dd.py frontier"


def cmd_frontier(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    stats = question_stats(ledger)
    frontier, blocked = compute_frontier(ledger["questions"])
    _print_overview(ledger, stats)
    if frontier:
        print(f"本轮 frontier（{len(frontier)}）：")
        for q in frontier:
            print(f"  {q['id']} [{q['dimension']}] {q['title']}")
            if q.get("facts"):  # q-add --facts 记录的自查事实，提问时要用
                print(f"      事实：{q['facts']}")
        if len(frontier) > FRONTIER_SOFT_LIMIT:
            print(f"提示：当前可问 {len(frontier)} 题，建议每轮控制在 3~{FRONTIER_SOFT_LIMIT} 题按维度分批提问，避免一次抛题过多")
    if blocked:
        print(f"被阻塞（{len(blocked)}）：" + "、".join(
            f"{q['id']}（等 {'、'.join(d['id'] + ('延期中' if d['status'] == 'deferred' else '') for d in deps)}）"
            for q, deps in blocked))
    if frontier:
        return EXIT_FLOW, (f"把上述 {len(frontier)} 题按 grilling 格式提问（超 {FRONTIER_SOFT_LIMIT} 题建议分批每轮 3~{FRONTIER_SOFT_LIMIT} 题；"
                           f"❓ {frontier[0]['id']} - **标题**: 题干 + ➡️ 推荐答案，题间 --- 分隔），用户答复后 dd.py q-answer（多题可用 --batch）")
    if blocked:
        return EXIT_FLOW, ("无新问题可问但有被阻塞问题：请用户处理被延期依赖（q-answer 答掉或维持延期），"
                           "或裁剪掉下游问题（dd.py q-answer <QID> --drop --reason \"<原因>\"）")
    # compute_frontier 把每个 open 问题划入 frontier 或 blocked，此处必然清零
    # 阶段感知的收尾指引：给出的 phase 指令必须本身合法（PHASE_EDGES 可达）
    cur = ledger["phase"]
    if cur == "design-grilling":
        has_design = any(q.get("stage") == "design" for q in ledger["questions"])
        tail = "" if has_design else "（台账里没有设计阶段问题，进入时须带 --reason \"<已逐维度核查且用户确认的摘要>\"）"
        return EXIT_OK, ("frontier 已清零：向用户复述完整设计理解求 shared-understanding 确认，"
                         f"确认后 dd.py phase design-doc{tail}")
    target_doc_phase = "design-doc" if is_single_mode(ledger) else "analysis-doc"
    if cur == "grilling":
        return EXIT_OK, (f"frontier 已清零：向用户复述完整理解求 shared-understanding 确认，"
                         f"确认后 dd.py phase {target_doc_phase}")
    if cur == "analyzing":
        return EXIT_OK, (f"frontier 已清零：向用户复述完整理解求确认，随后依次 "
                         f"dd.py phase grilling、dd.py phase {target_doc_phase}"
                         f"（analyzing 不能直达 {target_doc_phase}，需经 grilling）")
    return EXIT_OK, (f"frontier 已清零；当前阶段 {cur} 无需再取轮，"
                     "按 dd.py status 的 next_step 推进")


def cmd_phase(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    cur, tgt = ledger["phase"], args.name
    single = is_single_mode(ledger)
    if tgt not in PHASES:
        raise DDError(f"未知阶段：{tgt!r}（合法：{'|'.join(PHASES)}）")
    if single and tgt == "analysis-doc":
        raise DDError("单文档模式（mode=single）无 analysis-doc 阶段",
                      next_="直接 dd.py phase design-doc 进入详细设计编写")
    if single and tgt == "design-grilling":
        raise DDError("单文档模式（mode=single）无独立的设计拷问阶段",
                      next_="设计问题在 grilling 阶段一并问完，随后 dd.py phase design-doc")
    if tgt == cur:
        print(f"== phase ==  已在 {cur}（no-op）")
        return EXIT_OK, _phase_guide(ledger)
    allowed = set(PHASE_EDGES[cur])
    if single and cur == "grilling":
        allowed.add("design-doc")
    if tgt not in allowed:
        if cur == "done":
            raise DDError(f"非法阶段转移：{cur} → {tgt}（done 为终态）",
                          next_="如需修订已定稿文档，请执行 dd.py reopen --reason \"<原因>\"")
        raise DDError(f"非法阶段转移：{cur} → {tgt}",
                      next_="合法边：intake→analyzing→grilling→analysis-doc→design-grilling→design-doc"
                            "（单文档模式 grilling→design-doc）；回流边 →grilling/→analyzing；done 只经 finish")
    if (tgt in ("design-grilling", "design-doc") and not single
            and ledger["docs"]["analysis"]["status"] != "confirmed"):
        raise DDError(f"分析文档尚未 confirmed，不能进入 {tgt}",
                      next_="先 dd.py check --doc analysis 到 PASS，用户确认后 dd.py confirm --doc analysis")
    reason = (args.reason or "").strip()
    if reason and not (not single and cur == "design-grilling" and tgt == "design-doc"):
        raise DDError("--reason 仅用于 full 模式从 design-grilling 进入 design-doc（无新增设计问题时记录跳过理由）",
                      next_="去掉 --reason 后重试")
    if tgt == "design-doc" and not single:
        stats = question_stats(ledger)
        if stats["open"] > 0 or stats["deferred"] > 0:
            raise DDError(
                f"进入 design-doc 前须清零 open 与 deferred 问题（当前 open={stats['open']} deferred={stats['deferred']}）",
                next_="先 dd.py frontier / q-answer 答掉或 --drop 裁剪后再进入 design-doc")
        if any(q.get("stage") == "design" for q in ledger["questions"]):
            if reason:  # 设计拷问已做过：不留「跳过」审计，免得台账看起来像被绕过
                raise DDError("台账已有设计阶段问题（stage=design），设计拷问已做过，无需 --reason",
                              next_="去掉 --reason 后重试 dd.py phase design-doc")
        else:
            # 防空过：设计拷问要么真问过，要么显式留痕说明为什么不用问
            if not reason:
                raise DDError("设计拷问没有识别出任何设计阶段问题（stage=design），不能直接进入 design-doc",
                              next_="对照 references/question-dimensions.md 的「设计拷问」维度 dd.py q-add 设计问题；"
                                    "确无新增设计问题时 dd.py phase design-doc --reason \"<已逐维度核查且用户确认无新增设计问题的摘要>\"")
            add_history(ledger, "design-grilling-skip", f"reason={reason}")
    ledger["phase"] = tgt
    add_history(ledger, "phase", f"{cur}→{tgt}")
    save_ledger(repo, ledger)
    print(f"== phase ==  {cur} → {tgt}")
    return EXIT_OK, _phase_guide(ledger)


def cmd_manifest(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    single = is_single_mode(ledger)
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态，manifest 不可再改",
                      next_="如需修订请先 dd.py reopen --reason \"<原因>\"")
    if not args.enable and not args.disable:
        raise DDError("须提供 --enable <ids> 和/或 --disable <ids>", next_="例如 --enable cache,release")
    confirmed_docs = {dk for dk in ("analysis", "design") if ledger["docs"][dk]["status"] == "confirmed"}
    changed = []
    for flag, ids_str, want in (("enable", args.enable, True), ("disable", args.disable, False)):
        if not ids_str:
            continue
        for sid in [s.strip() for s in ids_str.split(",") if s.strip()]:
            if sid not in ALL_SECTION_IDS:
                raise DDError(f"未知章节 id：{sid!r}（合法集合见 dd.py MANIFEST_DEFAULTS / SKILL.md 命令速查）")
            for s in ledger["manifest"]["sections"]:
                if s["id"] == sid:
                    if single and s["doc"] == "analysis":
                        raise DDError(f"单文档模式无分析文档，不可调整章节 {sid}",
                                      next_="仅调整 design 文档的章节 id")
                    if s["doc"] in confirmed_docs:
                        # 已确认文档的章节清单锁定：启用/停用都会使确认时的门禁
                        # 与文档现状脱节（停用削弱依据，启用引入未写章节）
                        raise DDError(
                            f"章节 {sid} 属于已 confirmed 的 {s['doc']} 文档，清单已锁定",
                            next_=f"如确需调整：先 dd.py reopen --doc {s['doc']} --reason \"<原因>\" 解除锁定后再改清单并重走确认")
                    if s["enabled"] != want:
                        s["enabled"] = want
                        changed.append(f"{sid}→{'on' if want else 'off'}")
                    break
    if not args.reason:
        raise DDError("--reason 必填（记录裁剪理由，供审计）")
    if changed:
        ledger["manifest"]["reason"] = args.reason
        add_history(ledger, "manifest", f"{','.join(changed)}  reason={args.reason}")
        save_ledger(repo, ledger)
        print(f"== manifest ==  {', '.join(changed)}  reason: {args.reason}")
    else:
        print("== manifest ==  无变化（目标状态已是现状）")
    on = [s["id"] for s in ledger["manifest"]["sections"] if s["enabled"]]
    off = [s["id"] for s in ledger["manifest"]["sections"] if not s["enabled"]]
    print(f"启用：{'、'.join(on) or '（无）'}")
    print(f"停用：{'、'.join(off) or '（无）'}")
    return EXIT_OK, "章节清单已更新；check 门禁将只校验启用章节"


def cmd_status(args, repo: Path) -> tuple[int, str]:
    feat = _arg_feature(args)
    ledger = load_ledger(repo, feat)
    stats = question_stats(ledger)
    frontier, blocked = compute_frontier(ledger["questions"])
    _print_overview(ledger, stats)
    doc_keys = ("design",) if is_single_mode(ledger) else ("analysis", "design")
    for dk in doc_keys:
        d = ledger["docs"][dk]
        extra = f"  confirmed_at={d['confirmed_at']}" if d["status"] == "confirmed" else ""
        print(f"  [{dk}] {d['status']:<9} {d['path']}{extra}")
    by_dim: dict[str, int] = {}
    for q in ledger["questions"]:
        if q["status"] == "open":
            by_dim[q["dimension"]] = by_dim.get(q["dimension"], 0) + 1
    if by_dim:
        print("open 按维度：" + "、".join(f"{k}×{v}" for k, v in sorted(by_dim.items())))
    if frontier:
        print(f"frontier（{len(frontier)}）：" + "、".join(q["id"] for q in frontier))
    if blocked:
        print(f"被阻塞（{len(blocked)}）：" + "、".join(q["id"] for q, _ in blocked))
    open_facts = [q for q in ledger["questions"] if q["status"] == "open" and q.get("facts")]
    if open_facts:
        print("open 问题的自查事实（--facts）：")
        for q in open_facts:
            print(f"  · {q['id']} {q['facts']}")
    kb = ledger["kb"]
    print(f"知识库：primary={kb.get('primary') or '（无，降级读码）'}"
          + (f"  openwiki_mcp={kb.get('openwiki_mcp')}" if kb.get("openwiki_mcp") else ""))
    std_docs = kb.get("standards_docs") or []
    if std_docs:
        print("规范文档：" + "、".join(e["path"] for e in std_docs)
              + "（命名/码值以它们为准）")
    ctx_docs = kb.get("context_docs") or []
    if ctx_docs:
        print("领域术语表：" + "、".join(e["path"] for e in ctx_docs)
              + "（拷问期对照挑刺，只读不改）")
    for h in ledger["history"][-5:]:
        print(f"  · {h['at']} {h['event']} {h['detail']}")
    cur_feat = ledger["project"]["feature"]
    others = [(f, p) for f, p in list_feature_ledgers(repo) if f != cur_feat]
    if others:
        tags = []
        for f, p in others:
            try:
                ph = json.loads(p.read_text(encoding="utf-8")).get("phase", "?")
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                ph = "损坏"
            tags.append(f"{f}({ph})")
        print(f"其他特性（{len(others)}）：{'、'.join(tags)}（传 --feature <slug> 切换查看/操作）")
    print(f"台账：{ledger_path(repo, feat or cur_feat)}")
    return EXIT_OK, _phase_guide(ledger)


def cmd_check(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    single = is_single_mode(ledger)
    which = args.doc
    if single and which == "analysis":
        raise DDError("单文档模式（mode=single）无需求分析文档",
                      next_="执行 dd.py check --doc design")
    if which is None:
        if single:
            which = "design"
        else:
            which = "all" if ledger["phase"] in ("design-doc", "done") else "analysis"
        print(f"（未指定 --doc，按 phase={ledger['phase']} 推断为 {which}）")
    items, has_fail = run_checks(repo, ledger, which)
    print(f"== check（{which}） ==")
    if not items:
        print("（无检查项）")
    render_items(items)
    n_fail = sum(1 for i in items if i.level == "FAIL")
    n_warn = sum(1 for i in items if i.level == "WARN")
    n_pass = sum(1 for i in items if i.level == "PASS")
    print(f"合计：PASS {n_pass} / WARN {n_warn} / FAIL {n_fail}")
    if has_fail:
        return EXIT_FLOW, f"按上述 FAIL 项修复文档/台账后重跑 dd.py check --doc {which}"
    if which == "analysis":
        return EXIT_OK, ("门禁全过：请用户审阅需求分析文档并明确确认，"
                         "确认后 dd.py confirm --doc analysis --because \"<用户确认原话摘要>\"")
    return EXIT_OK, ("门禁全过：请用户审阅设计文档并明确确认，"
                     "确认后 dd.py confirm --doc design --because \"<用户确认原话摘要>\"，随后 dd.py finish")


def _sync_doc_status_line(doc_file: Path, target_value: str, require_line: bool) -> None:
    """原子同步文档围栏外状态行（Confirmed / Draft）；失败抛 DDError。"""
    try:
        raw = doc_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise DDError(f"状态行同步失败，操作中止（台账未变更）：{e}",
                      next_="修复文档读取问题后重试") from e
    lines = raw.splitlines()
    idx = _find_status_line(lines, _fence_states(lines))
    if idx is None:
        if require_line:
            raise DDError("门禁已过但文档中找不到围栏外状态行（门禁与同步不一致，这是 bug 请回报）")
        return
    want = f"状态: {target_value}"
    if lines[idx] != want:
        lines[idx] = want
        try:
            _atomic_write_text(doc_file, "\n".join(lines) + ("\n" if raw.endswith("\n") else ""))
        except OSError as e:
            raise DDError(f"状态行同步失败，操作中止（台账未变更）：{e}",
                          next_="修复文档写入权限/磁盘问题后重试") from e


def cmd_confirm(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    single = is_single_mode(ledger)
    if not args.because or not args.because.strip():
        raise DDError("--because 必填（记录用户确认原话摘要，审计留痕）")
    doc = args.doc
    if doc not in ("analysis", "design"):
        raise DDError("--doc 只能是 analysis 或 design")
    if single and doc == "analysis":
        raise DDError("单文档模式（mode=single）无需求分析文档",
                      next_="确认设计文档请执行 dd.py confirm --doc design --because \"<原话摘要>\"")
    if ledger["phase"] == "intake":
        raise DDError("phase=intake：访谈流程尚未开始（分析与提问轮次不可跳过）",
                      next_="dd.py phase analyzing 进入分析阶段，kb-scan + q-add 识别问题")
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态",
                      next_="流程已完成；如需修订请先 dd.py reopen --reason \"<原因>\"")
    items, has_fail = run_checks(repo, ledger, doc, confirm_doc=doc)
    if has_fail:
        print(f"== confirm（{doc}）==  门禁未过，文档保持 draft ==")
        render_items(items)
        return EXIT_FLOW, "先修复上述 FAIL 项（dd.py check --doc {d}），用户确认后再 confirm".format(d=doc)
    d = ledger["docs"][doc]
    re_confirm = d["status"] == "confirmed"

    # 先同步文档状态行（围栏外逐行替换，保结构；原子写），成功后才改台账。
    # 崩溃窗口（文档已改/台账未存）由重跑 confirm 自愈：confirm 门禁对被确认
    # 文档只要求状态行存在，漂移在同步时被覆盖。同步失败 → 确认中止，台账不动。
    _sync_doc_status_line(repo / d["path"], "Confirmed", require_line=True)

    d["status"] = "confirmed"
    d["confirmed_at"] = now_iso()
    d["because"] = args.because.strip()
    # 阶段自动补齐（只前进不倒退）：确认 analysis → 至少 analysis-doc；确认 design → design-doc
    auto = ""
    if doc == "analysis" and ledger["phase"] in ("analyzing", "grilling"):
        ledger["phase"] = "analysis-doc"
        auto = "→analysis-doc（confirm 自动推进）"
    elif doc == "design" and ledger["phase"] in ("analyzing", "grilling", "analysis-doc"):
        ledger["phase"] = "design-doc"
        auto = "→design-doc（confirm 自动推进）"
    if auto:
        add_history(ledger, "phase", auto)
    add_history(ledger, "confirm", f"{doc}{'重确认' if re_confirm else ''} because={args.because.strip()}")
    save_ledger(repo, ledger)
    print(f"== confirm ==  {doc} → confirmed（because: {args.because.strip()}；状态行已同步为 Confirmed）")
    if doc == "analysis":
        return EXIT_OK, "dd.py phase design-grilling 进入详细设计前拷问"
    return EXIT_OK, "dd.py finish 收尾并输出交付摘要"


def cmd_reopen(args, repo: Path) -> tuple[int, str]:
    """显式审计重开：解除已确认文档或 done 终态的锁定，并将状态行回写为 Draft。"""
    ledger = load_ledger(repo, _arg_feature(args))
    single = is_single_mode(ledger)
    reason = (args.reason or "").strip()
    if not reason:
        raise DDError("--reason 必填（记录重开修订的理由，供审计）")
    if ledger["phase"] == "intake":
        raise DDError("phase=intake 尚未开始，无需 reopen",
                      next_="dd.py phase analyzing 进入分析阶段")

    target_doc = args.doc
    if single and target_doc == "analysis":
        raise DDError("单文档模式（mode=single）无需求分析文档",
                      next_="重开设计文档请执行 dd.py reopen --doc design --reason \"<原因>\"")
    if target_doc is None:
        if single:
            target_doc = "design"
        elif ledger["docs"]["design"]["status"] == "confirmed" or ledger["phase"] == "done":
            target_doc = "design"
        elif ledger["docs"]["analysis"]["status"] == "confirmed":
            target_doc = "analysis"
        else:
            raise DDError("当前无已确认文档且未进入终态，无需 reopen",
                          next_="直接修改文档或 dd.py status 查看当前阶段")

    if ledger["docs"][target_doc]["status"] != "confirmed" and ledger["phase"] != "done":
        raise DDError(f"{target_doc} 当前已是 draft 且未进入终态，可直接修订",
                      next_="直接修改文档、调整 manifest 或 dd.py phase grilling 补问")

    # 保持不变量：重开 analysis 时，若 design 已 confirmed 则一并降回 draft
    to_draft = [target_doc]
    if target_doc == "analysis" and ledger["docs"]["design"]["status"] == "confirmed":
        to_draft.append("design")

    # 先同步文档状态行回 Draft，失败则中止且台账不动
    for dk in to_draft:
        p = repo / ledger["docs"][dk]["path"]
        if p.is_file():
            _sync_doc_status_line(p, "Draft", require_line=False)

    old_phase = ledger["phase"]
    for dk in to_draft:
        d = ledger["docs"][dk]
        d["status"] = "draft"
        d["confirmed_at"] = None
        d["because"] = None

    if target_doc == "analysis":
        if ledger["phase"] in ("design-grilling", "design-doc", "done"):
            ledger["phase"] = "grilling"
    else:
        if ledger["phase"] == "done":
            ledger["phase"] = "design-doc"

    add_history(ledger, "reopen",
                f"docs={','.join(to_draft)} phase={old_phase}→{ledger['phase']} reason={reason}")
    save_ledger(repo, ledger)
    print(f"== reopen ==  {'、'.join(to_draft)} → draft  phase: {old_phase} → {ledger['phase']}（reason: {reason}）")
    return EXIT_OK, ("已解除锁定（状态行已回写为 Draft）：可调整 manifest / 补问 / 修订文档后重走 check+confirm")


def cmd_finish(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    single = is_single_mode(ledger)
    req_docs = ("design",) if single else ("analysis", "design")
    missing = [dk for dk in req_docs if ledger["docs"][dk]["status"] != "confirmed"]
    if missing:
        print("== finish ==  未完成确认：" + "、".join(missing))
        return EXIT_FLOW, ("先完成 " + "、".join(missing) + " 的 check+confirm（用户明确确认后）")
    # 终态前重跑全量门禁：confirm 之后仍可能 q-add / --defer（design-doc 阶段
    # 合法），不能把 open/deferred 问题或劣化文档封进 phase=done（此后无解）
    items, has_fail = run_checks(repo, ledger, "design" if single else "all")
    if has_fail:
        print("== finish ==  门禁未过，未进入终态：")
        render_items(items)
        back_phase = "grilling" if single else "design-grilling"
        return EXIT_FLOW, ("修复上述 FAIL 后重试 dd.py finish；新增/延期问题经 "
                           f"dd.py phase {back_phase} 回流处理，答完增量更新文档")
    if ledger["phase"] != "done":
        ledger["phase"] = "done"
        add_history(ledger, "phase", "→done（finish）")
        save_ledger(repo, ledger)
    stats = question_stats(ledger)
    print("== finish ==  交付摘要")
    for dk in req_docs:
        d = ledger["docs"][dk]
        print(f"  [{dk}] Confirmed  {d['path']}")
    adrs = [q["adr"]["path"] for q in ledger["questions"] if (q.get("adr") or {}).get("path")]
    for a in adrs:
        mark = "存在" if (repo / a).is_file() else "缺失！"
        print(f"  [adr] {mark}  {a}")
    drop_s = f" / dropped {stats['dropped']}" if stats["dropped"] else ""
    print(f"  问题 {stats['total']}：answered {stats['answered']} / deferred {stats['deferred']}{drop_s}")
    print(f"  台账：{ledger_path(repo, ledger['project']['feature'])}（在 .agent/ 下，不随仓库提交）")
    return EXIT_OK, "向用户逐文件汇报以上产出路径与状态，流程结束"


# ==================== CLI ====================


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help="目标库根目录（默认 CWD）")
    common.add_argument("--log", default=argparse.SUPPRESS, help="日志文件（默认 <repo>/.agent/design-doc-writer/dd.log）")
    common.add_argument("--feature", default=argparse.SUPPRESS, help="特性 slug（多特性隔离，默认当前活跃特性）")

    p = argparse.ArgumentParser(prog="dd.py", description="design-doc-writer 台账/门禁 CLI（退出码：0 完成/1 流转信号/2 异常）")
    p.add_argument("--repo", default=".", help="目标库根目录（默认 CWD；子命令前后均可传）")
    p.add_argument("--log", default=None, help="日志文件（默认 <repo>/.agent/design-doc-writer/dd.log）")
    p.add_argument("--feature", default=None, help="特性 slug（多特性隔离，默认当前活跃特性；子命令前后均可传）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", parents=[common], help="建台账（同特性已存在则恢复模式，异特性独立隔离）")
    s.add_argument("--shape", choices=list(SHAPE_PRESETS), default="api",
                   help="项目形态，预置章节清单（默认 api）")
    s.add_argument("--mode", choices=list(MODES), default="full",
                   help="文档模式：full=需求分析+详细设计（默认），single=轻量单文档（仅详细设计）")
    s.add_argument("--analysis-doc", default=None, help="分析文档路径（默认 <docs>/design/<feature>/requirements-analysis.md）")
    s.add_argument("--design-doc", default=None, help="设计文档路径（默认 <docs>/design/<feature>/design.md）")
    s.add_argument("--adrs-dir", default=None, help="ADR 目录（默认 <docs>/adr）")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("kb-scan", parents=[common], help="探测目标库知识库、规范文档与领域术语表")
    s.add_argument("--openwiki", action="store_true", help="环境有 openwiki MCP 时自报")
    s.add_argument("--standards", action="append", default=None, metavar="PATH",
                   help="登记规范文档路径（可多次；相对路径按目标库根解析，重扫保留手动项）")
    s.add_argument("--context", action="append", default=None, metavar="PATH",
                   help="登记领域术语表路径（如 CONTEXT.md；可多次，相对路径按目标库根解析，重扫保留手动项）")
    s.set_defaults(func=cmd_kb_scan)

    s = sub.add_parser("q-add", parents=[common], help="追加问题（LLM 判断，脚本记账）")
    s.add_argument("--dimension", default=None, help="维度枚举（见 SKILL.md）")
    s.add_argument("--title", default=None)
    s.add_argument("--body", default=None)
    s.add_argument("--recommendation", default=None, help="推荐答案（每题必附）")
    s.add_argument("--depends-on", default=None, help="依赖的问题 id，逗号分隔")
    s.add_argument("--facts", default=None, help="自查所得事实（非问用户）")
    s.add_argument("--stage", choices=list(STAGES), default=None,
                   help="问题所属拷问阶段（requirements|design；默认按当前 phase 自动推断）")
    s.add_argument("--batch", default=None, help="批量 JSON 文件（对象数组，按依赖顺序）")
    s.set_defaults(func=cmd_q_add)

    s = sub.add_parser("q-answer", parents=[common], help="记录用户决策、延期或裁剪（支持 --batch 批量）")
    s.add_argument("id", nargs="?", default=None, help="问题 id（Qxxx；使用 --batch 时不传）")
    s.add_argument("--answer", default=None, help="用户决策文本")
    s.add_argument("--defer", action="store_true", help="延期该问题（清除已有 ADR 分配）")
    s.add_argument("--drop", action="store_true", help="裁剪该问题（移出范围，不再阻塞下游与门禁，清除已有 ADR 分配）")
    s.add_argument("--reason", default=None, help="延期/裁剪原因（--defer / --drop 必填）")
    s.add_argument("--adr", action="store_true", help="该决策过 ADR 三重门，分配 ADR 文件路径")
    s.add_argument("--adr-slug", default=None, help="ADR 文件名 slug（小写 ascii）")
    s.add_argument("--no-adr", action="store_true",
                   help="清除该问题已有的 ADR 分配（决策不再需要 ADR；与 --adr 互斥）")
    s.add_argument("--batch", default=None, help="批量回答 JSON 文件（对象数组，原子提交）")
    s.set_defaults(func=cmd_q_answer)

    s = sub.add_parser("frontier", parents=[common], help="计算本轮可问问题（exit 1=还有待办）")
    s.set_defaults(func=cmd_frontier)

    s = sub.add_parser("phase", parents=[common], help="阶段转移（合法边校验）")
    s.add_argument("name", help="目标阶段")
    s.add_argument("--reason", default=None,
                   help="跳过设计拷问理由（仅 full 模式 design-grilling→design-doc 且零新增设计问题时使用）")
    s.set_defaults(func=cmd_phase)

    s = sub.add_parser("manifest", parents=[common], help="裁剪设计文档章节清单")
    s.add_argument("--enable", default=None, help="启用章节 id，逗号分隔")
    s.add_argument("--disable", default=None, help="停用章节 id，逗号分隔")
    s.add_argument("--reason", default=None, help="裁剪理由（必填）")
    s.set_defaults(func=cmd_manifest)

    s = sub.add_parser("status", parents=[common], help="台账状态（中断恢复入口）")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("check", parents=[common], help="文档门禁")
    s.add_argument("--doc", choices=("analysis", "design", "all"), default=None,
                   help="检查对象（默认按 phase 推断）")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("confirm", parents=[common], help="Draft→Confirmed（唯一通道，先跑门禁）")
    s.add_argument("--doc", required=True, choices=("analysis", "design"))
    s.add_argument("--because", required=True, help="用户确认原话摘要（审计留痕）")
    s.set_defaults(func=cmd_confirm)

    s = sub.add_parser("reopen", parents=[common], help="审计重开：解除已确认文档或 done 终态锁定并回写 Draft")
    s.add_argument("--doc", choices=("analysis", "design"), default=None,
                   help="目标文档（默认优先重开 design，否则 analysis；重开 analysis 连锁降级已确认的 design）")
    s.add_argument("--reason", required=True, help="重开修订理由（审计留痕）")
    s.set_defaults(func=cmd_reopen)

    s = sub.add_parser("finish", parents=[common], help="终态：确认校验+交付摘要")
    s.set_defaults(func=cmd_finish)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # argparse 错误发生在日志重定向前，保证 usage 可见（stdout 为空、usage 走
    # stderr、exit 2——这是协议记录在案的例外，见 SKILL.md 退出码表）
    parser = build_parser()
    args = parser.parse_args(argv)

    repo = Path(getattr(args, "repo", ".")).resolve()
    log = Path(getattr(args, "log", None) or default_log_path(repo))
    feat = _arg_feature(args)
    # 阶段 0 只读探测：无台账的 status 不创建 .agent/ 目录树（--log 显式指定除外）
    try:
        probe_has_ledger = ledger_path(repo, feat).is_file()
    except DDError:
        probe_has_ledger = False
    probe_only = (args.cmd == "status" and getattr(args, "log", None) is None
                  and not probe_has_ledger)

    code: int
    nxt: str
    try:
        setup_logging(SKILL_NAME, log, create_dirs=not probe_only)
    except OSError as e:
        print(f"错误: 日志初始化失败：{e}")
        next_step("检查 --log 路径与权限后重试")
        return EXIT_ERR
    try:
        LOG.info(f"[cmd] dd.py {' '.join(argv)}  repo={repo}")
        code, nxt = args.func(args, repo)
    except DDError as e:
        print(f"错误: {e.msg}")
        nxt = e.next_ or "按 SKILL.md 工作流修正后重试"
        code = EXIT_ERR
    except OSError as e:
        print(f"错误: IO 失败：{e}")
        nxt = "检查路径/权限/磁盘后重试"
        code = EXIT_ERR
    except Exception as e:  # noqa: BLE001 - 顶层兜底
        LOG.exception("未预期异常")
        print(f"错误: 未预期异常：{e}（详见日志 {log}）")
        nxt = "查看日志定位；这是 bug 请回报"
        code = EXIT_ERR
    next_step(nxt)
    return code


if __name__ == "__main__":
    sys.exit(main())
