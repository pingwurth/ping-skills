"""统一 CLI 脚手架(单入口 fbf.py 的子命令框架)。

main 收敛子命令样板: argparse 子命令树、日志初始化、异常到 failed 协议块的转换、
Decision → next_step → emit → exit_code。协议驱动的处理器(handlers.cmd_*)只需返回
(Decision, EmitContext); status / runs / report 直接打印、不发协议块。

    StepError : 可预期错误(输入不合法 / 状态缺失 / 错序或被拒的提交) → exit 3
    其余异常 : 内部错误 → exit 2
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from . import config, protocol, transitions
from .handlers import StepError, internal_error
from .logutil import setup_logger
from .models import Decision, Route
from .submits import KINDS

PLAIN_COMMANDS = ("status", "runs", "report")


class _UsageError(Exception):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class _ProtocolParser(argparse.ArgumentParser):
    """error() 不 SystemExit —— 交给 main 转成 exit-3 协议块。"""

    def error(self, message: str):  # type: ignore[override]
        raise _UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _ProtocolParser(
        prog=config.ENTRY_FILENAME,
        description="function-bug-finder 确定性引擎(NEXT_STEP 协议驱动): 给一个函数做三轮找 bug")
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("start", help="开始一次运行: 定位函数、冻结知识清单、建运行目录")
    p.add_argument("--function", required=True, help="函数名或 Class.method(不收文件、类、包、路径)")
    p.add_argument("--repo", default=None, help="被审仓库目录(缺省当前目录)")
    p.add_argument("--run-dir", default=None, help="指定运行目录(缺省新建)")
    p.add_argument("--force", action="store_true", help="已有未完成运行时不拦, 直接新建")

    p = sub.add_parser("resume", help="路由器: 按状态机派生下一步")
    p.add_argument("--run-dir", default=None)

    p = sub.add_parser("submit", help="提交工作产物")
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--file", required=True, help="提交文件路径")
    p.add_argument("--run-dir", default=None)
    p.add_argument("--round", default=None, help="check 提交: checklist 或 pitfalls")
    p.add_argument("--item", default=None, help="check 提交: 审查项 / 踩坑项的 id")

    p = sub.add_parser("answer", help="落地用户对 ask_user 的答复")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--key", required=True, choices=config.QUESTION_KEYS)
    p.add_argument("--choice", required=True)
    p.add_argument("--value", default=None, help="选项需要编号时填编号(多个用逗号分隔)")

    p = sub.add_parser("status", help="查看运行状态(直接输出)")
    p.add_argument("--run-dir", default=None)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("runs", help="列出当前仓库的全部运行(直接输出)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("report", help="从台账重新渲染报告(直接输出)")
    p.add_argument("--run-dir", default=None)
    return parser


def _emit(decision: Decision, run_dir: Optional[Path], name: str = config.ENTRY_FILENAME) -> None:
    rc = transitions.RouteContext(run_dir=run_dir)
    payload = protocol.payload_from_decision(name, decision,
                                             transitions.build_next_step(decision, rc))
    protocol.emit(payload)


def _pre_run_dir(cmd: str, args) -> Optional[Path]:
    """handler 执行前能确定的运行目录(只为把日志前置捕获)。"""
    explicit = getattr(args, "run_dir", None)
    if explicit:
        return Path(explicit).resolve()
    if cmd == "submit":
        from .state import resolve_run_dir
        try:
            return resolve_run_dir(None, Path.cwd())
        except OSError:
            return None
    return None


def _relax_stdio() -> None:
    """stdout / stderr 编不了某个字符时用 ? 顶替: 协议块宁可缺字, 也不能断成半截。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (ValueError, OSError):      # 被测试框架之类替换过的流
                pass


def main(argv: Optional[list] = None) -> int:
    _relax_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if not getattr(args, "cmd", None):
            parser.error("缺少子命令(start/resume/submit/answer/status/runs/report)")
    except _UsageError as err:
        decision = Decision(status="failed", exit_code=config.EXIT_STATE, summary=f"用法错误: {err.message}",
                            route=Route.ASK_USER, reason="参数不合法",
                            question=f"用法错误: {err.message}\n查看帮助: {config.ENTRY_FILENAME} --help")
        _emit(decision, None)
        return decision.exit_code

    from . import handlers

    cmd = args.cmd
    handler = getattr(handlers, f"cmd_{cmd}")
    if cmd in PLAIN_COMMANDS:
        try:
            return handler(args)
        except StepError as err:
            print(err.decision.summary, file=sys.stderr)
            return err.decision.exit_code
        except Exception as exc:  # noqa: BLE001 - 兜底: 直接输出的命令用 stderr + exit 2
            print(f"脚本内部错误: {exc}", file=sys.stderr)
            return config.EXIT_ERROR

    pre_rd = _pre_run_dir(cmd, args)
    if pre_rd is not None and (pre_rd / config.STATE_FILENAME).is_file():     # 只认已有的运行目录
        try:
            setup_logger(cmd, pre_rd)
        except OSError:
            pass

    run_dir = None
    try:
        decision, ectx = handler(args)
        run_dir = ectx.run_dir
    except StepError as err:
        decision = err.decision
    except Exception as exc:  # noqa: BLE001 - 兜底: 任何未捕获异常都转协议块
        decision = internal_error(exc)

    if run_dir is not None:
        try:
            setup_logger(cmd, run_dir)
        except OSError:
            pass

    name = f"{config.ENTRY_FILENAME} {cmd}"
    try:
        _emit(decision, run_dir, name)
    except ValueError as exc:
        # 出口处的提示词禁用词拦截(guard_text): 错误说明自身不带禁用词, 可以安全下发
        decision = internal_error(exc)
        try:
            _emit(decision, run_dir, name)
        except Exception:  # noqa: BLE001 - 连内部错误块都发不出去: 给一个纯 ASCII 的完整块
            print("\n" + config.NEXT_STEP_BEGIN_MARKER
                  + '\n{"status": "failed", "exit_code": 2, "summary": "protocol emit failed",'
                  + ' "artifacts": [], "next_step": {"type": "ask_user", "reason": "emit failed",'
                  + ' "question": "protocol emit failed"}}\n' + config.NEXT_STEP_END_MARKER)
            return config.EXIT_ERROR
    return decision.exit_code
