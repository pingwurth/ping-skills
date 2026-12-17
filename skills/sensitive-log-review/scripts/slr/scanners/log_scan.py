"""Java 日志输出合规性扫描（脱敏函数豁免 / 安全谓词豁免 / 多行区间 diff / POJO 联动）。"""

from __future__ import annotations

import bisect
import json
import re
from pathlib import Path
from typing import Any

from slr.dictionary import RULES_DIR, SensitiveCatalog
from slr.java_parser import _generic_still_open, _strip_annotations, _TYPE_DECL_RE, mask_comments_and_literals, type_body_brace
from slr.models import Finding, extract_snippet, make_finding_id, split_lines, validate_config_types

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
    # 标识符后面还紧跟字符时禁止回溯：否则 order.getId() 会被截成 orde 当成独立变量
    r"(?<![.\w$])([A-Za-z_$][\w$]*)(?![\w$])(?!\s*\.(?!\s*toString\s*\(\s*\)))(?!\s*\()"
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
    # 点不能省、接收者可省：字符串字面量接收者（"Y".equals(x)）掩码后只剩那个点；没有点的裸调用（import static 进来的 matches）是真实求值，不能剥
    r"(?:\b[\w.]+\s*)?\.\s*(?:length|size|isEmpty|isBlank|startsWith|endsWith|contains|matches|equals|equalsIgnoreCase|indexOf|lastIndexOf|compareTo)\s*\("
)
_PREDICATE_CALL_RE = re.compile(r"\b(?:[\w.]+\.)?(?:is|has)[A-Z]\w*\s*\(")
# 只认类型名；其后的泛型实参由 _skip_generic 按尖括号配平跳过（不限层数），整对象联动据此识别容器元素类型
_VAR_TYPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9_$]*)")
_VAR_DECL_TAIL_RE = re.compile(r"\s+([a-z_$][\w$]*)\s*(?:[=,;):])")
_GENERIC_OPEN_RE = re.compile(r"\s*<")
_VAR_GETTER_RE = re.compile(
    r"\bvar\s+([a-z_$][\w$]*)\s*=\s*(?:[\w$]+\.)*?(?:get|find|load|query|fetch|select|list|build|create|to)([A-Z][A-Za-z0-9_$]*)\s*\("
)
_VAR_NEW_RE = re.compile(
    r"\bvar\s+([a-z_$][\w$]*)\s*=\s*(?:new\s+(?:[\w$]+\.)*([A-Z][A-Za-z0-9_$]*)|\(\s*(?:[\w$]+\s*\.\s*)*([A-Z][A-Za-z0-9_$]*)\s*\))"
)
# 类型标记 + 可选的限定名：包名（com.a.UserDO）、外层类名（OtherDTO.UserDO），或者两者都有（a.dto.Outer.UserDO）。
# 外层类限定的写法不受简单名 import 的遮蔽（JLS 6.4.1），所以限定名要整个留下来，不能折成简单名再去撞 import
_QUALIFIED_TYPE_RE = re.compile(r"\b((?:[A-Za-z_$][\w$]*\.)+)?([A-Z][A-Za-z0-9_$]*)\b")
_TYPE_QUALIFIER_RE = re.compile(r"\b(?:[A-Za-z_$][\w$]*\.)+\Z")       # \b：不能从中间（vcDTO.）当成限定名
_ANNOTATION_RE = re.compile(r"@(?:[\w$]+\.)*[\w$]+(?:\([^()]*\))?")
# toString() 不打印泛型实参的类型：函数式接口（lambda / 方法引用）、Class、Stream、Iterator
_NON_PRINTING_TYPE_RE = re.compile(
    r"\b(?:Comparator|Class|(?:Bi)?(?:Function|Predicate|Consumer|Supplier)|(?:Unary|Binary)Operator|Stream|Iterator)\s*<"
)
# 带初始化式的声明（String / var / CharSequence / Object）的左半边；初始化式由 _typed_declarations 读
_LOCAL_DECL_HEAD_RE = re.compile(r"\b(?:final\s+)?(?:String|var|CharSequence|Object)\s+([a-z_$][\w$]*)\s*=(?!=)\s*")
_NEXT_DECLARATOR_RE = re.compile(r"\s*([a-z_$][\w$]*)\s*=(?!=)\s*")
# 普通再赋值 `s = ...;`（不带类型）的左半边：`=` 前面不能是 = < > ! + - * / % & | ^（== <= += 这些都不算），名字前面不能是 `.`（字段 / 限定名）。
# 右边由 _reassignment_rhs 读：正则写不了不限层数的括号配平
_LOCAL_REASSIGN_HEAD_RE = re.compile(r"(?<![\w$.])([a-z_$][\w$]*)\s*(?<![=<>!+\-*/%&|^])=(?!=)")
_NEW_TYPE_RE = re.compile(r"\bnew\s+[\w$]+(?:\s*\.\s*[\w$]+)*")
_RECORD_HEADER_RE = re.compile(r"\s*(?:<[^{}]*>)?\s*\(")        # record 的类头：类型参数之后紧跟组件括号
_BODY_BRACE_RE = re.compile(r"\s*\{")
_WS_RE = re.compile(r"\s*")
_SENSITIVE_TEMPLATE_RE = re.compile(
    r"(?:密码|口令|私钥|主密钥|工作密钥|验证码|身份证号?|银行卡号)\s*[][:=：(（,，；]*\s*(?:\{\}|[\"']?\s*\+)"
)
_HTTP_HEADER_VARS = frozenset({"headers", "headermap", "httpheaders", "requestheaders"})
_HTTP_BODY_VARS = frozenset({"body", "reqbody", "requestbody", "responsebody", "respbody", "rawbody", "params", "reqparam"})
_HTTP_DIRECT_BODY_VARS = frozenset({"requestbody", "responsebody", "reqbody", "respbody"})
_CONFIG_LIST_KEYS = ("logger_names", "mask_call_patterns", "safe_wrapper_methods")
_CONFIG_BOOL_KEYS = ("detect_system_out", "detect_print_stack_trace")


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
    validate_config_types(data, _CONFIG_LIST_KEYS, _CONFIG_BOOL_KEYS, str(path))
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
        for alt in _top_level_alternatives(pattern):      # `maskId|maskName\\s*\\(` 只看整串结尾会放过不带括号的第一支
            if not alt.rstrip().endswith("\\("):
                raise ValueError(f"{label}必须以 \\s*\\( 结尾（不合规的分支: {alt!r}），否则会剥掉无关参数")
        compiled.append(rx)
    return compiled


def _top_level_alternatives(pattern: str) -> list[str]:
    """按顶层 `|` 切开正则：跳过转义、字符类和括号组里的 `|`。"""
    parts: list[str] = []
    depth = 0
    in_class = False
    start = 0
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "|" and depth == 0:
            parts.append(pattern[start:i])
            start = i + 1
        i += 1
    return [*parts, pattern[start:]]


def _matching_paren(text: str, open_paren: int) -> int:
    """返回与 text[open_paren] 的 `(` 配平的 `)` 的下标；括号不配平时返回 len(text)。"""
    depth = 0
    for i in range(open_paren, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return len(text)


def build_safe_wrapper_re(names: list[str]) -> re.Pattern:
    if not names or any(not name.strip() for name in names):
        raise ValueError("safe_wrapper_methods 不能为空、也不能含空白项：空项会编译成匹配任意调用的正则，把日志参数全部剥光")
    return re.compile(r"\b(?:[\w.]+\.)?(?:" + "|".join(re.escape(m) for m in names) + r")\s*\(")


def compile_strip_rules(config: dict[str, Any]) -> tuple[list[re.Pattern], re.Pattern]:
    """→ (脱敏模式, 安全包装)，缺省用内置默认。日志扫描与手写 toString() 检查共用同一份配置，豁免口径才一致。"""
    return (
        compile_mask_patterns(config.get("mask_call_patterns") or _DEFAULT_MASK_PATTERNS, "log-scanner.json"),
        build_safe_wrapper_re(config.get("safe_wrapper_methods") or _DEFAULT_SAFE_WRAPPERS),
    )


def strip_safe_expressions_default(expr: str, config: dict[str, Any] | None = None) -> str:
    """按脱敏 / 安全表达式规则剥离（不传配置 = 内置默认）。"""
    mask_res, safe_wrapper_re = compile_strip_rules(config or {})
    return _strip_safe_expressions(expr, mask_res, safe_wrapper_re)


def _strip_balanced_calls(expr: str, call_re: re.Pattern) -> str:
    """将匹配 call_re 的函数调用（含嵌套括号内的全部参数）替换为空格。匹配到的位置不是 `(` 就不剥：
    从那里找下一个右括号会一路吃到无关表达式。
    """
    pos = 0
    while True:
        m = call_re.search(expr, pos)
        if not m or m.end() == m.start():      # 空匹配剥不掉东西，只会无限循环
            break
        if not m.group(0).rstrip().endswith("("):
            pos = m.end()
            continue
        close = _matching_paren(expr, m.end() - 1)
        expr = expr[:m.start()] + " " + expr[close + 1 if close < len(expr) else close:]
        pos = m.start()
    return expr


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


def _has_unsafe_json_call(cleaned_args: str, catalog: SensitiveCatalog) -> bool:
    """检测 JSON 序列化调用：参数为空不算违规，序列化标量取值（order.getId() / e.getMessage()）也不算整对象序列化。"""
    for m in _JSON_CONV_RE.finditer(cleaned_args):
        open_paren = m.end() - 1
        inner = cleaned_args[open_paren + 1:_matching_paren(cleaned_args, open_paren)].strip(" ,")
        if not inner:
            continue
        # 只剩安全 receiver（没有独立传值）、且表达式里没有任何敏感命名才当作标量；user.getPassword() 这类仍然算
        if not _extract_standalone_vars(inner) and not any(catalog.classify_identifier(t) for t in _IDENT_RE.findall(inner)):
            continue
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


def _type_body_opens(masked: str) -> set[int]:
    """哪些左花括号开的是类型体（类 / 接口 / 枚举 / record / 匿名类）。
    命名类型：声明之后的类体左花括号（type_body_brace：类头里的注解连同实参一起跳过，实参里可以有数组值的花括号）——类头多长都找得到，
    不看左花括号前面那一小段文本。类头（去掉注解之后）里出现了括号 / 等号，就不是类型声明（`record instanceof X) {` 里的 record 是个变量名）；
    record 的类头是类型参数之后紧跟组件括号。
    匿名类：`new T<...>(...)` 的实参括号配平之后紧跟的 `{`，实参里带 lambda 花括号体也一样；类型名和 `<`、`(` 之间可以有空白和换行；
    带方括号的是数组创建，它的 `{` 是初始化器。枚举常量自己的类体见 _enum_constant_bodies。方法体、lambda 体、数组初始化器都不算。"""
    opens: set[int] = set()
    for m in _TYPE_DECL_RE.finditer(masked):
        brace = type_body_brace(masked, m.end())
        header = _strip_annotations(masked[m.end():brace])        # 父类型上的注解带参数（extends @Anno(x = 1) B）：括号和等号不算数
        is_type_header = _RECORD_HEADER_RE.match(header) if m.group("kind") == "record" else not re.search(r"[()=]", header)
        if brace != -1 and is_type_header:
            opens.add(brace)
            if m.group("kind") == "enum":
                opens |= _enum_constant_bodies(masked, brace)
    for m in _NEW_TYPE_RE.finditer(masked):
        pos = _WS_RE.match(masked, m.end()).end()
        if masked[pos:pos + 1] == "<":
            pos = _skip_generic(masked, pos)
        if pos != -1:
            pos = _WS_RE.match(masked, pos).end()
            if masked[pos:pos + 1] == "(":
                body = _BODY_BRACE_RE.match(masked, _matching_paren(masked, pos) + 1)
                if body is not None:
                    opens.add(body.end() - 1)
    return opens


def _enum_constant_bodies(masked: str, body_open: int) -> set[int]:
    """枚举常量自己的类体（`enum E { A { ... }, B(args) { ... }; 其余成员 }`）：常量区在枚举体的第一个分号之前，
    那里顶层的左花括号都是常量体。实参括号里的花括号（lambda、匿名类）不算。"""
    opens: set[int] = set()
    depth = paren = 0
    for i in range(body_open + 1, len(masked)):
        ch = masked[i]
        if depth == paren == 0:
            if ch == ";":                      # 常量区结束，后面是普通成员
                break
            if ch == "{":
                opens.add(i)
        if ch == "{":
            depth += 1
        elif ch == "}":
            if depth == 0:                     # 枚举体结束
                break
            depth -= 1
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
    return opens


def _reassignment_rhs(masked: str, start: int) -> str | None:
    """再赋值 `=` 之后、这条语句结束之前的右边：括号按深度配平，层数不限，实参里的 lambda 花括号体也在括号里。
    深度为 0 时遇到 `;`（或 for 初始化里的 `,`）为止；遇到 `{` `}`、多出来的右括号（`while ((line = it.next()) != null) {`）
    或者到头都没配平，就不是一条普通再赋值，返回 None。"""
    depth = 0
    for i in range(start, len(masked)):
        ch = masked[i]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            if depth == 0:
                return None
            depth -= 1
        elif depth == 0:
            if ch in ";,":
                return masked[start:i]
            if ch in "{}":
                return None
    return None


def _local_declaration(var_name: str, assign_pos: int, locals_: dict[str, list[tuple[int, int]]]) -> tuple[int, int] | None:
    """再赋值的时候这个名字是哪个局部变量：取声明在它之前、作用域盖得住它的最近一个声明。"""
    best: tuple[int, int] | None = None
    for decl_pos, scope_end in locals_.get(var_name, ()):
        if decl_pos <= assign_pos <= scope_end and (best is None or decl_pos > best[0]):
            best = (decl_pos, scope_end)
    return best


def _skip_generic(text: str, open_pos: int) -> int:
    """返回与 text[open_pos] 的 `<` 配平的 `>` 之后的位置；出现类型实参里不该有的字符、或到头没配平，返回 -1。
    类型用途注解的括号内容整体跳过：@Size(max = 8) 里的括号和 `=` 不算越界。"""
    depth = 0
    i = open_pos
    while i < len(text):
        ch = text[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
            if depth == 0:
                return i + 1
        elif ch == "(":
            close = _matching_paren(text, i)
            if close >= len(text):
                return -1
            i = close
        elif ch in ";{})=:&|":          # 逻辑运算 / 三元运算出现在尖括号里：那是比较，不是类型实参
            return -1
        i += 1
    return -1


def _strip_non_printing_generics(type_text: str) -> str:
    """去掉 toString() 不打印实参的类型的泛型实参：Comparator<UserDO>、Map<String, Comparator<UserDO>> 里的 UserDO 不算整对象输出。"""
    kept: list[str] = []
    pos = 0
    for m in _NON_PRINTING_TYPE_RE.finditer(type_text):
        if m.start() < pos:                    # 嵌套在已剥掉的实参里
            continue
        end = _skip_generic(type_text, m.end() - 1)
        if end != -1:
            kept.append(type_text[pos:m.start()])
            pos = end
    kept.append(type_text[pos:])
    return "".join(kept)


def _extract_scoped_var_types(
    masked_source: str,
    scopes: list[tuple[int, int]],
    pojo_types: set[str] = frozenset(),
    clean_decls: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, list[tuple[int, int, str]]]:
    """按作用域提取 `TypeName varName` 声明（类型含泛型实参），避免多方法同名参数互相覆盖。

    传入 clean_decls 时，顺带记下没有初始化式的声明（参数、先声明后赋值、增强 for）及其作用域。
    """
    decls: dict[str, list[tuple[int, int, str]]] = {}
    n = len(masked_source)
    open_to_close = {s: e for s, e in scopes}
    for m in _VAR_TYPE_RE.finditer(masked_source):
        end = m.end()
        generic_open = _GENERIC_OPEN_RE.match(masked_source, end)
        if generic_open:
            end = _skip_generic(masked_source, generic_open.end() - 1)
            if end == -1:
                continue
        tail = _VAR_DECL_TAIL_RE.match(masked_source, end)
        if not tail:
            continue
        type_name = masked_source[_with_qualifier(masked_source, m.start()):end]     # 带上包名：com.a.UserDO 和同包的 UserDO 可能不是同一个类
        var_name = tail.group(1)
        decl_pos = m.start()
        tail_char = masked_source[tail.end() - 1]
        scope_end = _enclosing_scope_end(decl_pos, scopes, n)
        # 方法参数声明：作用域延伸至紧随 `)` 后的 `{ ... }` 方法体末尾
        if tail_char in (",", ")", ":"):        # `:` = 增强 for 的元素变量
            # 找到所在参数列表的闭合 `)` 及随后的 `{`
            paren_close = masked_source.find(")", tail.end() - 1)
            if paren_close != -1:
                brace_open = masked_source.find("{", paren_close + 1)
                semi_pos = masked_source.find(";", paren_close + 1)
                if brace_open != -1 and (semi_pos == -1 or brace_open < semi_pos):
                    if brace_open in open_to_close:
                        scope_end = open_to_close[brace_open]
        if clean_decls is not None and tail_char != "=":
            clean_decls.setdefault(var_name, []).append((decl_pos, scope_end))
        decls.setdefault(var_name, []).append((decl_pos, scope_end, type_name))
    # var 没有声明类型，只能从初始化式推断：new Xxx(...) / (Xxx) 强转，或按类名命名的取值器（getUserVO / getUserVOList）；
    # 其余方法返回值静态推断不了
    for m in _VAR_NEW_RE.finditer(masked_source):
        type_span = m.span(2) if m.group(2) is not None else m.span(3)       # 2 = new Xxx(...)，3 = (Xxx) 强转
        # 类型文本带上包名前缀（new b.UserDO()、(b.UserDO) x）：同包有同名类时，不带包名就分不清是哪一个
        _add_var_decl(decls, m, masked_source[_with_qualifier(masked_source, type_span[0]):type_span[1]], scopes, n)
    for m in _VAR_GETTER_RE.finditer(masked_source):
        cls_name = m.group(2)                      # 先按原样匹配：BlackList 这类类名本身以 List 结尾
        if cls_name not in pojo_types:
            cls_name = cls_name.removesuffix("List")
        if cls_name in pojo_types:
            _add_var_decl(decls, m, cls_name, scopes, n)
    return decls


def _with_qualifier(text: str, start: int) -> int:
    """类型名前面带了包名（com.a.UserDO）时把起点挪到包名开头；只在类型名前的一小段里找。"""
    q = _TYPE_QUALIFIER_RE.search(text, max(0, start - 200), start)
    return q.start() if q else start


def _add_var_decl(decls: dict, m: re.Match, type_name: str, scopes: list[tuple[int, int]], n: int) -> None:
    decls.setdefault(m.group(1), []).append((m.start(), _enclosing_scope_end(m.start(), scopes, n), type_name))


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


def _qualified_fields(by_package: dict[str, dict[str, set[str]]] | None, cls_name: str, qualifier: str) -> set[str] | None:
    """写明了限定名的类型去全局索引里找，键是写全的那一段、没有第二个主人：包名（com.a.UserDO）、包名加外层类链（a.dto.Outer.UserDO、
    a.dto.Outer.Mid.UserDO）。外层类的短写法（OtherDTO.UserDO）不在这里——那个简单名归谁由引用文件的 import 决定，引擎建视图时解析好放进视图。
    写明的限定名对不上任何一处就是仓库外的类：不报，也不退回本文件的视图。"""
    return (by_package or {}).get(cls_name, {}).get(qualifier)


def _initializer_end(masked: str, start: int) -> int:
    """从 start 起（初始化式的开头）这条声明到哪儿结束：花括号外面的分号（for 头里的声明也在括号里，照样在它的分号处结束）；
    多声明符之间的逗号只在花括号 / 括号 / 方括号 / 尖括号外面才算。花括号体（匿名类、lambda、数组初始化器）里自己的分号和逗号不算。
    尖括号分不清是比较还是泛型时由 _generic_still_open 分辨：逗号后面先遇到 `>` 是泛型实参里的逗号，先遇到 `=` / `;` 是比较运算
    （`String s = a < b, t = ...`）。先遇到落单的右括号 / 右花括号，或者到头都没遇到，返回 -1。"""

    braces = parens = angle = 0
    for i in range(start, len(masked)):
        ch = masked[i]
        if ch == "{":
            braces += 1
        elif ch == "}":
            if braces == 0:
                return -1
            braces -= 1
        elif braces == 0:
            if ch == "(":
                parens += 1
            elif ch == ")":
                if parens == 0:
                    return -1
                parens -= 1
            elif ch == ";":
                return i
            elif ch == "<":
                angle += 1
            elif ch == ">" and angle > 0:
                angle -= 1
            elif ch == "," and parens == 0:
                if angle and _generic_still_open(masked, i):
                    continue                # 泛型实参里的逗号
                return i                     # 多声明符之间的逗号
    return -1


def _typed_declarations(masked: str) -> list[tuple[int, str, str]]:
    """带初始化式的声明（String / var / CharSequence / Object）→ (变量名的位置, 变量名, 初始化式)。
    初始化式读到这条语句在外面的分隔符为止：匿名类、lambda、数组初始化器体里自己的分号不算（正则的 `[^;]+` 会停在那儿，
    还把同一条语句里后面的声明整段吞掉）。一条语句里有几个声明符（`String s = "x", t = "pwd=" + password;`）就各算一条。"""
    out: list[tuple[int, str, str]] = []
    for m in _LOCAL_DECL_HEAD_RE.finditer(masked):
        pos, name, rhs_start = m.start(1), m.group(1), m.end()
        end = _initializer_end(masked, rhs_start)
        while end != -1:
            out.append((pos, name, masked[rhs_start:end]))
            nxt = _NEXT_DECLARATOR_RE.match(masked, end + 1)
            if masked[end] == ";" or nxt is None:
                break
            pos, name, rhs_start = nxt.start(1), nxt.group(1), nxt.end()
            end = _initializer_end(masked, rhs_start)
    return out


def _extract_standalone_vars(cleaned_args: str) -> list[str]:
    """提取作为独立值传递（或调用 .toString()）的变量名，用于整对象 POJO 与局部污点判定。"""
    return list(dict.fromkeys(_STANDALONE_VAR_RE.findall(cleaned_args)))


def _extract_tainted_locals(
    masked: str,
    scopes: list[tuple[int, int]],
    catalog: SensitiveCatalog,
    mask_res: list[re.Pattern],
    safe_wrapper_re: re.Pattern,
    clean_decls: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, list[tuple[int, int, str, Any]]]:
    """轻量 1 跳方法内局部变量污点：追踪 `String msg = ... + password;`、`String json = toJsonString(...);`，以及局部变量的普通再赋值
    `msg = MaskUtil.mask(msg);`——后面的赋值盖住前面的，离日志最近的那条算数。clean_decls 是参数 / 先声明后赋值 / 增强 for 的声明，
    这些变量的再赋值同样跟踪；字段的不跟踪（字段的数据流跨方法，按文本顺序算会误报）。
    再赋值让变量变脏，管到变量声明的作用域结束；让它变干净，只在再赋值所在的块里算数——`if (c) { s = "safe"; }` 之后 s 可能还是脏的。
    再赋值的右边引用了脏的局部变量（`s = s.trim()`、`t = s + x`）时沿用它的污点。"""
    n = len(masked)
    type_bodies = _type_body_opens(masked)
    typed = _typed_declarations(masked)                              # 带初始化式的声明（多声明符的每一段各算一条）
    declared_locals: dict[str, list[tuple[int, int]]] = {}
    for decl_pos, name, _rhs in typed:
        declared_locals.setdefault(name, []).append((decl_pos, _enclosing_scope_end(decl_pos, scopes, n)))
    for name, decls in (clean_decls or {}).items():
        declared_locals.setdefault(name, []).extend(decls)
    tracked: dict[str, list[tuple[int, int]]] = {}
    for name, decls in declared_locals.items():
        for decl_pos, scope_end in decls:
            # 声明所在的最内层花括号不是类型体才是局部变量（参数的声明在方法体左花括号之前，按作用域终点找回去）
            body_open = next((start for start, end in scopes if end == scope_end), None)
            if body_open is not None and body_open not in type_bodies:
                tracked.setdefault(name, []).append((decl_pos, scope_end))

    assignments: list[tuple[int, str, str, tuple[int, int] | None]] = []     # (位置, 变量名, 右边, 声明的作用域；带类型的声明是 None)
    assignments.extend((decl_pos, name, rhs, None) for decl_pos, name, rhs in typed)
    typed_starts = {decl_pos for decl_pos, _, _ in typed}
    for m in _LOCAL_REASSIGN_HEAD_RE.finditer(masked):
        if m.start(1) in typed_starts:       # 声明自己的 `名字 = 初始化式` 也长得像再赋值（初始化式里面的再赋值不算）
            continue
        declared = _local_declaration(m.group(1), m.start(1), tracked)
        rhs = _reassignment_rhs(masked, m.end()) if declared is not None else None
        if rhs is not None:
            assignments.append((m.start(1), m.group(1), rhs, declared))

    tainted: dict[str, list[tuple[int, int, str, Any]]] = {}
    for assign_pos, var_name, rhs, declared in sorted(assignments, key=lambda a: a[0]):
        block_end = _enclosing_scope_end(assign_pos, scopes, n)
        rhs_clean = _strip_safe_expressions(rhs, mask_res, safe_wrapper_re)
        idents = _extract_log_value_identifiers(rhs_clean)
        inherited = [prior for ident in idents if (prior := _resolve_taint(ident, assign_pos, tainted)) is not None] if declared else []
        if _has_unsafe_json_call(rhs_clean, catalog) or any(prior[0] == "json" for prior in inherited):
            tainted.setdefault(var_name, []).append((assign_pos, declared[1] if declared else block_end, "json", None))
            continue
        high_hits: list[tuple[str, str, Any]] = [hit for prior in inherited for hit in prior[1] or ()]
        for ident in idents:
            res = catalog.classify_identifier(ident)
            if res is not None and res[0] == "high":
                high_hits.append((ident, res[1], res[2]))
        scope_end = declared[1] if declared and high_hits else block_end     # 变脏管到声明的作用域结束，变干净只管到所在块结束
        # 没命中的赋值也记一条「干净」：后面的日志引用它时，不能被外层（如类级字段）同名污点带偏
        tainted.setdefault(var_name, []).append((assign_pos, scope_end, "high" if high_hits else "clean", high_hits or None))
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
        end_pos = _matching_paren(masked, m.end() - 1)
        start_line = bisect.bisect_right(line_starts, m.start())
        end_line = bisect.bisect_right(line_starts, end_pos)
        span = (m.start(), end_pos)
        seen_spans.add(span)
        calls.append((start_line, end_line, m.start(), masked[m.end():end_pos], source[m.start():end_pos + 1]))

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
    pojo_by_package: dict[str, dict[str, set[str]]] | None = None,
    masked: str | None = None,
) -> list[Finding]:
    """扫描单个 Java 文件的日志输出合规性。pojo_sensitive_index 是本文件的「简单类名 → 敏感字段」视图；
    pojo_by_package 是按包分开的完整索引，用来认写明了包名的类型（com.a.UserDO）——写明的包不在索引里就不报，不退回本文件的视图。"""
    findings: list[Finding] = []
    if masked is None:                        # 调用方已经掩码过就不再重复（整份源码的掩码是大仓库里最贵的一步）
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
    mask_res, safe_wrapper_re = compile_strip_rules(config)

    scopes = _build_brace_scopes(masked)
    clean_decls: dict[str, list[tuple[int, int]]] = {}
    scoped_var_types = _extract_scoped_var_types(masked, scopes, set(pojo_sensitive_index), clean_decls)
    tainted_locals = _extract_tainted_locals(masked, scopes, catalog, mask_res, safe_wrapper_re, clean_decls)
    for name, decls in clean_decls.items():      # 参数 / 先声明后赋值 / 增强 for 的变量：声明处遮蔽外层同名污点
        tainted_locals.setdefault(name, []).extend((pos, end, "clean", None) for pos, end in decls)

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
        has_json_hit = _has_unsafe_json_call(cleaned_args, catalog) or bool(tainted_json_vars)
        if has_json_hit:
            sym = "JSON" if _has_unsafe_json_call(cleaned_args, catalog) else ", ".join(tainted_json_vars)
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
            # List<UserDO> / Map<String, List<UserDO>> 的 toString() 同样会打印元素 POJO；类型用途注解（@Size(...)）不是类型
            printable_type = _strip_non_printing_generics(vtype or "")
            plain_type = _ANNOTATION_RE.sub(" ", printable_type)
            for pkg, cls_name in sorted({(m.group(1) or "", m.group(2)) for m in _QUALIFIED_TYPE_RE.finditer(plain_type)}):
                # 写明了限定名就以它为准：对得上就是它（干净的话就是不报），对不上就是仓库外的类。外层类的短写法（OtherDTO.UserDO）
                # 在视图里——引擎按这个文件的 import 解析过，解析到干净的定义时是个空集合，不退回全局索引；包名、全限定名去全局索引精确找
                if pkg:
                    spelling = pkg + cls_name            # pkg 自带结尾的点
                    fields = pojo_sensitive_index[spelling] if spelling in pojo_sensitive_index else _qualified_fields(pojo_by_package, cls_name, pkg.rstrip("."))
                else:
                    fields = pojo_sensitive_index.get(cls_name)
                if fields:
                    pojo_hits.append((v, cls_name, fields))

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
