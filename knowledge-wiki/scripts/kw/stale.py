"""叙事层保鲜：比对 OpenWiki 证据指纹，列出过期页。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

from .render import WIRED
from .stacks import existing_config
from .util import BUILTIN_IGNORE, DEFAULT_IGNORE, matches, repo_root, run, stable_json


RES = re.compile(r"repo://(.+?)(#L\d+(?:-L?\d+)?)?$")
FILE_VER = re.compile(r"repo-file-v1:sha256:([0-9a-f]{64})$")
LINES_VER = re.compile(r"repo-lines-v1:sha256:([0-9a-f]{64}):(.+)$", re.S)
OPENWIKI_WORKFLOW = ".github/workflows/openwiki-update.yml"      # OpenWiki 一 init 就写的定时工作流（非 GitHub 托管要删）：它的产物，不算源码变了


def _is_block(lines, want):
    """这几行原样拼起来的 sha256 是不是 want。lines 里的每行连着自己的换行符——OpenWiki 的 hashText 就是对这段原文取的；
    CRLF 文件的 \\r 因此算在行里：换行符变了（.gitattributes 改 eol、dos2unix）就是过期，OpenWiki 本体同样判过期。"""
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest() == want


def _file_hash(path):
    """整个文件的 sha256，按 1MB 分块读：证据指到仓库里提交着的大文件（SQL dump、模型）也不把它整个读进内存。"""
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def lines_fresh(target, start, end, version):
    """repo-lines-v1 的一条行段证据还作数吗。

    版本串是 `repo-lines-v1:sha256:<整段原文的哈希>:<base64url 的元数据>`，元数据记着行数与首末行、前后各至多 3 行上下文的哈希。
    原地：被引用的那几行原文的哈希对得上就是新鲜（行段外面的上下文行改了不算过期）；对不上就在文件里找原文搬到了哪——
    首行、整段与上下文都对得上才算找到（行号漂移不算过期）；找不到就是过期。
    读文件与 OpenWiki 同一个口径：按 UTF-8 读，BOM 留着，解不了的字节换成替换字符；每行连着自己的换行符，结尾的换行不多出一行，
    没有换行符的末行也不给它补。
    没存上下文的证据（单行文件、整文件选中时会这样）分不清同文的重复行：内容在文件别处原样还在就算新鲜——OpenWiki 遇到多处命中
    判歧义，这里比它宽。"""
    block, payload = LINES_VER.match(version).groups()
    try:
        # OpenWiki 写的 base64url 不补「=」：载荷长度不是 4 的倍数时 Python 的解码会抛错——真仓库里近六成是这样
        meta = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if not isinstance(meta, dict):
            return False
        count, before, after = [meta.get(k, d) for k, d in (("selectedLineCount", end - start + 1),
                                                            ("precedingContextLineCount", 0), ("followingContextLineCount", 0))]
        # 计数字段只认非负的整数，行数还得与资源里的 #L 跨度一致（sidecar 被手改坏了）：算过期，不裸崩。
        # 负数行数会让负下标从文件尾取行、首末行哈希「对得上」——已损坏的证据不能判成新鲜
        if any(type(v) is not int or v < 0 for v in (count, before, after)) or count != end - start + 1:
            return False
        first = str(meta.get("firstSelectedLineHash") or "")
        pre_hash, post_hash = str(meta.get("precedingContextHash") or ""), str(meta.get("followingContextHash") or "")
        parts = target.read_bytes().decode("utf-8", "replace").split("\n")
    except (OSError, TypeError, ValueError):       # binascii.Error 是 ValueError 的子类
        return False
    lines = [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

    def at(i, context):                            # 以 0 基第 i 行为起点的行段对不对得上；上下文不够长也算对不上
        if i < 0 or i + count > len(lines) or not _is_block(lines[i:i + count], block):
            return False
        if not context:                            # 原地：整段原文还在就行——行段外面的上下文行改了不算过期
            return True
        return ((not before or _is_block(lines[max(i - before, 0):i], pre_hash))
                and (not after or _is_block(lines[i + count:i + count + after], post_hash)))

    if at(start - 1, context=False):
        return True
    # shortcut: 逐行重算哈希、不缓存——同一份大文件上过期证据很多时会多算几遍；慢了再按文件缓存逐行哈希
    return any(_is_block([lines[i]], first) and at(i, True) for i in range(len(lines)))


def openwiki_stale(root):
    """OpenWiki 证据指纹比对。整文件证据（repo-file-v1）比文件内容的 sha256；行段证据（repo-lines-v1）看被引用的那几行
    （lines_fresh）。版本格式不认识的证据不计入、单独报（unsupported）；读不了、形状坏了的 claims 记进 bad_claims，
    claims 还在、页面文件没了的记进 lost_pages——没比对过、或缺了页，都不能当成没过期。→ (页列表, 汇总)。"""
    base = Path(root) / "openwiki"
    pages, total, stale, missing, unsupported = [], 0, 0, 0, 0
    bad, lost = [], []
    claims_dir = base / ".claims"
    files = []
    if claims_dir.is_dir():
        # 不用 rglob：它遇到读不了的子目录静默跳过，里面的页从清单里消失、与「都新鲜」分不开
        def denied(e):
            bad.append(Path(".claims", os.path.relpath(e.filename, claims_dir)).as_posix() + "/")

        for dp, _, fns in os.walk(claims_dir, onerror=denied):
            files += [Path(dp) / f for f in fns if f.endswith(".json")]
        files.sort()
    for cf in files:
        page = cf.relative_to(claims_dir).as_posix()[:-5] + ".md"
        n = s = miss = 0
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
                resource, version = str(ev.get("resource", "")), str(ev.get("version", ""))
                m = RES.match(resource)
                if not m:
                    continue                   # 不是仓库资源的证据（外链之类）本来就不归这里比
                rel = Path(unquote(m.group(1)))
                if rel.is_absolute() or ".." in rel.parts:     # 证据只能指仓库里的文件：越界的不读（读了就能拿它探仓库外有没有某个文件）
                    unsupported += 1
                    continue
                target = Path(root) / rel
                whole, span = FILE_VER.match(version), m.group(2)
                if whole:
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
                elif span and LINES_VER.match(version):
                    n += 1
                    lo, _, hi = span[1:].partition("-")           # #L5-L7 / #L5-7 / #L5
                    if not target.is_file():
                        s += 1
                        miss += 1
                    elif not lines_fresh(target, int(lo.lstrip("L")), int((hi or lo).lstrip("L")), version):
                        s += 1
                else:
                    unsupported += 1
        if broken:
            bad.append(page)
        if not (base / page).is_file():
            lost.append(page)                  # 页面文件丢了、claims 还在：叙事层缺了这一页
        pages.append({"page": page, "evidence": n, "stale": s, "missing": miss})
        total += n
        stale += s
        missing += miss
    pages.sort(key=lambda p: (-p["stale"], p["page"]))
    last = {}
    lp = base / ".last-update.json"
    if lp.exists():
        try:
            doc = json.loads(lp.read_text(encoding="utf-8"))
        except (OSError, ValueError):             # 读不了（权限、该是文件的地方是目录）与 JSON 坏了同样对待：上次状态说「未知」
            doc = None
        last = doc if isinstance(doc, dict) else {}
    # 叙事层建没建看有没有页面：render 一跑就写出 openwiki/INSTRUCTIONS.md，光看目录在不在会把「一页都没有」当成已建，
    # 体检与 stale 跟着说「没有过期页」。Claims 与上次更新的元数据也算——页面文件丢了、它们还在时同样要报过期。
    has_page = base.is_dir() and any(p.name != "INSTRUCTIONS.md" for p in base.rglob("*.md"))
    exists = has_page or bool(files) or bool(bad) or lp.exists()
    why = ("openwiki/ 不存在" if not base.is_dir() else "" if exists else "openwiki/ 里还没有页面（只有说明文件）")
    heads = set()
    mp = base / ".page-manifest.json"           # 各页最后写定时的 gitHead：全部一致时能说出「上次更新之后源码改了什么」
    if mp.exists():
        try:
            mdoc = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            mdoc = None
        pman = mdoc.get("pages") if isinstance(mdoc, dict) else None
        if isinstance(pman, dict):
            heads = {v["gitHead"] for v in pman.values()
                     if isinstance(v, dict) and isinstance(v.get("gitHead"), str) and v["gitHead"]}
    return pages, {"exists": exists, "why": why, "claims_files": len(files), "evidence": total,
                   "stale": stale, "missing": missing, "unsupported": unsupported, "bad_claims": sorted(bad),
                   "lost_pages": sorted(lost), "heads": sorted(heads), "last": last}


_SHA = re.compile(r"[0-9a-f]{6,64}")


def changed_since(root, head, ignore=()):
    """上次更新那个提交之后动过的文件（改过的跟踪文件在前、未跟踪的在后；要分开看用 untracked_files）。
    不含本技能与 OpenWiki 自己的产物（openwiki/、knowledge/、.openwikiignore、OpenWiki 写的定时工作流，与 render 写的接线文件
    WIRED），也不含 ignore 里的（wiki.json 的 ignore_globs 与默认忽略项）——工具与配置的改动不是叙事页的证据源。
    head 只认提交号：它来自仓库里提交着的 .page-manifest.json，原样传给 git 的话，以 - 开头的内容会被当成选项（--output=路径 能写文件）。
    认不出提交、或 git 算不出来（出错、大仓库超过 120 秒）都返回 None。
    shortcut: 接线文件整个排除，人手改了 CLAUDE.md 也不报；它们不是叙事页的证据源，真要盯它们的改动再按标记块判"""
    if not _SHA.fullmatch(head or ""):
        return None
    tracked = run(["git", "-C", str(root), "diff", "--name-only", "-z", head])      # -z：文件名原样输出、按 NUL 切（带换行的文件名不会被转义）
    fresh = untracked_files(root)
    if tracked is None or fresh is None:       # 算不出就是算不出：不当作「什么都没改」
        return None

    def counts(l):
        return (l and not l.startswith(("openwiki/", "knowledge/", ".openwikiignore", OPENWIKI_WORKFLOW)) and l not in WIRED
                and not matches(l, list(ignore) + DEFAULT_IGNORE + BUILTIN_IGNORE))
    return [l for l in dict.fromkeys(tracked.split("\0")) if counts(l)] + [l for l in sorted(fresh) if counts(l)]


def untracked_files(root):
    """工作区里未跟踪（没提交、也没被忽略）的文件。叙事页是对着工作区写的，它们不算「上次更新之后改过」。
    列不出来（不是 git 仓库、git 出错、超时）给 None——与「没有未跟踪的文件」是两回事。"""
    others = run(["git", "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard"])
    return None if others is None else {l for l in others.split("\0") if l}


def _uncompared(info):
    """有证据没比对过（claims 读不了、指纹格式不认识）：与「有过期页」一样退出码 1——输出文字说了不能当成没过期，
    靠退出码判断的脚本（体检、CI）也读不出「叙事层不用动」。"""
    return bool(info["unsupported"] or info["bad_claims"])


def cmd_stale(args):
    root = Path(args.repo).resolve()
    root = repo_root(root)
    pages, info = openwiki_stale(root)
    if args.json:
        sys.stdout.write(stable_json({"pages": pages, "info": info}))
        return 1 if info["stale"] or info["lost_pages"] or _uncompared(info) else 0
    if not info["exists"]:
        print(info["why"] + "：叙事层还没建。")
        return 0
    last = info["last"]
    out = ["OpenWiki：上次更新 %s，命令 %s，状态 %s" % (last.get("updatedAt") or "未知", last.get("command") or "未知",
                                                     last.get("status") or "未知"),
           "证据 %d 条，已变 %d 条（其中文件已不存在 %d 条）" % (info["evidence"], info["stale"], info["missing"])]
    if info["unsupported"]:
        out.append("另有 %d 条证据的指纹格式不认识、或指向仓库外的路径，没比对——不能据此说它们所在的页面没过期。" % info["unsupported"])
    if info["bad_claims"]:
        out.append("另有 %d 处 claims 读不了或形状坏了（%s）：没比对——不能据此说这些页面没过期。"
                   % (len(info["bad_claims"]), "、".join(info["bad_claims"][:10]) + (" …" if len(info["bad_claims"]) > 10 else "")))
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
                    out.append("上次更新之后改过 %d 个源文件（不含 openwiki/、knowledge/、接线文件与 wiki.json 忽略的文件）：%s%s——重写这些页时对着现状核"
                               % (len(edited), "、".join(edited[:10]), " …" if len(edited) > 10 else ""))
                if len(changed) > len(edited):
                    out.append("工作区另有 %d 个未提交的文件（未跟踪）：叙事页是对着工作区写的，不算「上次更新之后改过」；提交之后再更新叙事层。"
                               % (len(changed) - len(edited)))
    out.append("")
    gone = set(info["lost_pages"])
    if info["stale"] or gone:
        out.append("  过期  证据  页面")
        for p in pages:
            if p["stale"] or p["page"] in gone:
                out.append("  %5d  %5d  openwiki/%s%s" % (p["stale"], p["evidence"], p["page"],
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
