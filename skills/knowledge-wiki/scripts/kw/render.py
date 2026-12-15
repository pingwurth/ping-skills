"""接线文件：AGENTS 路由块、CLAUDE.md 指针、.gitignore、OpenWiki 说明、走查索引。默认只出 diff。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from .stacks import LOCAL_INDEX_DIRS, load_registry
from .util import (AGENTS_END, AGENTS_START, DEFAULT_IGNORE, ENTRIES_NAME, KW_HOME, KwError, agents_pointer, bare_line,
    cr_to_lf, detect_host, entry_groups, eol_of, fence_closer, fence_state, gitignored, lang_of, load_config, matches, md_path,
    module_of, open_fence, read_exact, repo_files, to_lf, write_if_changed,)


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
    'KW ?= "%s"' % _kw_make_ref(),       # 值带引号：技能装在带空格的路径下，$(KW) 展开后 shell 拿到的是带引号的路径
    ".PHONY: wiki-doctor wiki-check wiki-refresh wiki-entries wiki-pages wiki-cards wiki-ledger wiki-rules wiki-template wiki-stale",
    "wiki-doctor:",
    "\tpython3 $(KW) doctor --repo .",
    "wiki-check:",
    "\tpython3 $(KW) refresh --repo . --check",
    "wiki-refresh:",
    "\tpython3 $(KW) refresh --repo . --sync --write",
    "wiki-entries:",
    "\tpython3 $(KW) entries --repo . --write",
    "wiki-pages:",
    "\tpython3 $(KW) pages --repo . --write",
    "wiki-cards:",
    "\tpython3 $(KW) cards --repo . --write",
    "wiki-ledger:",
    "\tpython3 $(KW) ledger --repo . --write",
    "wiki-rules:",
    "\tpython3 $(KW) rules --repo .",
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
        if m.group(1) not in vars_:           # 模板加了占位符、代码没配值：当场点名，别静默替换成空串——残缺行过任何闸都不响
            raise KwError("模板里有未登记的占位符 {{%s}}：模板与代码谁改了都对不上，查 render.py 的填值字典" % m.group(1))
        return str(vars_[m.group(1)])
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", sub, text)


def unfenced_find(text, want, after=0):
    """want 独占一行、且在围栏外的第一次出现（>= after）；没有返回 -1。
    围栏按 fence_state 认——上方文档在代码块里引用标记原文时那只是示例，不能当成接线标记去替换（换它会毁掉用户写的示例、
    把真块写进围栏里）。只认独占一行的：正文里、行内代码里提到标记原文的不算，render 写的标记从来都是独占一行。"""
    fence, off = 0, 0
    for ln in cr_to_lf(text).split("\n"):     # cr_to_lf 逐字符替换，行内偏移与原文本一一对应
        fence, tog = fence_state(fence, ln)
        if not fence and not tog and off >= after and ln.strip() == want:
            return off + len(ln) - len(ln.lstrip())
        off += len(ln) + 1
    return -1


def _eol(text):
    """追加/替换用的行尾：纯 CR 的老文件保 CR——eol_of 对纯 CR 给 LF，会把追加段混成 LF。"""
    return "\r" if ("\r" in text and "\n" not in text) else eol_of(text)


def _replace_block(text, start, end, block):
    """把 start..end 标记块换成 block，新块沿用文件原本的行尾；标记只认围栏外、独占一行的（unfenced_find）。
    有 start 却找不到它后面的 end，是标记被手改坏了：不猜，报错。"""
    eol = _eol(text)
    i = unfenced_find(text, start)
    if i < 0:
        if open_fence(text):
            # 文件尾还开着一个围栏：真块多半被它吞了（标记认不出来），这时追加的第二段也落进围栏——
            # 不猜，报错。照旧追加的话每跑一遍多一整段，越跑越长
            raise KwError("接线文件里还有没闭合的围栏，认不出 %s 在哪：先补上闭合的围栏再重跑" % start)
        return (text.rstrip("\r\n") + eol * 2 + block.replace("\n", eol)) if text.strip() else block
    j = unfenced_find(text, end, i + len(start))     # 只认 start 之后的 end：上方文档里引用了标记原文不算
    if j < 0:
        raise KwError("接线文件里 %s 之后找不到 %s：标记被手改坏了，补上 end 标记（或删掉那半截旧块）再重跑" % (start, end))
    if unfenced_find(text, start, j + len(end)) >= 0:
        raise KwError("接线文件里还有第二处 %s（分支合并把两份接线文件拼到一起时的典型产物）：render 每次只换第一段，"
                      "第二段会一直留着路由到旧内容——先手工删掉旧的那段再重跑" % start)
    return text[:i] + block.rstrip("\n").replace("\n", eol) + text[j + len(end):]


IGNORE_HEAD = "# knowledge-wiki 生成：这些路径不读、不写进 wiki"

# kw 写过的第一行，逐字：盘上文件的第一行与其中任一条全等（BOM、行尾空白不算）才归 kw，跟着 wiki.json 重生成。
# 模板抬头的措辞改了就把新写法加进来、旧写法留着——存量仓库里还是旧抬头的生成物才认得出来（自检核模板第一行在表里；
# plan_render 核新内容的第一行在表里）。不用前缀匹配：用户只在第一行后半补了一句、或自己维护的文件恰好以同一抬头开头，
# 都会被整份覆盖
KW_HEADS = {
    ".openwikiignore": (IGNORE_HEAD,),
    "openwiki/INSTRUCTIONS.md": ("# OpenWiki 说明（knowledge-wiki 生成的定稿；OpenWiki 只读不改）",),
    "knowledge/README.md": ("# knowledge/（索引由 `kw.py render` 生成，勿手改本页）",),
}

# kw 的两个生成物。它们的抬头还在，就仍然归 kw：跟着 wiki.json 与入口索引重生成——
# 否则改了忽略项之后新忽略项永远传不到 OpenWiki（.openwikiignore 是它唯一的忽略清单）。
OWNED = (".openwikiignore", "openwiki/INSTRUCTIONS.md")

# render 会写的仓库根接线文件。stale 把它们当自己的产物排除：引导流程里 render --write 之后、提交之前，它们必然是「改过的」
WIRED = ("AGENTS.md", "CLAUDE.md", ".gitignore", "Makefile")

# kw 的确定性生成物与配置：不是叙事页的证据源，OpenWiki 不读，默认写进 .openwikiignore。不写的话 OpenWiki 每次更新都把
# 上千页生成物当成「上次更新之后改过的路径」，进 planning、把所有页挂进更新窗口——wiki 产物没提交的仓库里永远不返回 noop。
# 卡片与问题清单不在这里：那是 agent 写的知识，叙事页要指向它们。卡片索引与 ledger.md 也不在：它们是知识导航；
# ledger.json 与 rules-baseline.json 是机器可读的正本，叙事页用不上
OPENWIKI_IGNORE = ("knowledge/entries/**", "knowledge/template/**", "knowledge/README.md", "knowledge/wiki.json",
                   "knowledge/cards.json", "knowledge/cards/evidence.json", "knowledge/cards/缺卡清单.md",
                   "knowledge/ledger.json", "knowledge/rules-baseline.json", "knowledge/infra.json")


def kw_owned(path, heads):
    """生成物还在不在 kw 手里：存在，且第一行与 kw 写过的抬头（KW_HEADS 里的任一条）逐字相同——BOM、行尾空白不算。
    第一行是别的（用户改过开头、自己维护的文件、存成了别的编码读不出抬头）就归用户，render 不去动，更不该被它拦住。
    只读第一行：不为看抬头读整个文件。"""
    try:
        with open(str(path), "rb") as fh:
            first = fh.readline(4096)
    except OSError:
        return False
    return first.decode("utf-8-sig", "replace").strip() in heads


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
    # 手写重复的模块（字符串与对象混写同一个）先保序去重：load_config 只验形状不验唯一，不去重的话归并计数翻倍
    mods = list(dict.fromkeys((m.get("path", ".") if isinstance(m, dict) else str(m))
                              for m in cfg.get("modules", []))) or ["."]
    ignore = list(cfg.get("ignore_globs", [])) + DEFAULT_IGNORE
    code = [f for f in files if (lang_of(f) or "." + f.rsplit(".", 1)[-1].lower() in exts) and not matches(f, ignore)]
    out = []
    for p in mods:                       # ignore 过滤与语言判定只算一遍：万文件 × 几十模块时逐模块重跑要贵一个数量级
        pre = "" if p in (".", "") else p.rstrip("/") + "/"
        if not pre or any(f.startswith(pre) for f in code):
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
    return sorted(g for g in cfg.get("ignore_globs", [])
                  if isinstance(g, str) and g not in DEFAULT_IGNORE
                  and not any(g.startswith(d + "/") for d in LOCAL_INDEX_DIRS))

def plan_render(root, files, cfg, claude_md=False, wiring=True):
    """→ [(相对路径, 新内容或 None)]。不写盘。None 表示这个文件不归我们动。
    wiring=False 只算三个生成物（OpenWiki 说明、.openwikiignore、走查目录）：体检只要它们的——AGENTS.md 坏了
    不该把它们的漂移行一起吞掉。"""
    files = files or repo_files(root)[0]        # doctor 只传配置进来：模块清单要看仓库里真实的代码
    reg = {s["id"]: s for s in load_registry(cfg.get("stacks", []))}
    entries = Path(root) / ENTRIES_NAME
    groups = entry_groups(root) if entries.exists() else []
    plan = []

    def put(rel, new):
        plan.append((rel, new))

    def own_or_create(rel, new):      # 第一行还是 kw 写过的那几种才重生成；用户改过开头（None）就不动
        heads = KW_HEADS[rel]
        if new.partition("\n")[0] not in heads:
            # 模板第一行改了却没登记：重生成一次之后它就不在表里、被判成「归用户维护」——当场点名，别静默失管
            raise KwError("%s 模板的第一行没登记在 render.py 的 KW_HEADS 里：抬头改了措辞就把新写法加进去、旧写法留着" % rel)
        p = Path(root) / rel
        put(rel, None if (p.exists() and not kw_owned(p, heads)) else new)

    if wiring:
        agents = Path(root) / "AGENTS.md"
        old = read_exact(agents) if agents.exists() else ""
        put("AGENTS.md", _replace_block(old, AGENTS_START, AGENTS_END, agents_block(root, cfg)))
        cm = Path(root) / "CLAUDE.md"
        if cm.exists():
            text = read_exact(cm)
            if not agents_pointer(text):          # 只认 `@AGENTS.md` 独占一行、且不在围栏里（体检查的也是它）
                eol = _eol(text)
                at = bare_line(text, CLAUDE_MARK)
                if at >= 0:                      # 那一节还在、只是指针行没了：把这一行补回标记后面，不再追加一节
                    sep = "\r" if ("\r" in text and "\n" not in text) else "\n"    # 纯 CR 的老文件保原行尾，不整份重排成 LF
                    ls = text.split(sep)
                    ls.insert(at + 1, "@AGENTS.md" + ("\r" if sep == "\n" and ls[at].endswith("\r") else ""))
                    put("CLAUDE.md", sep.join(ls))
                else:                            # 没有标记，或标记只在围栏里当示例：在文末追加一节，指针不能落进围栏
                    fence = open_fence(text)
                    closer = (eol + fence_closer(fence)) if fence else ""
                    # 文件尾还在未闭合的围栏里时先补一行闭合：否则追加的一节整个落进围栏——标记与指针都「不算数」，
                    # 每跑一遍 render 再追加一节，无界增长
                    put("CLAUDE.md", text.rstrip("\r\n") + closer + eol * 2
                        + eol.join(["## 知识库入口", "", CLAUDE_MARK, "@AGENTS.md", ""]))
        elif claude_md:                          # 冷启动的仓库没有 CLAUDE.md：Claude Code 不会加载 AGENTS.md 的路由块
            put("CLAUDE.md", "\n".join(["## 知识库入口", "", CLAUDE_MARK, "@AGENTS.md", ""]))
        miss = [e for e in (".codegraph/", "graphify-out/") if not gitignored(root, e)]
        if miss:
            gi = Path(root) / ".gitignore"
            gtext = read_exact(gi) if gi.exists() else ""
            eol = _eol(gtext)
            head = "# knowledge-wiki：本地索引"
            have = any(l.strip() == head for l in gtext.split("\n"))
            put(".gitignore", gtext.rstrip("\r\n") + (eol if gtext.strip() else "")
                + eol.join((["", head] if not have else []) + miss + [""]))   # 已有注释头（上次只补了一半）就只补缺的条目，不写第二个头

    counts = {}
    for g in groups:
        k = (g["stack"], g["module"])
        counts[k] = counts.get(k, 0) + len(g["entries"])
    topics = topic_lines(counts)
    # AGENTS.md 是这次 render 一定写出来的、CLAUDE.md 在 --claude-md 下也是：坑清单按「写完之后」算。按盘上有没有算的话，
    # 首次接线写出的 OpenWiki 说明自己就落后于配置——体检提醒重跑，第二遍 render 还要改它（同样输入两遍字节不同）
    pit = ["根目录 %s 里的约定与坑" % name for name in ("CLAUDE.md", "AGENTS.md")
           if name == "AGENTS.md" or claude_md or (Path(root) / name).exists()]
    instructions = _fill(_template("openwiki-INSTRUCTIONS.md"), {
        "language": cfg.get("language") or "zh-CN",     # 写成 null 时 cfg.get 的默认值不生效，str(None) 会把字面量 None 写进说明
        "stacks": "、".join("%s（%s）" % (x, reg[x]["display"]) if x in reg else x for x in cfg.get("stacks", [])),
        "modules": _modules_line(files, cfg),
        "ignored": "、".join("`%s`" % g for g in _stack_ignores(cfg)) or "（无）",
        "pitfalls": "、".join(pit) or "（暂无，写第一篇走查时补）",
        "topics": "\n".join(topics) or "（先跑 kw.py entries --write）",
    })
    own_or_create("openwiki/INSTRUCTIONS.md", instructions)
    own_or_create(".openwikiignore", IGNORE_HEAD + "\n"
                  + "\n".join(sorted(set(cfg.get("ignore_globs", [])) | set(OPENWIKI_IGNORE))) + "\n")
    def _field(head, label, keep=""):
        """走查页开头引用块里的「**是什么**：值」：成员判断与剥前缀用同一条正则——写成列表（> - **是什么**：…）、
        或行文里提到标记，都不该把整行原文放进表格单元。"""
        for l in head:
            m = re.match(r"^>\s*(?:[-*]\s+)?\*\*%s\*\*[:：]\s*(.*)$" % label, l)
            if m:
                return m.group(1).strip(keep) if keep else m.group(1).strip()
        return ""

    def _cell(s):
        return s.replace("|", "\\|") or "—"        # 单元格里裸 | 会把四列表格撑成五列

    walk = []
    kdir = Path(root) / "knowledge"
    for p_ in sorted(kdir.glob("*.md")) if kdir.is_dir() else []:
        if p_.name in ("README.md", "ledger.md", "infra.md", "infra-notes.md") or p_.name.startswith("."):
            # 生成的页不是走查；infra.md 是生成物、infra-notes.md 是基础设施补注，都不是实现走查。
            # pathlib 的 glob 不跳点号开头文件，隐藏草稿不进目录
            continue
        try:                              # 只为抬头读前 64KB：读不了的走查页点名跳过，不在目录里静默退化成「— | —」
            with open(str(p_), "rb") as fh:
                # 行尾先统一：CRLF 存的走查页，引用块里的值会带着行尾的回车进单元格（`strip("` ")` 剥不掉它，表格行就此断开）
                head = to_lf(fh.read(65536).decode("utf-8", "replace")).split("\n")[:12]
        except OSError as e:
            sys.stderr.write("kw: 走查页 %s 读不了（%s）：README 目录里跳过它，修好后再跑 kw.py render --write\n" % (p_.name, e))
            continue
        walk.append("| [%s](%s) | %s | %s |" % (_cell(p_.name), md_path(p_.name),          # 链接在空格/括号处断掉
                                                _cell(_field(head, "是什么")), _cell(_field(head, "交付坐标", "` "))))
    readme = _fill(_template("knowledge-README.md"), {"walkthroughs": "\n".join(walk) or "| （还没有） | | |"})
    own_or_create("knowledge/README.md", readme)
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
        # kw 的生成物按字节比、宽松解码：它们的抬头还在 kw 手里，读不出编码也该被重生成——严格读会让
        # 「render --write」这张药方自己走不通；但权限错误或同名目录仍要转成 KwError 不裸栈
        if rel in OWNED or rel == "knowledge/README.md":
            try:
                old = p.read_bytes().decode("utf-8", "replace") if p.exists() else ""
            except OSError as e:
                raise KwError("%s 读不了（%s）" % (p, e))
        else:
            old = read_exact(p) if p.exists() else ""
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
                    # 写不了由它抛 KwError（一句话、退出码 3），不裸抛 PermissionError 栈
        out.append("已写入：新增 %d，修改 %d，未变 %d。%s" % (n_new, n_chg, n_same, untouched))
    else:
        out.append("（未写文件；确认后加 --write。%s未变 %d 个。）%s"
                   % ("要加 Makefile 目标再加 --makefile。" if not args.makefile else "", n_same, untouched))
    sys.stdout.write("\n".join(out) + "\n")
    return 0
