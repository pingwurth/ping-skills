"""提交物校验器(进程内): 八种提交的形状规则、全有或全无、盘点与起草的交代规则、落账后的去向。"""

from __future__ import annotations

import pytest

from fbf import config, submits
from driver import ANCHOR, BRIEF, HELPER
from fbf.models import State


def _state(driver, phase="chain") -> State:
    st = State()
    st.run_id = "fbf-test"
    st.phase = phase
    st.repo = {"root": str(driver.repo)}
    st.anchor = {"file": ANCHOR, "line": 13, "name": "calculateTotal", "qualifier": "OrderService",
                 "range": {"start": 13, "end": 23}}
    st.chain = {"tech": [], "files": {}, "summary": "", "nodes": [], "edges": []}
    st.stack = {"declared": [{"name": "spring-boot-starter-web"}, {"name": "mybatis-plus-boot-starter"},
                             {"name": "spring-boot-starter-test"}, {"name": "lodash"}], "items": [], "ignored": []}
    st.knowledge = {"checklist": [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}],
                    "pitfalls": [{"id": "p-spring", "title": "S", "tech": ["spring-boot"]},
                                 {"id": "p-java", "title": "J", "tech": ["java"]}],
                    "selected": [], "uncovered": [], "proposals": [], "drafted": False}
    return st


def _check(summary="问题一", **extra):
    return {"status": "found", "examined": [{"where": f"{ANCHOR}:19", "note": "n"}],
            "candidates": [{"file": ANCHOR, "line": 19, "summary": summary,
                            "failure_scenario": "prices=[10] → 500", "evidence": "total = total.divide(x);",
                            "confidence": 0.8, "severity": "P1", "category": "data", **extra}],
            "tech": [], "files_add": []}


def _errors(driver, kind, data, phase, ctx=None):
    return submits.validate(_state(driver, phase), kind, data, driver.repo, ctx or {})


def _apply(driver, kind, data, phase, ctx=None):
    st = _state(driver, phase)
    note = submits.apply(st, kind, data, driver.repo, ctx or {})
    return st, note


# ---- 读文件 ----
def test_提交文件容忍代码围栏_坏JSON报错(tmp_path):
    good = tmp_path / "a.json"
    good.write_text("```json\n{\"status\": \"clean\"}\n```\n", encoding="utf-8")
    assert submits.load_submission(good, "check") == {"status": "clean"}
    good.write_text("{not json", encoding="utf-8")
    with pytest.raises(submits.SubmissionError):
        submits.load_submission(good, "check")
    with pytest.raises(submits.SubmissionError, match="读取失败"):
        submits.load_submission(tmp_path / "missing.json", "check")
    good.write_text("  ## 函数做什么\n正文\n", encoding="utf-8")
    assert submits.load_submission(good, "brief") == "## 函数做什么\n正文"


# ---- chain ----
def _chain():
    return {"anchor_range": {"start": 13, "end": 23}, "summary": "入口 → 本函数 → 被调方",
            "nodes": [{"label": "svc", "file": ANCHOR, "line": 13, "role": "anchor"},
                      {"label": "helper", "file": HELPER, "line": 6, "role": "callee", "depth": 1, "note": "判负"}],
            "edges": [{"from": "svc", "to": "helper"}], "depth_limited": [], "unresolved": [],
            "tech": [{"name": "hutool", "where": "x:1"}]}


def test_chain_校验(driver):
    assert _errors(driver, "chain", _chain(), "chain") == []
    bad = _chain()
    bad["anchor_range"] = {"start": 15, "end": 23}                  # 没包住声明行
    bad["nodes"] = [dict(bad["nodes"][1])]
    bad["edges"] = [{"from": "svc", "to": "nobody"}]
    bad["summary"] = ""
    errs = _errors(driver, "chain", bad, "chain")
    joined = "\n".join(errs)
    assert "必须包住锚点行 13" in joined and "summary 必须是非空字符串" in joined
    assert "role=anchor" in joined and "nodes 里没有的 label" in joined
    bad = _chain()
    bad["anchor_range"]["end"] = 16                           # 收尾行缩进比声明行深
    assert "缩进" in "\n".join(_errors(driver, "chain", bad, "chain"))
    bad = _chain()
    bad["nodes"][1]["file"] = "no/such/File.java"
    assert "不存在" in "\n".join(_errors(driver, "chain", bad, "chain"))


def test_chain_函数体范围_花括号语言看收尾行_无花括号语言看其后一行(driver):
    from fbf import chain
    py, ts = "src/main/python/discount.py", "src/main/ts/pricing.ts"

    def check(file, name, start, end):
        st = State()
        st.anchor = {"file": file, "line": start, "name": name}
        data = {"anchor_range": {"start": start, "end": end}, "summary": "s",
                "nodes": [{"label": "a", "file": file, "line": start, "role": "anchor"}], "edges": []}
        return "\n".join(chain.validate_chain(st, data, driver.repo))

    assert check(py, "apply_discount", 1, 3) == ""                    # Python 函数体每行都比 def 缩进深: 合法
    assert "没有到函数体结束" in check(py, "apply_discount", 1, 2)     # 只圈到 docstring, 后面还是函数体
    assert check(ts, "applyDiscount", 1, 3) == ""                     # TS 停在收尾花括号
    assert "收尾花括号" in check(ts, "applyDiscount", 1, 2)            # 停在函数体中间


def test_chain_落账冻结文件清单(driver):
    st, note = _apply(driver, "chain", _chain(), "chain")
    assert st.phase == "checklist" and "2 个节点" in note
    assert set(st.chain["files"]) == {ANCHOR, HELPER}
    info = st.chain["files"][HELPER]
    assert info["roles"] == ["callee"] and len(info["sha256"]) == 64 and info["reason"] == "判负"
    assert st.anchor["range"] == {"start": 13, "end": 23} and st.chain["tech"][0]["name"] == "hutool"


# ---- check ----
def test_check_状态与候选数要对得上(driver):
    assert _errors(driver, "check", _check(), "checklist") == []
    bad = _check()
    bad["status"] = "maybe"
    errs = "\n".join(_errors(driver, "check", bad, "checklist"))
    assert "status 必须是 found/clean/agent_failed" in errs
    assert "candidates 必须为空数组" in "\n".join(_errors(driver, "check", {**_check(), "status": "clean"}, "checklist"))
    assert "至少要有一条候选" in "\n".join(_errors(
        driver, "check", {"status": "found", "examined": [{"where": "a:1"}], "candidates": []}, "checklist"))
    assert "note" in "\n".join(_errors(driver, "check", {**_check(), "status": "agent_failed"}, "checklist"))
    assert "examined 不能为空" in "\n".join(_errors(driver, "check", {**_check(), "examined": []}, "checklist"))
    many = _check()
    many["candidates"] = [dict(many["candidates"][0], summary=f"问题 {i}") for i in range(9)]
    assert "超上限 8" in "\n".join(_errors(driver, "check", many, "checklist"))


def test_check_候选字段逐项校验(driver):
    for field, value, word in [("file", "no/pe.java", "不存在"), ("line", 0, "line 必须"),
                               ("line", 10 ** 6, "line 必须"), ("summary", "", "summary 必须"),
                               ("failure_scenario", " ", "failure_scenario 必须非空"),
                               ("evidence", "", "evidence 必须非空"), ("confidence", 1.5, "confidence 必须"),
                               ("severity", "P9", "severity 必须"), ("category", "correctness", "category 必须")]:
        errs = "\n".join(_errors(driver, "check", _check(**{field: value}), "checklist"))
        assert word in errs, (field, value, errs)


def test_check_技术线索与追加文件(driver):
    bad = _check()
    bad["tech"] = ["redis"]
    bad["files_add"] = [{"file": HELPER}, {"file": "nope.java", "reason": "r"}, {"file": HELPER, "reason": ""}]
    errs = "\n".join(_errors(driver, "check", bad, "checklist"))
    assert "tech[0] 必须是 {name, where}" in errs and "reason 必填" in errs and "不存在" in errs
    st, _ = _apply(driver, "check", {**_check(), "tech": [{"name": "Redis", "where": "x:1"}],
                                     "files_add": [{"file": HELPER, "reason": "判负"}]}, "checklist",
                   {"round": "checklist", "item": "a"})
    assert HELPER in st.chain["files"] and st.chain["tech"] == [{"name": "Redis", "where": "x:1"}]
    assert st.coverage["checklist"]["a"]["fresh"] == 1 and st.cursor["item_index"] == 1


def test_check_最后一项之后换相位(driver):
    st = _state(driver, "checklist")
    st.cursor["item_index"] = 1                                     # 已经做完第一条, 现在是最后一条
    submits.apply(st, "check", _check(), driver.repo, {"round": "checklist", "item": "b"})
    assert st.phase == "stack" and st.cursor["item_index"] == 2
    st = _state(driver, "pitfalls")
    st.knowledge["selected"] = ["p-java"]
    submits.apply(st, "check", _check(), driver.repo, {"round": "pitfalls", "item": "p-java"})
    assert st.phase == "brief" and st.coverage["pitfalls"]["p-java"]["fresh"] == 1


# ---- stack ----
def _stack():
    return {"items": [{"name": "spring-boot", "kind": "framework", "usage": "used", "evidence": "x:1",
                       "aliases": ["org.springframework.boot:spring-boot-starter-web"]},
                      {"name": "mybatis-plus", "kind": "orm", "usage": "declared"},
                      {"name": "java", "kind": "language", "usage": "used", "evidence": "x:1"}],
            "ignored": [{"name": "spring-boot-starter-test", "reason": "测试专用"},
                        {"name": "lodash", "reason": "前端脚本"}]}


def test_stack_声明的依赖与技术线索逐条交代(driver):
    assert _errors(driver, "stack", _stack(), "stack") == []
    bad = _stack()
    bad["ignored"] = []
    errs = "\n".join(_errors(driver, "stack", bad, "stack"))
    assert "lodash" in errs and "spring-boot-starter-test" not in errs      # 前缀对得上的技术名已交代 starter
    bad = _stack()
    bad["items"][2]["evidence"] = ""
    errs = "\n".join(_errors(driver, "stack", bad, "stack"))
    assert "evidence 必填" in errs
    bad["items"].append({"name": "spring-boot", "kind": "framework", "usage": "used", "evidence": "x:2"})
    assert "重复" in "\n".join(_errors(driver, "stack", bad, "stack"))
    assert "usage 必须是 used 或 declared" in "\n".join(_errors(
        driver, "stack", {**_stack(), "items": [dict(_stack()["items"][0], usage="maybe")]}, "stack"))


def test_stack_技术线索也要交代(driver):
    st = _state(driver, "stack")
    st.chain["tech"] = [{"name": "hutool", "where": "x:1"}]
    errs = "\n".join(submits.validate(st, "stack", _stack(), driver.repo, {}))
    assert "技术线索没有逐条交代" in errs and "hutool" in errs
    data = _stack()
    data["items"].append({"name": "hutool", "kind": "util", "usage": "used", "evidence": "x:9"})
    assert submits.validate(st, "stack", data, driver.repo, {}) == []
    picky = {**data, "items": [dict(item, aliases=[]) for item in data["items"]]}
    assert "mybatis-plus-boot-starter" not in "\n".join(submits.validate(st, "stack", picky, driver.repo, {}))
    picky["items"][1]["name"] = "mp"
    assert "mybatis-plus-boot-starter" in "\n".join(submits.validate(st, "stack", picky, driver.repo, {}))
    picky["items"][1]["aliases"] = ["mybatis-plus-boot-starter"]
    assert submits.validate(st, "stack", picky, driver.repo, {}) == []   # 别名对上也算交代
    submits.apply(st, "stack", data, driver.repo, {})
    assert st.phase == "draft-pitfalls"                       # hutool 没有条目 → 先起草
    assert st.knowledge["selected"] == ["p-spring", "p-java"] and st.knowledge["uncovered"] == ["hutool"]


def test_stack_之后的去向(driver):
    data = _stack()
    st, _ = _apply(driver, "stack", data, "stack")
    assert st.phase == "pitfalls" and st.knowledge["selected"] == ["p-spring", "p-java"]
    st, _ = _apply(driver, "stack", {**data, "items": [data["items"][1]]}, "stack")
    assert st.phase == "brief" and st.coverage["pitfalls_note"]        # 只声明没用到 → 第二轮跳过


# ---- pitfalls 起草 ----
def _draft(pid="hutool-x"):
    return {"items": [{"id": pid, "tech": ["Hutool"], "title": "t", "pitfall": "p", "check": ["c1", "c2", "c3"],
                        "category": "logic", "source": "s"}]}


def _with_uncovered(driver) -> State:
    st = _state(driver, "draft-pitfalls")
    st.stack["items"] = [{"name": "java", "usage": "used", "evidence": "x"},
                         {"name": "hutool", "usage": "used", "evidence": "x"}]
    submits.refresh_selection(st)
    return st


def test_起草_只给无条目的技术_id不重复_可以交空(driver):
    st = _with_uncovered(driver)
    assert st.knowledge["uncovered"] == ["hutool"]
    assert submits.validate(st, "pitfalls", _draft(), driver.repo, {}) == []
    assert submits.validate(st, "pitfalls", {"items": []}, driver.repo, {}) == []
    assert "与已有条目重复" in "\n".join(submits.validate(st, "pitfalls", _draft("p-java"), driver.repo, {}))
    other = _draft()
    other["items"][0]["tech"] = ["java"]
    assert "只给列出的无条目技术起草" in "\n".join(submits.validate(st, "pitfalls", other, driver.repo, {}))
    submits.apply(st, "pitfalls", _draft(), driver.repo, {})
    assert st.phase == "pitfalls" and st.knowledge["drafted"] is True
    assert st.knowledge["selected"] == ["p-java", "hutool-x"]
    proposal = st.knowledge["proposals"][0]
    assert proposal["for"] == "pitfalls" and proposal["entry"]["status"] == "proposed"
    assert [e["id"] for e in submits.selected_entries(st)] == ["p-java", "hutool-x"]
    assert st.knowledge["uncovered"] == []                    # 起草后不再无条目


def test_起草交空_也进第二轮(driver):
    st = _with_uncovered(driver)
    submits.apply(st, "pitfalls", {"items": []}, driver.repo, {})
    assert st.phase == "pitfalls" and st.knowledge["uncovered"] == ["hutool"] and st.knowledge["proposals"] == []


# ---- brief ----
def test_brief_五节固定_定向检查至少三条(driver):
    assert _errors(driver, "brief", BRIEF, "brief") == []
    errs = "\n".join(_errors(driver, "brief", BRIEF.replace("## 红线", "## 红线与约束"), "brief"))
    assert "恰好五个二级标题" in errs and "## 函数做什么 / ## 声明与怀疑" in errs
    assert "至少 3 条" in "\n".join(_errors(driver, "brief", BRIEF.replace(
        "- count 的并发安全\n", ""), "brief"))
    assert "一节为空" in "\n".join(_errors(driver, "brief", BRIEF.replace("未找到。", ""), "brief"))
    st, note = _apply(driver, "brief", BRIEF, "brief")
    assert st.phase == "sweep" and st.cursor["round"] == 1 and st.brief["text"] == BRIEF and "简报" in note


# ---- candidates ----
def test_candidates_角度对不上就拒_最后一个角度后排全部新候选(driver):
    angle = _check("终审新发现的计数丢失", severity="P0", category="concurrency")
    assert "angle 必须是 'T'" in "\n".join(_errors(driver, "candidates", {"angle": "A", **angle}, "sweep", {"angle": "T"}))
    st = _state(driver, "sweep")
    earlier = _check("第一轮早就找到的空值")
    submits.apply(st, "check", earlier, driver.repo, {"round": "checklist", "item": "a"})
    st.phase, st.cursor["item_index"] = "sweep", 6               # 最后一个角度 T
    submits.apply(st, "candidates", {"angle": "T", **angle}, driver.repo, {"angle": "T"})
    assert st.phase == "verify" and [c["id"] for c in st.candidates] == ["c001", "c002"]
    units = st.cursor["verify_units"]
    assert [u["key"] for u in units] == [f"h-c{i:03d}-{lens}" for i in (1, 2) for lens in config.LENSES]
    assert units[0]["ids"] == ["c001"]                           # 第一轮的候选也进验证
    st = _state(driver, "gap")
    st.cursor["round"] = 3
    submits.apply(st, "candidates", {"angle": "GAP", "status": "clean", "examined": [{"where": "a:1"}], "candidates": []},
                  driver.repo, {"angle": "GAP"})
    assert st.phase == "verify" and st.coverage["final"]["GAP-3"]["status"] == "clean"


# ---- verdicts ----
def _with_unit(driver):
    st = _state(driver, "verify")
    st.candidates = [{"id": "c001", "file": ANCHOR, "line": 19, "summary": "问题一", "failure_scenario": "s",
                      "evidence": "e", "confidence": 0.9, "severity": "P2", "category": "data"},
                     {"id": "c002", "file": ANCHOR, "line": 20, "summary": "完全不同的另一件事", "failure_scenario": "s",
                      "evidence": "e", "confidence": 0.9, "severity": "P2", "category": "logic"}]
    st.cursor["verify_units"] = [{"key": "b-001", "ids": ["c001", "c002"], "lens": "correctness", "done": False, "failed": False},
                                 {"key": "b-002", "ids": ["c009"], "lens": "correctness", "done": False, "failed": False}]
    st.cursor["pending_verify"] = [{"id": "c001", "lenses": ["correctness"]}, {"id": "c002", "lenses": ["correctness"]}]
    return st


def _votes():
    return {"unit": "b-001", "votes": [
        {"id": "c001", "lens": "correctness", "verdict": "CONFIRMED", "evidence": "line", "severity": "P2"},
        {"id": "c002", "lens": "correctness", "verdict": "REFUTED", "evidence": "line", "severity": "P2"}]}


def test_verdicts_每条恰一票_视角与单元要对(driver):
    st = _with_unit(driver)
    assert submits.validate(st, "verdicts", _votes(), driver.repo, {}) == []
    bad = _votes()
    bad["votes"] = bad["votes"][:1]
    assert "没有票" in "\n".join(submits.validate(st, "verdicts", bad, driver.repo, {}))
    bad = _votes()
    bad["votes"][1]["id"] = "c001"
    assert "重复" in "\n".join(submits.validate(st, "verdicts", bad, driver.repo, {}))
    bad = _votes()
    bad["votes"][0]["lens"] = "security"
    assert "lens 必须是 correctness" in "\n".join(submits.validate(st, "verdicts", bad, driver.repo, {}))
    bad = _votes()
    bad["votes"][0]["evidence"] = ""
    assert "evidence 必须非空" in "\n".join(submits.validate(st, "verdicts", bad, driver.repo, {}))
    bad["unit"] = "b-999"
    assert "不是本运行的验证单元" in "\n".join(submits.validate(st, "verdicts", bad, driver.repo, {}))
    bad["unit"] = "b-002"                                        # 不是当前待办的单元
    assert "不是当前待办的" in "\n".join(submits.validate(st, "verdicts", bad, driver.repo, {}))


def test_verdicts_落账_子代理失败(driver):
    st = _with_unit(driver)
    submits.apply(st, "verdicts", _votes(), driver.repo, {})
    assert [c["verdict"] for c in st.candidates] == ["CONFIRMED", "REFUTED"] and st.cursor["pending_verify"] == []
    failed = {"unit": "b-002", "status": "agent_failed", "note": "超时", "votes": []}
    st.candidates.append(dict(st.candidates[0], id="c009"))
    assert submits.validate(st, "verdicts", {**failed, "votes": _votes()["votes"][:1]}, driver.repo, {})
    submits.apply(st, "verdicts", failed, driver.repo, {})
    assert st.cursor["verify_units"][1]["failed"] is True and st.accounting["agents_failed"] == 1


# ---- details ----
def _details(new=None):
    return {"details": [{"id": "c001", "title": "费率构造用了 double", "fix": "改用 BigDecimal.valueOf"}],
            "summary_bullets": ["一", "二", "三"], "open_questions": [], "residual_risks": ["没跑并发"],
            "testing_gaps": [], "new_knowledge": new or []}


def _verified(driver) -> State:
    st = _state(driver, "details")
    st.candidates = [{"id": "c001", "file": ANCHOR, "line": 19, "summary": "s", "failure_scenario": "f",
                      "evidence": "e", "confidence": 0.9, "severity": "P1", "category": "data", "kept": True,
                      "sources": [{"round": "final", "item": "D"}]},
                     {"id": "c002", "file": ANCHOR, "line": 20, "summary": "s2", "failure_scenario": "f",
                      "evidence": "e", "confidence": 0.2, "severity": "P1", "category": "data", "kept": False,
                      "drop_reason": "below_floor", "sources": [{"round": "checklist", "item": "a"}]}]
    return st


def test_details_每条成立缺陷都要有标题和修法(driver):
    st = _verified(driver)
    assert submits.validate(st, "details", _details(), driver.repo, {}) == []
    assert "没有补标题和修法: ['c001']" in "\n".join(submits.validate(
        st, "details", {**_details(), "details": []}, driver.repo, {}))
    assert "c002" in "\n".join(submits.validate(
        st, "details", {**_details(), "details": _details()["details"] + [{"id": "c002", "title": "t", "fix": "f"}]},
        driver.repo, {}))
    assert "3 到 5 条" in "\n".join(submits.validate(
        st, "details", {**_details(), "summary_bullets": ["一"]}, driver.repo, {}))


def test_details_知识草案_形状_重复id_落账去向(driver):
    st = _verified(driver)
    entry = {"id": "rate-construction", "title": "t", "statement": "s", "how": ["h"], "category": "data", "source": "x"}
    new = [{"for": "checklist", "entry": entry}]
    assert submits.validate(st, "details", _details(new), driver.repo, {}) == []
    assert "for" in "\n".join(submits.validate(st, "details", _details([{"entry": entry}]), driver.repo, {}))
    dup = _details([{"for": "pitfalls", "entry": {"id": "p-java", "title": "t", "pitfall": "p", "check": ["c", "d", "e"],
                                                  "category": "logic", "source": "s", "tech": ["java"]}}])
    assert "与已有条目重复: p-java" in "\n".join(submits.validate(st, "details", dup, driver.repo, {}))
    submits.apply(st, "details", _details(new), driver.repo, {})
    assert st.phase == "knowledge" and st.candidates[0]["title"] == "费率构造用了 double"
    assert st.knowledge["gap_findings"] == ["c001"]                 # 只被终审找到
    assert st.report["details"]["residual_risks"] == ["没跑并发"]
    st = _verified(driver)
    submits.apply(st, "details", _details(), driver.repo, {})
    assert st.phase == "report" and st.knowledge["proposals"] == []   # 没有提议就直接出报告


# ---- 实跑回修: 子代理交回的字段类型; 核查位置条数; 简报结构 ----
def test_chain_节点与边的字段类型逐项校验_标签和端点去空白(driver):
    bad = _chain()
    bad["nodes"][1].update(note=["不是字符串"], depth="1")
    bad["edges"][0]["kind"] = "x" * 41
    joined = "\n".join(_errors(driver, "chain", bad, "chain"))
    assert "nodes[1].note 必须是不超过 600 字的字符串" in joined
    assert "nodes[1].depth 必须是 0 到 20 的整数" in joined
    assert "edges[0].kind 必须是不超过 40 字的非空字符串" in joined
    bad = _chain()
    bad["nodes"][1]["depth"] = 21
    bad["edges"][0]["kind"] = "   "
    joined = "\n".join(_errors(driver, "chain", bad, "chain"))
    assert "depth 必须是" in joined and "kind 必须是" in joined
    data = _chain()                      # 标签与端点带空白: 按去空白后比对, 落账存去空白后的
    data["nodes"][0]["label"] = " svc "
    data["edges"][0].update({"from": " svc ", "to": " helper ", "kind": " call "})
    assert _errors(driver, "chain", data, "chain") == []
    st, _ = _apply(driver, "chain", data, "chain")
    assert [n["label"] for n in st.chain["nodes"]] == ["svc", "helper"]
    assert st.chain["edges"] == [{"from": "svc", "to": "helper", "kind": "call"}]


def test_check_核查位置条数多也收下_只防失控(driver):
    def errors(n):
        examined = [{"where": f"{ANCHOR}:{i}", "note": "逐行看过"} for i in range(1, n + 1)]
        return "\n".join(_errors(driver, "check", {"status": "clean", "candidates": [], "examined": examined},
                                 "checklist"))
    assert errors(28) == "" and errors(config.MAX_EXAMINED) == ""     # 实跑的子代理一次交回 28 个位置
    assert f"超上限 {config.MAX_EXAMINED}" in errors(config.MAX_EXAMINED + 1)


def test_brief_围栏没闭合与一级标题拒收(driver):
    fenced = BRIEF + "\n\n```java\ntotal.divide(x);\n```\n"
    assert _errors(driver, "brief", fenced, "brief") == []
    odd = BRIEF + "\n\n```\n~~~text\n"                  # 按行数数是偶数; 波浪线闭合不了反引号围栏
    assert "围栏没有成对闭合" in "\n".join(_errors(driver, "brief", odd, "brief"))
    nested = BRIEF + "\n\n````\n```\n````\n"            # 按行数数是奇数; 短围栏闭合不了长围栏, 其实是闭合的
    assert "围栏" not in "\n".join(_errors(driver, "brief", nested, "brief"))
    assert "一级标题" in "\n".join(_errors(driver, "brief", fenced + "\n# 另起一个标题\n", "brief"))


def test_brief_围栏里的井号注释不算标题(driver):
    code = "\n\n```python\n# 初始化\n## 分段注释\nx = 1\n```\n"
    brief = BRIEF.replace("计算合计。", "计算合计。" + code)
    assert _errors(driver, "brief", brief, "brief") == []       # 此前按行首 ## 切节、按行首 # 拒一级标题
    st, _ = _apply(driver, "brief", brief, "brief")
    assert st.brief["text"] == brief
