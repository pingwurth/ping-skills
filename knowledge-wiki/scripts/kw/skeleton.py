"""去函数体：一个源文件 → 骨架文本。保留声明、签名、注解、注释，函数体换成 TODO；
再按「补注 → 用法事实 → TODO(文档)」的顺序拼注释。"""

from __future__ import annotations

import re

from .routes import tokens
from .scan import (code_chars, decl_top, indent_of, indent_unit, last_closed_pair, match_brace,
    source_doc,)
from .util import CLASS_KINDS, FUNC_KINDS, TEST_GLOBS, file_lines, matches


TODO_IMPL = "TODO(实现): 骨架不含业务代码"


TODO_DOC = "TODO(文档): 说明什么时候用 / 如何用 / 遵循什么规范"


def comment_prefix(lang):
    return "# " if lang == "python" else "// "


def _doc_block(texts, lang, indent):
    texts = [t.rstrip() for t in texts]
    while texts and not texts[0]:
        texts.pop(0)
    while texts and not texts[-1]:
        texts.pop()
    if not texts:
        return []
    if lang == "rust":
        return [indent + ("/// " + t if t else "///") for t in texts]
    if lang in ("go", "python"):
        p = "// " if lang == "go" else "# "
        return [indent + (p + t if t else p.strip()) for t in texts]
    return [indent + "/**"] + [indent + (" * " + t if t else " *") for t in texts] + [indent + " */"]


_CLOSERS = re.compile(r"^[\]\}),;\s]*$")


def _generated(lines, n):
    """注解处理器生成的成员（Lombok 的 @Data：equals、hashCode、getter、setter）：索引给它们建了节点，
    但源码里没有——节点只占一行，而那一行是字段或类的声明，没有参数表。没有函数体可去，也不该催人补注释。"""
    return n.start == n.end and 0 < n.start <= len(lines) and "(" not in lines[n.start - 1]


def _brace_body_edit(lines, node, lang):
    """→ ("block", 开行,开列,闭行,闭列) | ("arrow", 行,列) | None（无函数体的声明）。"""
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


def _block_replacement(lines, pair, lang, unit, base=None):
    """base 是函数体该用的缩进（声明行的缩进 + 单位）；不传就按左花括号所在行推。"""
    o_li, o_col, c_li, c_col = pair
    stub = comment_prefix(lang) + TODO_IMPL
    prefix, suffix = lines[o_li][:o_col + 1], lines[c_li][c_col:]
    if o_li == c_li:
        return [prefix + " " + stub + " " + suffix]
    body = base if base is not None else indent_of(lines[o_li]) + unit
    return [prefix, body + stub, indent_of(lines[c_li]) + suffix]


def _arrow_replacement(lines, node, li, col, lang):
    """表达式体箭头函数：=> 表达式 → => TODO。保留末行收尾的 ; 或 )。"""
    last = lines[node.end - 1]
    cut = -1
    for l2, c2, ch in code_chars(lines, node.start - 1, node.end - 1, lang):
        if l2 == node.end - 1 and ch in ");" and c2 > (col if l2 == li else -1):
            cut = c2
    suffix = last[cut:] if cut >= 0 else ""
    head = lines[li][:col]
    return (li, node.end, [head + "=> TODO_实现  " + comment_prefix(lang) + TODO_IMPL + ((" " + suffix) if suffix else "")])


def _python_edit(lines, node):
    """→ (起始行, 结束行, 新行, 是否替换) 或 None。保留 docstring；其余函数体换成 pass + TODO。"""
    li = node.start - 1
    lim = min(node.end - 1, li + 15)
    while li <= lim and not re.match(r"\s*(async\s+)?def\s", lines[li]):
        li += 1
    if li > lim:
        return None
    depth, hdr = 0, None
    for l2, col, c in code_chars(lines, li, node.end - 1, "python", hash_comment=True):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == ":" and depth == 0:
            rest = lines[l2][col + 1:].strip()
            if rest == "...":                         # Protocol / 抽象的桩：函数体就是一个省略号，没有东西可去
                return (node.start, node.start, [], False)
            if not rest or rest.startswith("#"):       # 行尾可以跟注释
                hdr = l2
            break
    if hdr is None or hdr + 1 > node.end - 1:
        return None
    b0 = hdr + 1
    k = b0
    while k <= node.end - 1 and not lines[k].strip():
        k += 1
    if k == node.end - 1 and lines[k].strip() == "...":   # 省略号另起一行的桩，同理
        return (node.start, node.start, [], False)
    doc_end = None
    if k <= node.end - 1:
        s = lines[k].strip()
        for q in ('"""', "'''"):
            if s.startswith(q):
                if len(s) > 3 and q in s[3:]:
                    doc_end = k
                else:
                    j = k + 1
                    while j <= node.end - 1 and q not in lines[j]:
                        j += 1
                    doc_end = j if j <= node.end - 1 else None
                break
    indent = indent_of(lines[k]) if k <= node.end - 1 else indent_of(lines[li]) + "    "
    if doc_end is not None:
        return (doc_end + 1, node.end, [], doc_end + 1 <= node.end - 1)
    return (b0, node.end, [indent + "pass  # " + TODO_IMPL], True)


_NAME_END = re.compile(r"""[\w$'"]""")


def _method_body(chars, i, emit):
    """chars[i] 是 `name(…)` 的左括号：参数表之后紧跟 `{` 的才是方法体（调用后面不会直接跟花括号）。→ 新下标"""
    depth, j, n = 1, i + 1, len(chars)
    while j < n and depth:
        depth += (chars[j][2] in "([{") - (chars[j][2] in ")]}")
        j += 1
    if depth == 0 and j < n and chars[j][2] == "{":
        emit(chars[j][0], chars[j][1])
        return j + 1
    return max(i + 1, j)          # 不是方法头（是调用）：从右括号之后接着看


def _callback_edits(lines, s, e, lang, unit, skip=frozenset(), obj_methods=False):
    """回调与匿名函数的函数体：TS 的 `=> {` / `function (`，Java 的 `-> {`，Go 的 `func(`，
    Kotlin 的尾随 / 实参 lambda（`route("/x") { … }`），Rust 的块体闭包（`|x| {`、`|| {`）。

    obj_methods（单文件组件用）：再管选项对象里的方法 `deptName(val) {…}`、`data: () => ({…})`——
    索引不给它们建节点，watch、computed 里的逻辑会原样留下。

    索引不给回调建节点，所以角色模板里要靠这一步把回调体也去掉。
    skip 里是已建节点函数自己的函数体括号位置，留给节点处理（容器函数要保留装配结构）。
    返回 [(起始行, 结束行, 新行)]，可能嵌套，由调用方去重。
    """
    marks = {"ts": ("=>", "function"), "java": ("->",), "go": ("func(",), "kotlin": ("->",)}.get(lang, ())
    if not marks and lang != "rust":
        return []
    chars = [(li, col, c) for li, col, c in code_chars(lines, s, e, lang) if not c.isspace()]
    edits = []

    def emit(li, col):
        if (li, col) in skip:
            return
        close = match_brace(lines, li, col, e, lang)
        if close and close[0] >= li:      # 单行的回调体也一样去（apply(plugin) { BIZ }），不只是跨行的
            edits.append((li, close[0] + 1,
                          _block_replacement(lines, (li, col, close[0], close[1]), lang, unit)))

    sig, i, n = "", 0, len(chars)
    while i < n:
        c = chars[i][2]
        i += 1
        sig = (sig + c)[-12:]
        if ("=>" in marks and sig.endswith("=>")) or ("->" in marks and sig.endswith("->")):
            if i < n and chars[i][2] == "{":       # 块体
                emit(chars[i][0], chars[i][1])
                i += 1
            elif i >= 3 and _in_args(chars, i - 3):   # 表达式体的回调同样是处理函数：(c) => c.text(…)、req -> service.handle(…)
                i = _stub_expr_arrow(lines, chars, i, lang, edits)
            elif obj_methods and i + 1 < n and chars[i][2] == "(" and chars[i + 1][2] == "{":
                emit(chars[i + 1][0], chars[i + 1][1])       # => ({…})：对象字面量当函数体
                i += 2
        elif obj_methods and c == "(" and i >= 2 and _NAME_END.match(chars[i - 2][2]):
            k = i - 2
            while k >= 0 and re.match(r"[\w$]", chars[k][2]):
                k -= 1
            if "".join(x[2] for x in chars[k + 1:i - 1]) not in ("if", "for", "while", "switch", "catch", "with", "return"):
                i = _method_body(chars, i - 1, emit)
        elif "function" in marks and sig.endswith("function"):
            if i < n and chars[i][2] == "(":       # 匿名函数；具名函数有节点
                i = _scan_params(chars, i + 1, emit)
        elif "func(" in marks and sig.endswith("func("):
            i = _scan_params(chars, i, emit)
        elif lang == "kotlin" and c == "{" and i >= 2:
            # 尾随 lambda 与实参 lambda：{ 直接跟在 ( 或 , 后、或跟在一次调用的 ) 后（route("/x") { … }）；
            # if/for/while/when/catch 的 ) { 不是 lambda
            j = i - 2
            if chars[j][2] in "(,=" or (chars[j][2] == ")" and _after_call(chars, j)):
                emit(chars[i - 1][0], chars[i - 1][1])
        elif lang == "rust" and c == "|" and i < n and chars[i][2] == "{":
            # 闭包的参数表收在 |…|：紧跟 { 的那根竖线是参数表的右边界（|x| {、|| {、move |x| { 都算）
            emit(chars[i][0], chars[i][1])
    return edits


def _after_call(chars, j):
    """chars[j] 是 ')'：它的参数表前是一次调用（词），不是 if/for/while/when/catch 的条件括号。"""
    depth, k = 1, j - 1
    while k >= 0 and depth:
        depth += (chars[k][2] == ")") - (chars[k][2] == "(")
        k -= 1
    w = k
    while w >= 0 and re.match(r"[\w$]", chars[w][2]):
        w -= 1
    return "".join(x[2] for x in chars[w + 1:k + 1]) not in ("if", "for", "while", "when", "catch")


def _in_args(chars, k):
    """chars[k] 是箭头运算符前面的那个记号：这个箭头函数是不是当实参传给一次调用的（前面是参数表的左括号或逗号）。
    只认这种——顶层语句、对象属性、类型声明里的箭头（() => void、() => import('…')）是装配或类型，不动。"""
    j = k
    if chars[j][2] == ")":
        j, depth = j - 1, 1
        while j >= 0 and depth:
            depth += (chars[j][2] == ")") - (chars[j][2] == "(")
            j -= 1
        w = j
        while w >= 0 and re.match(r"[\w$]", chars[w][2]):
            w -= 1
        if "".join(x[2] for x in chars[w + 1:j + 1]) == "async":   # async (req) => …：参数表前还有修饰符
            j = w
    else:
        while j >= 0 and re.match(r"[\w$]", chars[j][2]):
            j -= 1
    return j >= 0 and chars[j][2] in "(,"


def _stub_expr_arrow(lines, chars, i, lang, edits):
    """当实参传入的表达式体箭头（chars[i] 是体的第一个记号）：体到收参数表的逗号或右括号为止，换成 TODO_实现。→ 新下标"""
    arrow = "=>" if chars[i - 2][2] == "=" else "->"
    depth, j, n = 0, i, len(chars)
    while j < n:
        c = chars[j][2]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            break
        j += 1
    if j == i:
        return i
    a_li, a_col = chars[i - 2][0], chars[i - 2][1]          # 箭头运算符的位置
    e_li, e_col = chars[j - 1][0], chars[j - 1][1]          # 体的最后一个记号
    head = lines[a_li][:a_col] + arrow + " TODO_实现  " + comment_prefix(lang) + TODO_IMPL
    tail = lines[e_li][e_col + 1:]
    if a_li == e_li or re.fullmatch(r"[,;)\]]*", tail.strip()):
        edits.append((a_li, e_li + 1, [head + (" " + tail if a_li != e_li else tail)]))
    else:
        edits.append((a_li, e_li + 1, [head, tail]))
    return j


def _scan_params(chars, i, emit):
    """从参数表的 ( 之后扫到函数体的 {；返回新的下标。"""
    depth, n = 1, len(chars)
    while i < n:
        li, col, c = chars[i]
        i += 1
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0:
            if c == "{":
                emit(li, col)
                break
            if c in ";},=":        # 不是函数体：类型标注之后的别的的东西，或表达式体
                break
    return i


def _init_block_edits(lines, lang, unit):
    """Java/Kotlin 的静态初始化块与 init 块：没有节点，但里面可能是业务。"""
    if lang not in ("java", "kotlin"):
        return []
    edits = []
    for i, raw in enumerate(lines):
        if not (re.match(r"^\s*(static\s+)?\{\s*$", raw) or re.match(r"^\s*init\s*(\(\))?\s*\{\s*$", raw)):
            continue
        col = raw.index("{")
        close = match_brace(lines, i, col, len(lines) - 1, lang)
        if close and close[0] > i:
            edits.append((i, close[0] + 1, _block_replacement(lines, (i, col, close[0], close[1]), lang, unit)))
    return edits


def parse_notes(text):
    """NOTES.md → (生效区 {键: [行]}, 草稿区 {键: [行]})。键 = `### 路径::符号`。"""
    active, draft, section, key, bucket = {}, {}, None, None, None
    for raw in text.split("\n"):
        if raw.startswith("## "):
            title = raw[3:].strip()
            section = "active" if title.startswith("生效区") else "draft" if title.startswith("草稿区") else None
            key = bucket = None
            continue
        if raw.startswith("### "):          # 必须排在下面的"以 # 开头就跳过"前面，否则条目全被跳掉
            if not section:
                continue
            key = raw[4:].strip().strip("`")
            bucket = (active if section == "active" else draft).setdefault(key, [])
            continue
        if raw.startswith("#") or not section:
            continue
        if bucket is not None:
            bucket.append(raw.rstrip())
    for d in (active, draft):
        for k in d:
            while d[k] and not d[k][-1]:
                d[k].pop()
    return active, draft


def _rust_test_modules(lines, unit):
    """Rust 源文件里内联的测试模块（#[cfg(test)] mod tests { … }）：整块换成一行 TODO。

    测试用例不算基础设施；按路径排除不了这种写法，只能在这里折叠。
    → [(起始行, 结束行, 新行)]，行号 0 基、右端不开区间。
    """
    edits = []
    for i, raw in enumerate(lines):
        col = raw.find("{")
        if col < 0 or not re.match(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+[\w:]+\s*\{", raw):
            continue
        cfg_test = False
        j = i - 1
        while j >= 0 and i - j <= 6 and lines[j].strip().startswith(("#[", "//")):
            t = lines[j].strip()
            if t.startswith("#[cfg(test)]") or t.startswith("#[cfg(all(test"):
                cfg_test = True
            j -= 1
        if not cfg_test:
            continue
        close = match_brace(lines, i, col, len(lines) - 1, "rust")
        if close:
            ind = indent_of(raw)
            edits.append((i, close[0] + 1, [
                raw[:col + 1],
                ind + unit + "// TODO(测试): 骨架不含测试代码；要看测试去源文件",
                ind + "}"]))
    return edits


VUE_OPEN = re.compile(r"^<(template|style|script)\b[^>]*>", re.I)
# <script> 顶层语句里留着的：导入、类型声明、defineProps / defineEmits / defineOptions 这类组件声明
VUE_DECL = re.compile(r"^\s*(?:import\b|export\s*\*|export\s*\{|(?:(?:export|declare)\s+)?(?:type|interface|(?:const\s+)?enum|declare|"
                      r"abstract\s+class|class)\b|const\s+[^=]+?=\s*(?:withDefaults\s*\(\s*)?"
                      r"define(?:Props|Emits|Expose|Options|Model|Slots|Inject)\b"
                      r"|define(?:Props|Emits|Expose|Options|Model|Slots|Inject)\s*\()")
VUE_COMMENT = re.compile(r"^\s*(?://|/\*|\*)")


def vue_blocks(lines):
    """单文件组件的顶层块 → [(标签, 起始行, 结束行)]（0 基，含首尾）。顶层块的标签顶格写，同一种可以有好几个。"""
    out, i = [], 0
    while i < len(lines):
        m = VUE_OPEN.match(lines[i])
        if not m:
            i += 1
            continue
        tag = m.group(1).lower()
        single = lines[i].rstrip().endswith("/>") or re.search(r"</%s\s*>\s*$" % tag, lines[i], re.I)
        close = re.compile(r"^</%s\s*>" % tag, re.I)
        j = i if single else next((k for k in range(i + 1, len(lines)) if close.match(lines[k])), len(lines) - 1)
        out.append((tag, i, j))
        i = j + 1
    return out


def _line_ends(lines, s, e):
    """第 s..e 行里每个有代码的行 → (行末括号深度, 最后一个记号)。按 JS 的记号流数：字符串、注释、正则里的括号不算。"""
    out, depth = {}, 0
    for li, t in tokens(lines[s:e + 1]):
        depth += (t in "([{") - (t in ")]}")
        out[li + s] = (depth, t)
    return out


def _stmt_end(ends, i, e):
    """从第 i 行开始的顶层语句到哪一行结束（含）：括号深度回到 0，且没停在运算符或逗号上。"""
    return next((k for k in range(i, e + 1) if k in ends and ends[k][0] <= 0 and ends[k][1] not in "=+-*/%,&|?:.![{"), e)


def _vue_drops(lines, s, e, func_starts):
    """<script> 里第 s..e 行的顶层语句：声明类的留着（函数另由节点去体），其余丢掉——<script setup> 的顶层语句
    就是组件的函数体。只在中断处留一行 TODO。遇到 `export default`（选项式组件）就不再丢：整个选项对象是它的签名，
    靠去函数体与回调体。→ (编辑, 被丢掉的行号)"""
    edits, lost, i = [], set(), s
    ends = _line_ends(lines, s, e)
    while i <= e:
        if not lines[i].strip() or VUE_COMMENT.match(lines[i]):
            i += 1
            continue
        j = _stmt_end(ends, i, e)
        if "export default" in lines[i]:
            break
        if i not in func_starts and not VUE_DECL.match(lines[i]):      # 只有以函数开头 的语句才是函数定义；
            if edits and all(not lines[k].strip() for k in range(edits[-1][1], i)):   # 传进去的回调不算（onMounted(() => {…}））
                edits[-1] = (edits[-1][0], j + 1, edits[-1][2])
            else:
                edits.append((i, j + 1, []))
            lost.update(range(i, j + 1))
        i = j + 1
    for k, (a, b, _) in enumerate(edits):
        edits[k] = (a, b, [indent_of(lines[a]) + "// " + TODO_IMPL + "：<script> 的顶层语句只留声明"] if k == 0 else [])
    return edits, lost


def _vue_edits(lines, blocks, nodes):
    """单文件组件：`<template>`、`<style>` 的内容换成一行 TODO；`<script>` 见 _vue_drops。→ (编辑, 被丢掉的行号)"""
    edits = []
    for tag, a, b in blocks:
        if tag == "script":
            continue
        stub = "<!-- %s -->" % TODO_IMPL if tag == "template" else "/* %s */" % TODO_IMPL
        if a == b:
            if lines[a].rstrip().endswith("/>"):      # 自闭合的空块（<style scoped />）：没有内容可折
                continue
            head, tail = lines[a][:lines[a].index(">") + 1], lines[a][lines[a].rindex("</"):]
            if lines[a][len(head):len(lines[a]) - len(tail)].strip():
                edits.append((a, a + 1, [head, indent_of(lines[a]) + "  " + stub, tail]))
        elif b > a + 1:
            edits.append((a + 1, b, [indent_of(lines[a + 1]) + stub]))
    lost = set()
    for tag, a, b in blocks:
        if tag == "script" and b > a + 1:      # b 是 </script> 那一行本身：不进语句扫描，否则闭合标签被当语句丢掉
            more, gone = _vue_drops(lines, a + 1, b - 1, {n.start - 1 for n in nodes if n.kind in FUNC_KINDS})
            edits += more
            lost |= gone
    return edits, lost


def skeletonize(root, path, graph, lang, ctx, container_ids=frozenset()):
    """一个源文件 → (骨架文本, 统计)。container_ids 里的函数只去回调体、保留装配结构。"""
    lines = list(file_lines(root, path))
    unit = indent_unit(lines)
    blocks = vue_blocks(lines) if lang == "vue" else []
    test_mods = _rust_test_modules(lines, unit) if lang == "rust" else []

    def in_tests(n):
        return any(a <= n.start - 1 < b for a, b, _ in test_mods)

    edits, unresolved, decl, replaced, stale, generated = [], [], 0, 0, [], 0
    covered = -1
    containers = []
    for n in sorted(graph.by_file.get(path, ()), key=lambda x: (x.start, -x.end, x.id)):
        if n.start < 1 or n.end > len(lines):      # 索引过期：文件改短了，节点的行范围伸到了文件外面
            stale.append(n)
            continue
        if n.kind in FUNC_KINDS and _generated(lines, n):
            generated += 1
            continue
        if n.kind not in FUNC_KINDS or n.start - 1 <= covered or in_tests(n):
            continue
        if n.id in container_ids and lang != "python":
            pair = last_closed_pair(lines, n.start, n.end, lang)
            containers.append((pair[0] + 1 if pair else n.start, n.end - 1))
            covered = n.end - 1
            continue
        if lang == "python":
            r = _python_edit(lines, n)
            if r is None:
                unresolved.append(n)
                continue
            a, b, new, did = r
            replaced += 1 if did else 0
        else:
            ed = _brace_body_edit(lines, n, lang)
            if ed is None:
                # Go 的接口方法既没有函数体也没有分号（type Store interface { Get(…) (T, error) }），同样是声明
                if n.end > n.start or lines[n.start - 1].rstrip().endswith(";") or lang == "go":
                    decl += 1
                else:
                    unresolved.append(n)
                continue
            if ed[0] == "block":
                base = indent_of(lines[n.start - 1]) + unit
                a, b, new = ed[1], ed[3] + 1, _block_replacement(lines, ed[1:], lang, unit, base)
            else:
                a, b, new = _arrow_replacement(lines, n, ed[1], ed[2], lang)
            replaced += 1
        edits.append((a, b, new))
        covered = n.end - 1
    if lang in ("ts", "java", "go", "vue", "kotlin", "rust"):
        # 建了节点的函数，自己的函数体括号不能被回调扫描再碰一次（容器函数要保留装配结构）
        openers = set()
        for n in graph.by_file.get(path, ()):
            if n.kind in FUNC_KINDS:
                pr = last_closed_pair(lines, n.start, n.end, lang)
                if pr:
                    openers.add((pr[0], pr[1]))
        spans = [(a + 1, b) for t, a, b in blocks if t == "script"] if blocks else [(0, len(lines) - 1)]
        for s, e in spans:       # 单文件组件只扫 <script> 里面
            edits += _callback_edits(lines, s, e, "ts", unit, openers, lang == "vue")
    lost = set()
    if blocks:
        more, lost = _vue_edits(lines, blocks, graph.by_file.get(path, ()))
        edits += more
    for s, e in containers:
        edits += _callback_edits(lines, s, e, lang, unit)
    edits += _init_block_edits(lines, lang, unit)
    edits += test_mods

    # 注释拼装：补注 → 用法事实 → TODO(文档)。插在节点首行之前，不改动已有注释。
    # 行号一律按原文算：插入点与替换范围合成一次自底向上的应用，互不干扰。
    ins, gaps = {}, []
    covered = -1
    for n in sorted(graph.by_file.get(path, ()), key=lambda x: (x.start, -x.end, x.id)):
        if n.start < 1 or n.end > len(lines):
            continue
        if n.kind in FUNC_KINDS and _generated(lines, n):
            continue
        if n.kind not in FUNC_KINDS and n.kind not in CLASS_KINDS:
            continue
        if in_tests(n):                  # 内联测试模块里的东西不进缺注释清单，也不插注释
            continue
        if n.kind in FUNC_KINDS:
            if n.start - 1 <= covered:
                continue
            covered = n.end - 1
        ctx.setdefault("seen", set()).add(n.key)
        top = decl_top(lines, n, lang)
        doc_from = top
        while doc_from - 1 in lost:             # 单文件组件：中间被丢掉的顶层语句不算把注释和函数隔开
            doc_from -= 1
        src_doc = source_doc(lines, doc_from, lang)
        indent = indent_of(lines[top])
        cls = graph.enclosing_class(n) if n.kind in FUNC_KINDS else None
        note = ctx["notes"].get(n.key) or (ctx["notes"].get(cls.key) if cls is not None else None) or []
        has_doc = n.has_doc() or src_doc[0]
        new, callers = [], 0
        if note:
            new += _doc_block(note, lang, indent) if not has_doc else [
                (indent + comment_prefix(lang) + "[补注] " + t) if t else "" for t in note]
        if n.kind in FUNC_KINDS:
            usage, callers = _usage_lines(graph, n, ctx, lang, indent)
            new += usage
            if not has_doc and not note:
                new.append(indent + comment_prefix(lang) + TODO_DOC)
                gaps.append({"symbol": n.key, "callers": callers})
        if new:
            ins.setdefault(top, []).extend(new)
    for li, new in ins.items():
        edits.append((li, li, new))
    edits.sort(key=lambda x: (x[0], -x[1]))
    kept, last_start, last_end = [], -1, -1
    for a, b, new in edits:
        if b > a:                          # 替换：嵌在已保留范围里的丢掉
            if a < last_end:
                continue
            last_start, last_end = a, b
        elif last_start < a < last_end:    # 插入点落进了被替换的范围：不该发生
            continue
        kept.append((a, b, new))
    for a, b, new in sorted(kept, key=lambda x: (-x[0], -x[1])):   # 同一位置：先替换、后插入
        lines[a:b] = new
    return "\n".join(lines), {"replaced": replaced, "decl": decl, "gaps": gaps,
                              "unresolved": [n.key for n in unresolved], "stale": [n.key for n in stale],
                              "generated": generated, "test_mods": len(test_mods)}


def _usage_lines(graph, n, ctx, lang, indent):
    callers = [graph.nodes[x] for x in graph.callers.get(n.id, ())]
    callers = [c for c in callers if c.path in ctx["usable"]]
    files, tests = {}, 0
    for c in sorted(callers, key=lambda c: (c.path, c.start)):
        if matches(c.path, TEST_GLOBS):
            tests += 1
        files.setdefault(c.path, c.start)
    out = []
    p = comment_prefix(lang)
    if callers:
        locs = ["%s:L%d" % (q.rsplit("/", 1)[-1], ln) for q, ln in sorted(files.items())[:3]]
        out.append(indent + p + "[自动生成] 调用方 %d 处、%d 个文件%s：%s%s"
                   % (len(callers), len(files), "（含测试 %d 处）" % tests if tests else "",
                      "、".join(locs), " 等" if len(files) > 3 else ""))
    names = sorted(ctx["reach"].get(n.id, ()))
    if names:
        out.append(indent + p + "[自动生成] 被入口触达：%s%s" % ("、".join(names[:3]), " 等" if len(names) > 3 else ""))
    return out, len(callers)
