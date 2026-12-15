"""工作区：多个仓库共用的一份配置——仓库清单、业务域（id、显示名、别名、怎么认）、标签词表、跨仓库身份、规则参数。

归人维护（LLM 可以提建议，不直接写）。位置由 `--workspace` 给，或写在仓库的 `wiki.json` 里（`workspace`，相对仓库根）。
这里只有：读与校验、一个功能按规则归哪个业务域、一个词是不是哪个业务域、标签对词表的提醒。
只依赖 util；读登记表、写台账、出索引的各管各的。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .util import KwError, matches

WS_NAME = "kw-workspace.json"
DOMAIN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,59}\Z")
DOMAIN_KEYS = ("id", "display", "aliases", "packages", "title_words")
LIST_KEYS = ("aliases", "packages", "title_words")
TOP_KEYS = ("name", "domains", "vocab", "repos", "identity", "rules")
VOCAB_CAP = 40                # brief 里词表的规范名最多列这么多
WHERE_FILE = "__file__"        # 读进来的工作区带着它：工作区文件自己的路径（仓库清单里的相对路径从它算）


def shape_problems(doc):
    """工作区文件的形状 → [问题…]，空列表是合法。自检拿它喂各种坏形状。"""
    if not isinstance(doc, dict):
        return ["要是一个对象"]
    out = ["不认识的键：%s" % k for k in doc if k not in TOP_KEYS]
    if "name" in doc and not (isinstance(doc["name"], str) and doc["name"]):
        out.append("name 要是非空的字符串")
    domains = doc.get("domains", [])
    if not isinstance(domains, list):
        out.append("domains 要是列表（每个业务域一项）")
        domains = []
    seen, owner = set(), {}
    for d in domains:
        if not isinstance(d, dict):
            out.append("业务域要是对象（id、display、aliases、packages、title_words）")
            continue
        did = d.get("id")
        if not (isinstance(did, str) and DOMAIN_ID.match(did or "")):
            out.append("业务域的 id 只能是小写字母、数字、连字符，现在是 %r" % (did,))
        elif did in seen:
            out.append("业务域 id 重复：%s" % did)
        else:
            seen.add(did)
        # 按名字查业务域（resolve、dd.py cards --domain）靠的是 id / display / 别名里恰好对一个：跨域重名就分不清是谁的，
        # 读进来就拦下——以前按文件顺序取第一个命中，另一个域的卡被静默排除
        for n in [did, d.get("display")] + (d.get("aliases", []) if isinstance(d.get("aliases"), list) else []):
            key = n.strip().lower() if isinstance(n, str) else None
            if key and isinstance(did, str):
                if key in owner and owner[key] != did:
                    out.append("业务域 %s 与 %s 共用名字「%s」：id、display、别名不能跨域重名，按名字查业务域会有歧义" % (owner[key], did, n))
                else:
                    owner.setdefault(key, did)
        if "display" in d and not (isinstance(d["display"], str) and d["display"]):
            out.append("业务域 %s 的 display 要是非空的字符串" % (did,))
        for k in LIST_KEYS:
            v = d.get(k, [])
            if not (isinstance(v, list) and all(isinstance(x, str) and x for x in v)):
                out.append("业务域 %s 的 %s 要是非空字符串的列表" % (did, k))
        out += ["业务域 %s 里不认识的键：%s" % (did, k) for k in d if k not in DOMAIN_KEYS]
    vocab = doc.get("vocab", {})
    if not isinstance(vocab, dict):
        out.append("vocab 要是对象（规范名 → [别名…]）")
    else:
        out += ["vocab 的 %s：别名要是字符串的列表" % k for k, v in vocab.items()
                if not (isinstance(v, list) and all(isinstance(x, str) and x for x in v))]
    repos = doc.get("repos", [])
    if not isinstance(repos, list):
        out.append("repos 要是列表（每个仓库一项：id、path）")
        repos = []
    seen_repos = set()
    for r in repos:
        if not isinstance(r, dict) or not (isinstance(r.get("id"), str) and r["id"]) or not (isinstance(r.get("path"), str) and r["path"]):
            out.append("仓库清单的每一项要有非空的 id 与 path")
        else:
            if r["id"] in seen_repos:   # 重复 id 让 merge 的 loaded[rid] 后写覆盖前写，静默丢整仓
                out.append("仓库清单的 id（%s）重复：合并视图里后一个仓库会盖掉前一个，改成不同的 id" % r["id"])
            if ":" in r["id"]:          # ident 的「仓库:节点」与 merge_markdown 的「仓库:功能」都按冒号切，带冒号的 id 会被切错
                out.append("仓库 id（%s）里不能有冒号：跨仓库身份与合并视图按「仓库:节点」解析" % r["id"])
            seen_repos.add(r["id"])
            out += ["仓库 %s 里不认识的键：%s" % (r["id"], k) for k in r if k not in ("id", "path")]
    if "identity" in doc and not (isinstance(doc["identity"], dict)
                                  and all(isinstance(k, str) and isinstance(v, str) for k, v in doc["identity"].items())):
        out.append("identity 要是对象（节点 id → 身份，都是字符串）")
    rules = doc.get("rules", {})
    if not (isinstance(rules, dict) and all(isinstance(v, dict) for v in rules.values())):
        out.append("rules 要是对象（规则名 → 参数对象）")
    return out


def load(path):
    """读工作区文件、校验形状 → dict（多一个 `__file__` 记它自己的路径）。读不了、形状坏了抛 KwError（一句话）。"""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise KwError("工作区 %s 读不了（%s）" % (path, e))
    except ValueError as e:
        raise KwError("工作区 %s 不是合法的 JSON：%s" % (path, e))
    bad = shape_problems(raw)
    if bad:
        raise KwError("工作区 %s 的形状不对：%s%s" % (path, "；".join(bad[:6]), " …共 %d 处" % len(bad) if len(bad) > 6 else ""))
    doc = {k: raw.get(k, {} if k in ("vocab", "identity", "rules") else []) for k in TOP_KEYS if k != "name"}
    if isinstance(raw.get("name"), str):
        doc["name"] = raw["name"]
    base, seen_paths = p.resolve().parent, {}
    for r in doc["repos"]:      # 解析后指向同一目录的两个 id：同一份台账会被合并两遍，repos 表还两行都报已读
        rp = str((base / r["path"]).resolve())
        if rp in seen_paths:
            raise KwError("工作区 %s 的仓库 %s 与 %s 指向同一目录（%s）：去掉一个，或改成不同的目录"
                          % (path, seen_paths[rp], r["id"], rp))
        seen_paths[rp] = r["id"]
    doc[WHERE_FILE] = str(p)
    return doc


def find(source, cfg, root):
    """这次用哪份工作区：`--workspace` 给的优先（source 是命令行参数对象，或直接是路径），其次 `wiki.json` 的 `workspace`（相对仓库根）；
    都没有给 None。指了却读不了就抛：悄悄当没有的话，业务域、词表、跨仓库对齐全都静默失效，没人知道。"""
    given = source if isinstance(source, str) else getattr(source, "workspace", None)
    if given:
        return load(given)
    rel = (cfg or {}).get("workspace")
    if not rel:
        return None
    if not isinstance(rel, str) or not rel:
        raise KwError("wiki.json 的 workspace 要是工作区文件的路径（相对仓库根），现在是 %r" % (rel,))
    return load(Path(root) / rel)


def domain_ids(ws):
    return [d["id"] for d in ws["domains"]] if ws else []


def display(ws, did):
    """业务域给人看的名字：有工作区取 display（没写取 id），没有工作区原样。"""
    for d in (ws or {}).get("domains", ()):
        if d["id"] == did:
            return d.get("display") or did
    return did


def lookup(ws, word):
    """一个词（id、显示名、别名，不分大小写）是不是某个业务域 → 域 id；对不上、或几个域都对得上（没经 load 校验的工作区）给 None——不猜。"""
    low = (word or "").strip().lower()
    if not low:
        return None
    hit = [d["id"] for d in (ws or {}).get("domains", ())
           if low in [n.lower() for n in [d["id"], d.get("display") or ""] + list(d.get("aliases", []))]]
    return hit[0] if len(hit) == 1 else None


def match_domain(ws, files, title):
    """一个功能按工作区的规则归哪个业务域 → (域 id, 怎么认的) 或 (None, 为什么没认出)。
    先看入口文件：带票的域只有一个、它的票过半 → `packages`；再看标题：带它的显示名、别名或关键词的域只有一个 → `title`。
    对不上、或几个域都对得上，就不猜——业务域归人声明，规则只替人起草。"""
    domains = (ws or {}).get("domains", ())
    if not domains:
        return None, "没有工作区，就没有业务域的规则"
    files = sorted(set(files))
    votes = {}
    for f in files:
        for d in domains:
            if any(matches(f, [p]) for p in d.get("packages", [])):
                votes[d["id"]] = votes.get(d["id"], 0) + 1
    if votes and len(votes) == 1 and next(iter(votes.values())) * 2 > len(files):     # 严格过半：恰好一半是平票，不替人起草
        return next(iter(votes)), "packages"
    low = " ".join(str(title or "").lower().split())
    hit = [d["id"] for d in domains
           if any(w.lower() in low for w in [d.get("display") or ""] + list(d.get("aliases", [])) + list(d.get("title_words", [])) if w)]
    if len(hit) == 1:
        return hit[0], "title"
    if len(votes) > 1 or len(hit) > 1:
        return None, "几个业务域都对得上"
    return None, "入口的文件路径和标题都对不上任何业务域"


def domain_of(ws, feat):
    """一个功能的业务域 → (域 id, 来源)：登记表里声明了的是 `declared`；没声明的按工作区的规则认，认得出是 `inferred`。"""
    if feat.get("domain"):
        return feat["domain"], "declared"
    did, _ = match_domain(ws, [e["file"] for _, e in feat["picked"]], feat["title"])
    return (did, "inferred") if did else (None, None)


def repo_paths(ws):
    """工作区的仓库清单 → [(仓库 id, 仓库根的绝对路径)]。path 相对工作区文件算。"""
    base = Path(ws[WHERE_FILE]).resolve().parent if ws and ws.get(WHERE_FILE) else Path.cwd()
    return [(r["id"], str((base / r["path"]).resolve())) for r in (ws or {}).get("repos", ())]


def ident(ws, rid, nid):
    """跨仓库节点身份：工作区 identity 里显式覆盖的优先（先查 `仓库:节点`，再查 `节点`），其余原样。"""
    idmap = (ws or {}).get("identity") or {}
    return idmap.get("%s:%s" % (rid, nid)) or idmap.get(nid) or nid


def vocab_note(ws, tags):
    """标签对工作区的词表：是别名就提醒规范名，不在词表里就并成一句提醒——都只提醒、不拦。→ [提醒…]；没有词表给空列表。"""
    vocab = (ws or {}).get("vocab") or {}
    if not vocab or not tags:
        return []
    canon = {c: c for c in vocab}
    for c, aliases in vocab.items():
        for a in aliases:
            canon.setdefault(a, c)
    out, unknown = [], []
    for t in tags:
        if t not in canon:
            unknown.append(t)
        elif canon[t] != t:
            out.append("标签「%s」是工作区词表「%s」的别名，建议改写规范名" % (t, canon[t]))
    if unknown:
        shown = "、".join(sorted(vocab)[:8]) + (" …共 %d 个" % len(vocab) if len(vocab) > 8 else "")
        out.append("标签%s不在工作区的词表里（词表：%s）" % ("".join("「%s」" % t for t in unknown), shown))
    return out
