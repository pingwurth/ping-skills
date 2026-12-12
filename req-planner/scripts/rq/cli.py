"""rq.py 命令行子命令实现（轻协议：stdout 摘要 + 末行 next_step:，退出码 0/1/2）。

流程：init（登记 PRD）→ impact（确定性影响面 + 评审脚手架）→ LLM 与用户逐题给结论 →
review --submit → LLM 写拆解计划 plan/<slug>.md → check → 人工确认 confirm（盖章 + 指纹）→ 移交 design-doc-writer。
"""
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
    RqError,
    atomic_write_text,
    body_sha256,
    ledger_lock,
    next_step,
    now_iso,
    rewrite_status_line,
    setup_logging,
    sha256_text,
    validate_slug,
)
from . import ledger as ledger_mod
from .gates import run_gates
from .impact import compute_impact, render_impact_doc, render_review_doc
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


def _hint_for_phase(state: dict) -> str:
    slug = state["feature"]
    phase = state["phase"]
    if phase == "impact":
        return f"运行 `rq.py impact --feature {slug}` 计算影响面并生成评审脚手架"
    if phase == "review":
        return f"与用户逐题澄清 `{state['review_doc']}` 的全部问题（Q-A 强制问题不可删），完成后跑 `rq.py review --submit --summary \"...\" --feature {slug}`"
    if phase == "split":
        return f"按影响面写拆解计划 `{state['plan_doc']}`（SF 块 + 依赖 DAG + 风险/复杂度分级，禁止绝对人天），再跑 `rq.py check --feature {slug}`"
    if phase == "done":
        sfs = ", ".join(sf["id"] for sf in state.get("sub_features") or [])
        return f"拆解已确认，逐个子特性移交 design-doc-writer：`dd.py init --feature <slug> ...`（本次 SF：{sfs or '见计划文档'}）"
    return f"执行 `rq.py status --feature {slug}` 查看当前状态"


def _doc_text(repo: Path, rel: str | None) -> str | None:
    if not rel:
        return None
    p = Path(rel)
    full = p if p.is_absolute() else repo.resolve() / p
    return full.read_text(encoding="utf-8") if full.is_file() else None


def cmd_status(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = args.feature or get_active_feature(repo)
    if not slug:
        feats = list_features(repo)
        if feats:
            print(f"无活跃特性，已有特性台账：{', '.join(feats)}")
            return EXIT_FLOW, f"指定特性续跑：`rq.py status --feature {feats[0]}`"
        raise RqError(
            "目标仓库尚无 req-planner 台账",
            "先执行 `rq.py init --feature <特性名> --prd <PRD路径>`",
        )
    state = load_ledger(repo, validate_slug(slug))
    print(f"特性: {state['feature']} | 阶段: {state['phase']} | 产物目录: {work_dir(repo)}")
    print(f"PRD: {', '.join(s['path'] + '(' + s['sha256'][:8] + ')' for s in state['spec_docs'])}")
    imp = state.get("impact") or {}
    if imp:
        print(f"影响面: 命中功能 {len(imp.get('hit_features') or [])} · 命中模块 {len(imp.get('feature_hit_modules') or [])} · 强制问题 {len(imp.get('questions') or [])}")
    if state.get("reviews"):
        print(f"评审提交: {state['reviews']['at']}（{state['reviews']['summary'][:40]}）")
    if state.get("confirmed"):
        print(f"已确认: {state['confirmed']['at']}（{state['confirmed']['because']}）")
    code = EXIT_OK if state["phase"] == "done" else EXIT_FLOW
    return code, _hint_for_phase(state)


def _resolve_input_file(repo: Path, raw: str, label: str) -> tuple[Path, str, bool]:
    p = Path(raw)
    full = p.resolve() if p.is_absolute() else (repo.resolve() / p).resolve()
    if not full.is_file():
        raise RqError(f"{label}不存在：{raw}", "检查 --prd / --ref 路径后重试")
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
        except RqError:
            existing = None
            reset_corrupt = True
        if existing is not None and (existing.get("phase") == "done" or existing.get("confirmed")):
            raise RqError(
                f"特性 `{slug}` 已处于 Confirmed 终态，禁止直接 --reset 绕开 reopen 生命周期",
                f"先执行 `rq.py reopen --reason \"<原因>\" --feature {slug}` 再按需 --reset",
            )

    out_dir = work_dir(repo)
    spec_records: list[dict] = []
    external: list[str] = []
    for raw in args.prd:
        full, disp, is_ext = _resolve_input_file(repo, raw, "PRD 文档")
        if is_ext:
            external.append(disp)
        spec_records.append({"path": disp, "sha256": sha256_text(full.read_text(encoding="utf-8"))})

    kb = scan_kb(repo)
    state = {
        "version": STATE_VERSION,
        "feature": slug,
        "phase": "impact",
        "spec_docs": spec_records,
        "kb": kb,
        "impact": None,
        "reviews": None,
        "sub_features": None,
        "confirmed": None,
        "reopen_history": [],
        "impact_doc": format_artifact_path(out_dir / "impact" / f"{slug}.md", repo),
        "review_doc": format_artifact_path(out_dir / "review" / f"{slug}.md", repo),
        "plan_doc": format_artifact_path(out_dir / "plan" / f"{slug}.md", repo),
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    if args.ref:
        state["kb"]["refs"] = [ _resolve_input_file(repo, r, "参考文档")[1] for r in args.ref ]

    fp.parent.mkdir(parents=True, exist_ok=True)
    with ledger_lock(lock_path(repo, slug)):
        save_ledger(repo, slug, state, update_active=True)

    if reset_corrupt:
        print(f"提示: 检测到特性 `{slug}` 旧台账损坏或版本不兼容，已按 --reset 重建。")
    print(f"已初始化特性 `{slug}`（PRD {len(spec_records)} 份，产物目录 {out_dir}）")
    if external:
        print(f"提示: 以下 PRD 路径位于目标仓库外，已按原样登记（跨机迁移可能失效）：{', '.join(external)}")
    src = []
    if kb["ledger_json"]:
        src.append("ledger.json")
    if kb["workspace_json"]:
        src.append(kb["workspace_json"])
    if kb["cards_index"]:
        src.append(kb["cards_index"])
    print(f"知识库数据源: {', '.join(src) if src else '未探测到 knowledge-wiki 三件套，影响面将仅含 PRD 缺口问题'}")
    return EXIT_FLOW, _hint_for_phase(state)


def cmd_impact(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state.get("confirmed"):
            raise RqError("该特性已确认，不能重算影响面", f"先执行 `rq.py reopen --reason \"...\" --feature {slug}`")
        prd_texts = []
        for rec in state["spec_docs"]:
            t = _doc_text(repo, rec["path"])
            if t is None:
                raise RqError(f"PRD 文档已不存在：{rec['path']}", "恢复 PRD 或用 init --reset 重新登记")
            new_sha = sha256_text(t)
            if new_sha != rec["sha256"]:
                print(f"提示: PRD `{rec['path']}` 自 init 后有改动，已按最新内容计算并刷新指纹。")
                rec["sha256"] = new_sha
            prd_texts.append(t)
        prd_rel = state["spec_docs"][0]["path"]
        res = compute_impact(repo, "\n\n".join(prd_texts), state.get("kb") or scan_kb(repo))
        impact_rel = state["impact_doc"]
        review_rel = state["review_doc"]
        for rel, text in ((impact_rel, render_impact_doc(slug, prd_rel, res, state["kb"])),
                          (review_rel, render_review_doc(slug, prd_rel, res.questions))):
            p = Path(rel)
            atomic_write_text(p if p.is_absolute() else repo / p, text)
        state["impact"] = {
            "at": now_iso(),
            "hit_features": res.hit_features,
            "feature_hit_modules": res.feature_hit_modules,
            "hit_modules": res.hit_modules,
            "cross_repo": res.cross_repo,
            "questions": res.questions,
            "sources": res.sources,
        }
        state["phase"] = "review"
        save_ledger(repo, slug, state)
    print(f"影响面评估完成: {res.summary()}（{impact_rel}）")
    print(f"评审脚手架已生成（{len(res.questions)} 个强制问题）：{review_rel}")
    if not res.sources.get("ledger"):
        print("提示: 未读取到 knowledge/ledger.json，影响面缺模块/上下游部分，拆解时须人工调研补齐。")
    return EXIT_FLOW, _hint_for_phase(state)


def cmd_review(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    summary = (args.summary or "").strip()
    if len(summary) < 6:
        raise RqError("--summary 过短，请给出本轮评审的具体结论摘要", "补充实质性的 --summary 后重试")
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state.get("confirmed"):
            raise RqError("该特性已确认，不能重复提交评审", f"先执行 `rq.py reopen --reason \"...\" --feature {slug}`")
        if not state.get("impact"):
            raise RqError("尚未计算影响面", f"先执行 `rq.py impact --feature {slug}`")
        review_text = _doc_text(repo, state["review_doc"])
        if review_text is None:
            raise RqError(f"评审文档不存在：{state['review_doc']}", "先跑 `rq.py impact` 生成脚手架，再与用户逐题澄清")
        items, _ = run_gates(review_text, None, state)
        fails = [i for i in items if i.level == "FAIL"]
        if fails:
            for it in fails:
                print(f"  [FAIL] {it.code}: {it.message}")
            return EXIT_FLOW, f"评审仍有未闭环问题，修正 `{state['review_doc']}` 后重跑 `rq.py review --submit --feature {slug}`"
        state["reviews"] = {"at": now_iso(), "summary": summary, "doc_sha256": sha256_text(review_text)}
        state["phase"] = "split"
        save_ledger(repo, slug, state)
    print(f"PRD 准入评审已提交（特性 `{slug}`）。")
    return EXIT_FLOW, _hint_for_phase(state)


def _print_gate_report(items: list) -> int:
    fails = [i for i in items if i.level == "FAIL"]
    warns = [i for i in items if i.level == "WARN"]
    if not items:
        print("门禁结果: 全部 PASS（0 FAIL, 0 WARN）")
        return 0
    print(f"门禁结果: {len(fails)} FAIL, {len(warns)} WARN")
    for it in fails + warns:
        loc = f" (L{it.line})" if it.line else ""
        print(f"  [{it.level}] {it.code}{loc}: {it.message}")
    return len(fails)


def cmd_check(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    state = load_ledger(repo, slug)
    if not state.get("impact"):
        raise RqError("尚未计算影响面", f"先执行 `rq.py impact --feature {slug}`")
    review_text = _doc_text(repo, state["review_doc"])
    plan_text = _doc_text(repo, state["plan_doc"])
    items, plan = run_gates(review_text, plan_text, state, strict=bool(args.strict))
    sf_cnt = len(plan.sfs) if plan else 0
    print(f"检查特性 `{slug}`（阶段 {state['phase']} | 子特性 {sf_cnt} 个）")
    fail_cnt = _print_gate_report(items)
    if fail_cnt > 0:
        return EXIT_FLOW, f"按上述 FAIL 逐项修正评审/拆解文档后重跑 `rq.py check --feature {slug}`"
    if state["phase"] == "split":
        return EXIT_OK, f"门禁全绿：交用户审阅 `{state['plan_doc']}`，通过后跑 `rq.py confirm --because \"<用户原话>\" --feature {slug}`"
    return EXIT_OK, _hint_for_phase(state)


def cmd_confirm(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    because = (args.because or "").strip()
    if len(because) < 2:
        raise RqError("--because 不能为空，必须记录用户确认原话摘要", "得到用户明确批准后补充 --because 重试")
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] == "done":
            raise RqError("该特性已是 Confirmed 终态", f"如需修改请先执行 `rq.py reopen --reason \"...\" --feature {slug}`")
        if not state.get("reviews"):
            raise RqError("尚未提交 PRD 准入评审", f"先跑 `rq.py review --submit --summary \"...\" --feature {slug}`")
        plan_path = Path(state["plan_doc"])
        plan_path = plan_path if plan_path.is_absolute() else repo / plan_path
        if not plan_path.is_file():
            raise RqError(f"拆解计划不存在：{state['plan_doc']}", f"先写出 `{state['plan_doc']}` 再确认")
        plan_text = plan_path.read_text(encoding="utf-8")
        review_text = _doc_text(repo, state["review_doc"])
        items, plan = run_gates(review_text, plan_text, state, strict=True)
        fail_cnt = _print_gate_report(items)
        if fail_cnt > 0:
            return EXIT_FLOW, f"门禁未通过，修正全部 FAIL 后重试 `rq.py confirm --feature {slug}`"
        confirmed_text = rewrite_status_line(plan_text, "Confirmed")
        atomic_write_text(plan_path, confirmed_text)
        state["sub_features"] = [{"id": sf.sf_id, "title": sf.title} for sf in (plan.sfs if plan else [])]
        state["confirmed"] = {
            "at": now_iso(),
            "because": because,
            "sha256": sha256_text(confirmed_text),
            "body_sha256": body_sha256(confirmed_text),
        }
        state["phase"] = "done"
        save_ledger(repo, slug, state)
    print(f"已确认需求拆解计划：`{state['plan_doc']}`（状态: Confirmed，指纹已落账，子特性 {len(state['sub_features'])} 个）。")
    sfs = "、".join(sf["id"] for sf in state["sub_features"])
    return EXIT_OK, f"逐个子特性移交 design-doc-writer：`dd.py init --feature <{slug}-sf01 等> ...`（本次 SF：{sfs}）"


def cmd_reopen(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_feature(repo, args.feature)
    reason = (args.reason or "").strip()
    if len(reason) < 2:
        raise RqError("--reason 不能为空，请说明重开原因", "补充 --reason 后重试")
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] != "done":
            raise RqError(f"当前阶段为 `{state['phase']}`，无需 reopen", _hint_for_phase(state))
        plan_path = Path(state["plan_doc"])
        plan_path = plan_path if plan_path.is_absolute() else repo / plan_path
        if plan_path.is_file():
            atomic_write_text(plan_path, rewrite_status_line(plan_path.read_text(encoding="utf-8"), "Draft"))
        state["reopen_history"].append({"at": now_iso(), "reason": reason})
        state["confirmed"] = None
        state["phase"] = "split"
        save_ledger(repo, slug, state)
    print(f"已重开特性 `{slug}`（`{state['plan_doc']}` 状态已回退为 Draft）。")
    return EXIT_FLOW, f"修改 `{state['plan_doc']}` 后跑 `rq.py check --feature {slug}` 并重新 confirm"


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help="目标代码库根目录（默认当前目录）")
    common.add_argument("-o", "--output-dir", default=argparse.SUPPRESS,
                        help="执行产物目录（默认 <当前工作空间>/docs/agentspace/req-planner）")
    common.add_argument("--log", default=argparse.SUPPRESS, help="日志路径（默认 <out_dir>/rq.log）")
    common.add_argument("--feature", default=argparse.SUPPRESS, help="特性名（不传则使用活跃特性）")

    p = argparse.ArgumentParser(
        prog="rq.py",
        description="req-planner 引擎：PRD 准入评审、跨仓影响面评估与子特性 WBS 拆解，产出直接喂给 design-doc-writer",
        parents=[common],
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_text: str, func):
        s = sub.add_parser(name, help=help_text, parents=[common])
        s.set_defaults(func=func)
        return s

    add("status", "查看特性台账与中断恢复下一步", cmd_status)

    s = add("init", "初始化特性台账：登记 PRD 并探测知识库数据源", cmd_init)
    s.add_argument("--prd", nargs="+", required=True, help="PRD/原始需求文档路径（可多个）")
    s.add_argument("--ref", nargs="*", default=None, help="补充参考文档路径")
    s.add_argument("--reset", action="store_true", help="已有同名特性台账时强制重置")

    add("impact", "确定性影响面计算（ledger/workspace/cards × PRD）并生成评审脚手架", cmd_impact)

    s = add("review", "提交 PRD 准入评审（全部问题闭环后）", cmd_review)
    s.add_argument("--submit", action="store_true", help="提交评审结论")
    s.add_argument("--summary", default=None, help="本轮评审结论摘要")

    s = add("check", "跑确定性门禁校验评审与拆解文档", cmd_check)
    s.add_argument("--strict", action="store_true", help="严格模式（与 confirm 同口径：拆解计划缺失均判 FAIL）")

    s = add("confirm", "用户审阅通过后盖章 Confirmed 并记录正文指纹", cmd_confirm)
    s.add_argument("--because", required=True, help="用户明确确认的原话摘要")

    s = add("reopen", "重开已确认拆解以允许修订", cmd_reopen)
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
    if args.cmd == "review" and not getattr(args, "submit", False):
        print("错误: review 目前只支持 --submit（登记评审结论）")
        next_step("补 `--submit --summary \"...\"` 后重跑")
        return EXIT_ERR
    repo = Path(args.repo).resolve()
    prev_out_dir = ledger_mod._ACTIVE_OUT_DIR
    ledger_mod._ACTIVE_OUT_DIR = resolve_output_dir(args.output_dir)
    try:
        log = Path(args.log) if args.log else work_dir(repo) / "rq.log"
        probe_only = args.cmd == "status" and args.log is None and not work_dir(repo).exists()
        try:
            setup_logging(log, create_dirs=not probe_only)
        except OSError as e:
            print(f"错误: 日志初始化失败：{e}")
            next_step("检查 --log 路径与目录权限后重试")
            return EXIT_ERR
        try:
            LOG.info("[cmd] rq.py %s repo=%s out_dir=%s", " ".join(argv), repo, work_dir(repo))
            code, nxt = args.func(args, repo)
        except RqError as e:
            LOG.error("[err] %s", e.message)
            print(f"错误: {e.message}")
            next_step(e.hint)
            return EXIT_ERR
        except Exception as e:
            LOG.exception("[crash] unexpected error")
            print(f"错误: 脚本内部异常：{e}")
            next_step("查看 rq.log 排查异常后重试")
            return EXIT_ERR
        LOG.info("[exit] code=%d next=%s", code, nxt)
        next_step(nxt)
        return code
    finally:
        ledger_mod._ACTIVE_OUT_DIR = prev_out_dir
