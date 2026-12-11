"""路由器: 按状态机相位派生下一步(提示词文件 + 执行者 + 提交命令)。

    locate          脚本扫到多处同名声明 → ask_user 选编号
    chain           通用子代理测绘调用链
    checklist       inspector × 审查项数, 严格串行(第一轮)
    stack           主会话盘点技术栈
    draft-pitfalls  主会话给无条目的技术起草踩坑项(有缺口才经过)
    pitfalls        inspector × 选中的踩坑项数, 严格串行(第二轮)
    brief           inspector 写契约简报
    sweep           inspector × 7 个角度, 串行
    verify          refuter × 验证单元, 串行(P0/P1 每条三视角; 其余按文件分批)
    gap             inspector 补漏一轮 → 回到 verify
    details         主会话补标题与修法、小结、知识草案
    knowledge       有知识提议 → ask_user 一次批准
    report          渲染 HTML 报告 → finish
    done / aborted  终态

每一步都是 do_work: 提示词全文在 prompts/<序号>-<名字>.md, 协议块只带指针、执行者、
输出文件与提交命令。子代理失败时主会话照 context.on_fail 写入后照样提交, 流程不停。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import chain, config, ledger, prompts, report, submits
from .locate import describe
from .models import Decision, NextCommand, ResumeOption, Route
from .words import mask_banned

PHASES = ("locate", "chain", "checklist", "stack", "draft-pitfalls", "pitfalls", "brief",
          "sweep", "verify", "gap", "details", "knowledge", "report", "done", "aborted")


def work(state, run_dir, root, *, phase: str, stem: str, text: str, kind: str,
         agent: str = "", extra: tuple = (), summary: str) -> Decision:
    """组装一步 do_work: 写提示词文件 → 指令 + 提交命令。"""
    cursor = state.cursor
    unit = ledger.next_unit(state) if phase == "verify" else None
    step_key = f"{phase}|{cursor.get('round')}|{cursor.get('item_index')}|{unit['key'] if unit else ''}"
    prompt_path = prompts.write_prompt(state, run_dir, stem, step_key, text)
    out_path = prompts.out_file(run_dir, prompt_path)
    angle = ""
    if kind == "candidates":                # 失败形状要带对当前角度, 否则主会话照抄后会被拒
        angle = "GAP" if phase == "gap" else config.FINAL_ANGLES[cursor.get("item_index", 0)]
    on_fail = prompts.fail_shape(kind, angle=angle, unit=unit["key"] if unit else "")
    if agent:
        inline = f"主会话读同一份提示词文件 {prompt_path} 自己完成，结果写入同一个输出文件，然后执行提交命令。"
        instructions = (
            f"读取提示词文件 {prompt_path}，用 Agent 工具启动一个 `{agent}` 子代理，提示词全文就是给它的话；"
            f"把它的输出原样写入 {out_path}，然后执行提交命令。\n"
            f"没有 Agent 工具的宿主：{inline}")
        if on_fail:
            # 排查 / 扫描 / 验证: 失败也照样提交, 进覆盖页, 流程不停
            instructions += ("\n子代理没有交出结果或中途失败：把下面这份失败形状原样写入同一个输出文件，然后照样提交——\n"
                             + json.dumps(on_fail, ensure_ascii=False))
        else:
            # 调用链 / 简报没有失败形状: 后面每一步都依赖它, 退回主会话内联完成
            instructions += f"\n子代理没有交出结果或中途失败：{inline}"
    else:
        instructions = (f"在主会话内按提示词文件 {prompt_path} 完成任务（不启动子代理），"
                        f"把结果写入 {out_path}，然后执行提交命令。")
    params = ["submit", "--kind", kind, "--file", str(out_path), "--run-dir", str(run_dir), *extra]
    return Decision(
        status="success", exit_code=config.EXIT_CONTINUE, summary=summary, route=Route.DO_WORK,
        reason=f"相位 {phase}",
        instructions=instructions,
        context={"prompt": str(prompt_path), "output": str(out_path), "agent": agent or None,
                 "kind": kind, "on_fail": on_fail},
        output=str(out_path), shape="markdown" if kind == "brief" else kind,
        submit=NextCommand(config.ENTRY_FILENAME, params),
        artifacts=[{"path": str(prompt_path), "kind": "prompt"}])


def settle_verify(state) -> str:
    """一轮验证全部了结: 记账并判定收敛; 返回去向 'gap' | 'details'。"""
    outcome = ledger.finalize_round(state)
    if outcome == "gap":
        state.cursor["round"] = state.cursor.get("round", 1) + 1
        state.cursor["round_kind"] = "gap"
        state.cursor["item_index"] = 0
        state.phase = "gap"
    else:
        state.phase = "details"
    return outcome


def ask_decision(state, run_dir) -> Decision:
    """把未决追问原样再发一遍(幂等): 协议块丢失后 resume 仍能接上。"""
    pending = state.pending_question or {}
    key = pending.get("key", "")

    def answer(choice: str, value: str = "") -> list:
        return ["answer", "--run-dir", str(run_dir), "--key", key, "--choice", choice] + (
            ["--value", value] if value else [])

    if key == "locate":
        cands = state.anchor.get("candidates") or []
        lines = [f"『{prompts.target_name(state)}』有 {len(cands)} 处同名声明，要审查哪一个？"]
        lines += [f"{i}. {describe(c)}" for i, c in enumerate(cands, 1)]
        lines.append("回复编号；都不是想找的那个，请终止后用 Class.method 重新开始。")
        pick = ResumeOption("pick", "按编号选择", config.ENTRY_FILENAME,
                            answer("pick", "<编号>"), "把 <编号> 换成上面列表里的编号")
        return Decision(status="needs_input", exit_code=config.EXIT_CONTINUE,
                        summary=f"同名声明 {len(cands)} 处，等待选择", route=Route.ASK_USER,
                        reason="多处同名声明", question="\n".join(lines),
                        resume=[pick, ResumeOption("terminate", "终止本次运行", config.ENTRY_FILENAME,
                                                   answer("terminate"))])

    if key == "drift":
        changed = pending.get("changed") or []
        files = "\n".join(f"- {mask_banned(p)}" for p in changed)      # 仓库路径是原文
        go_on = ResumeOption("continue_stale", "继续，受影响的候选标为待复核",
                             config.ENTRY_FILENAME, answer("continue_stale"))
        stop = ResumeOption("terminate", "终止本次运行", config.ENTRY_FILENAME, answer("terminate"))
        question = ("目标函数所在文件在运行期间被修改，已有候选的行号与结论可能对不上。\n变更的文件:\n"
                    + files
                    + "\n继续: 按函数名重新定位目标函数、重估函数体行范围，把这些文件上的候选标为待复核，"
                      "接着查; 终止: 结束本次运行，已有结果保留在运行目录。")
        summary, options = "目标文件在运行期间变更，等待决定", [go_on, stop]
        if pending.get("before_chain"):          # chain 落账前还没有候选可标
            summary = "目标文件在测绘调用链之前变更，等待决定"
            go_on.label = "继续，按新内容重新测绘调用链"
            question = (f"目标函数所在文件在调用链测绘完成之前被修改。\n变更的文件:\n{files}\n"
                        "继续: 按函数名重新定位目标函数、重估函数体行范围，重新测绘调用链; "
                        "终止: 结束本次运行。")
            if not chain.decl_hits(state, Path((state.repo or {}).get("root") or "")):
                summary, options = "目标函数已找不到，等待决定", [stop]     # 被改名或删除: 继续也测绘不了
                question = ("目标函数所在文件在调用链测绘完成之前被修改，按函数名已经找不到它的声明"
                            f"（被改名或删除）。\n变更的文件:\n{files}\n这场运行只能终止；要审查新的名字，"
                            "终止后用 start --function <新名字> 重新开始。")
        return Decision(status="needs_input", exit_code=config.EXIT_CONTINUE,
                        summary=summary, route=Route.ASK_USER,
                        reason="锚点文件漂移", question=question,
                        resume=options)

    if key == "knowledge":
        proposals = state.knowledge.get("proposals") or []
        lines = [f"本轮有 {len(proposals)} 条知识提议(审查项 / 踩坑项)。写入后进用户级知识库，下次运行生效；"
                 f"不写也不影响本次报告。"]
        lines += [f"{i}. [{'审查项' if p.get('for') == 'checklist' else '踩坑项'}] {p['entry'].get('id')}："
                      f"{p['entry'].get('title')}" for i, p in enumerate(proposals, 1)]
        return Decision(status="needs_input", exit_code=config.EXIT_CONTINUE,
                        summary=f"{len(proposals)} 条知识提议待批准", route=Route.ASK_USER,
                        reason="知识提议待批准", question="\n".join(lines),
                        resume=[ResumeOption("use_all", "全部写入知识库", config.ENTRY_FILENAME,
                                             answer("use_all")),
                                ResumeOption("none", "都不写", config.ENTRY_FILENAME, answer("none")),
                                ResumeOption("select", "按编号挑选写入", config.ENTRY_FILENAME,
                                             answer("select", "<编号,逗号分隔>"),
                                             "把 <编号,逗号分隔> 换成要写入的编号"),
                                ResumeOption("terminate", "终止本次运行", config.ENTRY_FILENAME,
                                             answer("terminate"))])
    raise ValueError(f"未知的追问键: {key!r}")


def decide(state, run_dir, root) -> Decision:
    """按相位派生下一步。会推进相位的地方只有两处: 验证收尾、报告完成。"""
    phase = state.phase
    if phase not in PHASES:
        raise ValueError(f"未知相位: {phase!r}")
    if phase == "done":
        return Decision(status="success", exit_code=config.EXIT_OK,
                        summary=f"运行已完成: {state.report.get('summary', '').splitlines()[0] if state.report.get('summary') else ''}",
                        route=Route.FINISH, reason="运行已结束", report=state.report.get("summary"),
                        deliverables=_deliverables(state))
    if phase == "aborted":
        return Decision(status="success", exit_code=config.EXIT_OK, summary="运行已终止",
                        route=Route.FINISH, reason="运行已终止",
                        report=f"运行已终止。已有结果保留在 {run_dir}；重新开始: fbf.py start --function <函数名>。",
                        deliverables=_deliverables(state))
    if phase == "knowledge" and not state.pending_question:
        state.pending_question = {"key": "knowledge", "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if state.pending_question:
        return ask_decision(state, run_dir)

    if phase == "chain":
        return work(state, run_dir, root, phase=phase, stem=f"chain-{prompts.safe_stem(state.anchor.get('name', ''))}",
                    text=prompts.chain_prompt(state, root), kind="chain", agent=config.AGENT_GENERIC,
                    summary=f"测绘调用链: {prompts.target_name(state)}")
    if phase in ("checklist", "pitfalls"):
        if phase == "checklist":
            entries = (state.knowledge or {}).get("checklist") or []
        else:
            entries = submits.selected_entries(state)
        index = state.cursor.get("item_index", 0)
        if index >= len(entries):            # 知识清单中途变短: 不空转, 直接去下一相位
            state.phase = "stack" if phase == "checklist" else "brief"
            return decide(state, run_dir, root)
        entry = entries[index]
        label = "清单排查" if phase == "checklist" else "踩坑排查"
        return work(state, run_dir, root, phase=phase, stem=f"check-{phase}-{entry['id']}",
                    text=prompts.check_prompt(state, root, entry, phase, index + 1, len(entries)),
                    kind="check", agent=config.AGENT_INSPECTOR,
                    extra=("--round", phase, "--item", entry["id"]),
                    summary=f"{label} {index + 1}/{len(entries)}: {entry['title']}")
    if phase == "stack":
        return work(state, run_dir, root, phase=phase, stem="stack",
                    text=prompts.stack_prompt(state, root), kind="stack", summary="盘点技术栈（主会话）")
    if phase == "draft-pitfalls":
        return work(state, run_dir, root, phase=phase, stem="draft-pitfalls",
                    text=prompts.draft_prompt(state, root), kind="pitfalls",
                    summary=f"起草踩坑项（主会话）: {'、'.join((state.knowledge or {}).get('uncovered') or [])}")
    if phase == "brief":
        return work(state, run_dir, root, phase=phase, stem="brief", text=prompts.brief_prompt(state, root),
                    kind="brief", agent=config.AGENT_INSPECTOR, summary="终审: 写契约简报")
    if phase == "sweep":
        index = state.cursor.get("item_index", 0)
        angle = config.FINAL_ANGLES[index]
        return work(state, run_dir, root, phase=phase, stem=f"sweep-{angle}",
                    text=prompts.angle_prompt(state, root, angle, index + 1, len(config.FINAL_ANGLES)),
                    kind="candidates", agent=config.AGENT_INSPECTOR,
                    summary=f"终审扫描 {index + 1}/{len(config.FINAL_ANGLES)}: {_angle_title(angle)}")
    if phase == "verify":
        unit = ledger.next_unit(state)
        if unit is None:
            settle_verify(state)
            return decide(state, run_dir, root)
        return work(state, run_dir, root, phase=phase, stem=f"verify-{unit['key']}",
                    text=prompts.verify_prompt(state, root, unit), kind="verdicts",
                    agent=config.AGENT_REFUTER,
                    summary=f"对抗验证 {unit['key']}: {len(unit['ids'])} 条候选, 视角 {unit['lens']}")
    if phase == "gap":
        round_no = state.cursor.get("round", 2)
        return work(state, run_dir, root, phase=phase, stem=f"gap-{round_no}",
                    text=prompts.gap_prompt(state, root), kind="candidates", agent=config.AGENT_INSPECTOR,
                    summary=f"终审补漏 第 {round_no} 轮")
    if phase == "details":
        return work(state, run_dir, root, phase=phase, stem="details", text=prompts.details_prompt(state, root),
                    kind="details", summary="收尾明细（主会话）")
    if phase == "report":
        info = report.render(state, root, run_dir)
        state.phase = "done"
        return Decision(status="success", exit_code=config.EXIT_OK,
                        summary=f"运行完成: 成立 {ledger.tally(state)['kept']} 条缺陷", route=Route.FINISH,
                        reason="三轮审查与终审完成", report=info["summary"],
                        deliverables=_deliverables(state),
                        artifacts=[{"path": info["file"], "kind": "report"},
                                   {"path": info["ledger"], "kind": "ledger"}])
    raise ValueError(f"相位 {phase!r} 没有对应的路由")


def _angle_title(angle: str) -> str:
    heading = prompts.charters()[angle].splitlines()[0].lstrip("# ").strip()
    return heading.split(" · ", 1)[1] if " · " in heading else angle


def _deliverables(state) -> list:
    out = []
    for key, kind in (("file", "report"), ("ledger", "ledger")):
        path = (state.report or {}).get(key)
        if path:
            out.append({"path": path, "kind": kind})
    return out
