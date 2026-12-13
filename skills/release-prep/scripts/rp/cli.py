"""release-prep 单入口 CLI 实现（轻协议：人类摘要 + next_step / --json）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TextIO

from . import SKILL_NAME, VERSION
from . import common as common_mod
from .common import (
    EXIT_ERR,
    EXIT_FLOW,
    EXIT_OK,
    LOG,
    PROJECT_GENERATORS_REL,
    PROJECT_RULES_REL,
    PROJECT_TEMPLATES_REL,
    SLUG_RE,
    RpError,
    agent_dir,
    atomic_write_text,
    format_artifact_path,
    log_path,
    norm_artifact_path,
    norm_repo_rel,
    now_iso,
    repo_lock,
    resolve_artifacts_dir,
    resolve_output_dir,
    resolve_todo_path,
    sanitize_inline_text,
    setup_logging,
)
from .generators import resolve_generator
from .generators.base import GenerateContext, GenerateResult
from .generators.generic_office import OFFICE_GENERATORS as OFFICE_EXTS
from .gitdiff import collect_diff, resolve_repo
from .hooks import hook_status, install_hook, uninstall_hook
from .rules import (
    Ruleset,
    evaluate_rules,
    filter_effective_files,
    fingerprint_paths,
    load_ruleset,
)
from .state import (
    load_state,
    merge_scan_into_state,
    parse_existing_todo,
    save_state,
    sync_markdown_checks,
    write_todo_file,
)
from .templates import find_template, probe_generator_file

PROJECT_RULES_STARTER = """# 项目级投产准备规则覆盖与扩展
# 仅填写需要修改的内置物料，或新增 [[materials]] 块；升级 skill 不会覆盖本文件。
# 校验命令：python3 <skill>/scripts/rp.py rules --validate --repo .

[settings]
# todo_file = "RELEASE_TODO.md"
# output_dir = "release-artifacts"
# base_branch = ""
# extra_exclude_globs = ["**/generated/**"]

# 示例 1：在内置 sql_scripts 规则上追加团队特有的路径
# [[materials]]
# id = "sql_scripts"
#   [materials.when]
#   extra_path_globs = ["**/db-scripts/**"]

# 示例 2：新增一个自定义物料（如灰度发布方案）
# [[materials]]
# id = "canary_plan"
# name = "灰度发布方案"
# category = "发布管控"
# format = "md"
# template = "canary_plan.md"
# description = "涉及核心交易链路改动时准备分批放量与回滚方案"
#   [materials.when]
#   path_globs = ["**/payment/**", "**/trade/**"]
#   semantic_hint = "若涉及核心支付/订单主链路变更，需准备灰度方案"
"""


def _safe_print(text: str, stream: TextIO | None = None) -> None:
    """兼容非 UTF-8 管道（如 Windows cp936），避免 UnicodeEncodeError 导致异常退出码。"""
    target = stream if stream is not None else sys.stdout
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        enc = getattr(target, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, file=target)


def _emit(payload: dict[str, Any], human_lines: list[str], step: str, as_json: bool, code: int) -> int:
    payload["exit_code"] = code
    payload["next_step"] = step
    if as_json:
        _safe_print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        for line in human_lines:
            _safe_print(line)
        if step:
            _safe_print(f"next_step: {step}")
    LOG.info("exit=%d next_step=%s", code, step)
    return code


def _custom_rules_path(args: argparse.Namespace) -> Path | None:
    raw = getattr(args, "rules", None)
    return Path(raw).resolve() if raw else None


def _semantic_candidates(
    ruleset: Ruleset,
    state: dict[str, Any],
    current_head: str = "",
) -> list[dict[str, Any]]:
    """
    返回需要 LLM 语义复核的启用物料：
    1) 当前尚未进入台账且定义了 semantic_hint 的物料；
    2) 已完成的无文件指纹手工/语义补充项，且 HEAD 已前进超过 done_commit（recheck=True）。
    """
    items = state.get("items", {})
    out: list[dict[str, Any]] = []
    for mat in ruleset.materials:
        if not mat.enabled or not mat.when.semantic_hint:
            continue
        existing = items.get(mat.id)
        if existing is None:
            out.append(
                {
                    "id": mat.id,
                    "name": mat.name,
                    "category": mat.category,
                    "format": mat.format,
                    "semantic_hint": mat.when.semantic_hint,
                    "recheck": False,
                }
            )
            continue
        if (
            existing.get("source") in ("llm", "manual")
            and existing.get("status") == "done"
            and not existing.get("matched_files")
            and current_head
            and existing.get("done_commit")
            and existing.get("done_commit") != current_head
        ):
            out.append(
                {
                    "id": mat.id,
                    "name": mat.name,
                    "category": mat.category,
                    "format": mat.format,
                    "semantic_hint": mat.when.semantic_hint,
                    "recheck": True,
                }
            )
    return out


def _summarize_items(state: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    items = list(state.get("items", {}).values())
    pending = [it for it in items if it.get("status") == "pending"]
    needs_review = [it for it in items if it.get("status") == "needs_review"]
    done = [it for it in items if it.get("status") == "done"]
    return pending, needs_review, done


def cmd_scan(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo)
    setup_logging(log_path(repo))
    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    diff = collect_diff(
        repo=repo,
        explicit_base=args.base or "",
        config_base=ruleset.settings.base_branch,
        include_uncommitted=args.include_uncommitted,
    )
    effective_files = filter_effective_files(ruleset, diff)
    matches = evaluate_rules(ruleset, diff)

    with repo_lock(repo):
        todo_path = resolve_todo_path(repo, ruleset.settings.todo_file)
        parsed = parse_existing_todo(todo_path)
        state = load_state(repo)
        merge_scan_into_state(
            state,
            ruleset,
            diff,
            matches,
            parsed,
            effective_file_count=len(effective_files),
        )
        save_state(repo, state)
        todo_path, tpl_available = write_todo_file(repo, state, ruleset, custom_block=parsed.custom_block)

    pending, needs_review, done = _summarize_items(state)
    unfinished = needs_review + pending
    sem_cands = _semantic_candidates(ruleset, state, current_head=diff.head_sha)

    warnings = list(ruleset.warnings)
    if diff.truncated:
        t_files = diff.truncated_files
        warnings.append(
            f"diff 超过行级解析上限已截断（涉及 {len(t_files)} 个文件），部分靠后变更的正则规则可能未覆盖，请人工复核"
        )

    rel_todo = format_artifact_path(todo_path, repo)
    payload = {
        "repo": str(repo),
        "out_dir": str(agent_dir(repo)),
        "todo_file": rel_todo,
        "branch": diff.branch,
        "base_ref": diff.base_ref,
        "base_sha": diff.base_sha,
        "head_sha": diff.head_sha,
        "compare_mode": diff.compare_mode,
        "truncated": diff.truncated,
        "truncated_files": diff.truncated_files,
        "changed_files_count": len(effective_files),
        "changed_files": [
            {"path": f.path, "status": f.status, "added": f.added_count, "removed": f.removed_count}
            for f in effective_files
        ],
        "counts": {
            "total": len(unfinished) + len(done),
            "unfinished": len(unfinished),
            "pending": len(pending),
            "needs_review": len(needs_review),
            "done": len(done),
        },
        "unfinished": [{"id": it["id"], "name": it["name"], "status": it["status"]} for it in unfinished],
        "done": [{"id": it["id"], "name": it["name"]} for it in done],
        "template_available": tpl_available,
        "semantic_candidates": sem_cands,
        "warnings": warnings,
    }

    if args.quiet_hook:
        tpl_note = f"，其中 {len(tpl_available)} 项已有模板可生成" if tpl_available else ""
        review_note = f"（{len(needs_review)} 项代码已变更需复核）" if needs_review else ""
        trunc_note = " [diff已截断]" if diff.truncated else ""
        _safe_print(
            f"[release-prep] 已更新 {rel_todo}: 未完成 {len(unfinished)} 项{review_note} / 已完成 {len(done)} 项{tpl_note}{trunc_note}"
        )
        return EXIT_OK

    lines = [
        f"投产准备清单已更新: {rel_todo}",
        f"分支: {diff.branch} | 基线: {diff.base_ref} ({diff.base_sha[:7]}) -> HEAD ({diff.head_sha[:7]}) | 有效变更文件: {len(effective_files)}",
        f"进度: 未完成 {len(unfinished)} 项（待复核 {len(needs_review)}）/ 已完成 {len(done)} 项",
    ]
    if diff.note:
        lines.append(f"说明: {diff.note}")
    for w in warnings:
        lines.append(f"警告: {w}")
    if unfinished:
        lines.append("未完成项:")
        for it in unfinished:
            tag = " [需复核]" if it["status"] == "needs_review" else ""
            lines.append(f"  - [{it['id']}] {it['name']} ({it['format']}){tag}")
    if done:
        lines.append("已完成项:")
        for it in done:
            lines.append(f"  - [{it['id']}] {it['name']} ({it['format']})")
    if tpl_available:
        lines.append("检测到可用模板（需询问用户是否生成）:")
        for t in tpl_available:
            lines.append(f"  - {t['name']} ({t['id']}): 模板 `{t['template_path']}`")
    if sem_cands:
        lines.append(f"待语义复核候选 ({len(sem_cands)} 项): " + "、".join(c["id"] for c in sem_cands))

    if tpl_available:
        names = "、".join(t["name"] for t in tpl_available)
        step = f"汇报清单并询问用户是否需要生成以下已有模板的物料: {names}"
        code = EXIT_FLOW
    elif unfinished or sem_cands:
        step = "核对 semantic_candidates（如有需补充项调 add-item），随后向用户汇报 RELEASE_TODO.md"
        code = EXIT_FLOW
    else:
        step = "全部投产准备项已完成，可直接汇报结果"
        code = EXIT_OK

    return _emit(payload, lines, step, args.json, code)


def cmd_status(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo)
    setup_logging(log_path(repo), create_dirs=False)
    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    state = load_state(repo)
    last = state.get("last_scan") or {}
    if not last:
        payload = {"initialized": False, "repo": str(repo)}
        return _emit(
            payload,
            ["当前仓库尚未生成投产准备台账。"],
            f"运行 scan 生成 {ruleset.settings.todo_file}",
            args.json,
            EXIT_FLOW,
        )

    todo_path = resolve_todo_path(repo, ruleset.settings.todo_file)
    parsed = parse_existing_todo(todo_path)
    # status 只读，但在内存中反映 MD 最新勾选
    sync_markdown_checks(state, parsed, last.get("head_sha", ""))

    pending, needs_review, done = _summarize_items(state)
    unfinished = needs_review + pending
    mat_by_id = ruleset.by_id()
    tpl_available: list[dict[str, Any]] = []
    for it in unfinished:
        mat = mat_by_id.get(it["id"])
        if mat is None:
            continue
        tpl = find_template(repo, mat)
        if tpl is not None:
            gen = probe_generator_file(repo, mat)
            gen_name = (
                gen.name
                if gen
                else (
                    "generic_office"
                    if tpl.path.suffix.lower() in OFFICE_EXTS
                    else ("generic_text" if tpl.is_text else "")
                )
            )
            tpl_available.append(
                {
                    "id": mat.id,
                    "name": mat.name,
                    "template_path": tpl.display_path,
                    "generator": gen_name,
                }
            )

    rel_todo = format_artifact_path(todo_path, repo)
    payload = {
        "initialized": True,
        "repo": str(repo),
        "out_dir": str(agent_dir(repo)),
        "todo_file": rel_todo,
        "last_scan": last,
        "counts": {
            "unfinished": len(unfinished),
            "pending": len(pending),
            "needs_review": len(needs_review),
            "done": len(done),
        },
        "unfinished": [{"id": it["id"], "name": it["name"], "status": it["status"]} for it in unfinished],
        "done": [{"id": it["id"], "name": it["name"]} for it in done],
        "template_available": tpl_available,
        "hook": hook_status(repo),
    }
    lines = [
        f"上次扫描: {last.get('scanned_at')} | 分支 {last.get('branch')} | 基线 {last.get('base_ref')} -> {(last.get('head_sha') or '')[:7]}",
        f"进度: 未完成 {len(unfinished)} 项（需复核 {len(needs_review)}）/ 已完成 {len(done)} 项",
        f"post-commit hook: {'已安装' if payload['hook']['installed'] else '未安装'}",
    ]
    step = "运行 scan 刷新最新 commit 差异" if unfinished else "当前已全部完成；如有新提交可再运行 scan"
    return _emit(payload, lines, step, args.json, EXIT_OK)


def cmd_evidence(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo)
    setup_logging(log_path(repo), create_dirs=False)
    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    mat_by_id = ruleset.by_id()
    mid = args.material_id
    state = load_state(repo)
    item = state.get("items", {}).get(mid)

    if item is None and mid not in mat_by_id:
        raise RpError(f"未找到物料 id: '{mid}'", "运行 `rp.py rules --list` 查看全部物料 id")

    diff = collect_diff(
        repo=repo,
        explicit_base=args.base or "",
        config_base=ruleset.settings.base_branch,
        include_uncommitted=args.include_uncommitted,
    )
    effective_files = filter_effective_files(ruleset, diff)
    matched_set = set((item or {}).get("matched_files") or [])
    files_detail = []
    for f in effective_files:
        if matched_set and f.path not in matched_set:
            continue
        files_detail.append(
            {
                "path": f.path,
                "status": f.status,
                "is_binary": f.is_binary,
                "truncated": f.truncated,
                "added_count": f.added_count,
                "removed_count": f.removed_count,
                "added_lines": [{"line": ln, "text": txt} for ln, txt in f.added_lines[:80]],
                "removed_lines": [{"line": ln, "text": txt} for ln, txt in f.removed_lines[:40]],
            }
        )

    mat = mat_by_id.get(mid)
    tpl = find_template(repo, mat) if mat else None
    payload = {
        "material_id": mid,
        "name": (item or {}).get("name") or (mat.name if mat else mid),
        "status": (item or {}).get("status", "unmatched"),
        "reasons": (item or {}).get("reasons", []),
        "snippets": (item or {}).get("snippets", []),
        "template": tpl.display_path if tpl else "",
        "truncated": diff.truncated,
        "files": files_detail,
    }
    lines = [
        f"物料证据: [{mid}] {payload['name']} (状态: {payload['status']})",
        f"涉及文件数: {len(files_detail)}" + (f" | 模板: {tpl.display_path}" if tpl else ""),
    ]
    for fd in files_detail[:15]:
        lines.append(f"  - [{fd['status']}] {fd['path']} (+{fd['added_count']}/-{fd['removed_count']})")
    return _emit(payload, lines, "基于以上证据协助生成或复核该物料", args.json, EXIT_OK)


def cmd_add_item(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo)
    setup_logging(log_path(repo))
    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    mat_by_id = ruleset.by_id()

    mid = args.id.strip()
    if not SLUG_RE.match(mid):
        raise RpError(f"物料 id 非法: '{mid}'")
    reason = sanitize_inline_text(args.reason)
    if not reason:
        raise RpError("必须通过 --reason 说明添加原因或证据")

    mat = mat_by_id.get(mid)
    if mat is None and not sanitize_inline_text(args.name):
        raise RpError(
            f"'{mid}' 不在规则集中，新增自定义条目必须提供 --name",
            "请传入 --name '<物料名称>' 或先在 .release-prep/rules.toml 中定义该物料",
        )

    files = [norm_repo_rel(repo, f, "--file") for f in (args.file or []) if f.strip()]

    # 若仓库可计算 diff，复用 diff 摘要与 scan 指纹口径保持一致；否则回退文件哈希
    diff_for_fp = None
    if files:
        try:
            diff_for_fp = collect_diff(repo=repo, config_base=ruleset.settings.base_branch)
        except RpError:
            diff_for_fp = None

    with repo_lock(repo):
        todo_path = resolve_todo_path(repo, ruleset.settings.todo_file)
        parsed = parse_existing_todo(todo_path)
        state = load_state(repo)
        head = (state.get("last_scan") or {}).get("head_sha", "")
        if not head and diff_for_fp is not None:
            head = diff_for_fp.head_sha
        sync_markdown_checks(state, parsed, head)

        items = state.setdefault("items", {})
        ts = now_iso()
        if mid in items:
            item = items[mid]
            if reason not in item.get("reasons", []):
                item.setdefault("reasons", []).append(reason)
            for f in files:
                if f not in item.setdefault("matched_files", []):
                    item["matched_files"].append(f)
            if item.get("matched_files"):
                item["evidence_fingerprint"] = fingerprint_paths(
                    repo, mid, item["matched_files"], diff=diff_for_fp
                )
            item["updated_at"] = ts
        else:
            fp = fingerprint_paths(repo, mid, files, diff=diff_for_fp) if files else ""
            items[mid] = {
                "id": mid,
                "name": sanitize_inline_text(args.name) or (mat.name if mat else mid),
                "category": sanitize_inline_text(args.category) or (mat.category if mat else "补充事项"),
                "format": sanitize_inline_text(args.format) or (mat.format if mat else "md"),
                "owner_hint": mat.owner_hint if mat else "",
                "source": args.source,
                "status": "pending",
                "reasons": [reason],
                "matched_files": files,
                "snippets": [],
                "evidence_fingerprint": fp,
                "done_fingerprint": "",
                "done_at": "",
                "done_commit": "",
                "prev_done_at": "",
                "prev_done_commit": "",
                "reopened_reason": "",
                "artifacts": [],
                "note": "",
                "stale_resolved": False,
                "last_seen_head": head,
                "updated_at": ts,
            }

        save_state(repo, state)
        todo_path, tpl_available = write_todo_file(repo, state, ruleset, custom_block=parsed.custom_block)

    rel_todo = format_artifact_path(todo_path, repo)
    payload = {
        "added_id": mid,
        "out_dir": str(agent_dir(repo)),
        "todo_file": rel_todo,
        "template_available": tpl_available,
    }
    return _emit(
        payload,
        [f"已将物料 [{mid}] 写入 {rel_todo}"],
        "继续补充或向用户汇报更新后的投产清单",
        args.json,
        EXIT_OK,
    )


def cmd_done_or_undo(args: argparse.Namespace, mark_done: bool) -> int:
    repo = resolve_repo(args.repo)
    setup_logging(log_path(repo))
    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    mid = args.material_id

    norm_artifacts: list[str] = []
    if mark_done and getattr(args, "artifact", None):
        for art in args.artifact:
            if art.strip():
                norm_artifacts.append(norm_artifact_path(repo, art, "--artifact"))

    with repo_lock(repo):
        todo_path = resolve_todo_path(repo, ruleset.settings.todo_file)
        parsed = parse_existing_todo(todo_path)
        state = load_state(repo)
        head = (state.get("last_scan") or {}).get("head_sha", "")
        sync_markdown_checks(state, parsed, head)

        item = state.get("items", {}).get(mid)
        if item is None:
            raise RpError(f"当前清单中不存在物料 '{mid}'", "请先运行 scan 或核对 id")

        ts = now_iso()
        if mark_done:
            if not item.get("evidence_fingerprint") and item.get("matched_files"):
                try:
                    d = collect_diff(repo=repo, config_base=ruleset.settings.base_branch)
                except RpError:
                    d = None
                item["evidence_fingerprint"] = fingerprint_paths(repo, mid, item["matched_files"], diff=d)
            item["status"] = "done"
            item["done_at"] = ts
            item["done_commit"] = head
            item["done_fingerprint"] = item.get("evidence_fingerprint", "")
            item["reopened_reason"] = ""
            if norm_artifacts:
                existing_arts = item.setdefault("artifacts", [])
                for a_norm in norm_artifacts:
                    if a_norm not in existing_arts:
                        existing_arts.append(a_norm)
            if getattr(args, "note", None):
                item["note"] = sanitize_inline_text(args.note)
        else:
            item["status"] = "pending"
            item["done_at"] = ""
            item["done_commit"] = ""
            item["done_fingerprint"] = ""
            item["reopened_reason"] = ""
        item["updated_at"] = ts

        save_state(repo, state)
        todo_path, _ = write_todo_file(repo, state, ruleset, custom_block=parsed.custom_block)

    verb = "已完成" if mark_done else "待完成"
    rel_todo = format_artifact_path(todo_path, repo)
    payload = {"material_id": mid, "status": "done" if mark_done else "pending", "out_dir": str(agent_dir(repo)), "todo_file": rel_todo}
    return _emit(
        payload,
        [f"物料 [{mid}] 已标记为{verb}，已刷新 {rel_todo}"],
        "检查剩余待完成项或结束本次复核",
        args.json,
        EXIT_OK,
    )


def cmd_generate(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo)
    setup_logging(log_path(repo))
    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    mat_by_id = ruleset.by_id()
    mid = args.material_id

    mat = mat_by_id.get(mid)
    if mat is None:
        raise RpError(f"规则集中不存在物料 '{mid}'", "运行 `rp.py rules --list` 查看可用物料")

    tpl = find_template(repo, mat)
    if tpl is None:
        raise RpError(
            f"未找到物料 '{mid}' ({mat.name}) 的模板文件",
            f"请将模板放入 {PROJECT_TEMPLATES_REL}/{mid}.{mat.format}（或 skill 的 templates/ 目录）后重试",
        )

    try:
        gen, gen_source = resolve_generator(repo, mat, tpl)
    except RpError:
        raise
    except Exception as exc:
        raise RpError(f"加载或初始化物料 '{mid}' 的生成器失败: {exc}") from exc

    if gen is None:
        raise RpError(
            f"模板 '{tpl.display_path}' 为非纯文本格式，且尚未提供专用生成器脚本",
            f"请参考 references/extending.md 在 {PROJECT_GENERATORS_REL}/{mat.generator or mat.id}.py 添加生成器，或运行 `rp.py evidence {mid}` 获取证据辅助填写",
        )

    diff = collect_diff(
        repo=repo,
        explicit_base=args.base or "",
        config_base=ruleset.settings.base_branch,
        include_uncommitted=args.include_uncommitted,
    )
    out_dir_rel = args.out_dir or ruleset.settings.output_dir
    out_dir = resolve_artifacts_dir(repo, out_dir_rel)

    state = load_state(repo)
    item_state = dict(state.get("items", {}).get(mid) or {})
    if not item_state:
        matches = evaluate_rules(ruleset, diff)
        m = matches.get(mid)
        if m:
            item_state = {
                "id": mid,
                "reasons": m.reasons,
                "matched_files": m.matched_files,
                "snippets": [
                    {"path": s.path, "line": s.line, "sign": s.sign, "text": s.text}
                    for s in m.snippets
                ],
                "evidence_fingerprint": m.evidence_fingerprint,
            }

    ctx = GenerateContext(
        repo=repo,
        branch=diff.branch,
        base_ref=diff.base_ref,
        base_sha=diff.base_sha,
        head_sha=diff.head_sha,
        material=mat,
        item_state=item_state,
        changed_files=filter_effective_files(ruleset, diff),
        template_path=tpl.path,
        output_dir=out_dir,
        dry_run=args.dry_run,
    )
    try:
        result: GenerateResult = gen.run(ctx)
    except RpError:
        raise
    except Exception as exc:
        raise RpError(f"执行生成器 ({gen_source}) 失败: {exc}") from exc

    rel_outputs: list[str] = []
    for p in result.output_files:
        rp = Path(p).resolve()
        try:
            rel_outputs.append(rp.relative_to(repo.resolve()).as_posix())
        except ValueError:
            rel_outputs.append(str(rp))

    marked_done = False
    if not args.dry_run and result.auto_complete and not args.no_auto_done:
        with repo_lock(repo):
            todo_path = resolve_todo_path(repo, ruleset.settings.todo_file)
            parsed = parse_existing_todo(todo_path)
            st = load_state(repo)
            sync_markdown_checks(st, parsed, diff.head_sha)
            ts = now_iso()
            items = st.setdefault("items", {})
            item = items.get(mid)
            if item is None:
                # 若此前未运行 scan 或该物料未命中规则，生成成功后自动补建已完成条目并入清单
                item = {
                    "id": mid,
                    "name": mat.name,
                    "category": mat.category,
                    "format": mat.format,
                    "owner_hint": mat.owner_hint,
                    "source": "manual",
                    "status": "done",
                    "reasons": list(item_state.get("reasons") or ["由 generate 命令手动生成"]),
                    "matched_files": list(item_state.get("matched_files") or []),
                    "snippets": list(item_state.get("snippets") or []),
                    "evidence_fingerprint": item_state.get("evidence_fingerprint", ""),
                    "done_fingerprint": item_state.get("evidence_fingerprint", ""),
                    "done_at": ts,
                    "done_commit": diff.head_sha,
                    "prev_done_at": "",
                    "prev_done_commit": "",
                    "reopened_reason": "",
                    "artifacts": [],
                    "note": "",
                    "stale_resolved": False,
                    "last_seen_head": diff.head_sha,
                    "updated_at": ts,
                }
                items[mid] = item
                if not st.get("last_scan"):
                    st["last_scan"] = {
                        "branch": diff.branch,
                        "base_ref": diff.base_ref,
                        "base_sha": diff.base_sha,
                        "head_sha": diff.head_sha,
                        "compare_mode": diff.compare_mode,
                        "changed_file_count": len(ctx.changed_files),
                        "truncated": diff.truncated,
                        "truncated_files": diff.truncated_files,
                        "note": diff.note,
                        "scanned_at": ts,
                    }
            else:
                item["status"] = "done"
                item["done_at"] = ts
                item["done_commit"] = diff.head_sha
                item["done_fingerprint"] = item.get("evidence_fingerprint", "")
                item["reopened_reason"] = ""
                item["updated_at"] = ts

            arts = item.setdefault("artifacts", [])
            for ro in rel_outputs:
                if ro not in arts:
                    arts.append(ro)
            save_state(repo, st)
            write_todo_file(repo, st, ruleset, custom_block=parsed.custom_block)
            marked_done = True

    payload = {
        "material_id": mid,
        "out_dir": str(agent_dir(repo)),
        "generator": gen_source,
        "template": tpl.display_path,
        "dry_run": args.dry_run,
        "output_files": rel_outputs,
        "summary": result.summary,
        "extracted_data": result.extracted_data,
        "auto_completed": marked_done,
    }
    lines = [
        f"生成器 `{gen_source}` 执行完成: {result.summary}",
        f"产物目录: {agent_dir(repo)}",
        f"模板: {tpl.display_path}",
    ]
    if rel_outputs:
        lines.append("生成产物: " + "、".join(rel_outputs))
    if marked_done:
        lines.append(f"已自动将 [{mid}] 移入 {format_artifact_path(resolve_todo_path(repo, ruleset.settings.todo_file), repo)} 的「已完成」区")
    return _emit(payload, lines, "核对生成产物内容，或继续处理其他待完成项", args.json, EXIT_OK)


def cmd_rules(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo) if args.repo else None
    if args.init_project:
        if repo is None:
            raise RpError("--init-project 需要指定 --repo <仓库路径>")
        rules_file = repo / PROJECT_RULES_REL
        tpl_dir = repo / PROJECT_TEMPLATES_REL
        gen_dir = repo / PROJECT_GENERATORS_REL
        tpl_dir.mkdir(parents=True, exist_ok=True)
        gen_dir.mkdir(parents=True, exist_ok=True)
        created_rules = False
        if not rules_file.exists():
            atomic_write_text(rules_file, PROJECT_RULES_STARTER)
            created_rules = True
        payload = {
            "repo": str(repo),
            "rules_file": PROJECT_RULES_REL,
            "created_rules": created_rules,
            "templates_dir": PROJECT_TEMPLATES_REL,
            "generators_dir": PROJECT_GENERATORS_REL,
        }
        lines = [
            f"项目扩展目录已就绪 ({repo}):",
            f"  - 规则覆盖: {PROJECT_RULES_REL} ({'新建' if created_rules else '已存在，未覆盖'})",
            f"  - 模板目录: {PROJECT_TEMPLATES_REL}/",
            f"  - 生成器目录: {PROJECT_GENERATORS_REL}/",
        ]
        return _emit(payload, lines, "按需编辑规则或放入模板后运行 rules --validate 验证", args.json, EXIT_OK)

    ruleset = load_ruleset(repo=repo, custom_rules=_custom_rules_path(args))
    mat_rows = []
    for m in ruleset.materials:
        tpl = find_template(repo, m) if repo is not None else None
        gen = probe_generator_file(repo, m) if repo is not None else None
        mat_rows.append(
            {
                "id": m.id,
                "name": m.name,
                "category": m.category,
                "format": m.format,
                "always": m.always,
                "enabled": m.enabled,
                "source": m.source,
                "template": tpl.display_path if tpl else "",
                "generator": gen.name if gen else "",
            }
        )

    payload = {
        "valid": True,
        "loaded_files": [str(p) for p in ruleset.loaded_files],
        "settings": {
            "todo_file": ruleset.settings.todo_file,
            "output_dir": ruleset.settings.output_dir,
            "base_branch": ruleset.settings.base_branch,
        },
        "materials": mat_rows,
        "warnings": ruleset.warnings,
    }
    lines = [
        f"规则校验通过（已加载 {len(ruleset.loaded_files)} 个文件，共 {len(mat_rows)} 项物料）",
    ]
    for p in ruleset.loaded_files:
        lines.append(f"  加载: {p}")
    for w in ruleset.warnings:
        lines.append(f"  警告: {w}")
    if args.list or not args.validate:
        lines.append("物料列表:")
        for row in mat_rows:
            flag = "必选" if row["always"] else "按需"
            status_s = "" if row["enabled"] else " [已禁用]"
            tpl_s = f" | 模板: {row['template']}" if row["template"] else ""
            gen_s = f" | 生成器: {row['generator']}" if row["generator"] else ""
            lines.append(
                f"  - {row['id']} | [{row['category']}] {row['name']} ({row['format']}, {flag}, {row['source']}){status_s}{tpl_s}{gen_s}"
            )
    return _emit(payload, lines, "规则有效，可运行 scan 生成投产清单", args.json, EXIT_OK)


def cmd_hook(args: argparse.Namespace) -> int:
    repo = resolve_repo(args.repo)
    rp_script = Path(__file__).resolve().parents[1] / "rp.py"
    explicit_out = Path(args.output_dir).resolve() if getattr(args, "output_dir", "") else None
    if args.action == "install":
        res = install_hook(repo, rp_script, output_dir=explicit_out)
        lines = [
            f"已安装 post-commit 钩子 ({res['action']}): {res['hook_path']}",
            f"提示: 每次 git commit 后将自动以零 token 确定性脚本刷新投产 TODO 清单（默认位于 docs/agentspace/{SKILL_NAME}/RELEASE_TODO.md）。",
            "若不希望产物进入版本库，可将 docs/agentspace/ 加入 .gitignore 或 .git/info/exclude。",
        ]
        return _emit(res, lines, "完成下次 commit 时自动生效", args.json, EXIT_OK)
    if args.action == "uninstall":
        res = uninstall_hook(repo)
        lines = [f"post-commit 钩子卸载结果 ({res['action']}): {res['hook_path']}"]
        return _emit(res, lines, "钩子已清理", args.json, EXIT_OK)

    res = hook_status(repo)
    lines = [
        f"post-commit 钩子状态: {'已安装' if res['installed'] else '未安装'} ({res['hook_path']})",
        f"包含其他用户脚本: {'是' if res['has_other_content'] else '否'}",
    ]
    return _emit(res, lines, "", args.json, EXIT_OK)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rp.py",
        description=f"{SKILL_NAME} v{VERSION} — 投产准备工作自动复核 CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser, repo_required: bool = False) -> None:
        p.add_argument("--repo", default="." if not repo_required else None, required=repo_required, help="目标 Git 仓库路径")
        p.add_argument(
            "-o", "--output-dir", default="",
            help=f"执行产物目录（默认 <当前工作空间>/docs/agentspace/{SKILL_NAME}）",
        )
        p.add_argument("--rules", default="", help="显式指定附加规则覆盖 TOML 文件路径")
        p.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_scan = sub.add_parser("scan", help=f"分析 diff main/master 并更新 docs/agentspace/{SKILL_NAME}/RELEASE_TODO.md")
    add_common(p_scan)
    p_scan.add_argument("--base", default="", help="显式指定对比基线分支或 commit（默认自动探测 main/master）")
    p_scan.add_argument("--include-uncommitted", action="store_true", help="同时纳入未提交的工作区变更")
    p_scan.add_argument("--quiet-hook", action="store_true", help="供 git post-commit hook 使用：简洁输出且始终 exit 0")

    p_status = sub.add_parser("status", help="查看当前投产清单与台账状态（只读）")
    add_common(p_status)

    p_ev = sub.add_parser("evidence", help="输出指定物料命中的变更文件与 diff 证据")
    p_ev.add_argument("material_id", help="物料 id")
    add_common(p_ev)
    p_ev.add_argument("--base", default="", help="显式指定对比基线")
    p_ev.add_argument("--include-uncommitted", action="store_true", help="纳入未提交工作区变更")

    p_add = sub.add_parser("add-item", help="追加 LLM 语义复核或手工补充的物料项")
    add_common(p_add)
    p_add.add_argument("--id", required=True, help="物料 id")
    p_add.add_argument("--reason", required=True, help="触发原因与证据说明")
    p_add.add_argument("--name", default="", help="自定义物料显示名（规则集外物料必填）")
    p_add.add_argument("--category", default="", help="物料分类")
    p_add.add_argument("--format", default="", help="物料格式（如 xlsx/docx/sql/md）")
    p_add.add_argument("--source", choices=("llm", "manual"), default="llm", help="来源标记")
    p_add.add_argument("--file", action="append", default=[], help="关联变更文件（可重复传入）")

    p_done = sub.add_parser("done", help="标记指定物料为已完成")
    p_done.add_argument("material_id", help="物料 id")
    add_common(p_done)
    p_done.add_argument("--artifact", action="append", default=[], help="关联产出文件路径（可重复）")
    p_done.add_argument("--note", default="", help="完成备注")

    p_undo = sub.add_parser("undo", help="将指定物料移回未完成区")
    p_undo.add_argument("material_id", help="物料 id")
    add_common(p_undo)

    p_gen = sub.add_parser("generate", help="按模板与生成器脚本生成指定物料（需用户明确确认后调用）")
    p_gen.add_argument("material_id", help="物料 id")
    add_common(p_gen)
    p_gen.add_argument("--base", default="", help="显式指定对比基线")
    p_gen.add_argument("--include-uncommitted", action="store_true", help="纳入未提交工作区变更")
    p_gen.add_argument("--out-dir", default="", help="覆盖生成物子目录（相对产物目录，默认 release-artifacts）")
    p_gen.add_argument("--dry-run", action="store_true", help="仅执行数据提取预览，不落盘且不标记完成")
    p_gen.add_argument("--no-auto-done", action="store_true", help="生成产物后不自动标记对应 TODO 完成")

    p_rules = sub.add_parser("rules", help="查看、校验规则集或初始化项目扩展目录")
    p_rules.add_argument("--repo", default="", help="目标仓库路径（可选；省略则只校验内置规则）")
    p_rules.add_argument("-o", "--output-dir", default="", help=f"执行产物目录（默认 <当前工作空间>/docs/agentspace/{SKILL_NAME}）")
    p_rules.add_argument("--rules", default="", help="附加规则覆盖 TOML 文件路径")
    p_rules.add_argument("--list", action="store_true", help="列出合并后的全部物料规则")
    p_rules.add_argument("--validate", action="store_true", help="校验规则集语法、正则与引用")
    p_rules.add_argument("--init-project", action="store_true", help="在目标项目创建 .release-prep/{rules.toml,templates/,generators/}")
    p_rules.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_hook = sub.add_parser("hook", help="管理可选的 git post-commit 自动刷新钩子")
    p_hook.add_argument("action", choices=("install", "uninstall", "status"), help="操作")
    p_hook.add_argument("--repo", default=".", help="目标 Git 仓库路径")
    p_hook.add_argument("-o", "--output-dir", default="", help="安装钩子时透传给 scan 的显式产物目录")
    p_hook.add_argument("--json", action="store_true", help="输出结构化 JSON")

    return parser


def _emit_error(message: str, hint: str, as_json: bool, quiet_hook: bool) -> int:
    if quiet_hook:
        _safe_print(f"[release-prep] 跳过刷新: {message}", stream=sys.stderr)
        LOG.error("quiet-hook error: %s", message)
        return EXIT_OK
    if as_json:
        _safe_print(
            json.dumps(
                {
                    "error": message,
                    "hint": hint,
                    "exit_code": EXIT_ERR,
                    "next_step": hint,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _safe_print(f"错误: {message}", stream=sys.stderr)
        _safe_print(f"next_step: {hint}")
    return EXIT_ERR


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    quiet_hook = bool(getattr(args, "quiet_hook", False))
    prev_out_dir = common_mod._ACTIVE_OUT_DIR
    common_mod._ACTIVE_OUT_DIR = resolve_output_dir(getattr(args, "output_dir", "") or None)
    try:
        cmd = args.command
        if cmd == "scan":
            return cmd_scan(args)
        if cmd == "status":
            return cmd_status(args)
        if cmd == "evidence":
            return cmd_evidence(args)
        if cmd == "add-item":
            return cmd_add_item(args)
        if cmd == "done":
            return cmd_done_or_undo(args, mark_done=True)
        if cmd == "undo":
            return cmd_done_or_undo(args, mark_done=False)
        if cmd == "generate":
            return cmd_generate(args)
        if cmd == "rules":
            return cmd_rules(args)
        if cmd == "hook":
            return cmd_hook(args)
        raise RpError(f"未知子命令: {cmd}")
    except RpError as exc:
        return _emit_error(exc.message, exc.hint, as_json, quiet_hook)
    except KeyboardInterrupt:
        _safe_print("已中断。", stream=sys.stderr)
        return EXIT_ERR
    except Exception as exc:
        LOG.exception("未捕获异常")
        return _emit_error(
            f"运行异常 ({type(exc).__name__}): {exc}",
            f"请检查 docs/agentspace/{SKILL_NAME}/rp.log 日志或修正环境后重试",
            as_json,
            quiet_hook,
        )
    finally:
        common_mod._ACTIVE_OUT_DIR = prev_out_dir
