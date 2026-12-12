"""sm.py 命令行子命令实现（轻协议：stdout 摘要 + 末行 next_step:，退出码 0/1/2）。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import SKILL_NAME, STATE_VERSION
from .common import (
    EXIT_ERR,
    EXIT_FLOW,
    EXIT_OK,
    LOG,
    SmError,
    atomic_write_text,
    ledger_lock,
    next_step,
    now_iso,
    parse_int_strict,
    redact_value,
    render_template,
    setup_logging,
    sha256_text,
    values_equal_loose,
)
from . import ledger as ledger_mod
from .http_runner import _enqueue_cleanup, execute_http_case, login_role, run_cleanup_queue
from .ledger import (
    collect_secrets,
    evidence_dir,
    format_artifact_path,
    get_active_run,
    load_sessions,
    load_state,
    lock_path,
    new_run_id,
    propagate_dep_blocks,
    report_path,
    resolve_output_dir,
    resolve_run_id,
    run_dir,
    save_sessions,
    save_state,
    screenshots_dir,
    work_dir,
)
from .parser import parse_smoke_plan
from .report import render_report
from .safety import check_url_allowed, detect_drivers, validate_env_config


def _read_json_file(path: Path, label: str) -> dict:
    if not path.is_file():
        raise SmError(f"{label}不存在：{path}", f"检查 {label} 路径后重试")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SmError(f"{label}解析失败（{path}）：{e}", f"修正 {label} 的 JSON 语法后重试")
    if not isinstance(data, dict):
        raise SmError(f"{label} 必须是 JSON 对象", f"修正 {label} 后重试")
    return data


def _resolve_file(repo: Path, raw: str) -> tuple[Path, str]:
    p = Path(raw)
    full = p.resolve() if p.is_absolute() else (repo.resolve() / p).resolve()
    try:
        disp = full.relative_to(repo.resolve()).as_posix()
    except ValueError:
        disp = str(full)
    return full, disp


def _ready_cases(state: dict, mode: str | None = None) -> list[dict]:
    by_id = {c["tc_id"]: c for c in state["cases"]}
    out = []
    for c in state["cases"]:
        if c["status"] != "PENDING":
            continue
        if mode and c["exec_mode"] != mode:
            continue
        if all(by_id[d]["status"] == "PASS" for d in c.get("depends_on") or []):
            out.append(c)
    return out


def _next_hint(state: dict) -> str:
    rid = state["run_id"]
    phase = state["phase"]
    if phase == "initialized":
        return f"执行自动登录：`sm.py auth --run {rid}`"
    if phase == "blocked":
        return f"环境或鉴权阻塞，排查后重跑 `sm.py auth --run {rid}` 或直接出报告 `sm.py report --run {rid}`"
    if phase in ("authed", "running"):
        if state.get("circuit_broken"):
            return f"已触发连续 INFRA_ERROR 熔断，执行数据清理：`sm.py cleanup --run {rid}`"
        if _ready_cases(state, "HTTP"):
            return f"批量执行就绪的 HTTP 冒烟用例：`sm.py run-http --run {rid}`"
        if _ready_cases(state, "UI"):
            return f"取出下一条 UI 冒烟用例并执行：`sm.py next --run {rid}`"
        return f"所有可执行冒烟已完成，执行数据清理：`sm.py cleanup --run {rid}`"
    if phase == "cleaning":
        return f"清理已完成，生成最终报告：`sm.py report --run {rid}`"
    return f"冒烟测试已完成，报告路径：`{state.get('report_file') or f'docs/agentspace/{SKILL_NAME}/runs/{rid}/report.md'}`"


def cmd_doctor(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    drv = detect_drivers(args.driver)
    print(f"HTTP 执行器: {drv['http']}（零外部依赖，可用）")
    if drv["agent_browser_path"]:
        print(f"浏览器驱动 agent-browser: 可用（{drv['agent_browser_path']}）")
    else:
        print("浏览器驱动 agent-browser: 未安装（若宿主提供 playwright-mcp 可用 `--driver playwright-mcp`，纯 HTTP 冒烟不受影响）")
    if args.env:
        env_path, disp = _resolve_file(repo, args.env)
        raw_env = _read_json_file(env_path, "env.json")
        norm = validate_env_config(raw_env, allow_non_local=args.allow_non_local, because=args.because)
        print(f"环境配置 `{disp}` 校验通过: env={norm['env_name']} base={norm['base_url']} allow_hosts={norm['allow_hosts']}")
    return EXIT_OK, "环境预检通过，可执行 `sm.py init --cases <test-cases.md> --env <env.json>`"


def cmd_status(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    state = load_state(repo, rid)
    counts = {k: sum(1 for c in state["cases"] if c["status"] == k) for k in ("PENDING", "PASS", "FAIL", "BLOCKED", "INFRA_ERROR")}
    print(f"运行编号: {state['run_id']} | 阶段: {state['phase']} | 产物目录: {work_dir(repo)} | 环境: {state['env_name']} ({state['base_url']})")
    print(f"进度: PASS={counts['PASS']} FAIL={counts['FAIL']} BLOCKED={counts['BLOCKED']} INFRA={counts['INFRA_ERROR']} PENDING={counts['PENDING']}")
    if state.get("circuit_broken"):
        print("警告: 已触发连续 INFRA_ERROR 熔断")
    all_ok = (
        state["phase"] == "done"
        and counts["FAIL"] == 0
        and counts["BLOCKED"] == 0
        and counts["INFRA_ERROR"] == 0
        and counts["PENDING"] == 0
    )
    return (EXIT_OK if all_ok else EXIT_FLOW), _next_hint(state)


def cmd_init(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    cases_path, cases_disp = _resolve_file(repo, args.cases)
    if not cases_path.is_file():
        raise SmError(f"用例文档不存在：{args.cases}", "检查 --cases 路径后重试")
    cases_text = cases_path.read_text(encoding="utf-8")
    plan = parse_smoke_plan(cases_text)

    if plan.format_version != "1":
        raise SmError(
            f"不支持的用例文档格式版本：`{plan.format_version or '缺失'}`（当前仅支持 `格式版本: 1`）",
            "在 test-cases.md 头部区确认 `格式版本: 1` 并通过 `tc.py check --strict` 后重试",
        )

    waivers: dict = {}
    if plan.status != "Confirmed":
        if not args.accept_draft:
            print(f"拦截: 用例文档 `{cases_disp}` 头部状态为 `{plan.status or '缺失'}`（非 Confirmed）。")
            return (
                EXIT_FLOW,
                "先在 test-case-generator 完成人工审核并 `tc.py confirm`；若用户明确同意拿草稿冒烟，补 `--accept-draft --because \"<原话>\"`",
            )
        if not (args.because or "").strip():
            raise SmError("--accept-draft 必须提供 --because（用户原话摘要）", "补充 --because 后重试")
        waivers["accept_draft"] = {"status": plan.status or "缺失", "because": args.because.strip(), "at": now_iso()}

    if plan.pending_conflicts:
        if not args.allow_pending_conflicts:
            print(f"拦截: 用例文档仍有未仲裁的需规-代码偏差：{', '.join(plan.pending_conflicts)}")
            return (
                EXIT_FLOW,
                "先在 test-cases.md 裁决全部 `待仲裁` 项并重新 confirm；若用户明确同意带偏差冒烟，补 `--allow-pending-conflicts --because \"<原话>\"`",
            )
        if not (args.because or "").strip():
            raise SmError("--allow-pending-conflicts 必须提供 --because（用户原话摘要）", "补充 --because 后重试")
        waivers["pending_conflicts"] = {
            "ids": plan.pending_conflicts,
            "because": args.because.strip(),
            "at": now_iso(),
        }

    env_path, env_disp = _resolve_file(repo, args.env)
    raw_env = _read_json_file(env_path, "env.json")
    env_cfg = validate_env_config(raw_env, allow_non_local=args.allow_non_local, because=args.because)
    if args.allow_non_local:
        waivers["allow_non_local"] = {"because": (args.because or "").strip(), "at": now_iso()}

    ui_count = sum(1 for c in plan.runnable if c.exec_mode == "UI")
    http_count = sum(1 for c in plan.runnable if c.exec_mode == "HTTP")
    drv = detect_drivers(args.driver)
    if ui_count > 0 and drv["selected_browser"] is None:
        raise SmError(
            f"本轮含 {ui_count} 条 UI 冒烟用例，但浏览器驱动不可用（preferred={args.driver}）",
            drv.get("hint") or "安装 agent-browser 或显式指定 `--driver playwright-mcp` 后重试",
        )

    rid = new_run_id()
    prefix = f"SMOKE_{rid.replace('-', '_')}"
    rdir = run_dir(repo, rid)
    rdir.mkdir(parents=True, exist_ok=True)
    evidence_dir(repo, rid).mkdir(parents=True, exist_ok=True)
    screenshots_dir(repo, rid).mkdir(parents=True, exist_ok=True)

    case_records = [
        {
            "tc_id": c.tc_id,
            "title": c.title,
            "priority": c.priority,
            "exec_mode": c.exec_mode,
            "role": c.role,
            "source": c.source,
            "precondition": c.precondition,
            "depends_on": c.depends_on,
            "entry": c.entry,
            "steps": c.steps,
            "expected": c.expected,
            "cleanup": c.cleanup,
            "http_spec": c.http_spec,
            "cleanup_spec": c.cleanup_spec,
            "status": "PENDING",
            "verdict_reason": "",
            "evidence_file": None,
            "extracted": {},
            "duration_ms": None,
        }
        for c in plan.runnable
    ]

    env_snapshot = {
        "env_name": env_cfg["env_name"],
        "base_url": env_cfg["base_url"],
        "api_base_url": env_cfg["api_base_url"],
        "allow_hosts": env_cfg["allow_hosts"],
        "business_ok": env_cfg["business_ok"],
        "login_endpoint": str((env_cfg.get("login") or {}).get("endpoint") or ""),
        "allow_non_local": bool(args.allow_non_local),
        "allow_non_local_because": (args.because or "").strip() if args.allow_non_local else "",
    }

    state = {
        "version": STATE_VERSION,
        "run_id": rid,
        "title": plan.title,
        "smoke_prefix": prefix,
        "phase": "initialized",
        "cases_doc": cases_disp,
        "cases_sha256": sha256_text(cases_text),
        "env_path": env_disp,
        "env_snapshot": env_snapshot,
        "waivers": waivers,
        "env_name": env_cfg["env_name"],
        "base_url": env_cfg["base_url"],
        "api_base_url": env_cfg["api_base_url"],
        "allow_hosts": env_cfg["allow_hosts"],
        "business_ok": env_cfg["business_ok"],
        "limits": env_cfg["limits"],
        "driver": drv["selected_browser"] if ui_count > 0 else "http-only",
        "cases": case_records,
        "skipped": plan.skipped,
        "vars": {"SMOKE_PREFIX": prefix},
        "cleanup_queue": [],
        "auth": {},
        "consecutive_infra_errors": 0,
        "circuit_broken": False,
        "report_file": None,
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    with ledger_lock(lock_path(repo, rid)):
        save_state(repo, rid, state, update_active=True)

    print(f"已创建冒烟运行 `{rid}`（前缀 `{prefix}`）")
    print(f"产物目录: {work_dir(repo)}")
    print(f"环境: {env_cfg['env_name']} | UI={env_cfg['base_url']} | API={env_cfg['api_base_url']}")
    print(f"冒烟计划: 可执行 {len(case_records)} 条（HTTP {http_count} / UI {ui_count}），跳过 {len(plan.skipped)} 条")
    return EXIT_FLOW, _next_hint(state)


def _load_env_for_state(repo: Path, state: dict) -> dict:
    """按 init 冻结的安全快照重新校验 env.json，阻断 init 之后篡改域名/白名单/business_ok。"""
    snap = state.get("env_snapshot") or {
        "env_name": state.get("env_name"),
        "base_url": state.get("base_url"),
        "api_base_url": state.get("api_base_url"),
        "allow_hosts": state.get("allow_hosts"),
        "business_ok": state.get("business_ok"),
        "login_endpoint": None,
        "allow_non_local": False,
        "allow_non_local_because": "",
    }
    env_path, _ = _resolve_file(repo, state["env_path"])
    raw = _read_json_file(env_path, "env.json")
    cfg = validate_env_config(
        raw,
        allow_non_local=bool(snap.get("allow_non_local")),
        because=snap.get("allow_non_local_because") or None,
    )
    drifts: list[str] = []
    for key in ("env_name", "base_url", "api_base_url", "allow_hosts", "business_ok"):
        if cfg[key] != snap.get(key):
            drifts.append(key)
    cur_login_ep = str((cfg.get("login") or {}).get("endpoint") or "")
    if snap.get("login_endpoint") is not None and cur_login_ep != snap.get("login_endpoint"):
        drifts.append("login.endpoint")
    if drifts:
        raise SmError(
            f"安全拦截：env.json 关键配置在 init 后发生变更（{', '.join(drifts)}），init 时的安全确认已失效",
            "确认环境无误后重新执行 `sm.py init` 建立新运行",
        )
    return cfg


def _guard_not_finished(state: dict, cmd_name: str) -> None:
    if state.get("phase") in ("cleaning", "done"):
        raise SmError(
            f"当前运行已处于 `{state['phase']}` 阶段，禁止再执行 `{cmd_name}` 回退终态",
            _next_hint(state),
        )


def cmd_auth(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    with ledger_lock(lock_path(repo, rid)):
        state = load_state(repo, rid)
        _guard_not_finished(state, "auth")
        env_cfg = _load_env_for_state(repo, state)
        # 重跑 auth 时，先把此前仅因登录失败（含级联）而 BLOCKED 的用例复位为 PENDING
        for c in state["cases"]:
            if c["status"] == "BLOCKED" and c.get("blocked_by_auth"):
                c["status"] = "PENDING"
                c["verdict_reason"] = ""
                c.pop("blocked_by_auth", None)
                c.pop("blocked_by_dep", None)

        roles = sorted(
            {
                c["role"]
                for c in state["cases"]
                if c["role"].lower() not in ("anonymous", "无", "guest", "none", "-")
            }
        )
        sessions: dict = {}
        auth_summary: dict = {}
        failed_roles: list[str] = []
        failed_role_names: set[str] = set()
        for role in roles:
            ok, sess, msg = login_role(role, env_cfg)
            auth_summary[role] = {"ok": ok, "detail": msg, "mode": sess.get("mode") if ok else None}
            if ok:
                sessions[role] = sess
                print(f"  [OK] 角色 `{role}`: {msg}")
            else:
                failed_roles.append(f"{role}: {msg}")
                failed_role_names.add(role)
                print(f"  [ENV_BLOCKED] 角色 `{role}`: {msg}")

        save_sessions(repo, rid, sessions)
        state["auth"] = auth_summary
        if failed_roles:
            state["phase"] = "blocked"
            for c in state["cases"]:
                if c["status"] == "PENDING" and c["role"] in failed_role_names:
                    c["status"] = "BLOCKED"
                    c["blocked_by_auth"] = True
                    c["verdict_reason"] = f"角色 `{c['role']}` 自动登录失败（ENV_BLOCKED）"
            propagate_dep_blocks(state)
            save_state(repo, rid, state)
            print(f"自动登录失败（{len(failed_roles)}/{len(roles)}），终止本轮防死循环。")
            return EXIT_FLOW, f"修复账号/关闭验证码后重跑 `sm.py auth --run {rid}`，或直接出报告 `sm.py report --run {rid}`"

        if not roles:
            print("本轮冒烟用例无需登录角色（全为 anonymous）。")
        state["phase"] = "authed"
        save_state(repo, rid, state)
    return EXIT_FLOW, _next_hint(state)


def _update_infra_breaker(state: dict, verdict: str) -> None:
    """统一维护 HTTP 与 UI 共享的连续 INFRA_ERROR 熔断器；触发时将剩余 PENDING 全部标为 BLOCKED。"""
    if verdict == "INFRA_ERROR":
        state["consecutive_infra_errors"] = int(state.get("consecutive_infra_errors", 0)) + 1
        limit = int(state["limits"]["max_consecutive_infra_errors"])
        if state["consecutive_infra_errors"] >= limit:
            state["circuit_broken"] = True
            for other in state["cases"]:
                if other["status"] == "PENDING":
                    other["status"] = "BLOCKED"
                    other["verdict_reason"] = f"触发连续 {limit} 次 INFRA_ERROR 熔断跳过"
    elif verdict in ("PASS", "FAIL"):
        state["consecutive_infra_errors"] = 0


def cmd_run_http(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    with ledger_lock(lock_path(repo, rid)):
        state = load_state(repo, rid)
        _guard_not_finished(state, "run-http")
        if state["phase"] == "initialized":
            raise SmError("尚未执行自动登录", f"先跑 `sm.py auth --run {rid}`")
        if state.get("circuit_broken"):
            print("已触发连续 INFRA_ERROR 熔断，跳过剩余 HTTP 用例直接进入清理。")
            return EXIT_FLOW, f"执行数据清理：`sm.py cleanup --run {rid}`"
        env_cfg = _load_env_for_state(repo, state)
        sessions = load_sessions(repo, rid)
        state["phase"] = "running"
        ran = 0
        while not state.get("circuit_broken"):
            propagate_dep_blocks(state)
            ready = _ready_cases(state, "HTTP")
            if not ready:
                break
            for case in ready:
                try:
                    execute_http_case(case, state, env_cfg, sessions, repo)
                except Exception as e:
                    case["status"] = "INFRA_ERROR"
                    case["verdict_reason"] = f"HTTP 执行器内部异常：{e}"
                ran += 1
                print(f"  [{case['status']}] {case['tc_id']} {case['title']} — {case['verdict_reason']}")
                _update_infra_breaker(state, case["status"])
                propagate_dep_blocks(state)
                # 逐条持久化，避免中途异常丢失已创建资源的清理队列与判决
                save_state(repo, rid, state)
                if state.get("circuit_broken"):
                    print("警告: 连续自动化故障已达上限，已触发熔断并跳过剩余用例！")
                    break
        save_state(repo, rid, state)
    print(f"本批 HTTP 冒烟执行完成：共执行 {ran} 条。")
    return EXIT_FLOW, _next_hint(state)


def cmd_next(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    with ledger_lock(lock_path(repo, rid)):
        state = load_state(repo, rid)
        _guard_not_finished(state, "next")
        if state["phase"] == "initialized":
            raise SmError("尚未执行自动登录", f"先跑 `sm.py auth --run {rid}`")
        _load_env_for_state(repo, state)
        propagate_dep_blocks(state)

        if state.get("circuit_broken"):
            save_state(repo, rid, state)
            print("已触发连续 INFRA_ERROR 熔断，不再派发 UI 用例。")
            return EXIT_FLOW, f"执行数据清理：`sm.py cleanup --run {rid}`"

        while True:
            ready_ui = _ready_cases(state, "UI")
            if not ready_ui:
                save_state(repo, rid, state)
                if _ready_cases(state, "HTTP"):
                    print("当前有就绪的 HTTP 用例待执行。")
                    return EXIT_FLOW, f"先跑 `sm.py run-http --run {rid}`"
                print("所有可执行 UI 冒烟用例已完毕。")
                return EXIT_FLOW, f"执行数据清理：`sm.py cleanup --run {rid}`"

            c = ready_ui[0]
            rendered_entry, miss_e = render_template(c["entry"], state["vars"])
            rendered_steps, miss_s = render_template(c["steps"], state["vars"])
            rendered_expected, miss_x = render_template(c["expected"], state["vars"])
            all_miss = list(dict.fromkeys(miss_e + miss_s + miss_x))
            if all_miss:
                c["status"] = "BLOCKED"
                c["verdict_reason"] = f"缺少上游变量：{', '.join(all_miss)}"
                propagate_dep_blocks(state)
                save_state(repo, rid, state)
                print(f"  [BLOCKED] {c['tc_id']} {c['title']} — {c['verdict_reason']}")
                continue

            if rendered_entry.startswith(("http://", "https://")):
                entry_url = rendered_entry
            else:
                rel_entry = rendered_entry if rendered_entry.startswith("/") else "/" + rendered_entry
                entry_url = state["base_url"] + rel_entry
            try:
                check_url_allowed(entry_url, state["allow_hosts"])
            except SmError as e:
                c["status"] = "BLOCKED"
                c["verdict_reason"] = e.message
                propagate_dep_blocks(state)
                save_state(repo, rid, state)
                print(f"  [BLOCKED] {c['tc_id']} {c['title']} — {e.message}")
                continue
            save_state(repo, rid, state)
            break

    sess_hint = ""
    sessions = load_sessions(repo, rid)
    sess = sessions.get(c["role"])
    if sess:
        st_cfg = sess.get("browser_token_storage")
        if isinstance(st_cfg, dict) and st_cfg.get("key"):
            sess_hint = f"按 browser_token_storage 注入 `{st_cfg.get('type', 'localStorage')}` 键 `{st_cfg['key']}`（值从 runs/{rid}/sessions.json 角色 `{c['role']}` 读取）"
        else:
            sess_hint = f"复用角色 `{c['role']}` 已鉴权会话（详见 runs/{rid}/sessions.json）"

    shot_rel = format_artifact_path(screenshots_dir(repo, rid) / f"{c['tc_id']}.png", repo)
    ev_out = format_artifact_path(evidence_dir(repo, rid) / f"{c['tc_id']}-input.json", repo)
    print(f"=== 待执行 UI 用例：{c['tc_id']} — {c['title']} ===")
    print(f"驱动: {state['driver']} | 角色: {c['role']} | 前缀: {state['smoke_prefix']}")
    print(f"入口 URL: {entry_url}")
    if sess_hint:
        print(f"登录态注入: {sess_hint}")
    print(f"预算上限: 最多 {state['limits']['max_steps_per_ui_case']} 步，超时 {state['limits']['case_timeout_sec']} 秒")
    print(f"步骤:\n{rendered_steps}")
    print(f"预期结果:\n{rendered_expected}")
    print(f"清理说明: {c['cleanup']}")
    print(f"留证要求: 截图存 `{shot_rel}`，采集 console_errors / page_errors / network_requests / created_resources 写到 `{ev_out}`")
    return EXIT_FLOW, f"执行完 {c['tc_id']} 后落账：`sm.py record --run {rid} --case {c['tc_id']} --verdict PASS|FAIL|BLOCKED|INFRA_ERROR --evidence {ev_out}`"


def _validate_evidence_shape(ev_in: dict) -> tuple[list, list, list[dict]]:
    raw_ce = ev_in.get("console_errors")
    if raw_ce is None:
        ce: list = []
    elif isinstance(raw_ce, list):
        ce = [x for x in raw_ce if str(x).strip()]
    else:
        raise SmError("evidence.console_errors 必须是数组（list），禁止传字符串或其他类型", "修正 evidence JSON 后重新 record")

    raw_pe = ev_in.get("page_errors")
    if raw_pe is None:
        pe: list = []
    elif isinstance(raw_pe, list):
        pe = [x for x in raw_pe if str(x).strip()]
    else:
        raise SmError("evidence.page_errors 必须是数组（list），禁止传字符串或其他类型", "修正 evidence JSON 后重新 record")

    raw_net = ev_in.get("network_requests")
    if raw_net is None:
        net: list[dict] = []
    elif isinstance(raw_net, list):
        net = []
        for idx, item in enumerate(raw_net):
            if not isinstance(item, dict):
                raise SmError(f"evidence.network_requests[{idx}] 必须是 JSON 对象", "修正 evidence JSON 后重试")
            norm_item = dict(item)
            if "http_status" in norm_item and norm_item["http_status"] is not None:
                norm_item["http_status"] = parse_int_strict(
                    norm_item["http_status"], f"evidence.network_requests[{idx}].http_status", min_val=0
                )
            net.append(norm_item)
    else:
        raise SmError("evidence.network_requests 必须是对象数组（list[dict]）", "修正 evidence JSON 后重试")
    return ce, pe, net


def cmd_record(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    ev_path, _ = _resolve_file(repo, args.evidence)
    ev_in = _read_json_file(ev_path, "evidence JSON")
    console_errs, page_errs, net_reqs = _validate_evidence_shape(ev_in)
    verdict = args.verdict.upper()
    reason = (args.reason or ev_in.get("notes") or "").strip()

    with ledger_lock(lock_path(repo, rid)):
        state = load_state(repo, rid)
        _guard_not_finished(state, "record")
        if state["phase"] == "initialized":
            raise SmError("尚未执行自动登录", f"先跑 `sm.py auth --run {rid}`")
        env_cfg = _load_env_for_state(repo, state)
        sessions = load_sessions(repo, rid)
        case = next((c for c in state["cases"] if c["tc_id"] == args.case), None)
        if case is None:
            raise SmError(f"运行 `{rid}` 中不存在用例 `{args.case}`", "检查 --case 编号")
        if case["exec_mode"] != "UI":
            raise SmError(
                f"{case['tc_id']} 是 {case['exec_mode']} 用例，`sm.py record` 仅允许落账 UI 用例（HTTP 用例由 `sm.py run-http` 确定性判定）",
                _next_hint(state),
            )
        if case["status"] != "PENDING":
            raise SmError(
                f"{case['tc_id']} 已处于终态 `{case['status']}`，禁止重复或覆盖落账",
                _next_hint(state),
            )
        by_id = {c["tc_id"]: c for c in state["cases"]}
        unmet_deps = [d for d in (case.get("depends_on") or []) if by_id[d]["status"] != "PASS"]
        if unmet_deps:
            raise SmError(
                f"{case['tc_id']} 的上游依赖未全部 PASS（{', '.join(unmet_deps)}），禁止提前落账",
                _next_hint(state),
            )
        state["phase"] = "running"

        # 二次防假绿硬核验：哪怕上报 PASS，出现控制台错误 / 5xx / 非零业务码一律强制改判 FAIL
        override_reasons: list[str] = []
        if verdict == "PASS":
            if console_errs and not args.allow_console_error:
                override_reasons.append(f"存在浏览器 console_errors({len(console_errs)} 条)")
            if page_errs and not args.allow_console_error:
                override_reasons.append(f"存在未捕获 page_errors({len(page_errs)} 条)")
            b_ok = state.get("business_ok")
            for req in net_reqs:
                st = req.get("http_status")
                if isinstance(st, int) and st == 0 and not args.expect_error_response:
                    override_reasons.append(f"关键接口请求中断或无响应（HTTP 0，{req.get('url', '')}）")
                if isinstance(st, int) and st >= 500 and not args.expect_error_response:
                    override_reasons.append(f"关键接口返回 HTTP {st} ({req.get('url', '')})")
                if (
                    isinstance(b_ok, dict)
                    and not args.expect_error_response
                    and isinstance(st, int)
                    and 200 <= st < 300
                    and "business_code" in req
                    and req["business_code"] is not None
                    and not values_equal_loose(req["business_code"], b_ok["equals"])
                ):
                    override_reasons.append(
                        f"拦截假绿：接口 {req.get('url', '')} HTTP {st} 但业务码={req['business_code']}（期望 {b_ok['equals']}）"
                    )
            if override_reasons:
                verdict = "FAIL"
                reason = "脚本防假绿改判：" + "；".join(override_reasons)

        # 提取 UI 创建的资源；只要用例声明了 cleanup_spec 且未阻塞，无条件入队（缺变量记 SKIPPED_MISSING_VAR 暴露残留）
        created = ev_in.get("created_resources")
        if isinstance(created, dict) and created:
            case["extracted"] = created
            for k, v in created.items():
                if v is not None:
                    state["vars"][k] = v
                    state["vars"][f"{case['tc_id']}.{k}"] = v
        if isinstance(case.get("cleanup_spec"), dict) and verdict != "BLOCKED":
            _enqueue_cleanup(case["tc_id"], case["role"], case["cleanup_spec"], state)

        # 脱敏落盘证据：脚本权威字段放最后，禁止被提交 JSON 覆盖
        secrets = collect_secrets(env_cfg, sessions)
        safe_ev = redact_value(
            {
                **ev_in,
                "tc_id": case["tc_id"],
                "exec_mode": case["exec_mode"],
                "at": now_iso(),
                "submitted_verdict": args.verdict.upper(),
                "final_verdict": verdict,
                "override_reasons": override_reasons,
            },
            secrets,
        )
        ev_file = evidence_dir(repo, rid) / f"{case['tc_id']}.json"
        atomic_write_text(ev_file, json.dumps(safe_ev, ensure_ascii=False, indent=2) + "\n")
        case["status"] = verdict
        case["verdict_reason"] = reason or verdict
        case["evidence_file"] = format_artifact_path(ev_file, repo)
        if isinstance(ev_in.get("duration_ms"), (int, float)) and not isinstance(ev_in.get("duration_ms"), bool):
            case["duration_ms"] = int(ev_in["duration_ms"])

        # 连续 INFRA_ERROR 熔断计数（与 HTTP 执行器共用）
        _update_infra_breaker(state, verdict)

        propagate_dep_blocks(state)
        save_state(repo, rid, state)

    print(f"已落账 {case['tc_id']} -> {verdict}（{case['verdict_reason']}）")
    if state.get("circuit_broken"):
        print("警告: 连续自动化故障已达上限，已触发熔断并跳过剩余用例！")
    return EXIT_FLOW, _next_hint(state)


def cmd_cleanup(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    with ledger_lock(lock_path(repo, rid)):
        state = load_state(repo, rid)
        if state["phase"] == "initialized":
            raise SmError("尚未执行自动登录与冒烟用例，禁止提前 cleanup 锁死运行", f"先跑 `sm.py auth --run {rid}`")
        pending_cnt = sum(1 for c in state["cases"] if c["status"] == "PENDING")
        if pending_cnt > 0 and not state.get("circuit_broken") and state["phase"] != "blocked":
            raise SmError(
                f"仍有 {pending_cnt} 条用例处于 PENDING，请先完成全部可执行用例后再执行 cleanup",
                _next_hint(state),
            )
        env_cfg = _load_env_for_state(repo, state)
        sessions = load_sessions(repo, rid)
        stats = run_cleanup_queue(state, env_cfg, sessions)
        # 绝不将已封口的 done 倒退回 cleaning；blocked 且仍有 PENDING 时保持 blocked 允许重跑 auth
        if state["phase"] != "done" and (pending_cnt == 0 or state.get("circuit_broken")):
            state["phase"] = "cleaning"
        save_state(repo, rid, state)
    print(
        f"LIFO 数据清理完成：成功 {stats['cleaned']} / 失败 {stats['failed']} / 跳过 {stats['skipped']}（共 {stats['total']} 项）"
    )
    if stats["failed"] > 0:
        print(f"注意: 存在清理失败项，请在报告中按前缀 `{state['smoke_prefix']}` 复核残留数据。")
    if state["phase"] == "done":
        return EXIT_OK if stats["failed"] == 0 else EXIT_FLOW, f"可重跑 `sm.py report --run {rid}` 刷新清理状态"
    return EXIT_FLOW, f"生成最终冒烟报告：`sm.py report --run {rid}`"


def cmd_report(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    rid = resolve_run_id(repo, args.run)
    with ledger_lock(lock_path(repo, rid)):
        state = load_state(repo, rid)
        _load_env_for_state(repo, state)
        out_path, counts = render_report(repo, state)
        rel = format_artifact_path(out_path, repo)
        state["report_file"] = rel
        interim = counts["PENDING"] > 0
        if not interim:
            state["phase"] = "done"
        save_state(repo, rid, state)
    all_ok = counts["FAIL"] == 0 and counts["BLOCKED"] == 0 and counts["INFRA_ERROR"] == 0 and counts["PENDING"] == 0
    print(f"冒烟报告已生成：`{rel}`")
    print(
        f"汇总: PASS={counts['PASS']} | FAIL={counts['FAIL']} | BLOCKED={counts['BLOCKED']} | "
        f"INFRA_ERROR={counts['INFRA_ERROR']} | PENDING={counts['PENDING']}"
    )
    if interim:
        print(f"注意: 仍有 {counts['PENDING']} 条用例处于 PENDING，本报告为阶段性快照（运行未封口，仍可继续执行或重跑 auth）。")
        return EXIT_FLOW, _next_hint(state)
    if all_ok:
        return EXIT_OK, f"冒烟全部通过，审阅报告 `{rel}` 后可进入下一阶段"
    return EXIT_FLOW, f"冒烟存在未通过/阻塞项，查看 `{rel}` 中的失败证据与代码溯源"


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help="目标代码库根目录（默认当前目录）")
    common.add_argument("-o", "--output-dir", default=argparse.SUPPRESS,
                        help="执行产物目录（默认 <当前工作空间>/docs/agentspace/smoke-tester）")
    common.add_argument("--log", default=argparse.SUPPRESS, help="日志路径（默认 <out_dir>/sm.log）")
    common.add_argument("--run", default=argparse.SUPPRESS, help="冒烟运行编号 run_id（不传则用活跃运行）")

    p = argparse.ArgumentParser(
        prog="sm.py",
        description="smoke-tester 引擎：消费 Confirmed test-cases.md，对已有测试环境做自动登录、UI+HTTP 混合冒烟、防假绿校验与 LIFO 清理",
        parents=[common],
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_text: str, func):
        s = sub.add_parser(name, help=help_text, parents=[common])
        s.set_defaults(func=func)
        return s

    s = add("doctor", "探测浏览器驱动（agent-browser / playwright-mcp）并可选校验 env.json", cmd_doctor)
    s.add_argument("--env", default=None, help="待校验的本地 env.json 路径")
    s.add_argument("--driver", default="auto", choices=("auto", "agent-browser", "playwright-mcp", "none"))
    s.add_argument("--allow-non-local", action="store_true", help="允许非本地/非私网测试环境")
    s.add_argument("--because", default=None, help="--allow-non-local 的用户确认原话")

    add("status", "查看当前冒烟运行进度与下一步", cmd_status)

    s = add("init", "校验 Confirmed 用例与环境安全边界，生成拓扑冒烟计划", cmd_init)
    s.add_argument("--cases", required=True, help="已确认的 test-cases.md 路径")
    s.add_argument("--env", required=True, help="本地环境配置 env.json 路径")
    s.add_argument("--driver", default="auto", choices=("auto", "agent-browser", "playwright-mcp", "none"))
    s.add_argument("--accept-draft", action="store_true", help="用户明确同意拿 Draft 用例做冒烟")
    s.add_argument("--allow-pending-conflicts", action="store_true", help="用户明确同意带未仲裁偏差执行冒烟")
    s.add_argument("--allow-non-local", action="store_true", help="用户明确确认对非本地测试环境执行冒烟")
    s.add_argument("--because", default=None, help="上述放行开关的用户原话摘要")

    add("auth", "按逻辑角色执行自动登录并落盘 0600 会话凭据", cmd_auth)
    add("run-http", "批量执行当前所有就绪的 HTTP 冒烟用例", cmd_run_http)
    add("next", "取出下一条就绪的 UI 冒烟用例与留证清单", cmd_next)

    s = add("record", "落账一条 UI 冒烟用例结果（含脚本二次防假绿改判与熔断）", cmd_record)
    s.add_argument("--case", required=True, help="用例编号（如 TC-001）")
    s.add_argument("--verdict", required=True, choices=("PASS", "FAIL", "BLOCKED", "INFRA_ERROR"))
    s.add_argument("--evidence", required=True, help="UI 执行采集的 evidence JSON 文件路径")
    s.add_argument("--reason", default=None, help="结论补充说明")
    s.add_argument("--allow-console-error", action="store_true", help="该用例明确允许控制台错误")
    s.add_argument("--expect-error-response", action="store_true", help="该 UI 用例本身测试业务报错弹窗")

    add("cleanup", "按 LIFO 逆序自动清理本轮写入的测试数据", cmd_cleanup)
    add("report", "生成证据化 Markdown 冒烟报告", cmd_report)
    return p


def run_argv(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    args.repo = getattr(args, "repo", ".")
    args.output_dir = getattr(args, "output_dir", None)
    args.log = getattr(args, "log", None)
    args.run = getattr(args, "run", None)

    repo = Path(args.repo).resolve()
    prev_out_dir = ledger_mod._ACTIVE_OUT_DIR
    ledger_mod._ACTIVE_OUT_DIR = resolve_output_dir(args.output_dir)
    try:
        log = Path(args.log) if args.log else work_dir(repo) / "sm.log"
        probe_only = args.cmd in ("doctor", "status") and args.log is None and not work_dir(repo).exists()
        try:
            setup_logging(log, create_dirs=not probe_only)
        except OSError as e:
            print(f"错误: 日志初始化失败：{e}")
            next_step("检查 --log 路径与目录权限后重试")
            return EXIT_ERR
        try:
            LOG.info("[cmd] sm.py %s repo=%s out_dir=%s", " ".join(argv), repo, work_dir(repo))
            code, nxt = args.func(args, repo)
        except SmError as e:
            LOG.error("[err] %s", e.message)
            print(f"错误: {e.message}")
            next_step(e.hint)
            return EXIT_ERR
        except Exception as e:
            LOG.exception("[crash] unexpected error")
            print(f"错误: 脚本内部异常：{e}")
            next_step("查看 sm.log 排查异常后重试")
            return EXIT_ERR
        LOG.info("[exit] code=%d next=%s", code, nxt)
        next_step(nxt)
        return code
    finally:
        ledger_mod._ACTIVE_OUT_DIR = prev_out_dir
