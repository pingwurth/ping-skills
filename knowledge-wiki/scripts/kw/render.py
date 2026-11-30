"""接线文件：AGENTS 路由块、CLAUDE.md 指针、.gitignore、OpenWiki 说明、走查索引。默认只出 diff。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from .stacks import load_registry
from .util import (AGENTS_END, AGENTS_START, DEFAULT_IGNORE, ENTRIES_NAME, KW_HOME, KwError, agents_pointer, bare_line,
    cr_to_lf, detect_host, entry_groups, eol_of, gitignored, lang_of, load_config, matches, module_of, read_exact, read_text,
    repo_files, write_if_changed,)


MAKE_BLOCK_START = "# knowledge-wiki:start"


MAKE_BLOCK_END = "# knowledge-wiki:end"


def _kw_make_ref():
    """Makefile 里 kw.py 的写法。Makefile 是要提交的文件：技能装在家目录下就写 $(HOME)/…，别的机器、别的用户名也能用；
    装在家目录之外只能写绝对路径。"""
    kw = KW_HOME / "scripts" / "kw.py"
    try:
        return "$(HOME)/" + kw.relative_to(Path.home()).as_posix()
    except (RuntimeError, ValueError):          # 认不出家目录，或技能不在家目录下
        return kw.as_posix()


MAKE_BLOCK = "\n".join([
    MAKE_BLOCK_START,
    "KW ?= %s" % _kw_make_ref(),
    ".PHONY: wiki-doctor wiki-entries wiki-pages wiki-cards wiki-template wiki-stale",
    "wiki-doctor:",
    "\tpython3 $(KW) doctor --repo .",
    "wiki-entries:",
    "\tpython3 $(KW) entries --repo . --write",
    "wiki-pages:",
    "\tpython3 $(KW) pages --repo . --write",
    "wiki-cards:",
    "\tpython3 $(KW) cards --repo . --write",
    "wiki-template:",
    "\tpython3 $(KW) template --repo . --write",
    "wiki-stale:",
    "\tpython3 $(KW) stale --repo .",
    MAKE_BLOCK_END,
    "",
])


CLAUDE_MARK = "<!-- knowledge-wiki:claude -->"


def _template(name):
    p = KW_HOME / "templates" / name
    if not p.exists():
        raise KwError("缺模板 %s（技能目录不完整）" % p)
    return p.read_text(encoding="utf-8")


def _fill(text, vars_):
    def sub(m):
        return str(vars_.get(m.group(1), ""))
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", sub, text)


def _replace_block(text, start, end, block):
    """把 start..end 标记块换成 block，新块沿用文件原本的行尾。有 start 却找不到它后面的 end，是标记被手改坏了：不猜，报错。"""
    i, eol = text.find(start), eol_of(text)
    if i < 0:
        return text.rstrip("\r\n") + eol * 2 + block.replace("\n", eol) if text.strip() else block
    j = text.find(end, i + len(start))        # 只认 start 之后的 end：上方文档里引用了标记原文不算
    if j < 0:
        raise KwError("接线文件里 %s 之后找不到 %s：标记被手改坏了，补上 end 标记（或删掉那半截旧块）再重跑" % (start, end))
    return text[:i] + block.rstrip("\n").replace("\n", eol) + text[j + len(end):]


IGNORE_HEAD = "# knowledge-wiki 生成：这些路径不读、不写进 wiki"

# kw 生成的两个文件。它们的抬头还在，就仍然归 kw：跟着 wiki.json 与入口索引重生成——
# 否则改了忽略项之后新忽略项永远传不到 OpenWiki（.openwikiignore 是它唯一的忽略清单）。
OWNED = (".openwikiignore", "openwiki/INSTRUCTIONS.md")

# render 会写的仓库根接线文件。stale 把它们当自己的产物排除：引导流程里 render --write 之后、提交之前，它们必然是「改过的」
WIRED = ("AGENTS.md", "CLAUDE.md", ".gitignore", "Makefile")

# kw 的确定性生成物与配置：不是叙事页的证据源，OpenWiki 不读，默认写进 .openwikiignore。不写的话 OpenWiki 每次更新都把
# 上千页生成物当成「上次更新之后改过的路径」，进 planning、把所有页挂进更新窗口——wiki 产物没提交的仓库里永远不返回 noop。
# 卡片与问题清单不在这里：那是 agent 写的知识，叙事页要指向它们
OPENWIKI_IGNORE = ("knowledge/entries/**", "knowledge/template/**", "knowledge/README.md", "knowledge/wiki.json",
                   "knowledge/cards.json", "knowledge/cards/evidence.json", "knowledge/cards/缺卡清单.md")


def kw_owned(path, head):
    """生成物还在不在 kw 手里：存在，且第一行仍是 kw 写下的抬头。用户改了抬头就归用户，不再覆盖。
    只读第一行、宽松解码：存成了别的编码、读不出抬头（或读不了），也当作用户的——这类文件 render 不去动，更不该被它拦住。"""
    try:
        with open(str(path), "rb") as fh:
            first = fh.readline(4096)
    except OSError:
        return False
    return first.decode("utf-8", "replace").strip() == head


def agents_block(root, cfg):
    """当前版本的 AGENTS.md 路由块全文（带标记）：render 写的是它，体检比对的也是它。"""
    host = cfg.get("host") or detect_host(root)
    auto = ("托管在 GitHub：可以接 OpenWiki 官方的 GitHub Actions 工作流自动更新；本地仍以 `--refresh` 为准。"
            if host == "github" else "托管不在 GitHub（%s）：没有官方 CI 可接，保鲜只在本地跑。" % host)
    return _fill(_template("agents-block.md"), {"automation": auto})


def topic_lines(counts):
    """OpenWiki 说明里的候选主题行：入口多的在前；根模块显示成「（仓库根）」而不是一个孤零零的点；
    manual 不是栈，是用户点名的入口合成的，写成「手工登记的入口」。"""
    return ["- %s · %s：%d 个入口" % ("手工登记的入口" if st == "manual" else st, "（仓库根）" if m == "." else m, n)
            for (st, m), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def code_areas(files, cfg):
    """按 ignore_globs 过滤后还有代码文件的模块路径。
    wiki.json 的 modules 是 stack --write 那一刻的快照：照抄会把已忽略的脚手架、没代码的配置包也列进
    OpenWiki 的目标里（openwiki_begin 原样读它）。
    代码文件 = 模板层认的语言（lang_of），或扩展名在仓库所用栈的 entry_exts 里：只有迁移、proto 的模块也有入口、
    也进候选主题行（topic_lines 读的是入口索引），不能光从这一行掉出去。"""
    exts = {x.lower() for st in load_registry(cfg.get("stacks", [])) for x in st.get("entry_exts", [])}
    mods = [(m.get("path", ".") if isinstance(m, dict) else str(m)) for m in cfg.get("modules", [])] or ["."]
    ignore = list(cfg.get("ignore_globs", [])) + DEFAULT_IGNORE
    out = []
    for p in mods:
        pre = "" if p in (".", "") else p.rstrip("/") + "/"
        if any((lang_of(f) or "." + f.rsplit(".", 1)[-1].lower() in exts) and not matches(f, ignore)
               and (not pre or f.startswith(pre)) for f in files):
            out.append(p)
    return out



def _modules_line(files, cfg):
    """模块一行：按一级目录归并（几十个 starter 各占一项的话这一行几百个字符）+ 共几个。
    code_areas 只看有代码文件的模块：栈快照里那些空壳、生成物不进来。"""
    areas = [p for p in code_areas(files, cfg) if p not in (".", "")]
    if not areas:
        return "（单模块仓库）"
    tops = {}
    for a in areas:
        top = a.split("/", 1)[0]
        tops.setdefault(top, 0)
        tops[top] += 1
    shown = "、".join("%s（%d 个模块）" % (k, n) if n > 1 else k for k, n in sorted(tops.items()))
    return "%s；共 %d 个模块" % (shown, len(areas))


def _stack_ignores(cfg):
    """仓库自己加的忽略项（栈自带的、用户手加的）：默认忽略项（`**/*.pb.go` 这些）与本仓库无关，
    逐条写进说明只是噪声。本地索引目录照写——OpenWiki 不看 .gitignore，只认这一份清单。"""
    from .stacks import LOCAL_INDEX_DIRS
    return sorted(g for g in cfg.get("ignore_globs", [])
                  if isinstance(g, str) and g not in DEFAULT_IGNORE
                  and not any(g.startswith(d + "/") for d in LOCAL_INDEX_DIRS))

def plan_render(root, files, cfg, claude_md=False):
    """→ [(相对路径, 新内容或 None)]。不写盘。None 表示这个文件不归我们动。"""
    host = cfg.get("host") or detect_host(root)
    files = files or repo_files(root)[0]        # doctor 只传配置进来：模块清单要看仓库里真实的代码
    reg = {s["id"]: s for s in load_registry(cfg.get("stacks", []))}
    entries = Path(root) / ENTRIES_NAME
    groups = entry_groups(root) if entries.exists() else []
    plan = []

    def put(rel, new):
        plan.append((rel, new))

    def own_or_create(rel, head, new):    # 抬头还是 kw 写的就重生成；用户改了抬头（None）就不动
        p = Path(root) / rel
        put(rel, None if (p.exists() and not kw_owned(p, head)) else new)

    agents = Path(root) / "AGENTS.md"
    old = read_exact(agents) if agents.exists() else ""
    put("AGENTS.md", _replace_block(old, AGENTS_START, AGENTS_END, agents_block(root, cfg)))
    cm = Path(root) / "CLAUDE.md"
    if cm.exists():
        text = read_exact(cm)
        if not agents_pointer(text):          # 只认 `@AGENTS.md` 独占一行、且不在围栏里（体检查的也是它）
            eol = eol_of(text)
            at = bare_line(text, CLAUDE_MARK)
            if at >= 0:                      # 那一节还在、只是指针行没了：把这一行补回标记后面，不再追加一节
                ls = cr_to_lf(text).split("\n")
                ls.insert(at + 1, "@AGENTS.md" + ("\r" if ls[at].endswith("\r") else ""))
                put("CLAUDE.md", "\n".join(ls))
            else:                            # 没有标记，或标记只在围栏里当示例：在文末追加一节，指针不能落进围栏
                put("CLAUDE.md", text.rstrip("\r\n") + eol * 2 + eol.join(["## 知识库入口", "", CLAUDE_MARK, "@AGENTS.md", ""]))
    elif claude_md:                          # 冷启动的仓库没有 CLAUDE.md：Claude Code 不会加载 AGENTS.md 的路由块
        put("CLAUDE.md", "\n".join(["## 知识库入口", "", CLAUDE_MARK, "@AGENTS.md", ""]))
    miss = [e for e in (".codegraph/", "graphify-out/") if not gitignored(root, e)]
    if miss:
        gi = Path(root) / ".gitignore"
        gtext = read_exact(gi) if gi.exists() else ""
        eol = eol_of(gtext)
        put(".gitignore", gtext.rstrip("\r\n") + (eol if gtext.strip() else "")
            + eol.join(["", "# knowledge-wiki：本地索引"] + miss + [""]))

    counts = {}
    for g in groups:
        k = (g["stack"], g["module"])
        counts[k] = counts.get(k, 0) + len(g["entries"])
    topics = topic_lines(counts)
    # AGENTS.md 是这次 render 一定写出来的：按「写完之后」算。按盘上有没有算的话，首次接线写出的 OpenWiki 说明
    # 自己就落后于配置——体检提醒重跑，第二遍 render 还要改它（同样输入两遍字节不同）
    pit = ["根目录 %s 里的约定与坑" % name for name in ("CLAUDE.md", "AGENTS.md")
           if name == "AGENTS.md" or (Path(root) / name).exists()]
    instructions = _fill(_template("openwiki-INSTRUCTIONS.md"), {
        "language": cfg.get("language", "zh-CN"),
        "stacks": "、".join("%s（%s）" % (x, reg[x]["display"]) if x in reg else x for x in cfg.get("stacks", [])),
        "modules": _modules_line(files, cfg),
        "ignored": "、".join("`%s`" % g for g in _stack_ignores(cfg)) or "（无）",
        "pitfalls": "、".join(pit) or "（暂无，写第一篇走查时补）",
        "topics": "\n".join(topics) or "（先跑 kw.py entries --write）",
    })
    own_or_create("openwiki/INSTRUCTIONS.md", instructions.split("\n", 1)[0], instructions)
    own_or_create(".openwikiignore", IGNORE_HEAD, IGNORE_HEAD + "\n"
                  + "\n".join(sorted(set(cfg.get("ignore_globs", [])) | set(OPENWIKI_IGNORE))) + "\n")
    walk = []
    kdir = Path(root) / "knowledge"
    for p_ in sorted(kdir.glob("*.md")) if kdir.is_dir() else []:
        if p_.name == "README.md":
            continue
        head = read_text(p_).split("\n")[:12]
        what = next((re.sub(r"^>\s*\*\*是什么\*\*[:：]\s*", "", l).strip() for l in head if "**是什么**" in l), "")
        co = next((re.sub(r"^>\s*\*\*交付坐标\*\*[:：]\s*", "", l).strip("` ") for l in head if "**交付坐标**" in l), "")
        walk.append("| [%s](%s) | %s | %s |" % (p_.name, p_.name, what or "—", co or "—"))
    put("knowledge/README.md", _fill(_template("knowledge-README.md"),
                                     {"walkthroughs": "\n".join(walk) or "| （还没有） | | |"}))
    return plan


def cmd_render(args):
    import difflib
    root = Path(args.repo).resolve()
    files, root = repo_files(root)
    cfg = load_config(root)
    plan = plan_render(root, files, cfg, claude_md=args.claude_md)
    if args.makefile:
        mk = Path(root) / "Makefile"
        if not mk.exists():
            raise KwError("没有 Makefile，无处加目标")
        old = read_exact(mk)
        plan.append(("Makefile", _replace_block(old, MAKE_BLOCK_START, MAKE_BLOCK_END, MAKE_BLOCK)))
    out, n_new, n_chg, n_same, n_user = [], 0, 0, 0, 0
    for rel, new in plan:
        p = Path(root) / rel
        if new is None:                      # 归用户维护的文件：不去读（它是什么编码都不该拦住接线），如实说没动
            n_user += 1
            continue
        # kw 的生成物按字节比、宽松解码：它们的抬头还在 kw 手里，读不出编码也该被重生成
        old = ((p.read_bytes().decode("utf-8", "replace") if p.exists() else "") if rel in OWNED
               else (read_exact(p) if p.exists() else ""))
        if new == old:
            n_same += 1
            continue
        created = not p.exists()
        n_new += 1 if created else 0
        n_chg += 0 if created else 1
        out.append("%s %s" % ("新增" if created else "修改", rel))
        if not args.write:
            diff = list(difflib.unified_diff(old.replace("\r\n", "\n").split("\n"),
                                             new.replace("\r\n", "\n").split("\n"), lineterm="", n=1))
            for line in diff[2:202]:
                out.append("    " + line.replace("\t", "    <TAB>"))
            if len(diff) > 202:
                out.append("    … 另 %d 行" % (len(diff) - 202))
    untouched = "归用户维护、没动 %d 个。" % n_user if n_user else ""
    if args.write:
        for rel, new in plan:
            if new is not None:
                write_if_changed(Path(root) / rel, new)
        out.append("已写入：新增 %d，修改 %d，未变 %d。%s" % (n_new, n_chg, n_same, untouched))
    else:
        out.append("（未写文件；确认后加 --write。要加 Makefile 目标再加 --makefile。未变 %d 个。）%s" % (n_same, untouched))
    sys.stdout.write("\n".join(out) + "\n")
    return 0
