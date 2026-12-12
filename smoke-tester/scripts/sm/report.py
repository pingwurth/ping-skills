"""证据化 Markdown 冒烟测试报告渲染器。"""
from __future__ import annotations

import json
from pathlib import Path

from .common import atomic_write_text, now_iso
from .ledger import report_path


def render_report(repo: Path, state: dict) -> tuple[Path, dict]:
    cases = state["cases"]
    counts = {
        "PASS": sum(1 for c in cases if c["status"] == "PASS"),
        "FAIL": sum(1 for c in cases if c["status"] == "FAIL"),
        "BLOCKED": sum(1 for c in cases if c["status"] == "BLOCKED"),
        "INFRA_ERROR": sum(1 for c in cases if c["status"] == "INFRA_ERROR"),
        "PENDING": sum(1 for c in cases if c["status"] == "PENDING"),
    }
    skipped = state.get("skipped") or []
    cleanup_q = state.get("cleanup_queue") or []
    cleaned_n = sum(1 for x in cleanup_q if x["status"] == "CLEANED")
    cleanup_fail_n = sum(1 for x in cleanup_q if x["status"] != "CLEANED")

    lines = [
        f"# 冒烟测试报告：{state['title']}",
        f"- 运行编号：`{state['run_id']}`",
        f"- 生成时间：{now_iso()}",
        f"- 被测环境：`{state['env_name']}`（UI: `{state['base_url']}` / API: `{state['api_base_url']}`）",
        f"- 用例文档：`{state['cases_doc']}`（SHA256: `{state['cases_sha256'][:12]}`）",
        f"- 数据隔离前缀：`{state['smoke_prefix']}`",
        f"- 浏览器驱动：`{state.get('driver') or '未用'}`",
        f"- 熔断状态：{'已触发（连续 INFRA_ERROR 达上限）' if state.get('circuit_broken') else '正常'}",
        "",
        "## 执行总览",
        "| 指标 | 数量 | 说明 |",
        "|---|---|---|",
        f"| 可执行冒烟总数 | {len(cases)} | UI + HTTP |",
        f"| PASS（通过） | {counts['PASS']} | 业务断言 + 业务码 + 控制台全过 |",
        f"| FAIL（产品缺陷） | {counts['FAIL']} | 功能错误 / 业务错误码 / 5xx / 控制台报错 |",
        f"| BLOCKED（环境/依赖阻塞） | {counts['BLOCKED']} | 上游失败 / 登录或网络不可达 / 熔断跳过 |",
        f"| INFRA_ERROR（自动化故障） | {counts['INFRA_ERROR']} | 驱动异常 / 超时 / 步数超限 |",
        f"| PENDING（未执行） | {counts['PENDING']} | 尚未执行 |",
        f"| SKIPPED（跳过） | {len(skipped)} | 非冒烟或 MANUAL 人工项 |",
        f"| 数据清理 | {cleaned_n}/{len(cleanup_q)} | 失败或未清理 {cleanup_fail_n} 项 |",
        "",
        "## 用例执行明细",
        "| 用例 | 标题 | 方式 | 角色 | 结论 | 耗时(ms) | 结论说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in cases:
        dur = c.get("duration_ms") if c.get("duration_ms") is not None else "-"
        reason = str(c.get("verdict_reason") or "-").replace("|", r"\|")
        title = str(c["title"]).replace("|", r"\|")
        lines.append(
            f"| {c['tc_id']} | {title} | {c['exec_mode']} | {c['role']} | **{c['status']}** | {dur} | {reason} |"
        )

    problem_cases = [c for c in cases if c["status"] != "PASS"]
    lines.extend(["", "## 失败与阻塞证据详情"])
    if not problem_cases:
        lines.append("- 本轮全部可执行冒烟用例均通过，无失败或阻塞项。")
    else:
        for c in problem_cases:
            lines.append(f"### {c['tc_id']}: {c['title']}（{c['status']}）")
            lines.append(f"- **判定原因**：{c.get('verdict_reason') or '-'}")
            lines.append(f"- **入口**：`{c['entry']}` | **角色**：`{c['role']}` | **方式**：`{c['exec_mode']}`")
            lines.append(f"- **原用例代码溯源**：{c.get('source') or '无'}")
            ev_rel = c.get("evidence_file")
            if ev_rel:
                lines.append(f"- **证据文件**：`{ev_rel}`")
                ev_abs = repo.resolve() / ev_rel
                if ev_abs.is_file():
                    try:
                        ev = json.loads(ev_abs.read_text(encoding="utf-8"))
                        if ev.get("screenshot"):
                            lines.append(f"- **失败截图**：`{ev['screenshot']}`")
                        if ev.get("console_errors"):
                            lines.append(f"- **Console Errors**：`{ev['console_errors'][:5]}`")
                        if ev.get("page_errors"):
                            lines.append(f"- **Page Errors**：`{ev['page_errors'][:5]}`")
                        resp = ev.get("response") or {}
                        if resp:
                            lines.append(
                                f"- **接口响应**：HTTP `{resp.get('http_status')}` · `{str(resp.get('body_text', ''))[:240]}`"
                            )
                    except (OSError, ValueError):
                        pass
            lines.append("")

    lines.extend(["## 数据清理结果"])
    if not cleanup_q:
        lines.append("- 本轮无已登记的自动清理项。")
    else:
        lines.append("| 来源用例 | 清理请求 | 状态 | 说明 |")
        lines.append("|---|---|---|---|")
        for it in reversed(cleanup_q):
            detail = str(it.get("detail") or "-").replace("|", r"\|")
            lines.append(f"| {it['tc_id']} | `{it['method']} {it['path']}` | {it['status']} | {detail} |")
    if cleanup_fail_n > 0:
        lines.append(
            f"\n> 注意：存在 {cleanup_fail_n} 项未自动清理，请在测试库按前缀 `{state['smoke_prefix']}` 人工复核回收。"
        )

    if skipped:
        lines.extend(["", "## 跳过清单（非冒烟 / MANUAL）", "| 用例 | 标题 | 方式 | 跳过原因 |", "|---|---|---|---|"])
        for s in skipped:
            lines.append(f"| {s['tc_id']} | {s['title']} | {s['exec_mode']} | {s['reason']} |")

    out = report_path(repo, state["run_id"])
    atomic_write_text(out, "\n".join(lines) + "\n")
    return out, counts
