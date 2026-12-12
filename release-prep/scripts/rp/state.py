"""台账持久化、根目录 RELEASE_TODO.md 围栏感知解析、状态合并与分区渲染。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import (
    RpError,
    atomic_write_json,
    atomic_write_text,
    now_iso,
    parse_fences,
    safe_path_under,
    sanitize_inline_text,
    state_path,
)
from .generators.generic_office import OFFICE_GENERATORS
from .gitdiff import DiffResult
from .rules import MatchResult, Ruleset, fingerprint_paths
from .templates import GeneratorHint, TemplateMatch, find_template, probe_generator_file

STATE_VERSION = 1

TASK_LINE_RE = re.compile(
    r"^\s*-\s+\[([ xX])\]\s+.*?<!--\s*rp:id=([a-z0-9][a-z0-9_-]{0,63})\s*-->\s*$"
)
USER_NOTE_RE = re.compile(r"^\s+-\s+备注\s*[:：]\s*(.+?)\s*$")
CUSTOM_SECTION_HEADER = "## 自定义补充项"
CUSTOM_SECTION_DEFAULT_BODY = "<!-- 在此下方手写规则外待办，重跑脚本会原样保留 -->"
MAX_DISPLAY_FILES = 8


@dataclass
class ParsedTodo:
    checked: dict[str, bool] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    custom_block: str = CUSTOM_SECTION_DEFAULT_BODY


def parse_existing_todo(todo_path: Path) -> ParsedTodo:
    """解析既有 RELEASE_TODO.md，提取手工勾选状态、用户备注与自定义补充区。"""
    if not todo_path.is_file():
        return ParsedTodo()

    try:
        text = todo_path.read_text(encoding="utf-8")
    except OSError:
        return ParsedTodo()

    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    fences = parse_fences(lines)

    parsed = ParsedTodo()
    current_id: str | None = None
    in_custom = False
    custom_lines: list[str] = []

    for line, in_fence in zip(lines, fences):
        if in_custom:
            custom_lines.append(line)
            continue

        if not in_fence and line.startswith("## "):
            if line.strip().startswith(CUSTOM_SECTION_HEADER):
                in_custom = True
                current_id = None
                continue
            current_id = None
            continue

        if not in_fence:
            m_task = TASK_LINE_RE.match(line)
            if m_task:
                box = m_task.group(1)
                mid = m_task.group(2)
                parsed.checked[mid] = box.lower() == "x"
                current_id = mid
                continue

            if current_id is not None:
                m_note = USER_NOTE_RE.match(line)
                if m_note:
                    parsed.notes[current_id] = sanitize_inline_text(m_note.group(1))

    if in_custom:
        body = "\n".join(custom_lines).strip("\n")
        parsed.custom_block = body if body.strip() else CUSTOM_SECTION_DEFAULT_BODY

    return parsed


def load_state(repo: Path) -> dict[str, Any]:
    path = state_path(repo)
    if not path.is_file():
        return {
            "version": STATE_VERSION,
            "last_scan": {},
            "items": {},
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RpError(
            f"台账文件损坏或无法读取 ({path}): {exc}",
            "请检查或备份删除 .agent/release-prep/state.json 后重新执行 scan",
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise RpError(f"台账结构异常: {path}")
    return data


def save_state(repo: Path, state: dict[str, Any]) -> None:
    atomic_write_json(state_path(repo), state)


def sync_markdown_checks(state: dict[str, Any], parsed: ParsedTodo, current_head: str) -> None:
    """将用户在 RELEASE_TODO.md 里直接勾选/取消勾选的结果同步进台账。"""
    items: dict[str, dict[str, Any]] = state.setdefault("items", {})
    ts = now_iso()

    for mid, checked in parsed.checked.items():
        item = items.get(mid)
        if item is None:
            continue
        item["note"] = sanitize_inline_text(parsed.notes.get(mid, ""))

        old_status = item.get("status", "pending")
        if checked and old_status != "done":
            item["status"] = "done"
            item["done_at"] = ts
            item["done_commit"] = item.get("last_seen_head") or current_head
            item["done_fingerprint"] = item.get("evidence_fingerprint", "")
            item["reopened_reason"] = ""
        elif not checked and old_status == "done":
            item["status"] = "pending"
            item["done_at"] = ""
            item["done_commit"] = ""
            item["done_fingerprint"] = ""


def _preserve_stale_done(old: dict[str, Any], head_sha: str, ts: str) -> None:
    """保留曾完成过（含 needs_review）的条目历史，标为已无变更而不静默删除。"""
    if old.get("status") == "needs_review":
        old["status"] = "done"
        if old.get("prev_done_at"):
            old["done_at"] = old["prev_done_at"]
        if old.get("prev_done_commit"):
            old["done_commit"] = old["prev_done_commit"]
        old["reopened_reason"] = ""
    old["stale_resolved"] = True
    old["last_seen_head"] = head_sha
    old["updated_at"] = ts


def _refresh_manual_item_drift(old: dict[str, Any], mid: str, diff: DiffResult, ts: str) -> None:
    """为 LLM/手工补充项重新计算关联文件指纹，代码变动后触发 needs_review。"""
    files = old.get("matched_files") or []
    old["last_seen_head"] = diff.head_sha
    old["updated_at"] = ts
    if not files:
        return
    new_fp = fingerprint_paths(diff.repo, mid, files, diff=diff)
    if not new_fp:
        return
    done_fp = old.get("done_fingerprint", "")
    if old.get("status") == "done" and done_fp and done_fp != new_fp:
        old["status"] = "needs_review"
        old["prev_done_at"] = old.get("done_at", "")
        old["prev_done_commit"] = old.get("done_commit", "")
        old["reopened_reason"] = (
            f"上次完成于 {old.get('done_commit', '')[:7] or '未知提交'}，后续提交再次变更了关联文件"
        )
    old["evidence_fingerprint"] = new_fp


def merge_scan_into_state(
    state: dict[str, Any],
    ruleset: Ruleset,
    diff: DiffResult,
    matches: dict[str, MatchResult],
    parsed: ParsedTodo,
    effective_file_count: int | None = None,
) -> dict[str, Any]:
    """将最新规则匹配结果与既有台账 + MD 勾选确定性合并。"""
    sync_markdown_checks(state, parsed, diff.head_sha)
    items: dict[str, dict[str, Any]] = state.setdefault("items", {})
    mat_by_id = ruleset.by_id()
    ts = now_iso()

    # 1) 更新本轮命中的物料
    for mat in ruleset.materials:
        mid = mat.id
        match = matches.get(mid)
        old = items.get(mid)

        if match is not None:
            if old is None:
                items[mid] = {
                    "id": mid,
                    "name": mat.name,
                    "category": mat.category,
                    "format": mat.format,
                    "owner_hint": mat.owner_hint,
                    "source": "rule",
                    "status": "pending",
                    "reasons": list(match.reasons),
                    "matched_files": list(match.matched_files),
                    "snippets": [
                        {
                            "path": s.path,
                            "line": s.line,
                            "sign": s.sign,
                            "text": s.text,
                            "pattern": s.pattern,
                        }
                        for s in match.snippets
                    ],
                    "evidence_fingerprint": match.evidence_fingerprint,
                    "done_fingerprint": "",
                    "done_at": "",
                    "done_commit": "",
                    "prev_done_at": "",
                    "prev_done_commit": "",
                    "reopened_reason": "",
                    "artifacts": [],
                    "note": sanitize_inline_text(parsed.notes.get(mid, "")),
                    "stale_resolved": False,
                    "last_seen_head": diff.head_sha,
                    "updated_at": ts,
                }
            else:
                old["name"] = mat.name
                old["category"] = mat.category
                old["format"] = mat.format
                old["owner_hint"] = mat.owner_hint
                old["reasons"] = list(match.reasons)
                old["matched_files"] = list(match.matched_files)
                old["snippets"] = [
                    {
                        "path": s.path,
                        "line": s.line,
                        "sign": s.sign,
                        "text": s.text,
                        "pattern": s.pattern,
                    }
                    for s in match.snippets
                ]
                old["stale_resolved"] = False
                old["last_seen_head"] = diff.head_sha
                old["updated_at"] = ts
                if mid in parsed.checked:
                    old["note"] = sanitize_inline_text(parsed.notes.get(mid, ""))

                old_status = old.get("status", "pending")
                done_fp = old.get("done_fingerprint", "")
                if old_status == "done" and done_fp and done_fp != match.evidence_fingerprint:
                    old["status"] = "needs_review"
                    old["prev_done_at"] = old.get("done_at", "")
                    old["prev_done_commit"] = old.get("done_commit", "")
                    old["reopened_reason"] = (
                        f"上次完成于 {old.get('done_commit', '')[:7] or '未知提交'}，后续提交再次变更了关联代码"
                    )
                old["evidence_fingerprint"] = match.evidence_fingerprint
        elif old is not None:
            src = old.get("source", "rule")
            if src in ("llm", "manual"):
                _refresh_manual_item_drift(old, mid, diff, ts)
            elif old.get("status") in ("done", "needs_review"):
                _preserve_stale_done(old, diff.head_sha, ts)
            else:
                del items[mid]

    # 2) 处理不在当前 ruleset 中的历史条目（例如自定义临时项或曾移除的规则）
    for mid in list(items.keys()):
        if mid in mat_by_id:
            continue
        old = items[mid]
        if old.get("source") in ("llm", "manual"):
            _refresh_manual_item_drift(old, mid, diff, ts)
            continue
        if old.get("status") in ("done", "needs_review"):
            _preserve_stale_done(old, diff.head_sha, ts)
            continue
        del items[mid]

    state["last_scan"] = {
        "branch": diff.branch,
        "base_ref": diff.base_ref,
        "base_sha": diff.base_sha,
        "head_sha": diff.head_sha,
        "compare_mode": diff.compare_mode,
        "changed_file_count": effective_file_count if effective_file_count is not None else len(diff.files),
        "truncated": diff.truncated,
        "truncated_files": diff.truncated_files,
        "note": diff.note,
        "scanned_at": ts,
    }
    return state


def render_todo_markdown(
    repo: Path,
    state: dict[str, Any],
    ruleset: Ruleset,
    custom_block: str = CUSTOM_SECTION_DEFAULT_BODY,
) -> tuple[str, list[dict[str, Any]]]:
    """确定性渲染根目录 RELEASE_TODO.md，并返回未完成项的可用模板列表。"""
    items: dict[str, dict[str, Any]] = state.get("items", {})
    last_scan: dict[str, Any] = state.get("last_scan", {})
    mat_by_id = ruleset.by_id()
    order_index = {m.id: idx for idx, m in enumerate(ruleset.materials)}

    pending_items: list[dict[str, Any]] = []
    done_items: list[dict[str, Any]] = []
    for item in items.values():
        if item.get("status") == "done":
            done_items.append(item)
        else:
            pending_items.append(item)

    pending_items.sort(
        key=lambda it: (
            0 if it.get("status") == "needs_review" else 1,
            order_index.get(it["id"], 9999),
            it["id"],
        )
    )
    done_items.sort(key=lambda it: (order_index.get(it["id"], 9999), it["id"]))

    total = len(pending_items) + len(done_items)
    review_cnt = sum(1 for it in pending_items if it.get("status") == "needs_review")
    progress_extra = f"，其中 {review_cnt} 项需复核" if review_cnt else ""

    branch = sanitize_inline_text(str(last_scan.get("branch", "unknown")))
    base_ref = sanitize_inline_text(str(last_scan.get("base_ref", "unknown")))
    base_sha = (last_scan.get("base_sha") or "")[:7]
    head_sha = (last_scan.get("head_sha") or "")[:7]
    scanned_at = last_scan.get("scanned_at") or now_iso()

    lines: list[str] = [
        "# 投产准备 TODO 清单",
        "",
        f"> 分支: `{branch}` | 基线: `{base_ref}` (`{base_sha}`) | HEAD: `{head_sha}` | 更新时间: `{scanned_at}`",
        f"> 进度: 已完成 {len(done_items)} / {total}（未完成 {len(pending_items)}{progress_extra}）| 勾选 `[x]` 即标记完成，重跑脚本自动保留状态",
    ]
    if last_scan.get("note"):
        lines.append(f"> 说明: {sanitize_inline_text(str(last_scan['note']))}")
    if last_scan.get("truncated"):
        t_files = last_scan.get("truncated_files") or []
        detail = f"（涉及 {len(t_files)} 个文件）" if t_files else ""
        lines.append(
            f"> 警告: diff 内容超过行级扫描上限已截断{detail}，部分靠后代码的正则规则可能未覆盖，请结合变更清单人工复核"
        )
    lines.append("")

    template_available: list[dict[str, Any]] = []

    lines.append("## 待完成（未完成）")
    lines.append("")
    if not pending_items:
        lines.append("_当前无待完成投产准备项。_")
        lines.append("")
    else:
        for item in pending_items:
            mid = item["id"]
            mat = mat_by_id.get(mid)
            tpl: TemplateMatch | None = find_template(repo, mat) if mat is not None else None
            gen: GeneratorHint | None = probe_generator_file(repo, mat) if mat is not None else None

            badge = " `[代码已变更，需复核]`" if item.get("status") == "needs_review" else ""
            src_tag = " `[语义补充]`" if item.get("source") == "llm" else (
                " `[手工补充]`" if item.get("source") == "manual" else ""
            )
            cat = sanitize_inline_text(str(item.get("category", "其他")))
            name = sanitize_inline_text(str(item["name"]))
            fmt = sanitize_inline_text(str(item.get("format", "md")))
            lines.append(f"- [ ] **[{cat}] {name}**（`{fmt}`）{badge}{src_tag} <!-- rp:id={mid} -->")

            if item.get("reopened_reason"):
                lines.append(f"  - 复核提醒: {sanitize_inline_text(str(item['reopened_reason']))}")
            reasons = [sanitize_inline_text(str(r)) for r in (item.get("reasons") or []) if str(r).strip()]
            if reasons:
                lines.append(f"  - 触发原因: {'；'.join(reasons)}")
            files = item.get("matched_files") or []
            if files:
                shown = "、".join(f"`{sanitize_inline_text(str(p))}`" for p in files[:MAX_DISPLAY_FILES])
                suffix = f" 等共 {len(files)} 个文件" if len(files) > MAX_DISPLAY_FILES else ""
                lines.append(f"  - 涉及文件: {shown}{suffix}")
            if tpl is not None:
                is_office = tpl.path.suffix.lower() in OFFICE_GENERATORS
                if gen is not None:
                    gen_desc = f"专用生成器 `{gen.name}`（{gen.source}）已就绪"
                    gen_name = gen.name
                    gen_src = gen.source
                elif is_office:
                    gen_desc = "内置 Office 模板填充 `generic_office` 可用"
                    gen_name = "generic_office"
                    gen_src = "builtin"
                elif tpl.is_text:
                    gen_desc = "内置文本模板填充 `generic_text` 可用"
                    gen_name = "generic_text"
                    gen_src = "builtin"
                else:
                    gen_desc = "尚无专用生成器，可按证据辅助填写或扩展生成器脚本"
                    gen_name = ""
                    gen_src = ""
                lines.append(f"  - 可用模板: `{tpl.display_path}`（{gen_desc}）")
                template_available.append(
                    {
                        "id": mid,
                        "name": name,
                        "format": fmt,
                        "template_path": tpl.display_path,
                        "template_source": tpl.source,
                        "is_text_template": tpl.is_text,
                        "generator_name": gen_name,
                        "generator_source": gen_src,
                    }
                )
            note = sanitize_inline_text(str(item.get("note") or ""))
            if note:
                lines.append(f"  - 备注: {note}")
        lines.append("")

    lines.append("## 已完成")
    lines.append("")
    if not done_items:
        lines.append("_暂无已完成项。_")
        lines.append("")
    else:
        for item in done_items:
            mid = item["id"]
            cat = sanitize_inline_text(str(item.get("category", "其他")))
            name = sanitize_inline_text(str(item["name"]))
            fmt = sanitize_inline_text(str(item.get("format", "md")))
            stale_tag = " `[当前 diff 已无对应变更]`" if item.get("stale_resolved") else ""
            lines.append(f"- [x] **[{cat}] {name}**（`{fmt}`）{stale_tag} <!-- rp:id={mid} -->")

            done_parts: list[str] = []
            if item.get("done_at"):
                done_parts.append(f"完成时间: {sanitize_inline_text(str(item['done_at']))}")
            if item.get("done_commit"):
                done_parts.append(f"commit `{str(item['done_commit'])[:7]}`")
            artifacts = [sanitize_inline_text(str(a)) for a in (item.get("artifacts") or []) if str(a).strip()]
            if artifacts:
                done_parts.append("产物: " + "、".join(f"`{a}`" for a in artifacts))
            if done_parts:
                lines.append(f"  - {' | '.join(done_parts)}")
            reasons = [sanitize_inline_text(str(r)) for r in (item.get("reasons") or []) if str(r).strip()]
            if reasons:
                lines.append(f"  - 触发原因: {'；'.join(reasons)}")
            note = sanitize_inline_text(str(item.get("note") or ""))
            if note:
                lines.append(f"  - 备注: {note}")
        lines.append("")

    lines.append(f"{CUSTOM_SECTION_HEADER}（脚本重跑时原样保留）")
    lines.append("")
    lines.append(custom_block.strip("\n") or CUSTOM_SECTION_DEFAULT_BODY)
    lines.append("")

    return "\n".join(lines), template_available


def write_todo_file(
    repo: Path,
    state: dict[str, Any],
    ruleset: Ruleset,
    custom_block: str | None = None,
) -> tuple[Path, list[dict[str, Any]]]:
    todo_path = safe_path_under(repo, ruleset.settings.todo_file, "settings.todo_file", forbid_root=True)
    if custom_block is None:
        custom_block = parse_existing_todo(todo_path).custom_block
    md, tpl_available = render_todo_markdown(repo, state, ruleset, custom_block=custom_block)
    atomic_write_text(todo_path, md)
    return todo_path, tpl_available
