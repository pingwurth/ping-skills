"""双轮独立正交复核引擎（Round 1 详设一致性 / Round 2 需规全覆盖 / Delta 精修后增量复核）。

核心防漂移设计：
- 自动按章节/模块切批（每批 ≤ 12 条义务项），避免长上下文后半段衰减
- 每次落盘独立 prompt 文件（<work>/prompts/<slug>/review-<round>-<batch>.md），交由新鲜上下文子代理 `impl-reviewer` 执行
- 4 重提交验真：ID 全量闭环 + 磁盘真实源码 quote 验真 + PROBE_MISS 强拦截 + DOC_CONFLICT 仲裁锁
- 指纹联动：Round 2 改码自动标脏关联的 Round 1 条目；规范精修改码自动触发 Delta 复核
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import (
    ImError,
    atomic_write_text,
    now_iso,
    prompts_dir,
    read_raw,
    rel_inside,
    resolve_output_dir,
)
from .ledger import all_target_file_entries, all_target_paths, compute_files_snapshot
from .obligations import find_obligation
from .probe import run_probe, verify_evidence_list

REVIEW_BATCH_SIZE = 12
VALID_VERDICTS = ("MATCH", "MISMATCH", "MISSING", "DOC_CONFLICT")


def _active_items_for_round(ledger: dict[str, Any], round_name: str) -> list[dict[str, Any]]:
    ob = ledger.get("obligations") or {}
    if round_name == "1":
        items = (ob.get("design") or {}).get("items", [])
        return [it for it in items if it.get("kind") != "NON_CODE"]
    if round_name == "2":
        items = (ob.get("spec") or {}).get("items", [])
        return [it for it in items if it.get("kind") != "NON_CODE"]
    if round_name == "delta":
        # 并集取 ledger['delta_dirty_ids'] 与 reviews['delta']['dirty_ids']，防止二次仲裁改判 code 被清空
        delta_rev_dirty = ((ledger.get("reviews") or {}).get("delta") or {}).get("dirty_ids") or []
        dirty_ids = set(ledger.get("delta_dirty_ids") or []) | set(delta_rev_dirty)
        out = []
        for bucket in ("design", "spec"):
            for it in (ob.get(bucket) or {}).get("items", []):
                if it["id"] in dirty_ids and it.get("kind") != "NON_CODE":
                    out.append(it)
        return out
    raise ImError(f"不支持的复核轮次：{round_name}（可选 1 / 2 / delta）")


def _resolved_doc_waived_ids(ledger: dict[str, Any]) -> set[str]:
    """已被用户仲裁为 doc/waive 的条款，不再阻塞复核通过。"""
    return {
        c["item_id"]
        for c in (ledger.get("conflicts") or [])
        if c.get("status") == "已仲裁" and c.get("decision") in ("doc", "waive")
    }


def pending_items_for_round(ledger: dict[str, Any], round_name: str) -> list[dict[str, Any]]:
    """返回本轮尚未通过（未审、脏标、MISMATCH/MISSING、或未完成代码修复）的义务项。"""
    all_items = _active_items_for_round(ledger, round_name)
    rev_store = (ledger.get("reviews") or {}).get(round_name) or {}
    verdicts = rev_store.get("verdicts") or {}
    dirty = set(rev_store.get("dirty_ids") or [])
    waived = _resolved_doc_waived_ids(ledger)

    pending: list[dict[str, Any]] = []
    for it in all_items:
        iid = it["id"]
        if iid in waived:
            continue
        rec = verdicts.get(iid)
        if iid in dirty or rec is None or rec.get("verdict") in ("MISMATCH", "MISSING"):
            pending.append(it)
    return pending


def next_review_batch(ledger: dict[str, Any], round_name: str) -> list[dict[str, Any]]:
    """取出下一批待审义务项（按章节顺序聚拢，最多 REVIEW_BATCH_SIZE 条）。"""
    pending = pending_items_for_round(ledger, round_name)
    if not pending:
        return []
    return pending[:REVIEW_BATCH_SIZE]


def _render_numbered_source(repo: Path, rel: str, max_lines: int = 350) -> str:
    fp = repo / rel
    if not fp.is_file():
        return f"（文件不存在：`{rel}`）"
    lines = read_raw(fp).split("\n")
    shown = lines[:max_lines]
    body = "\n".join(f"{i:>4}\t{ln}" for i, ln in enumerate(shown, 1))
    if len(lines) > max_lines:
        body += f"\n... （文件共 {len(lines)} 行，此处截断，审查员须用 Read 工具读剩余行）"
    return body


def emit_review_prompt(
    repo: Path,
    ledger: dict[str, Any],
    round_name: str,
    out_dir: Path | None = None,
) -> tuple[Path, list[dict[str, Any]], dict[str, Any]]:
    """生成本批独立审查 prompt 文件并返回 (prompt_path, batch_items, probe_data)。"""
    batch = next_review_batch(ledger, round_name)
    if not batch:
        raise ImError(f"Round {round_name} 已无待审义务项")

    entries = all_target_file_entries(ledger)
    probe = run_probe(repo, entries, ledger.get("obligations") or {}, base_ref=ledger.get("baseline_head"))
    ledger["last_probe"] = probe

    role_banner = {
        "1": "第一轮独立复核（代码实现 vs 详细设计文档一致性审查）",
        "2": "第二轮独立复核（代码实现 vs 需规文档全覆盖审查 — 独立于详设倒查）",
        "delta": "规范精修后增量复核（确认重构未改丢或改坏受影响的业务逻辑）",
    }[round_name]

    # 按需挑选要注入的目标代码文件（控制 prompt 体积同时给出完整上下文）
    target_paths = all_target_paths(ledger)
    plan_batches = (ledger.get("plan") or {}).get("batches") or []
    batch_ids = {it["id"] for it in batch}
    mapped_files: list[str] = []
    for pb in plan_batches:
        if (set(pb.get("design_ids") or []) & batch_ids) or (set(pb.get("req_ids") or []) & batch_ids):
            for f in pb.get("files") or []:
                if f not in mapped_files:
                    mapped_files.append(f)
    code_files = mapped_files or target_paths

    # 拼装 prompt（严禁弱化词，直接施压要求逐条举证抓出遗漏与不一致）
    lines = [
        f"# {role_banner}",
        "",
        "## 审查纪律（严格执行）",
        "",
        "当前实现代码中必然存在与文档不一致、漏分支、边界未落全、硬字面量偏差或越界改动。你的职责是逐条核查以下义务清单，把每一处不一致和遗漏都用真实源码行号与代码片段抓出来。",
        "",
        "- **只读审查，严禁修改任何代码或文档**。",
        "- **逐条裁决，一条都不能漏**：下面列出的每一个 `item_id` 必须在输出 JSON 的 `items` 数组中恰好出现一次。",
        "- **真凭实据**：任何判定 `MATCH` 的条目必须给出至少 1 条 `evidence`，其中的 `quote` 必须是目标文件 `[line_start, line_end]` 内的**逐字真实源码片段**（脚本会亲自读盘验真，凭记忆编造会被整批退回）。",
        "- **硬探针红灯优先核查**：标有 `[PROBE_MISS]` 或 `[AVOID_HIT]` 的项是脚本在源码里确定性扫出的异常；如实判 `MISMATCH`/`MISSING`，只有确属等价写法时才可判 `MATCH` 并必填 `probe_override_reason`。",
        "- **四类裁决口径**：",
        "  - `MATCH`：代码完整且准确落地该条款（含 `OUT`/`DEFERRED` 确认未越界实现，`AVOID` 确认未出现禁用别名）。",
        "  - `MISMATCH`：代码已写但与文档不一致（如错误码、路由、状态迁移条件、缓存键、TTL、边界处理不符）。",
        "  - `MISSING`：代码漏掉了该条款或漏掉了其中的关键分支。",
        "  - `DOC_CONFLICT`：文档自身前后矛盾、与目标库既有现实冲突或口径明显过时，需要人工仲裁（不要擅自替人选边）。",
        "",
        f"## 本批待审义务清单（共 {len(batch)} 条）",
        "",
    ]

    misses_map = probe.get("probe_misses") or {}
    hits_map = probe.get("probe_hits") or {}
    avoid_map = probe.get("avoid_hits") or {}

    for it in batch:
        iid = it["id"]
        flags = []
        if iid in misses_map:
            miss_s = ", ".join(f"{t['kind']}:{t['value']}" for t in misses_map[iid])
            flags.append(f"**[PROBE_MISS: {miss_s}]**")
        if iid in avoid_map:
            av_s = ", ".join(f"{h['alias']}@{h['file']}:L{h['line']}" for h in avoid_map[iid])
            flags.append(f"**[AVOID_HIT: {av_s}]**")
        if iid in hits_map:
            hit_s = ", ".join(f"{h['value']}@{h['file']}:L{h['line']}" for h in hits_map[iid][:4])
            flags.append(f"[probe_hit: {hit_s}]")
        flag_line = " " + " ".join(flags) if flags else ""
        lines.append(f"- **`{iid}`** [{it['kind']} | {it['section']} | `{it['doc_path']}:L{it['line_start']}-L{it['line_end']}`]{flag_line}")
        lines.append(f"  - 原文条款：{it['text']}")

    lines += [
        "",
        "## 目标实现代码清单（如本批涉及其他目标文件请用 Read 工具直接打开核查）",
        "",
        "全部目标文件：" + ", ".join(f"`{p}`" for p in target_paths),
        "",
    ]
    for rel in code_files[:10]:
        lines.append(f"### `{rel}`")
        lines.append("")
        lines.append("```")
        lines.append(_render_numbered_source(repo, rel))
        lines.append("```")
        lines.append("")

    # 输出 JSON 格式说明（优先使用调用方当前 -o out_dir，防迁移后路径分裂）
    eff_out_dir = out_dir.resolve() if out_dir is not None else (
        Path(ledger["out_dir"]).resolve() if ledger.get("out_dir") else resolve_output_dir()
    )
    out_file = prompts_dir(eff_out_dir, ledger["feature"]) / f"review-r{round_name}-result.json"
    lines += [
        "## 输出格式（严格写为一个 JSON 文件，提交给 `im.py review-submit`）",
        "",
        f"将结果写入 `{out_file}`：",
        "",
        "```json",
        json.dumps({
            "round": round_name,
            "items": [
                {
                    "item_id": batch[0]["id"],
                    "verdict": "MATCH",
                    "evidence": [{"file": code_files[0] if code_files else "src/...", "line_start": 1, "line_end": 5, "quote": "真实源码逐字片段"}],
                    "probe_override_reason": "",
                    "detail": "简述核对依据或差异点",
                    "fix_hint": "若是 MISMATCH/MISSING 给具体修改指引，否则留空",
                }
            ],
        }, ensure_ascii=False, indent=2),
        "```",
        "",
    ]

    pdir = prompts_dir(eff_out_dir, ledger["feature"])
    pdir.mkdir(parents=True, exist_ok=True)
    batch_tag = f"{batch[0]['id']}-{batch[-1]['id']}"
    prompt_path = pdir / f"review-r{round_name}-{batch_tag}.md"
    atomic_write_text(prompt_path, "\n".join(lines))

    # 记录当前下发批次期望的 item_id 集合，提交时强校验闭环
    rev_store = ledger.setdefault("reviews", {}).setdefault(round_name, {"verdicts": {}, "dirty_ids": [], "snapshot": {}})
    rev_store["active_batch_ids"] = [it["id"] for it in batch]
    rev_store["last_prompt"] = str(prompt_path)
    return prompt_path, batch, probe


_ROUND_REQUIRED_PHASE = {"1": "review-1", "2": "review-2", "delta": "delta-review"}


def submit_review_batch(
    repo: Path,
    ledger: dict[str, Any],
    round_name: str,
    raw_sub: Any,
) -> dict[str, Any]:
    """执行阶段/批次闭环校验 + 4 重盘面验真并入账复核结果；任何校验失败整批退回（不落账）。"""
    if round_name not in _ROUND_REQUIRED_PHASE:
        raise ImError(f"不支持的复核轮次：{round_name}（可选 1 / 2 / delta）")
    want_phase = _ROUND_REQUIRED_PHASE[round_name]
    if ledger.get("phase") != want_phase:
        raise ImError(
            f"阶段门禁拦截：Round {round_name} 仅允许在 `{want_phase}` 阶段提交（当前阶段：`{ledger.get('phase')}`），禁止跳过前置步骤",
            "按 `im.py status` 的 next_step 顺序推进",
        )
    if not isinstance(raw_sub, dict):
        raise ImError("复核提交文件必须是 JSON 对象")
    raw_items = raw_sub.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ImError("复核提交必须包含非空数组 `items`")

    rev_store = ledger.setdefault("reviews", {}).setdefault(round_name, {"verdicts": {}, "dirty_ids": [], "snapshot": {}})
    expected_ids = rev_store.get("active_batch_ids") or []
    if not expected_ids:
        raise ImError(
            f"Round {round_name} 尚未通过 `im.py review-next --round {round_name}` 下发待审批次，禁止直接提交",
            f"先执行 `im.py review-next --round {round_name}` 生成独立审查 prompt 后再提交",
        )

    # 实时重跑探针（防止提交前代码已被改动而沿用旧探针）
    probe = run_probe(repo, all_target_file_entries(ledger), ledger.get("obligations") or {}, base_ref=ledger.get("baseline_head"))
    ledger["last_probe"] = probe
    misses_map = probe.get("probe_misses") or {}
    avoid_map = probe.get("avoid_hits") or {}
    allowed_files = set(all_target_paths(ledger))

    errors: list[str] = []
    seen_ids: set[str] = set()
    parsed: list[dict[str, Any]] = []

    for idx, entry in enumerate(raw_items, 1):
        if not isinstance(entry, dict):
            errors.append(f"items[{idx}] 必须是对象")
            continue
        iid = str(entry.get("item_id") or "").strip()
        verdict = str(entry.get("verdict") or "").strip().upper()
        detail = str(entry.get("detail") or "").strip()
        fix_hint = str(entry.get("fix_hint") or "").strip()
        override_reason = str(entry.get("probe_override_reason") or "").strip()
        evidence = entry.get("evidence") or []

        if not iid:
            errors.append(f"items[{idx}] 缺少 item_id")
            continue
        if iid in seen_ids:
            errors.append(f"item_id 重复提交：{iid}")
            continue
        seen_ids.add(iid)
        if iid not in expected_ids:
            errors.append(f"item_id `{iid}` 不在当前下发批次（{', '.join(expected_ids)}）中")
            continue
        if verdict not in VALID_VERDICTS:
            errors.append(f"{iid}: verdict `{verdict}` 非法（允许 {', '.join(VALID_VERDICTS)}）")
            continue
        if not detail:
            errors.append(f"{iid}: 必须填写 `detail` 说明核对依据或差异")
        if verdict in ("MISMATCH", "MISSING") and not fix_hint:
            errors.append(f"{iid}: 判定 {verdict} 必须填写 `fix_hint` 修复指引")

        ev_errs = verify_evidence_list(
            repo,
            iid,
            verdict,
            evidence,
            misses_map.get(iid) or [],
            override_reason,
            allowed_files=allowed_files,
            avoid_hits_for_item=avoid_map.get(iid) or [],
        )
        errors.extend(ev_errs)

        parsed.append({
            "item_id": iid,
            "verdict": verdict,
            "evidence": evidence,
            "probe_override_reason": override_reason,
            "detail": detail,
            "fix_hint": fix_hint,
            "reviewed_at": now_iso(),
        })

    missing_ids = [i for i in expected_ids if i not in seen_ids]
    if missing_ids:
        errors.append(f"漏提交当前批次以下义务项：{', '.join(missing_ids)}")

    if errors:
        raise ImError(
            "复核提交验真失败（整批未落账）：\n  - " + "\n  - ".join(errors),
            "逐条补齐真实源码证据与遗漏项后重新执行 `im.py review-submit`",
        )

    # 全部验真通过 → 规范化 evidence 路径、记录盘面文件哈希（含同批 plan 依赖文件）并原子入账
    cur_snap = compute_files_snapshot(repo, all_target_paths(ledger))
    plan_batches = (ledger.get("plan") or {}).get("batches") or []
    verdicts = rev_store.setdefault("verdicts", {})
    dirty = set(rev_store.get("dirty_ids") or [])
    conflicts = ledger.setdefault("conflicts", [])
    conflict_by_id = {c["item_id"]: c for c in conflicts}

    counts = {v: 0 for v in VALID_VERDICTS}
    for rec in parsed:
        iid = rec["item_id"]
        norm_ev_files: set[str] = set()
        for ev in (rec.get("evidence") or []):
            if isinstance(ev, dict) and ev.get("file"):
                norm_rel = rel_inside(repo, str(ev["file"]), f"{iid} evidence.file")
                ev["file"] = norm_rel
                norm_ev_files.add(norm_rel)
        if rec["verdict"] == "MATCH":
            # 既绑定 evidence 文件，也绑定 plan 批次中与该条款同批的同伴文件（如 Helper.java），防同轮次跨文件改坏未标脏
            tracked_files = set(norm_ev_files)
            for pb in plan_batches:
                if iid in (pb.get("design_ids") or []) or iid in (pb.get("req_ids") or []):
                    tracked_files.update(pb.get("files") or [])
            rec["verified_files"] = {f: cur_snap[f] for f in sorted(tracked_files) if f in cur_snap}
        verdicts[iid] = rec
        counts[rec["verdict"]] += 1
        dirty.discard(iid)
        if rec["verdict"] == "DOC_CONFLICT":
            ob_item = find_obligation(ledger, iid) or {}
            conflict_by_id[iid] = {
                "item_id": iid,
                "round": round_name,
                "doc_path": ob_item.get("doc_path", ""),
                "section": ob_item.get("section", ""),
                "text": ob_item.get("text", ""),
                "detail": rec["detail"],
                "status": "待仲裁",
                "decision": None,
                "because": None,
                "updated_at": now_iso(),
            }
        elif iid in conflict_by_id and conflict_by_id[iid].get("status") == "待仲裁":
            conflict_by_id[iid]["status"] = "已解决"
            conflict_by_id[iid]["updated_at"] = now_iso()

    ledger["conflicts"] = list(conflict_by_id.values())
    rev_store["dirty_ids"] = sorted(dirty)
    rev_store["active_batch_ids"] = []

    adv = try_advance_review_phase(repo, ledger, round_name)
    return {"counts": counts, **adv}


def try_advance_review_phase(repo: Path, ledger: dict[str, Any], round_name: str) -> dict[str, Any]:
    """检查当前复核轮次是否清零（含同轮次跨批次源码变更标脏 + R1↔R2 双向回检），满足才推进阶段。"""
    all_items = _active_items_for_round(ledger, round_name)
    if round_name in ("1", "2") and not all_items:
        raise ImError(
            f"Round {round_name} 义务账本为空（0 条），禁止空转放行",
            "请检查文档章节或执行 `im.py obligations --batch <extra.json>` 补充义务项",
        )

    rem_pending = pending_items_for_round(ledger, round_name)
    open_conflicts = [c for c in (ledger.get("conflicts") or []) if c.get("status") == "待仲裁"]
    if rem_pending or open_conflicts:
        return {
            "remaining": len(rem_pending),
            "open_conflicts": len(open_conflicts),
            "round_completed": False,
            "r1_backcheck_ids": [],
            "r2_backcheck_ids": [],
            "same_round_dirty_ids": [],
        }

    rev_store = ledger.setdefault("reviews", {}).setdefault(round_name, {"verdicts": {}, "dirty_ids": [], "snapshot": {}})
    snap = compute_files_snapshot(repo, all_target_paths(ledger))

    # 同轮次跨批次防过期：若后续批次修复改了文件，前面批次在该文件上判过 MATCH 的项必须重新标脏核验
    waived = _resolved_doc_waived_ids(ledger)
    verdicts = rev_store.get("verdicts") or {}
    stale_same_round: list[str] = []
    for it in all_items:
        iid = it["id"]
        if iid in waived:
            continue
        rec = verdicts.get(iid) or {}
        if rec.get("verdict") != "MATCH":
            continue
        vfiles = rec.get("verified_files") or {}
        if any(snap.get(f) != h for f, h in vfiles.items()):
            stale_same_round.append(iid)
    if stale_same_round:
        rev_store["dirty_ids"] = sorted(set(rev_store.get("dirty_ids") or []) | set(stale_same_round))
        return {
            "remaining": len(stale_same_round),
            "open_conflicts": 0,
            "round_completed": False,
            "r1_backcheck_ids": [],
            "r2_backcheck_ids": [],
            "same_round_dirty_ids": sorted(stale_same_round),
        }

    rev_store["snapshot"] = snap
    rev_store["completed_at"] = now_iso()

    r2_backcheck_ids: list[str] = []
    if round_name == "1":
        # 若 Round 2 之前已跑过且本轮回检期间改动了代码，对称标脏受影响的 Round 2 需规项！
        r2_store = (ledger.get("reviews") or {}).get("2") or {}
        r2_snap = r2_store.get("snapshot") or {}
        if r2_snap:
            changed_since_r2 = _diff_snapshots(r2_snap, snap)
            if changed_since_r2:
                dirty_r = _items_affected_by_files(ledger, changed_since_r2, bucket="spec")
                if dirty_r:
                    r2_store["dirty_ids"] = sorted(set(r2_store.get("dirty_ids") or []) | set(dirty_r))
                    r2_backcheck_ids = dirty_r
        ledger["phase"] = "review-2"
    elif round_name == "2":
        r1_snap = ((ledger.get("reviews") or {}).get("1") or {}).get("snapshot") or {}
        changed_since_r1 = _diff_snapshots(r1_snap, snap)
        if changed_since_r1:
            dirty_d = _items_affected_by_files(ledger, changed_since_r1, bucket="design")
            if dirty_d:
                r1_store = ledger["reviews"]["1"]
                r1_store["dirty_ids"] = sorted(set(r1_store.get("dirty_ids") or []) | set(dirty_d))
                ledger["phase"] = "review-1"
                return {
                    "remaining": 0,
                    "open_conflicts": 0,
                    "round_completed": False,
                    "r1_backcheck_ids": dirty_d,
                    "r2_backcheck_ids": [],
                    "same_round_dirty_ids": [],
                }
        ledger["phase"] = "polishing"
        ledger["reviewed_snapshot"] = snap
    elif round_name == "delta":
        ledger["delta_dirty_ids"] = []
        rev_store["dirty_ids"] = []
        ledger["reviewed_snapshot"] = snap
        ledger["phase"] = "polishing"

    return {
        "remaining": 0,
        "open_conflicts": 0,
        "round_completed": True,
        "r1_backcheck_ids": [],
        "r2_backcheck_ids": r2_backcheck_ids,
        "same_round_dirty_ids": [],
    }


def resolve_conflict(ledger: dict[str, Any], item_id: str, decision: str, because: str) -> dict[str, Any]:
    """人工裁决 DOC_CONFLICT：code（改代码并回退对应复核阶段重审） / doc（按代码为准并待更新文档） / waive（豁免）。"""
    if ledger.get("phase") == "done":
        raise ImError("特性已处于 done 终态，禁止直接修改仲裁记录")
    if not (because or "").strip():
        raise ImError("--because 不能为空（须记录用户裁决原话摘要）")
    if decision not in ("code", "doc", "waive"):
        raise ImError(f"--decision 只认 code / doc / waive，不认 `{decision}`")
    target = next((c for c in (ledger.get("conflicts") or []) if c["item_id"] == item_id), None)
    if target is None:
        raise ImError(f"偏差仲裁表中找不到 `{item_id}`")
    target["status"] = "已仲裁"
    target["decision"] = decision
    target["because"] = because.strip()
    target["updated_at"] = now_iso()

    rname = target.get("round") or ("1" if item_id.startswith("D") else "2")
    rev_store = ledger.setdefault("reviews", {}).setdefault(rname, {"verdicts": {}, "dirty_ids": [], "snapshot": {}})
    if decision == "code":
        # 裁决以文档为准改代码 → 标脏该项并回退到该冲突所属的复核阶段（delta 冲突同步写回 delta_dirty_ids，防即时清零并洗白快照）
        dirty = set(rev_store.get("dirty_ids") or [])
        dirty.add(item_id)
        rev_store["dirty_ids"] = sorted(dirty)
        rev_store["active_batch_ids"] = []
        if rname == "delta":
            ledger["delta_dirty_ids"] = sorted(set(ledger.get("delta_dirty_ids") or []) | {item_id})
        ledger["phase"] = _ROUND_REQUIRED_PHASE.get(rname, "review-1")
        ledger["full_passed_snapshot"] = {}
    return target


def _diff_snapshots(old_snap: dict[str, str], new_snap: dict[str, str]) -> set[str]:
    changed = set()
    for p in set(old_snap) | set(new_snap):
        if old_snap.get(p) != new_snap.get(p):
            changed.add(p)
    return changed


def _items_affected_by_files(ledger: dict[str, Any], changed_files: set[str], bucket: str | None = None) -> list[str]:
    """根据已审查的 evidence 文件 + plan 映射，找出受变更文件影响的 Dxxx/Rxxx 条目。"""
    affected: set[str] = set()
    buckets = (bucket,) if bucket else ("design", "spec")
    round_map = {"design": "1", "spec": "2"}

    # 1. 已审 evidence 直接引用的文件
    for b in buckets:
        rname = round_map[b]
        verdicts = ((ledger.get("reviews") or {}).get(rname) or {}).get("verdicts") or {}
        for iid, rec in verdicts.items():
            for ev in rec.get("evidence") or []:
                if ev.get("file") in changed_files:
                    affected.add(iid)

    # 2. plan 批次映射的文件
    for pb in ((ledger.get("plan") or {}).get("batches") or []):
        if set(pb.get("files") or []) & changed_files:
            if "design" in buckets:
                affected.update(pb.get("design_ids") or [])
            if "spec" in buckets:
                affected.update(pb.get("req_ids") or [])

    # 3. 兜底：若上述两者都未映射（如独立直入未细映），保守纳回本桶全部 MUST 项避免漏检
    if not affected:
        for b in buckets:
            for it in ((ledger.get("obligations") or {}).get(b) or {}).get("items", []):
                if it.get("kind") == "MUST":
                    affected.add(it["id"])
    return sorted(affected)


def detect_post_polish_delta(repo: Path, ledger: dict[str, Any]) -> list[str]:
    """规范精修通过后对比 reviewed_snapshot：若精修改动了代码文件，返回受影响的 D/R 项清单。"""
    reviewed_snap = ledger.get("reviewed_snapshot") or {}
    if not reviewed_snap:
        return []
    cur_snap = compute_files_snapshot(repo, all_target_paths(ledger))
    changed = _diff_snapshots(reviewed_snap, cur_snap)
    if not changed:
        return []
    return _items_affected_by_files(ledger, changed, bucket=None)
