"""TOML 规则集加载、两层合并、校验与确定性匹配引擎。"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from .common import (
    BUILTIN_RULES_PATH,
    PROJECT_RULES_REL,
    SLUG_RE,
    RpError,
    load_toml_file,
    norm_rel,
    safe_path_under,
    sha256_text,
)
from .gitdiff import ChangedFile, DiffResult

MAX_EVIDENCE_SNIPPETS = 12
# 引擎自管路径：即使项目覆写 default_exclude_globs = [] 也强制排除，防止自触发
ENGINE_INTERNAL_EXCLUDES = (
    "docs/agentspace/release-prep/**",
    "docs/agentspace/**",
    ".release-prep/**",
)
# TOML 双引号写 \b / \f 等会静默转义为控制字符，校验时显式告警
SUSPICIOUS_CTRL_RE = re.compile(r"[\x07\x08\x0c]")
_VIRTUAL_VALIDATE_ROOT = Path("/__rp_validate_root__")

KNOWN_SETTINGS_KEYS = {
    "todo_file",
    "output_dir",
    "base_branch",
    "default_exclude_globs",
    "extra_exclude_globs",
}
KNOWN_MATERIAL_KEYS = {
    "id",
    "name",
    "category",
    "format",
    "always",
    "enabled",
    "template",
    "generator",
    "owner_hint",
    "description",
    "when",
}
KNOWN_WHEN_KEYS = {
    "path_globs",
    "extra_path_globs",
    "added_file_globs",
    "extra_added_file_globs",
    "exclude_globs",
    "extra_exclude_globs",
    "diff_regex",
    "extra_diff_regex",
    "min_changed_files",
    "min_changed_lines",
    "linked_materials",
    "semantic_hint",
}


@dataclass
class Settings:
    todo_file: str = "RELEASE_TODO.md"
    output_dir: str = "release-artifacts"
    base_branch: str = ""
    default_exclude_globs: list[str] = field(default_factory=list)


@dataclass
class WhenCondition:
    path_globs: list[str] = field(default_factory=list)
    added_file_globs: list[str] = field(default_factory=list)
    exclude_globs: list[str] = field(default_factory=list)
    diff_regex: list[str] = field(default_factory=list)
    min_changed_files: int = 0
    min_changed_lines: int = 0
    linked_materials: list[str] = field(default_factory=list)
    semantic_hint: str = ""
    compiled_regex: list[tuple[str, re.Pattern[str]]] = field(default_factory=list, repr=False)


@dataclass
class MaterialRule:
    id: str
    name: str
    category: str = "其他"
    format: str = "md"
    always: bool = False
    enabled: bool = True
    template: str = ""
    generator: str = ""
    owner_hint: str = ""
    description: str = ""
    when: WhenCondition = field(default_factory=WhenCondition)
    source: str = "builtin"  # builtin | project | merged


@dataclass
class Ruleset:
    settings: Settings
    materials: list[MaterialRule]
    loaded_files: list[Path]
    warnings: list[str] = field(default_factory=list)

    def by_id(self) -> dict[str, MaterialRule]:
        return {m.id: m for m in self.materials}


@dataclass
class EvidenceSnippet:
    path: str
    line: int
    sign: str  # "+" | "-"
    text: str
    pattern: str


@dataclass
class MatchResult:
    material_id: str
    reasons: list[str]
    matched_files: list[str]
    snippets: list[EvidenceSnippet]
    evidence_fingerprint: str
    matched_by_link: bool = False


@lru_cache(maxsize=512)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """将支持 `**`（含零级目录）、`*`、`?` 的 POSIX glob 转为精确正则。"""
    pat = norm_rel(pattern)
    out = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        ch = pat[i]
        if ch == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def glob_match(rel_path: str, pattern: str) -> bool:
    return bool(glob_to_regex(pattern).match(norm_rel(rel_path)))


def any_glob_match(rel_path: str, patterns: list[str]) -> str | None:
    for pat in patterns:
        if glob_match(rel_path, pat):
            return pat
    return None


def _as_str_list(val: Any, ctx: str) -> list[str]:
    if val is None:
        return []
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise RpError(f"规则配置类型错误: {ctx} 必须为字符串数组")
    return [x.strip() for x in val if x.strip()]


def _as_int(val: Any, ctx: str) -> int:
    if val is None:
        return 0
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise RpError(f"规则配置类型错误: {ctx} 必须为非负整数")
    return val


def _as_bool(val: Any, ctx: str, default: bool) -> bool:
    if val is None:
        return default
    if not isinstance(val, bool):
        raise RpError(f"规则配置类型错误: {ctx} 必须为布尔值 true/false")
    return val


def _as_str(val: Any, ctx: str, default: str = "") -> str:
    if val is None:
        return default
    if not isinstance(val, str):
        raise RpError(f"规则配置类型错误: {ctx} 必须为字符串")
    return val.strip()


def _dedup_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    res: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            res.append(item)
    return res


def _merge_when(base: WhenCondition | None, raw: dict[str, Any], mat_id: str, warnings: list[str]) -> WhenCondition:
    if not isinstance(raw, dict):
        raise RpError(f"物料 {mat_id} 的 when 必须是表结构")
    for k in raw:
        if k not in KNOWN_WHEN_KEYS:
            warnings.append(f"物料 {mat_id}.when 包含未识别字段 '{k}'（请检查拼写）")

    w = WhenCondition(
        path_globs=list(base.path_globs) if base else [],
        added_file_globs=list(base.added_file_globs) if base else [],
        exclude_globs=list(base.exclude_globs) if base else [],
        diff_regex=list(base.diff_regex) if base else [],
        min_changed_files=base.min_changed_files if base else 0,
        min_changed_lines=base.min_changed_lines if base else 0,
        linked_materials=list(base.linked_materials) if base else [],
        semantic_hint=base.semantic_hint if base else "",
    )

    if "path_globs" in raw:
        w.path_globs = _as_str_list(raw["path_globs"], f"{mat_id}.when.path_globs")
    if "extra_path_globs" in raw:
        extra = _as_str_list(raw["extra_path_globs"], f"{mat_id}.when.extra_path_globs")
        w.path_globs = _dedup_keep_order(w.path_globs + extra)

    if "added_file_globs" in raw:
        w.added_file_globs = _as_str_list(raw["added_file_globs"], f"{mat_id}.when.added_file_globs")
    if "extra_added_file_globs" in raw:
        extra = _as_str_list(raw["extra_added_file_globs"], f"{mat_id}.when.extra_added_file_globs")
        w.added_file_globs = _dedup_keep_order(w.added_file_globs + extra)

    if "exclude_globs" in raw:
        w.exclude_globs = _as_str_list(raw["exclude_globs"], f"{mat_id}.when.exclude_globs")
    if "extra_exclude_globs" in raw:
        extra = _as_str_list(raw["extra_exclude_globs"], f"{mat_id}.when.extra_exclude_globs")
        w.exclude_globs = _dedup_keep_order(w.exclude_globs + extra)

    if "diff_regex" in raw:
        w.diff_regex = _as_str_list(raw["diff_regex"], f"{mat_id}.when.diff_regex")
    if "extra_diff_regex" in raw:
        extra = _as_str_list(raw["extra_diff_regex"], f"{mat_id}.when.extra_diff_regex")
        w.diff_regex = _dedup_keep_order(w.diff_regex + extra)

    if "min_changed_files" in raw:
        w.min_changed_files = _as_int(raw["min_changed_files"], f"{mat_id}.when.min_changed_files")
    if "min_changed_lines" in raw:
        w.min_changed_lines = _as_int(raw["min_changed_lines"], f"{mat_id}.when.min_changed_lines")
    if "linked_materials" in raw:
        w.linked_materials = _as_str_list(raw["linked_materials"], f"{mat_id}.when.linked_materials")
    if "semantic_hint" in raw:
        w.semantic_hint = _as_str(raw["semantic_hint"], f"{mat_id}.when.semantic_hint")

    return w


def _apply_toml_layer(
    data: dict[str, Any],
    settings: Settings,
    ordered_ids: list[str],
    materials_map: dict[str, MaterialRule],
    source_tag: str,
    warnings: list[str],
) -> None:
    raw_settings = data.get("settings")
    if raw_settings is not None:
        if not isinstance(raw_settings, dict):
            raise RpError("[settings] 必须为表结构")
        for k in raw_settings:
            if k not in KNOWN_SETTINGS_KEYS:
                warnings.append(f"[settings] 包含未识别字段 '{k}'")
        if "todo_file" in raw_settings:
            settings.todo_file = _as_str(raw_settings["todo_file"], "settings.todo_file")
        if "output_dir" in raw_settings:
            settings.output_dir = _as_str(raw_settings["output_dir"], "settings.output_dir")
        if "base_branch" in raw_settings:
            settings.base_branch = _as_str(raw_settings["base_branch"], "settings.base_branch")
        if "default_exclude_globs" in raw_settings:
            settings.default_exclude_globs = _as_str_list(
                raw_settings["default_exclude_globs"], "settings.default_exclude_globs"
            )
        if "extra_exclude_globs" in raw_settings:
            extra = _as_str_list(raw_settings["extra_exclude_globs"], "settings.extra_exclude_globs")
            settings.default_exclude_globs = _dedup_keep_order(settings.default_exclude_globs + extra)

    raw_materials = data.get("materials")
    if raw_materials is None:
        return
    if not isinstance(raw_materials, list):
        raise RpError("[[materials]] 必须为数组表结构")

    seen_in_file: set[str] = set()
    for idx, entry in enumerate(raw_materials):
        if not isinstance(entry, dict):
            raise RpError(f"materials[{idx}] 必须为表结构")
        mat_id = _as_str(entry.get("id"), f"materials[{idx}].id")
        if not mat_id or not SLUG_RE.match(mat_id):
            raise RpError(
                f"materials[{idx}].id 非法: '{mat_id}'",
                "id 需为小写字母/数字开头，仅含小写字母、数字、下划线或短横线",
            )
        if mat_id in seen_in_file:
            raise RpError(f"同一规则文件中出现重复的物料 id: '{mat_id}'")
        seen_in_file.add(mat_id)

        for k in entry:
            if k not in KNOWN_MATERIAL_KEYS:
                warnings.append(f"物料 {mat_id} 包含未识别字段 '{k}'（请检查拼写）")

        existing = materials_map.get(mat_id)
        if existing is None:
            name = _as_str(entry.get("name"), f"{mat_id}.name")
            if not name:
                raise RpError(f"新增物料 '{mat_id}' 缺少必填字段 name")
            when_raw = entry.get("when", {})
            rule = MaterialRule(
                id=mat_id,
                name=name,
                category=_as_str(entry.get("category"), f"{mat_id}.category", "其他"),
                format=_as_str(entry.get("format"), f"{mat_id}.format", "md"),
                always=_as_bool(entry.get("always"), f"{mat_id}.always", False),
                enabled=_as_bool(entry.get("enabled"), f"{mat_id}.enabled", True),
                template=_as_str(entry.get("template"), f"{mat_id}.template", ""),
                generator=_as_str(entry.get("generator"), f"{mat_id}.generator", ""),
                owner_hint=_as_str(entry.get("owner_hint"), f"{mat_id}.owner_hint", ""),
                description=_as_str(entry.get("description"), f"{mat_id}.description", ""),
                when=_merge_when(None, when_raw, mat_id, warnings),
                source=source_tag,
            )
            ordered_ids.append(mat_id)
            materials_map[mat_id] = rule
        else:
            if "name" in entry:
                new_name = _as_str(entry["name"], f"{mat_id}.name")
                if not new_name:
                    raise RpError(f"物料 '{mat_id}' 的 name 不能为空")
                existing.name = new_name
            if "category" in entry:
                existing.category = _as_str(entry["category"], f"{mat_id}.category", existing.category)
            if "format" in entry:
                existing.format = _as_str(entry["format"], f"{mat_id}.format", existing.format)
            if "always" in entry:
                existing.always = _as_bool(entry["always"], f"{mat_id}.always", existing.always)
            if "enabled" in entry:
                existing.enabled = _as_bool(entry["enabled"], f"{mat_id}.enabled", existing.enabled)
            if "template" in entry:
                existing.template = _as_str(entry["template"], f"{mat_id}.template", existing.template)
            if "generator" in entry:
                existing.generator = _as_str(entry["generator"], f"{mat_id}.generator", existing.generator)
            if "owner_hint" in entry:
                existing.owner_hint = _as_str(entry["owner_hint"], f"{mat_id}.owner_hint", existing.owner_hint)
            if "description" in entry:
                existing.description = _as_str(entry["description"], f"{mat_id}.description", existing.description)
            if "when" in entry:
                existing.when = _merge_when(existing.when, entry["when"], mat_id, warnings)
            existing.source = "merged"


def load_ruleset(
    repo: Path | None = None,
    custom_rules: Path | None = None,
    builtin_path: Path = BUILTIN_RULES_PATH,
) -> Ruleset:
    """加载内置规则集并按需合并项目规则覆盖层，完成全量合法性校验。"""
    if not builtin_path.is_file():
        raise RpError(f"内置规则文件缺失: {builtin_path}")

    settings = Settings()
    ordered_ids: list[str] = []
    materials_map: dict[str, MaterialRule] = {}
    loaded_files: list[Path] = []
    warnings: list[str] = []

    builtin_data = load_toml_file(builtin_path)
    _apply_toml_layer(builtin_data, settings, ordered_ids, materials_map, "builtin", warnings)
    loaded_files.append(builtin_path)

    overlay_path: Path | None = None
    if custom_rules is not None:
        if not custom_rules.is_file():
            raise RpError(f"指定的自定义规则文件不存在: {custom_rules}")
        overlay_path = custom_rules.resolve()
    elif repo is not None:
        candidate = repo / PROJECT_RULES_REL
        if candidate.is_file():
            overlay_path = candidate.resolve()

    if overlay_path is not None:
        overlay_data = load_toml_file(overlay_path)
        _apply_toml_layer(overlay_data, settings, ordered_ids, materials_map, "project", warnings)
        loaded_files.append(overlay_path)

    # 无论是否传入 repo 都校验 todo_file / output_dir（禁止穿越与指向仓库根目录 '.'）
    validate_root = repo.resolve() if repo is not None else _VIRTUAL_VALIDATE_ROOT
    todo_resolved = safe_path_under(validate_root, settings.todo_file, "settings.todo_file", forbid_root=True)
    out_resolved = safe_path_under(validate_root, settings.output_dir, "settings.output_dir", forbid_root=True)
    settings.todo_file = todo_resolved.relative_to(validate_root).as_posix()
    settings.output_dir = out_resolved.relative_to(validate_root).as_posix()

    materials = [materials_map[mid] for mid in ordered_ids]
    all_ids = set(materials_map.keys())
    for mat in materials:
        compiled: list[tuple[str, re.Pattern[str]]] = []
        for expr in mat.when.diff_regex:
            try:
                compiled.append((expr, re.compile(expr)))
            except re.error as exc:
                raise RpError(
                    f"物料 '{mat.id}' 的正则表达式非法 '{expr}': {exc}",
                    "请修正 TOML 中的 diff_regex（建议使用单引号字面量 '...'）",
                ) from exc
            if SUSPICIOUS_CTRL_RE.search(expr):
                warnings.append(
                    f"物料 '{mat.id}' 的 diff_regex 含控制字符 {expr!r}（疑为在 TOML 双引号中误写 \\b/\\f，建议改用单引号字面量 '...'）"
                )
        mat.when.compiled_regex = compiled

        for target in mat.when.linked_materials:
            if target == mat.id:
                raise RpError(f"物料 '{mat.id}' 的 linked_materials 不能引用自身")
            if target not in all_ids:
                raise RpError(f"物料 '{mat.id}' 的 linked_materials 引用了不存在的 id: '{target}'")

        if mat.generator and not SLUG_RE.match(mat.generator):
            raise RpError(f"物料 '{mat.id}' 的 generator 名非法: '{mat.generator}'")

    return Ruleset(
        settings=settings,
        materials=materials,
        loaded_files=loaded_files,
        warnings=warnings,
    )


def effective_exclude_globs(ruleset: Ruleset) -> list[str]:
    """合并用户排除列表与不可绕过的引擎自产物排除路径。"""
    todo_rel = norm_rel(ruleset.settings.todo_file)
    out_rel = norm_rel(ruleset.settings.output_dir).rstrip("/")
    globs = list(ruleset.settings.default_exclude_globs)
    globs.extend(ENGINE_INTERNAL_EXCLUDES)
    if todo_rel:
        globs.append(todo_rel)
    if out_rel and out_rel != ".":
        globs.append(f"{out_rel}/**")
    return _dedup_keep_order(globs)


def filter_effective_files(ruleset: Ruleset, diff: DiffResult) -> list[ChangedFile]:
    """剔除全局排除与引擎自产物后的有效变更文件。"""
    excludes = effective_exclude_globs(ruleset)
    return [f for f in diff.files if any_glob_match(f.path, excludes) is None]


def fingerprint_paths(
    repo: Path,
    mat_id: str,
    rel_paths: list[str],
    diff: DiffResult | None = None,
) -> str:
    """基于关联文件路径列表计算确定性指纹（供 add-item 语义/手工条目做二次变更检测）。"""
    cleaned = _dedup_keep_order([norm_rel(p) for p in rel_paths if p and p.strip()])
    if not cleaned:
        return ""
    by_path = {f.path: f for f in diff.files} if diff is not None else {}
    parts = [mat_id]
    for rel in sorted(cleaned):
        if rel in by_path:
            parts.append(f"diff:{rel}:{by_path[rel].content_digest()}")
        else:
            full = repo / rel
            if full.is_file():
                try:
                    h = hashlib.sha256()
                    with open(full, "rb") as fh:
                        while True:
                            chunk = fh.read(65536)
                            if not chunk:
                                break
                            h.update(chunk)
                    parts.append(f"file:{rel}:{h.hexdigest()[:16]}")
                except OSError:
                    parts.append(f"unreadable:{rel}")
            else:
                parts.append(f"missing:{rel}")
    return sha256_text("\n".join(parts))[:16]


def _compute_fingerprint(
    mat_id: str,
    files: list[ChangedFile],
    is_always_only: bool,
    diff: DiffResult,
) -> str:
    if is_always_only and not files:
        # 绑定当前分支、基线与 HEAD：同一提交内稳定，新提交或新迭代自动拉回待复核
        return sha256_text(f"{mat_id}:always:{diff.branch}:{diff.base_sha}:{diff.head_sha}")[:16]
    parts = [f"{mat_id}"]
    for f in sorted(files, key=lambda x: x.path):
        parts.append(f.content_digest())
    return sha256_text("\n".join(parts))[:16]


def evaluate_rules(ruleset: Ruleset, diff: DiffResult) -> dict[str, MatchResult]:
    """根据确定性规则集评估 diff，返回 {material_id: MatchResult}。"""
    effective_files = filter_effective_files(ruleset, diff)
    by_path = {f.path: f for f in effective_files}
    matches: dict[str, MatchResult] = {}

    # 第一轮：独立条件评估
    for mat in ruleset.materials:
        if not mat.enabled:
            continue

        reasons: list[str] = []
        matched_paths: list[str] = []
        matched_set: set[str] = set()
        snippets: list[EvidenceSnippet] = []

        if mat.always:
            reasons.append("必选物料（每次投产均需准备）")

        w = mat.when
        scoped = [f for f in effective_files if any_glob_match(f.path, w.exclude_globs) is None]

        # 1) 新增文件 glob
        if w.added_file_globs:
            hit_pats: list[str] = []
            for f in scoped:
                if f.status != "A":
                    continue
                pat = any_glob_match(f.path, w.added_file_globs)
                if pat:
                    hit_pats.append(pat)
                    if f.path not in matched_set:
                        matched_set.add(f.path)
                        matched_paths.append(f.path)
            if hit_pats:
                sample = "、".join(_dedup_keep_order(hit_pats)[:3])
                reasons.append(f"新增核心文件命中规则 `{sample}`")

        # 2) 变更文件路径 glob
        if w.path_globs:
            hit_pats = []
            for f in scoped:
                pat = any_glob_match(f.path, w.path_globs)
                if pat:
                    hit_pats.append(pat)
                    if f.path not in matched_set:
                        matched_set.add(f.path)
                        matched_paths.append(f.path)
            if hit_pats:
                sample = "、".join(_dedup_keep_order(hit_pats)[:3])
                reasons.append(f"变更路径命中规则 `{sample}`")

        # 3) Diff 变更行正则匹配（跳过二进制文件）
        if w.compiled_regex:
            hit_regexes: list[str] = []
            for f in scoped:
                if f.is_binary:
                    continue
                file_hit = False
                for sign, lines in (("+", f.added_lines), ("-", f.removed_lines)):
                    for ln, txt in lines:
                        for expr, pat in w.compiled_regex:
                            if pat.search(txt):
                                file_hit = True
                                hit_regexes.append(expr)
                                if len(snippets) < MAX_EVIDENCE_SNIPPETS:
                                    snippets.append(
                                        EvidenceSnippet(
                                            path=f.path,
                                            line=ln,
                                            sign=sign,
                                            text=txt.strip()[:160],
                                            pattern=expr,
                                        )
                                    )
                                break
                if file_hit and f.path not in matched_set:
                    matched_set.add(f.path)
                    matched_paths.append(f.path)
            if hit_regexes:
                sample = "、".join(_dedup_keep_order(hit_regexes)[:2])
                reasons.append(f"代码变更行命中正则 `{sample}`")

        # 4) 变更规模阈值
        if w.min_changed_files > 0 and len(scoped) >= w.min_changed_files:
            reasons.append(f"有效变更文件数达到阈值（{len(scoped)} >= {w.min_changed_files}）")
            for f in scoped:
                if f.path not in matched_set:
                    matched_set.add(f.path)
                    matched_paths.append(f.path)

        total_lines = sum(f.added_count + f.removed_count for f in scoped)
        if w.min_changed_lines > 0 and total_lines >= w.min_changed_lines:
            reasons.append(f"有效变更行数达到阈值（{total_lines} >= {w.min_changed_lines}）")
            for f in scoped:
                if f.path not in matched_set:
                    matched_set.add(f.path)
                    matched_paths.append(f.path)

        if reasons:
            ev_files = [by_path[p] for p in matched_paths if p in by_path]
            is_always_only = mat.always and len(reasons) == 1
            fp = _compute_fingerprint(mat.id, ev_files, is_always_only, diff)
            matches[mat.id] = MatchResult(
                material_id=mat.id,
                reasons=reasons,
                matched_files=matched_paths,
                snippets=snippets,
                evidence_fingerprint=fp,
                matched_by_link=False,
            )

    # 第二轮：物料联动（不动点迭代，支持多级联动且天然防环）
    mat_by_id = ruleset.by_id()
    for _ in range(len(ruleset.materials)):
        changed = False
        for mat in ruleset.materials:
            if not mat.enabled or not mat.when.linked_materials:
                continue
            linked_hits = [lid for lid in mat.when.linked_materials if lid in matches]
            if not linked_hits:
                continue
            if mat.id in matches:
                continue
            link_names = [mat_by_id[lid].name for lid in linked_hits if lid in mat_by_id]
            merged_files: list[str] = []
            merged_snippets: list[EvidenceSnippet] = []
            for lid in linked_hits:
                merged_files.extend(matches[lid].matched_files)
                merged_snippets.extend(matches[lid].snippets)
            merged_files = _dedup_keep_order(merged_files)
            ev_files = [by_path[p] for p in merged_files if p in by_path]
            fp = _compute_fingerprint(mat.id, ev_files, is_always_only=False, diff=diff)
            matches[mat.id] = MatchResult(
                material_id=mat.id,
                reasons=[f"由关联物料触发：{'、'.join(link_names)}"],
                matched_files=merged_files,
                snippets=merged_snippets[:MAX_EVIDENCE_SNIPPETS],
                evidence_fingerprint=fp,
                matched_by_link=True,
            )
            changed = True
        if not changed:
            break

    return matches
