"""卡片的证据与指纹：卡片里引用了哪些行段、这些行段的内容变没变。

指纹 = 被引用行段的内容哈希，记在 `knowledge/cards/evidence.json`（脚本写）。
行号漂移（上方增删了行、原文还在）不算过期：能在文件里找回原文，卡片里的行号由脚本改。"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from .util import CARDS_DIR, ENTRIES_DIR, EVIDENCE_NAME, KwError, cr_to_lf, fence_state, file_lines, read_text


# 证据的两种写法：链接锚点 `[..](相对路径#L起-L止)`，反引号 `路径:L起-L止`（路径里可以有空格，但不能跨行）
LINK_REF = re.compile(r"\]\(([^)\s#]+)#L(\d+)(?:-L?(\d+))?\)")

# 不带行号的链接（入口索引页这类）：不是证据，指纹管不到，只查它的页面还在不在
PAGE_LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)\s]*)?\)")

CODE_REF = re.compile(r"`([^`\n]+?):L(\d+)(?:-L?(\d+))?`")

# 紧挨在链接前面、文字里带着行号的方括号：[文件:L起-L止、[文件:L起 或 [L起-L止（卡片模板把行号写了两遍）。
# 链接的匹配从 ] 开始，所以这里给的文本止于 ] 之前——不带右括号。第 1 组是带冒号的「文件名:」，只有行号时没有
LABEL_NUMS = re.compile(r"\[((?:[^\[\]\n]*?):)?L(\d+)(?:-L?(\d+))?$")

# 行数 × 行段超过这个数就不逐窗口找漂移了（见 find_window）
WINDOW_CAP = 4 * 10 ** 6

# 开头容得下 BOM 与 CRLF：Windows 上保存、或 git autocrlf 检出的卡片也是卡片
FRONT_RE = re.compile(r"\A﻿?---\r?\n(.*?)\r?\n---\r?\n", re.S)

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
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as e:                          # 读不了（权限、该是文件的地方是目录）不等于没有：当成没有的话，体检只说卡都「待盖戳」，原因一个字不提
        raise KwError("%s 读不了（%s）" % (EVIDENCE_NAME, e))
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    return {k: v for k, v in doc.items() if isinstance(v, dict)}   # 值不是对象的（merge 留下的 null、字符串）当作没有：重新盖戳


def _refs(text, base, root=None):
    """文本里每处证据 → [(match, 证据)]，按出现位置排。证据 = (仓库相对路径, 起, 止, 原文, 是不是链接)。

    链接的相对路径按卡片所在目录还原；引擎给索引页的链接是转义过的（括号、空格、中文），卡片照抄它，所以解回来——
    解码写法找得到文件就解码（两种拼法都在时解码的赢，且一直赢：不然文件一出现一消失，记在 evidence.json 里的键会来回翻）。
    反引号里直接写仓库相对路径；一格反引号里夹着散文塞了两处引用的（`a.rs:L10 and b.rs:L20`）不是证据。"""
    out = []
    for m in LINK_REF.finditer(text):
        if re.match(r"^[a-z][a-z0-9+.\-]*:", m.group(1), re.I):
            continue                           # 外部链接不是证据
        start = int(m.group(2))
        path = posixpath.normpath(posixpath.join(base, m.group(1)))
        decoded = posixpath.normpath(posixpath.join(base, unquote(m.group(1))))
        if decoded != path and (root is None or (Path(root) / decoded).is_file()):
            path = decoded
        out.append((m, (path, start, int(m.group(3) or start), m.group(0)[2:-1], True)))
    for m in CODE_REF.finditer(text):
        if re.search(r":L\d", m.group(1)):
            continue                           # 一格反引号里两处引用夹着散文
        start = int(m.group(2))
        out.append((m, (m.group(1), start, int(m.group(3) or start), m.group(0)[1:-1], False)))
    return sorted(out, key=lambda x: x[0].start())


def parse_refs(text, base, root=None):
    """卡片里的证据 → [(仓库相对路径, 起, 止, 原文, 是不是链接)]，同一行段只留一条，稳定排序。"""
    out = {}
    for _, ref in _refs(text, base, root):
        out[(ref[0], ref[1], ref[2])] = ref
    return [out[k] for k in sorted(out)]


def ref_key(ref):
    return "%s:L%d-L%d" % (ref[0], ref[1], ref[2])


def range_hash(lines, start, end):
    """一段行的内容指纹：行尾空白不算，其余逐字算。"""
    return hashlib.sha256("\n".join(x.rstrip() for x in lines[start - 1:end]).encode("utf-8")).hexdigest()


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def find_window(lines, start, span, want):
    """行号漂移：被引用的 span 行原文搬到了哪里。多处命中取离原位置最近的；找不到返回 None。
    shortcut: 行数 × 行段超过 400 万就不找了、当过期（宽引用在大文件里逐窗口重哈希要跑上几分钟），真遇到再换滚动哈希"""
    if span * len(lines) > WINDOW_CAP:
        return None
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
            for r in parse_refs(text, posixpath.dirname(rel), root)}


def wide_refs(refs):
    """超过 80 行的证据。这么宽的引用动不动就过期，写卡时要点出来让人收窄。"""
    return [ref_key(r) for r in refs if r[2] - r[1] + 1 > 80]


def dead_page_links(text, base, root):
    """卡片里指向入口索引页、页面却不存在的链接 → [仓库相对路径]。
    这种链接不带行号，不是证据：索引页改名、合并之后（引擎的规则变了、代码重构了）卡片照样「新鲜」，
    以前只有体检的链接检查报。围栏里的、指向别处的、外部链接不管。"""
    out, fence = [], 0
    for raw in cr_to_lf(text).split("\n"):
        fence, tog = fence_state(fence, raw)
        if tog or fence:
            continue
        for m in PAGE_LINK.finditer(raw):
            if re.match(r"^[a-z][a-z0-9+.\-]*:", m.group(1), re.I):
                continue                           # 外部链接
            path = posixpath.normpath(posixpath.join(base, unquote(m.group(1))))
            if path.startswith(ENTRIES_DIR + "/") and not (Path(root) / path).is_file():
                out.append(path)
    return sorted(set(out))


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
    refs = parse_refs(text, posixpath.dirname(rel), root)
    if not refs:
        return "invalid", {}, [], "卡片里没有证据链接"
    lost = lost_sections(text)
    if lost:
        return "invalid", {}, [], "九节要齐全、标题照模板：%s 不对" % "、".join(lost)
    bad = [r for r in refs if (r[0].startswith(("../", "/")) or posixpath.isabs(r[0]) or not (Path(root) / r[0]).is_file()
            or not 1 <= r[1] <= r[2] <= len(file_lines(root, r[0])))]
    current = evidence_of(root, text, rel)
    dead = dead_page_links(text, posixpath.dirname(rel), root)
    if record is None or record.get("card") != text_hash(text):
        # 没盖过戳的卡说「过期」会让人看不懂（它没有可「过」的指纹）：还是「待盖戳」，链接的毛病写进说明
        wide = wide_refs(refs)
        note = ("证据范围过大 %d 处：%s" % (len(wide), "、".join(wide[:4]))) if wide else ""
        if bad:                 # 证据表给空的：--write 靠它知道这张不盖——盖了，假指纹进了 evidence.json，下一遍就成了「过期」
            note = "；".join(x for x in (note, "证据链接先要能解析：%s 指向的行段已不存在" % ref_key(bad[0])) if x)
            current = {}
        if dead:                 # 同理：入口索引页的链接指空也不盖——盖了，这张坏链卡就永远是「新鲜」
            note = "；".join(x for x in (note, "入口索引页链接先要能解析：%s 已不存在" % dead[0]) if x)
            current = {}
        return "unstamped", current, [], note
    if bad:
        return "stale", {}, [], "%s 指向的行段已不存在" % ref_key(bad[0])
    if dead:                    # 内容未必过期：索引页挪走了而已，把链接改指到现在的页面再盖戳，不用整卡重写
        return "stale", {}, [], ("入口索引页链接指向的页面已不存在：%s——索引页改名或合并了，把链接改指到现在的页面，再重新盖戳"
                                 % dead[0])
    want = record.get("evidence") or {}
    moved, drift = {}, []
    for r in refs:
        old = want.get(ref_key(r))
        if old is None:
            return "unstamped", current, [], ""        # 指纹与卡片对不上：重新盖
        if old == current[ref_key(r)]:
            moved[ref_key(r)] = old
            continue
        lines = file_lines(root, r[0])
        span = r[2] - r[1] + 1
        start = find_window(lines, r[1], span, old)
        if start is None:
            if span * len(lines) > WINDOW_CAP:    # 不是真变了，是太宽没找：不用整卡重写
                return "stale", {}, [], ("%s 太宽，不逐窗口找漂移（%d 行的引用 × %d 行的文件，超过上限）：内容未必变了——"
                                         "证据收到 %d 行以内、行号对到现在的位置，再重新盖戳"
                                         % (ref_key(r), span, len(lines), min(80, max(1, WINDOW_CAP // len(lines)))))
            return "stale", {}, [], "%s 的内容变了" % ref_key(r)
        moved["%s:L%d-L%d" % (r[0], start, start + r[2] - r[1])] = old
        drift.append((r, start))
    return "fresh", moved, drift, ""


def apply_drift(text, drift, base, root=None):
    """把漂移的行号改到原文现在所在的位置。按出现的位置逐处改：同一行段的链接与反引号两种写法都改到，
    链接文字里重复了一遍的行号也改到；两条证据前后互换时也不会把刚改好的那一处再改回去。root 要与 inspect 用的同一个：路径怎么还原得两边一致。"""
    move = {(r[0], r[1], r[2]): start for r, start in drift}
    out, last = [], 0
    for m, r in _refs(text, base, root):
        start = move.get((r[0], r[1], r[2]))
        if start is None:
            continue
        if m.start() < last:              # 反引号里包着链接：整段已按外层引用改过，里层那处不再重复拼（空切片会拼出乱码）
            continue
        nums = _nums(start, start + r[2] - r[1])
        head = text[last:m.start()]
        lm = LABEL_NUMS.search(head) if r[4] else None
        if lm and int(lm.group(2)) == r[1] and int(lm.group(3) or r[1]) == r[2]:
            # 卡片模板的写法把行号写了两遍：[文件:L起-L止](路径#L起-L止)。只改锚点的话卡面上留着旧行号，
            # 状态却是「新鲜」。文字里的行号就是这条证据的旧行号才改——引的是别处行号的不动。
            # lm.end() 之后的文本要接回去：$ 锚在行尾换行之前，标签与链接之间折了行的，不接就丢了那个换行
            head = head[:lm.start()] + "[" + (lm.group(1) or "") + nums + head[lm.end():]      # 右括号在后面的替换串里
        out.append(head)
        out.append("](%s#%s)" % (m.group(1), nums) if r[4] else "`%s:%s`" % (m.group(1), nums))
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def heal_labels(text, base, root=None):
    """旧引擎修行号漂移时只改了锚点、没改链接文字：卡面上写着旧行号，状态却是「新鲜」。
    把链接文字里与锚点对不上的行号改成锚点里的（锚点是以现在为准的）。→ (新文本, 改了几处)

    只认模板写法的标签：纯行号 [L2-L3]，或文件名与锚点文件对得上的 [a.rs:L2-L3]。前缀是别的文字的
    （[历史位置:L9]）是有意的交叉引用——apply_drift 对同一种写法也是不动的（「引的是别处行号的不动」），
    这里不能把它当成旧引擎的漏改。"""
    out, last, n = [], 0, 0
    for m, r in _refs(text, base, root):
        if not r[4] or m.start() < last:
            continue
        head = text[last:m.start()]
        lm = LABEL_NUMS.search(head)
        pre = (lm.group(1) or "") if lm else ""
        template_shape = not pre or pre.endswith(posixpath.basename(r[0]) + ":")
        if lm and template_shape and lm.group(0) != "[" + pre + _nums(r[1], r[2]):
            head, n = head[:lm.start()] + "[" + pre + _nums(r[1], r[2]) + head[lm.end():], n + 1
        out.append(head)
        out.append(text[m.start():m.end()])
        last = m.end()
    out.append(text[last:])
    return "".join(out), n


def _nums(start, end):
    return "L%d" % start if start == end else "L%d-L%d" % (start, end)


def stray_cards(root, wanted, ids):
    """卡片目录里不该在那里的卡 → (孤儿, 其余)。只认开头写着 kind: feature_card 的文件。

    孤儿 = 登记表里已经没有这个功能（只报不删：重命名过功能 id 的，卡是手写的，删了就没了）；
    其余（功能还在但位置不对、没写 card:）也只报不删。"""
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
