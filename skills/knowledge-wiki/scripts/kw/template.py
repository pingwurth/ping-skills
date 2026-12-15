"""代码模板的组装：模块 × 角色各一份——挑代表文件，调 skeleton 把每种声明最多登记 TOP_N 条（占位符写法），
拼上同类的共识与变体，写 README 的几份报告。补注只读 NOTES.md 的生效区。"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter

from .codegraph import decorates_of
from .roles import (assign_roles, display_width, load_roles, pick_representative, rel_path,
    role_facts, stack_exts, unsupported_files,)
from .skeleton import CATEGORIES, LEGEND, TOP_N, _c, comment_prefix, file_decls, in_file, parse_notes, role_decls
from .stacks import open_context
from .util import (DEFAULT_IGNORE, ENTRIES_NAME, IndexUnavailable, KW_VERSION, KwError, NOTES_NAME, READ_CAP, TEMPLATE_DIR,
    _size, entry_groups, file_lines, lang_of, matches, md_path, read_exact, stable_json, walk_tree, write_if_changed,)


SKEL_SUFFIX = ".tmpl"

RESERVED = ("README.md", "manifest.json", "NOTES.md", "roles")     # 第一层里归脚本与补注的名字；其余的都是人工维护的模板

MANUAL_CAP = 200    # README 里「人工维护的模板」最多列几行


SIB_CAP = 30      # 模板里「同类其它文件」最多列几个

_WIDTH = 108

OVERLAP_HINT = ('点名角色与现有角色重叠（跟用户确认后，在 wiki.json 的角色上加 "overlap": "preempt"'
                '（点名的先认，文件离开原角色）或 "coexist"（两份模板并存）再重跑）：')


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
            tail.append(_c(lang, "… 另 %d 个" % (len(sibs) - SIB_CAP)))
    if other_notes:
        tail += ["", _c(lang, "─── 没登记进模板的声明上的补注 ───")]
        for k in sorted(other_notes):
            tail.append(_c(lang, k))
            tail += [_c(lang, t) for t in other_notes[k]]
    return "\n".join(L + body + tail + [""])


def scan_file(root, path, graph, deco, cache):
    """一个文件扫一遍 → (能登记的声明, 注解处理器生成的成员数, 索引过期的节点键, 落在读入上限之外的节点键)。
    一次构建里每个文件只算一遍：同一个文件可以属于几个角色，共识计数、登记与报告里的统计用的是同一份。
    行范围伸到文件外面的节点分两处：文件没超读入上限的是索引过期；超了的是只读了前 READ_CAP，sync 治不了。"""
    if path not in cache:
        lang = lang_of(path)
        if lang is None:
            cache[path] = ([], 0, [], [])
        else:
            lines = file_lines(root, path)
            try:
                big = os.path.getsize(os.path.join(root, path)) > READ_CAP
            except OSError:          # 文件读不了（工作区里删了、没权限）：read_text 当它是空的，这里也不把它算成超上限
                big = False
            out = list(dict.fromkeys(n.key for n in graph.by_file.get(path, ()) if not in_file(n, lines)))
            cache[path] = file_decls(root, path, graph, lang, deco) + (([], out) if big else (out, []))
    return cache[path]


def shape_files(root, files, graph, deco, cache):
    """同类文件里每种写法出现在多少个文件：{写法键: 文件数}。"""
    out = Counter()
    for f in files:
        for key in {key for _, _, key, _ in scan_file(root, f, graph, deco, cache)[0]}:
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
    exts = stack_exts(registry)
    members, unroled, skipped, overlap = assign_roles(root, files, cfg, load_roles(cfg, registry), exts, usable, kinds)
    deco = decorates_of(graph)

    cache, seen = {}, set()            # scan_file 的缓存；对得上号的补注键（其余的才报「对不上符号」）
    out, stats = {}, {"roles": [], "kept": {}, "stale": [], "oversize": [], "unlisted": [], "unroled": unroled,
                      "skipped": skipped, "overlap": overlap, "unsupported": unsupported_files(files, usable, cfg.get("modules", []), exts)}
    root_as = "_root"                  # 模块「.」的模板目录；真有个模块叫 _root 时另起别名——两份模板写进同一个路径，后写的静默盖掉先写的
    while root_as in {module for module, _ in members}:
        root_as = "_" + root_as
    for (module, rid), m in sorted(members.items()):
        role, fs = m["role"], m["files"]
        rep = pick_representative(root, fs, graph, deco)
        lang, lines = lang_of(rep), file_lines(root, rep)
        key, fset = "%s::%s" % (module, rid), set(fs)
        decls = scan_file(root, rep, graph, deco, cache)[0]
        body, used, kept = role_decls(lines, decls, lang, graph, notes, shape_files(root, fs, graph, deco, cache),
                                      rep.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        # 没登记进模板的符号级补注（代表文件里的、同类其它文件上的）附在末尾：一条不丢，也不算对不上符号
        other = {k: v for k, v in notes.items() if k.split("::", 1)[0] in fset and k not in used and k != key}
        seen.add(key)
        seen.update(used)
        seen.update(other)
        facts = role_facts(root, module, fs, rep, graph, deco, [t for t in triggers if t[0] in fset])
        rel = "%s/roles/%s/%s.%s%s" % (TEMPLATE_DIR, root_as if module == "." else module, rid,
                                       rep.rsplit(".", 1)[-1].lower(), SKEL_SUFFIX)
        out[rel] = role_template(lang, module, role, fs, rep, body, facts, notes.get(key) or [], other)
        stats["roles"].append({"module": module, "id": rid, "display": role["display"], "stack": role["stack"],
                               "files": len(fs), "output": rel, "rep": rep, "note": bool(notes.get(key))})
        for cat, (picked, total) in kept.items():
            was = stats["kept"].get(cat, (0, 0))
            stats["kept"][cat] = (was[0] + picked, was[1] + total)
    # 统计按文件算、每个文件一遍：coexist 下同一个文件属于两个角色，按角色累加会双计；过期节点扫的是同类的全部文件，
    # 不只代表——不然 19 个同类里 18 个过期，共识的分子丢了、报告却印「对不上 0 个」
    stats["files"] = len({f for mem in members.values() for f in mem["files"]})
    stats["generated"] = sum(v[1] for v in cache.values())
    stats["stale"] = ["%s (%s)" % (k, p) for p, v in sorted(cache.items()) for k in v[2]]
    stats["oversize"] = [p for p, v in sorted(cache.items()) if v[3]]
    rkeys = {("%s::%s" % (r["module"], r["id"])) for r in stats["roles"]}
    stats["notes"] = {"role": len(rkeys & notes.keys()), "sym": len(seen - rkeys), "draft": len(draft),
                      "orphan": sorted(notes.keys() - seen)}       # 四个数勾稽：角色级 + 符号级 + 对不上 = 生效区里有正文的键数
    return out, stats


def overlap_line(module, rid, lst):
    """点名角色与现有角色重叠的一行：最多列 10 个文件，更多就数个数——一行几十个路径没人读得完。"""
    names = "、".join("%s（现在归 %s）" % kv for kv in lst[:10])
    return "%s::%s：%s%s" % (module, rid, names, " … 另 %d 个" % (len(lst) - 10) if len(lst) > 10 else "")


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


def _cell(text):
    """表格单元里的字面量：竖线、换行会撑破表格。"""
    return str(text).replace("|", "\\|").replace("\n", " ")


def _md(text):
    """链接文字里的字面量：表格单元的那两样之外，方括号会让链接提前闭合。"""
    return _cell(text).replace("[", "\\[").replace("]", "\\]")


NOTES_DEFAULT = """# 补注（NOTES）

代码模板里「什么时候用 / 如何用 / 遵循什么规范」的说明来自这里，是模板中唯一的人写内容。

- 模板按「模块 × 角色」各一份。给整份模板写说明：键写成 `### 模块路径::角色`（例 `### services/billing-service::controller`）。
- 给代表文件里的某个符号写说明：键写成 `### 仓库相对路径::符号名`（写类名也可以，对全类生效）。只对登记进了模板的声明生效；其余的附在模板末尾。
- 生成器只读 **生效区**；同一份代码 + 同一份补注，必得同一份模板。
- LLM 只能往 **草稿区** 写；审过的条目才挪进生效区（原样剪贴即可）。

## 生效区

## 草稿区（LLM 写这里，审过后挪到生效区）

"""


def report(stats):
    """控制台与 README 共用的报告内容：汇总句、「没参与」的一句、没归角色的目录、还没说明的角色、点名角色的重叠。
    两个渲染端都从这里取：排序与口径只写一处，不会一端改了、另一端漏。"""
    roles, nt, uns = stats["roles"], stats["notes"], stats["unsupported"]
    rows = unroled_rows(stats["unroled"])
    no_note = sorted((r for r in roles if not r["note"]), key=lambda r: (-r["files"], r["module"], r["id"]))
    lines = ["角色模板 %d 份，覆盖 %d 个文件（%s）。" % (len(roles), stats["files"], _by_stack(roles) or "无"),
             "登记声明 %d 条：类型 %d、变量 %d、函数 %d。" % _kept_line(stats["kept"]),
             "补注：角色级 %d 条，符号级 %d 条，草稿区待审 %d 条，对不上符号 %d 条。" % (
                 nt["role"], nt["sym"], nt["draft"], len(nt["orphan"])),
             "没归角色的文件 %d 个（确认点 ④）；还没有说明的角色模板 %d 份（确认点 ⑤）。" % (
                 sum(len(fs) for _, _, fs in rows), len(no_note))]
    if stats["generated"]:
        lines.append("注解处理器生成的成员（Lombok 的 `@Data` 等）：%d 个，源码里没有，跳过。" % stats["generated"])
    if stats["stale"]:
        lines.append("索引与文件对不上的节点 %d 个：索引过期了，先跑 codegraph sync 再重跑。" % len(stats["stale"]))
    if stats["oversize"]:
        lines.append("文件超过读入上限（%s）%d 个：只按前 %s 算，后面的声明没登记——不是索引过期，sync 治不了。" % (
            _size(READ_CAP), len(stats["oversize"]), _size(READ_CAP)))
    if uns:
        lines.append("出不了模板的源文件 %d 个（登记表认得这种语言，模板引擎还没有它的登记器——栈登记齐了也出不了）：%s。" % (
            sum(sum(c.values()) for c in uns.values()),
            "、".join("%s %s %d" % (m, e, n) for m, c in sorted(uns.items()) for e, n in sorted(c.items()))))
    if stats["unlisted"]:
        lines.append("盘上有 %d 个模板不在清单里（旧清单读不了或被手改过）：对不了账，也不会被自动清。" % len(stats["unlisted"]))
    manual = stats.get("manual", [])          # 只有 cmd_template 放这个键：第一层列不了时是 None
    if manual:
        lines.append("第一层的人工模板 %d 份：生成器不动它们。" % len(manual))
    elif manual is None:
        lines.append("第一层列不了（目录没有读权限）：人工模板没列进 README。")
    skipped = stats["skipped"]
    return {"summary": lines,
            "skipped": "" if not skipped else "没参与的文件 %d 个（语言不属于所在模块认出的栈，多半是还没登记的栈）：%s。" % (
                sum(sum(c.values()) for c in skipped.values()),
                "、".join("%s %d（%s）" % (m, sum(c.values()), " ".join(sorted(c))) for m, c in sorted(skipped.items()))),
            "rows": rows, "no_note": no_note,
            "overlap": [overlap_line(m, rid, lst) for (m, rid), lst in sorted(stats["overlap"].items())]}


def _reserved_aliases(base):
    """第一层里与保留名只差大小写、且在大小写不敏感的文件系统上就是保留名本身的文件（macOS 上的 readme.md 即 README.md）：
    生成器会把它当保留名覆盖掉。判法：精确名不在目录清单里、路径却存在——Linux 上两者是各自独立的文件，不算。"""
    try:
        names = {p.name for p in base.iterdir()}
    except OSError:
        return []
    out = []
    for r in RESERVED:
        if r in names:
            continue
        for n in sorted(names):
            if n.lower() == r.lower() and (base / r).exists():
                out.append((n, r))
    return out


def manual_templates(base):
    """第一层的人工模板 → [(相对 template 目录的路径, 语言, 字节数)]，按路径排。保留名（只在第一层）与点开头的文件（每一层，
    .DS_Store 这类系统的东西）不算，子目录里的也列。大小写不敏感文件系统上与保留名同文件的别名也不算（见 _reserved_aliases）。
    目录列不了（权限）回 None：照实说，不裸崩，也不悄悄当没有。"""
    found = []
    aliases = {n for n, _ in _reserved_aliases(base)}

    def gather(folder):
        for p in sorted(folder.iterdir()):              # PermissionError 从这里冒到下面的 except
            if (folder == base and (p.name in RESERVED or p.name in aliases)) or p.name.startswith("."):
                continue
            if p.is_dir() and not p.is_symlink():
                gather(p)
            elif p.is_file():
                found.append(p)

    try:
        if base.is_dir():
            gather(base)
        out = []
        for p in found:
            name = p.name
            lang = lang_of(name[:-len(SKEL_SUFFIX)]) if name.endswith(SKEL_SUFFIX) else lang_of(name)
            out.append((p.relative_to(base).as_posix(), lang or "—", p.stat().st_size))
        return sorted(out)
    except OSError:
        return None


def template_readme(stats):
    nt, rep = stats["notes"], report(stats)
    raw = stats.get("manual", [])            # 第一层列不了时是 None（只有 cmd_template 放这个键）
    manual = raw or []
    L = ["# 代码模板（自动生成）", "",
         "> 由 `kw.py template` 生成，勿手改。",
         "> 第一层放**人工维护的模板**；自动生成的模板只在 `roles/` 之下。规则见下面「目录规则」。",
         "> 每个模块的每种角色一份模板：代表文件里每种声明（类型 / 变量 / 函数）最多登记 %d 条，名字换成占位符，"
         "文件头是从同类全部文件统计出的共识与变体。" % TOP_N,
         "> 说明写在 [NOTES.md](NOTES.md) 的生效区（`### 模块::角色`，或 `### 路径::符号`），重跑后并入；LLM 只能写草稿区。",
         "> 模板文件带 `%s` 后缀，防止被构建与 lint 当成源码；复制使用时去掉后缀。" % SKEL_SUFFIX, "",
         "## 目录规则", "",
         "| 位置 | 谁维护 | `kw.py template --write` 对它做什么 |", "|---|---|---|",
         "| 第一层其余的文件与目录 | **仅人工**：人写、人改 | 不动——不写、不改、不删，只在下面列出名字、语言与大小 |",
         "| `roles/<模块>/<角色>.<扩展名>.tmpl` | 脚本自动生成，勿手改 | 重跑时重写；不再产出的按 `manifest.json` 清掉 |",
         "| `README.md`、`manifest.json` | 脚本生成 | 每次重跑覆盖 |",
         "| `NOTES.md` | 人写（LLM 只能往草稿区起草） | 只在缺失时建一份默认的，之后不动 |", "",
         "- 自动生成的模板只落在 `roles/` 之下，**永远不会写到第一层**：生成器在第一层只写 `README.md` 与 `manifest.json`（以及缺失时建一份默认的 `NOTES.md`）。",
         "- 人工模板直接放在本目录下，放子目录也行（第一层下的目录同样归人工）。文件名建议以 `%s` 结尾，构建与 lint 不会把它当源码；"
         "别用上表四个保留名。从 `roles/` 复制出来改的，把文件头「自动生成，勿手改」那一行删掉。" % SKEL_SUFFIX,
         "- LLM / agent 不在第一层写、改、删任何东西；要给某类文件出自动模板，在 [wiki.json](../wiki.json) 的 `roles` 里加角色（见下面「角色模板」）。",
         "",
         "## 人工维护的模板（第一层）", ""]
    if raw is None:
        L += ["（列不了：目录没有读权限。）", ""]
    elif not manual:
        L += ["（还没有。）", ""]
    else:
        L += ["| 模板 | 语言 | 字节 |", "|---|---|---|"]
        L += ["| [%s](%s) | %s | %d |" % (_md(rel), md_path(rel), lang, size) for rel, lang, size in manual[:MANUAL_CAP]]
        if len(manual) > MANUAL_CAP:
            L.append("| … | | 另 %d 份 |" % (len(manual) - MANUAL_CAP))
        L.append("")
    L += ["- " + s for s in rep["summary"]]

    L += ["", "## 占位符", "",
          "登记的声明只留声明头（注解、签名），函数体不进模板；名字、类型、字面量换成占位符，写法同 JetBrains 的 Live Template。", "",
          "| 占位符 | 含义 |", "|---|---|",
          "| `$NAME$` | 与文件同名的主声明（类、文件同名的导出）的名字，对应 JetBrains 文件模板的 `${NAME}` |",
          "| `$TYPE_NAME$` / `$FIELD_NAME$` / `$METHOD_NAME$` | 登记的类型 / 变量 / 函数自己的名字 |",
          "| `$TYPE$` | 一个类型（语言自带的 `String`、`Map`、`error`、`Promise` 等原样保留） |",
          "| `$PARAMS$` | 整个参数表（空表保留 `()`） |",
          "| `$VALUE$` | 字符串、数字字面量；变量的初值 |",
          "| `$END$` | 函数体；类型的成员 |", "",
          "每种声明最多登记 %d 条：与文件同名的主声明排最前；其余按这种写法在同类文件里出现的多少排，"
          "嵌在函数里的函数排在后面；写法相同（注解、修饰词、可见性相同）的只留一条。" % TOP_N, ""]

    L += ["## 角色模板", "",
          "新增同类文件时照着所属角色的模板写：文件头是同类的共识与变体（注解几个里几个、注入什么、返回什么），下面是代表文件里登记的声明。",
          "角色怎么认、要不要增删改名，改 [wiki.json](../wiki.json) 的 `roles`；各栈的默认角色在技能的 `stacks/` 登记表里。", "",
          "| 模块 | 角色 | 同类 | 模板 | 代表文件 | 说明 |", "|---|---|---|---|---|---|"]
    for r in stats["roles"]:
        name = r["output"].rsplit("/", 1)[-1]
        L.append("| %s | %s | %d | [%s](%s) | [%s](%s) | %s |" % (
            _cell(r["module"]), _cell(r["display"]), r["files"], _md(name), md_path(r["output"][len(TEMPLATE_DIR) + 1:]),
            _md(r["rep"].rsplit("/", 1)[-1]), md_path("../../" + r["rep"]), "有" if r["note"] else "TODO(文档)"))

    L += ["", "## 没归角色的文件（确认点 ④）", "",
          "能出模板、却没有任何角色认领的文件。要出模板就在 [wiki.json](../wiki.json) 的 `roles` 里加角色；"
          "不想要的不用管。", ""]
    if rep["rows"]:
        L += ["| 模块 | 目录 | 文件数 | 示例 |", "|---|---|---|---|"]
        for m, d, fs in rep["rows"][:150]:
            L.append("| %s | `%s` | %d | %s |" % (_cell(m), _cell(d), len(fs), "、".join(
                "[%s](%s)" % (_md(f.rsplit("/", 1)[-1]), md_path("../../" + f)) for f in fs[:2])))
        if len(rep["rows"]) > 150:
            L.append("| … | | 另 %d 处 | |" % (len(rep["rows"]) - 150))
    else:
        L.append("（空。）")
    if rep["skipped"]:
        L += ["", rep["skipped"]]

    L += ["", "## 还没有说明的角色模板（确认点 ⑤）", "",
          "同类越多越值得先写。键照抄到 [NOTES.md](NOTES.md) 的生效区（LLM 起草的只能进草稿区）。", ""]
    if rep["no_note"]:
        L += ["| 同类 | 模块 | 角色 | 补注的键 |", "|---|---|---|---|"]
        for r in rep["no_note"][:200]:
            L.append("| %d | %s | %s | `%s::%s` |" % (
                r["files"], _cell(r["module"]), _cell(r["display"]), _cell(r["module"]), r["id"]))
        if len(rep["no_note"]) > 200:
            L.append("| … | | | 另 %d 份 |" % (len(rep["no_note"]) - 200))
    else:
        L.append("（空。）")

    if rep["overlap"]:
        L += ["", "## 点名角色与现有角色重叠", "", OVERLAP_HINT, ""] + ["- " + line for line in rep["overlap"]]
    if nt["orphan"]:
        L += ["", "### 对不上符号的补注", "",
              "键写错了，或那个文件既不是哪个角色的代表、也不在哪个角色的同类里：改键还是删条目由你定。", ""]
        L += ["- `%s`" % k for k in nt["orphan"][:50]]
    if stats["stale"]:
        L += ["", "## 索引与文件对不上的节点", "",
              "索引给的行范围伸到了文件外面（文件改了、索引没跟上）：先跑 `codegraph sync` 再重跑本命令：", ""]
        L += ["- `%s`" % k for k in stats["stale"][:100]]
    if stats["oversize"]:
        L += ["", "## 超过读入上限的文件", "",
              "文件超过 %s，只按前 %s 算：后面的声明没登记。这不是索引过期，`codegraph sync` 治不了。" % (
                  _size(READ_CAP), _size(READ_CAP)), ""]
        L += ["- `%s`" % p for p in stats["oversize"][:100]]
    if stats["unlisted"]:
        L += ["", "## 不在清单里的模板", "",
              "盘上有、manifest.json 没列的模板：对不了账，也不会被自动清（删除只认清单列了的）。确认是旧产物就手动删：", ""]
        L += ["- `%s`" % p for p in stats["unlisted"][:100]]
    L.append("")
    return "\n".join(L)


def _old_manifest(root):
    """上一份产物清单 → (它列的路径, 盘上不在清单里的模板)。
    清单要在写新清单之前读：写在前面，读到的就是新的，过期产物永远删不掉。
    读不了、JSON 坏了、手改坏了形状，都当作没有——重生成不能反过来被它拦住（体检让人来重生成）；代价是这些产物对不了账、
    也不会被自动清（删除只认清单列了的），所以盘上不在清单里的模板要报出来，不能一声不吭。
    只扫 roles/：第一层保留名之外都是人工维护的模板，不算产物。"""
    base, roles = root / TEMPLATE_DIR, root / TEMPLATE_DIR / "roles"
    mf = base / "manifest.json"
    try:
        doc = json.loads(mf.read_text(encoding="utf-8-sig")) if mf.exists() else {}
        files = doc.get("files", []) if isinstance(doc, dict) else []
    except (OSError, ValueError):
        files = []
    old = [r for r in files if isinstance(r, str) and r] if isinstance(files, list) else []   # 手改坏的清单（混进数字、写成字符串）：只认得出路径的条目
    # 不用 rglob：读不了的子目录它静默跳过，里面的产物对不了账还一声不吭；点名进报告（路径带 /），不拦重生成
    denied = []
    fs, _ = walk_tree(roles, on_denied=lambda rel: denied.append(rel)) if roles.is_dir() else ([], [])
    unlisted = [p.relative_to(root).as_posix() for p in fs if p.name.endswith(SKEL_SUFFIX)]
    unlisted += [(TEMPLATE_DIR + "/roles/" + rel).rstrip("/") + "/" for rel in sorted(denied)]
    return old, [p for p in unlisted if p not in old]


def cmd_template(args):
    root, files, cfg, registry, graph = open_context(args)
    prev = root / ENTRIES_NAME
    if not prev.exists():
        raise KwError("缺 %s：先运行 kw.py entries --write" % ENTRIES_NAME)
    if graph is None:
        raise IndexUnavailable("没有可用的 CodeGraph 索引：登记声明靠它找符号。先运行 codegraph init -y")
    groups = entry_groups(root)
    out, stats = build_template(root, files, cfg, graph, groups, registry)
    old, stats["unlisted"] = _old_manifest(root)
    stats["manual"] = manual_templates(root / TEMPLATE_DIR)
    out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
    out[TEMPLATE_DIR + "/manifest.json"] = stable_json({"kw_version": KW_VERSION, "files": sorted(out)})
    rep = report(stats)
    lines = list(rep["summary"])
    by_mod = {}
    for r in stats["roles"]:
        by_mod.setdefault(r["module"], []).append(r)
    for m in sorted(by_mod):
        label = "  %s  " % m
        lines += _fold(label, " " * display_width(label), [
            "%s %d" % (r["display"], r["files"]) for r in sorted(by_mod[m], key=lambda r: (-r["files"], r["id"]))],
            width=100)
    if rep["skipped"]:
        lines.append(rep["skipped"])
    lines += ["", "还没归角色的目录（确认点 ④），文件多的在前，前 25 处："]
    lines += ["  %4d  %s  %s  （例：%s）" % (len(fs), m, d, fs[0].rsplit("/", 1)[-1]) for m, d, fs in rep["rows"][:25]]
    lines += ["", "还没有说明的角色模板 %d 份（确认点 ⑤），按同类数排，前 15：" % len(rep["no_note"])]
    lines += ["  %4d  %s::%s  %s" % (r["files"], r["module"], r["id"], r["display"]) for r in rep["no_note"][:15]]
    if rep["overlap"]:
        lines += ["", OVERLAP_HINT] + ["  " + line for line in rep["overlap"]]
    if stats["unlisted"]:
        lines += ["", "盘上有、清单没列的模板（对不了账，也不会被自动清；确认是旧产物就手动删）："]
        lines += ["  %s" % p for p in stats["unlisted"][:10]]
    if not args.write:
        lines += ["", "（未写文件；确认后加 --write。完整报告会写进 %s/README.md）" % TEMPLATE_DIR]
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
    base, roles = root / TEMPLATE_DIR, root / TEMPLATE_DIR / "roles"
    clash = _reserved_aliases(base)
    if clash:      # 大小写不敏感的文件系统上，生成 README.md 会把用户的 readme.md 整个换掉——第一层承诺不写不改不删
        raise KwError("第一层有与保留名只差大小写的文件（%s）：在 macOS/Windows 上会被生成文件覆盖——先给它改名，再 --write"
                      % "、".join("%s（即 %s）" % (n, r) for n, r in clash))
    base_real, roles_real = base.resolve(), roles.resolve()
    removed, written, same, created = [], 0, 0, ""
    try:
        # 先删后写：清单是过期产物的唯一记录。先写新清单再删，这中间一断（Ctrl-C、写盘失败）旧清单已经没了，过期产物永久留在盘上
        for rel in old:
            victim = root / rel
            # 删除只在 roles/ 之内：第一层（保留名之外）是人工维护的模板，清单被手改、列了它也不删
            if rel not in out and str(victim.resolve()).startswith(str(roles_real) + os.sep) and victim.is_file():
                victim.unlink()
                removed.append(rel)
        _, ds = walk_tree(base)      # 读不了的子目录不进去：空目录清理是尽力而为，对不了账的由 _old_manifest 点名
        for d in sorted((d for d in ds if roles in d.parents), key=lambda x: -len(str(x))):
            if not any(d.iterdir()):
                d.rmdir()
        for rel in sorted(out):
            # 两边都按解析后的路径比（与 pages / cards 同一口径）：模板目录是符号链接时，目标解析到链接那头、仓库根没解析，永远对不上
            if not str((root / rel).resolve()).startswith(str(base_real) + os.sep):
                raise KwError("产物路径越界：%s" % rel)
            if write_if_changed(root / rel, out[rel]) == "written":
                written += 1
            else:
                same += 1
        if not (root / NOTES_NAME).exists():
            write_if_changed(root / NOTES_NAME, NOTES_DEFAULT)
            created = "；已创建 %s（补注写这里）" % NOTES_NAME
    except OSError as e:        # 下游只认 KwError（cli 只捕它）：不转的话产物写完之后裸栈崩、汇总行不出，看着像写失败了
        raise KwError("%s 写不上或删不掉（%s）：修好后重跑 kw.py template --write" % (TEMPLATE_DIR, e))
    lines.append("落盘：新写/改写 %d，未变 %d，删除过期 %d%s。" % (written, same, len(removed), created))
    lines += ["  - %s" % r for r in removed[:20]]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0
