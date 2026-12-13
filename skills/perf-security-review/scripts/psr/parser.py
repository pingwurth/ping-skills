"""轻量多语言词法遮罩与 Java / MyBatis XML / SQL 结构解析器（纯标准库，1:1 保留字符偏移与行号）。"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

_TYPE_DECL_RE = re.compile(r"\b(?P<kind>class|interface|enum|record)\s+(?P<name>[A-Za-z_$][\w$]*)\b")
_CONTROL_KEYWORDS = frozenset({
    "if", "else", "for", "while", "do", "switch", "case", "default",
    "try", "catch", "finally", "return", "throw", "new", "synchronized",
    "assert", "break", "continue", "package", "import", "yield", "record",
})
_MODIFIER_WORDS = frozenset({
    "public", "protected", "private", "abstract", "final", "static",
    "synchronized", "native", "strictfp", "transient", "volatile",
    "default", "sealed", "non-sealed",
})
_IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")
_PARTITION_HINT_RE = re.compile(
    r"\b(?:Lists|Iterables|ListUtils|CollectionUtils|CollUtil|CollectionUtil|PageUtil|StreamUtils|BatchUtil)\s*\.\s*(?:partition|split|chunk|batch)\b"
    r"|\.\s*subList\s*\(",
    re.IGNORECASE,
)
_MYBATIS_TAG_RE = re.compile(
    r"<(?P<tag>select|update|delete|insert|sql)\b(?P<attrs>[^>]*)>(?P<body>.*?)</(?P=tag)\s*>",
    re.IGNORECASE | re.DOTALL,
)
_XML_ID_RE = re.compile(r'\bid\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def build_line_starts(text: str) -> list[int]:
    starts = [0]
    pos = 0
    while True:
        idx = text.find("\n", pos)
        if idx == -1:
            break
        starts.append(idx + 1)
        pos = idx + 1
    return starts


def split_lines_lf(text: str) -> list[str]:
    """仅按 \\n 切分行（与 git diff / build_line_starts 严格 1:1 对齐，不因 \\f/\\v/\\u2028 漂移）。"""
    if not text:
        return []
    raw = text.split("\n")
    if raw and raw[-1] == "":
        raw.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in raw]


def split_ident_tokens(name: str) -> list[str]:
    """按驼峰与下划线/连字符拆分为小写词元列表（用于词边界匹配，避免子串误伤）。"""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    return [t.lower() for t in re.split(r"[^A-Za-z0-9]+", s) if t]


def offset_to_line(line_starts: list[int], pos: int) -> int:
    if pos < 0:
        return 1
    return bisect.bisect_right(line_starts, pos)


def _blank_preserve_newlines(chunk: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in chunk)


def mask_c_like(source: str, *, mask_strings: bool = True, allow_backtick: bool = False) -> str:
    """遮罩 C 系语言（Java/JS/TS）的注释与可选字符串字面量，保持 1:1 偏移与换行。"""
    n = len(source)
    out: list[str] = []
    i = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        # 行注释 //
        if ch == "/" and nxt == "/":
            j = source.find("\n", i + 2)
            end = n if j == -1 else j
            out.append(" " * (end - i))
            i = end
            continue

        # 块注释 /* ... */
        if ch == "/" and nxt == "*":
            j = source.find("*/", i + 2)
            end = n if j == -1 else j + 2
            out.append(_blank_preserve_newlines(source[i:end]))
            i = end
            continue

        # Java 文本块 """ ... """
        if ch == '"' and source[i:i + 3] == '"""':
            j = i + 3
            while j < n:
                if source[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if source[j:j + 3] == '"""':
                    j += 3
                    break
                j += 1
            chunk = source[i:j]
            out.append(_blank_preserve_newlines(chunk) if mask_strings else chunk)
            i = j
            continue

        # 普通字符串 / 字符字面量
        if ch in ('"', "'") or (allow_backtick and ch == "`"):
            quote = ch
            j = i + 1
            while j < n:
                c = source[j]
                if c == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c == quote:
                    j += 1
                    break
                if quote != "`" and c == "\n":
                    break
                j += 1
            chunk = source[i:j]
            out.append(_blank_preserve_newlines(chunk) if mask_strings else chunk)
            i = j
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def mask_python(source: str, *, mask_strings: bool = True) -> str:
    """遮罩 Python 注释与可选字符串字面量，保持 1:1 偏移与换行。"""
    n = len(source)
    out: list[str] = []
    i = 0
    while i < n:
        ch = source[i]
        if ch == "#":
            j = source.find("\n", i + 1)
            end = n if j == -1 else j
            out.append(" " * (end - i))
            i = end
            continue
        if ch in ('"', "'"):
            triple = source[i:i + 3] in ('"""', "'''")
            delim = source[i:i + 3] if triple else ch
            j = i + len(delim)
            while j < n:
                if source[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if triple:
                    if source[j:j + 3] == delim:
                        j += 3
                        break
                else:
                    if source[j] == ch:
                        j += 1
                        break
                    if source[j] == "\n":
                        break
                j += 1
            chunk = source[i:j]
            out.append(_blank_preserve_newlines(chunk) if mask_strings else chunk)
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def mask_sql(source: str, *, mask_strings: bool = True) -> str:
    """遮罩 SQL 注释（-- / /* */ / #）与可选单/双引号字面量，保持 1:1 偏移与换行。"""
    n = len(source)
    out: list[str] = []
    i = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if (ch == "-" and nxt == "-") or ch == "#":
            j = source.find("\n", i + 1)
            end = n if j == -1 else j
            out.append(" " * (end - i))
            i = end
            continue
        if ch == "/" and nxt == "*":
            j = source.find("*/", i + 2)
            end = n if j == -1 else j + 2
            out.append(_blank_preserve_newlines(source[i:end]))
            i = end
            continue
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            while j < n:
                c = source[j]
                if c == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c == quote:
                    if j + 1 < n and source[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            chunk = source[i:j]
            out.append(_blank_preserve_newlines(chunk) if mask_strings else chunk)
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def mask_xml_comments(source: str) -> str:
    """将 XML 注释 <!-- ... --> 替换为空格并保留换行。"""
    return _XML_COMMENT_RE.sub(lambda m: _blank_preserve_newlines(m.group(0)), source)


def find_matching_delim(masked: str, open_pos: int, open_ch: str, close_ch: str, limit: int | None = None) -> int:
    """在已遮罩文本中寻找匹配的闭合括号位置；未找到返回 -1。"""
    n = len(masked) if limit is None else min(len(masked), limit)
    if open_pos < 0 or open_pos >= n or masked[open_pos] != open_ch:
        return -1
    depth = 0
    for i in range(open_pos, n):
        c = masked[i]
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return -1


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """按顶层分隔符切分（忽略 () / {} / [] / <> 嵌套内部）。"""
    parts: list[str] = []
    paren = brace = bracket = angle = 0
    start = 0
    for i, ch in enumerate(text):
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        elif ch == sep and paren == 0 and brace == 0 and bracket == 0 and angle == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def strip_annotations(masked_text: str) -> str:
    """从已遮罩文本中剥离所有 @Annotation / @Annotation(...) 片段。"""
    out: list[str] = []
    n = len(masked_text)
    i = 0
    while i < n:
        if masked_text[i] == "@":
            j = i + 1
            while j < n and (masked_text[j].isalnum() or masked_text[j] in "._$"):
                j += 1
            k = j
            while k < n and masked_text[k].isspace():
                k += 1
            if k < n and masked_text[k] == "(":
                close = find_matching_delim(masked_text, k, "(", ")")
                i = (close + 1) if close != -1 else n
            else:
                i = j
            out.append(" ")
            continue
        out.append(masked_text[i])
        i += 1
    return "".join(out)


def extract_annotations_in_span(original: str, masked: str, start: int, end: int) -> list[str]:
    """提取指定区间顶层的所有完整注解文本（从原始源码切片以保留字符串参数）。"""
    annots: list[str] = []
    i = start
    paren = brace = 0
    while i < end:
        ch = masked[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch == "@" and paren == 0 and brace == 0:
            j = i + 1
            while j < end and (masked[j].isalnum() or masked[j] in "._$"):
                j += 1
            if j > i + 1:
                k = j
                while k < end and masked[k].isspace():
                    k += 1
                if k < end and masked[k] == "(":
                    close = find_matching_delim(masked, k, "(", ")", limit=end)
                    if close != -1:
                        annots.append(original[i:close + 1].strip())
                        i = close + 1
                        continue
                annots.append(original[i:j].strip())
                i = j
                continue
        i += 1
    return annots


def annotation_simple_name(annot: str) -> str:
    """提取注解的简单类名，如 @org.springframework.PreAuthorize(...) -> PreAuthorize。"""
    s = annot.lstrip("@").split("(", 1)[0].strip()
    return s.rsplit(".", 1)[-1]


def extract_annotation_paths(annot: str) -> list[str]:
    """从 @RequestMapping / @GetMapping 等注解中提取 URL 路径字面量列表。"""
    lp = annot.find("(")
    if lp == -1:
        return [""]
    inner = annot[lp + 1:annot.rfind(")")]
    # 优先匹配 value= / path=，否则匹配首个位置参数
    m_named = re.search(r"\b(?:value|path)\s*=\s*(\{[^}]*\}|\"[^\"]*\")", inner)
    target = m_named.group(1) if m_named else inner.split(",", 1)[0]
    if "=" in target and not m_named:
        return [""]
    paths = re.findall(r'"([^"]*)"', target)
    return paths if paths else [""]


def normalize_type_expr(raw: str) -> str:
    return re.sub(r"\s+", "", raw.strip())


_SPRING_SIMPLE_PARAM_TYPES = frozenset({
    "byte", "short", "int", "long", "float", "double", "boolean", "char",
    "Byte", "Short", "Integer", "Long", "Float", "Double", "Boolean", "Character",
    "String", "BigDecimal", "BigInteger", "UUID", "Date", "LocalDate", "LocalDateTime", "LocalTime", "Instant",
})
_NON_CLIENT_PARAM_ANNOTS = frozenset({
    "RequestHeader", "CookieValue", "SessionAttribute", "RequestAttribute", "ModelAttribute", "AuthenticationPrincipal",
})


@dataclass
class JavaParamInfo:
    name: str
    type_name: str
    annotations: list[str] = field(default_factory=list)

    @property
    def is_required_request_param(self) -> bool:
        annot_names = {annotation_simple_name(a) for a in self.annotations}
        for a in self.annotations:
            sname = annotation_simple_name(a)
            if sname == "RequestParam":
                if re.search(r"\brequired\s*=\s*false\b", a) or re.search(r"\bdefaultValue\s*=", a):
                    return False
                return True
            if sname in ("PathVariable", "RequestBody"):
                if re.search(r"\brequired\s*=\s*false\b", a):
                    return False
                return True
        if annot_names & _NON_CLIENT_PARAM_ANNOTS:
            return False
        # Spring MVC 中未标注注解的简单类型参数默认按必填查询参数绑定（Optional / POJO / Servlet 对象除外）
        base_type = self.type_name.split("<", 1)[0].rsplit(".", 1)[-1]
        if base_type in _SPRING_SIMPLE_PARAM_TYPES:
            return True
        return False


@dataclass
class JavaFieldInfo:
    name: str
    type_name: str
    line: int
    is_static: bool = False
    is_final: bool = False
    annotations: list[str] = field(default_factory=list)


@dataclass
class JavaMethodInfo:
    name: str
    return_type: str
    params: list[JavaParamInfo]
    visibility: str
    is_static: bool
    annotations: list[str]
    start_line: int
    end_line: int
    body_start: int   # '{' 位置；抽象/接口无方法体时为 -1
    body_end: int     # '}' 位置；无方法体时为 -1
    annot_start_line: int = 0

    def __post_init__(self) -> None:
        if self.annot_start_line <= 0:
            self.annot_start_line = self.start_line


@dataclass
class JavaTypeInfo:
    name: str
    kind: str         # class | interface | enum | record
    annotations: list[str]
    start_line: int
    end_line: int
    body_start: int
    body_end: int
    fields: list[JavaFieldInfo] = field(default_factory=list)
    methods: list[JavaMethodInfo] = field(default_factory=list)

    def has_annotation(self, names: frozenset[str] | set[str]) -> bool:
        return any(annotation_simple_name(a) in names for a in self.annotations)


@dataclass
class JavaLoopInfo:
    kind: str             # for | while | do | forEach | stream
    header_line: int
    start_line: int
    end_line: int
    body_start: int
    body_end: int
    is_partition_loop: bool = False


@dataclass
class MyBatisBlock:
    tag: str              # select | update | delete | insert | sql
    block_id: str
    start_line: int
    end_line: int
    raw_body: str
    clean_body: str
    body_start_line: int = 0

    def __post_init__(self) -> None:
        if self.body_start_line <= 0:
            self.body_start_line = self.start_line


def _parse_params(raw_params: str, masked_params: str) -> list[JavaParamInfo]:
    if not masked_params.strip():
        return []
    result: list[JavaParamInfo] = []
    # 使用 masked_params 确定顶层逗号索引，同步切原串
    parts_spans: list[tuple[int, int]] = []
    paren = brace = bracket = angle = 0
    start = 0
    for i, ch in enumerate(masked_params):
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        elif ch == "," and paren == 0 and brace == 0 and bracket == 0 and angle == 0:
            parts_spans.append((start, i))
            start = i + 1
    parts_spans.append((start, len(masked_params)))

    for s_idx, e_idx in parts_spans:
        m_part = masked_params[s_idx:e_idx]
        if not m_part.strip():
            continue
        annots = extract_annotations_in_span(raw_params, masked_params, s_idx, e_idx)
        clean = strip_annotations(m_part).strip()
        # 去掉 final 修饰
        clean = re.sub(r"\bfinal\s+", "", clean).strip()
        # 最后一个标识符为参数名（支持可变参数 ... 与数组 []）
        m_name = re.search(r"([A-Za-z_$][\w$]*)\s*(?:\[\s*\])?\s*$", clean)
        if not m_name:
            continue
        pname = m_name.group(1)
        ptype = clean[:m_name.start()].strip()
        if clean[m_name.end():].strip().startswith("["):
            ptype += "[]"
        result.append(JavaParamInfo(name=pname, type_name=normalize_type_expr(ptype), annotations=annots))
    return result


def _parse_field_decl(decl_no_annots: str) -> tuple[str, list[str], bool, bool] | None:
    s = decl_no_annots.rstrip(";").strip()
    if not s:
        return None
    parts = split_top_level(s, ",")
    first_lhs = parts[0].split("=", 1)[0].strip()
    if "(" in first_lhs:
        return None

    # 剥离修饰符
    tokens = first_lhs.split()
    is_static = False
    is_final = False
    while tokens and tokens[0] in _MODIFIER_WORDS:
        w = tokens.pop(0)
        if w == "static":
            is_static = True
        elif w == "final":
            is_final = True
    if len(tokens) < 2:
        return None

    rest = " ".join(tokens)
    m_first_name = re.search(r"([A-Za-z_$][\w$]*)\s*(?:\[\s*\])?\s*$", rest)
    if not m_first_name:
        return None
    first_name = m_first_name.group(1)
    if first_name in _CONTROL_KEYWORDS or first_name in _MODIFIER_WORDS:
        return None
    type_name = normalize_type_expr(rest[:m_first_name.start()])
    if not type_name or type_name in _CONTROL_KEYWORDS:
        return None

    names = [first_name]
    for extra in parts[1:]:
        lhs = extra.split("=", 1)[0].strip()
        lhs = re.sub(r"\[\s*\]", "", lhs).strip()
        if _IDENT_RE.match(lhs) and lhs not in _CONTROL_KEYWORDS:
            names.append(lhs)
    return type_name, names, is_static, is_final


def _parse_method_header(
    header_masked: str,
    header_raw: str,
    class_name: str,
) -> tuple[str, str, list[JavaParamInfo], str, bool] | None:
    """解析方法头（不含方法体），返回 (name, return_type, params, visibility, is_static) 或 None。"""
    # 找到方法参数表的左括号（剥离注解后的顶层 '('）
    clean_no_annots = strip_annotations(header_masked).strip()
    if not clean_no_annots or "=" in clean_no_annots.split("(", 1)[0]:
        return None

    # 在 header_masked 中定位非注解内的首个 '('
    n = len(header_masked)
    i = 0
    lp = -1
    while i < n:
        ch = header_masked[i]
        if ch == "@":
            j = i + 1
            while j < n and (header_masked[j].isalnum() or header_masked[j] in "._$"):
                j += 1
            k = j
            while k < n and header_masked[k].isspace():
                k += 1
            if k < n and header_masked[k] == "(":
                c = find_matching_delim(header_masked, k, "(", ")")
                i = (c + 1) if c != -1 else n
            else:
                i = j
            continue
        if ch == "(":
            lp = i
            break
        i += 1
    if lp == -1:
        return None
    rp = find_matching_delim(header_masked, lp, "(", ")")
    if rp == -1:
        return None

    before_lp = strip_annotations(header_masked[:lp]).strip()
    # 若前面有顶层类型声明关键字则是类/record 定义而非方法
    if _TYPE_DECL_RE.search(before_lp):
        return None

    m_name = re.search(r"([A-Za-z_$][\w$]*)\s*$", before_lp)
    if not m_name:
        return None
    method_name = m_name.group(1)
    if method_name in _CONTROL_KEYWORDS or method_name in _MODIFIER_WORDS:
        return None

    prefix = before_lp[:m_name.start()].strip()
    # 去掉泛型方法声明 <T extends ...>
    visibility = "package"
    is_static = False
    ret_tokens: list[str] = []
    # 先剥离前导修饰符与方法级类型参数
    idx = 0
    plen = len(prefix)
    while idx < plen:
        while idx < plen and prefix[idx].isspace():
            idx += 1
        if idx >= plen:
            break
        if prefix[idx] == "<":
            close_a = find_matching_delim(prefix, idx, "<", ">")
            idx = (close_a + 1) if close_a != -1 else plen
            continue
        m_w = re.match(r"[A-Za-z_$-]+", prefix[idx:])
        if m_w and m_w.group(0) in _MODIFIER_WORDS:
            w = m_w.group(0)
            if w in ("public", "protected", "private"):
                visibility = w
            elif w == "static":
                is_static = True
            idx += m_w.end()
            continue
        ret_tokens.append(prefix[idx:].strip())
        break

    ret_type = normalize_type_expr(" ".join(ret_tokens))
    # 构造函数：无返回类型且方法名等于类名
    if not ret_type:
        if method_name == class_name:
            ret_type = "<init>"
        else:
            return None

    params = _parse_params(header_raw[lp + 1:rp], header_masked[lp + 1:rp])
    return method_name, ret_type, params, visibility, is_static


def _extract_members_in_type(
    original: str,
    masked: str,
    line_starts: list[int],
    type_info: JavaTypeInfo,
    all_types: list[JavaTypeInfo],
) -> None:
    """扫描类型体内的顶层成员（字段、方法、嵌套类型）。"""
    body_s = type_info.body_start + 1
    body_e = type_info.body_end
    stmt_start = body_s
    i = body_s
    paren = 0
    brace = 0
    brace_is_init = False

    while i < body_e:
        ch = masked[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "{" and paren == 0:
            if brace == 0:
                header_masked = masked[stmt_start:i]
                header_raw = original[stmt_start:i]
                close_b = find_matching_delim(masked, i, "{", "}", limit=body_e + 1)
                if close_b == -1:
                    break

                clean_hdr = strip_annotations(header_masked).strip()
                # 1. 检查是否为字段数组/匿名类初始化块（含顶层 '=' 且非方法）
                before_eq = clean_hdr.split("=", 1)[0]
                if "=" in clean_hdr and "(" not in before_eq:
                    brace_is_init = True
                    brace += 1
                    i += 1
                    continue

                # 2. 嵌套类/接口/枚举/record
                m_nested = _TYPE_DECL_RE.search(clean_hdr)
                if m_nested and "(" not in clean_hdr[:m_nested.start()]:
                    annots = extract_annotations_in_span(original, masked, stmt_start, i)
                    nested = JavaTypeInfo(
                        name=m_nested.group("name"),
                        kind=m_nested.group("kind"),
                        annotations=annots,
                        start_line=offset_to_line(line_starts, stmt_start + len(header_masked) - len(header_masked.lstrip())),
                        end_line=offset_to_line(line_starts, close_b),
                        body_start=i,
                        body_end=close_b,
                    )
                    if nested.kind == "record":
                        _extract_record_components(original, masked, line_starts, stmt_start, i, nested)
                    all_types.append(nested)
                    _extract_members_in_type(original, masked, line_starts, nested, all_types)
                    i = close_b + 1
                    stmt_start = i
                    continue

                # 3. 带方法体的方法
                parsed_m = _parse_method_header(header_masked, header_raw, type_info.name)
                if parsed_m is not None:
                    mname, rtype, params, vis, is_st = parsed_m
                    annots = extract_annotations_in_span(original, masked, stmt_start, i)
                    m_pos = re.search(rf"\b{re.escape(mname)}\b", header_masked)
                    sig_pos = stmt_start + (m_pos.start() if m_pos else 0)
                    lead_off = stmt_start + (len(header_masked) - len(header_masked.lstrip()))
                    sig_line = offset_to_line(line_starts, sig_pos)
                    annot_line = offset_to_line(line_starts, lead_off) if annots else sig_line
                    type_info.methods.append(
                        JavaMethodInfo(
                            name=mname,
                            return_type=rtype,
                            params=params,
                            visibility=vis,
                            is_static=is_st,
                            annotations=annots,
                            start_line=sig_line,
                            end_line=offset_to_line(line_starts, close_b),
                            body_start=i,
                            body_end=close_b,
                            annot_start_line=min(annot_line, sig_line),
                        )
                    )
                    i = close_b + 1
                    stmt_start = i
                    continue

                # 4. static { ... } / 实例初始化块，直接跳过
                i = close_b + 1
                stmt_start = i
                continue
            brace += 1
        elif ch == "}" and paren == 0:
            brace = max(0, brace - 1)
            if brace == 0 and not brace_is_init:
                stmt_start = i + 1
            if brace == 0:
                brace_is_init = False
        elif ch == ";" and paren == 0 and brace == 0:
            stmt_masked = masked[stmt_start:i + 1]
            stmt_raw = original[stmt_start:i + 1]
            clean = strip_annotations(stmt_masked).strip()
            if clean:
                # 抽象 / 接口方法声明（无方法体）
                parsed_m = _parse_method_header(stmt_masked[:-1], stmt_raw[:-1], type_info.name)
                if parsed_m is not None:
                    mname, rtype, params, vis, is_st = parsed_m
                    if type_info.kind == "interface" and vis == "package":
                        vis = "public"
                    annots = extract_annotations_in_span(original, masked, stmt_start, i)
                    m_pos = re.search(rf"\b{re.escape(mname)}\b", stmt_masked)
                    sig_pos = stmt_start + (m_pos.start() if m_pos else 0)
                    lead_off = stmt_start + (len(stmt_masked) - len(stmt_masked.lstrip()))
                    ln = offset_to_line(line_starts, sig_pos)
                    annot_line = offset_to_line(line_starts, lead_off) if annots else ln
                    type_info.methods.append(
                        JavaMethodInfo(
                            name=mname,
                            return_type=rtype,
                            params=params,
                            visibility=vis,
                            is_static=is_st,
                            annotations=annots,
                            start_line=ln,
                            end_line=offset_to_line(line_starts, i),
                            body_start=-1,
                            body_end=-1,
                            annot_start_line=min(annot_line, ln),
                        )
                    )
                else:
                    parsed_f = _parse_field_decl(clean)
                    if parsed_f is not None:
                        ftype, fnames, is_st, is_fin = parsed_f
                        annots = extract_annotations_in_span(original, masked, stmt_start, i)
                        search_from = stmt_start
                        for fname in fnames:
                            m_fn = re.search(rf"\b{re.escape(fname)}\b", masked[search_from:i + 1])
                            pos = search_from + m_fn.start() if m_fn else stmt_start
                            if m_fn:
                                search_from = search_from + m_fn.end()
                            type_info.fields.append(
                                JavaFieldInfo(
                                    name=fname,
                                    type_name=ftype,
                                    line=offset_to_line(line_starts, pos),
                                    is_static=is_st,
                                    is_final=is_fin,
                                    annotations=annots,
                                )
                            )
            stmt_start = i + 1
        i += 1


def _extract_record_components(
    original: str,
    masked: str,
    line_starts: list[int],
    hdr_start: int,
    body_open: int,
    type_info: JavaTypeInfo,
) -> None:
    m_rec = re.search(rf"\brecord\s+{re.escape(type_info.name)}\b", masked[hdr_start:body_open])
    if not m_rec:
        return
    lp = masked.find("(", hdr_start + m_rec.end(), body_open)
    if lp == -1:
        return
    rp = find_matching_delim(masked, lp, "(", ")", limit=body_open)
    if rp == -1:
        return
    ln = offset_to_line(line_starts, lp)
    for p in _parse_params(original[lp + 1:rp], masked[lp + 1:rp]):
        type_info.fields.append(
            JavaFieldInfo(
                name=p.name,
                type_name=p.type_name,
                line=ln,
                is_static=False,
                is_final=True,
                annotations=p.annotations,
            )
        )


def parse_java_source(source: str) -> tuple[str, list[int], list[JavaTypeInfo]]:
    """解析 Java 源文件，返回 (masked_source, line_starts, types)。"""
    masked = mask_c_like(source, mask_strings=True)
    line_starts = build_line_starts(source)
    types: list[JavaTypeInfo] = []
    n = len(masked)
    i = 0
    stmt_start = 0
    paren = 0

    while i < n:
        ch = masked[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == ";" and paren == 0:
            stmt_start = i + 1
        elif ch == "{" and paren == 0:
            close_b = find_matching_delim(masked, i, "{", "}")
            if close_b == -1:
                break
            header_masked = masked[stmt_start:i]
            clean_hdr = strip_annotations(header_masked).strip()
            m_td = _TYPE_DECL_RE.search(clean_hdr)
            if m_td:
                annots = extract_annotations_in_span(source, masked, stmt_start, i)
                lead_off = stmt_start + (len(header_masked) - len(header_masked.lstrip()))
                tinfo = JavaTypeInfo(
                    name=m_td.group("name"),
                    kind=m_td.group("kind"),
                    annotations=annots,
                    start_line=offset_to_line(line_starts, lead_off),
                    end_line=offset_to_line(line_starts, close_b),
                    body_start=i,
                    body_end=close_b,
                )
                if tinfo.kind == "record":
                    _extract_record_components(source, masked, line_starts, stmt_start, i, tinfo)
                types.append(tinfo)
                _extract_members_in_type(source, masked, line_starts, tinfo, types)
            i = close_b + 1
            stmt_start = i
            continue
        i += 1
    return masked, line_starts, types


def extract_java_loops(
    original: str,
    masked: str,
    line_starts: list[int],
    start_idx: int,
    end_idx: int,
) -> list[JavaLoopInfo]:
    """在指定 Java 方法体区间内提取全部循环与流式遍历块（for / while / do / forEach / stream.map）。"""
    loops: list[JavaLoopInfo] = []
    segment = masked[start_idx:end_idx]

    # 1. for (...) / while (...)
    for m in re.finditer(r"\b(for|while)\s*\(", segment):
        kw = m.group(1)
        kw_abs = start_idx + m.start()
        lp = start_idx + m.end() - 1
        rp = find_matching_delim(masked, lp, "(", ")", limit=end_idx)
        if rp == -1:
            continue
        # 跳过 do { ... } while (...); 尾部的 while
        if kw == "while":
            prev_non_ws = kw_abs - 1
            while prev_non_ws >= start_idx and masked[prev_non_ws].isspace():
                prev_non_ws -= 1
            if prev_non_ws >= start_idx and masked[prev_non_ws] == "}":
                after_rp = rp + 1
                while after_rp < end_idx and masked[after_rp].isspace():
                    after_rp += 1
                if after_rp < end_idx and masked[after_rp] == ";":
                    continue

        k = rp + 1
        while k < end_idx and masked[k].isspace():
            k += 1
        if k >= end_idx:
            continue
        if masked[k] == "{":
            close_b = find_matching_delim(masked, k, "{", "}", limit=end_idx)
            if close_b == -1:
                continue
            b_start, b_end = k, close_b
        else:
            # 单行/单语句循环体
            semi = masked.find(";", k, end_idx)
            if semi == -1:
                continue
            b_start, b_end = k, semi

        hdr_text = original[max(start_idx, kw_abs - 120):rp + 1]
        loops.append(
            JavaLoopInfo(
                kind=kw,
                header_line=offset_to_line(line_starts, kw_abs),
                start_line=offset_to_line(line_starts, b_start),
                end_line=offset_to_line(line_starts, b_end),
                body_start=b_start,
                body_end=b_end,
                is_partition_loop=bool(_PARTITION_HINT_RE.search(hdr_text)),
            )
        )

    # 2. do { ... } while (...);
    for m in re.finditer(r"\bdo\s*\{", segment):
        kw_abs = start_idx + m.start()
        open_b = start_idx + m.end() - 1
        close_b = find_matching_delim(masked, open_b, "{", "}", limit=end_idx)
        if close_b == -1:
            continue
        loops.append(
            JavaLoopInfo(
                kind="do",
                header_line=offset_to_line(line_starts, kw_abs),
                start_line=offset_to_line(line_starts, open_b),
                end_line=offset_to_line(line_starts, close_b),
                body_start=open_b,
                body_end=close_b,
                is_partition_loop=False,
            )
        )

    # 3. .forEach(...) / .map(...) / .flatMap(...) / .filter(...)
    for m in re.finditer(r"\.\s*(forEach|forEachOrdered|map|flatMap|filter|peek)\s*\(", segment):
        op = m.group(1)
        call_abs = start_idx + m.start()
        lp = start_idx + m.end() - 1
        rp = find_matching_delim(masked, lp, "(", ")", limit=end_idx)
        if rp == -1:
            continue
        inner = masked[lp + 1:rp]
        # map/filter 仅在处于流式调用链（含 -> 或 ::）时视为遍历循环
        if op not in ("forEach", "forEachOrdered") and "->" not in inner and "::" not in inner:
            continue
        # 避免 Optional.map(...) 误判：前面出现 Optional.of / ofNullable / findFirst / findAny 且无 stream()
        prefix_ctx = original[max(start_idx, call_abs - 100):call_abs]
        if op in ("map", "flatMap", "filter") and re.search(r"\b(?:Optional\.|findFirst\s*\(|findAny\s*\()", prefix_ctx):
            if ".stream(" not in prefix_ctx:
                continue
        hdr_text = original[max(start_idx, call_abs - 120):lp + 1]
        loops.append(
            JavaLoopInfo(
                kind="forEach" if op.startswith("forEach") else "stream",
                header_line=offset_to_line(line_starts, call_abs),
                start_line=offset_to_line(line_starts, lp),
                end_line=offset_to_line(line_starts, rp),
                body_start=lp,
                body_end=rp,
                is_partition_loop=bool(_PARTITION_HINT_RE.search(hdr_text)),
            )
        )

    return loops


def extract_mybatis_blocks(source: str) -> list[MyBatisBlock]:
    """提取 MyBatis Mapper XML 中的 <select>/<update>/<delete>/<insert>/<sql> 语句块及准确行号。"""
    clean = mask_xml_comments(source)
    line_starts = build_line_starts(source)
    blocks: list[MyBatisBlock] = []
    for m in _MYBATIS_TAG_RE.finditer(clean):
        tag = m.group("tag").lower()
        attrs = m.group("attrs")
        m_id = _XML_ID_RE.search(attrs)
        block_id = m_id.group(1) if m_id else f"<{tag}>"
        s_off = m.start("body")
        e_off = m.end("body")
        blocks.append(
            MyBatisBlock(
                tag=tag,
                block_id=block_id,
                start_line=offset_to_line(line_starts, m.start()),
                end_line=offset_to_line(line_starts, m.end()),
                raw_body=source[s_off:e_off],
                clean_body=clean[s_off:e_off],
                body_start_line=offset_to_line(line_starts, s_off),
            )
        )
    return blocks
