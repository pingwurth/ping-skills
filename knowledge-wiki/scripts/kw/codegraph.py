"""CodeGraph 只读适配层。

索引的库表是 CodeGraph 的内部结构，对它的依赖全部集中在本模块；
结构不符时抛 IndexUnavailable，由调用方降级到兜底正则。"""

from __future__ import annotations

import json
import posixpath
import re
import sqlite3
from pathlib import Path

from .util import CLASS_KINDS, FUNC_KINDS, IndexUnavailable, KwError, file_lines


REQUIRED_COLUMNS = {
    "nodes": {"id", "kind", "name", "qualified_name", "file_path", "language", "start_line",
              "end_line", "signature", "docstring", "decorators"},
    "edges": {"source", "target", "kind"},
    "files": {"path", "language", "generated"},
    "unresolved_refs": {"from_node_id", "reference_name", "reference_kind"},
    "project_metadata": {"key", "value"},
}

# CodeGraph 给每条 calls 边的置信度（edges.metadata 里的 confidence）：到了这个数才算可信。
# 没到的是按名字猜的——多模块的仓库里同名方法成百上千（get、create、convertList），猜到别的模块的同名方法上是常态
STRONG = 0.9
# 只有 Java / Kotlin 的源文件会去核「被调方所在的类在本文件里提没提到」：它们用别的类必须导入或写全限定名，
# 别的语言有全局、隐式导入与各种动态写法，核不了
IMPORT_LANGS = ("java", "kotlin")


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
    # 不连索引的子类（自检的手写节点）没有这几样：给个空的兜底，连库的实例在 __init__ 里各建各的
    calls_weak = callers_weak = dispatch = {}
    root = None

    def __init__(self, conn, root=None):
        self.conn = conn
        self.root = root
        self.nodes = {}
        self.by_file = {}
        self.calls = {}           # 可信的 calls 边：进调用链
        self.callers = {}
        self.calls_weak = {}      # 按名字推断的：置信度不到 STRONG，或被调方所在的类在调用方文件里没出现过又隔着工程。不进调用链
        self.callers_weak = {}
        self.dispatch = {}        # 索引器合成的「接口方法 → 实现方法」（provenance = heuristic）：可信，调用链靠它从接口走到实现
        self.extends = {}
        self.route_ref = {}
        self.instantiates = {}
        self.files = {}
        self.meta = {}
        self._type_names = {}     # 文件 → 里面的类型名
        self._mentioned = {}      # (文件, 名字) → 这个文件里有没有出现这个名字
        self._used = {}           # 文件 → 它用得到的类型名（含祖先）
        self._anc = {}            # 类型 id → 祖先类型的名字
        self._by_name = self._pk = None   # 类型名 → 类型节点；包 → 包里的类型节点（第一次用到时建）
        self._proj = {}           # 顶层目录 → 这个工程里的类型及其祖先的名字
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
        have = {c[1] for c in cur.execute('pragma table_info("edges")')}
        extra = "".join(", " + c for c in ("metadata", "provenance") if c in have)   # 老版本的索引没有这两列
        q = ("select source, target, kind" + extra + " from edges where kind in ('calls','extends','implements','instantiates') "
             "or (kind = 'references' and source like 'route:%')")
        pending = []       # calls 边先攒着：判可信要看继承关系（导入的类型的祖先），得等 extends / implements 边都读完
        for row in cur.execute(q):
            s, t, k = row[0], row[1], row[2]
            if t not in self.nodes:
                continue
            if k == "references":                      # route→方法 的边：源是路由节点，可能没进 nodes
                if s in self.nodes:
                    self.route_ref[s] = t
                continue
            if s not in self.nodes:
                continue    # 源被过滤（import / 空路径）的边留在这里，消费者按图索骥就是裸 KeyError
            if k == "calls":
                pending.append((s, t, row[3] if len(row) > 3 else None, row[4] if len(row) > 4 else None))
            elif k == "instantiates":
                self.instantiates.setdefault(t, set()).add(s)
            elif k in ("extends", "implements"):
                self.extends.setdefault(s, []).append(t)
        for s, t, meta, prov in pending:
            if self._trusted(self.nodes[s], self.nodes[t], meta, prov):
                self.calls.setdefault(s, set()).add(t)
                self.callers.setdefault(t, set()).add(s)
            else:
                self.calls_weak.setdefault(s, set()).add(t)
                self.callers_weak.setdefault(t, set()).add(s)
        for path, lang, gen in cur.execute("select path, language, generated from files"):
            self.files[path] = (lang or "", bool(gen))
        for k, v in cur.execute("select key, value from project_metadata"):
            self.meta[k] = v

    def _trusted(self, s, t, meta, prov):
        """这条 calls 边（s、t 是两头的节点）进不进调用链。"""
        if prov == "heuristic":
            self.dispatch.setdefault(s.id, set()).add(t.id)
            return True                     # 索引器沿 extends / implements 合成的，不是按名字猜的；实现在别的文件里是常态
        try:
            m = json.loads(meta) if meta else {}
        except ValueError:
            m = {}
        conf = m.get("confidence") if isinstance(m, dict) else None
        return not (isinstance(conf, (int, float)) and conf < STRONG) and self._plausible(s, t)

    def _plausible(self, s, t):
        """被调方所在的类，在调用方的文件里讲不讲得通：同一个文件、同一个工程（顶层目录）里都讲得通；
        隔着工程就得在调用方的文件里提得到——导入的、同包的、自己声明的类型，连同它们各自的祖先（继承来的成员算）。
        读不了文件时一律当讲得通。"""
        if self.root is None or s.lang not in IMPORT_LANGS or s.path == t.path:
            return True
        if s.path.split("/", 1)[0] == t.path.split("/", 1)[0]:
            return True
        try:
            # 索引里没有类型节点时：Java 的类名就是文件名；Kotlin 的顶层函数导入的是函数名（import a.b.foo）
            cls = self.enclosing_class(t)
            names = self._names_of(t.path) or {posixpath.basename(t.path).rsplit(".", 1)[0]}
            if cls is None and t.lang == "kotlin":
                names = names | {t.name}
            if self._mentions(s.path, names):
                return True
            # 继承来的成员：被调方所在的类得是这个文件用得到的类型（导入的、同包的）的祖先，
            # 或者是同一个工程里任何一个类型的祖先——接收方的类型常常是从泛型里推出来的（mapper.selectList(...) 的元素），文件里没写过它的名字
            return cls is not None and (cls.name in self._uses(s.path)
                                       or cls.name in self._project_types(s.path.split("/", 1)[0]))
        except KwError:
            return True

    def _names_of(self, path):
        names = self._type_names.get(path)
        if names is None:
            names = self._type_names[path] = frozenset(n.name for n in self.by_file.get(path, ()) if n.kind in CLASS_KINDS)
        return names

    def _mentions(self, path, names):
        text, hit = None, self._mentioned
        for name in names:
            key = (path, name)
            if key not in hit:
                if text is None:
                    text = "\n".join(file_lines(self.root, path))
                hit[key] = re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(name), text) is not None
            if hit[key]:
                return True
        return False

    @staticmethod
    def _pkg_of(path):
        """Java / Kotlin 源文件的包（按目录算）：src/{main,test}/java/<包路径>/X.java。"""
        m = re.search(r"/(?:java|kotlin)/(.+)/[^/]+\.\w+$", path)
        return m.group(1) if m else ""

    def _ancestors(self, cls):
        """cls 的全部祖先类型（extends / implements，一路到顶）的名字。"""
        got = self._anc.get(cls.id)
        if got is None:
            names, stack, seen = set(), list(self.extends.get(cls.id, ())), {cls.id}
            while stack:
                p = self.nodes.get(stack.pop())
                if p is None or p.id in seen:
                    continue
                seen.add(p.id)
                names.add(p.name)
                stack.extend(self.extends.get(p.id, ()))
            got = self._anc[cls.id] = frozenset(names)
        return got

    def _class_index(self):
        """(类型名 → 类型节点, 包 → 包里的类型节点)。第一次用到时把索引里的类型节点扫一遍建起来。"""
        if self._by_name is None:
            by, pk = {}, {}
            for n in self.nodes.values():
                if n.kind in CLASS_KINDS:
                    by.setdefault(n.name, []).append(n)
                    pk.setdefault(self._pkg_of(n.path), []).append(n)
            self._by_name, self._pk = by, pk
        return self._by_name, self._pk

    def _uses(self, path):
        """path 这个文件用得到的类型名：导入的（普通、静态、通配）、同一个包里的、文件里声明的，连同它们各自的祖先。"""
        got = self._used.get(path)
        if got is None:
            by, pk = self._class_index()
            nodes = [n for n in self.by_file.get(path, ()) if n.kind in CLASS_KINDS]
            for m in re.finditer(r"^import\s+(static\s+)?([\w.]+)\s*;", "\n".join(file_lines(self.root, path)), re.M):
                parts = m.group(2).split(".")
                if parts[-1] == "*":                      # a.b.* 是包 a.b 里的类；static a.b.C.* 是类 C 的成员
                    nodes += pk.get("/".join(parts[:-1]), []) + (by.get(parts[-2], []) if len(parts) > 1 else [])
                elif m.group(1):                          # static a.b.C.member：导入的是 C 的成员
                    nodes += by.get(parts[-2], []) if len(parts) > 1 else []
                else:
                    nodes += by.get(parts[-1], []) + (by.get(parts[-2], []) if len(parts) > 1 else [])   # a.b.C 或嵌套类型 a.b.Outer.Inner
            mine = self._pkg_of(path)
            nodes += pk.get(mine, []) if mine else []     # 同一个包里的类型不用导入
            names = set()
            for n in nodes:
                names.add(n.name)
                names |= self._ancestors(n)
            got = self._used[path] = frozenset(names)
        return got

    def _project_types(self, top):
        """顶层目录 top 这个工程里的全部类型，连同它们各自的祖先的名字。"""
        got = self._proj.get(top)
        if got is None:
            by, _ = self._class_index()
            names = set()
            for lst in by.values():
                for n in lst:
                    if n.path.split("/", 1)[0] == top:
                        names.add(n.name)
                        names |= self._ancestors(n)
            got = self._proj[top] = frozenset(names)
        return got

    def callees(self, nid):
        """nid 指向的全部调用边，可信的与按名字推断的都在：找路由的处理函数这类宁多勿漏的地方用。"""
        sure = self.calls.get(nid, ())
        return list(sure) + [t for t in self.calls_weak.get(nid, ()) if t not in sure]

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
        """类的直接成员函数（不含嵌在别的函数里的，也不含嵌套类、匿名类里的——它们按行范围落在类里，却不是这个类的成员）。"""
        out = []
        for m in self.by_file.get(cls.path, ()):
            if m.kind not in FUNC_KINDS or not (cls.start <= m.start and m.end <= cls.end):
                continue
            inner = self.enclosing(m.path, m.start, FUNC_KINDS)
            if inner is m and self.enclosing_class(m) is cls:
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
        return Graph(conn, root)        # _load 的查询也在守护之内：codegraph sync 正写库时这里会是 database is locked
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
