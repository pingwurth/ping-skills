"""文档确认链：check（门禁出口）、confirm（Draft→Confirmed、状态行同步、正文指纹）、
reopen（审计重开与回位）、finish（终态前重跑门禁）。唯一会写交付文档（状态行）的地方。"""
from __future__ import annotations

from pathlib import Path

from .cards import intake_guide
from .gates import (
    _content_fingerprint, _fence_states, _find_status_line, render_items, run_checks
)
from .ledger import (
    DDError, EXIT_FLOW, EXIT_OK, _arg_feature, _atomic_write_text, _phase_guide, add_history,
    artifact_dir, is_single_mode, ledger_path, load_ledger, now_iso, question_stats, save_ledger
)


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
    render_items(items, label=not single and which in ("all", "design"))
    n_fail = sum(1 for i in items if i.level == "FAIL")
    n_warn = sum(1 for i in items if i.level == "WARN")
    n_pass = sum(1 for i in items if i.level == "PASS")
    print(f"合计：PASS {n_pass} / WARN {n_warn} / FAIL {n_fail}")
    if has_fail:
        return EXIT_FLOW, f"按上述 FAIL 项修复文档/台账后重跑 dd.py check --doc {which}"
    return EXIT_OK, _passed_hint(ledger, "analysis" if which == "analysis" else "design")


def _passed_hint(ledger: dict, doc_key: str) -> str:
    """check 全过后的下一步。文档已 confirmed 时不再请用户「审阅并确认一次」，
    下一步交给当前阶段给出（与 confirm / finish 的衔接一致）。"""
    if ledger["docs"][doc_key]["status"] != "confirmed":
        if doc_key == "analysis":
            return ("门禁全过：请用户审阅需求分析文档并明确确认，"
                    "确认后 dd.py confirm --doc analysis --because \"<用户确认原话摘要>\"")
        return ("门禁全过：请用户审阅设计文档并明确确认，"
                "确认后 dd.py confirm --doc design --because \"<用户确认原话摘要>\"，随后 dd.py finish")
    # 刚确认完还停在原阶段：analysis-doc → 去设计拷问；design-doc → 去收尾
    just_confirmed = {"analysis": "analysis-doc", "design": "design-doc"}[doc_key]
    if ledger["phase"] == just_confirmed:
        nxt = "dd.py phase design-grilling 进入设计拷问" if doc_key == "analysis" else "dd.py finish 收尾并输出交付摘要"
    else:
        nxt = _phase_guide(ledger)
    return f"{doc_key} 已 confirmed 且复检通过；{nxt}"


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
                      next_=intake_guide(repo, ledger))       # intake 的下一步随知识卡关联的状态变，与 status 同源
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态",
                      next_="流程已完成；如需修订请先 dd.py reopen --reason \"<原因>\"")
    items, has_fail = run_checks(repo, ledger, doc, confirm_doc=doc)
    if has_fail:
        print(f"== confirm（{doc}）==  门禁未过，文档保持 draft ==")
        render_items(items, label=not single and doc == "design")
        return EXIT_FLOW, "先修复上述 FAIL 项（dd.py check --doc {d}），用户确认后再 confirm".format(d=doc)
    d = ledger["docs"][doc]
    re_confirm = d["status"] == "confirmed"

    # 先同步文档状态行（围栏外逐行替换，保结构；原子写），成功后才改台账。
    # 崩溃窗口（文档已改/台账未存）由重跑 confirm 自愈：confirm 门禁对被确认
    # 文档只要求状态行存在，漂移在同步时被覆盖。同步失败 → 确认中止，台账不动。
    _sync_doc_status_line(repo / d["path"], "Confirmed", require_line=True)
    try:
        d["sha256"] = _content_fingerprint((repo / d["path"]).read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError) as e:
        raise DDError(f"内容指纹计算失败，操作中止（台账未变更）：{e}",
                      next_="修复文档读取问题后重试") from e

    d["status"] = "confirmed"
    d["confirmed_at"] = now_iso()
    d["because"] = args.because.strip()
    # 阶段自动补齐（只前进不倒退）：确认 analysis → 至少 analysis-doc；确认 design → design-doc
    auto = ""
    back = None
    if doc == "analysis" and ledger["phase"] in ("analyzing", "grilling", "analysis-doc"):
        # 需求分析确认完，下一步一定是设计拷问：直接推进，省掉一条 phase 命令；
        # 从设计阶段 reopen 回来的则回到原阶段（回位）
        back = ledger.pop("reopen_return", None)
        if back == "design-doc" and question_stats(ledger)["deferred"]:
            back = "design-grilling"  # 还有延期问题，不能直接回 design-doc（那里要求零 deferred）
        ledger["phase"] = back or "design-grilling"
        auto = f"→{ledger['phase']}（confirm 自动{'回位' if back else '推进'}）"
    elif doc == "design" and ledger["phase"] in ("analyzing", "grilling", "analysis-doc"):
        ledger["phase"] = "design-doc"
        auto = "→design-doc（confirm 自动推进）"
    if auto:
        add_history(ledger, "phase", auto)
    add_history(ledger, "confirm", f"{doc}{'重确认' if re_confirm else ''} because={args.because.strip()}")
    save_ledger(repo, ledger)
    print(f"== confirm ==  {doc} → confirmed（because: {args.because.strip()}；状态行已同步为 Confirmed）")
    if doc == "analysis":
        if back:
            return EXIT_OK, f"已回到 {back}（{_phase_guide(ledger)}）"
        return EXIT_OK, f"已进入 design-grilling：{_phase_guide(ledger)}"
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
                      next_=intake_guide(repo, ledger))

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
        d["sha256"] = None

    if target_doc == "analysis":
        if ledger["phase"] in ("design-grilling", "design-doc", "done"):
            ledger["phase"] = "grilling"
    else:
        if ledger["phase"] == "done":
            ledger["phase"] = "design-doc"

    # 重开的是 analysis 且原本已在设计阶段：记下回位目标，analysis 重新 confirm 后直接回去
    # （答掉延期问题后同步标注只需 reopen → 改 → confirm，不用再手动 phase）
    back = None
    if target_doc == "analysis" and old_phase in ("design-grilling", "design-doc", "done"):
        back = "design-doc" if old_phase in ("design-doc", "done") else "design-grilling"
    ledger["reopen_return"] = back

    add_history(ledger, "reopen",
                f"docs={','.join(to_draft)} phase={old_phase}→{ledger['phase']} reason={reason}")
    save_ledger(repo, ledger)
    print(f"== reopen ==  {'、'.join(to_draft)} → draft  phase: {old_phase} → {ledger['phase']}（reason: {reason}）")
    return EXIT_OK, ("已解除锁定（状态行已回写为 Draft）：可调整 manifest / 补问 / 修订文档后重走 confirm"
                     + (f"（analysis 重新 confirm 后自动回到 {back}）" if back else ""))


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
        render_items(items, label=not single)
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
    print(f"  产物目录：{artifact_dir(repo)}")
    print(f"  台账：{ledger_path(repo, ledger['project']['feature'])}")
    return EXIT_OK, "向用户逐文件汇报以上产出路径与状态，流程结束"
