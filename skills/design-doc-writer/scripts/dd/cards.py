"""知识卡关联：解析目标库的 knowledge/cards/index.md、按 tag 检索候选卡、落账，以及进 analyzing 前的关卡。

检索是脚本的（高召回：归一化后的精确 / 包含匹配）；「真正相关」由 LLM 复判、用户确认——本模块只管查、记、拦。
索引由 knowledge-wiki 的 `kw.py cards --write` 生成；没有索引整步跳过，读不出只报不拦（尽力而为的增强，
不能因为它挡住设计流程，也不给关卡留下解不开的死锁）。"""
from __future__ import annotations

import itertools
import json
import os
import re
import unicodedata
import urllib.parse
from pathlib import Path

from .ledger import (
    CARDS_DIR, CARDS_INDEX, DDError, EXIT_FLOW, EXIT_OK, _arg_feature, _phase_guide, add_history,
    load_ledger, save_ledger,
)

MAX_CANDIDATES = 10    # 列给 LLM 复判的候选上限：宽 tag（Feign / 导入导出）在大仓库能挂几十张卡
VOCAB_CAP = 60         # 零命中时列出的词表上限
MIN_TAG_LEN = 2        # 归一化后不足 2 个字的 tag 不参与匹配（「人」「树」这类单字命中全是噪声）
CARD_HEAD_LINES = 40   # 只读卡片头部找「一句话」：卡片 200+ 行 / 25–42 KB，逐张通读太贵
ONELINER_CAP = 400
OPTIONS_CAP = 20       # --use 报错时列出的可选卡片上限
# 「无关联」里因索引不可用而记下的两种：索引之后可用了，关卡要重新把关
NO_INDEX_REASONS = ("no-index", "index-unusable")
REASON_TEXT = {"no-index": "目标库没有知识卡索引", "index-unusable": "索引读不出",
               "zero-hit": "零命中", "rejected": "确认无关联"}   # status 的说法；键与 ledger.CARD_REASONS 同步（用例锁定）
_SPLIT = re.compile(r"[,，、;；\s]+")                     # --tags / --use 的分隔符
_SEPS = re.compile(r"[\s\-_/·・]+")                      # 归一化时去掉的分隔符（其余标点保留：C++ 不被抹成 c）
_HEADER = ("卡片", "标题", "标签", "位置")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_ONELINER = re.compile(r"^>\s*\*\*一句话\*\*\s*[：:]\s*(.+)$")
JUDGE_HINT = ("复判口径：相关 = 需求要新增 / 修改 / 复用的功能，或它的直接上下游（调它、被它调、共用表）；"
              "只用了同样的中间件不算")
INPUT_CONFIRM_NEXT = ("向用户做输入物确认（固定问句见 SKILL.md 阶段 1.5；有补充文档路径则 dd.py kb-scan --ref <路径> 登记），"
                      "确认后 dd.py phase analyzing 进入分析阶段，随后 dd.py kb-scan 探测知识库"
                      "（有 openwiki MCP 时加 --openwiki）")
PENDING_NEXT = ("逐张核对候选卡（先看「一句话」，不够再读卡片头部），向用户列出相关的（各一句理由）与排除的并求确认；"
                "确认后 dd.py cards --use <id,id> --because \"<原话摘要>\""
                "（全不相关或被否决：dd.py cards --none --because \"<原话摘要>\"）")


def norm_tag(tag: str) -> str:
    """全角 → 半角、大小写归一、去掉分隔符：Ｘｘｌ-Ｊｏｂ / Xxl Job / xxljob 都是 xxljob。"""
    return _SEPS.sub("", unicodedata.normalize("NFKC", tag).casefold())


def clean_tags(tags) -> list[str]:
    """--tags 的清洗（检索与落账共用一套）：去空白、按归一化后的形式去重保序（留第一个写法）、丢掉不足 2 个字的。"""
    seen: set[str] = set()
    out = []
    for raw in tags:
        t, n = raw.strip(), norm_tag(raw.strip())
        if len(n) >= MIN_TAG_LEN and n not in seen:
            seen.add(n)
            out.append(t)
    return out


def index_problem(rows, notes) -> str:
    """没有可用索引时给人看的原因（init 与 cards 共用一份说法）。"""
    if rows is None:
        return f"{CARDS_INDEX} 不存在"
    return "；".join(notes) or f"{CARDS_INDEX} 里没有可用的卡片行"


def load_index(repo: Path) -> tuple[list[dict] | None, list[str]]:
    """读卡片索引 → (rows, notes)。

    rows 为 None = 没有索引文件（整步跳过）；读不出 / 表头不对 / 没有可用行 = []（按无索引处理，关卡也不拦）。
    每行 → {id, title, tags, path}，path 相对目标库根。notes 是给人看的告警：哪些行被跳过、为什么。
    链接目标只信落在 knowledge/cards/ 内且文件存在的——索引可能落后（卡片被删）也可能被改过，
    不能让一行索引把脚本引到仓库外去读文件。
    """
    path = repo / CARDS_INDEX
    if not path.is_file():
        return None, []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return [], [f"{CARDS_INDEX} 读不出（{e}）：被手改过或不是 UTF-8 时，在目标库重跑 kw.py cards --write"]
    rows: list[dict] = []
    notes: list[str] = []
    bad: list[int] = []
    gone = 0
    in_table = False
    base = (repo / CARDS_DIR).resolve()
    for no, line in enumerate(text.splitlines(), 1):
        if not line.startswith("|"):
            if in_table:
                if line.strip() and not line.lstrip().startswith("#"):
                    # 正常的收尾是空行或「## 标签 → 卡片」标题；撞上一行别的文字 = 多半是它丢了行首 |，之后的卡全读不到
                    notes.append(f"表格在第 {no} 行前就结束了，而这一行既不是空行也不是标题——多半是它丢了行首 |，"
                                 "其后的卡片都没读到：在目标库重跑 kw.py cards --write")
                break          # 表格到第一个非表格行为止；文末的「标签 → 卡片」是同一份数据的反查，不解析
            continue
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip())]
        cells = cells[1:] if cells[:1] == [""] else cells
        cells = cells[:-1] if cells[-1:] == [""] else cells
        if not in_table:
            in_table = tuple(cells) == _HEADER
            continue
        if all(c and set(c) <= set("-: ") for c in cells):
            continue           # |---|---|---|---|
        if len(cells) != 4:
            bad.append(no)
            continue
        cid = cells[0].strip("`").strip()
        m = _LINK.search(cells[3])
        rel = urllib.parse.unquote(m.group(1).split("#", 1)[0]) if m else ""
        card = (base / rel).resolve() if rel and "\x00" not in rel else None     # 含 NUL 的链接 resolve() 会抛 ValueError
        if not cid:
            bad.append(no)
        elif card is None or not card.is_relative_to(base) or not card.is_file():
            gone += 1
        else:
            tags = [t.strip() for t in cells[2].split("、") if t.strip() and t.strip() != "—"]
            rows.append({"id": cid, "title": cells[1], "tags": tags, "path": os.path.normpath(f"{CARDS_DIR}/{rel}")})
    if not in_table:
        return [], [f"{CARDS_INDEX} 里找不到卡片表（表头应为「卡片 | 标题 | 标签 | 位置」）：可能被手改过，"
                    "在目标库重跑 kw.py cards --write"]
    if bad:
        notes.append(f"第 {'、'.join(map(str, bad))} 行不是 4 格或卡片 id 为空，已跳过")
    if gone:
        notes.append(f"{gone} 行的卡片文件不存在或不在 {CARDS_DIR}/ 下，已跳过"
                     "（索引落后时在目标库重跑 kw.py cards --write）")
    return rows, notes


def match(rows: list[dict], tags) -> tuple[list[str], list[dict]]:
    """按 tag 检索 → (参与匹配的 tag, 候选卡，按匹配度降序)。

    每张卡的每个索引标签找最佳的一个提取 tag：归一化后相等 = 精确（权重 2）；
    都 ≥ MIN_TAG_LEN 且互为子串 = 包含（权重 1，补词表错位：导入 ~ 导入导出、MQ ~ RocketMQ）。
    同一索引标签只记一次命中（精确优先、其次更长的 tag），不会被重复计分。
    匹配度 = 权重和；同分时精确命中多的在前，再按 id——稳定、可复现。
    """
    qs = clean_tags(tags)
    nq = {q: norm_tag(q) for q in qs}
    cands = []
    for row in rows:
        hits, seen = [], set()
        for t in row["tags"]:
            nt = norm_tag(t)
            if nt in seen:
                continue
            seen.add(nt)
            best = None
            for q in qs:
                how = (2 if nq[q] == nt else
                       1 if min(len(nq[q]), len(nt)) >= MIN_TAG_LEN and (nq[q] in nt or nt in nq[q]) else 0)
                if how and (best is None or (how, len(nq[q])) > (best[0], len(nq[best[1]]))):
                    best = (how, q)
            if best:
                hits.append({"tag": best[1], "index": t, "how": "exact" if best[0] == 2 else "contains"})
        if hits:
            cands.append({"id": row["id"], "title": row["title"], "path": row["path"],
                          "score": sum(2 if h["how"] == "exact" else 1 for h in hits), "hits": hits})
    cands.sort(key=lambda c: (-c["score"], -sum(h["how"] == "exact" for h in c["hits"]), c["id"]))
    return qs, cands


def card_oneliner(repo: Path, rel: str) -> str | None:
    """卡片骨架里的「> **一句话**：…」——判断相关性够用，不必通读整张卡；没有（老骨架）返回 None。"""
    try:
        with open(repo / rel, encoding="utf-8-sig", errors="replace") as f:
            for line in itertools.islice(f, CARD_HEAD_LINES):
                m = _ONELINER.match(line.rstrip("\r\n"))
                if m:
                    return m.group(1).strip()[:ONELINER_CAP]
    except OSError:
        pass
    return None


def _hit_text(h: dict) -> str:
    """一条命中的写法：tag=index（精确）/ tag⊂index（提取的更短）/ tag⊃index（索引的更短）。"""
    if h["how"] == "exact":
        return f"{h['tag']}={h['index']}"
    mark = "⊂" if len(norm_tag(h["tag"])) <= len(norm_tag(h["index"])) else "⊃"
    return f"{h['tag']}{mark}{h['index']}"


def cards_gate(repo: Path, ledger: dict, require_done: bool = True) -> str | None:
    """进 analyzing 前的知识卡关卡：返回拦下的原因，None = 放行。

    候选没经用户确认，从哪条边进 analyzing 都拦——重查会清空已确认的关联，不能悄悄带过去。
    require_done 另要求「做过关联」，只对 intake → analyzing 与续跑指引用；回流边上的旧台账不强制补做。
    因索引不可用而记的「无关联」不算做过：索引之后可用了就重新拦。
    索引里一张可用卡都没有（没有索引 / 读不出）就不拦——旧流程与没有知识库的仓库照旧，关卡也不会变成死锁。"""
    cards = ledger["kb"].get("cards")
    if not cards:
        rows, _ = load_index(repo) if require_done else (None, [])
        return f"目标库有知识卡索引 {CARDS_INDEX}（{len(rows)} 张卡），还没做关联" if rows else None
    if cards["status"] == "pending":
        return "候选知识卡（%s）还没经用户确认" % "、".join(c["id"] for c in cards["candidates"])
    if require_done and cards["status"] == "none" and cards.get("reason") in NO_INDEX_REASONS:
        rows, _ = load_index(repo)
        if rows:
            return f"知识卡索引现在可用了（{CARDS_INDEX}：{len(rows)} 张卡），还没做过关联"
    return None


def _tags_text(cards: dict) -> str:
    """status 里「提取 tag」的一段：没给 tag 写「无」；按业务域检索的（--domain 单独记在 kb.cards.domain）接在后面。"""
    text = "、".join(cards["tags"]) or "无"
    if cards.get("domain"):
        text += f"；业务域：{cards['domain']}"
    return text


def cards_status_lines(repo: Path, ledger: dict) -> list[str]:
    """status 的「关联知识卡」行；没索引又没做过时不占行（旧台账、没有知识库的仓库）。"""
    cards = ledger["kb"].get("cards")
    if not cards:
        rows, _ = load_index(repo)
        if not rows:
            return []
        todo = ("phase=done 后不可再关联，如需修订先 dd.py reopen --reason \"<原因>\"" if ledger["phase"] == "done"
                else "dd.py cards --tags \"<tag,…>\"")
        return [f"关联知识卡：未检索（索引 {CARDS_INDEX}：{len(rows)} 张卡）→ {todo}"]
    tags = _tags_text(cards)
    if cards["status"] == "pending":
        lines = [f"关联知识卡：候选 {len(cards['candidates'])} 张待用户确认（提取 tag：{tags}）"]
        for c in cards["candidates"]:
            hits = "、".join(_hit_text(h) for h in c["hits"])       # 待确认的指引让人来 status 看命中 tag
            lines.append(f"  · {c['id']} {c['title']}（匹配度 {c['score']}；命中 {hits}）{c['path']}")
        return lines
    if cards["status"] == "confirmed":
        if cards["confirmed"]:
            return ["关联知识卡：已确认 %d 张：%s" % (
                len(cards["confirmed"]), "、".join(e["id"] for e in cards["confirmed"]))]
        return [f"关联知识卡：无（确认后一张都没留；提取 tag：{tags}）"]
    reason = cards.get("reason")
    # 当时因索引不可用记的无关联：索引现在可用了要说清楚（关卡会重新拦）
    rows, notes = load_index(repo) if reason in NO_INDEX_REASONS and not cards["candidates"] else (None, [])
    if cards["candidates"]:
        why = f"候选 {len(cards['candidates'])} 张判定不相关"
    elif rows:
        todo = "如需修订先 dd.py reopen" if ledger["phase"] == "done" else "重新 dd.py cards --tags"
        why = f"当时{REASON_TEXT[reason]}，现在索引可用了（{len(rows)} 张卡）→ {todo}"
    elif rows is not None:      # 文件在、却读不出或没有可用行：不能说成「没有索引」
        why = f"当时{REASON_TEXT[reason]}；现在索引在但不可用——{index_problem(rows, notes)}"
    else:
        why = REASON_TEXT.get(reason, "无关联")
    return [f"关联知识卡：无（{why}；提取 tag：{tags}）"]


def intake_guide(repo: Path, ledger: dict) -> str | None:
    """intake 阶段的下一步，随知识卡关联的状态变；不在 intake 返回 None（调用方回落到 _phase_guide）。

    指引要自洽：init 恢复分支、phase no-op 上面不会列候选，所以候选 id 直接写进指引。"""
    if ledger["phase"] != "intake":
        return None
    if not cards_gate(repo, ledger):
        return INPUT_CONFIRM_NEXT
    cards = ledger["kb"].get("cards")
    if cards and cards["status"] == "pending":
        ids = "、".join(c["id"] for c in cards["candidates"])
        return (f"逐张核对候选知识卡（{ids}；路径与命中 tag 见 dd.py status，"
                "重看「一句话」可带原 tag 重跑 dd.py cards --tags），向用户确认后 "
                "dd.py cards --use <id,id> --because \"<原话摘要>\""
                " 或 dd.py cards --none --because \"<原话摘要>\"")
    if cards:      # 记过「无关联」，但当时索引不可用、现在可用了
        dom = f" --domain \"{cards['domain']}\"" if cards.get("domain") else ""     # 业务域单独记着，重查建议照样带上它
        return (f"目标库的知识卡索引现在可用了：把新 tag 并上原来的（{'、'.join(cards['tags']) or '无'}），"
                f"dd.py cards --tags \"<a,b,c>\"{dom} 重新检索关联知识卡")
    return ("先从需求提取 3~8 个关键 tag（业务对象 / 动作 / 业务域的短词；复合词拆开，同义说法各给一个），"
            "dd.py cards --tags \"<a,b,c>\" 检索关联知识卡")


def _next(repo: Path, ledger: dict) -> str:
    return intake_guide(repo, ledger) or _phase_guide(ledger)


def _load_workspace(repo: Path, ws_arg: str | None = None) -> dict | None:
    """读 knowledge-wiki 的工作区文件（vocab 词表与 domains 业务域）。显式 --workspace 读不了报 DDError；
    从 knowledge/wiki.json 的 workspace 兜底读时尽力而为，缺失或损坏返回 None，不挡设计流程。"""
    if ws_arg:
        p = Path(ws_arg)
        try:
            doc = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            raise DDError(f"工作区文件读不出：{ws_arg}（{e}）", next_="检查 --workspace 路径与 JSON 格式后重试")
        if not isinstance(doc, dict):
            raise DDError(f"工作区文件须是 JSON 对象：{ws_arg}", next_="检查 --workspace 内容后重试")
        return doc
    wiki_cfg = repo / "knowledge" / "wiki.json"
    if not wiki_cfg.is_file():
        return None
    try:
        cfg = json.loads(wiki_cfg.read_text(encoding="utf-8-sig"))
        rel = cfg.get("workspace") if isinstance(cfg, dict) else None
        if not isinstance(rel, str) or not rel:
            return None
        p = (repo / rel).resolve()
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def expand_vocab(qs: list[str], ws: dict | None) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """按工作区 vocab（规范名 → [别名…]）双向展开查询 tag → (展开后的 tag 列表, 新增的同义词列表, {原 tag → 它那一组的词})。

    第三个返回值给「命中 / 未命中」用：原词自己没命中、它经词表展开出的同义词命中了，也算这个原词命中。"""
    vocab = ws.get("vocab") if isinstance(ws, dict) else None
    if not isinstance(vocab, dict) or not vocab:
        return list(qs), [], {q: [q] for q in qs}
    groups: list[list[str]] = []
    for canon, aliases in vocab.items():
        if not isinstance(canon, str) or not canon.strip():
            continue
        grp = [canon.strip()]
        if isinstance(aliases, list):
            grp += [a.strip() for a in aliases if isinstance(a, str) and a.strip()]
        groups.append(grp)
    out = list(qs)
    seen = {norm_tag(q) for q in qs}
    added: list[str] = []
    own: dict[str, list[str]] = {}
    for q in qs:
        nq = norm_tag(q)
        own[q] = [q]
        for grp in groups:
            if any(norm_tag(w) == nq for w in grp):
                for w in grp:
                    nw = norm_tag(w)
                    if w != q:
                        own[q].append(w)
                    if len(nw) >= MIN_TAG_LEN and nw not in seen:
                        seen.add(nw)
                        out.append(w)
                        added.append(w)
    return out, added, own


def load_domains(repo: Path) -> dict[str, set[str]]:
    """每张卡片对应的业务域集合（id / 显示名）→ {card_id: {域名…}}。
    综合 knowledge/cards/index.md 的「## 业务域 → 卡片」与 knowledge/cards.json 的 domain 声明。"""
    out: dict[str, set[str]] = {}
    idx = repo / CARDS_INDEX
    if idx.is_file():
        try:
            in_dom = False
            for line in idx.read_text(encoding="utf-8-sig").splitlines():
                s = line.strip()
                if s.startswith("## "):
                    in_dom = "业务域" in s
                    continue
                if in_dom and s.startswith("- "):
                    dom_label, sep, rest = s[2:].partition("：")
                    if not sep:
                        dom_label, sep, rest = s[2:].partition(":")
                    dom_label = dom_label.strip()
                    if sep and dom_label:
                        for cid in re.findall(r"\[`([^`]+)`\]", rest):
                            out.setdefault(cid.strip(), set()).add(dom_label)
        except (OSError, UnicodeDecodeError):
            pass
    reg = repo / "knowledge" / "cards.json"
    if reg.is_file():
        try:
            doc = json.loads(reg.read_text(encoding="utf-8-sig"))
            for f in (doc.get("features") if isinstance(doc, dict) else []) or []:
                if isinstance(f, dict) and isinstance(f.get("id"), str) and isinstance(f.get("domain"), str) and f["domain"]:
                    out.setdefault(f["id"], set()).add(f["domain"])
        except (OSError, ValueError):
            pass
    return out


def _domain_keys(domain_query: str, ws: dict | None) -> tuple[set[str], str]:
    """把用户给的业务域词（id / 显示名 / 别名）展开成归一化匹配集合 → (匹配集合, 展示名)。

    对上几个业务域时报歧义（exit 2）：工作区里 id / 显示名 / 别名跨域重名时按文件顺序取第一个，另一个域的知识卡会被静默排除。"""
    raw = domain_query.strip()
    nq = norm_tag(raw)
    keys = {nq} if nq else set()
    label = raw
    hits: list[tuple[dict, list[str]]] = []
    domains = ws.get("domains") if isinstance(ws, dict) else None
    for d in domains if isinstance(domains, list) else []:
        names = [x.strip() for x in [d.get("id"), d.get("display"), *(d.get("aliases") or [])] if isinstance(x, str) and x.strip()]
        if any(norm_tag(x) == nq for x in names):
            hits.append((d, names))
    if len(hits) > 1:
        raise DDError(f"业务域「{raw}」对上 {len(hits)} 个业务域：{'、'.join(str(d.get('id')) for d, _ in hits)}"
                      "（工作区里 id / 显示名 / 别名跨域重名）", next_="改用业务域 id 重跑 dd.py cards --domain \"<域 id>\"")
    if hits:
        keys.update(norm_tag(x) for x in hits[0][1] if norm_tag(x))
        label = hits[0][0].get("display") or hits[0][0].get("id") or raw
    return keys, label


def match_domain_cards(rows: list[dict], dom_label: str, dom_keys: set[str], card_domains: dict[str, set[str]]) -> list[dict]:
    """按业务域筛选候选卡（匹配集合与展示名由 _domain_keys 给）→ 候选卡列表，按 id 排。"""
    cands = []
    for row in rows:
        doms = card_domains.get(row["id"]) or set()
        hit = next((d for d in sorted(doms) if norm_tag(d) in dom_keys), None)
        if hit is not None:
            cands.append({"id": row["id"], "title": row["title"], "path": row["path"], "score": 2,
                          "hits": [{"tag": f"业务域:{dom_label}", "index": hit, "how": "exact"}]})
    cands.sort(key=lambda c: c["id"])
    return cands


def _lookup(repo: Path, ledger: dict, tags: str | None, domain: str | None = None,
            ws_arg: str | None = None) -> tuple[int, str]:
    kb = ledger["kb"]
    qs: list[str] = []
    if tags is not None:
        given = [t for t in _SPLIT.split(tags.strip()) if t]
        if not given:
            raise DDError("--tags 不能为空", next_="从需求里提取 3~8 个关键 tag 后重跑 dd.py cards --tags \"<a,b,c>\"")
        qs = clean_tags(given)     # 先校验再探索引：有没有索引，--tags 的校验都是同一套
        if not qs:
            raise DDError("--tags 里没有够 2 个字的 tag（%s）" % "、".join(given),
                          next_="换更具体的短词重跑 dd.py cards --tags \"<a,b,c>\"")
    dom = domain.strip() if isinstance(domain, str) else ""
    if domain is not None and not dom:
        raise DDError("--domain 不能为空", next_="给出业务域 id / 显示名 / 别名后重跑 dd.py cards --domain \"<域>\"")
    ws = _load_workspace(repo, ws_arg)
    # 业务域的歧义在打印任何东西之前报：报了错的一次检索不该留半截输出
    dom_keys, dom_label = _domain_keys(dom, ws) if dom else (set(), "")
    rows, notes = load_index(repo)
    print("== 知识卡关联 ==")
    if rows is None or not rows:
        # 没有可用索引 = 无从检索。已有的记录（待确认 / 已确认 / 查过的无关联）原样保留：重查不能因为索引
        # 一时读不出就把用户确认过的关联清掉。从没做过才记为无关联——关卡也不拦，提示重跑 kw.py cards --write
        where = index_problem(rows, notes)
        if kb.get("cards"):
            print(f"{where}——索引不可用，无法重查：保留上次的结果（{kb['cards']['status']}）")
            return (EXIT_FLOW if kb["cards"]["status"] == "pending" else EXIT_OK), _next(repo, ledger)
        reason = "no-index" if rows is None else "index-unusable"
        print(f"{where}——跳过知识卡关联")
        kb["cards"] = {"status": "none", "reason": reason, "tags": qs, "candidates": [], "confirmed": []}
        if dom:
            kb["cards"]["domain"] = dom
        add_history(ledger, "cards-lookup", reason)
        return EXIT_OK, _next(repo, ledger)
    expanded, added_aliases, own = expand_vocab(qs, ws) if qs else ([], [], {})
    _, tag_cands = match(rows, expanded) if expanded else ([], [])
    dom_cands = match_domain_cards(rows, dom_label, dom_keys, load_domains(repo)) if dom else []
    by_id: dict[str, dict] = {c["id"]: c for c in tag_cands}
    for dc in dom_cands:
        if dc["id"] in by_id:
            by_id[dc["id"]]["score"] += dc["score"]
            by_id[dc["id"]]["hits"].extend(dc["hits"])
        else:
            by_id[dc["id"]] = dc
    cands = sorted(by_id.values(), key=lambda c: (-c["score"], -sum(h["how"] == "exact" for h in c["hits"]), c["id"]))
    shown, hidden = cands[:MAX_CANDIDATES], max(len(cands) - MAX_CANDIDATES, 0)
    prev = kb.get("cards") or {}
    # 零命中的重查不清待确认的候选：候选只能经用户确认（--use / --none）落定，换一组 tag 没命中不等于用户否决
    kept = not cands and prev.get("status") == "pending"
    if not kept:
        if prev.get("status") == "confirmed" and prev["confirmed"]:
            print(f"提醒：重新检索会覆盖上次的候选与确认（上次确认的 {len(prev['confirmed'])} 张已清空；"
                  "仍要关联的请把 tag 并上重查）")
        kb["cards"] = {"status": "pending" if cands else "none", "reason": None if cands else "zero-hit",
                       "tags": qs, "candidates": shown, "confirmed": []}
        if dom:
            kb["cards"]["domain"] = dom      # 业务域单独记：混进 tags 的话，之后的重查建议会把它当成 --tags 的词
        add_history(ledger, "cards-lookup", f"tags={'/'.join(qs)} candidates={len(cands)}"
                    + (f" domain={dom}" if dom else "") + (f" shown={len(shown)}" if hidden else ""))

    vocab = sorted({t for r in rows for t in r["tags"]})
    print(f"索引：{CARDS_INDEX}（{len(rows)} 张卡、{len(vocab)} 个标签）")
    for n in notes:
        print(f"  提醒：{n}")
    if qs:
        print(f"提取 tag（{len(qs)}）：{'、'.join(qs)}")
    if added_aliases:
        print(f"工作区词表展开：+{'、'.join(added_aliases)}")
    if dom:
        print(f"业务域检索：{dom_label}（命中 {len(dom_cands)} 张）")
    triples = list(dict.fromkeys(_hit_text(h) for c in cands for h in c["hits"]))

    def group_hit(q: str) -> bool:      # 原词或它经词表展开出的同义词命中了就算命中
        return any(h["tag"] == w for w in own.get(q, [q]) for c in cands for h in c["hits"])

    hit = [q for q in qs if group_hit(q)]
    if qs:
        print(f"命中 tag（{len(hit)}/{len(qs)}）：{'、'.join(triples) or '（无）'}")
        miss = [q for q in qs if q not in hit]
        if miss:
            print(f"未命中 tag（{len(miss)}）：{'、'.join(miss)}（多半是词表里没有这个词；有同义写法可并上重查）")
    elif triples:
        print(f"命中：{'、'.join(triples)}")
    if not cands:
        rest = vocab[VOCAB_CAP:]
        if kept:
            ids = "、".join(c["id"] for c in prev["candidates"])
            print(f"候选卡：无——上次待确认的候选（{ids}）原样保留（零命中的重查不算否决）；"
                  "都不要了就 dd.py cards --none --because \"<原话摘要>\"")
            return EXIT_FLOW, _next(repo, ledger)
        print("候选卡：无——按无关联处理")
        print(f"索引标签词表（{len(vocab)}）：{'、'.join(vocab[:VOCAB_CAP])}{'…' if rest else ''}"
              "（对照词表可再提一次 tag 重查；确实没有贴切的就按无关联继续）")
        return EXIT_OK, _next(repo, ledger)
    more = f"，另有 {hidden} 张弱匹配未列出" if hidden else ""
    print(f"候选卡（{len(shown)}，按匹配度降序）{more}：")
    for i, c in enumerate(shown, 1):
        print(f"{i}. {c['id']}｜{c['title'] or '（无标题）'}｜匹配度 {c['score']}")
        print(f"   路径：{c['path']}")
        print(f"   一句话：{card_oneliner(repo, c['path']) or '（无一句话简介，读卡片头部判断）'}")
        print("   命中：" + "、".join(_hit_text(h) for h in c["hits"]))
    print(JUDGE_HINT)
    return EXIT_FLOW, PENDING_NEXT


def _options_text(known: dict) -> str:
    ids = sorted(known)
    return "、".join(ids[:OPTIONS_CAP]) + (f" 等 {len(ids)} 张" if len(ids) > OPTIONS_CAP else "")


def _settle(repo: Path, ledger: dict, ids: str | None, because: str) -> str:
    """--use / --none：把用户的确认落账（候选原样留着：status 要靠它说出「判定不相关」的是哪几张）。"""
    kb = ledger["kb"]
    cards = kb.setdefault("cards", {"status": "none", "reason": None, "tags": [], "candidates": [], "confirmed": []})
    print("== 知识卡关联 ==")
    if ids is None:
        cards["status"], cards["confirmed"], cards["reason"] = "none", [], "rejected"
        add_history(ledger, "cards-none", f"because={because}")
        print(f"已记为无关联知识卡（{because}）")
        return _next(repo, ledger)
    # 以索引现有的卡为准；台账里的旧候选只补索引里已经没有的 id，且文件还在才算——卡被挪过就记新路径，
    # 不记死路径。用户点名「把 xxx 也算上」时，也不必先猜一个能命中的 tag 把它扫成候选
    rows, _ = load_index(repo)
    known = {r["id"]: r for r in rows or []}
    for c in cards.get("candidates") or []:
        if c["id"] not in known and (repo / c["path"]).is_file():
            known[c["id"]] = c
    # 索引里的 id 是反引号写法（load_index 已剥）：照抄过来的也认
    want = [i for i in dict.fromkeys(x.strip("`").strip() for x in _SPLIT.split(ids.strip())) if i]
    unknown = [i for i in want if i not in known]
    if not want or unknown:
        retry = "重跑 dd.py cards --use <id,id> --because \"<原话摘要>\""
        if not want:
            raise DDError("卡片 id 不能为空", next_="从索引现有的卡里选，" + retry)
        if not known:
            raise DDError("没有可选的卡片：目标库没有可用的知识卡索引，也没检索过候选",
                          next_="先 dd.py cards --tags \"<a,b,c>\" 检索出候选，再 " + retry)
        raise DDError("未知卡片 id：%s（可选：%s）" % ("、".join(unknown), _options_text(known)),
                      next_="从索引现有的卡里选，" + retry)
    cards["confirmed"] = [{"id": known[i]["id"], "title": known[i]["title"], "path": known[i]["path"]} for i in want]
    cards["status"], cards["reason"] = "confirmed", None
    add_history(ledger, "cards-confirm", f"ids={','.join(want)} because={because}")
    print(f"已确认关联知识卡（{len(want)}）：")
    for e in cards["confirmed"]:
        print(f"  · {e['id']} {e['title']} —— {e['path']}")
    return _next(repo, ledger)


def cmd_cards(args, repo: Path) -> tuple[int, str]:
    ledger = load_ledger(repo, _arg_feature(args))
    lookup_on = args.tags is not None or getattr(args, "domain", None) is not None
    modes = [name for name, on in (("--tags/--domain", lookup_on), ("--use", args.use), ("--none", args.none)) if on]
    if len(modes) != 1:
        raise DDError("--tags / --domain 与 --use / --none 须且只能选一种模式（本次：%s）" % ("、".join(modes) or "无"),
                      next_="检索：dd.py cards --tags \"<a,b,c>\"（或 --domain \"<域>\"）；确认：dd.py cards --use <id,id> --because \"<原话摘要>\""
                            " 或 dd.py cards --none --because \"<原话摘要>\"")
    if ledger["phase"] == "done":
        raise DDError("phase=done 已终态，关联知识卡不可再改", next_="如需修订请先 dd.py reopen --reason \"<原因>\"")
    because = (args.because or "").strip()
    if modes[0] == "--tags/--domain":
        if args.because:
            raise DDError("--because 只配合 --use / --none", next_="去掉 --because 后重试")
        code, nxt = _lookup(repo, ledger, args.tags, domain=getattr(args, "domain", None),
                            ws_arg=getattr(args, "workspace", None))
    else:
        if not because:
            raise DDError("--because 必填（记录用户确认原话摘要，供审计）")
        code, nxt = EXIT_OK, _settle(repo, ledger, args.use if modes[0] == "--use" else None, because)
    save_ledger(repo, ledger)
    return code, nxt
