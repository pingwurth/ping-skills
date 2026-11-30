"""给 agent 的起点材料（brief）：一个功能的入口表、上游调用点、要读的入口索引页。

全是索引里已有的事实，零 token；跨语言的完整链路留给 agent 自己探索。"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

from .entries import usable
from .pages import code, first_para
from .scan import node_doc
from .util import (FUNC_KINDS, KW_HOME, TEST_GLOBS, call_depth, file_lines, lang_of, matches, read_text)


UI_LANGS = ("vue", "tsx", "jsx", "ts", "js")       # 路由串只到前端的源文件里搜
CALLER_CAP = 3      # brief 里每一处上游调用点最多带几个调用方（原来带 12 个，大仓库里一行上千个字符）
TEST_CAP = 5        # 「测试里另有 N 处」最多列几个测试文件（原来全列，大仓库里一行列几百个）


def upstream(root, files, cfg, graph, names, own, cap=8, scope=None, routes=(), seeds=None):
    """上游调用点：入口名在别的文件里出现在哪，所在函数又被谁调用（沿可信的调用边往上 call_depth - 1 层）。

    → ({入口名或路由串: [(文件, 行, 所在函数, [(调用方文件, 调用方符号)], 调用方总数)]}, {入口名: {测试文件: 处数}})
    入口名是跨进程边界的线索（`invoke("命令名")`、路由路径字面量），只是起点，不是结论。
    scope：入口所在的工程（顶层目录）——名字只在它里面的文件里找。多模块的仓库里同名方法成百上千
    （createUser、execute、convertList），不限范围的话一节的命中全是别的模块的同名方法，真正的调用方淹没在里面。
    routes：HTTP 入口的路径串，到前端源文件里搜——前端调用方跟后端不在一个工程，按名字搜不到。
    seeds：{入口名: [处理函数的节点 id]}——沿调用边真正调到入口的文件，不管在哪个工程都算（跨服务的 Feign 调用方）。"""
    names = sorted({n for n in names if n})
    routes = sorted({r for r in routes if r})
    seeds = seeds or {}
    if not names and not routes and not seeds:
        return {}, {}
    rx = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in names)) if names else None
    rrx = re.compile("|".join(re.escape(r) for r in routes)) if routes else None
    depth = max(0, call_depth(cfg) - 1)
    hits, tests = {}, {}

    def callers_of(node):
        """node 沿可信的调用边往上 depth 层的调用方 → [(文件, 行, 符号)]。"""
        callers, frontier, seen = [], ([node.id] if node is not None else []), set()
        if node is not None:
            seen.add(node.id)
        for _ in range(depth):
            nxt = []
            for nid in frontier:
                for src in sorted(graph.callers.get(nid, ())):
                    if src in seen or src not in graph.nodes or matches(graph.nodes[src].path, TEST_GLOBS):
                        continue
                    seen.add(src)
                    nxt.append(src)
                    callers.append((graph.nodes[src].path, graph.nodes[src].start, graph.nodes[src].name))
            frontier = nxt
        return callers

    for f in files:
        test_file = matches(f, TEST_GLOBS)    # 测试文件不走 usable（它把测试排除在外）：入口名在测试里的出处另算一类线索
        if f in own or lang_of(f) is None or not (test_file or usable(f, cfg, graph)):
            continue
        near = not scope or f.split("/", 1)[0] in scope
        by_name = rx is not None and near                # 名字只在这个功能所在的工程里找；别的工程里的同名方法、测试都是噪声
        by_route = rrx is not None and not test_file and lang_of(f) in UI_LANGS
        if not by_name and not by_route:
            continue
        for i, line in enumerate(file_lines(root, f)):
            if by_name:
                for name in set(rx.findall(line)):
                    if test_file:
                        tests.setdefault(name, {}).setdefault(f, set()).add(i + 1)
                    else:
                        hits.setdefault(name, []).append((f, i + 1))
            if by_route:
                for r in set(rrx.findall(line)):
                    hits.setdefault(r, []).append((f, i + 1))
    for name, ids in seeds.items():                 # 沿可信的调用边真正调到入口的：不限工程
        for nid in ids:
            for src in sorted(graph.callers.get(nid, ())):
                n = graph.nodes.get(src)
                if n is None or n.path in own or matches(n.path, TEST_GLOBS):
                    continue
                if all(f != n.path or ln != n.start for f, ln in hits.get(name, [])):
                    hits.setdefault(name, []).append((n.path, n.start))
    out = {}
    for key in names + [r for r in routes if r not in names]:
        rows = []
        for f, ln in sorted(hits.get(key, []))[:cap]:
            node = graph.enclosing(f, ln, FUNC_KINDS) if graph is not None else None
            callers = callers_of(node)
            rows.append((f, ln, node.name if node is not None else "", callers[:CALLER_CAP], len(callers)))
        out[key] = rows
    return out, {n: {f: len(v) for f, v in by.items()} for n, by in tests.items()}


def head_note(root, rel):
    """文件型入口（迁移、proto）文件头第一行注释 → brief 的「现有说明」列。只读开头：一行注释不值得整读一个大文件。"""
    for l in read_text(Path(root) / rel, cap=8192).split("\n")[:10]:
        s = l.strip()
        if s.startswith("#!") or not (s[:2] in ("--", "//", "/*") or s.startswith("#")):
            continue                                    # shebang 不是说明
        s = s.lstrip("-#/*= ").strip()
        if s.endswith("*/"):
            s = s[:-2].rstrip()
        if s:
            return s[:120]
    return ""


def brief(root, files, cfg, graph, features, feat, problems):
    """一个功能的 brief（Markdown，打到标准输出）。"""
    ups = len(posixpath.dirname(feat["card"]).split("/"))     # 卡片目录到仓库根要上几层：数出来，不按启动目录解析
    L = ["# 功能卡 brief：%s —— %s" % (feat["id"], feat["title"]), "",
         "- 卡片落盘：`%s`" % feat["card"],
         "- 证据链接的相对前缀：卡片在 knowledge/cards/ 下，从卡片到仓库根是 `%s`、到 knowledge/ 根是 `%s`"
         % ("../" * (ups - 1) + "..", "../" * (ups - 2) + ".."),
         "- 卡片模板：%s（九节骨架与写卡规矩，先读）" % (KW_HOME / "templates" / "card.md"),
         "- 开头的 front matter 原样照抄：", "",
         "  ```",
         "  kind: feature_card",
         "  card: %s" % feat["id"],
         "  title: %s" % feat["title"],
         "  ```", "",
         "## 入口（%d 条）" % len(feat["picked"]), "",
         "| 入口 | 签名 | 现有说明 | 位置 |", "|---|---|---|---|"]
    for _, e in feat["picked"]:
        doc = ""
        if not e["handler"]:        # 文件型入口（迁移、proto）：按文件名归功能容易猜错，写卡的人得看见它是什么
            doc = head_note(root, e["file"])
        if graph is not None and e.get("handler_id") in graph.nodes:
            doc = first_para(node_doc(root, graph.nodes[e["handler_id"]]))
        L.append("| %s | %s | %s | `%s:L%d` |" % (code(e["handler"] or e["trigger"]),
                                                 code(e["signature"], 160) if e["signature"] else "—",
                                                 doc.replace("|", "\\|") or "—", e["file"], e["line"]))
    own = {e["file"] for _, e in feat["picked"]}
    names = [e["handler"].rsplit("::", 1)[-1] for _, e in feat["picked"]]
    where = {graph.nodes[e["handler_id"]].path for _, e in feat["picked"] if e["handler_id"] in graph.nodes} | own
    scope = {p.split("/", 1)[0] for p in where if "/" in p} or None          # 入口所在的工程：名字只在它里面找
    # 只搜带前缀的路径（至少两段）：应用端路由的触发词只有方法路径（GET /select），太短，前端里到处都是
    routes = [m.group(1) for _, e in feat["picked"] for m in [re.search(r"\S+ (/[^ ]+)$", e["trigger"])]
              if m and m.group(1).count("/") >= 2]
    seeds = {}
    for _, e in feat["picked"]:
        if e["handler_id"] in graph.nodes:
            seeds.setdefault(e["handler"].rsplit("::", 1)[-1], []).append(e["handler_id"])
    up, tests = upstream(root, files, cfg, graph, names, own, scope=scope, routes=routes, seeds=seeds)
    if up:
        L += ["", "## 上游调用点", "",
              "入口名在这个功能所在的工程里的出处，括号里是所在函数；箭头后面是沿可信的调用边往上能到的调用方。",
              "HTTP 入口的路径串另到前端文件里搜，沿调用边真正调到入口的文件不限工程（跨服务的调用方）。",
              "只是线索，以读到的代码为准。", ""]
        for name in sorted(up):
            L += ["### `%s`" % name, ""]
            if not up[name]:
                L.append("- 别的文件里没有出现这个入口名")
            for f, ln, sym, callers, total in up[name]:
                row = "- `%s:L%d`" % (f, ln)
                if sym:
                    row += "（`%s`）" % sym
                if callers:      # 调用方写「文件名:行：符号」：同一行里三四个全路径的话一行就上千个字符
                    same = [n for p, _, n in callers if p == f]
                    row += " ← " + "、".join(
                        (["同文件：" + "、".join("`%s`" % n for n in same)] if same else [])
                        + ["`%s:L%d`：`%s`" % (p.rsplit("/", 1)[-1], at, n) for p, at, n in callers if p != f])
                if total > len(callers):
                    row += "（另 %d 处）" % (total - len(callers))
                L.append(row)
            by = tests.get(name, {})
            if by:
                shown = sorted(by)[:TEST_CAP]
                L.append("- 测试里另有 %d 处：%s%s" % (
                    sum(by.values()), "、".join("`%s`" % p for p in shown),
                    " 等 %d 个文件" % len(by) if len(by) > len(shown) else ""))
            L.append("")
    L += ["## 入口索引页", "", "逐入口的调用链、边界点、测试、契约都在那里，写卡时指向它们，不重复抄：", ""]
    L += ["- `%s`" % p for p in sorted({g["page"] for g, _ in feat["picked"]})]
    shared = {}
    for f in features:
        if f["id"] != feat["id"]:
            for _, e in f["picked"]:
                shared.setdefault(e["id"], []).append(f["title"])
    both = [(e["handler"] or e["trigger"], shared[e["id"]]) for _, e in feat["picked"] if e["id"] in shared]
    if both:
        L += ["", "## 与别的功能共用的入口", "", "本卡只讲这个功能里的用法，别的用法点到为止：", ""]
        L += ["- `%s`：%s" % (n, "、".join(t)) for n, t in both]
    mark = feat["id"] + " → "
    wrong = [p for p in problems["unknown"] + problems["ambiguous"] + problems["bad_tier"] if p.startswith(mark)]
    if wrong:
        L += ["", "## 登记表里这个功能的错", ""] + ["- %s" % p for p in wrong]
    L += ["", "## 接下来", "",
          "1. 往下探索：入口 → 内核 / 服务 → 存储或网络，直到摸到表、文件、外部接口。",
          "2. 往上探索：上游调用点 → 界面或调用方，直到摸到用户从哪进来。",
          "3. 按卡片模板写卡，写到 `%s`。" % feat["card"],
          "4. 写完跑 `kw.py cards --repo .`：九节的标题照模板、证据链接要能解析，状态应是「待盖戳」。", ""]
    return "\n".join(L)
