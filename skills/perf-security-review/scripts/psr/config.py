"""规则集与项目覆盖配置（default-rules.json + <repo>/.psr.json / --config）加载与严格校验。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from psr.models import VALID_CATEGORIES, VALID_CONFIDENCES, VALID_SEVERITIES

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
RULES_DIR = SCRIPTS_DIR / "rules"
DEFAULT_RULES_FILE = RULES_DIR / "default-rules.json"
REVIEW_RUBRIC_FILE = RULES_DIR / "review-rubric.md"
PROJECT_CONFIG_NAME = ".psr.json"

_ALLOWED_PROJECT_KEYS = frozenset({
    "exclude_paths",
    "disable_rules",
    "severity_overrides",
    "auth_annotations",
    "public_path_patterns",
    "db_receivers",
    "rpc_receivers",
    "mq_receivers",
    "secret_whitelist",
    "allow_order_by_dollar",
    "include_tests",
})


@dataclass
class RuleSpec:
    rule_id: str
    category: str
    severity: str
    confidence: str
    title: str
    fix_hint: str
    enabled: bool = True


@dataclass
class ReviewConfig:
    rules: dict[str, RuleSpec] = field(default_factory=dict)
    db_receiver_suffixes: tuple[str, ...] = ()
    db_receiver_names: frozenset[str] = field(default_factory=frozenset)
    rpc_receiver_suffixes: tuple[str, ...] = ()
    rpc_receiver_names: frozenset[str] = field(default_factory=frozenset)
    mq_receiver_names: frozenset[str] = field(default_factory=frozenset)
    batch_method_markers: frozenset[str] = field(default_factory=frozenset)
    duplicate_read_prefixes: tuple[str, ...] = ()
    duplicate_write_prefixes: tuple[str, ...] = ()
    duplicate_receiver_suffixes: tuple[str, ...] = ()
    duplicate_static_receivers: frozenset[str] = field(default_factory=frozenset)
    auth_annotations: frozenset[str] = field(default_factory=frozenset)
    public_path_patterns: tuple[str, ...] = ()
    secret_placeholder_markers: tuple[str, ...] = ()
    secret_whitelist: frozenset[str] = field(default_factory=frozenset)
    exclude_paths: tuple[str, ...] = ()
    allow_order_by_dollar: bool = False
    include_tests: bool | None = None

    def rule(self, rule_id: str) -> RuleSpec:
        return self.rules[rule_id]

    def is_enabled(self, rule_id: str) -> bool:
        spec = self.rules.get(rule_id)
        return spec is not None and spec.enabled

    def effective_severity(self, rule_id: str, fallback: str | None = None) -> str:
        spec = self.rules[rule_id]
        return fallback if fallback is not None else spec.severity


def _as_str_list(raw: Any, field_name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError(f"配置项 {field_name} 必须为字符串数组")
    return [x.strip() for x in raw if x.strip()]


def load_default_rules(path: Path = DEFAULT_RULES_FILE) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"内置规则文件不存在: {path}")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), dict) or not raw["rules"]:
        raise ValueError(f"内置规则文件格式非法（缺少非空 rules 对象）: {path}")
    for rid, item in raw["rules"].items():
        if not isinstance(item, dict):
            raise ValueError(f"规则 {rid} 定义必须为对象")
        cat = str(item.get("category", "")).lower()
        sev = str(item.get("severity", "")).upper()
        conf = str(item.get("confidence", "")).lower()
        if cat not in VALID_CATEGORIES:
            raise ValueError(f"规则 {rid} category 非法: {cat!r}")
        if sev not in VALID_SEVERITIES:
            raise ValueError(f"规则 {rid} severity 非法: {sev!r}")
        if conf not in VALID_CONFIDENCES:
            raise ValueError(f"规则 {rid} confidence 非法: {conf!r}")
    return raw


def load_project_config(repo: Path, config_path: Path | None = None) -> dict[str, Any]:
    target = config_path if config_path is not None else repo / PROJECT_CONFIG_NAME
    if not target.is_file():
        if config_path is not None:
            raise FileNotFoundError(f"指定的配置文件不存在: {config_path}")
        return {}
    data = json.loads(target.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"项目配置文件格式非法（需为 JSON 对象）: {target}")
    unknown = sorted(set(data.keys()) - _ALLOWED_PROJECT_KEYS)
    if unknown:
        raise ValueError(f"项目配置包含未知字段: {', '.join(unknown)}")
    return data


def build_config(
    repo: Path | None = None,
    config_path: Path | None = None,
    *,
    rules_path: Path = DEFAULT_RULES_FILE,
) -> ReviewConfig:
    base = load_default_rules(rules_path)
    proj = load_project_config(repo, config_path) if repo is not None else {}

    rules: dict[str, RuleSpec] = {}
    for rid, item in base["rules"].items():
        rules[rid] = RuleSpec(
            rule_id=rid,
            category=str(item["category"]).lower(),
            severity=str(item["severity"]).upper(),
            confidence=str(item["confidence"]).lower(),
            title=str(item.get("title", rid)),
            fix_hint=str(item.get("fix_hint", "")),
            enabled=True,
        )

    disabled = _as_str_list(proj.get("disable_rules"), "disable_rules")
    for rid in disabled:
        if rid not in rules:
            raise ValueError(f"disable_rules 包含未知规则 ID: {rid}")
        rules[rid].enabled = False

    overrides = proj.get("severity_overrides") or {}
    if not isinstance(overrides, dict):
        raise ValueError("配置项 severity_overrides 必须为 JSON 对象")
    for rid, sev_raw in overrides.items():
        if rid not in rules:
            raise ValueError(f"severity_overrides 包含未知规则 ID: {rid}")
        sev = str(sev_raw).strip().upper()
        if sev not in VALID_SEVERITIES:
            raise ValueError(f"severity_overrides[{rid}] 非法级别: {sev_raw!r}（仅支持 P0/P1/P2）")
        rules[rid].severity = sev

    db_names = set(_as_str_list(base.get("db_receiver_names"), "db_receiver_names"))
    db_names.update(_as_str_list(proj.get("db_receivers"), "db_receivers"))

    rpc_names = set(_as_str_list(base.get("rpc_receiver_names"), "rpc_receiver_names"))
    rpc_names.update(_as_str_list(proj.get("rpc_receivers"), "rpc_receivers"))

    mq_names = set(_as_str_list(base.get("mq_receiver_names"), "mq_receiver_names"))
    mq_names.update(_as_str_list(proj.get("mq_receivers"), "mq_receivers"))

    auth_annots = set(_as_str_list(base.get("auth_annotations"), "auth_annotations"))
    auth_annots.update(_as_str_list(proj.get("auth_annotations"), "auth_annotations"))

    public_paths = list(_as_str_list(base.get("public_path_patterns"), "public_path_patterns"))
    public_paths.extend(_as_str_list(proj.get("public_path_patterns"), "public_path_patterns"))

    secret_wl = frozenset(s.lower() for s in _as_str_list(proj.get("secret_whitelist"), "secret_whitelist"))
    exclude_paths = tuple(_as_str_list(proj.get("exclude_paths"), "exclude_paths"))

    if "allow_order_by_dollar" in proj:
        raw_allow = proj["allow_order_by_dollar"]
        if not isinstance(raw_allow, bool):
            raise ValueError("配置项 allow_order_by_dollar 必须为布尔值")
        allow_order_by = raw_allow
    else:
        allow_order_by = bool(base.get("allow_order_by_dollar", False))
    inc_tests = proj.get("include_tests")
    if inc_tests is not None and not isinstance(inc_tests, bool):
        raise ValueError("配置项 include_tests 必须为布尔值")

    return ReviewConfig(
        rules=rules,
        db_receiver_suffixes=tuple(_as_str_list(base.get("db_receiver_suffixes"), "db_receiver_suffixes")),
        db_receiver_names=frozenset(db_names),
        rpc_receiver_suffixes=tuple(_as_str_list(base.get("rpc_receiver_suffixes"), "rpc_receiver_suffixes")),
        rpc_receiver_names=frozenset(rpc_names),
        mq_receiver_names=frozenset(mq_names),
        batch_method_markers=frozenset(s.lower() for s in _as_str_list(base.get("batch_method_markers"), "batch_method_markers")),
        duplicate_read_prefixes=tuple(_as_str_list(base.get("duplicate_read_prefixes"), "duplicate_read_prefixes")),
        duplicate_write_prefixes=tuple(_as_str_list(base.get("duplicate_write_prefixes"), "duplicate_write_prefixes")),
        duplicate_receiver_suffixes=tuple(_as_str_list(base.get("duplicate_receiver_suffixes"), "duplicate_receiver_suffixes")),
        duplicate_static_receivers=frozenset(_as_str_list(base.get("duplicate_static_receivers"), "duplicate_static_receivers")),
        auth_annotations=frozenset(auth_annots),
        public_path_patterns=tuple(public_paths),
        secret_placeholder_markers=tuple(s.lower() for s in _as_str_list(base.get("secret_placeholder_markers"), "secret_placeholder_markers")),
        secret_whitelist=secret_wl,
        exclude_paths=exclude_paths,
        allow_order_by_dollar=allow_order_by,
        include_tests=inc_tests,
    )


def has_severity_override(proj_raw: dict[str, Any], rule_id: str) -> bool:
    overrides = proj_raw.get("severity_overrides")
    return isinstance(overrides, dict) and rule_id in overrides


def compile_path_pattern_check(patterns: tuple[str, ...]) -> list[re.Pattern[str]]:
    """供 doctor 校验配置中的简单通配/前缀模式。"""
    compiled: list[re.Pattern[str]] = []
    for p in patterns:
        compiled.append(re.compile(re.escape(p), re.IGNORECASE))
    return compiled
