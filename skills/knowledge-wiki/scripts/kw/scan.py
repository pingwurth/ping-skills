"""源码扫描：词法（注释、字符串、正则字面量都不是代码）与括号匹配（定位函数体），声明块（注解 / 属性 / 装饰器）
与说明、注解文本的定位，以及索引节点落在源码哪几行的判断。

整个包只有一套词法规则（lex）：括号匹配（code_chars）、声明头的记号（skeleton.tokenize）、声明块的回扫都建在它上面。"""

from __future__ import annotations

import re

from .util import file_lines, lang_of


# ---------------------------------------------------------------- 词法

# JS/TS 里这些记号或关键字之后的 / 开的是正则字面量，不是除号（routes.tokens() 用的是同一张表）
RE_AFTER = frozenset("(,=:[!&|?{;")
RE_WORDS = frozenset("return typeof instanceof in of new delete void case do else yield await".split())
# shortcut: / 出现在 ) 之后的语句位置（if (ok) /re/.test(s)）当除号——认它得知道前面那对括号是不是 if / while 的条件，遇到再说
_RAW = re.compile(r"(?:br|r)(#*)\"")                 # Rust 的原始串 r"…"、r#"…"#、br#"…"#
_LIFETIME = re.compile(r"'[A-Za-z_]\w*(?![\w'])")     # Rust 的生命周期 'a、'_；'a' 是字符字面量，不算


def _string_end(text, i, lang):
    """text[i] 是开引号：字符串字面量结束的位置（不含）；到行尾还没闭合的算没有，返回 i。

    Rust 的普通字符串可以直接跨行（不用反斜杠接）；别的语言里单双引号的串不能跨行——JS 的续行串、Rust / JS 的转义都按反斜杠跳过。
    """
    q, n = text[i], len(text)
    if text.startswith(q * 3, i) and (q == '"' or lang == "python"):
        j = i + 3                 # 三引号：Python 的两种都认，别的语言只认 """（Java 文本块、Kotlin 原始串）；里面的 \" 不闭合
        while j < n and not text.startswith(q * 3, j):
            j += 2 if text[j] == "\\" else 1
        return n if j >= n else j + 3
    j = i + 1
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2                # 转义：Rust / JS 的续行串（"…\<换行>…"）也是它
        elif c == q:
            return j + 1
        elif c == "\n" and lang != "rust":
            return i              # 别的语言里单双引号的串到行尾就没闭合：落单的引号不是字符串，不让它吞掉后面几行
        else:
            j += 1
    return i


def _template_end(text, i):
    """text[i] 是 JS 模板串的反引号：这段模板串结束的位置（不含）。
    ${…} 里是代码：里面的字符串、嵌套的模板串、花括号都不闭合外层。"""
    n, j, depth = len(text), i + 1, []
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
        elif depth:
            if c == "`":
                j = _template_end(text, j)
            elif c in "\"'":
                k = _string_end(text, j, "ts")
                j = k if k > j else j + 1
            elif c == "{":
                depth[-1] += 1
                j += 1
            elif c == "}":
                depth[-1] -= 1                 # ${…} 里成对的花括号（对象字面量）只抵消自己；减到负数才是这一层 ${…} 的收尾
                if depth[-1] < 0:
                    depth.pop()
                j += 1
            else:
                j += 1
        elif c == "`":
            return j + 1
        elif c == "$" and text.startswith("${", j):
            depth.append(0)
            j += 2
        else:
            j += 1
    return n


def _backtick_end(text, i, lang):
    """text[i] 是反引号：这段串结束的位置（不含）；不是串返回 i。

    ts / vue / go 里可以跨行；别的语言里 Kotlin 用反引号包起来的名字（`enter-quit`）同一行上成对才算——按标识符记号出，
    里面没有括号，对括号匹配没有影响。"""
    n = len(text)
    if lang == "go":                               # Go 的原始串：\ 就是 \，到下一个反引号为止
        j = text.find("`", i + 1)
        return n if j < 0 else j + 1
    if lang in ("ts", "vue"):                      # JS 的模板串：\` 是转义，可以跨行
        return _template_end(text, i)
    j = text.find("`", i + 1)                      # 别的语言没有反引号串：同一行上成对的当串（Kotlin 的 `fun` 这类标识符），落单的是标点
    return j + 1 if 0 <= j < n and "\n" not in text[i:j] else i


def _regex_after(prev, prev2):
    """上一个记号之后，/ 是不是开正则字面量：前面是括号、运算符或关键字才是（JS 的词法约定）。
    属性名叫关键字的（obj.return / 2）不是关键字：关键字前一个记号是 . 的不算。"""
    if prev[0] is None:
        return True
    if prev[0] == "p":
        return prev[1] in RE_AFTER or (prev[1] == ">" and prev2 == ("p", "="))
    return prev[0] == "i" and prev[1] in RE_WORDS and prev2 != ("p", ".")


def lex(text, lang, mid=False):
    """文本 → 记号流 [(种类, 文本)]：w 空白、c 注释、s 字符串、n 数字、i 标识符、p 标点（一个字符一个）。
    记号首尾相接盖住整个文本，所以沿着它数得出行列（code_chars 靠这个）。

    字符串包括 ts / vue 的正则字面量和带 ${…} 的模板串（可以嵌套）、Rust 的原始串、三引号串。
    Python 的 # 是注释、// 是整除；Rust 的 'a 是生命周期、字符串可以直接跨行、块注释可以嵌套；
    Go 的反引号串里反斜杠不是转义。反引号串只在 ts / vue / go 里跨行；Kotlin 的反引号名字（`enter-quit`）是标识符记号。
    mid：这段文本是从文件中间取的（回扫的窗口、单独一行）——开头不知道前面是什么记号，起头的 / 按除号算；
    不给就是整份文本从头读，开头的 / 是正则字面量（文件不会拿一个除号开头）。
    """
    prev = (("p", ")"), ("p", ")")) if mid else ((None, ""), (None, ""))     # 借「上一个记号是右括号」表达「前面不明」：/ 在它后面是除号
    return _lex(text, lang, 0, prev[0], prev[1], 0)[0]


def _lex(text, lang, i, prev, prev2, stop):
    """词法主体：从第 i 个字符接着算（prev、prev2 是它前面最近的两个非空白非注释记号），算到相对文本开头第 stop 行（不含）就停
    → (记号, 停在第几个字符, 最后两个记号)。code_chars 靠它分段算：消费方停在哪儿，词法就算到哪儿；stop 是 0 就算到头。"""
    out, n, row = [], len(text), 0
    py, rs = lang == "python", lang == "rust"
    regex = lang in ("ts", "vue")
    while i < n:
        if row > stop > 0:            # 分段算：这一段到头了，prev / prev2 带回去，下一段接着算（stop 是 0 就算到头）
            break
        c = text[i]
        if c.isspace() or c == "\ufeff":    # 第 1 行开头的 BOM 不是空白字符（isspace 为假）：当空白，不然它排在 @ 前面，注解行被认成普通代码
            kind, end = "w", i + 1
            while end < n and text[end].isspace():
                end += 1
        elif c == "/" and text.startswith("//", i) and not py or py and c == "#":
            kind, end = "c", text.find("\n", i)
            if end < 0:
                end = n
        elif c == "/" and text.startswith("/*", i):
            end, nest = i + 2, 1
            while end < n and nest:                      # Rust 的块注释可以嵌套：/* … /* … */ … */
                if rs and text.startswith("/*", end):
                    nest, end = nest + 1, end + 2
                elif text.startswith("*/", end):
                    nest, end = nest - 1, end + 2
                else:
                    end += 1
            kind = "c"
        elif c == "/" and regex and _regex_after(prev, prev2):
            limit = text.find("\n", i)          # 正则不能跨行：算到这一行的行尾为止（没有换行就是到头）；反斜杠转义的恰好是换行时也算没闭合
            if limit < 0:
                limit = n
            end, cls = i + 1, False
            while end < limit:
                ch = text[end]
                if ch == "\\":
                    end += 2
                elif ch == "[":
                    cls, end = True, end + 1
                elif ch == "]":
                    cls, end = False, end + 1
                elif ch == "/" and not cls:
                    break
                else:
                    end += 1
            if end < limit and text[end] == "/":       # 这一行里闭合的才是正则字面量（JS 的正则不能跨行），否则只是个除号
                kind, end = "s", end + 1
            else:
                kind, end = "p", i + 1
        elif rs and _RAW.match(text, i):
            m = _RAW.match(text, i)
            kind, end = "s", text.find('"' + m.group(1), m.end())
            end = n if end < 0 else end + 1 + len(m.group(1))
        elif c in "\"'":
            if rs and _LIFETIME.match(text, i):    # Rust 的生命周期：引号是标点，后面跟的是标识符
                kind, end = "p", i + 1
            else:
                end = _string_end(text, i, lang)
                kind = "s" if end > i else "p"     # 落单的引号不是字符串
                if end <= i:
                    end = i + 1
        elif c == "`":
            end = _backtick_end(text, i, lang)
            kind = ("i" if lang == "kotlin" else "s") if end > i else "p"     # Kotlin 的反引号名字是标识符记号（占位符替换要找得到声明名）
            if end <= i:
                end = i + 1
        elif c.isalpha() or c in "_$":
            kind, end = "i", i + 1
            while end < n and (text[end].isalnum() or text[end] in "_$"):
                end += 1
        elif c.isdigit():
            kind, end = "n", i + 1
            while end < n and (text[end].isalnum() or text[end] in "_."):
                end += 1
        else:
            kind, end = "p", i + 1
        s = text[i:end]
        out.append((kind, s))
        if regex and kind != "w" and kind != "c":
            prev2, prev = prev, (kind, s)     # 上一个、再上一个非空白非注释的记号：判 / 是不是正则字面量
        if stop:
            row += s.count("\n")      # 只在分段算的时候要数行
        i = end
    return out, i, prev, prev2


def code_chars(lines, li, end_li, lang=None):
    """逐个产出有效字符 (行号0基, 列, 字符)，跳过注释与字符串字面量；lang 取 lang_of 的值。

    适用于花括号语言，也用于 Python（# 是注释、// 是整除——按 lang 自己判，调用方不用另说）；ts / vue 连正则字面量一起跳过。
    从一段的中间读起时不知道外面开着什么：注释、跨行字符串的后半截会被当成代码，开头的 / 也按除号算（见 lex 的 mid）。
    起始行不是正数（索引给了 0）的从文件头读。
    """
    if li < 0:
        li = 0
    if not lines or li >= len(lines):
        return
    text = "\n".join(lines[li:min(end_li, len(lines) - 1) + 1])
    line, col, i, n = li, 0, 0, len(text)
    prev, prev2 = (("p", ")"), ("p", ")")) if li else ((None, ""), (None, ""))
    while i < n:                         # 8 行一段：消费方停在哪儿，后面几段就不算了
        toks, i, prev, prev2 = _lex(text, lang, i, prev, prev2, 8)     # stop 是相对这一段起点的行数：_lex 每次从 0 数起，传累计行数会让每段翻倍
        for kind, tok in toks:
            if kind == "c" or kind == "s":
                nl = tok.count("\n")
                if nl:
                    line, col = line + nl, len(tok) - tok.rfind("\n") - 1
                else:
                    col += len(tok)
                continue
            for ch in tok:
                yield (line, col, ch)
                if ch == "\n":
                    line, col = line + 1, 0
                else:
                    col += 1


def last_closed_pair(lines, s, e, lang=None):
    """[s,e]（1 基行号）内最后闭合的一对花括号 → (开行,开列,闭行,闭列)（0 基）；没有返回 None。

    有块体的函数，函数体总是范围内最后闭合的一对。表达式体的箭头函数、Python 的函数没有块体，
    拿到的可能是别的花括号：要函数体从哪里开始用 body_start。
    """
    stack, last = [], None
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


_CLOSERS = re.compile(r"^[\]\}),;\[\s]*$")      # 函数体之后只剩收括号、逗号、分号：`}, []);` 这类包在外层调用里的也算


def body_start(lines, node, lang):
    """函数体从哪里开始 → ("block", 开行,开列,闭行,闭列) | ("arrow", 行,列) | ("colon", 行,列) | None（没有函数体的声明）。

    有块体的看最后闭合的那对花括号；表达式体的箭头函数看顶层的 =>；Python 看形参表收尾的冒号（同一行后面可能就是函数体）。
    """
    if lang == "python":
        depth = 0
        for li, col, c in code_chars(lines, node.start - 1, node.end - 1, lang):
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == ":" and depth == 0:
                return ("colon", li, col)
        return None
    pair = last_closed_pair(lines, node.start, node.end, lang)
    # 索引给的方法节点有时连带外层对象的收尾（`},`）：函数体之后只剩收括号的，函数体仍是最后闭合的那一对
    if pair and (pair[2] == node.end - 1 or all(_CLOSERS.match(x) for x in lines[pair[2] + 1:node.end])):
        return ("block",) + pair
    depth = 0
    for li, col, c in code_chars(lines, node.start - 1, node.end - 1, lang):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "=" and depth == 0 and lines[li][col:col + 2] == "=>":
            return ("arrow", li, col)
    return None


# ---------------------------------------------------------------- 索引节点


def generated_member(lines, n):
    """注解处理器生成的成员（Lombok 的 @Data：equals、hashCode、getter、setter）：索引给它们建了节点，
    但源码里没有——节点只占一行，而那一行是字段或类的声明，没有参数表。只对函数节点判：单行的字段长得一样。
    只对 Java / Kotlin 判：别的语言没有注解处理器，单行又没有括号的函数节点是真声明（`const f = x => x * 2`、Vuex 的 getter）。"""
    return (lang_of(n.path) in ("java", "kotlin") and n.start == n.end
            and 0 < n.start <= len(lines) and "(" not in lines[n.start - 1])


def in_file(n, lines):
    """节点的行范围落在文件里。没落的（伸到文件外面）是索引过期，或文件被截断、只读了前半截：登记与共识统计都不认。"""
    return 0 < n.start <= n.end <= len(lines)


def indent_of(raw):
    return re.match(r"[ \t]*", raw).group(0)


# ---------------------------------------------------------------- 声明块

_LOOKBACK = 60                      # 声明块上方的说明注释最多往上看这么多行（声明块自己不设上限：走到边界为止）
BLANK, COMMENT, ANNOT, DECL, CODE = "blank", "comment", "annot", "decl", "code"


def _window(lines, lo, hi, lang):
    """[lo, hi) 行连着过一遍词法 → (每一行的记号 [(种类, 文本, 列)], 这几行是不是落在前面开着的跨行字符串 / 注释里 → 它起始的行，否则 None)。

    跨行的字符串（Java 文本块）、注释算在它开始的那一行。行下标都是相对 lo 的。
    """
    per, inside = [[] for _ in range(hi - lo)], [None] * (hi - lo)
    line, col = 0, 0
    for kind, tok in lex("\n".join(lines[lo:hi]), lang, mid=lo > 0):     # 从文件中间开的窗口：起头的 / 按除号算
        per[line].append((kind, tok, col))
        nl = tok.count("\n")
        if nl and (kind == "c" or kind == "s"):
            for k in range(line + 1, min(line + nl + 1, hi - lo)):
                inside[k] = line
        if nl:
            line, col = line + nl, len(tok) - tok.rfind("\n") - 1
        else:
            col += len(tok)
    return per, inside


def _open_ended(kind, text, lang=""):
    """这个字符串 / 注释记号在行尾还没闭合：要么从上面某一行开进来，要么要开到下面去。
    别的记号（标识符、空白、标点）都算闭合——行尾的空格不是串。"""
    if kind == "c":
        if not text.startswith("/*"):
            return False
        if lang != "rust":
            return "*/" not in text
        depth, j = 1, 2               # Rust 的块注释可以嵌套：内层的 */ 关不上外层（与 _lex 同一规则）
        while j < len(text):
            if text.startswith("/*", j):
                depth, j = depth + 1, j + 2
            elif text.startswith("*/", j):
                depth, j = depth - 1, j + 2
                if not depth:
                    return False
            else:
                j += 1
        return True
    q = text[:1]
    m = _RAW.match(text) if q in "rb" else None
    if m:                                     # Rust 的原始串
        return text.find('"' + m.group(1), m.end()) < 0
    if kind != "s" or q not in "\"'`":
        return False
    if text.startswith(q * 3):                # 三引号：后面没有再出现才算没闭合
        return q * 3 not in text[3:]
    return len(text) < 2 or text[-1] != q


def _quick(raw, lang):
    """不用过词法就能定的行 → (身份, 括号数)；要过词法的返回 None。
    空行、注释行（行注释、块注释的抬头、正文与收尾）、既不以注解 / 引号开头又没有括号的行，看一眼就知道。"""
    t = raw.lstrip("\ufeff").strip()      # 第 1 行开头的 BOM 去掉再看：它不是空白，留着的话注释行、光杆注解行都会被当成普通代码
    if not t:
        return BLANK, 0
    rust = lang == "rust"
    # `#` 只在 Python 是行注释：TS/JS 里行首的 #name 是私有字段（ES2022），当注释的话它不再当声明块的边界，
    # 相邻成员的装饰器会归错（annot_block、decl_top 都拿这一步的结果）
    if t[0] == "*" or t.startswith("//") or t.startswith("/*") or lang == "python" and t[0] == "#":
        return COMMENT, 0
    if t[0] in "\"'`":
        return None                     # 引号 / 反引号开头：可能是跨行串的开头或收尾（注解参数里的文本块），得过词法
    if not rust and not t.startswith("@") and not ("(" in raw or "[" in raw or ")" in raw or "]" in raw):
        return CODE, 0
    return None


def _closed(S, k):
    """S[k] 是开括号：配平之后的位置；这一行里没配平时是 len(S)。"""
    d = 0
    while k < len(S):
        d += (S[k][1] in "([") - (S[k][1] in ")]")
        k += 1
        if d <= 0:
            break
    return k


def _line(T, rust):
    """声明块里的一行 → (身份, 这一行在字符串、注释之外新开的 ( [ 数（收尾行是负数）, 声明从这一行第几列开始)。

    身份：blank 空行或只有字符串；comment 只有注释；annot 只有注解 / 属性 / 装饰器（参数可以折行，括号可以没配平）；
    decl 注解带着声明（`@Deprecated void a();`、`#[cfg(test)] mod tests {`）；code 不是以注解开头的普通代码。
    行尾注释不算数：`@RestController // 说明` 仍是注解行。T 是这一行的记号 [(种类, 文本, 列)]。
    """
    S = [t for t in T if t[0] != "w" and t[0] != "c"]
    if not S:
        return (COMMENT if any(t[0] == "c" for t in T) else BLANK), 0, 0
    depth = sum((t[1] in "([") - (t[1] in ")]") for t in S)
    j = 0
    while j < len(S):
        if rust:
            k = j + (2 if S[j][1] == "#" and j + 2 < len(S) and S[j + 1][1] == "!" else 1)
            if S[j][1] != "#" or k >= len(S) or S[k][1] != "[":
                break
            j = _closed(S, k)
        else:
            if S[j][1] != "@" or j + 1 >= len(S) or S[j + 1][0] != "i" or S[j + 1][1] == "interface":
                break
            j += 2
            while j + 1 < len(S) and S[j][1] in (".", "::") and S[j + 1][0] == "i":
                j += 2
            if j + 1 < len(S) and S[j][1] == ":" and S[j + 1][0] == "i":      # Kotlin 的作用目标：@get:JsonProperty
                j += 2
            if j < len(S) and S[j][1] == "(":
                j = _closed(S, j)
        if j < len(S) and (S[j][1] in (",", "@") or rust and S[j][1] == "#"):   # 逗号、同一行上的下一个注解 / 属性
            continue
        break
    if j == 0:
        return CODE, depth, 0
    if j >= len(S) or all(t[1] in (",", ";", ")", "}") for t in S[j:]):
        return ANNOT, depth, 0                  # 数组式注解的元素行：以逗号收尾（`@Parameter(…),`），或最后一个元素带着收尾的括号
                                                # （`@Parameter(name = "size")})`）——只有注解，没带声明
    return DECL, depth, next(t[2] for t in S[j:] if t[1] not in (",", ";"))


_CLASS = {}         # 单独一行的身份 → (身份, 括号数, 声明起始列, 行尾还开着跨行串 / 注释, 行尾的串多半是上面开下来的)，按 (lang, 行文本) 记


def _class(lines, i, lang):
    """第 i 行单独过词法后的身份（同一种语言里文本相同的行结果一样，记下来）。"""
    raw = lines[i]
    key = (lang, raw)
    hit = _CLASS.get(key)
    if hit is None:
        rust, T, c = lang == "rust", [], 0
        for k, t in lex(raw, lang, mid=True):     # 单独一行：不知道前面是什么记号，开头的 / 按除号算
            T.append((k, t, c))
            c += len(t)
        kind, d, col = _line(T, rust)
        S = [t for t in T if t[0] != "w"]           # 不看空白：行首的缩进、行尾的空格都不是串的开头 / 结尾
        tail = bool(S) and _open_ended(S[-1][0], S[-1][1], lang)
        hit = (kind, d, col, tail,
               tail and (len(S) == 1 or S[-1][1].startswith('"""') and len(S[-1][1]) > 3))
               # 行尾是没闭合的串，它前面没有别的记号，或者它是三个双引号开头、后面还跟着东西：多半是上面开下来的文本块的收尾行
               # （单独看这一行，收尾的三个双引号像个开头的串，把它后面的右括号也吞了进去；正文与收尾的三个双引号同行时就是这样）
        if len(_CLASS) > 200000:
            _CLASS.clear()
        _CLASS[key] = hit
    return hit


def _one(lines, i, lang):
    """声明块回扫里的第 i 行 → (身份, 这一行新开的括号数, 声明从第几列开始, 这一段从哪一行开始)。

    最后一项只在这一行落在上面开下来的跨行串里、或是它的收尾行时不同（注解参数里文本块的收尾行：三个双引号后面跟着右括号，
    或者收尾的三个双引号前面还有正文）：往上找到它的开头，整段并成一条注解来算，所以那一串记号得连着取。
    """
    q = _quick(lines[i], lang)
    if q:
        return q[0], q[1], 0, i
    kind, d, col, _, tail = _class(lines, i, lang)
    if not tail:
        return kind, d, col, i
    for k in (2, 8, 32, 128, 512):            # 一次比一次大：文本块再长也在几百行内闭合；前面几个窗口都没找到开头才放大
        lo = max(0, i + 1 - k)
        per, inside = _window(lines, lo, i + 1, lang)
        s = inside[i - lo]
        if s is not None and s < i - lo:
            kind, d, col = _line(per[s] + per[i - lo], lang == "rust")
            return kind, d, col, lo + s
        if lo == 0:
            break
    return kind, d, col, i


def _span(lines, lo, limit, lang):
    """第 lo 行开了个跨行的串 / 注释：连着算到它闭合 → (窗口各行的记号, 收尾行的下标)。
    窗口从 4 行起，串在窗口的最后一行还没闭合（或者最后一行整个落在它里面——分不清是刚好闭合还是被切断了）就放大。"""
    hi = min(limit, lo + 4)
    while True:
        per, inside = _window(lines, lo, hi, lang)
        last = hi - 1 - lo
        while last > 0 and inside[last] is None:
            last -= 1
        if hi >= limit or not _open_at_end(per, inside, lang):
            return per, last
        hi = min(limit, lo + (hi - lo) * 4)


def _open_at_end(per, inside, lang=""):
    """窗口的最后一行还在跨行的串 / 注释里面（或者它自己的最后一个记号没闭合）。"""
    last = len(per) - 1
    if inside[last] is not None and not per[last]:
        return True
    return bool(per[last]) and _open_ended(per[last][-1][0], per[last][-1][1], lang)


def _block(lines, n, lang):
    """声明块 → (顶行, 声明行)：0 基。顶行是注解 / 属性 / 装饰器的第一行（没有就是节点首行）；
    声明行是块里第一个不是注解的行。索引过期（节点伸到文件外面）时按文件里的行算。

    只对真正要看的行过词法：空行、注释行、没有括号的普通代码一眼就定得下来，文本相同的行只算一次。
    """
    if not lines or n.start < 1:
        return 0, 0
    rust = lang == "rust"
    s0 = min(n.start - 1, len(lines) - 1)
    # 往下找声明行不设行数上限：声明行一定在节点范围里（节点 = 注解 + 声明 + 函数体）。从节点首行只看 61 行的话，
    # 连写更长的注解会留头丢尾，丢的正是紧挨声明的那几条（@GetMapping、@Scheduled）
    limit = min(max(n.end, n.start), len(lines))
    # 往下：声明行。注解的参数可以折行，括号里的续行、注释行、文本块都算注解的一部分；
    # 见过注解行之后，注解与声明之间的注释行也不算边界——可节点首行本身就是注释的，到它为止
    i, depth, seen = s0, 0, False
    while i < limit:
        q = _quick(lines[i], lang)
        if q is not None and q[0] != COMMENT:       # 续行、空行：注解括号里的照常走过，括号配平了就是声明
            if depth <= 0:
                break
            depth += q[1]
            i += 1
            continue
        kind, d, _, open_end, _ = _class(lines, i, lang) if q is None else (COMMENT, 0, 0, False, False)
        if kind == COMMENT:
            if not seen:
                break
            if q is not None and lines[i].lstrip("\ufeff").lstrip().startswith("/*"):     # 块注释的抬头行：跨行的要连着算到它闭合
                open_end = _class(lines, i, lang)[3]
            if open_end:
                per, last = _span(lines, i, limit, lang)
                if any(t[0] not in ("w", "c") for t in per[last]):       # 闭合的这一行后面还跟着代码：多半就是声明，到这儿为止
                    i += last
                    break
                i += last
            i += 1
            continue
        if not (depth > 0 or kind == ANNOT):
            break
        seen = True
        depth += d
        i += 1
        if open_end:                    # 这一行开了个跨行的串 / 注释（注解参数里的文本块）：连着算到它闭合，中间的行不看
            per, last = _span(lines, i - 1, limit, lang)
            if last:
                depth += _line(per[last], rust)[1]      # 收尾行上它自己的记号（右括号）算这一行的
            i += last
    end = i
    # 往上：注解块的顶行。need 是还开在上面的括号数：不是注解的行，只有收尾行 / 续行（need > 0）、并且数到配平时落在注解行上才算，
    # 否则是上一个语句、上一个成员（没有收尾符的也算）的代码；注解括号里的注释行是注解的一部分。
    # 不设行数上限：走到第一个边界为止，连写再长的注解也是这一个块的（设上限的话留尾丢头，丢的正是最上面那几条）
    top, i, need = s0, s0 - 1, 0
    while i >= 0:
        kind, d, _, start = _one(lines, i, lang)
        if start < i:
            i = start
        if kind == COMMENT:
            i -= 1          # 注解与声明之间夹的注释不是边界（与向下同口径）；上方没有注解时 top 不动，说明仍归块上方
            continue
        if need:
            if kind == BLANK:       # 注解参数折行里的空行也是注解的一部分
                i -= 1
                continue
            if kind != ANNOT and kind != CODE:
                break
            need -= d
            if need < 0 or (need == 0 and kind != ANNOT):
                break                   # 括号不是注解开的：是上一个语句的收尾行，走过的这几行都不算
            if need == 0:
                top = i
        elif kind == ANNOT:
            if d > 0:                   # 它开的括号在下面没人关：源码或索引不规整，认到这里
                break
            if d < 0:
                need = -d               # 注解的收尾行（数组的最后一个元素与 }) 同行）：同收尾行 / 续行的走法，往上找开括号
            else:
                top = i
        elif kind == CODE and d < 0:
            need = -d                   # 收尾行 / 续行：往上找开括号，找到了、并且是注解才算这一段的
        else:
            break
        i -= 1
    return top, end


def decl_top(lines, n, lang):
    """声明块的顶行（0 基）：节点首行，或者它上方连着的注解 / 属性 / 装饰器的第一行（参数折行的也算）。
    空行、上一个成员是边界；注解与声明之间夹的注释不是（与向下扫描同口径）。"""
    return _block(lines, n, lang)[0]


def _code_part(raw, T, carried):
    """一行去掉行尾注释（字符串里的 // 不算）之后的文本；只有注释的、落在上面开的跨行字符串 / 注释里的给空串。
    carried：这一行接在跨行的字符串 / 注释后面——只从它自己的记号算起，前面的那一截是别人（文本块、Javadoc）的尾巴。"""
    if not T:
        return ""
    last = -1
    for k, t in enumerate(T):
        if t[0] != "w" and t[0] != "c":
            last = k
    cut = next((T[k][2] for k in range(last + 1, len(T)) if T[k][0] == "c"), len(raw))
    return raw[(T[0][2] if carried else 0):cut].strip()


def annot_block(lines, n, lang):
    """声明块里的注解文本 → [文本]，按源码顺序，参数折行的并成一行，每条去掉行尾注释（字符串里的 // 不算）；没有返回 []。

    索引常把方法上方的注解算进方法节点（节点首行就是第一个注解行），所以先从节点首行往下找到声明那一行，
    再从那里往上收到第一个边界——空行、注释行、上一个成员。注解与声明写在同一行的，取同一行上注解的那一段。
    参数里的文本块（Java 的三个双引号串）可以跨很多行：中间的行、收尾的行原文照收，注解原文里看得到它的内容。
    """
    if not lines or n.start < 1:
        return []
    top, end = _block(lines, n, lang)
    per, inside = _window(lines, top, min(end + 1, len(lines)), lang)     # 从块顶连着算：注解参数里的文本块不会被切断
    out = []
    for k in range(top, end):
        T, s = per[k - top], inside[k - top]
        if s is not None and any(kind == "s" and "\n" in t for kind, t, _ in per[s]):
            out.append(lines[k].strip() if not T else _code_part(lines[k], T, False))   # 文本块的中间行 / 收尾行：原文就是注解参数
        else:
            out.append(_code_part(lines[k], T, s is not None))
    if end < len(lines):
        kind, _, col = _line(per[end - top], lang == "rust")
        if kind == DECL:
            out.append(lines[end][:col].strip())
    return [x.lstrip("\ufeff") for x in out if x]      # 第 1 行开头的 BOM 不跟着注解原文走（触发词、说明里带一个看不见的字符）


# ---------------------------------------------------------------- 说明与注解文本

_DOC_ANNOTATIONS = (("Operation", "summary"), ("ApiOperation", "value"))     # 接口说明：OpenAPI 的 @Operation、旧版 springfox 的 @ApiOperation
_CLASS_TAG = ("Tag", "name")                                                # 类上的 @Tag(name = "…")：芋道写「管理后台 - 用户」这类接口分组


_MARKER = re.compile(r"[#@]_+[A-Z]+(?:_[A-Z]+)*_+")     # @__PURE__、@__NO_SIDE_EFFECTS__、#__PURE__


def _is_divider(body):
    """分隔线注释（── 小标题 ──）：线字符连成段（`──` 两段也是线）、总数不少于三个、字很少，不算说明。
    散开的单个 - _ 不算线（max_retries_exceeded_flag 是说明），连成两段但总共只有两个的也不算（TODO--fix later）。"""
    line = r"[-─━=═_]"
    return (bool(re.search(line + "{2,}", body)) and len(re.findall(line, body)) >= 3
            and len(re.sub(line + r"|\s", "", body)) <= 24)


def _not_doc(body):
    """不算说明的注释：分隔线，以及打包器的纯函数标记（@__PURE__、@__NO_SIDE_EFFECTS__）——索引常把它收成 docstring。"""
    return _is_divider(body) or bool(_MARKER.fullmatch(body))


def _comment_body(t):
    """一行注释去掉注释符之后的正文。只去掉块注释收尾的 */：结尾的 / 和 * 可能就是说明的一部分（网址、通配符）。"""
    if t.startswith("*/"):                         # 块注释的收尾行：后面没有说明
        return ""
    body = re.sub(r"^(///|//!|//|#|/\*\*?|\*)\s?", "", t)
    if not t.startswith(("//", "#")):
        body = re.sub(r"\*+/\s*$", "", body)      # `**/` 收尾的星号也是注释符
    return body.strip()


def source_doc(lines, top, lang):
    """声明块上方紧挨着的注释 → (有没有, 文本)。索引的 docstring 漏掉带属性的 Rust 与行注释，这里补上。

    分隔线注释不是说明：跳过它继续向上看；剥掉注释符之后是空的（`/**`、`*/`、光杆的 //）也不算有说明。
    """
    i, got = top - 1, []
    for _ in range(_LOOKBACK):
        if i < 0:
            break
        t = lines[i].lstrip("\ufeff").strip()      # 第 1 行开头的 BOM 去掉再看：它不是空白，留着的话这一行的注释认不出来
        is_comment = (lang == "python" and t.startswith("#") and not t.startswith("#!")) or (
            lang != "python" and t.startswith(("//", "/*", "*")))
        if not t or not is_comment:
            break
        body = _comment_body(t)
        i -= 1
        if body and not _not_doc(body):
            got.append(body)
    text = " ".join(reversed(got))
    return bool(text), text


def _annot_span(text, name, lang):
    """text（声明块拼成的一行）里 @name 的位置 → (@ 的位置, 名字结束的位置, 参数开始的位置, 参数结束的位置)；
    没有参数表时后两个是 None；没有这个注解返回 None。名字可以带包名（io.swagger.v3.oas.annotations.Operation）。

    两件事都建在词法记号上：@Name( 只在代码里找——字符串、注释里提到的 `@GetMapping("/old")`、`@Operation(…)` 都不是注解，
    不能抢在真正的那一个前面，名字与括号之间夹的注释也不碍事；参数的括号只数标点记号——字符串里的括号（包括文本块里落单的）
    不算数。名字前面可以带 Kotlin 的作用目标（@get:JsonProperty）。
    """
    toks, pos = [], 0
    for kind, tok in lex(text, lang):
        toks.append((kind, tok, pos))
        pos += len(tok)
    m = re.search(r"@\s*(\w+\s*:\s*)?((?:[\w.]+\.)?%s)\b\s*(\()?" % re.escape(name),
                  "".join(" " * len(tok) if kind in ("s", "c") else tok for kind, tok, _ in toks))
    if not m:
        return None
    at, end = m.start(), m.end(2)      # end：名字（连作用目标、包名）在原文里的结束位置——名字与括号之间可能夹着注释
    if not m.group(3):
        return at, end, None, None
    depth, i = 0, m.end()               # i：左括号之后
    for kind, tok, pos in toks:
        if pos < i - 1 or kind != "p":      # 左括号自己记在 i - 1：它也要数进去，否则配平永远到不了 0、参数段吞到文本末尾
            continue
        if tok in "([":
            depth += 1
        elif tok in ")]":
            depth -= 1
            if depth == 0:
                return at, end, i, pos
    return at, end, i, len(text)


def _doc_value(block, name, key, lang):
    """注解里当说明用的那个字符串（@Operation 的 summary、@Tag 的 name）：写在参数的哪个位置都认，第一个位置参数也算。
    没有返回空串。在词法记号上找 `key = "字符串记号"`——对着原始参数串跑正则会跨过别的参数的字符串
    （`description = "字段 name = "` 后面跟着 `name = "管理后台"`，取到的是垃圾）。"""
    text = " ".join(block)
    span = _annot_span(text, name, lang)
    if not span or span[2] is None:
        return ""
    toks = [t for t in lex(text[span[2]:span[3]], lang) if t[0] not in ("w", "c")]
    got = ""
    for k, (kind, tok) in enumerate(toks):
        if kind == "i" and tok == key and toks[k + 1:k + 2] == [("p", "=")] and toks[k + 2:k + 3] and toks[k + 2][0] == "s":
            got = toks[k + 2][1]
            break
    if not got and toks and toks[0][0] == "s":
        got = toks[0][1]
    q = got[:1]
    body = got[3:-3] if len(got) >= 6 and got.startswith(q * 3) and got.endswith(q * 3) else got[1:-1]
    return body.replace('\\"', '"').strip()


def annotation_doc(lines, n, lang):
    """方法上的接口说明注解 → 说明文本，没有返回空串。"""
    if lang not in ("java", "kotlin"):
        return ""
    block = annot_block(lines, n, lang)
    for name, key in _DOC_ANNOTATIONS:
        got = _doc_value(block, name, key, lang)
        if got:
            return got
    return ""


def tag_of(root, cls):
    """类上的 @Tag(name = "…")：芋道写「管理后台 - 用户」这类接口分组。没有返回空串。"""
    if cls is None:
        return ""
    lang = lang_of(cls.path) or ""
    return _doc_value(annot_block(file_lines(root, cls.path), cls, lang), *_CLASS_TAG, lang)


def annot_text(root, n, name):
    """节点声明块里名字叫 name 的那个注解的原文（不带 @，带参数）：@Scheduled(fixedDelay = 1000) → Scheduled(fixedDelay = 1000)。
    参数可以折行；同一行上有几个注解时只取这一个。块里找不到（索引只给了注解名）就返回名字本身。"""
    lang = lang_of(n.path) or ""
    text = " ".join(annot_block(file_lines(root, n.path), n, lang))
    span = _annot_span(text, name, lang)
    if not span:
        return name
    at, name_end, args, close = span
    head = text[at + 1:name_end].strip()
    return head if args is None else head + "(" + text[args:close] + (")" if close < len(text) else "")


def split_top_args(text, lang):
    """一段参数串（括号里面的那一段）按顶层逗号切开 → [参数原文…]。在词法记号上切：字符串里的逗号、
    括号与花括号里的逗号不算。记号之间补空格，`a.b` 的点两侧不补——只认标识符之间的点记号，
    字符串字面量内部的 ` . ` 原样保留（缓存名、主题名带空格时不能被静默改写）。"""
    buf, out, depth = [], [], 0
    for kind, tok in lex(text, lang):
        if kind in ("w", "c"):
            continue
        if kind == "p":
            if tok in "([{":
                depth += 1
            elif tok in ")]}":
                depth = max(0, depth - 1)
            elif tok == "," and depth == 0:
                if buf:
                    out.append(buf)
                buf = []
                continue
        buf.append((kind, tok))
    if buf:
        out.append(buf)
    return [_glue(b) for b in out]


def _glue(buf):
    out = []
    for k, (kind, tok) in enumerate(buf):
        if out:
            pk, pt = buf[k - 1]
            dot = (kind == "p" and tok == "." and pk in ("i", "n")) or (pk == "p" and pt == "." and kind in ("i", "n"))
            if not dot:
                out.append(" ")
        out.append(tok)
    return "".join(out)


def annot_args(root, n, name):
    """节点声明块里 @name 的参数 → {"属性名": 表达式原文}；位置参数按出现次序记成 "0"、"1"…。
    没有这个注解、注解不带参数表，都给 {}。表达式原文不去引号、不解常量：要不要解由调用方按用途定
    （契约的路由要解常量，缓存名、主题名是字面量就够了）。"""
    lang = lang_of(n.path) or ""
    text = " ".join(annot_block(file_lines(root, n.path), n, lang))
    span = _annot_span(text, name, lang)
    if not span or span[2] is None:
        return {}
    out = {}
    for pos, item in enumerate(split_top_args(text[span[2]:span[3]], lang)):
        key = str(pos)
        m = re.match(r"^([A-Za-z_]\w*)\s*=(?!=)\s*(.+)$", item, re.S)
        if m and m.group(1) not in ("true", "false", "null"):
            key, item = m.group(1), m.group(2)
        out[key] = item
    return out


def node_doc(root, n):
    """节点上的说明：索引的 docstring；索引没收（Rust 带属性的函数、行注释），或收的是分隔线、纯函数标记，就取声明块上方的注释；
    都没有（芋道这类仓库不写 Javadoc）就取方法上的接口说明注解。"""
    if n.has_doc() and not _not_doc(n.doc.strip()):
        return n.doc
    lang = lang_of(n.path) or ""
    lines = file_lines(root, n.path)
    top = decl_top(lines, n, lang)
    got, text = source_doc(lines, top, lang)
    if not got and top > 0:                 # 包在 useCallback(…) 这类调用里的箭头函数：节点从回调那一行起，上一行的括号没配平——说明写在那个语句的上方
        prev = [c for _, _, c in code_chars(lines, top - 1, top - 1, lang)]
        if (sum(c in "([" for c in prev) > sum(c in ")]" for c in prev) and prev.count("{") <= prev.count("}")):
            got, text = source_doc(lines, top - 1, lang)     # 上一行同时开了花括号的（useEffect(() => {）不算：那是块，节点是块里面另起的声明
    return text if got else annotation_doc(lines, n, lang)
