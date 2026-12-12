"""命令行入口：argparse 与分发。"""

from __future__ import annotations

import argparse
import sys

from .util import KwError
from .stacks import cmd_ontology, cmd_stack
from .entries import cmd_entries
from .pages import cmd_pages
from .cards import cmd_cards
from .ledger import cmd_ledger
from .rules import cmd_rules
from .template import cmd_template
from .stale import cmd_stale
from .doctor import cmd_doctor
from .render import cmd_render
from .resolve import cmd_resolve


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    reconfigure = getattr(sys.stdout, "reconfigure", None)   # 非 UTF-8 的输出流（Windows 中文系统的 GBK 管道）碰到编不了的字符换成 ?，
    if reconfigure:                                          # 不 UnicodeEncodeError 裸栈；stderr 本来就是 backslashreplace
        reconfigure(errors="replace")
    ap = argparse.ArgumentParser(prog="kw", description="knowledge-wiki 的确定性引擎")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("stack", help="识别技术栈与模块，提议扫描器与默认角色")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", action="store_true", help="确认后写出 knowledge/wiki.json")
    p.add_argument("--force", action="store_true", help="覆盖已存在的配置")
    p.set_defaults(fn="cmd_stack")
    p = sub.add_parser("entries", help="扫描全部功能入口，写 entries.json 并与上次做差")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", action="store_true", help="落盘 knowledge/entries/entries.json")
    p.set_defaults(fn="cmd_entries")
    p = sub.add_parser("pages", help="生成入口索引 knowledge/entries/（只重写内容有变化的）")
    p.add_argument("--repo", default=".")
    p.add_argument("--write", action="store_true")
    p.set_defaults(fn="cmd_pages")
    p = sub.add_parser("cards", help="知识卡片：功能登记表、卡片状态、证据指纹与卡片索引；--brief <id> 出给 agent 的 brief")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", action="store_true",
                   help="没有登记表就落默认提议；否则给新卡记指纹、修行号漂移、重写卡片索引")
    p.add_argument("--brief", metavar="ID", help="打印这个功能的 brief")
    p.add_argument("--legacy", action="store_true",
                   help="只在 evidence.json 丢了之后用：缺第 10、11 节的九节老卡按老骨架对待，--write 给它们盖回戳")
    p.add_argument("--by", choices=("package", "route"), help="没有登记表时按规则分派一份草案：package = 模块 × 域，route = 路由的前两段")
    p.add_argument("--workspace", metavar="PATH", help="工作区配置 kw-workspace.json（覆盖 wiki.json 的 workspace）")
    p.set_defaults(fn="cmd_cards")
    p = sub.add_parser("resolve", help="把用户点的功能对到登记表上：功能 id、业务域、入口名或标题里的词 → 功能、入口与卡片状态")
    p.add_argument("--repo", default=".")
    p.add_argument("--workspace", metavar="PATH", help="工作区配置 kw-workspace.json（覆盖 wiki.json 的 workspace）")
    p.add_argument("queries", nargs="*", metavar="功能", help="功能 id、业务域、入口名、HTTP 路由，或标题 / 入口名里的词")
    p.set_defaults(fn="cmd_resolve")
    p = sub.add_parser("ontology", help="本体：概念类型与关系，这个仓库各技术栈的入口种类 / 角色绑到了哪一类（只看不写）")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="列出全部技术栈的绑定（默认只列这个仓库认出的栈）")
    p.set_defaults(fn="cmd_ontology")
    p = sub.add_parser("ledger", help="依赖台账：功能与契约、表、主题、缓存、外部系统、前端调后端之间的依赖，每条带证据与来源；--feature <id> 看一个功能的切片；--merge 出跨仓库合并视图")
    p.add_argument("--repo", default=".")
    p.add_argument("--workspace", metavar="PATH", help="工作区配置 kw-workspace.json（覆盖 wiki.json 的 workspace）：本仓库没有提供方的契约到别的仓库找、前端页面对到别的仓库的路由")
    p.add_argument("--merge", action="store_true", help="跨仓库合并视图：只读工作区清单里各仓库已提交的 ledger.json，在工作区文件旁写出 workspace-ledger.json / .md")
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", action="store_true", help="落盘 knowledge/ledger.json 与 ledger.md（--merge 时落盘到工作区文件旁）")
    p.add_argument("--feature", metavar="ID", help="只打印这个功能的依赖切片")
    p.set_defaults(fn="cmd_ledger")
    p = sub.add_parser("rules", help="架构治理规则：6 种内置规则 + 基线冻结（前 5 种只读已提交 JSON，CI 无需索引；有新增违规退出码 1）")
    p.add_argument("--repo", default=".")
    p.add_argument("--workspace", metavar="PATH", help="工作区配置 kw-workspace.json（覆盖 wiki.json 的 workspace，提供规则参数）")
    p.add_argument("--freeze", action="store_true", help="把当前违规冻成基线（默认预览，加 --write 落盘 knowledge/rules-baseline.json）")
    p.add_argument("--write", action="store_true", help="配合 --freeze 落盘 knowledge/rules-baseline.json")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn="cmd_rules")
    p = sub.add_parser("template", help="生成代码模板：模块 × 角色各一份，加没归角色的文件等报告")
    p.add_argument("--repo", default=".")
    p.add_argument("--write", action="store_true")
    p.set_defaults(fn="cmd_template")
    p = sub.add_parser("stale", help="叙事层保鲜：比对 OpenWiki 证据指纹，列出过期页")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn="cmd_stale")
    p = sub.add_parser("doctor", help="体检：工具、索引、各层状态、接线、链接")
    p.add_argument("--repo", default=".")
    p.add_argument("--workspace", metavar="PATH", help="工作区配置 kw-workspace.json（覆盖 wiki.json 的 workspace）")
    p.add_argument("--json", action="store_true")
    p.add_argument("--preflight", action="store_true", help="只查工具与仓库")
    p.set_defaults(fn="cmd_doctor")
    p = sub.add_parser("render", help="接线：AGENTS 路由块等；默认只出 diff")
    p.add_argument("--repo", default=".")
    p.add_argument("--write", action="store_true")
    p.add_argument("--makefile", action="store_true", help="顺带加 wiki-* 目标")
    p.add_argument("--claude-md", action="store_true", help="没有 CLAUDE.md 时建一个只有 @AGENTS.md 指针的（冷启动仓库）")
    p.set_defaults(fn="cmd_render")
    p = sub.add_parser("refresh", help="保鲜：先出这一轮入口对登记表、卡片与依赖台账的影响；--write 再按顺序重生成（入口 → 索引页 → 模板 → 接线 → 台账 → 卡片）")
    p.add_argument("--repo", default=".")
    p.add_argument("--workspace", metavar="PATH", help="工作区配置 kw-workspace.json（覆盖 wiki.json 的 workspace）")
    p.add_argument("--write", action="store_true")
    p.add_argument("--force", action="store_true", help="重生成会让登记表多出「认不出 / 有歧义」的写法时照常写（默认停下，先改登记表）")
    p.set_defaults(fn="cmd_refresh")
    p = sub.add_parser("selftest", help="自检：临时目录里搭夹具仓，把全部子命令跑一遍")
    p.set_defaults(fn="cmd_selftest")
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 2
    try:
        if args.fn == "cmd_selftest":        # 自检要调用 main 本身：延迟引入，避免循环 import
            from .selftest import cmd_selftest
            return cmd_selftest(args)
        return COMMANDS[args.fn](args)
    except KwError as e:
        sys.stderr.write("kw: %s\n" % e)
        return 3


def cmd_refresh(args):
    """保鲜的确定性部分：入口 → 索引页 → 代码模板 → 接线 → 依赖台账 → 卡片，按顺序重生成；落盘前先把这一轮入口对登记表、卡片与台账的影响算给人看。
    空跑只出影响；--write 才写，每一步起一个 kw.py 子进程（子命令之间不互相调用，照旧靠盘上的文件交接）。
    重生成会让登记表多出「认不出 / 有歧义」的写法时 --write 停下：先照预演改 cards.json、空跑核对无误再来，确认要带着它们重生成加 --force。
    卡片里要人判断的（登记表怎么改、哪张卡重写）与叙事层照旧走 references/refresh.md。"""
    import os
    import subprocess
    from .cards import registry_impact
    from .entries import index_entries
    from .ledger import build as build_ledger, delta, previous
    from .stacks import open_context
    from .util import CARDS_NAME, KW_HOME
    from .workspace import find as find_workspace
    root, files, cfg, registry, graph = open_context(args)
    ws = find_workspace(args, cfg, root)
    scan = index_entries(root, files, cfg, registry, graph)
    doc, old, d, had = scan["doc"], scan["old"], scan["diff"], scan["old"].get("groups") or []
    out = ["保鲜预演（未写文件；确认后加 --write）：" if not args.write else "保鲜："]
    if had:
        out.append("  入口 %d → %d 条；索引页 %d → %d；新增 %d，移除 %d，内容变化 %d，仅行号变化 %d；新页 %d，消失的页 %d" % (
            sum(len(g["entries"]) for g in had), sum(len(g["entries"]) for g in doc["groups"]), len(had), len(doc["groups"]),
            len(d["added"]), len(d["removed"]), len(d["changed"]), len(d["moved"]), len(d["groups_new"]), len(d["groups_gone"])))
    else:
        out.append("  入口：还没有索引，这一次扫出 %d 条、%d 页" % (sum(len(g["entries"]) for g in doc["groups"]), len(doc["groups"])))
    if scan["gone"]:
        out.append("  移除的 %d 条去哪了：" % len(scan["gone"]))
        out += ["    - %s %s（%s:L%s）：%s" % (e["kind"], e["handler"] or e["trigger"][:60], e["file"].rsplit("/", 1)[-1], e["line"], why)
                for e, why in scan["gone"][:15]]
        if len(scan["gone"]) > 15:
            out.append("    … 另 %d 条，kw.py entries 逐条看" % (len(scan["gone"]) - 15))
    if scan["moved"]:
        out.append("  消失的页里 %d 页的入口挪到了别的页（cards --write 会把卡片的入口索引页链接改指过去）：%s" % (
            len(scan["moved"]), "、".join("%s → %s" % tuple(p.rsplit("/", 1)[-1] for p in kv) for kv in sorted(scan["moved"].items())[:6])))
    impact = registry_impact(root, doc["groups"], [t.get("id") for t in cfg.get("tiers", [])], doc["page_moves"], ws=ws)
    if impact is None:
        out.append("  对登记表与卡片的影响：还没有 %s，算不了，也不替你建（确认点 ③，见 references/cards.md）" % CARDS_NAME)
    else:
        out.append("  对登记表与卡片的影响（按这一轮的入口算）：" + ("" if impact[0] else "无"))
        out += impact[0]
    run_ledger = graph is not None and impact is not None      # 功能级的边要索引里的调用边、要登记表；缺一样台账这一步跳过
    if run_ledger:
        led = build_ledger(root, files, cfg, registry, graph, doc["groups"], ws=ws)
        d = delta(led, previous(root))
        out.append("  对依赖台账的影响：" + ("还没有 ledger.json，这一轮建第一份" if d is None else
                                           "新增 %d 条边，移除 %d 条；依赖切片变了的功能 %d 个（写过的卡要核第 10、11 节）"
                                           % (len(d["added"]), len(d["removed"]), len(d["changed"]))))
    if not args.write:
        out.append("  依次会跑：entries → pages → template → render" + (" → ledger" if run_ledger else "")
                   + ("" if impact is None else " → cards"))
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    if impact is not None and impact[1] and not args.force:
        out.append("没有写：重生成会让登记表多出「认不出 / 有歧义」的写法。先照上面的预演改 %s（kw.py refresh 再空跑核对），"
                   "确认要带着它们重生成加 --force。" % CARDS_NAME)
        sys.stdout.write("\n".join(out) + "\n")
        return 1
    kw = [sys.executable, str(KW_HOME / "scripts" / "kw.py")]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")      # 子进程的输出按 UTF-8 解码：中文系统的管道默认不是 UTF-8
    ws_flag = ["--workspace", args.workspace] if getattr(args, "workspace", None) else []
    # 台账排在 cards 前面：cards 的状态表与盖戳要对着这一轮的台账看——排在后面的话，台账变了的卡要等下一遍才报过期
    steps = [("entries", ("entries.json：", "与上次比较")), ("pages", ("索引页", "落盘：")), ("template", ("角色模板", "落盘：")),
             ("render", ("已写入：",))] + ([("ledger", LEDGER_LINES)] if run_ledger else []) \
        + ([] if impact is None else [("cards", CARD_LINES)])
    rc, stopped = 0, ""
    for name, keep in steps:
        extra = ws_flag if name in ("ledger", "cards") else []
        done = subprocess.run(kw + [name, "--repo", str(root), "--write"] + extra, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace", env=env)
        text = (done.stdout or "").strip()
        picked = [ln.strip() for ln in text.split("\n") if ln.startswith(keep)]
        out.append("  %s：%s" % (name, " ｜ ".join(picked) if picked and done.returncode == 0 else text.replace("\n", "\n      ")))
        if done.returncode:
            rc, stopped = done.returncode, name
            if name != "cards":          # 上游没写成，后面的没有意义；cards 非零是要人处理（过期、没归功能、登记表写错），输出已经印了
                break
    out.append("都写完了。" if not rc else "有要人处理的：看上面 cards 那一段，处置见 references/refresh.md。" if stopped == "cards"
               else "%s 那一步没写成（退出码 %d）：看上面那一段，修好后重跑。" % (stopped, rc))
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if rc else 0


# refresh 里 cards 那一步没事时只留的几行：有了要人处理的（退出码非零）才把整段印出来
CARD_LINES = ("知识卡片：", "合计：", "已写入：", "缺卡清单：", "卡片索引：", "  登记表", "  待盖戳", "  问题清单", "  孤儿卡",
              "  位置不对", "  老骨架", "  缺标签", "  缺卡 ", "  卡片索引落后", "  依赖台账变了", "  没记依赖台账摘要", "  没归业务域", "  业务域：")

# refresh 里 ledger 那一步没事时只留的几行
LEDGER_LINES = ("依赖台账：", "  节点：", "  边：", "  功能 ", "  与上次比较", "  已写入", "  工作区的别的仓库", "  没归业务域")


COMMANDS = {
    "cmd_refresh": cmd_refresh,
    "cmd_stack": cmd_stack,
    "cmd_ontology": cmd_ontology,
    "cmd_entries": cmd_entries,
    "cmd_pages": cmd_pages,
    "cmd_cards": cmd_cards,
    "cmd_ledger": cmd_ledger,
    "cmd_rules": cmd_rules,
    "cmd_resolve": cmd_resolve,
    "cmd_template": cmd_template,
    "cmd_stale": cmd_stale,
    "cmd_doctor": cmd_doctor,
    "cmd_render": cmd_render,
}
