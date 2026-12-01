"""代码模板的组装：模块 × 角色各一份——挑代表文件，调 skeleton 把每种声明最多登记 TOP_N 条（占位符写法），
拼上同类的共识与变体，写 README 的几份报告。补注只读 NOTES.md 的生效区。"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter

from .codegraph import decorates_of
from .roles import (assign_roles, display_width, load_roles, pick_representative, rel_path,
    role_facts, stack_exts,)
from .skeleton import CATEGORIES, LEGEND, TOP_N, comment_prefix, file_decls, parse_notes, role_decls
from .stacks import open_context
from .util import (DEFAULT_IGNORE, ENTRIES_NAME, IndexUnavailable, KW_VERSION, KwError, NOTES_NAME, TEMPLATE_DIR,
    entry_groups, file_lines, lang_of, matches, md_path, read_exact, stable_json, write_if_changed,)


SKEL_SUFFIX = ".tmpl"

SIB_CAP = 30      # 模板里「同类其它文件」最多列几个

_WIDTH = 108


def _fold(first, cont, items, sep="、", width=_WIDTH):
    """条目用分隔符连起来，放不下就折行：第一行以 first 开头，后面的以 cont 开头。"""
    out, line = [], first
    for it in items:
        if line not in (first, cont) and display_width(line + it + sep) > width:
            out.append(line)
            line = cont
        line += it + sep
    out.append(line[:-len(sep)] if line.endswith(sep) else line)
    return out


def _wrap(lang, prefix, items):
    """条目拼成该语言的注释行：第一行带 prefix，折行的缩进到 prefix 之后。"""
    p = comment_prefix(lang)
    return _fold(p + prefix, p + " " * display_width(prefix), items)


def _c(lang, text):
    """一行注释；空文本给光杆注释符（补注里的空行）。"""
    return comment_prefix(lang) + text if text else comment_prefix(lang).rstrip()


def role_template(lang, module, role, files, rep, body, facts, note, other_notes):
    """一份角色模板：文件头（角色、同类的共识与变体、说明、占位符图例）→ 代表文件里登记的声明 → 同类其它文件 →
    没登记进模板的声明上的补注。"""
    key = "%s::%s" % (module, role["id"])
    L = [_c(lang, "============ 知识库·代码模板（自动生成，勿手改） ============"),
         _c(lang, "角色：%s ｜ 模块：%s ｜ 同类 %d 个" % (role["display"], module, len(files))),
         _c(lang, "代表：%s" % rel_path(rep, module))]
    for label, items in facts:
        if items:
            L += _wrap(lang, "[自动生成] %s：" % label, items)
    if note:
        L.append(_c(lang, "[补注]（%s 里的 %s）" % (NOTES_NAME, key)))
        L += [_c(lang, t) for t in note]
    else:
        L.append(_c(lang, "说明（什么时候用 / 如何用 / 遵循什么规范）：写 %s 的「### %s」再重跑。" % (NOTES_NAME, key)))
    L += [_c(lang, t) for t in LEGEND]
    L.append(_c(lang, "文件名带 %s 后缀是为了不让构建与 lint 把它当源码；复制使用时去掉后缀。" % SKEL_SUFFIX))
    tail, sibs = [], [f for f in files if f != rep]
    if sibs:
        tail += ["", _c(lang, "─── 同类其它 %d 个文件 ───" % len(sibs))]
        tail += _wrap(lang, "", [rel_path(f, module) for f in sibs[:SIB_CAP]])
        if len(sibs) > SIB_CAP:      # 清单只是「还有哪些同类」的索引：整套列出来时模板被文件名撑到上千行
            tail.append(_c(lang, "… 另 %d 个，完整清单看同目录的 README" % (len(sibs) - SIB_CAP)))
    if other_notes:
        tail += ["", _c(lang, "─── 没登记进模板的声明上的补注 ───")]
        for k in sorted(other_notes):
            tail.append(_c(lang, k))
            tail += [_c(lang, t) for t in other_notes[k]]
    return "\n".join(L + body + tail + [""])


def decls_of(root, path, graph, deco, cache):
    """一个文件里能登记的声明 ([(节点, 类别, 写法键, 是否嵌在函数里)], 注解处理器生成的成员数)。
    一次构建里每个文件只算一遍：同一个文件可以属于几个角色，共识计数与登记用的是同一份。"""
    if path not in cache:
        lang = lang_of(path)
        cache[path] = file_decls(root, path, graph, lang, deco) if lang else ([], 0)
    return cache[path]


def shape_files(root, files, graph, deco, cache):
    """同类文件里每种写法出现在多少个文件：{写法键: 文件数}。"""
    out = Counter()
    for f in files:
        for key in {key for _, _, key, _ in decls_of(root, f, graph, deco, cache)[0]}:
            out[key] += 1
    return out


def build_template(root, files, cfg, graph, groups, registry):
    """→ (产物 {相对路径: 文本}, 报告 dict)。不写盘。"""
    ignore = list(cfg.get("ignore_globs", [])) + DEFAULT_IGNORE
    usable = {f for f in files if not matches(f, ignore) and not graph.is_generated(f)}
    notes_path = root / NOTES_NAME
    notes, draft = parse_notes(read_exact(notes_path) if notes_path.exists() else "")     # 人写的输入：不是 UTF-8 就给一句话

    kinds, triggers = {}, []           # 文件 → 它有的入口种类（角色的一种认法）；(文件, 触发词) 给入口方法的统计
    for g in groups:
        for e in g["entries"]:
            # 记在处理函数所在的文件上，没有处理函数才记在入口文件上：页面路由声明在路由表里、处理函数是页面组件，
            # 记到路由表上就成了「路由表文件是页面」，页面组件反倒没有任何入口种类、认不到页面角色
            at = graph.nodes[e["handler_id"]].path if e["handler_id"] in graph.nodes else e["file"]
            kinds.setdefault(at, set()).add(e["kind"])
            triggers.append((at, e.get("trigger", "")))
    members, unroled, skipped, overlap = assign_roles(root, files, cfg, load_roles(cfg, registry), stack_exts(registry),
                                                      usable, kinds)
    deco = decorates_of(graph)

    cache, seen = {}, set()            # decls_of 的缓存；对得上号的补注键（其余的才报「对不上符号」）
    out, stats = {}, {"roles": [], "files": 0, "kept": {}, "stale": [], "generated": 0,
                      "unroled": unroled, "skipped": skipped, "overlap": overlap}
    for (module, rid), m in sorted(members.items()):
        role, fs = m["role"], m["files"]
        rep = pick_representative(root, fs, graph)
        lang, lines = lang_of(rep), file_lines(root, rep)
        key, fset = "%s::%s" % (module, rid), set(fs)
        decls, generated = decls_of(root, rep, graph, deco, cache)
        body, used, kept = role_decls(lines, decls, lang, graph, notes, shape_files(root, fs, graph, deco, cache),
                                      rep.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        # 没登记进模板的符号级补注（代表文件里的、同类其它文件上的）附在末尾：一条不丢，也不算对不上符号
        other = {k: v for k, v in notes.items() if k.split("::", 1)[0] in fset and k not in used and k != key}
        seen.add(key)
        seen.update(used)
        seen.update(other)
        facts = role_facts(root, module, fs, rep, graph, deco, [t for t in triggers if t[0] in fset])
        rel = "%s/roles/%s/%s.%s%s" % (TEMPLATE_DIR, module if module != "." else "_root", rid,
                                       rep.rsplit(".", 1)[-1].lower(), SKEL_SUFFIX)
        out[rel] = role_template(lang, module, role, fs, rep, body, facts, notes.get(key) or [], other)
        stats["roles"].append({"module": module, "id": rid, "display": role["display"], "stack": role["stack"],
                               "files": len(fs), "output": rel, "rep": rep, "note": bool(notes.get(key))})
        stats["files"] += len(fs)
        stats["generated"] += generated
        stats["stale"] += ["%s (%s)" % (n.key, rep) for n in graph.by_file.get(rep, ())
                           if not 0 < n.start <= n.end <= len(lines)]
        for cat, (picked, total) in kept.items():
            was = stats["kept"].get(cat, (0, 0))
            stats["kept"][cat] = (was[0] + picked, was[1] + total)
    rkeys = {("%s::%s" % (r["module"], r["id"])) for r in stats["roles"]}
    stats["notes"] = {"role": sum(1 for k in rkeys if k in notes), "sym": sum(1 for k in notes if k not in rkeys),
                      "draft": len(draft), "orphan": sorted(k for k in notes if k not in seen)}
    return out, stats


def overlap_line(module, rid, lst):
    """点名角色与现有角色重叠的一行：最多列 10 个文件，更多就数个数——一行几十个路径没人读得完。"""
    names = "、".join("%s（现在归 %s）" % kv for kv in lst[:10])
    return "  %s::%s：%s%s" % (module, rid, names, " … 另 %d 个" % (len(lst) - 10) if len(lst) > 10 else "")


def unroled_rows(unroled):
    """没归角色的文件 → [(模块, 目录, [文件])]，文件多的目录在前——跨模块比。
    控制台只列前 25 条、README 列前 150 条：先按模块名排的话，模块名靠后的大目录会被截掉，确认点 ④ 就看不见它们。"""
    return sorted(((m, d, fs) for m, ds in unroled.items() for d, fs in ds.items()),
                  key=lambda row: (-len(row[2]), row[0], row[1]))


def _by_stack(roles):
    return "、".join("%s %d" % kv for kv in sorted(Counter(r["stack"] for r in roles).items()))


def _kept_line(kept):
    """「登记声明 N 条：类型 a、变量 b、函数 c」的四个数：总数与三类各自登记了几条。"""
    return tuple([sum(p for p, _ in kept.values())] + [kept.get(c, (0, 0))[0] for c, _ in CATEGORIES])


NOTES_DEFAULT = """# 补注（NOTES）

代码模板里「什么时候用 / 如何用 / 遵循什么规范」的说明来自这里，是模板中唯一的人写内容。

- 模板按「模块 × 角色」各一份。给整份模板写说明：键写成 `### 模块路径::角色`（例 `### services/billing-service::controller`）。
- 给代表文件里的某个符号写说明：键写成 `### 仓库相对路径::符号名`（写类名也可以，对全类生效）。只对登记进了模板的声明生效；其余的附在模板末尾。
- 生成器只读 **生效区**；同一份代码 + 同一份补注，必得同一份模板。
- LLM 只能往 **草稿区** 写；审过的条目才挪进生效区（原样剪贴即可）。

## 生效区

## 草稿区（LLM 写这里，审过后挪到生效区）

"""


def template_readme(stats):
    nt, roles = stats["notes"], stats["roles"]
    rows = unroled_rows(stats["unroled"])
    un = sum(len(fs) for _, _, fs in rows)
    no_note = sorted((r for r in roles if not r["note"]), key=lambda r: (-r["files"], r["module"], r["id"]))
    L = ["# 代码模板（自动生成）", "",
         "> 由 `kw.py template` 生成，勿手改。",
         "> 每个模块的每种角色一份模板：代表文件里每种声明（类型 / 变量 / 函数）最多登记 %d 条，名字换成占位符，"
         "文件头是从同类全部文件统计出的共识与变体。" % TOP_N,
         "> 说明写在 [NOTES.md](NOTES.md) 的生效区（`### 模块::角色`，或 `### 路径::符号`），重跑后并入；LLM 只能写草稿区。",
         "> 模板文件带 `%s` 后缀，防止被构建与 lint 当成源码；复制使用时去掉后缀。" % SKEL_SUFFIX, ""]
    L.append("- 角色模板：%d 份，覆盖 %d 个文件（%s）。" % (len(roles), stats["files"], _by_stack(roles) or "无"))
    kept = stats["kept"]
    L.append("- 登记声明 %d 条：类型 %d、变量 %d、函数 %d。" % _kept_line(kept))
    L.append("- 补注：角色级 %d 条，符号级 %d 条，草稿区 %d 条待审，对不上符号的 %d 条。" % (
        nt["role"], nt["sym"], nt["draft"], len(nt["orphan"])))
    L.append("- 没归角色的文件：%d 个；还没有说明的角色模板：%d 份。" % (un, len(no_note)))
    if stats["generated"]:
        L.append("- 注解处理器生成的成员（Lombok 的 `@Data` 等）：%d 个，源码里没有，跳过。" % stats["generated"])
    if stats["stale"]:
        L.append("- 索引与文件对不上的节点：%d 个（索引过期，先跑 `codegraph sync`）。" % len(stats["stale"]))

    L += ["", "## 占位符", "",
          "登记的声明只留声明头（注解、签名），函数体不进模板；名字、类型、字面量换成占位符，写法同 JetBrains 的 Live Template。", "",
          "| 占位符 | 含义 |", "|---|---|",
          "| `$NAME$` | 与文件同名的主声明（类、文件同名的导出）的名字，对应 JetBrains 文件模板的 `${NAME}` |",
          "| `$TYPE_NAME$` / `$FIELD_NAME$` / `$METHOD_NAME$` | 登记的类型 / 变量 / 函数自己的名字 |",
          "| `$TYPE$` | 一个类型（语言自带的 `String`、`Map`、`error`、`Promise` 等原样保留） |",
          "| `$PARAMS$` | 整个参数表（空表保留 `()`） |",
          "| `$VALUE$` | 字符串、数字字面量；变量的初值 |",
          "| `$END$` | 函数体；类型的成员 |", "",
          "每种声明最多登记 %d 条：与文件同名的主声明排最前，其余按这种写法在同类文件里出现的多少排；"
          "写法相同（注解、修饰词、可见性相同）的只留一条。" % TOP_N, ""]

    L += ["## 角色模板", "",
          "新增同类文件时照着所属角色的模板写：文件头是同类的共识与变体（注解几个里几个、注入什么、返回什么），下面是代表文件里登记的声明。",
          "角色怎么认、要不要增删改名，改 [wiki.json](../wiki.json) 的 `roles`；各栈的默认角色在技能的 `stacks/` 登记表里。", "",
          "| 模块 | 角色 | 同类 | 模板 | 代表文件 | 说明 |", "|---|---|---|---|---|---|"]
    for r in roles:
        name = r["output"].rsplit("/", 1)[-1]
        L.append("| %s | %s | %d | [%s](%s) | [%s](%s) | %s |" % (
            r["module"], r["display"], r["files"], name, md_path(r["output"][len(TEMPLATE_DIR) + 1:]),
            r["rep"].rsplit("/", 1)[-1], md_path("../../" + r["rep"]), "有" if r["note"] else "TODO(文档)"))

    L += ["", "## 没归角色的文件（确认点 ④）", "",
          "能出模板、却没有任何角色认领的文件。要出模板就在 [wiki.json](../wiki.json) 的 `roles` 里加角色；"
          "不想要的不用管。", ""]
    if rows:
        L += ["| 模块 | 目录 | 文件数 | 示例 |", "|---|---|---|---|"]
        for m, d, fs in rows[:150]:
            L.append("| %s | `%s` | %d | %s |" % (m, d.replace("|", "\\|"), len(fs), "、".join(
                "[%s](%s)" % (f.rsplit("/", 1)[-1], md_path("../../" + f)) for f in fs[:2])))
        if len(rows) > 150:
            L.append("| … | | 另 %d 处 | |" % (len(rows) - 150))
    else:
        L.append("（空。）")
    skipped = stats["skipped"]
    if skipped:
        L += ["", "没参与的文件（语言不属于所在模块认出的栈，多半是还没登记的栈）：%s。" % "、".join(
            "%s %d（%s）" % (m, sum(c.values()), " ".join(sorted(c))) for m, c in sorted(skipped.items()))]

    L += ["", "## 还没有说明的角色模板（确认点 ⑤）", "",
          "同类越多越值得先写。键照抄到 [NOTES.md](NOTES.md) 的生效区（LLM 起草的只能进草稿区）。", ""]
    if no_note:
        L += ["| 同类 | 模块 | 角色 | 补注的键 |", "|---|---|---|---|"]
        for r in no_note[:200]:
            L.append("| %d | %s | %s | `%s::%s` |" % (r["files"], r["module"], r["display"], r["module"], r["id"]))
        if len(no_note) > 200:
            L.append("| … | | | 另 %d 份 |" % (len(no_note) - 200))
    else:
        L.append("（空。）")

    if nt["orphan"]:
        L += ["", "### 对不上符号的补注", "",
              "键写错了，或那个文件既不是哪个角色的代表、也不在哪个角色的同类里：改键还是删条目由你定。", ""]
        for k in nt["orphan"][:50]:
            L.append("- `%s`" % k)
    if stats["stale"]:
        L += ["", "## 索引与文件对不上的节点", "",
              "索引给的行范围伸到了文件外面（文件改了、索引没跟上）：先跑 `codegraph sync` 再重跑本命令：", ""]
        for k in stats["stale"][:100]:
            L.append("- `%s`" % k.replace("|", "\\|"))
    L.append("")
    return "\n".join(L)


def cmd_template(args):
    root, files, cfg, registry, graph = open_context(args)
    prev = root / ENTRIES_NAME
    if not prev.exists():
        raise KwError("缺 %s：先运行 kw.py entries --write" % ENTRIES_NAME)
    if graph is None:
        raise IndexUnavailable("没有可用的 CodeGraph 索引：登记声明靠它找符号。先运行 codegraph init -y")
    groups = entry_groups(root)
    out, stats = build_template(root, files, cfg, graph, groups, registry)
    out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
    out[TEMPLATE_DIR + "/manifest.json"] = stable_json({"kw_version": KW_VERSION, "files": sorted(out)})
    nt, roles = stats["notes"], stats["roles"]
    rows = unroled_rows(stats["unroled"])
    no_note = sorted((r for r in roles if not r["note"]), key=lambda r: (-r["files"], r["module"], r["id"]))
    lines = ["角色模板 %d 份，覆盖 %d 个文件（%s）；没归角色的文件 %d 个（确认点 ④）。" % (
        len(roles), stats["files"], _by_stack(roles) or "无", sum(len(fs) for _, _, fs in rows))]
    by_mod = {}
    for r in roles:
        by_mod.setdefault(r["module"], []).append(r)
    for m in sorted(by_mod):
        lines += _fold("  %s  " % m, " " * (len("  %s  " % m)), [
            "%s %d" % (r["display"], r["files"]) for r in sorted(by_mod[m], key=lambda r: (-r["files"], r["id"]))],
            width=100)
    lines.append("登记声明 %d 条：类型 %d、变量 %d、函数 %d。" % _kept_line(stats["kept"]))
    lines.append("补注：角色级 %d 条，符号级 %d 条，草稿区待审 %d 条，对不上符号 %d 条。" % (
        nt["role"], nt["sym"], nt["draft"], len(nt["orphan"])))
    if stats["stale"]:
        lines.append("索引与文件对不上 %d 处：索引过期了，先跑 codegraph sync 再重跑。" % len(stats["stale"]))
    skipped = stats["skipped"]
    if skipped:
        lines.append("没参与（语言不属于所在模块认出的栈）：%s。" % "、".join(
            "%s %d" % (m, sum(c.values())) for m, c in sorted(skipped.items())))
    lines.append("")
    lines.append("还没归角色的目录（确认点 ④），文件多的在前，前 25 处：")
    for m, d, fs in rows[:25]:
        lines.append("  %4d  %s  %s  （例：%s）" % (len(fs), m, d, fs[0].rsplit("/", 1)[-1]))
    lines.append("")
    lines.append("还没有说明的角色模板 %d 份（确认点 ⑤），按同类数排，前 15：" % len(no_note))
    for r in no_note[:15]:
        lines.append("  %4d  %s::%s  %s" % (r["files"], r["module"], r["id"], r["display"]))
    if stats["overlap"]:
        lines.append("")
        lines.append("点名角色与现有角色重叠（跟用户确认后，在 wiki.json 的角色上加 \"overlap\": \"preempt\""
                     "（点名的先认，文件离开原角色）或 \"coexist\"（两份模板并存）再重跑）：")
        for (m, rid), lst in sorted(stats["overlap"].items()):
            lines.append(overlap_line(m, rid, lst))
    if not args.write:
        lines.append("")
        lines.append("（未写文件；确认后加 --write。完整报告会写进 %s/README.md）" % TEMPLATE_DIR)
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
    base = root / TEMPLATE_DIR
    mf = base / "manifest.json"
    try:                                   # 旧清单要在写新清单之前读：写在后面，读到的就是新的，过期产物永远删不掉
        doc = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else {}
        old = doc.get("files", []) if isinstance(doc, dict) else []
    except (OSError, ValueError):          # 读不了、JSON 坏了：当作没有旧清单——体检让人来重生成，重生成不能反过来被它拦住
        old = []
    old = [r for r in old if isinstance(r, str) and r] if isinstance(old, list) else []   # 手改坏的清单（混进数字、写成字符串）：只认得出路径的条目
    written = same = 0
    for rel in sorted(out):
        target = (root / rel).resolve()
        if not str(target).startswith(str(root) + os.sep):
            raise KwError("产物路径越界：%s" % rel)
        if write_if_changed(target, out[rel]) == "written":
            written += 1
        else:
            same += 1
    removed = []
    notes_real, base_real = (root / NOTES_NAME).resolve(), base.resolve()
    for rel in old:
        victim = root / rel
        real = victim.resolve()
        if rel not in out and str(real).startswith(str(base_real) + os.sep) and victim.is_file() and real != notes_real:
            victim.unlink()
            removed.append(rel)
    for d in sorted((d for d in base.rglob("*") if d.is_dir()), key=lambda x: -len(str(x))):
        if not any(d.iterdir()):
            d.rmdir()
    created = ""
    if not (root / NOTES_NAME).exists():
        write_if_changed(root / NOTES_NAME, NOTES_DEFAULT)
        created = "；已创建 %s（补注写这里）" % NOTES_NAME
    lines.append("落盘：新写/改写 %d，未变 %d，删除过期 %d%s。" % (written, same, len(removed), created))
    for r in removed[:20]:
        lines.append("  - %s" % r)
    sys.stdout.write("\n".join(lines) + "\n")
    return 0
