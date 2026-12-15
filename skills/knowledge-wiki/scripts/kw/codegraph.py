"""CodeGraph 只读适配层。

索引的库表是 CodeGraph 的内部结构，对它的依赖全部集中在本模块；
结构不符时抛 IndexUnavailable，由调用方降级到兜底正则。"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from types import MappingProxyType

from .scan import decl_top
from .util import CLASS_KINDS, DEFAULT_IGNORE, FUNC_KINDS, READ_CAP, IndexUnavailable, KwError, cut_utf8, lang_of, matches, run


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
# 按事件名 / 回调名盲连的启发式边不算结构分派（会连到压缩第三方库里的同名函数）
_WEAK_SYNTH = frozenset({"callback", "event-emitter"})
_EMPTY = MappingProxyType({})


def _name_edge(name):
    """名字两侧的边界 → 正则。ASCII 名字只把 ASCII 标识符字符算作名字字符：Python3 的 \\w 含汉字，//调用UserService处理 的两侧环视会失配；
    名字本身带非 ASCII 字符的（中文标识符）仍按 \\w 算——不然它会在更长的汉字标识符里命中（获取用户 在 重新获取用户 里）。"""
    name = re.escape(name)
    return (r"(?<![A-Za-z0-9_$])%s(?![A-Za-z0-9_$])" if name.isascii() else r"\b%s\b") % name


# Java / Kotlin 导入语句：支持通配（a.b.* / static a.b.C.*）、Kotlin 无分号写法与 as 别名。
# 只认顶格的：缩进写的 import 多半在文本块、字符串里（说明文档的示例），不算导入
_IMPORT_RE = re.compile(r"^import\s+(static\s+)?([\w.]+(?:\.\*)?)(?:\s+as\s+\w+)?\s*(?:;|//|/\*|$)", re.M)


class N(object):
    """索引里的一个符号。"""
    __slots__ = ("id", "kind", "name", "qn", "path", "lang", "start", "end", "sig", "doc", "deco")

    @property
    def key(self):
        """仓库内可读的符号标识（补注的键）：路径::名称。"""
        return "%s::%s" % (self.path, self.name)

    @property
    def display(self):
        """给人看的名字：限定名带「外层::成员」（且外层不是文件路径，如 .vue）时取最后两段，否则取名字。"""
        parts = (self.qn or "").split("::")
        if len(parts) > 1 and "/" not in parts[-2]:      # .vue 组件的限定名是「文件路径::组件名」，不是「类::方法」
            return "::".join(parts[-2:])
        return self.name

    def has_doc(self):
        return bool(self.doc and self.doc.strip())


def _loose_pkg(loose_dir, pkg):
    """非标准目录布局（没有 java/ 或 kotlin/ 段）下包 pkg 里的类型：所在目录就是这条包路径（flat/com/b ↔ import com.b.*）。
    loose_dir 按文件的完整目录建键，直接拿包路径去查，只在目录恰好等于包路径时才命中。"""
    return [n for d, lst in loose_dir.items() if d == pkg or d.endswith("/" + pkg) for n in lst]


class Graph(object):
    # 不连索引的子类（自检的手写节点）用只读空表兜底，避免多个名字别名同一个可变 dict 互相污染
    calls = callers = calls_weak = callers_weak = extends = route_ref = instantiates = files = meta = _EMPTY
    file_hashes = file_mtimes = _EMPTY
    _decorates = _by_annot = _EMPTY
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
        self.extends = {}
        self.route_ref = {}
        self.instantiates = {}
        self.files = {}
        self.file_hashes = {}
        self.file_mtimes = {}
        self.meta = {}
        self._decorates = {}      # 节点 id → frozenset(注解简名)（合并 unresolved_refs 与 edges(decorates)）
        self._by_annot = {}       # 注解简名 → [节点]（按路径/行号/名字排好序）
        self._src = {}            # 路径 → 源文件文本（最多 READ_CAP 字节），读不了为 None
        self._src_lines = {}      # 路径 → 拆分后的行列表（仅 enclosing 跨装饰器回退时按需建）
        self._type_names = {}     # 文件 → 里面的类型名
        self._mentioned = {}      # (文件, 名字) → 这个文件里有没有出现这个名字
        self._used = {}           # 文件 → 它用得到的类型名（含祖先）
        self._anc = {}            # 类型 id → 祖先类型的名字
        self._by_name = self._pk = self._loose_dir = None   # 类型索引（第一次用到时建）
        self._proj = {}           # 顶层目录 → 这个工程里的类型及其祖先的名字
        self._has_meta = False    # edges 表有没有 metadata 列（老版本的索引没有：边上没有置信度可看）
        self._has_line = None     # edges 表有没有 line 列：用到时才查（None = 还没查）
        self._load()

    def _load(self):
        # 全部查询放在同一个只读事务里，避免 codegraph sync 并发提交时读出节点/边/文件撕开的状态
        started = not self.conn.in_transaction
        if started:
            self.conn.execute("BEGIN DEFERRED")
        try:
            cur = self.conn.cursor()
            q = ("select id, kind, name, qualified_name, file_path, language, start_line, "
                 "end_line, signature, docstring, decorators from nodes")
            for nid, kind, name, qn, path, lang, s, e, sig, doc, deco in cur.execute(q):
                if kind == "import" or not path:
                    continue
                n = N()
                n.id, n.kind, n.name, n.qn, n.path, n.lang = nid, kind, name or "", qn or "", path, lang or ""
                n.start, n.end = int(s or 0), int(e or 0)   # 节点行号畸形让 open_graph 的守护接住（整库降级）；边上的行号走 _line_no 逐条过滤
                n.sig, n.doc = sig or "", doc or ""
                n.deco = _parse_deco(deco)
                self.nodes[nid] = n
                self.by_file.setdefault(path, []).append(n)
            for lst in self.by_file.values():
                lst.sort(key=lambda n: (n.start, n.end, n.id))
            have = {c[1] for c in cur.execute('pragma table_info("edges")')}
            cols = [c for c in ("metadata", "provenance") if c in have]          # 老版本的索引可能没有这两列或只有其中一列
            extra = "".join(", " + c for c in cols)
            mi = 3 + cols.index("metadata") if "metadata" in cols else -1
            self._has_meta = mi >= 0
            pi = 3 + cols.index("provenance") if "provenance" in cols else -1
            q = ("select source, target, kind" + extra
                 + " from edges where kind in ('calls','extends','implements','instantiates','decorates') "
                 "or (kind = 'references' and source like 'route:%')")
            pending = []       # calls 边先攒着：判可信要看继承关系（导入的类型的祖先），得等 extends / implements 边都读完
            deco_by_node, by_annot = {}, {}
            for row in cur.execute(q):
                s, t, k = row[0], row[1], row[2]
                if k == "decorates":                   # 解析成功的仓库自定义注解落在 edges(decorates) 里，与 unresolved_refs 互补
                    if s in self.nodes:
                        raw_meta = row[mi] if mi >= 0 else None
                        ref = ""
                        if raw_meta:
                            try:
                                md = json.loads(raw_meta)
                            except ValueError:
                                md = None
                            if isinstance(md, dict) and isinstance(md.get("refName"), str):
                                ref = md["refName"]
                        if not ref and t in self.nodes:
                            ref = self.nodes[t].name
                        short = ref.rsplit(".", 1)[-1] if ref else ""
                        if short:
                            deco_by_node.setdefault(s, set()).add(short)
                            by_annot.setdefault(short, set()).add(s)
                    continue
                if t not in self.nodes:
                    continue
                if k == "references":                  # route→方法 的边：源是路由节点，可能没进 nodes
                    if s in self.nodes:
                        self.route_ref[s] = t
                    continue
                if s not in self.nodes:
                    continue    # 源被过滤（import / 空路径）的边留在这里，消费者按图索骥就是裸 KeyError
                if k == "calls":
                    pending.append((s, t, row[mi] if mi >= 0 else None, row[pi] if pi >= 0 else None))
                elif k == "instantiates":
                    self.instantiates.setdefault(t, set()).add(s)
                elif k in ("extends", "implements"):
                    lst = self.extends.setdefault(s, [])
                    if t not in lst:
                        lst.append(t)
            for nid, ref in cur.execute(
                    "select from_node_id, reference_name from unresolved_refs where reference_kind = 'decorates'"):
                if nid in self.nodes and ref:
                    short = ref.rsplit(".", 1)[-1]
                    if short:
                        deco_by_node.setdefault(nid, set()).add(short)
                        by_annot.setdefault(short, set()).add(nid)
            self._decorates = {nid: frozenset(s) for nid, s in deco_by_node.items()}
            self._by_annot = {name: sorted((self.nodes[nid] for nid in nids), key=lambda n: (n.path, n.start, n.name))
                              for name, nids in by_annot.items()}
            fcols = {c[1] for c in cur.execute('pragma table_info("files")')}
            fextra = [c for c in ("content_hash", "modified_at") if c in fcols]
            fq = "select path, language, generated" + "".join(", " + c for c in fextra) + " from files"
            hi = 3 + fextra.index("content_hash") if "content_hash" in fextra else -1
            ti = 3 + fextra.index("modified_at") if "modified_at" in fextra else -1
            for row in cur.execute(fq):
                path, lang, gen = row[0], row[1], row[2]
                self.files[path] = (lang or "", bool(gen))
                if hi >= 0 and isinstance(row[hi], str) and row[hi]:
                    self.file_hashes[path] = row[hi]
                if ti >= 0 and isinstance(row[ti], (int, float)):
                    self.file_mtimes[path] = float(row[ti])
            for k, v in cur.execute("select key, value from project_metadata"):
                self.meta[k] = v
        finally:
            if started and self.conn.in_transaction:
                self.conn.rollback()
        for s, t, meta, prov in pending:
            if self._trusted(self.nodes[s], self.nodes[t], meta, prov):
                self.calls.setdefault(s, set()).add(t)
                self.callers.setdefault(t, set()).add(s)
            else:
                self.calls_weak.setdefault(s, set()).add(t)
                self.callers_weak.setdefault(t, set()).add(s)

    def _trusted(self, s, t, meta, prov):
        """这条 calls 边（s、t 是两头的节点）进不进调用链。"""
        if t.kind == "route":               # 指向 route 伪节点的边（如 http-client）不是可调用符号，不进调用链
            return False
        # 老版本的索引没有 metadata 列：边上没有置信度可看。照老的规矩——讲得通就信，不然换上这版引擎，整个仓库的调用链一夜全空、退出码还是 0。
        # heuristic 的分派边不归这条管：调用方文件里从来不会出现实现类的名字，按「讲得通」判必被拒——那就全进了弱层；
        # 没有 metadata 也分不出按名盲连的（callback / event-emitter），只能都信
        if meta is None and not self._has_meta and prov != "heuristic":
            return self._plausible(s, t)
        try:
            m = json.loads(meta) if meta else {}
        except ValueError:
            m = {}
        m = m if isinstance(m, dict) else {}
        if prov == "heuristic":
            sb = m.get("synthesizedBy")
            if sb in _WEAK_SYNTH:
                return False                # 按事件名 / 回调名盲连的启发式边不算结构分派
            if sb == "vue-handler" and s.path != t.path:
                return False                # Vue 模板事件只该落到本文件的方法；跨文件多是 dialogVisible / emit 等全局撞名
            return True                     # 索引器合成的结构分派（interface-impl / 同文件 vue-handler / jsx-render / store / mybatis / spring-event）
        conf = m.get("confidence")
        return isinstance(conf, (int, float)) and not isinstance(conf, bool) and conf >= STRONG and self._plausible(s, t)

    def _source(self, path):
        """静默读源文件前 READ_CAP 字节（不发与本用途无关的「行号不准」告警）；读不了（删了、没权限）返回 None。"""
        if path not in self._src:
            try:
                with open(str(Path(self.root) / path), "rb") as fh:
                    data = fh.read(READ_CAP + 1)        # 多读的 1 字节交给 cut_utf8 判断超没超上限
            except OSError:
                self._src[path] = None
            else:
                # 与 read_text 同一个截断口径：刀口落在多字节字符中间时整只丢掉末尾字符，file_lines 与这里看到的最后一个字符一致
                self._src[path] = cut_utf8(data, READ_CAP).decode("utf-8", "replace")
        return self._src[path]

    def _plausible(self, s, t):
        """被调方所在的类，在调用方的文件里讲不讲得通：同一个文件、同一个工程（顶层目录）里都讲得通；
        隔着工程就得在调用方的文件里提得到——导入的、同包的、自己声明的类型，连同它们各自的祖先（继承来的成员算）。
        读不了调用方文件时一律当讲得通。"""
        if self.root is None or s.lang not in IMPORT_LANGS or s.path == t.path:
            return True
        if s.path.split("/", 1)[0] == t.path.split("/", 1)[0]:
            return True
        if self._source(s.path) is None:
            return True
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
                    text = self._source(path) or ""
                hit[key] = re.search(_name_edge(name), text) is not None
            if hit[key]:
                return True
        return False

    @staticmethod
    def _pkg_of(path):
        """Java / Kotlin 源文件的包（按目录算）：src/{main,test}/java/<包路径>/X.java → '包路径'；
        默认包（直接在 java/ 或 kotlin/ 下）返回 ''；不在 java/ 或 kotlin/ 源树下返回 None。"""
        m = re.search(r"(?:^|/)(?:java|kotlin)/(?:(.+)/)?[^/]+\.\w+$", path)
        return (m.group(1) or "") if m else None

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
        """(类型名 → 类型节点, 包 → 包里的类型节点, 非标准布局目录 → 类型节点)。第一次用到时把索引里的类型节点扫一遍建起来。"""
        if self._by_name is None:
            by, pk, loose = {}, {}, {}
            for n in self.nodes.values():
                if n.kind in CLASS_KINDS:
                    by.setdefault(n.name, []).append(n)
                    pkg = self._pkg_of(n.path)
                    if pkg is not None:
                        pk.setdefault(pkg, []).append(n)
                    elif n.lang in IMPORT_LANGS:
                        loose.setdefault(posixpath.dirname(n.path), []).append(n)
            self._by_name, self._pk, self._loose_dir = by, pk, loose
        return self._by_name, self._pk, self._loose_dir

    def _uses(self, path):
        """path 这个文件用得到的类型名：导入的（普通、静态、通配；含 Kotlin 无分号写法）、同一个包里的、文件里声明的，连同它们各自的祖先。"""
        got = self._used.get(path)
        if got is None:
            by, pk, loose_dir = self._class_index()

            def pick(pkg_parts, name):
                pkg = "/".join(pkg_parts)
                hit = [n for n in pk.get(pkg, ()) if n.name == name]
                if hit:
                    return hit
                # 非标准目录布局（没有 java/ 或 kotlin/ 段，如平铺测试仓 b/Bean.java）：只在无包信息的同类语言节点里兜底，
                # 不拉进明确属于别的包的同名类（跨模块 Item 撞名）
                cand = [n for n in by.get(name, ()) if n.lang in IMPORT_LANGS and self._pkg_of(n.path) is None]
                if pkg and cand:
                    pre = pkg + "/"
                    exact = [n for n in cand if n.path.startswith(pre) or ("/" + pre) in n.path]
                    if exact:
                        return exact
                return cand

            nodes = [n for n in self.by_file.get(path, ()) if n.kind in CLASS_KINDS]
            for m in _IMPORT_RE.finditer(self._source(path) or ""):
                parts = m.group(2).split(".")
                if parts[-1] == "*":                      # a.b.* 是包 a.b 里的类；static a.b.C.* 是类 C 的成员
                    pkg = "/".join(parts[:-1])
                    nodes += pk.get(pkg, []) or _loose_pkg(loose_dir, pkg)
                    if len(parts) > 1:
                        nodes += pick(parts[:-2], parts[-2])
                elif m.group(1):                          # static a.b.C.member：导入的是 C 的成员
                    if len(parts) > 1:
                        nodes += pick(parts[:-2], parts[-2])
                else:
                    nodes += pick(parts[:-1], parts[-1])  # a.b.C
                    if len(parts) > 1:
                        nodes += pick(parts[:-2], parts[-2])  # 嵌套类型 a.b.Outer.Inner → Outer 及其祖先
            mine = self._pkg_of(path)
            if mine is not None:
                nodes += pk.get(mine, [])                 # 同一个包里的类型不用导入（含默认包 ""）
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
            by, _, _ = self._class_index()
            names = set()
            for lst in by.values():
                for n in lst:
                    if n.path.split("/", 1)[0] == top:
                        names.add(n.name)
                        names |= self._ancestors(n)
            got = self._proj[top] = frozenset(names)
        return got

    def is_generated(self, path):
        return self.files.get(path, ("", False))[1]

    def enclosing(self, path, line, kinds):
        best = None
        for n in self.by_file.get(path, ()):
            if n.kind in kinds and n.start <= line <= n.end:
                if best is None or (n.end - n.start) < (best.end - best.start):
                    best = n
        if best is None and self.root is not None:
            # 索引对 Python 等语言不把装饰器行算进函数跨度（Java 算）：紧邻下方的同类节点若其声明块覆盖该行，也算它
            src = self._source(path)
            if src is not None:
                lines = self._src_lines.get(path)
                if lines is None:
                    lines = self._src_lines[path] = src.split("\n")
                lang = lang_of(path) or ""
                for n in self.by_file.get(path, ()):
                    if n.kind in kinds and n.start > line:
                        # 节点自己也落在读进来的那一段之外（文件超过读入上限被截断）：截断的文本答不了它的声明块从哪开始，不猜
                        if n.start <= len(lines) and decl_top(lines, n, lang or n.lang) + 1 <= line:
                            return n
                        break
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
        funcs = [f for f in self.by_file.get(cls.path, ())
                 if f.kind in FUNC_KINDS and cls.start <= f.start and f.end <= cls.end]
        return [m for m in funcs if self.enclosing_class(m) is cls
                and not any(f is not m and f.start <= m.start and m.end <= f.end
                            and (f.start, f.end) != (m.start, m.end) for f in funcs)]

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

    def call_sites(self, src, dst):
        """可信 calls 边 src → dst 的调用处行号（升序去重）——台账拿它当证据：调用发生在哪一行。
        不连索引（自检的手写节点）、这条边不是可信边、老版本的索引没有 line 列，都给空列表。"""
        if self.conn is None or dst not in self.calls.get(src, ()):
            return []
        if self._has_line is None:
            try:
                self._has_line = "line" in {c[1] for c in self.conn.execute('pragma table_info("edges")')}
            except sqlite3.Error:               # sync 正写库、锁超过 busy timeout：与下面的 SELECT 同一条退路
                return []
        if not self._has_line:
            return []
        try:
            rows = self.conn.execute("select line from edges where kind = 'calls' and source = ? and target = ?",
                                     (src, dst)).fetchall()
        except sqlite3.Error:                   # codegraph sync 正写库：读不到就不给行号，调用方退到节点的行范围
            return []
        return sorted({_line_no(r[0]) for r in rows if r[0]} - {0})


def _split_top(s):
    """按顶层逗号切分（括号、方括号、花括号、引号里的逗号不切）。"""
    out, buf, depth, quote, i = [], [], 0, "", 0
    while i < len(s):
        c = s[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < len(s):
                i += 1
                buf.append(s[i])
            elif c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
            buf.append(c)
        elif c in "([{":
            depth += 1
            buf.append(c)
        elif c in ")]}":
            depth = max(0, depth - 1)
            buf.append(c)
        elif c == "," and depth == 0:
            item = "".join(buf).strip()
            if item:
                out.append(item)
            buf = []
        else:
            buf.append(c)
        i += 1
    item = "".join(buf).strip()
    if item:
        out.append(item)
    return out


def _parse_deco(raw):
    if not raw:
        return []
    try:
        v = json.loads(raw)
    except ValueError:
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            s = s[1:-1]
        return _split_top(s)
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(x) for x in v] if isinstance(v, list) else []


def _line_no(v):
    """边上的行号可能畸形（超长数字串经 SQLite 亲和成 REAL inf）：转不出给 0 由调用方过滤，不让 OverflowError/ValueError 漏成裸栈。"""
    try:
        return int(v or 0)
    except (ValueError, TypeError, OverflowError):
        return 0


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
    except IndexUnavailable:
        conn.close()
        raise
    except (sqlite3.Error, ValueError, TypeError, OverflowError) as e:
        conn.close()
        raise IndexUnavailable("读 CodeGraph 索引失败：%s" % e)


def annotated_nodes(graph, names):
    """按注解找符号：合并 unresolved_refs(decorates) 与解析成功的 edges(decorates)，名字按最后一段归一，返回 {简名: [节点]}。"""
    if graph is None:
        return {}
    out = {}
    for raw in names:
        if not raw:
            continue
        short = raw.rsplit(".", 1)[-1]
        lst = graph._by_annot.get(short)
        if lst:
            out[short] = list(lst)
    return out


def decorates_of(graph):
    """{节点 id: frozenset(注解简名)}：合并 unresolved_refs(decorates) 与 edges(decorates) 的反向表（Java 注解、Python 装饰器）。
    没有索引连接（自检的手写节点）时是空的。"""
    if graph is None:
        return {}
    return dict(graph._decorates)


def _added_since_index(root, graph, files, cfg):
    """找出索引建立后新增、尚未进 graph.files 的源文件。
    有 indexed_at_commit 时只看该提交之后新增/重命名与工作区新增的文件，避免把 CodeGraph 自身按规则跳过的存量文件（如 **/build/**）误报成过期。"""
    if not graph.files:
        return []
    indexed_exts = {
        "." + p.rsplit(".", 1)[-1].lower()
        for p in graph.files
        if "." in p.rsplit("/", 1)[-1] and lang_of(p)
    }
    if not indexed_exts:
        return []
    ignore = list((cfg or {}).get("ignore_globs", [])) + DEFAULT_IGNORE
    base_sha = graph.meta.get("indexed_at_commit", "")
    candidates = None
    if re.fullmatch(r"[0-9a-f]{7,40}", base_sha or ""):
        head = (run(["git", "-C", str(root), "rev-parse", "HEAD"]) or "").strip()
        if head:
            cands = set()
            broke = False       # git 出错（浅克隆 diff 不到基准提交、仓库太大超时）拿不到部分答案：空集会被当成「没有新增」，退回全量扫
            if head != base_sha:
                diff = run(["git", "-C", str(root), "diff", "--name-only", "-z", "--diff-filter=AR",
                            "%s..%s" % (base_sha, head)])
                if diff is None:
                    broke = True
                else:
                    cands.update(f for f in diff.split("\0") if f)
            # -z：路径原样输出、按 NUL 切——含空格/引号/非 ASCII 的文件名不被 C 转义加引号，尾随空格也不丢
            status = run(["git", "-C", str(root), "status", "--porcelain", "-z", "-uall"])
            if status is None:
                broke = True
            if status is not None:
                db = root / ".codegraph" / "codegraph.db"
                try:
                    db_mtime = db.stat().st_mtime
                except OSError:
                    db_mtime = None
                recs = status.split("\0")
                i = 0
                while i < len(recs):
                    ln = recs[i]
                    i += 1
                    if len(ln) <= 3:
                        continue
                    code, path = ln[:2], ln[3:]
                    if code[0] in "RC" or code[1] in "RC":
                        i += 1          # 重命名/复制记录后面还跟一条 NUL 分隔的原路径
                    cand = None
                    if code in ("??", "A ", "AM", " A"):
                        cand = path
                    elif code[0] == "R":
                        cand = path     # -z 里新路径就在本记录
                    if cand is None:
                        continue
                    # 索引落盘前就存在的未跟踪文件若不在 graph.files，说明是 CodeGraph 按自身规则跳过（如 **/build/**），不误报
                    if db_mtime is not None:
                        try:
                            if (root / cand).stat().st_mtime <= db_mtime:
                                continue
                        except OSError:
                            continue
                    cands.add(cand)
            candidates = None if broke else cands & set(files)   # broke 时按「拿不到提交信息」的老路子走全量，不把 git 的失败当成没有新增
    pool = candidates if candidates is not None else files
    added = []
    for f in pool:
        if f in graph.files or matches(f, ignore):
            continue
        tail = f.rsplit("/", 1)[-1]
        ext = "." + tail.rsplit(".", 1)[-1].lower() if "." in tail else ""
        if ext in indexed_exts and lang_of(f):
            added.append(f)
    return sorted(added)


def graph_staleness(root, graph, files, cfg=None):
    """比对 CodeGraph 索引与盘上源码：返回 {"gone": [...], "modified": [...], "added": [...], "state": str}。
    老/最小夹具库没有 content_hash 列时跳过 modified；没有 files 记录时跳过 added，不误报。"""
    root = Path(root)
    # git ls-files 仍列着「已删但未 git rm」的文件：磁盘上不存在的要从全集里去掉，不然它们不进 gone，
    # doctor 假报「索引与文件对得上」。读不了（权限）的不当已删——lstat 分得清 ENOENT 与别的 OSError
    repo_set = set()
    for f in files:
        try:
            os.lstat(str(root / f))
            repo_set.add(f)
        except FileNotFoundError:
            pass
        except OSError:
            repo_set.add(f)
    gone = sorted(({n.path for n in graph.nodes.values()} | set(graph.files)) - repo_set)
    modified = []
    for path, digest in sorted(graph.file_hashes.items()):
        if path not in repo_set:
            continue
        p = root / path
        try:
            st = p.stat()
        except OSError:
            continue
        mt = graph.file_mtimes.get(path)
        # mtime（毫秒）未变直接跳过读盘，变了再核 SHA-256，避免 git checkout / touch 误报
        if mt is not None and abs(st.st_mtime * 1000.0 - mt) < 1.0:
            continue
        try:
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
        except OSError:
            continue
        if h.hexdigest() != digest:
            modified.append(path)
    added = _added_since_index(root, graph, files, cfg)
    return {
        "gone": gone,
        "modified": modified,
        "added": added,
        "state": graph.meta.get("index_state", ""),
    }


def sync_graph(root):
    """同步本地 CodeGraph 索引：已有索引跑 codegraph sync，否则跑 codegraph init -y。返回 'sync' 或 'init'。"""
    if shutil.which("codegraph") is None:
        raise KwError("未安装 codegraph，无法执行 --sync：先安装 codegraph 或去掉 --sync")
    root = Path(root)
    has_db = (root / ".codegraph" / "codegraph.db").exists()
    cmd = ["codegraph", "sync", str(root)] if has_db else ["codegraph", "init", "-y", str(root)]
    verb = "sync" if has_db else "init"
    try:
        done = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise KwError("codegraph %s 执行失败：%s" % (verb, e))
    if done.returncode != 0:
        tail = (done.stdout or "").strip().splitlines()
        msg = tail[-1] if tail else "无输出"
        raise KwError("codegraph %s 失败（退出码 %d）：%s" % (verb, done.returncode, msg))
    return verb
