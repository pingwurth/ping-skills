"""定目标：把用户点的功能对到登记表上（功能 id、入口名，或标题 / 入口名里的词）。

写卡的第一步（SKILL.md「写卡」）：对上了哪个功能、卡现在什么状态；入口没归功能时给出新登记的起手。
只读：knowledge/cards.json、knowledge/entries/entries.json、knowledge/cards/evidence.json。
退出码：0 = 每个词都对上一个功能；1 = 有要用户点的（对上好几个、入口没归功能、没找到）；2 = 没给词。

登记表怎么认入口以 cards 为准，这里不重复实现。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .cards import check_registry, entry_index, load_registry, qualified_ref, resolve_ref, spread, tier_ids
from .evidence import LABEL, inspect, load_evidence
from .util import CARDS_NAME, ENTRIES_NAME, KwError, KW_HOME, entry_groups


LISTED = 12                                 # 模糊匹配最多列这么多条入口
KW_PY = KW_HOME / "scripts" / "kw.py"       # 「都没找到」时给出的下一步命令


def entry_label(entry):
    """入口在登记表里的名字：处理函数名；没有处理函数的写文件路径。"""
    return entry["handler"].rsplit("::", 1)[-1] or entry["file"]


def suggest_ref(entry, index):
    """新登记时建议的写法：带处理函数的入口一律带文件名——以后别处出现同名入口，登记表也不会因此写坏。
    写法以引擎为准（kw.cards.qualified_ref）：不同目录下还有同名文件时给全路径，仓库根下的文件写成 ./main.rs。"""
    name = entry_label(entry)
    return name if name == entry["file"] else qualified_ref(entry, index)


def shown(entry, index):
    """入口给人看的名字：处理函数（带类名）；一个处理函数挂着好几条路由的（Fastify 的路由插件）带上路由。"""
    name = entry["handler"] or entry["file"]
    if "::" not in name and len(index[0].get(name, [])) > 1 and entry.get("trigger"):
        return "%s %s" % (name, entry["trigger"])
    return name


def owner_ids(features, entry):
    """一条入口归在哪些功能（按 id）。"""
    return [f["id"] for f in features if any(e["id"] == entry["id"] for _, e in f["picked"])]


def home_note(reg, features, index, entry):
    """一条入口的归宿，一句话：归在哪些功能 / 在 skip 里（带理由）/ 还没归功能。"""
    owners = owner_ids(features, entry)
    if owners:
        return "归在 " + "、".join(owners)
    for ref, why in sorted(reg.get("skip", {}).items()):
        if any(e["id"] == entry["id"] for _, e in resolve_ref(ref, index)):
            return "在 skip 里：" + why
    return "还没归功能"


def resolve(query, reg, features, groups):
    """一个词 → (种类, [功能], [入口])。

    种类：feature 对上了功能（可能不止一个）；ambiguous 同名入口散在多个文件；
    skipped 入口登记在不立卡的 skip 里；new 入口没归功能；none 都没找到。
    依次认：功能 id → 入口（名字、文件名::入口名、文件路径、HTTP 路由）→ 标题或 id 里的词 → 入口里的词。"""
    index = entry_index(groups)
    q = query.strip()
    if not q:
        return "none", [], []
    low = q.lower()
    exact = [f for f in features if f["id"] == q]
    if exact:
        return "feature", exact, []
    hits = resolve_ref(q, index)
    by_route = []
    if not hits:                 # HTTP 路由（POST /x）登记表的字典不收；大小写随手敲的、带类名的也在这里再认一次
        same = [(g, e) for g in groups for e in g["entries"]
                if low in ((e.get("trigger") or "").lower(), entry_label(e).lower(), e["handler"].lower())]
        by_route = [(g, e) for g, e in same if (e.get("trigger") or "").lower() == low]
        hits = by_route or same
    if hits and not by_route and spread(hits):       # 同一个名字散在几个文件；路由本身就分得出是哪几条
        return "ambiguous", [], hits
    if not hits:
        near = [f for f in features if low in f["id"].lower() or low in f["title"].lower()]
        if near:
            return "feature", near, []
        hits = [(g, e) for g in groups for e in g["entries"]
                if low in " ".join((e["handler"], e.get("trigger") or "", e["file"])).lower()]
    picked = {e["id"] for _, e in hits}
    owners = [f for f in features if picked & {e["id"] for _, e in f["picked"]}]
    if owners:
        return "feature", owners, hits
    if not hits:
        return "none", [], []
    if all(home_note(reg, features, index, e).startswith("在 skip") for _, e in hits):
        return "skipped", [], hits
    return "new", [], hits


def id_hint(label):
    """给新功能起 id 的起点：入口名折成小写字母、数字、连字符（文件路径取不带扩展名的文件名）。"""
    name = label.rsplit("::", 1)[-1]
    if "/" in name:
        name = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", name)
    return re.sub(r"[^0-9a-z]+", "-", words.lower()).strip("-")[:59] or "feature"


def feature_lines(root, evidence, feat):
    """一个功能两行：入口清单；卡的位置与状态。登记表在这个功能上写错了的再带一行（认不出的入口、拼错的档）。"""
    state, _, _, note = inspect(root, feat["card"], feat["id"], evidence.get(feat["id"]))
    names = "、".join(entry_label(e) for _, e in feat["picked"])
    lines = ["%s「%s」｜ 入口 %d 条：%s" % (feat["id"], feat["title"], len(feat["picked"]), names[:200] + ("…" if len(names) > 200 else "")),
             "卡 %s：%s%s" % (feat["card"], LABEL[state], "（%s）" % note if note else "")]
    if feat.get("wrong"):                       # 不能只有 cards 命令拦：这里照常说卡在哪，却不说登记表写错了
        lines.append("登记表写错了：%s——python3 %s cards --repo . 看是哪几处，改 %s"
                     % ("；".join(feat["wrong"]), KW_PY, CARDS_NAME))
    return lines


def _more(total):
    return ["  …另有 %d 条，换个更具体的词" % (total - LISTED)] if total > LISTED else []


def report(root, evidence, query, kind, feats, hits, reg, features, groups):
    """一个词的结果 → 若干行。"""
    index = entry_index(groups)
    L = ["【%s】" % query]
    if kind == "none":
        return L + ["  登记表和入口索引里都没有。",
                    "  新写的代码先重扫入口：python3 %s entries --repo . --write，再 python3 %s pages --repo . --write，然后重新点"
                    % (KW_PY, KW_PY),
                    "  否则换功能 id、入口名或标题里的词；全部功能：python3 %s cards --repo ." % KW_PY]
    if kind == "ambiguous":
        L.append("  同名入口散在多个文件，带上文件名再点（文件名::入口名；不同目录下还有同名文件时写全路径，"
                 "仓库根下的文件写 ./文件名::入口名）：")
        return L + ["  - %s（%s:L%d）" % (qualified_ref(e, index), e["file"], e["line"])   # 每条给的都是它自己分得开的那种写法
                    for _, e in hits[:LISTED]] + _more(len(hits))
    if hits:
        L.append("  对上的入口：")
        L += ["  - `%s`（%s:L%d）%s" % (shown(e, index), e["file"], e["line"], home_note(reg, features, index, e))
              for _, e in hits[:LISTED]] + _more(len(hits))
    if kind == "feature":
        if len(feats) > 1:
            L.append("  对上 %d 个功能，写哪个要用户点名：" % len(feats))
        elif not hits and feats[0]["id"] != query.strip():
            L.append("  标题或 id 里带「%s」的功能只有这一个：" % query)
        for f in feats:
            L += ["  " + line for line in feature_lines(root, evidence, f)]
    elif kind == "skipped":
        L.append("  这个入口登记在不立卡的 `skip` 里。要立卡：从 `skip` 里删掉它，加进一个功能（references/write-card.md「登记一个新功能」）")
    else:
        L.append("  入口还没归功能。先登记再写卡：挑出属于这个功能的入口，往 `%s` 的 `features` 里加一项" % CARDS_NAME)
        names = []                                        # 新登记的建议写法：文件名::入口名，或没有处理函数的写文件路径
        for _, e in hits:
            if suggest_ref(e, index) not in names:
                names.append(suggest_ref(e, index))
        L.append("  起手可以这样：%s" % json.dumps(
            {"id": id_hint(names[0]) if len(hits) == 1 else "〈id〉", "title": "〈读入口的注释定〉",
             "entries": names[:3] + (["…"] if len(names) > 3 else [])}, ensure_ascii=False))
        if len(names) < len(hits):
            L.append("  同一个处理函数下的几条路由，在登记表里是同一个名字")
        L.append("  范围是你猜的就停下问用户；用户点名了入口就按点名的来")
    return L


def cmd_resolve(args):
    """`kw.py resolve <词>…`：每个词各报一段；空行隔开。"""
    if not args.queries:
        sys.stderr.write("kw resolve: 要点名功能：功能 id、入口名，或标题里的词\n")
        return 2
    root = Path(args.repo).resolve()
    try:
        reg = load_registry(root)
        if reg is None:
            print("还没有 %s：先用 /knowledge-wiki 走到确认点 ③，把功能切好、落登记表" % CARDS_NAME)
            return 1
        if not (root / ENTRIES_NAME).exists():
            print("还没有 %s：先用 /knowledge-wiki 走完阶段 0–3（认识工作空间、扫入口、入口索引）" % ENTRIES_NAME)
            return 1
        groups = entry_groups(root)
        features, _ = check_registry(reg, groups, tier_ids(root))
        evidence = load_evidence(root)
    except (OSError, ValueError) as e:        # 登记表、入口索引读不了：交给 cli 打成一句话、退出码 3，不给裸堆栈
        raise KwError(str(e))
    settled = True
    for i, q in enumerate(args.queries):
        kind, feats, hits = resolve(q, reg, features, groups)
        settled = settled and kind == "feature" and len(feats) == 1
        if i:
            print()
        print("\n".join(report(root, evidence, q, kind, feats, hits, reg, features, groups)))
    return 0 if settled else 1
