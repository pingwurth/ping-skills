"""POJO @ToString 注解与安全替代写法检查（类作用域隔离 + 驼峰拆分 + record + onlyExplicitlyIncluded）。"""

from __future__ import annotations

import re

from slr.dictionary import SensitiveCatalog
from slr.java_parser import JavaClassInfo
from slr.models import Finding, extract_snippet, make_finding_id

_TOSTRING_RE = re.compile(r"@(?:\w+\.)*ToString\b")
_OF_RE = re.compile(r"\bof\s*=\s*\{([^}]*)\}")
_OF_SINGLE_RE = re.compile(r'\bof\s*=\s*(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z_$][\w$.]*))')
_EXCLUDE_RE = re.compile(r"\bexclude\s*=\s*\{([^}]*)\}")
_EXCLUDE_SINGLE_RE = re.compile(r'\bexclude\s*=\s*(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z_$][\w$.]*))')
_ONLY_EXPLICIT_RE = re.compile(r"\bonlyExplicitlyIncluded\s*=\s*true\b")
_FIELD_ITEM_RE = re.compile(r'"([^"]+)"|\'([^\']+)\'|([A-Za-z_$][\w$.]*)')


def _extract_attr_fields(annotation: str, multi_re: re.Pattern, single_re: re.Pattern) -> list[str]:
    m = multi_re.search(annotation)
    if m:
        return [g1 or g2 or g3 for g1, g2, g3 in _FIELD_ITEM_RE.findall(m.group(1))]
    m2 = single_re.search(annotation)
    if m2:
        val = m2.group(1) or m2.group(2) or m2.group(3)
        return [val] if val else []
    return []


def _check_exposed_fields(
    rel_file: str,
    source_lines: list[str],
    cls: JavaClassInfo,
    exposed_fields: list[str],
    catalog: SensitiveCatalog,
    cls_sensitive: set[str],
    evidence: str,
    label: str,
) -> list[Finding]:
    findings: list[Finding] = []
    for fname in exposed_fields:
        simple = fname.rsplit(".", 1)[-1]
        in_cls_sens = fname in cls_sensitive or simple in cls_sensitive
        res = catalog.classify_identifier(simple)
        if not in_cls_sens and (res is None or res[0] != "high"):
            continue
        if res is not None and res[0] == "high":
            _, hit, rule = res
            sev = "P0" if (rule and rule.level == "C3") else "P1"
            data_level = rule.level if rule else "C2"
            data_cat = rule.category if rule else "敏感字段"
            hit_desc = f"命中 `{hit}`"
            conf = "high"
        else:
            # 仅凭注释识别的敏感字段：与 field_scan 一致，置信度 medium、严重度封顶 P1（避免误伤阻断）
            field = next((f for f in cls.fields if f.name == simple), None)
            match = catalog.match_comment_rule(field.comment) if field is not None else None
            rule = match[0] if match else None
            sev = "P1" if rule is None or rule.severity == "P0" else rule.severity
            data_level = rule.level if rule is not None else "C2"
            data_cat = rule.category if rule is not None else "注释识别敏感字段"
            hit_desc = "已被注释初筛识别为敏感字段"
            conf = "medium"
        findings.append(
            Finding(
                id=make_finding_id("TOSTRING_SENSITIVE_FIELD", rel_file, cls.line, f"{cls.name}.{fname}"),
                rule_id="TOSTRING_SENSITIVE_FIELD",
                category="tostring",
                severity=sev,
                data_level=data_level,
                data_category=data_cat,
                confidence=conf,
                file=rel_file,
                line=cls.line,
                end_line=cls.line,
                symbol=f"{cls.name}.{fname}",
                reason=f"`{label}` 白名单包含敏感字段 `{fname}`（{hit_desc}），对象打印时将明文泄露",
                fix_suggestion=f"从 `{label}` 中移除 `{fname}`。",
                snippet=extract_snippet(source_lines, cls.line, cls.line),
                evidence=evidence,
            )
        )
    return findings


_MANUAL_MASK_RE = re.compile(
    r"\b(?:(?:MaskUtil|MaskUtils|DesensitizeUtil|DesensitizeUtils|DesensitizedUtil|DesensitizedUtils"
    r"|SensitiveUtil|DataMasker|PrivacyUtil|EncryptUtil|CipherUtil|DigestUtils|SecureUtil|CryptoUtil)\s*\.\s*"
    r"(?!(?:decrypt|unmask|decode|unescape|reveal)\b)\w+|StringUtils\s*\.\s*overlay"
    r"|(?:mask|desensitize|desensitise|redact|anonymize|obfuscate|hide|encrypt|digest|hash|md5|sha1|sha256|sha512|hmac)\w*)\s*\(",
    re.IGNORECASE,
)
_MANUAL_SAFE_CALL_RE = re.compile(
    r"\b[\w.]+\s*\.\s*(?:length|size|isEmpty|isBlank)\s*\(\s*\)"
    r"|\b[\w.]+\s*(?:==|!=)\s*null\b|\bnull\s*(?:==|!=)\s*[\w.]+\b"
)


def _strip_balanced_mask_calls(body: str) -> str:
    out = body
    while True:
        m = _MANUAL_MASK_RE.search(out)
        if not m:
            break
        start = m.start()
        open_p = m.end() - 1
        depth = 0
        end = len(out)
        for i in range(open_p, len(out)):
            if out[i] == "(":
                depth += 1
            elif out[i] == ")":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        out = out[:start] + " " + out[end:]
    return _MANUAL_SAFE_CALL_RE.sub(" ", out)


def _check_manual_tostring_body(
    rel_file: str,
    source_lines: list[str],
    cls: JavaClassInfo,
    catalog: SensitiveCatalog,
    cls_sensitive: set[str],
) -> list[Finding]:
    """检查手写 toString() 方法体是否直接拼接了本类未脱敏敏感字段。"""
    if not cls.manual_tostring_body or not cls_sensitive:
        return []
    cleaned = _strip_balanced_mask_calls(cls.manual_tostring_body)
    leaked: list[str] = []
    for fname in sorted(cls_sensitive):
        # 匹配直接引用字段名（this.pwd / pwd）或对应 getter（getPwd()）
        getter = "get" + fname[0].upper() + fname[1:] if fname else ""
        if re.search(rf"\b{re.escape(fname)}\b", cleaned) or (getter and re.search(rf"\b{re.escape(getter)}\s*\(", cleaned)):
            leaked.append(fname)
    if not leaked:
        return []
    return _check_exposed_fields(
        rel_file, source_lines, cls, leaked, catalog, cls_sensitive,
        "manual toString()", "手写 toString()",
    )


def scan_tostring(
    rel_file: str,
    source_lines: list[str],
    classes: list[JavaClassInfo],
    catalog: SensitiveCatalog,
    sensitive_by_class: dict[str, set[str]],
    added_lines: set[int] | None = None,
) -> list[Finding]:
    """检查 POJO 类/record 的 @ToString 合规性，识别手写 toString() 泄露与安全白名单写法。"""
    findings: list[Finding] = []

    for cls in classes:
        if cls.kind in ("interface", "enum") or cls.is_spring_bean_only:
            continue
        if added_lines is not None:
            cls_end = cls.end_line if cls.end_line >= cls.line else cls.line
            cls_start = max(1, cls.line - len(cls.annotations) - 1)
            if not any(cls_start <= ln <= cls_end for ln in added_lines):
                continue

        cls_sensitive = sensitive_by_class.get(cls.name, set())

        if cls.has_manual_tostring:
            findings.extend(_check_manual_tostring_body(rel_file, source_lines, cls, catalog, cls_sensitive))
            continue

        # record 默认 toString() 会输出全部组件：仅当含敏感字段时告警
        if cls.kind == "record":
            if cls_sensitive:
                findings.append(
                    Finding(
                        id=make_finding_id("TOSTRING_MISSING", rel_file, cls.line, cls.name),
                        rule_id="TOSTRING_MISSING",
                        category="tostring",
                        severity="P1",
                        data_level="C2",
                        data_category="敏感 record 暴露风险",
                        confidence="high",
                        file=rel_file,
                        line=cls.line,
                        end_line=cls.line,
                        symbol=cls.name,
                        reason=f"record `{cls.name}` 默认 toString() 会明文输出全部组件（含敏感字段: {', '.join(sorted(cls_sensitive))}）",
                        fix_suggestion=f"在 record `{cls.name}` 中手动重写 `public String toString()`，仅输出非敏感组件。",
                        snippet=extract_snippet(source_lines, cls.line, cls.line),
                        evidence=f"record {cls.name}",
                    )
                )
            continue

        # 未标注 @Data/@Value/@ToString 的普通类继承 Object.toString()（仅输出类名@哈希），不泄露字段
        if not cls.generates_tostring:
            continue

        excluded_on_fields = {f.name for f in cls.fields if not f.is_static and f.has_tostring_exclude}
        included_on_fields = [f.name for f in cls.fields if not f.is_static and f.has_tostring_include]

        tostring_annot = next((a for a in cls.annotations if _TOSTRING_RE.match(a)), None)
        if tostring_annot is not None:
            # 1. @ToString(onlyExplicitlyIncluded = true)
            if _ONLY_EXPLICIT_RE.search(tostring_annot):
                findings.extend(
                    _check_exposed_fields(
                        rel_file, source_lines, cls, included_on_fields, catalog, cls_sensitive,
                        tostring_annot, "@ToString.Include",
                    )
                )
                continue

            # 2. @ToString(of = {...})
            of_fields = _extract_attr_fields(tostring_annot, _OF_RE, _OF_SINGLE_RE)
            if of_fields:
                findings.extend(
                    _check_exposed_fields(
                        rel_file, source_lines, cls, of_fields, catalog, cls_sensitive,
                        tostring_annot, "@ToString(of = ...)",
                    )
                )
                continue

            # 3. @ToString(exclude = {...}) + 字段级 @ToString.Exclude
            exclude_fields = set(_extract_attr_fields(tostring_annot, _EXCLUDE_RE, _EXCLUDE_SINGLE_RE))
            covered = exclude_fields | excluded_on_fields
            if cls_sensitive and cls_sensitive.issubset(covered):
                continue

            reason = (
                "`@ToString` 未指定 `of = {...}` 白名单，且未排除全部敏感字段"
                if cls_sensitive
                else "`@ToString` 未指定 `of = {...}` 白名单"
            )
        else:
            if cls_sensitive and cls_sensitive.issubset(excluded_on_fields):
                continue
            reason = "`@Data`/`@Value` 默认生成的 `toString()` 会输出全部字段，缺少 `@ToString(of = {...})` 白名单或 `@ToString.Exclude`"

        sev = "P1" if cls_sensitive else "P2"
        conf = "high" if cls_sensitive else "medium"
        safe_fields = [f.name for f in cls.fields if not f.is_static and f.name not in cls_sensitive][:4]
        if safe_fields:
            of_example = ", ".join(f'"{n}"' for n in safe_fields)
            fix = f"在类 `{cls.name}` 上添加 `@ToString(of = {{{of_example}}})`，或为敏感字段添加 `@ToString.Exclude`。"
        else:
            fix = f"在类 `{cls.name}` 上添加 `@ToString(of = {{}})` 或手动重写 `toString()`，避免输出敏感字段。"

        findings.append(
            Finding(
                id=make_finding_id("TOSTRING_MISSING", rel_file, cls.line, cls.name),
                rule_id="TOSTRING_MISSING",
                category="tostring",
                severity=sev,
                data_level="C2" if cls_sensitive else "NONE",
                data_category="敏感 POJO 暴露风险" if cls_sensitive else "",
                confidence=conf,
                file=rel_file,
                line=cls.line,
                end_line=cls.line,
                symbol=cls.name,
                reason=reason + (f"（含敏感字段: {', '.join(sorted(cls_sensitive))}）" if cls_sensitive else ""),
                fix_suggestion=fix,
                snippet=extract_snippet(source_lines, cls.line, cls.line),
                evidence=tostring_annot or f"class {cls.name}",
            )
        )

    return findings
