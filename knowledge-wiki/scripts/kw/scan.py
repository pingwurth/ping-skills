"""源码扫描：跳过注释与字符串的括号匹配（定位函数体、判断容器函数），
以及声明块与注释的定位。"""

from __future__ import annotations

import re

from .util import FUNC_KINDS, file_lines, lang_of


# JS/TS 的正则字面量：这些字符或关键字后面的 / 开的是正则，里面的括号与 // 都不是代码（判定与 routes.tokens() 一致）
_RE_AFTER = frozenset("(,=:[!&|?{;")
_RE_WORDS = frozenset("return typeof instanceof in of new delete void case do else yield await".split())


def code_chars(lines, li, end_li, lang=None, hash_comment=False):
    """逐个产出有效字符 (行号0基, 列, 字符)，跳过注释与字符串字面量。

    适用于花括号语言；hash_comment=True 是 Python 的规矩：# 是行注释，// 不是（整除）。lang 取 lang_of 的值：
    ts / vue 连正则字面量一起跳过；只有 rust 把 'a 当生命周期而不是字符串——别的语言里单引号包起来的都是字符串
    （TS 的 '/ping'、Python 的 '('）。单双引号的字符串按行尾截断；反引号的只在 ts / vue / go 里可以跨行
    （JS 的模板串、Go 的原始串）——别的语言没有反引号字符串，一行里的杂散反引号不能把后面几行都吞掉。
    """
    state = None
    quote = ""
    n = len(lines)
    regex = lang in ("ts", "vue")
    # 上一个非空白字符、再前一个、最近一个完整的标识符、它是否还在延续：判断 / 是不是正则字面量的开头
    # （`=>` 以 > 结尾、> 不在集合里，要看再前一个是不是 =）
    prev, prev2, word, in_word = "", "", "", False
    while li <= end_li and li < n:
        line = lines[li]
        j = 0
        length = len(line)
        while j < length:
            c = line[j]
            if state == "block":
                k = line.find("*/", j)
                if k < 0:
                    break
                state = None
                j = k + 2
                continue
            if state == "tstr":
                k = line.find('"""', j)
                if k < 0:
                    break
                state = None
                j = k + 3
                continue
            if state == "str":
                k = j
                while k < length:
                    if line[k] == "\\":
                        k += 2
                        continue
                    if line[k] == quote:
                        break
                    k += 1
                if k >= length:
                    break
                state, prev, prev2, word, in_word, j = None, quote, "", "", False, k + 1
                continue
            two = line[j:j + 2]
            if (two == "//" and not hash_comment) or (hash_comment and c == "#"):
                break
            if two == "/*":
                state = "block"
                j += 2
                continue
            if regex and c == "/" and (prev in _RE_AFTER or (prev == ">" and prev2 == "=") or word in _RE_WORDS):
                k, cls = j + 1, False
                while k < length:
                    if line[k] == "\\":
                        k += 2
                        continue
                    if line[k] == "[":
                        cls = True
                    elif line[k] == "]":
                        cls = False
                    elif line[k] == "/" and not cls:
                        break
                    k += 1
                if k < length:                  # 这一行里闭合的才是正则字面量（JS 的正则不能跨行），否则只是个除号
                    prev, prev2, word, in_word, j = "/", "", "", False, k + 1
                    continue
            if c == '"' and line[j:j + 3] == '"""':
                state = "tstr"
                j += 3
                continue
            if c in "\"'`":
                # Rust：'a / 'static 是生命周期，不是字符字面量
                if c == "'" and lang in (None, "rust") and j + 2 < length and line[j + 2] != "'" and line[j + 1] != "\\":
                    yield (li, j, c)
                    j += 1
                    continue
                state = "str"
                quote = c
                j += 1
                continue
            yield (li, j, c)
            if c.isspace():         # 空白不算「上一个有效字符」，但会截断标识符：`return x` 是两个词，不是 returnx
                in_word = False
            else:
                ident = c.isalnum() or c in "_$"
                prev, prev2 = c, prev
                word, in_word = (word + c if in_word else c) if ident else "", ident
            j += 1
        in_word = False             # 标识符不能跨行：上一行以 foo 结尾、这一行 return /}/，关键字仍是 return 而不是 fooreturn
        li += 1
        if state == "str" and (quote != "`" or lang not in ("ts", "vue", "go")):
            state = None


def last_closed_pair(lines, s, e, lang=None):
    """[s,e]（1 基行号）内最后闭合的一对花括号 → (开行,开列,闭行,闭列)（0 基）；没有返回 None。

    函数体总是范围内最后闭合的一对，所以它就是函数体。
    """
    stack = []
    last = None
    for li, col, c in code_chars(lines, s - 1, e - 1, lang):
        if c == "{":
            stack.append((li, col))
        elif c == "}" and stack:
            o = stack.pop()
            last = (o[0], o[1], li, col)
    return last


def match_brace(lines, li, col, end_li, lang=None):
    """从 lines[li][col] 处的 { 向后找配对的 } → (闭行,闭列)；找不到返回 None。"""
    depth = 0
    for l2, c2, ch in code_chars(lines, li, end_li, lang):
        if l2 == li and c2 < col:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return (l2, c2)
    return None


def resolve_route_handler(root, graph, route):
    """路由 → (处理函数, 是否在容器函数体内)。优先用索引的 route→方法边。"""
    tid = graph.route_ref.get(route.id)
    if tid and tid in graph.nodes and graph.nodes[tid].kind in FUNC_KINDS:
        return graph.nodes[tid], False
    enc = graph.enclosing(route.path, route.start, FUNC_KINDS)
    if enc is None:
        return None, False
    pair = last_closed_pair(file_lines(root, enc.path), enc.start, enc.end, lang_of(enc.path))
    if pair and route.start > pair[0] + 1:
        return enc, True
    return enc, False


def indent_of(raw):
    return re.match(r"[ \t]*", raw).group(0)


def _bracket_line(t, lang):
    """数括号平衡用的一行：注释不算（javadoc 正文里的 '(' 会把声明块顶到注释上面，说明就丢了）。"""
    if t.startswith("*") or t.startswith("/*") or t.startswith("//"):
        return ""
    return t.split("#", 1)[0] if lang == "python" else t.split("//", 1)[0]


def decl_top(lines, n, lang):
    """声明块的顶行（0 基）：从节点首行向上跳过注解 / 属性 / 装饰器（含折行）。"""
    i, excess, guard = min(n.start, len(lines)) - 2, 0, 0     # 索引过期时节点可能伸到文件外面
    while i >= 0 and guard < 60:
        guard += 1
        t = lines[i].strip()
        code = _bracket_line(t, lang)
        excess += code.count("(") + code.count("[") - code.count(")") - code.count("]")
        starts = t.startswith("#[") or t.startswith("#![") if lang == "rust" else (
            t.startswith("@") and not t.startswith("@interface"))
        if excess > 0 or starts:
            if excess >= 0:
                excess = 0
            i -= 1
            continue
        break
    return i + 1


def _is_divider(body):
    """分隔线注释（── 小标题 ──）：线多、字少，不算说明。"""
    return len(re.findall(r"[-─━=═_]", body)) >= 3 and len(re.sub(r"[-─━=═_\s]", "", body)) <= 24


# Java / Kotlin 的接口说明注解：芋道这类仓库不在源码里写 Javadoc，说明全写在这里（@Operation 的 summary、
# 旧版 springfox 的 @ApiOperation 的 value；第一个位置参数也算）
ANNOTATION_DOC = (re.compile(r'@\s*(?:[\w.]+\.)?Operation\s*\(\s*(?:summary\s*=\s*)?"((?:[^"\\]|\\.)*)"'),
                  re.compile(r'@\s*(?:[\w.]+\.)?ApiOperation\s*\(\s*(?:value\s*=\s*)?"((?:[^"\\]|\\.)*)"'))
CLASS_TAG = re.compile(r'@\s*(?:[\w.]+\.)?Tag\s*\(\s*(?:name\s*=\s*)?"((?:[^"\\]|\\.)*)"')


def _annot_only(t):
    """这一行是不是只有注解（名字加括号里的参数；括号可以没配平，可以带 { 数组），后面没跟声明。
    回扫注解块时用它区分 `@Parameters({`（注解，不是边界）与 `@Deprecated void a();`、`@Override public void x() {`
    （带着声明的成员，是边界）。"""
    m = re.match(r"@\s*[\w.]+", t)
    if not m:
        return False
    rest = t[m.end():]
    if not rest.startswith("("):
        return not rest.strip(" ,;")
    depth = 0
    for j, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return not rest[j + 1:].strip(" ,;")   # 配平之后只剩逗号、空白
    return True                                      # 括号没配平：折行的注解，这一行到头了


def _annot_block(lines, n, lang):
    """声明块里的注解行（含折行的续行），每行去掉行尾注释。
    索引常把方法上方的注解算进方法节点（节点首行就是第一个注解行），所以先从节点首行起跳过注解行，找到声明那一行；
    再从声明往上收到第一个「边界」——空行、注释行、以 ; } { 结尾的行（成员声明、成员体的收尾）。
    以 { 结尾但只有注解的行（`@Parameters({`）不是边界：当成边界的话，它上面的映射注解被挡在外面。
    不用 decl_top：它只认「以 @ 开头」和「括号没配平」，折行注解的最后一行往往恰好把括号配平，会被当成边界。"""
    if not lines or n.start < 1:
        return []
    first = min(n.start - 1, len(lines) - 1)
    end, depth = first, 0
    for i in range(first, min(max(n.end, n.start), len(lines))):
        t = lines[i].strip()
        if depth > 0 or t.startswith("@"):
            depth += t.count("(") - t.count(")")
            end = i + 1
        else:
            break
    cut = end
    for i in range(end - 1, max(end - 1 - 60, -1), -1):
        t = lines[i].strip()
        if not t or t.startswith(("/*", "*/", "//", "*")) or (t.endswith((";", "}", "{")) and not _annot_only(t)):
            break
        cut = i
    out = []
    for raw in lines[cut:end]:
        t = raw.strip()
        if "//" in t and t.count('"') % 2 == 0:       # 行尾注释（引号都配平了才有 //）
            t = t.split("//", 1)[0].rstrip()
        out.append(t)
    return out


def annotation_doc(lines, n, lang):
    """方法上的接口说明注解 → 说明文本，没有返回空串。"""
    if lang not in ("java", "kotlin"):
        return ""
    block = " ".join(_annot_block(lines, n, lang))
    for rx in ANNOTATION_DOC:
        m = rx.search(block)
        if m:
            return m.group(1).replace('\\"', '"').strip()
    return ""


def tag_of(root, cls):
    """类上的 @Tag(name = "…")：芋道写「管理后台 - 用户」这类接口分组。没有返回空串。"""
    if cls is None:
        return ""
    block = " ".join(_annot_block(file_lines(root, cls.path), cls, lang_of(cls.path) or ""))
    m = CLASS_TAG.search(block)
    return m.group(1).strip() if m else ""


def annot_text(root, n, name):
    """节点声明块里名字叫 name 的那个注解的原文（不带 @，带参数）：@Scheduled(fixedDelay = 1000) → Scheduled(fixedDelay = 1000)。
    参数可以折行；块里找不到（索引只给了注解名）就返回名字本身。"""
    text, depth, on = [], 0, False
    for t in _annot_block(file_lines(root, n.path), n, lang_of(n.path) or ""):
        if not on:
            if re.match(r"@?(?:[\w.]+\.)?%s\b" % re.escape(name), t):
                on = True
            else:
                continue
        text.append(t.lstrip("@"))
        depth += t.count("(") - t.count(")")
        if depth <= 0:
            break
    return " ".join(text) if text else name


def node_doc(root, n):
    """节点上的说明：索引的 docstring；索引没收（Rust 带属性的函数、行注释）或收的是分隔线，就取声明块上方的注释；
    都没有（芋道这类仓库不写 Javadoc）就取方法上的接口说明注解。"""
    if n.has_doc() and not _is_divider(n.doc.strip()):
        return n.doc
    lang = lang_of(n.path) or ""
    lines = file_lines(root, n.path)
    got, text = source_doc(lines, decl_top(lines, n, lang), lang)
    return text if got else annotation_doc(lines, n, lang)


def source_doc(lines, top, lang):
    """声明块上方紧挨着的注释 → (有没有, 文本)。索引的 docstring 漏掉带属性的 Rust 与行注释，这里补上。"""
    i, got = top - 1, []
    while i >= 0 and len(got) < 60:
        t = lines[i].strip()
        is_comment = t.startswith("#") and not t.startswith("#!") and lang == "python" or (
            lang != "python" and (t.startswith("//") or t.startswith("/*") or t.startswith("*")))
        if not t or not is_comment:
            break
        body = re.sub(r"^(///|//!|//|#|/\*\*?|\*)\s?", "", t).rstrip("*/").strip()
        if _is_divider(body):
            i -= 1            # 分隔线注释不是说明：跳过它继续向上看
            continue
        got.append(t)
        i -= 1
    if not got:
        return False, ""
    text = " ".join(re.sub(r"^(///|//!|//|#|/\*\*?|\*)\s?", "", t).rstrip("*/").strip() for t in reversed(got))
    return True, text
