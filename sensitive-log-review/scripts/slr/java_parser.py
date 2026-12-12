"""轻量 Java 词法解析器：类/record 声明、类作用域注解、字段/多声明符、字段注释与手写 toString 检测。"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from pathlib import Path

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


@dataclass
class JavaFieldInfo:
    name: str
    type_name: str
    line: int
    annotations: list[str] = field(default_factory=list)
    comment: str = ""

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
    annotations: list[str] = field(default_factory=list)
    has_manual_tostring: bool = False
    fields: list[JavaFieldInfo] = field(default_factory=list)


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
        elif ch == sep and depth_angle == depth_paren == depth_brack == depth_brace == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def _extract_annotations_before(masked: str, original: str, position: int) -> list[str]:
    """从 position 向前提取紧邻的注解，返回原始源码中的注解文本（保留引号参数）。"""
    annotations: list[str] = []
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
                annotations.append(original[pos:end].strip())
                continue
            break
        end = pos
        while pos > 0 and (masked[pos - 1].isalnum() or masked[pos - 1] in "._$"):
            pos -= 1
        if pos > 0 and masked[pos - 1] == "@":
            pos -= 1
            annotations.append(original[pos:end].strip())
            continue
        word = masked[pos:end].strip()
        if word in _CLASS_MODIFIERS:
            continue
        break
    return list(reversed(annotations))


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
        break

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


def _parse_field_declarators(decl_no_annots: str) -> tuple[str, list[str]] | None:
    """解析单条字段声明（支持多声明符如 `private String a, b = "x";`），返回 (type_name, [field_names])。"""
    s = decl_no_annots.strip()
    if s.endswith(";"):
        s = s[:-1].strip()
    s = _MODIFIERS_PREFIX_RE.sub("", s).strip()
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
    return type_name, names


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
    depth = 0
    stmt_start = body_start + 1
    i = body_start + 1
    while i < body_end:
        ch = masked[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
            if depth == 0:
                stmt_start = i + 1
        elif ch == ";" and depth == 0:
            stmt_masked = masked[stmt_start:i + 1]
            decl_no_annots = _strip_annotations(stmt_masked).strip()
            if decl_no_annots and "(" not in decl_no_annots.split("=", 1)[0]:
                parsed = _parse_field_declarators(decl_no_annots)
                if parsed is not None:
                    type_name, names = parsed
                    raw_stmt = original[stmt_start:i + 1]
                    annots = [a.strip() for a in re.findall(r"@[\w.$]+(?:\s*\([^)]*\))?", raw_stmt)]
                    search_pos = stmt_start
                    for fname in names:
                        if fname == "serialVersionUID":
                            continue
                        m_name = re.search(rf"\b{re.escape(fname)}\b", masked[search_pos:i + 1])
                        pos_for_line = (search_pos + m_name.start()) if m_name else stmt_start
                        if m_name:
                            search_pos = search_pos + m_name.end()
                        line_no = bisect.bisect_right(line_starts, pos_for_line)
                        comment = _extract_preceding_comment(orig_lines, masked_lines, line_no)
                        fields.append(
                            JavaFieldInfo(
                                name=fname,
                                type_name=type_name,
                                line=line_no,
                                annotations=annots,
                                comment=comment,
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
                m_name = re.search(rf"\b{re.escape(fname)}\b", part)
                pos = offset + (m_name.start() if m_name else 0)
                line_no = bisect.bisect_right(line_starts, pos)
                raw_part = header_orig[offset - (paren_pos + 1):offset - (paren_pos + 1) + len(part)]
                annots = [a.strip() for a in re.findall(r"@[\w.$]+(?:\s*\([^)]*\))?", raw_part)]
                comment = _extract_preceding_comment(orig_lines, masked_lines, line_no)
                fields.append(
                    JavaFieldInfo(name=fname, type_name=ftype, line=line_no, annotations=annots, comment=comment)
                )
        offset += len(part) + 1
    return fields


def parse_java_source(source: str) -> list[JavaClassInfo]:
    """解析单个 Java 源码字符串，返回所有命名类型及其字段与注解。"""
    masked = mask_comments_and_literals(source)
    orig_lines = source.splitlines()
    masked_lines = masked.splitlines()
    line_starts = [0]
    line_starts.extend(idx + 1 for idx, ch in enumerate(masked) if ch == "\n")

    classes: list[JavaClassInfo] = []
    for match in _TYPE_DECL_RE.finditer(masked):
        pos = match.start("kind")
        kind = match.group("kind")
        name = match.group("name")
        line_no = bisect.bisect_right(line_starts, pos)
        annotations = _extract_annotations_before(masked, source, pos)

        brace_pos = masked.find("{", match.end())
        record_fields = (
            _extract_record_components(masked, source, orig_lines, masked_lines, line_starts, match.end(), brace_pos)
            if kind == "record"
            else []
        )
        if brace_pos == -1:
            classes.append(JavaClassInfo(name=name, kind=kind, line=line_no, annotations=annotations, fields=record_fields))
            continue
        body_end = _find_matching_delim(masked, brace_pos, "{", "}")
        body_masked = masked[brace_pos:body_end + 1]
        has_manual_tostring = bool(_MANUAL_TOSTRING_RE.search(body_masked))
        body_fields = _extract_class_fields(masked, source, orig_lines, masked_lines, line_starts, brace_pos, body_end)
        classes.append(
            JavaClassInfo(
                name=name,
                kind=kind,
                line=line_no,
                annotations=annotations,
                has_manual_tostring=has_manual_tostring,
                fields=record_fields + body_fields,
            )
        )
    return classes


def parse_java_file(path: Path) -> tuple[str, list[JavaClassInfo]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return text, parse_java_source(text)
