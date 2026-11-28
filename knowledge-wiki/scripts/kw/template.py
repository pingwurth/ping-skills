"""代码模板的组装：选基础设施文件与入口样板，调 skeleton 出骨架，写 README 的两份报告。
补注只读 NOTES.md 的生效区。"""

from __future__ import annotations

import json
import os
import sys

from .skeleton import comment_prefix, parse_notes, skeletonize
from .stacks import open_context
from .util import (DEFAULT_IGNORE, ENTRIES_NAME, IndexUnavailable, KW_VERSION, KwError,
    NOTES_NAME, TEMPLATE_DIR, TEST_CASE_GLOBS, TEST_GLOBS, lang_of, matches, md_path, module_of,
    stable_json, write_if_changed,)


SKEL_SUFFIX = ".tmpl"


def _header(lang, source, extra=""):
    p = comment_prefix(lang).strip()
    pad = "=" * 12
    out = ["%s %s 知识库·代码模板（自动生成，勿手改） %s" % (p, pad, pad),
           "%s 来源：%s" % (p, source)]
    for line in extra.split("\n"):
        if line:
            out.append("%s %s" % (p, line))
    out += ["%s 只保留声明、签名、注解与注释；函数体一律是 TODO，不含任何业务实现。" % p,
            "%s 什么时候用 / 如何用 / 遵循什么规范：看符号上方注释；要补说明，写 knowledge/template/NOTES.md 的生效区再重跑。" % p,
            "%s 文件名带 %s 后缀是为了不让构建与 lint 把它当源码；复制使用时去掉后缀。" % (p, SKEL_SUFFIX),
           ""]
    return out


def pick_exemplars(groups, ctx):
    """每 (栈, 入口种类) 选一个代表：有注释的入口最多 → 入口数最接近中位数 → 路径字典序。"""
    by = {}
    for g in groups:
        for kind in sorted({e["kind"] for e in g["entries"]}):
            es = [e for e in g["entries"] if e["kind"] == kind]
            f = g["file"] or sorted({e["file"] for e in es})[0]
            if not f or f not in ctx["usable"] or lang_of(f) is None or matches(f, TEST_GLOBS):
                continue
            by.setdefault((g["stack"], kind), []).append((g, f, es))
    out = []
    for (stack, kind), lst in sorted(by.items()):
        ns = sorted(len(x[2]) for x in lst)
        med = ns[len(ns) // 2]
        g, f, es = sorted(lst, key=lambda x: (-sum(1 for e in x[2] if e["has_doc"]),
                                              abs(len(x[2]) - med), x[1], x[0]["group"]))[0]
        out.append({"stack": stack, "kind": kind, "source": f, "group": g, "entries": len(es), "candidates": len(lst)})
    return out


def build_template(root, files, cfg, graph, groups):
    """→ (产物 {相对路径: 文本}, 报告 dict)。不写盘。"""
    ignore = list(cfg.get("ignore_globs", [])) + DEFAULT_IGNORE
    usable = {f for f in files if not matches(f, ignore) and not graph.is_generated(f)}
    infra = sorted(f for f in usable
                   if matches(f, cfg.get("infra_globs", [])) and not matches(f, TEST_CASE_GLOBS))
    code_infra = [f for f in infra if lang_of(f) is not None]
    notes_path = root / NOTES_NAME
    notes, draft = parse_notes(notes_path.read_text(encoding="utf-8") if notes_path.exists() else "")

    depth = int(cfg.get("call_depth", 3))
    reach, reach_groups, reach_mods = {}, {}, {}
    for g in groups:
        seeds = sorted({e["handler_id"] for e in g["entries"] if e["handler_id"]})
        for nid in graph.closure(seeds, depth):
            reach.setdefault(nid, set()).add(g["group_name"])
            p = graph.nodes[nid].path
            reach_groups.setdefault(p, set()).add(g["group_name"])
            reach_mods.setdefault(p, set()).add(g["module"])

    ctx = {"notes": notes, "draft": draft, "reach": reach, "usable": usable}
    out, stats = {}, {"infra": len(infra), "code": 0, "by_lang": {}, "replaced": 0, "decl": 0,
                      "gaps": [], "unresolved": [], "stale": [], "generated": 0, "other": [], "exemplars": [],
                      "test_mods": 0}
    for f in code_infra:
        lang = lang_of(f)
        text, st = skeletonize(root, f, graph, lang, ctx)
        out["%s/infra/%s%s" % (TEMPLATE_DIR, f, SKEL_SUFFIX)] = "\n".join(_header(lang, f) + text.split("\n"))
        stats["code"] += 1
        stats["by_lang"][lang] = stats["by_lang"].get(lang, 0) + 1
        stats["replaced"] += st["replaced"]
        stats["decl"] += st["decl"]
        stats["gaps"] += st["gaps"]
        stats["unresolved"] += st["unresolved"]
        stats["stale"] += st["stale"]
        stats["generated"] += st["generated"]
        stats["test_mods"] += st.get("test_mods", 0)
    stats["other"] = [f for f in infra if lang_of(f) is None]

    for ex in pick_exemplars(groups, {"usable": usable}):
        containers = {e["handler_id"] for e in ex["group"]["entries"] if e["container"]}
        lang = lang_of(ex["source"])
        text, st = skeletonize(root, ex["source"], graph, lang, ctx, containers)
        name = "%s/entries/%s--%s--%s%s" % (TEMPLATE_DIR, ex["stack"], ex["kind"], ex["source"].rsplit("/", 1)[-1], SKEL_SUFFIX)
        out[name] = "\n".join(_header(lang, ex["source"], "入口样板：%s / %s（%d 个候选里选出，含 %d 个入口）"
                                      % (ex["stack"], ex["kind"], ex["candidates"], ex["entries"])) + text.split("\n"))
        ex["output"] = name
        stats["exemplars"].append(ex)
        stats["replaced"] += st["replaced"]
        stats["unresolved"] += ["%s (%s)" % (u, ex["source"]) for u in st["unresolved"]]
        stats["stale"] += ["%s (%s)" % (u, ex["source"]) for u in st["stale"]]
        stats["generated"] += st["generated"]

    infra_set = set(infra)
    mods_cfg = cfg.get("modules", [])
    unclassified = []
    for p, names in reach_groups.items():
        if p in infra_set or lang_of(p) is None or p not in usable:
            continue
        if module_of(p, mods_cfg) in reach_mods[p]:
            continue
        unclassified.append({"file": p, "groups": len(names), "examples": sorted(names)[:3]})
    unclassified.sort(key=lambda u: (-u["groups"], u["file"]))
    stats["unclassified"] = unclassified
    stats["entry_mods"] = {g["module"] for g in groups}
    stats["notes"] = {"active": len(notes), "draft": len(draft),
                      "orphan": sorted(k for k in notes if k not in ctx.get("seen", set()))}
    stats["modules"] = mods_cfg
    return out, stats


def group_unclassified(unc, modules, entry_mods):
    """未归类可达文件按所属模块归并 → [{"module", "files", "hits", "package", "examples"}]，按被触达的次数降序。
    package：这个模块是带清单文件的包，自己又没有入口——多半是内部框架层，整包算基础设施比逐个文件裁决省事。"""
    by = {}
    for u in unc:
        m = module_of(u["file"], modules)
        g = by.setdefault(m, {"module": m, "files": 0, "hits": 0, "examples": []})
        g["files"] += 1
        g["hits"] += u["groups"]
        g["examples"] = (g["examples"] + u["examples"])[:3]
    known = {m.get("path") for m in modules if isinstance(m, dict)}
    for g in by.values():
        g["package"] = g["module"] in known and g["module"] not in entry_mods
    return sorted(by.values(), key=lambda g: (-g["hits"], g["module"]))


NOTES_DEFAULT = """# 补注（NOTES）

代码模板里「什么时候用 / 如何用 / 遵循什么规范」的说明来自这里，是模板中唯一的人写内容。

- 键写成 `### 仓库相对路径::符号名`（写类名也可以，对全类生效）。
- 生成器只读 **生效区**；同一份代码 + 同一份补注，必得同一份模板。
- LLM 只能往 **草稿区** 写；审过的条目才挪进生效区（原样剪贴即可）。

## 生效区

## 草稿区（LLM 写这里，审过后挪到生效区）

"""


def template_readme(stats):
    by = stats["by_lang"]
    nt = stats["notes"]
    L = ["# 代码模板（自动生成）", "",
         "> 由 `kw.py template` 生成，勿手改。",
         "> 补注（什么时候用 / 如何用 / 遵循什么规范）写在 [NOTES.md](NOTES.md) 的生效区，重跑后并入；LLM 只能写草稿区。",
         "> 骨架文件带 `%s` 后缀，防止被构建与 lint 当成源码；复制使用时去掉后缀。" % SKEL_SUFFIX, ""]
    L.append("- 基础设施骨架：%d 个代码文件（%s）；另有 %d 个非代码基础设施文件，只在下方列路径。" % (
        stats["code"], "、".join("%s %d" % kv for kv in sorted(by.items())) or "无", len(stats["other"])))
    L.append("- 入口样板：%d 份。" % len(stats["exemplars"]))
    L.append("- 去掉函数体 %d 处；本就没有函数体的声明 %d 处；没能去掉的 %d 处。" % (
        stats["replaced"], stats["decl"], len(stats["unresolved"])))
    L.append("- 补注：生效区 %d 条，草稿区 %d 条待审，对不上符号的 %d 条。" % (
        nt["active"], nt["draft"], len(nt["orphan"])))
    L.append("- 缺注释的骨架符号：%d 个（见文末）。" % len(stats["gaps"]))
    if stats["generated"]:
        L.append("- 注解处理器生成的成员（Lombok 的 `@Data` 等）：%d 个，源码里没有，跳过。" % stats["generated"])
    if stats["stale"]:
        L.append("- 索引与文件对不上的节点：%d 个（索引过期，先跑 `codegraph sync`）。" % len(stats["stale"]))

    L += ["", "## 入口样板（新增一类入口时照着写）", "",
          "每个栈的每种入口选一个代表文件，去掉处理函数体；装配结构（路由注册、注解）保留。", "",
          "| 栈 | 入口种类 | 样板 | 取自 | 入口数 |", "|---|---|---|---|---|"]
    for e in stats["exemplars"]:
        name = e["output"].rsplit("/", 1)[-1]
        L.append("| %s | `%s` | [%s](entries/%s) | [%s](%s) | %d |" % (
            e["stack"], e["kind"], name, name, e["source"], md_path("../../" + e["source"]), e["entries"]))

    by_mod = {}
    pre = TEMPLATE_DIR + "/infra/"
    for rel in sorted(k for k in stats["outputs"] if k.startswith(pre)):
        f = rel[len(pre):-len(SKEL_SUFFIX)]
        by_mod.setdefault(module_of(f, stats["modules"]), []).append(f)
    L += ["", "## 基础设施骨架", ""]
    for m in sorted(by_mod):
        L += ["### %s" % m, ""]
        for f in by_mod[m]:
            L.append("- [%s](%s) ← [%s](%s)" % (f, md_path("infra/" + f + SKEL_SUFFIX), f, md_path("../../" + f)))
    if stats["other"]:
        L += ["", "### 非代码基础设施文件（不复制，按路径去看）", ""]
        for f in stats["other"][:400]:
            L.append("- [%s](%s)" % (f, md_path("../../" + f)))
        if len(stats["other"]) > 400:
            L.append("- … 另 %d 个" % (len(stats["other"]) - 400))

    L += ["", "## 未归类可达文件（确认点 ④）", "",
          "从入口沿调用链可达，但不属于入口所在模块、也没归为基础设施的文件。逐条裁决：归基础设施 / 属于业务 / 忽略——"
          "改 [wiki.json](../wiki.json) 的 `infra_globs` 或 `ignore_globs` 后重跑。", ""]
    unc = stats["unclassified"]
    if unc:
        pk = [g for g in group_unclassified(unc, stats["modules"], stats["entry_mods"]) if g["package"]]
        if pk:
            L += "**整包都没有入口的**（多半是内部框架层）——把整个包算基础设施最省事：在 [wiki.json](../wiki.json) 的 `infra_globs` 里加包目录，重跑：",
            L += ["- `%s/**`：%d 个文件，被入口触达 %d 次（%s）" % (g["module"], g["files"], g["hits"], "、".join(g["examples"]))
                  for g in pk[:12]]
            L.append("")
        L += ["| 触达它的入口组 | 文件 | 入口组示例 |", "|---|---|---|"]
        for u in unc[:150]:
            L.append("| %d | [%s](%s) | %s |" % (u["groups"], u["file"], md_path("../../" + u["file"]), "、".join(u["examples"])))
        if len(unc) > 150:
            L.append("| … | 另 %d 个 | |" % (len(unc) - 150))
    else:
        L.append("（空。）")

    gaps = sorted(stats["gaps"], key=lambda g: (-g["callers"], g["symbol"]))
    L += ["", "## 缺注释清单", "",
          "既没有现有注释、也没有补注的骨架符号；调用方越多越值得先补。", "",
          "| 调用方数 | 符号 |", "|---|---|"]
    for g in gaps[:300]:
        L.append("| %d | `%s` |" % (g["callers"], g["symbol"].replace("|", "\\|")))
    if len(gaps) > 300:
        L.append("| … | 另 %d 个 |" % (len(gaps) - 300))
    if nt["orphan"]:
        L += ["", "### 对不上符号的补注（键写错了，或该文件已不在基础设施路径里）", ""]
        for k in nt["orphan"][:50]:
            L.append("- `%s`" % k)
    if stats["stale"]:
        L += ["", "## 索引与文件对不上的节点", "",
              "索引给的行范围伸到了文件外面（文件改了、索引没跟上）：先跑 `codegraph sync` 再重跑本命令：", ""]
        for k in stats["stale"][:100]:
            L.append("- `%s`" % k.replace("|", "\\|"))
    if stats["unresolved"]:
        L += ["", "## 未能去除函数体的节点", "", "需要人工看一眼，确认里面没有业务实现：", ""]
        for k in stats["unresolved"][:100]:
            L.append("- `%s`" % k.replace("|", "\\|"))
    L.append("")
    return "\n".join(L)


def cmd_template(args):
    root, files, cfg, registry, graph = open_context(args)
    prev = root / ENTRIES_NAME
    if not prev.exists():
        raise KwError("缺 %s：先运行 kw.py entries --write" % ENTRIES_NAME)
    if graph is None:
        raise IndexUnavailable("没有可用的 CodeGraph 索引：骨架靠它定位函数体。先运行 codegraph init -y")
    groups = json.loads(prev.read_text(encoding="utf-8")).get("groups", [])
    mods_cfg = cfg.get("modules", [])
    out, stats = build_template(root, files, cfg, graph, groups)
    stats["outputs"] = sorted(out)
    out[TEMPLATE_DIR + "/README.md"] = template_readme(stats)
    out[TEMPLATE_DIR + "/manifest.json"] = stable_json({"kw_version": KW_VERSION, "files": sorted(out)})
    nt = stats["notes"]
    lines = [
        "基础设施路径命中 %d 个文件：代码 %d 个出骨架（%s），非代码 %d 个只列路径。" % (
            stats["infra"], stats["code"],
            "、".join("%s %d" % kv for kv in sorted(stats["by_lang"].items())) or "无", len(stats["other"])),
        "入口样板 %d 份；去掉函数体 %d 处，没能去掉 %d 处；折叠内联测试模块 %d 个。" % (
            len(stats["exemplars"]), stats["replaced"], len(stats["unresolved"]), stats["test_mods"]),
        "补注：生效区 %d 条，草稿区待审 %d 条，对不上符号 %d 条。" % (nt["active"], nt["draft"], len(nt["orphan"])),
        "未归类可达文件 %d 个（确认点 ④）；缺注释的骨架符号 %d 个。" % (len(stats["unclassified"]), len(stats["gaps"])),
    ]
    if stats["stale"]:
        lines.append("索引与文件对不上 %d 处：索引过期了，先跑 codegraph sync 再重跑。" % len(stats["stale"]))
    unc = stats["unclassified"]
    if unc:
        pk = [g for g in group_unclassified(unc, mods_cfg, stats["entry_mods"]) if g["package"]]
        if pk:
            lines.append("")
            lines.append("整包都没有入口、却被入口调用到的包 %d 个（多半是内部框架层）——整包算基础设施最省事，在 wiki.json 的 infra_globs 里加包目录：" % len(pk))
            for g in pk[:10]:
                lines.append("  %s/**   %d 个文件，被入口触达 %d 次" % (g["module"], g["files"], g["hits"]))
        lines.append("")
        lines.append("未归类可达文件 %d 个（确认点 ④），按触达它的入口组数排，前 25：" % len(unc))
        for u in unc[:25]:
            lines.append("  %4d  %s" % (u["groups"], u["file"]))
    gaps = sorted(stats["gaps"], key=lambda g: -g["callers"])
    lines.append("")
    lines.append("缺注释的骨架符号 %d 个（确认点 ⑤），按调用方数排，前 15：" % len(gaps))
    for g in gaps[:15]:
        lines.append("  %4d  %s" % (g["callers"], g["symbol"]))
    if not args.write:
        lines.append("")
        lines.append("（未写文件；确认后加 --write。完整报告会写进 %s/README.md）" % TEMPLATE_DIR)
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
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
    mf = root / TEMPLATE_DIR / "manifest.json"
    if mf.exists():
        try:
            old = json.loads(mf.read_text(encoding="utf-8")).get("files", [])
        except ValueError:
            old = []
        notes_real = (root / NOTES_NAME).resolve()
        for rel in old:
            victim = root / rel
            if rel not in out and victim.is_file() and victim.resolve() != notes_real:
                victim.unlink()
                removed.append(rel)
        base = root / TEMPLATE_DIR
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
