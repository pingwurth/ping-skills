"""子命令处理器: start / resume / submit / answer(协议驱动) 与 status / runs / report(直接输出)。

错误分两类:
    StepError : 可预期错误(输入不合法 / 状态缺失 / 错序或被拒的提交), 携带 Decision(exit 3)
    其余异常 : 内部错误(知识库坏、模板缺、章程含禁用词), 由 cli 统一转 exit 2
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import buildfiles, chain, config, gitops, knowledge, ledger, locate, report, router, submits
from .models import Decision, Route, State
from .state import StateStore, create_run_dir, resolve_run_dir, runs_home
from .words import banned_hits, mask_banned

MAX_ERRORS_SHOWN = 15


class StepError(Exception):
    def __init__(self, decision: Decision):
        self.decision = decision
        super().__init__(decision.summary)


@dataclass
class EmitContext:
    run_dir: Optional[Path] = None
    state: Optional[State] = None


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def state_error(summary: str, question: Optional[str] = None) -> Decision:
    # 说明会回显提交里的原值(行号、状态、编号): 原值带禁用词就遮蔽 —— 拒收说明本身必须发得出去
    summary = mask_banned(summary)
    return Decision(status="failed", exit_code=config.EXIT_STATE, summary=summary, route=Route.ASK_USER,
                    reason="输入或状态不合法", question=mask_banned(question) if question else summary)


def internal_error(exc: BaseException) -> Decision:
    text = mask_banned(f"脚本内部错误: {exc}")       # 异常文本可能带着被审仓库的路径
    return Decision(status="failed", exit_code=config.EXIT_ERROR, summary=text, route=Route.ASK_USER,
                    reason="内部错误", question=f"{text}\n查看运行目录 logs/ 下的日志")


def _pick(items: list, token: object, what: str):
    """按 1 起的编号取一项。0、负数、非整数、越界一律拒 —— Python 的负索引会静默取到倒数第几项。"""
    try:
        number = int(str(token if token is not None else "").strip())
    except ValueError:
        number = 0
    if not 1 <= number <= len(items):
        raise StepError(state_error(f"{what} 要是 1 到 {len(items)} 的编号, 收到 {token!r}"))
    return items[number - 1]


def _discard_new_entries(run_dir: Path, existing: set) -> None:
    """只删 start 这次在 run_dir 里新建的条目; 用户指定的目录里原有的东西一个不碰。"""
    for entry in run_dir.iterdir():
        if entry.name in existing:
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# 共用
# --------------------------------------------------------------------------- #
def _resolve_run_dir(args, include_done: bool = False) -> Path:
    run_dir = resolve_run_dir(getattr(args, "run_dir", None), Path.cwd(), include_done=include_done)
    if run_dir is None or not (run_dir / config.STATE_FILENAME).is_file():
        raise StepError(state_error(
            "没有找到运行目录。先 start --function <函数名> 开始一次运行；继续已有的运行用 --run-dir 指定它"
            "（runs 子命令可以列出）。"))
    return run_dir


def _load(store: StateStore) -> State:
    state = store.load()
    if state is None:
        raise StepError(state_error(f"state.json 缺失或已损坏: {store.path}"))
    return state


def _root(state: State) -> Path:
    root = Path((state.repo or {}).get("root") or "")
    if not root.is_dir():
        raise StepError(state_error(f"被审仓库目录不存在: {root}"))
    return root


def _sync(state: State) -> None:
    state.cursor["awaiting"] = "" if state.is_done else submits.AWAITING.get(state.phase, "")


def _snapshot(state: State) -> str:
    return json.dumps(state.to_dict(), ensure_ascii=False, sort_keys=True)


def _route(store: StateStore, state: State, run_dir: Path, root: Path, note: str = "") -> Decision:
    """派生下一步; 路由改了状态(验证收尾、报告完成)就落盘。"""
    before = _snapshot(state)
    decision = router.decide(state, run_dir, root)
    if note:
        decision.summary = f"{decision.summary}；{note}"
    if _snapshot(state) != before or decision.route == Route.FINISH:
        _sync(state)
        state.updated_at = now()
        store.save(state)
    return decision


def _drift_gate(store: StateStore, state: State, run_dir: Path, root: Path) -> tuple:
    """锚点文件变了 → 追问; 其它清单文件变了 → 记下、把其上的候选标 stale、继续。

    返回 (追问的 Decision 或 None, 给下一步摘要带的一句话说明)。
    """
    if state.is_done or state.phase == "locate" or state.pending_question:
        return None, ""
    if state.phase == "chain":          # 文件清单要到 chain 落账才冻结: 这之前只核对锚点文件
        return _chain_drift(state, run_dir, root)
    if not (state.chain or {}).get("files"):
        return None, ""
    changed = chain.check_drift(state, root)
    if not changed:
        return None, ""
    note = f"{len(changed)} 个被审文件在运行期间变更过, 其上的候选已标待复核"
    if state.anchor.get("file") in changed:
        state.pending_question = {"key": "drift", "at": now(), "changed": changed}
        return router.ask_decision(state, run_dir), ""
    chain.acknowledge_drift(state, root, changed)
    store.save(state)
    return None, note


def _chain_drift(state: State, run_dir: Path, root: Path) -> tuple:
    """chain 落账前清单还没冻结: 只核对锚点文件(定位时记下的哈希)。

    不核对的话, 目标函数在这段时间被改名或删除后 chain 提交永远被拒, 运行却没有出口。
    """
    rel = (state.anchor or {}).get("file") or ""
    recorded = (state.anchor or {}).get("sha256")
    if not rel or not recorded or chain.sha256_file(root / rel) == recorded:
        return None, ""
    state.pending_question = {"key": "drift", "at": now(), "changed": [rel], "before_chain": True}
    return router.ask_decision(state, run_dir), ""


def _anchor(state: State, candidate: dict) -> None:
    """锚定目标函数并扫出构建文件里声明的依赖。"""
    root = Path(state.repo["root"])
    anchor = state.anchor
    for key in ("file", "line", "text", "type", "lang"):
        if key in candidate:
            anchor[key] = candidate[key]
    anchor["snippet"] = candidate.get("text", "")
    if not anchor.get("qualifier") and candidate.get("type"):
        anchor["qualifier"] = candidate["type"]     # 用户只给了函数名: 记下声明所在的类型
    anchor.pop("candidates", None)
    anchor["sha256"] = chain.sha256_file(root / anchor["file"])     # chain 落账前, 漂移闸比对的基线
    state.stack = {"declared": buildfiles.declared(root, anchor["file"]), "items": [], "ignored": []}
    state.chain = {"tech": [], "files": {}}


def _note_candidate_hashes(candidates: list, root: Path) -> None:
    """记下扫描时各候选文件的哈希: 追问可能挂很久, 选编号时拿它核对文件变没变。"""
    hashes: dict = {}
    for candidate in candidates:
        rel = candidate["file"]
        if rel not in hashes:
            hashes[rel] = chain.sha256_file(root / rel)
        candidate["sha256"] = hashes[rel]


def _undecodable(text: str) -> bool:
    """路径里有按 UTF-8 解不出的字节(os 用代理字符表示它们)。"""
    return any(chr(0xD800) <= ch <= chr(0xDFFF) for ch in text)


def _progress(state: State) -> dict:
    cov = state.coverage or {}
    kn = state.knowledge or {}
    units = state.cursor.get("verify_units") or []
    return {
        "checklist": [len(cov.get("checklist") or {}), len(kn.get("checklist") or [])],
        "pitfalls": [len(cov.get("pitfalls") or {}), len(kn.get("selected") or [])],
        "angles": [sum(1 for k in (cov.get("final") or {}) if not k.startswith("GAP-")), len(config.FINAL_ANGLES)],
        "gap_rounds": sum(1 for k in (cov.get("final") or {}) if k.startswith("GAP-")),
        "verify_units": [sum(1 for u in units if u.get("done")), len(units)],
        "rounds": len((state.accounting or {}).get("round_history") or []),
    }


# --------------------------------------------------------------------------- #
# start / resume
# --------------------------------------------------------------------------- #
def cmd_start(args) -> tuple:
    cwd = Path(args.repo).resolve() if args.repo else Path.cwd()
    if not cwd.is_dir():
        raise StepError(state_error(f"--repo 不是目录: {cwd}"))
    if _undecodable(str(cwd)):
        # 路径会写进提示词与 state.json: 解不出的字节写不进 UTF-8, 与其跑到一半崩, 不如一开始就说清楚
        raise StepError(state_error(
            "仓库路径里有不是合法 UTF-8 的字符, 本技能处理不了: "
            f"{os.fsencode(str(cwd))!r}。把仓库放到路径全是 UTF-8 的位置再试"))
    run_dir_text = str(Path(args.run_dir).resolve()) if args.run_dir else str(runs_home())
    if banned_hits(run_dir_text):
        # 运行目录的路径原样进协议块的 instructions, 出口处撞上禁用词就是每一步都 exit 2
        raise StepError(state_error(
            "运行目录的路径里有提示词禁用词(它会原样进协议块的指令)。"
            + ("换一个 --run-dir 目录" if args.run_dir else "把 FBF_HOME 指到路径不含这个词的目录")))
    try:
        qualifier, name = locate.parse_target(args.function or "", cwd)
    except locate.LocateError as exc:
        raise StepError(state_error(str(exc))) from None
    root = gitops.repo_root(cwd) or cwd

    if not args.run_dir and not args.force:
        unfinished = resolve_run_dir(None, cwd)
        if unfinished is not None:
            raise StepError(state_error(
                f"这个仓库已有未完成的运行: {unfinished}。继续它: resume --run-dir {unfinished}；"
                f"重新开始: 加 --force。"))
    found = locate.scan(root, name, qualifier)
    candidates = found["candidates"]
    if not candidates:
        if found["type_hits"]:
            raise StepError(state_error(
                f"『{args.function}』是被声明的类型（类、接口、结构体等），不是函数。"
                f"请给出其中的函数: {args.function}.<函数名>"))
        where = f"，限定在 {qualifier} 内" if qualifier else ""
        raise StepError(state_error(f"全仓库没有找到函数 {name} 的声明{where}。"))
    try:
        checklist = knowledge.load_effective("checklist")
        pitfalls = knowledge.load_effective("pitfalls")
    except knowledge.KnowledgeError as exc:
        raise StepError(internal_error(f"知识库不可用: {exc}")) from None

    state = State(created_at=now(), target=args.function.strip())
    state.updated_at = state.created_at
    state.repo = {"cwd": str(cwd), "root": str(root), "is_git": gitops.is_git_repo(cwd),
                  "head": gitops.head_sha(root)}
    state.knowledge = {
        "checklist": checklist["entries"], "checklist_sha": checklist["sha"],
        "checklist_baseline": checklist["baseline"], "checklist_learned": checklist["learned"],
        "checklist_count": len(checklist["entries"]),
        "pitfalls": pitfalls["entries"], "pitfalls_sha": pitfalls["sha"],
        "pitfalls_baseline": pitfalls["baseline"], "pitfalls_learned": pitfalls["learned"],
        "pitfalls_count": len(pitfalls["entries"]),
        "selected": [], "uncovered": [], "proposals": [], "drafted": False}
    state.anchor = {"input": args.function.strip(), "name": name, "qualifier": qualifier or ""}
    if len(candidates) == 1:
        _anchor(state, candidates[0])
        state.phase = "chain"
    elif len(candidates) > config.MAX_LOCATE_CHOICES:
        raise StepError(state_error(
            f"『{args.function}』有 {len(candidates)} 处同名声明，太多了。请用 Class.method 限定到一处后再开始。"))
    else:
        _note_candidate_hashes(candidates, root)
        state.anchor["candidates"] = candidates
        state.phase = "locate"
        state.pending_question = {"key": "locate", "at": now()}
    # 输入与知识库都验过了才建目录: 被拒的 start 不在磁盘上留半截运行
    if args.run_dir:
        run_dir = Path(args.run_dir).resolve()
        if (run_dir / config.STATE_FILENAME).exists():
            raise StepError(state_error(f"--run-dir 里已经有一次运行: {run_dir}。换一个目录, 或 resume 它。"))
        created = not run_dir.is_dir()
        existing = set() if created else {entry.name for entry in run_dir.iterdir()}
        StateStore(run_dir).ensure_layout()
    else:
        run_dir, created, existing = create_run_dir(cwd), True, set()
    state.run_id, state.repo["slug"] = run_dir.name, Path(run_dir).parent.name
    store = StateStore(run_dir)
    _sync(state)
    store.save(state)
    try:
        decision = _route(store, state, run_dir, root)
    except Exception as exc:
        # 建好运行目录后出错: 不留半截运行(它挡住下一次 start, resume 又只会重复报同一个错)
        if created:
            shutil.rmtree(run_dir, ignore_errors=True)
        else:
            _discard_new_entries(run_dir, existing)
        raise StepError(internal_error(exc)) from None
    return decision, EmitContext(run_dir, state)


def cmd_resume(args) -> tuple:
    run_dir = _resolve_run_dir(args, include_done=True)
    store = StateStore(run_dir)
    with store.locked():
        state = _load(store)
        if state.is_done:
            decision = router.decide(state, run_dir, _root(state))
            return decision, EmitContext(run_dir, state)
        if state.pending_question:
            return router.ask_decision(state, run_dir), EmitContext(run_dir, state)
        root = _root(state)
        drifted, note = _drift_gate(store, state, run_dir, root)
        if drifted is not None:
            _sync(state)
            state.updated_at = now()
            store.save(state)
            return drifted, EmitContext(run_dir, state)
        decision = _route(store, state, run_dir, root, note)
    return decision, EmitContext(run_dir, state)


# --------------------------------------------------------------------------- #
# submit
# --------------------------------------------------------------------------- #
def _pending(state: State, kind: str) -> dict:
    """当前待办步骤的身份(错序即拒)。"""
    ctx: dict = {}
    index = state.cursor.get("item_index", 0)
    if kind == "check":
        if state.phase == "checklist":
            entries = (state.knowledge or {}).get("checklist") or []
        else:
            entries = submits.selected_entries(state)
        if index >= len(entries):
            raise StepError(state_error("当前没有待排查的条目 —— 提交与状态对不上, 请 resume"))
        ctx.update({"round": state.phase, "item": entries[index]["id"]})
    elif kind == "candidates":
        if state.phase == "sweep" and index < len(config.FINAL_ANGLES):
            ctx["angle"] = config.FINAL_ANGLES[index]
        elif state.phase == "gap":
            ctx["angle"] = "GAP"
    return ctx


def _submission_key(state: State, kind: str, ctx: dict) -> str:
    if kind == "check":
        return f"check/{ctx['round']}/{ctx['item']}"
    if kind == "candidates":
        return f"candidates/{state.cursor.get('round', 1)}/{ctx['angle']}"
    if kind == "verdicts":
        unit = ledger.next_unit(state)
        return f"verdicts/{unit['key'] if unit else '?'}"
    return "pitfalls/draft" if kind == "pitfalls" else kind


def _rejected(errs: list) -> Decision:
    body = "\n".join(f"- {e}" for e in errs[:MAX_ERRORS_SHOWN])
    if len(errs) > MAX_ERRORS_SHOWN:
        body += f"\n… 共 {len(errs)} 处, 先改前面的"
    return state_error(f"提交被拒(整份未落账), 改好后重交:\n{body}\n"
                       "改完执行上一步的提交命令; 手头没有命令就 resume 取回当前步骤")


def cmd_submit(args) -> tuple:
    kind = args.kind
    run_dir = _resolve_run_dir(args)
    store = StateStore(run_dir)
    with store.locked():
        state = _load(store)
        try:
            raw = Path(args.file).read_bytes()
        except OSError as exc:
            raise StepError(state_error(f"提交文件读取失败: {args.file} ({exc})")) from None
        digest = hashlib.sha256(raw).hexdigest()
        file_key = str(Path(args.file).resolve())
        # 幂等: 输出文件的路径就是步骤的身份(与提示词同名)。同一路径、字节相同的重投被吸收,
        # 直接给回当前的下一步; 换了内容则拒绝 —— 那一步已经落账。
        prior = next((s for s in state.submissions if s.get("file") == file_key), None)
        replay = prior is not None and prior.get("sha256") == digest
        if prior is not None and not replay:
            raise StepError(state_error(
                f"这一步({prior.get('key')})已经用另一份内容提交过并落账, 不能重交。"
                f"要更正结论请在收尾明细里说明"))
        root = _root(state)
        if replay:
            # 字节相同的重投: 与 resume 一样先过漂移闸 —— 重投不能绕过「目标文件变了」的追问
            drifted, note = _drift_gate(store, state, run_dir, root)
            if drifted is not None:
                _sync(state)
                state.updated_at = now()
                store.save(state)
                return drifted, EmitContext(run_dir, state)
            absorbed = "重复提交(字节相同)已吸收; "
            decision = _route(store, state, run_dir, root, note)
            decision.summary = absorbed + decision.summary
            return decision, EmitContext(run_dir, state)
        if state.is_done:
            raise StepError(state_error(f"运行已结束({state.phase}), 不再接受提交"))
        if state.pending_question:
            raise StepError(state_error(
                f"有未答复的追问({state.pending_question.get('key')}), 先用 answer 子命令答复再提交"))
        expected = submits.AWAITING.get(state.phase)
        if expected != kind:
            raise StepError(state_error(
                f"错序提交: 当前相位 {state.phase} 期待 {expected} 提交, 收到 {kind}。"
                f"请按协议块 next_step.submit 给出的命令提交"))
        drifted, note = _drift_gate(store, state, run_dir, root)
        if drifted is not None:
            _sync(state)
            state.updated_at = now()
            store.save(state)
            return drifted, EmitContext(run_dir, state)
        ctx = _pending(state, kind)
        if kind == "check" and (args.round != ctx["round"] or args.item != ctx["item"]):
            raise StepError(state_error(
                f"错序提交: 当前待办是 {ctx['round']} / {ctx['item']}, 收到 {args.round} / {args.item}"))
        if kind == "candidates" and not ctx.get("angle"):
            raise StepError(state_error("当前没有待扫描的角度 —— 提交与状态对不上, 请 resume"))
        try:
            data = submits.load_submission(Path(args.file), kind)
        except submits.SubmissionError as exc:
            raise StepError(state_error(str(exc))) from None
        errs = submits.validate(state, kind, data, root, ctx)
        if errs:
            raise StepError(_rejected(errs))
        key = _submission_key(state, kind, ctx)     # 入账前取: 入账会把当前验证单元标成完成
        record = submits.apply(state, kind, data, root, ctx)
        state.submissions.append({"seq": len(state.submissions) + 1, "kind": kind,
                                  "key": key, "file": file_key,
                                  "sha256": digest, "applied": True, "note": record, "at": now()})
        _sync(state)
        state.updated_at = now()
        store.save(state)
        decision = _route(store, state, run_dir, root, note)
    return decision, EmitContext(run_dir, state)


def _relocate(state: State, store: StateStore, run_dir: Path, root: Path) -> tuple:
    """追问挂着的时候目标文件变了: 按最新内容重扫、刷新候选, 再问一遍(追问保持未决)。

    过期的行号不能锚 —— 锚上去之后 chain 提交永远被拒, 运行却没有出口。
    """
    anchor = state.anchor
    candidates = locate.scan(root, anchor["name"], anchor.get("qualifier") or None)["candidates"]
    if not candidates:
        raise StepError(state_error(
            "目标文件在追问期间变更过, 按名字已经找不到它的声明(被改名或删除); 这场运行只能终止: "
            "--choice terminate"))
    if len(candidates) > config.MAX_LOCATE_CHOICES:
        raise StepError(state_error(
            f"目标文件在追问期间变更过, 现在有 {len(candidates)} 处同名声明, 太多了。"
            "请终止后用 Class.method 限定到一处再开始"))
    _note_candidate_hashes(candidates, root)
    anchor["candidates"] = candidates
    state.updated_at = now()
    store.save(state)
    decision = router.ask_decision(state, run_dir)
    decision.summary = "目标文件在追问期间变更过, 候选已按最新内容刷新; " + decision.summary
    decision.question += "\n（目标文件在追问期间变更过，上面的候选是按最新内容重新扫出来的，请按新的编号选择。）"
    return decision, EmitContext(run_dir, state)


# --------------------------------------------------------------------------- #
# answer
# --------------------------------------------------------------------------- #
def cmd_answer(args) -> tuple:
    run_dir = _resolve_run_dir(args)
    store = StateStore(run_dir)
    with store.locked():
        state = _load(store)
        pending = state.pending_question or {}
        if pending.get("key") != args.key:
            raise StepError(state_error(
                f"当前没有键为 {args.key} 的追问"
                + (f"(未决的是 {pending.get('key')})" if pending else "(没有未决的追问)") + "。先 resume 取得当前步骤"))
        root = _root(state)
        if args.choice == "terminate":                     # 任何追问都可以选终止
            state.phase = "aborted"
            note = "运行已终止"
        elif args.key == "locate":
            if args.choice != "pick":
                raise StepError(state_error(
                    f"locate 追问的 --choice 只能是 pick 或 terminate, 收到 {args.choice!r}"))
            candidate = _pick(state.anchor.get("candidates") or [], args.value, "--value")
            if chain.sha256_file(root / candidate["file"]) != candidate.get("sha256"):
                return _relocate(state, store, run_dir, root)     # 追问挂着的时候文件变了: 过期的行号不能锚
            _anchor(state, candidate)
            state.phase = "chain"
            note = f"已选定 {candidate['file']}:{candidate['line']}"
        elif args.key == "drift":
            if args.choice == "continue_stale":
                before_chain = bool(pending.get("before_chain"))
                if before_chain and not chain.decl_hits(state, root):
                    # chain 落账前函数被改名或删除: 之后交上来的 chain 只会被拒, 不能让它「继续」
                    raise StepError(state_error(
                        "目标函数所在文件变更后按名字已经找不到它的声明(被改名或删除), 这场运行只能终止: "
                        "--choice terminate"))
                chain.acknowledge_drift(state, root, pending.get("changed") or [])
                note = ("锚点文件已变更: 按函数名重新定位目标函数" if before_chain
                        else "锚点文件已变更: 其上的候选标为待复核, 按新内容继续")
            else:
                raise StepError(state_error(
                    f"drift 追问的 --choice 只能是 continue_stale 或 terminate, 收到 {args.choice!r}"))
        else:
            note = _apply_knowledge(state, args)
        state.pending_question = None
        _sync(state)
        state.updated_at = now()
        store.save(state)
        decision = _route(store, state, run_dir, root)
    decision.summary = f"{note}；{decision.summary}"
    return decision, EmitContext(run_dir, state)


def _apply_knowledge(state: State, args) -> str:
    proposals = state.knowledge.get("proposals") or []
    if args.choice == "use_all":
        chosen = list(proposals)
    elif args.choice == "none":
        chosen = []
    elif args.choice == "select":
        wanted = {part.strip() for part in str(args.value or "").split(",") if part.strip()}
        if not wanted:
            raise StepError(state_error("select 需要 --value <编号,逗号分隔>"))
        chosen = []
        for token in wanted:
            chosen.append(_pick(proposals, token, "--value 的编号"))
    else:
        raise StepError(state_error(
            f"knowledge 追问的 --choice 只能是 use_all / none / select, 收到 {args.choice!r}"))
    origin = {"run": state.run_id, "merged_at": now()}
    merged = []
    for kind in ("checklist", "pitfalls"):
        entries = [{k: v for k, v in p["entry"].items() if k != "status"}
                  for p in chosen if p.get("for") == kind]
        if entries:
            knowledge.merge_learned(kind, entries, origin)
            merged += [entry["id"] for entry in entries]
    state.knowledge["decision"] = {"choice": args.choice, "merged": merged, "at": now(),
                                   "home": str(knowledge.learned_path("checklist").parent)}
    state.phase = "report"
    return f"知识提议: 写入 {len(merged)} 条, 未写 {len(proposals) - len(merged)} 条"


# --------------------------------------------------------------------------- #
# status / runs / report(直接输出, 不发协议块)
# --------------------------------------------------------------------------- #
def cmd_status(args) -> int:
    run_dir = _resolve_run_dir(args, include_done=True)
    state = _load(StateStore(run_dir))
    progress = _progress(state)
    tally = ledger.tally(state)
    anchor = state.anchor or {}
    if getattr(args, "json", False):
        print(json.dumps({"run_id": state.run_id, "phase": state.phase, "target": state.target,
                          "anchor": {k: anchor.get(k) for k in ("file", "line", "range")},
                          "repo": state.repo, "progress": progress, "tally": tally,
                          "pending_question": (state.pending_question or {}).get("key"),
                          "run_dir": str(run_dir), "report": (state.report or {}).get("file")},
                         ensure_ascii=False, indent=2))
        return 0
    done = lambda key: f"{progress[key][0]}/{progress[key][1]}"      # noqa: E731
    lines = [f"运行 {state.run_id} · 相位 {state.phase} · 目标 {state.target}",
             f"函数 {anchor.get('file', '')}:{anchor.get('line', '')} · 仓库 {(state.repo or {}).get('root', '')}",
             f"进度 清单排查 {done('checklist')} · 踩坑排查 {done('pitfalls')} · 终审角度 {done('angles')}"
             f" · 补漏 {progress['gap_rounds']} 轮 · 验证单元 {done('verify_units')}",
             f"台账 候选 {tally['total']}(成立 {tally['kept']} / 驳回 {tally['refuted']} / "
             f"低于下限 {tally['below']} / 重复 {tally['dup']} / 未验证 {tally['unverified']})"]
    if state.pending_question:
        lines.append(f"未决追问: {state.pending_question.get('key')}（resume 可重新取得）")
    if (state.report or {}).get("file"):
        lines.append(f"报告 {state.report['file']}")
    lines.append(f"运行目录 {run_dir}")
    print("\n".join(lines))
    return 0


def cmd_runs(args) -> int:
    from .state import list_runs
    runs = list_runs(Path.cwd())
    if getattr(args, "json", False):
        print(json.dumps(runs, ensure_ascii=False, indent=2))
        return 0
    if not runs:
        print("这个仓库还没有运行。")
        return 0
    for entry in runs:
        flag = "损坏" if entry.get("corrupt") else ("已结束" if entry.get("done") else "进行中")
        print(f"{entry.get('run_id')}  {entry.get('phase', '?'):<14} {flag}  {entry.get('target') or ''}  "
              f"{entry.get('run_dir')}")
    return 0


def cmd_report(args) -> int:
    run_dir = _resolve_run_dir(args, include_done=True)
    store = StateStore(run_dir)
    with store.locked():                 # 与提交同一把锁: 不然报告存回旧状态会回滚一次进行中的提交
        state = _load(store)
        info = report.render(state, _root(state), run_dir)
        store.save(state)
    print(info["file"])
    return 0
