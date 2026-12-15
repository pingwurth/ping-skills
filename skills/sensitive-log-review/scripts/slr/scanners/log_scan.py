"""Java 日志输出合规性扫描（脱敏函数豁免 / 安全谓词豁免 / 多行区间 diff / POJO 联动）。"""

from __future__ import annotations

import bisect
import json
import re
from pathlib import Path
from typing import Any

from slr.dictionary import RULES_DIR, SensitiveCatalog
from slr.java_parser import mask_comments_and_literals
from slr.models import Finding, extract_snippet, make_finding_id, split_lines

LOG_SCANNER_CONFIG = RULES_DIR / "log-scanner.json"

_DEFAULT_LOGGER_NAMES = ["log", "logger", "LOG", "LOGGER", "LogHelper", "LogUtil"]
_DEFAULT_MASK_PATTERNS = [
    r"\b(?:MaskUtil|MaskUtils|DesensitizeUtil|DesensitizeUtils|DesensitizedUtil|DesensitizedUtils|SensitiveUtil|DataMasker|PrivacyUtil|EncryptUtil|CipherUtil|DigestUtils|SecureUtil|CryptoUtil)\s*\.\s*(?!(?:decrypt|unmask|decode|unescape|reveal)\b)\w+\s*\(",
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
    r"|(?:\w+\.)?toJson(?:String|PrettyString|Str|PrettyStr)?"
    r"|JSONUtil\s*\.\s*(?:toJsonStr|toJsonPrettyStr)"
    r"|XmlUtils\s*\.\s*objectToXmlStr"
    r")\s*\(",
    re.IGNORECASE,
)
_SYSOUT_RE = re.compile(r"\bSystem\s*\.\s*(?:out|err)\s*\.\s*print")
_STACK_TRACE_RE = re.compile(r"\.\s*printStackTrace\s*\(")
_IDENT_RE = re.compile(r"\b([A-Za-z_]\w*)\b")
_STANDALONE_VAR_RE = re.compile(
    r"(?<![.\w$])([A-Za-z_$][\w$]*)(?!\s*\.(?!\s*toString\s*\(\s*\)))(?!\s*\()"
)
_DOT_MEMBER_RE = re.compile(r"^\s*\.\s*([A-Za-z_$][\w$]*)")
_VALUE_PRESERVING_METHODS = frozenset({
    "toString", "trim", "strip", "stripLeading", "stripTrailing",
    "toLowerCase", "toUpperCase", "substring", "subSequence",
    "replace", "replaceAll", "replaceFirst", "concat",
    "getBytes", "toCharArray", "intern", "valueOf",
})
_NULL_CHECK_RE = re.compile(r"\b[\w.]+\s*(?:==|!=)\s*null\b|\bnull\s*(?:==|!=)\s*[\w.]+\b")
_SAFE_METHOD_CALL_RE = re.compile(
    # 接收者可缺省：字符串字面量接收者（"Y".equals(x)）已被掩码成空白
    r"(?:\b[\w.]+\s*\.\s*)?(?:length|size|isEmpty|isBlank|startsWith|endsWith|contains|matches|equals|equalsIgnoreCase|indexOf|lastIndexOf|compareTo)\s*\("
)
_PREDICATE_CALL_RE = re.compile(r"\b(?:[\w.]+\.)?(?:is|has)[A-Z]\w*\s*\(")
# 类型原样保留（含泛型实参），整对象联动据此识别容器元素类型
# shortcut: 泛型实参最多认两层嵌套，三层以上只认到内层声明，遇到再加深
_VAR_TYPE_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9_$]*(?:\s*<(?:[^<>;{}]|<[^<>;{}]*>)*>)?)\s+([a-z_$][\w$]*)\s*(?:[=,;):])"
)
_VAR_NEW_RE = re.compile(
    r"\bvar\s+([a-z_$][\w$]*)\s*=\s*(?:new\s+(?:[\w$]+\.)*([A-Z][A-Za-z0-9_$]*)|\(\s*([A-Z][A-Za-z0-9_$]*)\s*\))"
)
_TYPE_TOKEN_RE = re.compile(r"\b[A-Z][A-Za-z0-9_$]*\b")
_LOCAL_ASSIGN_RE = re.compile(
    r"\b(?:final\s+)?(?:String|var|CharSequence|Object)\s+([a-z_$][\w$]*)\s*=\s*([^;]+);"
)
_SENSITIVE_TEMPLATE_RE = re.compile(
    r"(?:密码|口令|私钥|主密钥|工作密钥|验证码|身份证号?|银行卡号)\s*[:=：(（\[]*\s*(?:\{\}|[\"']?\s*\+)"
)
_HTTP_HEADER_VARS = frozenset({"headers", "headermap", "httpheaders", "requestheaders"})
_HTTP_BODY_VARS = frozenset({"body", "reqbody", "requestbody", "responsebody", "respbody", "rawbody", "params", "reqparam"})
_HTTP_DIRECT_BODY_VARS = frozenset({"requestbody", "responsebody", "reqbody", "respbody"})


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


def compile_mask_patterns(patterns: list[str], source: str) -> list[re.Pattern]:
    """编译脱敏函数模式并校验。能匹配空串的模式会让剥离循环死循环；不以 `(` 结尾的模式会把参数一起剥掉。"""
    compiled: list[re.Pattern] = []
    for idx, pattern in enumerate(patterns):
        label = f"{source} 中 mask_call_patterns 第 {idx + 1} 项"
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"{label}正则无效: {exc}") from exc
        if rx.search("") is not None:
            raise ValueError(f"{label}能匹配空串（会让日志扫描死循环）: {pattern!r}")
        if not pattern.rstrip().endswith("\\("):
            raise ValueError(f"{label}必须以 \\s*\\( 结尾，否则会剥掉无关参数: {pattern!r}")
        compiled.append(rx)
    return compiled


def _strip_balanced_calls(expr: str, call_re: re.Pattern) -> str:
    """将匹配 call_re 的函数调用（含嵌套括号内的全部参数）替换为空格。"""
    out = expr
    while True:
        m = call_re.search(out)
        if not m or m.end() == m.start():      # 空匹配剥不掉东西，只会无限循环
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


def _build_brace_scopes(masked: str) -> list[tuple[int, int]]:
    """返回所有成对 `{ ... }` 代码块的 (open_pos, close_pos) 列表。"""
    stack: list[int] = []
    scopes: list[tuple[int, int]] = []
    for i, ch in enumerate(masked):
        if ch == "{":
            stack.append(i)
        elif ch == "}" and stack:
            scopes.append((stack.pop(), i))
    return scopes


def _enclosing_scope_end(pos: int, scopes: list[tuple[int, int]], fallback_end: int) -> int:
    best_end = fallback_end
    best_span = fallback_end + 1
    for s, e in scopes:
        if s <= pos <= e and (e - s) < best_span:
            best_span = e - s
            best_end = e
    return best_end


def _extract_scoped_var_types(masked_source: str, scopes: list[tuple[int, int]]) -> dict[str, list[tuple[int, int, str]]]:
    """按作用域提取 `TypeName varName` 声明，避免多方法同名参数互相覆盖。"""
    decls: dict[str, list[tuple[int, int, str]]] = {}
    n = len(masked_source)
    open_to_close = {s: e for s, e in scopes}
    for m in _VAR_TYPE_RE.finditer(masked_source):
        type_name = m.group(1)
        var_name = m.group(2)
        decl_pos = m.start()
        tail_char = masked_source[m.end() - 1]
        scope_end = _enclosing_scope_end(decl_pos, scopes, n)
        # 方法参数声明：作用域延伸至紧随 `)` 后的 `{ ... }` 方法体末尾
        if tail_char in (",", ")", ":"):        # `:` = 增强 for 的元素变量
            # 找到所在参数列表的闭合 `)` 及随后的 `{`
            paren_close = masked_source.find(")", m.end() - 1)
            if paren_close != -1:
                brace_open = masked_source.find("{", paren_close + 1)
                semi_pos = masked_source.find(";", paren_close + 1)
                if brace_open != -1 and (semi_pos == -1 or brace_open < semi_pos):
                    if brace_open in open_to_close:
                        scope_end = open_to_close[brace_open]
        decls.setdefault(var_name, []).append((decl_pos, scope_end, type_name))
    # shortcut: var 只能从 new Xxx(...) / (Xxx) 强转推断类型，方法返回值推断不了
    for m in _VAR_NEW_RE.finditer(masked_source):
        inferred = m.group(2) or m.group(3)
        decls.setdefault(m.group(1), []).append((m.start(), _enclosing_scope_end(m.start(), scopes, n), inferred))
    return decls


def _resolve_var_type(var_name: str, call_pos: int, scoped_decls: dict[str, list[tuple[int, int, str]]]) -> str | None:
    best_pos = -1
    best_type: str | None = None
    for decl_pos, scope_end, type_name in scoped_decls.get(var_name, ()):
        if decl_pos <= call_pos <= scope_end and decl_pos > best_pos:
            best_pos = decl_pos
            best_type = type_name
    return best_type


def _extract_log_value_identifiers(cleaned_args: str) -> list[str]:
    """提取实际被输出的值标识符，跳过仅作为安全成员访问接收者的对象名（如 session.getId() 的 session）。"""
    result: list[str] = []
    seen: set[str] = set()
    for m in _IDENT_RE.finditer(cleaned_args):
        ident = m.group(1)
        # 若紧跟 `.member` 且 member 不是保值变换（如 trim/substring/toString），则当前 ident 只是调用接收者
        dot_m = _DOT_MEMBER_RE.match(cleaned_args[m.end():])
        if dot_m and dot_m.group(1) not in _VALUE_PRESERVING_METHODS:
            continue
        if ident not in seen:
            seen.add(ident)
            result.append(ident)
    return result


def _extract_standalone_vars(cleaned_args: str) -> list[str]:
    """提取作为独立值传递（或调用 .toString()）的变量名，用于整对象 POJO 与局部污点判定。"""
    return list(dict.fromkeys(_STANDALONE_VAR_RE.findall(cleaned_args)))


def _extract_tainted_locals(
    masked: str,
    scopes: list[tuple[int, int]],
    catalog: SensitiveCatalog,
    mask_res: list[re.Pattern],
    safe_wrapper_re: re.Pattern,
) -> dict[str, list[tuple[int, int, str, Any]]]:
    """轻量 1 跳方法内局部变量污点：追踪 `String msg = ... + password;` 或 `String json = toJsonString(...);`。"""
    tainted: dict[str, list[tuple[int, int, str, Any]]] = {}
    n = len(masked)
    for m in _LOCAL_ASSIGN_RE.finditer(masked):
        var_name = m.group(1)
        rhs = m.group(2)
        assign_pos = m.start()
        scope_end = _enclosing_scope_end(assign_pos, scopes, n)
        rhs_clean = _strip_safe_expressions(rhs, mask_res, safe_wrapper_re)
        if _has_unsafe_json_call(rhs_clean):
            tainted.setdefault(var_name, []).append((assign_pos, scope_end, "json", None))
            continue
        high_hits: list[tuple[str, str, Any]] = []
        for ident in _extract_log_value_identifiers(rhs_clean):
            res = catalog.classify_identifier(ident)
            if res is not None and res[0] == "high":
                high_hits.append((ident, res[1], res[2]))
        if high_hits:
            tainted.setdefault(var_name, []).append((assign_pos, scope_end, "high", high_hits))
    return tainted


def _resolve_taint(var_name: str, call_pos: int, tainted: dict[str, list[tuple[int, int, str, Any]]]) -> tuple[str, Any] | None:
    best_pos = -1
    best: tuple[str, Any] | None = None
    for assign_pos, scope_end, kind, payload in tainted.get(var_name, ()):
        if assign_pos <= call_pos <= scope_end and assign_pos > best_pos:
            best_pos = assign_pos
            best = (kind, payload)
    return best


def _iter_log_calls(
    masked: str,
    source: str,
    log_call_re: re.Pattern,
    fluent_call_re: re.Pattern,
) -> list[tuple[int, int, int, str, str]]:
    """提取全部日志调用（含 SLF4J 2.0 Fluent API）：(start_line, end_line, call_pos, args_masked, raw_call)。"""
    line_starts = [0]
    line_starts.extend(i + 1 for i, c in enumerate(masked) if c == "\n")
    calls: list[tuple[int, int, int, str, str]] = []
    seen_spans: set[tuple[int, int]] = set()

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
        span = (m.start(), end_pos)
        seen_spans.add(span)
        calls.append((start_line, end_line, m.start(), masked[open_paren + 1:end_pos], source[m.start():end_pos + 1]))

    # SLF4J 2.0 Fluent API: log.atInfo().addArgument(pwd).log("...")
    for m in fluent_call_re.finditer(masked):
        depth = 0
        end_pos = len(masked)
        for i in range(m.start(), len(masked)):
            ch = masked[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == ";" and depth == 0:
                end_pos = i
                break
        if any(s <= m.start() <= e for s, e in seen_spans):
            continue
        chain_masked = masked[m.end():end_pos]
        # 收集链式调用中的所有括号实参
        arg_chunks: list[str] = []
        i = 0
        while i < len(chain_masked):
            if chain_masked[i] == "(":
                d = 1
                j = i + 1
                while j < len(chain_masked) and d > 0:
                    if chain_masked[j] == "(":
                        d += 1
                    elif chain_masked[j] == ")":
                        d -= 1
                    j += 1
                arg_chunks.append(chain_masked[i + 1:j - 1])
                i = j
            else:
                i += 1
        start_line = bisect.bisect_right(line_starts, m.start())
        end_line = bisect.bisect_right(line_starts, end_pos)
        calls.append((start_line, end_line, m.start(), ", ".join(arg_chunks), source[m.start():end_pos]))

    calls.sort(key=lambda x: x[2])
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
    orig_lines = split_lines(source)

    logger_names = config.get("logger_names") or _DEFAULT_LOGGER_NAMES
    logger_alt = "|".join(re.escape(n) for n in logger_names)
    log_call_re = re.compile(
        r"\b(?:" + logger_alt + r")\s*\.\s*(?:trace|debug|info|warn|error|fatal)\s*\("
    )
    fluent_call_re = re.compile(
        r"\b(?:" + logger_alt + r")\s*\.\s*at(?:Trace|Debug|Info|Warn|Error)\s*\(\s*\)"
    )
    raw_mask_patterns = config.get("mask_call_patterns") or _DEFAULT_MASK_PATTERNS
    mask_res = compile_mask_patterns(raw_mask_patterns, "log-scanner.json")

    safe_wrappers = config.get("safe_wrapper_methods") or _DEFAULT_SAFE_WRAPPERS
    safe_wrapper_re = re.compile(
        r"\b(?:[\w.]+\.)?(?:" + "|".join(re.escape(m) for m in safe_wrappers) + r")\s*\("
    )
    scopes = _build_brace_scopes(masked)
    scoped_var_types = _extract_scoped_var_types(masked, scopes)
    tainted_locals = _extract_tainted_locals(masked, scopes, catalog, mask_res, safe_wrapper_re)

    for start_line, end_line, call_pos, args_masked, raw_call in _iter_log_calls(masked, source, log_call_re, fluent_call_re):
        if added_lines is not None and not any(ln in added_lines for ln in range(start_line, end_line + 1)):
            continue

        snippet = extract_snippet(orig_lines, start_line, end_line)
        cleaned_args = _strip_safe_expressions(args_masked, mask_res, safe_wrapper_re)
        standalone_vars = _extract_standalone_vars(cleaned_args)

        # 1. JSON 序列化日志检查（直接调用或 1 跳局部 JSON 字符串变量）
        tainted_json_vars = [
            v for v in standalone_vars
            if (t := _resolve_taint(v, call_pos, tainted_locals)) is not None and t[0] == "json"
        ]
        has_json_hit = _has_unsafe_json_call(cleaned_args) or bool(tainted_json_vars)
        if has_json_hit:
            sym = "JSON" if _has_unsafe_json_call(cleaned_args) else ", ".join(tainted_json_vars)
            findings.append(
                Finding(
                    id=make_finding_id("LOG_JSON_SERIALIZE", rel_file, start_line, sym),
                    rule_id="LOG_JSON_SERIALIZE",
                    category="log",
                    severity="P1",
                    data_level="C2",
                    data_category="整对象序列化泄露风险",
                    confidence="high",
                    file=rel_file,
                    line=start_line,
                    end_line=end_line,
                    symbol=sym,
                    reason="日志中对对象执行了整对象 JSON/XML 序列化，可能将内部敏感字段明文输出",
                    fix_suggestion="改为只打印必要的非敏感业务主键（如 orderId/userId），或使用脱敏序列化器。",
                    snippet=snippet,
                    evidence="matched JSON serialization in log args" + (f" via {sym}" if tainted_json_vars else ""),
                )
            )

        # 2. 敏感变量/方法调用检查（忽略安全成员访问接收者，纳入 1 跳局部污点）
        identifiers = _extract_log_value_identifiers(cleaned_args)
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

        # 局部字符串变量污点传播（如 String msg = "pwd=" + password; log.info(msg);）
        seen_high = {h[0] for h in high_hits}
        for v in standalone_vars:
            if v in seen_high:
                continue
            t = _resolve_taint(v, call_pos, tainted_locals)
            if t is not None and t[0] == "high":
                for orig_ident, hit_word, rule in t[1]:
                    if orig_ident in seen_high:
                        continue
                    label = f"{v}<-{orig_ident}"
                    if label not in seen_high:
                        seen_high.add(label)
                        high_hits.append((label, hit_word, rule))

        # 仅对独立传递（或 .toString()）的变量做整对象 POJO 联动，排除 var.getId()
        for v in standalone_vars:
            vtype = _resolve_var_type(v, call_pos, scoped_var_types)
            # List<UserDO> / Map<String, List<UserDO>> 的 toString() 同样会打印元素 POJO
            for cls_name in sorted({t for t in _TYPE_TOKEN_RE.findall(vtype or "") if t in pojo_sensitive_index}):
                pojo_hits.append((v, cls_name, pojo_sensitive_index[cls_name]))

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

        # 4. 日志模板敏感中文语义检查（如 `log.info("用户密码={}", x)`，变量名非敏感但模板明确标注敏感项）
        if not high_hits and not has_json_hit and not pojo_hits and identifiers:
            tpl_m = _SENSITIVE_TEMPLATE_RE.search(raw_call)
            if tpl_m:
                findings.append(
                    Finding(
                        id=make_finding_id("LOG_SENSITIVE_TEMPLATE", rel_file, start_line, tpl_m.group(0)[:20]),
                        rule_id="LOG_SENSITIVE_TEMPLATE",
                        category="log",
                        severity="P1",
                        data_level="C2",
                        data_category="日志模板敏感语义输出",
                        confidence="medium",
                        file=rel_file,
                        line=start_line,
                        end_line=end_line,
                        symbol=", ".join(identifiers[:3]),
                        reason=f"日志模板含敏感语义标记「{tpl_m.group(0).strip()}」且关联未脱敏参数，可能泄露敏感信息",
                        fix_suggestion="确认占位符对应参数非敏感或已脱敏，否则移除明文打印。",
                        snippet=snippet,
                        evidence=f"template={tpl_m.group(0).strip()}, args={','.join(identifiers[:5])}",
                    )
                )

        # 5. 原始 HTTP 请求头/请求体/响应体整段日志输出提示
        if not high_hits and not has_json_hit and standalone_vars:
            lower_vars = {v.lower(): v for v in standalone_vars}
            has_hdr = any(k in _HTTP_HEADER_VARS for k in lower_vars)
            has_body = any(k in _HTTP_BODY_VARS for k in lower_vars)
            direct_body = [orig for k, orig in lower_vars.items() if k in _HTTP_DIRECT_BODY_VARS]
            if (has_hdr and has_body) or direct_body:
                hit_vars = [orig for k, orig in lower_vars.items() if k in _HTTP_HEADER_VARS or k in _HTTP_BODY_VARS]
                sym = ", ".join(hit_vars)
                findings.append(
                    Finding(
                        id=make_finding_id("LOG_HTTP_PAYLOAD", rel_file, start_line, sym),
                        rule_id="LOG_HTTP_PAYLOAD",
                        category="log",
                        severity="P2",
                        data_level="C2",
                        data_category="HTTP 原始报文泄露风险",
                        confidence="medium",
                        file=rel_file,
                        line=start_line,
                        end_line=end_line,
                        symbol=sym,
                        reason=f"日志直接输出原始 HTTP 报文/请求头（{sym}），可能夹带 Authorization、Cookie 或客户敏感字段",
                        fix_suggestion="过滤敏感 Header/字段或仅记录请求标识、状态码与报文长度。",
                        snippet=snippet,
                        evidence=f"http_vars={sym}",
                    )
                )

    if config.get("detect_system_out") or config.get("detect_print_stack_trace"):
        for idx, mline in enumerate(split_lines(masked), start=1):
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
