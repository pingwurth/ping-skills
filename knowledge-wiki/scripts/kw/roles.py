"""角色：模块里同一种角色的文件合成一份模板——认角色、选代表、统计同类的共识与变体。

角色是数据：栈登记表给默认角色，wiki.json 的 roles 里 id 相同的覆盖它、其余排在该栈默认角色后面。"""

from __future__ import annotations

import json
import re
from collections import Counter

from .codegraph import N, decorates_of
from .scan import code_chars, node_doc
from .util import CONFIG_NAME, FUNC_KINDS, KwError, TEST_CASE_GLOBS, TEST_GLOBS, file_lines, lang_of, matches, module_of


ROLE_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")

# 认法：顶层类型上的注解、继承的名字、类型名、声明形式、文件路径、这个文件有哪种入口
COND_KINDS = ("annotations", "extends", "suffix", "decl", "glob", "entry_kind")

# 语言自带、人人都有的注解与装饰器：不算一种「写法」
NOISE = frozenset(["Override", "property", "classmethod", "staticmethod"])

# 类型声明写在文件里、注解挂在类型上的语言：只有它们扫顶层类型（CodeGraph 不给 Java 的 record 建类型节点）；
# TS、Go、Python、Rust 的角色靠路径和入口种类认
TYPE_LANGS = ("java", "kotlin")

JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue")

# 函数签名里算「写法」的词：修饰词与可见性。返回类型不算——它每个方法都不同，带上它同类文件就两两不同
MODS = frozenset(("public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
                  "open", "override", "suspend", "inline", "internal"))

_SKIP_FILES = frozenset(["package-info.java", "module-info.java"])


def display_width(text):
    """终端显示宽度：中日韩字符算 2。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


# ---------------------------------------------------------------- 顶层类型

_LEADING_ANN = r'(?:@[\w.]+(?:\((?:[^()"]|"[^"]*"|\([^()]*\))*\))?\s+)*'
_MODIFIERS = ("public|protected|private|abstract|final|static|sealed|non-sealed|strictfp|open|data|value|inner|"
              "annotation|expect|actual|external|companion|override|operator|inline|suspend|internal")
_DECL = re.compile(r"^(%s)(?:(?:%s)\s+)*(class|record|interface|enum|object)\s+(\w+)" % (_LEADING_ANN, _MODIFIERS))
_PUBLIC = re.compile(r"^(?:%s)(?:(?:%s)\s+)*public\s" % (_LEADING_ANN, _MODIFIERS))
_ANN_NAME = re.compile(r"@([\w.]+)")


def _paren_delta(text):
    """括号的净深度；字符串字面量里的括号不算。"""
    d, quote = 0, ""
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "(":
            d += 1
        elif ch == ")":
            d -= 1
    return d


def _supers(head):
    """声明头（到左花括号为止）里 extends / implements 的类型名；Kotlin 的 `: Base()` 也认。"""
    while True:                                      # 泛型参数里的 extends 不是继承；嵌套的泛型要一遍一遍往里剥
        bare = re.sub(r"<[^<>]*>", "", head)
        if bare == head:
            break
        head = bare
    got = []
    for m in (re.search(r"\bextends\s+(.+?)(?=\bimplements\b|$)", head), re.search(r"\bimplements\s+(.+?)$", head)):
        got += re.findall(r"\b[A-Z]\w*", m.group(1)) if m else []
    if not got:                                      # Kotlin：主构造参数里也有冒号，先把它抹掉
        m = re.search(r"\b(?:class|interface|object)\s+\w+(?:\([^()]*\))?[^:{]*:\s*(.+?)$", re.sub(r"\([^()]*\)", "()", head))
        got = re.findall(r"\b[A-Z]\w*", m.group(1)) if m else []
    return list(dict.fromkeys(got))


def _code_only(text):
    """一行里算代码的部分：字符串字面量的内容抹掉，`//`、`/*` 起的注释截掉。
    注解行尾常跟一句说明（`@DS(x) // 再开启 @Transactional 事务`），参数里也常有带 @ 的字符串（`@PreAuthorize("@ss.hasPermission(…)")`）：
    那里面提到的 @X 不是注解，不当成「类注解」去计数，证据也不会指到一行其实没有它的代码上。"""
    out, q, i = [], "", 0
    while i < len(text):
        c = text[i]
        if q:
            if c == "\\":
                i += 1
            elif c == q:
                q = ""
        elif c in "\"'":
            q = c
        elif text[i:i + 2] in ("//", "/*"):
            break
        else:
            out.append(c)
        i += 1
    return "".join(out)


def type_decls(lines):
    """Java / Kotlin 文件里顶格的类型声明 → [{"kind", "name", "anns", "supers", "line", "public"}]（行号 1 基）。

    只看顶格的：嵌在类里面的类型跟着外层走。注解取声明行开头的，和上方紧挨着的注解行（参数可以折行）。"""
    out = []
    for i, raw in enumerate(lines):
        m = _DECL.match(raw)
        if not m:
            continue
        anns, at = [a.rsplit(".", 1)[-1] for a in _ANN_NAME.findall(m.group(1))], {}
        j, depth, in_block = i - 1, 0, False       # depth：从下往上数的括号净深度，负数说明还在某个注解的参数里
        while j >= 0:                              # in_block：向上撞进了块注释内部（这一行有落单的 */）
            t = lines[j].strip()
            if in_block:
                k = t.find("/*")
                if k < 0:
                    j -= 1             # 块注释中间：注释文字里的括号不参与深度——不然一个「(」就把扫描顶断、上面的注解全丢
                    continue
                t = t[:k].strip()      # 注释从这一行开始：/* 之前的部分仍是代码，照常走下面的判定
                in_block = False
                if not t:
                    j -= 1
                    continue
            else:
                k = t.find("*/")
                if k >= 0 and "/*" not in t[:k]:
                    in_block = True    # 块注释的收尾：开头在更上面，整行跳过
                    j -= 1
                    continue
            if depth < 0 and t.startswith(("//", "/*", "*")):
                j -= 1                 # 还在某个注解的参数里：参数块中间夹的注释行（被注释掉的值、说明）不算结束，括号也不数
                continue
            d = _paren_delta(t)
            if _DECL.match(lines[j]) or t.startswith(("//", "/*", "*")) or (depth + d >= 0 and not t.startswith("@")):
                break
            if t.startswith("@"):
                found = [a.rsplit(".", 1)[-1] for a in _ANN_NAME.findall(_code_only(t))]
                anns[0:0] = found
                for a in found:                   # 一行写几个注解，各记各的行号；光杆的 @（合并冲突的残留）没有名字，跳过
                    at.setdefault(a, j + 1)
            depth += d
            j -= 1
        head = " ".join(lines[i:i + 12]).split("{", 1)[0]
        out.append({"kind": m.group(2), "name": m.group(3), "anns": list(dict.fromkeys(anns)), "ann_at": at,
                    "supers": _supers(head), "line": i + 1, "public": _PUBLIC.match(raw) is not None})
    return out


def main_decl(decls):
    """文件的主类型：public 的优先，其次第一个。"""
    return next((d for d in decls if d["public"]), decls[0] if decls else None)


_DECL_NESTED = re.compile("[ \\t]*" + _DECL.pattern[1:])      # 允许缩进：嵌在类里的也算


def record_decls(lines, have):
    """Java / Kotlin 里索引不建节点的类型声明（record、object），含嵌在类里的 → [N]。节点范围到声明头收尾的 { 或 ; 那一行。

    have：这个文件里已经有节点的类型名，重名的不重复算。只认 record 与 object：类、接口、枚举索引里有，
    Kotlin 的 `enum class` 会被正则读成「叫 class 的 enum」。"""
    out = []
    for i, raw in enumerate(lines):
        m = _DECL_NESTED.match(raw)
        if not m or m.group(2) not in ("record", "object") or m.group(3) in have:
            continue
        n = N()
        n.id, n.kind, n.name = "record:%d" % i, m.group(2), m.group(3)
        n.qn, n.path, n.lang, n.sig, n.doc, n.deco = n.name, "", "", "", "", []
        n.start = i + 1
        depth, end = 0, None                   # 声明头到名字之后第一个顶层的 { 或 ; 所在的那一行
        for li, col, c in code_chars(lines, i, min(i + 40, len(lines) - 1), "java"):
            if depth <= 0 and c in "{;":
                end = li
                break
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
        if end is None:
            continue
        n.end = end + 1
        out.append(n)
    return out


# ---------------------------------------------------------------- 读角色

def _role(raw, where, stack=None):
    def bad(why):
        shown = json.dumps(raw, ensure_ascii=False)[:120] if isinstance(raw, (dict, list)) else raw
        raise KwError("%s 的 roles 里%s：%s" % (where, why, shown))

    if not isinstance(raw, dict) or not isinstance(raw.get("match"), list) or not raw["match"]:
        return bad("每个角色要有 id 和非空的 match")
    rid = raw.get("id")
    if not isinstance(rid, str) or not ROLE_ID_RE.fullmatch(rid):
        return bad("角色 id 只许小写字母、数字、连字符、下划线")
    stack = stack or raw.get("stack")
    if not isinstance(stack, str) or not stack:
        return bad("角色 %s 没说属于哪个栈（要有 stack）" % rid)
    conds = []
    for cond in raw["match"]:
        if not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in COND_KINDS:
            return bad("角色 %s 的认法要是单键的对象，键取 %s 之一" % (rid, " / ".join(COND_KINDS)))
        kind, val = next(iter(cond.items()))
        vals = val if isinstance(val, list) else [val]
        if not vals or not all(isinstance(v, str) and v for v in vals):
            return bad("角色 %s 的 %s 要是非空字符串或字符串列表" % (rid, kind))
        if kind in ("extends", "suffix"):
            for v in vals:
                try:
                    re.compile(v)
                except re.error as e:
                    return bad("角色 %s 的 %s 正则写错了（%s）" % (rid, kind, e))
        conds.append((kind, vals))
    return {"id": rid, "display": str(raw.get("display") or rid), "stack": stack, "match": conds}


def load_roles(cfg, registry):
    """→ {栈 id: [角色…]}。登记表给默认角色；wiki.json 的 roles 里 id 相同的覆盖它，其余排在该栈默认角色后面。"""
    out = {st["id"]: [_role(r, "stacks/%s.json" % st["id"], st["id"]) for r in st.get("roles", [])] for st in registry}
    for raw in cfg.get("roles", []) or []:
        role = _role(raw, CONFIG_NAME)
        if all(k == "glob" for k, _ in role["match"]):
            role["user_glob"] = True      # 用户点名的纯 glob 角色：不受模块栈与扩展名限制（登记表自带的 glob 角色照旧受限）
            if raw.get("overlap") is not None:
                if raw["overlap"] not in ("preempt", "coexist"):
                    raise KwError("%s 的 roles 里，角色 %s 的 overlap 要是 preempt（点名的先认）或 coexist（两份并存）" % (
                        CONFIG_NAME, role["id"]))
                role["overlap"] = raw["overlap"]
            if raw.get("kind") is not None:            # layer：仓库自己的分层角色，按顺序认，撞上现有角色不报重叠
                if raw["kind"] != "layer":
                    raise KwError("%s 的 roles 里，角色 %s 的 kind 只认 layer（分层角色：按顺序认，与现有角色重叠时不报）"
                                  % (CONFIG_NAME, role["id"]))
                role["layer"] = True
        elif raw.get("overlap") is not None:
            raise KwError("%s 的 roles 里，角色 %s 不是纯 glob 认法，不能写 overlap（它只裁决点名角色与现有角色的重叠）" % (
                CONFIG_NAME, role["id"]))
        if role["stack"] not in out:
            raise KwError("%s 的 roles 里，角色 %s 的栈 %s 没认出来：stack 要写 stacks 里有的栈" % (
                CONFIG_NAME, role["id"], role["stack"]))
        lst = out[role["stack"]]
        for i, old in enumerate(lst):
            if old["id"] == role["id"]:
                lst[i] = role
                break
        else:
            lst.append(role)
    return out


def _fits(role, path, decl, kinds):
    for kind, vals in role["match"]:
        if kind == "glob":
            if matches(path, vals):
                return True
        elif kind == "entry_kind":
            if kinds and set(vals) & set(kinds):
                return True
        elif decl is not None:
            if kind == "annotations" and set(vals) & set(decl["anns"]):
                return True
            if kind == "extends" and any(re.search(v, s) for v in vals for s in decl["supers"]):
                return True
            if kind == "suffix" and any(re.fullmatch(v, decl["name"]) for v in vals):
                return True
            if kind == "decl" and decl["kind"] in vals:
                return True
    return False


def rel_path(path, module):
    """仓库相对路径 → 模块相对路径（写进模板里短一些）。"""
    if module not in (".", "") and path.startswith(module.rstrip("/") + "/"):
        return path[len(module) + 1:]
    return path


def rel_dir(path, module):
    """文件在模块里的目录（模块相对路径）；模块根下的文件是 `.`。"""
    rel = rel_path(path, module)
    return rel.rsplit("/", 1)[0] if "/" in rel else "."


def stack_exts(registry):
    """{栈 id: {它的源文件扩展名（小写）}}。"""
    return {st["id"]: {e.lower() for e in st.get("entry_exts", [])} for st in registry}


def _sits_out(f, usable):
    """不参与认角色的文件：被忽略的、生成物、测试、package-info。"""
    return (f not in usable or matches(f, TEST_GLOBS) or matches(f, TEST_CASE_GLOBS)
            or f.rsplit("/", 1)[-1] in _SKIP_FILES)


def assign_roles(root, files, cfg, role_map, exts_of, usable, entry_kinds):
    """文件按「模块 → 该模块的栈 → 角色顺序」归位，一个文件只归第一个认它的角色
    （用户点名的角色带 overlap 时例外：coexist 两处都记，preempt 抢先认）。

    → ({(模块, 角色 id): {"role": 角色, "files": […]}},
       {模块: {目录: [没归角色的文件]}},
       {模块: {扩展名: 个数}},
       {(模块, 点名角色 id): [(文件, 它现在归的角色 id)]})。
    第三个是没参与的：语言不属于这个模块认出的栈（多半是还没登记的栈），不算「没归角色」。
    第四个是点名角色与现有角色的重叠、还没写 overlap 的——报告给用户裁决，不算认领。
    usable：没被忽略、不是生成物的文件；entry_kinds：{文件: {它有的入口种类}}；exts_of：stack_exts 的结果。"""
    mods = cfg.get("modules", [])
    stacks_of = {m.get("path", "."): m.get("stacks", []) for m in mods if isinstance(m, dict)}
    free = [r for rs in role_map.values() for r in rs if r.get("user_glob")]
    roles_of, exts_in, members, unroled, skipped, overlap = {}, {}, {}, {}, {}, {}
    for f in sorted(files):
        lang = lang_of(f)
        if lang is None or _sits_out(f, usable):      # 引擎没有登记器的语言（.sql、.proto……）在这一关放下：unsupported_files 单列
            continue
        module = module_of(f, mods)
        if module not in roles_of:        # 几个栈都定义了的角色（page）：排在前面的栈说了算
            merged = {}
            for s in stacks_of.get(module, []):
                for r in role_map.get(s, []):
                    merged.setdefault(r["id"], r)       # 同名的角色留第一个栈的定义，后面的栈不覆盖它
            for r in free:                 # 用户点名的纯 glob 角色排最后：正常角色先认
                merged.setdefault(r["id"], r)
            roles_of[module] = list(merged.values())
            exts_in[module] = set().union(*(exts_of.get(s, set()) for s in stacks_of.get(module, []))) if stacks_of.get(module) else set()
        ext = "." + f.rsplit(".", 1)[-1].lower()
        if ext not in exts_in[module] and not any(_fits(r, f, None, ()) for r in free):
            # 「没参与」说的是语言不属于所在模块认出的栈。模块一个栈都没认出来时，角色表里只有
            # 用户点名的纯 glob 角色——不算它没参与，否则加了任何一个 glob 角色，所有没认栈的模块都报一遍
            if any(not r.get("user_glob") for r in roles_of[module]):
                skipped.setdefault(module, Counter())[ext] += 1
            continue
        decl = main_decl(type_decls(file_lines(root, f))) if lang in TYPE_LANGS else None
        # 用户点名的角色与正常角色抢同一个文件时按 overlap 裁决：preempt 点名的先认（文件离开原角色），
        # coexist 两份并存；没写就保持现状（归正常角色），记进 overlap 报告让用户裁决
        hit = next((r for r in free if _fits(r, f, None, ())), None)
        role = next((r for r in roles_of[module] if not r.get("user_glob") and _fits(r, f, decl, entry_kinds.get(f, ()))), None)
        if hit is not None and role is not None and hit.get("overlap") == "preempt":
            members.setdefault((module, hit["id"]), {"role": hit, "files": []})["files"].append(f)
        elif role is not None:
            members.setdefault((module, role["id"]), {"role": role, "files": []})["files"].append(f)
            if hit is not None:
                if hit.get("overlap") == "coexist":
                    members.setdefault((module, hit["id"]), {"role": hit, "files": []})["files"].append(f)
                elif not hit.get("layer"):          # 分层角色撞上现有角色是路径本来就会盖住的，不必每次跑都问一遍
                    overlap.setdefault((module, hit["id"]), []).append((f, role["id"]))
        elif hit is not None:
            members.setdefault((module, hit["id"]), {"role": hit, "files": []})["files"].append(f)
        elif roles_of[module]:
            unroled.setdefault(module, {}).setdefault(rel_dir(f, module), []).append(f)
    return members, unroled, skipped, overlap


def unsupported_files(files, usable, mods, exts_of):
    """出不了模板的源文件 → {模块: {扩展名: 个数}}：本仓库认出的栈声称认这种扩展名，模板引擎却没有它的登记器
    （.sql、.proto……不在 SKELETON_LANG 里）。assign_roles 在 lang is None 那一关把它们放下了——不进角色、不进「没归角色」、
    也不进「没参与」，三个桶都看不见；登记表认 sql-migration / proto，补 stacks/*.json 这张药方治不了它，所以单列一栏。"""
    known, out = set().union(*exts_of.values()), {}
    for f in sorted(files):
        name = f.rsplit("/", 1)[-1]
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in known and lang_of(f) is None and not _sits_out(f, usable):
            out.setdefault(module_of(f, mods), Counter())[ext] += 1
    return out


# ---------------------------------------------------------------- 选代表

def pick_representative(root, files, graph):
    """代表文件：写法最能代表同类 → 有注释的符号多 → 函数数最接近中位数 → 路径字典序。
    「写法」= 类声明的形式与类注解 + 每个函数上的注解组合，同一形状的同类文件越多分越高。只看有注释的符号最多的话，
    一个少数派的、恰好写着注释的文件会当选（芋道的 35 个 Mapper 里 3 个带注释的 Redis DAO 之一），模板登记的写法就不是同类的主流写法。"""
    info, shapes = {}, {}
    for f in files:
        funcs = [n for n in graph.by_file.get(f, ()) if n.kind in FUNC_KINDS]
        info[f] = (sum(1 for n in funcs if node_doc(root, n).strip()), len(funcs))
        cls = main_decl(type_decls(file_lines(root, f))) if lang_of(f) in TYPE_LANGS else None
        shape = [(cls["kind"],) + tuple(sorted(cls["anns"]))] if cls else []
        # 函数：注解 + 修饰词（去重）。返回类型不进：每个方法的返回类型各不相同，带上的话同类文件几乎两两不同，等于没算
        shape += [tuple(a for a in sorted(set(n.deco)) if a) + (tuple(m for m in sorted(set(n.sig.split("(", 1)[0].split()))
                                                                         if m in MODS and m != n.name),) for n in funcs]
        shapes[f] = tuple(shape)
    score = Counter(shapes.values())
    sizes = sorted(v[1] for v in info.values())
    med = sizes[len(sizes) // 2]
    return sorted(files, key=lambda f: (-score[shapes[f]], -info[f][0], abs(info[f][1] - med), f))[0]


# ---------------------------------------------------------------- 共识与变体


def _sig_parts(sig):
    """索引给的签名 → (参数表, 左括号之前, 右括号之后)。索引的写法各语言不同：Java 是「返回类型 (参数)」，
    TS / Python / Rust 是「(参数): 类型」「(参数) -> 类型」，Go 是「(参数) 类型」或「(参数) (多值)」。
    字符串里的括号不算；括号配不上时参数表给空串。"""
    sig = sig or ""
    i = sig.find("(")
    if i < 0:
        return "", sig.strip(), ""
    depth, j, quote = 0, i, ""
    while j < len(sig):
        c = sig[j]
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        j += 1
    if depth != 0:
        return "", sig.strip(), ""
    return sig[i + 1:j], sig[:i].strip(), sig[j + 1:].strip()


def _ret_type(before, after, lang):
    """签名里的返回类型，去掉泛型与空白；没有就是空串。"""
    if lang in TYPE_LANGS:
        return re.split(r"[<\s\[]", before, 1)[0]
    m = re.match(r"(?:->|:)\s*(.*)", after, re.S)
    body = (m.group(1) if m else after).strip().lstrip("|& \n")
    if body.startswith("("):                 # Go 的多返回值
        return "(多值)"
    return re.split(r"[<\s(]", re.sub(r"[{\n]", " ", body), 1)[0].strip()


def _split_params(text):
    """参数表按最外层的逗号切开；注解的参数、泛型、字符串里的逗号不算。"""
    out, cur, depth, quote = [], [], 0, ""
    for c in re.sub(r"\s+", " ", text):
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c in "([{<":
            depth += 1
        elif c in ")]}>":
            depth -= 1
        elif c == "," and depth <= 0:
            if "".join(cur).strip():
                out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def _type_key(t):
    """构造参数的类型名 → 一类：「QuotaService」是 *Service，「String」就是 String。"""
    m = re.search(r"[A-Z][a-z0-9]+$", t)
    return "*" + m.group(0) if m and len(m.group(0)) < len(t) else t


def _share(counter, total, pre="", cap=6, at_least=1):
    """计数 →「@RestController 19/19」这样的条目，多的在前；超过 cap 的并成「等」。total 为 0 时不出。
    at_least：只列出现次数不少于它的，其余并成「其它 N 项」（只出现一次的注入类型没有代表性）。"""
    if not total:
        return []
    items = ["%s%s %d/%d" % (pre, k, n, total) for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])) if n >= at_least]
    rest = sum(1 for n in counter.values() if n < at_least)
    if rest:
        items.append("其它 %d 项不足 %d 个" % (rest, at_least))
    return items[:cap] + (["等 %d 项" % (len(items) - cap)] if len(items) > cap else [])


def _counts(counter, cap=6):
    items = ["%s %d" % (k, n) for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))]
    return items[:cap] + (["等 %d 种" % (len(items) - cap)] if len(items) > cap else [])


def marks_of(node, deco):
    """节点上挂的注解 / 属性，带各自语言的写法：索引的 decorates 引用是 `@X`，Rust 的属性是 `#[x]`。"""
    out = {"@" + a for a in deco.get(node.id, ()) if a not in NOISE}
    out |= {"#[" + x + "]" for x in node.deco if x.rsplit("::", 1)[-1] not in NOISE}
    return out


def role_facts(root, module, files, rep, graph, deco, triggers=()):
    """同类的共识与变体 → [(标签, [条目])]，没有内容的标签不出；最后一项是「代表里没有的写法」。

    deco 是 decorates_of 的结果；triggers 是这些文件的入口触发词 [(文件, 触发词)]。"""
    total = len(files)
    facts, decls = [], {}
    for f in files:
        if lang_of(f) in TYPE_LANGS:
            d = main_decl(type_decls(file_lines(root, f)))
            if d:
                decls[f] = d
    nd = len(decls)
    facts.append(("放在哪", _share(Counter(rel_dir(f, module) for f in files), total, cap=3)))
    tails = Counter()
    for d in decls.values():
        m = re.search(r"[A-Z][a-z0-9]+$", d["name"]) or re.search(r"[A-Z]+$", d["name"])
        if m and len(m.group(0)) < len(d["name"]):
            tails["*" + m.group(0)] += 1
    facts.append(("命名", _share(tails, nd, cap=2) if tails and tails.most_common(1)[0][1] * 2 >= nd else []))
    facts.append(("类型", _share(Counter(d["kind"] for d in decls.values()), nd)))

    cls, supers, where = Counter(), Counter(), {}
    for f in sorted(decls):
        for a in decls[f]["anns"]:
            cls["@" + a] += 1
            where.setdefault(("类注解", "@" + a), (f, decls[f]["ann_at"].get(a, decls[f]["line"])))
        for s in decls[f]["supers"]:
            supers[s] += 1
    facts.append(("类注解", _share(cls, nd, cap=8)))
    facts.append(("继承/实现", _share(supers, nd, cap=4, at_least=2)))

    fn, field, param, ret, inj = Counter(), Counter(), Counter(), Counter(), Counter()
    for f in sorted(files):
        lang = lang_of(f)
        for n in graph.by_file.get(f, ()):
            marks = marks_of(n, deco)
            if n.kind in FUNC_KINDS:
                for a in sorted(marks):
                    fn[a] += 1
                    where.setdefault(("函数注解", a), (f, n.start))
                args, before, after = _sig_parts(n.sig)
                for a in _ANN_NAME.findall(args):
                    param["@" + a.rsplit(".", 1)[-1]] += 1
                r = _ret_type(before, after, lang)
                if r:
                    ret[r] += 1
            elif n.kind == "field":
                for a in sorted(marks):
                    field[a] += 1
                    where.setdefault(("字段注解", a), (f, n.start))
        if lang == "java" and f in decls:            # 注入：构造参数
            ctor = next((n for n in graph.by_file.get(f, ()) if n.kind in FUNC_KINDS and n.name == decls[f]["name"]), None)
            keys = set()
            for p in _split_params(_sig_parts(ctor.sig)[0]) if ctor is not None else ():
                anns = _ANN_NAME.findall(p)
                words = re.findall(r"[\w.$]+", re.sub(r"@[\w.]+(?:\((?:[^()\"]|\"[^\"]*\"|\([^()]*\))*\))?", "", p))
                if anns:
                    keys.add("@" + anns[0].rsplit(".", 1)[-1])
                elif words:
                    keys.add(_type_key(words[0]))
            for k in sorted(keys):
                inj[k] += 1
    facts.append(("注入", _share(inj, total, cap=4, at_least=2)))
    facts.append(("函数注解", _counts(fn, cap=8)))
    facts.append(("字段注解", _counts(field)))
    facts.append(("参数注解", _counts(param)))
    facts.append(("返回类型", _counts(ret, cap=5)))

    verbs = Counter()
    for _, t in triggers:
        m = re.match(r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", t) or re.match(
            r"@(Get|Post|Put|Patch|Delete|Request)Mapping\b", t)
        if m:
            verbs[m.group(1).upper()] += 1
    facts.append(("入口方法", _counts(verbs) if verbs and not fn else []))     # 有注解可数时（Java）方法已经在了

    # 代表里没有的写法：同类的别的文件用过、代表文件没用上的，带出现次数和一个出处
    have = {("类注解", "@" + a) for a in decls.get(rep, {}).get("anns", ())}
    for n in graph.by_file.get(rep, ()):
        if n.kind in FUNC_KINDS:
            have |= {("函数注解", a) for a in marks_of(n, deco)}
        elif n.kind == "field":
            have |= {("字段注解", a) for a in marks_of(n, deco)}
    tables = {"类注解": cls, "函数注解": fn, "字段注解": field}
    where_on = {"类注解": "类上 ", "函数注解": "方法上 ", "字段注解": "字段上 "}
    missing = []
    for (label, a), (f, line) in sorted(where.items(), key=lambda kv: (-tables[kv[0][0]][kv[0][1]], kv[0])):
        if (label, a) not in have:
            missing.append("%s%s %d 处（%s:L%d）" % (where_on[label], a, tables[label][a], rel_path(f, module), line))
    # 前端（JS / TS / Vue）的共识事实：注解、注入、返回类型都没有，光靠登记的声明头等于没信息
    js_imports, js_exports, js_calls = Counter(), Counter(), Counter()
    for f in sorted(files):
        if not f.lower().endswith(JS_EXTS):
            continue
        text = "\n".join(file_lines(root, f))
        for m in re.finditer(r"""\bfrom\s+['"]([^'"]+)['"]""", text):
            spec = m.group(1)
            js_imports["（相对路径）" if spec.startswith(".") else spec] += 1
        for m in re.finditer(r"^\s*export\s+(default\s+)?(?:async\s+)?(function|const|class|interface|type)", text, re.M):
            js_exports["export default" if m.group(1) else "export " + m.group(2)] += 1
        for api in ("request(", "emit(", "dispatch(", "axios"):
            if api in text:
                js_calls[api.rstrip("(")] += 1
    facts.append(("导入来源", _counts(js_imports, cap=4)))
    facts.append(("导出形式", _counts(js_exports, cap=4)))
    facts.append(("调用的封装", _counts(js_calls, cap=4)))
    facts.append(("代表里没有的写法", missing[:6] + (["等 %d 种" % (len(missing) - 6)] if len(missing) > 6 else [])))
    return facts
