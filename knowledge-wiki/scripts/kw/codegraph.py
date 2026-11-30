"""CodeGraph 只读适配层。

索引的库表是 CodeGraph 的内部结构，对它的依赖全部集中在本模块；
结构不符时抛 IndexUnavailable，由调用方降级到兜底正则。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .util import CLASS_KINDS, FUNC_KINDS, IndexUnavailable


REQUIRED_COLUMNS = {
    "nodes": {"id", "kind", "name", "qualified_name", "file_path", "language", "start_line",
              "end_line", "signature", "docstring", "decorators"},
    "edges": {"source", "target", "kind"},
    "files": {"path", "language", "generated"},
    "unresolved_refs": {"from_node_id", "reference_name", "reference_kind"},
    "project_metadata": {"key", "value"},
}


class N(object):
    """索引里的一个符号。"""
    __slots__ = ("id", "kind", "name", "qn", "path", "lang", "start", "end", "sig", "doc", "deco")

    @property
    def key(self):
        """仓库内可读的符号标识（补注的键）：路径::名称。"""
        return "%s::%s" % (self.path, self.name)

    @property
    def display(self):
        """给人看的名字：Java 取「类::方法」，其它语言只有名字。"""
        parts = (self.qn or "").split("::")
        if len(parts) > 1 and "/" not in parts[-2]:      # .vue 组件的限定名是「文件路径::组件名」，不是「类::方法」
            return "::".join(parts[-2:])
        return self.name

    def where(self):
        return "%s:L%d-L%d" % (self.path, self.start, self.end)

    def has_doc(self):
        return bool(self.doc and self.doc.strip())


class Graph(object):
    def __init__(self, conn):
        self.conn = conn
        self.nodes = {}
        self.by_file = {}
        self.calls = {}
        self.callers = {}
        self.extends = {}
        self.route_ref = {}
        self.instantiates = {}
        self.files = {}
        self.meta = {}
        self._load()

    def _load(self):
        cur = self.conn.cursor()
        q = ("select id, kind, name, qualified_name, file_path, language, start_line, "
             "end_line, signature, docstring, decorators from nodes")
        for nid, kind, name, qn, path, lang, s, e, sig, doc, deco in cur.execute(q):
            if kind == "import" or not path:
                continue
            n = N()
            n.id, n.kind, n.name, n.qn, n.path, n.lang = nid, kind, name or "", qn or "", path, lang or ""
            n.start, n.end = int(s or 0), int(e or 0)
            n.sig, n.doc = sig or "", doc or ""
            n.deco = _parse_deco(deco)
            self.nodes[nid] = n
            self.by_file.setdefault(path, []).append(n)
        for lst in self.by_file.values():
            lst.sort(key=lambda n: (n.start, n.end, n.id))
        q = ("select source, target, kind from edges where kind in ('calls','extends','implements','instantiates') "
             "or (kind = 'references' and source like 'route:%')")
        for s, t, k in cur.execute(q):
            if t not in self.nodes:
                continue
            if k == "references":                      # route→方法 的边：源是路由节点，可能没进 nodes
                if s in self.nodes:
                    self.route_ref[s] = t
                continue
            if s not in self.nodes:
                continue    # 源被过滤（import / 空路径）的边留在这里，消费者按图索骥就是裸 KeyError
            if k == "calls":
                self.calls.setdefault(s, set()).add(t)
                self.callers.setdefault(t, set()).add(s)
            elif k == "instantiates":
                self.instantiates.setdefault(t, set()).add(s)
            elif k in ("extends", "implements"):
                self.extends.setdefault(s, []).append(t)
        for path, lang, gen in cur.execute("select path, language, generated from files"):
            self.files[path] = (lang or "", bool(gen))
        for k, v in cur.execute("select key, value from project_metadata"):
            self.meta[k] = v

    def is_generated(self, path):
        return self.files.get(path, ("", False))[1]

    def file_nodes(self, path):
        return self.by_file.get(path, [])

    def enclosing(self, path, line, kinds):
        best = None
        for n in self.by_file.get(path, ()):
            if n.kind in kinds and n.start <= line <= n.end:
                if best is None or (n.end - n.start) < (best.end - best.start):
                    best = n
        return best

    def enclosing_class(self, n):
        best = None
        for c in self.by_file.get(n.path, ()):
            if c.kind in CLASS_KINDS and c is not n and c.start <= n.start and n.end <= c.end:
                if best is None or (c.end - c.start) < (best.end - best.start):
                    best = c
        return best

    def members(self, cls):
        """类的直接成员函数（不含嵌在别的函数里的）。"""
        out = []
        for m in self.by_file.get(cls.path, ()):
            if m.kind not in FUNC_KINDS or not (cls.start <= m.start and m.end <= cls.end):
                continue
            inner = self.enclosing(m.path, m.start, FUNC_KINDS)
            if inner is m:
                out.append(m)
        return out

    def closure(self, seeds, depth):
        """沿 calls 边可达的符号 → {id: 最浅深度}。"""
        seen = {}
        frontier = list(seeds)
        d = 0
        while frontier and d < depth:
            d += 1
            nxt = []
            for nid in frontier:
                for t in self.calls.get(nid, ()):
                    if t not in seen and t not in seeds and t in self.nodes:
                        seen[t] = d
                        nxt.append(t)
            frontier = nxt
        return seen


def _parse_deco(raw):
    if not raw:
        return []
    try:
        v = json.loads(raw)
    except ValueError:
        v = [x.strip() for x in raw.strip("[]").split(",") if x.strip()]
    return [str(x) for x in v] if isinstance(v, list) else []


def open_graph(root):
    """只读打开 CodeGraph 索引；不可用或结构不符时抛 IndexUnavailable。"""
    db = (Path(root) / ".codegraph" / "codegraph.db").resolve()
    if not db.exists():
        raise IndexUnavailable("没有 .codegraph/codegraph.db：先运行 codegraph init -y <仓库>")
    try:
        conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=10)
    except sqlite3.Error as e:
        raise IndexUnavailable("打不开 CodeGraph 索引：%s" % e)
    try:
        cur = conn.cursor()
        tables = {r[0] for r in cur.execute(
            "select name from sqlite_master where type = 'table'")}
        for t, cols in REQUIRED_COLUMNS.items():
            if t not in tables:
                raise IndexUnavailable("CodeGraph 索引缺表 %s（版本不兼容，需兜底正则）" % t)
            have = {c[1] for c in cur.execute('pragma table_info("%s")' % t)}
            if not cols <= have:
                raise IndexUnavailable("CodeGraph 索引表 %s 缺列 %s（版本不兼容，需兜底正则）"
                                       % (t, sorted(cols - have)))
        return Graph(conn)              # _load 的查询也在守护之内：codegraph sync 正写库时这里会是 database is locked
    except sqlite3.Error as e:
        conn.close()
        raise IndexUnavailable("读 CodeGraph 索引失败：%s" % e)


def annotated_nodes(graph, names):
    """按注解找符号：Java/Kotlin 的注解在 unresolved_refs(decorates) 里，返回 {注解: [节点]}。"""
    out = {}
    names = list(names)
    if not names:
        return out
    q = ("select from_node_id, reference_name from unresolved_refs "
         "where reference_kind = 'decorates' and reference_name in (%s)" % ",".join("?" * len(names)))
    try:
        rows = list(graph.conn.execute(q, names))
    except sqlite3.Error:
        rows = []
    for nid, ref in rows:
        if nid in graph.nodes:
            out.setdefault(ref, []).append(graph.nodes[nid])
    for lst in out.values():
        lst.sort(key=lambda n: (n.path, n.start, n.name))
    return out


def decorates_of(graph):
    """{节点 id: {注解名}}：unresolved_refs(decorates) 的反向表（Java 的注解、Python 的装饰器），名字取最后一段。
    没有索引连接（自检的手写节点）或读不了时是空的。"""
    if graph is None or graph.conn is None:
        return {}
    try:
        rows = graph.conn.execute("select from_node_id, reference_name from unresolved_refs "
                                  "where reference_kind = 'decorates'").fetchall()
    except sqlite3.Error:
        return {}
    out = {}
    for nid, ref in rows:
        if ref:
            out.setdefault(nid, set()).add(ref.rsplit(".", 1)[-1])
    return out
