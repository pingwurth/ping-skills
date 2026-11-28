"""叙事层保鲜：比对 OpenWiki 证据指纹，列出过期页。"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

from .util import repo_root, stable_json


def openwiki_stale(root):
    """OpenWiki 证据指纹比对。指纹 = 被引用文件的整文件 sha256。→ (页列表, 汇总)。"""
    base = Path(root) / "openwiki"
    pages, total, stale, missing = [], 0, 0, 0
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
                m = re.match(r"repo://(.+?)(?:#L\d+(?:-L?\d+)?)?$", str(ev.get("resource", "")))
                want = re.match(r"repo-file-v1:sha256:([0-9a-f]+)", str(ev.get("version", "")))
                if not m or not want:
                    continue
                target = Path(root) / unquote(m.group(1))
                n += 1
                if not target.is_file():
                    s += 1
                    miss += 1
                elif hashlib.sha256(target.read_bytes()).hexdigest() != want.group(1):
                    s += 1
        pages.append({"page": page, "evidence": n, "stale": s, "missing": miss})
        total += n
        stale += s
        missing += miss
    pages.sort(key=lambda p: (-p["stale"], p["page"]))
    last = {}
    lp = base / ".last-update.json"
    if lp.exists():
        try:
            last = json.loads(lp.read_text(encoding="utf-8"))
        except ValueError:
            last = {}
    return pages, {"exists": base.is_dir(), "claims_files": len(files), "evidence": total,
                   "stale": stale, "missing": missing, "last": last}


def cmd_stale(args):
    root = Path(args.repo).resolve()
    root = repo_root(root)
    pages, info = openwiki_stale(root)
    if args.json:
        sys.stdout.write(stable_json({"pages": pages, "info": info}))
        return 1 if info["stale"] else 0
    if not info["exists"]:
        print("openwiki/ 不存在：叙事层还没建。")
        return 0
    last = info["last"]
    out = ["OpenWiki：上次更新 %s，命令 %s，状态 %s" % (last.get("updatedAt", "未知"), last.get("command", "未知"),
                                                     last.get("status", "未知")),
           "证据 %d 条，已变 %d 条（其中文件已不存在 %d 条）" % (info["evidence"], info["stale"], info["missing"]), ""]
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
