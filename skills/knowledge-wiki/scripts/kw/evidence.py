"""卡片的证据与指纹：卡片里引用了哪些行段、这些行段的内容变没变。

指纹 = 被引用行段的内容哈希，记在 `knowledge/cards/evidence.json`（脚本写）。
行号漂移（上方增删了行、原文还在）不算过期：能在文件里找回原文，卡片里的行号由脚本改。"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import stat
from pathlib import Path
from urllib.parse import unquote

from .ontology import REL_NAMES, REL_ORDER
from .workspace import vocab_note
from .util import (CARDS_DIR, ENTRIES_DIR, EVIDENCE_NAME, KwError, LEDGER_NAME, READ_CAP, cr_to_lf, fence_state, file_lines,
    md_path, open_fence, read_exact, read_text, to_lf, walk_tree)


# 证据的两种写法：链接锚点 `[..](相对路径#L起-L止)`，反引号 `路径:L起-L止`（路径里可以有空格，但不能跨行）
# 行号限 9 位（十亿行内）：避免超长数字串在 Python ≥3.11 触发 int() 4300 位上限裸崩
LINK_REF = re.compile(r"\]\(([^)\s#]+)#L(\d{1,9})(?:-L?(\d{1,9}))?\)")

# 不带行号的链接（入口索引页这类）：不是证据，指纹管不到，只查它的页面还在不在
PAGE_LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)\s]*)?\)")

# 同上，连链接文字、锚点一起取：索引页改名之后把链接改指到新页时，文字等于旧页文件名的要一起换，锚点原样带走
PAGE_LINK_TEXT = re.compile(r"\[([^\]\n]*)\]\(([^)\s#]+)((?:#[^)\s]*)?)\)")

# 卡片「过期」说明里点名入口索引页链接的那一句的开头（对不到新页、要人手改的那种）
DEAD_NOTE = "入口索引页链接指向的页面已不存在"

# 同一种链接、但旧页对得到新页：cards --write 自己改指，说明里只是提一句（按这个开头认出来给体检报数）
RELINK_NOTE = "入口索引页链接 %d 处指向已经挪走的页，--write 自动改指"

CODE_REF = re.compile(r"`([^`\n]+?):L(\d{1,9})(?:-L?(\d{1,9}))?`")

# 协议开头的样子（https:、mailto:）。带 // 的才是外部地址，见 _external；入口索引页的死链检查也拿它滤外部链接
SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*:", re.I)

# 紧挨在链接前面、文字里带着行号的方括号：[文件:L起-L止、[文件:L起 或 [L起-L止（卡片模板把行号写了两遍）。
# 链接的匹配从 ] 开始，所以这里给的文本止于 ] 之前——不带右括号。第 1 组是带冒号的「文件名:」，只有行号时没有。
# 收尾用向前看：标签后面只剩空白（同一行、折了行的、中间空一行的都算，LF / CRLF / 只有 CR 不挑）就到链接了，空白留给调用方接回去。
# 以前是裸 $、后来只容一个行尾：CRLF 的卡上折了行的标签配不上，空行隔开的标签永远配不上——锚点改了，卡面一直留着旧行号
LABEL_NUMS = re.compile(r"\[((?:[^\[\]\n]*?):)?L(\d{1,9})(?:-L?(\d{1,9}))?(?=\s*\Z)")

# 行数 × 行段超过这个数就不逐窗口找漂移了（见 find_window）
WINDOW_CAP = 4 * 10 ** 6

# 开头容得下 BOM 与 CRLF：Windows 上保存、或 git autocrlf 检出的卡片也是卡片
FRONT_RE = re.compile(r"\A﻿?---\r?\n(.*?)\r?\n---\r?\n", re.S)

LABEL = {"missing": "缺卡", "invalid": "开头不对", "unstamped": "待盖戳", "stale": "过期", "fresh": "新鲜"}

# 节的标题，与 templates/card.md 的骨架一一对应。第 10、11 节是后加的：盖过戳、没再动过的老卡只认前九节（见 inspect）
SECTIONS = ("功能全貌", "接口", "数据库表", "核心组件", "主干流程", "关键规则", "边界与异常", "需求 ↔ 实现", "关联",
            "关联系统接口", "中间件与应用场景")
OLD_COUNT = 9     # 加节之前的节数：放宽只对盖过戳、正文没动的老卡，放宽到这一节
OLD_NOTE = "老骨架：缺%s——不拦，改到哪张补哪张；补上后 --write 重新盖戳"
ADDED = "第 %s 节（%s）" % ("、".join(str(i) for i in range(OLD_COUNT + 1, len(SECTIONS) + 1)), "、".join(SECTIONS[OLD_COUNT:]))
LEGACY_HINT = "补上缺的节再自检；例外：加后两节之前写的九节老卡、evidence.json 又丢了，才用 cards --write --legacy 盖回戳"

# 标签：卡片开头 front matter 里的 tags 行，卡片索引按它反查。一行写完：`tags: [a, b]`
TAGS_MIN, TAGS_MAX, TAG_LEN = 2, 5, 30
TAGS_LINE = re.compile(r"(?m)^tags:[ \t]*(.*?)[ \t]*$")     # 开头里的一行：值在 group 1（text_hash 也按「以 tags: 起头的行」整行抹掉）
TAG_BAD = re.compile(r"[\[\]|〈〉]")     # 方括号是列表的边界、竖线撑破索引的表格、〈〉是模板与 brief 里的占位符
TAGS_RULE = "2–5 个主题词写在一行，如 tags: [人事, 导入导出]；每个不超过 30 个字，不带 [ ] | 〈 〉"
TAG_NOTE = "缺标签：开头的 front matter 没有 tags——不拦，改到哪张补哪张（补法见 write-card.md「补标签」）"


def _scan_sections(text, count):
    """前 count 节按模板顺序对不上的 → [(第几节, 标题, 排到了它后面的那一节)]。
    第三项是 0：缺这一节，或标题写错了。不是 0：这一节在，只是太靠前——第 2、3 节贴反时报第 3 节，跟在它后面的第 2 节记在第三项。"""
    body, at, prev, out = _blank_fenced(text), 0, 0, []
    for i, name in enumerate(SECTIONS[:count], 1):
        m = re.search(r"^## %d\. %s\s*$" % (i, re.escape(name)), body[at:], re.M)
        if m is None:
            early = prev and re.search(r"^## %d\. %s\s*$" % (i, re.escape(name)), body[:at], re.M)
            out.append((i, name, prev if early else 0))
        else:
            at += m.start()
            prev = i
    return out


def _misplaced(scan):
    """排反了的节 → ["第 2 节 接口 排到了第 3 节 数据库表 后面", …]。"""
    return ["第 %d 节 %s 排到了第 %d 节 %s 后面" % (late, SECTIONS[late - 1], i, name) for i, name, late in scan if late]


def _sections_note(scan):
    """「开头不对」里讲节的那一句。缺的、标题写错的排前面；只是排得靠前的（lost_sections 也把它们算作缺）不混进去——
    混在一起说「第 3 节 不对」，作者对着模板看第 3 节，标题没毛病；另起一句点明是谁排到了谁后面。"""
    lost = "、".join("第 %d 节 %s" % (i, name) for i, name, late in scan if not late)
    after = _misplaced(scan)
    return "；".join(x for x in (
        "各节要齐全、标题照模板：%s 不对" % lost if lost else "",
        ("各节的顺序照模板：" if not lost else "") + "、".join(after) if after else "",
        LEGACY_HINT if not after and all(i > OLD_COUNT for i, _, _ in scan) else "") if x)


def lost_sections(text, count=len(SECTIONS)):
    """前 count 节里缺的、标题写错的、顺序不对的 → ["第 3 节 数据库表", …]。
    ``` 围栏里的标题不算有（卡里嵌了一份骨架示例的）；一章要比一章靠后，贴反了的算缺。谁排到了谁后面见 _scan_sections。"""
    return ["第 %d 节 %s" % (i, name) for i, name, _ in _scan_sections(text, count)]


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
    # 形状坏的记录（merge 留下的 null、字符串、列表，被并成数组的指纹）当作没有：重新盖戳（什么算坏见 _sane）
    return {k: v for k, v in doc.items() if _sane(v)}


def _sane(record):
    """evidence.json 的一条记录形状对不对：{正文哈希, {证据: 指纹}}，指纹是字符串。
    只滤外层的话，正文哈希对得上的卡走到指纹比对时裸崩，cards 整条命令报 traceback；指纹不是字符串的留下的话，
    卡与源码都没动也永远「过期」（拿它去比 sha256 永远不相等）。"""
    table = record.get("evidence", {}) if isinstance(record, dict) else None
    return isinstance(table, dict) and all(isinstance(h, str) for h in table.values())


def _outside(path):
    """越出仓库的路径：绝对路径（含 UNC、Windows 盘符——盘符相对的 `C:src` 也算，它在 Windows 上相对的是那个盘的当前目录），或归一之后
    还带 .. 的——反引号写法原样存路径，`a/../../x` 这样夹在中间的也算（只看开头它就绕过去了）。反斜杠先当分隔符折过来再判：
    Linux 上 `a\\..\\..\\x`、`C:\\src` 只是个怪文件名，Windows 上却读得到仓库外。
    盘符在 Windows 上都算；别的平台只认后面还有分隔符的——名字第二个字符是冒号的文件（`c:x.rs`）在那儿是仓库里的普通文件。
    先归一再判，链接、反引号两种写法同一个口径（`a/../b` 折叠后还在仓库里，不算）。这样的证据只报、不读：
    读了就能拿一张卡探仓库外有没有某个文件（stale 同一条规矩）"""
    n = posixpath.normpath(path.replace("\\", "/"))
    drive = re.match(r"[A-Za-z]:", n) and (os.name == "nt" or "/" in n)
    return bool(drive) or n.startswith("/") or ".." in Path(n).parts


def _symlink_violation(root_real, target, norm):
    """目标本身或其父目录经过符号链接（与 OpenWiki resolver.js 的 lstat+realpath 闸一致）。文件不存在时返回 False。
    （从 stale 搬来共用：证据解析也要过这道闸，stale 反过来从这里导入。）"""
    try:
        st = os.lstat(str(target))
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if not stat.S_ISREG(st.st_mode):
        return False
    try:
        phys = os.path.realpath(str(target))
    except OSError:
        return True
    return phys != os.path.normpath(os.path.join(root_real, norm))


def _ref_escape(root, rel):
    """证据目标经过符号链接（本身是、或父目录是）：与 stale 同一道闸。仓库内指向仓库外的符号链接也算坏链——
    不然一张卡就能探测、读取仓库外的文件并算出它的行段哈希（存在性/哈希 oracle）。文件不存在给 False（缺失另有规矩报）。"""
    return _symlink_violation(os.path.realpath(str(root)), Path(root) / rel, rel)


def _external(raw):
    """是不是外部地址：带 // 的协议开头（https://…、ftp://…）。只认带 // 的——文件名里带冒号的（`weird:name.rs:L5-L6`）、
    Windows 绝对路径（`C:\\src\\a.rs`）长得也像「协议:路径」，按协议一刀切会把它们悄悄丢掉：前者从此没人核对，后者文件没了连坏链都不报。
    它们留给后面的检查去说。"""
    return bool(SCHEME.match(raw)) and "://" in raw


def _blank_fenced(text):
    """``` 围栏里（连同开、关围栏的行）抹成等长的空格：位置不动，里面的链接与反引号路径就匹配不上了（围栏按 fence_state 认）。"""
    out, fence = [], 0
    for raw in cr_to_lf(text).split("\n"):
        fence, tog = fence_state(fence, raw)
        out.append(" " * len(raw) if tog or fence else raw)
    return "\n".join(out)


def _refs(text, base, root=None):
    """文本里每处证据 → [(match, 证据)]，按出现位置排。证据 = (仓库相对路径, 起, 止, 是不是链接)。

    链接的相对路径按卡片所在目录还原；引擎给索引页的链接是转义过的（括号、空格、中文），卡片照抄它，所以解回来——
    解码写法找得到文件就解码（两种拼法都在时解码的赢，且一直赢：不然文件一出现一消失，记在 evidence.json 里的键会来回翻）。
    反引号里直接写仓库相对路径；一格反引号里夹着散文塞了两处引用的（`a.rs:L10 and b.rs:L20`）不是证据。
    ``` 围栏里的是示例、贴的报错原文，不是证据：与 dead_page_links、体检的链接检查同一条规矩。"""
    body = _blank_fenced(text)
    out = []
    for m in LINK_REF.finditer(body):
        if _external(m.group(1)):
            continue                           # 外部链接不是证据
        start = int(m.group(2))
        path = posixpath.normpath(posixpath.join(base, m.group(1)))
        decoded = posixpath.normpath(posixpath.join(base, unquote(m.group(1))))
        # 解码后越出仓库的也用解码写法：后面的检查才认得出它越界、说明才说得出「越出了仓库」（照旧不读、不探）
        if decoded != path and (_outside(decoded) or (root is None or (Path(root) / decoded).is_file())):
            path = decoded
        out.append((m, (path, start, int(m.group(3) or start), True)))
    for m in CODE_REF.finditer(body):
        if _external(m.group(1)):
            continue                           # 外部地址不是证据
        if re.search(r":L\d", m.group(1)):
            continue                           # 一格反引号里两处引用夹着散文
        start = int(m.group(2))
        out.append((m, (posixpath.normpath(m.group(1)), start, int(m.group(3) or start), False)))   # 先归一：`src/./a.rs` 与 `src/a.rs` 是同一个键
    return sorted(out, key=lambda x: x[0].start())


def parse_refs(text, base, root=None):
    """卡片里的证据 → [(仓库相对路径, 起, 止, 是不是链接)]，同一行段只留一条，稳定排序。"""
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
    """卡片正文的指纹。行尾与开头的 BOM 先归一再算：同一个文件在 Windows 上保存、或 git autocrlf 检出不算改过——
    逐字节算的话换一次平台全部卡翻成「待盖戳」，重盖又翻回去。LF、无 BOM 的卡算出来的哈希不变，不用重盖戳。
    开头 front matter 里的 tags 行不算：标签不是事实——改标签、老卡补一行标签都不算改卡（不用重新盖戳、不在问题清单留行）；
    没有 tags 行的卡算出来的哈希与加标签之前一字不差，存量 evidence.json 不用重盖。"""
    flat = to_lf(text.lstrip("\ufeff"))
    m = FRONT_RE.match(flat)
    if m:      # 只抹开头这一段里的：正文里以 tags: 开头的行（围栏里贴的示例）照旧算。按整行抹：tags 在第一行、最后一行时都不留下多余的换行
        flat = flat[:m.start(1)] + "\n".join(l for l in m.group(1).split("\n") if not l.startswith("tags:")) + flat[m.end(1):]
    return hashlib.sha256(flat.encode("utf-8")).hexdigest()


def _nlines(lines):
    """文件的真实行数。file_lines 按换行切开，以换行结尾的文件末尾多出一个空串——它不是一行：拿它当行数的话，
    指到 EOF 之后一行的引用能过边界检查，指纹算的是那个空串，不存在的行也盖戳成「新鲜」；漂移还会往它上面挪。"""
    return len(lines) - 1 if lines and lines[-1] == "" else len(lines)


def find_window(lines, span, want):
    """行号漂移：被引用的 span 行原文在文件里的所有位置 → [起始行, …]，按行号排；只有一处才是漂移，inspect 据此改行号。
    不止一处的（单行的 }、return;、@Override，多行的一字不差的复制段）inspect 当过期处理：原位置的内容变了，就近找一处
    同内容的顶上，等于拿一处无关的位置当证据。一次扫出全部位置，inspect 不用为了区分「不止一处」再扫第二遍。
    shortcut: 行数 × 行段超过 400 万就不扫了、返回 None（宽引用在大文件里逐窗口重哈希要跑上几分钟），真遇到再换滚动哈希"""
    n = _nlines(lines)
    if span * n > WINDOW_CAP:
        return None
    return [i + 1 for i in range(n - span + 1) if range_hash(lines, i + 1, i + span) == want]


def front_id(text):
    """卡片开头 front matter 里的 `card:` 值；不是卡片（没有 kind: feature_card）返回 None。"""
    m = FRONT_RE.match(text)
    if not m or not re.search(r"^kind:\s*feature_card\s*$", m.group(1), re.M):
        return None
    c = re.search(r"^card:\s*(\S+)\s*$", m.group(1), re.M)
    return c.group(1) if c else ""


def front_tags(text):
    """卡片开头 front matter 里 tags 行的标签 → [标签…]。没写这一行返回 None；写了却取不出（`tags: []`、多行的块列表）返回 []——
    inspect 与索引靠这个区分「老卡还没有标签」与「写了但写错」。
    只认一行：`tags: [a, b]`，引号可有可无、中英文逗号都认；不带方括号的 `tags: a, b` 也认——同一个意思的两种写法不该一种是卡、
    一种不是卡。重复的只留第一个。正文里的 tags: 不算（围栏里贴的骨架示例）。"""
    m = FRONT_RE.match(text)
    if not m:
        return None
    line = TAGS_LINE.search(to_lf(m.group(1)))
    if not line:
        return None
    value = line.group(1).strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    out = []
    for part in re.split(r"[,，]", value):
        part = part.strip().strip("\"'").strip()
        if part and part not in out:
            out.append(part)
    return out


def tags_problem(tags):
    """一组标签的毛病（空串 = 合规）：2–5 个；每个不超过 TAG_LEN 个字，不带方括号、竖线与模板占位符〈〉——
    占位符单列出来拦：把 brief 里那一行原样照抄的卡，标签全是〈主题词〉（去重之后只剩一个，光报个数看不出为什么）。"""
    parts = []
    if not TAGS_MIN <= len(tags) <= TAGS_MAX:
        parts.append("要 %d–%d 个，现在是 %d 个" % (TAGS_MIN, TAGS_MAX, len(tags)))
    bad = "、".join("「%s」%s" % (t[:12], "太长" if len(t) > TAG_LEN else "带了方括号、竖线或〈〉")
                    for t in tags if len(t) > TAG_LEN or TAG_BAD.search(t))
    if bad:
        parts.append(bad)
    return "；".join(parts)


def card_index(root):
    """卡片目录里每张卡的开头 → [(功能 id, 标题, 标签, 仓库相对路径)]，按路径排。卡片索引（cards.index_page）与 brief 的
    「已有的标签」都从这取。只认开头写着 kind: feature_card 的文件（与 stray_cards 同一个判法）：问题清单、缺卡清单、
    索引自己、子代理回报都不是卡。孤儿卡、放错位置的卡照列——索引说的是盘上有什么，不看登记表。
    读不了的卡（不是 UTF-8、没有权限）标签取不出：认得出是卡的只列位置。读不了的子目录同样点名（行尾带 /）：
    rglob 会静默跳过它，里面的卡从索引里消失、与「没有卡」分不开。"""
    base, rows = Path(root) / CARDS_DIR, []
    if not base.is_dir():
        return rows
    denied = []
    fs, _ = walk_tree(base, on_denied=lambda rel: denied.append(rel))
    for p in [x for x in fs if x.suffix == ".md"]:
        try:
            with open(str(p), "rb") as fh:                 # 读不了（权限）与「不是卡」要分得开：悄悄跳过的话索引会少报一张盘上有的卡
                head = fh.read(READ_CAP).decode("utf-8", "replace")
        except OSError:
            rows.append(("", "", [], p.relative_to(root).as_posix()))
            continue
        m = FRONT_RE.match(head)
        if not m or front_id(head) is None:
            continue
        try:
            text, strict = read_exact(p), True              # 是卡：标签从严格解码的全文里取
        except KwError:
            text, strict = "", False
        fm = to_lf(m.group(1)) if strict else ""
        cid, title = re.search(r"(?m)^card:[ \t]*(.*?)[ \t]*$", fm), re.search(r"(?m)^title:[ \t]*(.*?)[ \t]*$", fm)
        rows.append((cid.group(1) if cid else "", title.group(1) if title else "",
                     (front_tags(text) or []) if strict else [], p.relative_to(root).as_posix()))
    for rel in sorted(denied):
        rows.append(("", "", [], (CARDS_DIR + "/" + rel).rstrip("/") + "/"))
    return rows


def evidence_of(root, text, rel):
    """一张卡当下的证据表：{路径:L起-L止: 内容指纹}。经过符号链接的引用不读（见 _ref_escape）。"""
    return {ref_key(r): range_hash(file_lines(root, r[0]), r[1], r[2])
            for r in parse_refs(text, posixpath.dirname(rel), root) if not _ref_escape(root, r[0])}


def wide_refs(refs):
    """超过 80 行的证据。这么宽的引用动不动就过期，写卡时要点出来让人收窄。"""
    return [ref_key(r) for r in refs if r[2] - r[1] + 1 > 80]


def page_links(text, base):
    """卡片里指向入口索引页的链接 → [(链接文字, 链接里写的地址, 仓库相对路径)]。
    这种链接不带行号，不是证据。围栏里的、指向别处的、外部链接不管。"""
    out, fence = [], 0
    for raw in cr_to_lf(text).split("\n"):
        fence, tog = fence_state(fence, raw)
        if tog or fence:
            continue
        for m in PAGE_LINK_TEXT.finditer(raw):
            if _external(m.group(2)):
                continue                           # 外部地址（判法与 _refs 同一个）：像协议开头、其实落在 knowledge/entries/ 里的照查
            path = posixpath.normpath(posixpath.join(base, unquote(m.group(2))))
            if path.startswith(ENTRIES_DIR + "/"):
                out.append((m.group(1), m.group(2), path))
    return out


def dead_page_links(text, base, root):
    """卡片里指向入口索引页、页面却不存在的链接 → [仓库相对路径]。
    索引页改名、合并之后（引擎的规则变了、代码重构了）卡片的内容没动，证据指纹照样对得上，以前只有体检的链接检查报。"""
    return sorted(set(path for _, _, path in page_links(text, base) if not (Path(root) / path).is_file()))


def relink_pages(text, base, root, moves):
    """把指向「已经挪走的入口索引页」的链接改指到新页 → (新全文, 改了几处)。
    moves = {旧页: 新页}（仓库相对路径，entries --write 记在 entries.json 的 page_moves 里）；对不上的、新页也不在盘上的不动。
    链接文字等于旧页文件名时一起换成新页的（[DeptApi](…/DeptApi.md) → [DeptApiImpl](…/DeptApiImpl.md)），写别的文字的不碰。
    围栏里的不动；行尾原样保留。"""
    cr_only = "\r" in text and "\n" not in text
    out, fence, n = [], 0, 0

    def sub(m):
        nonlocal n
        if _external(m.group(2)):
            return m.group(0)
        path = posixpath.normpath(posixpath.join(base, unquote(m.group(2))))
        if path not in moves or not (Path(root) / moves[path]).is_file():
            return m.group(0)
        n += 1
        old, new = path.rsplit("/", 1)[-1][:-3], moves[path].rsplit("/", 1)[-1][:-3]
        return "[%s](%s%s)" % (new if m.group(1) == old else m.group(1), md_path(posixpath.relpath(moves[path], base)), m.group(3))

    for raw in (cr_to_lf(text) if cr_only else text).split("\n"):
        fence, tog = fence_state(fence, raw)
        out.append(raw if tog or fence else PAGE_LINK_TEXT.sub(sub, raw))
    return "\n".join(out).replace("\n", "\r") if cr_only else "\n".join(out), n


def _bad_note(ref, root=None):
    """证据链接解析不了时说明里的那一句。越出仓库的、路径里写了反斜杠的单独说：文件在、行号也对，只是拼法不对——
    报成「行段已不存在」的话，作者照着去核对行段，找不到任何问题"""
    if _outside(ref[0]):
        return "%s 越出了仓库：证据只能指仓库里的文件——链接从卡片所在目录算层数，反引号里写从仓库根算起的相对路径" % ref_key(ref)
    if "\\" in ref[0]:
        return "%s 的路径里写了反斜杠：卡片里一律写 /（Windows 上也一样）——反斜杠在 Markdown 里不是分隔符，链接点不开，换到 Linux 上也对不上文件" % ref_key(ref)
    if root is not None and _ref_escape(root, ref[0]):
        return "%s 经过符号链接：证据只能指仓库里的真实文件——把链接改成实际路径，或把文件挪进仓库" % ref_key(ref)
    return "%s 指向的行段已不存在" % ref_key(ref)


def inspect(root, rel, fid, record, legacy=False, moves=None, ledger=None, ws=None):
    """一张卡的现状 → (状态, 证据表, 漂移, 说明)。

    legacy（cards --write --legacy）：evidence.json 丢了之后的恢复——九节的老卡证明不了自己盖过戳，用户显式要求按老骨架对待。
    moves（entries.json 的 page_moves）：只影响说明的措辞——入口索引页链接指空、旧页又对得到新页的，说明里说 --write 会自动改指。

    状态：missing 缺卡 / invalid 开头不对 / unstamped 待盖戳（新写的，或盖戳之后又被改过）/
    stale 过期 / fresh 新鲜。漂移 = [(证据, 新起始行)]：原文还在，只是上方增删了行。
    证据表 = 这张卡当下的指纹（键照卡片里现有的引用，与 evidence_of 同一个）；盖不了戳的卡给空的，--write 靠「空」知道这张不盖。
    待盖戳的卡如果引得太宽，说明里点名，写卡的 agent 自检时就能看到；老骨架的新鲜卡（盖过戳、没动过、缺后加的节）
    说明里提醒，不拦。``` 围栏没闭合的卡也算开头不对：围栏延伸到文件尾，后面的证据都当围栏里的、没人核对。
    读不了的卡（不是 UTF-8、没有权限）同理，说明里是读不了的原因。
    标签：写了 tags 行就得写对（盖过戳的老卡手补的这一行同样核）；新写的卡必须有——盖了戳才想起来就只剩提醒了；
    盖过戳、没有 tags 的老卡与老骨架同类，新鲜、说明里提醒、不拦。
    ledger（`ledger_slice` 给的一个功能的依赖台账切片）：盖戳时记过切片摘要的卡，摘要变了就是过期——代码没动、
    依赖的对象增减了（别的服务加了契约、表换了归属），第 10、11 节写的就不对了。没记过摘要的卡（加台账之前盖的）只提醒、不拦；
    台账里有、卡里没提到的依赖同样只提醒——提到了不等于写对了，这只是个起点。
    ws（工作区，有的话）：标签对它的词表——是别名就提醒规范名，不在词表里也提醒，都不拦；没有词表的老样子。"""
    path = Path(root) / rel
    if not path.is_file():
        return "missing", {}, [], ""
    try:
        text = read_exact(path)      # 与 --write 记指纹时读的是同一份全文：按 4MB 截断的话，超长的卡两边哈希对不上、永远「待盖戳」
    except KwError as e:             # 读不了（权限、不是 UTF-8）：说得出原因，不按替换后的内容去判
        return "invalid", {}, [], str(e)
    if front_id(text) != fid:
        return "invalid", {}, [], "开头的 front matter 要有 kind: feature_card 和 card: %s" % fid
    if open_fence(text):          # 不拦的话 --write 照盖，围栏后面的证据不在指纹表里，它指的代码删了卡还是「新鲜」
        return "invalid", {}, [], "有 ``` 围栏没闭合——它后面的链接与反引号路径都不算证据了，把围栏收上"
    refs = parse_refs(text, posixpath.dirname(rel), root)
    if not refs:
        return "invalid", {}, [], "卡片里没有证据链接"
    # 盖过戳、正文没再动过的才是老卡：只认前九节。没盖过、改过（哪怕一个字）的都照新骨架。
    # 依据只能是记录里的正文哈希，不能是「这一轮 --write 盖过」：漂移与 heal 都会在新鲜的卡上重盖，
    # 按后者判的话老卡修一次行号就会被要求补节
    # 旧引擎存的是逐字节的正文哈希（行尾、BOM 都算）：那种记录也认，不然在 Windows 上盖过戳的九节老卡一升级就翻成「开头不对」
    stamped = record is not None and record.get("card") in (text_hash(text), hashlib.sha256(text.encode("utf-8")).hexdigest())
    # legacy 默认不开：开到底的话，新写的卡漏了两节也盖得上
    scan = _scan_sections(text, OLD_COUNT if stamped or legacy else len(SECTIONS))
    if scan:
        return "invalid", {}, [], _sections_note(scan)
    tags = front_tags(text)
    problem = tags is not None and tags_problem(tags)
    if problem:                                      # 写了就得写对：不拦的只是「还没有标签」
        return "invalid", {}, [], "开头的 tags 不对（%s）：%s" % (problem, TAGS_RULE)
    if tags is None and not stamped and not legacy:
        # 新写的卡必须带标签：索引按标签反查，盖了戳才想起来就只剩「缺标签」的提醒了。
        # --legacy 不要求：那是 evidence.json 丢了之后的恢复，加标签之前的老卡才盖得回去
        return "invalid", {}, [], "开头的 front matter 缺 tags：%s" % TAGS_RULE
    bad = [r for r in refs if "\\" in r[0] or _outside(r[0]) or _ref_escape(root, r[0])      # 反斜杠路径哪个平台都算坏链（见 _bad_note）
           or not (Path(root) / r[0]).is_file()
           or not 1 <= r[1] <= r[2] <= _nlines(file_lines(root, r[0]))]
    dead = dead_page_links(text, posixpath.dirname(rel), root)
    # 入口索引页链接指空、旧页又对得到新页的（moves = entries.json 的 page_moves）：cards --write 自己改指，不算卡有毛病——
    # 状态照证据指纹算（新鲜的就还是新鲜，行号漂移照常修，--write 改完链接重记指纹）；盖过戳没动过的老骨架卡也因此不用为了
    # 改链接去补第 10、11 节。对不到新页的才是「过期」，要人手改
    heal = bool(dead) and bool(moves) and all(p in moves and (Path(root) / moves[p]).is_file() for p in dead)
    # 有毛病的卡证据表给空的：--write 靠它知道这张不盖——盖了，假指纹进了 evidence.json，下一遍就成了「过期」，坏链卡永远是「新鲜」。
    # 所以指纹只给没毛病的卡算：被判非法的引用不读（越出仓库的见了就是拿卡片探仓库外，见 _outside）
    current = {} if bad or (dead and not heal) else evidence_of(root, text, rel)
    if not stamped:
        # 没盖过戳的卡说「过期」会让人看不懂（它没有可「过」的指纹）：还是「待盖戳」，链接的毛病写进说明
        wide = wide_refs(refs)
        note = ("证据范围过大 %d 处：%s" % (len(wide), "、".join(wide[:4]))) if wide else ""
        if bad:
            note = "；".join(x for x in (note, "证据链接先要能解析：%s" % _bad_note(bad[0], root)) if x)
        if dead:
            note = "；".join(x for x in (note, RELINK_NOTE % len(dead) if heal else
                                         "入口索引页链接先要能解析：%s 已不存在" % dead[0]) if x)
        if ws:
            note = "；".join(x for x in (note, "；".join(vocab_note(ws, tags))) if x)
        return "unstamped", current, [], note
    if bad:
        return "stale", {}, [], _bad_note(bad[0], root)
    if dead and not heal:         # 内容未必过期：索引页挪走了而已，把链接改指到现在的页面再盖戳，不用整卡重写
        return "stale", {}, [], "%s：%s——索引页改名或合并了，把链接改指到现在的页面，再重新盖戳" % (DEAD_NOTE, dead[0])
    want = record.get("evidence") or {}
    drift = []
    for r in refs:
        old = want.get(ref_key(r))
        if old is None:
            return "unstamped", current, [], ""        # 指纹与卡片对不上：重新盖
        if old == current[ref_key(r)]:
            continue
        lines = file_lines(root, r[0])
        span, n = r[2] - r[1] + 1, _nlines(lines)
        hits = find_window(lines, span, old)
        if hits is None:                          # 不是真变了，是太宽没找：不用整卡重写
            return "stale", {}, [], ("%s 太宽，不逐窗口找漂移（%d 行的引用 × %d 行的文件，超过上限）：内容未必变了——"
                                     "证据收到 %d 行以内、行号对到现在的位置，再重新盖戳"
                                     % (ref_key(r), span, n, min(80, max(1, WINDOW_CAP // n))))
        if len(hits) != 1:
            if hits:                              # 原文在文件里不止一处：单行的 }、return;，多行的一字不差的复制段——分不清该引哪一处，没敢自动改行号
                return "stale", {}, [], ("%s 的原文在文件里不止一处（}、return; 这类，一字不差的复制段、重复的分支），脚本分不清该引哪一处、"
                                         "没敢自动改行号——核对这句话还成立不成立，把行号对到该引的那一处，再重新盖戳" % ref_key(r))
            return "stale", {}, [], "%s 的内容变了" % ref_key(r)      # 一处都对不上：就是内容变了
        drift.append((r, hits[0]))
    ledger_notes = []
    if ledger is not None:                # 证据都对得上，才轮到台账：依赖的对象增减了，卡里第 10、11 节写的就不对了
        if record.get("ledger") and ledger["digest"] and record["ledger"] != ledger["digest"]:
            return "stale", {}, [], "%s：这个功能调出 / 读写的对象有增减——照 `kw.py ledger --feature %s` 核第 3、10、11 节，改完重新盖戳" % (
                LEDGER_STALE, fid)
        if not record.get("ledger"):
            ledger_notes.append(LEDGER_NONE_NOTE)
        quiet = unmentioned(ledger["deps"], text)
        if quiet:
            ledger_notes.append("台账里 %d 项依赖这张卡没提到：%s" % (len(quiet), more_deps(quiet)))
    lack = _scan_sections(text, len(SECTIONS))   # 走到这里前九节是齐的，只剩后加的节：只提醒，不拦
    missing = "、".join("第 %d 节 %s" % (i, name) for i, name, late in lack if not late)
    after = _misplaced(lack)             # 两节都在、只是排到了第 9 节前面的，说「缺」就不对了
    if ws and tags:
        ledger_notes += vocab_note(ws, tags)
    return "fresh", current, drift, "；".join(x for x in (
        OLD_NOTE % missing if missing else "", "%s——挪回模板的顺序，再重新盖戳" % "、".join(after) if after else "",
        TAG_NOTE if tags is None else "", RELINK_NOTE % len(dead) if dead else "",
        *ledger_notes) if x)


def _template_label(lm, ref):
    """链接前面那个带行号的方括号是不是这条证据的模板写法：纯行号 [L2-L3]，文件名 [a.rs:L2-L3]，或把仓库相对路径写全的 [src/a.rs:L2-L3]
    （分隔符是 / 还是 \\ 都行）。要整个对上：xa.rs 不是 a.rs，models/user.rs 不是 src/user.rs——只比结尾的文件名，别的目录下同名文件的
    标签会被当成模板写法、行号被改。前缀是别的文件、别的文字的（[order.rs:L2-L2](src/a.rs#…)、[历史位置:L9]）是有意的交叉引用，
    apply_drift 与 heal_labels 都不动。"""
    pre = (lm.group(1) or "").replace("\\", "/")      # Windows 上手写的反斜杠分隔也算
    return not pre or pre in (posixpath.basename(ref[0]) + ":", ref[0] + ":")     # 文件名，或仓库相对路径写全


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
        lm = LABEL_NUMS.search(head) if r[3] else None
        if lm and _template_label(lm, r) and int(lm.group(2)) == r[1] and int(lm.group(3) or r[1]) == r[2]:
            # 卡片模板的写法把行号写了两遍：[文件:L起-L止](路径#L起-L止)。只改锚点的话卡面上留着旧行号，
            # 状态却是「新鲜」。文字里的行号就是这条证据的旧行号、文件名也对得上才改——引的是别处行号的不动（见 _template_label）。
            # lm.end() 之后的文本要接回去：锚用向前看停在标签后面的空白之前（折了行、空了一行的都认），不接就丢了换行、每写一次卡重排一次
            head = head[:lm.start()] + "[" + (lm.group(1) or "") + nums + head[lm.end():]      # 右括号在后面的替换串里
        out.append(head)
        out.append("](%s#%s)" % (m.group(1), nums) if r[3] else "`%s:%s`" % (m.group(1), nums))
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def heal_labels(text, base, root=None):
    """旧引擎修行号漂移时只改了锚点、没改链接文字：卡面上写着旧行号，状态却是「新鲜」。
    把链接文字里与锚点对不上的行号改成锚点里的（锚点是以现在为准的）。→ (新文本, 改了几处)

    只认模板写法的标签（判法与 apply_drift 同一个，见 _template_label）：纯行号 [L2-L3]，或文件名与锚点文件对得上的
    [a.rs:L2-L3]。前缀是别的文字的（[历史位置:L9]）、文件名对不上的（[order.rs:L9](src/a.rs#…)）是有意的交叉引用，
    不能把它当成旧引擎的漏改。"""
    out, last, n = [], 0, 0
    for m, r in _refs(text, base, root):
        if not r[3] or m.start() < last:
            continue
        head = text[last:m.start()]
        lm = LABEL_NUMS.search(head)
        if lm and _template_label(lm, r) and lm.group(0) != "[" + (lm.group(1) or "") + _nums(r[1], r[2]):
            head, n = head[:lm.start()] + "[" + (lm.group(1) or "") + _nums(r[1], r[2]) + head[lm.end():], n + 1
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
    # 读不了的子目录不静默跳过：里面的卡查不了孤儿，体检的「卡片目录读不了」那一项会点名
    fs, _ = walk_tree(base)
    for p in [x for x in fs if x.suffix == ".md"]:
        rel = p.relative_to(root).as_posix()
        cid = front_id(read_text(p, cap=READ_CAP)) if rel not in wanted else None     # 显式给默认上限：不给的话，卡片目录里超过 4MB 的文件每次打一条与认卡头无关的提醒；给小了，front matter 比它长的卡认不出来、从报表里消失
        if cid is None:
            continue                     # 在对的位置上，或者不是卡片：都不归这里管
        (orphans if cid and cid not in ids else others).append(rel)
    return orphans, others


# ---------------------------------------------------------------- 依赖台账：卡片的另一种过期

# 「过期」说明的开头：台账里这个功能的切片变了（cards 按这个开头认出来报数）
LEDGER_STALE = "依赖台账变了"
LEDGER_NONE_NOTE = "没记依赖台账摘要——不拦，下次改到这张卡重新盖戳时记上，之后台账变了会报过期"
DEP_CAP = 4             # 「没提到」的提醒里点名几个，其余报个数
UNRESOLVED = "unresolved:"     # 台账里解不出来的值的节点名前缀（ledger._value）


def ledger_of(root):
    """依赖台账 knowledge/ledger.json → 文档；没有、读不了、形状坏了都给 None（卡片这边：没记摘要的只提醒、不拦；
    文件坏了 ledger 命令自己会说，这里不替它报）。"""
    p = Path(root) / LEDGER_NAME
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if (not isinstance(doc, dict) or not isinstance(doc.get("edges"), list) or not isinstance(doc.get("nodes"), list)
            or not isinstance(doc.get("features"), dict)
            or not all(isinstance(f, dict) for f in doc["features"].values())
            or ("stats" in doc and not isinstance(doc["stats"], dict))):
        return None                     # features 值 / stats 形状坏了也当没有：rules、doctor 直接下标取，漏出去就是裸栈
    return doc                          # edges/nodes 里混进的坏条目由各消费方逐项跳过（12-14 的口径：坏一条不整份作废）


def contract_service(nodes, n):
    """契约方法所属契约的 service（@FeignClient 的 name）：跨仓库对齐的键要带上它——
    不同服务的两个同路径契约（POST /get）不能互相认领。nodes 是 {节点 id: 节点}。"""
    c = n.get("contract")
    parent = nodes.get(c) if isinstance(c, str) else None    # 手改坏的 contract（列表、数字）不做字典键
    return (parent or {}).get("service") or ""


_NODE_MAPS = {}      # {id(doc): (doc, 节点表)}：进程内的备忘，doc 留在值里防 id 被复用；条数封顶，不写进任何落盘的东西


def nodes_map(doc):
    """台账的 {节点 id: 节点}。cards / resolve 一个命令里逐功能切片，节点表别每个功能都重建一遍（大台账上万条边时是纯重复劳动）。"""
    got = _NODE_MAPS.get(id(doc))
    if got is None or got[0] is not doc:
        got = (doc, {n.get("id"): n for n in doc["nodes"] if isinstance(n, dict)})
        if len(_NODE_MAPS) > 4:
            _NODE_MAPS.clear()
        _NODE_MAPS[id(doc)] = got
    return got[1]


def ledger_slice(doc, fid):
    """台账里一个功能的切片 → {"digest": 切片摘要, "edges": [边…], "deps": [(关系, 对象类型, 对象名, [别的叫法…])…], "nodes": {id: 节点}}；
    没有台账、台账里没有这个功能给 None。deps 不含「属于系统」。别的叫法给「卡里提没提到」用：契约方法另认简名
    （够长才认——get、send 这种谁都有）与路由，解不出来的值另认表达式本身；表、主题、缓存只有名字本身。"""
    feat = doc.get("features", {}).get(fid) if doc is not None else None
    if not isinstance(feat, dict):
        return None
    nodes = nodes_map(doc)
    edges = [e for e in doc["edges"]
             if isinstance(e, dict) and e.get("from") == "feature:" + fid
             and isinstance(e.get("rel"), str) and e["rel"]
             and isinstance(e.get("to"), str) and e["to"]]
    deps = []
    for e in edges:
        rel = e["rel"]
        if rel in ("part_of", "belongs_to"):
            continue
        n = nodes.get(e["to"]) or {}
        name = str(n.get("name") or e["to"].split(":", 1)[-1])
        simple = name.rsplit(".", 1)[-1].split("#")[0]
        also = [simple] if n.get("type") == "contract_method" and len(simple) >= 5 else []
        also += [x for x in (n.get("trigger"), name[len(UNRESOLVED):] if name.startswith(UNRESOLVED) else None)
                 if isinstance(x, str) and x]      # 手改坏的 trigger（列表、数字）不进「别的叫法」：unmentioned 拿它做子串匹配会 TypeError
        deps.append((rel, n.get("type") or "", name, also))
    return {"digest": feat.get("digest"), "edges": edges, "deps": deps, "nodes": nodes}


def unmentioned(deps, text):
    """台账里有、卡片里一次都没提到的依赖 → [(关系, 对象类型, 对象名)]，按关系的展示次序排（调出契约在前）。只做提醒：
    「提到了」不等于写对了、写全了。"""
    m = FRONT_RE.match(text)                # 开头的 front matter 不算：功能 id、标题里碰巧带着表名、缓存名（card: foo 与表 foo）
    body = _blank_fenced(text[m.end():] if m else text)
    return sorted((d[:3] for d in deps if d[2] not in body and not any(a in body for a in d[3])),
                  key=lambda d: (REL_ORDER.index(d[0]) if d[0] in REL_ORDER else 99, d[2]))


def more_deps(deps, cap=DEP_CAP):
    """「没提到」的清单：只列前 cap 个、多出来的报总数——裸截断会让清单看起来已经列全。"""
    return "、".join("%s %s" % (REL_NAMES.get(rel, rel), name) for rel, _, name in deps[:cap]) + (
        " …共 %d 项" % len(deps) if len(deps) > cap else "")
