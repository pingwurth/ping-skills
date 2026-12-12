"""按特性隔离的台账管理（默认 <WORKSPACE>/docs/agentspace/req-planner/features/<slug>.json）。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import SKILL_NAME, STATE_VERSION
from .common import RqError, atomic_write_text, now_iso, validate_slug

DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME
_ACTIVE_OUT_DIR: Path | None = None


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > RQ_OUTPUT_DIR > <当前工作空间>/docs/agentspace/req-planner。"""
    if output_dir:
        return Path(output_dir).resolve()
    env_dir = os.environ.get("RQ_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def work_dir(repo: Path) -> Path:
    if _ACTIVE_OUT_DIR is not None:
        return _ACTIVE_OUT_DIR
    return repo / DEFAULT_OUTPUT_REL


def format_artifact_path(path: Path, repo: Path) -> str:
    """若路径位于 repo 内返回 POSIX 相对路径，否则返回绝对路径（跨仓库工作空间使用）。"""
    resolved = path.resolve()
    try:
        return resolved.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(resolved)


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
    raise RqError(
        "未找到活跃特性台账",
        "先执行 `rq.py init --feature <特性名> --prd <PRD路径>`",
    )


def load_ledger(repo: Path, slug: str) -> dict:
    p = feature_path(repo, slug)
    if not p.is_file():
        raise RqError(
            f"特性 '{slug}' 的台账不存在（{p}）",
            f"先执行 `rq.py init --feature {slug} --prd <PRD路径>`",
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RqError(f"台账读取失败（{p}）：{e}", "检查或重建该特性台账")
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        raise RqError(
            f"台账 version 不匹配（期望 {STATE_VERSION}）",
            "移走旧台账或用 `rq.py init --reset` 重建",
        )
    return data


def save_ledger(repo: Path, slug: str, state: dict, update_active: bool = False) -> None:
    state["updated_at"] = now_iso()
    text = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(feature_path(repo, slug), text)
    if update_active or get_active_feature(repo) is None:
        set_active_feature(repo, slug)


def list_features(repo: Path) -> list[str]:
    fdir = features_dir(repo)
    if not fdir.is_dir():
        return []
    return sorted(p.stem for p in fdir.glob("*.json"))


def scan_kb(repo: Path) -> dict:
    """探测 knowledge-wiki 三件套与已有知识库（影响面计算的数据源可用性）。"""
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
    return {
        "primary": detected[0] if detected else None,
        "detected": detected,
        "ledger_json": "knowledge/ledger.json" if (repo / "knowledge" / "ledger.json").is_file() else None,
        "cards_index": "knowledge/cards/index.md" if (repo / "knowledge" / "cards" / "index.md").is_file() else None,
        "workspace_json": _find_workspace(repo),
    }


def _find_workspace(repo: Path) -> str | None:
    """kw-workspace.json 在仓库根或 knowledge/ 下均可（与 knowledge-wiki 的查找顺序一致）。"""
    for rel in (Path("kw-workspace.json"), Path("knowledge") / "kw-workspace.json"):
        p = repo / rel
        if p.is_file():
            return p.relative_to(repo).as_posix()
    return None


def load_json(path: Path) -> dict | list | None:
    """容错读取 JSON；不存在返回 None，坏文件抛 RqError（提示重建）。"""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RqError(f"JSON 读取失败（{path}）：{e}", f"重跑 `kw.py ledger --write` / 修复 {path.name} 后重试")
