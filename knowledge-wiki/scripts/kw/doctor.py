"""链接检查与体检。"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote

from .codegraph import open_graph
from .cards import cards_summary
from .evidence import LABEL
from .stale import openwiki_stale
from .util import (AGENTS_END, AGENTS_START, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, IndexUnavailable,
    TEMPLATE_DIR, KwError, agents_pointer, entry_groups, gitignored, read_exact, read_text, repo_files, repo_root, run,
    stable_json,)


LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def _slug(text):
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _loose(text):
    return re.sub(r"[\s\-_]", "", text.lower())


def md_headings(path):
    out, fence = [], False
    for raw in read_text(path).split("\n"):
        if raw.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        m = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", raw)
        if m:
            out.append(_slug(re.sub(r"`", "", m.group(1))))
    return out


def check_links(root, rel_dirs):
    """检查 Markdown 链接：只许相对链接；目标要存在；锚点要能对上。→ [finding]"""
    root = Path(root)
    out = []
    files = []
    for d in rel_dirs:
        p = root / d
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files += sorted(x for x in p.rglob("*.md") if "/.claims/" not in x.as_posix())
    for f in sorted(set(files)):
        fence = False
        for no, raw in enumerate(read_text(f).split("\n"), 1):
            if raw.lstrip().startswith("```"):
                fence = not fence
                continue
            if fence:
                continue
            for m in LINK_RE.finditer(raw):
                url = m.group(1)
                if re.match(r"^[a-z][a-z0-9+.\-]*:", url, re.I):
                    continue                       # http: mailto: file:// 等外部链接不管
                path, _, anchor = url.partition("#")
                rel = f.relative_to(root).as_posix()
                if path.startswith("/"):
                    out.append({"file": rel, "line": no, "url": url, "kind": "root-absolute",
                                "hint": "改成相对路径"})
                    continue
                if not path and not anchor:
                    continue
                target = (f.parent / path).resolve() if path else f      # 原样找得到就不解码：文件名里本来就带 %20 的
                if path and not target.exists():                         # （与 evidence.parse_refs 同一条规矩，卡片说新鲜、这里就不能说目标不存在）
                    target = (f.parent / unquote(path)).resolve()
                if path and not target.exists():
                    out.append({"file": rel, "line": no, "url": url, "kind": "missing-target",
                                "hint": "目标不存在"})
                    continue
                if anchor and path and target.is_file() and target.suffix == ".md" and not re.match(r"^L\d+", anchor):
                    heads = md_headings(target)
                    want = unquote(anchor)
                    if _slug(want) not in heads and _loose(want) not in [_loose(h) for h in heads]:
                        out.append({"file": rel, "line": no, "url": url, "kind": "missing-anchor",
                                    "hint": "目标里没有这个标题"})
    return out


def has_tool(name):
    return shutil.which(name) is not None


def _node_ok():
    v = run(["node", "--version"]) or ""
    m = re.match(r"v(\d+)\.(\d+)\.(\d+)", v.strip())
    return bool(m) and tuple(int(x) for x in m.groups()) >= (22, 22, 0)


def _between(text, start, end):
    i, j = text.find(start), text.find(end)
    return text[i + len(start):j] if i >= 0 and j > i else None


def doctor(root, preflight=False, at=None):
    """→ [(状态, 检查项, 说明)]。状态：ok / warn / fail / skip。at 是用户指的目录，root 是上升到的 git 顶层。"""
    rows = []

    def add(st, name, detail=""):
        rows.append((st, name, detail))

    def need(ok, name, missing):
        add("ok" if ok else "fail", name, "" if ok else missing)

    need(has_tool("git"), "git", "未安装 git")
    need(has_tool("codegraph"), "codegraph", "未安装：curl -fsSL https://raw.githubusercontent.com/colbymchenry/codegraph/main/install.sh | sh")
    need(has_tool("graphify"), "graphify", "未安装：uv tool install graphifyy")
    ow = has_tool("openwiki")
    need(ow, "openwiki", "未安装：npm i -g openwiki（需 Node >= 22.22）")
    if ow:
        add("ok" if _node_ok() else "fail", "Node >= 22.22", "" if _node_ok() else "openwiki 需要更新的 Node")
    # 是不是仓库根由 git 说了算（--show-prefix 在顶层是空的）：拿路径字符串硬比，macOS 上大小写敲得不一样就误报
    top = run(["git", "-C", str(root), "rev-parse", "--show-toplevel"])
    prefix = run(["git", "-C", str(at or root), "rev-parse", "--show-prefix"])
    need(bool(top) and prefix is not None and not prefix.strip(), "仓库根", "当前目录不是 git 仓库根")
    if preflight:
        return rows, []

    cfg = Path(root) / CONFIG_NAME
    need(cfg.exists(), CONFIG_NAME, "缺配置：kw.py stack --write")
    entries = Path(root) / ENTRIES_NAME
    need(entries.exists(), ENTRIES_NAME, "缺入口索引：kw.py entries --write")
    try:
        graph = open_graph(root)
    except IndexUnavailable as e:
        graph = None
        add("fail", "CodeGraph 索引", str(e))
    if graph is not None:
        state = graph.meta.get("index_state", "")
        add("ok" if state == "complete" else "warn", "CodeGraph 索引",
           "状态 %s，索引器版本 %s" % (state or "未知", graph.meta.get("indexed_with_version", "?")))
        gone = {n.path for n in graph.nodes.values()} - set(repo_files(root)[0])
        add("warn" if gone else "ok", "索引与文件对得上", "" if not gone else
            "索引里有 %d 个文件已经不在代码全集里（索引过期：索引页会漏调用链、模板会跳过这些节点）：codegraph sync" % len(gone))
    groups, broken = [], False
    if entries.exists():
        try:
            groups = entry_groups(root)
        except KwError as e:
            broken = True                     # 读坏了与真是 0 条是两回事：别一边让重生成、一边让补栈识别
            add("fail", ENTRIES_NAME, str(e))
    if entries.exists() and not groups and not broken:
        add("warn", ENTRIES_NAME, "0 条入口：栈没认全，或路由的写法登记表不支持——看 kw.py entries 的提示、kw.py stack 的模块表")
    pages = sorted(p for p in (Path(root) / ENTRIES_DIR).rglob("*.md")) if (Path(root) / ENTRIES_DIR).is_dir() else []
    want = {g["page"] for g in groups}
    have = {p.relative_to(root).as_posix() for p in pages}
    if (groups or pages) and not broken:      # 读坏了只留「再生成」一张药方：pages --write 对坏索引自己也进不去
        add("ok" if want == have else "warn", "入口索引",
           "%d 张" % len(pages) if want == have else "索引要 %d 张、盘上 %d 张（有增删或改名）：kw.py pages --write" % (len(want), len(have)))
    tpl = Path(root) / TEMPLATE_DIR
    mf = tpl / "manifest.json"
    if mf.exists():
        try:
            listed = json.loads(mf.read_text(encoding="utf-8")).get("files", [])
        except ValueError:
            listed = None
        if listed is None:
            add("fail", "代码模板 manifest", "不是合法 JSON")
        else:
            lost = [r for r in listed if not (Path(root) / r).is_file()]
            add("ok" if not lost else "warn", "代码模板",
               "%d 个产物" % len(listed) if not lost else "有 %d 个产物不在盘上：kw.py template --write" % len(lost))
    else:
        add("skip", "代码模板", "未生成：kw.py template --write")
    try:
        cards = cards_summary(root, groups)
    except KwError as e:
        add("fail", "知识卡片", str(e))
    else:
        if cards is None:
            add("skip", "知识卡片", "未启用：kw.py cards --repo . --write 生成默认登记表")
        else:
            total, counts, uncovered, unfilled, missing = cards
            todo = ["%s %d" % (LABEL[k], counts[k]) for k in LABEL if k not in ("fresh", "missing") and counts.get(k)]
            if uncovered:
                todo.append("%d 条入口没归功能" % uncovered)
            if unfilled:
                todo.append("%d 张卡的发现没记进问题清单" % unfilled)
            if todo:
                state = "%d 张：%s——kw.py cards 看是哪几张" % (total, "、".join(todo))
            elif not total:
                state = "登记表里还没有功能"
            elif len(missing) == total:
                state = "还没有一张卡"
            else:
                state = "%d 张都新鲜" % (total - len(missing))
            if missing:                                     # 缺卡不拦（体检只在 FAIL 时才非零），但要点名提醒
                state += "；缺卡 %d 张（按需写）：%s" % (
                    len(missing), "、".join(missing[:12]) + (" …" if len(missing) > 12 else ""))
            add("warn" if todo or missing else "ok", "知识卡片", state)
    pages, info = openwiki_stale(root)
    if info["exists"]:
        status = info["last"].get("status", "")
        add("ok" if status not in ("interrupted", "failed") else "warn", "OpenWiki",
           "上次状态 %s" % (status or "未知") if status not in ("interrupted", "failed") else "上次运行是 %s：需要重跑更新" % status)
        add("ok" if not info["stale"] else "warn", "叙事层证据",
           "没有过期页" if not info["stale"] else "%d / %d 条证据已变：%d 页要重写"
           % (info["stale"], info["evidence"], sum(1 for p in pages if p["stale"])))
    else:
        add("skip", "OpenWiki", "openwiki/ 不存在：叙事层还没建")
    add("ok" if (Path(root) / "graphify-out" / "graph.json").exists() else "skip", "地图",
       "" if (Path(root) / "graphify-out" / "graph.json").exists() else "未建：graphify extract --code-only")
    texts, unreadable = {}, {}
    for p in (Path(root) / "AGENTS.md", Path(root) / "CLAUDE.md", Path(root) / ".gitignore"):
        if p.exists():                        # 接线文件 render 要原样读、读完写回：它读不了，体检就照实说原因，别开「去 render」的药方
            try:
                texts[p.name] = read_exact(p)
            except KwError as e:
                unreadable[p.name] = str(e)
                add("fail", "%s 读不了" % p.name, "%s；render 也会因此停下，先修好它再 kw.py render --write" % e)
    if ".gitignore" not in unreadable:
        gi = [gitignored(root, e) for e in (".codegraph/", "graphify-out/")]
        add("ok" if all(gi) else "warn", ".gitignore", "" if all(gi) else "缺 .codegraph/ 或 graphify-out/：kw.py render --write")
    ag = texts.get("AGENTS.md", "")
    if not (Path(root) / "AGENTS.md").exists() or "AGENTS.md" in texts:
        pos = ag.find(AGENTS_START)
        if pos >= 0 and ag.find(AGENTS_END, pos + len(AGENTS_START)) < 0:    # 与 render 同一条判定：有 start、后面没 end，render 会拒绝写入
            add("fail", "AGENTS.md 路由块", "有 start 却没有 end 标记（被手改坏了）：render 会拒绝写入，先手工补上 end 标记")
        else:
            add("ok" if pos >= 0 else "warn", "AGENTS.md 路由块",
               "" if pos >= 0 else "缺 knowledge-wiki 路由块：kw.py render --write")
    cm = texts.get("CLAUDE.md")
    if cm is not None:                        # 指针没接上，新会话不会被路由到 AGENTS.md：别的检查项都发现不了
        add("ok" if agents_pointer(cm) else "warn", "CLAUDE.md 指针",
           "" if agents_pointer(cm) else "缺 @AGENTS.md 指针：kw.py render --write")
    mcp = Path(root) / ".mcp.json"
    wired = False
    if mcp.exists():
        try:
            wired = "codegraph" in json.loads(mcp.read_text(encoding="utf-8")).get("mcpServers", {})
        except ValueError:
            pass
    add("ok" if wired else "skip", "项目 MCP（codegraph）", "" if wired else ".mcp.json 里没有 codegraph：新会话里若看不到 codegraph_explore 再加")
    findings = check_links(root, ["openwiki", "knowledge"])
    hard = [f for f in findings if f["kind"] in ("root-absolute", "missing-target")]
    add("ok" if not hard else "fail", "链接检查",
       "" if not findings else "%d 处问题（根绝对路径 / 目标不存在 %d 处，锚点对不上 %d 处）"
       % (len(findings), len(hard), len(findings) - len(hard)))
    return rows, findings


def cmd_doctor(args):
    at = Path(args.repo).resolve()
    root = repo_root(at)
    rows, findings = doctor(root, preflight=args.preflight, at=at)
    if args.json:
        sys.stdout.write(stable_json({"rows": rows, "links": findings}))
        return 1 if any(r[0] == "fail" for r in rows) else 0
    out = []
    for st, name, detail in rows:
        out.append("  [%s] %-22s %s" % ({"ok": " ok ", "warn": "warn", "fail": "FAIL", "skip": " -- "}[st], name, detail))
    for f in findings[:40]:
        out.append("    %s:%d  %s  （%s）" % (f["file"], f["line"], f["url"], f["hint"]))
    if len(findings) > 40:
        out.append("    … 另 %d 处" % (len(findings) - 40))
    bad = sum(1 for r in rows if r[0] == "fail")
    warn = sum(1 for r in rows if r[0] == "warn")
    out.append("体检：%d 项失败，%d 项提醒。" % (bad, warn))
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if bad else 0
