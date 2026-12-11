"""知识库: 审查项清单(review-checklist.json)与技术踩坑(tech-pitfalls.json)。

生效清单 = 技能目录的基线种子 + 用户级目录里已批准合并的条目(id 相同时基线优先)。
两个文件都是运行提示词的素材, 所以:
    - 加载时严格校验(必填字段、类别枚举、id 格式、禁用词), 坏文件直接报错不静默跳过;
    - 运行中新写的条目一律先标 proposed, 本轮照用, 用户收尾批准后才由 merge_learned
      写进用户级目录(幂等: 同 id 覆盖)。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import config
from .words import BANNED_HINT, scan_banned

LIST_KEY = {"checklist": "items", "pitfalls": "pitfalls"}
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
_MAX_TEXT = {"id": 60, "title": 120, "category": 40, "source": 600, "statement": 2000,
             "pitfall": 2000, "versions": 160}
_MAX_LIST_ITEMS = 12
_MAX_ITEM_CHARS = 800
PITFALL_CHECK_RANGE = (3, 6)     # 踩坑项的「逐条排查」条数(references/submissions.md 同此)


class KnowledgeError(Exception):
    """知识库文件不可用(缺失/损坏/不合形状)。"""


# --------------------------------------------------------------------------- #
# 归一与校验
# --------------------------------------------------------------------------- #
def norm_tech(name: object) -> str:
    """技术名归一: 小写, 空白与下划线折成连字符。"""
    return re.sub(r"[\s_]+", "-", str(name or "").strip().lower())


def _text(entry: dict, key: str, where: str, errors: list, required: bool = True) -> None:
    value = entry.get(key)
    if value is None or value == "":
        if required:
            errors.append(f"{where}.{key} 必须是非空字符串")
        return
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}.{key} 必须是非空字符串")
    elif len(value) > _MAX_TEXT[key]:
        errors.append(f"{where}.{key} 长度超上限 {_MAX_TEXT[key]}")


def _str_list(entry: dict, key: str, where: str, errors: list) -> None:
    value = entry.get(key)
    if not isinstance(value, list) or not value:
        errors.append(f"{where}.{key} 必须是非空数组")
        return
    if len(value) > _MAX_LIST_ITEMS:
        errors.append(f"{where}.{key} 条数超上限 {_MAX_LIST_ITEMS}")
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{where}.{key}[{i}] 必须是非空字符串")
        elif len(item) > _MAX_ITEM_CHARS:
            errors.append(f"{where}.{key}[{i}] 长度超上限 {_MAX_ITEM_CHARS}")


def validate_entry(kind: str, entry: object, where: str) -> list:
    """单条审查项/踩坑项校验; 返回错误列表(空 = 通过)。"""
    if not isinstance(entry, dict):
        return [f"{where}: 必须是对象"]
    errors: list = []
    identifier = entry.get("id")
    if not isinstance(identifier, str) or not _ID_RE.match(identifier):
        errors.append(f"{where}.id 必须是小写字母数字加连字符、2-49 位(得到 {identifier!r})")
    _text(entry, "title", where, errors)
    _text(entry, "category", where, errors)
    if entry.get("category") not in config.CATEGORY_KEYS:
        errors.append(f"{where}.category 必须是 {'/'.join(config.CATEGORY_KEYS)} 之一")
    _text(entry, "source", where, errors)
    if kind == "checklist":
        _text(entry, "statement", where, errors)
        _str_list(entry, "how", where, errors)
    else:
        _text(entry, "pitfall", where, errors)
        _str_list(entry, "check", where, errors)
        count = len(entry["check"]) if isinstance(entry.get("check"), list) else 0
        if count and not PITFALL_CHECK_RANGE[0] <= count <= PITFALL_CHECK_RANGE[1]:
            errors.append(f"{where}.check 要 {PITFALL_CHECK_RANGE[0]} 到 {PITFALL_CHECK_RANGE[1]} 条"
                          f"(收到 {count} 条)")
        tech = entry.get("tech")
        if not isinstance(tech, list) or not tech:
            errors.append(f"{where}.tech 必须是非空数组(技术名与别名)")
        else:
            for i, item in enumerate(tech):
                if not isinstance(item, str) or not norm_tech(item):
                    errors.append(f"{where}.tech[{i}] 必须是非空字符串")
        _text(entry, "versions", where, errors, required=False)
    errors.extend(f"{path}(含禁用词)" for path in scan_banned(entry, where))
    if any("含禁用词" in error for error in errors):
        errors.append(f"{where} —— {BANNED_HINT}")
    return errors


def validate_file(kind: str, data: object, where: str) -> list:
    """整份知识文件校验: {version, <items|pitfalls>: [...]}, id 不得重复。"""
    key = LIST_KEY[kind]
    if not isinstance(data, dict):
        return [f"{where}: 必须是 JSON 对象"]
    errors: list = []
    if not isinstance(data.get("version"), int) or isinstance(data.get("version"), bool):
        errors.append(f"{where}.version 必须是整数")
    entries = data.get(key)
    if not isinstance(entries, list):
        return errors + [f"{where}.{key} 必须是数组"]
    seen: dict = {}
    for i, entry in enumerate(entries):
        errors.extend(validate_entry(kind, entry, f"{where}.{key}[{i}]"))
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            if entry["id"] in seen:
                errors.append(f"{where}.{key}[{i}].id 重复: {entry['id']}(首见于第 {seen[entry['id']]} 条)")
            else:
                seen[entry["id"]] = i
    return errors


def _read_validated(path: Path, kind: str) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))     # 用户级文件是手编的: 容忍 BOM
    except FileNotFoundError:
        raise KnowledgeError(f"知识库文件缺失: {path}")
    except (OSError, ValueError) as exc:
        raise KnowledgeError(f"知识库文件读取失败: {path} ({exc})")
    errors = validate_file(kind, data, str(path))
    if errors:
        raise KnowledgeError("知识库文件不合形状(未加载):\n" + "\n".join(f"- {e}" for e in errors[:20]))
    return data[LIST_KEY[kind]]


def sha_of(entries: list) -> str:
    """生效清单的指纹(报告里印出, 两次运行可比)。"""
    ordered = sorted(entries, key=lambda e: e.get("id", ""))
    digest = hashlib.sha256()
    for entry in ordered:
        digest.update(json.dumps(entry, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:16]


# --------------------------------------------------------------------------- #
# 加载与选择
# --------------------------------------------------------------------------- #
def baseline_path(kind: str) -> Path:
    return config.SKILL_ROOT / config.KNOWLEDGE_SUBDIR / config.KNOWLEDGE_FILES[kind]


def learned_path(kind: str) -> Path:
    from .state import knowledge_home
    return knowledge_home() / config.KNOWLEDGE_FILES[kind]


def load_effective(kind: str) -> dict:
    """基线 + 已学条目; 返回 {entries, sha, baseline, learned, collisions}。"""
    entries = list(_read_validated(baseline_path(kind), kind))
    baseline_ids = {entry["id"] for entry in entries}
    learned = 0
    collisions = 0
    path = learned_path(kind)
    if path.is_file():
        for entry in _read_validated(path, kind):
            if entry["id"] in baseline_ids:
                collisions += 1          # 基线优先: 同 id 的已学条目不生效
                continue
            entries.append(entry)
            learned += 1
    return {"entries": entries, "sha": sha_of(entries), "baseline": len(baseline_ids),
            "learned": learned, "collisions": collisions}


def tech_keys(entry: dict) -> set:
    return {norm_tech(item) for item in entry.get("tech") or []}


def item_keys(item: dict) -> set:
    """stack 条目的技术键(名字 + 别名)。"""
    keys = {norm_tech(item.get("name"))}
    for alias in item.get("aliases") or []:
        keys.add(norm_tech(alias))
    keys.discard("")
    return keys


def known_tech_keys(pitfalls: list) -> list:
    """知识库里出现过的全部技术键(给 stack 那一步对齐命名用)。"""
    keys: set = set()
    for entry in pitfalls:
        keys |= tech_keys(entry)
    return sorted(keys)


def select_pitfalls(pitfalls: list, used_items: list) -> tuple:
    """按技术键匹配 → (选中的踩坑项, 没有任何条目覆盖的 used 技术)。"""
    all_keys: set = set()
    for entry in pitfalls:
        all_keys |= tech_keys(entry)
    selected = []
    uncovered = []
    covered: set = set()
    for item in used_items:
        keys = item_keys(item)
        if keys & all_keys:
            covered |= keys
        else:
            uncovered.append(item)
    for entry in pitfalls:
        if tech_keys(entry) & covered:
            selected.append(entry)
    return selected, uncovered


# --------------------------------------------------------------------------- #
# 合并(用户批准后)
# --------------------------------------------------------------------------- #
def merge_learned(kind: str, entries: list, origin: dict) -> Path:
    """把批准的条目并进用户级知识文件(同 id 覆盖), 返回文件路径。

    这个文件由所有仓库的运行共用, 各场运行目录上的锁管不到它: 读-改-写全程持有它自己的
    文件锁, 并行收尾的两场才不会互相覆盖。
    """
    from .state import file_locked
    path = learned_path(kind)
    with file_locked(path.with_name(path.name + ".lock")):
        existing = []
        if path.is_file():
            existing = list(_read_validated(path, kind))
        by_id = {entry["id"]: entry for entry in existing}
        for entry in entries:
            errors = validate_entry(kind, entry, "待合并条目")
            if errors:
                raise KnowledgeError("待合并条目不合形状:\n" + "\n".join(f"- {e}" for e in errors[:10]))
            merged = dict(entry)
            merged["origin"] = dict(origin)
            by_id[entry["id"]] = merged
        ordered = sorted(by_id.values(), key=lambda e: e["id"])
        tmp = path.with_name(path.name + ".tmp")
        payload = {"version": 1, LIST_KEY[kind]: ordered}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    return path
