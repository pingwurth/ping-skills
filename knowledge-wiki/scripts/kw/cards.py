"""知识卡片：功能登记表与 `cards` 命令。

卡片本身由 agent 按需写（SKILL.md 的「写卡」）。这里管两件事：
哪个功能包含哪些入口（`knowledge/cards.json`）、卡片的状态表与 `--write`。
给 agent 的起点材料在 `brief`，过没过期的判定在 `evidence`。"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from pathlib import Path

from .brief import brief
from .entries import module_slug
from .evidence import LABEL, apply_drift, evidence_of, inspect, load_evidence, stray_cards, text_hash
from .findings import open_section, pending_findings
from .stacks import existing_config, open_context, pad
from .util import (CARDS_DIR, CARDS_NAME, ENTRIES_NAME, EVIDENCE_NAME, FINDINGS_NAME, KW_VERSION, LINE_CACHE, MISSING_NAME,
    IndexUnavailable, KwError, entry_groups, read_exact, read_text, short_hash, stable_json, write_if_changed)


ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")

# 登记表写错的五类（写错了就不给 --write）；uncovered 只是待补
WRONG = (("bad_id", "功能 id 不合规（只能小写字母、数字、连字符）"), ("dup", "功能 id 重复"),
         ("unknown", "认不出的入口"), ("ambiguous", "同名入口散在多个文件，要写成「文件名::入口名」；不同目录下还有同名文件时写全路径「文件路径::入口名」，仓库根下的文件写「./文件名::入口名」"),
         ("bad_tier", "功能声明的 tier 不是 wiki.json 里 tiers 的 id"))


def load_registry(root):
    """读 knowledge/cards.json；没有返回 None，坏了抛 KwError。"""
    path = Path(root) / CARDS_NAME
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))       # 记事本存出来的 JSON 带 BOM：与 wiki.json、entries.json 一样认
    except ValueError as e:
        raise KwError("%s 不是合法 JSON：%s" % (CARDS_NAME, e))
    if not isinstance(doc, dict) or not isinstance(doc.get("features", []), list) \
            or not isinstance(doc.get("skip", {}), dict):
        raise KwError("%s 里 features 要是列表、skip 要是对象" % CARDS_NAME)
    return doc


def root_path(file):
    """仓库根下的文件写成 ./main.rs：不带目录的话，它的「全路径」和文件名是同一个写法，分不开。"""
    return file if "/" in file else "./" + file


def entry_index(groups):
    """入口的三本字典，键依次是入口名、「文件名::入口名」、文件路径（只收没有处理函数的入口）。
    不同目录下的同名文件靠「文件名::入口名」还是分不开，所以带全路径的写法也登记一条。"""
    by_name, by_qual, by_file = {}, {}, {}
    for g in groups:
        for e in g["entries"]:
            name = e["handler"].rsplit("::", 1)[-1]
            if name:
                by_name.setdefault(name, []).append((g, e))
                base = "%s::%s" % (e["file"].rsplit("/", 1)[-1], name)
                by_qual.setdefault(base, []).append((g, e))
                full = "%s::%s" % (root_path(e["file"]), name)
                if full != base:
                    by_qual.setdefault(full, []).append((g, e))
            else:
                by_file.setdefault(e["file"], []).append((g, e))
    return by_name, by_qual, by_file


def spread(hits):
    """同名入口散在多个文件：登记时要写成「文件名::入口名」（不同目录下还有同名文件时写全路径）。同一个文件里重名不算（按平台各写一份的命令）。"""
    return len({e["file"] for _, e in hits}) > 1


def qualified_ref(entry, index):
    """带文件名的写法「文件名::入口名」；不同目录下还有同名文件时写全路径。"""
    name = entry["handler"].rsplit("::", 1)[-1]
    qual = "%s::%s" % (entry["file"].rsplit("/", 1)[-1], name)
    return qual if not spread(index[1].get(qual, [])) else "%s::%s" % (root_path(entry["file"]), name)


def ref_of(entry, index):
    """一条入口在登记表里的写法：入口名；重名时带文件名，不同目录下还有同名文件时带全路径；没有处理函数的写文件路径。"""
    name = entry["handler"].rsplit("::", 1)[-1]
    if not name:
        return entry["file"]
    return qualified_ref(entry, index) if spread(index[0].get(name, [])) else name


def resolve_ref(ref, index):
    """登记表里的一条 → [(入口组, 入口)]；认不出来是空列表。算不算歧义由调用方按 `spread` 判。"""
    by_name, by_qual, by_file = index
    if "::" in ref:
        return by_qual.get(ref, [])
    return by_name.get(ref) or by_file.get(ref) or []


def card_path(feature_id, picked, declared=None):
    """knowledge/cards/[档/][模块/]<id>.md；入口跨了模块就没有模块这一层。
    declared：登记表里这个功能显式声明的档。跨档的功能不声明的话，落在哪一档取决于
    登记表里哪条入口排在前面——调整 entries 顺序卡片就会「放错位置」，所以可以显式写死。"""
    tier = declared or (picked[0][0].get("tier") if picked else None)
    mods = {g["module"] for g, _ in picked}
    mslug = module_slug(sorted(mods)[0]) if len(mods) == 1 else ""
    return "/".join(p for p in (CARDS_DIR, tier, mslug, feature_id + ".md") if p)


def tier_ids(root):
    """wiki.json 里档的 id。没有配置、或配置手改坏了就当没给——档名还会按入口组实际归的档再核一遍。"""
    return [t.get("id") for t in existing_config(root).get("tiers", [])]


def check_registry(reg, groups, tiers=()):
    """核对登记表。→ (features, problems)。

    features 每项带 id、title、refs（登记表里的写法）、picked（[(入口组, 入口)]）、card（卡片路径）、wrong（这个功能上写错了什么）。
    tiers：wiki.json 里档的 id。功能声明的 tier 要是档的 id——拼错的档名会落出一个各处都不报的孤儿目录；
    没给 tiers 时按入口组实际归的档核（体检与 resolve 不读配置，走的也是这条路，不能只有 cards 命令拦）。
    problems：unknown 认不出、ambiguous 有歧义、bad_id、dup、bad_tier、uncovered 没归功能的入口。
    uncovered 只是待补，其余五类是写错了——写错了就不给 --write。"""
    index = entry_index(groups)
    problems = {"unknown": [], "ambiguous": [], "bad_id": [], "dup": [], "bad_tier": [], "uncovered": []}
    known = {g.get("tier") for g in groups} | set(tiers or ())      # 档的 id：入口组实际用到的，加上调用方给的（wiki.json 的 tiers）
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
            wrong.append("入口 %s 同名散在多个文件，要写成「文件名::入口名」" % ref)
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
        if tier is not None and (not isinstance(tier, str) or (tier and tier not in known)):
            problems["bad_tier"].append("%s → %s" % (fid, tier))
            wrong.append("声明的 tier %s 不是 wiki.json 里 tiers 的 id" % (tier,))
            tier = None                      # 卡落回入口自己那一档，不落出一个谁都不报的孤儿目录
        picked, ids = [], set()
        refs = f.get("entries", []) if isinstance(f, dict) else []
        for ref in refs if isinstance(refs, list) else []:
            for g, e in take(ref, fid, wrong):
                if e["id"] not in ids:
                    ids.add(e["id"])
                    picked.append((g, e))
        covered.update(ids)
        features.append({"id": fid, "title": (f.get("title") if isinstance(f, dict) else "") or fid,
                         "refs": refs, "picked": picked, "card": card_path(fid, picked, tier), "wrong": wrong})
    for ref in reg.get("skip", {}):
        covered.update(e["id"] for _, e in take(ref, "skip", []))
    want = set(reg.get("tiers") or [])
    for g in groups:
        if want and g.get("tier") not in want:
            continue
        for e in g["entries"]:
            if e["id"] not in covered:
                problems["uncovered"].append(ref_of(e, index))
    problems["uncovered"] = sorted(set(problems["uncovered"]))
    return features, problems


def propose_registry(groups, cfg):
    """默认提议：第一档里一个入口组一个功能（没配 tiers 就覆盖全部入口）。"""
    tiers = [t.get("id") for t in cfg.get("tiers", [])][:1]
    picked = [g for g in groups if not tiers or g.get("tier") == tiers[0]]
    index = entry_index(groups)

    def kebab(s):            # PingController、DemoSeataAccountRpcController → ping-controller、demo-seata-account-rpc-controller
        s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", s)
        return re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "-", s).lower()

    noise = ("src", "views", "pages")        # 人人都有的目录名：带进 id 只会变长（web-antd-src-views-crm-product-index）

    def ascii_id(s):          # 功能 id 只能是小写字母、数字、连字符：中文目录名（src/views/订单管理）折成连字符
        return re.sub(r"[^0-9a-z]+", "-", s.lower()).strip("-")[:60] or "feature"

    def dirs_of(g, full):
        return [d for d in g["group"].split("/")[:-1] if full or d not in noise]

    def stem(g, up, full):      # 组名；up 是带上几级父目录
        dirs = dirs_of(g, full)
        return "-".join(dirs[len(dirs) - up:] + [kebab(g["group_name"].rsplit(".", 1)[0])])
    level = {g["id"]: 0 for g in picked}
    full = {g["id"]: False for g in picked}
    ids = {g["id"]: ascii_id(stem(g, 0, False)) for g in picked}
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
            ids[gid] = ascii_id(stem(g, level[gid], full[gid]))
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
        for e in g["entries"]:                # 同一文件里重名的入口（按平台各写一份的命令）只登记一次
            ref = ref_of(e, index)
            if ref not in refs:
                refs.append(ref)
        features.append({"id": ids[g["id"]], "title": stem(g, level[g["id"]], full[g["id"]]), "entries": refs})
    return {"kw_version": KW_VERSION, "tiers": tiers, "features": features, "skip": {}}


def cards_summary(root, groups):
    """体检用的一眼数 → (功能数, {状态: 数量}, 没归功能的入口数, 登记表写错的处数, 发现没记进问题清单的卡数, 缺卡的功能 id)；
    没启用返回 None。登记表写错的那几类 cards 命令会拦 --write，这里也要报——不然体检说 ok、别的命令却进不去。"""
    reg = load_registry(root)
    if reg is None:
        return None
    features, problems = check_registry(reg, groups, tier_ids(root))
    evidence = load_evidence(root)
    counts, stamped, missing = {}, set(), []
    for f in features:
        state = inspect(root, f["card"], f["id"], evidence.get(f["id"]))[0]
        counts[state] = counts.get(state, 0) + 1
        if state == "missing":
            missing.append(f["id"])
        if f["id"] in evidence and state != "missing":      # 只算盖过戳的卡：盖戳时才在问题清单里给它留位
            stamped.add(f["id"])
    return (len(features), counts, len(problems["uncovered"]), sum(len(problems[k]) for k, _ in WRONG),
            len(pending_findings(root, {f["id"] for f in features}, stamped)), missing)


def missing_rows(features):
    """缺卡清单的一行行 → [(功能 id, 标题, 入口数, 入口名)]，按登记表的顺序。"""
    return [(f["id"], f["title"], len(f["picked"]), "、".join(f["refs"])) for f in features]


def missing_page(rows):
    """缺卡清单 knowledge/cards/缺卡清单.md 的全文。"""
    L = ["# 知识卡片 · 缺卡清单", "",
         "登记表 [cards.json](../cards.json) 里有、还没有卡的功能。卡片按需写，缺卡不算没做完；要写哪张：`/knowledge-wiki --card <功能 id>`。",
         "",
         "本页由 `kw.py cards --write` 生成，勿手改；每次盖戳时重写，没有缺卡时本页不存在。", "",
         "| 功能 | 标题 | 入口数 | 入口 |", "|---|---|---|---|"]
    L += ["| `%s` | %s | %d | %s |" % (fid, title.replace("|", "\\|"), n, names) for fid, title, n, names in rows]
    return "\n".join(L) + "\n"


def write_missing(root, rows):
    """把缺卡清单落盘；没有缺卡就删掉它——留着一份过期的清单比没有更糟。"""
    path = Path(root) / MISSING_NAME
    if not rows:
        if path.exists():
            path.unlink()
        return
    write_if_changed(path, missing_page(rows))


def _cmd_propose(args, root, groups, cfg):
    doc = propose_registry(groups, cfg)
    if args.json:
        sys.stdout.write(stable_json(doc))
        return 0
    index = entry_index(groups)

    def picked_of(f):            # 名字解析成入口的条数：同名入口散在几处就算几条——落盘后再看 cards，两边的口径要一致
        return sum(len(resolve_ref(r, index)) for r in dict.fromkeys(f["entries"]))

    out = ["还没有 %s：下面是默认提议——%s里一个入口组一个功能。" % (
              CARDS_NAME, "第 %s 档" % "、".join(doc["tiers"]) if doc["tiers"] else "全部入口"),
           "让 agent 读入口注释后提议拆分或合并，用户确认后再写卡。", ""]
    if doc["tiers"]:
        rest = sum(len(g["entries"]) for g in groups if g.get("tier") != doc["tiers"][0])
        if groups and not any(g.get("tier") for g in groups):    # 一条入口都没分档：entries.json 是 wiki.json 配档之前扫的，提议是空的
            out += ["注意：wiki.json 配了档（%s），入口索引里还没有档——先重跑 kw.py entries --write 再提议。" % "、".join(doc["tiers"]), ""]
        else:
            out += ["注意：默认提议只盖第一档（%s）；其余 %d 条入口在别的档，功能怎么切要靠聚合提案"
                    "（references/cards.md），确认点 ③ 别漏了它们。" % ("、".join(doc["tiers"]), rest), ""]
    for f in doc["features"]:
        names = "、".join(f["entries"])
        out.append("  %s %3d 条入口  %s" % (pad(f["id"], 24), picked_of(f), names[:160] + (" …" if len(names) > 160 else "")))
    if args.write:
        res = write_if_changed(root / CARDS_NAME, stable_json(doc))
        write_missing(root, [(f["id"], f["title"], picked_of(f), "、".join(f["entries"])) for f in doc["features"]])
        out += ["", "%s：%s" % (CARDS_NAME, "已写入" if res == "written" else "无变化"),
                "缺卡清单也写了（这时每个功能都缺卡）：%s" % MISSING_NAME]
    else:
        out += ["", "（未写文件；确认后加 --write 落盘 %s，再手改）" % CARDS_NAME]
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def cmd_cards(args):
    root, files, cfg, registry, graph = open_context(args)
    prev = root / ENTRIES_NAME
    if not prev.exists():
        raise KwError("缺 %s：先运行 kw.py entries --write" % ENTRIES_NAME)
    groups = entry_groups(root)
    if graph is None:
        raise IndexUnavailable("没有可用的 CodeGraph 索引：登记表按入口名认入口，先运行 codegraph init -y")
    reg = load_registry(root)
    if reg is None:
        return _cmd_propose(args, root, groups, cfg)
    features, problems = check_registry(reg, groups, [t.get("id") for t in cfg.get("tiers", [])])
    if args.brief:
        feat = next((f for f in features if f["id"] == args.brief), None)
        if feat is None:
            raise KwError("登记表里没有功能 %s" % args.brief)
        sys.stdout.write(brief(root, files, cfg, graph, features, feat, problems))
        return 0

    evidence = load_evidence(root)
    rows, states = [], []
    for f in features:
        states.append(inspect(root, f["card"], f["id"], evidence.get(f["id"])))
        rows.append({"id": f["id"], "title": f["title"], "card": f["card"], "state": states[-1][0],
                     "drift": len(states[-1][2]), "note": states[-1][3]})
    ids = {f["id"] for f in features}
    missing = [f for f, (state, _, _, _) in zip(features, states) if state == "missing"]   # 不拦，但要点名报、要落盘
    orphans, others = stray_cards(root, {f["card"] for f in features}, ids)
    unfilled = pending_findings(root, ids, {            # 只算盖过戳的卡：盖戳时才在问题清单里给它留位
        f["id"] for f, (state, _, _, _) in zip(features, states) if f["id"] in evidence and state != "missing"})
    wrong = {k: problems[k] for k, _ in WRONG if problems[k]}
    # 缺卡不算没做完：卡片按需写，登记了功能还没人点它写卡是常态
    todo = sum(1 for r in rows if r["state"] in ("stale", "invalid"))
    unstamp = sum(1 for r in rows if r["state"] == "unstamped")
    bad = sum(1 for state, cur, _, _ in states if state == "unstamped" and not cur)      # 其中证据链接指空、盖不了戳的
    # 拦住的三道闸：卡没写好、盖了戳但问题清单没填、卡写了但还没盖戳（没盖戳就不会在清单里留位）；
    # 放错位置或没写 card: 的卡也一样——它们既盖不了戳，也进不了清单
    blocked = todo or problems["uncovered"] or unfilled or unstamp or others
    if args.json:
        sys.stdout.write(stable_json({"features": rows, "problems": problems, "orphans": orphans,
                                      "stray": others, "findings_pending": unfilled}))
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
        for r, f in zip(rows, features):
            note = r["note"] or ("行号漂移 %d 处，--write 自动改" % r["drift"] if r["drift"] else "")
            out.append("  %s %s %4d  %s" % (pad(r["id"], 30), pad(LABEL[r["state"]], 10), len(f["picked"]), note))
        out += ["", "  合计：" + "、".join("%s %d" % (LABEL[k], counts[k]) for k in LABEL if counts.get(k))]
        if missing:
            have = read_text(root / MISSING_NAME)       # 与 --write 会写的内容逐字相同才是最新的：手改过登记表它就旧了
            if have == missing_page(missing_rows(missing)):
                where = "在 %s" % MISSING_NAME
            elif have:
                where = "%s 还是旧的（--write 时重写），以状态列为准" % MISSING_NAME
            else:
                where = "要跑一次 --write 才落盘（%s）" % MISSING_NAME
            out.append("  缺卡 %d 张——不拦，按需写；哪些看上面状态列，含标题与入口的完整清单%s" % (len(missing), where))
    for key, text in WRONG:
        if problems[key]:
            out.append("  登记表写错——%s：%s" % (text, "、".join(problems[key][:12])))
    if problems["uncovered"]:
        out.append("  登记表待补——%d 条入口没归功能：%s%s" % (
            len(problems["uncovered"]), "、".join(problems["uncovered"][:20]),
            " …" if len(problems["uncovered"]) > 20 else ""))
    if orphans:
        out.append("  孤儿卡 %d 张（登记表里已没有这个功能，不自动删——重命名过功能 id 的把卡挪到新 id 下再改开头，"
                   "确认无用的手工删）：%s" % (len(orphans), "、".join(orphans[:10])))
    if others:
        out.append("  位置不对或没写 card: 的卡 %d 张（只报不删，手工挪或补开头）：%s" % (len(others), "、".join(others[:10])))
    if unfilled:
        out.append("  问题清单待填——%d 张卡的发现还没记进 %s：%s" % (
            len(unfilled), FINDINGS_NAME, "、".join(unfilled[:12]) + (" …" if len(unfilled) > 12 else "")))
    if unstamp:
        out.append("  待盖戳 %d 张——加 --write 盖戳，问题清单才会给它们留位%s" % (unstamp,
                   "；其中 %d 张证据链接指空（见说明列），先改对——--write 不给它们盖戳" % bad if bad else ""))
    out.append("")

    if not args.write:
        out.append("（未写文件；过期的卡重写、新卡写好之后，加 --write 盖戳、修行号漂移）")
        sys.stdout.write("\n".join(out) + "\n")
        return 1 if blocked else 0
    if wrong:
        raise KwError("登记表写错了，先改 %s 再 --write：%s" % (
            CARDS_NAME, "；".join("%s：%s" % (text, "、".join(problems[k][:5])) for k, text in WRONG if problems[k])))
    # 卡片路径拼自 wiki.json 的 tiers 与登记表的 id：落盘前守住「只写 knowledge/ 之下」
    cards_dir = str((root / CARDS_DIR).resolve()) + os.sep
    outside = [f["card"] for f in features if not str((root / f["card"]).resolve()).startswith(cards_dir)]
    if outside:
        raise KwError("卡片路径越出 %s（wiki.json 里 tiers 的 id 不能带路径分隔符）：%s" % (CARDS_DIR, "、".join(outside[:5])))
    if (root / FINDINGS_NAME).exists():
        read_exact(root / FINDINGS_NAME)        # 问题清单读不了（不是 UTF-8）就什么都先别写：它是人维护的流水
    stamped = repaired = 0
    fresh = []                                   # 这一批新写、刚盖上戳的卡：问题清单要给它们留位
    for f, (state, cur, drift, _) in zip(features, states):
        if state not in ("unstamped", "fresh") or not cur:    # 待盖戳而证据表是空的：证据链接指空（说明里点了名），不盖
            continue
        path, text = root / f["card"], read_exact(root / f["card"])     # 要写回去：严格解码，坏了就停，不按替换后的内容盖戳
        if drift:
            text = apply_drift(text, drift, posixpath.dirname(f["card"]), root)
            write_if_changed(path, text)
            repaired += len(drift)
            LINE_CACHE.clear()      # 同一轮里后面的卡可能引用这张刚改过的卡：不能拿旧行算指纹
        if state == "unstamped" or drift:
            evidence[f["id"]] = {"card": text_hash(text), "evidence": evidence_of(root, text, f["card"])}
            stamped += state == "unstamped"
        if state == "unstamped":
            fresh.append(f["id"])
    evidence = {k: v for k, v in evidence.items() if k in ids}
    if evidence or (root / EVIDENCE_NAME).exists():
        write_if_changed(root / EVIDENCE_NAME, stable_json(evidence))
    if fresh:
        open_section(root, fresh)
    out.append("已写入：盖戳 %d 张，修行号漂移 %d 处%s。" % (
        stamped, repaired, "；问题清单给这 %d 张卡留了待填的行" % len(fresh) if fresh else ""))
    had = (root / MISSING_NAME).exists()
    write_missing(root, missing_rows(missing))
    out.append("缺卡清单：%s。" % ("%d 张，记在 %s" % (len(missing), MISSING_NAME) if missing
                                else "没有缺卡" + ("，已删 %s" % MISSING_NAME if had else "")))
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if (blocked or fresh) else 0
