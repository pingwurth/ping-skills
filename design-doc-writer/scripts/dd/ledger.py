"""台账层：常量（单一事实源）、台账路径 / 校验 / 原子读写、frontier 图算法、ADR 编号、
阶段与概要的打印助手。只依赖 stdlib，不认识文档门禁。"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path



SKILL_NAME = "design-doc-writer"
LEDGER_VERSION = 1
DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME
ARTIFACT_DIR = "docs/agentspace/design-doc-writer"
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
STANDARDS_SKIP_SUBDIRS = {"design", "adr", "adrs", "agentspace"}
# 领域术语表探测（只读基线，不修改目标库根目录 CONTEXT.md；不参与 primary 评选）
CONTEXT_FILENAMES = ("CONTEXT.md", "CONTEXT-MAP.md")
CONTEXT_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+\.md)\)")
# 知识卡关联：knowledge-wiki 的卡片索引（kw.py cards --write 生成）是唯一入口——没有就整步跳过；
# 结果记在 kb.cards，intake → analyzing 前脚本把关（实现见 dd/cards.py）
CARDS_DIR = "knowledge/cards"
CARDS_INDEX = CARDS_DIR + "/index.md"
CARD_STATES = ("pending", "confirmed", "none")
# status=none 的缘由：前两种是「索引不可用、无从检索」，索引之后可用了关卡要重新把关（见 dd/cards.py）
CARD_REASONS = ("no-index", "index-unusable", "zero-hit", "rejected")
ADR_FILE_RE = re.compile(r"^(\d{4})-.*\.md$")
EXIT_OK, EXIT_FLOW, EXIT_ERR = 0, 1, 2


class DDError(Exception):
    """执行异常（exit 2）。next_ 可携带修复指引。"""

    def __init__(self, msg: str, next_: str | None = None):
        super().__init__(msg)
        self.msg = msg
        self.next_ = next_


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


_ACTIVE_OUT_DIR: Path | None = None


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > DD_OUTPUT_DIR > <当前工作空间>/docs/agentspace/design-doc-writer。"""
    if output_dir:
        return Path(output_dir).resolve()
    env_dir = os.environ.get("DD_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def artifact_dir(repo: Path) -> Path:
    if _ACTIVE_OUT_DIR is not None:
        return _ACTIVE_OUT_DIR
    return repo / DEFAULT_OUTPUT_REL


def format_artifact_path(path: Path, repo: Path) -> str:
    """若路径位于 repo 内返回 POSIX 相对路径，否则返回绝对路径（供跨仓库工作空间使用）。"""
    resolved = path.resolve()
    try:
        return resolved.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(resolved)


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


def _strs(items) -> bool:
    """列表，且每一项都是非空字符串。"""
    return isinstance(items, list) and all(isinstance(x, str) and x for x in items)


def _card_entry_ok(e: object) -> bool:
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and bool(e["id"])
            and isinstance(e.get("title"), str) and isinstance(e.get("path"), str) and bool(e["path"]))


def _cards_errors(c: object) -> list[str]:
    """kb.cards 的逐字段核对（一条问题一行，带键名）。"""
    if not isinstance(c, dict):
        return ["kb.cards 须是对象"]

    def hit_ok(h) -> bool:
        return (isinstance(h, dict) and _strs([h.get("tag"), h.get("index")])
                and h.get("how") in ("exact", "contains"))

    errs = []
    if c.get("status") not in CARD_STATES:
        errs.append(f"kb.cards.status 非法：{c.get('status')!r}（合法：{'|'.join(CARD_STATES)}）")
    if not _strs(c.get("tags")):
        errs.append("kb.cards.tags 须为字符串列表")
    if c.get("reason") is not None and c.get("reason") not in CARD_REASONS:   # 可缺省：pending / confirmed 不带缘由
        errs.append(f"kb.cards.reason 非法：{c.get('reason')!r}（合法：{'|'.join(CARD_REASONS)}）")
    if not isinstance(c.get("candidates"), list) or any(
            not _card_entry_ok(e) or not isinstance(e.get("score"), int)
            or not isinstance(e.get("hits"), list) or not all(hit_ok(h) for h in e["hits"])
            for e in c["candidates"]):
        errs.append("kb.cards.candidates 非法（须为含 id/title/path/score/hits[{tag,index,how}] 的对象列表）")
    if not isinstance(c.get("confirmed"), list) or any(not _card_entry_ok(e) for e in c["confirmed"]):
        errs.append("kb.cards.confirmed 非法（须为含 id/title/path 的对象列表）")
    if "domain" in c and not (isinstance(c["domain"], str) and c["domain"].strip()):
        errs.append("kb.cards.domain 非法（须为省略或非空字符串：按业务域检索时给的词）")
    return errs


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
            elif dd.get("sha256") is not None and not (
                    isinstance(dd.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", dd["sha256"])):
                errs.append(f"docs.{d}.sha256 非法（须为 null 或 64 位十六进制）")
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
    # cards 可缺省（cards 命令才写/旧台账）；存在则逐字段核——关卡与 status 会下标取 status、遍历两张清单
    cards = kb.get("cards") if isinstance(kb, dict) else None
    if cards is not None:
        errs.extend(_cards_errors(cards))
    # standards_docs / context_docs / ref_docs 可缺省（init 未填/旧台账）；存在则须为 path/source 对象列表
    for kb_key in ("standards_docs", "context_docs", "ref_docs"):
        entries = kb.get(kb_key) if isinstance(kb, dict) else None
        if entries is not None and (
                not isinstance(entries, list)
                or any(not isinstance(e, dict)
                       or not isinstance(e.get("path"), str) or not e.get("path")
                       or e.get("source") not in ("auto", "manual") for e in entries)):
            errs.append(f"kb.{kb_key} 非法（须为含 path/source 的对象列表）")
    if not isinstance(data.get("adrs_dir"), str) or not data.get("adrs_dir"):
        errs.append("adrs_dir 缺失")
    if data.get("reopen_return") not in (None, "design-grilling", "design-doc"):
        errs.append(f"reopen_return 非法：{data.get('reopen_return')!r}")
    hist = data.get("history")
    if not isinstance(hist, list):
        errs.append("history 不是列表")
    else:
        for i, h in enumerate(hist):
            if (not isinstance(h, dict) or not isinstance(h.get("event"), str)
                    or not isinstance(h.get("at"), str) or not isinstance(h.get("detail"), str)):
                errs.append(f"history[{i}] 非法（须含 at/event/detail 字符串）")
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


class Item:
    """一条门禁结果。level: PASS/FAIL/WARN。"""

    def __init__(self, level: str, code: str, msg: str, hint: str = ""):
        self.level, self.code, self.msg, self.hint = level, code, msg, hint
        self.doc: str | None = None  # 属于哪份文档（analysis / design）；None = 台账级对账


def _mermaid_type(block: list[str]) -> str | None:
    for line in block:
        s = line.strip()
        if s and not s.startswith("%%"):  # 跳过 %% 注释与 %%{init:...}%% 指令
            return s.split()[0].lower().split("-")[0]  # stateDiagram-v2 → statediagram
    return None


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
# intake 不在此表：它的下一步随知识卡关联的状态变，唯一出处是 cards.intake_guide（_guide 与 cards._next 在 intake 下不走这里）
PHASE_GUIDE = {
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
