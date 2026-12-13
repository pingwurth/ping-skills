"""tc.py 命令行子命令实现（轻协议：stdout 摘要 + 末行 next_step:，退出码 0/1/2）。"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from . import SKILL_NAME, STATE_VERSION
from .common import (
    EXIT_ERR,
    EXIT_FLOW,
    EXIT_OK,
    LOG,
    TcError,
    atomic_write_text,
    ledger_lock,
    next_step,
    now_iso,
    parse_header_meta,
    rel_inside,
    review_body_sha256,
    rewrite_status_line,
    setup_logging,
    sha256_text,
    validate_slug,
)
from . import ledger as ledger_mod
from .gates import run_gates
from .ledger import (
    feature_path,
    format_artifact_path,
    get_active_feature,
    list_features,
    load_ledger,
    lock_path,
    resolve_feature,
    resolve_output_dir,
    save_ledger,
    scan_kb,
    work_dir,
)
from .parser import parse_cases_doc


def _hint_for_phase(state: dict) -> str:
    slug = state["feature"]
    out_doc = state["out_doc"]
    phase = state["phase"]
    if phase == "draft":
        return f"调研需规与真实代码并写出 Draft `{out_doc}`，再跑 `tc.py check --feature {slug}` 与 `tc.py review --round 1`"
    if phase == "review-2":
        return f"按第二轮代码实证与对抗边界复核修改 `{out_doc}`，完成后跑 `tc.py review --round 2 --summary \"...\" --feature {slug}`"
    if phase == "reviewed":
        return f"运行 `tc.py check --strict --feature {slug}` 并交由人工审阅仲裁，确认后跑 `tc.py confirm --because \"<原话>\" --feature {slug}`"
    if phase == "done":
        return f"用例已确认（{out_doc}），可移交 smoke-tester：`sm.py init --cases {out_doc} --env <env.json>`"
    return f"执行 `tc.py status --feature {slug}` 查看当前状态"


def cmd_status(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = args.feature or get_active_feature(repo)
    if not slug:
        feats = list_features(repo)
        if feats:
            print(f"无活跃特性，已有特性台账：{', '.join(feats)}")
            return EXIT_FLOW, f"指定特性续跑：`tc.py status --feature {feats[0]}`"
        raise TcError(
            "目标仓库尚无 test-case-generator 台账",
            "先执行 `tc.py init --feature <特性名> --spec <需规路径> --scope <代码路径>`",
        )
    state = load_ledger(repo, validate_slug(slug))
    r1 = "已完成" if state["reviews"].get("round1") else "未完成"
    r2 = "已完成" if state["reviews"].get("round2") else "未完成"
    print(f"特性: {state['feature']} | 阶段: {state['phase']} | 产物目录: {work_dir(repo)} | 输出文档: {state['out_doc']}")
    print(f"需规: {', '.join(s['path'] for s in state['spec_docs'])}")
    print(f"代码范围: {', '.join(state['scope'])}")
    print(f"两轮复核: 第一轮({r1}) / 第二轮({r2})")
    if state.get("kb", {}).get("primary"):
        print(f"知识库: primary={state['kb']['primary']} detected={','.join(state['kb']['detected'])}")
    if state.get("confirmed"):
        print(f"已确认: {state['confirmed']['at']}（{state['confirmed']['because']}）")
    code = EXIT_OK if state["phase"] == "done" else EXIT_FLOW
    return code, _hint_for_phase(state)


def _resolve_spec_file(repo: Path, raw: str) -> tuple[Path, str, bool]:
    p = Path(raw)
    full = p.resolve() if p.is_absolute() else (repo.resolve() / p).resolve()
    if not full.is_file():
        raise TcError(f"需规/参考文档不存在：{raw}", "检查 --spec / --ref 路径后重试")
    try:
        disp = full.relative_to(repo.resolve()).as_posix()
        return full, disp, False
    except ValueError:
        return full, str(full), True


def cmd_init(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = validate_slug(args.feature)
    fp = feature_path(repo, slug)
    reset_corrupt = False
    if fp.is_file():
        if not args.reset:
            existing = load_ledger(repo, slug)
            print(f"特性 `{slug}` 台账已存在（阶段：{existing['phase']}），按恢复模式继续，不重置既有进度。")
            return EXIT_FLOW, _hint_for_phase(existing)
        try:
            existing = load_ledger(repo, slug)
        except TcError:
            existing = None
            reset_corrupt = True
        if existing is not None and (existing.get("phase") == "done" or existing.get("confirmed")):
            raise TcError(
                f"特性 `{slug}` 已处于 Confirmed 终态，禁止直接 --reset 绕开 reopen 生命周期",
                f"先执行 `tc.py reopen --reason \"<原因>\" --feature {slug}` 再按需 --reset",
            )

    out_dir = work_dir(repo)
    if args.out:
        p = Path(args.out)
        cand = p.resolve() if p.is_absolute() else (repo.resolve() / p).resolve()
        if not (cand.is_relative_to(repo.resolve()) or cand.is_relative_to(out_dir.resolve())):
            raise TcError(f"输出文档越出允许目录（目标仓或 {out_dir}）：{args.out}", f"改用 {out_dir} 或目标库内的 .md 路径后重试")
        out_rel = format_artifact_path(cand, repo)
    else:
        out_rel = format_artifact_path(out_dir / "cases" / f"{slug}.md", repo)
    if not out_rel.endswith(".md"):
        raise TcError(f"输出文档必须是 .md 文件：{out_rel}", "改用 .md 路径后重试")

    for other_slug in list_features(repo):
        if other_slug == slug:
            continue
        try:
            other_st = load_ledger(repo, other_slug)
        except TcError:
            continue
        if other_st.get("out_doc") == out_rel:
            raise TcError(
                f"输出路径 `{out_rel}` 已被特性 `{other_slug}` 占用，共用同一文档会破坏确认指纹",
                f"改用独立路径（如 `--out {format_artifact_path(out_dir / 'cases' / f'{slug}.md', repo)}`）后重试",
            )

    spec_records: list[dict] = []
    accepted_drafts: list[dict] = []
    external_specs: list[str] = []
    for raw_spec in args.spec:
        full, disp, is_ext = _resolve_spec_file(repo, raw_spec)
        if is_ext:
            external_specs.append(disp)
        text = full.read_text(encoding="utf-8")
        meta = parse_header_meta(text)
        st = meta["status"]
        if st is not None and st != "Confirmed":
            if not args.accept_draft:
                print(f"拦截: 需规文档 `{disp}` 头部状态为 `{st}`（未确认）。")
                return (
                    EXIT_FLOW,
                    f"先确认需规文档；若用户明确同意拿草稿生成用例，补 `--accept-draft --because \"<用户原话>\"` 重跑 init",
                )
            if not (args.because or "").strip():
                raise TcError("--accept-draft 必须同时提供 --because（用户原话摘要）", "补充 --because 后重试")
            accepted_drafts.append({"path": disp, "status": st, "because": args.because.strip(), "at": now_iso()})
        spec_records.append({"path": disp, "status": st or "Unmarked", "sha256": sha256_text(text), "external": is_ext})

    scope_rels: list[str] = []
    for raw_sc in args.scope:
        rel = rel_inside(repo, raw_sc, "代码范围")
        if not (repo.resolve() / rel).exists():
            raise TcError(f"代码范围路径不存在：{rel}", "检查 --scope 路径后重试")
        if rel not in scope_rels:
            scope_rels.append(rel)

    kb = scan_kb(repo)
    kb["refs"] = []
    state = {
        "version": STATE_VERSION,
        "feature": slug,
        "phase": "draft",
        "spec_docs": spec_records,
        "scope": scope_rels,
        "out_doc": out_rel,
        "kb": kb,
        "reviews": {"round1": None, "round2": None},
        "confirmed": None,
        "reopen_history": [],
        "accept_draft_specs": accepted_drafts,
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    fp.parent.mkdir(parents=True, exist_ok=True)
    with ledger_lock(lock_path(repo, slug)):
        save_ledger(repo, slug, state, update_active=True)

    if reset_corrupt:
        print(f"提示: 检测到特性 `{slug}` 旧台账损坏或版本不兼容，已按 --reset 重建。")
    print(f"已初始化特性 `{slug}` -> 输出文档 `{out_rel}`")
    print(f"产物目录: {out_dir}")
    print(f"需规文档: {', '.join(s['path'] + '(' + s['status'] + ')' for s in spec_records)}")
    if external_specs:
        print(f"提示: 以下需规路径位于目标仓库外，已按原样登记（跨机迁移可能失效）：{', '.join(external_specs)}")
    print(f"代码范围: {', '.join(scope_rels)}")
    if kb["detected"]:
        print(f"探测到知识库: primary={kb['primary']}（全部：{', '.join(kb['detected'])}）")
        if kb["cards_index"]:
            print(f"探测到知识卡索引: {kb['cards_index']}")
    else:
        print("未探测到仓库知识库，调研时直接阅读代码范围与关联调用链。")
    return EXIT_FLOW, _hint_for_phase(state)


def cmd_kb_scan(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    external_refs: list[str] = []
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        kb = scan_kb(repo)
        refs = list(state.get("kb", {}).get("refs") or [])
        for raw_ref in args.ref or []:
            _, disp, is_ext = _resolve_spec_file(repo, raw_ref)
            if is_ext:
                external_refs.append(disp)
            if disp not in refs:
                refs.append(disp)
        kb["refs"] = refs
        state["kb"] = kb
        save_ledger(repo, slug, state)
    print(f"知识库扫描完成: primary={kb['primary'] or '无'} detected={','.join(kb['detected']) or '无'}")
    if kb["cards_index"]:
        print(f"知识卡索引: {kb['cards_index']}")
    if refs:
        print(f"补充参考文档: {', '.join(refs)}")
    if external_refs:
        print(f"提示: 以下参考文档位于目标仓库外，已按原样登记（跨机迁移可能失效）：{', '.join(external_refs)}")
    return EXIT_OK, _hint_for_phase(state)


def cmd_review(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    summary = (args.summary or "").strip()
    if len(summary) < 6:
        raise TcError("--summary 过短，请给出本轮复核的具体增删改结论", "补充实质性的 --summary 后重试")
    reset_r2 = False
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] == "done":
            raise TcError("该特性已确认，不能直接记录复核", f"先执行 `tc.py reopen --reason \"...\" --feature {slug}`")
        doc_path = repo.resolve() / state["out_doc"]
        if not doc_path.is_file():
            raise TcError(f"用例文档尚未写出：{state['out_doc']}", f"先生成 Draft `{state['out_doc']}` 再复核")
        text = doc_path.read_text(encoding="utf-8")
        doc = parse_cases_doc(text)
        if not doc.cases:
            raise TcError(f"`{state['out_doc']}` 中尚未包含任何 `### TC-NNN:` 用例", "补齐用例后再登记复核")
        if args.round == 2 and not state["reviews"].get("round1"):
            raise TcError("必须先完成第一轮复核（需规反向追溯），才能登记第二轮复核", f"先跑 `tc.py review --round 1 --summary \"...\" --feature {slug}`")
        key = f"round{args.round}"
        state["reviews"][key] = {
            "at": now_iso(),
            "summary": summary,
            "doc_sha256": sha256_text(text),
            "body_sha256": review_body_sha256(text),
            "case_count": len(doc.cases),
            "smoke_count": sum(1 for c in doc.cases if c.fields.get("smoke", "").strip() == "是"),
        }
        if args.round == 1 and state["reviews"].get("round2") is not None:
            state["reviews"]["round2"] = None
            reset_r2 = True
        state["phase"] = "review-2" if args.round == 1 else "reviewed"
        save_ledger(repo, slug, state)
    print(
        f"已登记第 {args.round} 轮复核（特性 `{slug}`，当前共 {len(doc.cases)} 条用例，"
        f"冒烟 {state['reviews'][key]['smoke_count']} 条）。"
    )
    if reset_r2:
        print("提示: 因重新登记了第一轮复核，原有第二轮复核记录已自动失效，请重新执行第二轮复核。")
    return EXIT_FLOW, _hint_for_phase(state)


def _print_gate_report(items: list) -> tuple[int, int]:
    fails = [i for i in items if i.level == "FAIL"]
    warns = [i for i in items if i.level == "WARN"]
    if not items:
        print("门禁结果: 全部 PASS（0 FAIL, 0 WARN）")
        return 0, 0
    print(f"门禁结果: {len(fails)} FAIL, {len(warns)} WARN")
    for it in fails + warns:
        loc = f" (L{it.line})" if it.line else ""
        print(f"  [{it.level}] {it.code}{loc}: {it.message}")
    return len(fails), len(warns)


def cmd_check(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    state = load_ledger(repo, slug)
    doc_path = repo.resolve() / state["out_doc"]
    if not doc_path.is_file():
        raise TcError(f"用例文档不存在：{state['out_doc']}", f"先生成 Draft `{state['out_doc']}`")
    text = doc_path.read_text(encoding="utf-8")
    doc = parse_cases_doc(text)
    items = run_gates(doc, repo, ledger=state, strict=bool(args.strict))
    smoke_cnt = sum(1 for c in doc.cases if c.fields.get("smoke", "").strip() == "是")
    ui_cnt = sum(1 for c in doc.cases if c.fields.get("smoke", "").strip() == "是" and c.fields.get("exec_mode", "").strip() == "UI")
    http_cnt = sum(1 for c in doc.cases if c.fields.get("smoke", "").strip() == "是" and c.fields.get("exec_mode", "").strip() == "HTTP")
    print(f"检查文档: {state['out_doc']}（总用例 {len(doc.cases)} | 冒烟 {smoke_cnt}: UI {ui_cnt} / HTTP {http_cnt}）")
    fail_cnt, _ = _print_gate_report(items)
    if fail_cnt > 0:
        return EXIT_FLOW, f"按上述 FAIL 逐项修正 `{state['out_doc']}` 或补完缺失复核后重跑 `tc.py check --feature {slug}`"
    return EXIT_OK, _hint_for_phase(state)


def cmd_confirm(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    because = (args.because or "").strip()
    if len(because) < 2:
        raise TcError("--because 不能为空，必须记录用户确认原话摘要", "得到用户明确批准后补充 --because 重试")
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] == "done":
            raise TcError("该特性已是 Confirmed 终态", f"如需修改请先执行 `tc.py reopen --reason \"...\" --feature {slug}`")
        doc_path = repo.resolve() / state["out_doc"]
        if not doc_path.is_file():
            raise TcError(f"用例文档不存在：{state['out_doc']}", f"先生成并复核 `{state['out_doc']}`")
        text = doc_path.read_text(encoding="utf-8")
        doc = parse_cases_doc(text)
        items = run_gates(doc, repo, ledger=state, strict=True)
        fail_cnt, _ = _print_gate_report(items)
        if fail_cnt > 0:
            return EXIT_FLOW, f"门禁未通过，修正全部 FAIL（含待仲裁项与两轮复核）后重试 `tc.py confirm --feature {slug}`"
        confirmed_text = rewrite_status_line(text, "Confirmed")
        atomic_write_text(doc_path, confirmed_text)
        state["confirmed"] = {
            "at": now_iso(),
            "because": because,
            "sha256": sha256_text(confirmed_text),
        }
        state["phase"] = "done"
        save_ledger(repo, slug, state)
    print(f"已确认测试案例文档：`{state['out_doc']}`（状态: Confirmed，指纹已落账）。")
    return EXIT_OK, f"交由 smoke-tester 执行自动冒烟：`sm.py init --cases {state['out_doc']} --env <env.json>`"


def cmd_reopen(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    reason = (args.reason or "").strip()
    if len(reason) < 2:
        raise TcError("--reason 不能为空，请说明重开原因", "补充 --reason 后重试")
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] != "done":
            raise TcError(f"当前阶段为 `{state['phase']}`，无需 reopen", _hint_for_phase(state))
        doc_path = repo.resolve() / state["out_doc"]
        if doc_path.is_file():
            text = doc_path.read_text(encoding="utf-8")
            draft_text = rewrite_status_line(text, "Draft")
            atomic_write_text(doc_path, draft_text)
        state["reopen_history"].append({"at": now_iso(), "reason": reason})
        state["confirmed"] = None
        state["phase"] = "reviewed"
        save_ledger(repo, slug, state)
    print(f"已重开特性 `{slug}`（`{state['out_doc']}` 状态已回退为 Draft）。")
    return EXIT_FLOW, f"修改 `{state['out_doc']}` 后跑 `tc.py check --strict --feature {slug}` 并重新 confirm"


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help="目标代码库根目录（默认当前目录）")
    common.add_argument("-o", "--output-dir", default=argparse.SUPPRESS,
                        help="执行产物目录（默认 <当前工作空间>/docs/agentspace/test-case-generator）")
    common.add_argument("--log", default=argparse.SUPPRESS, help="日志路径（默认 <out_dir>/tc.log）")
    common.add_argument("--feature", default=argparse.SUPPRESS, help="特性名（不传则使用活跃特性）")

    p = argparse.ArgumentParser(
        prog="tc.py",
        description="test-case-generator 引擎：基于需规 + 真实代码生成并两轮复核测试案例，守人工确认门禁",
        parents=[common],
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_text: str, func):
        s = sub.add_parser(name, help=help_text, parents=[common])
        s.set_defaults(func=func)
        return s

    add("status", "查看特性台账与中断恢复下一步", cmd_status)

    s = add("init", "初始化特性台账：校验需规、锁定代码范围、扫描知识库", cmd_init)
    s.add_argument("--spec", nargs="+", required=True, help="需规/设计文档路径（可多个）")
    s.add_argument("--scope", nargs="+", required=True, help="目标代码路径（目录或文件，可多个，须在仓库内）")
    s.add_argument("--out", default=None, help="输出用例文档路径（默认 <out_dir>/cases/<feature>.md）")
    s.add_argument("--accept-draft", action="store_true", help="用户明确同意拿 Draft 需规文档生成用例")
    s.add_argument("--because", default=None, help="--accept-draft 的用户原话摘要")
    s.add_argument("--reset", action="store_true", help="已有同名特性台账时强制重置")

    s = add("kb-scan", "重新扫描仓库知识库，并可追加参考文档", cmd_kb_scan)
    s.add_argument("--ref", nargs="*", default=None, help="补充参考文档路径")

    s = add("review", "登记一轮正交复核结果（1=需规追溯，2=代码实证与对抗边界）", cmd_review)
    s.add_argument("--round", type=int, choices=(1, 2), required=True, help="复核轮次（必须先 1 后 2）")
    s.add_argument("--summary", required=True, help="本轮复核增删改结论摘要")

    s = add("check", "跑 13 项确定性门禁校验用例文档", cmd_check)
    s.add_argument("--strict", action="store_true", help="严格模式（与 confirm 同口径：待仲裁与缺复核均判 FAIL）")

    s = add("confirm", "用户审阅通过后盖章 Confirmed 并记录正文指纹", cmd_confirm)
    s.add_argument("--because", required=True, help="用户明确确认的原话摘要")

    s = add("reopen", "重开已确认文档以允许修订", cmd_reopen)
    s.add_argument("--reason", required=True, help="重开修改原因")
    return p


def run_argv(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    args.repo = getattr(args, "repo", ".")
    args.output_dir = getattr(args, "output_dir", None)
    args.log = getattr(args, "log", None)
    args.feature = getattr(args, "feature", None)
    if args.cmd == "init" and not args.feature:
        print("错误: init 必须提供 --feature <特性名>")
        next_step("补充 --feature <slug> 后重跑 init")
        return EXIT_ERR
    repo = Path(args.repo).resolve()
    prev_out_dir = ledger_mod._ACTIVE_OUT_DIR
    ledger_mod._ACTIVE_OUT_DIR = resolve_output_dir(args.output_dir)
    try:
        log = Path(args.log) if args.log else work_dir(repo) / "tc.log"
        probe_only = args.cmd in ("status", "check") and args.log is None and not work_dir(repo).exists()
        try:
            setup_logging(log, create_dirs=not probe_only)
        except OSError as e:
            print(f"错误: 日志初始化失败：{e}")
            next_step("检查 --log 路径与目录权限后重试")
            return EXIT_ERR
        try:
            LOG.info("[cmd] tc.py %s repo=%s out_dir=%s", " ".join(argv), repo, work_dir(repo))
            code, nxt = args.func(args, repo)
        except TcError as e:
            LOG.error("[err] %s", e.message)
            print(f"错误: {e.message}")
            next_step(e.hint)
            return EXIT_ERR
        except Exception as e:
            LOG.exception("[crash] unexpected error")
            print(f"错误: 脚本内部异常：{e}")
            next_step("查看 tc.log 排查异常后重试")
            return EXIT_ERR
        LOG.info("[exit] code=%d next=%s", code, nxt)
        next_step(nxt)
        return code
    finally:
        ledger_mod._ACTIVE_OUT_DIR = prev_out_dir
