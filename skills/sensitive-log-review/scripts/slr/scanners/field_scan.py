"""POJO 字段敏感性扫描（合并词典 + JR/T 0171 词边界规则 + 中文注释初筛 + 命名规范）。"""

from __future__ import annotations

from typing import Any

from slr.dictionary import SensitiveCatalog, has_metadata_suffix, split_field_name
from slr.java_parser import JavaClassInfo
from slr.models import Finding, extract_snippet, make_finding_id


_NON_SENSITIVE_SINGLE_NAMES = frozenset({
    "id", "ids", "type", "status", "state", "count",
    "sort", "order", "version", "enabled", "disabled", "deleted",
})


def scan_pojo_fields(
    rel_file: str,
    source_lines: list[str],
    classes: list[JavaClassInfo],
    catalog: SensitiveCatalog,
    added_lines: set[int] | None = None,
) -> tuple[list[Finding], dict[str, set[str]], list[dict[str, Any]]]:
    """扫描单个 POJO 文件的全部字段（含 record 组件）。"""
    findings: list[Finding] = []
    sensitive_by_class: dict[str, set[str]] = {}
    summaries: list[dict[str, Any]] = []

    for cls in classes:
        if cls.kind == "interface" or cls.is_spring_bean_only:      # 枚举的实例字段和类一样查（枚举常量不是字段，解析器不记）
            continue
        cls_sensitive: set[str] = set()
        cls_fields_summary: list[dict[str, Any]] = []

        for f in cls.fields:
            if f.is_static:
                continue
            in_diff = added_lines is None or f.line in added_lines
            words = split_field_name(f.name)

            # 1. 标识符规则/词典判定
            ident_res = catalog.classify_identifier(f.name)
            # 2. 中文注释确定性初筛（跳过明确计数/状态/主键类元数据字段及布尔开关字段）
            is_bool_type = f.type_name.rsplit(".", 1)[-1] in ("boolean", "Boolean")
            skip_comment = is_bool_type or has_metadata_suffix(words) or f.name.lower() in _NON_SENSITIVE_SINGLE_NAMES
            comment_res = None if skip_comment else catalog.match_comment_rule(f.comment)

            is_sensitive = False
            if ident_res is not None:
                level, hit, rule = ident_res
                if level == "high":
                    is_sensitive = True
                    cls_sensitive.add(f.name)
                if in_diff:
                    if rule is not None:
                        sev = rule.severity
                        data_level = rule.level
                        data_cat = rule.category
                        reason = f"字段 `{f.name}` 命中 {rule.category}（{rule.level}，词元 `{hit}`）"
                        conf = "high"
                    elif level == "high":
                        sev = "P1"
                        data_level = "C2"
                        data_cat = "敏感字段"
                        reason = f"字段 `{f.name}` 命中高置信敏感词 `{hit}`"
                        conf = "high"
                    else:
                        sev = "P2"
                        data_level = "C1"
                        data_cat = "疑似敏感字段"
                        reason = f"字段 `{f.name}` 命中低置信敏感词 `{hit}`，建议结合业务语义复核"
                        conf = "low"
                    findings.append(
                        Finding(
                            id=make_finding_id("FIELD_SENSITIVE", rel_file, f.line, f.name),
                            rule_id="FIELD_SENSITIVE",
                            category="field",
                            severity=sev,
                            data_level=data_level,
                            data_category=data_cat,
                            confidence=conf,
                            file=rel_file,
                            line=f.line,
                            end_line=f.line,
                            symbol=f"{cls.name}.{f.name}",
                            reason=reason,
                            fix_suggestion=(
                                f"确保 `{f.name}` 不在 `@ToString(of=...)` 中暴露，日志打印时使用脱敏工具，"
                                f"必要时添加 `@ToString.Exclude`。"
                            ),
                            snippet=extract_snippet(source_lines, f.line, f.line),
                            evidence=f"field={f.name}, hit={hit}" + (f", comment={f.comment}" if f.comment else ""),
                        )
                    )
            elif comment_res is not None:
                rule, kw = comment_res
                is_sensitive = True
                cls_sensitive.add(f.name)
                if in_diff:
                    # 注释命中为 medium 置信度，严重度封顶 P1（避免误伤阻断）
                    sev = "P1" if rule.severity == "P0" else rule.severity
                    findings.append(
                        Finding(
                            id=make_finding_id("FIELD_COMMENT_SENSITIVE", rel_file, f.line, f.name),
                            rule_id="FIELD_COMMENT_SENSITIVE",
                            category="field",
                            severity=sev,
                            data_level=rule.level,
                            data_category=rule.category,
                            confidence="medium",
                            file=rel_file,
                            line=f.line,
                            end_line=f.line,
                            symbol=f"{cls.name}.{f.name}",
                            reason=f"字段 `{f.name}` 的注释包含敏感语义「{kw}」，属于 {rule.category}（{rule.level}）",
                            fix_suggestion=(
                                f"建议将 `{f.name}` 改为规范英文命名并确保脱敏输出，避免被 `@ToString` 或 JSON 日志泄露。"
                            ),
                            snippet=extract_snippet(source_lines, f.line, f.line),
                            evidence=f"comment={f.comment}",
                        )
                    )
            elif in_diff and not catalog.is_qualified_name(f.name):
                findings.append(
                    Finding(
                        id=make_finding_id("FIELD_UNQUALIFIED", rel_file, f.line, f.name),
                        rule_id="FIELD_UNQUALIFIED",
                        category="field",
                        severity="P2",
                        data_level="NONE",
                        data_category="",
                        confidence="low",
                        file=rel_file,
                        line=f.line,
                        end_line=f.line,
                        symbol=f"{cls.name}.{f.name}",
                        reason=f"字段 `{f.name}` 含非标准英文词元（可能为拼音或生僻缩写），易绕过敏感词规则",
                        fix_suggestion="建议改为标准英文驼峰命名，或确认无敏感含义后加入 `en_US.whitelist`。",
                        snippet=extract_snippet(source_lines, f.line, f.line),
                        evidence=f"field={f.name}" + (f", comment={f.comment}" if f.comment else ""),
                    )
                )

            if in_diff:
                cls_fields_summary.append({
                    "name": f.name,
                    "type": f.type_name,
                    "line": f.line,
                    "comment": f.comment,
                    "flagged_sensitive": is_sensitive,
                })

        if cls_sensitive:
            # 同一个文件里可能有同名的嵌套类：合并，不能让后一个把前一个覆盖掉
            sensitive_by_class[cls.name] = sensitive_by_class.get(cls.name, set()) | cls_sensitive
        if cls_fields_summary:
            summaries.append({
                "file": rel_file,
                "class": cls.name,
                "line": cls.line,
                "fields": cls_fields_summary,
            })

    return findings, sensitive_by_class, summaries
