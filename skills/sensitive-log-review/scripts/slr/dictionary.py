"""分层词典 + 驼峰/下划线分词 + 词边界 JR/T 0171 规则匹配。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
DICTIONARY_DIR = SCRIPTS_DIR / "dictionary"
RULES_DIR = SCRIPTS_DIR / "rules"

CORE_FILE = DICTIONARY_DIR / "sensitive-core.txt"
EXTENDED_FILE = DICTIONARY_DIR / "sensitive-extended.txt"
BLACKLIST_FILE = DICTIONARY_DIR / "sensitive-words.blacklist"
WHITELIST_FILE = DICTIONARY_DIR / "sensitive-words.whitelist"
EN_US_DICT_FILE = DICTIONARY_DIR / "en_US-large.txt"
EN_US_WHITELIST_FILE = DICTIONARY_DIR / "en_US.whitelist"
FIELD_RULES_FILE = RULES_DIR / "sensitive-field-rules.json"

_DIGIT_SPLIT_RE = re.compile(r"(\d+)")
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z])([A-Z])")
_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")

# 元数据后缀：用于降低非敏感状态/计数/类型/关联 ID/Spring Bean 字段的误报
METADATA_SUFFIXES = frozenset({
    "id", "ids", "type", "status", "state", "count", "cnt", "times", "num",
    "flag", "enabled", "disabled", "expire", "expired", "seconds", "millis",
    "timeout", "ttl", "time", "date", "at", "path", "url", "uri", "dir",
    "mode", "level", "length", "len", "size", "limit", "max", "min",
    "prefix", "suffix", "format", "pattern", "version", "ver", "yin",
    "alias", "name", "names", "rule", "group", "category", "sort", "index",
    "service", "mapper", "dao", "filter", "handler", "manager", "client",
    "config", "factory", "provider", "adapter", "top", "pinned",
})


def has_metadata_suffix(words: list[str]) -> bool:
    return len(words) >= 2 and words[-1] in METADATA_SUFFIXES


def split_field_name(name: str) -> list[str]:
    """驼峰/下划线/数字拆分，返回小写词元列表。"""
    if not name:
        return []
    words: list[str] = []
    for part in name.split("_"):
        if not part:
            continue
        for seg in _DIGIT_SPLIT_RE.split(part):
            if not seg or seg.isdigit():
                continue
            camel = _CAMEL_LOWER_UPPER_RE.sub(r"\1 \2", seg)
            camel = _CAMEL_ACRONYM_RE.sub(r"\1 \2", camel)
            words.extend(w.lower() for w in camel.split() if w)
    return words


def load_word_set(path: Path) -> frozenset[str]:
    if not path.is_file():
        return frozenset()
    words: set[str] = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        w = line.strip()
        if w and not w.startswith("#"):
            words.add(w.lower())
    return frozenset(words)


@dataclass(frozen=True)
class FieldRule:
    id: str
    category: str
    level: str          # C3 | C2
    severity: str       # P0 | P1
    tokens: frozenset[str]
    token_pairs: tuple[tuple[str, str], ...]
    comment_keywords: tuple[str, ...]
    reason: str

    def match_identifier(self, ident: str, words: list[str]) -> str | None:
        """按词边界匹配标识符：单 token 精确命中或相邻词对命中（避免 interfaceName→face）。"""
        joined = "".join(words)
        if joined in self.tokens:
            return joined
        word_set = set(words)
        for tok in self.tokens:
            if tok in word_set:
                return tok
        for a, b in self.token_pairs:
            for i in range(len(words) - 1):
                if words[i] == a and words[i + 1] == b:
                    return f"{a}_{b}"
        return None

    def match_comment(self, comment: str) -> str | None:
        if not comment:
            return None
        lower = comment.lower()
        for kw in self.comment_keywords:
            if kw.lower() in lower:
                return kw
        return None


@dataclass
class SensitiveCatalog:
    core: frozenset[str] = field(default_factory=frozenset)
    extended: frozenset[str] = field(default_factory=frozenset)
    blacklist: frozenset[str] = field(default_factory=frozenset)
    whitelist: frozenset[str] = field(default_factory=frozenset)
    en_us: frozenset[str] = field(default_factory=frozenset)
    en_us_whitelist: frozenset[str] = field(default_factory=frozenset)
    field_rules: tuple[FieldRule, ...] = ()

    def is_whitelisted(self, ident: str) -> bool:
        return bool(ident) and ident.lower() in self.whitelist

    def match_field_rule(self, ident: str, words: list[str] | None = None) -> tuple[FieldRule, str] | None:
        if self.is_whitelisted(ident):
            return None
        toks = words if words is not None else split_field_name(ident)
        if not toks:
            return None
        for rule in self.field_rules:
            hit = rule.match_identifier(ident, toks)
            if hit:
                return rule, hit
        return None

    def match_comment_rule(self, comment: str) -> tuple[FieldRule, str] | None:
        if not comment:
            return None
        for rule in self.field_rules:
            hit = rule.match_comment(comment)
            if hit:
                return rule, hit
        return None

    def classify_identifier(self, ident: str) -> tuple[str, str, FieldRule | None] | None:
        """统一标识符敏感判定：whitelist > field_rules/blacklist/core > extended。

        Returns:
            (level, hit_word, matched_rule) | None
            level in ("high", "low")
        """
        if not ident or self.is_whitelisted(ident):
            return None
        words = split_field_name(ident)
        if not words:
            return None
        ident_lower = ident.lower()

        rule_match = self.match_field_rule(ident, words)
        if rule_match is not None:
            rule, hit = rule_match
            # 非整词精确命中且末尾为独立元数据后缀（非命中词元本身，如 apiKeyId / mobileType / pinMaxCount）时降为低置信
            hit_tail = hit.rsplit("_", 1)[-1]
            if (
                len(words) >= 2
                and has_metadata_suffix(words)
                and "".join(words) not in rule.tokens
                and words[-1] != hit_tail
            ):
                return "low", hit, None
            return "high", hit, rule

        if ident_lower in self.blacklist:
            return "high", ident_lower, None
        if has_metadata_suffix(words):
            return None
        for w in words:
            if w in self.blacklist:
                return "high", w, None
        for w in words:
            if w in self.core:
                # 泛用词如 balance 仅在非技术复合词（如 loadBalance）时视为高敏
                if w == "balance" and "load" in words:
                    return None
                return "high", w, None
        for w in words:
            if w in self.extended:
                return "low", w, None
        return None

    def is_qualified_name(self, ident: str) -> bool:
        if not self.en_us:
            return True
        words = split_field_name(ident)
        if not words:
            return False
        return all(w in self.en_us or w in self.en_us_whitelist for w in words)


def load_field_rules(path: Path = FIELD_RULES_FILE) -> tuple[FieldRule, ...]:
    raw: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    rules: list[FieldRule] = []
    for item in raw:
        rules.append(
            FieldRule(
                id=item["id"],
                category=item["category"],
                level=item["level"],
                severity=item.get("severity", "P1"),
                tokens=frozenset(t.lower() for t in item.get("tokens", [])),
                token_pairs=tuple((a.lower(), b.lower()) for a, b in item.get("token_pairs", [])),
                comment_keywords=tuple(item.get("comment_keywords", [])),
                reason=item["reason"],
            )
        )
    return tuple(rules)


def load_catalog(
    rules_path: Path = FIELD_RULES_FILE,
    *,
    extra_whitelist: set[str] | None = None,
    extra_blacklist: set[str] | None = None,
    extra_en_us_whitelist: set[str] | None = None,
) -> SensitiveCatalog:
    wl = load_word_set(WHITELIST_FILE)
    bl = load_word_set(BLACKLIST_FILE)
    en_wl = load_word_set(EN_US_WHITELIST_FILE)
    if extra_whitelist:
        wl = wl | frozenset(w.strip().lower() for w in extra_whitelist if w.strip())
    if extra_blacklist:
        bl = bl | frozenset(w.strip().lower() for w in extra_blacklist if w.strip())
    if extra_en_us_whitelist:
        en_wl = en_wl | frozenset(w.strip().lower() for w in extra_en_us_whitelist if w.strip())
    return SensitiveCatalog(
        core=load_word_set(CORE_FILE),
        extended=load_word_set(EXTENDED_FILE),
        blacklist=bl,
        whitelist=wl,
        en_us=load_word_set(EN_US_DICT_FILE),
        en_us_whitelist=en_wl,
        field_rules=load_field_rules(rules_path),
    )
