"""本体（TBox）：概念类型、关系、来源与规则种类，写在 ontology/core.json 里当数据，所有仓库共用一份。

只依赖 util。roles / stacks 读登记表时拿它校验 concept 绑定；台账按这里的概念与关系造节点和边。
不上 OWL、推理器、图数据库：能干活的那一套就是「小 schema 当数据，读完就校验」。"""

from __future__ import annotations

import json
from functools import lru_cache

from .util import KW_HOME, KwError


CORE_NAME = "ontology/core.json"

# 三种来源都要有：台账的每条边标其中一种
REQUIRED_PROVENANCE = ("extracted", "inferred", "declared")

# 引擎自己生成的入口种类（不写在 stacks/*.json 里）：没被路由引用的页面文件按文件登记成 page_file
ENGINE_BINDINGS = {"page_file": {"concept": "entry", "channel": "ui"}}

# 台账会产出的关系：叫法与展示次序。台账、brief、卡片上的提醒共用这一份（名字对应 core.json 的 relations，改名就是改协议）
REL_ORDER = ("consumes", "provides", "writes", "reads", "publishes", "subscribes", "uses_cache", "calls_external", "fetches",
             "part_of", "belongs_to")
REL_NAMES = {"consumes": "调出契约", "provides": "提供契约", "writes": "写表", "reads": "读表", "publishes": "发布主题",
             "subscribes": "订阅主题", "uses_cache": "用缓存", "calls_external": "调外部系统", "fetches": "调后端接口",
             "part_of": "属于系统", "belongs_to": "属于业务域"}


def _shown(value):
    return json.dumps(value, ensure_ascii=False)[:120]


@lru_cache(maxsize=1)
def load():
    """读 ontology/core.json 并校验它自己的形状 → dict（只读，别改）。
    坏了抛 KwError：它是技能自带的文件，坏了就是安装出了问题。"""
    try:
        doc = json.loads((KW_HOME / CORE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise KwError("%s 读不了（%s）：它是技能自带的文件，重新安装技能即可" % (CORE_NAME, e))
    bad = shape_problems(doc)
    if bad:
        raise KwError("%s 的形状不对：%s" % (CORE_NAME, "；".join(bad)))
    return doc


def shape_problems(doc):
    """本体自己的形状：→ [问题…]，空列表是合法。自检拿它喂各种坏形状。"""
    if not isinstance(doc, dict):
        return ["要是一个对象"]
    out = []
    tables = {}
    for name in ("concepts", "roles"):
        table = doc.get(name)
        tables[name] = table
        if (not isinstance(table, dict) or not table
                or not all(isinstance(k, str) and k and isinstance(v, dict) for k, v in table.items())):
            out.append("%s 要是非空的对象（id → {\"display\": …}）" % name)
    concepts = tables["concepts"]
    if not isinstance(concepts, dict) or "entry" not in concepts:
        out.append("concepts 里要有 entry：入口种类绑到它上面")
    else:
        channels = concepts["entry"].get("channels")
        if not isinstance(channels, list) or not channels or not all(isinstance(c, str) and c for c in channels):
            out.append("concepts 的 entry 要带非空的 channels（入口通道的列表）")
    names = set(concepts) if isinstance(concepts, dict) else set()
    relations = doc.get("relations")
    if not isinstance(relations, dict) or not relations:
        out.append("relations 要是非空的对象（关系名 → [起点概念, 终点概念]）")
    else:
        for rel, ends in relations.items():
            if not isinstance(ends, list) or len(ends) != 2 or not all(isinstance(e, str) and e for e in ends):
                out.append("关系 %s 要写成 [起点概念, 终点概念]" % rel)
            elif not set(ends) <= names:
                out.append("关系 %s 的两端要是已声明的概念，%s 没见过" % (rel, "、".join(sorted(set(ends) - names))))
    prov = doc.get("provenance")
    if not isinstance(prov, dict) or not set(REQUIRED_PROVENANCE) <= set(prov):
        out.append("provenance 至少要有 %s 三种来源" % " / ".join(REQUIRED_PROVENANCE))
    rules = doc.get("rules")
    if (not isinstance(rules, list) or not rules or not all(isinstance(r, str) and r for r in rules)
            or len(set(rules)) != len(rules)):
        out.append("rules 要是不重复的字符串列表（规则种类）")
    return out


def check(value, where, table="concepts"):
    """concept 要是本体里有的 id（入口种类绑 concepts、角色绑 roles）；拼错给一句话——
    悄悄放过去的话，这类东西在台账里归不了类，也没人知道。没写（None）合法：绑定是逐步补的，
    没绑的由 kw.py ontology 点名。→ 概念 id 或 None"""
    known = load()[table]
    if value is None:
        return None
    if not isinstance(value, str) or value not in known:
        raise KwError("%s 的 concept 要是本体里有的（%s），现在是 %s"
                      % (where, " / ".join(sorted(known)), _shown(value)))
    return value


def check_channel(value, where):
    channels = load()["concepts"]["entry"]["channels"]
    if not isinstance(value, str) or value not in channels:
        raise KwError("%s 的 channel 要是入口通道之一（%s），现在是 %s" % (where, " / ".join(channels), _shown(value)))
    return value


def check_binding(concept, channel, where):
    """入口种类的绑定：concept 是 concepts 里有的；通道只有绑到 entry 的才带（启动类、契约没有通道）。→ (concept, channel)"""
    check(concept, where)
    if channel is None:                # 没写通道是合法的：启动类、契约没有通道
        return concept, None
    if concept != "entry":
        raise KwError("%s 带了 channel，可它的 concept 是 %s——通道只给绑到 entry 的入口种类" % (where, _shown(concept)))
    return concept, check_channel(channel, where)


def entry_binding(kind, registry, cfg=None):
    """一种入口种类绑到了哪一类 → {"concept": …, "channel": …}；哪里都没写给 None（不替人猜）。
    依次看栈登记表（先认出的栈说了算）、引擎自己生成的种类、wiki.json 的 extra_entries。"""
    for st in registry:
        for ed in st.get("entries", []):
            if isinstance(ed, dict) and ed.get("kind") == kind and ed.get("concept"):
                return {"concept": ed["concept"], "channel": ed.get("channel")}
    if kind in ENGINE_BINDINGS:
        return dict(ENGINE_BINDINGS[kind])
    for spec in (cfg or {}).get("extra_entries") or []:
        if isinstance(spec, dict) and spec.get("kind") == kind and spec.get("concept"):
            c, ch = check_binding(spec["concept"], spec.get("channel"), "wiki.json 的 extra_entries 的种类 %s" % kind)
            return {"concept": c, "channel": ch}     # 拼错的 concept 在这里报错，不静默当未绑定
    return None


def bindings(registry, cfg=None):
    """登记表里每个入口种类、每个角色绑到了哪一类 → {"stacks": […], "unbound": […]}。
    没绑的原样列出：手写的栈少写一行 concept，跨仓库就对不上，得让人看见。"""
    cfg = cfg or {}
    stacks, unbound = [], []
    for st in registry:
        row = {"id": st["id"], "display": st.get("display") or st["id"], "entries": [], "roles": []}
        for ed in st.get("entries", []):
            if isinstance(ed, dict):
                row["entries"].append({"kind": ed.get("kind"), "source": ed.get("source"),
                                       "concept": ed.get("concept"), "channel": ed.get("channel")})
                if not ed.get("concept"):
                    unbound.append("stacks/%s.json 的入口种类 %s" % (st["id"], ed.get("kind")))
        for role in st.get("roles", []):
            if isinstance(role, dict):
                row["roles"].append({"id": role.get("id"), "display": role.get("display") or role.get("id"),
                                     "concept": role.get("concept")})
                if not role.get("concept"):
                    unbound.append("stacks/%s.json 的角色 %s" % (st["id"], role.get("id")))
        stacks.append(row)
    manual = {"id": "manual", "display": "wiki.json 里点名的", "entries": [], "roles": []}
    for i, spec in enumerate(cfg.get("extra_entries") or []):
        if isinstance(spec, dict):
            if spec.get("concept"):      # 与 stacks 登记表同口径：拼错的 concept / channel 读进来就报错，不显示成有效绑定
                check_binding(spec["concept"], spec.get("channel"), "wiki.json 的 extra_entries 第 %d 条" % (i + 1))
            manual["entries"].append({"kind": spec.get("kind"), "source": "manual",
                                      "concept": spec.get("concept"), "channel": spec.get("channel")})
            if not spec.get("concept"):
                unbound.append("wiki.json 的 extra_entries 里手工登记的种类 %s" % spec.get("kind"))
    for role in cfg.get("roles") or []:
        if isinstance(role, dict):
            if role.get("concept"):      # 角色绑的是 roles 表（adapter_in、service…），不是 concepts 表
                check(role["concept"], "wiki.json 的 roles 里角色 %s" % role.get("id"), table="roles")
            manual["roles"].append({"id": role.get("id"), "display": role.get("display") or role.get("id"),
                                    "concept": role.get("concept")})
            if not role.get("concept"):
                unbound.append("wiki.json 的 roles 里角色 %s" % role.get("id"))
    if manual["entries"] or manual["roles"]:
        stacks.append(manual)
    for kind in sorted(ENGINE_BINDINGS):
        b = ENGINE_BINDINGS[kind]
        stacks.append({"id": "engine", "display": "引擎自己生成的入口种类",
                       "entries": [{"kind": kind, "source": "engine", "concept": b["concept"], "channel": b["channel"]}],
                       "roles": []})
    return {"stacks": stacks, "unbound": sorted(set(unbound))}
