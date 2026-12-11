"""候选台账: 校验、去重、入账、验证排队、票据聚合与终裁。

去重(norm_summary/tokens_of/overlap_toks/find_dup)与聚合(aggregate_verdict、升级补视角)
照搬 code-review-p 的 ledger.py / verify.py, 口径由 tests/fixtures/ 下的两份用例集锁死。

台账 = 曾见一切(含 dup / refuted): 补漏循环要对曾见一切去重才会收敛, 被驳回的候选
不得换个措辞重新入账。

一条台账记录:
    {id, file, line, summary, failure_scenario, evidence, confidence, severity, category,
     via, where, sources: [{round, item}], round, status: fresh|dup|verified, dup_of,
     votes: [{lens, verdict, evidence, severity}], verdict, evidence_final, severity_final,
     kept, drop_reason, unverified, stale}
"""

from __future__ import annotations

import unicodedata
from typing import Optional

from . import config
from .chain import WHERE_ANCHOR, add_file, line_limit, line_ok, norm_rel, where as where_of
from .words import PATH_KEYS, scan_banned

ROUNDS_OF_RESULT = ("checklist", "pitfalls", "final", "gap")


# --------------------------------------------------------------------------- #
# 摘要归一与去重(与 code-review-p / deep-review.js 对齐)
# --------------------------------------------------------------------------- #
def norm_file(f: object, root: object = "") -> str:
    """路径归一(与 code-review-p 的 norm_file 对齐, 由共享用例集锁死)。"""
    path = str(f or "").replace("\\", "/")
    base = str(root or "").replace("\\", "/").rstrip("/")
    if base and path.startswith(base + "/"):
        path = path[len(base) + 1:]
    if path.startswith("./"):
        path = path[2:]
    return path


def _is_letter_or_num(ch: str) -> bool:
    return unicodedata.category(ch)[0] in ("L", "N")


def norm_summary(s: str) -> str:
    out = [ch if _is_letter_or_num(ch) else " " for ch in str(s or "").lower()]
    return " ".join("".join(out).split())


# CJK 实用区段(Han / 假名 / 谚文)
_CJK_RANGES = (
    (0x2E80, 0x2FDF), (0x3005, 0x3005), (0x3040, 0x30FF), (0x3105, 0x312F),
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF),
)


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def tokens_of(s: str) -> set:
    """词 token(len>1) + CJK 连续段二元组(中文没有空格可分)。"""
    norm = norm_summary(s)
    toks = {t for t in norm.split(" ") if len(t) > 1}
    run: list = []
    for ch in norm + " ":
        if _is_cjk(ch):
            run.append(ch)
            continue
        toks.update(run[i] + run[i + 1] for i in range(len(run) - 1))
        run = []
    return toks


def overlap_toks(a: set, b: set) -> bool:
    """较小 token 集的半数(上限 OVERLAP_CAP)以上共享 → 同一缺陷。"""
    if not a or not b:
        return False
    hit = sum(1 for t in a if t in b)
    return hit >= max(1, min(config.OVERLAP_CAP, (min(len(a), len(b)) + 1) // 2))


def find_dup(seen: list, cand: dict, token_cache: Optional[dict] = None) -> Optional[dict]:
    """在曾见台账里找同缺陷条目: 同文件 + 行号 ±DEDUP_LINE_BAND + 摘要重叠。

    dup 行不作锚(非传递: dup 行已由它的锚代表)。
    """
    toks = tokens_of(cand.get("summary", ""))
    line = cand.get("line") or 0
    cache = {} if token_cache is None else token_cache
    for prev in seen:
        if prev.get("status") == "dup" or norm_file(prev.get("file")) != norm_file(cand.get("file")):
            continue
        if abs((prev.get("line") or 0) - line) > config.DEDUP_LINE_BAND:
            continue
        ptoks = cache.get(prev.get("id"))
        if ptoks is None:
            ptoks = tokens_of(prev.get("summary", ""))
            cache[prev.get("id")] = ptoks
        if overlap_toks(toks, ptoks):
            return prev
    return None


# --------------------------------------------------------------------------- #
# 候选校验(全有或全无; 拒收不截断)
# --------------------------------------------------------------------------- #
def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_candidate(c: object, root, state, where: str) -> list:
    """单条候选校验; 返回错误列表(空 = 通过)。"""
    if not isinstance(c, dict):
        return [f"{where}: 候选必须是对象"]
    errs: list = []
    rel = ""
    try:
        rel = norm_rel(c.get("file"), root)
        if not (root / rel).is_file():
            errs.append(f"{where}.file 在被审仓库中不存在: {rel}")
    except ValueError as exc:
        errs.append(f"{where}.file {exc}")
    line = c.get("line")
    total = line_limit(root / rel) if rel else 0
    if not (rel and line_ok(root / rel, line)):
        errs.append(f"{where}.line 必须是不超过文件行数({total or '?'})的正整数(得到 {line!r})")
    summary = c.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errs.append(f"{where}.summary 必须是非空字符串")
    elif len(summary) > config.MAX_SUMMARY_CHARS:
        errs.append(f"{where}.summary 长度 {len(summary)} 超上限 {config.MAX_SUMMARY_CHARS}")
    scenario = c.get("failure_scenario")
    if not isinstance(scenario, str) or not scenario.strip():
        errs.append(f"{where}.failure_scenario 必须非空(写不出失败场景就不是缺陷)")
    elif len(scenario) > config.MAX_SCENARIO_CHARS:
        errs.append(f"{where}.failure_scenario 长度超上限 {config.MAX_SCENARIO_CHARS}")
    evidence = c.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        errs.append(f"{where}.evidence 必须非空(逐字引用出问题的代码行)")
    elif len(evidence) > config.MAX_EVIDENCE_CHARS:
        errs.append(f"{where}.evidence 长度超上限 {config.MAX_EVIDENCE_CHARS}")
    if not _is_number(c.get("confidence")) or not (0.0 <= float(c.get("confidence")) <= 1.0):
        errs.append(f"{where}.confidence 必须在 [0,1]")
    if c.get("severity") not in config.SEVERITIES:
        errs.append(f"{where}.severity 必须是 {'/'.join(config.SEVERITIES)}(得到 {c.get('severity')!r})")
    if c.get("category") not in config.CATEGORY_KEYS:
        errs.append(f"{where}.category 必须是 {'/'.join(config.CATEGORY_KEYS)} 之一(得到 {c.get('category')!r})")
    via = c.get("via")
    if via is not None and (not isinstance(via, str) or len(via) > config.MAX_VIA_CHARS):
        errs.append(f"{where}.via 必须是不超过 {config.MAX_VIA_CHARS} 字的字符串")
    if rel and not errs and via in (None, ""):
        place = where_of(state, {"file": rel, "line": line})
        if place != WHERE_ANCHOR:
            label = {"class": "所在类", "chain": "调用链上", "outside": "文件清单之外"}.get(place, place)
            errs.append(f"{where}.via 必填: 位置在{label}, 要写一句目标函数如何受它影响")
    errs.extend(scan_banned(c, where, skip=PATH_KEYS))      # file / where 是仓库路径(标识符), 不是措辞
    return errs


def normalize_candidate(c: dict, root) -> dict:
    """校验通过后落台账前的归一: 仓库相对路径 + 浮点置信度。"""
    out = dict(c)
    out["file"] = norm_rel(c.get("file"), root)
    out["line"] = int(c.get("line"))
    out["confidence"] = round(float(c.get("confidence")), 3)
    return out


# --------------------------------------------------------------------------- #
# 入账
# --------------------------------------------------------------------------- #
def next_id(state) -> str:
    return f"c{len(state.candidates) + 1:03d}"


def ingest(state, cands: list, root, source: dict, round_no: int = 0) -> dict:
    """把通过校验的候选并入台账; 返回 {fresh_ids, dup_ids}。

    source = {round: checklist|pitfalls|final|gap, item: 审查项 id / 踩坑项 id / 角度键}。
    重复候选在锚条目上累加来源(「被几个独立轮次命中」), 自己只留一行 dup 记录。
    """
    result = {"fresh_ids": [], "dup_ids": []}
    token_cache: dict = {}
    restored = False
    for c in cands:
        cand = normalize_candidate(c, root)
        dup = find_dup(state.candidates, cand, token_cache)
        if dup is not None:
            dup.setdefault("sources", []).append(dict(source))
            dup["confidence"] = max(dup.get("confidence", 0.0), cand["confidence"])
            if dup.get("drop_reason") == "below_floor" and dup["confidence"] >= config.CONFIDENCE_FLOOR:
                # 已终裁为「低于置信度下限」的条目被后来者抬过了下限: 保留判定跟着改
                dup["kept"], dup["drop_reason"] = True, None
                restored = True
            state.candidates.append({
                "id": next_id(state), "file": cand["file"], "line": cand["line"],
                "summary": cand["summary"], "failure_scenario": cand["failure_scenario"],
                "confidence": cand["confidence"], "severity": cand["severity"],
                "category": cand["category"], "via": cand.get("via") or "",
                "where": where_of(state, cand), "sources": [dict(source)],
                "round": round_no, "status": "dup", "dup_of": dup["id"],
                "votes": [], "verdict": None, "evidence_final": "", "kept": False,
                "drop_reason": "duplicate", "stale": False, "unverified": False,
            })
            result["dup_ids"].append(dup["id"])
            continue
        cid = next_id(state)
        entry = dict(cand)
        entry.update({
            "id": cid, "via": cand.get("via") or "", "where": where_of(state, cand),
            "sources": [dict(source)], "round": round_no, "status": "fresh", "dup_of": None,
            "votes": [], "verdict": None, "evidence_final": "",
            "severity_final": cand["severity"], "kept": False, "drop_reason": None,
            "stale": False, "unverified": False,
        })
        state.candidates.append(entry)
        result["fresh_ids"].append(cid)
        if entry["where"] not in (WHERE_ANCHOR,) and entry["file"] not in (state.chain.get("files") or {}):
            add_file(state, root, entry["file"], "other", f"候选 {cid}: " + (entry["via"] or "")[:120])
    acc = state.accounting
    acc["total_seen"] = len(state.candidates)
    acc["dup_dropped"] = sum(1 for c in state.candidates if c.get("status") == "dup")
    if restored:
        _recount(state)
    hist = acc.setdefault("round_history", [])
    if round_no and (not hist or hist[-1].get("round") != round_no):
        hist.append({"round": round_no, "kind": state.cursor.get("round_kind", "sweep"),
                     "fresh": 0, "dup": 0, "kept_after_verify": 0, "dry": False})
    if round_no and hist:
        hist[-1]["fresh"] = hist[-1].get("fresh", 0) + len(result["fresh_ids"])
        hist[-1]["dup"] = hist[-1].get("dup", 0) + len(result["dup_ids"])
    return result


def tally(state) -> dict:
    """从台账重算运行账目(报告与 finish 摘要的数字都从这里来)。"""
    acc = state.accounting
    t = {"total": len(state.candidates), "dup": 0, "refuted": 0, "below": 0, "unverified": 0,
         "kept": 0, "confirmed": 0, "plausible": 0}
    for c in state.candidates:
        if c.get("status") == "dup":
            t["dup"] += 1
        if c.get("drop_reason") == "refuted":
            t["refuted"] += 1
        elif c.get("drop_reason") == "below_floor":
            t["below"] += 1
        if c.get("kept"):
            t["kept"] += 1
            if c.get("verdict") == "CONFIRMED":
                t["confirmed"] += 1
            elif c.get("verdict") == "PLAUSIBLE":
                t["plausible"] += 1
        if c.get("unverified"):
            t["unverified"] += 1
    acc.update({"total_seen": t["total"], "dup_dropped": t["dup"], "refuted": t["refuted"],
                "below_floor": t["below"], "unverified": t["unverified"], "kept": t["kept"]})
    return t


def by_id(state) -> dict:
    return {c.get("id"): c for c in state.candidates}


def kept(state) -> list:
    """保留的缺陷: 严重度 → 裁决 → 置信度 排序。"""
    order = {name: i for i, name in enumerate(config.SEVERITIES)}
    rank = {"CONFIRMED": 0, "PLAUSIBLE": 1}
    return sorted((c for c in state.candidates if c.get("kept")),
                  key=lambda c: (order.get(c.get("severity_final"), 9),
                                 rank.get(c.get("verdict"), 9), -c.get("confidence", 0.0),
                                 c.get("file", ""), c.get("line", 0)))


def is_gap_finding(cand: dict) -> bool:
    """只被终审或补漏找到、前两轮没找到的缺陷 = 审查清单的缺口。"""
    if not cand.get("kept"):
        return False
    rounds = {s.get("round") for s in cand.get("sources") or [{}]}
    return not (rounds & {"checklist", "pitfalls"})


def independent_hits(cand: dict) -> int:
    """命中这条缺陷的不同(轮次, 条目)数。"""
    return len({(s.get("round"), s.get("item")) for s in cand.get("sources") or []})


# --------------------------------------------------------------------------- #
# 验证排队与终裁(聚合语义与 code-review-p 对齐)
# --------------------------------------------------------------------------- #
def is_high(severity: object) -> bool:
    return severity in config.HIGH_SEVERITIES


def aggregate_verdict(votes: list, high: bool) -> str:
    """空票 → PLAUSIBLE; 非高危单视角裁决; 高危不足 2 票 → PLAUSIBLE;
    严格多数 REFUTED 才驳回; 严格多数 CONFIRMED 才确认; 平局 → PLAUSIBLE。"""
    if not votes:
        return "PLAUSIBLE"
    if not high:
        return votes[0].get("verdict", "PLAUSIBLE")
    if len(votes) < 2:
        return "PLAUSIBLE"
    refuted = sum(1 for v in votes if v.get("verdict") == "REFUTED")
    if refuted * 2 > len(votes):
        return "REFUTED"
    confirmed = sum(1 for v in votes if v.get("verdict") == "CONFIRMED")
    return "CONFIRMED" if confirmed * 2 > len(votes) else "PLAUSIBLE"


def required_lenses(severity: object) -> list:
    return list(config.LENSES) if is_high(severity) else ["correctness"]


def queue_for_verify(state, ids: list) -> int:
    """把新候选排进验证队列, 返回新增的验证单元数。

    P0/P1: 每条每个视角各一个单元(3 个 refuter)。其余: 按文件分组, 每组 ≤4 条,
    单视角一个单元。
    """
    units = state.cursor.setdefault("verify_units", [])
    pending = state.cursor.setdefault("pending_verify", [])
    have = {p["id"] for p in pending}
    cand_by_id = by_id(state)
    keys = {u["key"] for u in units}
    groups: dict = {}
    added = 0
    for cid in ids:
        cand = cand_by_id.get(cid)
        if cand is None or cid in have:
            continue
        pending.append({"id": cid, "lenses": required_lenses(cand.get("severity"))})
        have.add(cid)
        if is_high(cand.get("severity")):
            for lens in config.LENSES:
                key = f"h-{cid}-{lens}"
                if key not in keys:
                    keys.add(key)
                    units.append({"key": key, "ids": [cid], "lens": lens, "done": False, "failed": False})
                    added += 1
        else:
            groups.setdefault(cand.get("file"), []).append(cid)
    for file in sorted(groups):
        cids = groups[file]
        for i in range(0, len(cids), config.VERIFY_BATCH_SIZE):
            seq = 1 + sum(1 for u in units if u["key"].startswith("b-"))
            units.append({"key": f"b-{seq:03d}", "ids": cids[i:i + config.VERIFY_BATCH_SIZE],
                          "lens": "correctness", "done": False, "failed": False})
            added += 1
    return added


def next_unit(state) -> Optional[dict]:
    for unit in state.cursor.get("verify_units") or []:
        if not unit.get("done"):
            return unit
    return None


def validate_votes(data: object, state) -> list:
    """verdicts 提交校验: {unit, votes: [...]} 或 {unit, status: agent_failed, note}。"""
    if not isinstance(data, dict):
        return ["提交文件必须是 JSON 对象 {unit, votes: [...]}"]
    errs: list = []
    unit = next((u for u in state.cursor.get("verify_units") or [] if u.get("key") == data.get("unit")), None)
    if unit is None:
        return [f"unit {data.get('unit')!r} 不是本运行的验证单元"]
    current = next_unit(state)
    if unit is not current:
        return [f"验证单元 {unit['key']} 不是当前待办的那个(当前是 {current['key'] if current else '无'}), 按顺序提交"]
    expected = set(unit["ids"])
    if data.get("status") == "agent_failed":
        if data.get("votes"):
            errs.append("status=agent_failed 时 votes 必须为空数组")
        note = data.get("note")
        if not isinstance(note, str) or not note.strip():
            errs.append("status=agent_failed 时 note 必须说明子代理怎么失败的")
        errs.extend(scan_banned(note, "note"))
        return errs
    votes = data.get("votes")
    if not isinstance(votes, list) or not votes:
        return ["votes 必须是非空数组(子代理失败改用 status=agent_failed)"]
    seen: set = set()
    for i, v in enumerate(votes):
        w = f"votes[{i}]"
        if not isinstance(v, dict):
            errs.append(f"{w}: 必须是对象")
            continue
        cid = v.get("id")
        if cid not in expected:
            errs.append(f"{w}.id 必须是本单元的候选之一 {sorted(expected)}(得到 {cid!r})")
        elif cid in seen:
            errs.append(f"{w}.id 重复: {cid}(每条候选恰一票)")
        else:
            seen.add(cid)
        if v.get("lens") != unit["lens"]:
            errs.append(f"{w}.lens 必须是 {unit['lens']}(本单元的验证视角)")
        if v.get("verdict") not in config.VERDICTS:
            errs.append(f"{w}.verdict 必须是 {'/'.join(config.VERDICTS)}(得到 {v.get('verdict')!r})")
        ev = v.get("evidence")
        if not isinstance(ev, str) or not ev.strip():
            errs.append(f"{w}.evidence 必须非空(没有引用的代码行不下裁决)")
        elif len(ev) > config.MAX_EVIDENCE_CHARS:
            errs.append(f"{w}.evidence 长度超上限 {config.MAX_EVIDENCE_CHARS}")
        if v.get("severity") not in config.SEVERITIES:
            errs.append(f"{w}.severity 必须是 {'/'.join(config.SEVERITIES)}(得到 {v.get('severity')!r})")
        errs.extend(scan_banned(v, w))
    missing = expected - seen
    if missing:
        errs.append(f"这些候选没有票: {sorted(missing)}(每条候选恰一票, 整份提交)")
    return errs


def _best_vote(votes: list, verdict: str) -> Optional[dict]:
    for v in votes:
        if v.get("verdict") == verdict:
            return v
    return votes[0] if votes else None


def _finalize(state, cand: dict) -> None:
    """单候选终裁: 聚合 → 最终严重度与证据 → 保留判定(驳回 / 置信度下限)。"""
    if cand.get("status") == "verified":
        return
    votes = cand.get("votes") or []
    verdict = aggregate_verdict(votes, is_high(cand.get("severity")))
    best = _best_vote(votes, verdict) or {}
    cand["verdict"] = verdict
    cand["severity_final"] = best.get("severity") or cand.get("severity", "P3")
    cand["evidence_final"] = best.get("evidence", "")
    cand["status"] = "verified"
    cand["unverified"] = not votes
    if verdict == "REFUTED":
        cand["kept"], cand["drop_reason"] = False, "refuted"
    elif cand.get("confidence", 0.0) < config.CONFIDENCE_FLOOR:
        cand["kept"], cand["drop_reason"] = False, "below_floor"
    else:
        cand["kept"], cand["drop_reason"] = True, None
    _recount(state)


def _recount(state) -> None:
    """运行账目里的四个保留 / 驳回计数从台账重算。"""
    acc = state.accounting
    acc["refuted"] = sum(1 for c in state.candidates if c.get("drop_reason") == "refuted")
    acc["below_floor"] = sum(1 for c in state.candidates if c.get("drop_reason") == "below_floor")
    acc["unverified"] = sum(1 for c in state.candidates if c.get("unverified"))
    acc["kept"] = sum(1 for c in state.candidates if c.get("kept"))


def apply_votes(state, data: dict) -> dict:
    """并入一个验证单元的结果并终裁已集齐的候选。

    返回 {finalized: [...], upgraded: [...], remaining: 未集齐数}。
    升级: 单视角的 P2/P3 候选被 refuter 判成 P0/P1 → 补另外两个视角再终裁。
    """
    units = state.cursor["verify_units"]
    unit = next(u for u in units if u["key"] == data["unit"])
    unit["done"] = True
    if data.get("status") == "agent_failed":
        unit["failed"] = True
        unit["note"] = str(data.get("note") or "")[:config.MAX_LIST_NOTE_CHARS]
        state.accounting["agents_failed"] = state.accounting.get("agents_failed", 0) + 1
    cand_by_id = by_id(state)
    for v in data.get("votes") or []:
        cand_by_id[v["id"]].setdefault("votes", []).append({
            "lens": v.get("lens"), "verdict": v.get("verdict"),
            "evidence": v.get("evidence"), "severity": v.get("severity")})
    outcome = {"finalized": [], "upgraded": [], "remaining": 0}
    still = []
    for item in state.cursor.get("pending_verify") or []:
        cand = cand_by_id.get(item["id"])
        mine = [u for u in units if item["id"] in u["ids"]]
        if cand is None:
            continue
        if any(not u["done"] for u in mine):
            still.append(item)
            continue
        votes = cand.get("votes") or []
        need = item["lenses"]
        if set(need) <= {v["lens"] for v in votes} and len(need) == 1 and not is_high(cand.get("severity")) \
                and is_high(votes[0].get("severity")):
            cand["severity"] = votes[0]["severity"]      # 找的人的猜测让位于验证者的判定
            rest = [lens for lens in config.LENSES if lens not in need]
            for lens in rest:
                units.append({"key": f"h-{item['id']}-{lens}", "ids": [item["id"]], "lens": lens,
                              "done": False, "failed": False})
            item["lenses"] = rest
            still.append(item)
            outcome["upgraded"].append(item["id"])
            continue
        _finalize(state, cand)
        outcome["finalized"].append(item["id"])
    state.cursor["pending_verify"] = still
    outcome["remaining"] = len(still)
    return outcome


def finalize_round(state) -> str:
    """轮收尾: 记账 + 收敛判定; 返回 'gap'(还要补漏) 或 'report'。

    dry = 该轮零新候选(全部新候选死在验证里不算 dry);
    收敛 = 连续 DRY_REQUIRED 轮 dry; 硬顶 = 轮数到 MAX_ROUNDS。
    """
    round_no = state.cursor.get("round", 1)
    hist = state.accounting.setdefault("round_history", [])
    entry = next((h for h in hist if h.get("round") == round_no), None)
    if entry is None:
        entry = {"round": round_no, "kind": state.cursor.get("round_kind", "sweep"),
                 "fresh": 0, "dup": 0, "kept_after_verify": 0, "dry": False}
        hist.append(entry)
    entry["kept_after_verify"] = sum(1 for c in state.candidates if c.get("kept"))
    entry["dry"] = not entry.get("fresh")
    if entry["dry"]:
        state.cursor["dry_streak"] = state.cursor.get("dry_streak", 0) + 1
    else:
        state.cursor["dry_streak"] = 0
    if round_no >= config.MAX_ROUNDS or state.cursor["dry_streak"] >= config.DRY_REQUIRED:
        return "report"
    return "gap"
