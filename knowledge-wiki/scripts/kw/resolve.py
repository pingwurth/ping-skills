"""定目标：把用户点的功能对到登记表上（功能 id、入口名，或标题 / 入口名里的词）。

写卡的第一步（SKILL.md「写卡」）：对上了哪个功能、卡现在什么状态；入口没归功能时给出新登记的起手。
只读：knowledge/cards.json、knowledge/entries/entries.json、knowledge/cards/evidence.json、knowledge/wiki.json（只取档的 id）。
退出码：0 = 每个词都只对一个功能，对上的入口也都归了功能（在不立卡的 skip 里也算）；1 = 有要用户点的（对上好几个、入口没归功能、没找到）；2 = 没给词。

登记表怎么认入口以 cards 为准，这里不重复实现：一条入口归没归功能、登记表哪里写错了，都看 check_registry 算出来的结果。"""

from __future__ import annotations

import difflib
import json
import re
import sys
from pathlib import Path

from .cards import _kebab, by_route, check_registry, entry_index, load_registry, more, page_moves, resolve_ref, stable_ref, spread, tier_ids
from .evidence import LABEL, inspect, ledger_of, ledger_slice, load_evidence
from .util import CARDS_NAME, CONFIG_NAME, ENTRIES_NAME, KW_HOME, entry_groups, load_config
from .workspace import display as display_domain, domain_of, find as find_workspace, lookup as lookup_domain


LISTED = 12                                 # 模糊匹配最多列这么多条入口、功能
KW_PY = KW_HOME / "scripts" / "kw.py"       # 「都没找到」时给出的下一步命令
SHORT = {"unknown": "认不出的入口", "ambiguous": "同名散在多个文件的入口", "dup": "功能 id 重复"}    # 登记表写错的这几类；全称见 cards.WRONG


def has_handler(entry):
    """有处理函数名（登记表按名字认它）；没有的只认文件路径。"""
    return bool(entry["handler"].rsplit("::", 1)[-1])


def entry_label(entry):
    """入口在登记表里的名字：处理函数名；没有处理函数的写文件路径。"""
    return entry["handler"].rsplit("::", 1)[-1] or entry["file"]


def suggest_ref(entry, index):
    """新登记时建议的写法：带处理函数的入口一律带文件名——以后别处出现同名入口，登记表也不会因此写坏（cards.stable_ref，
    提议用的也是它）：不同目录下还有同名文件时给全路径，仓库根下的文件写成 ./main.rs。"""
    return stable_ref(entry, index)


def shown(entry, index):
    """入口给人看的名字：处理函数（带类名）；一个名字挂着好几条入口的（Fastify 的路由插件、同一个页面文件的好几条路由）带上触发词。"""
    name = entry["handler"] or entry["file"]
    same = index[0] if has_handler(entry) else index[2]       # 有处理函数的入口只登记在「按名字」那本字典里，没有的只在「按文件路径」那本里
    if "::" not in name and len(same.get(name, [])) > 1 and entry.get("trigger"):
        return "%s %s" % (name, entry["trigger"])
    return name


def owner_ids(features, entry):
    """一条入口归在哪些功能（按 id）。"""
    return [f["id"] for f in features if any(e["id"] == entry["id"] for _, e in f["picked"])]


def skip_map(reg, index):
    """登记在不立卡的 `skip` 里的入口 → 理由。写法同名散在多个文件的不算盖住了谁——与 check_registry 同口径
    （那里同样不计入 covered）：照 resolve_ref 直认的话，resolve 会让人去改一条 cards 已经判错的 skip 写法。
    几条写法盖住同一条入口时，按写法的字母序、第一条的理由算数——报哪条理由不能取决于登记表里键的先后。"""
    out = {}
    for ref, why in sorted(reg.get("skip", {}).items()):
        found = resolve_ref(ref, index)
        if not spread(found):
            for _, e in found:
                out.setdefault(e["id"], why)
    return out


def home_note(features, skips, entry):
    """一条入口的归宿，一句话：归在哪些功能 / 在 skip 里（带理由）/ 还没归功能。"""
    owners = owner_ids(features, entry)
    if owners:
        return "归在 " + "、".join(owners)
    return "在 skip 里：" + skips[entry["id"]] if entry["id"] in skips else "还没归功能"


def resolve(query, features, groups, index, skips, ws=None):
    """一个词 → (种类, [功能], [入口])。

    种类：feature 对上了功能（可能不止一个）；domain 对上了工作区里的业务域；ambiguous 同名入口散在多个文件；
    skipped 入口登记在不立卡的 skip 里；new 入口没归功能；none 都没找到。
    依次认：功能 id → 入口（名字、文件名::入口名、文件路径、HTTP 路由）→ 工作区业务域（id / 显示名 / 别名）→ 标题或 id 里的词 → 入口里的词。"""
    q = query.strip()
    if not q:
        return "none", [], []
    low = q.lower()
    exact = [f for f in features if f["id"] == q]
    if exact:
        return "feature", exact, []
    hits = resolve_ref(q, index)
    if by_route(q, index):
        hits = []            # 触发词命中的照旧走下面不分大小写的那一步：连同别处同名入口名一起认，不因为先命中了触发词就丢了归着功能的那一个
    if not hits and "::" in q:                 # 带文件名的写法不分大小写再认一次：上一步刚教人「带上文件名再点」，别因为大小写落空
        hits = [x for k, v in index[1].items() if k.lower() == low for x in v]
    route = False
    if not hits:                               # 触发词（HTTP 路由登记表的字典不收）、入口名、带类名的入口名正好等于这个词的，不分大小写
        hits = [(g, e) for g in groups for e in g["entries"]
                if low in ((e.get("trigger") or "").lower(), entry_label(e).lower(), e["handler"].lower())]
        route = any((e.get("trigger") or "").lower() == low for _, e in hits)
    if hits and spread(hits):
        # 同一个名字散在几个文件。触发词正好就是这个的除外（一条路由、一个注解在几个文件里各登记一次是常态，不是名字有歧义）：
        # 有功能认领、或全在 skip 里，照常列出每一条的归宿；都没归功能才要人点名——不然起手把几个文件的入口并成一个功能
        claimed = {e["id"] for f in features for _, e in f["picked"]}
        kept = route and (any(e["id"] in claimed for _, e in hits) or all(e["id"] in skips for _, e in hits))
        if not kept:
            return "ambiguous", [], hits
    if not hits and ws:
        did = lookup_domain(ws, q)
        if did:
            return "domain", [f for f in features if domain_of(ws, f)[0] == did], []
    if not hits:
        near = [f for f in features if low in f["id"].lower() or low in f["title"].lower()]
        if near:
            return "feature", near, []
        hits = [(g, e) for g in groups for e in g["entries"]
                if low in " ".join((e["handler"], e.get("trigger") or "", e["file"])).lower()]   # 入口里的词：散在几个文件是常态，不判歧义
    picked = {e["id"] for _, e in hits}
    owners = [f for f in features if picked & {e["id"] for _, e in f["picked"]}]
    if owners:
        return "feature", owners, hits
    if not hits:
        return "none", [], []
    if all(e["id"] in skips for _, e in hits):
        return "skipped", [], hits
    return "new", [], hits


def id_hint(label):
    """给新功能起 id 的起点：入口名折成小写字母、数字、连字符（文件路径取不带扩展名的文件名，仓库根下的文件一样）。
    折法与 cards 的提议（_kebab）同一个。"""
    return re.sub(r"[^0-9a-z]+", "-", _kebab(label.rsplit("::", 1)[-1].rsplit("/", 1)[-1].rsplit(".", 1)[0])).strip("-")[:59] or "feature"


def feature_lines(root, evidence, feat, moves=None, ledger=None, ws=None):
    """一个功能两行：入口清单；卡的位置与状态。登记表在这个功能上写错了的再带一行（认不出的入口、拼错的档）。
    moves 由调用方一次算好传进来：一个词对上十几个功能时不该每个功能都整读一遍 entries.json。
    ledger 是这个功能在依赖台账里的切片（ledger_slice 给的）：卡的状态要对现在的台账算。"""
    state, _, _, note = inspect(root, feat["card"], feat["id"], evidence.get(feat["id"]),
                                moves=page_moves(root) if moves is None else moves, ledger=ledger, ws=ws)
    names = "、".join(entry_label(e) for _, e in feat["picked"])
    lines = ["%s「%s」｜ 入口 %d 条：%s" % (feat["id"], feat["title"], len(feat["picked"]), names[:200] + ("…" if len(names) > 200 else "")),
             "卡 %s：%s%s" % (feat["card"], LABEL[state], "（%s）" % note if note else "")]
    if feat.get("wrong"):                       # 不能只有 cards 命令拦：这里照常说卡在哪，却不说登记表写错了
        lines.append("登记表写错了：%s——python3 %s cards --repo . 看是哪几处，改 %s"
                     % ("；".join(feat["wrong"]), KW_PY, CARDS_NAME))
    return lines


def _aimed(ref, hits, index):
    """登记表里的一条写法冲着这几条入口里的哪几条 → [(入口组, 入口)]。
    认得出的写法（认得准的、有歧义的）只按它对到的入口判。认不出的写法对不到入口，只能按写法本身判：
    带文件名的（Foo.java::bar）名字要像、文件也要对得上——不然别的类里同名的方法也算进来，这条入口的起手就被不相干的错误顶掉；
    裸入口名没有文件可对，只比名字像不像（read_asst ↔ read_asset）；文件路径要整个对得上。"""
    resolved = resolve_ref(ref, index)
    if resolved:
        return [(g, e) for g, e in hits if any(x["id"] == e["id"] for _, x in resolved)]
    file, _, name = ref.lower().rpartition("::")
    file = file[2:] if file.startswith("./") else file                  # 仓库根下的文件写成 ./main.rs::入口名
    out = []
    for g, e in hits:
        base = e["file"].rsplit("/", 1)[-1].lower()
        if ref.lower() in (e["file"].lower(), base):
            out.append((g, e))
        elif (not file or file in (e["file"].lower(), base)) and difflib.get_close_matches(
                name, [entry_label(e).rsplit("::", 1)[-1].lower()], n=1, cutoff=0.8):
            out.append((g, e))
    return out


def wrong_note(problems, hits, index):
    """冲着这几条入口来的登记表错误（认不出的、同名散在多个文件的）→ 一句话；没有返回空串。
    入口显示成「还没归功能」可能只是因为登记表写错了：不说的话，用户照起手再登记一个功能，cards 还是写不进去。
    与这几条入口不相干的错误不在这里报（cards 命令、体检照报）：不然登记表里随便一处陈旧的写法就把所有新入口的起手都挡了。"""
    parts, aimed = [], []
    for key in ("unknown", "ambiguous"):
        mine = []
        for p in problems[key]:
            got = _aimed(p.rsplit(" → ", 1)[-1], hits, index)
            if got:
                mine.append(p)
                aimed += [entry_label(e) for _, e in got]
        if mine:
            parts.append("%s：%s" % (SHORT[key], more(mine, LISTED)))
    if not parts:
        return ""
    aimed = list(dict.fromkeys(aimed))
    return ("登记表写错了，先改它再重新点——入口 %s 可能本来就要归在其中一个功能里：%s"
            "（python3 %s cards --repo . 看是哪几处，改 %s）"
            % ("、".join(aimed[:3]) + ("…" if len(aimed) > 3 else ""), "；".join(parts), KW_PY, CARDS_NAME))


def _more(total, unit="条"):
    return ["  …另有 %d %s，换个更具体的词" % (total - LISTED, unit)] if total > LISTED else []


ODD_REF = "  `%s` 的路径里有 `::`，登记表认不出这种写法——这条入口没法登记，报给用户"


def _refs(entries, index):
    """[(登记表里的建议写法, 入口, 登记表认不认得出)]。路径里带 :: 的写法会被当成「文件名::入口名」、登记表认不出——不给人抄，
    抄进登记表 cards 就报「认不出」。"""
    return [(suggest_ref(e, index), e, bool(resolve_ref(suggest_ref(e, index), index))) for e in entries]


def report(root, evidence, query, kind, feats, hits, features, index, problems, skips, ws=None):
    """一个词的结果 → 若干行。"""
    L = ["【%s】" % query]
    mv = page_moves(root)          # 一词一份：下面每个功能的行都复用它，不逐功能整读 entries.json
    if kind == "none":
        return L + ["  登记表和入口索引里都没有。",
                    "  新写的代码先重扫入口：python3 %s entries --repo . --write，再 python3 %s pages --repo . --write，然后重新点"
                    % (KW_PY, KW_PY),
                    "  否则换功能 id、入口名或标题里的词；全部功能：python3 %s cards --repo ." % KW_PY]
    if kind == "domain":
        did = lookup_domain(ws, query)
        L.append("  业务域 %s（`%s`），共 %d 个功能%s：" % (
            display_domain(ws, did), did, len(feats), "（含按工作区规则认出的）" if any(not f.get("domain") for f in feats) else ""))
        if not feats:
            L.append("  这个业务域下还没有功能。")
        led = ledger_of(root)
        for f in feats[:LISTED]:
            L += ["  " + line for line in feature_lines(root, evidence, f, moves=mv, ledger=ledger_slice(led, f["id"]), ws=ws)]
        return L + _more(len(feats), "个")
    if kind == "ambiguous":
        if all((e.get("trigger") or "").lower() == query.strip().lower() for _, e in hits):
            L.append("  同一个触发词（一条路由、一个注解）在几个文件里各登记了一条，又都没归功能：它们是各自的入口，"
                     "带文件名再点一个（文件名::入口名；没有处理函数的写文件路径）：")
        else:
            L.append("  同名入口散在多个文件，带上文件名再点（文件名::入口名；不同目录下还有同名文件时写全路径，"
                     "仓库根下的文件写 ./文件名::入口名）：")
        picks = _refs([e for _, e in hits], index)[:LISTED]         # 每条给的都是它自己分得开的写法
        L += ["  - %s（%s:L%d）" % (ref, e["file"], e["line"]) for ref, e, ok in picks if ok] + _more(len(hits))
        return L + [ODD_REF % ref for ref in dict.fromkeys(ref for ref, _, ok in picks if not ok)]
    if hits:
        L.append("  对上的入口：")
        L += ["  - `%s`（%s:L%d）%s" % (shown(e, index), e["file"], e["line"], home_note(features, skips, e))
              for _, e in hits[:LISTED]] + _more(len(hits))
    if kind == "feature":
        if len(feats) > 1:
            L.append("  对上 %d 个功能，写哪个要用户点名：" % len(feats))
        elif not hits and feats[0]["id"] != query.strip():
            L.append("  标题或 id 里带「%s」的功能只有这一个：" % query)
        led = ledger_of(root)
        for f in feats[:LISTED]:
            L += ["  " + line for line in feature_lines(root, evidence, f, moves=mv, ledger=ledger_slice(led, f["id"]), ws=ws)]
        L += _more(len(feats), "个")
        dup = sorted(set(problems["dup"]) & {f["id"] for f in feats if f["id"]})
        if dup:                                 # id 重复的两段长得一模一样，用户无从点名：说清是登记表写错了
            L.append("  登记表写错了：%s（%s）——python3 %s cards --repo . 看是哪几处，改 %s"
                     % (SHORT["dup"], "、".join(dup), KW_PY, CARDS_NAME))
    elif kind == "skipped":
        L.append("  这个入口登记在不立卡的 `skip` 里。要立卡：从 `skip` 里删掉它，加进一个功能（references/write-card.md「登记一个新功能」）")
    else:
        wrong = wrong_note(problems, hits, index)
        if wrong:                               # 「还没归功能」可能只是登记表写错了：先改它、改完重新点，别照起手再登记一个功能
            L.append("  " + wrong)
            return L
        L.append("  入口还没归功能。先登记再写卡：挑出属于这个功能的入口，往 `%s` 的 `features` 里加一项" % CARDS_NAME)
        fresh = [e for _, e in hits if e["id"] not in skips]         # 没归功能的入口：skip 里的不算，登记时两边同时盖住就自相矛盾了
        picks = _refs(fresh, index)                                  # 建议写法：文件名::入口名，或没有处理函数的写文件路径
        usable = list(dict.fromkeys(ref for ref, _, ok in picks if ok))
        odd = [ref for ref, _, ok in picks if not ok]
        L.append("  起手可以这样：%s" % json.dumps(
            {"id": id_hint(entry_label(hits[0][1])) if len(hits) == 1 else "〈id〉", "title": "〈读入口的注释定〉",
             "entries": usable[:3] + (["…"] if len(usable) > 3 else [])}, ensure_ascii=False))
        if len(usable) < len(fresh) - len(odd):
            L.append("  同一个处理函数下的几条路由，在登记表里是同一个名字")
        if len(fresh) < len(hits):
            L.append("  另有 %d 条登记在不立卡的 `skip` 里，没算进起手：要归进功能，先从 `skip` 里删掉" % (len(hits) - len(fresh)))
        L += [ODD_REF % ref for ref in dict.fromkeys(odd)]
        L.append("  范围是你猜的就停下问用户；用户点名了入口就按点名的来")
    return L


def cmd_resolve(args):
    """`kw.py resolve <词>…`：每个词各报一段；空行隔开。"""
    queries = [q.strip() for q in args.queries if q.strip()]      # 空词（shell 变量为空时混进来的）不算给了词：放过去会报成「没找到」、让人去重扫入口
    if not queries:
        sys.stderr.write("kw resolve: 要点名功能：功能 id、业务域、入口名，或标题里的词\n")
        return 2
    root = Path(args.repo).resolve()
    reg = load_registry(root)          # 登记表、入口索引、配置读不了的都抛 KwError：cli 打成一句话、退出码 3，不给裸堆栈
    if reg is None:
        print("还没有 %s：先用 /knowledge-wiki 走到确认点 ③，把功能切好、落登记表" % CARDS_NAME)
        return 1
    if not (root / ENTRIES_NAME).exists():
        print("还没有 %s：先用 /knowledge-wiki 走完阶段 0–3（认识工作空间、扫入口、入口索引）" % ENTRIES_NAME)
        return 1
    tiers = tier_ids(root)
    cfg = load_config(root) if (root / CONFIG_NAME).exists() else {}
    ws = find_workspace(args, cfg, root)
    groups = entry_groups(root)
    features, problems = check_registry(reg, groups, tiers, ws)
    evidence = load_evidence(root)
    index = entry_index(groups)
    skips = skip_map(reg, index)
    owned = {e["id"] for f in features for _, e in f["picked"]}
    settled = True
    for i, q in enumerate(queries):
        kind, feats, hits = resolve(q, features, groups, index, skips, ws=ws)
        # 对上的入口里还有没归功能的（skip 里的不算：那是有意不立卡），也算「有要用户点的」：
        # 退出码 0 的话，按退出码走的写卡 agent 会跳过登记直接写卡
        # 业务域词恰好只对一个功能时与按功能 id 点名同一条契约：也算定了（域里的功能本来就都归着功能）
        settled = settled and kind in ("feature", "domain") and len(feats) == 1 and all(
            e["id"] in owned or e["id"] in skips for _, e in hits)
        if i:
            print()
        print("\n".join(report(root, evidence, q, kind, feats, hits, features, index, problems, skips, ws=ws)))
    return 0 if settled else 1
