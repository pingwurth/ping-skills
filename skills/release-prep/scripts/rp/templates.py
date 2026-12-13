"""两级模板目录发现与生成器可用性静态探测（绝不执行目标仓库代码）。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .common import (
    BUILTIN_TEMPLATES_DIR,
    PROJECT_GENERATORS_REL,
    PROJECT_TEMPLATES_REL,
    RpError,
    safe_path_under,
)
from .rules import MaterialRule

TEXT_TEMPLATE_EXTS = {".md", ".sql", ".txt", ".csv", ".yml", ".yaml", ".json", ".ini", ".toml", ".sh"}
IGNORED_NAMES = {"readme.md", ".gitkeep", ".ds_store"}


@dataclass
class TemplateMatch:
    material_id: str
    path: Path
    display_path: str
    source: str  # project | builtin
    is_text: bool


@dataclass
class GeneratorHint:
    name: str
    path: Path
    source: str  # project | builtin


def _wrap_match(chosen: Path, material: MaterialRule, repo: Path, source: str) -> TemplateMatch:
    if source == "project":
        try:
            disp = chosen.resolve().relative_to(repo.resolve()).as_posix()
        except ValueError:
            disp = str(chosen)
    else:
        disp = f"<skill>/templates/{chosen.name}"

    return TemplateMatch(
        material_id=material.id,
        path=chosen.resolve(),
        display_path=disp,
        source=source,
        is_text=chosen.suffix.lower() in TEXT_TEMPLATE_EXTS,
    )


def _find_explicit(tpl_dir: Path, material: MaterialRule, repo: Path, source: str) -> TemplateMatch | None:
    if not tpl_dir.is_dir() or not material.template:
        return None
    try:
        cand = safe_path_under(tpl_dir, material.template, f"物料 {material.id} 的 template 路径", forbid_root=True)
    except RpError:
        return None
    if cand.is_file():
        return _wrap_match(cand, material, repo, source)
    return None


def _find_by_prefix(tpl_dir: Path, material: MaterialRule, repo: Path, source: str) -> TemplateMatch | None:
    if not tpl_dir.is_dir():
        return None
    prefix = f"{material.id}."
    try:
        entries = list(tpl_dir.iterdir())
    except OSError:
        return None
    matches = sorted(
        p
        for p in entries
        if p.is_file()
        and not p.name.startswith(".")
        and p.name.lower() not in IGNORED_NAMES
        and p.name.startswith(prefix)
    )
    if matches:
        return _wrap_match(matches[0], material, repo, source)
    return None


def find_template(
    repo: Path,
    material: MaterialRule,
    builtin_dir: Path = BUILTIN_TEMPLATES_DIR,
) -> TemplateMatch | None:
    """
    按优先级查找可用模板：
    1) 显式 material.template（项目目录 > 内置目录）；
    2) <id>.* 前缀兜底（项目目录 > 内置目录），避免显式名称失效时连带阻断内置可用模板。
    """
    proj_dir = repo / PROJECT_TEMPLATES_REL
    if material.template:
        found = _find_explicit(proj_dir, material, repo, source="project")
        if found is not None:
            return found
        found = _find_explicit(builtin_dir, material, repo, source="builtin")
        if found is not None:
            return found

    found = _find_by_prefix(proj_dir, material, repo, source="project")
    if found is not None:
        return found
    return _find_by_prefix(builtin_dir, material, repo, source="builtin")


def probe_generator_file(repo: Path, material: MaterialRule) -> GeneratorHint | None:
    """仅做文件系统级探测（绝不 import 目标仓库代码），判断是否存在专用生成器脚本。"""
    gen_name = material.generator or material.id
    filename = f"{gen_name}.py"

    proj_dir = repo / PROJECT_GENERATORS_REL
    if proj_dir.is_dir():
        try:
            cand = safe_path_under(proj_dir, filename, "生成器路径", forbid_root=True)
        except RpError:
            cand = None
        if cand is not None and cand.is_file():
            return GeneratorHint(name=gen_name, path=cand, source="project")

    builtin_gen_dir = Path(__file__).resolve().parent / "generators"
    if gen_name not in ("base", "generic_text", "generic_office", "__init__"):
        cand = builtin_gen_dir / filename
        if cand.is_file():
            return GeneratorHint(name=gen_name, path=cand, source="builtin")

    return None
