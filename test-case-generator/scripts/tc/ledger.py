"""按特性隔离的台账管理（<repo>/.agent/test-case-generator/features/<slug>.json）。"""
from __future__ import annotations

import json
from pathlib import Path

from . import SKILL_NAME, STATE_VERSION
from .common import TcError, atomic_write_text, now_iso, validate_slug


def work_dir(repo: Path) -> Path:
    return repo / ".agent" / SKILL_NAME


def features_dir(repo: Path) -> Path:
    return work_dir(repo) / "features"


def active_path(repo: Path) -> Path:
    return work_dir(repo) / "active"


def lock_path(repo: Path, slug: str) -> Path:
    return features_dir(repo) / f"{slug}.json.lock"


def feature_path(repo: Path, slug: str) -> Path:
    return features_dir(repo) / f"{slug}.json"


def get_active_feature(repo: Path) -> str | None:
    p = active_path(repo)
    if not p.is_file():
        return None
    val = p.read_text(encoding="utf-8").strip()
    return val or None


def set_active_feature(repo: Path, slug: str) -> None:
    atomic_write_text(active_path(repo), slug + "\n")


def resolve_feature(repo: Path, explicit: str | None) -> str:
    if explicit:
        return validate_slug(explicit)
    act = get_active_feature(repo)
    if act:
        return validate_slug(act)
    raise TcError(
        "未找到活跃特性台账",
        "先执行 `tc.py init --feature <特性名> --spec <需规路径> --scope <代码路径>`",
    )


def load_ledger(repo: Path, slug: str) -> dict:
    p = feature_path(repo, slug)
    if not p.is_file():
        raise TcError(
            f"特性 '{slug}' 的台账不存在（{p}）",
            f"先执行 `tc.py init --feature {slug} --spec <需规路径> --scope <代码路径>`",
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise TcError(f"台账读取失败（{p}）：{e}", "检查或重建该特性台账")
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        raise TcError(
            f"台账 version 不匹配（期望 {STATE_VERSION}）",
            "移走旧台账或用 `tc.py init --reset` 重建",
        )
    return data


def save_ledger(repo: Path, slug: str, state: dict, update_active: bool = False) -> None:
    state["updated_at"] = now_iso()
    text = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(feature_path(repo, slug), text)
    if update_active or get_active_feature(repo) is None:
        set_active_feature(repo, slug)


def scan_kb(repo: Path) -> dict:
    """探测目标仓库已有知识库与卡片索引（与 design-doc-writer 同优先级顺序）。"""
    candidates = [
        ("codegraph", repo / ".codegraph"),
        ("repowise", repo / ".repowise"),
        ("knowledge-wiki", repo / "knowledge" / "wiki.json"),
        ("openwiki", repo / "openwiki"),
        ("pwiki", repo / ".pwiki"),
        ("wiki", repo / ".wiki"),
        ("graphify", repo / "graphify-out"),
    ]
    detected = [name for name, path in candidates if path.exists()]
    cards_idx = repo / "knowledge" / "cards" / "index.md"
    entries_dir = repo / "knowledge" / "entries"
    return {
        "primary": detected[0] if detected else None,
        "detected": detected,
        "cards_index": "knowledge/cards/index.md" if cards_idx.is_file() else None,
        "entries_dir": "knowledge/entries" if entries_dir.is_dir() else None,
    }


def list_features(repo: Path) -> list[str]:
    fdir = features_dir(repo)
    if not fdir.is_dir():
        return []
    return sorted(p.stem for p in fdir.glob("*.json"))
