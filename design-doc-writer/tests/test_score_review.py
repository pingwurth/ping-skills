"""2026-12-04 评分回修回归（每条对应一处回修，旧引擎上先红后绿）：

- 已确认文档内容指纹：confirm 记正文 sha256（状态行、行尾除外），确认后改正文即
  check / confirm / finish FAIL `confirmed-drift`，重跑 confirm 盖不掉，只能 reopen
- 网络调用门禁三处宽认的围栏侧用例（箭头写别名、~~~ 围栏、类型列写产品名）在
  test_net_call_gate.py
- validate_ledger：history 项缺 at/detail 走「台账结构非法」；sha256 字段形状校验
- init 文档 / ADR 目录路径不得越出目标库，文档须是 .md
- 重答带 --adr 沿用原编号并同步改名旧文件；清除 ADR 分配时点名已落盘的孤儿文件
- dd.log 追加写（上一次调用的现场不被下一次清空）
- check 全过后的提示随阶段走：已 confirmed 的文档不再请用户「审阅并确认」
"""
from __future__ import annotations

import json
from pathlib import Path

import dd as ddmod
from conftest import (SKILL_ROOT, enter_design_doc, make_analysis, make_design, read_ledger,
                      write_doc, write_ledger)


def _answer_all(dd):
    assert dd("q-answer", "Q001", "--answer", "最小集")[0] == 0
    assert dd("q-answer", "Q002", "--answer", "异步")[0] == 0


def _rewrite(p: Path, old: str, new: str) -> None:
    p.write_text(p.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


# ---------- 1. 已确认文档内容指纹 ----------

def test_confirmed_analysis_drift_blocks_check_reconfirm_and_downstream(dd, grilling):
    _answer_all(dd)
    p = write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "用户：分析没问题")[0] == 0
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "content-ok" in out
    fp0 = read_ledger(grilling)["docs"]["analysis"]["sha256"]

    # confirmed 之后原地改了正文（设计拷问里"顺手同步标注"的那种）
    _rewrite(p, "内容：背景与目标的实质内容。", "改过的目标。")
    code, out = dd("check", "--doc", "analysis")
    assert code == 1 and "confirmed-drift" in out and "reopen --doc analysis" in out
    # 重跑 confirm 不能把静默改动直接盖成已确认
    code, out = dd("confirm", "--doc", "analysis", "--because", "再确认")
    assert code == 1 and "confirmed-drift" in out
    assert read_ledger(grilling)["docs"]["analysis"]["sha256"] == fp0

    # 下游文档的门禁同样被挡（design 的 check 含 analysis 复检）
    enter_design_doc(dd)
    write_doc(grilling, make_design(), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and out.count("confirmed-drift") == 1
    assert dd("confirm", "--doc", "design", "--because", "x")[0] == 1
    assert read_ledger(grilling)["docs"]["design"]["status"] == "draft"

    # 正路：reopen 解除锁定 → 修订 → 重新确认（指纹刷新）
    assert dd("reopen", "--doc", "analysis", "--reason", "同步 Q001 决策")[0] == 0
    led = read_ledger(grilling)
    assert led["docs"]["analysis"]["status"] == "draft" and led["docs"]["analysis"]["sha256"] is None
    code, out = dd("check", "--doc", "analysis")  # draft：不再比对指纹
    assert code == 0, out
    assert "confirmed-drift" not in out and "content-ok" not in out
    assert dd("confirm", "--doc", "analysis", "--because", "二审通过")[0] == 0
    led = read_ledger(grilling)
    assert led["docs"]["analysis"]["sha256"] == ddmod._content_fingerprint(
        p.read_text(encoding="utf-8").splitlines())
    enter_design_doc(dd)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out

    # done 终态同样守得住：finish 重跑门禁时发现漂移，done 下只能先 reopen
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    assert dd("finish")[0] == 0
    _rewrite(p, "改过的目标。", "终态之后又改。")
    code, out = dd("finish")
    assert code == 1 and "confirmed-drift" in out
    assert dd("confirm", "--doc", "analysis", "--because", "x")[0] == 2
    assert dd("reopen", "--doc", "analysis", "--reason", "评审打回")[0] == 0
    led = read_ledger(grilling)
    assert [led["docs"][k]["status"] for k in ("analysis", "design")] == ["draft", "draft"]
    assert [led["docs"][k]["sha256"] for k in ("analysis", "design")] == [None, None]


def test_confirmed_design_drift_blocked_in_single_mode(dd, repo):
    assert dd("init", "--feature", "mini", "--mode", "single")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "scope", "--title", "范围？", "--body", "b",
              "--recommendation", "最小")[0] == 0
    assert dd("q-answer", "Q001", "--answer", "最小")[0] == 0
    assert dd("phase", "design-doc")[0] == 0
    p = write_doc(repo, make_design(), analysis=False)
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    _rewrite(p, "内容：功能概述的实质内容。", "确认之后偷改。")
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "confirmed-drift" in out and "reopen --doc design" in out
    code, out = dd("finish")
    assert code == 1 and "confirmed-drift" in out
    assert read_ledger(repo)["phase"] == "design-doc"


def test_status_line_and_line_endings_are_not_content_drift(dd, grilling):
    _answer_all(dd)
    p = write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    # 手改状态行回 Draft：check 仍按状态行严格对账报漂移，但不算正文改动，重跑 confirm 可自愈
    _rewrite(p, "状态: Confirmed", "状态: Draft")
    code, out = dd("check", "--doc", "analysis")
    assert code == 1 and "status-line" in out and "confirmed-drift" not in out
    assert dd("confirm", "--doc", "analysis", "--because", "自愈")[0] == 0
    # 换行符风格变化（如 git autocrlf 检出）不算漂移
    p.write_bytes(p.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
    code, out = dd("check", "--doc", "analysis")
    assert code == 0, out


def test_confirmed_doc_without_fingerprint_only_warns_and_bad_hash_rejected(dd, grilling):
    # 旧台账：已 confirmed 但没有 sha256 → 只提醒，不挡流程
    _answer_all(dd)
    write_doc(grilling, make_analysis(status="Confirmed"))
    led = read_ledger(grilling)
    led["docs"]["analysis"]["status"] = "confirmed"
    led["phase"] = "analysis-doc"
    write_ledger(grilling, led)
    code, out = dd("check", "--doc", "analysis")
    assert code == 0 and "fingerprint-missing" in out and "confirmed-drift" not in out
    # 指纹字段坏了走「台账结构非法」，而不是拿垃圾指纹误报漂移
    led = read_ledger(grilling)
    led["docs"]["analysis"]["sha256"] = "nothex"
    write_ledger(grilling, led)
    code, out = dd("status")
    assert code == 2 and "sha256 非法" in out
    assert "未预期异常" not in out and "请回报" not in out


# ---------- 2. 波浪号围栏 ----------

def test_tilde_fences_balance_and_do_not_close_backtick_fences(dd, grilling):
    _answer_all(dd)
    # ``` 块里的 ~~~ 行只是正文；~~~ 围栏自己未闭合要报
    write_doc(grilling, make_analysis(extra="\n```text\n~~~\n```\n"))
    assert dd("check", "--doc", "analysis")[0] == 0
    write_doc(grilling, make_analysis(extra="\n~~~text\n未闭合\n"))
    code, out = dd("check", "--doc", "analysis")
    assert code == 1 and "fence-imbalance" in out


# ---------- 3. validate_ledger：history 项 ----------

def test_history_entry_missing_fields_is_structured_error(dd, grilling):
    led = read_ledger(grilling)
    led["history"][-1].pop("at")
    write_ledger(grilling, led)
    code, out = dd("status")
    assert code == 2 and "台账结构非法" in out and "history[" in out
    assert "未预期异常" not in out and "请回报" not in out


# ---------- 4. init 路径校验 ----------

def test_init_rejects_paths_outside_repo_or_non_markdown(dd, repo, tmp_path):
    bad = (("--design-doc", "../outside/abs.md"), ("--adrs-dir", "../../etc"),
           ("--design-doc", str(repo.parent / "dd-outside" / "x.md")),
           ("--design-doc", "pom.xml"), ("--analysis-doc", "docs/x.txt"))
    for flag, value in bad:
        code, out = dd("init", "--feature", "f", flag, value)
        assert code == 2 and flag in out, (flag, value)
        assert not ddmod.ledger_path(repo, "f").exists()
    # 目标库内的绝对路径可以
    code, out = dd("init", "--feature", "f", "--design-doc", str(repo / "docs" / "design.md"))
    assert code == 0, out
    # 目标库把 docs 做成指向库外的符号链接：是仓库自己的布局，默认路径照常放行（不过度拦截）
    sym_repo = repo.parent / "dd-symlink-repo"
    sym_repo.mkdir(exist_ok=True)
    (repo.parent / "dd-shared-docs").mkdir(exist_ok=True)
    (sym_repo / "docs").symlink_to(repo.parent / "dd-shared-docs", target_is_directory=True)
    code, out = dd("init", "--feature", "h", "--repo", str(sym_repo), cwd=sym_repo)
    assert code == 0, out


# ---------- 5. ADR 编号绑定与孤儿文件 ----------

def test_reanswer_with_adr_keeps_number_and_renames_file(dd, grilling):
    _answer_all(dd)
    assert dd("q-answer", "Q001", "--answer", "异步", "--adr", "--adr-slug", "async-export")[0] == 0
    adr_dir = grilling / "docs" / "agentspace" / "design-doc-writer" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / "0001-async-export.md").write_text("# 旧决策\n", encoding="utf-8")
    # 决策反转重答换 slug：沿用 0001（决策表里的 ADR-0001 引用不失效），旧文件同步改名
    code, out = dd("q-answer", "Q001", "--answer", "同步", "--adr", "--adr-slug", "sync-export")
    assert code == 0 and "docs/agentspace/design-doc-writer/adr/0001-sync-export.md" in out
    assert read_ledger(grilling)["questions"][0]["adr"]["path"] == "docs/agentspace/design-doc-writer/adr/0001-sync-export.md"
    assert (adr_dir / "0001-sync-export.md").read_text(encoding="utf-8") == "# 旧决策\n"
    assert not (adr_dir / "0001-async-export.md").exists()
    # 同 slug 重答：路径不变，不动文件
    (adr_dir / "0001-sync-export.md").write_text("# 新决策\n", encoding="utf-8")
    assert dd("q-answer", "Q001", "--answer", "同步", "--adr", "--adr-slug", "sync-export")[0] == 0
    assert (adr_dir / "0001-sync-export.md").read_text(encoding="utf-8") == "# 新决策\n"
    # 别的问题再分配 ADR 不会撞 0001
    assert dd("q-answer", "Q002", "--answer", "b", "--adr", "--adr-slug", "other")[0] == 0
    assert read_ledger(grilling)["questions"][1]["adr"]["path"] == "docs/agentspace/design-doc-writer/adr/0002-other.md"


def test_batch_reanswer_renames_only_after_ledger_save(dd, grilling, tmp_path):
    assert dd("q-answer", "Q001", "--answer", "异步", "--adr", "--adr-slug", "async")[0] == 0
    adr_dir = grilling / "docs" / "agentspace" / "design-doc-writer" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / "0001-async.md").write_text("# 旧\n", encoding="utf-8")
    # 批量中途失败：台账不落盘，文件也不改名（不留半截）
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([
        {"id": "Q001", "answer": "同步", "adr": True, "adr_slug": "sync"},
        {"id": "Q999", "answer": "不存在"},
    ]), encoding="utf-8")
    assert dd("q-answer", "--batch", bad)[0] == 2
    assert (adr_dir / "0001-async.md").is_file() and not (adr_dir / "0001-sync.md").exists()
    good = tmp_path / "good.json"
    good.write_text(json.dumps([{"id": "Q001", "answer": "同步", "adr": True, "adr_slug": "sync"}]),
                    encoding="utf-8")
    assert dd("q-answer", "--batch", good)[0] == 0
    assert (adr_dir / "0001-sync.md").is_file() and not (adr_dir / "0001-async.md").exists()


def test_clearing_adr_assignment_names_the_orphan_file(dd, grilling):
    adr_dir = grilling / "docs" / "agentspace" / "design-doc-writer" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    # --no-adr
    assert dd("q-answer", "Q001", "--answer", "A", "--adr", "--adr-slug", "x")[0] == 0
    (adr_dir / "0001-x.md").write_text("# a\n", encoding="utf-8")
    code, out = dd("q-answer", "Q001", "--answer", "B", "--no-adr")
    assert code == 0 and "0001-x.md" in out and "请删除" in out
    # --defer / --drop
    assert dd("q-answer", "Q002", "--answer", "A", "--adr", "--adr-slug", "y")[0] == 0
    (adr_dir / "0002-y.md").write_text("# b\n", encoding="utf-8")
    code, out = dd("q-answer", "Q002", "--defer", "--reason", "再想想")
    assert code == 0 and "0002-y.md" in out and "请删除" in out
    # --drop（延期时分配已清，重答会分到新编号）
    assert dd("q-answer", "Q002", "--answer", "A", "--adr", "--adr-slug", "y")[0] == 0
    orphan = grilling / read_ledger(grilling)["questions"][1]["adr"]["path"]
    orphan.write_text("# b\n", encoding="utf-8")
    code, out = dd("q-answer", "Q002", "--drop", "--reason", "裁出范围")
    assert code == 0 and orphan.name in out and "请删除" in out
    # 文件没落盘：只说清除了分配
    assert dd("q-answer", "Q001", "--answer", "A", "--adr", "--adr-slug", "z")[0] == 0
    code, out = dd("q-answer", "Q001", "--answer", "B", "--no-adr")
    assert code == 0 and "已清除 ADR 分配" in out and "请删除" not in out


# ---------- 6. dd.log 追加写 ----------

def test_log_appends_across_invocations(dd, booted):
    dd("status")
    dd("frontier")
    dd("status")
    log = (booted / "docs" / "agentspace" / "design-doc-writer" / "dd.log").read_text(encoding="utf-8")
    assert log.count("[cmd] dd.py") >= 3  # boot 的 init 也记着；旧引擎只剩最后一条
    assert "[cmd] dd.py frontier" in log


# ---------- 7. check 全过后的提示随阶段走 ----------

def test_check_pass_hint_follows_phase_once_doc_confirmed(dd, dd_json, grilling):
    _answer_all(dd)
    write_doc(grilling, make_analysis())
    assert dd("confirm", "--doc", "analysis", "--because", "ok")[0] == 0
    env = dd_json("check", "--doc", "analysis")  # analysis 已确认（confirm 后自动进入 design-grilling）
    assert env["exit"] == 0 and env["phase"] == "design-grilling" and env["docs"]["analysis"] == "confirmed"
    assert "请用户审阅" not in env["next_step"]
    assert dd("phase", "design-grilling")[0] == 0
    env = dd_json("check")  # 推断 analysis；已 confirmed：不再请用户确认一次
    assert env["exit"] == 0 and env["phase"] == "design-grilling"
    assert "confirm --doc analysis" not in env["next_step"]
    enter_design_doc(dd)
    write_doc(grilling, make_design(), analysis=False)
    assert dd("confirm", "--doc", "design", "--because", "ok")[0] == 0
    env = dd_json("check")  # design-doc：复检通过后是收尾
    assert env["exit"] == 0 and env["phase"] == "design-doc" and env["docs"]["design"] == "confirmed"
    assert "请用户审阅" not in env["next_step"]
    assert dd("finish")[0] == 0
    env = dd_json("check")  # done：推断 all
    assert env["exit"] == 0 and env["phase"] == "done" and "请用户审阅" not in env["next_step"]


# ---------- 8. 契约接线 ----------

def test_docs_wire_fingerprint_and_batch_file_rule():
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for kw in ("confirmed-drift", "design-doc-writer/batch/", "一律走 `--batch`", "沿用原编号"):
        assert kw in skill, f"SKILL.md 缺 {kw}"
    tpl = (SKILL_ROOT / "references" / "doc-templates.md").read_text(encoding="utf-8")
    assert "confirmed-drift" in tpl and "reopen" in tpl
    mm = (SKILL_ROOT / "references" / "mermaid-uml.md").read_text(encoding="utf-8")
    assert "~~~" in mm
