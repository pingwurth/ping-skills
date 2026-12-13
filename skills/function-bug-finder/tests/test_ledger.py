"""台账: 去重与聚合(与 code-review-p 共享用例集)、验证排队、升级补视角、轮次收敛。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fbf import config, ledger
from fbf.models import State

FIXTURES = Path(__file__).parent / "fixtures"
DEDUP = json.loads((FIXTURES / "dedup_cases.json").read_text(encoding="utf-8"))
AGG = json.loads((FIXTURES / "aggregate_cases.json").read_text(encoding="utf-8"))["cases"]


# ---- 与 code-review-p 共享的用例集: 口径一致 ----
@pytest.mark.parametrize("case", DEDUP["dup_cases"], ids=[c["name"] for c in DEDUP["dup_cases"]])
def test_去重用例集(case):
    assert (ledger.find_dup(case["seen"], case["cand"]) is not None) == case["dup"], case["name"]


@pytest.mark.parametrize("case", DEDUP["norm_cases"], ids=[c["f"] for c in DEDUP["norm_cases"]])
def test_路径归一用例集(case):
    assert ledger.norm_file(case["f"], case["root"]) == case["expected"]


def test_聚合用例集():
    for case in AGG:
        votes = [{"verdict": v} for v in case["votes"]]
        assert ledger.aggregate_verdict(votes, case["high"]) == case["expected"], case["name"]


def test_摘要token含中文二元组():
    toks = ledger.tokens_of("令牌比较先于过期解析")
    assert {"令牌", "解析"} <= toks and not {"解", "析"} & toks
    assert ledger.norm_summary("Missing await!! on fetch_User") == "missing await on fetch user"


def test_重复行不作锚_非传递():
    seen = [{"id": "c001", "file": "a.py", "line": 10, "summary": "缺少并发锁，重复提交订单", "status": "fresh"},
            {"id": "c002", "file": "a.py", "line": 12, "summary": "缺少并发锁，重复提交订单", "status": "dup", "dup_of": "c001"}]
    # 与 c002 同行、摘要相近但与 c001 相距 5 行: 只按锚 c001 比较 → 不算重复
    assert ledger.find_dup(seen, {"file": "a.py", "line": 14, "summary": "缺少并发锁，重复提交订单"}) is None


def _cand(cid, severity="P2", file="a.py", conf=0.8, sources=None, summary=None):
    return {"id": cid, "file": file, "line": 10, "summary": summary or f"问题 {cid}", "failure_scenario": "x",
            "evidence": "y", "confidence": conf, "severity": severity, "category": "logic",
            "sources": sources or [{"round": "checklist", "item": "i"}], "status": "fresh", "votes": [],
            "kept": False, "drop_reason": None}


def _state(*cands) -> State:
    st = State()
    st.candidates = list(cands)
    st.anchor = {"file": "a.py", "line": 1, "range": {"start": 1, "end": 50}}
    return st


def _vote(cid, lens, verdict="CONFIRMED", severity="P2"):
    return {"id": cid, "lens": lens, "verdict": verdict, "evidence": "quoted line", "severity": severity}


def test_排队_高危三条视角_其余按文件分批():
    st = _state(*[_cand(f"c{i:03d}", "P1" if i <= 2 else "P2", file="a.py" if i <= 4 else "b.py")
                  for i in range(1, 10)])
    added = ledger.queue_for_verify(st, [c["id"] for c in st.candidates])
    units = st.cursor["verify_units"]
    assert added == 2 * 3 + 1 + 2             # 两个高危各 3 个单元; a.py 余 2 条 1 批; b.py 5 条分 2 批
    assert [u["key"] for u in units[:6]] == [f"h-c{i:03d}-{lens}" for i in (1, 2) for lens in config.LENSES]
    batches = [u for u in units if u["key"].startswith("b-")]
    assert [u["key"] for u in batches] == ["b-001", "b-002", "b-003"]
    assert [len(u["ids"]) for u in batches] == [2, 4, 1]       # 每批 ≤4
    assert all(p["lenses"] == ["correctness"] for p in st.cursor["pending_verify"][2:])
    assert ledger.queue_for_verify(st, ["c001"]) == 0        # 已排过的不重复排


def test_单视角终裁与置信度下限():
    st = _state(_cand("c001", conf=0.9), _cand("c002", conf=0.3))
    ledger.queue_for_verify(st, ["c001", "c002"])
    outcome = ledger.apply_votes(st, {"unit": "b-001", "votes": [_vote("c001", "correctness"), _vote("c002", "correctness")]})
    assert sorted(outcome["finalized"]) == ["c001", "c002"] and outcome["remaining"] == 0
    by_id = ledger.by_id(st)
    assert by_id["c001"]["verdict"] == "CONFIRMED" and by_id["c001"]["kept"] is True
    assert by_id["c002"]["kept"] is False and by_id["c002"]["drop_reason"] == "below_floor"
    counts = ledger.tally(st)
    assert counts["kept"] == 1 and counts["below"] == 1 and counts["total"] == 2


def test_升级_单视角判成高危就补另外两个视角():
    st = _state(_cand("c001", "P2"))
    ledger.queue_for_verify(st, ["c001"])
    outcome = ledger.apply_votes(st, {"unit": "b-001", "votes": [_vote("c001", "correctness", severity="P0")]})
    assert outcome["upgraded"] == ["c001"] and outcome["finalized"] == [] and outcome["remaining"] == 1
    assert [u["key"] for u in st.cursor["verify_units"]] == ["b-001", "h-c001-reproduction", "h-c001-security"]
    assert st.candidates[0]["status"] == "fresh"                 # P0/P1 不躺在单票上
    ledger.apply_votes(st, {"unit": "h-c001-reproduction", "votes": [_vote("c001", "reproduction", severity="P0")]})
    ledger.apply_votes(st, {"unit": "h-c001-security", "votes": [_vote("c001", "security", "PLAUSIBLE", "P1")]})
    cand = st.candidates[0]
    assert cand["verdict"] == "CONFIRMED" and cand["severity_final"] == "P0" and cand["kept"] is True


def test_子代理失败_落待定并标未验证():
    st = _state(_cand("c001", "P1"))
    ledger.queue_for_verify(st, ["c001"])
    for key in ("h-c001-correctness", "h-c001-reproduction", "h-c001-security"):
        ledger.apply_votes(st, {"unit": key, "status": "agent_failed", "note": "超时", "votes": []})
    cand = st.candidates[0]
    assert cand["verdict"] == "PLAUSIBLE" and cand["unverified"] is True and cand["kept"] is True
    assert ledger.tally(st)["unverified"] == 1 and st.accounting["agents_failed"] == 3


def test_轮次收敛_连续两轮零新增_到上限也停():
    st = _state()
    seq = []
    st.cursor["round"] = 1
    seq.append(ledger.finalize_round(st))                    # 第 1 轮零新增: 干 1
    st.cursor["round"] = 2
    seq.append(ledger.finalize_round(st))                    # 干 2 → 收敛
    assert seq == ["gap", "report"] and st.cursor["dry_streak"] == 2
    st = _state()
    seq = []
    words = ["金额算错", "并发丢数", "缓存不失效", "越权读取"]
    for round_no in range(1, config.MAX_ROUNDS + 1):
        st.cursor["round"] = round_no
        cand = _cand(f"c{round_no:03d}", summary=words[round_no - 1])
        ledger.ingest(st, [cand], None, {"round": "gap", "item": "GAP"}, round_no)
        seq.append(ledger.finalize_round(st))                # 每轮都有新增
    assert seq == ["gap"] * (config.MAX_ROUNDS - 1) + ["report"] and st.cursor["dry_streak"] == 0
    assert [h["fresh"] for h in st.accounting["round_history"]] == [1] * config.MAX_ROUNDS


def test_只被终审或补漏找到的缺陷算清单缺口():
    assert ledger.is_gap_finding({"kept": True, "sources": [{"round": "final", "item": "A"}]}) is True
    assert ledger.is_gap_finding({"kept": True, "sources": [{"round": "gap", "item": "GAP"}]}) is True
    assert ledger.is_gap_finding({"kept": True, "sources": [{"round": "final", "item": "A"},
                                                            {"round": "checklist", "item": "x"}]}) is False
    assert ledger.is_gap_finding({"kept": False, "sources": [{"round": "final", "item": "A"}]}) is False
