"""给 agent 的起点材料（brief）：一个功能的入口表、上游调用点、要读的入口索引页、依赖台账里它的切片。

全是索引与台账里已有的事实，零 token；跨语言的完整链路留给 agent 自己探索。"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

from .entries import usable
from .evidence import TAGS_RULE, card_index, ledger_of, ledger_slice, tags_problem
from .ontology import REL_NAMES, REL_ORDER
from .pages import code, first_para
from .scan import node_doc
from .util import (FUNC_KINDS, KW_HOME, READ_CAP, TEST_GLOBS, call_depth, file_lines, lang_of, matches, read_text)
from .workspace import VOCAB_CAP, display as display_name, match_domain


UI_EXTS = ("vue", "nvue", "ts", "tsx", "mts", "cts", "js", "jsx", "mjs", "cjs", "svelte", "html")
    # 路由串只到前端的源文件里搜，按扩展名认：lang_of 不认 .svelte/.html——路由串不该因索引不认这种文件就搜不到
CALLER_CAP = 3      # brief 里每一处上游调用点最多带几个调用方（原来带 12 个，大仓库里一行上千个字符）
TEST_CAP = 5        # 「测试里另有 N 处」最多列几个测试文件（原来全列，大仓库里一行列几百个）
SCAN_CAP = READ_CAP     # 搜索只认前 4MB：显式传 cap，read_text 不打「行号不准」的告警（那是给要行号对齐的调用方看的）
KNOWN_CAP = 40         # 「本仓库已有的标签」最多列这么多：标签会收敛，列不全时报总数
LEDGER_ROWS = 60       # brief 里依赖台账的边最多列这么多：够写卡起步，多出来的指到 ledger.md
PLACE = re.compile(r"\$\{[^}]*\}|\{[^}]*\}|:[A-Za-z_]\w*")       # 路由里的占位符：${id}、{id}、:id


def prefix_of(route):
    """占位符路由（/user/{id}、/user/:id）在前端文件里搜不到整条：只搜得到第一个占位符前的静态前缀。"""
    return re.split(r"[{:$]", route, 1)[0]


def searchable(prefix):
    """静态前缀至少要有一段完整的路径（/user/）：占位符在第一段的路由（/{module}/list）前缀只剩 /，搜它等于搜所有斜杠。"""
    return prefix.count("/") >= 2


def shape(route):
    """整条路由的正则：占位符处是一段不含斜杠、引号的串。"""
    return re.compile(r'''[^/"'`\s]+'''.join(re.escape(x) for x in PLACE.split(route)))


def upstream(root, files, cfg, graph, names, own, cap=8, scope=None, routes=(), seeds=None):
    """上游调用点：入口名在别的文件里出现在哪，所在函数又被谁调用（沿可信的调用边往上 call_depth - 1 层）。

    入口名是跨进程边界的线索（`invoke("命令名")`、路由路径字面量），只是起点，不是结论。
    scope：入口所在的工程（顶层目录）——名字只在它里面的文件里找。多模块的仓库里同名方法成百上千
    （createUser、execute、convertList），不限范围的话一节的命中全是别的模块的同名方法，真正的调用方淹没在里面。
    routes：HTTP 入口的路径串，到前端源文件里搜——前端调用方跟后端不在一个工程，按名字搜不到。
    seeds：{入口名: [处理函数的节点 id]}——沿调用边真正调到入口的文件，不管在哪个工程都算（跨服务的 Feign 调用方）。
    → ({入口名或路由串: [(文件, 行, 所在函数, [(调用方文件, 调用方符号)], 调用方总数)]}, {入口名: 截掉的文本命中数},
       {入口名: {测试文件: 处数}})。graph 必须非 None——cards 在调用前已拦。"""
    names = sorted({n for n in names if n})
    routes = sorted({r for r in routes if r})
    seeds = seeds or {}
    if not names and not routes and not seeds:
        return {}, {}, {}
    # 名字边界用索引层同款 ASCII 环视（codegraph.py）：\b 对 $helper、#parse 左边界不成立，\w 含汉字让 //调用UserService处理 失配
    rx = re.compile(r"(?<![A-Za-z0-9_$])(?:%s)(?![A-Za-z0-9_$])" % "|".join(re.escape(n) for n in names)) if names else None
    # 占位符路由（/user/{id}、/user/:id、${…}）在前端文件里只有具体路径或拼接串，搜字面量永远搜不到：改搜第一个
    # 占位符前的静态前缀。长短混排时短串会遮蔽长串（/update 吞掉 /update-password 的调用行）：长前缀排前。
    # 右边界只给不以 / 结尾的前缀（/update 不吞 /update-password）——前缀以 / 结尾时后面跟的就是具体编号，
    # 加边界的话 /user/5 永远搜不到。命中挂在静态前缀名下，输出时再翻回原路由串。
    rsearch = {r: prefix_of(r) for r in routes}
    pats = sorted({rsearch[r] for r in routes if not PLACE.search(r) or searchable(rsearch[r])}, key=len, reverse=True)
    rrx = re.compile("|".join(re.escape(p) + ("" if p.endswith("/") else r"(?![\w/-])") for p in pats)) if pats else None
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
        name = f.rsplit("/", 1)[-1]
        ui = "." in name and name.rsplit(".", 1)[-1].lower() in UI_EXTS
        if f in own or (lang_of(f) is None and not ui) or not (test_file or usable(f, cfg, graph)):
            continue
        near = not scope or f.split("/", 1)[0] in scope
        by_name = rx is not None and near                # 名字只在这个功能所在的工程里找；别的工程里的同名方法、测试都是噪声
        by_route = rrx is not None and not test_file and ui
        if not by_name and not by_route:
            continue
        # shortcut: 超 4MB 的源文件后半截不被搜（显式 cap 换静默），真在意超大文件时升级为分段读
        for i, line in enumerate(file_lines(root, f, cap=SCAN_CAP)):
            if by_name:
                for name in set(rx.findall(line)):
                    if test_file:
                        tests.setdefault(name, {}).setdefault(f, set()).add(i + 1)
                    else:
                        hits.setdefault(name, []).append((f, i + 1))
            if by_route:
                for r in set(rrx.findall(line)):
                    hits.setdefault(r, []).append((f, i + 1))
    seed_hits = {}
    for name, ids in seeds.items():                 # 沿可信的调用边真正调到入口的：不限工程、不占 cap 名额（挤掉它的多半是同名方法的文本噪声）
        taken = set()                               # 文本命中记调用行的行号、seed 记所在函数的起始行：按 (文件, 所在函数) 对得上
        for f, ln in hits.get(name, []):
            node = graph.enclosing(f, ln, FUNC_KINDS)
            taken.add((f, node.start if node is not None else ln))
        for nid in sorted(set(ids)):                # 同一个处理函数登记成两条入口时这里是同一个 id 两遍
            for src in sorted(graph.callers.get(nid, ())):
                n = graph.nodes.get(src)
                if n is None or n.path in own or matches(n.path, TEST_GLOBS):
                    continue
                if (n.path, n.start) not in taken:  # 记进 taken：两个处理函数共用一个调用方时也只出一行
                    taken.add((n.path, n.start))
                    seed_hits.setdefault(name, []).append((n.path, n.start))
    out, more = {}, {}
    for key in names + [r for r in routes if r not in names]:
        src = rsearch.get(key, key)                 # 占位符路由的命中挂在静态前缀名下
        text = sorted(hits.get(src, []))
        if key in rsearch and sum(1 for r in routes if rsearch[r] == src) > 1:
            # 几条路由共用一个静态前缀（/user/{id} 与 /user/{id}/roles 都只搜得到 /user/）：命中行再按整条路由对一遍，
            # 对得上的只归最长的那条（一样长的都算）；拼接串（'/user/' + id）哪条都对不上，几条都列
            shapes = [(r, shape(r)) for r in routes if rsearch[r] == src]
            mine = []
            for f, ln in text:
                line = re.sub(r"\$\{[^}]*\}", "X", file_lines(root, f, cap=SCAN_CAP)[ln - 1])   # 模板串里的 ${id} 当成一段具体路径
                fit = [(len(m.group(0)), r) for r, rx in shapes for m in [rx.search(line)] if m]
                if not fit or (max(n for n, _ in fit), key) in fit:      # 一样长的几条都算
                    mine.append((f, ln))
            text = mine
        rows = []
        for f, ln in text[:cap] + sorted(seed_hits.get(src, [])):
            node = graph.enclosing(f, ln, FUNC_KINDS)
            callers = callers_of(node)
            rows.append((f, ln, node.name if node is not None else "", callers[:CALLER_CAP], len(callers)))
        out[key] = rows
        if len(text) > cap:                         # 命中被截也打招呼：只列 8 行、看似全集比少列更误导
            more[key] = len(text) - cap
    return out, more, {n: {f: len(v) for f, v in by.items()} for n, by in tests.items()}


def head_note(root, rel):
    """文件型入口（迁移、proto）文件头第一行注释 → brief 的「现有说明」列。只读开头：一行注释不值得整读一个大文件。"""
    # 窗口 40 行（8192 字节不变）：proto 开头 syntax/package/import 就占十几行，说明常在 10 行之外；非注释行不腾位
    for l in read_text(Path(root) / rel, cap=8192).split("\n")[:40]:
        s = l.strip()
        if s.startswith("#!") or not (s[:2] in ("--", "//", "/*") or s.startswith("#")):
            continue                                    # shebang 不是说明
        s = s.lstrip("-#/*= ").strip()
        if s.endswith("*/"):
            s = s[:-2].rstrip()
        if s:
            return s[:120]
    return ""


def known_tags(root):
    """别的卡已用的标签 → 排序去重（brief 的「能沿用就沿用」就从这取）。只收合规的：杂散卡、手改坏的标签
    （太长、第 6 个、占位符）不进建议池——agent 沿用会写出 inspect 拦下的卡。"""
    return sorted({t for _, _, tags, _ in card_index(root) if not tags_problem(tags) for t in tags})


def _plain(t):
    """登记表标题是自由文本（只验非空）：压掉换行、换走反引号，别让它弄坏 brief 的结构——
    别的功能的标题也一样（「与别的功能共用的入口」「谁调了本功能提供的契约」都往 brief 里拼）。"""
    return " ".join(str(t).split()).replace("`", "'")


def ledger_section(root, feat):
    """brief 的「依赖台账」一节：脚本从索引与源码 join 出来的这个功能的依赖——调出 / 提供哪些契约、读写哪些表、收发哪些主题、
    用了哪些缓存、属于哪个系统，每条带来源、最浅第几层够到、一处证据；再加谁调了本功能提供的契约。→ 报告行"""
    fid = feat["id"]
    doc = ledger_of(root)
    cut = ledger_slice(doc, fid)
    if cut is None:
        return ["## 依赖台账", "",
                "还没有这个功能的依赖台账（仓库没建过台账，或登记表里刚加的功能）。有索引就先 `kw.py ledger --write` 建一份再写卡："
                "调出哪些契约、读写哪些表、用了哪些缓存都在里面，第 3、10、11 节省一半探索。没有索引的仓库跳过这一节，照「接下来」自己找。", ""]
    L = ["## 依赖台账", "",
         "脚本从索引与源码 join 出来的依赖（`kw.py ledger --feature %s` 是同一份，正本 `knowledge/ledger.json`）。" % fid,
         "来源：`extracted` 是源码里明写的（注解、字面量），`inferred` 是沿调用边推得的；深度是最浅第几层够到，"
         "到了 `call_depth` 的那些再深的链路看不到。",
         "**先照它写第 3、10、11 节，再读代码补它没有的**；哪条核过不成立，在那一节写明理由。调用边是启发式的，没列到的不等于没有。", ""]
    edges = cut["edges"]
    if not edges:
        L += ["台账里这个功能没有依赖边：入口沿调用边没走到契约、表、主题、缓存。写「不涉及」之前照「接下来」的办法找过。", ""]
        return L
    nodes = cut["nodes"]

    def tick(s, cap=None):
        s = " ".join(str(s).split()).replace("|", "\\|").replace("`", "'")
        return "`%s`" % (s if cap is None or len(s) <= cap else s[:cap - 1] + "…")

    def order(e):
        return (REL_ORDER.index(e["rel"]) if e["rel"] in REL_ORDER else 99, nodes.get(e["to"], {}).get("name") or e["to"], e["to"])

    by_rel = {}
    for e in sorted(edges, key=order):
        by_rel.setdefault(e["rel"], []).append(e)
    shown = 0
    for rel in sorted(by_rel, key=lambda r: REL_ORDER.index(r) if r in REL_ORDER else 99):
        if shown >= LEDGER_ROWS:            # 到了上限就不再发节头：光有「### 读表（15）」、下面一行都没有，读的人会当成没有依赖
            break
        es = by_rel[rel]
        L += ["### %s（%d）" % (REL_NAMES.get(rel, rel), len(es)), ""]
        for e in es:
            if shown >= LEDGER_ROWS:
                break
            shown += 1
            n = nodes.get(e["to"], {})
            obj = tick(n.get("name") or e["to"])
            if isinstance(n.get("trigger"), str) and n["trigger"]:
                obj += "（%s）" % tick(n["trigger"], 80)
            how = " ｜ ".join(x for x in (e.get("provenance"), "第 %s 层够到" % e["depth"] if "depth" in e else "") if x)
            ev = e.get("evidence") or []
            where = "%s:L%s-L%s" % (tick(ev[0][0])[1:-1], ev[0][1], ev[0][2]) if ev and len(ev[0]) >= 3 else "—"
            L.append("- %s ｜ %s ｜ `%s`" % (obj, how or "—", where))
        L.append("")
    if len(edges) > shown:
        L += ["（只列了前 %d 条，另有 %d 条：`kw.py ledger --feature %s` 看全部）" % (shown, len(edges) - shown, fid), ""]
    provided = {e["to"] for e in edges if e["rel"] == "provides"}
    who = {}
    for e in doc["edges"]:
        if (isinstance(e, dict) and e.get("rel") == "consumes" and e.get("to") in provided
                and e.get("from") != "feature:" + fid):     # 手改坏的边（字符串、null）逐项跳过，不 AttributeError
            f = str(e.get("from") or "")
            who.setdefault(e["to"], []).append(f[len("feature:"):] if f.startswith("feature:") else f)   # 手改掉前缀的照原样给，不切成半截
    if who:
        feats = doc.get("features", {})
        L += ["", "### 谁调了本功能提供的契约", "", "按契约调进来的（沿调用边推得的；前端经 HTTP 调进来的看上面「上游调用点」）：", ""]
        for mid in sorted(who):
            names = sorted({_plain(feats.get(f, {}).get("title")) or f for f in who[mid]})
            L.append("- `%s`：%s%s" % (nodes.get(mid, {}).get("name") or mid, "、".join(names[:6]),
                                       " 等 %d 个功能" % len(names) if len(names) > 6 else ""))
    L.append("")
    return L


def brief(root, files, cfg, graph, features, feat, problems, ws=None):
    """一个功能的 brief（Markdown，打到标准输出）。graph 必须非 None——cmd_cards 调用前已拦。"""
    ups = len(posixpath.dirname(feat["card"]).split("/"))     # 卡片目录到仓库根要上几层：数出来，不按启动目录解析
    # 登记表标题是自由文本（只验非空）：压掉换行、换走反引号，别让 agent 照抄的围栏块和 H1 被它弄坏
    title = _plain(feat["title"])
    known = known_tags(root)
    known_line = (("- 本仓库已有的标签（能沿用就沿用，别另造同义词）："
                   + "、".join(known[:KNOWN_CAP]) + (" …共 %d 个" % len(known) if len(known) > KNOWN_CAP else ""))
                  if known else "- 本仓库已有的标签：还没有别的卡带标签——你起的词是后来者沿用的参照")
    if ws and ws["vocab"]:
        known_line += "；工作区的词表（标签优先从这里挑，写规范名、不写别名）：" + "、".join(sorted(ws["vocab"])[:VOCAB_CAP]) + (
            " …共 %d 个" % len(ws["vocab"]) if len(ws["vocab"]) > VOCAB_CAP else "")
    did, how = (feat["domain"], "declared") if feat.get("domain") else (match_domain(ws, [e["file"] for _, e in feat["picked"]], feat["title"]) if ws else (None, ""))
    domain_line = ("- 业务域：%s（登记表里声明的）" % display_name(ws, did) if did and how == "declared" else
                   "- 业务域：%s（登记表没写 domain，这是按工作区的规则认的；认对了就把 `\"domain\": \"%s\"` 加进登记表这一项）" % (display_name(ws, did), did)
                   if did else "- 业务域：规则认不出，不写（想归域就把 `domain` 写进登记表这一项）") if ws else ""
    L = ["# 功能卡 brief：%s —— %s" % (feat["id"], title), "",
         "- 卡片落盘：`%s`" % feat["card"],
         "- 证据链接的相对前缀：卡片在 knowledge/cards/ 下，从卡片到仓库根是 `%s`、到 knowledge/ 根是 `%s`"
         % ("../" * (ups - 1) + "..", "../" * (ups - 2) + ".."),
         "- 卡片模板：%s（十一节骨架与写卡规矩，先读）" % (KW_HOME / "templates" / "card.md"),
         "- 开头的 front matter 照抄（连 --- 各一行，行首不缩进）；`tags` 行由你填：%s" % TAGS_RULE, "",
         "```",
         "---",
         "kind: feature_card",
         "card: %s" % feat["id"],
         "title: %s" % title,
         "tags: [〈主题词〉, 〈主题词〉]",
         "---",
         "```",
         known_line] + ([domain_line] if domain_line else []) + [
         "",
         "## 入口（%d 条）" % len(feat["picked"]), "",
         "| 入口 | 签名 | 现有说明 | 位置 |", "|---|---|---|---|"]
    labels = [e["handler"] or e["trigger"] for _, e in feat["picked"]]
    dup = {x for x in labels if labels.count(x) > 1}   # 两条入口共用一个 handler：入口列带上触发词，不然两行逐字相同分不清是两个端点
    for _, e in feat["picked"]:
        doc = ""
        if not e["handler"]:        # 文件型入口（迁移、proto）：按文件名归功能容易猜错，写卡的人得看见它是什么
            doc = head_note(root, e["file"])
        if e.get("handler_id") in graph.nodes:
            doc = first_para(node_doc(root, graph.nodes[e["handler_id"]]))
        label = e["handler"] or e["trigger"]
        if label in dup and e["trigger"] and e["trigger"] != label:
            label = "%s（%s）" % (label, e["trigger"])
        L.append("| %s | %s | %s | `%s:L%d` |" % (code(label),
                                                 code(e["signature"], 160) if e["signature"] else "—",
                                                 doc.replace("|", "\\|") or "—", e["file"], e["line"]))
    own = ({e["file"] for _, e in feat["picked"]}
           | {graph.nodes[e["handler_id"]].path for _, e in feat["picked"] if e["handler_id"] in graph.nodes})
           # 入口登记的文件（如路由表）与 handler 所在的文件都不算「上游调用点」：页面路由型入口别把自己组件的声明行当调用方
    names = [e["handler"].rsplit("::", 1)[-1] for _, e in feat["picked"]]
    scope = {p.split("/", 1)[0] for p in own if "/" in p} or None          # 入口所在的工程：名字只在它里面找
    # 只搜带前缀的路径（至少两段）：应用端路由的触发词只有方法路径（GET /select），太短，前端里到处都是
    routes = [m.group(1) for _, e in feat["picked"] for m in [re.search(r"\S+ (/[^ ]+)$", e["trigger"])]
              if m and m.group(1).count("/") >= 2]
    seeds = {}
    for _, e in feat["picked"]:
        if e["handler_id"] in graph.nodes:
            seeds.setdefault(e["handler"].rsplit("::", 1)[-1], []).append(e["handler_id"])
    up, more, tests = upstream(root, files, cfg, graph, names, own, scope=scope, routes=routes, seeds=seeds)
    if up:
        L += ["", "## 上游调用点", "",
              "入口名在%s的出处，括号里是所在函数；箭头后面是沿可信的调用边往上能到的调用方。"
              % ("这个功能所在的工程里" if scope else "全仓库里（入口在仓库根，圈不出更小的工程）"),
              "HTTP 入口的路径串另到前端文件里搜，沿调用边真正调到入口的文件不限工程（跨服务的调用方）。",
              "只是线索，以读到的代码为准。", ""]
        for name in sorted(up):
            L += ["### `%s`" % name, ""]
            if not up[name]:
                if name in routes and PLACE.search(name) and not searchable(prefix_of(name)):
                    L.append("- 占位符在路径开头，没有可搜的静态前缀，没搜——前端调用方自己按路由串找")
                elif name.startswith("/"):
                    L.append("- 前端文件里没有出现这个路径串")
                else:
                    L.append("- 别的%s文件里没有出现这个入口名" % ("非测试" if tests.get(name) else ""))
            peers = [r for r in routes if r != name and prefix_of(r) == prefix_of(name)] if name in routes else []
            if peers and up[name]:            # 没有命中就不用解释怎么分的
                L.append("- 这条与另外 %d 条路由共用静态前缀 `%s`：命中已按整条路由对过一遍，对得上整条的各归各；"
                         "拼接串（`'/user/' + id` 这类）对不上，几条都列，分不清是哪条" % (len(peers), prefix_of(name)))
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
            if name in more:
                L.append("- （同名文本命中只列了前面这些，另有 %d 处没列）" % more[name])
            by = tests.get(name, {})
            if by:
                shown = sorted(by)[:TEST_CAP]
                L.append("- 测试里另有 %d 处：%s%s" % (
                    sum(by.values()), "、".join("`%s`" % p for p in shown),
                    " 等 %d 个文件" % len(by) if len(by) > len(shown) else ""))
            L.append("")
    L += ["## 入口索引页", "", "逐入口的调用链、边界点、测试、契约都在那里，写卡时指向它们，不重复抄；"
          "「边界点」按名字认缓存、消息、远程客户端，是第 10、11 节的线索：", ""]
    L += ["- `%s`" % p for p in sorted({g["page"] for g, _ in feat["picked"]})]
    L += ledger_section(root, feat)
    shared = {}
    for f in features:
        if f["id"] != feat["id"]:
            for _, e in f["picked"]:
                shared.setdefault(e["id"], []).append(_plain(f["title"]))
    both = [(e["handler"] or e["trigger"], shared[e["id"]]) for _, e in feat["picked"] if e["id"] in shared]
    if both:
        L += ["", "## 与别的功能共用的入口", "", "本卡只讲这个功能里的用法，别的用法点到为止：", ""]
        L += ["- `%s`：%s" % (n, "、".join(t)) for n, t in both]
    # check_registry 专为这个功能算好的 wrong 直接用；dup 记的是裸 fid，按 id 点名——重复 id 时 --brief 只服务靠前的一条，得让人知道
    wrong = list(feat.get("wrong", ()))
    if feat["id"] in problems.get("dup", ()):
        wrong.append("功能 id 重复：--brief 只服务登记表里靠前的一条，另一条声明的入口不在上面")
    if feat["id"] in problems.get("bad_id", ()):
        wrong.append("功能 id 不合规（只能小写字母、数字、连字符）")
    if wrong:
        L += ["", "## 登记表里这个功能的错", ""] + ["- %s" % p for p in wrong]
    L += ["", "## 接下来", "",
          "1. 先核「依赖台账」：照它写第 3、10、11 节（调出 / 提供哪些契约、读写哪些表、收发哪些主题、用了哪些缓存），"
          "每条点开证据行看一眼；核过不成立的写明理由。",
          "2. 往下探索补台账没有的：入口 → 内核 / 服务 → 存储或网络，直到摸到表、文件、外部接口；调了哪些系统的什么接口、用了哪些中间件，"
          "两头都找（调出去的、被调进来的），记下来写第 10、11 节。",
          "3. 往上探索：上游调用点 → 界面或调用方，直到摸到用户从哪进来。",
          "4. 按卡片模板写卡，写到 `%s`。" % feat["card"],
          "5. 写完跑 `kw.py cards --repo .`：各节的标题照模板、证据链接要能解析，状态应是「待盖戳」。", ""]
    return "\n".join(L)
