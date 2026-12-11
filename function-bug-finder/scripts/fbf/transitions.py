"""声明式路由: 把 Decision.route 解析成协议块里的 next_step 对象。

单入口世界里路由目标恒为 fbf.py + 子命令:
    - RESUME   → run_script {script, params}
    - DO_WORK  → {instructions, context, output, shape, submit}
    - FINISH   → deliverables + report(引擎渲染的聊天摘要, 逐字透传)
    - ASK_USER → question + resume(选项 params 已含 --run-dir/--key/--choice)
    - ABORT    → message(逐字转述后立即终止, 无 resume)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import config
from .models import Decision, NextCommand, Route, State
from .protocol import make_next_step

# scripts/ 目录(fbf/ 的上一级)与技能根目录(定义在 config)
SCRIPTS_DIR = config.SCRIPTS_DIR
SKILL_ROOT = config.SKILL_ROOT


@dataclass
class RouteContext:
    """解析路由所需的路径与状态。"""

    scripts_dir: Path = SCRIPTS_DIR
    run_dir: Optional[Path] = None
    state: Optional[State] = None


def entry_path(rc: RouteContext) -> Path:
    return rc.scripts_dir / config.ENTRY_FILENAME


def build_next_step(decision: Decision, rc: RouteContext) -> dict:
    """由 Decision + 路由上下文组装 next_step 对象。"""
    route = decision.route

    if route == Route.DO_WORK:
        step = make_next_step("do_work", decision.reason,
                              instructions=decision.instructions or "")
        if decision.context:
            step["context"] = decision.context
        if decision.output:
            step["output"] = decision.output
        if decision.shape:
            step["shape"] = decision.shape
        cmd = decision.submit or NextCommand(config.ENTRY_FILENAME, [])
        step["submit"] = {"script": str(entry_path(rc)), "params": list(cmd.params)}
        return step

    if route == Route.FINISH:
        step = make_next_step("finish", decision.reason, deliverables=decision.deliverables)
        if decision.report:
            step["report"] = decision.report
        return step

    if route == Route.ASK_USER:
        step = make_next_step("ask_user", decision.reason, question=decision.question or "")
        resume = []
        for opt in decision.resume:
            entry = {"option": opt.option, "label": opt.label}
            if opt.note:
                entry["note"] = opt.note
            if opt.script:
                entry["script"] = str(rc.scripts_dir / opt.script)
                entry["params"] = list(opt.params)
            resume.append(entry)
        if resume:
            step["resume"] = resume
        return step

    if route == Route.ABORT:
        return make_next_step("abort", decision.reason,
                              message=decision.question or decision.summary or decision.reason)

    if rc.run_dir is None or not str(rc.run_dir).strip():
        raise ValueError(
            f"路由 {route} 需要有效的 run_dir, 但收到 {rc.run_dir!r}; "
            f"请检查调用方是否正确设置了 RouteContext.run_dir")
    params = list(decision.route_params) or ["resume", "--run-dir", str(rc.run_dir)]
    step = make_next_step("run_script", decision.reason,
                          script=str(entry_path(rc)), params=params)
    if decision.instructions:
        step["instructions"] = decision.instructions
    return step
