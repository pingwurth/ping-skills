"""阶段流转：init（建台账、路径校验、探明知识卡索引）、kb-scan（知识库 / 规范文档 / 术语表探测，登记补充参考文档）、
phase（合法边、防空过守卫、知识卡关联关卡）、manifest（章节清单）、status（恢复入口）。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .cards import CARDS_INDEX, cards_gate, cards_status_lines, index_problem, intake_guide, load_index
from .ledger import (
    ALL_SECTION_IDS, CONTEXT_FILENAMES, CONTEXT_LINK_RE, DDError, EXIT_OK, FEATURE_RE,
    KB_SOURCES, LEDGER_VERSION, MANIFEST_DEFAULTS, PHASES, PHASE_EDGES, SHAPE_PRESETS,
    STANDARDS_EXACT_NAMES, STANDARDS_NAME_RE, STANDARDS_SKIP_SUBDIRS, _arg_feature,
    _brief_status, _phase_guide, _print_overview, add_history, artifact_dir, compute_frontier,
    feature_ledger_path, format_artifact_path, is_single_mode, ledger_path, list_feature_ledgers,
    load_ledger, now_iso, question_stats, save_ledger, write_active_feature
)


def _guide(repo: Path, ledger: dict) -> str:
    """下一步：intake 阶段随知识卡关联的状态变（cards.intake_guide），其余阶段查表。"""
    return intake_guide(repo, ledger) or _phase_guide(ledger)


def _detect_docs_root(repo: Path) -> str:
    if (repo / "docs").is_dir():
        return "docs"
    if (repo / "doc").is_dir():
        return "doc"
    return "docs"


def detect_standards_docs(repo: Path) -> list[str]:
    """根目录、docs 根及 docs 下非隐藏直接子目录（排除 design/adr）中按文件名特征探测规范文档。"""
    docs_root = repo / _detect_docs_root(repo)
    scan_dirs: list[Path] = [repo, docs_root]
    if docs_root.is_dir():
        for sub in sorted(docs_root.iterdir()):
            if (sub.is_dir() and not sub.name.startswith(".")
                    and sub.name.lower() not in STANDARDS_SKIP_SUBDIRS):
                scan_dirs.append(sub)
    hits: list[str] = []
    for d in scan_dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if not p.is_file() or p.suffix.lower() != ".md":
                continue
            if p.name.lower() in STANDARDS_EXACT_NAMES or STANDARDS_NAME_RE.search(p.stem):
                hits.append(p.relative_to(repo).as_posix())
    return sorted(dict.fromkeys(hits))


def detect_context_docs(repo: Path) -> list[str]:
    """领域术语表（只读基线）：根 CONTEXT.md / CONTEXT-MAP.md，及 MAP 里指向仓库内现存 .md 的相对链接
    （越出仓库的链接不登记——登记了就能拿它探仓库外有没有某个文件）。"""
    hits = [name for name in CONTEXT_FILENAMES if (repo / name).is_file()]
    context_map = repo / "CONTEXT-MAP.md"
    if context_map.is_file():
        try:
            links = CONTEXT_LINK_RE.findall(context_map.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            links = []
        for raw in links:
            target = (repo / raw.strip()).resolve()
            # shortcut: 链接不做百分号解码，CONTEXT-MAP 里带空格的路径写不进来时用 kb-scan --context 手动登记
            if target.is_file() and target.is_relative_to(repo.resolve()):
                hits.append(target.relative_to(repo.resolve()).as_posix())
    return sorted(dict.fromkeys(hits))


def _artifact_ignored(repo: Path) -> bool:
    """当产物目录位于 git 目标库内时，检查 .gitignore 是否已覆盖 docs/agentspace/ 等等价形态。"""
    out_dir = artifact_dir(repo).resolve()
    repo_res = repo.resolve()
    if not out_dir.is_relative_to(repo_res):
        return True  # 产物在独立工作空间（目标仓外），不提醒目标仓 .gitignore
    gi = repo / ".gitignore"
    if not (repo / ".git").exists():
        return True  # 非 git 仓库，不做提醒
    if not gi.is_file():
        return False
    accepted = {
        "docs/agentspace", "/docs/agentspace", "**/docs/agentspace",
        "docs/agentspace/design-doc-writer", "/docs/agentspace/design-doc-writer",
        "docs", "/docs",
    }
    for line in gi.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("!"):
            continue
        if s.rstrip("/") in accepted:
            return True
    return False


def _check_init_path(repo: Path, value: str, flag: str, suffix: str | None) -> None:
    """init 的文档 / ADR 目录路径须位于产物目录或目标库内（硬约束 1 的脚本兜底）；文档须是 .md。

    按写法（normpath 后的字面路径）或真实落点（resolve）任一在允许根内即放行；
    拦的是 `../x.md`、`/etc/x.md` 这类越界笔误。
    """
    p = Path(value)
    target = p if p.is_absolute() else repo / p
    out_dir = artifact_dir(repo).resolve()
    allowed_roots = (repo.resolve(), out_dir)
    norm_t = Path(os.path.normpath(target))
    res_t = target.resolve()
    if not any(norm_t.is_relative_to(r) or res_t.is_relative_to(r) for r in allowed_roots):
        raise DDError(f"{flag} 须位于产物目录（{out_dir}）或目标库内：{value!r}",
                      next_=f"改用 {out_dir} 或目标库内的路径（如 docs/agentspace/design-doc-writer/design/<feature>/design.md）")
    if suffix and p.suffix.lower() != suffix:
        raise DDError(f"{flag} 须为 {suffix} 文件：{value!r}", next_="设计/分析文档只写 markdown")


def cmd_init(args, repo: Path) -> tuple[int, str]:
    feat = _arg_feature(args)
    if not feat:
        raise DDError("init 须提供 --feature <slug>", next_="执行 dd.py init --feature <slug>")
    if not FEATURE_RE.fullmatch(feat):
        raise DDError(f"--feature 非法：{feat!r}（只允许字母/数字/_/-/中文，不含空格与斜杠）",
                      next_="换一个合法 slug 重新 init")
    out_dir = artifact_dir(repo)
    lp = ledger_path(repo, feat)
    if lp.is_file():
        ledger = load_ledger(repo, feat)
        write_active_feature(repo, feat)
        print("== 台账已存在（恢复模式，绝不重置） ==")
        print(_brief_status(ledger))
        print(f"产物目录：{out_dir}")
        print(f"台账：{lp}")
        return EXIT_OK, _guide(repo, ledger)

    analysis = args.analysis_doc or format_artifact_path(out_dir / "design" / feat / "requirements-analysis.md", repo)
    design = args.design_doc or format_artifact_path(out_dir / "design" / feat / "design.md", repo)
    adrs_dir = args.adrs_dir or format_artifact_path(out_dir / "adr", repo)
    for value, flag, suffix in ((analysis, "--analysis-doc", ".md"), (design, "--design-doc", ".md"),
                                (adrs_dir, "--adrs-dir", None)):
        _check_init_path(repo, value, flag, suffix)
    mode = args.mode

    preset = SHAPE_PRESETS[args.shape]
    sections = []
    for doc, sid, title, default in MANIFEST_DEFAULTS:
        enabled = False if (mode == "single" and doc == "analysis") else bool(preset.get(sid, default))
        sections.append({"doc": doc, "id": sid, "title": title, "enabled": enabled})
    reason = f"shape={args.shape} mode={mode} 预置（可用 dd.py manifest --enable/--disable 调整）"
    # 台账只存会被读回的字段：时间戳/缘由走 history[]（审计一致，无只写冗余）
    ledger = {
        "version": LEDGER_VERSION,
        "note": "本文件只允许经 scripts/dd.py 子命令修改，禁止手编",
        "mode": mode,
        "project": {"feature": feat, "updated_at": now_iso()},
        "phase": "intake",
        "kb": {"detected": [], "openwiki_mcp": False, "primary": None},
        "questions": [],
        "docs": {
            "analysis": {"path": analysis, "status": "draft", "confirmed_at": None, "because": None},
            "design": {"path": design, "status": "draft", "confirmed_at": None, "because": None},
        },
        "manifest": {"sections": sections, "reason": reason},
        "adrs_dir": adrs_dir,
        "history": [],
    }
    add_history(ledger, "init", f"feature={feat} shape={args.shape} mode={mode}")
    target = feature_ledger_path(repo, feat)
    save_ledger(repo, ledger, path=target)
    write_active_feature(repo, feat)

    print(f"== init 完成 ==  feature: {feat}  shape: {args.shape}  mode: {mode}")
    print(f"产物目录：{out_dir}")
    if mode == "full":
        print(f"分析文档（建议路径）：{analysis}")
    print(f"设计文档（建议路径）：{design}")
    print(f"ADR 目录：{adrs_dir}")
    print(f"台账：{target}")
    if not _artifact_ignored(repo):
        print("提醒：docs/agentspace/ 尚未被 .gitignore 覆盖，建议添加（技能产物若不随仓库提交可忽略）")
    rows, notes = load_index(repo)
    ntags = len({t for r in rows or [] for t in r["tags"]})
    if rows is None:
        print(f"知识卡片索引：{CARDS_INDEX} 不存在——跳过知识卡关联")
    elif rows:
        print(f"知识卡片索引：{CARDS_INDEX}（{len(rows)} 张卡、{ntags} 个标签）")
    else:
        print(f"知识卡片索引：{index_problem(rows, notes)}——跳过知识卡关联")
    for n in notes if rows else []:
        print(f"  提醒：{n}")
    return EXIT_OK, _guide(repo, ledger)


def _manual_entries(repo: Path, ledger: dict, kb_key: str, paths: list[str] | None, flag: str) -> list[str]:
    """kb.<kb_key> 的手动登记项：既有手动项 + 本次 flag 新增（相对路径按目标库根解析）。"""
    manual = [e["path"] for e in (ledger["kb"].get(kb_key) or [])
              if e.get("source") == "manual" and e.get("path")]
    for p in paths or []:
        cand = Path(p)
        if not cand.is_file():
            cand = repo / p
        if not cand.is_file():
            raise DDError(f"{flag} 文件不存在：{p}（相对路径按目标库根解析）",
                          next_="确认路径后重试（可多次传以登记多个）")
        rp = cand.resolve()
        rel = rp.relative_to(repo).as_posix() if rp.is_relative_to(repo) else str(p)
        if rel not in manual:
            manual.append(rel)
    return manual


def cmd_kb_scan(args, repo: Path) -> tuple[int, str]:
    feat = _arg_feature(args)
    ledger = load_ledger(repo, feat)
    detected = []
    primary = None
    for kind, dirname, guide in KB_SOURCES:
        d = repo / dirname
        usable = d.is_dir() and any(d.iterdir())
        if d.is_dir():
            detected.append({"kind": kind, "detail": dirname + ("/" if usable else "（空目录）"),
                             "usable": usable})
        if usable and primary is None:
            primary = kind
    # 规范文档 / 领域术语表 = 自动探测 + 手动登记合并（本次新增；重扫保留既有手动项）
    std_manual = _manual_entries(repo, ledger, "standards_docs", args.standards, "--standards")
    ctx_manual = _manual_entries(repo, ledger, "context_docs", args.context, "--context")
    ref_manual = _manual_entries(repo, ledger, "ref_docs", args.ref, "--ref")
    std_docs = ([{"path": p, "source": "auto"} for p in detect_standards_docs(repo)]
                + [{"path": p, "source": "manual"} for p in std_manual])
    ctx_docs = ([{"path": p, "source": "auto"} for p in detect_context_docs(repo)]
                + [{"path": p, "source": "manual"} for p in ctx_manual])
    kb = ledger["kb"]
    ledger["kb"] = {
        "detected": detected,
        "openwiki_mcp": bool(args.openwiki),
        "primary": primary,
        "standards_docs": std_docs,
        "context_docs": ctx_docs,
        "ref_docs": [{"path": p, "source": "manual"} for p in ref_manual],
        # 知识卡关联由 cards 命令落账（用户确认过的结果）：这里只重建探测项，它原样带过去
        **({"cards": kb["cards"]} if "cards" in kb else {}),
    }
    add_history(ledger, "kb-scan", f"primary={primary} openwiki={bool(args.openwiki)}"
                + (f" standards={len(std_docs)}" if std_docs else "")
                + (f" context={len(ctx_docs)}" if ctx_docs else "")
                + (f" ref={len(ref_manual)}" if ref_manual else ""))
    save_ledger(repo, ledger)

    print("== kb-scan ==")
    guides = {k: g for k, _, g in KB_SOURCES}
    if detected:
        for d in detected:
            mark = "可用" if d["usable"] else "空目录（不可用）"
            print(f"  [{d['kind']}] {d['detail']} —— {mark}")
            if d["usable"]:
                print(f"      检索：{guides[d['kind']]}")
    else:
        dirs = "/".join(dn for _, dn, _ in KB_SOURCES)
        print(f"  未探测到任何知识库目录（{dirs}）")
    if args.openwiki:
        print("  [openwiki] MCP 自报可用：openwiki_search / openwiki_read")
    if std_docs:
        print(f"规范文档（{len(std_docs)}）：写两份文档前通读；命名/码值以它们为准，"
              "与 references/coding-standards.md 基线冲突时基线让位")
        for e in std_docs:
            print(f"  [{e['source']}] {e['path']}")
    else:
        print("规范文档：未探测到（团队有开发规范/SQL 规约时问用户路径，"
              "dd.py kb-scan --standards <路径> 登记，可多次）")
    if ctx_docs:
        print(f"领域术语表（{len(ctx_docs)}）：拷问前先通读，用户用词与既有定义冲突时当场挑明；"
              "本技能只读不改它，拍板术语落需求分析文档的术语表")
        for e in ctx_docs:
            print(f"  [{e['source']}] {e['path']}")
    else:
        print("领域术语表：未探测到 CONTEXT.md / CONTEXT-MAP.md"
              "（目标库另有术语表时 dd.py kb-scan --context <路径> 登记，可多次）")
    ref_docs = ledger["kb"]["ref_docs"]
    confirmed = (ledger["kb"].get("cards") or {}).get("confirmed") or []
    if ref_docs:
        print(f"补充参考文档（{len(ref_docs)}）：用户在 intake 给的 PRD / 接口约定等，分析前先通读")
        for e in ref_docs:
            print(f"  [{e['source']}] {e['path']}")
    if confirmed:
        print(f"已确认关联知识卡（{len(confirmed)}）：分析前先通读相关节（接口 / 数据库表 / 关联）；"
              "卡片与代码不一致时以代码为准")
        for e in confirmed:
            print(f"  · {e['id']} {e['title']} —— {e['path']}")
    print(f"primary：{primary or '（无 → 降级直接读码）'}（默认建议，可按问题性质改用任一可用源）")
    nxt = ("按 primary 做事实调研，对照 references/question-dimensions.md 逐维度 dd.py q-add"
           if primary else "直接读码做事实调研，对照 references/question-dimensions.md 逐维度 dd.py q-add")
    if ledger["phase"] == "intake":
        # intake 阶段也会跑 kb-scan（1b 登记 --ref）：下一步是知识卡 / 输入物确认，不是 q-add（intake 下它会被拒）
        nxt = _guide(repo, ledger)
    if std_docs:
        nxt += "；规范文档先通读，命名与码值按 references/coding-standards.md（规范文档优先）"
    if ctx_docs:
        nxt += "；术语表先通读，拷问时对照既有定义挑刺"
    if ref_docs or confirmed:
        nxt += "；补充参考文档与已确认的关联知识卡先通读"
    return EXIT_OK, nxt


def cmd_phase(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    cur, tgt = ledger["phase"], args.name
    single = is_single_mode(ledger)
    if tgt not in PHASES:
        raise DDError(f"未知阶段：{tgt!r}（合法：{'|'.join(PHASES)}）")
    if single and tgt == "analysis-doc":
        raise DDError("单文档模式（mode=single）无 analysis-doc 阶段",
                      next_="直接 dd.py phase design-doc 进入详细设计编写")
    if single and tgt == "design-grilling":
        raise DDError("单文档模式（mode=single）无独立的设计拷问阶段",
                      next_="设计问题在 grilling 阶段一并问完，随后 dd.py phase design-doc")
    if tgt != cur:  # 已在目标阶段的 no-op 不走合法边校验，但下面的 --reason 校验照走
        allowed = set(PHASE_EDGES[cur])
        if single and cur == "grilling":
            allowed.add("design-doc")
        if tgt not in allowed:
            if cur == "done":
                raise DDError(f"非法阶段转移：{cur} → {tgt}（done 为终态）",
                              next_="如需修订已定稿文档，请执行 dd.py reopen --reason \"<原因>\"")
            raise DDError(f"非法阶段转移：{cur} → {tgt}",
                          next_="合法边：intake→analyzing→grilling→analysis-doc→design-grilling→design-doc"
                                "（单文档模式 grilling→design-doc）；回流边 →grilling/→analyzing；done 只经 finish")
        if (tgt in ("design-grilling", "design-doc") and not single
                and ledger["docs"]["analysis"]["status"] != "confirmed"):
            raise DDError(f"分析文档尚未 confirmed，不能进入 {tgt}",
                          next_="先 dd.py check --doc analysis 到 PASS，用户确认后 dd.py confirm --doc analysis")
        if tgt == "analyzing":
            # 候选没经用户确认，从哪条边进 analyzing 都拦；「做过关联」只对 intake → analyzing 要求（见 cards_gate）
            why = cards_gate(repo, ledger, require_done=(cur == "intake"))
            if why:
                raise DDError(f"知识卡关联未完成：{why}",
                              next_="先 dd.py cards --tags \"<从需求提取的 tag>\"；候选经用户确认后 "
                                    "dd.py cards --use <id,id> --because \"<原话摘要>\""
                                    " 或 dd.py cards --none --because \"<原话摘要>\"，再 dd.py phase analyzing")
    reason = (args.reason or "").strip()
    if reason and not (not single and cur == "design-grilling" and tgt == "design-doc"):
        raise DDError("--reason 仅用于 full 模式从 design-grilling 进入 design-doc（无新增设计问题时记录跳过理由）",
                      next_="去掉 --reason 后重试")
    if tgt == cur:
        print(f"== phase ==  已在 {cur}（no-op）")
        return EXIT_OK, _guide(repo, ledger)
    if tgt == "design-doc" and not single:
        stats = question_stats(ledger)
        if stats["open"] > 0 or stats["deferred"] > 0:
            raise DDError(
                f"进入 design-doc 前须清零 open 与 deferred 问题（当前 open={stats['open']} deferred={stats['deferred']}）",
                next_="先 dd.py frontier / q-answer 答掉或 --drop 裁剪后再进入 design-doc")
        if any(q.get("stage") == "design" for q in ledger["questions"]):
            if reason:  # 设计拷问已做过：不留「跳过」审计，免得台账看起来像被绕过
                raise DDError("台账已有设计阶段问题（stage=design），设计拷问已做过，无需 --reason",
                              next_="去掉 --reason 后重试 dd.py phase design-doc")
        else:
            # 防空过：设计拷问要么真问过，要么显式留痕说明为什么不用问
            if not reason:
                raise DDError("设计拷问没有识别出任何设计阶段问题（stage=design），不能直接进入 design-doc",
                              next_="对照 references/question-dimensions.md 的「设计拷问」维度 dd.py q-add 设计问题；"
                                    "确无新增设计问题时 dd.py phase design-doc --reason \"<已逐维度核查且用户确认无新增设计问题的摘要>\"")
            add_history(ledger, "design-grilling-skip", f"reason={reason}")
    ledger["phase"] = tgt
    add_history(ledger, "phase", f"{cur}→{tgt}")
    save_ledger(repo, ledger)
    print(f"== phase ==  {cur} → {tgt}")
    return EXIT_OK, _guide(repo, ledger)


def cmd_manifest(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    single = is_single_mode(ledger)
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态，manifest 不可再改",
                      next_="如需修订请先 dd.py reopen --reason \"<原因>\"")
    if not args.enable and not args.disable:
        raise DDError("须提供 --enable <ids> 和/或 --disable <ids>", next_="例如 --enable cache,release")
    confirmed_docs = {dk for dk in ("analysis", "design") if ledger["docs"][dk]["status"] == "confirmed"}
    changed = []
    for flag, ids_str, want in (("enable", args.enable, True), ("disable", args.disable, False)):
        if not ids_str:
            continue
        for sid in [s.strip() for s in ids_str.split(",") if s.strip()]:
            if sid not in ALL_SECTION_IDS:
                raise DDError(f"未知章节 id：{sid!r}（合法集合见 dd.py MANIFEST_DEFAULTS / SKILL.md 命令速查）")
            for s in ledger["manifest"]["sections"]:
                if s["id"] == sid:
                    if single and s["doc"] == "analysis":
                        raise DDError(f"单文档模式无分析文档，不可调整章节 {sid}",
                                      next_="仅调整 design 文档的章节 id")
                    if s["doc"] in confirmed_docs:
                        # 已确认文档的章节清单锁定：启用/停用都会使确认时的门禁
                        # 与文档现状脱节（停用削弱依据，启用引入未写章节）
                        raise DDError(
                            f"章节 {sid} 属于已 confirmed 的 {s['doc']} 文档，清单已锁定",
                            next_=f"如确需调整：先 dd.py reopen --doc {s['doc']} --reason \"<原因>\" 解除锁定后再改清单并重走确认")
                    if s["enabled"] != want:
                        s["enabled"] = want
                        changed.append(f"{sid}→{'on' if want else 'off'}")
                    break
    if not args.reason:
        raise DDError("--reason 必填（记录裁剪理由，供审计）")
    if changed:
        ledger["manifest"]["reason"] = args.reason
        add_history(ledger, "manifest", f"{','.join(changed)}  reason={args.reason}")
        save_ledger(repo, ledger)
        print(f"== manifest ==  {', '.join(changed)}  reason: {args.reason}")
    else:
        print("== manifest ==  无变化（目标状态已是现状）")
    on = [s["id"] for s in ledger["manifest"]["sections"] if s["enabled"]]
    off = [s["id"] for s in ledger["manifest"]["sections"] if not s["enabled"]]
    print(f"启用：{'、'.join(on) or '（无）'}")
    print(f"停用：{'、'.join(off) or '（无）'}")
    return EXIT_OK, "章节清单已更新；check 门禁将只校验启用章节"


def cmd_status(args, repo: Path) -> tuple[int, str]:
    feat = _arg_feature(args)
    ledger = load_ledger(repo, feat)
    stats = question_stats(ledger)
    frontier, blocked = compute_frontier(ledger["questions"])
    _print_overview(ledger, stats)
    doc_keys = ("design",) if is_single_mode(ledger) else ("analysis", "design")
    for dk in doc_keys:
        d = ledger["docs"][dk]
        extra = f"  confirmed_at={d['confirmed_at']}" if d["status"] == "confirmed" else ""
        print(f"  [{dk}] {d['status']:<9} {d['path']}{extra}")
    by_dim: dict[str, int] = {}
    for q in ledger["questions"]:
        if q["status"] == "open":
            by_dim[q["dimension"]] = by_dim.get(q["dimension"], 0) + 1
    if by_dim:
        print("open 按维度：" + "、".join(f"{k}×{v}" for k, v in sorted(by_dim.items())))
    if frontier:
        print(f"frontier（{len(frontier)}）：" + "、".join(q["id"] for q in frontier))
    if blocked:
        print(f"被阻塞（{len(blocked)}）：" + "、".join(q["id"] for q, _ in blocked))
    open_facts = [q for q in ledger["questions"] if q["status"] == "open" and q.get("facts")]
    if open_facts:
        print("open 问题的自查事实（--facts）：")
        for q in open_facts:
            print(f"  · {q['id']} {q['facts']}")
    kb = ledger["kb"]
    print(f"知识库：primary={kb.get('primary') or '（无，降级读码）'}"
          + (f"  openwiki_mcp={kb.get('openwiki_mcp')}" if kb.get("openwiki_mcp") else ""))
    std_docs = kb.get("standards_docs") or []
    if std_docs:
        print("规范文档：" + "、".join(e["path"] for e in std_docs)
              + "（命名/码值以它们为准）")
    ctx_docs = kb.get("context_docs") or []
    if ctx_docs:
        print("领域术语表：" + "、".join(e["path"] for e in ctx_docs)
              + "（拷问期对照挑刺，只读不改）")
    for line in cards_status_lines(repo, ledger):
        print(line)
    ref_docs = kb.get("ref_docs") or []
    if ref_docs:
        print("补充参考文档：" + "、".join(e["path"] for e in ref_docs) + "（分析前通读）")
    for h in ledger["history"][-5:]:
        print(f"  · {h['at']} {h['event']} {h['detail']}")
    cur_feat = ledger["project"]["feature"]
    others = [(f, p) for f, p in list_feature_ledgers(repo) if f != cur_feat]
    if others:
        tags = []
        for f, p in others:
            try:
                ph = json.loads(p.read_text(encoding="utf-8")).get("phase", "?")
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                ph = "损坏"
            tags.append(f"{f}({ph})")
        print(f"其他特性（{len(others)}）：{'、'.join(tags)}（传 --feature <slug> 切换查看/操作）")
    print(f"产物目录：{artifact_dir(repo)}")
    print(f"台账：{ledger_path(repo, feat or cur_feat)}")
    return EXIT_OK, _guide(repo, ledger)
