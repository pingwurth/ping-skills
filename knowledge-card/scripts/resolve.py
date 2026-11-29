#!/usr/bin/env python3
"""把用户点的功能对到登记表上：功能 id、入口名，或标题 / 入口名里的词。

用法：python3 resolve.py --repo <仓库> <功能 id | 入口名 | 词> […]
      python3 resolve.py --selftest
只读：knowledge/cards.json、knowledge/entries/entries.json、knowledge/cards/evidence.json。
退出码：0 = 每个词都对上一个功能；1 = 有要用户点的（对上好几个、入口没归功能、没找到）。

引擎在兄弟技能 knowledge-wiki 里，登记表怎么认入口以它为准，这里不重复实现。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True            # 引擎的目录里不留 __pycache__
KW_SCRIPTS = Path(__file__).resolve().parents[2] / "knowledge-wiki" / "scripts"
if not (KW_SCRIPTS / "kw" / "cards.py").is_file():
    raise SystemExit("找不到引擎 %s：knowledge-card 依赖 knowledge-wiki，两个技能要装在同一个 skills 目录下" % KW_SCRIPTS)
sys.path.insert(0, str(KW_SCRIPTS))

from kw.cards import check_registry, entry_index, load_registry, qualified_ref, resolve_ref, spread  # noqa: E402
from kw.evidence import LABEL, inspect, load_evidence  # noqa: E402
from kw.util import ENTRIES_NAME, KwError, entry_groups  # noqa: E402


CARDS_JSON = "knowledge/cards.json"
LISTED = 12                                 # 模糊匹配最多列这么多条入口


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
    """一个功能两行：入口清单；卡的位置与状态。"""
    state, _, _, note = inspect(root, feat["card"], feat["id"], evidence.get(feat["id"]))
    names = "、".join(entry_label(e) for _, e in feat["picked"])
    return ["%s「%s」｜ 入口 %d 条：%s" % (feat["id"], feat["title"], len(feat["picked"]), names[:200] + ("…" if len(names) > 200 else "")),
            "卡 %s：%s%s" % (feat["card"], LABEL[state], "（%s）" % note if note else "")]


def _more(total):
    return ["  …另有 %d 条，换个更具体的词" % (total - LISTED)] if total > LISTED else []


def report(root, evidence, query, kind, feats, hits, reg, features, groups):
    """一个词的结果 → 若干行。"""
    index = entry_index(groups)
    L = ["【%s】" % query]
    if kind == "none":
        return L + ["  登记表和入口索引里都没有。",
                    "  新写的代码先重扫入口：python3 %s entries --repo . --write，再 python3 %s pages --repo . --write，然后重新点"
                    % (KW_SCRIPTS / "kw.py", KW_SCRIPTS / "kw.py"),
                    "  否则换功能 id、入口名或标题里的词；全部功能：python3 %s cards --repo ." % (KW_SCRIPTS / "kw.py")]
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
        L.append("  这个入口登记在不立卡的 `skip` 里。要立卡：从 `skip` 里删掉它，加进一个功能（references/cards.md「登记一个新功能」）")
    else:
        L.append("  入口还没归功能。先登记再写卡：挑出属于这个功能的入口，往 `%s` 的 `features` 里加一项" % CARDS_JSON)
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


def main(argv=None):
    ap = argparse.ArgumentParser(prog="resolve", description="把用户点的功能对到登记表上")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--selftest", action="store_true", help="不读仓库，跑一遍内置用例")
    ap.add_argument("queries", nargs="*", metavar="功能")
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.queries:
        ap.error("要点名功能：功能 id、入口名，或标题里的词")
    root = Path(args.repo).resolve()
    try:
        reg = load_registry(root)
        if reg is None:
            print("还没有 %s：先用 /knowledge-wiki 走到确认点 ③，把功能切好、落登记表" % CARDS_JSON)
            return 1
        if not (root / ENTRIES_NAME).exists():
            print("还没有 %s：先用 /knowledge-wiki 走完阶段 0–3（认识工作空间、扫入口、入口索引）" % ENTRIES_NAME)
            return 1
        groups = entry_groups(root)
        features, _ = check_registry(reg, groups)
        evidence = load_evidence(root)
    except (KwError, OSError, ValueError) as e:
        print("kw: %s" % e)
        return 3
    settled = True
    for i, q in enumerate(args.queries):
        kind, feats, hits = resolve(q, reg, features, groups)
        settled = settled and kind == "feature" and len(feats) == 1
        if i:
            print()
        print("\n".join(report(root, evidence, q, kind, feats, hits, reg, features, groups)))
    return 0 if settled else 1


def selftest():
    """内置用例：手搭一份登记表与入口索引，把 resolve 的每条分支走一遍。不读仓库。"""
    def entry(fid, handler, line, trigger=""):
        return {"id": fid, "handler": handler, "file": "src/" + fid.split("|")[0], "line": line, "trigger": trigger}

    groups = [{"tier": "frontend", "module": "app", "entries": [
        entry("a.rs|1", "trash_plan", 1), entry("a.rs|2", "trash_restore", 2),
        entry("b.rs|1", "read_asset", 3), entry("b.rs|2", "save_asset", 4), entry("b.rs|3", "show_window", 5),
        entry("c.rs|1", "Index", 6), entry("d.rs|1", "Index", 7),
        entry("routes.ts|1", "adminRoutes", 8, "POST /login"), entry("routes.ts|2", "adminRoutes", 9, "GET /me"),
        entry("Reward.java|1", "ReferralRewardExecutor::execute", 10),
        entry("svc/UserController.java|1", "UserController::getUser", 11),      # 不同目录下的同名文件
        entry("api/UserController.java|1", "UserController::getUser", 12),
        {"id": "root|1", "handler": "run", "file": "main.rs", "line": 13, "trigger": ""},      # 仓库根下的文件，与 cmd/main.rs 同名
        {"id": "cmd|1", "handler": "run", "file": "cmd/main.rs", "line": 14, "trigger": ""},
        entry("x.vue|1", "src/x.vue", 1)]}]     # 页面路由：处理函数一栏写的是页面文件的路径
    reg = {"tiers": ["frontend"], "features": [
        {"id": "trash", "title": "回收站", "entries": ["trash_plan", "trash_restore"]},
        {"id": "assets", "title": "配图资产", "entries": ["read_asset", "save_asset", "src/x.vue"]},
        {"id": "new-steps", "title": "新建 / 编辑 Steps", "entries": ["read_asset"]}], "skip": {"show_window": "纯窗口管理"}}

    def run(q):
        features, _ = check_registry(reg, groups)
        kind, feats, hits = resolve(q, reg, features, groups)
        return kind, [f["id"] for f in feats], [shown(e, entry_index(groups)) for _, e in hits]

    bad = 0

    def ok(got, want, name):
        nonlocal bad
        bad += got != want
        print("  %s %s" % ("✓" if got == want else "✗ 得到 %r" % (got,), name))

    print("resolve:")
    ok(run("trash"), ("feature", ["trash"], []), "功能 id")
    ok(run("TRASH_RESTORE"), ("feature", ["trash"], ["trash_restore"]), "入口名，大小写随手敲")
    ok(run("read_asset"), ("feature", ["assets", "new-steps"], ["read_asset"]), "一条入口归在几个功能")
    ok(run("src/x.vue"), ("feature", ["assets"], ["src/x.vue"]), "没有处理函数的入口写文件路径")
    ok(run("get /me"), ("new", [], ["adminRoutes GET /me"]), "HTTP 路由，大小写随手敲")
    ok(run("回收"), ("feature", ["trash"], []), "标题里的词")
    ok(run("STEP"), ("feature", ["new-steps"], []), "id 里的词")
    ok(run("save_"), ("feature", ["assets"], ["save_asset"]), "入口名里的词，对上已登记的功能")
    ok(run("show_window"), ("skipped", [], ["show_window"]), "登记在 skip 里")
    ok(run("c.rs::Index"), ("new", [], ["Index"]), "入口没归功能")
    feat_all, _ = check_registry(reg, groups)
    kind, feats, hits = resolve("c.rs::Index", reg, feat_all, groups)
    ok(kind == "new" and '"entries": ["c.rs::Index"]' in "\n".join(
        report(None, None, "c.rs::Index", kind, feats, hits, reg, feat_all, groups)), True,
       "新登记的起手：带处理函数的入口直接带文件名，不怕以后别处重名")
    ok(run("Index"), ("ambiguous", [], ["Index", "Index"]), "同名入口散在多个文件")
    ok(run("zzz"), ("none", [], []), "都没找到")
    ok(run("POST /login"), ("new", [], ["adminRoutes POST /login"]),
       "HTTP 路由只报路由那一条，不带上同一个处理函数的别的路由")
    ok(run("ReferralReward"), ("new", [], ["ReferralRewardExecutor::execute"]), "类名里的词，对到入口")
    ok(run("referralrewardexecutor::execute"), ("new", [], ["ReferralRewardExecutor::execute"]), "带类名的入口名，大小写随手敲")
    ok(run("UserController.java::getUser"), ("ambiguous", [], ["UserController::getUser", "UserController::getUser"]),
       "不同目录下的同名文件：只写文件名还是有歧义")
    ok(run("src/api/UserController.java::getUser"), ("new", [], ["UserController::getUser"]),
       "不同目录下的同名文件：写全路径分得开")
    kind, feats, hits = resolve("src/api/UserController.java::getUser", reg, feat_all, groups)
    ok('"entries": ["src/api/UserController.java::getUser"]' in "\n".join(
        report(None, None, "src/api/UserController.java::getUser", kind, feats, hits, reg, feat_all, groups)), True,
       "新登记的起手：文件名分不开时直接给全路径")
    ok(run("./main.rs::run"), ("new", [], ["run"]), "仓库根下的文件与别处的同名文件：写 ./main.rs::入口名分得开")
    kind, feats, hits = resolve("./main.rs::run", reg, feat_all, groups)
    ok('"entries": ["./main.rs::run"]' in "\n".join(
        report(None, None, "./main.rs::run", kind, feats, hits, reg, feat_all, groups)), True,
       "新登记的起手：仓库根下的文件给 ./ 开头的全路径")
    kind, feats, hits = resolve("run", reg, feat_all, groups)
    lines = "\n".join(report(None, None, "run", kind, feats, hits, reg, feat_all, groups))
    ok(kind == "ambiguous" and "- ./main.rs::run（main.rs:L13）" in lines and "- cmd/main.rs::run（cmd/main.rs:L14）" in lines, True,
       "同名入口散在多个文件时，每一条都给出它自己分得开的写法，不让人去猜")
    print("id_hint:")
    ok([id_hint(x) for x in ("trash_restore", "Handlers::CreatePublication", "proto/billing/v1/billing.proto", "__")],
       ["trash-restore", "create-publication", "billing", "feature"], "入口名折成 id")
    print("resolve 自检：%s" % ("全部通过" if not bad else "%d 项失败" % bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
