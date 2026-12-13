"""参数解析与轻协议出口：stdout 末行唯一 next_step、退出码 0/1/2、日志走 --log。

带 `--json` 时 stdout 是一个 JSON 对象（exit / next_step / human + 台账快照：phase、docs、
frontier、items），给 IDE、评估脚本和不读文案的测试用；不带时仍是人类可读摘要。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import sys
from pathlib import Path

from .cards import cmd_cards
from .confirm import cmd_check, cmd_confirm, cmd_finish, cmd_reopen
from . import gates, ledger as ledger_mod, questions
from .ledger import (
    DDError, EXIT_ERR, MODES, SHAPE_PRESETS, SKILL_NAME, STAGES, _arg_feature,
    default_log_path, ledger_path, load_ledger, question_stats, resolve_output_dir
)
from .lifecycle import cmd_init, cmd_kb_scan, cmd_manifest, cmd_phase, cmd_status
from .questions import cmd_frontier, cmd_q_add, cmd_q_answer
from utils import next_step, setup_logging


LOG = logging.getLogger(SKILL_NAME)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help="目标库根目录（默认 CWD）")
    common.add_argument("-o", "--output-dir", default=argparse.SUPPRESS,
                        help="执行产物目录（默认 <当前工作空间>/docs/agentspace/design-doc-writer）")
    common.add_argument("--log", default=argparse.SUPPRESS, help="日志文件（默认 <out_dir>/dd.log）")
    common.add_argument("--feature", default=argparse.SUPPRESS, help="特性 slug（多特性隔离，默认当前活跃特性）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="stdout 输出一个 JSON 对象（exit / next_step / human + 台账快照）")

    p = argparse.ArgumentParser(prog="dd.py", description="design-doc-writer 台账/门禁 CLI（退出码：0 完成/1 流转信号/2 异常）")
    p.add_argument("--repo", default=".", help="目标库根目录（默认 CWD；子命令前后均可传）")
    p.add_argument("-o", "--output-dir", default=None,
                   help="执行产物目录（默认 <当前工作空间>/docs/agentspace/design-doc-writer；子命令前后均可传）")
    p.add_argument("--log", default=None, help="日志文件（默认 <out_dir>/dd.log）")
    p.add_argument("--feature", default=None, help="特性 slug（多特性隔离，默认当前活跃特性；子命令前后均可传）")
    p.add_argument("--json", action="store_true",
                   help="stdout 输出一个 JSON 对象：exit、next_step、human（人类可读原文）与台账快照（phase、docs、frontier、items）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", parents=[common], help="建台账（同特性已存在则恢复模式，异特性独立隔离）")
    s.add_argument("--shape", choices=list(SHAPE_PRESETS), default="api",
                   help="项目形态，预置章节清单（默认 api）")
    s.add_argument("--mode", choices=list(MODES), default="full",
                   help="文档模式：full=需求分析+详细设计（默认），single=轻量单文档（仅详细设计）")
    s.add_argument("--analysis-doc", default=None, help="分析文档路径（默认 <out_dir>/design/<feature>/requirements-analysis.md）")
    s.add_argument("--design-doc", default=None, help="设计文档路径（默认 <out_dir>/design/<feature>/design.md）")
    s.add_argument("--adrs-dir", default=None, help="ADR 目录（默认 <out_dir>/adr）")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("kb-scan", parents=[common], help="探测目标库知识库、规范文档与领域术语表，登记补充参考文档")
    s.add_argument("--openwiki", action="store_true", help="环境有 openwiki MCP 时自报")
    s.add_argument("--standards", action="append", default=None, metavar="PATH",
                   help="登记规范文档路径（可多次；相对路径按目标库根解析，重扫保留手动项）")
    s.add_argument("--context", action="append", default=None, metavar="PATH",
                   help="登记领域术语表路径（如 CONTEXT.md；可多次，相对路径按目标库根解析，重扫保留手动项）")
    s.add_argument("--ref", action="append", default=None, metavar="PATH",
                   help="登记补充参考文档路径（PRD / 接口约定等；可多次，相对路径按目标库根解析，重扫保留手动项）")
    s.set_defaults(func=cmd_kb_scan)

    s = sub.add_parser("cards", parents=[common], help="关联知识卡：按 tag 或业务域检索 knowledge/cards/index.md（自动按工作区词表展开别名），经用户确认后落账")
    s.add_argument("--tags", default=None, metavar="TAGS",
                   help="检索：从需求提取的关键 tag，逗号分隔（3~8 个短词；exit 1 = 有候选待确认）")
    s.add_argument("--domain", default=None, metavar="DOMAIN",
                   help="按业务域检索（id / 显示名 / 工作区别名，可单独使用或与 --tags 合并）")
    s.add_argument("--workspace", default=None, metavar="PATH",
                   help="工作区配置文件 kw-workspace.json（覆盖 knowledge/wiki.json 的 workspace，用于展开词表别名与业务域别名）")
    s.add_argument("--use", default=None, metavar="IDS",
                   help="确认：用户确认关联的卡片 id，逗号分隔（索引里现有的卡都能加，不限于候选）")
    s.add_argument("--none", action="store_true", help="确认：无关联（候选全不相关 / 被否决 / 用户明确不要）")
    s.add_argument("--because", default=None, help="用户确认原话摘要（--use / --none 必填，审计留痕）")
    s.set_defaults(func=cmd_cards)

    s = sub.add_parser("q-add", parents=[common], help="追加问题（LLM 判断，脚本记账）")
    s.add_argument("--dimension", default=None, help="维度枚举（见 SKILL.md）")
    s.add_argument("--title", default=None)
    s.add_argument("--body", default=None)
    s.add_argument("--recommendation", default=None, help="推荐答案（每题必附）")
    s.add_argument("--depends-on", default=None, help="依赖的问题 id，逗号分隔")
    s.add_argument("--facts", default=None, help="自查所得事实（非问用户）")
    s.add_argument("--stage", choices=list(STAGES), default=None,
                   help="问题所属拷问阶段（requirements|design；默认按当前 phase 自动推断）")
    s.add_argument("--batch", default=None,
                   help="批量 JSON（对象数组，按依赖顺序）：文件路径，或 - 读 stdin；条目带 id 表示修订该 open 问题")
    s.set_defaults(func=cmd_q_add)

    s = sub.add_parser("q-answer", parents=[common], help="记录用户决策、延期或裁剪（支持 --batch 批量）")
    s.add_argument("id", nargs="?", default=None, help="问题 id（Qxxx；使用 --batch 时不传）")
    s.add_argument("--answer", default=None, help="用户决策文本")
    s.add_argument("--defer", action="store_true", help="延期该问题（清除已有 ADR 分配）")
    s.add_argument("--drop", action="store_true", help="裁剪该问题（移出范围，不再阻塞下游与门禁，清除已有 ADR 分配）")
    s.add_argument("--reason", default=None, help="延期/裁剪原因（--defer / --drop 必填）")
    s.add_argument("--adr", action="store_true", help="该决策过 ADR 三重门，分配 ADR 文件路径")
    s.add_argument("--adr-slug", default=None, help="ADR 文件名 slug（小写 ascii）")
    s.add_argument("--no-adr", action="store_true",
                   help="清除该问题已有的 ADR 分配（决策不再需要 ADR；与 --adr 互斥）")
    s.add_argument("--batch", default=None, help="批量回答 JSON（对象数组，原子提交）：文件路径，或 - 读 stdin")
    s.set_defaults(func=cmd_q_answer)

    s = sub.add_parser("frontier", parents=[common], help="计算本轮可问问题（exit 1=还有待办）")
    s.set_defaults(func=cmd_frontier)

    s = sub.add_parser("phase", parents=[common], help="阶段转移（合法边校验）")
    s.add_argument("name", help="目标阶段")
    s.add_argument("--reason", default=None,
                   help="跳过设计拷问理由（仅 full 模式 design-grilling→design-doc 且零新增设计问题时使用）")
    s.set_defaults(func=cmd_phase)

    s = sub.add_parser("manifest", parents=[common], help="裁剪设计文档章节清单")
    s.add_argument("--enable", default=None, help="启用章节 id，逗号分隔")
    s.add_argument("--disable", default=None, help="停用章节 id，逗号分隔")
    s.add_argument("--reason", default=None, help="裁剪理由（必填）")
    s.set_defaults(func=cmd_manifest)

    s = sub.add_parser("status", parents=[common], help="台账状态（中断恢复入口）")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("check", parents=[common], help="文档门禁")
    s.add_argument("--doc", choices=("analysis", "design", "all"), default=None,
                   help="检查对象（默认按 phase 推断）")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("confirm", parents=[common], help="Draft→Confirmed（唯一通道，先跑门禁）")
    s.add_argument("--doc", required=True, choices=("analysis", "design"))
    s.add_argument("--because", required=True, help="用户确认原话摘要（审计留痕）")
    s.set_defaults(func=cmd_confirm)

    s = sub.add_parser("reopen", parents=[common], help="审计重开：解除已确认文档或 done 终态锁定并回写 Draft")
    s.add_argument("--doc", choices=("analysis", "design"), default=None,
                   help="目标文档（默认优先重开 design，否则 analysis；重开 analysis 连锁降级已确认的 design）")
    s.add_argument("--reason", required=True, help="重开修订理由（审计留痕）")
    s.set_defaults(func=cmd_reopen)

    s = sub.add_parser("finish", parents=[common], help="终态：确认校验+交付摘要")
    s.set_defaults(func=cmd_finish)
    return p


def _snapshot(repo: Path, feat) -> dict:
    """--json 附带的快照：最近一次的 frontier 与门禁项，加上台账现状；台账读不了就只给能给的。"""
    snap: dict = {}
    if questions.LAST_FRONTIER:
        snap.update(questions.LAST_FRONTIER)
    if gates.LAST_ITEMS:
        snap["items"] = [{"level": i.level, "code": i.code, "doc": i.doc, "msg": i.msg, "hint": i.hint}
                         for i in gates.LAST_ITEMS]
    try:
        ledger = load_ledger(repo, feat)
    except DDError:
        return snap
    snap.update({"feature": ledger["project"]["feature"], "phase": ledger["phase"],
                 "mode": ledger.get("mode", "full"),
                 "docs": {k: d["status"] for k, d in ledger["docs"].items()},
                 "questions": {k: v for k, v in question_stats(ledger).items() if v}})
    if ledger["kb"].get("cards"):
        snap["cards"] = ledger["kb"]["cards"]
    return snap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # argparse 错误发生在日志重定向前，保证 usage 可见（stdout 为空、usage 走
    # stderr、exit 2——这是协议记录在案的例外，见 SKILL.md 退出码表；--json 下同样如此）
    parser = build_parser()
    args = parser.parse_args(argv)

    repo = Path(getattr(args, "repo", ".")).resolve()
    out_dir = resolve_output_dir(getattr(args, "output_dir", None))
    prev_out_dir = ledger_mod._ACTIVE_OUT_DIR
    ledger_mod._ACTIVE_OUT_DIR = out_dir
    try:
        log = Path(getattr(args, "log", None) or default_log_path(repo))
        feat = _arg_feature(args)
        as_json = bool(getattr(args, "json", False))
        questions.LAST_FRONTIER = {}   # 同进程多次调用 main（测试）时不带上一次的快照
        gates.LAST_ITEMS = []
        # 阶段 0 只读探测：无台账的 status 不创建产物目录树（--log 显式指定除外）
        try:
            probe_has_ledger = ledger_path(repo, feat).is_file()
        except DDError:
            probe_has_ledger = False
        probe_only = (args.cmd == "status" and getattr(args, "log", None) is None
                      and not probe_has_ledger)

        human = io.StringIO()
        # --json 时人类可读文本进 human 字段，否则照常打到 stdout
        out = human if as_json else sys.stdout
        try:
            setup_logging(SKILL_NAME, log, create_dirs=not probe_only)
        except OSError as e:
            code, nxt = EXIT_ERR, "检查 --log 路径与权限后重试"
            with contextlib.redirect_stdout(out):
                print(f"错误: 日志初始化失败：{e}")
        else:
            with contextlib.redirect_stdout(out):
                try:
                    LOG.info(f"[cmd] dd.py {' '.join(argv)}  repo={repo}  out_dir={out_dir}")
                    code, nxt = args.func(args, repo)
                except DDError as e:
                    print(f"错误: {e.msg}")
                    nxt = e.next_ or "按 SKILL.md 工作流修正后重试"
                    code = EXIT_ERR
                except OSError as e:
                    print(f"错误: IO 失败：{e}")
                    nxt = "检查路径/权限/磁盘后重试"
                    code = EXIT_ERR
                except Exception as e:  # noqa: BLE001 - 顶层兜底
                    LOG.exception("未预期异常")
                    print(f"错误: 未预期异常：{e}（详见日志 {log}）")
                    nxt = "查看日志定位；这是 bug 请回报"
                    code = EXIT_ERR
        # 日志里留一份结构化的收尾（评估脚本与排障用）：退出码、这次门禁的 FAIL / WARN 码、下一步
        LOG.info("[exit] %s fail=%s warn=%s next=%s", code,
                 [i.code for i in gates.LAST_ITEMS if i.level == "FAIL"],
                 [i.code for i in gates.LAST_ITEMS if i.level == "WARN"], nxt[:120])
        if not as_json:
            next_step(nxt)   # 日志初始化失败的分支也要收尾这一行（协议：末行唯一 next_step）
        if as_json:
            envelope = {"cmd": args.cmd, "exit": code, "next_step": nxt, "out_dir": str(out_dir), "human": human.getvalue().strip()}
            envelope.update(_snapshot(repo, feat))
            print(json.dumps(envelope, ensure_ascii=False, indent=2))
        return code
    finally:
        ledger_mod._ACTIVE_OUT_DIR = prev_out_dir
