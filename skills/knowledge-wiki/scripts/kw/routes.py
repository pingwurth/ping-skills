"""前端路由表：不靠索引，直接按文本读源码。

- tokens / route_table：对象字面量形式的路由表（Vue Router、React Router 的 createBrowserRouter）。
  数组里的对象（前面是 `[` 或 `,`）带 path 键的算一条路由，子路由的相对路径拼上父路径。
- resolve_import：路由里的组件导入串 → 仓库里的文件，认 tsconfig / jsconfig 的 paths 别名。
- pages_json：uni-app、小程序的 pages.json（pages 与 subPackages）。

只读文本，不执行任何东西。"""

from __future__ import annotations

import bisect
import json
import posixpath
import re
from pathlib import Path

from .scan import RE_AFTER, RE_WORDS
from .util import read_text


ID = re.compile(r"[\w$]+")

# 这些记号或关键字后面的 / 开的是正则字面量，不是除号（表在 scan.py，与词法共用）
_BEFORE_RE = tuple(sorted(RE_AFTER)) + tuple(sorted(RE_WORDS))

PAGE_EXTS = (".vue", ".nvue", ".ts", ".tsx", ".js", ".jsx", ".mjs")


def tokens(lines):
    """JS/TS 的记号流 → [(行号 0 基, 记号)]。标识符、字符串字面量（连引号）、单字符符号；跳过注释与正则字面量。"""
    text = "\n".join(lines)
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    i, n, prev, prev2 = 0, len(text), None, None   # prev 开头是 None；prev2 是再前一个记号：`=>` 的最后一个记号是 >，得回头看它前面是不是 =
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        at = bisect.bisect_right(starts, i) - 1
        if text[i:i + 2] == "//":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text[i:i + 2] == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "\"'`":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 2
                    continue
                if c != "`" and text[j] == "\n":
                    break               # 单双引号到行尾还没闭合的不算串（与 scan._string_end 同一条规矩）：落单的撇号不吞后面几行
                j += 1
            if j < n and text[j] == c:
                tok, i = text[i:j + 1], j + 1
            else:
                tok, i = c, i + 1       # 没闭合：当标点
        elif c.isalpha() or c in "_$":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_$"):
                j += 1
            tok, i = text[i:j], j
        elif c == "/" and (prev is None or prev in _BEFORE_RE or (prev == ">" and prev2 == "=")) and not (prev in RE_WORDS and prev2 == "."):
            j, cls = i + 1, False
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "[":
                    cls = True
                elif text[j] == "]":
                    cls = False
                elif text[j] == "/" and not cls:
                    break
                j += 1
            i = j + 1
            yield (at, "/re/")
            prev2, prev = prev, "/re/"
            continue
        else:
            tok, i = c, i + 1
        yield (at, tok)
        prev2, prev = prev, tok


def _is_str(t):
    """字符串字面量；带 ${} 的模板串是动态拼的，不算。"""
    return len(t) >= 2 and t[0] in "\"'`" and t[-1] == t[0] and "${" not in t


def _join(parent, p):
    if p.startswith("/") or re.match(r"\w+://", p):      # 外链当路由路径的（菜单里挂官网文档）原样保留
        return p
    return parent if not p else (parent.rstrip("/") + "/" + p if parent else "/" + p)


def _in_redirect(toks, i):
    """第 i 个记号是 `{`：它是不是 redirect / 导航跳转的目标对象
    （redirect: (to) => ({ path, query })、next({ path })、router.push({ path })——后者的 `{ 可以换行写）。"""
    if i >= 2 and toks[i - 1][1] == "(" and toks[i - 2][1] in ("next", "push", "replace", "resolve"):
        return True
    seen, j = set(), i - 1
    while j >= 0 and i - j <= 10:
        t = toks[j][1]
        if t in (",", "{", "}", "[", "]", ";"):
            break
        if ID.fullmatch(t):
            seen.add(t)
        j -= 1
    return "redirect" in seen


def _take(o, key, val, at, ancestors):
    """对象自己的一个键值（at 是值所在行）：只认字面量与导入，动态拼的路径不要。"""
    first = val[0] if val else ""
    if key == "path" and _is_str(first):
        o["path"], o["line"] = first[1:-1], at
        o["full"] = _join(ancestors[-1]["full"] if ancestors else "", o["path"])
    elif key in ("component", "Component", "element") and val:
        if _is_str(first):                       # umi 的写法：component: './user/login'（相对 pages 目录，见登记表的 component_base）
            o["imp"], o["from_base"] = first[1:-1], True
            return
        for call in ("import", "require"):       # () => import('…')、(resolve) => require(['…'], resolve)
            if call in val[:7]:
                o["imp"] = next((v[1:-1] for v in val[val.index(call) + 1:val.index(call) + 5] if _is_str(v)), None)
                return
        o["sym"] = next((v for v in val if ID.fullmatch(v) and v != "/re/"), None)
    elif key == "redirect":
        o["redirect"] = first[1:-1] if _is_str(first) else bool(first)      # 函数形式的 redirect 也算纯跳转
    elif key in ("name", "title") and _is_str(first):
        o[key] = first[1:-1]


def route_table(lines):
    """→ ([路由], [不是路由的 path 键所在行 0 基])，路由按行排。
    路由 = {line: path 所在行 0 基, path, full: 拼上父路径的完整路径, imp: 组件的懒加载导入串, sym: 组件标识符, name, title}。
    meta: { title } 的 title 归到所在路由上。redirect 的目标对象里的 path 不是路由，行号也报出来，兜底正则别把它们当路由。"""
    toks = list(tokens(lines))
    out, noise, stack, routes = [], [], [], []
    for i, (li, t) in enumerate(toks):
        if t == "{":
            o = {"route": bool(i) and toks[i - 1][1] in ("[", ","), "redirected": _in_redirect(toks, i),
                 "parent": next((p for p in reversed(stack) if p["route"]), None),
                 "path": None, "full": None, "line": li, "imp": None, "from_base": False, "sym": None,
                 "name": None, "title": None, "redirect": None}
            stack.append(o)
            if o["route"]:
                routes.append(o)
            continue
        if t == "}" and stack:
            o = stack.pop()
            if o["route"] and o["path"] is not None:
                out.append(o)
            elif o["redirected"] and o["path"] is not None:
                noise.append(o["line"])
            elif o["title"] and stack:
                stack[-1]["title"] = o["title"]
            continue
        if t != ":" or not stack or not i or not ID.fullmatch(toks[i - 1][1]):
            continue
        val, j, depth = [], i + 1, 0
        while j < len(toks) and len(val) < 10:        # 值只看开头几个记号：component: () => import('…') 够了
            tj = toks[j][1]
            if depth == 0 and tj in ",}]":
                break
            depth += (tj in "([{") - (tj in ")]")
            val.append(tj)
            j += 1
        _take(stack[-1], toks[i - 1][1], val, toks[i + 1][0] if i + 1 < len(toks) else li,
              [o for o in stack[:-1] if o["route"] and o["path"] is not None])
    # 父对象的 path 可以写在 children 之后（对象键顺序没有语义）：全部解析完后按出现顺序统一补 full——父总在子前，
    # 子的 full 用到的父 full 已经算好；没有 path 的分组对象往上找最近的有 path 的祖先
    for o in routes:
        if o["path"] is None:
            continue
        p = o["parent"]
        while p is not None and p["path"] is None:
            p = p["parent"]
        o["full"] = _join(p["full"] if p is not None else "", o["path"])
    out.sort(key=lambda o: o["line"])
    return out, sorted(noise)


def _strip_json(text):
    """去掉 JSON 里的注释与尾逗号（tsconfig、pages.json 允许这样写），不碰字符串里面的。"""
    out, i, n, q = [], 0, len(text), ""
    while i < n:
        c = text[i]
        if q:
            if c == "\\":
                out.append(text[i:i + 2])
                i += 2
                continue
            if c == q:
                q = ""
                out.extend((c, chr(2)))
            else:
                out.append(c)
        elif c in "\"'":
            q = c
            out.extend((chr(1), c))
        elif text[i:i + 2] == "//":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif text[i:i + 2] == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    def strip(s):
        return re.sub(r",(\s*[}\]])", r"\1", s)

    parts = "".join(out).split(chr(1))       # chr(1) 开一个字符串、chr(2) 关一个：尾逗号只在那之外去
    return strip(parts[0]) + "".join(s + strip(rest) for s, _, rest in (p.partition(chr(2)) for p in parts[1:]))


def loose_json(text):
    try:
        v = json.loads(_strip_json(text.lstrip("﻿")))    # Windows 记事本的 BOM 不算 JSON 的一部分
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


_ALIAS = {}


def _aliases(root, frm):
    """路由文件所在目录及各级父目录里 tsconfig.json / jsconfig.json 的 compilerOptions.paths → [(键, [仓库相对路径])]。"""
    out, cur = [], (Path(root) / frm).parent
    while True:
        for name in ("tsconfig.json", "jsconfig.json"):
            key = str(cur / name)
            if key not in _ALIAS:
                conf = loose_json(read_text(Path(key))) if Path(key).is_file() else {}
                base = cur.relative_to(root).as_posix()
                base = "" if base == "." else base + "/"
                co = conf.get("compilerOptions")
                paths = co.get("paths") if isinstance(co, dict) else None
                _ALIAS[key] = [(k, [posixpath.normpath(base + r) for r in rs if isinstance(r, str)])
                               for k, rs in (paths if isinstance(paths, dict) else {}).items() if isinstance(rs, list)]
                # tsconfig 是别人维护的文件：compilerOptions、paths、某一条别名常写成 null 的空壳，
                # 也会手滑写成字符串——形状不对就当没配，别在 entries 扫描半路 AttributeError 裸崩
            out += _ALIAS[key]
        if cur == Path(root):
            return out
        cur = cur.parent


def _pkg_dir(frm, files):
    """路由文件所属的包目录（最近的带 package.json 的祖先目录），带尾斜杠；仓库根就是包时为空串。"""
    d = posixpath.dirname(frm)
    while d and d + "/package.json" not in files:
        d = posixpath.dirname(d)
    return d + "/" if d else ""


def resolve_import(spec, frm, files, root, base=None):
    """导入串 → 仓库相对路径（要在 files 里才算）；认相对路径、tsconfig / jsconfig 的 paths，
    没配置时 `@/` 按惯例指所在包的 src/。base：路由表里的相对组件路径不从路由文件所在目录算，而从这里算
    （umi 的 component: './user/login' 相对 src/pages）。"""
    bases = []
    if spec.startswith("."):
        at = posixpath.join(_pkg_dir(frm, files) + base, spec[2:] if spec.startswith("./") else spec) if base else None
        bases.append(posixpath.normpath(at or posixpath.join(posixpath.dirname(frm), spec)))
    else:
        hit = False
        for key, reps in _aliases(root, frm):
            if key.endswith("*") and spec.startswith(key[:-1]):
                bases += [r.replace("*", spec[len(key) - 1:]) for r in reps]
                hit = True
            elif spec == key or spec.startswith(key + "/"):
                bases += [r + spec[len(key):] for r in reps]
                hit = True
        if not hit and spec.startswith("@/"):
            bases.append(_pkg_dir(frm, files) + "src/" + spec[2:])
    for b in bases:
        for cand in [b] + [b + e for e in PAGE_EXTS] + [b + "/index" + e for e in PAGE_EXTS]:
            if cand in files and not cand.startswith(".."):
                return cand
    return None


def page_file(base, p, exts, files):
    """清单里声明的页面路径 → 页面文件：pages/index/index → pages/index/index.vue，或 …/index.vue。"""
    p = posixpath.normpath(posixpath.join(base, p.strip("/")))
    for cand in [p] + [p + e for e in exts] + [p + "/index" + e for e in exts]:
        if cand in files:
            return cand
    return None


def pages_json(text):
    """uni-app、小程序的 pages.json → [页面路径]：pages[].path 与 subPackages[].root + pages[].path。
    这个文件是别人手维护的：哪一项写坏了就跳过哪一项，不让一个手误把全仓库的入口扫描带崩。"""

    def paths(pages):                           # 列表里每一项是带 path 字符串的对象才算一条页面
        return [p["path"] for p in (pages if isinstance(pages, list) else []) if isinstance(p, dict) and isinstance(p.get("path"), str)]

    d = loose_json(text)
    out = paths(d.get("pages"))
    subs = d.get("subPackages") or d.get("subpackages") or []
    for sp in subs if isinstance(subs, list) else []:
        if not isinstance(sp, dict):
            continue
        pre = str(sp.get("root", "")).strip("/")
        out += [(pre + "/" if pre else "") + p.lstrip("/") for p in paths(sp.get("pages"))]
    return out
