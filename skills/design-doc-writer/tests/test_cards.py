"""知识卡关联（intake 阶段 1.5）：按 tag 检索 knowledge/cards/index.md、用户确认落账、intake → analyzing 关卡，
以及 kb-scan --ref 登记补充参考文档。断言只看退出码、台账字段与结构化输出，不看指导性文案。"""
from __future__ import annotations

import urllib.parse

import pytest

import dd as ddmod
from conftest import read_ledger, write_ledger
from dd import cards as cards_mod
from dd import ledger as ledger_mod
from dd.ledger import CARD_REASONS

# yudao-cloud 真实索引里的三张卡（标签原样）
REAL = [
    ("hrm-employee", "员工档案详情", ["人事", "员工档案", "导入导出", "XxlJob"], "backend/hrm-employee.md"),
    ("system-dept", "部门与岗位", ["系统管理", "部门", "岗位", "Redis", "Feign"], "backend/system-dept.md"),
    ("system-user", "管理员用户", ["系统管理", "后台账号", "导入导出", "Feign"], "backend/system-user.md"),
]
CARD_HEAD = "---\nkind: feature_card\ncard: {cid}\ntitle: {title}\ntags: [{tags}]\n---\n\n# {title}\n\n"
CARD_TAIL = "> **一句话**：{cid} 的一句话简介\n\n## 1. 功能全貌\n\n正文\n"


def make_index(repo, rows=REAL, raw=None):
    """按 kw.py cards --write 的真实语法写索引与卡片（front matter + 一句话）。raw 给定时原样写索引正文。"""
    base = repo / "knowledge" / "cards"
    lines = ["# 知识卡片 · 索引", "", "说明", "", "| 卡片 | 标题 | 标签 | 位置 |", "|---|---|---|---|"]
    for cid, title, tags, rel in rows:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        head = CARD_HEAD.format(cid=cid, title=title, tags=", ".join(tags))
        p.write_text(head + CARD_TAIL.format(cid=cid), encoding="utf-8")
        target = urllib.parse.quote(rel, safe="/")
        lines.append(f"| `{cid}` | {title} | " + "、".join(tags) + f" | [{rel}]({target}) |")
    lines += ["", "## 标签 → 卡片", "", "- Feign：[`system-dept`](backend/system-dept.md)"]
    base.mkdir(parents=True, exist_ok=True)
    (base / "index.md").write_text(raw if raw is not None else "\n".join(lines) + "\n", encoding="utf-8")
    return base


def cards_of(repo) -> dict:
    return read_ledger(repo)["kb"]["cards"]


def last_line(out: str) -> str:
    line = out.rstrip().splitlines()[-1]
    assert line.startswith("next_step: "), line
    return line


def refused(dd, *args) -> str:
    """exit 2 且 stdout 带 next_step：走的是 DDError 通道，不是 argparse 的 invalid choice（那种 stdout 为空）。"""
    code, out = dd(*args)
    assert code == 2 and out.strip(), out
    last_line(out)
    return out


@pytest.fixture()
def cardrepo(dd, repo):
    """有真实三张卡的索引 + 已 init 的台账（phase=intake）。"""
    make_index(repo)
    code, out = dd("init", "--feature", "hrm-import")
    assert code == 0, out
    return repo


# ---------- 检索 ----------

def test_no_index_records_none_and_is_not_gated(dd, booted):
    code, out = dd("cards", "--tags", "员工,导入")
    assert code == 0, out
    assert cards_of(booted)["status"] == "none"
    assert read_ledger(booted)["history"][-1]["detail"] == "no-index"
    assert dd("phase", "analyzing")[0] == 0


def test_init_next_step_depends_on_index(dd, repo):
    code, out = dd("init", "--feature", "no-index")
    assert code == 0 and "3 张卡" not in out
    assert "cards --tags" not in last_line(out) and "phase analyzing" in out
    make_index(repo)
    code, out = dd("init", "--feature", "with-index")
    assert code == 0 and "3 张卡" in out and "10 个标签" in out
    assert "cards --tags" in last_line(out)


def test_exact_hits_pend_and_record_evidence(dd, cardrepo, dd_json):
    env = dd_json("cards", "--tags", "员工档案,人事,系统管理")
    assert env["exit"] == 1 and env["cards"]["status"] == "pending"
    cards = cards_of(cardrepo)
    assert cards["confirmed"] == [] and cards["tags"] == ["员工档案", "人事", "系统管理"]
    # 匹配度降序；同分同精确数按 id
    assert [c["id"] for c in cards["candidates"]] == ["hrm-employee", "system-dept", "system-user"]
    top = cards["candidates"][0]
    assert top["score"] == 4 and top["title"] == "员工档案详情"
    assert top["path"] == "knowledge/cards/backend/hrm-employee.md"
    assert [(h["tag"], h["index"], h["how"]) for h in top["hits"]] == [
        ("人事", "人事", "exact"), ("员工档案", "员工档案", "exact")]
    assert read_ledger(cardrepo)["history"][-1]["event"] == "cards-lookup"
    code, out = dd("cards", "--tags", "员工档案")
    assert code == 1 and "hrm-employee 的一句话简介" in out      # 档案带卡片头部的一句话
    assert "system-dept 的一句话简介" not in out                 # 没命中的卡不进档案


def test_normalization_and_containment(dd, cardrepo):
    code, out = dd("cards", "--tags", "Ｘｘｌ-Ｊｏｂ，导入,员工,人")
    assert code == 1, out
    cards = cards_of(cardrepo)
    assert cards["tags"] == ["Ｘｘｌ-Ｊｏｂ", "导入", "员工"]       # 单字 tag 被丢
    assert [c["id"] for c in cards["candidates"]] == ["hrm-employee", "system-user"]
    hits = {(h["tag"], h["index"], h["how"]) for h in cards["candidates"][0]["hits"]}
    assert hits == {("Ｘｘｌ-Ｊｏｂ", "XxlJob", "exact"), ("导入", "导入导出", "contains"),
                    ("员工", "员工档案", "contains")}
    assert "导入⊂导入导出" in out and "员工⊂员工档案" in out


def test_match_unit_rules():
    assert cards_mod.norm_tag("Ｘｘｌ－Ｊｏｂ") == cards_mod.norm_tag("Xxl Job") == "xxljob"
    assert cards_mod.norm_tag("Ｃ＋＋") == cards_mod.norm_tag("C++") == "c++"   # 标点保留，不被抹成单字
    def row(cid, tags):
        return {"id": cid, "title": "", "path": f"p/{cid}", "tags": tags}

    # 同一索引标签只记一次（精确优先）；索引标签比提取的短时反向包含也算
    _, cands = cards_mod.match([row("x", ["导入导出", "C++"]), row("y", ["员工"])],
                               ["导出", "员工档案详情", "导入导出", "Ｃ＋＋"])
    assert [c["id"] for c in cands] == ["x", "y"]
    assert [(h["tag"], h["index"], h["how"]) for h in cands[0]["hits"]] == [
        ("导入导出", "导入导出", "exact"), ("Ｃ＋＋", "C++", "exact")]
    assert cands[1]["hits"] == [{"tag": "员工档案详情", "index": "员工", "how": "contains"}]

    # 同分时精确命中多的在前；单字的提取 tag 被丢、单字的索引标签不参与包含匹配
    qs, cands = cards_mod.match(
        [row("a", ["大甲乙", "大丙丁"]), row("b", ["戊己"]), row("c", ["人"])],
        ["甲乙", "丙丁", "戊己", "人事", "工"])
    assert qs == ["甲乙", "丙丁", "戊己", "人事"]
    assert [c["id"] for c in cands] == ["b", "a"]
    assert [c["score"] for c in cands] == [2, 2]


def test_missed_and_empty_tags(dd, cardrepo):
    code, out = dd("cards", "--tags", "员工档案,Excel")
    assert code == 1 and "未命中 tag" in out and "Excel" in out
    assert cards_of(cardrepo)["tags"] == ["员工档案", "Excel"]   # 未命中的 tag 也入账


def test_zero_hits_is_none_and_lists_vocabulary(dd, cardrepo):
    code, out = dd("cards", "--tags", "登录,令牌")
    assert code == 0, out
    assert cards_of(cardrepo)["status"] == "none"
    assert all(t in out for t in ("XxlJob", "员工档案", "后台账号"))
    assert dd("phase", "analyzing")[0] == 0


def test_candidates_are_capped_and_ranked(dd, repo):
    rows = [("aaa", "专项", ["共通", "专项"], "a.md")]
    rows += [(f"c{i:02d}", f"通用{i}", ["共通"], f"c{i:02d}.md") for i in range(11)]
    make_index(repo, rows)
    assert dd("init", "--feature", "cap")[0] == 0
    code, out = dd("cards", "--tags", "共通,专项")
    assert code == 1 and "另有 2 张" in out
    ids = [c["id"] for c in cards_of(repo)["candidates"]]
    assert ids == ["aaa"] + [f"c{i:02d}" for i in range(9)]      # 上限 10：匹配度最高的在前，其余按 id
    assert read_ledger(repo)["history"][-1]["detail"].endswith("candidates=12 shown=10")


# ---------- 索引解析 ----------

def test_load_index_parses_escapes_encoding_and_skips_bad_rows(tmp_path):
    (tmp_path / "knowledge" / "cards" / "后 端").mkdir(parents=True)
    (tmp_path / "knowledge" / "cards" / "后 端" / "a b.md").write_text("x", encoding="utf-8")
    (tmp_path / "outside.md").write_text("x", encoding="utf-8")
    target = urllib.parse.quote("后 端/a b.md", safe="/")
    make_index(tmp_path, raw=(
        "| 卡片 | 标题 | 标签 | 位置 |\n|---|---|---|---|\n"
        f"| `ab` | 甲 \\| 乙 | 人事、导入导出 | [后 端/a b.md]({target}) |\n"
        "| `` |  | — | [x.md](x.md) |\n"
        "| `bad` | 少一格 | a |\n"
        "| `dead` | 文件没了 | a | [gone.md](gone.md) |\n"
        "| `out` | 越界 | a | [o](../../outside.md) |\n"
        "| `abs` | 绝对路径 | a | [o](/etc/passwd) |\n"
        f"| `frag` | 带锚点 | b | [后 端/a b.md]({target}#L1) |\n"
        "\n## 标签 → 卡片\n\n- 人事：[`ab`](x)、[`fake`](fake.md)\n"))
    rows, notes = cards_mod.load_index(tmp_path)
    assert [r["id"] for r in rows] == ["ab", "frag"]              # 反查段里的 fake 不算
    assert rows[0]["title"] == "甲 | 乙" and rows[0]["tags"] == ["人事", "导入导出"]
    assert rows[0]["path"] == "knowledge/cards/后 端/a b.md"      # 百分号编码解码、空格保留
    assert rows[1]["path"] == rows[0]["path"] and rows[1]["tags"] == ["b"]
    assert len(notes) == 2
    assert "4" in notes[0] and "5" in notes[0] and notes[1].startswith("3 行")   # 死链、越界、绝对路径


def test_load_index_missing_and_unreadable(tmp_path):
    assert cards_mod.load_index(tmp_path) == (None, [])           # 没有索引：整步跳过
    index = tmp_path / "knowledge" / "cards" / "index.md"
    index.parent.mkdir(parents=True)
    index.write_bytes("# 知识卡片 · 索引\n| `x` | 标题 | a | [x.md](x.md) |\n".encode("gbk"))
    rows, notes = cards_mod.load_index(tmp_path)
    assert rows == [] and "kw.py cards --write" in notes[0]       # 不是 UTF-8：读不出只报不拦
    index.write_text("手改过，没有表格\n", encoding="utf-8")
    assert cards_mod.load_index(tmp_path)[0] == []


def test_unusable_index_is_none_and_not_gated(dd, repo):
    make_index(repo, raw="手改过，没有表格\n")
    assert dd("init", "--feature", "f")[0] == 0
    code, out = dd("cards", "--tags", "员工")
    assert code == 0 and "kw.py cards --write" in out
    assert cards_of(repo)["status"] == "none"
    assert read_ledger(repo)["history"][-1]["detail"] == "index-unusable"
    assert dd("phase", "analyzing")[0] == 0


def test_dossier_oneliner_and_fallback(dd, repo):
    make_index(repo, [("old", "老骨架的卡", ["古卡"], "old.md")])
    (repo / "knowledge" / "cards" / "old.md").write_text(
        "---\ncard: old\n---\n\n# 老骨架\n\n## 1. 功能全貌\n\n正文\n", encoding="utf-8")
    assert dd("init", "--feature", "old")[0] == 0
    code, out = dd("cards", "--tags", "古卡")
    assert code == 1 and "无一句话简介" in out
    assert cards_mod.card_oneliner(repo, "knowledge/cards/old.md") is None
    assert cards_mod.card_oneliner(repo, "knowledge/cards/missing.md") is None
    make_index(repo, [("long", "超长一句话", ["长"], "long.md")])
    long_card = repo / "knowledge" / "cards" / "long.md"
    long_card.write_text(long_card.read_text(encoding="utf-8").replace(
        "long 的一句话简介", "长" * 500), encoding="utf-8")
    assert len(cards_mod.card_oneliner(repo, "knowledge/cards/long.md")) == cards_mod.ONELINER_CAP


# ---------- 确认落账 ----------

def test_use_records_confirmed_even_for_non_candidate(dd, cardrepo):
    assert dd("cards", "--tags", "员工档案")[0] == 1             # 候选只有 hrm-employee
    code, out = dd("cards", "--use", "hrm-employee,system-dept", "--because", "用户：再加部门")
    assert code == 0, out
    cards = cards_of(cardrepo)
    assert cards["status"] == "confirmed"
    assert [(e["id"], e["title"], e["path"]) for e in cards["confirmed"]] == [
        ("hrm-employee", "员工档案详情", "knowledge/cards/backend/hrm-employee.md"),
        ("system-dept", "部门与岗位", "knowledge/cards/backend/system-dept.md")]
    h = read_ledger(cardrepo)["history"][-1]
    assert h["event"] == "cards-confirm" and h["detail"] == "ids=hrm-employee,system-dept because=用户：再加部门"
    assert "phase analyzing" in last_line(out)
    assert dd("phase", "analyzing")[0] == 0


def test_cards_argument_validation(dd, cardrepo):
    assert refused(dd, "cards")                                    # 什么都没给
    assert refused(dd, "cards", "--tags", "员工", "--none")         # 混传
    assert "--because" in refused(dd, "cards", "--use", "hrm-employee")            # 缺 --because
    assert refused(dd, "cards", "--none")
    assert refused(dd, "cards", "--tags", "员工", "--because", "x")                # --because 只配合确认
    assert refused(dd, "cards", "--tags", " , ")                    # 空
    assert refused(dd, "cards", "--tags", "人")                     # 只有单字
    out = refused(dd, "cards", "--use", "nope", "--because", "x")   # 未知 id：列出可选
    assert "nope" in out and "hrm-employee" in out
    assert "cards" not in read_ledger(cardrepo)["kb"]              # 一律未写入


def test_cards_locked_at_done(dd, cardrepo):
    assert dd("cards", "--tags", "员工档案")[0] == 1               # 对照：没到 done 时同一命令能跑
    led = read_ledger(cardrepo)
    led["phase"] = "done"
    write_ledger(cardrepo, led)
    assert "done" in refused(dd, "cards", "--tags", "员工档案")
    assert "done" in refused(dd, "cards", "--none", "--because", "x")
    assert read_ledger(cardrepo)["kb"]["cards"]["status"] == "pending"   # 原样没动


def test_none_and_relookup_reset_confirmed(dd, cardrepo):
    dd("cards", "--tags", "员工档案")
    code, out = dd("cards", "--none", "--because", "候选与本需求无关")
    assert code == 0, out
    cards = cards_of(cardrepo)
    assert cards["status"] == "none" and cards["confirmed"] == []
    assert [c["id"] for c in cards["candidates"]] == ["hrm-employee"]   # 候选留着：说得出排除了谁
    h = read_ledger(cardrepo)["history"][-1]
    assert h["event"] == "cards-none" and h["detail"] == "because=候选与本需求无关"
    assert dd("phase", "analyzing")[0] == 0
    assert dd("cards", "--use", "hrm-employee", "--because", "改主意了")[0] == 0
    assert cards_of(cardrepo)["status"] == "confirmed"
    assert dd("cards", "--tags", "部门")[0] == 1                  # 重查：覆盖上次的确认
    cards = cards_of(cardrepo)
    assert cards["status"] == "pending" and cards["confirmed"] == []
    assert [c["id"] for c in cards["candidates"]] == ["system-dept"]


# ---------- 关卡与续跑 ----------

def test_phase_analyzing_is_gated_until_cards_settled(dd, cardrepo):
    code, out = dd("phase", "analyzing")                          # 有索引、没做关联
    assert code == 2 and "还没做关联" in out and "cards --tags" in last_line(out)
    assert read_ledger(cardrepo)["phase"] == "intake"
    dd("cards", "--tags", "员工档案")
    code, out = dd("phase", "analyzing")                          # 候选没确认
    assert code == 2 and "hrm-employee" in out
    dd("cards", "--use", "hrm-employee", "--because", "确认")
    assert dd("phase", "analyzing")[0] == 0
    assert dd("cards", "--tags", "部门")[0] == 1                  # 进了分析仍可重查（回流时用）
    assert dd("phase", "grilling")[0] == 0                        # 关卡只守着进 analyzing 的边，grilling 不设卡


def test_phase_analyzing_not_gated_without_index(dd, booted):
    assert dd("phase", "analyzing")[0] == 0                       # 没有知识卡索引的仓库照旧


def test_status_and_next_step_follow_card_state(dd, dd_json, cardrepo):
    code, out = dd("status")
    assert code == 0 and "未检索" in out and "3 张卡" in out
    assert "cards --tags" in last_line(out)
    assert "cards" not in dd_json("status")                       # 还没做过：信封不带 cards
    dd("cards", "--tags", "员工档案")
    code, out = dd("status")                                      # 中断恢复：候选与路径都在
    assert code == 0 and "knowledge/cards/backend/hrm-employee.md" in out
    assert "cards --use" in last_line(out)
    assert dd_json("status")["cards"]["status"] == "pending"
    dd("cards", "--use", "hrm-employee", "--because", "确认")
    code, out = dd("status")
    assert code == 0 and "已确认 1 张" in out and "phase analyzing" in last_line(out)
    dd("cards", "--none", "--because", "都不要了")
    code, out = dd("status")
    assert code == 0 and "关联知识卡：无" in out
    assert "phase analyzing" in last_line(out)


# ---------- kb-scan：补充参考文档 ----------

def test_kb_scan_keeps_cards_and_registers_ref_docs(dd, cardrepo):
    dd("cards", "--use", "hrm-employee", "--because", "确认")
    before = cards_of(cardrepo)
    (cardrepo / "docs").mkdir(exist_ok=True)
    (cardrepo / "docs" / "prd.md").write_text("# prd", encoding="utf-8")
    code, out = dd("kb-scan", "--ref", "docs/prd.md")
    assert code == 0, out
    kb = read_ledger(cardrepo)["kb"]
    assert kb["cards"] == before                                   # 重扫不丢用户确认过的关联
    want = [{"path": "docs/prd.md", "source": "manual"}]
    assert kb["ref_docs"] == want
    assert "hrm-employee" in out and "docs/prd.md" in out
    assert dd("kb-scan")[0] == 0
    assert read_ledger(cardrepo)["kb"]["ref_docs"] == want        # 重扫保留手动项
    code, out = dd("kb-scan", "--ref", "nope.md")
    assert code == 2 and "--ref" in out
    assert "docs/prd.md" in dd("status")[1]


def test_kb_scan_without_cards_or_ref_writes_no_cards_key(dd, booted):
    assert dd("kb-scan")[0] == 0
    kb = read_ledger(booted)["kb"]
    assert "cards" not in kb and kb["ref_docs"] == []


# ---------- 台账校验 ----------

def test_validate_ledger_checks_cards_and_ref_docs(dd, booted):
    base = read_ledger(booted)
    assert not ddmod.validate_ledger(base)
    base["kb"]["cards"] = {"status": "wat", "tags": "x", "candidates": [{"id": "a"}], "confirmed": "x"}
    errs = ddmod.validate_ledger(base)
    assert [e.split(" ")[0] for e in errs] == [
        "kb.cards.status", "kb.cards.tags", "kb.cards.candidates", "kb.cards.confirmed"]
    hit = {"tag": "t", "index": "i", "how": "exact"}
    ok = {"status": "pending", "tags": [], "candidates": [], "confirmed": []}
    base["kb"]["cards"] = ok
    assert not ddmod.validate_ledger(base)
    ok["candidates"] = [{"id": "a", "title": "", "path": "p", "score": 1, "hits": [hit]}]
    ok["confirmed"] = [{"id": "a", "title": "", "path": "p"}]
    assert not ddmod.validate_ledger(base)
    hit["how"] = "fuzzy"
    assert any("kb.cards.candidates" in e for e in ddmod.validate_ledger(base))
    base["kb"]["cards"] = "x"
    write_ledger(booted, base)
    code, out = dd("status")                                      # 坏台账走「结构非法」通道，不裸崩
    assert code == 2 and "kb.cards" in out
    base["kb"].pop("cards")
    base["kb"]["ref_docs"] = [{"path": "docs/x.md", "source": "wat"}]
    assert any("ref_docs" in e for e in ddmod.validate_ledger(base))
    base["kb"]["ref_docs"] = []
    assert not ddmod.validate_ledger(base)


# ---------- 工作区词表别名展开与按业务域检索 ----------

def test_cards_vocab_alias_expansion_and_domain_lookup(dd, cardrepo, dd_json, tmp_path):
    import json
    idx = cardrepo / "knowledge" / "cards" / "index.md"
    idx.write_text(idx.read_text(encoding="utf-8") + "\n## 业务域 → 卡片\n\n- 系统管理：[`system-dept`](backend/system-dept.md)、[`system-user`](backend/system-user.md)\n", encoding="utf-8")
    ws = tmp_path / "kw-workspace.json"
    ws.write_text(json.dumps({
        "name": "demo",
        "domains": [{"id": "sys", "display": "系统管理", "aliases": ["基础权限"]}],
        "vocab": {"后台账号": ["用户账号", "登录名"]},
    }, ensure_ascii=False), encoding="utf-8")
    (cardrepo / "knowledge" / "wiki.json").write_text(json.dumps({"workspace": str(ws)}), encoding="utf-8")

    # 1. 只给别名「用户账号」，经工作区 vocab 展开命中带「后台账号」的 system-user
    env = dd_json("cards", "--tags", "用户账号")
    assert env["exit"] == 1
    assert [c["id"] for c in env["cards"]["candidates"]] == ["system-user"]
    assert "工作区词表展开" in env["human"]
    # 经词表展开命中的原词不算「未命中」（以前既说 +后台账号 又说 用户账号 未命中，两头自相矛盾）
    assert "命中 tag（1/1）" in env["human"] and "未命中" not in env["human"]
    assert env["cards"]["tags"] == ["用户账号"] and "domain" not in env["cards"]

    # 2. 单独 --domain 认工作区业务域别名「基础权限」→ 命中 system-dept 和 system-user；业务域单独记，不混进 tags
    env2 = dd_json("cards", "--domain", "基础权限")
    assert env2["exit"] == 1
    assert [c["id"] for c in env2["cards"]["candidates"]] == ["system-dept", "system-user"]
    assert env2["cards"]["tags"] == [] and env2["cards"].get("domain") == "基础权限"
    assert not ddmod.validate_ledger(read_ledger(cardrepo))

    # 3. --domain 与 --tags 合并打分：同时命中域与 tag 的排最前
    env3 = dd_json("cards", "--domain", "sys", "--tags", "部门")
    assert env3["exit"] == 1
    assert [c["id"] for c in env3["cards"]["candidates"]] == ["system-dept", "system-user"]
    assert env3["cards"]["candidates"][0]["score"] > env3["cards"]["candidates"][1]["score"]

    # 4. 显式 --workspace 读不了报 exit 2（DDError）
    out = refused(dd, "cards", "--tags", "部门", "--workspace", str(tmp_path / "missing.json"))
    assert "工作区文件读不出" in out


def test_cards_domain_alias_hitting_two_domains_is_an_error(dd, cardrepo, tmp_path):
    """工作区里两个业务域共用一个别名：--domain 报歧义，不按文件顺序取第一个把另一个域的卡静默排除。"""
    import json
    ws = tmp_path / "kw-ambiguous.json"
    ws.write_text(json.dumps({"domains": [
        {"id": "user", "display": "用户中心", "aliases": ["账号"]},
        {"id": "auth", "display": "认证授权", "aliases": ["账号"]},
    ]}, ensure_ascii=False), encoding="utf-8")
    before = read_ledger(cardrepo)
    code, out = dd("cards", "--tags", "登录,密码", "--domain", "账号", "--workspace", str(ws))
    assert code == 2 and "对上 2 个业务域" in out and "user、auth" in out
    assert "next_step: " in last_line(out) and "--domain" in last_line(out)
    assert read_ledger(cardrepo) == before            # 歧义的检索不落账
    # 用业务域 id 就没有歧义
    code, out = dd("cards", "--domain", "auth", "--workspace", str(ws))
    assert code == 0 and cards_of(cardrepo)["domain"] == "auth"        # 索引里没有归 auth 域的卡：零命中


def test_cards_domain_is_recorded_apart_and_requery_guide_uses_domain_flag(dd, repo, booted, tmp_path):
    """--domain 记在 kb.cards.domain（不把内部编码 domain:x 混进 tags）；索引之后可用了，重查建议给的是 --domain。"""
    import json
    ws = tmp_path / "kw.json"
    ws.write_text(json.dumps({"domains": [{"id": "sys", "display": "系统管理"}]}, ensure_ascii=False), encoding="utf-8")
    code, out = dd("cards", "--domain", "系统管理", "--workspace", str(ws))
    assert code == 0, out
    rec = cards_of(booted)
    assert rec["status"] == "none" and rec["reason"] == "no-index"
    assert rec["tags"] == [] and rec.get("domain") == "系统管理"
    assert not ddmod.validate_ledger(read_ledger(booted))
    # B. tag 与业务域一起给：另开一个特性的台账（索引不可用时的重查会保留上一次的记录，测不到新的检索）
    assert dd("init", "--feature", "pay-refund")[0] == 0
    code, out = dd("cards", "--tags", "登录", "--domain", "系统管理", "--workspace", str(ws))
    assert code == 0, out
    rec = cards_of(repo)                               # 活跃特性现在是 pay-refund
    assert rec["tags"] == ["登录"] and rec["domain"] == "系统管理"
    assert not ddmod.validate_ledger(read_ledger(repo))
    make_index(repo)                                   # 索引现在可用了：关卡重新把关，指引要说得清怎么重查
    assert dd("phase", "analyzing")[0] == 2
    out = dd("status")[1]
    assert "业务域：系统管理" in out and "domain:" not in out
    nxt = last_line(out)
    assert "--tags" in nxt and '--domain "系统管理"' in nxt and "domain:" not in nxt
    out_a = dd("status", "--feature", "order-export")[1]
    assert "提取 tag：无；业务域：系统管理" in out_a and "domain:" not in out_a
    assert '--domain "系统管理"' in last_line(out_a)
    assert dd("phase", "analyzing", "--feature", "order-export")[0] == 2


# ---------- 2026-12-05 max 审查回修 ----------

def status_lines(dd, *feature) -> list[str]:
    out = dd("status", *feature)[1]
    return [line for line in out.splitlines() if line.startswith("关联知识卡")]


def test_review_01_settle_prefers_fresh_index_and_rejects_dead_candidates(dd, repo):
    """卡被挪过、索引重生成：以新索引为准；索引里已经没有、文件也不在的候选不许确认。"""
    make_index(repo)
    assert dd("init", "--feature", "f")[0] == 0
    assert dd("cards", "--tags", "部门,员工档案")[0] == 1         # 候选：system-dept、hrm-employee
    cards_dir = repo / "knowledge" / "cards"
    (cards_dir / "backend" / "system-dept.md").rename(cards_dir / "moved-dept.md")
    (cards_dir / "backend" / "hrm-employee.md").unlink()
    index = cards_dir / "index.md"
    index.write_text(index.read_text(encoding="utf-8").replace(
        "backend/system-dept.md", "moved-dept.md"), encoding="utf-8")
    code, out = dd("cards", "--use", "system-dept", "--because", "确认")
    assert code == 0, out
    assert cards_of(repo)["confirmed"][0]["path"] == "knowledge/cards/moved-dept.md"
    assert "hrm-employee" in refused(dd, "cards", "--use", "hrm-employee", "--because", "确认")


def test_review_02_unusable_index_never_overwrites_a_record(dd, cardrepo):
    dd("cards", "--use", "hrm-employee,system-user", "--because", "确认")
    before = cards_of(cardrepo)
    index = cardrepo / "knowledge" / "cards" / "index.md"
    index.write_text("坏了\n", encoding="utf-8")                  # 读不出：已确认的关联原样保留
    code, out = dd("cards", "--tags", "员工")
    assert code == 0 and cards_of(cardrepo) == before and "保留上次" in out
    index.unlink()                                                # 被删：同样不覆盖
    code, out = dd("cards", "--tags", "员工")
    assert code == 0 and cards_of(cardrepo) == before
    assert read_ledger(cardrepo)["history"][-1]["event"] == "cards-confirm"   # 没有新的状态变更
    make_index(cardrepo, [("old", "待确认时的索引", ["待确认"], "old.md")])
    dd("cards", "--tags", "待确认")
    pending = cards_of(cardrepo)
    index.write_text("坏了\n", encoding="utf-8")                  # 待确认的候选也保留，下一步仍是求确认
    code, out = dd("cards", "--tags", "部门")
    assert code == 1 and cards_of(cardrepo) == pending and "cards --use" in last_line(out)


def test_review_03_kb_scan_at_intake_points_to_input_confirmation(dd, repo, booted):
    (booted / "docs").mkdir(exist_ok=True)
    (booted / "docs" / "prd.md").write_text("# prd", encoding="utf-8")
    code, out = dd("kb-scan", "--ref", "docs/prd.md")            # 1b 登记补充文档时就在 intake（没有索引）
    assert code == 0 and "q-add" not in last_line(out) and "phase analyzing" in last_line(out)
    make_index(repo)
    assert dd("init", "--feature", "with-index")[0] == 0
    code, out = dd("kb-scan")                                    # 有索引、还没关联：指向检索
    assert code == 0 and "cards --tags" in last_line(out)
    dd("cards", "--tags", "员工档案")
    code, out = dd("kb-scan")                                    # 候选待确认：仍指向确认
    assert code == 0 and "cards --use" in last_line(out)


def test_review_04_pending_guide_names_candidates_on_resume(dd, cardrepo):
    dd("cards", "--tags", "员工档案")
    for out in (dd("init", "--feature", "hrm-import")[1], dd("phase", "intake")[1]):
        assert "hrm-employee" in last_line(out) and "dd.py status" in last_line(out)


def test_review_05_index_appearing_later_reopens_the_gate(dd, repo):
    assert dd("init", "--feature", "late")[0] == 0               # 还没有索引
    assert dd("cards", "--tags", "员工")[0] == 0
    assert cards_of(repo)["reason"] == "no-index"
    make_index(repo)                                             # 之后知识库才建出来
    out = refused(dd, "phase", "analyzing")
    assert "cards --tags" in last_line(out) and "cards --tags" in last_line(dd("status")[1])
    assert "现在索引可用了" in status_lines(dd)[0]            # status 把「当时没有、现在有了」说清楚
    assert dd("cards", "--tags", "登录")[0] == 0                 # 真查过一次：零命中就放行
    assert dd("phase", "analyzing")[0] == 0


def test_review_06_status_states_the_real_reason(dd, cardrepo):
    dd("cards", "--none", "--because", "不要")                    # 没检索过就 --none
    assert "确认无关联" in status_lines(dd)[0] and "零命中" not in status_lines(dd)[0]
    dd("cards", "--tags", "登录")                                 # 真查过、没命中
    assert "零命中" in status_lines(dd)[0]


def test_review_06b_no_index_and_unusable_index_reasons(dd, repo, booted):
    assert dd("cards", "--tags", "员工")[0] == 0                 # booted：没有索引
    assert cards_of(booted)["reason"] == "no-index"
    assert "目标库没有知识卡索引" in status_lines(dd)[0]
    make_index(repo, raw="坏了\n")                               # 同一个库：索引读不出（另起一个特性）
    assert dd("init", "--feature", "broken")[0] == 0
    assert dd("cards", "--tags", "员工")[0] == 0
    assert cards_of(repo)["reason"] == "index-unusable"
    assert "索引读不出" in status_lines(dd)[0]


def test_review_07_tags_are_cleaned_the_same_way_without_index(dd, booted):
    code, out = dd("cards", "--tags", "人,人,员工")
    assert code == 0 and cards_of(booted)["tags"] == ["员工"]
    assert "--tags 里没有够 2 个字" in refused(dd, "cards", "--tags", "人")   # 与有索引时同一套校验（别带不存在的 --feature：那验的是「台账不存在」）


def test_review_08_use_error_names_the_real_problem_and_caps_options(dd, booted, repo):
    assert "没有可选的卡片" in refused(dd, "cards", "--use", "x", "--because", "b")
    make_index(repo, [(f"c{i:02d}", f"卡{i}", ["共通"], f"c{i:02d}.md") for i in range(25)])
    assert dd("init", "--feature", "many")[0] == 0
    assert dd("cards", "--feature", "many", "--tags", "共通")[0] == 1
    out = refused(dd, "cards", "--feature", "many", "--use", "nope", "--because", "b")
    head, tail = out.split("等 25 张")
    assert "nope" in head and "c24" not in head and "c00" in head


def test_review_09_every_edge_into_analyzing_checks_pending_candidates(dd, cardrepo):
    dd("cards", "--none", "--because", "先不要")
    assert dd("phase", "analyzing")[0] == 0
    assert dd("phase", "grilling")[0] == 0
    assert dd("cards", "--tags", "员工档案")[0] == 1             # 回流时重查：已确认被清空，候选待确认
    assert "hrm-employee" in refused(dd, "phase", "analyzing")
    dd("cards", "--use", "hrm-employee", "--because", "确认")
    assert dd("phase", "analyzing")[0] == 0


def test_review_09b_old_ledger_without_cards_is_not_gated_on_back_edge(dd, grilling):
    """回流边只查「候选没确认」：没做过关联的旧台账（哪怕仓库有索引）不被强制补做。"""
    make_index(grilling)
    assert "cards" not in read_ledger(grilling)["kb"]
    assert dd("phase", "analyzing")[0] == 0


def test_review_10_init_handles_header_only_index(dd, repo):
    make_index(repo, raw="| 卡片 | 标题 | 标签 | 位置 |\n|---|---|---|---|\n")
    code, out = dd("init", "--feature", "f")
    assert code == 0 and "（）" not in out and "没有可用的卡片行" in out


def test_review_05b_reason_is_validated(dd, booted):
    base = read_ledger(booted)
    base["kb"]["cards"] = {"status": "none", "reason": "because", "tags": [], "candidates": [], "confirmed": []}
    assert set(cards_mod.REASON_TEXT) == set(CARD_REASONS)        # status 的说法与合法值同步
    assert [e.split(" ")[0] for e in ddmod.validate_ledger(base)] == ["kb.cards.reason"]
    base["kb"]["cards"]["reason"] = "zero-hit"
    assert not ddmod.validate_ledger(base)


# ---------- 2026-12-05 第二轮 max 复审回修（docs/code-review/2026-12-05-second-review-max.md） ----------

def test_review2_01_zero_hit_requery_keeps_pending_candidates(dd, cardrepo):
    assert dd("cards", "--tags", "员工档案")[0] == 1
    before = cards_of(cardrepo)
    code, out = dd("cards", "--tags", "新词甲,新词乙")             # 换一组不相关的 tag：零命中
    assert code == 1 and cards_of(cardrepo) == before             # 待确认的候选原样保留，不是记成无关联
    assert "原样保留" in out and "词表" in out and "cards --use" in last_line(out)
    assert "hrm-employee" in refused(dd, "phase", "analyzing")    # 第一轮候选没经用户确认，关卡不放行
    assert read_ledger(cardrepo)["history"][-1]["detail"] == "tags=员工档案 candidates=1"   # 没有状态变更
    assert dd("cards", "--none", "--because", "都不要")[0] == 0     # 清除只能经用户确认
    assert cards_of(cardrepo)["status"] == "none" and dd("phase", "analyzing")[0] == 0
    assert dd("phase", "grilling")[0] == 0                         # 回流边同理
    assert dd("cards", "--tags", "员工档案")[0] == 1 and dd("cards", "--tags", "新词甲")[0] == 1
    assert cards_of(cardrepo)["status"] == "pending"
    assert refused(dd, "phase", "analyzing")


def test_review2_02_intake_rejections_give_the_executable_next_step(dd, cardrepo):
    """intake 下被拒的 q-add / confirm / reopen 不再指路 phase analyzing（有索引时它自己就会被关卡拒）：
    指引与 status 的 next_step 同源，照着做不会连着两条都被拒。"""
    q_add = ("q-add", "--dimension", "goal", "--title", "t", "--body", "b", "--recommendation", "r")

    def same_as_status(*args):
        assert last_line(refused(dd, *args)) == last_line(dd("status")[1]), args

    same_as_status(*q_add)                                       # 有索引、还没做关联
    same_as_status("confirm", "--doc", "analysis", "--because", "x")
    same_as_status("reopen", "--reason", "x")
    assert "cards --tags" in last_line(dd("status")[1])
    dd("cards", "--tags", "员工档案")
    same_as_status(*q_add)                                       # 候选待确认
    assert "cards --use" in last_line(dd("status")[1])
    dd("cards", "--none", "--because", "不要")
    same_as_status("reopen", "--reason", "x")                    # 关卡已过：指向输入物确认
    assert "phase analyzing" in last_line(dd("status")[1])


def test_review2_03_nul_link_is_a_skipped_row_not_a_crash(dd, repo):
    make_index(repo, raw="| 卡片 | 标题 | 标签 | 位置 |\n|---|---|---|---|\n"
                "| `evil` | 坏链 | 人事 | [x](a%00b.md) |\n")
    code, out = dd("init", "--feature", "nul")                   # 手改的索引：按坏行跳过并提醒，不裸崩
    assert code == 0 and "1 行的卡片文件不存在" in out
    assert dd("cards", "--tags", "人事")[0] == 0 and dd("status")[0] == 0
    assert cards_of(repo)["reason"] == "index-unusable"


def test_review2_06_status_shows_what_each_candidate_hit(dd, cardrepo):
    dd("cards", "--tags", "员工档案,人事")
    out = dd("status")[1]
    line = next(l for l in out.splitlines() if l.startswith("  · hrm-employee"))   # 指引让人来 status 看命中 tag
    assert "人事=人事" in line and "员工档案=员工档案" in line


def test_review2_07_use_accepts_the_backticked_id_spelling(dd, cardrepo):
    code, out = dd("cards", "--use", "`hrm-employee`", "--because", "确认")   # 索引里的 id 就是这种写法
    assert code == 0 and [e["id"] for e in cards_of(cardrepo)["confirmed"]] == ["hrm-employee"]


def test_review2_08_tags_are_deduped_after_normalization(dd, cardrepo):
    code, out = dd("cards", "--tags", "Feign,feign")              # 归一化后是同一个 tag
    assert code == 1 and cards_of(cardrepo)["tags"] == ["Feign"]
    assert "命中 tag（1/1）" in out and "未命中" not in out       # 不把第二个变体报成「未命中」


def test_review2_09_status_tells_unusable_index_from_no_index(dd, repo, booted):
    assert dd("cards", "--tags", "员工")[0] == 0                  # 没索引时查过一次
    cards_dir = repo / "knowledge" / "cards"
    cards_dir.mkdir(parents=True)
    (cards_dir / "index.md").write_bytes(b"\xff\xfe\x00bad")       # 之后索引建出来了，却读不出
    line = status_lines(dd)[0]
    assert "现在索引在但不可用" in line and "读不出" in line and "kw.py cards --write" in line
    assert dd("phase", "analyzing")[0] == 0                       # 读不出仍然不拦


def test_review2_10_status_stops_pointing_at_cards_once_done(dd, repo):
    assert dd("init", "--feature", "f")[0] == 0
    assert dd("cards", "--tags", "员工")[0] == 0                  # 没索引时记了 no-index
    led = read_ledger(repo)
    led["phase"] = "done"                                         # 跑完之后知识库才建出索引
    write_ledger(repo, led)
    make_index(repo)
    line = status_lines(dd)[0]
    assert "现在索引可用了" in line and "cards --tags" not in line and "reopen" in line
    del led["kb"]["cards"]                                        # 没做过关联的台账同理
    write_ledger(repo, led)
    line = status_lines(dd)[0]
    assert "未检索" in line and "cards --tags" not in line and "reopen" in line


def test_review2_11_intake_guide_has_a_single_source():
    """intake 的指引只出自 cards.intake_guide：PHASE_GUIDE 里不留一份永远到不了的 intake 文案。"""
    assert set(ledger_mod.PHASE_GUIDE) == set(ledger_mod.PHASES) - {"intake"}


def test_review2_12_truncated_table_is_reported(dd, repo):
    lines = ["| 卡片 | 标题 | 标签 | 位置 |", "|---|---|---|---|"]
    for cid, title, tags, rel in REAL:
        lines.append(f"| `{cid}` | {title} | " + "、".join(tags) + f" | [{rel}]({rel}) |")
    lines[3] = lines[3][1:]                                      # 第二张卡的行丢了行首 |
    make_index(repo, raw="\n".join(lines) + "\n")
    code, out = dd("init", "--feature", "trunc")                 # 其后的卡都读不到：要说，不能静默
    assert code == 0 and "1 张卡" in out and "丢了行首" in out
