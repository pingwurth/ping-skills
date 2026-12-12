"""确定性门禁引擎（check 与 confirm 共用）：review 文档问题闭环 + plan 文档拆解合规。"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .common import body_sha256, parse_fences, parse_header_meta
from .parser import PlanDoc, REQUIRED_SF_FIELDS, VALID_GRADES, parse_plan_doc

GATE_CODES = (
    "fence-unclosed",
    "header-status",
    "review-questions",   # 强制问题齐全且全部有结论
    "plan-missing",       # 拆解计划未写出（strict 下 FAIL）
    "plan-sections",      # 必备章节齐全
    "sf-schema",          # SF 编号顺序、必备字段齐全
    "sf-grade",           # 风险/复杂度 ∈ 高中低
    "sf-acceptance",      # 验收口径非空且非占位
    "sf-deps-dag",        # 依赖指向存在且无环
    "scope-coverage",     # 影响面直接命中模块被覆盖或显式排除（WARN）
    "no-abs-effort",      # 不拍脑袋承诺绝对人天
    "confirmed-drift",    # 确认指纹漂移
)

UNRESOLVED_RE = re.compile(r"待澄清|待定|待确认|后续确定")
ABS_EFFORT_RE = re.compile(r"\d+\s*(?:个?人天|人日|工时|mandays?)", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"(?<![A-Za-z0-9_])(?:TODO|TBD|FIXME)(?![A-Za-z0-9_])")
QID_RE = re.compile(r"Q-[AB]\d{2}")
PLAN_LINK_RE = re.compile(r"impact/[\w.-]+\.md")


@dataclass
class GateItem:
    code: str
    level: str  # FAIL / WARN
    message: str
    line: int | None = None


def _review_rows(text: str) -> list[tuple[str, str, int]]:
    """review 文档问题清单表行 → (编号, 结论列, 行号)。"""
    rows: list[tuple[str, str, int]] = []
    states, _, _ = parse_fences(text.splitlines())
    for idx, (line, in_fence) in enumerate(zip(text.splitlines(), states), 1):
        if in_fence or not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and QID_RE.fullmatch(cells[0] or ""):
            rows.append((cells[0], cells[2] if len(cells) > 2 else "", idx))
    return rows


def run_gates(review_text: str | None, plan_text: str | None, ledger: dict, strict: bool = False) -> tuple[list[GateItem], PlanDoc | None]:
    """对当前台账状态跑全部适用门禁。review_text / plan_text 为 None 表示文档尚未产出。"""
    items: list[GateItem] = []
    slug = ledger["feature"]
    forced_qids = [q["id"] for q in ledger.get("impact", {}).get("questions") or []]

    for text, label in ((review_text, "评审"), (plan_text, "拆解计划")):
        if text is None:
            continue
        _, _, unclosed = parse_fences(text.splitlines())
        if unclosed:
            items.append(GateItem("fence-unclosed", "FAIL", f"{label}文档存在未闭合代码围栏"))
        meta_status = parse_header_meta(text)["status"] or "MISSING"
        if meta_status == "MISSING":
            items.append(GateItem("header-status", "FAIL", f"{label}文档头部缺少 `状态: Draft` 行"))

    if review_text is None:
        if ledger.get("phase") not in ("intake",):
            items.append(GateItem("review-questions", "FAIL", "评审文档尚未生成：先跑 `rq.py impact` 产出评审脚手架并逐题给结论"))
    else:
        rows = _review_rows(review_text)
        present = {qid for qid, _, _ in rows}
        missing = [q for q in forced_qids if q not in present]
        if missing:
            items.append(GateItem("review-questions", "FAIL", f"强制问题缺失或被删：{'、'.join(missing)}（不可删，无对应问题须写「不适用」结论）"))
        unresolved = [(qid, ln) for qid, verdict, ln in rows if not verdict or UNRESOLVED_RE.search(verdict)]
        if unresolved:
            detail = "、".join(f"{qid}(L{ln})" for qid, ln in unresolved[:6])
            items.append(GateItem("review-questions", "FAIL", f"以下问题结论仍为空或待澄清：{detail}"))

    plan: PlanDoc | None = None
    if plan_text is None:
        if strict or ledger.get("phase") in ("split",):
            items.append(GateItem("plan-missing", "FAIL", f"拆解计划尚未写出：`{ledger.get('plan_doc')}`"))
    else:
        plan = parse_plan_doc(plan_text)
        items += _plan_gates(plan, ledger)

    # 确认指纹漂移
    conf = ledger.get("confirmed")
    if conf and plan_text is not None:
        if body_sha256(plan_text) != conf.get("body_sha256"):
            items.append(GateItem("confirmed-drift", "FAIL", "拆解计划在确认后被改动，须 `rq.py reopen --reason \"...\"` 后重新确认"))

    return items, plan


def _plan_gates(plan: PlanDoc, ledger: dict) -> list[GateItem]:
    items: list[GateItem] = []
    if plan.meta["status"] == "INVALID":
        items.append(GateItem("header-status", "FAIL", "拆解计划头部状态行不是 Draft/Confirmed"))
    for sec in ("影响面摘要", "子特性拆解", "不涉及范围"):
        if sec not in plan.sections:
            items.append(GateItem("plan-sections", "FAIL", f"缺少必备章节 `## {sec}`"))
    if not PLAN_LINK_RE.search(plan.text):
        items.append(GateItem("plan-sections", "FAIL", "影响面摘要须引用 `impact/<slug>.md`（拆解须锚定影响面评估）"))

    if not plan.sfs:
        items.append(GateItem("sf-schema", "FAIL", "未找到任何 `### SF-NN: 标题` 子特性块"))
    else:
        for i, sf in enumerate(plan.sfs, 1):
            want = f"SF-{i:02d}"
            if sf.sf_id != want:
                items.append(GateItem("sf-schema", "FAIL", f"子特性编号须从 SF-01 起连续：第 {i} 块是 {sf.sf_id}（L{sf.line}）"))
            for f in REQUIRED_SF_FIELDS:
                if f not in sf.fields:
                    items.append(GateItem("sf-schema", "FAIL", f"{sf.sf_id} 缺少字段 `{f}`（L{sf.line}）"))
            for f in ("风险", "复杂度"):
                v = sf.fields.get(f, "")
                if v and v not in VALID_GRADES:
                    items.append(GateItem("sf-grade", "FAIL", f"{sf.sf_id} 的{f}须为 高/中/低，当前为「{v}」"))
            acc = sf.fields.get("验收口径", "")
            if acc and (PLACEHOLDER_RE.search(acc) or len(acc) < 8):
                items.append(GateItem("sf-acceptance", "FAIL", f"{sf.sf_id} 的验收口径过短或含占位符（须可验证的具体口径）"))

        # 依赖 DAG
        ids = set(plan.sf_ids)
        deps: dict[str, list[str]] = {}
        for sf in plan.sfs:
            d = [d.strip() for d in re.split(r"[，,、\s]+", sf.fields.get("依赖", "")) if d.strip() and d.strip() != "无"]
            bad = [x for x in d if x not in ids]
            if bad:
                items.append(GateItem("sf-deps-dag", "FAIL", f"{sf.sf_id} 依赖了不存在的子特性：{'、'.join(bad)}"))
            deps[sf.sf_id] = [x for x in d if x in ids]
        for cyc in _find_cycles(deps):
            items.append(GateItem("sf-deps-dag", "FAIL", f"子特性依赖存在环：{' -> '.join(cyc)}"))

    m = ABS_EFFORT_RE.search(plan.text)
    if m:
        items.append(GateItem("no-abs-effort", "FAIL", f"拆解计划含绝对人天/工时承诺（「{m.group(0)}」）：只允许风险/复杂度分级，不拍脑袋承诺人天"))

    # 覆盖：影响面直接命中模块须被某 SF 范围覆盖或在不涉及清单
    hit_modules = set(ledger.get("impact", {}).get("feature_hit_modules") or [])
    if hit_modules:
        covered: set[str] = set()
        for sf in plan.sfs:
            for tok in re.split(r"[，,、\s]+", sf.fields.get("范围", "")):
                tok = tok.strip().strip("`")
                if tok:
                    covered.add(tok)
        excluded = {e.strip("`") for e in plan.excluded}
        miss = sorted(m for m in hit_modules if not any(m in c or c in m for c in covered | excluded))
        if miss:
            items.append(GateItem("scope-coverage", "WARN", f"影响面直接命中模块未被任何 SF 覆盖也未排除：{'、'.join(miss)}"))
    return items


def _find_cycles(deps: dict[str, list[str]]) -> list[list[str]]:
    """DFS 找环，返回环路径（每个环报一次）。"""
    seen: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []

    def dfs(n: str) -> None:
        seen[n] = 1
        stack.append(n)
        for m in deps.get(n, []):
            if seen.get(m) == 1:
                i = stack.index(m)
                cycles.append(stack[i:] + [m])
            elif m not in seen:
                dfs(m)
        stack.pop()
        seen[n] = 2

    for n in sorted(deps):
        if n not in seen:
            dfs(n)
    return cycles
