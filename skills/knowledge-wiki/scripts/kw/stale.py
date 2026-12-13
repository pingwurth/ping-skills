"""叙事层保鲜：比对 OpenWiki 证据指纹，列出过期页。"""

from __future__ import annotations

import base64
import codecs
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
from pathlib import Path
from urllib.parse import unquote

from .evidence import _outside
from .render import WIRED
from .stacks import existing_config
from .util import BUILTIN_IGNORE, DEFAULT_IGNORE, KwError, matches, repo_root, run, stable_json


FILE_VER = re.compile(r"repo-file-v1:sha256:([0-9a-f]{64})$")
LINES_VER = re.compile(r"repo-lines-v1:sha256:([0-9a-f]{64}):(.+)$", re.S)
SPAN_RE = re.compile(r"^L([1-9]\d*)(?:-L([1-9]\d*))?$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
BAD_PCT = re.compile(r"%(?![0-9a-fA-F]{2})")
MAX_SAFE_INT = (1 << 53) - 1
META_KEYS = frozenset([
    "selectedLineCount", "precedingContextLineCount", "followingContextLineCount",
    "firstSelectedLineHash", "lastSelectedLineHash", "precedingContextHash", "followingContextHash",
])
# OpenWiki 的保留/导航页（claims/brains/code/paths.js 的 RESERVED_WIKI_FILES）：本来就没有 .claims sidecar
RESERVED_PAGES = frozenset(["index.md", "log.md", "instructions.md"])
OPENWIKI_WORKFLOW = ".github/workflows/openwiki-update.yml"      # OpenWiki 一 init 就写的定时工作流（非 GitHub 托管要删）：它的产物，不算源码变了
SKIP_FILES = frozenset(WIRED) | {".openwikiignore", OPENWIKI_WORKFLOW}


def _parse_resource(raw):
    """解析并校验 `repo://path[#Lx[-Ly]]` 资源（口径对齐 OpenWiki resource.js）。
    不合规（非法百分号编码、控制字符、越界路径、.git/ 与 openwiki/ 前缀、非法跨度或超安全整数）返回 None。"""
    body = raw[7:]                                 # len("repo://")
    if "#" in body:
        enc_path, enc_frag = body.split("#", 1)
        if "#" in enc_frag:                        # 未转义的第二个 #（resource.js 拒）
            return None
    else:
        enc_path, enc_frag = body, None
    if BAD_PCT.search(enc_path) or (enc_frag is not None and BAD_PCT.search(enc_frag)):
        return None
    try:
        dec_path = unquote(enc_path, errors="strict")
        dec_frag = None if enc_frag is None else unquote(enc_frag, errors="strict")
    except UnicodeDecodeError:
        return None
    if any(ord(c) <= 0x1f or ord(c) == 0x7f for c in dec_path):
        return None
    if dec_frag is not None and any(ord(c) <= 0x1f or ord(c) == 0x7f for c in dec_frag):
        return None
    if not dec_path or _outside(dec_path):         # 越出仓库（含 Windows 根相对 /x、\x、盘符、归一后 ..）不读
        return None
    norm = posixpath.normpath(dec_path.replace("\\", "/"))
    if norm in ("", "."):
        return None
    low = norm.lower()
    if low == ".git" or low.startswith(".git/") or low == "openwiki" or low.startswith("openwiki/"):
        return None
    span = None
    if dec_frag is not None:
        m = SPAN_RE.match(dec_frag)
        if not m:
            return None
        try:
            lo = int(m.group(1))
            hi = int(m.group(2) or m.group(1))
        except ValueError:                         # >4300 位数字触发 Python 整数串上限，不裸崩
            return None
        if hi < lo or hi > MAX_SAFE_INT:
            return None
        span = (lo, hi)
    return norm, span


def _symlink_violation(root_real, target, norm):
    """目标本身或其父目录经过符号链接（与 OpenWiki resolver.js 的 lstat+realpath 闸一致）。文件不存在时返回 False。"""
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


def _is_block(lines, want):
    """这几行原样拼起来的 sha256 是不是 want。lines 里的每行连着自己的换行符——OpenWiki 的 hashText 就是对这段原文取的；
    CRLF 文件的 \\r 因此算在行里：换行符变了（.gitattributes 改 eol、dos2unix）就是过期，OpenWiki 本体同样判过期。"""
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest() == want


def _file_hash(path):
    """整个文件的 sha256，按 1MB 分块读并与 OpenWiki resolver.js 同口径（先按 UTF-8 replace 解码再取哈希，BOM 留着）。"""
    h = hashlib.sha256()
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    with open(str(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(dec.decode(chunk).encode("utf-8"))
    h.update(dec.decode(b"", final=True).encode("utf-8"))
    return h.hexdigest()


def lines_fresh(target, start, end, version):
    """repo-lines-v1 的一条行段证据还作数吗（口径对齐 OpenWiki resolver.js 的 locateUnchangedLineRange）。

    版本串是 `repo-lines-v1:sha256:<整段原文的哈希>:<base64url 的元数据>`，元数据严格 7 字段（行数、首末行与前后各至多 3 行上下文的哈希）。
    原地：#L 跨度与 selectedLineCount 一致且原文哈希对得上就是新鲜（行段外面的上下文行改了不算过期）；
    对不上就在文件里按 selectedLineCount 找原文搬到了哪——首行、末行与整段原文全文唯一命中即新鲜（行号漂移、上下文改了都不算过期），
    多处命中再用前后上下文消歧，恰有一处对上才算新鲜，歧义或找不到都是过期。
    读文件与 OpenWiki 同一个口径：按 UTF-8 读，BOM 留着，解不了的字节换成替换字符；每行连着自己的换行符，结尾的换行不多出一行，
    没有换行符的末行也不给它补。"""
    block, payload = LINES_VER.match(version).groups()
    try:
        # OpenWiki 写的 base64url 不补「=」：载荷长度不是 4 的倍数时 Python 的解码会抛错——真仓库里近三成是这样
        meta = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if not isinstance(meta, dict) or meta.keys() != META_KEYS:
            return False
        count = meta["selectedLineCount"]
        before, after = meta["precedingContextLineCount"], meta["followingContextLineCount"]
        if (type(count) is not int or not (1 <= count <= MAX_SAFE_INT)
                or any(type(v) is not int or not (0 <= v <= 3) for v in (before, after))):
            return False
        first, last = meta["firstSelectedLineHash"], meta["lastSelectedLineHash"]
        pre_hash, post_hash = meta["precedingContextHash"], meta["followingContextHash"]
        if any(not isinstance(h, str) or not HEX64.match(h) for h in (first, last, pre_hash, post_hash)):
            return False
        parts = target.read_bytes().decode("utf-8", "replace").split("\n")
    except (OSError, TypeError, ValueError):       # binascii.Error 是 ValueError 的子类
        return False
    lines = [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

    if 1 <= start <= end <= len(lines) and end - start + 1 == count and _is_block(lines[start - 1:end], block):
        return True
    # shortcut: 逐行重算哈希、不缓存——同一份大文件上过期证据很多时会多算几遍；慢了再按文件缓存逐行哈希
    cands = [i for i in range(len(lines) - count + 1)
             if _is_block([lines[i]], first) and _is_block([lines[i + count - 1]], last)
             and _is_block(lines[i:i + count], block)]
    if len(cands) == 1:
        return True
    if not cands:
        return False

    def ctx_ok(i):
        pre = (i == 0) if not before else (i >= before and _is_block(lines[i - before:i], pre_hash))
        post = ((i + count == len(lines)) if not after
                else (i + count + after <= len(lines) and _is_block(lines[i + count:i + count + after], post_hash)))
        return pre and post

    return sum(1 for i in cands if ctx_ok(i)) == 1


def openwiki_stale(root):
    """OpenWiki 证据指纹比对。整文件证据（repo-file-v1）比解码后内容的 sha256；行段证据（repo-lines-v1）看被引用的那几行
    （lines_fresh）。版本格式不认识、resource 缺失、越界或踩安全闸的证据不计入、单独报（unsupported）；读不了、形状坏了或符号链接目录的
    claims 记进 bad_claims，claims 还在而页面文件没了的记进 lost_pages，内容页还在而 claims 丢了的记进 missing_claims——
    没比对过、或缺了页，都不能当成没过期。→ (页列表, 汇总)。"""
    base = Path(root) / "openwiki"
    root_real = os.path.realpath(str(root))
    pages, total, stale, missing, unsupported = [], 0, 0, 0, 0
    bad, lost = [], []
    claims_dir = base / ".claims"
    files = []
    if claims_dir.is_symlink():
        bad.append(".claims/")
    elif claims_dir.is_dir():
        # 不用 rglob：它遇到读不了的子目录静默跳过，里面的页从清单里消失、与「都新鲜」分不开
        def denied(e):
            bad.append(Path(".claims", os.path.relpath(e.filename, claims_dir)).as_posix() + "/")

        for dp, dns, fns in os.walk(claims_dir, onerror=denied):
            for d in list(dns):
                if (Path(dp) / d).is_symlink():
                    bad.append(Path(".claims", os.path.relpath(os.path.join(dp, d), claims_dir)).as_posix() + "/")
                    dns.remove(d)
            files += [Path(dp) / f for f in fns if f.endswith(".json")]
        files.sort()
    for cf in files:
        page = cf.relative_to(claims_dir).as_posix()[:-5] + ".md"
        n = s = miss = u = 0
        try:
            doc = json.loads(cf.read_text(encoding="utf-8-sig"))     # utf-8-sig：Windows 编辑器一存就带 BOM，按 utf-8 读会解析失败
        except (OSError, ValueError):
            doc = None                           # 读不了、不是 JSON：这一页的证据一条都没比过，不能悄悄跳过
        claims = doc.get("claims") if isinstance(doc, dict) else None
        broken = not isinstance(claims, list)    # 文件不是对象、claims 不是列表：形状坏了
        for claim in claims if isinstance(claims, list) else []:
            evs = claim.get("evidence") if isinstance(claim, dict) else None
            broken = broken or not isinstance(evs, list)      # 条目不是对象、evidence 不是列表
            for ev in evs if isinstance(evs, list) else []:
                if not isinstance(ev, dict):
                    broken = True
                    continue
                raw_res = ev.get("resource")
                if not isinstance(raw_res, str) or not raw_res:
                    u += 1
                    continue
                if not raw_res.startswith("repo://"):
                    continue                     # 不是仓库资源的证据（外链之类）本来就不归这里比
                parsed = _parse_resource(raw_res)
                if parsed is None:
                    u += 1
                    continue
                norm, span = parsed
                target = Path(root) / norm
                if _symlink_violation(root_real, target, norm):
                    u += 1
                    continue
                raw_ver = ev.get("version")
                version = raw_ver if isinstance(raw_ver, str) else ""
                whole = FILE_VER.match(version)
                if whole and span is None:
                    n += 1
                    if not target.is_file():
                        s += 1
                        miss += 1
                    else:
                        try:
                            same = _file_hash(target) == whole.group(1)
                        except OSError:      # 读不了（权限、正在恢复的存档）：过期说不准，但绝不能让体检自己先崩
                            same = False
                        if not same:
                            s += 1
                elif span is not None and LINES_VER.match(version):
                    n += 1
                    if not target.is_file():
                        s += 1
                        miss += 1
                    elif not lines_fresh(target, span[0], span[1], version):
                        s += 1
                else:
                    u += 1
        if broken:
            bad.append(page)
        if not (base / page).is_file():
            lost.append(page)                  # 页面文件丢了、claims 还在：叙事层缺了这一页
        pages.append({"page": page, "evidence": n, "stale": s, "missing": miss, "unsupported": u, "bad": broken})
        total += n
        stale += s
        missing += miss
        unsupported += u
    pages.sort(key=lambda p: (-p["stale"], p["page"]))
    # 叙事层建没建看有没有页面（同用 os.walk，不让 rglob 静默跳过读不了的子目录）；
    # 内容页（非 RESERVED_PAGES 导航页）在而 claims 丢了的记进 missing_claims。
    has_page = False
    disk_pages = set()
    if base.is_dir():
        def base_denied(e):
            rel = os.path.relpath(e.filename, base)
            bad.append(Path(rel).as_posix() + "/" if rel != "." else "openwiki/")

        for dp, dns, fns in os.walk(base, onerror=base_denied):
            if Path(dp) == base and ".claims" in dns:
                dns.remove(".claims")
            for fn in fns:
                if fn.endswith(".md"):
                    low_fn = fn.lower()
                    if low_fn != "instructions.md":
                        has_page = True
                    if low_fn not in RESERVED_PAGES:
                        disk_pages.add(Path(dp, fn).relative_to(base).as_posix())
    seen_pages = {p["page"] for p in pages}
    missing_claims = sorted(p for p in disk_pages if p not in seen_pages)
    last = {}
    lp = base / ".last-update.json"
    if lp.exists():
        try:
            doc = json.loads(lp.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):             # 读不了（权限、该是文件的地方是目录）与 JSON 坏了同样对待：上次状态说「未知」
            doc = None
        last = doc if isinstance(doc, dict) else {}
    exists = has_page or bool(files) or bool(bad) or lp.exists()
    why = ("openwiki/ 不存在" if not base.is_dir() else "" if exists else "openwiki/ 里还没有页面（只有说明文件）")
    heads = set()
    mp = base / ".page-manifest.json"           # 各页最后写定时的 gitHead：全部一致时能说出「上次更新之后源码改了什么」
    if mp.exists():
        try:
            mdoc = json.loads(mp.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            mdoc = None
        pman = mdoc.get("pages") if isinstance(mdoc, dict) else None
        if isinstance(pman, dict):
            heads = {v["gitHead"] for v in pman.values()
                     if isinstance(v, dict) and isinstance(v.get("gitHead"), str) and v["gitHead"]}
    return pages, {"exists": exists, "why": why, "claims_files": len(files), "evidence": total,
                   "stale": stale, "missing": missing, "unsupported": unsupported, "bad_claims": sorted(bad),
                   "lost_pages": sorted(lost), "missing_claims": missing_claims, "heads": sorted(heads), "last": last}


_SHA = re.compile(r"[0-9a-f]{6,64}")


def changed_since(root, head, ignore=()):
    """上次更新那个提交之后动过的文件（改过的跟踪文件在前、未跟踪的在后；要分开看用 untracked_files）。
    不含本技能与 OpenWiki 自己的产物（openwiki/、knowledge/、.openwikiignore、OpenWiki 写的定时工作流，与 render 写的接线文件
    WIRED），也不含 ignore 里的（wiki.json 的 ignore_globs 与默认忽略项）——工具与配置的改动不是叙事页的证据源。
    head 只认提交对象（先用 --disambiguate 绕开同名 ref，再核对类型是 commit）：它来自仓库里提交着的 .page-manifest.json，
    既防以 - 开头被当成选项（--output=路径 能写文件），也防 hex 命名的 tag/分支劫持缩写提交号。
    认不出提交、或 git 算不出来（出错、大仓库超过 120 秒）都返回 None。
    shortcut: 接线文件整个排除，人手改了 CLAUDE.md 也不报；它们不是叙事页的证据源，真要盯它们的改动再按标记块判"""
    if not _SHA.fullmatch(head or ""):
        return None
    oids = run(["git", "-C", str(root), "rev-parse", "--disambiguate=" + head])
    cands = [o for o in (oids or "").splitlines() if o]
    if len(cands) != 1 or (run(["git", "-C", str(root), "cat-file", "-t", cands[0]]) or "").strip() != "commit":
        return None
    # -z：文件名原样输出、按 NUL 切；surrogateescape 保住非 UTF-8 字节，磁盘可访且 ignore_globs 匹配得上
    tracked = run(["git", "-C", str(root), "diff", "--name-only", "-z", cands[0]], errors="surrogateescape")
    fresh = untracked_files(root)
    if tracked is None or fresh is None:       # 算不出就是算不出：不当作「什么都没改」
        return None

    def counts(l):
        return (l and not l.startswith(("openwiki/", "knowledge/")) and l not in SKIP_FILES
                and not matches(l, list(ignore) + DEFAULT_IGNORE + BUILTIN_IGNORE))
    return [l for l in dict.fromkeys(tracked.split("\0")) if counts(l)] + [l for l in sorted(fresh) if counts(l)]


def untracked_files(root):
    """工作区里未跟踪（没提交、也没被忽略）的文件。叙事页是对着工作区写的，它们不算「上次更新之后改过」。
    列不出来（不是 git 仓库、git 出错、超时）给 None——与「没有未跟踪的文件」是两回事。"""
    others = run(["git", "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard"], errors="surrogateescape")
    return None if others is None else {l for l in others.split("\0") if l}


def _uncompared(info):
    """有证据没比对过（claims 读不了、缺 claims、指纹格式不认识）：与「有过期页」一样退出码 1——输出文字说了不能当成没过期，
    靠退出码判断的脚本（体检、CI）也读不出「叙事层不用动」。"""
    return bool(info["unsupported"] or info["bad_claims"] or info.get("missing_claims"))


def _join_list(items):
    return "、".join(_printable(i) for i in items[:10]) + (" …" if len(items) > 10 else "")


def _printable(text):
    """把 surrogateescape 路径、页面名安全转成可打印文本，不让终端输出因非 UTF-8 文件名抛 UnicodeEncodeError。
    openwiki/ 下的名字来自 os.walk（Linux 上非 UTF-8 的文件名带着 lone surrogate）：报告里凡是打印它们的地方都过这里。"""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def cmd_stale(args):
    raw = Path(args.repo)
    if not raw.is_dir():
        raise KwError("--repo 目录不存在：%s" % args.repo)
    root = repo_root(raw.resolve())
    pages, info = openwiki_stale(root)
    if not info["exists"] and not run(["git", "-C", str(root), "rev-parse", "--show-toplevel"]):
        raise KwError("--repo 不是 git 仓库（也没有 openwiki/）：%s" % args.repo)
    if args.json:
        sys.stdout.write(_printable(stable_json({"pages": pages, "info": info})))      # 页面名里可能有 lone surrogate：带着它写不出去
        return 1 if info["stale"] or info["lost_pages"] or _uncompared(info) else 0
    if not info["exists"]:
        print(info["why"] + "：叙事层还没建。")
        return 0
    last = info["last"]
    out = ["OpenWiki：上次更新 %s，命令 %s，状态 %s" % (last.get("updatedAt") or "未知", last.get("command") or "未知",
                                                     last.get("status") or "未知"),
           "证据 %d 条，已变 %d 条（其中文件已不存在 %d 条）" % (info["evidence"], info["stale"], info["missing"])]
    if info["unsupported"]:
        u_pages = [p["page"] for p in pages if p["unsupported"]]
        out.append("另有 %d 条证据的指纹格式不认识、或指向不允许的路径（%s），没比对——不能据此说它们所在的页面没过期。"
                   % (info["unsupported"], _join_list(u_pages)))
    if info["bad_claims"]:
        out.append("另有 %d 处 claims 读不了或形状坏了（%s）：没比对——不能据此说这些页面没过期。"
                   % (len(info["bad_claims"]), _join_list(info["bad_claims"])))
    if info["missing_claims"]:
        out.append("另有 %d 页缺少 claims 文件（%s）：没比对——不能据此说这些页面没过期。"
                   % (len(info["missing_claims"]), _join_list(info["missing_claims"])))
    heads = info.get("heads", [])
    if len(heads) > 1:                           # 各页写定在不同提交上：没有统一的基线
        out.append("各页写定在 %d 个不同的提交上：算不出统一的「上次更新之后改过哪些源文件」，重写叙事页时逐页对着现状核。" % len(heads))
    elif heads:                                  # 各页写定在同一个提交上：点名之后改过什么——写页的人才知道对着什么核
        head = heads[0]
        if not _SHA.fullmatch(head):
            # 防选项注入的门槛只认提交号：gitHead 是分支名 / "HEAD" 时不传给 git——不点名的话与「没改过」分不开
            out.append("上次更新记录的 gitHead（%s）不是提交号：算不出「之后改过哪些源文件」，重写叙事页时逐页对着现状核。" % head)
        else:
            changed = changed_since(root, head, existing_config(root).get("ignore_globs", []))
            if changed is None:
                # 提交号是对的、git 却算不出（浅克隆、提交被重写后回收、git 出错或超时）：同样与「没改过」分不开
                out.append("git 认不出上次更新记录的提交 %s（浅克隆、提交被重写后回收，或 git 出错、超时）："
                           "算不出「之后改过哪些源文件」，重写叙事页时逐页对着现状核。" % head)
            elif changed:
                # 未提交的文件单独数：工作区里有一大片没提交的目录时（几千个前端文件），全列出来既没法「对着现状核」，也把真改过的那几个淹了
                # shortcut: 这条 ls-files 在 changed_since 里已经跑过一遍；大仓库上慢了再让 changed_since 把未跟踪集一并返回
                fresh = untracked_files(root)
                edited = [c for c in changed if c not in fresh] if fresh else changed      # 列不出未跟踪文件：分不开，全算改过的
                if edited:
                    out.append("上次更新之后改过 %d 个源文件（不含 openwiki/、knowledge/、接线文件、wiki.json 忽略的文件与默认忽略项）：%s——重写这些页时对着现状核"
                               % (len(edited), _join_list(edited)))
                if len(changed) > len(edited):
                    out.append("工作区另有 %d 个未提交的文件（未跟踪）：叙事页是对着工作区写的，不算「上次更新之后改过」；提交之后再更新叙事层。"
                               % (len(changed) - len(edited)))
    else:
        out.append("上次更新没有记录统一的 gitHead（缺少或损坏的 .page-manifest.json）：算不出「之后改过哪些源文件」，重写叙事页时逐页对着现状核。")
    out.append("")
    gone = set(info["lost_pages"])
    if info["stale"] or gone:
        out.append("  过期  证据  页面")
        for p in pages:
            if p["stale"] or p["page"] in gone:
                out.append("  %5d  %5d  openwiki/%s%s" % (p["stale"], p["evidence"], _printable(p["page"]),
                                                          "（页面文件不在了）" if p["page"] in gone else ""))
        todo = (["%d 页的证据变了" % sum(1 for p in pages if p["stale"])] if info["stale"] else []) \
            + (["%d 页的页面文件不在了（claims 还在）" % len(gone)] if gone else [])
        out += ["", "有 " + "，另有 ".join(todo) + "：需要 agent 重写这些页（/knowledge-wiki --refresh）。"]
    elif _uncompared(info):                            # 有没比对过的：不能说「不用动」，退出码也得说出来
        out.append("没有比对出过期页；有没比对过的（见上），不能据此说叙事层不用动——退出码 1。")
    else:
        out.append("没有过期页：叙事层不用动。")
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if info["stale"] or gone or _uncompared(info) else 0
