"""命令行入口：argparse 与分发。"""

from __future__ import annotations

import argparse
import sys

from .util import KwError
from .stacks import cmd_stack
from .entries import cmd_entries
from .pages import cmd_pages
from .cards import cmd_cards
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
    p = sub.add_parser("cards", help="知识卡片：功能登记表、卡片状态与证据指纹；--brief <id> 出给 agent 的 brief")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", action="store_true",
                   help="没有登记表就落默认提议；否则给新卡记指纹、修行号漂移")
    p.add_argument("--brief", metavar="ID", help="打印这个功能的 brief")
    p.add_argument("--legacy", action="store_true",
                   help="只在 evidence.json 丢了之后用：缺第 10、11 节的九节老卡按老骨架对待，--write 给它们盖回戳")
    p.add_argument("--by", choices=("package", "route"), help="没有登记表时按规则分派一份草案：package = 模块 × 域，route = 路由的前两段")
    p.set_defaults(fn="cmd_cards")
    p = sub.add_parser("resolve", help="把用户点的功能对到登记表上：功能 id、入口名或标题里的词 → 功能、入口与卡片状态")
    p.add_argument("--repo", default=".")
    p.add_argument("queries", nargs="*", metavar="功能", help="功能 id、入口名、HTTP 路由，或标题 / 入口名里的词")
    p.set_defaults(fn="cmd_resolve")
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
    p.add_argument("--json", action="store_true")
    p.add_argument("--preflight", action="store_true", help="只查工具与仓库")
    p.set_defaults(fn="cmd_doctor")
    p = sub.add_parser("render", help="接线：AGENTS 路由块等；默认只出 diff")
    p.add_argument("--repo", default=".")
    p.add_argument("--write", action="store_true")
    p.add_argument("--makefile", action="store_true", help="顺带加 wiki-* 目标")
    p.add_argument("--claude-md", action="store_true", help="没有 CLAUDE.md 时建一个只有 @AGENTS.md 指针的（冷启动仓库）")
    p.set_defaults(fn="cmd_render")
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


COMMANDS = {
    "cmd_stack": cmd_stack,
    "cmd_entries": cmd_entries,
    "cmd_pages": cmd_pages,
    "cmd_cards": cmd_cards,
    "cmd_resolve": cmd_resolve,
    "cmd_template": cmd_template,
    "cmd_stale": cmd_stale,
    "cmd_doctor": cmd_doctor,
    "cmd_render": cmd_render,
}
