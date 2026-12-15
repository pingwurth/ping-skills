"""知识卡片：功能登记表与 `cards` 命令。

卡片本身由 agent 按需写（SKILL.md 的「写卡」）。这里管三件事：
哪个功能包含哪些入口（`knowledge/cards.json`）、卡片的状态表与 `--write`、卡片索引（`knowledge/cards/index.md`，`--write` 时重写）。
给 agent 的起点材料在 `brief`，过没过期的判定在 `evidence`。"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from pathlib import Path

from .brief import brief
from .entries import module_slug, read_index
from .scan import tag_of
from .evidence import (ADDED, LABEL, LEDGER_NONE_NOTE, LEDGER_STALE, TAG_NOTE, apply_drift, card_index, evidence_of,
    heal_labels, inspect, ledger_of, ledger_slice, load_evidence, page_links, relink_pages, stray_cards, text_hash, unmentioned)
from .findings import open_section, pending_findings
from .stacks import existing_config, open_context, pad
from .util import (CARDS_DIR, CARDS_NAME, CONFIG_NAME, ENTRIES_NAME, EVIDENCE_NAME, FINDINGS_NAME, INDEX_NAME, KW_VERSION, LINE_CACHE,
    MISSING_NAME, IndexUnavailable, KwError, entry_groups, load_config, md_path, read_exact, read_text, short_hash, stable_json,
    to_lf, write_if_changed)
from .workspace import display as display_name, domain_ids, find as find_workspace, match_domain


ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}\Z")     # \Z 而不是 $：$ 还匹配行尾换行之前，「pay\n」会溜进文件名

# 登记表写错的七类（写错了就不给 --write）；uncovered 只是待补
WRONG = (("bad_id", "功能 id 不合规（只能小写字母、数字、连字符）"), ("dup", "功能 id 重复"),
         ("unknown", "认不出的入口"), ("ambiguous", "同名入口散在多个文件，要写成「文件名::入口名」；不同目录下还有同名文件时写全路径「文件路径::入口名」，仓库根下的文件写「./文件名::入口名」"),
         ("bad_tier", "功能声明的 tier 不是 wiki.json 里 tiers 的 id"),
         ("bad_want", "顶层 tiers 里有认不出的档 id（拼错的档会把没归功能的入口静默清零）"),
         ("bad_domain", "功能声明的 domain 不是工作区里的业务域 id（没有工作区时随便写，台账按声明的记）"))


def load_registry(root):
    """读 knowledge/cards.json；没有返回 None，坏了抛 KwError。"""
    path = Path(root) / CARDS_NAME
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))       # 记事本存出来的 JSON 带 BOM：与 wiki.json、entries.json 一样认
    except OSError as e:                          # 读不了（权限、该是文件的地方是目录）：下游只认 KwError，OSError 漏出去就是裸栈
        raise KwError("%s 读不了（%s）" % (CARDS_NAME, e))
    except ValueError as e:
        raise KwError("%s 不是合法 JSON：%s" % (CARDS_NAME, e))
    if not isinstance(doc, dict) or not isinstance(doc.get("features", []), list) \
            or not isinstance(doc.get("skip", {}), dict):
        raise KwError("%s 里 features 要是列表、skip 要是对象" % CARDS_NAME)
    if not all(isinstance(v, str) for v in doc.get("skip", {}).values()):
        # skip 的理由会被直接拼进 resolve 的一句话里：值不是字符串，那里就是 TypeError 裸栈
        raise KwError("%s 里 skip 的理由要是字符串（如 {\"run\": \"命令行工具，不立卡\"}）" % CARDS_NAME)
    tiers = doc.get("tiers", [])
    if not isinstance(tiers, list) or not all(isinstance(t, str) and t for t in tiers):
        # 写成字符串会被 set() 逐字符拆开：档一个都对不上、uncovered 静默归零，汇总表还印出一串字母
        raise KwError("%s 里 tiers 要是档 id 的字符串列表（如 [\"frontend\"]）" % CARDS_NAME)
    return doc


def root_path(file):
    """仓库根下的文件写成 ./main.rs：不带目录的话，它的「全路径」和文件名是同一个写法，分不开。"""
    return file if "/" in file else "./" + file


def entry_index(groups):
    """入口的四本字典，键依次是入口名、「文件名::入口名」、文件路径（只收没有处理函数的入口）、触发词。
    不同目录下的同名文件靠「文件名::入口名」还是分不开，所以带全路径的写法也登记一条。
    触发词这本给登记表按路由引用入口用（`GET /rpc-api/system/dept/get`，照入口索引页里的写法）：端点换了个类来应答时路由不变，
    登记表不用跟着改——按名字、按文件引用的，类一改名就「认不出」。"""
    by_name, by_qual, by_file, by_trigger = {}, {}, {}, {}
    for g in groups:
        for e in g["entries"]:
            name = e["handler"].rsplit("::", 1)[-1]
            if name:
                by_name.setdefault(name, []).append((g, e))
                base = "%s::%s" % (e["file"].rsplit("/", 1)[-1], name)
                by_qual.setdefault(base, []).append((g, e))
                full = "%s::%s" % (root_path(e["file"]), name)      # 带目录时 full≠base，不带时 root_path 加 ./ 前缀：恒不相等，无条件登记
                by_qual.setdefault(full, []).append((g, e))
            else:
                by_file.setdefault(e["file"], []).append((g, e))
            if e.get("trigger"):
                by_trigger.setdefault(e["trigger"], []).append((g, e))
    return by_name, by_qual, by_file, by_trigger


def spread(hits):
    """同名入口散在多个文件：登记时要写成「文件名::入口名」（不同目录下还有同名文件时写全路径）。同一个文件里重名不算（按平台各写一份的命令）。"""
    return len({e["file"] for _, e in hits}) > 1


def qualified_ref(entry, index):
    """带文件名的写法「文件名::入口名」；不同目录下还有同名文件时写全路径。"""
    name = entry["handler"].rsplit("::", 1)[-1]
    qual = "%s::%s" % (entry["file"].rsplit("/", 1)[-1], name)
    return qual if not spread(index[1].get(qual, [])) else "%s::%s" % (root_path(entry["file"]), name)


def ref_of(entry, index):
    """一条入口在登记表里的写法：入口名；重名时带文件名，不同目录下还有同名文件时带全路径；没有处理函数的写文件路径。
    自检专用（stable_ref 的不带文件名版）：引擎本体一律走 stable_ref，别处不要新用。"""
    name = entry["handler"].rsplit("::", 1)[-1]
    if not name:
        return entry["file"]
    return qualified_ref(entry, index) if spread(index[0].get(name, [])) else name


def resolve_ref(ref, index):
    """登记表里的一条 → [(入口组, 入口)]；认不出来是空列表。算不算歧义由调用方按 `spread` 判。
    带 `::` 的按「文件名::入口名」认；其余依次认入口名、文件路径、触发词（按路由引用，见 entry_index）。"""
    by_name, by_qual, by_file, by_trigger = index
    if "::" in ref:
        return by_qual.get(ref, [])
    return by_name.get(ref) or by_file.get(ref) or by_trigger.get(ref) or []


def by_route(ref, index):
    """这条写法是不是靠触发词认出来的（登记表里写的是路由）：只给报错的话术用。"""
    return "::" not in ref and not index[0].get(ref) and not index[2].get(ref) and bool(index[3].get(ref))


def stable_ref(entry, index):
    """登记表里最耐改的名字写法：带处理函数的一律带文件名——以后别处出现同名入口，登记表也不会因此写坏；
    没有处理函数的写文件路径。提议（propose_*）与 `resolve` 的起手都用它；HTTP 路由入口想更耐改可以自己写成触发词（见 entry_index）。"""
    return qualified_ref(entry, index) if entry["handler"].rsplit("::", 1)[-1] else entry["file"]


def card_path(feature_id, picked, declared=None):
    """knowledge/cards/[档/][模块/]<id>.md；入口跨了模块就没有模块这一层。
    declared：登记表里这个功能显式声明的档。跨档的功能不声明的话，落在哪一档取决于
    登记表里哪条入口排在前面——调整 entries 顺序卡片就会「放错位置」，所以可以显式写死。"""
    tier = declared or (picked[0][0].get("tier") if picked else None)
    mods = {g["module"] for g, _ in picked}
    mslug = module_slug(sorted(mods)[0]) if len(mods) == 1 else ""
    return "/".join(p for p in (CARDS_DIR, tier, mslug, feature_id + ".md") if p)


def tier_ids(root):
    """wiki.json 里档的 id。没有配置就当没给——档名还会按入口组实际归的档再核一遍。
    配置在、手改坏了就抛 KwError：档名核不了，要把配置的锅报成配置，不能记成「登记表写错」算在 cards.json 头上
    （cards 命令对同一个坏配置报的也是先修配置）。"""
    if not (Path(root) / CONFIG_NAME).exists():
        return []
    try:
        cfg = load_config(root)      # 合法的空对象 {} 也是好配置（没配 tiers）：existing_config 的真假判断会把它当坏的
    except KwError:
        raise KwError("%s 坏了，功能声明的档没法核：先修配置（kw.py stack）" % CONFIG_NAME)
    return [t.get("id") for t in cfg.get("tiers", [])]


def check_registry(reg, groups, tiers=(), ws=None):
    """核对登记表。→ (features, problems)。

    features 每项带 id、title、domain（登记表里声明的业务域，没声明是 None）、refs（登记表里的写法）、picked（[(入口组, 入口)]）、
    card（卡片路径）、wrong（这个功能上写错了什么）。
    tiers：wiki.json 里档的 id。功能声明的 tier 要是档的 id——拼错的档名会落出一个各处都不报的孤儿目录；
    没给 tiers 时按入口组实际归的档核（cards 命令给的是 wiki.json 里的档，体检与 resolve 给的是 tier_ids 算出来的）。
    ws：工作区（有的话）。功能声明的 domain 要是工作区里的业务域 id——拼错的域在台账里归不到任何一类；
    没有工作区时 domain 随便写（不限字符集，写成显示名也行，台账与索引按声明的记），只拦「不是非空字符串」——配上工作区后会被点名。
    problems：unknown 认不出、ambiguous 有歧义、bad_id、dup、bad_tier、bad_want 顶层 tiers 拼错、bad_domain、uncovered 没归功能的入口。
    uncovered 只是待补，其余六类是写错了——写错了就不给 --write。"""
    index = entry_index(groups)
    problems = {"unknown": [], "ambiguous": [], "bad_id": [], "dup": [], "bad_tier": [], "bad_want": [], "bad_domain": [],
                "uncovered": []}
    known = {g.get("tier") for g in groups} | set(tiers or ())      # 档的 id：入口组实际用到的，加上调用方给的（wiki.json 的 tiers）
    domains = domain_ids(ws)
    features, seen, covered = [], set(), set()

    def take(ref, fid, wrong):
        if not isinstance(ref, str) or not ref:                    # 手改混进来的数字、空串：说得出是哪一条
            problems["unknown"].append("%s → %r" % (fid, ref))
            wrong.append("入口要写成字符串，现在是 %r" % (ref,))
            return []
        hits = resolve_ref(ref, index)
        if not hits:
            problems["unknown"].append("%s → %s" % (fid, ref))
            wrong.append("入口 %s 认不出" % ref)
        elif spread(hits):
            problems["ambiguous"].append("%s → %s" % (fid, ref))
            wrong.append(("路由 %s 在几个文件里各登记了一次，要写成「文件名::入口名」" if by_route(ref, index)
                          else "入口 %s 同名散在多个文件，要写成「文件名::入口名」") % ref)
            return []
        return hits

    for f in reg.get("features", []):
        fid = f.get("id") if isinstance(f, dict) else None
        fid = fid if isinstance(fid, str) else ""
        if not ID_RE.match(fid):
            problems["bad_id"].append(fid or "（缺 id）")
        if fid in seen:
            problems["dup"].append(fid)
        seen.add(fid)
        tier, wrong = f.get("tier") if isinstance(f, dict) else None, []
        if tier is not None and (not isinstance(tier, str) or tier not in known):   # 声明了空串也一样报："" 不可能是档 id
            problems["bad_tier"].append("%s → %s" % (fid, tier))
            wrong.append("声明的 tier %s 不是 wiki.json 里 tiers 的 id" % (tier,))
            tier = None                      # 卡落回入口自己那一档，不落出一个谁都不报的孤儿目录
        domain = f.get("domain") if isinstance(f, dict) else None
        if domain is not None and (not isinstance(domain, str) or not domain):
            problems["bad_domain"].append("%s → %r" % (fid, domain))
            wrong.append("domain 要写成一个业务域的 id（非空字符串），现在是 %r" % (domain,))
            domain = None
        elif domain is not None and domains and domain not in domains:
            problems["bad_domain"].append("%s → %s" % (fid, domain))
            wrong.append("声明的 domain %s 不是工作区里的业务域（%s）" % (domain, "、".join(domains)[:160]))
            domain = None                   # 台账里不归任何域，别落出一个各处都不报的孤儿域
        # 没有工作区时不限字符集：没有业务域的 id 可写，写成显示名（「订单管理」）是唯一能表达的方式，台账与索引按声明的记。
        # 以后配上工作区，上一条分支会把它点名出来，改成工作区里的 id
        picked, ids = [], set()
        refs = f.get("entries", []) if isinstance(f, dict) else []
        if not isinstance(refs, list):                # entries 整个写成标量：与「入口要写成字符串」同一类手改错误，点名并归空
            problems["unknown"].append("%s → %r" % (fid, refs))
            wrong.append("entries 要是列表（如 [\"create_plan\"]），现在是 %r" % (refs,))
            refs = []
        for ref in refs:
            for g, e in take(ref, fid, wrong):
                if e["id"] not in ids:
                    ids.add(e["id"])
                    picked.append((g, e))
        covered.update(ids)
        title = f.get("title") if isinstance(f, dict) else None
        features.append({"id": fid, "title": title if isinstance(title, str) and title else fid, "domain": domain,
                         "refs": [r for r in refs if isinstance(r, str) and r],    # 手改混进来的数字/空串拦在上面了，这里不再带着它去拼缺卡清单
                         "picked": picked, "card": card_path(fid, picked, tier), "wrong": wrong})
    for ref in reg.get("skip", {}):
        covered.update(e["id"] for _, e in take(ref, "skip", []))
    want = set(reg.get("tiers") or [])
    problems["bad_want"] += sorted(want - known)
    for g in groups:
        if want and g.get("tier") not in want:
            continue
        for e in g["entries"]:
            if e["id"] not in covered:
                problems["uncovered"].append(stable_ref(e, index))   # 与提议同一个写法：以后别处出现同名入口，登记表不会因此写坏
    problems["uncovered"] = sorted(set(problems["uncovered"]))
    return features, problems


def _kebab(s):
    """PingController、user_index → ping-controller、user-index。"""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", s)
    return re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "-", s).replace("_", "-").lower()


def _ascii_id(s):
    """功能 id 只许小写字母、数字、连字符：中文路径折成连字符。"""
    return re.sub(r"[^0-9a-z]+", "-", s.lower()).strip("-")[:60] or "feature"


def propose_registry(groups, cfg):
    """默认提议：第一档里一个入口组一个功能（没配 tiers 就覆盖全部入口）。"""
    tiers = [t.get("id") for t in cfg.get("tiers", [])][:1]
    picked = [g for g in groups if not tiers or g.get("tier") == tiers[0]]
    index = entry_index(groups)

    noise = ("src", "views", "pages")        # 人人都有的目录名：带进 id 只会变长（web-antd-src-views-crm-product-index）

    def dirs_of(g, full):
        return [d for d in g["group"].split("/")[:-1] if full or d not in noise]

    def stem(g, up, full):      # 组名；up 是带上几级父目录
        dirs = dirs_of(g, full)
        return "-".join(dirs[len(dirs) - up:] + [_kebab(g["group_name"].rsplit(".", 1)[0])])
    level = {g["id"]: 0 for g in picked}
    full = {g["id"]: False for g in picked}
    ids = {g["id"]: _ascii_id(stem(g, 0, False)) for g in picked}
    while True:               # 同名的组不止一个（三个 commands.rs、几百个 index.vue）：还重名就再带一级父目录
        counts = {}
        for i in ids.values():
            counts[i] = counts.get(i, 0) + 1
        deeper = False
        for g in picked:
            gid = g["id"]
            if counts[ids[gid]] < 2:
                continue
            if level[gid] < len(dirs_of(g, full[gid])):
                level[gid] += 1
            elif not full[gid]:              # 去掉通用目录名后分不开（views/x 与 pages/x）：把它们也带回来
                full[gid], level[gid] = True, len(dirs_of(g, False)) + 1
            else:
                continue
            ids[gid] = _ascii_id(stem(g, level[gid], full[gid]))
            deeper = True
        if not deeper:
            break
    counts = {}
    for i in ids.values():
        counts[i] = counts.get(i, 0) + 1
    for gid, i in ids.items():         # 名字全折没了的（纯中文的组名）带上几级父目录也分不开：用短哈希
        if counts[i] > 1:
            ids[gid] = "%s-%s" % (i[:51], short_hash(gid))
    features = []
    for g in picked:
        refs = []
        for e in g["entries"]:                # 同一文件里重名的入口（按平台各写一份的命令）只登记一次；写法一律带文件名（stable_ref）
            ref = stable_ref(e, index)
            if ref not in refs:
                refs.append(ref)
        features.append({"id": ids[g["id"]], "title": stem(g, level[g["id"]], full[g["id"]]), "entries": refs})
    return {"kw_version": KW_VERSION, "tiers": tiers, "features": features, "skip": {}}


def stamped_ids(features, states, evidence):
    """盖过戳且卡还在的卡 id：盖了戳才在问题清单里给它留位。cards 命令与体检都得用这个口径。"""
    return {f["id"] for f, state in zip(features, states) if f["id"] in evidence and state != "missing"}


def _record(root, text, card, cut):
    """evidence.json 的一条：正文哈希、证据指纹，加上盖戳那一刻依赖台账里这个功能的切片摘要（有台账才记——没台账的仓库老样子）。
    摘要只看这个功能依赖了哪些对象：台账里它多调了一个契约、少读了一张表，这张卡就该回头核第 3、10、11 节。"""
    rec = {"card": text_hash(text), "evidence": evidence_of(root, text, card)}
    if cut is not None and cut["digest"]:
        rec["ledger"] = cut["digest"]
    return rec


def entries_stale(reg, groups):
    """登记表 tiers 指定的档在入口索引里一条入口都没有：多半是 wiki.json 配了档、entries.json 还是配档之前扫的。"""
    want = set(reg.get("tiers") or [])
    return bool(want) and bool(groups) and not any(g.get("tier") in want for g in groups)


def cards_summary(root, groups, hint=None):
    """体检用的一眼数 → (功能数, {状态: 数量}, 没归功能的入口数, 登记表写错的处数, 发现没记进问题清单的卡数, 缺卡的功能 id,
    老骨架的卡数, 缺标签的卡数)；没启用返回 None。登记表写错的那几类 cards 命令会拦 --write，这里也要报——不然体检说 ok、别的命令却进不去。
    hint：体检命令行上的 --workspace（没有就是 None）；wiki.json 记了工作区的话这里也照它核 domain。"""
    reg = load_registry(root)
    if reg is None:
        return None
    ws = find_workspace(hint, existing_config(root), root)
    features, problems = check_registry(reg, groups, tier_ids(root), ws)     # wiki.json 在但坏了：tier_ids 抛，报成配置的锅
    evidence = load_evidence(root)
    moves = page_moves(root)
    led = ledger_of(root)               # 依赖台账：盖过戳的卡记着当时这个功能的切片摘要，台账变了就是过期
    counts, states, missing, old, untagged = {}, [], [], 0, 0
    for f in features:
        state, _, _, note = inspect(root, f["card"], f["id"], evidence.get(f["id"]), moves=moves, ledger=ledger_slice(led, f["id"]), ws=ws)
        states.append(state)
        counts[state] = counts.get(state, 0) + 1
        if state == "missing":
            missing.append(f["id"])
        old += state == "fresh" and note.startswith("老骨架")   # 新鲜且说明以「老骨架」开头 = 缺后加的节：只提醒，与缺卡同类（新鲜的卡还会带「节排反了」的说明，不算）
        untagged += state == "fresh" and TAG_NOTE in note        # 加 tags 之前盖的戳：同样只提醒
    return (len(features), counts, len(problems["uncovered"]), sum(len(problems[k]) for k, _ in WRONG),
            len(pending_findings(root, {f["id"] for f in features}, stamped_ids(features, states, evidence))), missing, old, untagged)


def missing_rows(features):
    """缺卡清单的一行行 → [(功能 id, 标题, 入口数, 入口名)]，按登记表的顺序。"""
    return [(f["id"], f["title"], len(f["picked"]), "、".join(f["refs"])) for f in features]


# 清单类的行最多列这么多：够人扫一眼，多出来的报个数、指到完整清单（大仓库里一列几百行没人读得了）
LIST_CAP = 12
PAGE_NAMES = 5      # 缺卡清单「入口」一列每个功能最多列几个入口名


def more(items, cap, unit="处"):
    """清单类的项只列前 cap 个、多出来的报总数——裸截断会让长清单看起来像已经列全。"""
    return "、".join(items[:cap]) + (" …共 %d %s" % (len(items), unit) if len(items) > cap else "")


def missing_page(rows):
    """缺卡清单 knowledge/cards/缺卡清单.md 的全文。「入口」一列只列前 5 个名字、其余写「共 N 条」：
    三百多个功能、每个几十个入口时，这一列能把文件撑到上百 KB，没法读也没法看全。"""
    L = ["# 知识卡片 · 缺卡清单", "",
         "登记表 [cards.json](../cards.json) 里有、还没有卡的功能。卡片按需写，缺卡不算没做完；要写哪张：`/knowledge-wiki --card <功能 id>`。",
         "",
         "本页由 `kw.py cards --write` 生成，勿手改；每次盖戳时重写，没有缺卡时本页不存在。", "",
         "| 功能 | 标题 | 入口数 | 入口 |", "|---|---|---|---|"]
    L += ["| `%s` | %s | %d | %s |" % (fid, " ".join(title.split()).replace("|", "\\|"), n, head_names(names, PAGE_NAMES))   # 标题里的换行压成空格：不然撑破表格
          for fid, title, n, names in rows]
    return "\n".join(L) + "\n"


def head_names(names, cap):
    """入口名列表（顿号隔开的字符串）只留前 cap 个，其余写「共 N 条」。"""
    parts = names.split("、")
    return "、".join(parts[:cap]) + (" …共 %d 条" % len(parts) if len(parts) > cap else "")


def _check_generated(path, rel, title, noun):
    """已存在的同名文件开头不是引擎生成的抬头就拦下：手写的笔记页不能被删掉或整个换掉。BOM 不影响抬头认定。"""
    head = read_text(path, cap=64).lstrip("﻿")
    if head and not head.startswith(title):
        raise KwError("%s 已存在、且不是引擎生成的%s（手写的同名文件会被删掉或整个换掉）：先把它改名挪走，再 --write" % (rel, noun))


def write_missing(root, rows):
    """把缺卡清单落盘；没有缺卡就删掉它——留着一份过期的清单比没有更糟。手写的同名文件不删不覆盖。"""
    path = Path(root) / MISSING_NAME
    if path.exists():
        _check_generated(path, MISSING_NAME, "# 知识卡片 · 缺卡清单", "缺卡清单")
    if not rows:
        try:
            path.unlink(missing_ok=True)      # 全文件唯一没兜 OSError 的文件系统操作：该是文件的地方是目录时裸栈
        except OSError as e:
            raise KwError("删不了 %s（%s）" % (MISSING_NAME, e))
        return
    write_if_changed(path, missing_page(rows))


def _cell(text):
    return text.replace("|", "\\|")


WS_AUTO = object()      # declared_domains / write_index / index_stale 的 ws 缺省值：按仓库自己的 wiki.json 找工作区


def declared_domains(root, ws=WS_AUTO):
    """登记表里各功能声明的业务域 → {功能 id: 给人看的名字}。没有登记表、没人声明给空；名字取工作区里的 display，没有工作区就是 id。
    ws：按哪个工作区取 display——缺省是仓库 wiki.json 记的那份；命令行上 --workspace 临时覆盖时由调用方把自己找的那份传进来，
    不然索引按 wiki.json 的名字写、同一次调用里别处按覆盖的算，两边对不上。"""
    reg = load_registry(root)
    if reg is None:
        return {}
    if ws is WS_AUTO:
        ws = find_workspace(None, existing_config(root), root)
    out = {}
    for f in reg.get("features", []):
        if isinstance(f, dict) and isinstance(f.get("id"), str) and isinstance(f.get("domain"), str) and f["domain"]:
            out[f["id"]] = display_name(ws, f["domain"])
    return out


def index_page(rows, domains=None):
    """卡片索引 knowledge/cards/index.md 的全文：一张一行（功能 id、标题、标签、位置），文末按标签反查、按业务域反查。
    位置是从索引出发的相对链接（md_path 转义）：档名、模块名里有中文或空格也点得开；没有标签的卡写「—」，也不进反查。
    行按路径排（card_index 给的）、反查按标签排：跑两遍字节相同。domains 是 {功能 id: 业务域的名字}（登记表里声明的），
    一个都没有就不出「业务域 → 卡片」那一节——存量仓库的索引一字不变。"""
    def link(text, rel):
        return "[%s](%s)" % (_cell(text), md_path(rel[len(CARDS_DIR) + 1:]))   # 链接文字也过 _cell：卡路径里的 | 会拆开单元格

    L = ["# 知识卡片 · 索引", "",
         "每张卡开头的标签（功能 id、标题、tags）与卡片的位置，一张一行；文末按标签反查。本页由 `kw.py cards --write` 生成，勿手改；"
         "卡片新增、修改后盖戳时重写，没有卡时本页不存在。", "",
         "| 卡片 | 标题 | 标签 | 位置 |", "|---|---|---|---|"]
    for cid, title, tags, rel in rows:
        if rel.endswith("/"):        # card_index 点名的读不了的子目录：不出链接（链到目录是死链），照实说里面的卡没列
            L.append("| — | — | — | %s（目录读不了，里面的卡没列：修好再 `kw.py cards --write`） |" % _cell(rel))
        else:
            L.append("| `%s` | %s | %s | %s |" % (_cell(cid), _cell(title), "、".join(_cell(t) for t in tags) or "—",
                                                  link(rel[len(CARDS_DIR) + 1:], rel)))
    by_tag = {}
    for cid, _, tags, rel in rows:
        for t in tags:
            by_tag.setdefault(t, []).append(link("`%s`" % cid, rel))
    L += ["", "## 标签 → 卡片", ""]
    L += ["- %s：%s" % (_cell(t), "、".join(ls)) for t, ls in sorted(by_tag.items())] or ["（还没有带标签的卡）"]
    if domains:
        by_dom = {}
        for cid, _, _, rel in rows:
            if cid in domains:
                by_dom.setdefault(domains[cid], []).append(link("`%s`" % cid, rel))
        L += ["", "## 业务域 → 卡片", ""]
        L += ["- %s：%s" % (_cell(d), "、".join(ls)) for d, ls in sorted(by_dom.items())] or ["（登记表里声明了业务域的功能还没有卡）"]
    return "\n".join(L) + "\n"


def write_index(root, ws=WS_AUTO):
    """把卡片索引落盘 → (几张卡, 写之前有没有这个文件)。没有卡就删掉它——与缺卡清单同一条规矩：
    留着一份指向已删卡片的清单比没有更糟（体检的链接检查还会报死链）。ws 的口径见 declared_domains。"""
    path, rows = Path(root) / INDEX_NAME, card_index(root)
    had = path.exists()
    if had:                       # 删除与写入前都做同一道抬头检查：没有卡时手写的同名索引页也不能被静默清掉
        _check_generated(path, INDEX_NAME, "# 知识卡片 · 索引", "卡片索引")
    if not rows:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            raise KwError("删不了 %s（%s）" % (INDEX_NAME, e))
    else:
        write_if_changed(path, index_page(rows, declared_domains(root, ws)))
    return sum(1 for r in rows if not r[3].endswith("/")), had


def index_stale(root, ws=WS_AUTO):
    """盘上的卡片索引该不该重写了：与按现在的卡重写出来的逐字不同、该有而没有、或读不了；没有卡也没有索引 = 一致。
    什么时候会落后：卡片手挪、手删、改了开头的标签没跑 --write，索引被手改。只报不拦——下一遍 --write 就重写。
    ws 的口径见 declared_domains：要和当初写索引用的是同一份工作区，否则业务域的显示名对不上、误报落后。"""
    path, rows = Path(root) / INDEX_NAME, card_index(root)
    if not rows and not path.exists():
        return False
    try:
        # 行尾先统一再比：Windows 上 core.autocrlf 的 checkout 把索引变成 CRLF，内容没动也不该判落后
        return to_lf(path.read_bytes().decode("utf-8", "replace")) != to_lf(index_page(rows, declared_domains(root, ws)))
    except OSError:                           # 读不了（权限、该是文件的地方是目录）：当作落后，--write 会说出原因
        return True


PROPOSE_ROWS = 40    # 默认提议的功能行最多列这么多，其余报个数、指到 --json


def propose_rows(doc, picked_of, controllers=False):
    """默认提议的功能行（一行一个功能）→ [行…]，最多 PROPOSE_ROWS 行，多了末尾加一行「另 N 个」。"""
    out = []
    for f in doc["features"][:PROPOSE_ROWS]:
        names = "、".join(f["entries"])
        extra = "  ← %s" % "、".join(f["entry_controllers"][:3]) if controllers and f.get("entry_controllers") else ""
        out.append("  %s %3d 条入口  %s%s" % (pad(f["id"], 24), picked_of(f), names[:120] + (" …" if len(names) > 120 else ""),
                                            extra))
    if len(doc["features"]) > PROPOSE_ROWS:
        out.append("  … 另 %d 个功能没列（共 %d 个）——完整清单加 --json 看；这么多功能的仓库不要照抄默认提议，"
                   "按 references/cards.md 做聚合提案" % (len(doc["features"]) - PROPOSE_ROWS, len(doc["features"])))
    return out


def _short(module, bases):
    """模块短名：去掉全体模块共有的前缀（yudao-module-）、以及「同名兄弟只有它带」的 -server / -api 后缀；
    不同路径下的同名模块（a/core 与 b/core）带上父目录，剥后缀会与真实模块撞名的（svc 与 svc-server）不剥。"""
    if module in ("", "."):
        return "root"
    parts = module.split("/")
    base = parts[-1]
    common = os.path.commonprefix(sorted(bases)) if bases else ""
    if len(common) >= 4 and common.endswith("-") and base.startswith(common):
        base = base[len(common):]
        bases = [b[len(common):] for b in bases if b.startswith(common)]       # 保持带重复：同名模块的个数就是靠它数的
    names = {}
    for b in bases:
        names[b] = names.get(b, 0) + 1
    for suf in ("-server", "-api", "-core", "-gateway"):
        stem = base[:-len(suf)]
        if base.endswith(suf) and any(b != base and b.startswith(stem + "-") for b in bases):
            # 有同名的兄弟模块（svc-server / svc-api）才说明这是「这一半」的后缀；剥了会与真实模块撞名的（svc 与 svc-server）不剥
            if not names.get(stem):
                return stem
            break
    if names.get(base, 0) > 1 and len(parts) > 1:
        return "%s-%s" % (parts[-2], base)                 # a/core 与 b/core：带上父目录才分得开
    return base


def _fe_tiers(cfg, groups):
    """前端档的 id：约定叫 frontend；用户改了名（web）时按「这一档的入口多半是页面文件」认回来——
    硬编码 frontend 的话，改了名的仓库里前端入口会静默走后端分支、并成一个巨型功能。"""
    fe = set()
    for t in cfg.get("tiers", []):
        tid = t.get("id") if isinstance(t, dict) else None
        if tid == "frontend":
            fe.add(tid)
            continue
        files = [e["file"] for g in groups if g.get("tier") == tid for e in g["entries"]]
        if files and sum(1 for f in files if f.endswith((".vue", ".tsx", ".jsx"))) * 2 > len(files):
            fe.add(tid)
    return fe


def _fe_fid(e, mode):
    """前端入口的功能 id：route 模式按路由前两段；认不出路由（文件路径 trigger、单段路由）或 package 模式
    按 views/pages 之下的目录段；再认不出（pages/**、app/** 这类布局）退到页面文件路径的最后两级目录——
    都不该并进一个 fe-shell。"""
    if mode == "route":
        m = re.match(r"(?:[A-Z]+ )?/([^/]+)/([^/]+)", e["trigger"])
        if m:
            return "fe-%s-%s" % (m.group(1), m.group(2))
    m = re.search(r"/(?:src/)?(?:views|pages)/([^/]+)(?:/([^/]+))?", e["handler"] or e["file"])
    segs = [_kebab(re.sub(r"\.\w+$", "", s)) for s in (m.groups() if m else ()) if s]
    if not segs:
        segs = [_kebab(d) for d in e["file"].split("/")[:-1] if d not in ("src", "views", "pages", "app")][-2:]
    return "fe-" + "-".join(segs) if segs else "fe-shell"


def propose_by(groups, cfg, graph, root, mode="package"):
    """按规则分派的功能草案（替代手写一次性脚本）：后端按「模块 × 域」，前端按 views 的两级目录
    （mode=route 时按路由路径的前两段）。一个功能里带它装了哪些控制器类，切错了能看出来。"""
    index = entry_index(groups)
    fe = _fe_tiers(cfg, groups)
    # 短名的公共前缀只按后端模块算：前端模块（yudao-ui-admin-vue2 这类）与后端不在一个命名体系里，混进来会把前缀打散
    bases = [g["module"].rsplit("/", 1)[-1] for g in groups
             if g["module"] not in ("", ".") and g.get("tier") not in fe]
    raw = {}                    # 折叠前的功能 id → [(入口组, 入口)]：先按原文分桶，折叠后撞了名再拆开
    for g in groups:
        short = _short(g["module"], bases)
        for e in g["entries"]:
            if g.get("tier") in fe:
                fid = _fe_fid(e, mode)
            else:
                m = re.search(r"\.controller\.(?:admin|app)\.([a-z][\w]*)(?:\.|::)", g["group"])
                fid = "%s-%s" % (short, m.group(1)) if m else short
            raw.setdefault(fid, []).append((g, e))
    key_of, taken = {}, set()
    for fid in raw:             # 中文目录折成连字符后撞名（fe-订单管理-list 与 fe-用户中心-list 都折成 fe-list）：加短哈希拆开
        key = _ascii_id(fid)
        if key in taken:
            key = "%s-%s" % (key[:51], short_hash(fid))
            n = 2
            while key in taken:      # 连哈希都撞（理论上）：再带上序号
                key = "%s-%s-%d" % (key[:51], short_hash(fid), n)
                n += 1
        taken.add(key)
        key_of[fid] = key
    features = []
    for fid, picked in sorted(raw.items(), key=lambda kv: key_of[kv[0]]):
        refs = []
        for g, e in picked:
            r = stable_ref(e, index)
            if r not in refs:
                refs.append(r)
        by_group = {}
        for g, _ in picked:     # 按这个桶实际收到的入口数计：只贡献 1 条的大组不该赢过贡献 15 条的小组
            by_group[g["id"]] = by_group.get(g["id"], 0) + 1
        top = max(by_group, key=lambda k: by_group[k]) if by_group else None
        title = ""
        if top:
            g0 = next(g for g in groups if g["id"] == top)
            node = next((graph.nodes[e["handler_id"]] for e in g0["entries"] if e["handler_id"] in graph.nodes), None)
            title = tag_of(root, graph.enclosing_class(node)) if node is not None else ""
        features.append({"id": key_of[fid], "title": title or key_of[fid], "entries": refs,
                         "entry_controllers": sorted({g["group"].rsplit("::", 1)[-1].rsplit(".", 1)[-1]
                                                      for g in (gg for gg, _ in picked)
                                                      if g.get("tier") not in fe})})
    tiers = [t.get("id") for t in cfg.get("tiers", [])]     # 草案盖全部档：只写第一档的话，别的档的入口没归功能也不报
    return {"kw_version": KW_VERSION, "tiers": tiers, "features": features, "skip": {}}


def _cmd_propose(args, root, groups, cfg, graph):
    ws = find_workspace(args, cfg, root)
    if args.by:
        doc = propose_by(groups, cfg, graph, root, args.by)
        if ws:                       # 按工作区的规则起草业务域：认得出的填上，人再改；认不出的不填
            index = entry_index(groups)
            for f in doc["features"]:
                did, _ = match_domain(ws, [e["file"] for r in f["entries"] for _, e in resolve_ref(r, index)], f["title"])
                if did:
                    f["domain"] = did
    else:
        doc = propose_registry(groups, cfg)
    if args.json:
        sys.stdout.write(stable_json(doc))
        return 0
    index = entry_index(groups)

    def picked_of(f):            # 名字解析成入口的条数（按入口 id 去重）：与 cards 命令的口径一致——歧义/重复写法不虚增
        return len({e["id"] for r in dict.fromkeys(f["entries"]) for _, e in resolve_ref(r, index)})

    if args.by:
        out = ["还没有 %s：下面是按「%s」规则分派的草案（%d 个功能）。入口多的功能和控制器类列出来，切错了能看见；"
               "与用户过一遍再改。" % (CARDS_NAME, "模块 × 域" if args.by == "package" else "路由路径", len(doc["features"])), ""]
    else:
        out = ["还没有 %s：下面是默认提议——%s里一个入口组一个功能。" % (
                  CARDS_NAME, "第 %s 档" % "、".join(doc["tiers"]) if doc["tiers"] else "全部入口"),
               "让 agent 读入口注释后提议拆分或合并，用户确认后再写卡。", ""]
    if doc["tiers"] and not args.by:
        rest = sum(len(g["entries"]) for g in groups if g.get("tier") != doc["tiers"][0])
        if groups and not any(g.get("tier") for g in groups):    # 一条入口都没分档：entries.json 是 wiki.json 配档之前扫的，提议是空的
            out += ["注意：wiki.json 配了档（%s），入口索引里还没有档——先重跑 kw.py entries --write 再提议。" % "、".join(doc["tiers"]), ""]
        else:
            out += ["注意：默认提议只盖第一档（%s）；其余 %d 条入口在别的档，功能怎么切要靠聚合提案"
                    "（references/cards.md），确认点 ③ 别漏了它们。" % ("、".join(doc["tiers"]), rest), ""]
    out += propose_rows(doc, picked_of, controllers=True)
    if args.write:
        if not doc["features"]:
            # 空登记表一旦落盘，cards 从此只进状态模式，默认提议再也出不来——先修上游，不落这份文件
            out += ["", "没写 %s：提议是 0 个功能%s——落一份空登记表会把 cards 锁进状态模式。" % (
                CARDS_NAME, "（入口索引多半是 wiki.json 配档之前扫的：先重跑 kw.py entries --write）" if groups
                else "（入口索引里没有入口：先跑 kw.py entries --write）")]
            sys.stdout.write("\n".join(out) + "\n")
            return 3
        res = write_if_changed(root / CARDS_NAME, stable_json(doc))
        write_missing(root, [(f["id"], f["title"], picked_of(f), "、".join(f["entries"])) for f in doc["features"]])
        write_index(root, ws)                  # 盘上可能还有孤儿卡：索引说的是盘上有什么，与登记表在不在无关
        out += ["", "%s：%s" % (CARDS_NAME, "已写入" if res == "written" else "无变化"),
                "缺卡清单也写了（这时每个功能都缺卡）：%s" % MISSING_NAME]
    else:
        out += ["", "（未写文件；确认后加 --write 落盘 %s，再手改）" % CARDS_NAME]
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def registry_impact(root, groups, tiers, moves, ws=None):
    """这一轮扫出来的入口（盘上的 entries.json 还是上一份）对登记表与卡片的影响 → (给人看的几行, 会不会让登记表多出写错的写法)；
    没启用知识卡片返回 None。
    refresh 在落盘前拿它给人看：登记表会写错几处、多少条入口没归功能、哪几张卡的入口索引页链接会断（其中几张 --write 能自动改指）、
    哪几张已有卡的功能换了落盘位置。括号里的「现在」是按盘上那份索引算的。"""
    reg = load_registry(root)
    if reg is None:
        return None
    blank = {"unknown": [], "ambiguous": [], "uncovered": [], "bad_domain": []}
    try:
        # 盘上的索引手改坏了当没有上一份（与 read_index 同一个口径）：refresh 要照样预演，不能反过来被它拦住
        was_feats, was = check_registry(reg, entry_groups(root), tiers, ws) if (root / ENTRIES_NAME).exists() else ([], blank)
    except KwError:
        was_feats, was = [], dict(blank)
    feats, probs = check_registry(reg, groups, tiers, ws)
    live = {g["page"] for g in groups}
    lines = []
    for key, text in (("unknown", "认不出"), ("ambiguous", "同名散在多个文件")):
        if probs[key]:
            lines.append("  登记表会写错——%s %d 处（现在 %d）：%s" % (text, len(probs[key]), len(was[key]), more(probs[key], 6)))
    if probs["uncovered"]:
        lines.append("  会有 %d 条入口没归功能（现在 %d）：%s" % (len(probs["uncovered"]), len(was["uncovered"]), more(probs["uncovered"], 8)))
    broken, auto = [], []
    for f in feats:
        if not (root / f["card"]).is_file():
            continue
        gone = sorted(set(p for _, _, p in page_links(read_text(root / f["card"]), posixpath.dirname(f["card"])) if p not in live))
        if gone:
            broken.append("%s（%s）" % (f["id"], "、".join(p.rsplit("/", 1)[-1] for p in gone)))
            if all(p in moves for p in gone):
                auto.append(f["id"])
    if broken:
        lines.append("  %d 张卡的入口索引页链接会断：%s" % (len(broken), "、".join(broken)))
        lines.append("  其中 %d 张的旧页对得到新页：改完登记表后 cards --write 会自动把链接改指过去（其余的要手改）" % len(auto)
                     if auto else "  旧页都对新页（入口换了类来应答）：这几张要手改链接")
    moved = [(a, f) for a, f in zip(was_feats, feats) if a["card"] != f["card"] and (root / a["card"]).is_file()]
    if moved:
        lines.append("  %d 张卡要挪位置（入口归的模块变了）：%s" % (
            len(moved), "、".join("%s %s → %s" % (f["id"], a["card"].rsplit("/", 1)[-1], f["card"]) for a, f in moved)))
    # 比的是问题集不是总数：等量交换（一条旧的认出来了、另一条新的断了）也会让 --write 半途死在 cards 那步——那违背
    # refresh「--write 会停下，一个文件不写」的承诺
    _ref = lambda probs: {p.rsplit(" → ", 1)[-1] for key in ("unknown", "ambiguous") for p in probs[key]}    # noqa: E731
    worse = bool(_ref(probs) - _ref(was))
    return lines, worse


def cards_check_state(root, groups, tiers, moves, ws=None, ledger_doc=None):
    """不写盘评估卡片当前漂移状态（供 refresh --check / --json 使用）。未启用登记表返回 None。"""
    reg = load_registry(root)
    if reg is None:
        return None
    features, problems = check_registry(reg, groups, tiers, ws)
    evidence = load_evidence(root)
    led = ledger_doc if ledger_doc is not None else ledger_of(root)
    counts, states = {}, []
    stale_ids, invalid_ids, unstamped_ids, drift_ids = [], [], [], []
    for f in features:
        state, _, drift, _ = inspect(
            root, f["card"], f["id"], evidence.get(f["id"]),
            moves=moves, ledger=ledger_slice(led, f["id"]), ws=ws,
        )
        states.append(state)
        counts[state] = counts.get(state, 0) + 1
        if state == "stale":
            stale_ids.append(f["id"])
        elif state == "invalid":
            invalid_ids.append(f["id"])
        elif state == "unstamped":
            unstamped_ids.append(f["id"])
        if drift:
            drift_ids.append(f["id"])
    ids = {f["id"] for f in features}
    _, stray = stray_cards(root, {f["card"] for f in features}, ids)
    unfilled = pending_findings(root, ids, stamped_ids(features, states, evidence))
    wrong = sum(len(problems[k]) for k, _ in WRONG)
    idx_behind = index_stale(root, ws)
    return {
        "total": len(features),
        "counts": counts,
        "stale": stale_ids,
        "invalid": invalid_ids,
        "unstamped": unstamped_ids,
        "line_drift": drift_ids,
        "uncovered": len(problems["uncovered"]),
        "wrong": wrong,
        "findings_pending": unfilled,
        "stray": stray,
        "index_stale": idx_behind,
    }


def page_moves(root):
    """entries.json 里记的「已经消失的索引页 → 它的入口挪去的页」（entries --write 维护）；没有、读不了都当没有。
    cards --write 据此把卡片里的入口索引页链接改指过去；体检、resolve 的说明也拿它说会不会自动改指。"""
    return read_index(root).get("page_moves") or {}


def cmd_cards(args):
    if args.json and args.write:             # --json 先于一切落盘返回：不拦的话打出 JSON、退出码 0，却一个字不写
        raise KwError("--json 只输出结果、不落盘：要写就去掉 --json")
    root, files, cfg, _stack_registry, graph = open_context(args)     # 第 4 个值是栈登记表，cards 用不上；卡登记表是下面的 reg
    prev = root / ENTRIES_NAME
    if not prev.exists():
        raise KwError("缺 %s：先运行 kw.py entries --write" % ENTRIES_NAME)
    groups = entry_groups(root)
    if graph is None:
        raise IndexUnavailable("没有可用的 CodeGraph 索引：登记表按入口名认入口，先运行 codegraph init -y")
    reg = load_registry(root)
    if reg is None:
        if args.brief:
            raise KwError("还没有 %s，--brief 无从谈起：先 kw.py cards 看提议、--write 落盘后再问" % CARDS_NAME)
        return _cmd_propose(args, root, groups, cfg, graph)
    ws = find_workspace(args, cfg, root)
    features, problems = check_registry(reg, groups, [t.get("id") for t in cfg.get("tiers", [])], ws)
    if args.brief:
        feat = next((f for f in features if f["id"] == args.brief), None)
        if feat is None:
            raise KwError("登记表里没有功能 %s" % args.brief)
        sys.stdout.write(brief(root, files, cfg, graph, features, feat, problems, ws))
        return 0

    evidence = load_evidence(root)
    moves = page_moves(root)          # 索引页改名、合并的记录（entries --write 维护）：说明里说 --write 会不会自动改指
    led = ledger_of(root)
    cuts = {f["id"]: ledger_slice(led, f["id"]) for f in features}     # 依赖台账里各功能的切片（没有台账全是 None）
    # 业务域：登记表声明了的算数；没声明的按工作区的规则认一个（只是起草，台账里按 inferred 记）
    guess = {f["id"]: (match_domain(ws, [e["file"] for _, e in f["picked"]], f["title"]) if ws and not f["domain"] else (None, ""))
             for f in features}
    rows, states = [], []
    for f in features:
        states.append(inspect(root, f["card"], f["id"], evidence.get(f["id"]), legacy=args.legacy, moves=moves, ledger=cuts[f["id"]], ws=ws))
        quiet = unmentioned(cuts[f["id"]]["deps"], read_text(root / f["card"])) if cuts[f["id"]] and states[-1][0] == "fresh" else []
        rows.append({"id": f["id"], "title": f["title"], "card": f["card"], "state": states[-1][0],
                     "drift": len(states[-1][2]), "note": states[-1][3], "ledger_unmentioned": [n for _, _, n in quiet],
                     "domain": f["domain"], "domain_guess": guess[f["id"]][0]})
    ids = {f["id"] for f in features}
    missing = [f for f, (state, _, _, _) in zip(features, states) if state == "missing"]   # 不拦，但要点名报、要落盘
    orphans, others = stray_cards(root, {f["card"] for f in features}, ids)
    unfilled = pending_findings(root, ids, stamped_ids(features, [s[0] for s in states], evidence))
    wrong = {k: problems[k] for k, _ in WRONG if problems[k]}
    stale = entries_stale(reg, groups)
    behind = index_stale(root, ws)  # 卡片索引落后不拦（下一遍 --write 就重写）：空跑与 --json 里点出来就够了
    # 缺卡不算没做完：卡片按需写，登记了功能还没人点它写卡是常态
    todo = sum(1 for r in rows if r["state"] in ("stale", "invalid"))
    unstamp = sum(1 for r in rows if r["state"] == "unstamped")
    bad = sum(1 for state, cur, _, _ in states if state == "unstamped" and not cur)      # 其中链接指空（证据、入口索引页）、盖不了戳的
    # 拦住的是六个析取项：卡没写好（stale/invalid）、入口没归功能（uncovered）、盖了戳但问题清单没填、
    # 卡写了但还没盖戳（没盖戳就不会在清单里留位）、放错位置或没写 card: 的卡（它们既盖不了戳，也进不了清单）、
    # 登记表写错（wrong：空跑与 --json 也退 1，不然拿干跑当 CI 闸会假绿）
    blocked = todo or problems["uncovered"] or unfilled or unstamp or others or wrong
    if args.json:
        sys.stdout.write(stable_json({"features": rows, "problems": problems, "orphans": orphans,
                                      "stray": others, "findings_pending": unfilled, "entries_stale": stale,
                                      "index_stale": behind}))
        return 1 if blocked else 0

    counts = {}
    for r in rows:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    total = sum(len(f["picked"]) for f in features)
    uniq = len({e["id"] for f in features for _, e in f["picked"]})
    out = ["知识卡片：%d 个功能、%d 条入口%s（档：%s）；证据指纹：%s" % (
              len(features), uniq,
              "（几份功能共用，重复计是 %d 条）" % total if total != uniq else "",
              "、".join(reg.get("tiers") or []) or "全部", "有" if evidence else "还没有"), ""]
    if rows:
        out.append("  %s %s %s %s" % (pad("功能", 30), pad("状态", 10), pad("入口", 4), "说明（空白 = 没事）"))
        listed = {f["id"] for f in missing[:LIST_CAP]}   # 超过上限也列前 12 张：状态表承诺逐个点名，不能一个名字都不印（其余指到缺卡清单）
        for r, f in zip(rows, features):
            if r["state"] == "missing" and r["id"] not in listed:
                continue
            # 老骨架的提醒与行号漂移并排：--write 会改这张卡，得让人看见
            note = "；".join(x for x in (r["note"], "行号漂移 %d 处，--write 自动改" % r["drift"] if r["drift"] else "") if x)
            out.append("  %s %s %4d  %s" % (pad(r["id"], 30), pad(LABEL[r["state"]], 10), len(f["picked"]), note))
        out += ["", "  合计：" + "、".join("%s %d" % (LABEL[k], counts[k]) for k in LABEL if counts.get(k))]
        old = sum(1 for r in rows if r["state"] == "fresh" and r["note"].startswith("老骨架"))
        if old:                     # 加节之前写的卡：新鲜，只缺后加的节——提醒归提醒，退出码不动
            out.append("  老骨架 %d 张——缺%s，不拦，改到哪张补哪张：重写或下次改这张卡时补上" % (old, ADDED))
        untagged = sum(1 for r in rows if r["state"] == "fresh" and TAG_NOTE in r["note"])
        if untagged:                # 加 tags 之前盖的戳：与老骨架同类，提醒归提醒，退出码不动
            out.append("  缺标签 %d 张——不拦，改到哪张补哪张：在开头加一行 tags 再 --write（补法见 references/write-card.md「补标签」）" % untagged)
        led_stale = sum(1 for r in rows if r["state"] == "stale" and r["note"].startswith(LEDGER_STALE))
        if led_stale:               # 证据没变、依赖的对象变了：说明列里逐张写了怎么核
            out.append("  依赖台账变了 %d 张——第 3、10、11 节照 `kw.py ledger --feature <功能 id>` 核一遍，改完重新盖戳" % led_stale)
        no_led = sum(1 for r in rows if r["state"] == "fresh" and LEDGER_NONE_NOTE in r["note"])
        if no_led:                  # 加台账之前盖的戳：同样只提醒
            out.append("  没记依赖台账摘要 %d 张——不拦，改到哪张重新盖戳哪张：之后台账变了会报过期" % no_led)
        if ws:
            undomain = [f["id"] for f in features if not f["domain"]]
            known = [f["id"] for f in features if not f["domain"] and guess[f["id"]][0]]
            if undomain:
                out.append("  没归业务域 %d 个——不拦：登记表里没写 domain。%s%s" % (
                    len(undomain),
                    ("其中 %d 个按工作区的规则认得出（台账里先按推得的记；要钉死就把 domain 写进 %s）；" % (len(known), CARDS_NAME)) if known else "",
                    "认不出的 %d 个：%s" % (len(undomain) - len(known), more([x for x in undomain if x not in known], LIST_CAP, "个"))
                    if len(undomain) - len(known) else ""))
            else:
                out.append("  业务域：%d 个功能都归了域（登记表声明 %d 个）" % (
                    len(features), sum(1 for f in features if f["domain"])))
        if missing:
            have = read_text(root / MISSING_NAME)       # 与 --write 会写的内容相同才是最新的：手改过登记表它就旧了（行尾统一再比，CRLF 不算漂移）
            full = len(missing) <= LIST_CAP
            if to_lf(have) == to_lf(missing_page(missing_rows(missing))):
                where = "在 %s" % MISSING_NAME
            elif have:
                where = "%s 还是旧的（--write 时重写）%s" % (MISSING_NAME, "，以状态列为准" if full else "")
            else:
                where = "要跑一次 --write 才落盘（%s）" % MISSING_NAME
            out.append("  缺卡 %d 张——不拦，按需写；哪些：%s%s" % (
                len(missing),
                "看上面状态列，含标题与入口的完整清单" if full
                else "上面状态列只列前 %d 张，逐个点名的完整清单看缺卡清单" % LIST_CAP, where))
    for key, text in WRONG:
        if problems[key]:
            out.append("  登记表写错——%s：%s" % (text, more(problems[key], LIST_CAP)))
    if stale:
        out.append("  注意：登记表 tiers 指定的档（%s）在入口索引里一条入口都没有——多半是 wiki.json 配了档、"
                   "%s 还是配档之前扫的：先重跑 kw.py entries --write，不然「没归功能的入口」是空的"
                   % ("、".join(reg.get("tiers") or []), ENTRIES_NAME))
    if problems["uncovered"]:
        out.append("  登记表待补——%d 条入口没归功能：%s%s" % (
            len(problems["uncovered"]), "、".join(problems["uncovered"][:20]),
            " …" if len(problems["uncovered"]) > 20 else ""))
    if orphans:
        out.append("  孤儿卡 %d 张（登记表里已没有这个功能，不自动删——重命名过功能 id 的把卡挪到新 id 下再改开头，"
                   "确认无用的手工删）：%s" % (len(orphans), more(orphans, 10, "张")))
    if others:
        out.append("  位置不对或没写 card: 的卡 %d 张（只报不删，手工挪或补开头）：%s" % (len(others), more(others, 10, "张")))
    if unfilled:
        out.append("  问题清单待填——%d 张卡的发现还没记进 %s：%s" % (
            len(unfilled), FINDINGS_NAME, more(unfilled, LIST_CAP, "张")))
    if unstamp:
        out.append("  待盖戳 %d 张——加 --write 盖戳，问题清单才会给它们留位%s" % (unstamp,
                   "；其中 %d 张链接指空（证据链接或入口索引页链接，见说明列），先改对——--write 不给它们盖戳" % bad if bad else ""))
    if behind:
        out.append("  卡片索引落后于盘上的卡（卡片手挪、手删、改了开头的标签没跑 --write，或索引被手改）：%s（--write 时重写）" % INDEX_NAME)
    if args.legacy:                 # evidence.json 丢了之后的恢复：九节的老卡证明不了自己盖过戳，这次按老骨架对待
        out.append("  --legacy：缺%s的九节卡这次按老骨架对待，盖得上戳（盖完照常提醒补两节）——只给这种恢复用" % ADDED)
    out.append("")

    if not args.write:
        out.append("（未写文件；过期的卡重写、新卡写好之后，加 --write 盖戳、修行号漂移）")
        sys.stdout.write("\n".join(out) + "\n")
        return 1 if blocked else 0
    if wrong:
        raise KwError("登记表写错了，先改 %s 再 --write：%s" % (
            CARDS_NAME, "；".join("%s：%s" % (text, more(problems[k], 5)) for k, text in WRONG if problems[k])))
    # 卡片路径拼自 wiki.json 的 tiers 与登记表的 id：落盘前守住「只写 knowledge/ 之下」
    cards_dir = str((root / CARDS_DIR).resolve()) + os.sep
    outside = [f["card"] for f in features if not str((root / f["card"]).resolve()).startswith(cards_dir)]
    if outside:
        raise KwError("卡片路径越出 %s（wiki.json 里 tiers 的 id 不能带路径分隔符）：%s" % (CARDS_DIR, "、".join(outside[:5])))
    if (root / FINDINGS_NAME).exists():
        read_exact(root / FINDINGS_NAME)        # 问题清单读不了（不是 UTF-8）就什么都先别写：它是人维护的流水
    for f, (state, cur, _, _) in zip(features, states):
        if state in ("unstamped", "fresh") and cur:
            read_exact(root / f["card"])        # 这一轮会写的卡先全部严格读一遍：中途坏一张会把已改的卡留成「卡已改、指纹还是旧的」半写状态
    stamped = repaired = healed = 0
    relinked = []
    # 先留位、后动卡：清单写不了（只读、文末围着栏）时到这里什么都还没改。放到盖戳之后的话，戳已记、待补的行没留，
    # 下一遍 cards 就报「都填了」——这一批的记发现义务静默丢失；先改了别的卡再失败，还会留下「卡已改、指纹还是旧的」半写状态
    fresh = [f["id"] for f, (state, cur, _, _) in zip(features, states) if state == "unstamped" and cur]
    if fresh:
        open_section(root, fresh)
    for f, (state, cur, drift, _) in zip(features, states):
        if state not in ("unstamped", "fresh") or not cur:    # 待盖戳而证据表是空的：链接指空（说明里点了名），不盖
            continue
        path, text = root / f["card"], read_exact(root / f["card"])     # 要写回去：严格解码，坏了就停，不按替换后的内容盖戳
        mended = 0
        if moves:                # 入口索引页链接指向已经挪走的页：先改指（不动行号），再照常修行号漂移、重记指纹
            text, mended = relink_pages(text, posixpath.dirname(f["card"]), root, moves)
            if mended and not drift:
                write_if_changed(path, text)
                LINE_CACHE.clear()
        if drift:
            text = apply_drift(text, drift, posixpath.dirname(f["card"]), root)
            write_if_changed(path, text)
            repaired += len(drift)
            LINE_CACHE.clear()      # 同一轮里后面的卡可能引用这张刚改过的卡：不能拿旧行算指纹
        if state == "unstamped" or drift or mended:
            evidence[f["id"]] = _record(root, text, f["card"], cuts[f["id"]])
            stamped += state == "unstamped"
        if mended:
            relinked.append(f["id"])
        if state == "fresh":
            # 旧引擎修漂移时只改了锚点：卡面上写着旧行号、状态却是新鲜。按锚点把文字改齐——文字变了指纹要重记，但不算新卡
            text, n = heal_labels(text, posixpath.dirname(f["card"]), root)
            if n:
                write_if_changed(path, text)
                LINE_CACHE.clear()      # 与上面漂移分支同一个理由：后面的卡可能引用这张刚改过的卡
                evidence[f["id"]] = _record(root, text, f["card"], cuts[f["id"]])
                healed += n
    # shortcut: 同一轮里后处理的卡改了先记卡引用的行段时，先记的指纹下一轮会误报 stale（模板规定关联节只写名字，低频），接受
    evidence = {k: v for k, v in evidence.items() if k in ids}
    if evidence or (root / EVIDENCE_NAME).exists():
        write_if_changed(root / EVIDENCE_NAME, stable_json(evidence))
    out.append("已写入：盖戳 %d 张，修行号漂移 %d 处%s%s%s。" % (
        stamped, repaired, "；入口索引页链接自动改指 %d 张" % len(relinked) if relinked else "",
        "；链接文字里的行号按锚点改齐 %d 处" % healed if healed else "",
        "；问题清单给这 %d 张卡留了待填的行" % len(fresh) if fresh else ""))
    if relinked:
        out.append("  - " + "、".join(relinked[:20]))
    if args.legacy and stamped:
        out.append("--legacy：这次盖了 %d 张；其中缺后两节的九节卡是按老骨架盖的，下一遍起提醒补两节。" % stamped)
    had = (root / MISSING_NAME).exists()
    write_missing(root, missing_rows(missing))
    out.append("缺卡清单：%s。" % ("%d 张，记在 %s" % (len(missing), MISSING_NAME) if missing
                                else "没有缺卡" + ("，已删 %s" % MISSING_NAME if had else "")))
    n_cards, had = write_index(root, ws)  # 每次盖戳都重写：卡片新增、修改之后索引必须跟上，不靠 agent 记得
    out.append("卡片索引：%s。" % ("%d 张，记在 %s" % (n_cards, INDEX_NAME) if n_cards
                                 else "没有卡" + ("，%s 不留" % INDEX_NAME if had else "")))
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if (blocked or fresh) else 0
