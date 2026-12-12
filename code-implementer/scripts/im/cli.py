"""code-implementer 轻协议 CLI：所有子命令统一输出人类可读摘要 + 末行唯一 next_step（可选 --json）。"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from .common import (
    EXIT_ERR,
    EXIT_FLOW,
    EXIT_OK,
    ImError,
    LOG,
    STATE_VERSION,
    atomic_write_text,
    feature_path,
    git_dirty_files,
    git_head_sha,
    ledger_lock,
    next_step,
    now_iso,
    prompts_dir,
    read_json,
    read_raw,
    rel_inside,
    resolve_doc_path,
    resolve_output_dir,
    setup_logging,
    sha256_file,
    validate_slug,
)
from .gates import (
    ALL_GATES,
    BUILD_GATES,
    DEFAULT_COMPILE_TIMEOUT,
    DEFAULT_TEST_TIMEOUT,
    ERROR,
    FAIL,
    GATE_LABELS,
    MAX_BATCH_ROUNDS,
    MAX_FULL_ROUNDS,
    PASS,
    SKIPPED,
    WAIVABLE_GATES,
    WAIVED,
    _BUILD_CONFIG_NAMES,
    failure_signature,
    format_gate_lines,
    guard_gate,
    run_sk_bridge,
    verify_gate,
)
from .ledger import (
    all_target_file_entries,
    all_target_paths,
    compute_files_snapshot,
    doc_status,
    list_features,
    load_ledger,
    load_skeleton_handoff,
    next_hint_for_state,
    resolve_feature,
    save_ledger,
)
from .obligations import (
    extract_design_obligations,
    extract_spec_obligations,
    merge_supplement_obligations,
)
from .probe import run_probe
from .reuse import load_infra_catalog, validate_reuse_plan
from .review import (
    detect_post_polish_delta,
    emit_review_prompt,
    pending_items_for_round,
    resolve_conflict,
    submit_review_batch,
    try_advance_review_phase,
)
from .rules_brief import (
    capture_contract_snapshot,
    collect_standards_sources,
    discover_dd_context,
    extract_todos,
    render_rules_brief,
)

_MUTATING_CMDS = {"init", "obligations", "plan", "next", "probe", "review-next", "review-submit", "resolve", "check", "amend", "finish"}


def _resolve_frozen_doc_path(repo: Path, entry: dict[str, Any]) -> Path:
    """优先按仓内相对路径解析（支持克隆/换目录复用产物目录），仓外参考文档才回退 abs_path。"""
    rel_s = str(entry.get("path") or "")
    if rel_s and entry.get("in_repo", not Path(rel_s).is_absolute()):
        cand = repo / rel_s
        if cand.is_file() or not entry.get("abs_path"):
            return cand
    if entry.get("abs_path"):
        return Path(entry["abs_path"])
    return repo / rel_s


def _check_doc_drift(repo: Path, st: dict[str, Any]) -> list[str]:
    """核验详设与需规文档自 init 之后是否被修改或删除（防义务账本与行号静默过期）。"""
    drifts: list[str] = []
    d = st.get("design") or {}
    if d.get("sha256"):
        dp = _resolve_frozen_doc_path(repo, d)
        cur = sha256_file(dp)
        if cur != d["sha256"]:
            drifts.append(f"详设 `{d.get('path')}` " + ("已不存在" if cur is None else "正文已变更"))
    for sp in st.get("specs") or []:
        if sp.get("sha256"):
            p = _resolve_frozen_doc_path(repo, sp)
            cur = sha256_file(p)
            if cur != sp["sha256"]:
                drifts.append(f"需规 `{sp.get('path')}` " + ("已不存在" if cur is None else "正文已变更"))
    return drifts


def _enter_delta_review(st: dict[str, Any], delta_ids: list[str]) -> None:
    """统一进入 delta-review，同时把所有受影响项写入 reviews['delta'].dirty_ids（确保二次及以上精修不跳过）。"""
    st["delta_dirty_ids"] = list(delta_ids)
    delta_store = st.setdefault("reviews", {}).setdefault("delta", {"verdicts": {}, "dirty_ids": [], "snapshot": {}})
    delta_store["dirty_ids"] = sorted(set(delta_store.get("dirty_ids") or []) | set(delta_ids))
    delta_store["active_batch_ids"] = []
    st["phase"] = "delta-review"


def _derive_slug_from_design(design_path: Path) -> str:
    stem = design_path.parent.name if design_path.stem.lower() in ("design", "readme", "index") else design_path.stem
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", stem.lower()).strip("-_")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "feature-impl"
    return cleaned[:64]


def _render_batch_brief(out_dir: Path, st: dict[str, Any], batch: dict[str, Any]) -> Path:
    """为当前编写批次生成紧凑上下文切片：TODO + 关联详设原文 + 关联需规原文 + 复用清单 + 规范重点。"""
    todos_by_id = {t["id"]: t for t in (st.get("todos") or [])}
    d_by_id = {d["id"]: d for d in ((st.get("obligations") or {}).get("design") or {}).get("items", [])}
    r_by_id = {r["id"]: r for r in ((st.get("obligations") or {}).get("spec") or {}).get("items", [])}

    spec_str = ", ".join(f"`{s['path']}`" for s in (st.get("specs") or [])) or "（单文档模式，以详设验收条款为准）"
    files_str = ", ".join(f"`{f}`" for f in (batch.get("files") or []))
    lines = [
        f"# 编写批次简报：{batch['id']} — {batch['title']}（特性 `{st['feature']}`）",
        "",
        f"- 详设文档：`{st['design']['path']}`",
        f"- 需规文档：{spec_str}",
        f"- 规范清单：`{st.get('rules_brief')}`",
        f"- 本批目标文件：{files_str}",
        "",
        "## 本批待实现 TODO",
        "",
    ]
    if batch.get("todos"):
        for tid in batch["todos"]:
            t = todos_by_id.get(tid)
            if t:
                lines.append(f"- `{tid}` `{t['file']}:L{t['line']}` — {t['text']}")
    else:
        lines.append("（本批无骨架 TODO，按下方关联详设/需规条款直接实现）")

    lines += ["", "## 本批关联详设义务（必对照实现，严禁凭记忆猜细节）", ""]
    for did in batch.get("design_ids") or []:
        d = d_by_id.get(did)
        if d:
            lines.append(f"- **`{did}`** [{d['section']} | `{d['doc_path']}:L{d['line_start']}-L{d['line_end']}`]：{d['text']}")
    if not batch.get("design_ids"):
        lines.append("（未细分映射，请直接通读详设对应接口/核心逻辑/数据库/缓存章节）")

    lines += ["", "## 本批关联需规义务", ""]
    for rid in batch.get("req_ids") or []:
        r = r_by_id.get(rid)
        if r:
            lines.append(f"- **`{rid}`** [{r['kind']} | {r['section']}]：{r['text']}")
    if not batch.get("req_ids"):
        lines.append("（见需规全文；注意 IN 范围全实现、OUT 范围禁越界）")

    lines += ["", "## 复用清单与直接实现项", ""]
    for ru in batch.get("reuse") or []:
        src = ru.get("path") or f"已引入库 `{ru.get('library')}`"
        lines.append(f"- **[必须复用]** `{ru['symbol']}`（{src}）— {ru.get('usage') or '直接调用，禁止重复造轮子'}")
    for di in batch.get("implement_directly") or []:
        lines.append(f"- **[直接实现]** {di['what']} — {di['reason']}")
    if not batch.get("reuse") and not batch.get("implement_directly"):
        lines.append("（无特别登记项；遇业务无关通用工具仍须先查 `knowledge/infra.md`）")

    if batch.get("split_notes"):
        lines += ["", "## 拆细建议（防撞 SRP-1/2/3）", ""] + [f"- {n}" for n in batch["split_notes"]]
    if batch.get("comment_points"):
        lines += ["", "## 关键位置注释点（写清“为什么”）", ""] + [f"- {c}" for c in batch["comment_points"]]

    pdir = prompts_dir(out_dir, st["feature"])
    pdir.mkdir(parents=True, exist_ok=True)
    out = pdir / f"batch-{batch['id']}-brief.md"
    atomic_write_text(out, "\n".join(lines) + "\n")
    return out


# ==================== 子命令实现 ====================


def cmd_status(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    ob = st.get("obligations") or {}
    d_items = (ob.get("design") or {}).get("items") or []
    r_items = (ob.get("spec") or {}).get("items") or []
    r1_rem = len(pending_items_for_round(st, "1"))
    r2_rem = len(pending_items_for_round(st, "2"))
    open_conf = [c for c in st.get("conflicts") or [] if c.get("status") == "待仲裁"]
    batches = (st.get("plan") or {}).get("batches") or []
    done_batches = sum(1 for b in batches if b.get("status") == "done")

    lines = [
        f"特性 `{slug}` | 阶段：{st['phase']} | 产物目录：{out_dir}",
        f"  详设：{st['design']['path']}（{st['design']['status']}，义务 D 项 {len(d_items)} 条，Round 1 待审 {r1_rem} 条）",
        f"  需规：{', '.join(s['path'] for s in st.get('specs') or []) or '单文档模式'}（义务 R 项 {len(r_items)} 条，Round 2 待审 {r2_rem} 条）",
        f"  目标文件：{len(all_target_paths(st))} 个 | 骨架 TODO：{len(st.get('todos') or [])} 条 | 批次进度：{done_batches}/{len(batches)}",
        f"  偏差待仲裁：{len(open_conf)} 条 | 精修轮次：{st.get('full_check_rounds', 0)}/{MAX_FULL_ROUNDS}",
    ]
    if st.get("delta_dirty_ids"):
        lines.append(f"  精修后待增量复核：{', '.join(st['delta_dirty_ids'])}")
    snap = {
        "feature": slug,
        "phase": st["phase"],
        "out_dir": str(out_dir),
        "design_items": len(d_items),
        "spec_items": len(r_items),
        "r1_remaining": r1_rem,
        "r2_remaining": r2_rem,
        "open_conflicts": len(open_conf),
        "batches_done": done_batches,
        "batches_total": len(batches),
    }
    return EXIT_OK, next_hint_for_state(st), {"lines": lines, "snapshot": snap, "out_dir": str(out_dir)}


def cmd_init(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    sk_handoff = load_skeleton_handoff(repo, out_dir) if (args.from_skeleton or (not args.design and not args.files)) else None

    # 解析详设路径
    raw_design = args.design or (sk_handoff["design"].get("path") if sk_handoff else None)
    if not raw_design:
        raise ImError(
            "缺少详细设计文档路径（未检测到 code-skeleton-generator 台账）",
            "请传 `--design <详设.md> --files <目标文件...>`，或先跑完 code-skeleton-generator",
        )
    design_abs, design_disp, design_in_repo = resolve_doc_path(repo, raw_design, "详设文档")
    slug = validate_slug(args.feature) if getattr(args, "feature", None) else _derive_slug_from_design(design_abs)

    fp = feature_path(out_dir, slug)
    if fp.is_file() and not args.reset:
        existing = load_ledger(out_dir, slug)
        return (
            EXIT_FLOW,
            next_hint_for_state(existing),
            {"lines": [f"特性 `{slug}` 台账已存在（阶段：{existing['phase']}），按恢复模式继续（不重置已有进度；确需重来加 --reset）"], "out_dir": str(out_dir)},
        )

    design_text = read_raw(design_abs)
    d_status = doc_status(design_text)
    if d_status == "Draft" and not args.accept_draft:
        return (
            EXIT_FLOW,
            "详设文档仍为 Draft：请先在 design-doc-writer 中 confirm；若用户明确同意拿草稿开工，加 `--accept-draft --because \"<用户原话>\"`",
            {"lines": [f"拦截：详设文档 `{design_disp}` 状态为 Draft"]},
        )
    if args.accept_draft and not (args.because or "").strip():
        raise ImError("--accept-draft 必须带 --because（用户明确同意的原话摘要）")

    # 发现/解析需规文档
    dd_ctx = discover_dd_context(repo, design_abs, out_dir=out_dir)
    raw_specs = list(args.spec or [])
    if not raw_specs and dd_ctx["specs"]:
        raw_specs = list(dd_ctx["specs"])

    spec_entries: list[tuple[Path, str, bool, str, str]] = []
    for sp_raw in raw_specs:
        sp_abs, sp_disp, sp_in_repo = resolve_doc_path(repo, sp_raw, "需规文档")
        sp_txt = read_raw(sp_abs)
        sp_st = doc_status(sp_txt)
        if sp_st == "Draft" and not args.accept_draft:
            return (
                EXIT_FLOW,
                f"需规文档 `{sp_disp}` 为 Draft：请先确认或带 `--accept-draft --because \"<原话>\"`",
                {"lines": [f"拦截：需规文档 `{sp_disp}` 状态为 Draft"]},
            )
        spec_entries.append((sp_abs, sp_disp, sp_in_repo, sp_st, sha256_file(sp_abs) or ""))

    if not spec_entries and not args.single_doc:
        return (
            EXIT_FLOW,
            f"未提供或自动探测到需规文档（Round 2 需规全覆盖复核需要）：请传 `--spec <需规/PRD.md>`；若本特性确系单文档模式，请经用户同意后加 `--single-doc --because \"<原话>\"`",
            {"lines": [f"未发现与 `{design_disp}` 关联的需规文档（同目录未见 requirements-analysis.md）"]},
        )
    if args.single_doc and not (args.because or "").strip():
        raise ImError("--single-doc 必须带 --because（用户确认无独立需规文档的原话摘要）")

    # 目标文件列表（禁止登记构建配置文件，防止建出无法过 guard 的死台账）
    file_entries: list[dict[str, Any]] = []
    if args.files:
        for rf in args.files:
            rel = rel_inside(repo, rf, "目标文件")
            if Path(rel).name in _BUILD_CONFIG_NAMES:
                raise ImError(f"禁止将构建配置文件 `{rel}` 登记为实现目标文件（pom.xml/package.json 等一律禁改）")
            if not (repo / rel).is_file():
                raise ImError(f"目标文件不存在：`{rel}`")
            file_entries.append({"path": rel, "action": "modify" if args.modify_mode else "create"})
    elif sk_handoff and sk_handoff["files"]:
        for fe in sk_handoff["files"]:
            rel = rel_inside(repo, fe["path"], "骨架目标文件")
            if Path(rel).name in _BUILD_CONFIG_NAMES:
                raise ImError(f"骨架台账包含禁止修改的构建配置文件：`{rel}`")
            file_entries.append({"path": rel, "action": fe.get("action") or "create", "role": fe.get("role")})
    else:
        raise ImError("缺少目标实现文件清单", "传 `--from-skeleton` 继承骨架清单，或显式传 `--files <文件...>`")

    # 审查既有代码规范 + 加载基础设施复用清单
    sk_rules_file = args.rules or (sk_handoff["rules_file"] if sk_handoff else None)
    if sk_rules_file:
        sk_rules_file = str(Path(sk_rules_file).resolve())
    infra = load_infra_catalog(repo)
    standards_sources = collect_standards_sources(repo, design_abs, sk_rules_file, dd_ctx["standards"])
    brief_path = render_rules_brief(out_dir, slug, standards_sources, infra)

    # 确定性拆解详设 & 需规义务账本 + 提取骨架 TODO + 冻结公共契约签名 + 冻结 git 基准
    design_ob = extract_design_obligations(design_abs, design_disp)
    spec_ob = extract_spec_obligations([(p, d) for p, d, _, _, _ in spec_entries], design_fallback=design_ob)
    if not design_ob["items"]:
        raise ImError(
            f"详设文档 `{design_disp}` 未拆出任何义务项（缺少 `##` 二级章节或有效条款），无法支撑 Round 1 复核",
            "补充 `##` 章节结构后重试 init",
        )
    if not spec_ob["items"]:
        raise ImError(
            f"需规文档未拆出任何义务项（缺少 `##` 二级章节或有效条款），禁止让 Round 2 空转通过",
            "为需规文档补充 `##` 章节结构后重试 init",
        )

    baseline_head = git_head_sha(repo)
    todos = extract_todos(repo, file_entries, base_ref=baseline_head)
    contract_snap = capture_contract_snapshot(repo, file_entries)
    baseline_dirty = sorted(git_dirty_files(repo) or set())
    baseline_dirty_hashes = {rel: sha256_file(repo / rel) for rel in baseline_dirty}

    st: dict[str, Any] = {
        "version": STATE_VERSION,
        "feature": slug,
        "repo": str(repo),
        "out_dir": str(out_dir),
        "phase": "init",
        "from_skeleton": bool(sk_handoff and not args.files),
        "design": {
            "path": design_disp,
            "abs_path": str(design_abs),
            "in_repo": design_in_repo,
            "status": d_status,
            "sha256": sha256_file(design_abs),
        },
        "specs": [
            {"path": d, "abs_path": str(p), "in_repo": ir, "status": s, "sha256": h}
            for p, d, ir, s, h in spec_entries
        ],
        "single_doc_because": args.because.strip() if args.single_doc else None,
        "files": file_entries,
        "extra_files": [],
        "todos": todos,
        "deferred_todos": {},
        "rules_file": sk_rules_file,
        "compile_cmd": args.compile_cmd if args.compile_cmd is not None else (sk_handoff["compile_cmd"] if sk_handoff else None),
        "classes": args.classes if args.classes is not None else (sk_handoff["classes"] if sk_handoff else None),
        "test_cmd": args.test_cmd,
        "rules_brief": str(brief_path),
        "standards_sources": standards_sources,
        "infra_source": infra["source"],
        "contract_snapshot": contract_snap,
        "contract_changes": [],
        "allow_suppress": False,
        "baseline_head": baseline_head,
        "baseline_dirty_files": baseline_dirty,
        "baseline_dirty_hashes": baseline_dirty_hashes,
        "obligations": {"design": design_ob, "spec": spec_ob},
        "plan": None,
        "plan_approved": None,
        "reviews": {
            "1": {"verdicts": {}, "dirty_ids": [], "snapshot": {}},
            "2": {"verdicts": {}, "dirty_ids": [], "snapshot": {}},
            "delta": {"verdicts": {}, "dirty_ids": [], "snapshot": {}},
        },
        "conflicts": [],
        "reviewed_snapshot": {},
        "delta_dirty_ids": [],
        "full_check_rounds": 0,
        "last_fail_sig": "",
        "same_fail_streak": 0,
        "waived": {},
        "created_at": now_iso(),
    }
    save_ledger(out_dir, st)

    lines = [
        f"已初始化特性 `{slug}`（{'衔接骨架台账' if st['from_skeleton'] else '独立直入'}）",
        f"  产物目录：{out_dir}",
        f"  详设文档：{design_disp}（{d_status}）→ 自动拆出详设义务 {len(design_ob['items'])} 条（D001..D{len(design_ob['items']):03d}）",
        f"  需规文档：{', '.join(s['path'] for s in st['specs']) or '单文档验收模式'} → 自动拆出需规义务 {len(spec_ob['items'])} 条（R001..R{len(spec_ob['items']):03d}）",
        f"  目标文件：{len(file_entries)} 个 | 骨架 TODO/桩：{len(todos)} 条 | 冻结公共签名：{sum(len(v) for v in contract_snap.values())} 个",
        f"  规范清单已落盘：{st['rules_brief']}",
        f"  基础设施复用源：{infra['source']}（工具类 {infra['item_count']} 项，公共库 {infra['lib_count']} 个）",
    ]
    if not design_in_repo:
        lines.append("  提示：详设路径位于目标仓外，跨机迁移时可能失效")
    return EXIT_OK, next_hint_for_state(st), {"lines": lines, "out_dir": str(out_dir), "obligations_counts": {"design": len(design_ob["items"]), "spec": len(spec_ob["items"])}}


def cmd_obligations(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    if args.batch:
        raw = read_json(Path(args.batch), "补充义务批次文件")
        add_d, add_r = merge_supplement_obligations(st, raw)
        save_ledger(out_dir, st)
        return EXIT_OK, next_hint_for_state(st), {"lines": [f"已补充义务项：详设 +{add_d} 条，需规 +{add_r} 条"]}

    ob = st.get("obligations") or {}
    lines = []
    for label, key in (("详设义务（Round 1）", "design"), ("需规义务（Round 2）", "spec")):
        items = (ob.get(key) or {}).get("items") or []
        lines.append(f"== {label}（共 {len(items)} 条）==")
        for it in items:
            tok_s = f" [探针:{','.join(t['value'] for t in it.get('probe_tokens') or [])}]" if it.get("probe_tokens") else ""
            lines.append(f"  {it['id']} [{it['kind']}|{it['section']}] {it['text']}{tok_s}")
    return EXIT_OK, next_hint_for_state(st), {"lines": lines, "obligations": ob}


def cmd_plan(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    if args.batch and args.approve:
        raise ImError("--batch 与 --approve 不能同时传：先登记计划表给用户看，获批后再单独 --approve")
    if not args.batch and not args.approve:
        raise ImError("plan 需要传 `--batch <reuse-plan.json>` 或 `--approve --because \"<原话>\"`")

    if args.batch:
        raw_plan = read_json(Path(args.batch), "reuse-plan.json")
        infra = load_infra_catalog(repo)
        validated = validate_reuse_plan(repo, st, raw_plan, infra)
        st["plan"] = validated
        st["extra_files"] = validated["extra_files"]
        st["plan_approved"] = None
        st["phase"] = "planned"
        save_ledger(out_dir, st)

        lines = [f"拆细与复用计划校验通过（共 {len(validated['batches'])} 批，新增辅助文件 {len(validated['extra_files'])} 个）："]
        for b in validated["batches"]:
            ru_s = ", ".join(r["symbol"] for r in b["reuse"]) or "无"
            di_s = ", ".join(d["what"] for d in b["implement_directly"]) or "无"
            lines.append(
                f"  - {b['id']} {b['title']} | 文件 {len(b['files'])} | TODO {len(b['todos'])} | "
                f"D {len(b['design_ids'])} / R {len(b['req_ids'])} | 复用：{ru_s} | 直接实现：{di_s}"
            )
        if validated["skeleton_gaps"]:
            lines.append("  发现骨架缺口：" + "；".join(validated["skeleton_gaps"]))
        if validated["unmapped_design_ids"]:
            lines.append(f"  提醒：有 {len(validated['unmapped_design_ids'])} 条详设义务未映射到批次（将在 Round 1 仍被强制逐条核查）：{', '.join(validated['unmapped_design_ids'][:10])}")
        if validated["unmapped_req_ids"]:
            lines.append(f"  提醒：有 {len(validated['unmapped_req_ids'])} 条需规义务未映射到批次（将在 Round 2 仍被强制逐条核查）：{', '.join(validated['unmapped_req_ids'][:10])}")
        return EXIT_FLOW, next_hint_for_state(st), {"lines": lines, "plan": validated}

    # --approve
    if not st.get("plan"):
        raise ImError("还没有登记拆细与复用计划", f"先跑 `im.py plan --feature {slug} --batch <reuse-plan.json>`")
    if not (args.because or "").strip():
        raise ImError("--approve 必须带 --because（用户明确批准计划的原话摘要）")
    st["plan_approved"] = {"because": args.because.strip(), "at": now_iso()}
    st["phase"] = "approved"
    save_ledger(out_dir, st)
    return EXIT_OK, next_hint_for_state(st), {"lines": [f"计划已批准（依据：{args.because.strip()}），解锁按批次实现"]}


def cmd_next(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    if st["phase"] not in ("approved", "implementing"):
        return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"当前阶段 `{st['phase']}` 不处于编写期"]}
    batches = (st.get("plan") or {}).get("batches") or []
    pending = [b for b in batches if b.get("status") != "done"]
    if not pending:
        st["phase"] = "review-1"
        save_ledger(out_dir, st)
        return EXIT_OK, next_hint_for_state(st), {"lines": ["全部编写批次已完成，自动推进至第一轮详设一致性复核（review-1）"]}

    cur = pending[0]
    st["phase"] = "implementing"
    brief_path = _render_batch_brief(out_dir, st, cur)
    save_ledger(out_dir, st)
    brief_str = str(brief_path)
    lines = [
        f"当前编写批次：{cur['id']} — {cur['title']}（剩余 {len(pending)}/{len(batches)} 批）",
        f"  上下文切片已生成：`{brief_str}`（内含 TODO + 关联详设原文 + 需规条款 + 复用清单）",
        f"  目标文件：{', '.join(cur.get('files') or [])}",
    ]
    return EXIT_OK, f"通读 `{brief_str}` 并完成本批代码实现，写完后执行 `im.py check --feature {slug} --stage build --batch {cur['id']}`", {"lines": lines, "batch": cur, "brief": brief_str, "out_dir": str(out_dir)}


def cmd_probe(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    probe = run_probe(repo, all_target_file_entries(st), st.get("obligations") or {}, base_ref=st.get("baseline_head"))
    st["last_probe"] = probe
    save_ledger(out_dir, st)
    lines = [
        f"确定性硬探针完成（扫描 {probe['scanned_files']} 个文件）：未命中 {probe['miss_count']} 处，禁用术语命中 {probe['avoid_hit_count']} 处"
    ]
    for iid, toks in sorted((probe.get("probe_misses") or {}).items()):
        lines.append(f"  [PROBE_MISS] {iid}: " + ", ".join(f"{t['kind']}={t['value']}" for t in toks))
    for iid, hits in sorted((probe.get("avoid_hits") or {}).items()):
        for h in hits:
            lines.append(f"  [AVOID_HIT] {iid}: `{h['alias']}` 出现在 {h['file']}:L{h['line']}")
    return EXIT_OK, next_hint_for_state(st), {"lines": lines, "probe": probe}


def cmd_review_next(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    rname = str(args.round)

    drifts = _check_doc_drift(repo, st)
    if drifts:
        return (
            EXIT_FLOW,
            f"文档指纹漂移（{'；'.join(drifts)}）：义务账本与行号已过期，请核对文档变更后执行 `im.py init --reset ...` 重新对齐",
            {"lines": ["拦截（doc-drift）：" + "；".join(drifts)]},
        )

    # 严格阶段门禁：绝不允许在 review-2 / polishing / delta-review / done 重跑 --round 1 覆盖快照或复活终态
    if rname == "1":
        if st["phase"] in ("approved", "implementing"):
            pending_b = [b for b in ((st.get("plan") or {}).get("batches") or []) if b.get("status") != "done"]
            if pending_b:
                return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"禁止跳步：仍有 {len(pending_b)} 个编写批次未过最小编译验证"]}
            st["phase"] = "review-1"
        elif st["phase"] != "review-1":
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"复核次序门禁：Round 1 仅允许在 `review-1` 阶段执行（当前阶段：`{st['phase']}`）"]}
    elif rname == "2":
        if st["phase"] != "review-2":
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"复核次序门禁：必须先清零第一轮详设一致性复核（review-1），当前阶段 `{st['phase']}`"]}
    elif rname == "delta":
        if st["phase"] != "delta-review":
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"当前阶段 `{st['phase']}` 无待执行的精修后增量复核"]}

    rem = pending_items_for_round(st, rname)
    if not rem:
        adv = try_advance_review_phase(repo, st, rname)
        save_ledger(out_dir, st)
        if adv.get("same_round_dirty_ids"):
            ids = ", ".join(adv["same_round_dirty_ids"])
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"检测到同轮次后续批次修改了已验文件，自动重标脏以下项：{ids}"]}
        if adv.get("r1_backcheck_ids"):
            ids = ", ".join(adv["r1_backcheck_ids"])
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"检测到 Round 2 期间修改了代码，回切 `review-1` 补验：{ids}"]}
        if adv["open_conflicts"]:
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"Round {rname} 无待审新项，但仍有 {adv['open_conflicts']} 条 DOC_CONFLICT 待人工仲裁"]}
        return EXIT_OK, next_hint_for_state(st), {"lines": [f"Round {rname} 全部义务项已清零，阶段推进至 `{st['phase']}`"]}

    prompt_path, batch, probe = emit_review_prompt(repo, st, rname, out_dir=out_dir)
    save_ledger(out_dir, st)
    prompt_str = str(prompt_path)
    out_p = str(prompts_dir(out_dir, slug) / f"review-r{rname}-result.json")
    lines = [
        f"Round {rname} 独立复核批次已就绪：{batch[0]['id']}..{batch[-1]['id']}（本批 {len(batch)} 条，总剩余 {len(rem)} 条）",
        f"  独立审查 prompt：`{prompt_str}`",
        f"  硬探针预警：PROBE_MISS {probe['miss_count']} 处，AVOID_HIT {probe['avoid_hit_count']} 处",
        f"  推荐执行器：派独立只读子代理 `impl-reviewer` 读 `{prompt_str}` 并将 JSON 写到 `{out_p}`",
    ]
    return EXIT_OK, f"派独立子代理 `impl-reviewer` 审阅 `{prompt_str}` 后执行 `im.py review-submit --feature {slug} --round {rname} --batch {out_p}`", {"lines": lines, "prompt": prompt_str, "result_path": out_p, "out_dir": str(out_dir), "items": [b["id"] for b in batch]}


def cmd_review_submit(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    drifts = _check_doc_drift(repo, st)
    if drifts:
        return (
            EXIT_FLOW,
            f"文档指纹漂移（{'；'.join(drifts)}）：请重新对齐文档与义务账本",
            {"lines": ["拦截（doc-drift）：" + "；".join(drifts)]},
        )
    rname = str(args.round)
    raw_sub = read_json(Path(args.batch), "复核结果 JSON")
    res = submit_review_batch(repo, st, rname, raw_sub)
    save_ledger(out_dir, st)

    c = res["counts"]
    lines = [
        f"Round {rname} 复核批次验真并入账：MATCH {c['MATCH']} / MISMATCH {c['MISMATCH']} / MISSING {c['MISSING']} / DOC_CONFLICT {c['DOC_CONFLICT']}"
    ]
    if res.get("same_round_dirty_ids"):
        lines.append(
            f"检测到同轮次后续修复改了已验证文件，自动重标脏并要求复验：{', '.join(res['same_round_dirty_ids'])}"
        )
        return EXIT_FLOW, next_hint_for_state(st), {"lines": lines, "result": res}
    if res["r1_backcheck_ids"]:
        lines.append(
            f"检测到 Round 2 期间修改了代码，自动标脏受影响的 Round 1 详设项（{', '.join(res['r1_backcheck_ids'])}），阶段回切 `review-1` 补验"
        )
        return EXIT_FLOW, next_hint_for_state(st), {"lines": lines, "result": res}
    if res["round_completed"]:
        if res.get("r2_backcheck_ids"):
            lines.append(f"检测到 Round 1 回检期间修改了代码，已同步标脏 Round 2 受影响需规项：{', '.join(res['r2_backcheck_ids'])}")
        lines.append(f"Round {rname} 全部义务项已清零并锁定代码指纹！阶段推进至 `{st['phase']}`")
        return EXIT_OK, next_hint_for_state(st), {"lines": lines, "result": res}
    if c["MISMATCH"] or c["MISSING"]:
        lines.append("存在代码偏差或遗漏：请先按 fix_hint 修复代码，再重跑 `im.py review-next` 对失败项复验")
    if res["open_conflicts"]:
        lines.append(f"存在 {res['open_conflicts']} 条文档冲突待人工仲裁（`im.py resolve`）")
    return EXIT_FLOW, next_hint_for_state(st), {"lines": lines, "result": res}


def cmd_resolve(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    rec = resolve_conflict(st, args.id, args.decision, args.because)
    phase_to_round = {"review-1": "1", "review-2": "2", "delta-review": "delta"}
    rname = phase_to_round.get(st["phase"])
    adv = try_advance_review_phase(repo, st, rname) if rname else None
    save_ledger(out_dir, st)

    lines = [f"已裁决 `{rec['item_id']}` -> decision={rec['decision']}（依据：{rec['because']}）"]
    if rec["decision"] == "code":
        lines.append("该条款已标脏：请按文档修正代码后重新跑该轮复核验真")
    elif rec["decision"] == "doc":
        lines.append("已按当前代码口径放行，交付摘要会提醒回同步文档")
    if adv and adv.get("round_completed"):
        lines.append(f"本轮复核已全部清零，自动推进至 `{st['phase']}`")
    return EXIT_OK, next_hint_for_state(st), {"lines": lines, "conflict": rec}


def cmd_check(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    stage = args.stage

    # 先校验阶段门禁与文档指纹，拒绝的调用绝不写副作用（不提前落盘 --waive / --compile-cmd）
    if stage == "build":
        if st["phase"] not in ("approved", "implementing"):
            return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"当前阶段 `{st['phase']}` 不适合运行 --stage build"]}
    else:
        if st["phase"] in ("init", "planned", "approved", "implementing", "review-1", "review-2", "delta-review"):
            return (
                EXIT_FLOW,
                next_hint_for_state(st),
                {"lines": [f"门禁次序拦截：规范与架构精修必须在当前复核阶段清零后执行（当前阶段：`{st['phase']}`）"]},
            )
        drifts = _check_doc_drift(repo, st)
        if drifts:
            return (
                EXIT_FLOW,
                f"文档指纹漂移（{'；'.join(drifts)}）：请先对齐文档与义务账本",
                {"lines": ["拦截（doc-drift）：" + "；".join(drifts)]},
            )

    if args.compile_cmd is not None:
        st["compile_cmd"] = args.compile_cmd or None
    if args.classes is not None:
        st["classes"] = args.classes or None
    if args.test_cmd is not None:
        st["test_cmd"] = args.test_cmd or None

    # 放行登记（仅允许放行 rules/compile/arch/verify，guard 不可放行）
    if args.waive:
        if not (args.because or "").strip():
            raise ImError("--waive 必须带 --because（用户同意放行的原话摘要）")
        bad = [w for w in args.waive.split(",") if w and w not in WAIVABLE_GATES]
        if bad:
            raise ImError(f"--waive 只认 {', '.join(WAIVABLE_GATES)}，不认 {', '.join(bad)}（guard 守卫不可放行）")
        for w in filter(None, args.waive.split(",")):
            st.setdefault("waived", {})[w] = {"because": args.because.strip(), "at": now_iso()}
    save_ledger(out_dir, st)

    if stage == "build":
        batches = (st.get("plan") or {}).get("batches") or []
        target_batch = next((b for b in batches if b["id"] == args.batch), None) if args.batch else next((b for b in batches if b.get("status") != "done"), None)
        if target_batch is None:
            raise ImError("找不到待验证的编写批次（可显式传 --batch <Bid>）")
        if target_batch.get("build_rounds", 0) >= MAX_BATCH_ROUNDS and not args.reset_rounds:
            return EXIT_FLOW, f"批次 {target_batch['id']} 已连续验证 {MAX_BATCH_ROUNDS} 轮未过：请人介入排障后加 `--reset-rounds` 继续", {"lines": [f"触发批次轮次上限（{MAX_BATCH_ROUNDS} 轮）"]}
        target_batch["build_rounds"] = 1 if args.reset_rounds else target_batch.get("build_rounds", 0) + 1

        waived = st.setdefault("waived", {})
        gates = []
        g_guard = guard_gate(repo, st, batch_id=target_batch["id"], stage="build")
        gates.append(g_guard)
        if g_guard.status not in (FAIL, ERROR):
            comp_list = run_sk_bridge(
                repo, st, want_rules=False, want_compile=True, want_arch=False,
                files_subset=target_batch.get("files"), timeout=args.timeout,
            )
            for cg in comp_list:
                if cg.status in (SKIPPED, ERROR) and cg.key in waived and not any(not i.warn for i in cg.items):
                    cg.note = f"{cg.status}，已放行（{waived[cg.key]['because']}）：{cg.note}"
                    cg.status = WAIVED
                elif cg.status == PASS and cg.key in waived:
                    del waived[cg.key]
                gates.append(cg)

        lines = [f"== 编写期最小验证（批次 {target_batch['id']}，第 {target_batch['build_rounds']}/{MAX_BATCH_ROUNDS} 轮）=="]
        for g in gates:
            lines.extend(format_gate_lines(g))
        blocked = [g for g in gates if g.status not in (PASS, WAIVED)]
        if blocked:
            save_ledger(out_dir, st)
            return EXIT_FLOW, f"按上述 {blocked[0].name} 清单修复后重跑 `im.py check --feature {slug} --stage build --batch {target_batch['id']}`", {"lines": lines, "gates": [g.to_dict() for g in gates]}

        target_batch["status"] = "done"
        remaining_b = [b for b in batches if b.get("status") != "done"]
        if not remaining_b:
            st["phase"] = "review-1"
            lines.append("全部编写批次已过最小编译闭环，自动进入第一轮详设一致性复核（review-1）！")
        else:
            st["phase"] = "implementing"
            lines.append(f"批次 {target_batch['id']} 通过！剩余 {len(remaining_b)} 批待编写。")
        save_ledger(out_dir, st)
        return EXIT_OK, next_hint_for_state(st), {"lines": lines, "gates": [g.to_dict() for g in gates]}

    if st.get("full_check_rounds", 0) >= MAX_FULL_ROUNDS and not args.reset_rounds:
        return EXIT_FLOW, f"规范与架构门禁已修 {MAX_FULL_ROUNDS} 轮未过：请人介入确认后带 `--reset-rounds` 重跑", {"lines": [f"触发精修轮次上限（{MAX_FULL_ROUNDS} 轮）"]}
    st["full_check_rounds"] = 1 if args.reset_rounds else st.get("full_check_rounds", 0) + 1
    if args.reset_rounds:
        st["same_fail_streak"] = 0
        st["last_fail_sig"] = ""

    waived = st.setdefault("waived", {})
    gates = []
    # 1. guard
    g_guard = guard_gate(repo, st, batch_id=None, stage="full")
    gates.append(g_guard)
    # 2–4. rules → compile → arch（零复制走 sk.py）
    if g_guard.status not in (FAIL, ERROR):
        sk_gates = run_sk_bridge(
            repo, st, want_rules=True, want_compile=True, want_arch=True, timeout=args.timeout
        )
        for sg in sk_gates:
            if sg.status in (SKIPPED, ERROR) and sg.key in waived and not any(not i.warn for i in sg.items):
                sg.note = f"{sg.status}，已放行（{waived[sg.key]['because']}）：{sg.note}"
                sg.status = WAIVED
            elif sg.status == PASS and sg.key in waived:
                del waived[sg.key]
            gates.append(sg)
    # 5. verify（既有单测回归）
    if all(g.status in (PASS, WAIVED) for g in gates):
        vg = verify_gate(repo, st, test_cmd=args.test_cmd, timeout=DEFAULT_TEST_TIMEOUT)
        if vg.status in (SKIPPED, ERROR) and "verify" in waived and not any(not i.warn for i in vg.items):
            vg.note = f"{vg.status}，已放行（{waived['verify']['because']}）：{vg.note}"
            vg.status = WAIVED
        elif vg.status == PASS and "verify" in waived:
            del waived["verify"]
        gates.append(vg)

    lines = [f"== 完整规范与架构检查（第 {st['full_check_rounds']}/{MAX_FULL_ROUNDS} 轮）=="]
    for g in gates:
        lines.extend(format_gate_lines(g))

    blocked = [g for g in gates if g.status not in (PASS, WAIVED)]
    if blocked:
        fsig = failure_signature(gates)
        if fsig and fsig == st.get("last_fail_sig"):
            st["same_fail_streak"] = st.get("same_fail_streak", 0) + 1
        else:
            st["last_fail_sig"] = fsig
            st["same_fail_streak"] = 1 if fsig else 0
        save_ledger(out_dir, st)
        if st["same_fail_streak"] >= 2:
            lines.append("熔断提醒：连续 2 轮出现完全相同的未收敛失败项，请暂停自动修补并交人工裁决！")
            return EXIT_FLOW, f"连续 2 轮同错未收敛：请人工定位卡点后修复，再带 `--reset-rounds` 重跑 `im.py check --feature {slug} --stage full`", {"lines": lines, "gates": [g.to_dict() for g in gates]}
        first = blocked[0]
        if first.status in (SKIPPED, ERROR):
            hint = f"关卡 `{first.name}` 为 {first.status}：先补齐环境/工具；确需放行须用户同意后 `--waive {first.key} --because \"<原话>\"`"
        else:
            hint = f"按上述 `{first.name}` 清单修正代码（禁止加 @SuppressWarnings/eslint-disable 绕过），再重跑 `im.py check --feature {slug} --stage full`"
        return EXIT_FLOW, hint, {"lines": lines, "gates": [g.to_dict() for g in gates]}

    # 5 道门禁全过！检查精修是否改了代码文件 → 若改了触发轻量增量复核（含二次及以上精修标脏）
    st["same_fail_streak"] = 0
    st["last_fail_sig"] = ""
    delta_ids = detect_post_polish_delta(repo, st)
    if delta_ids:
        _enter_delta_review(st, delta_ids)
        save_ledger(out_dir, st)
        lines.append(f"5 道门禁全过！检测到精修改动了代码，需对受影响的 {len(delta_ids)} 条业务义务（{', '.join(delta_ids[:8])}）做一次轻量增量复核确认未改丢逻辑。")
        return EXIT_FLOW, next_hint_for_state(st), {"lines": lines, "gates": [g.to_dict() for g in gates], "delta_dirty_ids": delta_ids}

    st["full_passed_snapshot"] = compute_files_snapshot(repo, all_target_paths(st))
    save_ledger(out_dir, st)
    lines.append("5 道门禁全过且相对双轮复核快照无代码漂移，可以收工！")
    return EXIT_OK, f"执行 `im.py finish --feature {slug}` 输出交付摘要与下游交接指引", {"lines": lines, "gates": [g.to_dict() for g in gates]}


def cmd_amend(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)
    changed_notes: list[str] = []

    if args.add_file:
        if not (args.reason or "").strip():
            raise ImError("--add-file 必须带 --reason 说明新增/修改原因")
        rel = rel_inside(repo, args.add_file, "--add-file")
        if Path(rel).name in _BUILD_CONFIG_NAMES:
            raise ImError(f"禁止通过 amend 将构建配置文件 `{rel}` 加入写入白名单（pom.xml/package.json 等一律禁改）")
        action = "modify" if (repo / rel).is_file() else "create"
        if rel not in set(all_target_paths(st)):
            st.setdefault("extra_files", []).append({"path": rel, "action": action, "reason": args.reason.strip()})
            changed_notes.append(f"白名单新增 `{rel}`（{action}：{args.reason.strip()}）")

    if args.contract_change:
        if not (args.because or "").strip():
            raise ImError("--contract-change 必须带 --because（用户确认调整公共契约的原话）")
        old_snap = st.get("contract_snapshot") or {}
        new_snap = capture_contract_snapshot(repo, all_target_file_entries(st))
        removed_summary = []
        for f, old_sigs in old_snap.items():
            diff = sorted(set(old_sigs) - set(new_snap.get(f, [])))
            if diff:
                removed_summary.append(f"{f}: {', '.join(diff)}")
        st.setdefault("contract_changes", []).append({
            "change": args.contract_change.strip(),
            "because": args.because.strip(),
            "removed_signatures": removed_summary,
            "at": now_iso(),
        })
        # 刷新快照为当前批准后的基线；此后 guard_gate 仍持续检测新的未声明签名漂移
        st["contract_snapshot"] = new_snap
        diff_note = f"（已批准变更签名：{'；'.join(removed_summary)}）" if removed_summary else ""
        changed_notes.append(f"登记公共契约变更并刷新基线快照{diff_note}（后续未声明漂移仍会拦截，收工后同步设计文档）：{args.contract_change.strip()}")

    if args.defer:
        if not (args.because or "").strip():
            raise ImError("--defer 必须带 --because（用户同意延期该 TODO 的原话）")
        st.setdefault("deferred_todos", {})[args.defer] = {"because": args.because.strip(), "at": now_iso()}
        changed_notes.append(f"登记延期 TODO `{args.defer}`（{args.because.strip()}）")

    if args.allow_suppress:
        if not (args.because or "").strip():
            raise ImError("--allow-suppress 必须带 --because（用户同意豁免抑制标记的原话）")
        st["allow_suppress"] = {"because": args.because.strip(), "at": now_iso()}
        changed_notes.append(f"放行规则抑制检查（{args.because.strip()}）")

    if not changed_notes:
        raise ImError("amend 至少需要指定 --add-file / --contract-change / --defer / --allow-suppress 之一")
    save_ledger(out_dir, st)
    return EXIT_OK, next_hint_for_state(st), {"lines": ["已登记变更："] + [f"  - {n}" for n in changed_notes]}


def cmd_finish(args: argparse.Namespace, repo: Path, out_dir: Path) -> tuple[int, str, dict[str, Any]]:
    slug = resolve_feature(out_dir, getattr(args, "feature", None))
    st = load_ledger(out_dir, slug)

    drifts = _check_doc_drift(repo, st)
    if drifts:
        return (
            EXIT_FLOW,
            f"文档指纹漂移（{'；'.join(drifts)}）：请核对变更并重新对齐义务账本后再收工",
            {"lines": ["拦截（doc-drift）：" + "；".join(drifts)]},
        )

    # 终态闸门校验
    if st["phase"] not in ("polishing", "done"):
        return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"未到收工阶段（当前：`{st['phase']}`），须先过双轮复核与完整规范检查"]}
    if pending_items_for_round(st, "1") or pending_items_for_round(st, "2"):
        return EXIT_FLOW, next_hint_for_state(st), {"lines": ["仍有未清零的详设或需规复核项，禁止收工"]}
    open_conf = [c for c in st.get("conflicts") or [] if c.get("status") == "待仲裁"]
    if open_conf:
        return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"仍有 {len(open_conf)} 条待仲裁文档冲突，禁止收工"]}

    cur_snap = compute_files_snapshot(repo, all_target_paths(st))
    if st.get("full_passed_snapshot") != cur_snap:
        return (
            EXIT_FLOW,
            f"代码在最后一次全量 check 之后有改动：请重跑 `im.py check --feature {slug} --stage full`",
            {"lines": ["拦截：代码文件指纹与最近一次 full check 通过快照不一致"]},
        )
    delta_ids = detect_post_polish_delta(repo, st)
    if delta_ids:
        _enter_delta_review(st, delta_ids)
        save_ledger(out_dir, st)
        return EXIT_FLOW, next_hint_for_state(st), {"lines": [f"拦截：精修改动影响 {len(delta_ids)} 条业务义务，须先完成 delta 复核"]}

    st["phase"] = "done"
    st["finished_at"] = now_iso()
    save_ledger(out_dir, st)

    d_cnt = len(((st.get("obligations") or {}).get("design") or {}).get("items") or [])
    r_cnt = len(((st.get("obligations") or {}).get("spec") or {}).get("items") or [])
    batches = (st.get("plan") or {}).get("batches") or []
    reused = [r["symbol"] for b in batches for r in (b.get("reuse") or [])]
    direct = [d["what"] for b in batches for d in (b.get("implement_directly") or [])]
    doc_updates = [c for c in st.get("conflicts") or [] if c.get("decision") == "doc"]

    lines = [
        f"== 详细逻辑实现交付摘要（特性 `{slug}`）==",
        f"  产物目录：{out_dir}",
        f"  实现文件：{len(all_target_paths(st))} 个 | 清理骨架 TODO：{len(st.get('todos') or []) - len(st.get('deferred_todos') or {})}/{len(st.get('todos') or [])} 条",
        f"  业务复核覆盖：详设义务 {d_cnt}/{d_cnt}（Round 1）| 需规义务 {r_cnt}/{r_cnt}（Round 2）| 0 待仲裁",
        f"  规范精修轮次：{st.get('full_check_rounds', 0)} 轮 | 放行关卡：{', '.join((st.get('waived') or {}).keys()) or '无'}",
        f"  复用存量设施：{', '.join(sorted(set(reused))) or '无'}",
        f"  无现成直接实现：{', '.join(direct[:8]) or '无'}",
    ]
    if doc_updates or st.get("contract_changes"):
        lines.append(f"  待回同步文档提醒：仲裁按代码为准 {len(doc_updates)} 条，契约变更 {len(st.get('contract_changes') or [])} 条")
    lines += [
        "  下游衔接建议：",
        "    1. 补单元测试 → `batch-unit-test-generator` / `java-unit-test-generator`",
        "    2. 变更代码审查 → `diff-review`（敏感日志合规 → `sensitive-log-review`）",
        "    3. 若本次新沉淀了跨模块公共工具类 → 运行 `kw.py infra --write` 更新基础设施清单",
    ]
    return EXIT_OK, "详细逻辑实现已交付，按上述下游建议进入单测与代码审查", {"lines": lines, "out_dir": str(out_dir)}


# ==================== 参数解析与主入口 ====================


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help="目标库根目录（默认 CWD）")
    common.add_argument("-o", "--output-dir", default=argparse.SUPPRESS, help="执行产物目录（默认 <当前工作空间>/docs/agentspace/code-implementer）")
    common.add_argument("--log", default=argparse.SUPPRESS, help="日志文件（默认 <out_dir>/im.log）")
    common.add_argument("--feature", default=argparse.SUPPRESS, help="特性 slug（多特性隔离，默认活跃特性）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="stdout 输出单个 JSON 对象")

    p = argparse.ArgumentParser(
        prog="im.py",
        description="code-implementer 轻协议引擎：规范先行 + 复用核查 + 详设/需规双轮独立复核 + 规范多轮自动纠正（退出码 0/1/2）",
    )
    p.add_argument("--repo", default=".", help="目标库根目录（默认 CWD；子命令前后均可传）")
    p.add_argument("-o", "--output-dir", default=None, help="执行产物目录（默认 <当前工作空间>/docs/agentspace/code-implementer；子命令前后均可传）")
    p.add_argument("--log", default=None, help="日志路径")
    p.add_argument("--feature", default=None, help="特性 slug")
    p.add_argument("--json", action="store_true", help="stdout 输出单个 JSON 对象")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_text: str, func) -> argparse.ArgumentParser:
        s = sub.add_parser(name, parents=[common], help=help_text)
        s.set_defaults(func=func)
        return s

    add("status", "查看台账状态与下一步（中断恢复入口）", cmd_status)

    s = add("init", "登记详设/需规与目标文件，审查规范清单，拆出 D/R 原子义务账本", cmd_init)
    s.add_argument("--from-skeleton", action="store_true", help="自动继承 docs/agentspace/code-skeleton-generator/state.json 与 todos.md")
    s.add_argument("--design", default=None, help="详细设计文档路径（.md）")
    s.add_argument("--spec", action="append", default=None, help="需规/PRD 文档路径（可多次；未传时自动探测同目录 requirements-analysis.md）")
    s.add_argument("--files", nargs="+", default=None, help="目标实现文件（相对仓库根；不传则从骨架台账继承）")
    s.add_argument("--modify-mode", action="store_true", help="配合 --files 将送检文件按 modify 处理（仅查新增行）")
    s.add_argument("--rules", default=None, help="项目规矩覆盖文件 JSON（覆盖 sk.py 登记项）")
    s.add_argument("--compile-cmd", default=None, help="自定义编译命令")
    s.add_argument("--classes", default=None, help="ArchUnit 编译产物目录，逗号分隔")
    s.add_argument("--test-cmd", default=None, help="既有单测回归命令（可选）")
    s.add_argument("--accept-draft", action="store_true", help="用户明确同意拿 Draft 文档开工")
    s.add_argument("--single-doc", action="store_true", help="用户确认无独立需规文档（Round 2 转详设反向验收）")
    s.add_argument("--because", default=None, help="--accept-draft / --single-doc 的用户原话摘要")
    s.add_argument("--reset", action="store_true", help="重置已有同特性台账")

    s = add("obligations", "查看已拆解的详设/需规义务账本，或对自由格式文档追加补充条目", cmd_obligations)
    s.add_argument("--batch", default=None, help="补充义务 JSON 文件（{design: [...], spec: [...]}）")

    s = add("plan", "登记并校验拆细与复用计划（reuse-plan.json）；--approve 记录用户批准", cmd_plan)
    s.add_argument("--batch", default=None, help="计划文件 reuse-plan.json")
    s.add_argument("--approve", action="store_true", help="记录用户对计划的批准")
    s.add_argument("--because", default=None, help="--approve 的用户原话摘要")

    add("next", "推进到当前待写批次并生成含详设/需规切片的上下文简报", cmd_next)
    add("probe", "运行确定性硬探针（路由/表名/缓存键/权限/禁用术语）", cmd_probe)

    s = add("review-next", "取出下一批待审义务项并生成独立子代理 prompt 文件", cmd_review_next)
    s.add_argument("--round", required=True, choices=("1", "2", "delta"), help="1=详设一致性，2=需规全覆盖，delta=精修后增量复核")

    s = add("review-submit", "提交本批独立复核 JSON 并执行 4 重盘面验真", cmd_review_submit)
    s.add_argument("--round", required=True, choices=("1", "2", "delta"))
    s.add_argument("--batch", required=True, help="独立审查员产出的 JSON 结果文件路径")

    s = add("resolve", "对复核发现的 DOC_CONFLICT 记录人工仲裁结论", cmd_resolve)
    s.add_argument("--id", required=True, help="义务编号（如 D007 / R003）")
    s.add_argument("--decision", required=True, choices=("code", "doc", "waive"), help="code=改代码重审，doc=按代码为准并待同步文档，waive=豁免")
    s.add_argument("--because", required=True, help="用户裁决原话摘要")

    s = add("check", "运行门禁：--stage build（编写期 guard+编译）或 --stage full（复核后完整 5 关 + 多轮纠偏）", cmd_check)
    s.add_argument("--stage", choices=("build", "full"), default="full")
    s.add_argument("--batch", default=None, help="配合 --stage build 指定批次 ID")
    s.add_argument("--waive", default=None, help="放行 SKIPPED/ERROR 关卡，逗号分隔（rules,compile,arch,verify）")
    s.add_argument("--because", default=None, help="--waive 的用户原话摘要")
    s.add_argument("--compile-cmd", default=None, help="更新自定义编译命令")
    s.add_argument("--classes", default=None, help="更新 ArchUnit classes 目录")
    s.add_argument("--test-cmd", default=None, help="更新既有单测回归命令")
    s.add_argument("--timeout", type=int, default=DEFAULT_COMPILE_TIMEOUT, help=f"编译超时秒数（默认 {DEFAULT_COMPILE_TIMEOUT}）")
    s.add_argument("--reset-rounds", action="store_true", help="人工介入后重置修复轮次与熔断计数")

    s = add("amend", "受控登记额外文件、公共契约调整、延期 TODO 或放行抑制标记", cmd_amend)
    s.add_argument("--add-file", default=None, help="登记额外新增/修改文件路径")
    s.add_argument("--reason", default=None, help="--add-file 原因")
    s.add_argument("--contract-change", default=None, help="登记公共契约签名变更说明")
    s.add_argument("--defer", default=None, help="显式延期的骨架 TODO 编号（如 T003）")
    s.add_argument("--allow-suppress", action="store_true", help="经用户确认后放行抑制标记拦截")
    s.add_argument("--because", default=None, help="用户确认原话摘要")

    add("finish", "终验双轮复核、0 待仲裁、代码指纹与 5 道门禁后收工并输出交付摘要", cmd_finish)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    repo = Path(getattr(args, "repo", ".")).resolve()
    out_dir = resolve_output_dir(getattr(args, "output_dir", None))
    log_path = Path(getattr(args, "log", None) or out_dir / "im.log")
    probe_only = args.cmd not in _MUTATING_CMDS and getattr(args, "log", None) is None and not out_dir.exists()

    try:
        setup_logging(log_path, create_dirs=not probe_only)
    except OSError as e:
        msg = f"日志初始化失败：{e}"
        if as_json:
            print(json.dumps({"exit": EXIT_ERR, "error": msg, "next_step": "检查 --log 路径与权限"}, ensure_ascii=False))
        else:
            print(f"错误: {msg}")
            next_step("检查 --log 路径与权限")
        return EXIT_ERR

    code, nxt, extra = EXIT_ERR, "按 SKILL.md 工作流修正后重试", {}
    try:
        LOG.info("[cmd] im.py %s repo=%s out_dir=%s", " ".join(argv), repo, out_dir)
        lock_ctx = ledger_lock(out_dir) if args.cmd in _MUTATING_CMDS else contextlib.nullcontext()
        with lock_ctx:
            code, nxt, extra = args.func(args, repo, out_dir)
    except ImError as e:
        code, nxt, extra = EXIT_ERR, e.next_, {"lines": [f"错误: {e.msg}"], "error": e.msg}
    except OSError as e:
        code, nxt, extra = EXIT_ERR, "检查路径、权限或磁盘后重试", {"lines": [f"错误: IO 异常：{e}"], "error": str(e)}
    except KeyboardInterrupt:
        code, nxt, extra = EXIT_ERR, "需要时执行 `im.py status` 断点续跑", {"lines": ["已取消"]}
    except Exception as e:  # noqa: BLE001
        LOG.exception("未预期的异常")
        code, nxt, extra = EXIT_ERR, "查看 im.log 调用栈修复脚本后重试", {"lines": [f"错误: {e.__class__.__name__}: {e}"], "error": str(e)}

    lines = extra.pop("lines", [])
    human = "\n".join(lines)
    if as_json:
        payload = {"exit": code, "next_step": nxt, "human": human, **extra}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if human:
            print(human)
        next_step(nxt)
    return code
