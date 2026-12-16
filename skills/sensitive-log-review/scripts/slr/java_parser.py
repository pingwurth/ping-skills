"""轻量 Java 词法解析器：类/record 声明、类作用域注解、字段/多声明符、字段注释与手写 toString 检测。"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from pathlib import Path

from slr.models import split_lines

_CLASS_MODIFIERS = frozenset({
    "public", "protected", "private", "abstract", "final",
    "static", "strictfp", "sealed", "non-sealed",
})
_TYPE_DECL_RE = re.compile(
    r"\b(?P<kind>class|interface|enum|record)\s+(?P<name>[A-Za-z_$][\w$]*)\b"
)
_MANUAL_TOSTRING_RE = re.compile(
    r"\bpublic\s+(?:(?:final|synchronized|strictfp)\s+)*String\s+toString\s*\(\s*\)"
)
_MODIFIERS_PREFIX_RE = re.compile(
    r"^(?:(?:public|protected|private|static|final|transient|volatile)\s+)*"
)
_IDENT_NAME_RE = re.compile(r"^[A-Za-z_$][\w$]*$")
_CONTROL_KEYWORDS = frozenset({
    "return", "throw", "new", "case", "package", "import",
    "if", "for", "while", "switch", "catch", "else", "do", "try",
})


_SPRING_NON_POJO_RE = re.compile(
    r"@(?:\w+\.)*(?:Controller|RestController|Service|Repository|Mapper|Configuration|AutoConfiguration"
    r"|Aspect|Component|SpringBootApplication|ControllerAdvice|RestControllerAdvice|WebFilter)\b"
)
_POJO_MARKER_RE = re.compile(r"@(?:\w+\.)*(?:ConfigurationProperties|Data|Value)\b")
_LOMBOK_TOSTRING_RE = re.compile(r"@(?:\w+\.)*(?:Data|Value|ToString)\b")
# 文档注解逐个参数解析：前面的参数字符串里带括号 / 逗号（example = "(a, b)"）不影响后面的说明
_DOC_ANNOT_HEAD_RE = re.compile(r"^@(?:[\w.]+\.)*(Schema|ApiModelProperty)\b\s*\(", re.S)
_DOC_ANNOT_ARG_RE = re.compile(r'(?:^|,)\s*(?:(\w+)\s*=\s*)?"((?:[^"\\]|\\.)*)"(?:\s*\+\s*(?:"(?:[^"\\]|\\.)*"|[\w.$]+))*\s*(?=,|$)', re.S)      # "卡号" + "（必填）"：编译期常量拼接，至少第一段字面量要认
_DOC_ANNOT_REF_RE = re.compile(r"(?:^|,)\s*(\w+)\s*=\s*[\w.$]+(?:\s*\+\s*[\w.$]+)*\s*(?=,|$)")
_DOC_VALUE_KEYS = {"Schema": ("description", "title"), "ApiModelProperty": ("value", "notes", None)}


@dataclass
class JavaFieldInfo:
    name: str
    type_name: str
    line: int
    annotations: list[str] = field(default_factory=list)
    comment: str = ""
    is_static: bool = False
    is_final: bool = False
    has_doc_annotation: bool = False

    @property
    def has_tostring_exclude(self) -> bool:
        return any(re.search(r"@(?:\w+\.)*ToString\.Exclude\b", a) for a in self.annotations)

    @property
    def has_tostring_include(self) -> bool:
        return any(re.search(r"@(?:\w+\.)*ToString\.Include\b", a) for a in self.annotations)


@dataclass
class JavaClassInfo:
    name: str
    kind: str                   # class | interface | enum | record
    line: int
    end_line: int = 0
    annotations: list[str] = field(default_factory=list)
    annotation_line: int = 0   # 类声明上方注解块的起始行（多行注解按真实行算）；没有注解时为 0
    parents: list[str] = field(default_factory=list)
    has_manual_tostring: bool = False
    manual_tostring_body: str = ""
    fields: list[JavaFieldInfo] = field(default_factory=list)

    @property
    def generates_tostring(self) -> bool:
        return self.kind == "record" or any(_LOMBOK_TOSTRING_RE.search(a) for a in self.annotations)

    @property
    def is_spring_bean_only(self) -> bool:
        return any(_SPRING_NON_POJO_RE.search(a) for a in self.annotations) and not any(
            _POJO_MARKER_RE.search(a) for a in self.annotations
        )


def mask_comments_and_literals(source: str) -> str:
    """将注释和字符串/字符字面量替换为等长空格（保留换行符），保持偏移与行号不变。"""
    out: list[str] = []
    n = len(source)
    i = 0
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out.extend((" ", " "))
            i += 2
            while i < n:
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    out.extend((" ", " "))
                    i += 2
                    break
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue
        if source[i:i + 3] == '"""':
            out.extend((" ", " ", " "))
            i += 3
            while i < n:
                if source[i:i + 3] == '"""':
                    out.extend((" ", " ", " "))
                    i += 3
                    break
                if source[i] == "\\" and i + 1 < n:     # \" 不结束文本块；文件在反斜杠处截断时没有下一个字符
                    out.append(" ")
                    i += 1
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(" ")
            i += 1
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    out.extend((" ", "\n" if source[i + 1] == "\n" else " "))
                    i += 2
                    continue
                out.append("\n" if c == "\n" else " ")
                i += 1
                if c == quote:
                    break
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_annotations(text: str) -> str:
    """从掩码后的语句中剥离全部 `@Name` / `@Name(...)` 注解，保留主体声明。"""
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "@":
            i += 1
            while i < n and (text[i].isalnum() or text[i] in "._$"):
                i += 1
            j = i
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] == "(":
                depth = 1
                j += 1
                while j < n and depth > 0:
                    if text[j] == "(":
                        depth += 1
                    elif text[j] == ")":
                        depth -= 1
                    j += 1
                i = j
            out.append(" ")
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _generic_still_open(text: str, sep_pos: int) -> bool:
    """顶层分隔符处 `<` 尚未闭合：其后先遇到 `>` 才是真泛型（Map<String, Integer>），先遇到 `=` / `;` 就是比较运算。
    括号里的内容整体跳过：类型用途注解形如 @Size(max = 8)，其中的 `=` 不算比较运算。"""
    depth = 0
    for i in range(sep_pos + 1, len(text)):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in ">;=":
            return ch == ">"
    return False


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """按顶层分隔符拆分（忽略 <> / () / [] / {} 内部）。"""
    parts: list[str] = []
    depth_angle = depth_paren = depth_brack = depth_brace = 0
    start = 0
    for i, ch in enumerate(text):
        if ch == "<":
            depth_angle += 1
        elif ch == ">" and depth_angle > 0:
            depth_angle -= 1
        elif ch == "(":
            depth_paren += 1
        elif ch == ")" and depth_paren > 0:
            depth_paren -= 1
        elif ch == "[":
            depth_brack += 1
        elif ch == "]" and depth_brack > 0:
            depth_brack -= 1
        elif ch == "{":
            depth_brace += 1
        elif ch == "}" and depth_brace > 0:
            depth_brace -= 1
        elif ch == sep and depth_paren == depth_brack == depth_brace == 0:
            if depth_angle:
                if _generic_still_open(text, i):
                    continue
                depth_angle = 0                # 初始化式里没闭合的 `<` 是比较运算（a < b），不是泛型
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def _extract_annotations_before(masked: str, original: str, position: int) -> tuple[list[str], int]:
    """从 position 向前提取紧邻的注解 → (原始源码中的注解文本（保留引号参数）, 注解块的起始偏移)。"""
    annotations: list[str] = []
    block_start = position
    pos = position
    while pos > 0:
        while pos > 0 and masked[pos - 1].isspace():
            pos -= 1
        if pos > 0 and masked[pos - 1] == ")":
            depth = 1
            end = pos
            pos -= 1
            while pos > 0 and depth > 0:
                if masked[pos - 1] == ")":
                    depth += 1
                elif masked[pos - 1] == "(":
                    depth -= 1
                pos -= 1
            while pos > 0 and (masked[pos - 1].isalnum() or masked[pos - 1] in "._$"):
                pos -= 1
            if pos > 0 and masked[pos - 1] == "@":
                pos -= 1
                block_start = pos
                annotations.append(original[pos:end].strip())
                continue
            break
        end = pos
        while pos > 0 and (masked[pos - 1].isalnum() or masked[pos - 1] in "._$-"):    # non-sealed 的连字符属于修饰符单词
            pos -= 1
        if pos > 0 and masked[pos - 1] == "@":
            pos -= 1
            block_start = pos
            annotations.append(original[pos:end].strip())
            continue
        word = masked[pos:end].strip()
        if word in _CLASS_MODIFIERS:
            continue
        break
    return list(reversed(annotations)), block_start


def _find_matching_delim(masked: str, open_pos: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for i in range(open_pos, len(masked)):
        if masked[i] == open_ch:
            depth += 1
        elif masked[i] == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return len(masked) - 1


def _extract_preceding_comment(orig_lines: list[str], masked_lines: list[str], line_no: int) -> str:
    """提取字段声明上方紧邻（不跨空行）的 Javadoc/行注释，以及同行尾部的真实行注释。"""
    parts: list[str] = []
    # 1. 同行尾注释：通过对比原始行与掩码行定位真实 //（忽略字符串字面量内的 //）
    if 1 <= line_no <= len(orig_lines):
        curr = orig_lines[line_no - 1]
        mcurr = masked_lines[line_no - 1] if line_no <= len(masked_lines) else ""
        search_from = 0
        while True:
            idx = curr.find("//", search_from)
            if idx == -1:
                break
            # 若该 // 在掩码行中被抹成了空格，且前面不是字符串内部（检查 // 前一个字符未被引号包围：
            # 简单且准确：真实 // 后整行到行尾在掩码行里全是空格）
            if idx + 2 <= len(mcurr) and mcurr[idx:].strip() == "":
                # 确认不是字符串内部（字符串闭合引号后通常还有 ; 等非空字符）
                parts.append(curr[idx + 2:].strip())
                break
            search_from = idx + 2

    # 2. 向上跳过注解（不跨空行），收集紧邻的注释块
    i = line_no - 2
    while i >= 0:
        s = orig_lines[i].strip()
        if not s:
            # 遇到空行即停止，不把分节注释挂到下方的字段
            return " ".join(p for p in parts if p).strip()
        if s.startswith("@"):
            i -= 1
            continue
        # 不以 @ 开头：可能是一个折行注解的尾部（如 `nullable = false)`）。向上找到它的 @ 行，括号配平才算注解
        j, balance = i, 0
        while j >= 0:
            line_s = orig_lines[j].strip()
            # 遇到注释就停：夹在两个注解之间的注释属于这个字段，不能越过它跳到更上面去
            if not line_s or line_s.endswith(("{", "}", ";")) or line_s.startswith(("//", "/*", "*")):
                break
            balance += masked_lines[j].count("(") - masked_lines[j].count(")")
            if line_s.startswith("@"):
                break
            j -= 1
        if j < 0 or balance != 0 or not orig_lines[j].strip().startswith("@"):
            break
        i = j - 1

    if i >= 0:
        s = orig_lines[i].strip()
        if s.startswith("//"):
            buf: list[str] = []
            while i >= 0 and orig_lines[i].strip().startswith("//"):
                buf.append(orig_lines[i].strip().lstrip("/").strip())
                i -= 1
            parts.insert(0, " ".join(reversed(buf)))
        elif s.endswith("*/"):
            buf = []
            while i >= 0:
                line_s = orig_lines[i].strip()
                cleaned = re.sub(r"^/\*\*?|\*/$|^\*", "", line_s).strip()
                if cleaned:
                    buf.append(cleaned)
                if "/*" in line_s:
                    break
                i -= 1
            parts.insert(0, " ".join(reversed(buf)))

    return " ".join(p for p in parts if p).strip()


def extract_annotations_in_text(raw: str, masked: str) -> list[str]:
    """基于掩码文本的括号配平提取原始文本中的全部 `@Name` / `@Name(...)` 注解。"""
    annots: list[str] = []
    n = len(masked)
    i = 0
    while i < n:
        if masked[i] == "@":
            start = i
            i += 1
            while i < n and (masked[i].isalnum() or masked[i] in "._$"):
                i += 1
            j = i
            while j < n and masked[j].isspace():
                j += 1
            if j < n and masked[j] == "(":
                depth = 1
                j += 1
                while j < n and depth > 0:
                    if masked[j] == "(":
                        depth += 1
                    elif masked[j] == ")":
                        depth -= 1
                    j += 1
                i = j
            annots.append(raw[start:i].strip())
            continue
        i += 1
    return annots


def extract_doc_annotation_text(annots: list[str]) -> str:
    """提取 @Schema(description/title=...) / @ApiModelProperty(...) 中的说明文本。"""
    texts: list[str] = []
    for a in annots:
        head = _DOC_ANNOT_HEAD_RE.match(a)
        if not head or not a.endswith(")"):
            continue
        for m in _DOC_ANNOT_ARG_RE.finditer(a[head.end():-1]):
            if m.group(1) in _DOC_VALUE_KEYS[head.group(1)]:
                txt = m.group(2).replace('\\"', '"').replace("\\\\", "\\").strip()
                if txt and txt not in texts:
                    texts.append(txt)
    return " ".join(texts)


def has_doc_annotation_reference(annots: list[str]) -> bool:
    """说明项指向常量（@Schema(description = FIELD_DESC)）：取不到说明文字，但字段确实有文档。"""
    for a in annots:
        head = _DOC_ANNOT_HEAD_RE.match(a)
        if head and a.endswith(")") and any(
            m.group(1) in _DOC_VALUE_KEYS[head.group(1)] for m in _DOC_ANNOT_REF_RE.finditer(a[head.end():-1])
        ):
            return True
    return False


def _extract_parents(header_masked: str) -> list[str]:
    """提取类/接口声明头中的 extends / implements 父类型简单类名。"""
    # 剥离泛型 <...>
    out: list[str] = []
    depth = 0
    for ch in header_masked:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    flat = "".join(out)
    parents: list[str] = []
    for kw in ("extends", "implements"):
        m = re.search(rf"\b{kw}\s+([^;{{]+?)(?=\b(?:extends|implements|permits)\b|$)", flat)
        if not m:
            continue
        for item in m.group(1).split(","):
            tok = item.strip().rsplit(".", 1)[-1]
            if _IDENT_NAME_RE.match(tok) and tok not in parents:
                parents.append(tok)
    return parents


def _extract_manual_tostring(masked: str, body_start: int, body_end: int) -> tuple[bool, str]:
    """仅在当前类体顶层（排除嵌套内部类）检测手写 toString() 并返回其掩码方法体。"""
    depth = 0
    top_chars: list[str] = []
    top_positions: list[int] = []
    i = body_start + 1
    while i < body_end:
        ch = masked[i]
        if ch == "{":
            depth += 1
            if depth == 1:
                top_chars.append("{")
                top_positions.append(i)
        elif ch == "}":
            if depth > 0:
                depth -= 1
            if depth == 0:
                top_chars.append("}")
                top_positions.append(i)
        elif depth == 0:
            top_chars.append(ch)
            top_positions.append(i)
        i += 1
    top_str = "".join(top_chars)
    m = _MANUAL_TOSTRING_RE.search(top_str)
    if not m:
        return False, ""
    brace_rel = top_str.find("{", m.end())
    if brace_rel == -1:
        return True, ""
    open_abs = top_positions[brace_rel]
    close_abs = _find_matching_delim(masked, open_abs, "{", "}")
    return True, masked[open_abs + 1:close_abs]


def _parse_field_declarators(decl_no_annots: str) -> tuple[str, list[str], bool, bool] | None:
    """解析单条字段声明（支持多声明符），返回 (type_name, [field_names], is_static, is_final)。"""
    s = decl_no_annots.strip()
    if s.endswith(";"):
        s = s[:-1].strip()
    m_mod = _MODIFIERS_PREFIX_RE.match(s)
    mod_tokens = set(m_mod.group(0).split()) if m_mod else set()
    is_static = "static" in mod_tokens
    is_final = "final" in mod_tokens
    s = s[m_mod.end():].strip() if m_mod else s
    if not s:
        return None
    # 按顶层逗号拆分多声明符
    decls = _split_top_level(s, ",")
    first = decls[0].split("=", 1)[0].strip()
    if "(" in first:
        return None
    # 从 first 末尾拆分出第一个字段名和类型名
    tokens = first.split()
    if len(tokens) < 2:
        return None
    first_name = tokens[-1].rstrip("[]")
    type_name = " ".join(tokens[:-1])
    first_tok = type_name.split()[0] if type_name else ""
    if first_tok in _CONTROL_KEYWORDS or not _IDENT_NAME_RE.match(first_name):
        return None

    names = [first_name]
    for extra in decls[1:]:
        lhs = extra.split("=", 1)[0].strip().rstrip("[]")
        if _IDENT_NAME_RE.match(lhs):
            names.append(lhs)
    return type_name, names, is_static, is_final


def _skip_leading_annotations(text: str, start: int) -> int:
    """返回从 start 起连续的顶层注解（含参数括号）之后的位置：字段名只在这之后找，才不会被注解里同名的参数键带偏。"""
    pos = start
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    while pos < n and text[pos] == "@":
        pos += 1
        while pos < n and (text[pos].isalnum() or text[pos] in "._$"):
            pos += 1
        while pos < n and text[pos].isspace():
            pos += 1
        if pos < n and text[pos] == "(":
            close = _find_matching_delim(text, pos, "(", ")")
            pos = close + 1 if close < n - 1 else n
        while pos < n and text[pos].isspace():
            pos += 1
    return pos


def _extract_class_fields(
    masked: str,
    original: str,
    orig_lines: list[str],
    masked_lines: list[str],
    line_starts: list[int],
    body_start: int,
    body_end: int,
) -> list[JavaFieldInfo]:
    """在类体顶层（depth == 0）提取字段声明及其注解与注释。"""
    fields: list[JavaFieldInfo] = []
    brace_depth = 0
    paren_depth = 0
    brace_is_initializer = False
    stmt_start = body_start + 1
    i = body_start + 1
    while i < body_end:
        ch = masked[i]
        if ch == "(" and brace_depth == 0:
            paren_depth += 1
        elif ch == ")" and brace_depth == 0 and paren_depth > 0:
            paren_depth -= 1
        elif ch == "{" and paren_depth == 0:
            if brace_depth == 0:
                # 若在 `{` 之前出现顶层 `=`（如数组/匿名内部类字段初始化），不因 `}` 重置 stmt_start
                prefix_no_annots = _strip_annotations(masked[stmt_start:i])
                brace_is_initializer = "=" in prefix_no_annots
            brace_depth += 1
        elif ch == "}" and paren_depth == 0:
            if brace_depth > 0:
                brace_depth -= 1
            if brace_depth == 0:
                if not brace_is_initializer:
                    stmt_start = i + 1
                brace_is_initializer = False
        elif ch == ";" and brace_depth == 0 and paren_depth == 0:
            stmt_masked = masked[stmt_start:i + 1]
            decl_no_annots = _strip_annotations(stmt_masked).strip()
            if decl_no_annots and "(" not in decl_no_annots.split("=", 1)[0]:
                parsed = _parse_field_declarators(decl_no_annots)
                if parsed is not None:
                    type_name, names, is_static, is_final = parsed
                    raw_stmt = original[stmt_start:i + 1]
                    annots = extract_annotations_in_text(raw_stmt, stmt_masked)
                    doc_annot_text = extract_doc_annotation_text(annots)
                    has_doc_annot = bool(doc_annot_text)
                    search_pos = stmt_start
                    for fname in names:
                        if fname == "serialVersionUID":
                            continue
                        base = max(search_pos, _skip_leading_annotations(masked, stmt_start))
                        m_name = re.search(rf"\b{re.escape(fname)}\b", masked[base:i + 1])
                        pos_for_line = (base + m_name.start()) if m_name else stmt_start
                        if m_name:
                            search_pos = base + m_name.end()
                        line_no = bisect.bisect_right(line_starts, pos_for_line)
                        comment = _extract_preceding_comment(orig_lines, masked_lines, line_no)
                        if doc_annot_text and doc_annot_text not in comment:
                            comment = f"{comment} {doc_annot_text}".strip() if comment else doc_annot_text
                        fields.append(
                            JavaFieldInfo(
                                name=fname,
                                type_name=type_name,
                                line=line_no,
                                annotations=annots,
                                comment=comment,
                                is_static=is_static,
                                is_final=is_final,
                                has_doc_annotation=has_doc_annot,
                            )
                        )
            stmt_start = i + 1
        i += 1
    return fields


def _extract_record_components(
    masked: str,
    original: str,
    orig_lines: list[str],
    masked_lines: list[str],
    line_starts: list[int],
    name_end: int,
    brace_pos: int,
) -> list[JavaFieldInfo]:
    """提取 Java record 头部括号中的组件作为字段列表。"""
    paren_pos = masked.find("(", name_end, brace_pos if brace_pos != -1 else len(masked))
    if paren_pos == -1:
        return []
    paren_end = _find_matching_delim(masked, paren_pos, "(", ")")
    header_masked = masked[paren_pos + 1:paren_end]
    header_orig = original[paren_pos + 1:paren_end]
    fields: list[JavaFieldInfo] = []
    offset = paren_pos + 1
    for part in _split_top_level(header_masked, ","):
        clean = _strip_annotations(part).strip()
        toks = clean.split()
        if len(toks) >= 2:
            fname = toks[-1]
            ftype = " ".join(toks[:-1])
            if _IDENT_NAME_RE.match(fname):
                lead = _skip_leading_annotations(part, 0)
                m_name = re.search(rf"\b{re.escape(fname)}\b", part[lead:])
                pos = offset + lead + (m_name.start() if m_name else 0)
                line_no = bisect.bisect_right(line_starts, pos)
                raw_part = header_orig[offset - (paren_pos + 1):offset - (paren_pos + 1) + len(part)]
                annots = extract_annotations_in_text(raw_part, part)
                doc_annot_text = extract_doc_annotation_text(annots)
                comment = _extract_preceding_comment(orig_lines, masked_lines, line_no)
                if doc_annot_text and doc_annot_text not in comment:
                    comment = f"{comment} {doc_annot_text}".strip() if comment else doc_annot_text
                fields.append(
                    JavaFieldInfo(
                        name=fname,
                        type_name=ftype,
                        line=line_no,
                        annotations=annots,
                        comment=comment,
                        has_doc_annotation=bool(doc_annot_text),
                    )
                )
        offset += len(part) + 1
    return fields


def parse_java_source(source: str) -> list[JavaClassInfo]:
    """解析单个 Java 源码字符串，返回所有命名类型及其字段与注解。"""
    masked = mask_comments_and_literals(source)
    orig_lines = split_lines(source)
    masked_lines = split_lines(masked)
    line_starts = [0]
    line_starts.extend(idx + 1 for idx, ch in enumerate(masked) if ch == "\n")

    classes: list[JavaClassInfo] = []
    for match in _TYPE_DECL_RE.finditer(masked):
        pos = match.start("kind")
        kind = match.group("kind")
        name = match.group("name")
        line_no = bisect.bisect_right(line_starts, pos)
        annotations, annot_start = _extract_annotations_before(masked, source, pos)
        annotation_line = bisect.bisect_right(line_starts, annot_start) if annotations else 0

        brace_pos = masked.find("{", match.end())
        header_end = brace_pos if brace_pos != -1 else len(masked)
        parents = _extract_parents(masked[match.end():header_end])
        record_fields = (
            _extract_record_components(masked, source, orig_lines, masked_lines, line_starts, match.end(), brace_pos)
            if kind == "record"
            else []
        )
        if brace_pos == -1:
            classes.append(
                JavaClassInfo(
                    name=name, kind=kind, line=line_no, end_line=line_no,
                    annotations=annotations,
                    annotation_line=annotation_line, parents=parents, fields=record_fields,
                )
            )
            continue
        body_end = _find_matching_delim(masked, brace_pos, "{", "}")
        end_line = bisect.bisect_right(line_starts, body_end)
        has_manual_tostring, manual_tostring_body = _extract_manual_tostring(masked, brace_pos, body_end)
        body_fields = _extract_class_fields(masked, source, orig_lines, masked_lines, line_starts, brace_pos, body_end)
        classes.append(
            JavaClassInfo(
                name=name,
                kind=kind,
                line=line_no,
                end_line=end_line,
                annotations=annotations,
                annotation_line=annotation_line,
                parents=parents,
                has_manual_tostring=has_manual_tostring,
                manual_tostring_body=manual_tostring_body,
                fields=record_fields + body_fields,
            )
        )
    return classes


# UTF-8 解不开时依次尝试的兜底编码（国内银行仓库常见 GBK）；run_scan 会把项目 .slr.json 的 source_encoding 放到最前面
FALLBACK_ENCODINGS: tuple[str, ...] = ("gb18030",)


def _decode_or_none(raw: bytes, encoding: str) -> str | None:
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError:
        return None


def _decode_utf16_without_bom(raw: bytes) -> str | None:
    """无 BOM 的 UTF-16：Java 源码里不会出现 NUL，NUL 只可能是 ASCII / Latin-1 字符的高位字节。解不出来返回 None。"""
    if len(raw) % 2:
        raw = raw[:-1]                        # 截掉了最后一个字节：剩下的照样按 UTF-16 读
    if not raw or b"\x00" not in raw:
        return None
    even_nuls, odd_nuls = raw[0::2].count(0), raw[1::2].count(0)
    return _decode_or_none(raw, "utf-16-be" if even_nuls > odd_nuls else "utf-16-le")


def _mostly_utf8(raw: bytes) -> bool:
    """严格 UTF-8 解不开，但坏字节至多「1 个 + 每 10 个非 ASCII 字节 1 个」→ 实质是 UTF-8 文件（混进一个坏字节、粘进来一行旧编码注释）。
    GBK / Big5 文件被 UTF-8 解时约一半字节是坏的，离这个额度很远，仍然走兜底编码。"""
    broken = raw.decode("utf-8", errors="replace").count("�") - raw.count(b"\xef\xbf\xbd")   # 源码里字面的 U+FFFD 不算坏
    non_ascii = len(raw.translate(None, bytes(range(0x80))))
    return broken <= non_ascii // 10 + 1


def _decode_java_source(raw: bytes) -> tuple[str, bool]:
    """→ (源码文本, 是否用了替换解码)。带 BOM 的 UTF-16 按 BOM；否则 UTF-8 优先；坏字节极少时按 UTF-8 替换读（不算解不开，
    否则整份被兜底编码解成乱码、注释类规则静默失效）；再按 FALLBACK_ENCODINGS 兜底，最后才整体替换成 U+FFFD
    （引擎据此把该文件记进 failures）。解出来带 NUL 说明是无 BOM 的 UTF-16：交错的 0 字节对 UTF-8 是合法字符。"""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16"), False
        except UnicodeDecodeError:
            return raw.decode("utf-16", errors="replace"), True
    text = _decode_or_none(raw, "utf-8-sig")
    if text is not None and "\x00" not in text:
        return text, False
    if len(raw) % 4 == 0:                               # 无 BOM 的 UTF-32：严格解，解得开就是它
        for encoding in ("utf-32-le", "utf-32-be"):
            text = _decode_or_none(raw, encoding)
            if text is not None:
                return text, False
    text = _decode_utf16_without_bom(raw)
    if text is not None:
        return text, False
    if _mostly_utf8(raw):
        return raw.decode("utf-8-sig", errors="replace"), False
    for encoding in FALLBACK_ENCODINGS:
        text = _decode_or_none(raw, encoding)
        if text is not None and "\x00" not in text:
            return text, False
    return raw.decode("utf-8-sig", errors="replace"), True


def decode_java_source(raw: bytes) -> tuple[str, bool]:
    """→ (源码文本, 是否用了替换解码)。"""
    text, replaced = _decode_java_source(raw)
    if not replaced and "\x00" in text:      # 解出来带 NUL 说明解成了乱码（Java 源码里不会有 NUL）：按解不开处理，引擎会记 failure
        return raw.decode("utf-8-sig", errors="replace"), True
    return text, replaced


def read_java_text(path: Path) -> str:
    return decode_java_source(path.read_bytes())[0]


def parse_java_file(path: Path) -> tuple[str, list[JavaClassInfo]]:
    text = read_java_text(path)
    return text, parse_java_source(text)
