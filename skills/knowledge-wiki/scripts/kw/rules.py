"""架构治理规则：六种内置规则 + 基线冻结（FreezingArchRule 口径），零 LLM、不执行代码。

前五种只读已提交的 JSON（`knowledge/ledger.json`，有工作区再读其它仓库的 `ledger.json`），CI 里不需要 CodeGraph 索引；
第六种 `role_edges_denied` 用索引里的可信调用边与角色分类，没有索引时跳过并记进 skipped，不崩、不误删基线里它已冻住的项。
存量仓库先空跑看量，再 `kw.py rules --freeze --write` 冻成 `knowledge/rules-baseline.json`；之后只报新增，有新增退出码 1。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .codegraph import open_graph
from .entries import usable
from .evidence import UNRESOLVED, contract_service, ledger_of
from .ontology import load as load_ontology
from .roles import assign_roles, load_roles, stack_exts
from .stacks import load_registry
from .util import (CONFIG_NAME, ENTRIES_NAME, KW_VERSION, LEDGER_NAME, RULES_BASELINE, TEST_GLOBS,
                   IndexUnavailable, KwError, entry_groups, file_lines, load_config, matches,
                   repo_files, repo_root, stable_json, write_if_changed,)
from .workspace import find as find_workspace, ident, repo_paths


FEATURE = "feature:"
DEFAULT_DENIED_PAIRS = [["adapter_in", "persistence"]]

# 每条规则认得的参数：布尔开关、取值集合、pairs 的形状（enabled 哪条都能写、必须是布尔）。工作区是人手维护的文件，
# 写错的参数会悄悄改变 CI 门禁的结果（以为关了的规则照跑、拼错的开关没人发现），所以对不上的键与取值一律硬错
PARAMS = {
    "feature_has_domain": {"require_declared": "bool"},
    "contract_unused": {},
    "contract_unresolved": {},
    "topic_one_sided": {},
    "table_multi_writer": {"scope": ("system", "domain")},
    "role_edges_denied": {"pairs": "pairs"},
}

RULE_NAMES = {
    "feature_has_domain": "功能未归业务域",
    "contract_unused": "契约方法无人调用",
    "contract_unresolved": "调出的契约无提供方",
    "topic_one_sided": "主题只有单侧",
    "table_multi_writer": "多系统/业务域写同一张表",
    "role_edges_denied": "角色间禁止调用",
}


def _repo_id(ws, root):
    """本仓库在工作区 repos 清单里的 id；没有工作区或没列在里面用目录名。"""
    mine = str(Path(root).resolve())
    for rid, path in repo_paths(ws):
        if path == mine:
            return rid
    return Path(root).resolve().name


def _other_ledgers(ws, root):
    """工作区清单里别的仓库已提交的 ledger.json → [(仓库 id, doc)]。只读 JSON，不开索引。"""
    if not ws or not ws["repos"]:
        return []
    mine = str(Path(root).resolve())
    out = []
    for rid, path in repo_paths(ws):
        if path == mine:
            continue
        od = ledger_of(path)
        if od is not None:
            out.append((rid, od))
    return out


def _finding(rule, target, detail, evidence=None):
    return {"rule": rule, "key": "%s|%s" % (rule, target), "target": target, "detail": detail,
            "evidence": list(evidence or [])}


def _rule_params(ws):
    """校验并返回工作区里的 rules 参数 → {规则 id: 参数 dict}。规则名必须在 ontology/core.json 里；
    参数只认 PARAMS 登记过的键与取值——写错了报一句话（退出码 3），不悄悄当成开着或用默认值。"""
    known = set(load_ontology()["rules"])
    raw = (ws or {}).get("rules") or {}
    bad = sorted(k for k in raw if k not in known)
    if bad:
        raise KwError("工作区的 rules 里有不认识的规则：%s（只认 %s）" % ("、".join(bad), "、".join(sorted(known))))
    for rule in sorted(raw):
        params = raw[rule]
        if not isinstance(params, dict):
            raise KwError("工作区 rules.%s 的参数要是对象（如 {\"enabled\": false}），现在是 %r" % (rule, params))
        for key in sorted(params):
            val = params[key]
            spec = "bool" if key == "enabled" else PARAMS.get(rule, {}).get(key)
            if spec is None:
                raise KwError("工作区 rules.%s 里不认识参数 %s（只认 %s）" % (rule, key, "、".join(["enabled"] + sorted(PARAMS.get(rule, {})))))
            if spec == "bool" and not isinstance(val, bool):
                raise KwError("工作区 rules.%s.%s 要是布尔（true / false），现在是 %r" % (rule, key, val))
            if isinstance(spec, tuple) and not (isinstance(val, str) and val in spec):
                raise KwError("工作区 rules.%s.%s 只认 %s，现在是 %r" % (rule, key, " / ".join(spec), val))
            if spec == "pairs" and not (isinstance(val, list) and all(
                    isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) and x for x in p) for p in val)):
                raise KwError("工作区 rules.%s.%s 要是 [[源角色, 目标角色], …] 的列表" % (rule, key))
    return raw


def _check_feature_has_domain(doc, params):
    """功能没有归业务域（参数 require_declared: true 时只认登记表显式声明的 declared）。"""
    req_decl = bool(params.get("require_declared"))
    declared = set()
    if req_decl:
        for e in doc["edges"]:
            if isinstance(e, dict) and e.get("rel") == "belongs_to" and e.get("provenance") == "declared":
                declared.add(str(e.get("from", ""))[len(FEATURE):])
    out = []
    for fid, f in sorted(doc["features"].items()):
        has = (fid in declared) if req_decl else bool(f.get("domain"))
        if not has:
            out.append(_finding("feature_has_domain", fid, "功能 %s（%s）未归业务域" % (fid, f.get("title") or fid)))
    return out


def _check_contract_unused(doc):
    """契约方法无人调用：只用 stats.unused（全仓库不含测试无调用边、且文本搜不到 .方法名(），绝不用 unconsumed 或 unlinked。"""
    nodes = {n["id"]: n for n in doc["nodes"] if isinstance(n, dict) and "id" in n}
    out = []
    for mid in sorted(doc.get("stats", {}).get("unused") or []):
        n = nodes.get(mid) or {}
        name = n.get("name") or mid
        ev = [n["evidence"]] if n.get("evidence") else []
        out.append(_finding("contract_unused", mid,
                            "契约方法 %s 在全仓库（不含测试）没有调用边也搜不到 .方法名(" % name, ev))
    return out


def _check_contract_unresolved(doc, others):
    """被功能调出（consumes）的契约方法，在本仓库及工作区其它仓库里都找不到提供方（@FeignClient 带直连 url 的外部接口不算）。"""
    nodes = {n["id"]: n for n in doc["nodes"] if isinstance(n, dict) and "id" in n}
    remote_triggers = []
    for _, od in others:
        onodes = {n["id"]: n for n in od["nodes"] if isinstance(n, dict) and "id" in n}
        for n in od["nodes"]:
            if isinstance(n, dict) and n.get("type") == "contract_method" and n.get("trigger") and n.get("provider"):
                remote_triggers.append((n["trigger"], contract_service(onodes, n)))
    consumed = {}
    for e in doc["edges"]:
        if isinstance(e, dict) and e.get("rel") == "consumes" and isinstance(e.get("to"), str):
            consumed.setdefault(e["to"], []).append(e)
    out = []
    for mid, es in sorted(consumed.items()):
        n = nodes.get(mid)
        if not n or n.get("type") != "contract_method":
            continue
        if n.get("provider") or n.get("elsewhere"):
            continue
        svc = contract_service(nodes, n)     # 对齐带上契约的 service：不同服务的同路径契约不互相认领
        if n.get("trigger") and any(t == n["trigger"] and (not svc or not s or svc == s) for t, s in remote_triggers):
            continue
        parent = nodes.get(n["contract"]) if isinstance(n.get("contract"), str) else {}
        parent = parent or {}          # 手改坏的 contract（列表、数字）不做字典键：unhashable 会 TypeError 裸崩
        if parent.get("url"):          # 显式指了直连 url 的外部客户端，不要求在工作区里有服务端提供方
            continue
        ev = es[0].get("evidence") or []
        out.append(_finding("contract_unresolved", mid,
                            "调出的契约方法 %s（%s）在工作区里找不到提供方" % (n.get("name") or mid, n.get("trigger") or "无路由"),
                            ev[:1]))
    return out


def _check_topic_one_sided(doc, ws, rid, others):
    """主题只有发布方或只有订阅方；有工作区时跨仓库合并（按 identity 覆盖），跳过 unresolved: 动态名。"""
    nodes = {n["id"]: n for n in doc["nodes"] if isinstance(n, dict) and "id" in n}
    topics = {}

    def ingest(r, d, own_only=False):
        ns = {n["id"]: n for n in d["nodes"] if isinstance(n, dict) and "id" in n}
        for e in d["edges"]:
            if not isinstance(e, dict):
                continue
            rel = e.get("rel")
            if rel not in ("publishes", "subscribes"):
                continue
            to = str(e.get("to", ""))
            n = ns.get(to) or {}
            name = n.get("name") or to
            if name.startswith(UNRESOLVED):
                continue
            cid = ident(ws, r, to)
            row = topics.setdefault(cid, {"name": name, "pub": set(), "sub": set(), "local": False, "ev": []})
            row["pub" if rel == "publishes" else "sub"].add("%s:%s" % (r, str(e.get("from", ""))[len(FEATURE):]))
            if own_only:
                row["local"] = True
                if not row["ev"] and e.get("evidence"):
                    row["ev"] = e["evidence"][:1]

    ingest(rid, doc, own_only=True)
    for orid, od in others:
        ingest(orid, od, own_only=False)
    out = []
    for cid, row in sorted(topics.items()):
        if not row["local"]:
            continue
        if bool(row["pub"]) != bool(row["sub"]):
            side = "只有发布方，没有订阅方" if row["pub"] else "只有订阅方，没有发布方"
            who = "、".join(sorted(row["pub"] or row["sub"])[:4])
            out.append(_finding("topic_one_sided", cid, "主题 %s %s（%s）" % (row["name"], side, who), row["ev"]))
    return out


def _check_table_multi_writer(doc, ws, rid, others, params):
    """一张表被多个系统（默认）或多个业务域（scope: domain）的功能写；有工作区时跨仓库合并并尊重 identity 覆盖。"""
    scope = params.get("scope", "system")      # 取值已在 _rule_params 校验过
    tables = {}

    def ingest(r, d, own_only=False):
        ns = {n["id"]: n for n in d["nodes"] if isinstance(n, dict) and "id" in n}
        feats = d.get("features") or {}
        # 功能的业务域按 belongs_to 边的目标 id 归并（走 ident）：features.domain 旧版存的是显示名，
        # 同一域在两个仓库里一个按显示名、一个按 id 记时会被算成两个 owner，产生假的多域写表违规
        dom_of = {str(e.get("from"))[len(FEATURE):]: e.get("to") for e in d["edges"]
                  if isinstance(e, dict) and e.get("rel") == "belongs_to" and str(e.get("from", "")).startswith(FEATURE)}
        for e in d["edges"]:
            if not isinstance(e, dict) or e.get("rel") != "writes":
                continue
            to = str(e.get("to", ""))
            fid = str(e.get("from", ""))[len(FEATURE):]
            f = feats.get(fid) or {}
            cid = ident(ws, r, to)
            n = ns.get(to) or {}
            row = tables.setdefault(cid, {"name": n.get("name") or cid, "owners": set(), "local": False, "ev": []})
            if scope == "domain":
                dom = dom_of.get(fid)
                if dom:
                    row["owners"].add(ident(ws, r, dom))
            else:
                syss = f.get("systems") or []
                for s in syss:
                    row["owners"].add(("%s:%s" % (r, s)) if others else s)
            if own_only:
                row["local"] = True
                if not row["ev"] and e.get("evidence"):
                    row["ev"] = e["evidence"][:1]

    ingest(rid, doc, own_only=True)
    for orid, od in others:
        ingest(orid, od, own_only=False)
    label = "业务域" if scope == "domain" else "系统"
    out = []
    for cid, row in sorted(tables.items()):
        if not row["local"] or len(row["owners"]) <= 1:
            continue
        owners = sorted(row["owners"])
        out.append(_finding("table_multi_writer", cid,
                            "表 %s 被 %d 个%s写：%s" % (row["name"], len(owners), label, "、".join(owners[:6])),
                            row["ev"]))
    return out


def _check_role_edges_denied(root, cfg, graph, params):
    """角色间禁止调用（如 controller 直接调 mapper）：按角色 id 与本体 concept 双口径匹配禁止对。"""
    pairs = params.get("pairs", DEFAULT_DENIED_PAIRS)      # 形状已在 _rule_params 校验过
    denied = {(a, b) for a, b in pairs}
    if not denied:
        return []
    files = repo_files(root)[0]
    registry = load_registry(cfg.get("stacks") or None)
    role_map = load_roles(cfg, registry)
    exts = stack_exts(registry)
    ok_files = {f for f in files if usable(f, cfg, graph)}
    entry_kinds = {}
    if (Path(root) / ENTRIES_NAME).is_file():
        try:
            for g in entry_groups(root):
                for e in g["entries"]:
                    entry_kinds.setdefault(e["file"], set()).add(e["kind"])
        except KwError:
            pass
    members = assign_roles(root, files, cfg, role_map, exts, ok_files, entry_kinds)[0]
    file_tags = {}       # 文件 → {(角色 id, 角色 concept)}
    for (_, _), info in members.items():
        role = info["role"]
        tags = {role["id"]}
        if role.get("concept"):
            tags.add(role["concept"])
        for f in info["files"]:
            file_tags.setdefault(f, set()).update(tags)
    out, seen = [], set()
    for src_id, targets in sorted(graph.calls.items()):
        sn = graph.nodes.get(src_id)
        if sn is None or matches(sn.path, TEST_GLOBS) or sn.path not in file_tags:
            continue
        stags = file_tags[sn.path]
        for dst_id in sorted(targets):
            dn = graph.nodes.get(dst_id)
            if dn is None or dn.path == sn.path or matches(dn.path, TEST_GLOBS) or dn.path not in file_tags:
                continue
            dtags = file_tags[dn.path]
            hit = sorted((a, b) for a in stags for b in dtags if (a, b) in denied)
            if not hit:
                continue
            sites = graph.call_sites(src_id, dst_id)
            ev = []
            if sites:
                lines = file_lines(root, sn.path)
                rx = re.compile(r"\b%s\s*\(" % re.escape(dn.name))
                ev = [[sn.path, ln, ln] for ln in sites if ln <= len(lines) and rx.search(lines[ln - 1])][:1]
                if not ev:
                    continue             # 证据行对不上方法名：丢掉启发式误边
            else:
                ev = [[sn.path, sn.start, sn.end]]
            target = "%s::%s->%s::%s" % (sn.path, sn.name, dn.path, dn.name)
            if target in seen:
                continue
            seen.add(target)
            a, b = hit[0]
            out.append(_finding("role_edges_denied", target,
                                "禁止调用（%s → %s）：%s::%s → %s::%s" % (a, b, sn.path, sn.name, dn.path, dn.name), ev))
    return out


def load_baseline(root):
    """读 knowledge/rules-baseline.json → dict 或 None（文件不存在返回 None；损坏抛 KwError）。"""
    p = Path(root) / RULES_BASELINE
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise KwError("%s 读不了或不是合法 JSON：%s" % (RULES_BASELINE, e))
    if not isinstance(doc, dict) or not isinstance(doc.get("frozen"), list):
        raise KwError("%s 的形状不对（要有 frozen 列表）" % RULES_BASELINE)
    return doc


def evaluate(root, ws=None, graph=None, open_index=True):
    """跑全部启用的治理规则并与基线对比 → dict。
    前 5 条只读 ledger.json；第 6 条（role_edges_denied）没索引时进 skipped，不崩、也不把基线里它已冻住的项判成已消除。"""
    doc = ledger_of(root)
    if doc is None:
        raise KwError("还没有可读的 %s：先运行 kw.py ledger --write" % LEDGER_NAME)
    params_map = _rule_params(ws)
    rid = _repo_id(ws, root)
    others = _other_ledgers(ws, root)
    findings, ran, skipped = [], [], {}

    def enabled(name):
        return params_map.get(name, {}).get("enabled", True)      # 值已在 _rule_params 校验过是布尔

    if enabled("feature_has_domain"):
        ran.append("feature_has_domain")
        findings += _check_feature_has_domain(doc, params_map.get("feature_has_domain") or {})
    if enabled("contract_unused"):
        ran.append("contract_unused")
        findings += _check_contract_unused(doc)
    if enabled("contract_unresolved"):
        ran.append("contract_unresolved")
        findings += _check_contract_unresolved(doc, others)
    if enabled("topic_one_sided"):
        ran.append("topic_one_sided")
        findings += _check_topic_one_sided(doc, ws, rid, others)
    if enabled("table_multi_writer"):
        ran.append("table_multi_writer")
        findings += _check_table_multi_writer(doc, ws, rid, others, params_map.get("table_multi_writer") or {})
    if enabled("role_edges_denied"):
        g = graph
        why = ""
        if g is None and open_index:
            try:
                g = open_graph(root)
            except IndexUnavailable as e:
                why = str(e)
        if g is None:
            skipped["role_edges_denied"] = why or "缺少 CodeGraph 索引（CI 无索引时正常跳过，仅跑前 5 条规则）"
        elif not (Path(root) / CONFIG_NAME).is_file():
            skipped["role_edges_denied"] = "缺少 %s" % CONFIG_NAME
        else:
            ran.append("role_edges_denied")
            findings += _check_role_edges_denied(root, load_config(root), g, params_map.get("role_edges_denied") or {})

    findings.sort(key=lambda x: (x["rule"], x["target"]))
    base = load_baseline(root)
    frozen_map = {}
    if base is not None:
        for item in base["frozen"]:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                frozen_map[item["key"]] = item
    seen_keys = {f["key"] for f in findings}
    new = [f for f in findings if f["key"] not in frozen_map]
    known = [f for f in findings if f["key"] in frozen_map]
    # 跳过的规则（例如 CI 没索引跳过 role_edges_denied）原本冻住的项不算已消除，冻结时也保留
    ran_set = set(ran)
    resolved = sorted(k for k, item in frozen_map.items() if item.get("rule") in ran_set and k not in seen_keys)
    kept_skipped = [item for k, item in sorted(frozen_map.items()) if item.get("rule") not in ran_set]
    by_rule = {}
    for r in ran:
        by_rule[r] = {"new": sum(1 for f in new if f["rule"] == r),
                      "known": sum(1 for f in known if f["rule"] == r)}
    return {
        "kw_version": KW_VERSION,
        "has_baseline": base is not None,
        "ran": ran,
        "skipped": skipped,
        "summary": {"total": len(findings), "new": len(new), "known": len(known), "resolved": len(resolved), "by_rule": by_rule},
        "new": new,
        "known": known,
        "resolved": resolved,
        "findings": findings,
        "kept_skipped": kept_skipped,
    }


def make_baseline(res):
    """从 evaluate 结果构造可落盘的基线文档（保留被跳过规则原有的冻结项，确定性排序）。"""
    rows = [{"key": f["key"], "rule": f["rule"], "target": f["target"]} for f in res["findings"]]
    rows += [{"key": x["key"], "rule": x.get("rule", ""), "target": x.get("target", "")} for x in res["kept_skipped"]]
    rows.sort(key=lambda x: x["key"])
    rules = sorted(set(res["ran"]) | {x["rule"] for x in res["kept_skipped"] if x.get("rule")})
    return {"kw_version": KW_VERSION, "rules": rules, "frozen": rows}


def _fmt_report(res, freeze, write):
    s = res["summary"]
    out = ["治理规则%s：" % ("（冻结基线；确认后加 --write）" if freeze and not write else "（冻结基线）" if freeze else "")]
    base_note = "有基线（基线内 %d 条，已消除 %d 条）" % (s["known"], s["resolved"]) if res["has_baseline"] else "还没冻基线（空跑看全量，确认后 kw.py rules --freeze --write）"
    out.append("  总计 %d 条，新增 %d 条；%s" % (s["total"], s["new"], base_note))
    for r in res["ran"]:
        c = s["by_rule"][r]
        out.append("  - %s（%s）：新增 %d，基线内 %d" % (r, RULE_NAMES.get(r, r), c["new"], c["known"]))
    for r, why in sorted(res["skipped"].items()):
        out.append("  - %s（跳过）：%s" % (r, why))
    if res["new"]:
        out.append("  新增违规（%d 条，逐条列出前 30 条）：" % len(res["new"]))
        for f in res["new"][:30]:
            ev = f["evidence"][0] if f["evidence"] else None
            where = "  [%s:L%s]" % (ev[0], ev[1]) if ev and len(ev) >= 2 else ""
            out.append("    [%s] %s%s" % (f["rule"], f["detail"], where))
        if len(res["new"]) > 30:
            out.append("    … 另 %d 条（--json 看全部）" % (len(res["new"]) - 30))
    return out


def cmd_rules(args):
    if args.json and args.write:
        raise KwError("--json 只输出结果、不落盘：要写就去掉 --json")
    if args.write and not args.freeze:
        raise KwError("落盘基线要带 --freeze --write（单纯检查不写文件）")
    root = repo_root(Path(args.repo).resolve())
    cfg = load_config(root) if (root / CONFIG_NAME).is_file() else {}
    ws = find_workspace(args, cfg, root)
    res = evaluate(root, ws=ws)
    if args.json:
        pub = {k: v for k, v in res.items() if k not in ("findings", "kept_skipped")}
        sys.stdout.write(stable_json(pub))
        return 0 if args.freeze or not res["new"] else 1
    out = _fmt_report(res, args.freeze, args.write)
    if args.freeze and args.write:
        doc = make_baseline(res)
        st = write_if_changed(Path(root) / RULES_BASELINE, stable_json(doc))
        out.append("  已写入：%s（%s，冻结 %d 条）" % (RULES_BASELINE, "新写" if st == "written" else "无变化", len(doc["frozen"])))
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    if args.freeze:
        out.append("  确认冻结 %d 条后加 --write 落盘 %s。" % (len(res["findings"]) + len(res["kept_skipped"]), RULES_BASELINE))
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if res["new"] else 0
