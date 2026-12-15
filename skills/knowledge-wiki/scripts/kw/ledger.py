"""依赖台账（ABox）：功能与契约、表、主题、缓存、外部系统之间的依赖，由脚本从索引与源码 join 出来，零 LLM。

概念与关系在 ontology/core.json；每个栈怎么认这些东西写在 stacks/<栈>.json 的 facts 里（数据，不是代码）。
每条边带证据（文件 + 行段）与来源：extracted 是源码里明写的（注解、字面量），inferred 是从功能的入口沿调用边可达推出来的。
调用边是索引按名字与类型解析的，会有错边、漏边：台账是带证据的线索，写卡的人核过才算数；没列到的不等于没有。"""

from __future__ import annotations

import hashlib
import heapq
import json
import re
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .brief import PLACE, prefix_of, searchable, shape
from .cards import check_registry, load_registry, tier_ids
from .entries import JAVA_IMPORT_RX, constants, constant_value, member_triggers, usable
from .evidence import contract_service, ledger_of
from .ontology import REL_NAMES, REL_ORDER, entry_binding, load as load_ontology
from .roles import type_decls
from .routes import resolve_import
from .scan import annot_args, annot_block, lex, split_top_args
from .stacks import existing_config, load_registry as load_stacks, open_context
from .workspace import WHERE_FILE, display, domain_of, find as find_workspace, ident, load as load_workspace, repo_paths
from .util import (CONFIG_NAME, ENTRIES_NAME, FUNC_KINDS, KW_VERSION, LEDGER_MD, LEDGER_NAME, VAR_KINDS, KwError, call_depth,
                   entry_groups, file_lines, lang_of, md_path, module_of, stable_json, write_if_changed,)

EVIDENCE_CAP = 3        # 每条边最多带几处证据
ARGS_LINES = 20         # 一次调用的实参最多跨这么多行
UNRESOLVED = "unresolved:"
MODIFIERS = frozenset(("public", "private", "protected", "static", "final", "transient", "volatile"))
FEATURE = "feature:"
FEIGN_SOURCE = "feign"  # 入口索引里「按契约应答的入口」的 source 以它结尾（codegraph:feign）

TYPE_ORDER = ("system", "domain", "contract", "contract_method", "table", "topic", "cache", "external_system", "entry")
TYPE_NAMES = {"system": "系统", "domain": "业务域", "contract": "契约", "contract_method": "契约方法", "table": "数据表", "topic": "主题",
              "cache": "缓存", "external_system": "外部系统", "entry": "后端接口"}
WS_LEDGER = "workspace-ledger.json"
WS_LEDGER_MD = "workspace-ledger.md"
IMP_RE = re.compile(r"""import\s+([\s\S]{1,500}?)\s+from\s+['"]([^'"]+)['"]""")
EXP_RE = re.compile(r"""export\s+([\s\S]{1,500}?)\s+from\s+['"]([^'"]+)['"]""")   # barrel 的 re-export 也是可达边
BARE_IMP_RE = re.compile(r"""(?<![\w$])import\s+['"]([^'"]+)['"]""")              # 副作用 import "./x"：整文件可达
ROUTE_PATH_RE = re.compile(r"\S+ (/[^ ]+)$")


def _present(block, names):
    """声明块的注解文本里有没有这几个注解之一 → 命中的那个；没有返回 None。名字可以带包名（比对用简名）。"""
    text = " ".join(block)
    for name in names:
        if re.search(r"@\s*(?:[\w.]+\.)?%s\b" % re.escape(name.rsplit(".", 1)[-1]), text):
            return name
    return None


def _value(expr, consts, root, path, files=()):
    """注解参数、调用实参的表达式 → 值。字面量去引号；数组写法取第一个元素；常量表达式解一层（与契约路由同一套解法，
    给了 files 还认 static import 与 import 点到的类）；都不是（变量、方法调用、拼串）记成 unresolved:<表达式>——不猜。None、空串给 None。"""
    if expr is None:
        return None
    expr = " ".join(expr.split())
    if not expr or expr in ("{}", '""'):
        return None
    if expr.startswith("{"):
        m = re.match(r'^\{\s*"([^"]*)"', expr)
        if m:
            return m.group(1)
        # 常量数组 {Mq.A, Mq.B}：先按顶层逗号取第一个元素再递归解——把每个能解的常量拼起来会编出不存在的值
        body = expr[1:expr.rfind("}")] if expr.endswith("}") else expr[1:]
        first = split_top_args(body, lang_of(path) or "java") if body.strip() else []
        return _value(first[0], consts, root, path, files) if first else None
    if len(expr) >= 2 and expr[0] == expr[-1] and expr[0] in "\"'":
        return expr[1:-1].replace('\\"', '"')
    got = constant_value(expr, consts, root, path, files)
    if got:
        return got
    # 解不了的表达式当节点名的一部分：记号之间的空格收一收（topicProps.getName ( ) → topicProps.getName()），运算符两侧的留着
    return UNRESOLVED + re.sub(r"\s*([().,\[\]])\s*", r"\1", expr)


def _names_rx(names, call=False):
    r"""一组名字的正则：光认名字（预筛文件用），或认「名字.成员(」的调用处（call=True）。名字逐个转义、长的排前；
    左边界不用 \b——Java / JS 的标识符可以带 $（$http），\b 在 $ 前面永不成立，带 $ 的名字会被整段漏掉。
    没有名字时什么都不匹配（调用方据此跳过这个文件）。"""
    alt = "|".join(re.escape(n) for n in sorted(set(names), key=lambda n: (-len(n), n)) if n)
    if not alt:
        alt = "(?!)"
    return re.compile(r"(?<![\w$])(%s)\s*\.\s*(\w+)\s*\(" % alt if call else r"(?<![\w$])(?:%s)(?![\w$])" % alt)


def _ptypes(sig):
    """索引里的方法签名 → 参数类型列表：`String (@RequestParam("id") Long id, Map<String, Object> ext)` → ["Long", "Map<String,Object>"]。
    注解、final、参数名都去掉，接口上的方法与实现类里的方法才对得上。取不出来给 None。"""
    i = sig.find("(")
    if i < 0:
        return None
    depth, j = 0, i
    while j < len(sig):                              # 参数表 = 第一个括号到与它配对的那个
        depth += (sig[j] == "(") - (sig[j] == ")")
        if depth == 0:
            break
        j += 1
    parts, buf = [], []
    depth = 0
    for ch in sig[i + 1:j]:                          # 按顶层逗号切：注解的参数表、泛型里的逗号不算
        if ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(" ".join("".join(buf).split()))
            buf = []
            continue
        buf.append(ch)
    last = " ".join("".join(buf).split())
    if last or parts:
        parts.append(last)
    out = []
    for part in parts:
        while part.startswith("@"):                  # 开头的注解连同它的参数表去掉
            part = re.sub(r"^@\s*[\w.]+", "", part).lstrip()
            if part.startswith("("):
                k, d = 0, 0
                while k < len(part):
                    d += (part[k] == "(") - (part[k] == ")")
                    if d == 0:
                        break
                    k += 1
                part = part[k + 1:].lstrip()
        m = re.match(r"(.+?)\s+(\w+)$", re.sub(r"^final\s+", "", part))     # 最后一个词是参数名
        if not m:
            return None
        out.append(re.sub(r"\s*([<>,\[\]])\s*", r"\1", m.group(1)))
    return out


def _snake(name):
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _digest(rows):
    """一个功能的依赖切片的摘要：只看（关系, 对象），不看证据行号——上面加了几行代码不算依赖变了。"""
    return hashlib.sha256("\n".join("%s %s" % r for r in sorted(rows)).encode("utf-8")).hexdigest()[:16]


@lru_cache(maxsize=None)
def _call_rx(name):
    return re.compile(r"\.\s*%s\s*\(" % re.escape(name))


@lru_cache(maxsize=None)
def _bare_rx(name):
    return re.compile(r"(?<![\w.])%s\s*\(" % re.escape(name))


def _is_feign_entry(e):
    return e["kind"] == "http_route" and str(e.get("source", "")).endswith(FEIGN_SOURCE)


def _annot_line(lines, owner, name):
    """owner 的声明块里 @name 所在的行（找不到用 owner 的首行）：证据指到注解本身，比指到整个声明块好读。"""
    rx = re.compile(r"@\s*(?:[\w.]+\.)?%s\b" % re.escape(name))
    return next((k + 1 for k in range(owner.start - 1, min(owner.end, len(lines))) if rx.search(lines[k])), owner.start)


class _Ledger(object):
    def __init__(self, root, files, cfg, registry, graph):
        self.root, self.files, self.cfg, self.registry, self.graph = root, files, cfg, registry, graph
        self.consts = constants(root, files)
        self.core = load_ontology()
        self.nodes = {}            # 节点 id → 节点
        self.edges = {}            # (起点, 关系, 终点) → 边
        self.pending = {}          # 方法节点 id → [(关系, 节点 id, 证据)]：挂在方法上的事实，等功能的调用可达把它领走
        self.unresolved = set()
        self.mappers = {}          # 数据访问接口的简名 → [(模块, 接口路径, [表节点 id…], 写表的方法名前缀)…]（同名各记一份）
        self.cm_of = {}            # 契约接口成员的节点 id → 契约方法节点的 id
        self.by_base = {}          # (契约节点 id, 方法名) → [契约方法节点 id…]：同名重载
        self.member_of = {}        # 契约方法节点的 id → 契约接口成员的节点 id（对重载时看签名用）
        self.iface = {}            # 方法节点 id → 是不是接口里声明的（它的调用出去是分发，不多算一层）
        self.iface_members = {}    # 契约接口成员的节点 id → 契约节点的 id（带路由的、不带路由的都在）
        self.paths = []            # 抽过事实的代码文件（各栈的并集），给文本兜底用
        self.by_trigger = {}       # 契约方法的路由 → [契约方法节点 id…]
        self.systems = {}          # 模块 → [系统节点 id…]
        self.bindings = {}         # 入口种类 → 绑定（缓存）
        self.unbound = 0           # 不绑表的数据访问接口（框架的基接口、统计查询）
        self.dropped = 0           # 调用边对不上「.方法名(」被丢掉的有多少
        self.ordered = sorted(graph.nodes.values(), key=lambda n: (n.path, n.start, n.end, n.id))

    # ---------------------------------------------------------------- 节点与边的登记

    def node(self, nid, typ, name, evidence, **more):
        n = self.nodes.get(nid)
        if n is None:
            n = self.nodes[nid] = dict(id=nid, type=typ, name=name, evidence=list(evidence), provenance="extracted", **more)
        return n

    def edge(self, src, rel, dst, evidence, provenance, depth=None):
        key = (src, rel, dst)
        e = self.edges.get(key)
        if e is None:
            e = self.edges[key] = {"from": src, "rel": rel, "to": dst, "provenance": provenance, "evidence": []}
        for ev in evidence:
            if ev not in e["evidence"] and len(e["evidence"]) < EVIDENCE_CAP:
                e["evidence"].append(list(ev))
        if depth is not None and (rel in ("consumes", "reads", "writes", "fetches")):
            e["depth"] = min(depth, e.get("depth", depth))

    def _module(self, path):
        return module_of(path, self.cfg.get("modules", []))

    # ---------------------------------------------------------------- 各栈的识别配方

    def stack(self, st):
        facts, langs = st["facts"], set(st.get("languages", []))
        if not langs:
            return
        paths = [p for p in sorted(self.graph.by_file) if lang_of(p) in langs and usable(p, self.cfg, self.graph)]
        self.paths += paths
        self._contracts(facts, langs)
        self._tables(facts, langs, paths)
        self._named(facts, paths)
        self._called(facts, paths)

    def _contracts(self, facts, langs):
        """调用契约：带标记注解的接口（@FeignClient 的 XxxApi）与它带路由的方法。注解一律读源码——
        索引的注解表里没有 @FeignClient（带参数的多行注解）；路由沿用入口索引那套常量折叠，所以与服务端入口的触发词是同一个写法。
        不带路由的成员（辅助方法、自己拼请求的 default 方法）不发请求，不算契约方法。"""
        rule = facts.get("contract")
        if not rule:
            return
        for n in self.ordered:
            if n.kind != rule["on"] or n.lang not in langs or not usable(n.path, self.cfg, self.graph):
                continue
            hit = _present(annot_block(file_lines(self.root, n.path), n, n.lang), rule["annotations"])
            if not hit:
                continue
            args = annot_args(self.root, n, hit)
            cid = "contract:" + n.name
            prev = self.nodes.get(cid)
            if prev is not None and (prev.get("evidence") or [[None]])[0][0] != n.path:
                # 不同包里的两个同名契约：不能合并成一个节点（方法、提供方会互相串），后一个用限定名做 id
                cid = "contract:" + (n.qn or n.path + "::" + n.name)
            base = cid[len("contract:"):]
            self.node(cid, "contract", n.name, [n.path, n.start, n.end], module=self._module(n.path),
                      service=self._attr(args, rule.get("service"), n), url=self._attr(args, rule.get("url"), n))
            # 映射常写在契约的父接口上（XxxApi extends XxxCommonApi）：沿 extends 广度收祖先的带映射成员，
            # 近的声明优先（与入口索引 feign 臂同一口径）；只看直接成员会让这类契约一个方法都没有。
            # 契约方法归声明它的那个契约：祖先接口自己就是契约的（芋道的 XxxCommonApi 也带 @FeignClient）不再往下收——
            # 在子契约下再建一份，同一个方法就有了两个同路由的节点（提供方对不上、消费边归谁看处理顺序）
            triggers, members = {}, []
            queue, seen_if, taken = [n], {n.id}, set()
            while queue:
                a = queue.pop(0)
                ta = member_triggers(self.root, a, self.graph, self.consts)     # 按成员认：重载的方法路由各记各的
                ms = list(self.graph.members(a))
                for m in ms:
                    self.iface_members[m.id] = cid
                    if m.name not in taken and m.id in ta:
                        triggers[m.id] = ta[m.id]
                        members.append(m)
                taken |= {m.name for m in ms}
                for qid in self.graph.extends.get(a.id, ()):
                    if qid not in seen_if:
                        seen_if.add(qid)
                        q = self.graph.nodes.get(qid)
                        if (q is not None and q.kind == "interface" and q.lang in langs
                                and usable(q.path, self.cfg, self.graph)
                                and not _present(annot_block(file_lines(self.root, q.path), q, q.lang), rule["annotations"])):
                            queue.append(q)
            seen = Counter()
            for m in members:
                trig = triggers.get(m.id)
                if trig is None:
                    continue
                seen[m.name] += 1                       # 重载的方法同名：第二条起编号
                name = "%s.%s%s" % (base, m.name, "" if seen[m.name] == 1 else "#%d" % seen[m.name])
                mid = "contract_method:" + name
                self.node(mid, "contract_method", name, [m.path, m.start, m.end], contract=cid, trigger=trig)
                self.cm_of[m.id] = mid
                self.member_of[mid] = m.id
                self.by_base.setdefault((cid, m.name), []).append(mid)
                if " " in trig and trig.split(" ", 1)[1].startswith("/"):
                    self.by_trigger.setdefault(trig, []).append(mid)
                else:
                    self.unresolved.add("契约方法 %s 的路由没解出来（%s）" % (name, trig[:60]))

    def value(self, expr, path):
        """在文件 path 里解一个表达式 → 值（_value）；代码全集给了，import 点到的常量类就找得到。"""
        return _value(expr, self.consts, self.root, path, self.files)

    def _attr(self, args, key, n):
        """注解的一个属性 → 值（解不了的不记，进「没解出来的」）。"""
        if not key:
            return None
        got = self.value(args.get(key), n.path)
        if got is None or got.startswith(UNRESOLVED):
            if got:
                self.unresolved.add("%s 的 %s 没解出来（%s）" % (n.name, key, got[len(UNRESOLVED):][:60]))
            return None
        return got

    def _tables(self, facts, langs, paths):
        """数据访问接口 → 实体类（读声明头取泛型实参：type_decls 给的 supers 不带类型实参）→ 表名（实体上的注解，没有按 fallback）。
        绑好以后再扫一遍数据访问调用（_mapper_calls）。"""
        rule, trule = facts.get("persistence"), facts.get("table")
        if not rule or not trule:
            return
        base = re.compile(rule["extends"])
        prefixes = tuple(facts.get("write_prefixes", []))
        decls, by_name = {}, {}
        for n in self.ordered:
            if n.lang in langs and n.kind in ("class", "record", "struct"):
                by_name.setdefault(n.name, []).append(n)
        for n in self.ordered:
            if n.lang not in langs or n.kind != "interface" or not usable(n.path, self.cfg, self.graph):
                continue
            lines = file_lines(self.root, n.path)
            if n.path not in decls:
                decls[n.path] = {d["name"]: d for d in type_decls(lines)}
            d = decls[n.path].get(n.name)
            if not d or not any(base.search(s.split("<")[0]) for s in d["supers"]):
                continue
            ent = self._entity(lines, d["line"], rule["generic"])
            if not ent or (len(ent) <= 2 and ent.isupper()):
                self.unbound += 1        # 框架的基接口（BaseMapperX<T>）、不绑表的统计查询：没有实体，不是错
                continue
            cls = self._pick(by_name.get(ent, ()), n.path)
            tables = self._table_of(cls, trule) if cls is not None else []
            if not tables:
                self.unresolved.add("数据访问接口 %s 的实体 %s 没对上带表名的类（同名的有好几个、或仓库里没有这个类）" % (n.name, ent))
                continue
            entry = (self._module(n.path), n.path, tables, prefixes)
            lst = self.mappers.setdefault(n.name, [])
            if entry not in lst:        # 同名接口按模块各记一份：后遍历到的不能盖掉前一个（monorepo 里读写表会记错）
                lst.append(entry)
        self._mapper_calls(paths)

    def _mapper_for(self, name, path, imps):
        """调用处用的同名数据访问接口是哪一份：先按同模块，再按 import 点到的文件；还分不清就不猜（记进「没解出来的」）。"""
        cands = self.mappers[name]
        if len(cands) == 1:
            return cands[0][2], cands[0][3]
        hit = [c for c in cands if c[0] == self._module(path)]
        if len(hit) != 1:
            if path not in imps:
                imps[path] = JAVA_IMPORT_RX.findall("\n".join(file_lines(self.root, path)))
            hit = [c for c in cands
                   if any(f == c[1].rsplit(".", 1)[0].replace("/", ".")
                          or (f.endswith(".*") and c[1].rsplit(".", 1)[0].replace("/", ".").startswith(f[:-1]))
                          for f in imps[path])]
        if len(hit) == 1:
            return hit[0][2], hit[0][3]
        self.unresolved.add("数据访问接口 %s 有多份同名的，%s 里的调用分不清是哪份（用 import 点名或放进同一模块）" % (name, path))
        return None

    def _mapper_calls(self, paths):
        """数据访问调用：变量声明成绑了表的接口（`FooMapper fooMapper`）时，`fooMapper.insert(x)` 这一行就是对那张表的读写，
        按方法名前缀分读写。不走调用边：框架基接口（MyBatis-Plus 的 BaseMapper）里的方法仓库里没有节点，索引把它们按名字连到
        别的模块的同名方法上、置信度不到可信线；直接读调用处的文本更全，证据也就是这一行。"""
        if not self.mappers:
            return
        rx = _names_rx(self.mappers)
        imps = {}
        for path in paths:
            if not rx.search("\n".join(file_lines(self.root, path))):
                continue
            lines = file_lines(self.root, path)
            ns = sorted(self.graph.by_file.get(path, ()), key=lambda x: (x.start, x.end, x.id))
            typed = self._typed(ns, set(self.mappers))
            if not typed:
                continue
            call = _names_rx(typed, call=True)
            for n in ns:
                if n.kind not in FUNC_KINDS:
                    continue
                for i in range(n.start - 1, min(n.end, len(lines))):
                    for m in call.finditer(lines[i]):
                        got = self._mapper_for(typed[m.group(1)], path, imps)
                        if got is None:
                            continue
                        tables, prefixes = got
                        rel = "writes" if any(m.group(2).startswith(p) for p in prefixes) else "reads"
                        for tid in tables:
                            self.pending.setdefault(n.id, []).append((rel, tid, [path, i + 1, i + 1]))

    @staticmethod
    def _entity(lines, line1, k):
        """声明头里 extends 的第一个基类的第 k 个类型实参（`BaseMapperX<AdminUserDO>` → AdminUserDO）。"""
        head = " ".join(lines[line1 - 1:line1 - 1 + 12]).split("{", 1)[0]
        m = re.search(r"\bextends\b[^<{]*<([^<>]*)>", head)
        if not m:
            return None
        args = [a.strip() for a in m.group(1).split(",")]
        return args[k].rsplit(".", 1)[-1] if k < len(args) and args[k] else None

    @staticmethod
    def _pick(cands, path):
        """同名的实体类有好几个（不同包里各一个）：取与数据访问接口在同一棵目录树里最深的那个；并列就不猜。"""
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]

        def common(a, b):
            a, b = a.split("/"), b.split("/")
            k = 0
            while k < len(a) and k < len(b) and a[k] == b[k]:
                k += 1
            return k
        best = max(common(c.path, path) for c in cands)
        winners = [c for c in cands if common(c.path, path) == best]
        return winners[0] if len(winners) == 1 else None

    def _table_of(self, cls, trule):
        block = annot_block(file_lines(self.root, cls.path), cls, cls.lang)
        name = None
        hit = _present(block, trule["annotations"])
        if hit:
            args = annot_args(self.root, cls, hit)
            name = self.value(args.get(trule.get("value") or "0") or args.get("0") or args.get("value"), cls.path)
        if not name or name.startswith(UNRESOLVED):
            fb = trule.get("fallback", "snake_case")
            if fb == "snake_case":
                name = _snake(cls.name)
            elif fb == "class_name":
                name = cls.name
            else:
                self.unresolved.add("实体 %s 上没有表名注解、也没配 fallback" % cls.name)
                return []
        tid = "table:" + name
        self.node(tid, "table", name, [cls.path, cls.start, cls.end], entity=cls.name, module=self._module(cls.path))
        return [tid]

    def _named(self, facts, paths):
        """挂在注解上的事实（订阅的主题、用的缓存）：先按注解名把文件筛一遍，再只看这些文件里的方法。
        注解写在类上的（消息监听器类），类里每个方法都算。值是字面量就用，是常量引用解一层，都不是记成 unresolved:…。"""
        rules = facts.get("named") or []
        if not rules:
            return
        names = sorted({a for r in rules for a in r["annotations"]})
        rx = re.compile(r"@\s*(?:[\w.]+\.)?(?:%s)\b" % "|".join(re.escape(a) for a in names))
        for path in paths:
            if not rx.search("\n".join(file_lines(self.root, path))):
                continue
            lines = file_lines(self.root, path)
            for n in sorted(self.graph.by_file.get(path, ()), key=lambda x: (x.start, x.end, x.id)):
                if n.kind not in FUNC_KINDS:
                    continue
                block = annot_block(lines, n, n.lang)
                cls = self.graph.enclosing_class(n)
                cls_block = annot_block(lines, cls, cls.lang) if cls is not None else []
                for r in rules:
                    for ann, attr in sorted(r["annotations"].items()):
                        # 每条规则单独判 owner：方法块没有这条规则自己的注解就回退类级——
                        # 类上 @RocketMQMessageListener、方法上带 @CacheEvict 时，主题不能整条丢掉
                        if _present(block, [ann]):
                            owner = n
                        elif _present(cls_block, [ann]):
                            owner = cls
                        else:
                            continue
                        args = annot_args(self.root, owner, ann)
                        val = lambda k: self.value(args.get(k), path)     # noqa: E731
                        got = (val(attr) if attr else None) or val("0") or val("value")
                        if not got:
                            self.unresolved.add("%s 上的 @%s 没写出可用的值（参数：%s）"
                                                % (owner.name, ann, "、".join(sorted(args)) or "无"))
                            continue
                        nid = "%s:%s" % (r["concept"], self._known(got, "%s 上的 @%s" % (owner.name, ann)))
                        at = _annot_line(lines, owner, ann)
                        self.node(nid, r["concept"], got, [owner.path, owner.start, owner.end])
                        self.pending.setdefault(n.id, []).append((r["rel"], nid, [owner.path, at, at]))

    def _called(self, facts, paths):
        """挂在调用上的事实（发消息、调外部 HTTP 客户端）：接收者的类型是配方点的那几种（按字段声明认）、方法名对得上，
        值取第 arg 个实参（字面量去引号、常量引用解一层，解不了记成 unresolved:…）；arg 是 None 就只记「调了这一类客户端」。"""
        rules = facts.get("called") or []
        if not rules:
            return
        types = sorted({t for r in rules for t in r["types"]})
        rx = _names_rx(types)
        for path in paths:
            if not rx.search("\n".join(file_lines(self.root, path))):
                continue
            lines = file_lines(self.root, path)
            ns = sorted(self.graph.by_file.get(path, ()), key=lambda x: (x.start, x.end, x.id))
            typed = self._typed(ns, types)
            if not typed:
                continue
            call = _names_rx(typed, call=True)
            for n in ns:
                if n.kind not in FUNC_KINDS:
                    continue
                for i in range(n.start - 1, min(n.end, len(lines))):
                    for m in call.finditer(lines[i]):
                        typ = typed[m.group(1)]
                        for r in rules:
                            if typ not in r["types"] or (r["methods"] and m.group(2) not in r["methods"]):
                                continue
                            got = None
                            if r.get("arg") is not None:       # 实参是字面量、常量引用都走 _value：去引号、解一层；解不了记成 unresolved:…
                                arg = self._arg_value(lines, i, m.end() - 1, r["arg"], n.lang)
                                got = self._known(self.value(arg, path), "%s 里的 %s.%s(…)" % (n.name, typ, m.group(2)))
                            nid = "%s:%s" % (r["concept"], got or typ)
                            self.node(nid, r["concept"], got or typ, [path, i + 1, i + 1])
                            self.pending.setdefault(n.id, []).append((r["rel"], nid, [path, i + 1, i + 1]))

    def _known(self, got, where):
        """值解不出来（unresolved:…）的记进「没解出来的」，照原样返回——节点名带着 unresolved: 前缀，不猜。"""
        if got and got.startswith(UNRESOLVED):
            self.unresolved.add("%s 的值没解出来（%s）" % (where, got[len(UNRESOLVED):][:80]))
        return got

    @staticmethod
    def _typed(ns, types):
        """文件里的变量 → 类型（取索引的字段节点：签名是「类型 名字」），只要配方点的那几种类型。"""
        out = {}
        for f in ns:
            if f.kind not in VAR_KINDS or not f.sig or not f.name:
                continue
            parts = [p for p in f.sig.replace("<", " <").replace(">", "> ").split() if p not in MODIFIERS]
            if len(parts) >= 2 and parts[-1] == f.name:
                typ = parts[0].rsplit(".", 1)[-1]
                if typ in types:
                    out[f.name] = typ
        return out

    @staticmethod
    def _arg_value(lines, i, col, k, lang):
        """第 i 行第 col 列是个开括号：这次调用的第 k 个实参的表达式原文（最多跨 ARGS_LINES 行）。"""
        buf, depth, j = [], 0, i
        while j < len(lines) and j <= i + ARGS_LINES:
            seg = lines[j][col if j == i else 0:]
            buf.append(seg)
            depth += seg.count("(") - seg.count(")")
            if depth <= 0:
                break
            j += 1
        inner = "\n".join(buf)[1:]
        # 只扣掉本次调用的那一个右括号：在词法记号上找配平位置（字符串里的括号不算）。
        # rstrip(")") 会把实参自己的调用切坏、把同一行后面的别的调用也吞进来
        d, pos, cut = 0, 0, len(inner)
        for kind, tok in lex(inner, lang):
            if kind == "p":
                if tok in "([{":
                    d += 1
                elif tok in ")]}":
                    if d == 0:
                        cut = pos
                        break
                    d -= 1
            pos += len(tok)
        args = split_top_args(inner[:cut], lang)
        return args[k] if k < len(args) else None

    # ---------------------------------------------------------------- 系统与功能

    def systems_of_entries(self, groups):
        """系统 = 有启动类入口的（模块, 类）：入口种类绑到 system 的那些。"""
        for g in groups:
            for e in g["entries"]:
                kind = e["kind"]
                if kind not in self.bindings:
                    self.bindings[kind] = entry_binding(kind, self.registry, self.cfg)
                b = self.bindings[kind]
                if not b or b["concept"] != "system":
                    continue
                cls = e["file"].rsplit("/", 1)[-1].rsplit(".", 1)[0]       # 启动类是类级入口：类名取文件名（handler 的写法是「包名::类名」）
                sid = "system:%s/%s" % (g["module"], cls)
                self.node(sid, "system", cls, [e["file"], e["line"], e["end_line"]], module=g["module"])
                self.systems.setdefault(g["module"], [])
                if sid not in self.systems[g["module"]]:
                    self.systems[g["module"]].append(sid)

    def _provided_by(self, e):
        """按契约应答的入口 → 它应答的契约方法。入口的处理函数就是契约里的 default 方法时直接对上；是实现类里的方法时按入口的路由对，
        同名重载再按参数类型分（入口索引按方法名记路由：同名的方法拿到的是同一个，分不出重载）。"""
        hid = e.get("handler_id")
        if hid in self.cm_of:
            return [self.cm_of[hid]]
        cands = list(self.by_trigger.get(e["trigger"], ()))
        over = []
        for mid in cands:                     # 同名重载共用一个路由：这条入口应答的是哪一个，要看参数类型
            c = self.nodes[mid]
            over += self.by_base.get((c["contract"], c["name"].rsplit(".", 1)[1].split("#")[0]), ())
        h = self.graph.nodes.get(hid)
        want = _ptypes(h.sig) if h is not None and h.sig else None
        if len(over) > 1 and want is not None:
            hit = [m for m in over if _ptypes(self.graph.nodes[self.member_of[m]].sig or "") == want]
            if len(hit) == 1:
                return hit
            if len(hit) > 1:
                return hit                 # 同一个方法经父子 / 几个契约都能调到（普通父接口的映射被几个契约继承）：参数类型一样，不是重载歧义
            self.unresolved.add("入口 %s 应答的是「%s」的哪个重载对不上（入口的参数类型：%s）" % (
                e["handler"], cands[0][len("contract_method:"):].split("#")[0], "、".join(want) or "无"))
        return cands

    def providers(self, groups):
        """按契约应答的入口（source 以 feign 结尾）→ 契约方法的提供方。入口级的事实，不看这条入口归不归功能：
        登记表把「框架内部的 RPC 契约」放进 skip 的，提供方照样记在契约方法上。"""
        for g in groups:
            for e in g["entries"]:
                if not _is_feign_entry(e):
                    continue
                for mid in self._provided_by(e):
                    self.nodes[mid].setdefault("provider", {
                        "module": g["module"], "file": e["file"], "line": e["line"], "handler": e["handler"],
                        "systems": [self.nodes[s]["name"] for s in self._systems_of([g["module"]])]})

    def rollup(self, features, groups, depth, ws=None):
        """功能级的边：从功能的入口处理函数沿可信的调用边走 depth 层，撞到的契约方法、数据访问方法、
        挂着事实的方法都记到这个功能名下（inferred）；它自己的入口里按契约应答的是 provides（extracted）。"""
        G = self.graph
        self.systems_of_entries(groups)
        self.providers(groups)
        for feat in features:
            fid = FEATURE + feat["id"]
            seeds = {e["handler_id"] for _, e in feat["picked"] if e.get("handler_id") in G.nodes}
            near = self.reach(seeds, depth)
            own = set()
            for _, e in feat["picked"]:
                if _is_feign_entry(e):
                    mids = self._provided_by(e)
                    own.update(mids)
                    for mid in mids:
                        self.edge(fid, "provides", mid, [[e["file"], e["line"], e["end_line"]]], "extracted")
            for nid, d in sorted(near.items(), key=lambda kv: (kv[1], kv[0])):
                n = G.nodes[nid]
                for mid in (self._targets(nid) if d else ()):
                    if mid in own:                   # 入口自己就是契约方法、调的是本功能自己应答的契约：都不算调出
                        continue
                    ev = self._sites(near, nid, n.name)
                    if ev:
                        self.edge(fid, "consumes", mid, ev, "inferred", d)
                    else:
                        self.dropped += 1
                for r, tid, ev in self.pending.get(nid, ()):
                    # 注解、字面量挂在功能自己的入口上（第 0 层）才是 extracted；挂在沿调用边够到的方法上，归到这个功能名下是推出来的。
                    # 读写表连第 0 层也是 inferred：读还是写是按方法名前缀分的
                    self.edge(fid, r, tid, [ev], "inferred" if d or r in ("reads", "writes") else "extracted", d)
            for sid in self._systems_of({g["module"] for g, _ in feat["picked"]}):
                self.edge(fid, "part_of", sid, [self.nodes[sid]["evidence"]], "inferred")
            did, how = domain_of(ws, feat)      # 业务域：登记表声明的是 declared，按工作区规则认出来的是 inferred；归不了就不记这条边
            if did:
                self.node("domain:" + did, "domain", display(ws, did), [])
                self.edge(fid, "belongs_to", "domain:" + did, [], how)
        self.fetches(features, groups, depth, ws)

    def fetches(self, features, groups, depth, ws=None):
        """前端功能 → 后端 HTTP 入口（fetches）：从页面入口沿 ES import 走 depth 层（复用 routes.resolve_import），
        在到达的源码里按 brief.upstream 的三条路由串规矩（静态前缀、长串优先带右边界、同前缀按整条路由消歧）搜后端路由。
        跨仓库时也读工作区里别的仓库已提交的 entries.json，让独立前端仓库也能连到后端仓库的路由。"""
        ui_feats = []
        route_feats = {}

        def _ch(kind, reg, cfg=None):
            b = entry_binding(kind, reg, cfg)
            return (b["concept"], b.get("channel")) if b else (None, None)

        for feat in features:
            ui = []
            for _, e in feat["picked"]:
                ch = _ch(e["kind"], self.registry, self.cfg)
                if ch == ("entry", "ui"):
                    ui.append(e)
                elif ch == ("entry", "http"):
                    m = ROUTE_PATH_RE.search(e.get("trigger") or "")
                    if m and m.group(1).count("/") >= 2:
                        route_feats.setdefault(m.group(1), set()).add(feat["id"])
            if ui:
                ui_feats.append((feat, ui))
        if not ui_feats:
            return
        local_routes = set()
        for g in groups:
            for e in g["entries"]:
                if _ch(e["kind"], self.registry, self.cfg) == ("entry", "http"):
                    m = ROUTE_PATH_RE.search(e.get("trigger") or "")
                    if m and m.group(1).count("/") >= 2:
                        local_routes.add(m.group(1))
        remote_routes = {}
        if ws and ws["repos"]:
            all_reg = load_stacks()
            mine = str(Path(self.root).resolve())
            for rid, rpath in repo_paths(ws):
                if rpath == mine or not (Path(rpath) / ENTRIES_NAME).is_file():
                    continue
                try:
                    routes = _http_routes(rpath, entry_groups(rpath), all_reg)
                except KwError:
                    continue
                for r in routes:
                    remote_routes.setdefault(r, set()).add(rid)
        all_routes = sorted(local_routes | set(remote_routes))
        if not all_routes:
            return
        by_prefix = {}
        for r in all_routes:
            pre = prefix_of(r)
            if not PLACE.search(r) or searchable(pre):
                by_prefix.setdefault(pre, []).append(r)
        if not by_prefix:
            return
        pats = sorted(by_prefix, key=len, reverse=True)
        rrx = re.compile("|".join(re.escape(p) + ("" if p.endswith("/") else r"(?![\w/-])") for p in pats))
        shapes = {p: [(r, shape(r)) for r in rs] for p, rs in by_prefix.items() if len(rs) > 1}
        file_set = set(self.files)
        nodes_by_file = {}
        for n in self.graph.nodes.values():
            nodes_by_file.setdefault(n.path, []).append(n)
        imp_cache = {}

        def imports_of(src):
            if src in imp_cache:
                return imp_cache[src]
            text = "\n".join(file_lines(self.root, src))
            out = []

            def add(clause, spec):
                if clause.startswith("type "):
                    return
                tgt = resolve_import(spec, src, file_set, self.root)
                if not tgt:
                    return
                pairs = None
                if clause.startswith("{") and "}" in clause:
                    pairs = []
                    for part in clause[1:clause.index("}")].split(","):
                        part = part.strip()
                        if not part or part.startswith("type "):
                            continue
                        orig, _, local = part.partition(" as ")
                        orig, local = orig.strip(), (local.strip() or orig.strip())
                        if orig:
                            pairs.append((orig, local))
                elif "* as " in clause:
                    local = clause.split("* as ", 1)[1].strip().split()[0]
                    calls = sorted(set(re.findall(r"(?<![\w$])" + re.escape(local) + r"\.([A-Za-z_$][\w$]*)", text)))
                    pairs = [(c, c) for c in calls] if calls else None
                out.append((tgt, pairs))

            for m in IMP_RE.finditer(text):
                add(m.group(1).strip(), m.group(2).strip())
            for m in EXP_RE.finditer(text):       # barrel：export {x} from / export * from 把可达性传下去
                add(m.group(1).strip(), m.group(2).strip())
            for m in BARE_IMP_RE.finditer(text):  # 副作用 import：整文件可达
                add("", m.group(1).strip())
            imp_cache[src] = (text, out)
            return imp_cache[src]

        def ranges_for(tgt, pairs, caller_text):
            if pairs is None:
                return None
            ns = nodes_by_file.get(tgt, ())
            if not ns:
                return None
            spans = []
            for orig, local in pairs:
                fns = [n for n in ns if n.name == orig and n.kind in FUNC_KINDS]
                if fns:
                    spans += [(n.start, n.end) for n in fns]
                    continue
                objs = [n for n in ns if n.name == orig and (n.kind in VAR_KINDS or n.kind == "class")]
                if objs:
                    calls = set(re.findall(r"(?<![\w$])" + re.escape(local) + r"\.([A-Za-z_$][\w$]*)", caller_text))
                    sub = [n for n in ns if n.name in calls and n.kind in FUNC_KINDS
                           and any(c.start <= n.start and n.end <= c.end for c in objs)]
                    spans += [(n.start, n.end) for n in sub] if sub else [(c.start, c.end) for c in objs]
            return spans or None

        for feat, ui in ui_feats:
            fid = FEATURE + feat["id"]
            visited, front, expanded = {}, [], {}        # expanded：整文件展开过的深度——更浅再到要重展，后继的深度才跟着变浅
            for e in ui:
                ep = e["handler"] if e.get("handler") in file_set else e["file"]
                if ep in file_set and ep not in visited:
                    visited[ep] = (0, None)
                    front.append((ep, 0))
            while front:
                cur, d = front.pop(0)
                if d >= depth:
                    continue
                if expanded.get(cur, depth + 1) <= d:
                    continue
                expanded[cur] = d
                text, imps = imports_of(cur)
                for tgt, pairs in imps:
                    sp = ranges_for(tgt, pairs, text)
                    prev = visited.get(tgt)
                    if prev is None:
                        visited[tgt] = (d + 1, sp)
                    else:
                        pd, psp = prev
                        # 具名导入只拿到几个函数（spans），整文件导入（sp 为空）把它拓宽成整个文件：拓宽了就要接着走它的 import。
                        # 深度变浅也一样要重展——后继若只按更深的旧深度展开过，浅链够得到的文件会被漏掉
                        merged = None if (psp is None or sp is None) else (psp + sp)
                        visited[tgt] = (min(pd, d + 1), merged)
                    nd, nsp = visited[tgt]
                    if nsp is None and expanded.get(tgt, depth + 1) > nd:
                        front.append((tgt, nd))
            hits = {}
            for fp, (d, spans) in sorted(visited.items()):
                for ln, line in enumerate(file_lines(self.root, fp), 1):
                    if spans is not None and not any(a <= ln <= b for a, b in spans):
                        continue
                    if line.lstrip().startswith(("//", "/*", "*")):
                        continue
                    for pre in sorted(set(rrx.findall(line))):
                        rs = by_prefix[pre]
                        if len(rs) > 1:
                            norm = re.sub(r"\$\{[^}]*\}", "X", line)
                            best = {}       # 按匹配位置消歧：同一处调用取最长，一行里两处调用各归各的路由
                            for r, rx in shapes[pre]:
                                for m in rx.finditer(norm):
                                    st, mlen = m.start(), len(m.group(0))
                                    if st not in best or mlen > best[st][0]:
                                        best[st] = (mlen, r)
                            if best:
                                rs = sorted({r for _, r in best.values()})
                        for r in rs:
                            cand = (d, fp, ln)
                            if r not in hits or cand < hits[r]:
                                hits[r] = cand
            for r, (d, fp, ln) in sorted(hits.items()):
                nid = "entry:" + r
                extra = {"channel": "http"}
                if route_feats.get(r):
                    extra["features"] = sorted(route_feats[r])
                if r not in local_routes and r in remote_routes:
                    extra["elsewhere"] = sorted(remote_routes[r])
                self.node(nid, "entry", r, [], **extra)
                self.edge(fid, "fetches", nid, [[fp, ln, ln]], "inferred", d)

    def reach(self, seeds, depth):
        """功能的入口处理函数沿可信调用边可达 → {节点: 最浅深度}，入口自己是 0。
        接口方法 → 实现类里的方法是同一处调用的分发，不多算一层：不然「走 3 层」实际上是 控制器 → 服务接口 → 实现，
        别的契约和表全挤在最外一层。"""
        G, near = self.graph, {s: 0 for s in seeds}
        queue = [(0, s) for s in sorted(seeds)]
        while queue:
            d, nid = heapq.heappop(queue)
            if d > near[nid]:
                continue
            step = 0 if self._in_iface(nid) else 1
            for t in G.calls.get(nid, ()):
                if d and nid in self.iface_members and t not in self.iface_members:
                    # 契约接口（@FeignClient 等）是跨进程边界：只允许走到同契约内的 default 转调，不再穿进服务端实现类——
                    # 不然调 FileApi 的下游服务会被算成直接写 infra_file 表，多系统写表规则全是假阳性
                    continue
                if t in near or t not in G.nodes or d + step > depth:
                    continue
                near[t] = d + step
                heapq.heappush(queue, (d + step, t))
        return near

    def _in_iface(self, nid):
        if nid not in self.iface:
            cls = self.graph.enclosing_class(self.graph.nodes[nid])
            self.iface[nid] = cls is not None and cls.kind == "interface"
        return self.iface[nid]

    def _targets(self, nid):
        """功能够到了契约接口的成员 nid → 记到功能名下的契约方法。带路由的成员就是它自己；不带路由的同名成员
        （`default String createFile(String c)` 转调带路由的 createFile）算到带路由的那个上——索引不连接口内部这种转调，
        外面调的是哪个重载，功能就是在调这个契约。"""
        if nid in self.cm_of:
            return [self.cm_of[nid]]
        cid = self.iface_members.get(nid)
        return self.by_base.get((cid, self.graph.nodes[nid].name), []) if cid else []

    def _site(self, caller, callee, name, bare=False):
        """caller 调 callee 的一处 → [[文件, 行, 行]]。行里必须是 `.方法名(`（bare 时不带接收者也认）才算：索引会把同类里不带接收者的
        调用（getRoleList(ids)）连到契约方法上，那样的边不要。老版本的索引没有 line 列，核不了，退到调用方节点的行范围。"""
        n = self.graph.nodes[caller]
        sites = self.graph.call_sites(caller, callee)
        if not sites:
            return [[n.path, n.start, n.end]]
        lines = file_lines(self.root, n.path)
        rx = _bare_rx(name) if bare else _call_rx(name)
        return [[n.path, ln, ln] for ln in sites if ln <= len(lines) and rx.search(lines[ln - 1])][:1]

    def _sites(self, near, nid, name):
        """直接调用方（在 near 里的）→ 调用处的行（索引的 edges.line），最多 EVIDENCE_CAP 处。一处都对不上给空列表，调用方据此丢掉这条边。
        调用方就是契约接口自己时走 _via_iface。"""
        G = self.graph
        own = self.nodes[self.iface_members[nid]]["evidence"][0]
        out = []
        callers = sorted((c for c in G.callers.get(nid, ()) if c in near),
                         key=lambda c: (-near[c], G.nodes[c].path, G.nodes[c].start, c))
        for c in callers:
            if G.nodes[c].path == own:
                out += self._via_iface(near, c, nid, name, own, {c})
            else:
                out += self._site(c, nid, name)
            if len(out) >= EVIDENCE_CAP:
                break
        return out[:EVIDENCE_CAP]

    def _via_iface(self, near, c, callee, name, own, seen):
        """调用方 c 是契约接口自己：default 方法转调带路由的成员（`createFile(String)` → `createFile(…)` → 带路由的那个，可以转好几层），
        接口里不带接收者的调用是对的。→ [外面是谁调进来的那一行, 接口里转调的那几行…]；上面没人从功能这边调进来给 []。"""
        G = self.graph
        inner = self._site(c, callee, name, bare=True)
        if not inner:
            return []
        above = []
        for cc in sorted(G.callers.get(c, ())):
            if cc not in near:
                continue
            if G.nodes[cc].path == own:
                if cc not in seen:
                    above = self._via_iface(near, cc, c, G.nodes[c].name, own, seen | {cc})
            else:
                above = self._site(cc, c, G.nodes[c].name)
            if above:
                break
        return above + inner if above else []

    def _systems_of(self, modules):
        out = set()
        for m in modules:
            parts = m.split("/")
            for k in range(len(parts), 0, -1):
                hit = self.systems.get("/".join(parts[:k]))
                if hit:
                    out.update(hit)
                    break
        return sorted(out)

    # ---------------------------------------------------------------- 汇总

    def doc(self, depth, features):
        nodes = [self.nodes[k] for k in sorted(self.nodes)]
        edges = []
        for key in sorted(self.edges, key=lambda k: (k[1], k[0], k[2])):
            e = dict(self.edges[key])
            e["evidence"] = [list(ev) for ev in e["evidence"]]      # 保持登记的次序：头一处是人最该去看的那一行（不按路径重排）
            edges.append(e)
        feats = {f["id"]: {"title": f["title"], "digest": "", "systems": [], "domain": "", "edges": 0} for f in features}
        for e in edges:
            f = feats.get(e["from"][len(FEATURE):]) if e["from"].startswith(FEATURE) else None
            if f is None:
                continue
            f["edges"] += 1
            if e["rel"] == "part_of":
                f["systems"].append(self.nodes[e["to"]]["name"])
            elif e["rel"] == "belongs_to":
                f["domain"] = e["to"][len("domain:"):]     # 存域 id 不存显示名：显示名随工作区变，跨仓库归并会对不上
            if e["rel"] != "belongs_to":    # 摘要不含业务域归属：给仓库配工作区或归域不该让已盖戳的卡片过期
                f.setdefault("_rows", []).append((e["rel"], e["to"]))
        for f in feats.values():
            f["systems"] = sorted(set(f["systems"]))
            f["digest"] = _digest(f.pop("_rows", []))
        doc = {"kw_version": KW_VERSION, "ontology_version": self.core["version"], "call_depth": depth,
               "nodes": nodes, "edges": edges, "features": {k: feats[k] for k in sorted(feats)},
               "unresolved": sorted(self.unresolved)}
        doc["stats"] = self.stats(doc)
        return doc

    def stats(self, doc):
        types, rels = Counter(n["type"] for n in doc["nodes"]), Counter(e["rel"] for e in doc["edges"])
        feats = doc["features"]
        consumes = [e for e in doc["edges"] if e["rel"] == "consumes"]      # 「没有功能调到」只看调出：光有功能提供、没人调的也算
        called = {e["to"] for e in consumes}
        methods = [n for n in doc["nodes"] if n["type"] == "contract_method"]
        depth = {}                              # 关系 → Counter(边的深度)：每条边数一次，记着它最浅是第几层够到的
        for e in doc["edges"]:
            if "depth" in e:
                depth.setdefault(e["rel"], Counter())[e["depth"]] += 1
        unused, unlinked = self.unused(methods)
        return {"types": dict(types), "rels": dict(rels),
                "features": len(feats),
                "with_edges": sum(1 for f in feats.values() if f["edges"] - len(f["systems"]) - (1 if f["domain"] else 0) > 0),
                "consumers": len({e["from"] for e in consumes}),
                "table_users": len({e["from"] for e in doc["edges"] if e["rel"] in ("reads", "writes")}),
                "depth": {r: {str(d): n for d, n in sorted(c.items())} for r, c in sorted(depth.items())},
                "unconsumed": sorted(n["id"] for n in methods if n["id"] not in called),
                "unused": unused, "unlinked": unlinked,
                "no_provider": sorted(n["id"] for n in methods if "provider" not in n),
                "no_domain": sorted(fid for fid, f in feats.items() if not f["domain"]),
                "unbound_mappers": self.unbound, "dropped": self.dropped}

    def _used_outside(self, nid, own):
        """契约成员 nid 有没有「契约接口文件之外」的调用方（测试不算）。接口里自己的 default 方法转调它时
        （`createFile(String)` → … → 带路由的那个，可以转好几层），沿接口内部的调用往上走，走到一个有外面的人调的为止。"""
        def outside(c):
            return c in self.graph.nodes and self.graph.nodes[c].path != own and usable(self.graph.nodes[c].path, self.cfg, self.graph)
        stack, seen = [nid], {nid}
        while stack:
            for c in self.graph.callers.get(stack.pop(), ()):
                if outside(c):
                    return True
                if c in self.graph.nodes and self.graph.nodes[c].path == own and c not in seen:
                    seen.add(c)
                    stack.append(c)
        return False

    def unused(self, methods):
        """→ (unused, unlinked)，都按方法名算、重载合并（索引按名字连边；接口里不带路由的同名成员——default 方法——是外面调进来的入口，算在一起）。
        unused：全仓库代码全集（不含测试）没有一条调用边指向它、文本里也搜不到 `.方法名(` 的契约方法——比「没有功能调到」强得多的信号。
        unlinked：调用边一条都没有，文本里却有 `.方法名(`——索引没解析出来（同名的方法太多），不是没人用。
        调用边和文本匹配都是启发式的：unused 是「可能没人用」的线索，动手前自己再搜一遍。"""
        own, quiet = {}, {}
        for (cid, name), mids in sorted(self.by_base.items()):
            own[cid] = self.nodes[cid]["evidence"][0]
            members = [k for k, c in self.iface_members.items() if c == cid and self.graph.nodes[k].name == name]
            if not any(self._used_outside(k, own[cid]) for k in members):
                quiet[(cid, name)] = mids
        seen = self._text_hits([name for _, name in quiet], set(own.values()))
        return ([m for key, mids in sorted(quiet.items()) if key[1] not in seen for m in mids],
                [m for key, mids in sorted(quiet.items()) if key[1] in seen for m in mids])

    def _text_hits(self, names, own):
        """代码全集里（契约接口自己的文件除外）文本上是 `.方法名(` 的有哪些方法名 → set。"""
        if not names:
            return set()
        rx = re.compile(r"\.\s*(%s)\s*\(" % "|".join(re.escape(n) for n in sorted(names)))
        hit = set()
        for path in self.paths:
            if path not in own:
                hit.update(m.group(1) for m in rx.finditer("\n".join(file_lines(self.root, path))))
        return hit


def build(root, files, cfg, registry, graph, groups=None, ws=None):
    """→ 台账文档（nodes、edges、features、unresolved、stats）。groups 缺省读盘上的入口索引；refresh 预演给这一轮现扫的。
    ws：工作区（有的话）——业务域按它的规则认，本仓库没有提供方的契约到它清单里别的仓库找。"""
    led = _Ledger(root, files, cfg, registry, graph)
    groups = groups if groups is not None else entry_groups(root)
    for st in registry:
        if isinstance(st.get("facts"), dict):
            led.stack(st)
    reg = load_registry(root)
    features = check_registry(reg, groups, tier_ids(root), ws)[0] if reg is not None else []
    depth = call_depth(cfg)
    led.rollup(features, groups, depth, ws)
    doc = led.doc(depth, features)
    if ws is not None:
        doc["workspace"] = {"name": ws.get("name") or "", "domains": len(ws["domains"]), "repos": len(ws["repos"])}
        if ws["repos"]:
            cr = elsewhere(ws, root, doc)
            if cr["repos"]:
                doc["cross_repo"] = cr
    return doc


def elsewhere(ws, root, doc):
    """跨仓库：工作区清单里别的仓库**已提交的**台账（各仓库的 knowledge/ledger.json）里，哪个契约方法有提供方。
    本仓库没有提供方的那些，按路由串对过去，节点上记 `elsewhere: [仓库 id…]`——它们不进本仓库的边，
    只是告诉人和治理规则「这个契约不是没人提供，在别的仓库」。只读别人提交的 JSON，不开别人的索引。
    → {"repos": [看过的仓库 id…], "resolved": [契约方法节点 id…], "notes": [哪个仓库读不了…]}"""
    mine, provided, seen, notes = str(Path(root).resolve()), {}, [], []
    for rid, path in repo_paths(ws):
        if path == mine:
            continue
        seen.append(rid)
        od = ledger_of(path)
        if od is None:
            notes.append("%s 里没有可读的 %s（先在那个仓库跑 kw.py ledger --write 并提交）" % (rid, LEDGER_NAME))
            continue
        onodes = {n["id"]: n for n in od["nodes"] if isinstance(n, dict) and "id" in n}
        for n in od["nodes"]:
            if isinstance(n, dict) and n.get("type") == "contract_method" and n.get("trigger") and n.get("provider"):
                provided.setdefault(n["trigger"], []).append((rid, contract_service(onodes, n)))
    resolved = []
    my_nodes = {n["id"]: n for n in doc["nodes"] if isinstance(n, dict) and "id" in n}
    for n in doc["nodes"]:
        if n["type"] == "contract_method" and "provider" not in n and n.get("trigger") in provided:
            svc = contract_service(my_nodes, n)      # 对齐带上契约的 service：不同服务的同路径契约不互相认领
            rids = sorted({rid for rid, osvc in provided[n["trigger"]] if not svc or not osvc or svc == osvc})
            if rids:
                n["elsewhere"] = rids
                resolved.append(n["id"])
    return {"repos": sorted(seen), "resolved": sorted(resolved), "notes": sorted(notes)}


def previous(root):
    """上一份台账（ledger.json 的原文）：没有、读不了、形状坏了都当没有。→ {"keys": {(起点, 关系, 终点)}, "digests": {功能: 摘要}} 或 None"""
    doc = ledger_of(root)
    if doc is None:
        return None
    keys = {(e.get("from"), e.get("rel"), e.get("to")) for e in doc["edges"] if isinstance(e, dict)}
    digests = {k: v.get("digest") for k, v in doc["features"].items() if isinstance(v, dict)}
    return {"keys": keys, "digests": digests}


def delta(doc, prev):
    """这一轮相对上一份台账的变化：→ {"added": [...], "removed": [...], "changed": [功能 id…]}；上一份不存在给 None。"""
    if prev is None:
        return None
    now = {(e["from"], e["rel"], e["to"]) for e in doc["edges"]}
    added, removed = now - prev["keys"], prev["keys"] - now
    changed = sorted(f for f, v in doc["features"].items() if f in prev["digests"] and prev["digests"][f] != v["digest"])
    return {"added": sorted(added), "removed": sorted(removed), "changed": changed}


# ---------------------------------------------------------------- 报告


def _cell(s, cap=160):
    s = str(s).replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= cap else s[:cap - 1] + "…"


def _link(ev):
    f, a, b = ev[0], ev[1], ev[2]
    return "[%s:L%s](../%s#L%s-L%s)" % (_cell(f.rsplit("/", 1)[-1]), a, md_path(f), a, b)


def _many(names, cap=6):
    names = sorted(set(names))
    if not names:
        return "—"
    return "、".join(_cell(n) for n in names[:cap]) + (" 等 %d 个" % len(names) if len(names) > cap else "")


def markdown(doc, heading="依赖台账"):
    """ledger.md：人读的视图——概览、系统之间的调用、契约、主题、缓存、外部系统、数据表、没解出来的。→ 文本"""
    nodes = {n["id"]: n for n in doc["nodes"]}
    feats = doc["features"]
    by_to = {}
    for e in doc["edges"]:
        by_to.setdefault((e["rel"], e["to"]), []).append(e)
    feats_of = lambda fid: feats.get(fid, {}).get("title") or fid                        # noqa: E731

    def users(rel, to):
        return {e["from"][len(FEATURE):] for e in by_to.get((rel, to), ())}

    def shown(rel, to):
        return _many(feats_of(f) for f in users(rel, to))

    def ev1(rel, to):
        es = by_to.get((rel, to), ())
        return _link(es[0]["evidence"][0]) if es and es[0]["evidence"] else "—"

    def callee_systems(mid):
        p = nodes[mid].get("provider") or {}
        if p.get("systems"):
            return list(p["systems"])
        got = sorted({s for f in users("provides", mid) for s in feats.get(f, {}).get("systems") or []})
        return got

    s = doc["stats"]
    out = ["# %s" % heading, "",
           "> 由 `kw.py ledger --write` 生成，勿手改；代码变了重跑 `kw.py refresh --write`。机器可读的正本在 `ledger.json`。",
           "> 每条依赖带证据与来源：`extracted` 是源码里明写的（注解、字面量），`inferred` 是从功能的入口沿调用边可达推出来的"
           "（走了 %d 层）。" % doc["call_depth"],
           "> 调用边是索引按名字与类型解析的，会有错边、漏边：这里是带证据的线索，写卡的人核过才算数；没列到的不等于没有。", "",
           "## 概览", "", "| 项 | 数 |", "|---|---|"]
    out += ["| %s | %d |" % (TYPE_NAMES[t], s["types"][t]) for t in TYPE_ORDER if s["types"].get(t)]
    out += ["| %s（边） | %d |" % (REL_NAMES[r], s["rels"][r]) for r in REL_ORDER if s["rels"].get(r)]
    out.append("| 功能 | %d（有依赖边的 %d，调出契约的 %d，碰到表的 %d） |" % (
        s["features"], s["with_edges"], s["consumers"], s["table_users"]))
    out += ["", "调用可达首次够到的深度：" + "；".join(
        "%s %s" % (REL_NAMES[r], "、".join("第 %s 层 %d 条" % (d, n) for d, n in v.items())) for r, v in s["depth"].items())
        + "。最深层才够到的边，再深的链路这里看不到（`wiki.json` 的 `call_depth`）。", ""]

    rows = {}
    for e in doc["edges"]:
        if e["rel"] != "consumes":
            continue
        callers = feats.get(e["from"][len(FEATURE):], {}).get("systems") or []
        callees = callee_systems(e["to"])
        key = ("、".join(callers) or "（不属于任何系统）", "、".join(callees) or "（本仓库没有提供方）")
        rows.setdefault(key, []).append(e)
    out += ["## 系统之间的调用", "", "| 调用方系统 | 被调系统 | 调出的契约方法 | 一处证据 |", "|---|---|---|---|"]
    for (a, b), es in sorted(rows.items()):
        out.append("| %s | %s | %d | %s |" % (
            _cell(a), _cell(b), len({e["to"] for e in es}), _link(es[0]["evidence"][0]) if es[0]["evidence"] else "—"))
    out.append("")

    methods = sorted((n for n in doc["nodes"] if n["type"] == "contract_method"), key=lambda n: n["name"])
    contracts = sorted((n for n in doc["nodes"] if n["type"] == "contract"), key=lambda n: n["name"])

    def provided(m):
        fs = sorted(users("provides", m["id"]))
        if fs:
            return _many(feats_of(f) for f in fs)
        p = m.get("provider")
        if p:
            return "（不归功能的入口 %s）" % _cell(p["handler"].rsplit("::", 1)[-1])
        return "（别的仓库：%s）" % _cell("、".join(m["elsewhere"])) if m.get("elsewhere") else "—"

    def contract_provider(ms):
        fs = {f for m in ms for f in users("provides", m["id"])}
        if fs:
            return _many(feats_of(f) for f in fs)
        if any(m.get("provider") for m in ms):
            return "（入口不归功能）"
        return "（别的仓库：%s）" % _cell("、".join(sorted({r for m in ms for r in m.get("elsewhere", ())}))) if any(
            m.get("elsewhere") for m in ms) else "—"

    unused = set(s["unused"])

    def consumed(m):
        got = shown("consumes", m["id"])
        return got if got != "—" else ("〔无人调用〕" if m["id"] in unused else "—")

    out += ["## 契约", "", "| 契约 | 所属系统（@FeignClient 的 name） | 提供方 | 方法数 | 没有功能调到的方法 | 调用方功能数 |",
            "|---|---|---|---|---|---|"]
    for c in contracts:
        ms = [m for m in methods if m["contract"] == c["id"]]
        quiet = [m for m in ms if not users("consumes", m["id"])]
        out.append("| `%s` | %s | %s | %d | %s | %d |" % (
            _cell(c["name"]), _cell(c.get("service") or "—"), contract_provider(ms),
            len(ms), ("%d（%s）" % (len(quiet), _many(("〔无人调用〕" if m["id"] in unused else "") + m["name"].rsplit(".", 1)[-1]
                                                for m in quiet))) if quiet else "0",
            len({f for m in ms for f in users("consumes", m["id"])})))
    out += ["", "「没有功能调到」不等于没人调：调用方可能在没登记入口的代码里（框架分发的策略、处理器、过滤器）、在 `call_depth` 层之外。"
            "标〔无人调用〕的是全仓库代码全集（不含测试）没有一条调用边指向它、文本里也搜不到 `.方法名(` 的——调用边是启发式的，动手前自己再搜一遍；"
            "调用边没连上、文本里却有调用的（索引的盲区）在 `--json` 的 `stats.unlinked` 里，不算无人调用。", "",
            "方法明细（路由与服务端入口索引是同一个写法，`kw.py resolve` 能直接点）：", "",
            "| 契约方法 | 路由 | 提供方 | 调用方功能 | 一处证据 |", "|---|---|---|---|---|"]
    for m in methods:
        out.append("| `%s` | `%s` | %s | %s | %s |" % (
            _cell(m["name"]), _cell(m.get("trigger") or "—", 80), provided(m), consumed(m), ev1("consumes", m["id"])))
    out.append("")

    ns = sorted((n for n in doc["nodes"] if n["type"] == "topic"), key=lambda n: n["name"])
    if ns:
        out += ["## 主题", "", "| 主题 | 发布方功能 | 订阅方功能 | 一处证据 |", "|---|---|---|---|"]
        for n in ns:
            out.append("| `%s` | %s | %s | %s |" % (_cell(n["name"]), shown("publishes", n["id"]), shown("subscribes", n["id"]),
                                                   ev1("subscribes", n["id"]) if users("subscribes", n["id"]) else ev1("publishes", n["id"])))
        out.append("")
    for typ, title, rel in (("cache", "缓存", "uses_cache"), ("external_system", "外部系统", "calls_external")):
        ns = sorted((n for n in doc["nodes"] if n["type"] == typ), key=lambda n: n["name"])
        if ns:
            out += ["## %s" % title, "", "| %s | 用它的功能 | 一处证据 |" % title, "|---|---|---|"]
            out += ["| `%s` | %s | %s |" % (_cell(n["name"]), shown(rel, n["id"]), ev1(rel, n["id"])) for n in ns]
            out.append("")
    tables = sorted((n for n in doc["nodes"] if n["type"] == "table"), key=lambda n: n["name"])
    if tables:
        out += ["## 数据表", "", "| 表 | 实体 | 写的功能 | 读的功能 |", "|---|---|---|---|"]
        out += ["| `%s` | `%s` | %s | %s |" % (_cell(n["name"]), _cell(n.get("entity") or "—"), shown("writes", n["id"]), shown("reads", n["id"]))
                for n in tables]
        out.append("")
    fedges = [e for e in doc["edges"] if e["rel"] == "fetches"]
    if fedges:
        by_pair = {}
        for e in fedges:
            ff = e["from"][len(FEATURE):]
            n = nodes.get(e["to"], {})
            be = ("、".join(feats_of(x) for x in n["features"]) if n.get("features") else
                  ("（别的仓库：%s）" % "、".join(n["elsewhere"]) if n.get("elsewhere") else "（未归功能的接口）"))
            by_pair.setdefault((feats_of(ff), be), []).append((n.get("name") or e["to"], e["evidence"]))
        out += ["## 前端调后端", "", "前端页面沿 ES import 找到的后端 HTTP 路由（`inferred`，按静态前缀与整条路由消歧）：", "",
                "| 前端功能 | 后端功能 / 仓库 | 调到的路由数 | 示例路由 | 一处证据 |", "|---|---|---|---|---|"]
        for (ff, be), items in sorted(by_pair.items()):
            rs = sorted({r for r, _ in items})
            ev = next((ev[0] for _, ev in items if ev), None)
            out.append("| %s | %s | %d | %s | %s |" % (
                _cell(ff), _cell(be), len(rs), _many(rs, 4), _link(ev) if ev else "—"))
        out.append("")
    if doc.get("cross_repo"):
        x = doc["cross_repo"]
        out += ["## 跨仓库", "",
                "工作区里别的仓库**已提交的**台账（%s），本仓库没有提供方的契约方法按路由串对过去。它们只是标注，不进本仓库的边：" % "、".join(x["repos"]), ""]
        if x["resolved"]:
            out += ["| 契约方法 | 路由 | 提供它的仓库 |", "|---|---|---|"]
            out += ["| `%s` | `%s` | %s |" % (_cell(m["name"]), _cell(m.get("trigger") or "—", 80), _cell("、".join(m["elsewhere"])))
                    for m in methods if m.get("elsewhere")] + [""]
        else:
            out += ["本仓库的契约方法在本仓库里都有提供方，没有要对到别的仓库去的。", ""]
        out += ["- %s" % _cell(n, 200) for n in x["notes"]] + ([""] if x["notes"] else [])
    doms = sorted((n for n in doc["nodes"] if n["type"] == "domain"), key=lambda n: n["name"])
    if doms:
        out += ["## 业务域", "", "登记表里声明的是 `declared`，按工作区的规则（入口的目录、标题）认出来的是 `inferred`——认出来的只是起草，"
                "要钉死就把 `domain` 写进登记表。", "", "| 业务域 | 功能数 | 声明 / 认出 | 功能 |", "|---|---|---|---|"]
        for n in doms:
            es = by_to.get(("belongs_to", n["id"]), ())
            declared = sorted({e["from"][len(FEATURE):] for e in es if e["provenance"] == "declared"})
            guessed = sorted({e["from"][len(FEATURE):] for e in es if e["provenance"] != "declared"})
            out.append("| %s | %d | %d / %d | %s |" % (_cell(n["name"]), len(declared) + len(guessed), len(declared), len(guessed),
                                                     _many(feats_of(f) for f in declared + guessed)))
        if s.get("no_domain"):
            out += ["", "没归业务域的功能 %d 个%s：登记表里给它们写上 `domain`，或在工作区的规则里补上它们的目录。" % (
                len(s["no_domain"]), "（工作区 %s）" % doc["workspace"]["name"] if doc.get("workspace", {}).get("name") else "")]
        out.append("")
    if doc["unresolved"]:
        out += ["## 没解出来的", "", "值是常量引用、变量或方法调用，没解出来的一律记成 `unresolved:<表达式>`，不猜：", ""]
        out += ["- %s" % _cell(u, 200) for u in doc["unresolved"]]
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def summary(doc, prev, write):
    """控制台的汇总：节点与边的数量、功能覆盖、没有功能调到 / 无人调用 / 没提供方的契约方法、与上一份的比较。→ 报告行"""
    s = doc["stats"]
    out = ["依赖台账%s：" % ("" if write else "（未写文件；确认后加 --write）")]
    out.append("  节点：" + "、".join("%s %d" % (TYPE_NAMES[t], s["types"][t]) for t in TYPE_ORDER if s["types"].get(t)))
    out.append("  边：" + "、".join("%s %d" % (REL_NAMES[r], s["rels"][r]) for r in REL_ORDER if s["rels"].get(r)))
    out.append("  功能 %d 个：有依赖边的 %d 个，调出契约的 %d 个，碰到表的 %d 个；调用可达走了 %d 层（wiki.json 的 call_depth）" % (
        s["features"], s["with_edges"], s["consumers"], s["table_users"], doc["call_depth"]))
    deep = {r: v[str(doc["call_depth"])] for r, v in s["depth"].items() if str(doc["call_depth"]) in v}
    if deep:
        out.append("  其中到第 %d 层才首次够到：%s——更深的链路这里看不到" % (doc["call_depth"], "、".join(
            "%s %d 条" % (REL_NAMES[r], n) for r, n in deep.items())))
    if s["dropped"]:
        out.append("  丢掉 %d 处调用边：证据行里不是「.方法名(」，多半是索引把同类里的调用连到了契约或数据访问方法上" % s["dropped"])
    if s["unconsumed"]:
        out.append("  没有功能调到的契约方法 %d 个（不等于没人调：调用方可能在没登记入口的代码里、或在最外一层之外）：%s%s" % (
            len(s["unconsumed"]), "、".join(_cell(x[len("contract_method:"):], 60) for x in s["unconsumed"][:8]),
            "…（--json 的 stats.unconsumed 看全部）" if len(s["unconsumed"]) > 8 else ""))
    if s["unused"]:
        out.append("  全仓库一处调用边都没有的契约方法 %d 个（可能真没人用；调用边是启发式的，动手前再搜一遍）：%s%s" % (
            len(s["unused"]), "、".join(_cell(x[len("contract_method:"):], 60) for x in s["unused"][:8]),
            "…（--json 的 stats.unused 看全部）" if len(s["unused"]) > 8 else ""))
    if s["unlinked"]:
        out.append("  调用边一条都没连上、文本里却有 `.方法名(` 的契约方法 %d 个（索引的盲区，不是没人用）：%s%s" % (
            len(s["unlinked"]), "、".join(_cell(x[len("contract_method:"):], 60) for x in s["unlinked"][:8]),
            "…（--json 的 stats.unlinked 看全部）" if len(s["unlinked"]) > 8 else ""))
    if s["no_provider"]:
        out.append("  本仓库没有提供方的契约方法 %d 个（契约在别的仓库，或经 url 直连外部）：%s%s" % (
            len(s["no_provider"]), "、".join(_cell(x[len("contract_method:"):], 60) for x in s["no_provider"][:6]),
            "…" if len(s["no_provider"]) > 6 else ""))
    if doc.get("cross_repo"):
        x = doc["cross_repo"]
        out.append("  工作区的别的仓库（%s）里找到提供方的契约方法 %d 个——只标注、不进本仓库的边%s" % (
            "、".join(x["repos"]), len(x["resolved"]), "；%s" % "；".join(x["notes"][:3]) if x["notes"] else ""))
    if doc.get("workspace") and s.get("no_domain"):
        out.append("  没归业务域的功能 %d 个——不拦：%s%s" % (
            len(s["no_domain"]), "、".join(_cell(x, 30) for x in s["no_domain"][:12]), " …（--json 的 stats.no_domain 看全部）"
            if len(s["no_domain"]) > 12 else ""))
    if doc["unresolved"]:
        out.append("  没解出来的 %d 处（--json 的 unresolved 逐条看；md 的末尾也列）" % len(doc["unresolved"]))
    if doc["features"] and s["with_edges"] == 0:
        out.append("  还没有功能级的边：先确认点 ③（功能怎么切、cards --write 落登记表）再重跑")
    d = delta(doc, prev)
    if d is None:
        out.append("  与上次比较：还没有 ledger.json，这是第一份")
    else:
        out.append("  与上次比较：新增 %d 条边，移除 %d 条；依赖切片变了的功能 %d 个%s" % (
            len(d["added"]), len(d["removed"]), len(d["changed"]),
            "（--json 的 delta 逐条看）" if d["changed"] or d["added"] or d["removed"] else ""))
    return out


def slice_of(doc, fid):
    """一个功能的依赖切片 → [(关系, 对象节点, 边)]，按关系、对象名排。"""
    nodes = {n["id"]: n for n in doc["nodes"]}
    rows = [(e["rel"], nodes.get(e["to"]), e) for e in doc["edges"] if e["from"] == FEATURE + fid]
    return sorted(rows, key=lambda x: (REL_ORDER.index(x[0]) if x[0] in REL_ORDER else 99, x[1]["name"] if x[1] else x[2]["to"]))


def _http_routes(root, groups, registry):
    """一个仓库的入口索引里 HTTP 入口的路径（至少两段，与 brief.upstream 只搜带前缀的路径同口径）→ set。
    入口种类怎么绑看那个仓库自己的 wiki.json：extra_entries 里手登记的入口种类也要认，不然对端的路由在跨仓库对齐里全看不见。"""
    cfg = existing_config(root)
    out = set()
    for g in groups:
        for e in g["entries"]:
            b = entry_binding(e["kind"], registry, cfg)
            if b and b["concept"] == "entry" and b.get("channel") == "http":
                m = ROUTE_PATH_RE.search(e.get("trigger") or "")
                if m and m.group(1).count("/") >= 2:
                    out.add(m.group(1))
    return out


def merge_workspace(ws):
    """跨仓库合并视图：只读工作区清单里各仓库已提交的 `knowledge/ledger.json`（不碰任何仓库的索引），
    按路由串对齐跨仓库契约调用与前端调后端，按 identity 覆盖汇总跨仓库共享的主题与表、按业务域汇总各仓库的功能。"""
    loaded, repos_meta, notes = {}, [], []
    providers, http_owners = {}, {}
    for rid, rpath in repo_paths(ws):
        od = ledger_of(rpath)
        if od is None:
            notes.append("%s 里没有可读的 %s（先在那个仓库跑 kw.py ledger --write 并提交）" % (rid, LEDGER_NAME))
            repos_meta.append({"id": rid, "ok": False, "features": 0, "edges": 0})
            continue
        loaded[rid] = od
        repos_meta.append({"id": rid, "ok": True, "features": len(od["features"]), "edges": len(od["edges"])})
        by_to = {}
        for e in od["edges"]:
            if isinstance(e, dict):
                by_to.setdefault((e.get("rel"), e.get("to")), []).append(e)
        onodes = {n["id"]: n for n in od["nodes"] if isinstance(n, dict) and "id" in n}
        for n in od["nodes"]:
            if isinstance(n, dict) and n.get("type") == "contract_method" and n.get("trigger") and n.get("provider"):
                pfs = sorted({e["from"][len(FEATURE):] for e in by_to.get(("provides", n["id"]), ())
                              if str(e.get("from", "")).startswith(FEATURE)})
                providers.setdefault(n["trigger"], []).append((rid, n["name"], pfs, contract_service(onodes, n)))
        if (Path(rpath) / ENTRIES_NAME).is_file():
            try:
                for r in _http_routes(rpath, entry_groups(rpath), load_stacks()):
                    http_owners.setdefault(r, set()).add(rid)
            except KwError:
                pass
    cross_contracts, cross_fetches = [], []
    topics, tables, domains = {}, {}, {}
    for rid, od in sorted(loaded.items()):
        nodes = {n["id"]: n for n in od["nodes"] if isinstance(n, dict) and "id" in n}
        for e in od["edges"]:
            if not isinstance(e, dict):
                continue
            rel, frm, to = e.get("rel"), str(e.get("from", "")), str(e.get("to", ""))
            fid = frm[len(FEATURE):] if frm.startswith(FEATURE) else frm
            n = nodes.get(to, {})
            if rel == "consumes" and n.get("type") == "contract_method" and "provider" not in n:
                trig = n.get("trigger") or ""
                svc = contract_service(nodes, n)
                for prid, pname, pfs, osvc in providers.get(trig, ()):
                    if prid != rid and (not svc or not osvc or svc == osvc):
                        cross_contracts.append({"from_repo": rid, "from_feature": fid, "contract_method": n.get("name") or to,
                                                "trigger": trig, "to_repo": prid, "to_features": pfs})
            elif rel == "fetches" and n.get("type") == "entry":
                route = n.get("name") or to
                for trid in sorted(http_owners.get(route, ())):
                    if trid != rid:
                        cross_fetches.append({"from_repo": rid, "from_feature": fid, "route": route, "to_repo": trid})
            elif rel in ("publishes", "subscribes"):
                cid = ident(ws, rid, to)
                row = topics.setdefault(cid, {"name": n.get("name") or cid, "publishers": [], "subscribers": []})
                row["publishers" if rel == "publishes" else "subscribers"].append("%s:%s" % (rid, fid))
            elif rel in ("writes", "reads"):
                cid = ident(ws, rid, to)
                row = tables.setdefault(cid, {"name": n.get("name") or cid, "writers": [], "readers": []})
                row["writers" if rel == "writes" else "readers"].append("%s:%s" % (rid, fid))
            elif rel == "belongs_to" and to.startswith("domain:"):
                did = to[len("domain:"):]
                row = domains.setdefault(did, {"display": display(ws, did), "features": []})
                row["features"].append("%s:%s" % (rid, fid))
    for d in topics.values():
        d["publishers"] = sorted(set(d["publishers"]))
        d["subscribers"] = sorted(set(d["subscribers"]))
    for d in tables.values():
        d["writers"] = sorted(set(d["writers"]))
        d["readers"] = sorted(set(d["readers"]))
    for d in domains.values():
        d["features"] = sorted(set(d["features"]))
    cross_contracts.sort(key=lambda x: (x["from_repo"], x["from_feature"], x["contract_method"], x["to_repo"]))
    cross_fetches.sort(key=lambda x: (x["from_repo"], x["from_feature"], x["route"], x["to_repo"]))
    return {"kw_version": KW_VERSION, "workspace": ws.get("name") or "", "repos": repos_meta,
            "cross_contracts": cross_contracts, "cross_fetches": cross_fetches,
            "topics": dict(sorted(topics.items())), "tables": dict(sorted(tables.items())),
            "domains": dict(sorted(domains.items())), "notes": sorted(notes)}


def merge_markdown(doc):
    """workspace-ledger.md：工作区跨仓库合并视图（人读版）。→ 文本"""
    out = ["# 工作区依赖台账%s" % (" —— " + doc["workspace"] if doc["workspace"] else ""), "",
           "> 由 `kw.py ledger --merge --workspace <文件> --write` 生成，勿手改。只读各仓库已提交的 `knowledge/ledger.json`，不开索引。", "",
           "## 仓库", "", "| 仓库 | 状态 | 功能 | 边 |", "|---|---|---|---|"]
    for r in doc["repos"]:
        out.append("| %s | %s | %d | %d |" % (_cell(r["id"]), "已读" if r["ok"] else "缺 ledger.json", r["features"], r["edges"]))
    out.append("")
    if doc["notes"]:
        out += ["- %s" % _cell(n, 200) for n in doc["notes"]] + [""]
    out += ["## 跨仓库契约调用（%d）" % len(doc["cross_contracts"]), ""]
    if doc["cross_contracts"]:
        out += ["| 调用方仓库 | 调用方功能 | 契约方法 | 路由 | 提供方仓库 | 提供方功能 |", "|---|---|---|---|---|---|"]
        for x in doc["cross_contracts"]:
            out.append("| %s | %s | `%s` | `%s` | %s | %s |" % (
                _cell(x["from_repo"]), _cell(x["from_feature"]), _cell(x["contract_method"]),
                _cell(x["trigger"], 80), _cell(x["to_repo"]), _many(x["to_features"])))
    else:
        out.append("没有跨仓库对齐上的契约调用。")
    out.append("")
    if doc["cross_fetches"]:
        by_pair = {}
        for x in doc["cross_fetches"]:
            by_pair.setdefault((x["from_repo"], x["from_feature"], x["to_repo"]), []).append(x["route"])
        out += ["## 跨仓库前端调后端（%d）" % len(doc["cross_fetches"]), "",
                "| 前端仓库 | 前端功能 | 后端仓库 | 调到的路由数 | 示例路由 |", "|---|---|---|---|---|"]
        for (fr, ff, tr), rs in sorted(by_pair.items()):
            out.append("| %s | %s | %s | %d | %s |" % (_cell(fr), _cell(ff), _cell(tr), len(set(rs)), _many(rs, 4)))
        out.append("")
    if doc["topics"]:
        out += ["## 主题（跨仓库）", "", "| 身份 | 发布方 | 订阅方 |", "|---|---|---|"]
        for tid, v in doc["topics"].items():
            out.append("| `%s` | %s | %s |" % (_cell(tid), _many(v["publishers"]), _many(v["subscribers"])))
        out.append("")
    shared_tables = {k: v for k, v in doc["tables"].items() if len({x.split(":", 1)[0] for x in v["writers"]}) > 1}
    if shared_tables:
        out += ["## 多仓库写同一张表（%d）" % len(shared_tables), "",
                "按工作区 `identity` 归并后，有多个仓库在写的表（同名不同库请在 `identity` 里分开）：", "",
                "| 身份 | 写方 | 读方 |", "|---|---|---|"]
        for tid, v in shared_tables.items():
            out.append("| `%s` | %s | %s |" % (_cell(tid), _many(v["writers"]), _many(v["readers"])))
        out.append("")
    if doc["domains"]:
        out += ["## 业务域（跨仓库）", "", "| 业务域 | 功能数 | 功能 |", "|---|---|---|"]
        for did, v in doc["domains"].items():
            out.append("| %s（`%s`） | %d | %s |" % (_cell(v["display"]), _cell(did), len(v["features"]), _many(v["features"], 8)))
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def _cmd_merge(ws, args):
    if not ws["repos"]:
        raise KwError("工作区 %s 里没有 repos 仓库清单，没法出跨仓库合并视图" % ws.get(WHERE_FILE, ""))
    doc = merge_workspace(ws)
    if args.json:
        sys.stdout.write(stable_json(doc))
        return 0
    ok = sum(1 for r in doc["repos"] if r["ok"])
    out = ["工作区合并台账%s（%s）：" % ("" if args.write else "（未写文件；确认后加 --write）", doc["workspace"] or ws.get(WHERE_FILE, "")),
           "  仓库：%d / %d 个已读；跨仓库契约调用 %d 条，跨仓库前端调后端 %d 条；主题 %d，表 %d，业务域 %d" % (
               ok, len(doc["repos"]), len(doc["cross_contracts"]), len(doc["cross_fetches"]),
               len(doc["topics"]), len(doc["tables"]), len(doc["domains"]))]
    out += ["  注意：%s" % n for n in doc["notes"]]
    if not args.write:
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    base = Path(ws[WHERE_FILE]).resolve().parent
    res = write_if_changed(base / WS_LEDGER, stable_json(doc))
    res_md = write_if_changed(base / WS_LEDGER_MD, merge_markdown(doc))
    out.append("  已写入：%s（%s）、%s（%s）" % (base / WS_LEDGER, "新写" if res == "written" else "无变化",
                                                base / WS_LEDGER_MD, "新写" if res_md == "written" else "无变化"))
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def cmd_ledger(args):
    if args.json and args.write:             # --json 先于一切落盘返回：不拦的话打出 JSON、退出码 0，却一个字不写
        raise KwError("--json 只输出结果、不落盘：要写就去掉 --json")
    # 合并视图只认显式的 --merge。不靠「当前目录像不像知识库仓库」去猜：在仓库的子目录里跑时猜错的代价是
    # 本仓库的台账没重写、却写出了工作区旁的合并视图，退出码还是 0——照别的子命令的规矩，--repo 缺省就是当前目录（上溯到仓库根）
    if getattr(args, "merge", False):
        if not getattr(args, "workspace", None):
            raise KwError("--merge 要配合 --workspace <工作区文件>")
        if args.feature:
            raise KwError("--merge 出的是跨仓库合并视图，不看单个功能：看一个功能的切片去掉 --merge、带 --repo")
        return _cmd_merge(load_workspace(args.workspace), args)
    try:
        root, files, cfg, registry, graph = open_context(args)
    except KwError as e:
        if getattr(args, "workspace", None) and not (Path(args.repo).resolve() / CONFIG_NAME).exists():
            raise KwError("%s；这个目录不是知识库仓库——要看跨仓库合并视图加 --merge" % e)
        raise
    if graph is None:
        raise KwError("依赖台账要 CodeGraph 索引里的调用边：先运行 codegraph init -y <仓库>（kw.py doctor --preflight 查工具）")
    ws = find_workspace(args, cfg, root)
    doc = build(root, files, cfg, registry, graph, ws=ws)
    prev = previous(root)
    if args.json:
        out = dict(doc)
        out["delta"] = delta(doc, prev)
        sys.stdout.write(stable_json(out))
        return 0
    if args.feature:
        rows = slice_of(doc, args.feature)
        if args.feature not in doc["features"]:
            sys.stdout.write("没有这个功能：%s（登记表 knowledge/cards.json 里的 id；kw.py resolve <词> 能查）\n" % args.feature)
            return 2
        out = ["功能 %s（%s）的依赖切片 %d 条（来源与首次够到的深度在括号里；正本在 %s）：" % (
            args.feature, doc["features"][args.feature]["title"], len(rows), LEDGER_NAME)]
        last = None
        for rel, n, e in rows:
            if rel != last:
                out.append("  %s" % REL_NAMES.get(rel, rel))
                last = rel
            how = "（%s%s）" % (e["provenance"], "，第 %s 层" % e["depth"] if "depth" in e else "")
            ev = e["evidence"][0] if e["evidence"] else None
            where = "%s:L%s" % (ev[0].rsplit("/", 1)[-1], ev[1]) if ev else "—"
            out.append("    %s ｜ %s ｜ %s" % (_cell("%s %s" % (n["type"], n["name"]) if n else e["to"], 150), how, where))
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    out = summary(doc, prev, args.write)
    if not args.write:
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    res = write_if_changed(Path(root) / LEDGER_NAME, stable_json(doc))
    res_md = write_if_changed(Path(root) / LEDGER_MD, markdown(doc))
    out.append("  已写入：%s（%s）、%s（%s）" % (LEDGER_NAME, "新写" if res == "written" else "无变化",
                                                LEDGER_MD, "新写" if res_md == "written" else "无变化"))
    sys.stdout.write("\n".join(out) + "\n")
    return 0
