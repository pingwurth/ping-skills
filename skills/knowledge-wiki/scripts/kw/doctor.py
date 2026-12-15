"""链接检查与体检。"""

from __future__ import annotations

import json
import posixpath
import re
import shutil
import sys
from itertools import chain
from pathlib import Path
from urllib.parse import unquote

from .codegraph import graph_staleness, open_graph
from .cards import cards_summary, index_stale, page_moves
from .evidence import ADDED, LABEL, SCHEME, _external, _outside
from .infra import infra_drifted
from .stale import openwiki_stale
from .render import OWNED, agents_block, plan_render, unfenced_find
from .rules import evaluate as evaluate_rules
from .stacks import _width, pad
from .util import (AGENTS_END, AGENTS_START, CARDS_DIR, ENTRIES_DIR, CONFIG_NAME, ENTRIES_NAME, INFRA_NAME, KW_VERSION, LEDGER_NAME, IndexUnavailable,
                   TEMPLATE_DIR, KwError, agents_pointer, detect_host, entry_groups, fence_state, gitignored, load_config, open_fence,
                   read_exact, read_text,
                   repo_files, repo_root, run, stable_json, to_lf, walk_tree, _strs,)
from .workspace import find as find_workspace


# 链接目标：成对的括号是路径的一部分（[a](订单(新).md) 在 GitHub 上点得开）——裸「(」不进第一段、括号只成对进，不然截在第一个「)」误报目标不存在
# shortcut: 只认一层括号，嵌套的（a(b(c)).md）照旧截断；知识库的页面名不带括号，出现嵌套的链接再升级
_URL = r"[^)\s(]+(?:\([^)\s]*\)[^)\s()]*)*"
_TITLE = r'(?:\s+"[^"]*")?'
# 链接文字不以「![」起头：那是「图包在链接里」，归 IMG_LINK_RE。不拦的话这里会把图当成链接，报的是图的路径
LINK_RE = re.compile(r"(?<!!)\[(?!!\[)[^\]]*\]\((%s)%s\)" % (_URL, _TITLE))
# 链接文字是一张图：[![徽章](b.svg)](page.md)——查的是外层的目标；图本身照旧不查（与纯图片 ![..](..) 同一条规矩）
IMG_LINK_RE = re.compile(
    r"(?<!!)\[!\[[^\]]*\]\((?:%s)?%s\)\]\((%s)%s\)" % (_URL, _TITLE, _URL, _TITLE))

# 没装时的安装提示。graphify 的包名是 graphifyy（两个 y）——安装命令只写在脚本里，文档不重复
INSTALL = {"graphify": "未安装：uv tool install graphifyy"}


def _slug(text):
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _loose(text):
    return re.sub(r"[\s\-_]", "", text.lower())


def md_headings(path):
    """ATX 标题（## X）与 setext 标题（正文行 + 下一行 === / ---）：GitHub 两种都生成锚点。围栏里的、YAML front matter 里的不算。"""
    lines = to_lf(read_text(path)).split("\n")     # CRLF 的首行带回车、BOM 文件首行带 BOM：不统一就剥不掉 front matter
    # front matter（OpenWiki 的页都带）：GitHub 不渲染它，收尾那道 --- 不是 setext 下划线
    if lines and lines[0].lstrip("﻿") == "---" and "---" in lines[1:]:
        lines = lines[lines[1:].index("---") + 2:]
    out, fence = [], 0
    for i, raw in enumerate(lines):
        fence, tog = fence_state(fence, raw)
        if tog:
            continue
        if fence:
            continue
        m = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", raw)
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not m and raw.strip() and re.match(r"^(=+|-+)\s*$", nxt):   # setext：GitHub 的规矩，紧跟正文行的 --- 是标题下划线、不是分隔线
            m = re.match(r"^(.*?)\s*$", raw)
        if m:
            out.append(_slug(re.sub(r"`", "", m.group(1))))
    return out


def check_links(root, rel_dirs, moves=None):
    """检查 Markdown 链接：只许相对链接；目标要存在；锚点要能对上。→ [finding]"""
    root = Path(root)
    try:
        root_real = root.resolve()
    except (OSError, RuntimeError):
        root_real = root
    # heads_of：每个目标页的标题，查到时读一次——同一页常被很多链接指向，本页的目录也是
    out, files, heads_of = [], [], {}
    denied = []
    for d in rel_dirs:
        p = root / d
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            # 不用 rglob：读不了的子目录它静默跳过，里面的死链查不到、与「没问题」分不开
            fs, _ = walk_tree(p, on_denied=lambda rel: denied.append((d + "/" + rel).rstrip("/") + "/"))
            files += [x for x in fs if x.suffix == ".md" and "/.claims/" not in x.as_posix()]
    for rel in sorted(set(denied)):
        out.append({"file": rel, "line": 0, "url": "", "kind": "unreadable-dir",
                    "hint": "目录读不了（权限或符号链接），里面的链接没查：修好再体检"})
    for f in sorted(set(files)):
        fence = 0
        for no, raw in enumerate(read_text(f).split("\n"), 1):
            fence, tog = fence_state(fence, raw)
            if tog:
                continue
            if fence:
                continue
            for m in sorted(chain(LINK_RE.finditer(raw), IMG_LINK_RE.finditer(raw)), key=lambda m: m.start()):
                url = m.group(1)
                if _external(url):
                    continue                       # 带 // 的外部地址不管（判法与证据解析同一个）
                path, _, anchor = url.partition("#")
                # 解码后的目标，相对仓库根的写法：越出仓库的不去探——探了就能拿一个页面探仓库外有没有某个文件
                here = f.parent.relative_to(root).as_posix()
                decoded = posixpath.normpath(posixpath.join(here, unquote(path))) if path else ""
                if path and SCHEME.match(path) and not re.match(r"L\d", anchor) and (
                        _outside(decoded) or not (root / decoded).is_file()):
                    continue                       # 其余像协议开头的当外部地址（mailto: 这类）；带 #L 行号的是证据链接，归 evidence._refs 那条规矩
                rel = f.relative_to(root).as_posix()
                if path.startswith("/"):
                    out.append({"file": rel, "line": no, "url": url, "kind": "root-absolute",
                                "hint": "改成相对路径"})
                    continue
                if not path and not anchor:
                    continue
                if path and _outside(decoded):
                    # 越界链接直接记 finding，不做任何 resolve/exists/读取——探了就能拿一个页面探仓库外有没有某个文件、读它的标题
                    out.append({"file": rel, "line": no, "url": url, "kind": "outside-root",
                                "hint": "链接越出仓库：改成仓库内的相对路径"})
                    continue
                # 原样找得到就不解码：文件名里本来就带 %20 的（与 evidence.parse_refs 同一条规矩，卡片说新鲜、这里就不能说目标不存在）
                try:
                    target = (f.parent / path).resolve() if path else f
                    if path and not target.exists() and not _outside(decoded):
                        target = (f.parent / unquote(path)).resolve()
                except (OSError, RuntimeError, ValueError) as e:   # 无权限目录、符号链接环、%00 等非法字符：转成 finding，整份体检不能以 traceback 中止
                    out.append({"file": rel, "line": no, "url": url, "kind": "missing-target",
                                "hint": "目标解析不了（权限、符号链接环或非法字符）：%s" % e})
                    continue
                if path:
                    try:
                        target.relative_to(root_real)     # 词法没越界、符号链接却指到仓库外：同样不探不读
                    except ValueError:
                        out.append({"file": rel, "line": no, "url": url, "kind": "outside-root",
                                    "hint": "链接经符号链接越出仓库：改成仓库内的真实路径"})
                        continue
                if path and not target.exists():
                    # 卡片链到已经挪走的入口索引页、旧页又对得到新页的（moves = entries.json 的 page_moves）：功能卡由 cards --write 改指；
                    # 这张卡以外的页面（openwiki 叙事页、README）不会被改写——提示要说清，不然照方抓药永远好不了
                    out.append({"file": rel, "line": no, "url": url, "kind": "missing-target",
                                "hint": "目标不存在（索引页已挪走：功能卡里的链接 kw.py cards --write 自动改指，本页的要手改）"
                                if moves and decoded in moves else "目标不存在"})
                    continue
                if anchor and target.is_file() and target.suffix == ".md" and not re.match(r"^L\d+", anchor):   # 同页锚点（#x）：目标就是本页
                    if target not in heads_of:
                        heads_of[target] = md_headings(target)
                    heads = heads_of[target]
                    want = unquote(anchor)
                    if _slug(want) not in heads and _loose(want) not in [_loose(h) for h in heads]:
                        out.append({"file": rel, "line": no, "url": url, "kind": "missing-anchor",
                                    "hint": "目标里没有这个标题"})
    return out


def written_by(path):
    """生成物（entries.json / manifest.json）是哪个版本的引擎写的；读不了或没写版本返回 None。
    kw_version 按字母序排在 page_moves 前面、groups 后面：先只看文件尾（不为取版本号整读，入口索引动辄几 MB），
    尾窗没找见（page_moves 攒多了会把版本挤出去）再整读兜底——版本比对不能悄悄失效。"""
    try:
        data = Path(path).read_bytes()
    except OSError:                           # 读不了（权限）：版本比不出就不比，这一项不乱说
        return None
    rx = r'"kw_version":\s*"([^"]+)"'
    m = re.search(rx, data[-4096:].decode("utf-8", "replace"))
    if not m and len(data) > 4096:
        m = re.search(rx, data.decode("utf-8", "replace"))
    return m.group(1) if m else None


def has_tool(name):
    return shutil.which(name) is not None


def _node_ok():
    v = run(["node", "--version"]) or ""
    m = re.match(r"v(\d+)\.(\d+)\.(\d+)", v.strip())
    return bool(m) and tuple(int(x) for x in m.groups()) >= (22, 22, 0)


def doctor(root, preflight=False, at=None, ws_hint=None):
    """→ [(状态, 检查项, 说明)]。状态：ok / warn / fail / skip。at 是用户指的目录，root 是上升到的 git 顶层。"""
    rows = []

    def add(st, name, detail=""):
        rows.append((st, name, detail))

    def need(ok, name, missing):
        add("ok" if ok else "fail", name, "" if ok else missing)

    _files = []          # 代码全集只列一次（大仓库的 ls-files 要跑秒级）：索引与基础设施两处共用，失败各报各的

    def code_files():
        if not _files:
            _files.append(repo_files(root)[0])
        return _files[0]

    need(has_tool("git"), "git", "未安装 git")
    need(has_tool("codegraph"), "codegraph",
         "未安装：curl -fsSL https://raw.githubusercontent.com/colbymchenry/codegraph/main/install.sh | sh")
    need(has_tool("graphify"), "graphify", INSTALL["graphify"])
    ow = has_tool("openwiki")
    need(ow, "openwiki", "未安装：npm i -g openwiki（需 Node >= 22.22）")
    if ow:
        node = _node_ok()
        add("ok" if node else "fail", "Node >= 22.22",
            "" if node else "openwiki 需要更新的 Node")
    # 是不是仓库根由 git 说了算（--show-prefix 在顶层是空的）：拿路径字符串硬比，macOS 上大小写敲得不一样就误报
    top = run(["git", "-C", str(root), "rev-parse", "--show-toplevel"])
    prefix = run(["git", "-C", str(at or root), "rev-parse", "--show-prefix"])
    need(bool(top) and prefix is not None and not prefix.strip(),
         "仓库根", "当前目录不是 git 仓库根")
    if preflight:
        return rows, []

    cfg = Path(root) / CONFIG_NAME
    need(cfg.exists(), CONFIG_NAME, "缺配置：kw.py stack --write")
    loaded_cfg = None
    if cfg.exists():
        try:
            loaded_cfg = load_config(root)
        except KwError as e:                      # 手改坏的配置（JSON 坏了、键的形状不对）：别的命令都因此退出，体检不能只说 ok
            add("fail", CONFIG_NAME, "%s：改回去，或 kw.py stack --write --force 重建" % e)
    ws_obj = None
    if ws_hint or (loaded_cfg and loaded_cfg.get("workspace")):
        try:
            ws_obj = find_workspace(ws_hint, loaded_cfg, root)
        except KwError as e:
            add("fail", "工作区", str(e))
        else:
            if ws_obj is not None:
                add("ok", "工作区", "%s（业务域 %d，词表 %d，仓库 %d）" % (
                    ws_obj.get("name") or "未命名", len(ws_obj["domains"]), len(ws_obj["vocab"]), len(ws_obj["repos"])))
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
            st = graph_staleness(root, graph, code_files(), loaded_cfg)
        except KwError as e:                  # 代码全集列不出（git 出错、大仓库超时）：这一项跳过，别的项照查——体检不能自己先崩
            add("warn", "索引与文件对得上", "列不出代码全集，这项没查：%s" % e)
        else:
            parts = []
            if st["gone"]:
                parts.append("%d 个已删除文件仍在索引里" % len(st["gone"]))
            if st["modified"]:
                parts.append("%d 个文件已修改未同步" % len(st["modified"]))
            if st["added"]:
                parts.append("%d 个新源文件未进索引" % len(st["added"]))
            add("warn" if parts else "ok", "索引与文件对得上", "" if not parts else
                "%s（索引过期：入口调用链、依赖台账与模板会读到旧图）：codegraph sync" % "、".join(parts))
    groups, broken = [], False
    if entries.exists():
        try:
            groups = entry_groups(root)
        except KwError as e:
            broken = True                     # 读坏了与真是 0 条是两回事：别一边让重生成、一边让补栈识别
            add("fail", ENTRIES_NAME, str(e))
    if entries.exists() and not groups and not broken:
        add("warn", ENTRIES_NAME,
            "0 条入口：栈没认全，或路由的写法登记表不支持——看 kw.py entries 的提示、kw.py stack 的模块表")
    pages, page_denied = [], []
    if (Path(root) / ENTRIES_DIR).is_dir():
        fs, _ = walk_tree(Path(root) / ENTRIES_DIR,
                          on_denied=lambda rel: page_denied.append(ENTRIES_DIR + "/" + rel + "/"))
        pages = [p for p in fs if p.suffix == ".md"]
    want = {g["page"] for g in groups}
    have = {p.relative_to(root).as_posix() for p in pages}
    if (groups or pages) and not broken:      # 读坏了只留「再生成」一张药方：pages --write 对坏索引自己也进不去
        detail = "%d 张" % len(pages) if want == have else "索引要 %d 张、盘上 %d 张（有增删或改名）：kw.py pages --write" % (len(want), len(have))
        if page_denied:
            detail += "；目录读不了，里面的页没清点：%s" % "、".join(sorted(page_denied)[:3])
        add("ok" if want == have and not page_denied else "warn", "入口索引", detail)
    if cfg.exists() and not broken:         # 三个生成物（第一行还是 kw 写的抬头）跟着 wiki.json、入口索引、走查页走：改了没重跑 render 就是漂移
        try:                                 # 手改坏的配置由「knowledge/wiki.json」那一行报，这里不替它报
            rcfg = load_config(root)
        except (KwError, AttributeError, IndexError, KeyError, TypeError, ValueError):
            rcfg = None
        plan = {}
        if rcfg is not None:
            try:                             # 只算生成物（wiring=False）：AGENTS.md 的路由块坏了，不该把下面这几行一起吞掉
                plan = dict(plan_render(root, [], rcfg, wiring=False))
            except KwError as e:            # 模板第一行没登记这类：render 自己也停在这句话上，照实说
                add("fail", "接线文件渲染", "%s；kw.py render --write 也会因此停下" % e)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                plan = {}
        # README 是走查页的目录：走查页增删、改了开头的「是什么 / 交付坐标」之后没重跑 render 它就落后
        # （链接检查只抓得到被删的那一篇，新写的、改了抬头的抓不到）
        for rel in OWNED + ("knowledge/README.md",):
            p, new = Path(root) / rel, plan.get(rel)
            if new is None or not p.is_file():
                continue
            try:
                behind = to_lf(p.read_bytes().decode("utf-8", "replace")) != to_lf(new)   # CRLF 的 checkout 内容没动不算落后
            except OSError as e:                   # 读不了（权限）：比不出就不比，照实说
                add("warn", rel, "读不了（%s）：先修好它，再 kw.py render --write" % e)
                continue
            if behind:
                add("warn", rel, "落后于%s：kw.py render --write" % (
                    "走查页（knowledge/ 下增删了走查页，或改了它们开头的「是什么 / 交付坐标」之后没重跑 render）"
                    if rel.endswith("README.md") else "当前配置（改了 wiki.json 或入口之后没重跑 render）"))
    tpl = Path(root) / TEMPLATE_DIR
    mf = tpl / "manifest.json"
    if mf.exists():
        why = ""
        try:
            doc = json.loads(mf.read_text(encoding="utf-8-sig"))
            listed = doc.get("files") if isinstance(doc, dict) else None
            # 缺 files、写成字符串、混进数字：不是路径列表（数字会让下面的 Path / r 裸崩）
            if not _strs(listed):
                listed = None
        except (OSError, ValueError) as e:        # 读不了（权限、该是文件的地方是目录）或 JSON 坏了：体检照实说，不裸崩
            listed, why = None, "（%s）" % e
        if listed is None:
            add("fail", "代码模板 manifest",
                "读不了、不是合法 JSON，或 files 不是路径列表%s：kw.py template --write" % why)
        else:
            lost = [r for r in listed if not (Path(root) / r).is_file()]
            add("ok" if not lost else "warn", "代码模板",
                "%d 个产物" % len(listed) if not lost else "有 %d 个产物不在盘上：kw.py template --write" % len(lost))
    else:
        add("skip", "代码模板", "未生成：kw.py template --write")
    # 基础设施清单（可选层）：与 refresh --check 同一条漂移判定，体检不能只查别的层不查它
    if (Path(root) / INFRA_NAME).is_file():
        try:
            drifted = infra_drifted(root, code_files(), loaded_cfg)
        except (KwError, OSError) as e:      # 代码全集列不出（git 出错、大仓库超时）：这一项没查，照实说，别的项照查
            add("warn", "基础设施清单", "列不出代码全集，这项没查：%s" % e)
        else:
            add("warn" if drifted else "ok", "基础设施清单",
                "落后于当前代码或补注（也可能是 infra.json / infra.md 读不了、不是 UTF-8）：kw.py infra --write" if drifted else "与当前代码一致")
    else:
        add("skip", "基础设施清单", "未生成（可选）：需要公共工具 / 公共库复用清单时 kw.py infra --write")
    # 生成物是旧版引擎写的（版本号对不上）：各层的规则可能变了，重生成一遍才对得上当前引擎
    stale_gen = []
    for label, path, fix in (("入口索引", entries, "kw.py entries --write、pages --write"),
                             ("代码模板", mf, "kw.py template --write")):
        if not path.is_file():
            continue
        ver = written_by(path)
        if ver and ver != KW_VERSION:
            stale_gen.append("%s是 kw %s 写的：%s" % (label, ver, fix))
    if stale_gen:
        add("warn", "引擎版本", "当前引擎是 kw %s；%s" %
            (KW_VERSION, "；".join(stale_gen)))
    try:
        cards = cards_summary(root, groups, ws_hint)
    except KwError as e:
        add("fail", "知识卡片", str(e))
    else:
        if cards is None:
            add("skip", "知识卡片",
                "还没登记功能：kw.py cards 看默认提议；功能怎么切要用户点了头（引导流程的确认点 ③）再 --write 落盘")
        else:
            total, counts, uncovered, wrong, unfilled, missing, old, untagged = cards
            todo = ["%s %d" % (LABEL[k], counts[k]) for k in LABEL if k not in (
                "fresh", "missing") and counts.get(k)]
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
            if old:                                         # 加节之前写的老卡：新鲜，只缺后加的节——不拦，与缺卡同类提醒
                state += "；老骨架 %d 张：缺%s，不拦，改到哪张补哪张" % (old, ADDED)
            if untagged:                                    # 加 tags 之前盖的戳：新鲜，只缺开头一行标签——同样只提醒
                state += "；缺标签 %d 张：不拦，改到哪张补哪张" % untagged
            add("warn" if todo or missing or old or untagged else "ok", "知识卡片", state)
            behind = index_stale(root, ws_obj)              # 索引落后于盘上的卡：提醒（体检只在 FAIL 时才非零），--write 一次重写；与 cards_summary 用同一份工作区

            add("warn" if behind else "ok", "卡片索引", "" if not behind else
                "落后于盘上的卡（卡片手挪、手删、改了开头的标签没跑 --write，或索引被手改）：kw.py cards --write")
    if (Path(root) / CARDS_DIR).is_dir():      # 读不了的子目录：里面的卡进不了索引与孤儿检查，不能与「没有卡」分不开
        card_denied = []
        walk_tree(Path(root) / CARDS_DIR, on_denied=lambda rel: card_denied.append(rel))
        if card_denied:
            add("warn", "卡片目录读不了", "%s：里面的卡没进索引与孤儿检查，修好权限再 kw.py cards --write"
                % "、".join(sorted(card_denied)[:3]))
    if (Path(root) / LEDGER_NAME).is_file():
        try:
            rres = evaluate_rules(root, ws=ws_obj, graph=graph, open_index=False)
        except KwError as e:
            add("fail", "治理规则", str(e))
        else:
            rs = rres["summary"]
            if not rres["has_baseline"] and rs["total"]:
                add("warn", "治理规则", "%d 条发现（还没冻基线：kw.py rules --freeze --write）" % rs["total"])
            elif rs["new"]:
                add("warn", "治理规则", "新增 %d 条违规（基线内 %d 条）：kw.py rules 看明细" % (rs["new"], rs["known"]))
            else:
                add("ok", "治理规则", "全部通过" if not rs["known"] else "0 条新增（基线内 %d 条）" % rs["known"])
    pages, info = openwiki_stale(root)
    if info["exists"]:
        status = info["last"].get("status") or ""      # 值是 null（半截写盘）与没这个键同样当「未知」，不打出字面的 None
        add("ok" if status not in ("interrupted", "failed") else "warn", "OpenWiki",
            "上次状态 %s" % (status or "未知") if status not in ("interrupted", "failed") else "上次运行是 %s：需要重跑更新" % status)
        state = [] if not info["stale"] else ["%d / %d 条证据已变：%d 页要重写" %
                                              (info["stale"], info["evidence"], sum(1 for p in pages if p["stale"]))]
        if info.get("unsupported"):
            state.append("%d 条证据没比对（指纹格式不认识，或指向不允许的路径）" % info["unsupported"])
        if info.get("bad_claims"):
            state.append("%d 处 claims 读不了或形状坏了（没比对）" % len(info["bad_claims"]))
        if info.get("missing_claims"):
            state.append("%d 页缺少 claims 文件（没比对）" % len(info["missing_claims"]))
        if info.get("lost_pages"):
            state.append("%d 页的页面文件不在了（claims 还在）" % len(info["lost_pages"]))
        add("ok" if not state else "warn", "叙事层证据",
            "没有过期页" if not state else "、".join(state))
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
                add("fail", "%s 读不了" %
                    p.name, "%s；render 也会因此停下，先修好它再 kw.py render --write" % e)
    if ".gitignore" not in unreadable and cfg.exists():      # 没配置时 render 根本跑不了（它会报缺配置）：别开一张走不通的药方
        gi = [gitignored(root, e) for e in (".codegraph/", "graphify-out/")]
        add("ok" if all(gi) else "warn", ".gitignore", "" if all(gi)
            else "缺 .codegraph/ 或 graphify-out/：kw.py render --write")
    ag = texts.get("AGENTS.md", "")
    pos = -1
    if not (Path(root) / "AGENTS.md").exists() or "AGENTS.md" in texts:
        pos = unfenced_find(ag, AGENTS_START)
        # 与 render 同一条判定：有 start、后面没 end，render 会拒绝写入；标记只认围栏外的（围栏里的是示例）
        if pos >= 0 and unfenced_find(ag, AGENTS_END, pos + len(AGENTS_START)) < 0:
            add("fail", "AGENTS.md 路由块",
                "有 start 却没有 end 标记（被手改坏了）：render 会拒绝写入，先手工补上 end 标记")
        elif pos < 0:
            if open_fence(ag):              # 与 render 同一条判定：文件尾还开着围栏，真块被它吞了，render 拒绝写入——别开「缺路由块」这张兑现不了的药方
                add("fail", "AGENTS.md 路由块",
                    "文件尾还开着一个围栏（上方的 ``` 或 ~~~ 没闭合），认不出路由块的标记：render 会拒绝写入，先补上闭合的围栏")
            else:
                add("warn" if cfg.exists() else "skip", "AGENTS.md 路由块",
                    "缺 knowledge-wiki 路由块：kw.py render --write" if cfg.exists() else "还没配置（先 kw.py stack --write），接线以后再查")
        else:
            end = unfenced_find(ag, AGENTS_END, pos)
            if unfenced_find(ag, AGENTS_START, end + len(AGENTS_END)) >= 0:
                # 两段完整路由块（分支合并把两份接线拼到一起）：render 只换第一段、第二段一直活着——与坏标记同罪
                add("fail", "AGENTS.md 路由块",
                    "还有第二处 start 标记（两段路由块拼在一起）：render 会拒绝写入，先手工删掉旧的那段")
            else:
                # 光有标记不够：合并过 knowledge-card 的旧仓库块里还路由到已删除的技能，标记齐全也照样 ok 就骗人了
                # 行尾先统一再比：CRLF 的 AGENTS.md 里块是 render 按 CRLF 写的，模板读出来是 LF——不统一的话永远「不一致」，render --write 又修不掉
                cur = to_lf(ag[pos:end + len(AGENTS_END)])
                try:
                    want = to_lf(agents_block(
                        root, load_config(root) if cfg.exists() else {}))
                except KwError:
                    want = None                      # 模板/配置读不了：这条留给别的检查项报，这里不说瞎话
                add("ok" if want is None or cur.strip() == want.strip() else "warn", "AGENTS.md 路由块",
                    "" if want is None or cur.strip() == want.strip()
                    else "路由块内容与当前版本的模板不一致（技能升级过或手改过，可能还路由到旧入口）：kw.py render --write")
    # 接线悬空：路由块自己没毛病，它指向的层却不在（删过 knowledge/ 或 openwiki/ 的半成品仓库）——
    # 新会话照着 AGENTS.md 走会被指到空处，别的检查项只说得出「缺入口索引」，说不出这件事
    # openwiki/ 分两种：目录整个没了——render 写路由块时一定写出 openwiki/INSTRUCTIONS.md，所以这是之后被删的，看路由块就知道
    # （只认 OpenWiki 自己的块来作证的话，手粘的路由块、OpenWiki 改了标记写法，这一半永远不响）；
    # 目录还在却一页都没有——引导流程走到接线、还没 init 时也是这样，不算悬空，要 OpenWiki 写进 AGENTS.md 的块来作证
    ow_gone = pos >= 0 and (not (Path(root) / "openwiki").is_dir()
                            or ("<!-- OPENWIKI:START -->" in ag and not info["exists"]))
    gone = ((["入口索引 %s" % ENTRIES_NAME] if pos >= 0 and not entries.exists() else [])
            + (["openwiki/"] if ow_gone else []))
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
        add("warn", "CLAUDE.md 指针",
            "没有 CLAUDE.md：Claude Code 不会加载 AGENTS.md 的路由块——kw.py render --write --claude-md 建一个")
    mcp = Path(root) / ".mcp.json"
    wired = False
    if mcp.exists():
        try:
            doc = json.loads(mcp.read_text(encoding="utf-8-sig"))
            wired = isinstance(doc, dict) and isinstance(
                doc.get("mcpServers"), dict) and "codegraph" in doc["mcpServers"]
        except (OSError, ValueError):             # 读不了或 JSON 坏了：当作没接。这一行是 skip，不值得为它拦下整份体检
            pass
    add("ok" if wired else "skip", "项目 MCP（codegraph）",
        "" if wired else ".mcp.json 里没有 codegraph：新会话里若看不到 codegraph_explore 再加")
    findings = check_links(root, ["openwiki", "knowledge"], moves=page_moves(root))
    hard = [f for f in findings if f["kind"]
            in ("root-absolute", "missing-target", "outside-root")]
    unreadable = [f for f in findings if f["kind"] == "unreadable-dir"]
    anchors = [f for f in findings if f["kind"] == "missing-anchor"]
    add("fail" if hard else ("warn" if unreadable or anchors else "ok"), "链接检查",
        "" if not findings else "%d 处问题（根绝对路径 / 目标不存在 %d 处，锚点对不上 %d 处，读不了的目录 %d 处）"
        % (len(findings), len(hard), len(findings) - len(hard) - len(unreadable), len(unreadable)))
    return rows, findings


def cmd_doctor(args):
    at = Path(args.repo).resolve()
    root = repo_root(at)
    rows, findings = doctor(root, preflight=args.preflight, at=at, ws_hint=getattr(args, "workspace", None))
    if args.json:
        sys.stdout.write(stable_json({"rows": rows, "links": findings}))
        return 1 if any(r[0] == "fail" for r in rows) else 0
    # 名称列按显示宽度对齐（中日韩字符算 2——按字符数补位的话带中文的行会短一截），列宽跟最长的一行走，长名称不再顶破
    out, width = [], max([22] + [_width(name) for _, name, _ in rows])
    for st, name, detail in rows:
        out.append("  [%s] %s %s" % (
            {"ok": " ok ", "warn": "warn", "fail": "FAIL", "skip": " -- "}[st], pad(name, width), detail))
    for f in findings[:40]:
        out.append("    %s:%d  %s  （%s）" %
                   (f["file"], f["line"], f["url"], f["hint"]))
    if len(findings) > 40:
        out.append("    … 另 %d 处" % (len(findings) - 40))
    bad = sum(1 for r in rows if r[0] == "fail")
    warn = sum(1 for r in rows if r[0] == "warn")
    out.append("体检：%d 项失败，%d 项提醒。" % (bad, warn))
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if bad else 0
