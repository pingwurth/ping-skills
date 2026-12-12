"""Java 日志输出合规性扫描（脱敏函数豁免 / 安全谓词豁免 / 多行区间 diff / POJO 联动）。"""

from __future__ import annotations

import bisect
import json
import re
from pathlib import Path
from typing import Any

from slr.dictionary import RULES_DIR, SensitiveCatalog
from slr.java_parser import mask_comments_and_literals
from slr.models import Finding, extract_snippet, make_finding_id

LOG_SCANNER_CONFIG = RULES_DIR / "log-scanner.json"

_DEFAULT_LOGGER_NAMES = ["log", "logger", "LOG", "LOGGER", "LogHelper", "LogUtil"]
_DEFAULT_MASK_PATTERNS = [
    r"\b(?:MaskUtil|MaskUtils|DesensitizeUtil|DesensitizeUtils|SensitiveUtil|DataMasker|PrivacyUtil|EncryptUtil|CipherUtil|DigestUtils|SecureUtil|CryptoUtil)\s*\.\s*(?!(?:decrypt|unmask|decode|unescape|reveal)\b)\w+\s*\(",
    r"\bStringUtils\s*\.\s*overlay\s*\(",
    r"\b(?:mask|desensitize|desensitise|redact|anonymize|obfuscate|hide|encrypt|digest|hash|md5|sha1|sha256|sha512|hmac)\w*\s*\(",
]
_DEFAULT_SAFE_WRAPPERS = [
    "isEmpty", "isNotEmpty", "isBlank", "isNotBlank",
    "nonNull", "isNull", "hasText", "hasLength", "length", "size",
]

_JSON_CONV_RE = re.compile(
    r"(?:"
    r"JSON\s*\.\s*(?:toJSONString|parseObject|parseArray)"
    r"|JSONObject\s*\.\s*(?:toJSONString|fromObject)"
    r"|Gson\s*\.\s*toJson"
    r"|(?:\w+\.)?writeValueAsString"
    r"|(?:\w+\.)?toJson(?:Str|PrettyStr)?"
    r"|JSONUtil\s*\.\s*(?:toJsonStr|toJsonPrettyStr)"
    r"|XmlUtils\s*\.\s*objectToXmlStr"
    r")\s*\(",
    re.IGNORECASE,
)
_SYSOUT_RE = re.compile(r"\bSystem\s*\.\s*(?:out|err)\s*\.\s*print")
_STACK_TRACE_RE = re.compile(r"\.\s*printStackTrace\s*\(")
_IDENT_RE = re.compile(r"\b([A-Za-z_]\w*)\b")
_NULL_CHECK_RE = re.compile(r"\b[\w.]+\s*(?:==|!=)\s*null\b|\bnull\s*(?:==|!=)\s*[\w.]+\b")
_SAFE_METHOD_CALL_RE = re.compile(
    r"\b[\w.]+\s*\.\s*(?:length|size|isEmpty|isBlank|startsWith|endsWith|contains|matches|equals|equalsIgnoreCase|indexOf|lastIndexOf|compareTo)\s*\("
)
_PREDICATE_CALL_RE = re.compile(r"\b(?:[\w.]+\.)?(?:is|has)[A-Z]\w*\s*\(")
_VAR_TYPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9_$]*)\s+([a-z_$][\w$]*)\s*(?:[=,;)])")


def load_log_config(path: Path = LOG_SCANNER_CONFIG) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"日志扫描配置文件不存在: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"日志扫描配置格式错误（需为 JSON 对象）: {path}")
    cfg: dict[str, Any] = {
        "logger_names": list(_DEFAULT_LOGGER_NAMES),
        "mask_call_patterns": list(_DEFAULT_MASK_PATTERNS),
        "safe_wrapper_methods": list(_DEFAULT_SAFE_WRAPPERS),
        "detect_system_out": False,
        "detect_print_stack_trace": False,
    }
    cfg.update(data)
    return cfg


def _strip_balanced_calls(expr: str, call_re: re.Pattern) -> str:
    """将匹配 call_re 的函数调用（含嵌套括号内的全部参数）替换为空格。"""
    out = expr
    while True:
        m = call_re.search(out)
        if not m:
            break
        start = m.start()
        open_paren = m.end() - 1
        depth = 0
        end = len(out)
        for i in range(open_paren, len(out)):
            if out[i] == "(":
                depth += 1
            elif out[i] == ")":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        out = out[:start] + " " + out[end:]
    return out


def _strip_safe_expressions(args_masked: str, mask_res: list[re.Pattern], safe_wrapper_re: re.Pattern) -> str:
    """剥离脱敏函数调用、判空表达式、谓词/长度安全调用。"""
    cleaned = args_masked
    for rx in mask_res:
        cleaned = _strip_balanced_calls(cleaned, rx)
    cleaned = _strip_balanced_calls(cleaned, safe_wrapper_re)
    cleaned = _strip_balanced_calls(cleaned, _SAFE_METHOD_CALL_RE)
    cleaned = _strip_balanced_calls(cleaned, _PREDICATE_CALL_RE)
    cleaned = _NULL_CHECK_RE.sub(" ", cleaned)
    return cleaned


def _has_unsafe_json_call(cleaned_args: str) -> bool:
    """检测 JSON 序列化调用；若其参数在剥离脱敏调用后为空，则不视为违规。"""
    for m in _JSON_CONV_RE.finditer(cleaned_args):
        open_paren = m.end() - 1
        depth = 0
        end = len(cleaned_args)
        for i in range(open_paren, len(cleaned_args)):
            if cleaned_args[i] == "(":
                depth += 1
            elif cleaned_args[i] == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        inner = cleaned_args[open_paren + 1:end].strip(" ,")
        if inner:
            return True
    return False


def _extract_var_types(masked_source: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for m in _VAR_TYPE_RE.finditer(masked_source):
        mapping[m.group(2)] = m.group(1)
    return mapping


def _iter_log_calls(masked: str, log_call_re: re.Pattern) -> list[tuple[int, int, str]]:
    line_starts = [0]
    line_starts.extend(i + 1 for i, c in enumerate(masked) if c == "\n")
    calls: list[tuple[int, int, str]] = []
    for m in log_call_re.finditer(masked):
        open_paren = m.end() - 1
        depth = 0
        end_pos = len(masked)
        for i in range(open_paren, len(masked)):
            if masked[i] == "(":
                depth += 1
            elif masked[i] == ")":
                depth -= 1
                if depth == 0:
                    end_pos = i
                    break
        start_line = bisect.bisect_right(line_starts, m.start())
        end_line = bisect.bisect_right(line_starts, end_pos)
        calls.append((start_line, end_line, masked[open_paren + 1:end_pos]))
    return calls


def scan_logs(
    rel_file: str,
    source: str,
    catalog: SensitiveCatalog,
    config: dict[str, Any],
    pojo_sensitive_index: dict[str, set[str]],
    added_lines: set[int] | None = None,
) -> list[Finding]:
    """扫描单个 Java 文件的日志输出合规性。"""
    findings: list[Finding] = []
    masked = mask_comments_and_literals(source)
    orig_lines = source.splitlines()

    logger_names = config.get("logger_names") or _DEFAULT_LOGGER_NAMES
    log_call_re = re.compile(
        r"\b(?:" + "|".join(re.escape(n) for n in logger_names) + r")\s*\.\s*(?:trace|debug|info|warn|error|fatal)\s*\("
    )
    raw_mask_patterns = config.get("mask_call_patterns") or _DEFAULT_MASK_PATTERNS
    try:
        mask_res = [re.compile(p, re.IGNORECASE) for p in raw_mask_patterns]
    except re.error as exc:
        raise ValueError(f"log-scanner.json 中 mask_call_patterns 正则无效: {exc}") from exc

    safe_wrappers = config.get("safe_wrapper_methods") or _DEFAULT_SAFE_WRAPPERS
    safe_wrapper_re = re.compile(
        r"\b(?:[\w.]+\.)?(?:" + "|".join(re.escape(m) for m in safe_wrappers) + r")\s*\("
    )
    var_types = _extract_var_types(masked)

    for start_line, end_line, args_masked in _iter_log_calls(masked, log_call_re):
        if added_lines is not None and not any(ln in added_lines for ln in range(start_line, end_line + 1)):
            continue

        snippet = extract_snippet(orig_lines, start_line, end_line)
        cleaned_args = _strip_safe_expressions(args_masked, mask_res, safe_wrapper_re)

        # 1. JSON 序列化日志检查
        if _has_unsafe_json_call(cleaned_args):
            findings.append(
                Finding(
                    id=make_finding_id("LOG_JSON_SERIALIZE", rel_file, start_line, "JSON"),
                    rule_id="LOG_JSON_SERIALIZE",
                    category="log",
                    severity="P1",
                    data_level="C2",
                    data_category="整对象序列化泄露风险",
                    confidence="high",
                    file=rel_file,
                    line=start_line,
                    end_line=end_line,
                    symbol="JSON",
                    reason="日志中对对象执行了整对象 JSON/XML 序列化，可能将内部敏感字段明文输出",
                    fix_suggestion="改为只打印必要的非敏感业务主键（如 orderId/userId），或使用脱敏序列化器。",
                    snippet=snippet,
                    evidence="matched JSON serialization in log args",
                )
            )

        # 2. 敏感变量/方法调用检查（全量收集，不 break）
        identifiers = list(dict.fromkeys(_IDENT_RE.findall(cleaned_args)))
        high_hits: list[tuple[str, str, Any]] = []
        low_hits: list[tuple[str, str]] = []
        pojo_hits: list[tuple[str, str, set[str]]] = []

        for ident in identifiers:
            res = catalog.classify_identifier(ident)
            if res is not None:
                level, hit_word, rule = res
                if level == "high":
                    high_hits.append((ident, hit_word, rule))
                else:
                    low_hits.append((ident, hit_word))
            vtype = var_types.get(ident)
            if vtype and vtype in pojo_sensitive_index:
                pojo_hits.append((ident, vtype, pojo_sensitive_index[vtype]))

        if high_hits:
            symbols = ", ".join(h[0] for h in high_hits)
            top_rule = next((h[2] for h in high_hits if h[2] is not None and h[2].level == "C3"), None)
            if top_rule is None:
                top_rule = next((h[2] for h in high_hits if h[2] is not None), None)
            if top_rule is not None:
                sev = "P0" if top_rule.level == "C3" else "P1"
                data_level = top_rule.level
                data_cat = top_rule.category
            else:
                # 仅命中词典、未命中 JR 规则：降为 P1/C2
                sev = "P1"
                data_level = "C2"
                data_cat = "敏感词日志输出"
            findings.append(
                Finding(
                    id=make_finding_id("LOG_SENSITIVE_VAR", rel_file, start_line, symbols),
                    rule_id="LOG_SENSITIVE_VAR",
                    category="log",
                    severity=sev,
                    data_level=data_level,
                    data_category=data_cat,
                    confidence="high",
                    file=rel_file,
                    line=start_line,
                    end_line=end_line,
                    symbol=symbols,
                    reason=f"日志语句直接输出高敏变量/表达式：{symbols}（未检测到脱敏包装）",
                    fix_suggestion=f"移除明文输出，或使用脱敏工具包裹（如 `MaskUtil.mask({high_hits[0][0]})`）。",
                    snippet=snippet,
                    evidence=", ".join(f"{i}->{w}" for i, w, _ in high_hits),
                )
            )
        elif low_hits:
            symbols = ", ".join(h[0] for h in low_hits)
            findings.append(
                Finding(
                    id=make_finding_id("LOG_SENSITIVE_LOW", rel_file, start_line, symbols),
                    rule_id="LOG_SENSITIVE_LOW",
                    category="log",
                    severity="P2",
                    data_level="C1",
                    data_category="疑似敏感日志",
                    confidence="low",
                    file=rel_file,
                    line=start_line,
                    end_line=end_line,
                    symbol=symbols,
                    reason=f"日志语句包含低置信疑似敏感标识符：{symbols}，建议人工或 LLM 结合上下文确认",
                    fix_suggestion="如确属敏感信息请脱敏或移除；如为非敏感业务字段可加入白名单。",
                    snippet=snippet,
                    evidence=", ".join(f"{i}->{w}" for i, w in low_hits),
                )
            )

        # 3. 整对象 POJO 日志联动检查
        for var_name, cls_name, sens_fields in pojo_hits:
            field_list = ", ".join(sorted(sens_fields))
            findings.append(
                Finding(
                    id=make_finding_id("LOG_WHOLE_POJO", rel_file, start_line, f"{var_name}:{cls_name}"),
                    rule_id="LOG_WHOLE_POJO",
                    category="log",
                    severity="P1",
                    data_level="C2",
                    data_category="敏感 POJO 整对象打印",
                    confidence="medium",
                    file=rel_file,
                    line=start_line,
                    end_line=end_line,
                    symbol=f"{var_name} ({cls_name})",
                    reason=f"日志直接打印对象 `{var_name}`（类型 `{cls_name}` 含敏感字段: {field_list}）",
                    fix_suggestion=f"确认 `{cls_name}` 已配置安全的 `@ToString(of=...)`，或仅打印非敏感字段。",
                    snippet=snippet,
                    evidence=f"pojo={cls_name}, sensitive_fields={field_list}",
                )
            )

    if config.get("detect_system_out") or config.get("detect_print_stack_trace"):
        for idx, mline in enumerate(masked.splitlines(), start=1):
            if added_lines is not None and idx not in added_lines:
                continue
            if config.get("detect_system_out") and _SYSOUT_RE.search(mline):
                findings.append(
                    Finding(
                        id=make_finding_id("LOG_SYSOUT", rel_file, idx, "System.out"),
                        rule_id="LOG_SYSOUT",
                        category="log",
                        severity="P2",
                        data_level="NONE",
                        data_category="",
                        confidence="high",
                        file=rel_file,
                        line=idx,
                        end_line=idx,
                        symbol="System.out",
                        reason="使用了 System.out/err 直接输出，绕过日志脱敏与级别管控",
                        fix_suggestion="改用规范的 Logger 并确保不输出敏感信息。",
                        snippet=extract_snippet(orig_lines, idx, idx),
                    )
                )
            if config.get("detect_print_stack_trace") and _STACK_TRACE_RE.search(mline):
                findings.append(
                    Finding(
                        id=make_finding_id("LOG_STACK_TRACE", rel_file, idx, "printStackTrace"),
                        rule_id="LOG_STACK_TRACE",
                        category="log",
                        severity="P2",
                        data_level="NONE",
                        data_category="",
                        confidence="high",
                        file=rel_file,
                        line=idx,
                        end_line=idx,
                        symbol="printStackTrace",
                        reason="直接调用 printStackTrace()，可能向标准错误泄露堆栈与参数信息",
                        fix_suggestion='改用 `log.error("msg", e)` 记录异常。',
                        snippet=extract_snippet(orig_lines, idx, idx),
                    )
                )

    return findings
