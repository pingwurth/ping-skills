"""特性台账、状态机、骨架交接读取与文件指纹管理。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import (
    ImError,
    STATE_VERSION,
    active_path,
    atomic_write_json,
    atomic_write_text,
    feature_path,
    features_dir,
    now_iso,
    read_json,
    sha256_file,
    validate_slug,
)

PHASES = (
    "init",          # 已登记输入、生成规范清单与义务账本，待提交 plan
    "planned",       # 已校验 reuse-plan.json，待用户批准
    "approved",      # 计划已批准，待开始编写
    "implementing",  # 按批次编写与最小编译验证中
    "review-1",      # 第一轮独立复核：代码 vs 详设一致性
    "review-2",      # 第二轮独立复核：代码 vs 需规全覆盖
    "polishing",     # 规范与架构多轮检查 + 自动纠正
    "delta-review",  # 精修改动代码后的轻量增量复核
    "done",          # 全部通过，已交付
)

_STATUS_LINE_RE = re.compile(r"^\s*(?:\*\*|__)?(?:状态|status)(?:\*\*|__)?\s*[:：]\s*(.+?)\s*$", re.I)
_CONFIRMED_VALUES = {"confirmed", "已确认", "定稿", "final"}


def doc_status(text: str) -> str:
    """解析文档头部状态行（与 sk.py / dd.py / tc.py 严格口径一致：见 Draft 即判 Draft）。"""
    seen_confirmed = False
    for line in text.splitlines()[:40]:
        if line.strip().startswith("## "):
            break
        m = _STATUS_LINE_RE.match(line)
        if not m:
            continue
        val = re.sub(r"[*_`]", "", m.group(1)).strip().lower()
        if val in _CONFIRMED_VALUES:
            seen_confirmed = True
        else:
            return "Draft"
    return "Confirmed" if seen_confirmed else "未标注"


def list_features(out_dir: Path) -> list[str]:
    fdir = features_dir(out_dir)
    if not fdir.is_dir():
        return []
    return sorted(p.stem for p in fdir.iterdir() if p.is_file() and p.suffix == ".json")


def read_active(out_dir: Path) -> str | None:
    ap = active_path(out_dir)
    if not ap.is_file():
        return None
    val = ap.read_text(encoding="utf-8", errors="replace").strip()
    return val or None


def write_active(out_dir: Path, slug: str) -> None:
    atomic_write_text(active_path(out_dir), slug + "\n")


def resolve_feature(out_dir: Path, explicit: str | None = None) -> str:
    if explicit:
        slug = validate_slug(explicit)
        if not feature_path(out_dir, slug).is_file():
            raise ImError(f"特性 `{slug}` 没有台账（目录：{out_dir}）", f"先执行 `im.py init --feature {slug} ...`")
        return slug
    act = read_active(out_dir)
    if act and feature_path(out_dir, act).is_file():
        return act
    feats = list_features(out_dir)
    if len(feats) == 1:
        return feats[0]
    if not feats:
        raise ImError(f"产物目录尚未初始化 code-implementer 台账（{out_dir}）", "先执行 `im.py init --feature <slug> --design <详设.md> ...`")
    raise ImError(
        f"存在多个特性台账（{', '.join(feats)}），请显式指定 --feature",
        "加 `--feature <slug>` 重试",
    )


def load_ledger(out_dir: Path, slug: str) -> dict[str, Any]:
    fp = feature_path(out_dir, slug)
    if not fp.is_file():
        raise ImError(f"台账不存在：{fp}", f"先执行 `im.py init --feature {slug} ...`")
    st = read_json(fp, f"台账 {fp.name}")
    if not isinstance(st, dict) or st.get("version") != STATE_VERSION:
        raise ImError("台账版本不匹配或已损坏", "请检查台账文件或带 --reset 重新初始化")
    # 始终以当前 -o out_dir 为准，避免跨机/迁移产物目录后 prompt 与提示路径分裂
    st["out_dir"] = str(out_dir.resolve())
    return st


def save_ledger(out_dir: Path, st: dict[str, Any]) -> None:
    st["updated_at"] = now_iso()
    atomic_write_json(feature_path(out_dir, st["feature"]), st)
    write_active(out_dir, st["feature"])


def load_skeleton_handoff(repo: Path, out_dir: Path | None = None) -> dict[str, Any] | None:
    """读取 code-skeleton-generator 的台账（优先工作空间 docs/agentspace/code-skeleton-generator）。"""
    candidates: list[Path] = []
    if out_dir is not None:
        candidates.append(out_dir.parent / "code-skeleton-generator")
    candidates.append(repo / "docs" / "agentspace" / "code-skeleton-generator")
    sk_dir = next((d for d in candidates if (d / "state.json").is_file()), None)
    if sk_dir is None:
        return None
    sp = sk_dir / "state.json"
    data = read_json(sp, "code-skeleton-generator/state.json")
    if not isinstance(data, dict) or "files" not in data:
        return None
    todos_md = sk_dir / "todos.md"
    return {
        "state_path": str(sp),
        "phase": data.get("phase"),
        "design": data.get("design") or {},
        "files": data.get("files") or [],
        "rules_file": data.get("rules_file"),
        "compile_cmd": data.get("compile_cmd"),
        "classes": data.get("classes"),
        "stacks": data.get("stacks") or [],
        "todos_md": str(todos_md) if todos_md.is_file() else None,
    }


def compute_files_snapshot(repo: Path, paths: list[str]) -> dict[str, str]:
    snap: dict[str, str] = {}
    for rel in sorted(set(paths)):
        h = sha256_file(repo / rel)
        if h is not None:
            snap[rel] = h
    return snap


def all_target_file_entries(st: dict[str, Any]) -> list[dict[str, Any]]:
    """合并 init 登记文件 + plan/amend 批准新增文件，保持去重与顺序。"""
    seen: dict[str, dict[str, Any]] = {}
    for src in (st.get("files") or [], st.get("extra_files") or []):
        for entry in src:
            p = entry["path"]
            if p not in seen:
                seen[p] = dict(entry)
    return list(seen.values())


def all_target_paths(st: dict[str, Any]) -> list[str]:
    return [e["path"] for e in all_target_file_entries(st)]


def next_hint_for_state(st: dict[str, Any]) -> str:
    slug = st["feature"]
    phase = st["phase"]
    if phase == "init":
        brief = st.get("rules_brief") or f"docs/agentspace/code-implementer/rules-brief-{slug}.md"
        plan_hint = str(Path(st["out_dir"]) / "reuse-plan.json") if st.get("out_dir") else "docs/agentspace/code-implementer/reuse-plan.json"
        return (
            f"通读 `{brief}`、详设/需规与复用清单，"
            f"写出 `{plan_hint}` 后跑 `im.py plan --feature {slug} --batch {plan_hint}`"
        )
    if phase == "planned":
        return f"将拆细与复用计划表原样给用户审阅，获得明确同意后跑 `im.py plan --feature {slug} --approve --because \"<用户原话>\"`"
    if phase in ("approved", "implementing"):
        pending = [b for b in (st.get("plan") or {}).get("batches", []) if b.get("status") != "done"]
        if pending:
            return f"执行 `im.py next --feature {slug}` 获取当前批次上下文切片并编写实现，写完后跑 `im.py check --feature {slug} --stage build`"
        return f"全部编写批次已过最小编译验证：先跑 `im.py probe --feature {slug}`，再跑 `im.py review-next --feature {slug} --round 1` 进入第一轮详设一致性复核"
    if phase == "review-1":
        conflicts = [c for c in st.get("conflicts", []) if c.get("status") == "待仲裁"]
        if conflicts:
            ids = ", ".join(c["item_id"] for c in conflicts)
            return f"存在待人工仲裁项（{ids}）：请用户拍板后执行 `im.py resolve --feature {slug} --id <ID> --decision <code|doc|waive> --because \"<原话>\"`"
        return f"执行 `im.py review-next --feature {slug} --round 1` 派独立审查员核对详设一致性并 `im.py review-submit --round 1 --batch <json>`"
    if phase == "review-2":
        conflicts = [c for c in st.get("conflicts", []) if c.get("status") == "待仲裁"]
        if conflicts:
            ids = ", ".join(c["item_id"] for c in conflicts)
            return f"存在待人工仲裁项（{ids}）：请用户拍板后执行 `im.py resolve --feature {slug} --id <ID> --decision <code|doc|waive> --because \"<原话>\"`"
        return f"执行 `im.py review-next --feature {slug} --round 2` 派独立审查员核对需规全覆盖并 `im.py review-submit --round 2 --batch <json>`"
    if phase == "polishing":
        return f"双轮业务复核已通过：执行 `im.py check --feature {slug} --stage full` 跑完整规范、编译、架构与既有测试回归门禁"
    if phase == "delta-review":
        return f"规范精修改动了代码文件：执行 `im.py review-next --feature {slug} --round delta` 复验受影响义务项，确保重构未改丢业务逻辑"
    return f"实现已收工（phase=done）：可执行 `im.py status --feature {slug}` 查看摘要，或交给单测/代码审查技能"
