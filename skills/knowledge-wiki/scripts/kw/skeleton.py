"""声明登记：一个源文件 → 每种声明（类型 / 变量 / 函数）最多 TOP_N 条，写成占位符形式。

只取声明头（注解行 + 签名，到函数体为止），函数体一个字符都不进模板；
名字、类型、字面量换成占位符（写法同 JetBrains 的 Live Template：$NAME$、$TYPE$、$PARAMS$、$VALUE$、$END$）。
补注只读 NOTES.md 的生效区。"""

from __future__ import annotations

import copy
import re

from .roles import head_end, marks_of, record_decls
from .scan import (body_start, code_chars, decl_top, generated_member, in_file, indent_of, last_closed_pair, lex, match_brace,
    split_top_args)
from .util import CLASS_KINDS, FUNC_KINDS, VAR_KINDS, fence_state, file_lines


TOP_N = 3                                   # 每种声明最多登记几条

# 声明的三类，也是输出顺序：先类型，再变量，后函数
CATEGORIES = (("type", "类型"), ("var", "变量"), ("func", "函数"))
TYPE_KINDS = CLASS_KINDS | frozenset(["type_alias", "record", "object"])
NAME_PH = {"type": "$TYPE_NAME$", "var": "$FIELD_NAME$", "func": "$METHOD_NAME$"}
PH_NAME, PH_TYPE, PH_PARAMS, PH_VALUE, PH_END = "$NAME$", "$TYPE$", "$PARAMS$", "$VALUE$", "$END$"

LEGEND = (
    "占位符（JetBrains Live Template 写法）：$NAME$ 与文件同名的主声明；",
    "$TYPE_NAME$ / $FIELD_NAME$ / $METHOD_NAME$ 是登记的类型 / 变量 / 函数自己的名字；",
    "$TYPE$ 类型、$PARAMS$ 参数表、$VALUE$ 字面量或初值、$END$ 函数体或类型成员。占位符表见同目录 README。",
)

# 语言自带、人人都有的类型名与字面量：不算真实命名，原样保留。按语言分开——同一个名字在一种语言里是内置、
# 在另一种里就是仓库自己的类型（Go 的 Error 是 domain.Error，Java 的 Result 多半是自己的枚举；Rust 的 Result 才是内置）
_JAVA = "void int long short byte char boolean float double var String Object Integer Long Short Byte Character Boolean " \
        "Float Double Number Void Enum Record Class Exception IOException RuntimeException Throwable Error Comparable " \
        "CharSequence Iterable Optional List Map Set Collection"
_TS = "any unknown never string number bigint symbol object null undefined true false Promise Array Record Partial Required " \
      "Pick Omit Readonly Date Function Error Map Set"
BUILTIN = {
    "java": frozenset(_JAVA.split()),
    "kotlin": frozenset((_JAVA + " Unit Any Nothing").split()),
    "ts": frozenset(_TS.split()), "vue": frozenset(_TS.split()),
    "go": frozenset("any error string bool byte rune int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr "
                    "float32 float64 complex64 complex128".split()),
    "python": frozenset("Any Optional Union Literal Callable Awaitable Coroutine AsyncIterator Generator Iterator Iterable "
                        "Sequence Mapping ClassVar Final Self Annotated True False None object type str int float bool bytes "
                        "list dict set tuple".split()),
    "rust": frozenset("Option Some None Ok Err Result String str Vec Box Slice Fn FnMut FnOnce Copy Clone Debug Default Drop "
                      "PartialEq Eq Hash Send Sync Ord PartialOrd isize usize i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f32 f64 "
                      "bool char Self".split()),
}

# 算得上「写法」一部分的修饰词：注解、修饰词都相同才是同一种写法
MODIFIERS = frozenset("""
public private protected static final abstract synchronized native strictfp default volatile transient
async suspend inline open operator override external export declare readonly const let var pub mut unsafe
""".split())

_IDENT = re.compile(r"[A-Za-z_]\w*")
def _kt_name(s, name, lang):
    """Kotlin 的反引号名字（`enter-quit`）：记号与索引里的名字带不带反引号都对得上。"""
    return lang == "kotlin" and len(s) > 2 and s[0] == s[-1] == "`" and s[1:-1] == name.strip("`")


def comment_prefix(lang):
    return "# " if lang == "python" else "// "


def _c(lang, text):
    """一行注释；空文本给光杆注释符。"""
    return comment_prefix(lang) + text if text else comment_prefix(lang).rstrip()


# ---------------------------------------------------------------- 词法


def tokenize(text, lang):
    """去掉注释；限定名（a.b、a::b）并成一个记号（q）。"""
    T = [t for t in lex(text, lang) if t[0] != "c"]
    out, i = [], 0
    while i < len(T):
        k, s = T[i]
        if k != "i":
            out.append((k, s))
            i += 1
            continue
        j, path = i, [s]
        while j + 3 < len(T) and T[j + 1][0] == T[j + 2][0] == "p" and T[j + 1][1] == T[j + 2][1] == ":" and T[j + 3][0] == "i":
            path += ["::", T[j + 3][1]]
            j += 3
        while j + 2 < len(T) and T[j + 1][0] == "p" and T[j + 1][1] == "." and T[j + 2][0] == "i":
            path += [".", T[j + 2][1]]
            j += 2
        out.append(("q", "".join(path)) if len(path) > 1 else (k, s))
        i = j + 1
    return out


# ---------------------------------------------------------------- 哪些算声明、怎么算同一种写法


def category(n):
    """索引节点 → type / var / func；不登记的返回 None。"""
    if n.kind in FUNC_KINDS:
        return "func"
    if n.kind in VAR_KINDS:
        return "var"
    return "type" if n.kind in TYPE_KINDS else None


_RUST_ATTRS = re.compile(r"\s*((?:#\[[^\]]*\]\s*)*)")


def _rust_test_modules(lines):
    """Rust 源文件里内联的测试模块（#[cfg(test)] mod tests { … }）→ [(起始行, 结束行)]（0 基、含首尾）。里面的声明不登记。"""
    out = []
    for i, raw in enumerate(lines):
        same = _RUST_ATTRS.match(raw).group(1)            # 与 mod 写在同一行上的属性
        rest = raw[len(same):]
        col = rest.find("{")
        if col < 0 or not re.match(r"(?:pub(?:\([^)]*\))?\s+)?mod\s+[\w:]+\s*\{", rest):
            continue
        j, cfg_test = i - 1, bool(re.search(r"#\[cfg\((?:test\b|all\(test)", same))
        while j >= 0 and i - j <= 6 and lines[j].strip().startswith(("#[", "//")):
            cfg_test = cfg_test or lines[j].strip().startswith(("#[cfg(test)]", "#[cfg(all(test"))
            j -= 1
        close = match_brace(lines, i, len(same) + col, len(lines) - 1, "rust") if cfg_test else None
        if close:
            out.append((i, close[0]))
    return out


def _sig_facts(toks, name):
    """记号流里到声明的名字为止：(修饰词元组, 名字前有没有闭合过括号组, 找到名字没有)。注解的参数里不算。"""
    mods, depth, paren, opened, found = [], 0, False, False, False
    args = args_d = chain = 0
    for k, s in toks:
        if k == "w":
            chain = 0 if "\n" in s or chain == 1 else chain
            continue
        if k in ("s", "n"):
            continue
        if k == "p":
            if s == "@":
                chain = 1
            elif chain:
                chain = 2 if s == "(" else 0
            if s in "([{":
                depth += 1
                if chain == 2 and s == "(":
                    args, args_d = 1, depth
                elif s == "(" and depth == 1 and not args:
                    opened = True
            elif s in ")]}":
                depth -= 1
                if args and depth < args_d:
                    args = 0
                if s == ")" and opened and depth == 0:
                    paren, opened = True, False
            continue
        if chain == 1:
            chain = 2
        elif chain == 2:
            chain = 0
        if args:
            continue
        if depth == 0 and k == "i" and s == name:
            found = True
            break
        if depth == 0 and s in MODIFIERS:
            mods.append(s)
    return tuple(dict.fromkeys(mods)), paren, found


def shape_of(lines, n, lang, marks):
    """写法键：(类别, 类型的种类, 注解集合, 修饰词, 是否公有/导出, 名字前有无括号组)。只读到节点的头 20 行。"""
    cat = category(n)
    top = decl_top(lines, n, lang)
    mods, paren, _ = _sig_facts(tokenize("\n".join(lines[top:min(n.end, top + 20)]), lang), n.name)
    exported = (bool({"public", "export", "pub"} & set(mods)) or (lang == "go" and n.name[:1].isupper())
                or (lang in ("kotlin", "python") and n.name[:1] != "_"
                    and not {"private", "protected", "internal"} & set(mods)))
    return (cat, n.kind if cat == "type" else "", marks, mods, exported, paren)


def _same_line_nested(lines, n, m, lang):
    """同一行上开始的函数 m：n 的名字在这一行的首次出现落在 m 的函数体花括号里 → n 是函数体内的局部声明。
    单行类体里的成员与单行函数体里的局部变量，行号上与它们的容器分不开（都同一行开始），只能看列。
    取首次出现：record 组件 `record R(int a) { static R of(int a) {…} }` 的 a 在参数表里先出现、
    不在 of 的体括号里，不算嵌在 of 里。"""
    pair = last_closed_pair(lines, m.start, m.end, lang)
    if not pair or pair[0] != n.start - 1 or pair[2] != pair[0]:
        return False
    mt = re.search(r"\b%s\b" % re.escape(n.name), lines[n.start - 1])
    return bool(mt and pair[1] < mt.start() < pair[3])


def file_decls(root, path, graph, lang, deco=None):
    """一个文件里能登记的声明 → ([(节点, 类别, 写法键, 是否嵌在函数里)], 注解处理器生成的成员数)。
    索引节点按源码顺序；record / object 是补登记的，拼在后面（role_decls 的排序键里带行号，实际输出仍有序）。

    不登记：行范围伸到文件外面的（索引过期）、名字不是普通标识符的（匿名类；Kotlin 的 `反引号名字` 除外）、
    嵌在函数里的变量和类型（函数嵌在函数里的只是排后面；与函数同行开始的按列判，见 _same_line_nested）、
    Rust 内联测试模块里的。
    deco 是 decorates_of 的结果：没有索引连接（自检的手写节点）时注解集合是空的。
    """
    lines = file_lines(root, path)
    nodes = [n for n in graph.by_file.get(path, ()) if in_file(n, lines)]
    tests = _rust_test_modules(lines) if lang == "rust" else []
    extra = record_decls(lines, {n.name for n in nodes if n.kind in TYPE_KINDS}, path) if lang in ("java", "kotlin") else []
    funcs = [n for n in nodes if n.kind in FUNC_KINDS and not generated_member(lines, n)]     # 判断「嵌在函数里」只看有源码的函数
    generated, out = 0, []
    for n in nodes + extra:
        cat = category(n)
        nm = n.name or ""
        if cat is None or not (_IDENT.fullmatch(nm) or _kt_name(nm, nm, lang)):
            continue
        if cat == "func" and generated_member(lines, n):
            generated += 1
            continue
        if any(a <= n.start - 1 <= b for a, b in tests):   # 单行的测试模块首尾同行：里面的函数与它同一行
            continue
        nested = any(m is not n and (m.start < n.start <= m.end
                                     or (m.start == n.start and _same_line_nested(lines, n, m, lang))) for m in funcs)
        if nested and cat != "func":
            continue
        out.append((n, cat, shape_of(lines, n, lang, frozenset(marks_of(n, deco or {}))), nested))
    return out, generated


# ---------------------------------------------------------------- 一条声明 → 占位符写法


def placeholderize(text, lang, name, name_ph, mode, params=False, expr_body=False):
    """声明头 → 占位符写法；找不到声明的名字返回 None。

    mode：func（函数：参数表换 $PARAMS$）/ var（变量：初值换 $VALUE$）/ type（类型：成员或右值换 $END$）。
    params：类型声明的名字后紧跟的括号组是参数表，换成 $PARAMS$（record、Kotlin 的主构造）。
    expr_body：没有函数体的函数，`= 表达式` 的右边换 $END$。

    保留：语言关键字与修饰词、注解 / 装饰器 / Rust 属性的名字、语言内置类型、一两个字母的泛型参数。
    注解的参数里只留「名 =」的成员名与 true / false；限定名（a.b、a::b）整段算一个类型。
    """
    toks = tokenize(text, lang)
    builtin = BUILTIN.get(lang, frozenset())
    sig = [x for x, t in enumerate(toks) if t[0] != "w"]
    nxt, j = [None] * len(toks), None
    for x in reversed(sig):
        nxt[x] = j
        j = x

    def after(x, k=1):
        """x 之后第 k 个非空白记号；没有了给空串。"""
        for _ in range(k):
            x = nxt[x] if x is not None else None
        return toks[x][1] if x is not None else ""

    # 箭头函数（头以 `) => {` 结尾）：参数表是 => 前面那一组括号；其余函数是名字后第一组括号
    p_open = -1
    if mode == "func" and len(sig) >= 4 and toks[sig[-1]][1] == "{" and toks[sig[-2]][1] == ">" \
            and toks[sig[-3]][1] == "=" and toks[sig[-4]][1] == ")":
        d = 0
        for x in reversed(sig[:sig[-4] + 1]):
            if toks[x][1] == ")":
                d += 1
            elif toks[x][1] == "(":
                d -= 1
                if d == 0:
                    p_open = x
                    break
    arrows, stack = set(), []                   # 变量里函数类型的参数表：(…) => … / (…) -> …
    for x in sig:
        s = toks[x][1]
        if s in "([{":
            stack.append(x)
        elif s in ")]}" and stack:
            o = stack.pop()
            if s == ")" and after(x) in ("=", "-") and after(x, 2) == ">":
                arrows.add(o)

    out, depth = [], 0
    named = skip = skip_d = args = args_d = attr = chain = angle = struct = 0
    prev = -1
    inner = cut = had_params = False
    for x, (k, s) in enumerate(toks):
        if cut:
            break
        if skip:                                # 参数表里：丢到配对的右括号为止
            if s in "([{":
                skip_d += 1
            elif s in ")]}":
                skip_d -= 1
                if skip_d == 0:
                    skip = 0
                    if inner:
                        out.append(PH_PARAMS)
                    out.append(s)
                    depth -= 1
                    prev = x
            elif k != "w":
                inner = True
            continue
        if k == "w":
            if "\n" in s or chain == 1:
                chain = 0
            out.append(s)
            continue
        if k == "s":
            out.append(s[0] + PH_VALUE + s[-1])
        elif k == "n":
            out.append(PH_VALUE)
        elif k == "p":
            if named and not (depth or angle or args or attr) and s in "=:,;":
                struct += 1                # 名字与括号之间的 = : , ；（Kotlin 的父类列表）：之后那组括号不是参数表
            if s == "<" and named and not (depth or args or attr) and prev >= 0 and (toks[prev][0] in ("i", "q") or toks[prev][1] == ">"):
                angle += 1                # 名字之后紧跟标识符的 < 开的是泛型：<T = string> 里的 = 与逗号都不算数
            elif s == ">" and angle and toks[prev][1] not in ("=", "-"):
                angle -= 1                # => 与 -> 的 > 不关泛型（FnOnce(T) -> U 这类上界）
            if s in "([{":
                depth += 1
                if chain == 2 and s == "(":
                    args, args_d = 1, depth
                if lang == "rust" and s == "[" and out and out[-1] in ("#", "!"):
                    attr += 1
                if s == "(" and named and not args and (x == p_open or not angle and (
                        (mode == "var" and x in arrows)
                        or (p_open < 0 and not had_params and depth == 1 and (mode == "func" or (params and not struct))))):
                    # 泛型 <…> 里的括号组不是参数表（FnOnce(T) 这类上界）；箭头头 p_open 不会开在泛型里
                    skip = skip_d = 1
                    inner = False
                    had_params = True         # 参数表只收一次：Go 的多值返回 (int, error) 也是名字后的一组括号
                    out.append(s)
                    prev = x
                    continue
                if mode in ("type", "var") and named and s == "{" and depth == 1 and not attr:
                    out.append(s)              # 类型 / 带类体枚举常量的成员：到 { 为止
                    break
            elif s in ")]}":
                depth -= 1
                if args and depth < args_d:
                    args = 0
                if attr and s == "]":
                    attr -= 1
            elif s == "@" and not attr:
                chain = 1
            elif (s == "=" and depth == 0 and named and not angle and after(x) not in ("=", ">")
                  and (mode in ("var", "type") or expr_body)):
                out.append(s)
                out.append(" " + (PH_VALUE if mode == "var" else PH_END))
                cut = True
                continue                       # 初值 / 类型的右值 / 表达式体：不要了
            elif mode == "type" and lang == "python" and s == ":" and named and depth == 0:
                out.append(s)
                break
            if chain == 2:
                chain = 0                       # 注解名之后不是 ( ：注解到名字为止
            out.append(s)
        else:                                   # 标识符 / 限定名
            if attr:                            # Rust 属性里的名字原样保留
                out.append(s)
            elif chain == 1:                    # 注解 / 装饰器的名字
                chain = 2
                out.append(s)
            else:
                if chain == 2:
                    chain = 0
                if args:                        # 注解的参数：只留「名 =」的成员名与 true / false
                    if s in ("true", "false", "True", "False", "None") or (after(x) == "=" and after(x, 2) != "="):
                        out.append(s)
                    elif not (out and out[-1] == PH_VALUE and all(t[1] == "." for t in toks[prev + 1:x] if t[0] != "w")):
                        out.append(PH_VALUE)    # A.B 接着上一个 $VALUE$：限定名整段只记一个
                elif k == "q":
                    out.append(PH_TYPE)
                elif not named and depth == 0 and (s == name or _kt_name(s, name, lang)) and not (
                        mode in ("var", "func") and lang != "go" and nxt[x] is not None and toks[nxt[x]][0] in ("i", "q")):
                    # 名字后紧跟标识符：这一处是类型不是名字（private Foo Foo; / public Foo Foo()），留给类型占位符。
                    # Go 除外：var a, b Foo 的类型写在声明符之后，名字后面跟的才是类型
                    out.append(name_ph)
                    named = 1
                elif re.fullmatch(r"[A-Z][A-Z0-9]?", s) or s in builtin or s[0].islower():
                    out.append(s)
                else:
                    out.append(PH_TYPE)
        prev = x
    return "".join(out) if named else None


def _tail(line):
    """声明末行收尾的 ; 或 ,：右边被换成占位符之后要补回去。行尾跟的注释不算。"""
    m = re.search(r"\s*([;,])\s*(?:(?://|#(?!\[)).*)?$", line)
    return m.group(1) if m else ""


def _own_span(raw, name, lang, cat=None):
    """一行里有好几段声明时，名字所在的这一段 → (起始列 或 None, 结束列, 怎么收的尾)；这一行只属于它自己、或者这一行上
    没有这个名字（节点从注解行开始）返回 None。

    分界：{ ( [ 之后直接包着名字的那一层、同层的 ; 与 ,——单行的类型体 `interface X { a: string }`、同一行上的几个字段
    `private int x, y;`、单行类里的方法、主构造里的属性 `class Foo(val a: Int) : Base(a)`。泛型 <…> 里的逗号不算；
    类型声明（cat="type"）的 supertype 列表（extends / implements / Kotlin 的冒号之后）的同层逗号也不是分界。
    名字在行上出现几次时取最外层的那处：Go 的接收者、构造参数里的类型名都不是声明处。
    收尾：; 是自己的，算进来；, ) ] } 是别人的，不算；这一行没收尾给空串（声明续到下一行）。
    shortcut: 比较运算符两侧不留空格（a<b、x=<y）会被当成泛型、后面的逗号不当分界；声明头里不这么写，真遇到再按语言列关键字
    """
    cs = [(col, c) for _, col, c in code_chars([raw], 0, 0, lang)]
    word = lambda ch: ch.isalnum() or ch in "_$"
    # 紧跟在标识符、嵌套的 >、显式类型实参的 `.`（MapUtil.<String, DbType>builder()）、TS 箭头函数的 `=`（= <T,>(…)）后面的 < 开的是泛型
    generic = lambda ch: bool(ch) and (word(ch) or ch in ".=>")
    marks, depth, angle, found, deps = [], 0, 0, [], []    # deps：每个字符之前的括号深度
    supers, skip = False, set()     # 类型的 supertype 列表：extends / implements / 冒号之后的同层逗号不是声明段分界
    i = 0
    while i < len(cs):
        col, c = cs[i]
        prev = cs[i - 1][1] if i else ""
        deps.append(depth)
        if word(c):
            j = i
            while j < len(cs) and word(cs[j][1]):
                j += 1
            w = "".join(ch for _, ch in cs[i:j])
            if w == name:
                found.append((depth, i, list(marks)))
            elif cat == "type" and w in ("extends", "implements"):
                supers = True
            deps += [depth] * (j - i - 1)
            i = j
            continue
        i += 1
        if c in "([{":
            marks.append((depth + 1, col + 1))
            depth += 1
        elif c in ")]}":
            depth = max(depth - 1, 0)
            while marks and marks[-1][0] > depth:
                marks.pop()
            if c == "}":
                marks.append((depth, col + 1))     # 闭合到这一层的 } 也是分界：单行类体里下一个成员的段从它之后开始
        elif c in ";," and not (c == "," and angle):
            if c == "," and cat == "type" and supers:
                skip.add(col)
            else:
                marks.append((depth, col + 1))
        elif c == ":" and cat == "type":
            supers = True                   # Kotlin / TS 的 supertype 冒号
        elif c == "<" and generic(prev):
            angle += 1
        elif c == ">" and angle and prev not in ("=", "-"):
            angle -= 1                      # => 与 -> 的 > 不关泛型（Kotlin 的 <T : () -> Unit, R>）
    if not found:
        return None
    own, at, marks = min(found)
    start = next((m[1] for m in reversed(marks) if m[0] == own), None)
    angle, end, term = 0, len(raw), ""
    last = max(i for i, (_, c) in enumerate(cs) if not c.isspace())     # 这一行最后一个代码字符（注释与空白不算）
    for idx in range(at, len(cs)):                 # 从名字起重新数泛型，找同一层的收尾
        col, c = cs[idx]
        own_body = c == "}" and deps[idx] == own + 1     # 成员自己函数体的收括号（单行类里几个方法）：这一段的结尾
        if c == "<" and generic(cs[idx - 1][1]):
            angle += 1
        elif c == ">" and angle and cs[idx - 1][1] not in ("=", "-"):
            angle -= 1
        elif idx > at + len(name) - 1 and (own_body
                                           or (deps[idx] == own and (c == ";" or (c in ",)]}"
                                               and not (c == "," and (angle or col in skip)))))):
            if start is None and idx == last:
                return None                      # 名字前没有分界、收尾就是这一行最后一个代码字符（后面顶多跟句注释）：没什么可截的
            end, term = col + (c == ";" or own_body), c      # ; 与自己函数体的 } 是自己的，算进来
            break
    while start is not None and start < len(raw) and raw[start] in " \t":
        start += 1
    return start, end, term


def decl_text(lines, n, lang, stem):
    """一条声明 → 登记文本（去掉了公共缩进）；登记不了返回 None。

    只取声明头：有函数体的到函数体的 { 为止，后面是 $END$；没有函数体的（抽象方法、Go 接口方法）原样登记。
    """
    if not in_file(n, lines):
        return None                             # 行范围伸到文件外面：索引过期
    cat = category(n)
    first = lines[n.start - 1]
    seg = _own_span(first, n.name, lang, cat)
    if seg:                                               # 这一行上还有别的声明：只取自己这一段，其余照常（行首的声明起始列是 None，从 0 截）
        a, b, term = seg
        body = first[a or 0:b]
        glue = _tail(first) if term == "," else ";" if term == "}" and lang in ("ts", "vue") else ""
        if cat == "var" and a and "{" not in first[:a]:
            # 一行多个声明符共享类型：后面的段补上声明前缀（private int x, y; 的 y 不能只登记成 $NAME$;）。
            # 单行类型体里的成员（前面有 {）不是多声明符语句，不补；前缀剥不净（兄弟带初始化器）也不补，宁缺勿带兄弟的名字
            # shortcut: 前面的声明符带含逗号的初始化器（int x = f(1,2), y;）时前缀剥不净，遇到再按括号配平剥
            pre = re.sub(r"[\w$]+(?:\s*,\s*[\w$]+)*\s*,\s*$", "", first[:a])
            if pre != first[:a]:
                body = pre + body
        if cat == "var" and term == "," and not a and "{" not in first:
            # 类型写在最后一个声明符之后的（Go var a, b int）：首段补上共享的类型后缀；纯收尾标点交给 glue
            parts = split_top_args(first, lang)
            m = re.match(r"\s*[\w$]+(.*)$", parts[-1], re.S) if len(parts) > 1 and "=" not in parts[-1] else None
            if m and re.search(r"\w", m.group(1)):
                body, glue = body + m.group(1), ""
        if body + glue != first:                          # 截了等于没截（Rust 字段行尾的逗号）就照常走
            head = [l.strip() for l in lines[decl_top(lines, n, lang):n.start - 1]]   # 声明上方的注解/属性行：截段也要带上，不能丢
            own = copy.copy(n)
            own.start = len(head) + 1
            own.end = own.start if term else own.start + n.end - n.start     # 没收尾的：声明续到后面的行，一起带上
            return decl_text(head + [body.strip() + glue] + ([] if term else lines[n.start:n.end]), own, lang, stem)
    top = decl_top(lines, n, lang)
    nph = PH_NAME if n.name == stem else NAME_PH[cat]
    tail, whole = _tail(lines[n.end - 1]), "\n".join(lines[top:n.end])
    ed = None
    if cat == "func" and lang != "python":
        ed = body_start(lines, n, lang)
        if ed and ed[0] == "block":
            text = "\n".join(lines[top:ed[1]] + [lines[ed[1]][:ed[2] + 1]])
        elif ed:                                # 表达式体的箭头函数：=> 表达式
            text = "\n".join(lines[top:ed[1]] + [lines[ed[1]][:ed[2]]])
        elif any(c in "{}" for _, _, c in code_chars(lines, n.start - 1, n.end - 1, lang)):
            return None                         # 有花括号却没定位到函数体：宁可不登记
        elif tail != ";" and lang not in ("go", "kotlin"):
            return None
        else:
            text = whole
    elif cat == "func":                         # python：头到参数表收尾的冒号
        colon = body_start(lines, n, "python")  # 同一行后面可能就是函数体（def f(): return …）：只取到冒号
        if colon is None:
            return None
        text = "\n".join(lines[top:colon[1]] + [lines[colon[1]][:colon[2] + 1]])
    else:
        text = whole
        if cat == "type" and lang != "python" and n.kind in CLASS_KINDS:
            ed = body_start(lines, n, lang)
            if ed and ed[0] == "block":
                text = "\n".join(lines[top:ed[1]] + [lines[ed[1]][:ed[2] + 1]])
    if cat == "func":
        kw = {"params": True}
        if lang != "python" and ed is None:
            kw["expr_body"] = True
    else:
        kw = {"params": n.kind == "record" or (cat == "type" and lang == "kotlin")}
    t = placeholderize(text, lang, n.name, nph, cat, **kw)
    if t is None:
        return None
    t = t.strip()
    if ed and ed[0] == "block" and not t.endswith("{"):
        return None                             # 声明头没取完整（括号没配平）：宁可不登记
    pend = 0
    if ed and ed[0] == "block":
        # 箭头函数返回对象字面量 () => ({…})：签名段里没闭合的 ( 补在 } 之后；函数体之后不只剩收括号的
        # （useCallback(…, []) 这类外层调用还带别的实参）照旧不补——那些尾字符本来就不进模板
        after = (lines[ed[3]][ed[4] + 1:] + "\n" + "\n".join(lines[ed[3] + 1:n.end])).strip()
        if re.fullmatch(r"[);\s]*", after):
            pend = max(0, min(after.count(")"), t.count("(") - t.count(")")))
    if ed and ed[0] == "arrow":
        t += " => " + PH_END
    head = t + (tail if t.endswith((PH_END, PH_VALUE)) else "")
    body = None
    if ed and ed[0] == "block" and ed[1] == ed[3]:
        head += " " + PH_END + " }" + ")" * pend     # 体与签名在同一行
    elif head.endswith("{"):
        body = [PH_END, "}" + ")" * pend + (tail if cat == "var" and tail in ",;" else "")]
    elif lang == "python" and head.endswith(":"):
        body = [PH_END]
    ls = [l for l in (re.sub(r"(?<=\S)[ \t]{2,}", " ", l).rstrip() for l in head.split("\n")) if l.strip()]
    named = next((l for l in lines[top:n.end] if re.search(r"\b%s\b" % re.escape(n.name), l)), lines[n.start - 1])
    base = indent_of(named)
    out = [l[len(base):] if base and l.startswith(base) else (l.lstrip() if base else l) for l in ls]
    if body:
        unit = "    "
        if ed and ed[1] != ed[3] and ed[1] + 1 < ed[3]:
            ind, raw = indent_of(lines[ed[1]]), indent_of(lines[ed[1] + 1])
            unit = raw[len(ind):] if raw.startswith(ind) and len(raw) > len(ind) else unit
        out += [unit + body[0]] + body[1:]
    return "\n".join(out)


# ---------------------------------------------------------------- 补注与登记


def parse_notes(text):
    """NOTES.md → (生效区 {键: [行]}, 草稿区 {键: [行]})。键 = `### 路径::符号`；只有标题、没有正文的键不登记。
    结构只有两种，都不要求前面空行——人改 NOTES.md 时漏个空行是常事：引擎自己的节头（`## 生效区` / `## 草稿区`）、
    带 :: 的条目头（`### 路径::符号`、`### 模块::角色`）。节头被并进正文的话，草稿区的补注就进了生效区、渲染到模板上。
    别的 # 开头的行一律是正文（粘进来的标题也是）；不带 :: 的 `###` 标题、别的二级标题只在空行（或紧跟标题）之后才算结构。
    紧跟正文的别的二级标题往后再看一行：下一个非空行是带 :: 的条目头、别的二级节头，或者已经是文件尾，它就是漏了空行的节头
    （旧版 NOTES 的归档一节漏了空行，归档的补注不能就这样进生效区）；后面是别的正文，它就是粘进来的标题。"""
    active, draft, section, key, bucket = {}, {}, None, None, None
    prev = "start"                  # 上一行是空行、结构还是正文：决定不带 :: 的 ### 与别的二级标题算不算结构
    rows = text.split("\n")
    fence = 0
    for i, raw in enumerate(rows):
        fence, tog = fence_state(fence, raw)
        if tog or fence:            # 围栏里贴的示例：里面的 ### 条目头不是键、也不换节，整段只算当前补注的正文（与问题清单同一个口径）
            if bucket is not None:
                bucket.append(raw.rstrip())
            prev = "text"
            continue
        head_like = raw.startswith("#") and prev != "text"
        title = raw[3:].strip() if raw.startswith("## ") else ""
        is_section = title.startswith(("生效区", "草稿区"))
        is_key = raw.startswith("### ") and (head_like or "::" in raw)
        if title and not head_like:
            nxt = next((r for r in rows[i + 1:] if r.strip()), "")
            head_like = not nxt or nxt.startswith("## ") or (nxt.startswith("### ") and "::" in nxt)
        if is_section:
            section = "active" if title.startswith("生效区") else "draft"
            key = bucket = None
        elif is_key:
            if section:
                key = raw[4:].strip().strip("`")
                bucket = (active if section == "active" else draft).setdefault(key, [])
        elif title and head_like:                # 别的二级标题（旧版 NOTES 的其它节）：换节，之后的条目不往里记
            section = key = bucket = None
        elif not section:
            pass                    # 节外（文件头的标题与说明）：不记
        elif bucket is not None:
            bucket.append(raw.rstrip())
        structure = is_section or is_key or bool(title and head_like)
        prev = "blank" if not raw.strip() else "head" if structure else "text"     # 只记住真正的结构：正文里的 # 行不算
    for d in (active, draft):
        for k in list(d):
            while d[k] and not d[k][-1]:
                d[k].pop()
            if not d[k]:          # 只有标题、没有正文：不算一条——否则统计里算「有」、TODO 里算「没有」，模板头还让人去写这个已经写了的键
                del d[k]
    return active, draft


def _note_of(n, notes, graph, extra=()):
    """这条声明上的补注 → (键, [行])；没有给 (None, [])。自己的键优先，其次所在类的键（写类名则对全类生效）。
    extra：[(类型节点, 类体末行)]——record / object 不在索引里，enclosing_class 找不到，按登记出来的类体范围兜底。"""
    if n.key in notes:
        return n.key, notes[n.key]
    cls = graph.enclosing_class(n) if n.kind in FUNC_KINDS or n.kind in VAR_KINDS else None
    if cls is None:
        fits = [(e - t.start, t) for t, e in extra if t is not n and t.start < n.start <= e]
        cls = min(fits, key=lambda p: p[0])[1] if fits else None       # 只比距离：距离相同（花括号不配平的两个范围有重叠）时不去比节点对象
    if cls is not None and cls.key in notes:
        return cls.key, notes[cls.key]
    return None, []


def role_decls(lines, decls, lang, graph, notes, score, stem):
    """代表文件的声明 → (正文各行, {类别: (登记数, 候选数)}, 用上了的补注键)。

    排序：与文件同名的主声明最前 → 这种写法在同类文件里出现得多（score）的在前 → 公有 / 导出的在前 → 源码顺序；
    嵌在函数里的函数排在后面。写法相同的只留第一条，每类最多 TOP_N 条。
    """
    extra = []                     # record / object 的节点范围只到声明头的 {：按配对的 } 算出类体范围给补注兜底
    for t, tc, _, _ in decls:
        hit = head_end(lines, t.start - 1) if tc == "type" and t.kind in ("record", "object") else None
        if hit and lines[hit[0]][hit[1]] == "{":      # 类体是顶层的那个 {：头部行上注解里也有花括号时（@Format({1, 2})），不能取这一行的第一个
            close = match_brace(lines, hit[0], hit[1], len(lines) - 1, lang)
            if close:
                extra.append((t, close[0] + 1))
    out, used, kept = [], set(), {}
    for cat, label in CATEGORIES:
        cands = [d for d in decls if d[1] == cat]
        if not cands:
            continue
        cands.sort(key=lambda d: (d[0].name != stem, d[3], -score.get(d[2], 0), not d[2][4], d[0].start, d[0].name))
        picked, shapes = [], set()
        for n, _, key, _ in cands:
            if key in shapes:
                continue
            text = decl_text(lines, n, lang, stem)
            if text is None:
                continue
            shapes.add(key)
            picked.append((n, text))
            if len(picked) >= TOP_N:
                break
        if not picked:
            continue
        kept[cat] = (len(picked), len(cands))
        out += ["", _c(lang, "── %s：登记 %d 条（代表文件里共 %d 个） ──" % (label, len(picked), len(cands)))]
        for n, text in picked:
            k, note = _note_of(n, notes, graph, extra)
            if note:
                used.add(k)
                out += ["", _c(lang, "[补注]（%s）" % k)] + [_c(lang, t) for t in note]
            out += [""] + text.split("\n")
    return out, used, kept
