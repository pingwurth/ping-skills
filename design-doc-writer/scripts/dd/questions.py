"""提问与作答：q-add（含 stdin 批次与带 id 修订）、q-answer（ADR 分配与编号绑定）、
frontier 轮次。只动台账，不碰文档。"""
from __future__ import annotations

import graphlib
import json
import re
import sys
from pathlib import Path

from .cards import intake_guide
from .ledger import (
    ADR_FILE_RE, DDError, DIMENSIONS, EXIT_FLOW, EXIT_OK, FRONTIER_SOFT_LIMIT, STAGES,
    _arg_feature, _print_overview, add_history, compute_frontier, is_single_mode, load_ledger,
    next_adr_number, next_qid, now_iso, q_by_id, question_stats, save_ledger
)


def _write_question_fields(ledger: dict, q: dict, spec: dict) -> None:
    """把 spec 里出现的字段校验后写进 q，没出现的沿用 q 现有值（新增与修订共用一套校验）。"""
    dim = spec.get("dimension", q.get("dimension", ""))
    if dim not in DIMENSIONS:
        raise DDError(f"dimension 非法：{dim!r}（枚举见 SKILL.md / references/question-dimensions.md）",
                      next_="修正 dimension 后重试")
    q["dimension"] = dim
    for k in ("title", "body", "recommendation"):
        v = spec.get(k, q.get(k))
        if not isinstance(v, str) or not v:
            raise DDError(f"问题缺少必填字段 {k}",
                          next_="每个问题都要有 title/body/recommendation（grilling：每题必附推荐答案）")
        q[k] = v
    deps_raw = spec.get("depends_on", q.get("depends_on", [])) or []
    if isinstance(deps_raw, str):
        deps_raw = [d.strip() for d in deps_raw.split(",") if d.strip()]
    if not isinstance(deps_raw, list):
        raise DDError("depends_on 须为问题 id 列表", next_="写成 [\"Q001\", \"Q002\"] 或逗号分隔的字符串")
    by_id = q_by_id(ledger)
    for d in deps_raw:
        if d not in by_id:
            raise DDError(f"depends_on 引用不存在的问题：{d}", next_="依赖只能指向已存在的问题 id")
    deps = list(dict.fromkeys(deps_raw))
    if q["id"] in deps:
        raise DDError("问题不能依赖自身")
    q["depends_on"] = deps
    q["round"] = 1 + max([by_id[d]["round"] for d in deps], default=0)
    # stage 记问题属于哪一轮拷问（防空过守卫据此判断设计拷问是否真做过）；缺省按当前阶段推
    stage = spec.get("stage") or q.get("stage") or (
        "design" if ledger["phase"] in ("design-grilling", "design-doc") else "requirements")
    if stage not in STAGES:
        raise DDError(f"stage 非法：{stage!r}（合法：{'|'.join(STAGES)}）",
                      next_="修正 stage 后重试（需求拷问的问题填 requirements，设计拷问的填 design）")
    q["stage"] = stage
    q["facts"] = spec.get("facts", q.get("facts")) or None


def _add_one_question(ledger: dict, spec: dict) -> tuple[str, bool]:
    """新增问题；批次条目带 id 时修订既有 open 问题。返回 (问题 id, 是否修订)。"""
    if not isinstance(spec, dict):
        raise DDError("批次条目须为 JSON 对象", next_="检查 questions.json：每条是带 dimension/title/body/recommendation 的对象")
    by_id = q_by_id(ledger)
    if spec.get("id"):
        # 修订：题干写坏了不必 drop 重加。已答 / 延期 / 裁剪的不许改——那是动用户拍过的板
        qid = spec["id"]
        if not isinstance(qid, str) or qid not in by_id:
            raise DDError(f"要修订的问题不存在：{qid!r}", next_="id 须为台账里已有的问题（dd.py status 可查）")
        if by_id[qid]["status"] != "open":
            raise DDError(f"{qid} 状态为 {by_id[qid]['status']}，只能修订 open 问题",
                          next_="已答问题用 q-answer 重答；延期的问题先 q-answer 答掉")
        _write_question_fields(ledger, by_id[qid], spec)
        return qid, True
    q = {"id": next_qid(ledger), "status": "open", "answer": None, "answered_at": None, "adr": None}
    _write_question_fields(ledger, q, spec)
    ledger["questions"].append(q)
    # 防环校验由 cmd_q_add 在整批加完后做一次（新增节点的依赖只指向现存 id，不可能成环；
    # 修订能改既有节点的依赖，成环在那里拦；每问全量 DFS 是 O(B·(N+B)) 的无谓开销）
    return q["id"], False


def _load_batch(path: str, hint: str) -> list:
    """--batch 的 JSON：文件路径，或 `-` 读 stdin（配 <<'EOF' 引号定界符，shell 不展开任何字符）。"""
    if path == "-" and sys.stdin.isatty():
        raise DDError("--batch - 要从 stdin 读 JSON，但当前是终端",
                      next_="用 heredoc 或管道喂入：dd.py q-add --batch - <<'EOF' … EOF")
    try:
        batch = json.loads(sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise DDError(f"--batch 读取失败（须 UTF-8 JSON 数组）：{e}", next_=hint) from e
    if not isinstance(batch, list) or not batch:
        raise DDError("--batch 须为非空 JSON 数组", next_=hint)
    return batch


def _assert_acyclic(ledger: dict) -> None:
    """graphlib 一次迭代遍历做防环（CycleError 自带完整环路径）。"""
    by_id = q_by_id(ledger)
    graph = {qid: [d for d in q.get("depends_on", []) if d in by_id] for qid, q in by_id.items()}
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError as e:
        raise DDError(f"依赖成环：{e.args[0]}", next_="检查 depends_on，依赖必须无环") from e


def cmd_q_add(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    if ledger["phase"] == "intake":
        # 指引必须可直接执行：kb-scan 不改阶段，只有 phase 命令能解锁 intake。intake 的下一步随知识卡关联的状态变
        # （目标库有索引又没做关联时，phase analyzing 自己就会被关卡拒）——与 status 的 next_step 同源
        raise DDError("phase=intake，先完成输入收集（kb-scan 与事实调研）再提问",
                      next_=intake_guide(repo, ledger))
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态", next_="流程已完成；如需修订请先 dd.py reopen --reason \"<原因>\"，或 init 新特性")
    auto = False
    if ledger["phase"] == "analyzing":
        ledger["phase"] = "grilling"
        auto = True
        add_history(ledger, "phase", "analyzing→grilling（q-add 自动推进）")

    ids: list[str] = []
    revised: list[str] = []
    if args.batch:
        # 组合守卫：混传即报错，不再静默丢弃单问题参数
        if any([args.dimension, args.title, args.body, args.recommendation,
                args.depends_on, args.facts, args.stage]):
            raise DDError("--batch 与单问题参数（--dimension/--title/--body/"
                          "--recommendation/--depends-on/--facts/--stage）互斥",
                          next_="批量走 questions.json；单条提问去掉 --batch")
        batch = _load_batch(args.batch, "检查 questions.json 路径与格式（对象数组，按依赖顺序；条目带 id 表示修订该 open 问题）")
        for spec in batch:
            qid, rev = _add_one_question(ledger, spec)
            (revised if rev else ids).append(qid)
        if revised:
            add_history(ledger, "q-edit", "、".join(revised))
    else:
        spec = {"dimension": args.dimension, "title": args.title, "body": args.body,
                "recommendation": args.recommendation, "depends_on": args.depends_on,
                "facts": args.facts, "stage": args.stage}
        ids.append(_add_one_question(ledger, spec)[0])
    _assert_acyclic(ledger)  # 整批一次（含手编台账、修订改依赖等异常输入的兜底）
    if ids:
        add_history(ledger, "q-add", "、".join(ids) + (f"（共 {len(ids)} 条）" if len(ids) > 1 else ""))
    save_ledger(repo, ledger)
    print(f"== q-add ==  新增：{'、'.join(ids) or '（无）'}"
          + (f"  修订：{'、'.join(revised)}" if revised else "")
          + ("（analyzing→grilling 自动推进）" if auto else ""))
    if ledger["phase"] in ("grilling", "design-grilling"):
        # 拷问阶段自带 frontier：问题识别完毕可以直接开问，省掉一次单独的 dd.py frontier
        frontier, blocked = _frontier_state(ledger)
        print(_brief_line(frontier, blocked))
        if frontier:
            return EXIT_OK, (f"问题识别完毕就直接开问：frontier 现有 {len(frontier)} 题（见上），"
                             "还没问完的继续 dd.py q-add")
    return EXIT_OK, "继续 q-add 直到问题识别完毕，然后 dd.py frontier 取本轮问题"


def _cleared_adr_note(repo: Path, adr: dict | None) -> str:
    """ADR 分配被清除时的摘要后缀。文件已落盘就点名：此后门禁只对账台账里的分配，
    不再报这个文件，不删就成了没人认领的 ADR。"""
    if not adr:
        return ""
    path = adr.get("path", "")
    if (repo / path).is_file():
        return f"已清除 ADR 分配，{path} 不再被引用，请删除该文件"
    return "已清除 ADR 分配"


def _apply_renames(repo: Path, renames: list[tuple[str, str]]) -> None:
    """台账落盘成功后再改 ADR 文件名（批量中途失败不留半截）；目标已存在则不动旧文件。"""
    for old, new in renames:
        if (repo / old).is_file() and not (repo / new).exists():
            (repo / old).rename(repo / new)


def _apply_one_answer(repo: Path, ledger: dict, spec: dict,
                      renames: list[tuple[str, str]]) -> tuple[str, str | None]:
    """将单条答复/延期/裁剪应用到内存中的 ledger，返回 (输出摘要, 新分配 ADR 路径或 None)。

    renames：重答换 slug 时的 ADR 文件改名 (旧路径, 新路径)，由调用方在台账落盘成功后执行。
    """
    if not isinstance(spec, dict):
        raise DDError("回答项须为 JSON 对象", next_="检查 answers.json 数组元素格式")
    qid = spec.get("id")
    if not isinstance(qid, str) or not qid.strip():
        raise DDError("缺少问题 id", next_="每项须提供有效 id（如 Q001）")
    qid = qid.strip()

    answer = spec.get("answer")
    defer = bool(spec.get("defer"))
    drop = bool(spec.get("drop"))
    reason = spec.get("reason")
    adr = bool(spec.get("adr"))
    adr_slug = spec.get("adr_slug")
    no_adr = bool(spec.get("no_adr"))

    chosen = sum(1 for x in (bool(answer), defer, drop) if x)
    if chosen == 0:
        raise DDError(f"{qid} 须提供 --answer <决策>、--defer --reason <原因> 或 --drop --reason <原因>")
    if chosen > 1:
        raise DDError(f"{qid}：--answer / --defer / --drop 三者互斥")
    if (defer or drop) and (not isinstance(reason, str) or not reason.strip()):
        flag = "--defer" if defer else "--drop"
        raise DDError(f"{qid}：{flag} 须同时给 --reason")
    if adr and not answer:
        raise DDError(f"{qid}：--adr 只能搭配 --answer（先有决策才有 ADR）")
    if no_adr and not answer:
        raise DDError(f"{qid}：--no-adr 只能搭配 --answer（--defer/--drop 会自动清除 ADR 分配）")
    if adr and no_adr:
        raise DDError(f"{qid}：--adr 与 --no-adr 互斥")
    if reason and not (defer or drop):
        raise DDError(f"{qid}：--reason 仅搭配 --defer 或 --drop（作答的依据写在决策文本里）")
    if adr_slug and not adr:
        raise DDError(f"{qid}：--adr-slug 仅搭配 --adr")

    q = q_by_id(ledger).get(qid)
    if q is None:
        raise DDError(f"问题不存在：{qid}", next_="dd.py status 查看台账中的问题 id")

    if defer or drop:
        target_status = "deferred" if defer else "dropped"
        verb = "延期" if defer else "裁剪"
        repeat = q["status"] == target_status
        adr_cleared = bool((q.get("adr") or {}).get("needed"))
        cleared = _cleared_adr_note(repo, q.get("adr"))
        q["status"] = target_status
        q["answer"] = None
        q["answered_at"] = None
        if adr_cleared:
            q["adr"] = None  # 决策撤回/裁剪：ADR 分配随之清除
        reason_s = reason.strip()
        add_history(ledger, "q-answer",
                    f"{qid} {verb}{'（重新' + verb + '）' if repeat else ''}：{reason_s}"
                    + ("；清除过期 ADR 分配" if adr_cleared else ""))
        summary = f"{qid} → {target_status}（{reason_s}）" + (f"；{cleared}" if cleared else "")
        return summary, None

    if not isinstance(answer, str) or not answer.strip():
        raise DDError(f"{qid}：--answer 须为非空字符串")
    re_answer = q["status"] == "answered"
    adr_note = ""
    assigned_adr: str | None = None
    if no_adr:
        cleared = _cleared_adr_note(repo, q.get("adr"))
        if cleared:
            q["adr"] = None  # 决策不再需要 ADR：清除分配，防过期路径造成永久 adr-file FAIL
            adr_note = f"  {cleared}"
    elif adr:
        if not isinstance(adr_slug, str) or not re.fullmatch(r"[a-z0-9\-]+", adr_slug):
            raise DDError(f"{qid}：--adr-slug 须为小写 ascii（[a-z0-9-]）",
                          next_="例如 async-export-job")
        old = q.get("adr") or {}
        # 重答沿用原编号：ADR 号绑定问题，决策表里的 ADR-NNNN 引用不失效；换 slug 时旧文件同步改名
        m = ADR_FILE_RE.match(Path(old.get("path", "")).name)
        n = int(m.group(1)) if m else next_adr_number(repo, ledger)
        adr_path = f"{ledger['adrs_dir'].rstrip('/')}/{n:04d}-{adr_slug}.md"
        if old.get("path") and old["path"] != adr_path:
            renames.append((old["path"], adr_path))
        q["adr"] = {"needed": True, "path": adr_path}
        adr_note = f"  ADR 分配：{adr_path}"
        assigned_adr = adr_path
    q["status"] = "answered"
    q["answer"] = answer
    q["answered_at"] = now_iso()
    add_history(ledger, "q-answer",
                f"{qid} {'重答' if re_answer else '决策'}：{answer}"
                + (f"  adr={q['adr']['path']}" if q.get("adr") else ""))
    summary = f"{qid} → answered（{'重答，' if re_answer else ''}{answer}）{adr_note}"
    return summary, assigned_adr


def cmd_q_answer(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    if ledger["phase"] in ("intake", "analyzing"):
        raise DDError(f"phase={ledger['phase']}，问题作答发生在 grilling 及之后",
                      next_="先 q-add 识别问题进入 grilling")
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态",
                      next_="如需修订请先 dd.py reopen --reason \"<原因>\"")

    if args.batch:
        if any([args.id, args.answer, args.defer, args.drop, args.reason,
                args.adr, args.adr_slug, args.no_adr]):
            raise DDError("--batch 与单问题参数（id/--answer/--defer/--drop/--reason/--adr/--adr-slug/--no-adr）互斥",
                          next_="批量走 answers.json；单条作答去掉 --batch")
        batch = _load_batch(args.batch, "检查 answers.json 路径与格式（非空 JSON 对象数组）")
        summaries: list[str] = []
        assigned_adrs: list[str] = []
        renames: list[tuple[str, str]] = []
        for spec in batch:
            s, ap = _apply_one_answer(repo, ledger, spec, renames)
            summaries.append(s)
            if ap:
                assigned_adrs.append(ap)
        save_ledger(repo, ledger)
        _apply_renames(repo, renames)
        print(f"== q-answer（批量 {len(summaries)} 条）==")
        for s in summaries:
            print(f"  {s}")
        tail = ""
        if ledger["phase"] in ("grilling", "design-grilling"):
            tail = _frontier_tail(ledger)
        if assigned_adrs:
            return EXIT_OK, (f"立即按 references/doc-templates.md 的 ADR 模板写 {'、'.join(assigned_adrs)}（一段即可）；"
                             f"然后{tail or '继续 dd.py frontier'}")
        return EXIT_OK, tail or "继续处理 frontier：dd.py frontier"

    if not args.id:
        raise DDError("须提供问题 id 或 --batch <answers.json>",
                      next_="dd.py q-answer Q001 --answer \"<决策>\" 或 dd.py q-answer --batch answers.json")
    spec = {
        "id": args.id, "answer": args.answer, "defer": args.defer, "drop": args.drop,
        "reason": args.reason, "adr": args.adr, "adr_slug": args.adr_slug, "no_adr": args.no_adr,
    }
    renames: list[tuple[str, str]] = []
    summary, assigned_adr = _apply_one_answer(repo, ledger, spec, renames)
    save_ledger(repo, ledger)
    _apply_renames(repo, renames)
    print(f"== q-answer ==  {summary}")
    tail = _frontier_tail(ledger) if ledger["phase"] in ("grilling", "design-grilling") else ""
    if args.defer and not tail:
        return EXIT_OK, "继续 dd.py frontier；延期问题会阻塞其下游，分析文档需 [延期:Qxxx] 标注"
    if args.drop and not tail:
        return EXIT_OK, "已裁剪问题（不再阻塞下游与门禁）；继续 dd.py frontier"
    if assigned_adr:
        return EXIT_OK, (f"立即按 references/doc-templates.md 的 ADR 模板写 {assigned_adr}（一段即可）；"
                         f"然后{tail or '继续 dd.py frontier'}")
    return EXIT_OK, tail or "继续处理 frontier：dd.py frontier"


LAST_FRONTIER: dict = {}  # 最近一次 frontier 计算的结构化结果（--json 用）
DISCIPLINE_HINT = ("纪律：每轮答复后检视是否催生新分支（q-add 挂 depends_on）；术语冲突当场挑明、"
                   "模糊词给规范词、拿代码事实对质用户口述（详见 references/question-dimensions.md）")


def _frontier_state(ledger: dict) -> tuple[list, list]:
    """算 frontier 并留下结构化结果（LAST_FRONTIER）。"""
    global LAST_FRONTIER
    frontier, blocked = compute_frontier(ledger["questions"])
    LAST_FRONTIER = {
        "frontier": [{"id": q["id"], "dimension": q["dimension"], "title": q["title"]} for q in frontier],
        "blocked": [{"id": q["id"], "waiting": [d["id"] for d in deps]} for q, deps in blocked],
    }
    return frontier, blocked


def _ask_hint(frontier: list) -> str:
    return (f"把 {len(frontier)} 题按 grilling 格式提问（超 {FRONTIER_SOFT_LIMIT} 题建议分批每轮 3~{FRONTIER_SOFT_LIMIT} 题；"
            f"❓ {frontier[0]['id']} - **标题**: 题干 + ➡️ 推荐答案，题间 --- 分隔），用户答复后 dd.py q-answer（多题可用 --batch）")


def _cleared_hint(ledger: dict) -> str:
    """frontier 清零后的收尾指引：给出的 phase 指令必须本身合法（PHASE_EDGES 可达）。"""
    cur = ledger["phase"]
    if cur == "design-grilling":
        has_design = any(q.get("stage") == "design" for q in ledger["questions"])
        tail = "" if has_design else "（台账里没有设计阶段问题，进入时须带 --reason \"<已逐维度核查且用户确认的摘要>\"）"
        return ("向用户复述完整设计理解求 shared-understanding 确认，"
                f"确认后 dd.py phase design-doc{tail}")
    target_doc_phase = "design-doc" if is_single_mode(ledger) else "analysis-doc"
    if cur == "grilling":
        return (f"frontier 已清零：向用户复述完整理解求 shared-understanding 确认，"
                f"确认后 dd.py phase {target_doc_phase}")
    if cur == "analyzing":
        return (f"frontier 已清零：向用户复述完整理解求确认，随后依次 "
                f"dd.py phase grilling、dd.py phase {target_doc_phase}"
                f"（analyzing 不能直达 {target_doc_phase}，需经 grilling）")
    return f"frontier 已清零；当前阶段 {cur} 无需再取轮，按 dd.py status 的 next_step 推进"


def _brief_line(frontier: list, blocked: list) -> str:
    """q-add / q-answer 收尾时的一行 frontier 摘要。"""
    line = (f"frontier（{len(frontier)}）：{'、'.join(q['id'] for q in frontier)}" if frontier
            else "frontier 已清零")
    if blocked:
        line += "；被阻塞：" + "、".join(f"{q['id']}（等 {'、'.join(d['id'] for d in deps)}）" for q, deps in blocked)
    return line


def _frontier_tail(ledger: dict) -> str:
    """q-answer 在拷问阶段的收尾：打印一行 frontier，返回对应的 next_step。"""
    frontier, blocked = _frontier_state(ledger)
    print(_brief_line(frontier, blocked))
    if frontier:
        return _ask_hint(frontier)
    if blocked:
        return ("无新问题可问但有被阻塞问题：请用户处理被延期依赖（q-answer 答掉或维持延期），"
                "或裁剪掉下游问题（dd.py q-answer <QID> --drop --reason \"<原因>\"）")
    return _cleared_hint(ledger)


def cmd_frontier(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    stats = question_stats(ledger)
    frontier, blocked = _frontier_state(ledger)
    _print_overview(ledger, stats)
    if frontier:
        print(f"本轮 frontier（{len(frontier)}）：")
        for q in frontier:
            print(f"  {q['id']} [{q['dimension']}] {q['title']}")
            if q.get("facts"):  # q-add --facts 记录的自查事实，提问时要用
                print(f"      事实：{q['facts']}")
        if len(frontier) > FRONTIER_SOFT_LIMIT:
            print(f"提示：当前可问 {len(frontier)} 题，建议每轮控制在 3~{FRONTIER_SOFT_LIMIT} 题按维度分批提问，避免一次抛题过多")
        print(DISCIPLINE_HINT)  # 每轮都在上下文里：拷问纪律不靠 LLM 记得去读 references
    if blocked:
        print(f"被阻塞（{len(blocked)}）：" + "、".join(
            f"{q['id']}（等 {'、'.join(d['id'] + ('延期中' if d['status'] == 'deferred' else '') for d in deps)}）"
            for q, deps in blocked))
    if frontier:
        return EXIT_FLOW, (f"把上述 {len(frontier)} 题按 grilling 格式提问（超 {FRONTIER_SOFT_LIMIT} 题建议分批每轮 3~{FRONTIER_SOFT_LIMIT} 题；"
                           f"❓ {frontier[0]['id']} - **标题**: 题干 + ➡️ 推荐答案，题间 --- 分隔），用户答复后 dd.py q-answer（多题可用 --batch）")
    if blocked:
        return EXIT_FLOW, ("无新问题可问但有被阻塞问题：请用户处理被延期依赖（q-answer 答掉或维持延期），"
                           "或裁剪掉下游问题（dd.py q-answer <QID> --drop --reason \"<原因>\"）")
    # compute_frontier 把每个 open 问题划入 frontier 或 blocked，此处必然清零
    return EXIT_OK, _cleared_hint(ledger)
