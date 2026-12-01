"""叙事层保鲜：比对 OpenWiki 证据指纹，列出过期页。"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

from .render import WIRED
from .stacks import existing_config
from .util import BUILTIN_IGNORE, DEFAULT_IGNORE, matches, repo_root, run, stable_json


RES = re.compile(r"repo://(.+?)(#L\d+(?:-L?\d+)?)?$")
FILE_VER = re.compile(r"repo-file-v1:sha256:([0-9a-f]{64})$")
LINES_VER = re.compile(r"repo-lines-v1:sha256:[0-9a-f]{64}:(.+)$", re.S)


def _is_block(lines, want):
    """这几行拼起来的哈希是不是 want。OpenWiki 的算法：每行接一个换行、依次拼接后取 sha256（单行也是这样算）。
    CRLF 文件的行尾 \\r 算不算在内没有实测，两种都认。"""
    text = "".join(x + "\n" for x in lines).encode("utf-8")
    if hashlib.sha256(text).hexdigest() == want:
        return True
    return b"\r\n" in text and hashlib.sha256(text.replace(b"\r\n", b"\n")).hexdigest() == want


def lines_fresh(target, start, end, version):
    """repo-lines-v1 的一条行段证据还作数吗。

    指纹里只有首行、末行与前后各几行上下文的哈希（没有整段、也没有整文件的）。原地首尾行对得上就是新鲜；
    对不上就在文件里找原文搬到了哪——首尾行与上下文都对得上才算找到（行号漂移不算过期）；找不到就是过期。
    行段中间的行改了而首尾没动，这里看不出来：指纹里没有存，OpenWiki 自己也只存这些。"""
    payload = LINES_VER.match(version).group(1)
    try:
        # OpenWiki 写的 base64 不补「=」：载荷长度不是 4 的倍数时 Python 的 b64decode 会抛错——真仓库里近六成是这样
        meta = json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4)))
        if not isinstance(meta, dict):
            return False
        count = int(meta.get("selectedLineCount") or end - start + 1)       # sidecar 被手改坏了（计数字段不是整数）：算过期，不裸崩
        if count <= 0:
            return False             # 负数行数会让 line_is 负下标从文件尾取行、首尾哈希「对得上」——已损坏的证据不能判成新鲜
        first, last = str(meta.get("firstSelectedLineHash") or ""), str(meta.get("lastSelectedLineHash") or "")
        before = int(meta.get("precedingContextLineCount") or 0)
        after = int(meta.get("followingContextLineCount") or 0)
        pre_hash, post_hash = str(meta.get("precedingContextHash") or ""), str(meta.get("followingContextHash") or "")
        lines = target.read_bytes().decode("utf-8", "replace").split("\n")
    except (OSError, TypeError, ValueError):       # binascii.Error 是 ValueError 的子类
        return False

    def line_is(i, want):
        return bool(want) and 0 <= i < len(lines) and _is_block([lines[i]], want)

    def at(i, context):                            # 以 0 基第 i 行为起点的行段对不对得上；上下文不够长也算对不上
        if i < 0 or i + count > len(lines) or not line_is(i, first) or not line_is(i + count - 1, last):
            return False
        if not context:                            # 原地：首尾行还在就行——行段外面的上下文行改了不算过期
            return True
        return ((not before or _is_block(lines[max(i - before, 0):i], pre_hash))
                and (not after or _is_block(lines[i + count:i + count + after], post_hash)))

    if at(start - 1, context=False):
        return True
    # shortcut: 逐行重算哈希、不缓存——同一份大文件上过期证据很多时会多算几遍；慢了再按文件缓存逐行哈希
    return any(line_is(i, first) and at(i, True) for i in range(len(lines)))


def openwiki_stale(root):
    """OpenWiki 证据指纹比对。整文件证据（repo-file-v1）比文件内容的 sha256；行段证据（repo-lines-v1）看被引用的那几行
    （lines_fresh）。版本格式不认识的证据不计入、单独报（unsupported）——没比对过，不能当成没过期。→ (页列表, 汇总)。"""
    base = Path(root) / "openwiki"
    pages, total, stale, missing, unsupported = [], 0, 0, 0, 0
    claims_dir = base / ".claims"
    files = sorted(claims_dir.rglob("*.json")) if claims_dir.is_dir() else []
    for cf in files:
        try:
            doc = json.loads(cf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        page = cf.relative_to(claims_dir).as_posix()[:-5] + ".md"
        n = s = miss = 0
        for claim in doc.get("claims", []) if isinstance(doc, dict) else []:
            for ev in claim.get("evidence", []) if isinstance(claim, dict) else []:
                resource, version = str(ev.get("resource", "")), str(ev.get("version", ""))
                m = RES.match(resource)
                if not m:
                    continue                   # 不是仓库资源的证据（外链之类）本来就不归这里比
                target = Path(root) / unquote(m.group(1))
                whole, span = FILE_VER.match(version), m.group(2)
                if whole:
                    n += 1
                    if not target.is_file():
                        s += 1
                        miss += 1
                    else:
                        try:
                            same = hashlib.sha256(target.read_bytes()).hexdigest() == whole.group(1)
                        except OSError:      # 读不了（权限、正在恢复的存档）：过期说不准，但绝不能让体检自己先崩
                            same = False
                        if not same:
                            s += 1
                elif span and LINES_VER.match(version):
                    n += 1
                    lo, _, hi = span[1:].partition("-")           # #L5-L7 / #L5-L7 / #L5
                    if not target.is_file():
                        s += 1
                        miss += 1
                    elif not lines_fresh(target, int(lo.lstrip("L")), int((hi or lo).lstrip("L")), version):
                        s += 1
                else:
                    unsupported += 1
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
    exists = has_page or bool(files) or lp.exists()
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
                   "stale": stale, "missing": missing, "unsupported": unsupported, "heads": sorted(heads), "last": last}


_SHA = re.compile(r"[0-9a-f]{6,64}")


def changed_since(root, head, ignore=()):
    """上次更新那个提交之后动过的文件（改过的跟踪文件在前、未跟踪的在后；要分开看用 untracked_files）。
    不含本技能与 OpenWiki 自己的产物（openwiki/、knowledge/、.openwikiignore、OpenWiki 写的定时工作流，与 render 写的接线文件
    WIRED），也不含 ignore 里的（wiki.json 的 ignore_globs 与默认忽略项）——工具与配置的改动不是叙事页的证据源。
    head 只认提交号：它来自仓库里提交着的 .page-manifest.json，原样传给 git 的话，以 - 开头的内容会被当成选项（--output=路径 能写文件）。
    认不出提交就返回 None。
    shortcut: 接线文件整个排除，人手改了 CLAUDE.md 也不报；它们不是叙事页的证据源，真要盯它们的改动再按标记块判"""
    if not _SHA.fullmatch(head or ""):
        return None
    out = run(["git", "-C", str(root), "-c", "core.quotepath=false", "diff", "--name-only", head])
    if out is None:
        return None

    def counts(l):
        return (l and not l.startswith(("openwiki/", "knowledge/", ".openwikiignore", OPENWIKI_WORKFLOW)) and l not in WIRED
                and not matches(l, list(ignore) + DEFAULT_IGNORE + BUILTIN_IGNORE))
    return [l for l in dict.fromkeys(out.split("\n")) if counts(l)] + [l for l in sorted(untracked_files(root)) if counts(l)]


# OpenWiki 一 init 就写的定时工作流（非 GitHub 托管要删）：它的产物，不算源码变了
OPENWIKI_WORKFLOW = ".github/workflows/openwiki-update.yml"


def untracked_files(root):
    """工作区里未跟踪（没提交、也没被忽略）的文件。叙事页是对着工作区写的，它们不算「上次更新之后改过」。"""
    others = run(["git", "-C", str(root), "-c", "core.quotepath=false",
                  "ls-files", "--others", "--exclude-standard"]) or ""
    return {l for l in others.split("\n") if l}


def cmd_stale(args):
    root = Path(args.repo).resolve()
    root = repo_root(root)
    pages, info = openwiki_stale(root)
    if args.json:
        sys.stdout.write(stable_json({"pages": pages, "info": info}))
        return 1 if info["stale"] else 0
    if not info["exists"]:
        print(info["why"] + "：叙事层还没建。")
        return 0
    last = info["last"]
    out = ["OpenWiki：上次更新 %s，命令 %s，状态 %s" % (last.get("updatedAt", "未知"), last.get("command", "未知"),
                                                     last.get("status", "未知")),
           "证据 %d 条，已变 %d 条（其中文件已不存在 %d 条）" % (info["evidence"], info["stale"], info["missing"])]
    if info["unsupported"]:
        out.append("另有 %d 条证据的指纹格式不认识，没比对——不能据此说它们所在的页面没过期。" % info["unsupported"])
    if len(info.get("heads", [])) == 1:          # 各页写定在同一个提交上：点名之后改过什么——写页的人才知道对着什么核
        changed = changed_since(root, info["heads"][0], existing_config(root).get("ignore_globs", []))
        if changed:
            # 未提交的文件单独数：工作区里有一大片没提交的目录时（几千个前端文件），全列出来既没法「对着现状核」，也把真改过的那几个淹了
            fresh = untracked_files(root)
            edited = [c for c in changed if c not in fresh]
            if edited:
                out.append("上次更新之后改过 %d 个源文件（不含 openwiki/、knowledge/、接线文件与 wiki.json 忽略的文件）：%s%s——重写这些页时对着现状核"
                           % (len(edited), "、".join(edited[:10]), " …" if len(edited) > 10 else ""))
            if len(changed) > len(edited):
                out.append("工作区另有 %d 个未提交的文件（未跟踪）：叙事页是对着工作区写的，不算「上次更新之后改过」；提交之后再更新叙事层。"
                           % (len(changed) - len(edited)))
        elif not _SHA.fullmatch(info["heads"][0]):
            # 防选项注入的门槛只认提交号：gitHead 是分支名 / "HEAD" 时 changed_since 给 None——不点名的话与「没改过」分不开
            out.append("上次更新记录的 gitHead（%s）不是提交号：算不出「之后改过哪些源文件」，重写叙事页时逐页对着现状核。"
                       % info["heads"][0])
    out.append("")
    if info["stale"]:
        out.append("  过期  证据  页面")
        for p in pages:
            if p["stale"]:
                out.append("  %5d  %5d  openwiki/%s" % (p["stale"], p["evidence"], p["page"]))
        out.append("")
        out.append("有 %d 页的证据变了：需要 agent 重写这些页（/knowledge-wiki --refresh）。"
                   % sum(1 for p in pages if p["stale"]))
    else:
        out.append("没有过期页：叙事层不用动。")
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if info["stale"] else 0
