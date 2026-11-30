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
from .render import OWNED, agents_block, plan_render
from .stacks import _width, pad
from .util import (AGENTS_END, AGENTS_START, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, KW_VERSION, IndexUnavailable,
    TEMPLATE_DIR, KwError, agents_pointer, detect_host, entry_groups, fence_state, gitignored, load_config, read_exact, read_text,
    repo_files, repo_root, run, stable_json, to_lf,)


LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")

# 没装时的安装提示。graphify 的包名是 graphifyy（两个 y），与 references/bootstrap.md 一致
INSTALL = {"graphify": "未安装：uv tool install graphifyy"}


def _slug(text):
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _loose(text):
    return re.sub(r"[\s\-_]", "", text.lower())


def md_headings(path):
    out, fence = [], 0
    for raw in read_text(path).split("\n"):
        fence, tog = fence_state(fence, raw)
        if tog:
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
        fence = 0
        for no, raw in enumerate(read_text(f).split("\n"), 1):
            fence, tog = fence_state(fence, raw)
            if tog:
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
    need(has_tool("graphify"), "graphify", INSTALL["graphify"])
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
    if cfg.exists():
        try:
            load_config(root)
        except KwError as e:                      # 手改坏的配置（JSON 坏了、键的形状不对）：别的命令都因此退出，体检不能只说 ok
            add("fail", CONFIG_NAME, "%s：改回去，或 kw.py stack --write --force 重建" % e)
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
        try:
            gone = {n.path for n in graph.nodes.values()} - set(repo_files(root)[0])
        except KwError as e:                  # 代码全集列不出（git 出错、大仓库超时）：这一项跳过，别的项照查——体检不能自己先崩
            add("warn", "索引与文件对得上", "列不出代码全集，这项没查：%s" % e)
        else:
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
    if cfg.exists() and not broken:         # kw 的两个生成物（抬头还在 kw 手里）跟着 wiki.json 与入口索引走：改了没重跑 render 就是漂移
        try:                                 # 手改坏的配置这里不替 render 报错（它自己会报）：体检只管自己这几行
            plan = dict(plan_render(root, [], load_config(root)))
        except (KwError, AttributeError, IndexError, KeyError, TypeError, ValueError):
            plan = {}
        for rel in OWNED:
            p, new = Path(root) / rel, plan.get(rel)
            if new is not None and p.is_file() and p.read_bytes() != new.encode("utf-8"):
                add("warn", rel, "落后于当前配置（改了 wiki.json 或入口之后没重跑 render）：kw.py render --write")
    tpl = Path(root) / TEMPLATE_DIR
    mf = tpl / "manifest.json"
    if mf.exists():
        try:
            doc = json.loads(mf.read_text(encoding="utf-8"))
            listed = doc.get("files", []) if isinstance(doc, dict) else None
        except ValueError:
            listed = None
        if listed is None:
            add("fail", "代码模板 manifest", "不是合法 JSON（或不是对象）")
        else:
            lost = [r for r in listed if not (Path(root) / r).is_file()]
            add("ok" if not lost else "warn", "代码模板",
               "%d 个产物" % len(listed) if not lost else "有 %d 个产物不在盘上：kw.py template --write" % len(lost))
    else:
        add("skip", "代码模板", "未生成：kw.py template --write")
    stale_gen = []                             # 生成物是旧版引擎写的（版本号对不上）：各层的规则可能变了，重生成一遍才对得上当前引擎
    for label, path, fix in (("入口索引", entries, "kw.py entries --write、pages --write"),
                             ("代码模板", mf, "kw.py template --write")):
        if not path.is_file():
            continue
        # kw_version 是这两个文件按字母序的最后一个顶层键：只看文件尾——不为取版本号整读（入口索引动辄几 MB，
        # 按默认上限读还会把它截掉：版本比对悄悄失效）
        m = re.search(r'"kw_version":\s*"([^"]+)"', path.read_bytes()[-4096:].decode("utf-8", "replace"))
        if m and m.group(1) != KW_VERSION:
            stale_gen.append("%s是 kw %s 写的：%s" % (label, m.group(1), fix))
    if stale_gen:
        add("warn", "引擎版本", "当前引擎是 kw %s；%s" % (KW_VERSION, "；".join(stale_gen)))
    try:
        cards = cards_summary(root, groups)
    except KwError as e:
        add("fail", "知识卡片", str(e))
    else:
        if cards is None:
            add("skip", "知识卡片", "还没登记功能：kw.py cards 看默认提议；功能怎么切要用户点了头（引导流程的确认点 ③）再 --write 落盘")
        else:
            total, counts, uncovered, wrong, unfilled, missing = cards
            todo = ["%s %d" % (LABEL[k], counts[k]) for k in LABEL if k not in ("fresh", "missing") and counts.get(k)]
            if uncovered:
                todo.append("%d 条入口没归功能" % uncovered)
            if wrong and not broken and groups:   # 入口索引坏了或缺失、为空时每条入口都「认不出」，那是索引的事，不记在登记表头上
                todo.append("登记表写错 %d 处" % wrong)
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
        state = [] if not info["stale"] else ["%d / %d 条证据已变：%d 页要重写" % (info["stale"], info["evidence"], sum(1 for p in pages if p["stale"]))]
        if info.get("unsupported"):
            state.append("%d 条证据的指纹格式不认识（没比对）" % info["unsupported"])
        add("ok" if not state else "warn", "叙事层证据", "没有过期页" if not state else "、".join(state))
    else:
        add("skip", "OpenWiki", info["why"] + "：叙事层还没建")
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
    if ".gitignore" not in unreadable and cfg.exists():      # 没配置时 render 根本跑不了（它会报缺配置）：别开一张走不通的药方
        gi = [gitignored(root, e) for e in (".codegraph/", "graphify-out/")]
        add("ok" if all(gi) else "warn", ".gitignore", "" if all(gi) else "缺 .codegraph/ 或 graphify-out/：kw.py render --write")
    ag = texts.get("AGENTS.md", "")
    pos = -1
    if not (Path(root) / "AGENTS.md").exists() or "AGENTS.md" in texts:
        pos = ag.find(AGENTS_START)
        if pos >= 0 and ag.find(AGENTS_END, pos + len(AGENTS_START)) < 0:    # 与 render 同一条判定：有 start、后面没 end，render 会拒绝写入
            add("fail", "AGENTS.md 路由块", "有 start 却没有 end 标记（被手改坏了）：render 会拒绝写入，先手工补上 end 标记")
        elif pos < 0:
            add("warn" if cfg.exists() else "skip", "AGENTS.md 路由块",
                "缺 knowledge-wiki 路由块：kw.py render --write" if cfg.exists() else "还没配置（先 kw.py stack --write），接线以后再查")
        else:
            # 光有标记不够：合并过 knowledge-card 的旧仓库块里还路由到已删除的技能，标记齐全也照样 ok 就骗人了
            end = ag.find(AGENTS_END, pos)
            # 行尾先统一再比：CRLF 的 AGENTS.md 里块是 render 按 CRLF 写的，模板读出来是 LF——不统一的话永远「不一致」，render --write 又修不掉
            cur = to_lf(ag[pos:end + len(AGENTS_END)])
            try:
                want = to_lf(agents_block(root, load_config(root) if cfg.exists() else {}))
            except KwError:
                want = None                      # 模板/配置读不了：这条留给别的检查项报，这里不说瞎话
            add("ok" if want is None or cur.strip() == want.strip() else "warn", "AGENTS.md 路由块",
               "" if want is None or cur.strip() == want.strip()
               else "路由块内容与当前版本的模板不一致（技能升级过或手改过，可能还路由到旧入口）：kw.py render --write")
    # 接线悬空：路由块自己没毛病，它指向的层却不在（删过 knowledge/ 或 openwiki/ 的半成品仓库）——
    # 新会话照着 AGENTS.md 走会被指到空处，别的检查项只说得出「缺入口索引」，说不出这件事
    gone = ((["入口索引 %s" % ENTRIES_NAME] if pos >= 0 and not entries.exists() else [])
            + (["openwiki/"] if "<!-- OPENWIKI:START -->" in ag and not info["exists"] else []))
    if gone:
        add("warn", "AGENTS.md 指向不存在的层",
            "AGENTS.md 里有路由块，%s 却不在：新会话会被指到空处——接着走完引导流程，或先把对应的块删掉" % "、".join(gone))
    wf = Path(root) / ".github/workflows/openwiki-update.yml"
    if wf.is_file() and detect_host(root) != "github":     # OpenWiki 一 init 就写这份定时工作流，不管仓库托管在哪
        add("warn", "OpenWiki 定时工作流",
           "托管不在 GitHub，.github/workflows/openwiki-update.yml 不会触发：删掉它，保鲜走本地 /knowledge-wiki --refresh")
    cm = texts.get("CLAUDE.md")
    if cm is not None:                        # 指针没接上，新会话不会被路由到 AGENTS.md：别的检查项都发现不了
        add("ok" if agents_pointer(cm) else "warn", "CLAUDE.md 指针",
           "" if agents_pointer(cm) else "缺 @AGENTS.md 指针：kw.py render --write")
    elif pos >= 0 and "CLAUDE.md" not in unreadable:      # 有路由块却没有 CLAUDE.md：Claude Code 根本不会读 AGENTS.md
        add("warn", "CLAUDE.md 指针", "没有 CLAUDE.md：Claude Code 不会加载 AGENTS.md 的路由块——kw.py render --write --claude-md 建一个")
    mcp = Path(root) / ".mcp.json"
    wired = False
    if mcp.exists():
        try:
            doc = json.loads(mcp.read_text(encoding="utf-8"))
            wired = isinstance(doc, dict) and "codegraph" in doc.get("mcpServers", {})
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
    # 名称列按显示宽度对齐（中日韩字符算 2——按字符数补位的话带中文的行会短一截），列宽跟最长的一行走，长名称不再顶破
    out, width = [], max([22] + [_width(name) for _, name, _ in rows])
    for st, name, detail in rows:
        out.append("  [%s] %s %s" % ({"ok": " ok ", "warn": "warn", "fail": "FAIL", "skip": " -- "}[st], pad(name, width), detail))
    for f in findings[:40]:
        out.append("    %s:%d  %s  （%s）" % (f["file"], f["line"], f["url"], f["hint"]))
    if len(findings) > 40:
        out.append("    … 另 %d 处" % (len(findings) - 40))
    bad = sum(1 for r in rows if r[0] == "fail")
    warn = sum(1 for r in rows if r[0] == "warn")
    out.append("体检：%d 项失败，%d 项提醒。" % (bad, warn))
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if bad else 0
