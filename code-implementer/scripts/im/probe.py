"""确定性硬探针 + 复核证据盘面验真。

1. run_probe(): 纯 Python 扫描目标代码，检查详设/需规抽出的硬字面量（路由/表名/缓存键/权限串）是否真实落地，
   以及需规 _Avoid_ 禁用别名是否混入新增代码。
2. verify_evidence(): 亲自读盘校验复核提交中的每一条 evidence（文件在仓内、行号不越界、quote 真实命中附近行）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import git_added_lines, odd_breaks, read_raw, rel_inside


def _normalize_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip())


def run_probe(
    repo: Path,
    file_entries: list[dict[str, Any]],
    obligations: dict[str, Any],
) -> dict[str, Any]:
    """扫描目标实现文件，返回按 item_id 索引的探针结果（PROBE_MISS / AVOID_HIT）。"""
    corpus_all: list[tuple[str, str]] = []
    corpus_added: list[tuple[str, list[tuple[int, str]]]] = []

    for fe in file_entries:
        rel = fe["path"]
        fp = repo / rel
        if not fp.is_file():
            continue
        raw = read_raw(fp)
        corpus_all.append((rel, raw))
        lines = raw.split("\n")
        added = None
        if fe.get("action") == "modify" and not odd_breaks(repo, rel):
            added = git_added_lines(repo, rel)
        scoped = [(i, ln) for i, ln in enumerate(lines, 1) if added is None or i in added]
        corpus_added.append((rel, scoped))

    joined_lower = "\n".join(txt.lower() for _, txt in corpus_all)
    misses: dict[str, list[dict[str, str]]] = {}
    hits: dict[str, list[dict[str, Any]]] = {}
    avoid_hits: dict[str, list[dict[str, Any]]] = {}

    for bucket in ("design", "spec"):
        for item in (obligations.get(bucket) or {}).get("items", []):
            iid = item["id"]
            for tok in item.get("probe_tokens") or []:
                val = tok["value"]
                found_at = None
                for rel, raw in corpus_all:
                    if val in raw or val.lower() in raw.lower():
                        # 找首行号
                        for lineno, ln in enumerate(raw.split("\n"), 1):
                            if val.lower() in ln.lower():
                                found_at = {"file": rel, "line": lineno, "kind": tok["kind"], "value": val}
                                break
                        if found_at:
                            break
                if found_at:
                    hits.setdefault(iid, []).append(found_at)
                else:
                    misses.setdefault(iid, []).append(tok)

            # 术语表禁用别名检查（只在新增代码行查，不翻历史旧账）
            if item.get("kind") == "AVOID":
                for alias in item.get("avoid_terms") or []:
                    if len(alias) < 2:
                        continue
                    for rel, scoped in corpus_added:
                        for lineno, ln in scoped:
                            if alias in ln:
                                avoid_hits.setdefault(iid, []).append({
                                    "file": rel, "line": lineno, "alias": alias, "snippet": ln.strip()[:100],
                                })
                                break

    return {
        "scanned_files": len(corpus_all),
        "probe_hits": hits,
        "probe_misses": misses,
        "avoid_hits": avoid_hits,
        "miss_count": sum(len(v) for v in misses.values()),
        "avoid_hit_count": sum(len(v) for v in avoid_hits.values()),
    }


def verify_evidence_list(
    repo: Path,
    item_id: str,
    verdict: str,
    evidence_list: Any,
    probe_misses_for_item: list[dict[str, str]],
    probe_override_reason: str | None,
    allowed_files: set[str] | None = None,
) -> list[str]:
    """校验单条复核裁决的盘面证据真实性，返回错误消息列表（空列表 = 通过）。"""
    errors: list[str] = []
    if verdict == "MATCH":
        if not isinstance(evidence_list, list) or not evidence_list:
            errors.append(f"{item_id}: 判定 MATCH 必须提供至少 1 条带真实源码 quote 的 evidence")
            return errors
        if probe_misses_for_item and not (probe_override_reason or "").strip():
            vals = ", ".join(f"{t['kind']}:{t['value']}" for t in probe_misses_for_item)
            errors.append(
                f"{item_id}: 硬探针未在代码中检出 [{vals}]，却标为 MATCH——"
                "必须补齐代码，或在确属等价写法时附 `probe_override_reason` 说明并给出真实源码 evidence"
            )

    if not evidence_list:
        return errors
    if not isinstance(evidence_list, list):
        errors.append(f"{item_id}: evidence 必须是数组")
        return errors

    for idx, ev in enumerate(evidence_list, 1):
        if not isinstance(ev, dict):
            errors.append(f"{item_id}: evidence[{idx}] 必须是对象")
            continue
        raw_file = str(ev.get("file") or "").strip()
        quote = str(ev.get("quote") or "").strip()
        try:
            ls = int(ev.get("line_start") or 0)
            le = int(ev.get("line_end") or ls)
        except (TypeError, ValueError):
            errors.append(f"{item_id}: evidence[{idx}] 的 line_start/line_end 必须是正整数")
            continue
        if not raw_file or ls < 1 or le < ls:
            errors.append(f"{item_id}: evidence[{idx}] 缺少有效 file 或行号区间（{raw_file}:{ls}-{le}）")
            continue
        try:
            rel = rel_inside(repo, raw_file, f"{item_id} evidence[{idx}].file")
        except Exception as e:
            errors.append(f"{item_id}: {e}")
            continue
        fp = repo / rel
        if not fp.is_file():
            errors.append(f"{item_id}: evidence[{idx}] 文件不存在 `{rel}`")
            continue
        lines = read_raw(fp).split("\n")
        if ls > len(lines) or le > len(lines):
            errors.append(f"{item_id}: evidence[{idx}] 行号越界 `{rel}:{ls}-{le}`（文件仅 {len(lines)} 行）")
            continue
        if not quote or len(quote) < 4:
            errors.append(f"{item_id}: evidence[{idx}] 必须附带 ≥4 字符的真实源码片段 `quote`")
            continue
        # 允许 ±2 行宽容窗口，避免小幅行号偏移误杀，同时严格校验真实内容存在
        win_start = max(1, ls - 2)
        win_end = min(len(lines), le + 2)
        window_text = _normalize_ws("\n".join(lines[win_start - 1 : win_end]))
        norm_quote = _normalize_ws(quote)
        if norm_quote not in window_text:
            errors.append(
                f"{item_id}: evidence[{idx}] 盘面验真失败——`{rel}:{ls}-{le}` 附近找不到源码片段 `{quote[:60]}`"
            )
    return errors
