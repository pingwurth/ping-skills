"""入口索引页：每个入口组一页（目录叫 knowledge/entries/），事实全部来自索引与源码。"""

from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache

from .entries import usable
from .scan import node_doc, tag_of
from .stacks import open_context
from .util import (ENTRIES_DIR, ENTRIES_NAME, IndexUnavailable, KW_VERSION, KwError, TEST_GLOBS,
    call_depth, entry_groups, file_lines, matches, md_path, walk_tree, write_if_changed,)


BOUNDARIES = [
    ("持久化", r"(?i)(store|repositor|jdbc|sql|mapper|dao|migration|rusqlite)",
     r"(?i)/(persistence|db|storage|migrations?|repositories)/"),
    ("HTTP 客户端", r"(?i)(client|fetch|resttemplate|webclient|httpclient)", r"(?i)/(clients?|remote)/"),
    ("消息/事件", r"(?i)(outbox|publish|emit|enqueue|dispatch|notif)", r"(?i)/(outbox|messaging|kafka|pubsub)/"),
    ("IPC/契约", r"(?i)(grpc|stub|ipc)", r"(?i)/(ipc|grpc|proto)/"),      # contracts 是业务词（CRM 合同），不是 IPC 契约
    ("缓存", r"(?i)(redis|cache)", None),
    ("文件/系统", r"(?i)(^fs$|std::fs|readFile|writeFile|read_to_string)", None),
    ("日志", r"(?i)(^logs?\b|logger|logging|tracing|println|eprintln|console)", None),   # ^log 不带词边界会把 login、logic 都标成日志
]


def boundary_tags(node):
    """边界点：名字命中，或路径段命中。路径只看目录名，不看文件名。"""
    if node.path.endswith(".vue") and node.name in ("emit", "emits"):    # 组件向外发事件是日常写法，不是消息边界
        return []
    dirs = "/" + node.path.rsplit("/", 1)[0] + "/" if "/" in node.path else "/"
    return [label for label, nrx, prx in BOUNDARIES
            if re.search(nrx, node.name) or (prx and re.search(prx, dirs))]


def code(s, maxlen=100):
    s = " ".join(str(s).split()).replace("|", "\\|")
    return "`%s`" % (s if len(s) <= maxlen else s[:maxlen - 1] + "…")


def _link(page, target, text=None, line=None):
    base = page.rsplit("/", 1)[0]
    url = md_path(os.path.relpath(target, base))
    if line:
        url += "#L%d" % line
    t = text or target.rsplit("/", 1)[-1]
    return "[%s](%s)" % (t.replace("[", "\\[").replace("]", "\\]"), url)   # 文本侧也要转义：Next 的 app/[slug] 这类组名


# 一个文件是不是测试文件与入口无关：各索引页共用一份缓存（每页会被几千条调用边问到）
is_test = lru_cache(maxsize=None)(lambda path: matches(path, TEST_GLOBS))


def first_para(doc, maxlen=220):
    """文档注释的首段：去掉 javadoc 标记与 HTML，收起分隔线；纯分隔线视为没有说明。"""
    para = " ".join(doc.split("\n\n")[0].split())
    para = re.sub(r"\{@\w+\s+([^}]*)\}", r"\1", para)      # {@link X} → X
    para = re.sub(r"<[^>]+>", "", para)                     # 去掉 javadoc 的 HTML 标签
    m = re.search(r"\s@[A-Za-z]\w+", para)                  # 块标签（@param/@return…）：描述与标签之间没空行时也从这里截掉
    para = para[:m.start()] if m else para
    para = " ".join(re.sub(r"[\-─━=═_]{3,}", "—", para).split())
    # 中日韩字符一个顶两个：按字母数卡 6 个，短的中文说明（「订单页。」）会被整句滤掉。
    # 假名（0x3040–0x30FF）与谚文（0xAC00–0xD7AF）落在阈值之下，一并算 2
    wide = lambda ch: ord(ch) > 0x2E7F or 0x3040 <= ord(ch) <= 0x30FF or 0xAC00 <= ord(ch) <= 0xD7AF
    if sum(2 if wide(ch) else 1 for ch in re.sub(r"[\W_]+", "", para)) < 6:
        return ""
    return para if len(para) <= maxlen else para[:maxlen - 1] + "…"


def openapi_index(root, files):
    """(METHOD, /path) → [(文件, 行, operationId)]。只认最常见的缩进写法；认不出就不写。"""
    idx = {}
    for f in files:
        base = f.rsplit("/", 1)[-1]
        if not f.lower().endswith((".yaml", ".yml")):
            continue
        if not (re.search(r"(?i)(openapi|swagger)", base) or "/openapi/" in f.lower()):
            continue
        paths_indent = path_indent = None
        cur_path = cur_method = None
        for i, raw in enumerate(file_lines(root, f)):
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if paths_indent is None:
                if s == "paths:":
                    paths_indent = ind
                continue
            if ind <= paths_indent:
                paths_indent = cur_path = None
                if s == "paths:":
                    paths_indent = ind
                continue
            if cur_path is None or ind <= path_indent:
                m = re.match(r"(/[^:]*):\s*$", s)
                if m:
                    cur_path, path_indent, cur_method = m.group(1), ind, None   # 新路径开始：上一个路径的方法不能串过来
                else:
                    cur_path = None
                continue
            m = re.match(r"(get|post|put|delete|patch|options|head|trace):\s*$", s)
            if m:
                cur_method, child_indent = m.group(1).upper(), None
                continue
            if cur_method and child_indent is None:
                child_indent = ind      # 方法块第一个子键的缩进：operationId 只认这一层，requestBody/schema 里的同名属性不算
            m = re.match(r"operationId:\s*[\"']?([^\"'\s]+)", s)
            if m and cur_method and ind == child_indent:
                idx.setdefault((cur_method, cur_path.rstrip("/")), []).append((f, i + 1, m.group(1)))
    return idx


def proto_rpc_index(root, files):
    """(service, rpc) → [(文件, 行, proto 里声明的 rpc 原名)]。键按小写对齐。"""
    idx = {}
    for f in files:
        if not f.endswith(".proto"):
            continue
        svc = None
        for i, raw in enumerate(file_lines(root, f)):
            s = raw.split("//")[0].strip()
            m = re.match(r"service\s+(\w+)\s*\{", s)
            if m:
                svc = m.group(1)
                continue
            if svc:
                m = re.match(r"rpc\s+(\w+)\s*\(", s)
                if m:
                    # rpc 在 proto 里多是大驼峰，实现方法是小驼峰：键按小写对齐，值里留着原名给页面打印
                    idx.setdefault((svc, m.group(1).lower()), []).append((f, i + 1, m.group(1)))
                elif s == "}" and not raw[:1].isspace():
                    svc = None      # 只认顶格的 }：块式 rpc（带 option）自己的收尾是缩进的，不能把 service 关掉
    return idx


def _by_file(graph, ids, name_cap=6):
    by = {}
    for nid in ids:
        n = graph.nodes.get(nid)
        if n is not None:
            by.setdefault(n.path, []).append(n)
    for p in by:
        by[p].sort(key=lambda n: (n.start, n.name))
    rows = []
    for p in sorted(by):
        names = ["`%s`" % n.name for n in by[p][:name_cap]]
        more = len(by[p]) - len(names)
        rows.append((p, len(by[p]), names, more))
    return rows


def build_page(root, group, graph, cfg, ctx):
    es = group["entries"]
    page = group["page"]
    depth = call_depth(cfg)
    L = ["---", "kind: entry_group", "stack: %s" % json.dumps(group["stack"], ensure_ascii=False),
         "group: %s" % json.dumps(group["group"], ensure_ascii=False),
         "module: %s" % json.dumps(group["module"], ensure_ascii=False)]
    if group.get("tier"):
        L.append("tier: %s" % json.dumps(group["tier"], ensure_ascii=False))
    L += ["generated_by: kw %s" % KW_VERSION, "---", ""]
    # 类上的 @Tag 只在全组同一个类时出横幅：组里跨多个类时第一个类的分组对整组失真
    clss = {graph.enclosing_class(graph.nodes[e["handler_id"]]) for e in es
            if e["handler_id"] and e["handler_id"] in graph.nodes} - {None}
    cls = next(iter(clss)) if len(clss) == 1 else None
    tag = tag_of(root, cls) if cls is not None else ""
    L += ["# %s" % (group.get("title") or group["group_name"]), ""]
    if tag:          # 类上的 @Tag：芋道写「管理后台 - 用户」这类接口分组
        L += ["> 接口分组：%s" % tag, ""]
    L += ["> 自动生成（`kw.py pages`），勿手改；每条事实都带 `文件:行范围`。", ""]
    titled = any(e.get("title") for e in es)       # 路由自带的标题（meta.title）或路由名
    L += ["## 入口清单", "", "| 触发 | 标题 | 处理方法 | 位置 |" if titled else "| 触发 | 处理方法 | 位置 |",
          "|---|---|---|---|" if titled else "|---|---|---|"]
    for e in es:
        name = e["file"].rsplit("/", 1)[-1]
        # 索引过期时会指到已经不存在的文件：这里也不给链接（与调用链的过滤同口径）
        loc = (_link(page, e["file"], "%s:L%d" % (name, e["line"]), e["line"])
               if not ctx.get("files") or e["file"] in ctx["files"] else "%s:L%d" % (name, e["line"]))
        if e["container"]:
            sig = "%s（容器函数）" % code(e["handler"])
        elif e["handler"] and e["signature"]:
            sig = "%s（%s）" % (code(e["handler"]), code(e["signature"]))     # 名字在前、签名在括号里：光给签名的话 Go 页整列都是 (w http.ResponseWriter, …)
        else:
            sig = (code(e["handler"]) if e["handler"] else "") or (code(e["signature"]) if e["signature"] else "") or "—"
        L.append("| %s | %s |" % (" | ".join([code(e["trigger"])] + ([code(e["title"]) if e["title"] else ""] if titled else [])
                                          + [sig]), loc))
    docs = [e for e in es if e["has_doc"]]
    if docs:
        L += ["", "入口上的现有说明：", ""]
        seen = set()
        for e in docs:
            node = graph.nodes.get(e["handler_id"])
            if node is None:                # 索引重建过、节点 id 变了：这份说明不列（重跑 kw.py entries --write 跟上）
                continue
            if e["handler_id"] in seen:
                continue
            seen.add(e["handler_id"])
            para = first_para(node_doc(root, node))
            if para:
                L.append("- %s：%s" % (code(e["handler"] or e["trigger"]), para))

    seeds = sorted({e["handler_id"] for e in es if e["handler_id"]})
    reach = graph.closure(seeds, depth) if seeds else {}
    if ctx.get("files"):        # 索引过期时会指到已经不存在的文件：这些不去链接
        reach = {k: v for k, v in reach.items() if graph.nodes[k].path in ctx["files"]}
    live = (lambda ids: [i for i in ids if graph.nodes[i].path in ctx["files"]]) if ctx.get("files") else (lambda ids: ids)
    own_files = set(group["files"])
    loose = [(e, [q for q in e["imports"] if not ctx.get("files") or q in ctx["files"]])
             for e in es if not e["handler_id"] and e.get("imports")]
    loose = [(e, ims) for e, ims in loose if ims]
    if loose:        # 索引没解析出这个文件：没有调用链，至少给出按导入串找到的直接依赖
        L += ["", "## 直接依赖（索引没解析出处理函数，按导入串找的）", ""]
        for e, ims in loose:
            more = "（另 %d 个）" % (len(ims) - 20) if len(ims) > 20 else ""
            L.append("- %s：%s%s" % (code(e["trigger"]),
                     "、".join(_link(page, q, q.rsplit("/", 1)[-1]) for q in ims[:20]), more))
    if seeds:
        L += ["", "## 调用链", ""]
        conts = {e["handler"] for e in es if e["container"]}
        if conts:
            # 全组同一个容器函数才点名：跨多个容器时第一个的名字对整组失真
            who = code(next(iter(conts))) if len(conts) == 1 else "多个容器函数"
            L.append("入口落在容器函数 %s 体内（回调没有被索引）：调用链按文件级计算，是本文件全部入口的并集。" % who)
            L.append("")
        weak_shown = set()          # 「待核」里已经列出的文件：篇末的「另有 N 个」只该数没列出来的
        for e in es:
            if e["container"] or not e["handler_id"]:
                continue
            all_rows = _by_file(graph, live(graph.closure([e["handler_id"]], 1)), 6)
            rows = all_rows[:8]
            L.append("### %s → %s" % (code(e["trigger"]), code(e["handler"])))
            L.append("")
            if e["handler_id"] not in graph.nodes:
                L.append("- 索引重建过、节点 id 变了：重跑 kw.py entries --write 跟上")
            elif not rows:
                L.append("- 直接被调用方：索引里没有解析出调用")
            for p, cnt, names, more in rows:
                tag = "同文件" if p in own_files else _link(page, p, p.rsplit("/", 1)[-1])
                L.append("- %s：%s%s" % (tag, "、".join(names), "（另 %d 个）" % more if more > 0 else ""))
            if len(all_rows) > 8:
                L.append("- … 另 %d 个文件" % (len(all_rows) - 8))
            guessed = _by_file(graph, live(list(graph.calls_weak.get(e["handler_id"], ()))), 4)[:4]
            if guessed:      # 索引按名字连过来的同名方法：不混进上面的清单，单独点出来让人核
                weak_shown |= {p for p, _, _, _ in guessed}
                L.append("- 按名字推断、待核（置信度低，或被调方所在的类在本文件里没有出现）：")
                for p, cnt, names, more in guessed:
                    tag = "同文件" if p in own_files else _link(page, p, p.rsplit("/", 1)[-1])
                    L.append("  - %s：%s%s" % (tag, "、".join(names), "（另 %d 个）" % more if more > 0 else ""))
            L.append("")
        if any(e["container"] for e in es):
            rows = _by_file(graph, (nid for nid, d in reach.items() if d == 1), 6)[:10]
            L.append("容器的直接被调用方（L1）：")
            L.append("")
            for p, cnt, names, more in rows:
                tag = "同文件" if p in own_files else _link(page, p, p.rsplit("/", 1)[-1])
                L.append("- %s：%s%s" % (tag, "、".join(names), "（另 %d 个）" % more if more > 0 else ""))
            L.append("")
        if depth >= 2:      # call_depth 手改成 1 时不输出「L2–L1」的空壳标题
            deeper = {nid: d for nid, d in reach.items() if d >= 2}
            rows = _by_file(graph, deeper, 4)
            L.append("深层可达（L2–L%d，共 %d 个符号、%d 个文件）：" % (depth, len(deeper), len(rows)))
            L.append("")
            for p, cnt, names, more in rows[:60]:
                L.append("- %s：%d 个符号（%s%s）" % (_link(page, p, p.rsplit("/", 1)[-1]), cnt, "、".join(names),
                                                     "…" if more else ""))
            if len(rows) > 60:
                L.append("- … 另 %d 个文件" % (len(rows) - 60))
            loose_n = len({t for nid in list(reach) + seeds for t in graph.calls_weak.get(nid, ())
                           if graph.nodes[t].path not in weak_shown})   # 边的端点由加载层保证存在
            if loose_n:
                L.append("- 另有 %d 个按名字推断的符号没有列进来（入口直连的在各入口下面的「待核」，更深层符号上的没有展开）" % loose_n)
    else:
        L += ["", "## 调用链", ""]
        L.append("（%s 是文件/契约型入口，没有处理函数。）" % code(es[0]["kind"]) if not loose
                 else "（索引没解析出处理函数，没有调用链。）")

    pts = sorted({(t, n.path, n.name) for nid in reach for n in [graph.nodes[nid]] for t in boundary_tags(n)})
    if pts:
        L += ["", "## 边界点", "", "按名字与路径的模式识别，供走查时优先核对：", ""]
        for t, p, name in pts[:40]:
            L.append("- %s：%s %s" % (t, _link(page, p, p.rsplit("/", 1)[-1]), code(name)))
        if len(pts) > 40:
            L.append("- … 另 %d 处" % (len(pts) - 40))

    tests = {}
    top = sorted(own_files)[0].split("/", 1)[0] if own_files else ""
    near = [nid for nid in list(reach) + seeds if nid in graph.nodes and graph.nodes[nid].path in own_files]
    near += [t for nid in seeds for t in graph.calls.get(nid, ())      # 同一个工程里的直接被调方：只调了它的测试也算（service 的测试）
             if graph.nodes[t].path.split("/", 1)[0] == top and graph.nodes[t].path not in own_files]
    for nid in near:                 # 只算调到本文件代码（或同工程的直接被调方）的测试：公共符号（success、convertList）谁都用，
        for src in graph.callers.get(nid, ()):   # 按它们连过来的测试跟这一页无关；边的端点由加载层保证存在
            sp = graph.nodes[src].path
            if sp not in own_files and is_test(sp) and (not ctx.get("files") or sp in ctx["files"]):
                tests.setdefault(sp, set()).add(nid)
    for h in seeds:                      # 实例化了入口所在类的测试也算
        cls = graph.enclosing_class(graph.nodes[h]) if h in graph.nodes else None   # seeds 可能过期，这个守卫要留
        for src in graph.instantiates.get(cls.id, ()) if cls is not None else ():
            sp = graph.nodes[src].path
            if sp not in own_files and is_test(sp) and (not ctx.get("files") or sp in ctx["files"]):
                tests.setdefault(sp, set()).add(cls.id)
    if tests:
        L += ["", "## 测试", "", "调用边能到达上述符号的测试文件：", ""]
        trows = sorted(tests, key=lambda x: (-len(tests[x]), x))
        for p in trows[:15]:
            L.append("- %s（到达 %d 个符号）" % (_link(page, p, p.rsplit("/", 1)[-1]), len(tests[p])))
        if len(trows) > 15:
            L.append("- … 另 %d 个测试文件" % (len(trows) - 15))

    if ctx["openapi"] or ctx["proto"]:
        rows = []
        for e in es:
            m = re.match(r"([A-Z]+)\s+(\S+)$", e["trigger"])
            if m and (m.group(1), m.group(2).rstrip("/")) in ctx["openapi"]:
                for f, ln, op in ctx["openapi"][(m.group(1), m.group(2).rstrip("/"))]:
                    rows.append((e["trigger"], "OpenAPI `%s`" % op, _link(page, f, f.rsplit("/", 1)[-1], ln)))
            m = re.match(r"grpc\s+(\w+)\.(\w+)$", e["trigger"])
            if m and (m.group(1), m.group(2).lower()) in ctx["proto"]:
                for f, ln, rpc in ctx["proto"][(m.group(1), m.group(2).lower())]:
                    rows.append((e["trigger"], "proto `rpc %s`" % rpc, _link(page, f, f.rsplit("/", 1)[-1], ln)))
        if rows:
            L += ["", "## 契约", "", "| 入口 | 契约 | 位置 |", "|---|---|---|"]
            for a, b, c in rows:
                L.append("| %s | %s | %s |" % (code(a), b, c))

    callee_ids = sorted({gid for gid, info in ctx["by_handler"].items() if gid != group["id"] and any(
        h in reach for h in info["handler_ids"])})
    callees = [ctx["pages"][gid] for gid in callee_ids]
    here = group["group"].rsplit("/", 1)[0] + "/"      # 同模块的页按路径远近排：几百个 index.vue 里先给同一个业务域的
    siblings = sorted([c for c in ctx["pages"].values() if c["module"] == group["module"] and c["id"] != group["id"]],
                      key=lambda c: (-len(os.path.commonprefix([here, c["group"] + "/"])), c["group"]))
    if callees or siblings:
        L += ["", "## 关联页", ""]
        for c in callees[:30]:
            L.append("- 被它调用：%s" % _link(page, c["page"], c["group_name"]))
        if len(callees) > 30:
            L.append("- … 另 %d 页" % (len(callees) - 30))
        for c in siblings[:12]:
            t = c["title"]
            head, _, last = t.rpartition("/")    # 只从最后一段里去扩展名：目录名里的点（v2.0/orders）不是扩展名；根级模块同样去
            last = last.rsplit(".", 1)[0] if "." in last else last
            t = (head + "/" + last) if head else last
            L.append("- 同模块：%s" % _link(page, c["page"], t))
        # 不写「另有 N 页」：那个数随模块里页的增删而变，多一页整个模块的页都要跟着改写（大仓库里一次 300 多页）
    L.append("")
    return "\n".join(L)


def cmd_pages(args):
    root, files, cfg, registry, graph = open_context(args)
    prev = root / ENTRIES_NAME
    if not prev.exists():
        raise KwError("缺 %s：先运行 kw.py entries --write" % ENTRIES_NAME)
    groups = entry_groups(root)
    if graph is None:
        raise IndexUnavailable("没有可用的 CodeGraph 索引：索引页要靠它算调用链。先运行 codegraph init -y")
    cfiles = [f for f in files if usable(f, cfg, graph)]   # 契约索引过可用性闸：被忽略或生成的 spec 不再产重复的契约行
    # git --cached 里有、工作区已删（未提交的 rm）的文件不算在：页面不给这种路径出链接
    ctx = {"openapi": openapi_index(root, cfiles), "proto": proto_rpc_index(root, cfiles), "pages": {}, "by_handler": {},
           "files": {f for f in files if (root / f).exists()}}
    for g in groups:
        ctx["pages"][g["id"]] = g
        ctx["by_handler"][g["id"]] = {"handler_ids": {e["handler_id"] for e in g["entries"] if e["handler_id"]}}
    written = same = 0
    sizes = []
    want = set()
    # 索引页只写 knowledge/entries/ 之下：entries.json 里手改过的 page 不能让 --write 覆盖别的文件（AGENTS.md、卡片…）。先全查再写
    entries_dir = str((root / ENTRIES_DIR).resolve()) + os.sep
    outside = [g["page"] for g in groups if not str((root / g["page"]).resolve()).startswith(entries_dir)]
    if outside:
        raise KwError("索引页路径越出 %s：%s（%s 里的 page 被手改过，先运行 kw.py entries --write 重生成）" % (
            ENTRIES_DIR, "、".join(outside[:3]), ENTRIES_NAME))
    if not groups and args.write and (root / ENTRIES_DIR).exists():
        # 形状合法的空 groups 也会走到删除循环：那会把现有索引页全删掉还退出 0，这里拦下；
        # 读不了的子目录也拦：里面的页清点不到，不能当「没有」就动手删
        def _guard(rel):
            raise KwError("%s 里有读不了的目录（%s）：不删除现有索引页，修好权限再重跑" % (ENTRIES_DIR, rel))

        fs, _ = walk_tree(root / ENTRIES_DIR, on_denied=_guard)
        if any(p.suffix == ".md" for p in fs):
            # 合法的清空与手改坏的空表要分开：引擎刚写的 entries.json 带 index 扫描标记与当前版本号，
            # 删掉最后一个入口后 pages --write 要能照它清掉旧页；没有标记的空表仍拦下（先重跑 entries --write）
            try:
                raw = json.loads((root / ENTRIES_NAME).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                raw = {}
            legit = (isinstance(raw, dict) and raw.get("index") in ("codegraph", "regex-fallback")
                     and raw.get("kw_version") == KW_VERSION)
            if not legit:
                raise KwError("%s 里一个入口组都没有，不删除现有索引页；先运行 kw.py entries --write 重生成" % ENTRIES_NAME)
    rendered = []
    for g in groups:
        text = build_page(root, g, graph, cfg, ctx)
        sizes.append(text.count("\n"))
        want.add(g["page"])
        rendered.append(((root / g["page"]).resolve(), text))
    removed = []
    base = root / ENTRIES_DIR
    if args.write:
        # 先删旧页再写新页（与 template --write 同口径）：删不掉时一个新页都不写，且转成 KwError 不裸栈；
        # 读不了的子目录同样拦：rglob 会静默跳过它，里面的过期页永远删不到还退出 0
        if base.exists():
            try:
                def _denied(rel):
                    raise KwError("%s 里有读不了的目录（%s）：过期页清点不全，修好权限再重跑 kw.py pages --write" % (ENTRIES_DIR, rel))

                fs, _ = walk_tree(base, on_denied=_denied)
                for p in [x for x in fs if x.suffix == ".md"]:
                    rel = p.relative_to(root).as_posix()
                    if rel not in want:
                        p.unlink()
                        removed.append(rel)
            except OSError as e:
                raise KwError("%s 里的过期索引页删不掉（%s）：修好后重跑 kw.py pages --write" % (ENTRIES_DIR, e))
        for target, text in rendered:
            if write_if_changed(target, text) == "written":
                written += 1
            else:
                same += 1
        if base.exists():
            try:
                _, ds = walk_tree(base)
                for d in sorted(ds, key=lambda x: -len(str(x))):
                    if not any(d.iterdir()):
                        d.rmdir()
            except OSError as e:
                raise KwError("%s 里的空目录清不掉（%s）：修好后重跑 kw.py pages --write" % (ENTRIES_DIR, e))
    sizes.sort()
    med = sizes[len(sizes) // 2] if sizes else 0
    out = ["索引页 %d 页（%d–%d 行，中位 %d 行）；契约索引：OpenAPI %d 条、proto rpc %d 条"
           % (len(groups), sizes[0] if sizes else 0, sizes[-1] if sizes else 0, med,
              sum(len(v) for v in ctx["openapi"].values()), len(ctx["proto"]))]
    if args.write:
        out.append("落盘：新写/改写 %d，未变 %d，删除过期 %d" % (written, same, len(removed)))
        for r in removed[:20]:
            out.append("  - %s" % r)
    else:
        out.append("（未写文件；确认后加 --write）")
    sys.stdout.write("\n".join(out) + "\n")
    return 0
