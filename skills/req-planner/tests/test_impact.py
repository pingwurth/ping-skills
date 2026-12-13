"""impact.py 单元测试：词表命中、一跳扩展、跨仓、PRD 缺口问题与渲染。"""
from __future__ import annotations

from pathlib import Path

from fixtures import setup_repo
from rq.impact import compute_impact, prd_gap_questions, render_impact_doc, render_review_doc
from rq.ledger import scan_kb


def _impact(tmp_path: Path, prd_text: str | None = None):
    repo = setup_repo(tmp_path)
    kb = scan_kb(repo)
    prd = prd_text if prd_text is not None else (repo / "docs" / "prd" / "order-export.md").read_text(encoding="utf-8")
    return repo, compute_impact(repo, prd, kb)


def test_vocab_alias_and_feature_hit(tmp_path: Path):
    _, res = _impact(tmp_path)
    assert [f["id"] for f in res.hit_features] == ["order-export"]
    assert "backend/order" in res.feature_hit_modules


def test_one_hop_expansion_and_cross_repo(tmp_path: Path):
    _, res = _impact(tmp_path)
    # part_of 把 OrderController.export 带入命中，consumes 一跳扩到 FileClient.upload
    assert "backend/file" in res.hit_modules
    assert "FileClient.upload" in res.downstream
    assert res.cross_repo == ["repo-b:FileService"]
    # 跨仓命中必须生成强制确认问题
    assert any("跨仓" in q["text"] for q in res.questions)


def test_no_ledger_only_questions(tmp_path: Path):
    repo = setup_repo(tmp_path, with_kb=False)
    res = compute_impact(repo, "随便一份 PRD", scan_kb(repo))
    assert not res.hit_features and not res.hit_modules
    assert res.questions
    assert not res.sources["ledger"]


def test_gap_questions_rules():
    # 全齐 → 无缺口问题
    full = "需求包含异常处理与失败降级补偿回滚超时重试；验收标准明确；边界与上限额度限制容量齐备；权限安全敏感脱敏到位；性能并发响应时间吞吐给出。"
    assert prd_gap_questions(full) == []
    # PRD 缺异常流 + 缺验收 → 恰好前两条规则
    qs = prd_gap_questions("功能：下单。")
    texts = [q["text"] for q in qs]
    assert any("异常流" in t for t in texts)
    assert any("验收" in t for t in texts)
    ids = [q["id"] for q in qs]
    assert ids == [f"Q-A{i:02d}" for i in range(1, len(qs) + 1)], "强制问题编号必须连续"


def test_gap_questions_open_markers():
    qs = prd_gap_questions("功能：下单，具体规则待定。验收标准：TBD。")
    assert any("未决标记" in q["text"] for q in qs)


def test_prd_without_alias_still_hits_via_title(tmp_path: Path):
    # PRD 只出现功能标题「订单导出」（不走词表别名）
    _, res = _impact(tmp_path, "本期实现订单导出能力，验收标准：60 秒内出文件。")
    assert [f["id"] for f in res.hit_features] == ["order-export"]


def test_render_docs(tmp_path: Path):
    repo, res = _impact(tmp_path)
    impact_md = render_impact_doc("order-export", "docs/prd/order-export.md", res, scan_kb(repo))
    assert "## 命中功能" in impact_md and "`order-export`" in impact_md
    assert "repo-b:FileService" in impact_md
    review_md = render_review_doc("order-export", "docs/prd/order-export.md", res.questions)
    assert "| Q-A01 |" in review_md and "待澄清" in review_md
    # 每个强制问题都在渲染出的评审表里
    for q in res.questions:
        assert q["id"] in review_md and q["text"] in review_md
