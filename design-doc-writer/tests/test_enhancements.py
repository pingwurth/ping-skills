"""本次增强与缺陷回修回归测试：
- reopen 审计重开（done 终态修订 + confirmed manifest 解锁 + 连锁降级）
- q-answer --drop 裁剪问题（不阻塞下游与门禁）与 --batch 原子批量
- 多特性按 feature 隔离台账 + 旧 ledger.json 向后兼容 + 路径穿越防线
- --mode single 轻量化单文档模式端到端
- frontier 单轮题量软上限提醒
- KB_SOURCES 补齐 knowledge/ 与 openwiki/
- 统一围栏解析（嵌套围栏不误报）+ 非 mermaid 超长代码块 WARN
- detect_standards_docs 扫描 docs/ 直接子目录并跳过 design/adr 产出目录
"""
from __future__ import annotations

import json

import dd as ddmod
from conftest import enter_design_doc, make_analysis, make_design, read_ledger, write_doc


def _finish_full(dd, grilling):
    assert dd("q-answer", "Q001", "--answer", "最小集")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "异步")[0] == 0
    p_a = write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "分析确认")[0] == 0
    enter_design_doc(dd)
    p_d = write_doc(grilling, make_design(), analysis=False)
    assert dd("confirm", "--doc", "design", "--because", "设计确认")[0] == 0
    assert dd("finish")[0] == 0
    return p_a, p_d


# ---------- 1. reopen 审计重开 ----------

def test_reopen_from_done_unlocks_design_and_refinishes(dd, grilling):
    p_a, p_d = _finish_full(dd, grilling)
    assert read_ledger(grilling)["phase"] == "done"
    assert "状态: Confirmed" in p_d.read_text(encoding="utf-8")

    # done 下省略 --doc 默认重开 design，不触动 analysis
    code, out = dd("reopen", "--reason", "评审打回：补缓存穿透策略")
    assert code == 0, out
    led = read_ledger(grilling)
    assert led["phase"] == "design-doc"
    assert led["docs"]["design"]["status"] == "draft"
    assert led["docs"]["analysis"]["status"] == "confirmed"
    assert "状态: Draft" in p_d.read_text(encoding="utf-8")
    assert "状态: Confirmed" in p_a.read_text(encoding="utf-8")
    assert any(h["event"] == "reopen" and "缓存穿透" in h["detail"] for h in led["history"])

    # 可改 design manifest、重 confirm、重 finish
    assert dd("manifest", "--enable", "cache", "--reason", "补缓存设计")[0] == 0
    assert dd("confirm", "--doc", "design", "--because", "二审通过")[0] == 0
    assert dd("finish")[0] == 0
    assert read_ledger(grilling)["phase"] == "done"


def test_reopen_analysis_cascades_design_and_unlocks_manifest(dd, grilling):
    p_a, p_d = _finish_full(dd, grilling)
    # 锁定提示应指向 reopen 而非死路 phase grilling
    code, out = dd("manifest", "--disable", "glossary", "--reason", "不需要")
    assert code == 2 and "reopen" in out

    # 重开 analysis 连锁把已 confirmed 的 design 降回 draft
    code, out = dd("reopen", "--doc", "analysis", "--reason", "需求范围调整")
    assert code == 0, out
    led = read_ledger(grilling)
    assert led["phase"] == "grilling"
    assert led["docs"]["analysis"]["status"] == "draft"
    assert led["docs"]["design"]["status"] == "draft"
    assert "状态: Draft" in p_a.read_text(encoding="utf-8")
    assert "状态: Draft" in p_d.read_text(encoding="utf-8")
    # 现在 analysis manifest 已解锁可调
    assert dd("manifest", "--disable", "glossary", "--reason", "简单特性")[0] == 0


def test_reopen_guards_intake_and_unconfirmed(dd, booted, grilling):
    assert dd("reopen", "--reason", "r")[0] == 2  # intake 拒绝
    # grilling 且双文档仍 draft → 无需 reopen
    code, out = dd("reopen", "--reason", "r")
    assert code == 2 and "无需 reopen" in out


# ---------- 2. q-answer --drop 裁剪闭环 ----------

def test_q_answer_drop_unblocks_downstream_and_passes_gate(dd, grilling):
    # Q002 依赖 Q001；先给 Q001 分配 ADR 再裁剪，确认 ADR 分配被清除
    assert dd("q-answer", "Q001", "--answer", "异步", "--adr", "--adr-slug", "async")[0] == 0
    code, out = dd("q-answer", "Q001", "--drop", "--reason", "本期裁出范围")
    assert code == 0, out
    led = read_ledger(grilling)
    assert led["questions"][0]["status"] == "dropped"
    assert led["questions"][0]["adr"] is None

    # Q002 不再被 Q001 阻塞，进入 frontier
    code, out = dd("frontier")
    assert code == 1 and "Q002" in out and "被阻塞" not in out
    assert dd("q-answer", "Q002", "--answer", "直接同步")[0] == 0
    assert dd("frontier")[0] == 0

    # dropped 不阻挡 analysis 和 design 门禁
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    enter_design_doc(dd)
    write_doc(grilling, make_design(), analysis=False)
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    code, out = dd("finish")
    assert code == 0 and "dropped 1" in out


def test_q_answer_drop_flag_validation(dd, grilling):
    assert dd("q-answer", "Q001", "--drop")[0] == 2                           # 缺 --reason
    assert dd("q-answer", "Q001", "--drop", "--defer", "--reason", "r")[0] == 2
    assert dd("q-answer", "Q001", "--drop", "--reason", "r", "--adr", "--adr-slug", "x")[0] == 2


# ---------- 3. q-answer --batch 原子批量 ----------

def test_q_answer_batch_atomic_and_adr_numbering(dd, grilling, tmp_path):
    assert dd("q-add", "--dimension", "api", "--title", "版本策略？",
              "--body", "b", "--recommendation", "v1")[0] == 0
    f = tmp_path / "answers.json"
    f.write_text(json.dumps([
        {"id": "Q001", "answer": "最小集", "adr": True, "adr_slug": "scope-min"},
        {"id": "Q002", "answer": "异步任务", "adr": True, "adr_slug": "async-job"},
        {"id": "Q003", "drop": True, "reason": "无版本变更"},
    ], ensure_ascii=False), encoding="utf-8")
    code, out = dd("q-answer", "--batch", f)
    assert code == 0, out
    qs = read_ledger(grilling)["questions"]
    assert qs[0]["status"] == "answered" and qs[0]["adr"]["path"] == "docs/agentspace/design-doc-writer/adr/0001-scope-min.md"
    assert qs[1]["status"] == "answered" and qs[1]["adr"]["path"] == "docs/agentspace/design-doc-writer/adr/0002-async-job.md"
    assert qs[2]["status"] == "dropped"
    assert "0001-scope-min.md" in out and "0002-async-job.md" in out


def test_q_answer_batch_rollback_on_error_and_mutex(dd, grilling, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([
        {"id": "Q001", "answer": "好"},
        {"id": "Q999", "answer": "不存在"},
    ], ensure_ascii=False), encoding="utf-8")
    code, out = dd("q-answer", "--batch", bad)
    assert code == 2 and "Q999" in out
    # 原子回滚：Q001 仍为 open
    assert read_ledger(grilling)["questions"][0]["status"] == "open"
    # 与单题参数互斥
    assert dd("q-answer", "Q001", "--batch", bad)[0] == 2


# ---------- 4. 多特性按 feature 隔离 + 旧 ledger.json 兼容 ----------

def test_multiple_features_isolated_and_switchable(dd, repo):
    assert dd("init", "--feature", "feat-a")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "goal", "--title", "A问题",
              "--body", "b", "--recommendation", "r")[0] == 0

    # 新建 feat-b 不覆盖 feat-a
    assert dd("init", "--feature", "feat-b")[0] == 0
    assert read_ledger(repo)["project"]["feature"] == "feat-b"
    assert read_ledger(repo, "feat-a")["phase"] == "grilling"
    assert len(read_ledger(repo, "feat-a")["questions"]) == 1
    assert len(read_ledger(repo, "feat-b")["questions"]) == 0

    # status 显示其他特性，--feature 可在子命令前后传
    code, out = dd("status")
    assert code == 0 and "feat-b" in out and "feat-a(grilling)" in out
    code, out = dd("status", "--feature", "feat-a")
    assert code == 0 and "feature: feat-a" in out and "phase: grilling" in out
    code, out = dd("--feature", "feat-a", "frontier")
    assert code == 1 and "Q001" in out

    # 再次 init feat-a 进入恢复模式且切换 active
    code, out = dd("init", "--feature", "feat-a")
    assert code == 0 and "恢复模式" in out
    assert read_ledger(repo)["project"]["feature"] == "feat-a"


def test_feature_path_traversal_rejected(dd, booted):
    code, out = dd("status", "--feature", "../evil")
    assert code == 2 and "非法" in out


def test_legacy_ledger_json_compat_and_coexistence(dd, repo):
    """存量单文件 ledger.json 无 active 时可读可写，新建特性不破坏旧台账。"""
    legacy_dir = repo / "docs" / "agentspace" / "design-doc-writer"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_data = {
        "version": ddmod.LEDGER_VERSION,
        "note": "legacy",
        "project": {"feature": "old-feat", "updated_at": "2026-11-10T00:00:00+08:00"},
        "phase": "intake",
        "kb": {"detected": [], "openwiki_mcp": False, "primary": None},
        "questions": [],
        "docs": {
            "analysis": {"path": "docs/design/old-feat/requirements-analysis.md",
                         "status": "draft", "confirmed_at": None, "because": None},
            "design": {"path": "docs/design/old-feat/design.md",
                       "status": "draft", "confirmed_at": None, "because": None},
        },
        "manifest": {"sections": [], "reason": "legacy"},
        "adrs_dir": "docs/adr",
        "history": [],
    }
    leg_path = legacy_dir / "ledger.json"
    leg_path.write_text(json.dumps(legacy_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # 不带 --feature 正常读写旧台账
    code, out = dd("status")
    assert code == 0 and "old-feat" in out
    assert dd("phase", "analyzing")[0] == 0
    assert json.loads(leg_path.read_text(encoding="utf-8"))["phase"] == "analyzing"

    # 新开特性不影响旧 ledger.json，旧特性仍可通过 --feature 访问
    assert dd("init", "--feature", "new-feat")[0] == 0
    assert leg_path.is_file()
    code, out = dd("status", "--feature", "old-feat")
    assert code == 0 and "phase: analyzing" in out


# ---------- 5. --mode single 轻量化单文档模式 ----------

def test_single_doc_mode_end_to_end(dd, repo):
    code, out = dd("init", "--feature", "mini-api", "--mode", "single")
    assert code == 0 and "mode: single" in out
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "api", "--title", "接口路径？",
              "--body", "b", "--recommendation", "POST /v1/x")[0] == 0
    assert dd("q-answer", "Q001", "--answer", "POST /v1/x")[0] == 0

    # frontier 清零直接引导 phase design-doc
    code, out = dd("frontier")
    assert code == 0 and "phase design-doc" in out

    # analysis-doc 与 --doc analysis 被拒绝
    assert dd("phase", "analysis-doc")[0] == 2
    assert dd("check", "--doc", "analysis")[0] == 2
    assert dd("confirm", "--doc", "analysis", "--because", "x")[0] == 2
    assert dd("manifest", "--disable", "glossary", "--reason", "r")[0] == 2

    # grilling 直达 design-doc，无需 analysis confirmed；独立的设计拷问阶段被拒绝
    assert dd("phase", "design-grilling")[0] == 2
    assert dd("phase", "design-doc")[0] == 0
    write_doc(repo, make_design(), analysis=False)
    code, out = dd("check")  # 自动推断 design
    assert code == 0 and "design" in out
    assert dd("confirm", "--doc", "design", "--because", "小方案确认")[0] == 0
    code, out = dd("finish")
    assert code == 0 and "design" in out and "[analysis]" not in out
    assert read_ledger(repo)["phase"] == "done"


# ---------- 6. frontier 单轮题量软上限 ----------

def test_frontier_soft_limit_hint_without_truncation(dd, booted, tmp_path):
    assert dd("phase", "analyzing")[0] == 0
    qs = [{"dimension": "scope", "title": f"问题{i}", "body": "b", "recommendation": "r"}
          for i in range(1, 8)]
    batch = tmp_path / "seven.json"
    batch.write_text(json.dumps(qs, ensure_ascii=False), encoding="utf-8")
    assert dd("q-add", "--batch", batch)[0] == 0
    code, out = dd("frontier")
    assert code == 1
    assert "建议每轮控制在 3~6 题" in out
    for i in range(1, 8):
        assert f"Q{i:03d}" in out  # 全部列出，不强截


# ---------- 7. KB_SOURCES 补齐 knowledge/ & openwiki/ ----------

def test_kb_scan_detects_knowledge_wiki_and_openwiki(dd, booted):
    (booted / "knowledge").mkdir()
    (booted / "knowledge" / "wiki.json").write_text("{}", encoding="utf-8")
    (booted / "openwiki").mkdir()
    (booted / "openwiki" / "index.md").write_text("# ow\n", encoding="utf-8")
    code, out = dd("kb-scan")
    assert code == 0, out
    led = read_ledger(booted)
    assert led["kb"]["primary"] == "knowledge-wiki"
    kinds = [d["kind"] for d in led["kb"]["detected"]]
    assert kinds == ["knowledge-wiki", "openwiki"]


# ---------- 8 & 9. 统一围栏解析 + 非 mermaid 超长代码块 WARN ----------

def test_nested_fences_do_not_false_alarm_balance_or_mermaid(dd, grilling):
    assert dd("q-answer", "Q001", "--answer", "x")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "y")[0] == 0
    # 四反引号 markdown 示例中嵌套奇数个 ``` 与非法 pie mermaid：不应触发任何 FAIL
    nested = (
        "\n````markdown\n"
        "示例说明：\n"
        "```mermaid\n"
        "pie\n"
        "  \"a\" : 1\n"
        "```\n"
        "单行反引号演示：\n"
        "```\n"
        "````\n"
    )
    write_doc(grilling, make_analysis(extra=nested))
    code, out = dd("check", "--doc", "analysis")
    assert code == 0, out
    assert "fence-imbalance" not in out
    assert "mermaid-type" not in out


def test_unclosed_fence_with_nested_info_line_caught(dd, grilling):
    assert dd("q-answer", "Q001", "--answer", "x")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "y")[0] == 0
    # 开启四反引号但未闭合，内部夹一行 ```python（旧奇偶计数会误判为偶数配平！）
    broken = "\n````markdown\n```python\nprint(1)\n"
    write_doc(grilling, make_analysis(extra=broken))
    code, out = dd("check", "--doc", "analysis")
    assert code == 1 and "fence-imbalance" in out


def test_long_non_mermaid_code_block_warns_only(dd, grilling):
    assert dd("q-answer", "Q001", "--answer", "x")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "y")[0] == 0
    body_16 = "\n".join(f"x_{i} = {i}" for i in range(16))
    write_doc(grilling, make_analysis(extra=f"\n```python\n{body_16}\n```\n"))
    code, out = dd("check", "--doc", "analysis")
    assert code == 0, out  # WARN 不阻断
    assert "WARN" in out and "code-block-long" in out

    # 15 行以内不 WARN
    body_15 = "\n".join(f"x_{i} = {i}" for i in range(15))
    write_doc(grilling, make_analysis(extra=f"\n```python\n{body_15}\n```\n"))
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "code-block-long" not in out


# ---------- 10. detect_standards_docs 扫 docs/ 直接子目录并跳过产出目录 ----------

def test_detect_standards_docs_scans_docs_subdirs_and_skips_outputs(tmp_path):
    (tmp_path / "docs" / "standards").mkdir(parents=True)
    (tmp_path / "docs" / "standards" / "sql-规范.md").write_text("x", encoding="utf-8")
    (tmp_path / "docs" / "dev").mkdir(parents=True)
    (tmp_path / "docs" / "dev" / "style-guide.md").write_text("x", encoding="utf-8")
    # 产出目录与隐藏目录、更深层目录均不扫
    (tmp_path / "docs" / "design").mkdir(parents=True)
    (tmp_path / "docs" / "design" / "coding-standard.md").write_text("x", encoding="utf-8")
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "docs" / "adr" / "0001-coding-standard.md").write_text("x", encoding="utf-8")
    (tmp_path / "docs" / ".hidden").mkdir(parents=True)
    (tmp_path / "docs" / ".hidden" / "规范.md").write_text("x", encoding="utf-8")
    (tmp_path / "docs" / "standards" / "deep").mkdir(parents=True)
    (tmp_path / "docs" / "standards" / "deep" / "规范.md").write_text("x", encoding="utf-8")

    got = ddmod.detect_standards_docs(tmp_path)
    assert got == ["docs/dev/style-guide.md", "docs/standards/sql-规范.md"]
