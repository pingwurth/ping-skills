"""确定性影响面计算：PRD × knowledge-wiki 三件套（ledger.json / kw-workspace.json / cards index.md）。

不做任何语义理解：词表（工作区 vocab + 业务域别名）与台账里的功能标题、卡片标题/标签、
节点名与模块路径做字面匹配（拉丁大小写不敏感、CJK 子串），命中后沿台账边扩一跳得到上下游与跨仓影响。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .ledger import load_json

# ledger.json 里携带依赖方向的关系（与 knowledge-wiki ledger.py 的口径一致）
DEP_RELS = ("consumes", "reads", "writes", "fetches", "calls", "part_of")
CARD_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*([^|]*)\|\s*([^|]*)\|")
FEATURE_PREFIX = "feature:"


@dataclass
class ImpactResult:
    hit_features: list[dict] = field(default_factory=list)     # {id,title,systems,domain}
    hit_modules: list[str] = field(default_factory=list)       # 命中/一跳扩出的模块路径
    feature_hit_modules: list[str] = field(default_factory=list)  # 仅直接命中的模块（覆盖门禁用）
    upstream: list[str] = field(default_factory=list)          # 被命中方依赖的上游节点名
    downstream: list[str] = field(default_factory=list)        # 依赖命中方的下游节点名
    cross_repo: list[str] = field(default_factory=list)        # elsewhere 跨仓端点（原样字符串）
    questions: list[dict] = field(default_factory=list)        # PRD 缺口自动问题 {id,text}
    sources: dict = field(default_factory=dict)                # 数据源可用性 {ledger,workspace,cards}

    def summary(self) -> str:
        parts = [f"命中功能 {len(self.hit_features)} 个", f"命中模块 {len(self.hit_modules)} 个"]
        if self.cross_repo:
            parts.append(f"跨仓端点 {len(self.cross_repo)} 处")
        return "，".join(parts)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _build_terms(prd_norm: str, workspace: dict | None, features: dict, cards: list[tuple[str, str, list[str]]]) -> dict:
    """返回 命中词 → 类别标签 的字典（词已确认出现在 PRD 里）。"""
    hits: dict[str, str] = {}

    def probe(term: str, kind: str, min_len: int = 2):
        term = term.strip()
        if len(term) < min_len:
            return
        if _norm(term) in prd_norm:
            hits.setdefault(term, kind)

    if isinstance(workspace, dict):
        for canon, aliases in (workspace.get("vocab") or {}).items():
            probe(canon, "vocab")
            if isinstance(aliases, list):
                for a in aliases:
                    probe(a, "vocab")
        for dom in workspace.get("domains") or []:
            if isinstance(dom, dict):
                probe(str(dom.get("id", "")), "domain")
                probe(str(dom.get("name", "")), "domain")
    for fid, feat in features.items():
        if isinstance(feat, dict):
            probe(str(feat.get("title", "")), "feature")
    for cid, title, tags in cards:
        probe(title, "card")
        for t in tags:
            probe(t, "card-tag")
    return hits


def _parse_cards_index(path: Path | None) -> list[tuple[str, str, list[str]]]:
    """解析 knowledge/cards/index.md 的表格行为 (卡片 id, 标题, 标签列表)。"""
    out: list[tuple[str, str, list[str]]] = []
    if path is None or not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = CARD_ROW_RE.match(line)
        if not m:
            continue
        cid, title, tag_cell = m.group(1).strip(), m.group(2).strip(), m.group(3)
        tags = [t.strip().strip("`") for t in tag_cell.split("、") if t.strip() and t.strip() != "—"]
        out.append((cid, title, tags))
    return out


def _node_name(node: dict) -> str:
    return str(node.get("name") or node.get("id") or "")


def _node_module(node: dict) -> str:
    """模块口径：path 的前两级；没有 path 的节点（功能/业务域）返回空。"""
    p = node.get("path")
    if not p:
        return ""
    parts = str(p).split("/")
    return "/".join(parts[:2]) if len(parts) > 2 else str(p)


def compute_impact(repo: Path, prd_text: str, kb: dict) -> ImpactResult:
    res = ImpactResult()
    ledger_doc = load_json(repo / "knowledge" / "ledger.json")
    workspace = load_json(repo / (kb.get("workspace_json") or "kw-workspace.json")) if kb.get("workspace_json") else None
    cards = _parse_cards_index(repo / "knowledge" / "cards" / "index.md" if kb.get("cards_index") else None)
    res.sources = {
        "ledger": isinstance(ledger_doc, dict),
        "workspace": isinstance(workspace, dict),
        "cards": bool(cards),
    }
    prd_norm = _norm(prd_text)
    feats: dict = ledger_doc.get("features") or {} if isinstance(ledger_doc, dict) else {}
    terms = _build_terms(prd_norm, workspace, feats, cards)

    if not (isinstance(ledger_doc, dict) and ledger_doc.get("nodes")):
        res.questions = prd_gap_questions(prd_text)
        return res

    nodes: dict[str, dict] = {str(n.get("id")): n for n in ledger_doc.get("nodes", []) if isinstance(n, dict)}
    edges = [e for e in ledger_doc.get("edges", []) if isinstance(e, dict)]

    term_norms = [_norm(t) for t in terms]
    hit_node_ids: set[str] = set()
    hit_feature_ids: set[str] = set()

    for nid, node in nodes.items():
        name = _norm(_node_name(node))
        path = _norm(str(node.get("path") or ""))
        if any(t and (t in name or (path and t in path)) for t in term_norms):
            hit_node_ids.add(nid)
    feature_title_norms = set(map(_norm, terms))  # 任何类别命中词等于功能标题即算功能命中（词表/别名/卡片标签同权）
    for fid, feat in feats.items():
        if _norm(fid) in prd_norm or _norm(str(feat.get("title", ""))) in feature_title_norms:
            hit_feature_ids.add(fid)

    # 功能命中 → 该功能 part_of 的模块与其名下节点全部入盘
    for fid in hit_feature_ids:
        feat = feats[fid]
        res.hit_features.append({"id": fid, "title": feat.get("title", ""), "systems": list(feat.get("systems") or []), "domain": feat.get("domain", "")})
        res.feature_hit_modules.extend(feat.get("systems") or [])
    res.hit_features.sort(key=lambda f: f["id"])

    # 一跳扩展：命中节点沿 DEP_RELS 双向找对端
    direct_modules: set[str] = set()
    for nid in hit_node_ids:
        m = _node_module(nodes[nid])
        if m:
            direct_modules.add(m)
    for fid in hit_feature_ids:
        prefix = FEATURE_PREFIX + fid
        for e in edges:
            src, dst, rel = str(e.get("from", "")), str(e.get("to", "")), str(e.get("rel", ""))
            if rel not in DEP_RELS:
                continue
            if src == prefix and dst in nodes:
                hit_node_ids.add(dst)
                res.downstream.append(_node_name(nodes[dst]))
            elif dst == prefix and src in nodes:
                hit_node_ids.add(src)
                res.upstream.append(_node_name(nodes[src]))

    for e in edges:
        src, dst, rel = str(e.get("from", "")), str(e.get("to", "")), str(e.get("rel", ""))
        if rel not in DEP_RELS:
            continue
        if src in hit_node_ids or dst in hit_node_ids:
            other_id = dst if src in hit_node_ids else src
            if other_id in nodes:
                if src in hit_node_ids:
                    res.downstream.append(_node_name(nodes[other_id]))
                else:
                    res.upstream.append(_node_name(nodes[other_id]))
                m = _node_module(nodes[other_id])
                if m:
                    res.hit_modules.append(m)
            for ew in (e.get("elsewhere") or []) if isinstance(e.get("elsewhere"), list) else []:
                res.cross_repo.append(str(ew))

    for nid in hit_node_ids:
        m = _node_module(nodes[nid])
        if m:
            direct_modules.add(m)
            res.hit_modules.append(m)
    res.feature_hit_modules = sorted(set(res.feature_hit_modules) | direct_modules)
    res.hit_modules = sorted(set(res.hit_modules))
    res.upstream = sorted(set(res.upstream))
    res.downstream = sorted(set(res.downstream))
    res.cross_repo = sorted(set(res.cross_repo))

    res.questions = prd_gap_questions(prd_text)
    # 有跨仓命中时追加一条强制确认问题
    if res.cross_repo:
        res.questions.append({
            "id": f"Q-A{len(res.questions) + 1:02d}",
            "text": f"影响面检测到 {len(res.cross_repo)} 处跨仓端点（{('、'.join(res.cross_repo[:5]))}…），请确认对应仓库是否纳入本次拆解范围并指定对接人。",
        })
    return res


# ── PRD 缺口启发式（确定性：关键词集合缺席即出强制问题） ───────────────────

GAP_RULES = [
    (("异常", "失败", "降级", "补偿", "回滚", "超时", "重试"), "PRD 未检出异常流相关表述（异常/失败/降级/补偿/回滚/超时/重试），请逐个主流程补充异常分支与补偿口径。"),
    (("验收", "成功标准", "验收标准", "验收口径"), "PRD 未检出验收口径（验收/成功标准），请补充每条功能需求的可验证验收标准。"),
    (("边界", "上限", "额度", "限制", "容量"), "PRD 未检出边界与容量约束（边界/上限/额度/限制），请补充关键数据量级与边界值口径。"),
    (("权限", "安全", "敏感", "脱敏"), "PRD 未检出安全与权限表述（权限/安全/敏感/脱敏），请确认本需求是否涉及鉴权、数据敏感级别与脱敏要求。"),
    (("性能", "并发", "响应时间", "吞吐"), "PRD 未检出非功能指标（性能/并发/响应时间/吞吐），请确认是否适用；适用则给出量化指标。"),
]
OPEN_MARKER_RE = re.compile(r"(TBD|待定|待确认|待澄清|后续确定|另行通知)")


def prd_gap_questions(prd_text: str) -> list[dict]:
    out: list[dict] = []
    for keywords, text in GAP_RULES:
        if not any(k in prd_text for k in keywords):
            out.append({"id": f"Q-A{len(out) + 1:02d}", "text": text})
    markers = sorted(set(OPEN_MARKER_RE.findall(prd_text)))
    if markers:
        out.append({
            "id": f"Q-A{len(out) + 1:02d}",
            "text": f"PRD 内存在未决标记（{'、'.join(markers)}），请逐处确认最终口径并回写 PRD 或在本评审中记录结论。",
        })
    return out


def render_impact_doc(slug: str, prd_rel: str, res: ImpactResult, kb: dict) -> str:
    L = [f"# {slug} 影响面评估", "", "状态: Draft", "",
         f"数据源: ledger.json={'有' if res.sources.get('ledger') else '无'} · "
         f"kw-workspace.json={'有' if res.sources.get('workspace') else '无'} · "
         f"cards/index.md={'有' if res.sources.get('cards') else '无'}（无 ledger 时本页仅含 PRD 缺口问题，影响面需人工调研补齐）", ""]
    L += ["## 命中功能（knowledge-wiki 台账）", ""]
    if res.hit_features:
        L += ["| 功能 id | 标题 | 模块 | 业务域 |", "|---|---|---|---|"]
        L += [f"| `{f['id']}` | {f['title']} | {'、'.join(f['systems']) or '—'} | {f['domain'] or '—'} |" for f in res.hit_features]
    else:
        L += ["（无命中——PRD 术语未对上台账功能；跨新领域需求属正常，拆解时范围写「新增」）"]
    L += ["", "## 命中模块", ""]
    L += ([f"- `{m}`" for m in res.hit_modules] or ["（无）"])
    L += ["", "## 上下游依赖（一跳）", ""]
    L += [f"- 上游（被依赖）：{'、'.join(res.upstream) or '无'}", f"- 下游（调用方）：{'、'.join(res.downstream) or '无'}"]
    L += ["", "## 跨仓影响", ""]
    L += ([f"- `{c}`" for c in res.cross_repo] or ["无"])
    L += ["", "## 生成口径", "",
          f"- PRD：`{prd_rel}`（sha256 已登记在台账，PRD 更新后须重跑 `rq.py impact`）",
          "- 匹配口径：工作区词表/业务域别名 + 台账功能标题 + 卡片标题/标签 + 节点名与模块路径，字面匹配、大小写不敏感；命中后沿依赖边扩一跳。",
          "- 本页由 `rq.py impact` 生成，勿手改；拆解计划须覆盖本页全部命中模块或在「不涉及范围」逐项排除。", ""]
    return "\n".join(L)


def render_review_doc(slug: str, prd_rel: str, questions: list[dict]) -> str:
    L = [f"# {slug} PRD 准入评审", "", "状态: Draft", "",
         "PRD 漏洞质疑记录：Q-A 编号为 `rq.py impact` 强制问题（不可删），LLM 可追加 Q-B 编号自由问题；"
         "所有结论列不得留「待澄清/待定」，全部有结论后跑 `rq.py review --submit`。", "",
         "## 问题清单", "", "| 编号 | 问题 | 结论 | 依据/口径 |", "|---|---|---|---|"]
    L += [f"| {q['id']} | {q['text']} | 待澄清 | - |" for q in questions]
    L += ["", "## 评审结论", "", "- （总口径：本 PRD 是否准入拆解；带条件准入写明条件）", ""]
    return "\n".join(L)
