"""卡片的证据与指纹：卡片里引用了哪些行段、这些行段的内容变没变。

指纹 = 被引用行段的内容哈希，记在 `knowledge/cards/evidence.json`（脚本写）。
行号漂移（上方增删了行、原文还在）不算过期：能在文件里找回原文，卡片里的行号由脚本改。"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
from pathlib import Path

from .util import CARDS_DIR, EVIDENCE_NAME, file_lines, read_text


# 证据的两种写法：链接锚点 `[..](相对路径#L起-L止)`，反引号 `路径:L起-L止`
LINK_REF = re.compile(r"\]\(([^)\s#]+)#L(\d+)(?:-L?(\d+))?\)")

CODE_REF = re.compile(r"`([^\s`:]+):L(\d+)(?:-L?(\d+))?`")

FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)

LABEL = {"missing": "缺卡", "invalid": "开头不对", "unstamped": "待盖戳", "stale": "过期", "fresh": "新鲜"}

# 九节的标题，与 templates/card.md 的骨架一一对应
SECTIONS = ("功能全貌", "接口", "数据库表", "核心组件", "主干流程", "关键规则", "边界与异常", "需求 ↔ 实现", "关联")


def lost_sections(text):
    """九节里缺的或标题写错的 → ["第 3 节 数据库表", …]。"""
    return ["第 %d 节 %s" % (i, name) for i, name in enumerate(SECTIONS, 1)
            if not re.search(r"^## %d\. %s\s*$" % (i, re.escape(name)), text, re.M)]


def load_evidence(root):
    """证据指纹 knowledge/cards/evidence.json。坏了当作没有：全部重新盖戳。"""
    path = Path(root) / EVIDENCE_NAME
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def parse_refs(text, base):
    """卡片里的证据 → [(仓库相对路径, 起, 止, 原文, 是不是链接)]，去重后稳定排序。

    链接的相对路径按卡片所在目录还原；反引号里直接写仓库相对路径。"""
    out = {}
    for m in LINK_REF.finditer(text):
        if re.match(r"^[a-z][a-z0-9+.\-]*:", m.group(1), re.I):
            continue                           # 外部链接不是证据
        start = int(m.group(2))
        path = posixpath.normpath(posixpath.join(base, m.group(1)))
        out[(path, start, int(m.group(3) or start))] = (path, start, int(m.group(3) or start), m.group(0)[2:-1], True)
    for m in CODE_REF.finditer(text):
        start = int(m.group(2))
        out[(m.group(1), start, int(m.group(3) or start))] = (
            m.group(1), start, int(m.group(3) or start), m.group(0)[1:-1], False)
    return [out[k] for k in sorted(out)]


def ref_key(ref):
    return "%s:L%d-L%d" % (ref[0], ref[1], ref[2])


def range_hash(lines, start, end):
    """一段行的内容指纹：行尾空白不算，其余逐字算。"""
    return hashlib.sha256("\n".join(x.rstrip() for x in lines[start - 1:end]).encode("utf-8")).hexdigest()


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def find_window(lines, start, span, want):
    """行号漂移：被引用的 span 行原文搬到了哪里。多处命中取离原位置最近的；找不到返回 None。"""
    best = None
    for i in range(len(lines) - span + 1):
        if (range_hash(lines, i + 1, i + span) == want
                and (best is None or abs(i + 1 - start) < abs(best - start))):
            best = i + 1
    return best


def front_id(text):
    """卡片开头 front matter 里的 `card:` 值；不是卡片（没有 kind: feature_card）返回 None。"""
    m = FRONT_RE.match(text)
    if not m or not re.search(r"^kind:\s*feature_card\s*$", m.group(1), re.M):
        return None
    c = re.search(r"^card:\s*(\S+)\s*$", m.group(1), re.M)
    return c.group(1) if c else ""


def evidence_of(root, text, rel):
    """一张卡当下的证据表：{路径:L起-L止: 内容指纹}。"""
    return {ref_key(r): range_hash(file_lines(root, r[0]), r[1], r[2])
            for r in parse_refs(text, posixpath.dirname(rel))}


def wide_refs(refs):
    """超过 80 行的证据。这么宽的引用动不动就过期，写卡时要点出来让人收窄。"""
    return [ref_key(r) for r in refs if r[2] - r[1] + 1 > 80]


def inspect(root, rel, fid, record):
    """一张卡的现状 → (状态, 证据表, 漂移, 说明)。

    状态：missing 缺卡 / invalid 开头不对 / unstamped 待盖戳（新写的，或盖戳之后又被改过）/
    stale 过期 / fresh 新鲜。漂移 = [(证据, 新起始行)]：原文还在，只是上方增删了行。
    待盖戳的卡如果引得太宽，说明里点名，写卡的 agent 自检时就能看到。"""
    path = Path(root) / rel
    if not path.is_file():
        return "missing", {}, [], ""
    text = read_text(path)
    if front_id(text) != fid:
        return "invalid", {}, [], "开头的 front matter 要有 kind: feature_card 和 card: %s" % fid
    refs = parse_refs(text, posixpath.dirname(rel))
    if not refs:
        return "invalid", {}, [], "卡片里没有证据链接"
    lost = lost_sections(text)
    if lost:
        return "invalid", {}, [], "九节要齐全、标题照模板：%s 不对" % "、".join(lost)
    for r in refs:
        target = Path(root) / r[0]
        if (r[0].startswith(("../", "/")) or posixpath.isabs(r[0]) or not target.is_file()
                or not 1 <= r[1] <= r[2] <= len(file_lines(root, r[0]))):
            return "stale", {}, [], "%s 指向的行段已不存在" % ref_key(r)
    current = evidence_of(root, text, rel)
    if record is None or record.get("card") != text_hash(text):
        wide = wide_refs(refs)
        return "unstamped", current, [], ("证据范围过大 %d 处：%s" % (len(wide), "、".join(wide[:4]))) if wide else ""
    want = record.get("evidence") or {}
    moved, drift = {}, []
    for r in refs:
        old = want.get(ref_key(r))
        if old is None:
            return "unstamped", current, [], ""        # 指纹与卡片对不上：重新盖
        if old == current[ref_key(r)]:
            moved[ref_key(r)] = old
            continue
        start = find_window(file_lines(root, r[0]), r[1], r[2] - r[1] + 1, old)
        if start is None:
            return "stale", {}, [], "%s 的内容变了" % ref_key(r)
        moved["%s:L%d-L%d" % (r[0], start, start + r[2] - r[1])] = old
        drift.append((r, start))
    return "fresh", moved, drift, ""


def apply_drift(text, drift):
    """把漂移的行号改到原文现在所在的位置。"""
    for ref, start in drift:
        _, old_start, old_end, raw, is_link = ref
        nums = "L%d" % start if old_end == old_start else "L%d-L%d" % (start, start + old_end - old_start)
        head = raw.rsplit("#" if is_link else ":", 1)[0]
        if is_link:
            text = text.replace("(%s)" % raw, "(%s#%s)" % (head, nums))
        else:
            text = text.replace("`%s`" % raw, "`%s:%s`" % (head, nums))
    return text


def stray_cards(root, wanted, ids):
    """卡片目录里不该在那里的卡 → (孤儿, 其余)。只认开头写着 kind: feature_card 的文件。

    孤儿 = 登记表里已经没有这个功能，--write 时删；其余（功能还在但位置不对、没写 card:）只报不删。"""
    base = Path(root) / CARDS_DIR
    orphans, others = [], []
    if not base.is_dir():
        return orphans, others
    for p in sorted(base.rglob("*.md")):
        rel = p.relative_to(root).as_posix()
        cid = front_id(read_text(p, cap=4096)) if rel not in wanted else None
        if cid is None:
            continue                     # 在对的位置上，或者不是卡片：都不归这里管
        (orphans if cid and cid not in ids else others).append(rel)
    return orphans, others
