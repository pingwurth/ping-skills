"""bd.py 命令行入口与 11 个轻协议子命令（stdout 摘要 + 末行 next_step:，退出码 0/1/2）。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex

from . import SKILL_NAME, STATE_VERSION
from .common import (
    EXIT_ERR,
    EXIT_FLOW,
    EXIT_OK,
    LOG,
    BdError,
    atomic_write_text,
    has_banned_word,
    ledger_lock,
    next_step,
    now_iso,
    redact_result,
    redact_secrets,
    rel_inside,
    run_shell_cmd,
    setup_logging,
    sha256_text,
    tail_lines,
    validate_slug,
)
from .export import build_exports, render_final_report, validate_pitfall_payload
from .gates import (
    AUTO_APPROVE_MAX_FILES,
    GateItem,
    changed_since_baseline,
    evaluate_approval_risk,
    exempt_files,
    keep_files,
    run_gates,
)
from .git_guard import (
    all_changed_files,
    capture_baseline,
    compute_changes_fingerprint,
    is_high_risk_path,
    is_test_file,
    is_test_named,
    snapshot_debug_lines,
    snapshot_test_files,
    snapshot_tracked_files,
)
from .ledger import (
    case_path,
    evidence_dir,
    exports_dir,
    format_artifact_path,
    get_active_case,
    import_smoke_failure,
    list_cases,
    load_ledger,
    lock_path,
    rca_doc_path,
    report_doc_path,
    resolve_case,
    resolve_output_dir,
    save_ledger,
    scan_kb,
    set_active_output_dir,
    smoke_tc_status,
    work_dir,
)
from .rca import parse_rca_doc, render_rca_scaffold

_EVIDENCE_PLACEHOLDER = "`<完成 bd.py repro 后填入证据路径>`"


def _hint_for_phase(state: dict) -> str:
    slug = state["case"]
    phase = state["phase"]
    repro = state.get("repro") or {}
    if phase == "repro":
        return (
            f'先实跑红灯复现：`bd.py repro --case {slug} --cmd "<复现命令>"` '
            f'（无法本地复现时经用户确认走 `--unreproducible --evidence <文件> --because "<原话>"`）'
        )
    if phase == "rca":
        return (
            f"在 `{state['rca_doc']}` 填完候选根因（≥2 条）、源码定位（path:line）与最小修复白名单后，"
            f"运行 `bd.py rca --submit --case {slug}`"
        )
    if phase == "await_approval":
        return (
            f'向用户汇报 `{state["rca_doc"]}` 的根因与风险原因，获得同意后执行 '
            f'`bd.py approve --case {slug} --because "<用户原话>"`'
        )
    if phase == "fix":
        if repro.get("mode") == "unreproducible":
            return (
                f"按白名单实施最小修复并补写最小回归单测，完成后执行 "
                f'`bd.py verify --case {slug} --regression-cmd "<单测命令>"`'
            )
        hint = f'按白名单实施最小修复，完成后执行 `bd.py verify --case {slug} --regression-cmd "<回归命令>"`'
        if repro.get("cmd_redacted"):
            hint += '（原复现命令含敏感信息未落盘：须带 `--repro-cmd "<原命令>"` 原样重传）'
        if repro.get("expect_redacted"):
            hint += '（原 --expect-error 含敏感信息未落盘：须带 `--expect-error "<原特征>"` 原样重传）'
        return hint
    if phase == "verified":
        return f"回归验证已通过，执行 `bd.py finish --case {slug}` 结单（可选 `--export pitfall|test-case|all`）"
    if phase == "done":
        return f"排障已结单（报告：`{state.get('report_doc')}`）；如需继续修改，先 `bd.py reopen --case {slug} --reason \"...\"`"
    return f"执行 `bd.py status --case {slug}` 查看状态"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise BdError(
            f"文档不是 UTF-8 编码，读不了：{path}（{exc.reason}）",
            "用 UTF-8 另存该文档后重试",
        )


def _read_doc(repo: Path, rel_or_abs: str | None) -> str | None:
    if not rel_or_abs:
        return None
    p = Path(rel_or_abs)
    full = p if p.is_absolute() else repo.resolve() / p
    return _read_text(full) if full.is_file() else None


def _clean(text: str) -> str:
    """用户自由文本（--because / --reason）进台账与报告前先脱敏：里面常粘着带凭据的链接。"""
    return redact_secrets(str(text or "").strip())


def _print_gates(items: list[GateItem]) -> None:
    if not items:
        print("门禁: 全部 PASS（0 FAIL / 0 WARN）")
        return
    fails = [g for g in items if g.level == "FAIL"]
    warns = [g for g in items if g.level != "FAIL"]
    print(f"门禁: {len(fails)} FAIL / {len(warns)} WARN")
    for g in items:
        loc = f" (L{g.line})" if g.line else ""
        print(f"  - [{g.level}] {g.code}{loc}: {g.message}")


def _has_fail(items: list[GateItem]) -> bool:
    return any(g.level == "FAIL" for g in items)


def _resolve_existing_file(repo: Path, raw: str, label: str) -> Path:
    p = Path(raw)
    if p.is_absolute() and p.is_file():
        return p.resolve()
    for base in (Path.cwd().resolve(), repo.resolve()):
        cand = (base / p).resolve()
        if cand.is_file():
            return cand
    raise BdError(f"{label}不存在：{raw}", "检查文件路径后重试")


def _resolve_existing_path(repo: Path, raw: str, label: str) -> Path:
    """文件或目录都认（smoke-tester 的运行目录两种形态都能传）。"""
    p = Path(raw)
    cands = [p] if p.is_absolute() else [Path.cwd().resolve() / p, repo.resolve() / p]
    for cand in cands:
        if cand.exists():
            return cand.resolve()
    raise BdError(f"{label}不存在：{raw}", "检查路径后重试")


def _next_log_file(ev_dir: Path, prefix: str) -> Path:
    ev_dir.mkdir(parents=True, exist_ok=True)
    idx = 1
    while (ev_dir / f"{prefix}-{idx:02d}.log").exists():
        idx += 1
    return ev_dir / f"{prefix}-{idx:02d}.log"


def _write_cmd_log(log_file: Path, res: dict) -> None:
    """落盘命令日志：命令行与输出一律先脱敏（res 里是原始输出）。"""
    shown = redact_result(res)
    body = [
        f"cmd: {shown['cmd']}",
        f"exit_code: {shown['exit_code']}",
        f"timed_out: {shown['timed_out']}",
        f"duration_ms: {shown['duration_ms']}",
        f"recorded_at: {now_iso()}",
        "",
        "=== STDOUT ===",
        shown["stdout"],
        "",
        "=== STDERR ===",
        shown["stderr"],
        "",
    ]
    atomic_write_text(log_file, "\n".join(body))


def _run_and_log(cmd: str, repo: Path, ev_dir: Path, prefix: str, timeout: int, label: str) -> dict:
    """实跑一条命令：落脱敏日志、打印脱敏摘要；返回原始结果（stdout/stderr 未脱敏，只许内存里匹配）。"""
    res = run_shell_cmd(cmd, repo.resolve(), timeout=timeout)
    log_file = _next_log_file(ev_dir, prefix)
    _write_cmd_log(log_file, res)
    res["log_disp"] = format_artifact_path(log_file, repo)
    shown = redact_result(res)
    print(f"{label} `{shown['cmd']}` → 退出码 {res['exit_code']} ({res['duration_ms']}ms) | 日志: {res['log_disp']}")
    return res


def _print_tail(res: dict, limit: int = 20) -> None:
    shown = redact_result(res)
    combined = f"{shown['stdout']}\n{shown['stderr']}"
    if combined.strip():
        print(tail_lines(combined.strip(), limit))


def cmd_status(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = getattr(args, "case", None) or get_active_case(repo)
    if not slug:
        cases = list_cases(repo)
        if cases:
            print(f"无活跃排障任务，已有台账：{', '.join(cases)}")
            return EXIT_FLOW, f"指定任务续跑：`bd.py status --case {cases[0]}`"
        raise BdError(
            "尚无 bug-debugger 排障台账",
            '先执行 `bd.py init --case <编号> --symptom "<现象>"` 或 `--from-smoke <run_dir>`',
        )
    state = load_ledger(repo, validate_slug(slug))
    print(f"排障编号: {state['case']} | 阶段: {state['phase']} | 产物目录: {work_dir(repo)}")
    print(f"现象: {state.get('symptom') or '-'}")
    print(f"RCA 文档: {state.get('rca_doc')}")
    repro = state.get("repro") or {}
    if repro.get("status") == "recorded":
        print(f"复现: mode={repro.get('mode')} | 证据={', '.join(repro.get('evidence_files') or [])}")
    if state.get("allowed_files"):
        print(f"修复白名单: {', '.join(state['allowed_files'])}")
    ver = state.get("verification") or {}
    if ver.get("passed"):
        print(f"回归验证: PASS @ {ver.get('at')}（指纹 {str(ver.get('diff_sha256') or '')[:12]}）")
    code = EXIT_OK if state["phase"] == "done" else EXIT_FLOW
    return code, _hint_for_phase(state)


def cmd_init(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    raw_slug = getattr(args, "case", None)
    if not raw_slug:
        raise BdError("init 必须指定 --case <排障编号>", '示例：`bd.py init --case order-npe --symptom "下单空指针"`')
    slug = validate_slug(raw_slug)
    if not args.symptom and not args.from_smoke:
        raise BdError(
            "init 必须提供 --symptom 或 --from-smoke 之一",
            '提供故障现象 `--symptom "..."` 或导入冒烟现场 `--from-smoke <run_dir>`',
        )
    if args.allow_no_git and not (args.because or "").strip():
        raise BdError("--allow-no-git 必须提供 --because（用户确认按非 git 目录排障的原话）", "补充 --because 后重试")

    cp = case_path(repo, slug)
    if cp.is_file():
        if not args.reset:
            existing = load_ledger(repo, slug)
            print(f"排障任务 `{slug}` 台账已存在（阶段：{existing['phase']}），按恢复模式继续，不重置既有进度。")
            return EXIT_FLOW, _hint_for_phase(existing)
        try:
            existing = load_ledger(repo, slug)
        except BdError:
            existing = None
        if existing is not None:
            if existing.get("phase") == "done":
                raise BdError(
                    f"排障任务 `{slug}` 已处于 done 终态，禁止直接 --reset 绕开 reopen 生命周期",
                    f'先执行 `bd.py reopen --case {slug} --reason "<原因>"` 再按需 --reset',
                )
            # 进行中的任务：重置会拿现在的文件状态重拍基线，排障期间没还原的改动就被洗成「排障前就有的」
            diff_info = changed_since_baseline(repo, existing)
            illegal = [f for f in all_changed_files(diff_info) if f not in exempt_files(existing)]
            if illegal:
                raise BdError(
                    f"排障期间还有未还原的改动，不能重置 `{slug}`（重置会把它们当成排障前就有的改动）："
                    + "、".join(illegal[:6]),
                    "先还原这些文件再重置；要带着当前进度继续，按上一次的 next_step 续跑即可，不要 --reset",
                )

    ev_dir = evidence_dir(repo, slug)
    ev_dir.mkdir(parents=True, exist_ok=True)

    smoke_info: dict | None = None
    initial_evidence: list[str] = []
    symptom = redact_secrets((args.symptom or "").strip())

    if args.from_smoke:
        smoke_info = import_smoke_failure(args.from_smoke, repo, args.smoke_tc)
        smoke_out = ev_dir / "smoke-import.json"
        atomic_write_text(smoke_out, json.dumps(smoke_info, ensure_ascii=False, indent=2) + "\n")
        smoke_disp = format_artifact_path(smoke_out, repo)
        initial_evidence.append(smoke_disp)
        if not symptom:
            symptom = (
                f"[{smoke_info['tc_id']}] {smoke_info['title']} — "
                f"{smoke_info.get('verdict_reason') or smoke_info['status']}"
            )

    for raw_ev in args.evidence or []:
        ev_abs = _resolve_existing_file(repo, raw_ev, "初始证据文件")
        initial_evidence.append(format_artifact_path(ev_abs, repo))

    baseline = capture_baseline(repo, allow_no_git=args.allow_no_git)
    kb = scan_kb(repo)
    rca_path = rca_doc_path(repo, slug)
    rca_disp = format_artifact_path(rca_path, repo)
    if not rca_path.is_file() or args.reset:
        atomic_write_text(rca_path, render_rca_scaffold(slug, symptom, initial_evidence, smoke_info))

    state = {
        "version": STATE_VERSION,
        "case": slug,
        "phase": "repro",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "repo": str(repo.resolve()),
        "symptom": symptom,
        "rca_doc": rca_disp,
        "report_doc": format_artifact_path(report_doc_path(repo, slug), repo),
        "initial_evidence": initial_evidence,
        "smoke_import": smoke_info,
        "kb": kb,
        "baseline": baseline,
        "repro": None,
        "allowed_files": [],
        "fix_released_at": None,
        "pending_approval": None,
        "approval": None,
        "scope_history": [],
        "verification": None,
        "finished": None,
        "reopen_history": [],
    }
    with ledger_lock(lock_path(repo, slug)):
        save_ledger(repo, slug, state, update_active=True)

    print(f"已初始化排障任务 `{slug}` | 产物目录: {work_dir(repo)}")
    if baseline.get("git_unavailable"):
        print(f"警告: 目标目录是 git 仓库但 git 不可用，已按确认降级：{baseline['git_unavailable']}")
    print(
        f"基线: {'git ' + baseline['head'][:8] if baseline['is_git'] else '非 git 目录（白名单哈希模式）'} "
        f"| 初始脏文件: {len(baseline.get('dirty') or {})}"
    )
    if not baseline.get("is_git"):
        print("提示: 非 git 目录下定位前的生产代码改动拦不住（只跟踪白名单、复现测试与测试文件）。")
    if kb["available"]:
        print(f"探测到知识库: {', '.join(kb['available'])}")
    if smoke_info:
        print(f"已导入 smoke-tester 失败现场: {smoke_info['tc_id']} ({smoke_info['title']})")
    print(f"RCA 脚手架: {rca_disp}")
    return EXIT_FLOW, _hint_for_phase(state)


def _sync_evidence_in_rca(repo: Path, state: dict, new_disp: str, prev_disp: str | None) -> None:
    """让 RCA 脚手架的「复现证据」行跟上最新一次红灯日志。

    只动 `- 复现证据:` 这一行；旧日志仍留在证据清单里，用户写在候选结论、因果链里的引用一个字都不改。
    """
    p = Path(state["rca_doc"])
    full = p if p.is_absolute() else repo.resolve() / p
    if not full.is_file():
        return
    txt = _read_text(full)
    new_name = Path(new_disp).name
    if _EVIDENCE_PLACEHOLDER in txt:
        txt = txt.replace(_EVIDENCE_PLACEHOLDER, f"`{new_disp}`", 1)
    elif prev_disp and Path(prev_disp).name != new_name:
        old_name = Path(prev_disp).name
        lines = txt.split("\n")
        hits = [i for i, ln in enumerate(lines) if ln.lstrip().startswith("- 复现证据")]
        if not hits or new_name in lines[hits[0]] or old_name not in lines[hits[0]]:
            return
        lines[hits[0]] = lines[hits[0]].replace(old_name, new_name)
        txt = "\n".join(lines)
    else:
        return
    atomic_write_text(full, txt)


def cmd_repro(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] not in ("repro", "rca"):
            raise BdError(
                f"当前阶段为 `{state['phase']}`，不能直接执行 repro",
                f'如需重新复现，先执行 `bd.py reopen --case {slug} --to rca --reason "<原因>"`',
            )
        if bool(args.cmd) == bool(args.unreproducible):
            raise BdError(
                "repro 必须在 `--cmd \"<命令>\"` 与 `--unreproducible` 之间二选一",
                '正常复现传 `--cmd "<命令>"`；无法本地复现传 `--unreproducible --evidence <文件> --because "<原话>"`',
            )

        prev = state.get("repro") or {}
        if args.unreproducible and (prev.get("mode") == "cmd" or prev.get("cmd_sha256")):
            raise BdError(
                "本任务已登记过实跑红灯复现，不能再降级成「无法复现」",
                "降级会跳过「原复现命令重跑转绿」这道校验；确要从头再来，换一个 --case 重新 init",
            )

        # 本次新登记的 + 之前登记过的复现测试文件都豁免（重跑 repro 不必每次重复 --repro-test）
        repro_tests = list(prev.get("repro_tests") or [])
        for raw_t in args.repro_test or []:
            rel = rel_inside(repo, raw_t, "--repro-test")
            if not is_test_named(rel):
                raise BdError(
                    f"`--repro-test` 只收测试文件，拒绝生产源码：`{rel}`",
                    "测试目录下的文件、带测试后缀的文件（foo_test.py、foo.test.ts、FooTest.java）或 test_*.py 才算；"
                    "生产代码请等 RCA 放行后进白名单再改",
                )
            if rel not in repro_tests:
                repro_tests.append(rel)

        diff_info = changed_since_baseline(repo, state)
        exempt = exempt_files(state) | set(repro_tests)
        illegal = [f for f in all_changed_files(diff_info) if f not in exempt]
        if illegal:
            print(f"拦截 [premature-edit]: 复现阶段检测到未豁免的代码改动：{', '.join(illegal[:6])}")
            return (
                EXIT_FLOW,
                "先还原非测试代码的改动；若是新建的最小复现单测，请用 `--repro-test <测试文件>` 显式登记",
            )

        ev_dir = evidence_dir(repo, slug)
        ev_list = list(state.get("initial_evidence") or [])
        for old in prev.get("evidence_files") or []:
            if old not in ev_list:
                ev_list.append(old)
        prev_log = prev.get("log_file")

        if args.unreproducible:
            because = _clean(args.because)
            if not because:
                raise BdError("--unreproducible 必须提供 --because（用户批准与阻断原因）", "补充 --because 后重试")
            for raw_ev in args.evidence or []:
                ev_abs = _resolve_existing_file(repo, raw_ev, "静态现场证据")
                disp = format_artifact_path(ev_abs, repo)
                if disp not in ev_list:
                    ev_list.append(disp)
            if not ev_list:
                raise BdError(
                    "--unreproducible 必须附带至少一份静态现场证据（--evidence 或 init 导入的 smoke 证据）",
                    "补充 `--evidence <日志/堆栈文件>` 后重试",
                )
            state["repro"] = {
                "status": "recorded",
                "mode": "unreproducible",
                "recorded_at": now_iso(),
                "because": because,
                "evidence_files": ev_list,
                "repro_tests": repro_tests,
            }
            state["phase"] = "rca"
            save_ledger(repo, slug, state)
            _sync_evidence_in_rca(repo, state, ev_list[-1], prev_log)
            print(f"已登记受控降级复现（无本地红灯）| 静态证据: {', '.join(ev_list)}")
            print("注意：降级模式将在 RCA 通过后强制人工审批，且 verify 阶段必须补写最小回归单测并跑绿。")
            return EXIT_FLOW, _hint_for_phase(state)

        # 正常模式：由脚本实跑复现命令并断言红灯
        res = _run_and_log(args.cmd, repo, ev_dir, "repro", args.timeout, "复现命令")
        log_disp = res["log_disp"]
        _print_tail(res)
        if res["timed_out"]:
            print(f"拦截: 复现命令超过 {args.timeout}s 未结束，尚未获得稳定红灯信号（进程树已终止）。")
            return EXIT_FLOW, "收敛复现脚本缩短耗时，或调大 `--timeout` 后重跑 `bd.py repro`"

        expect_re = args.expect_error or ""
        raw_out = f"{res['stdout']}\n{res['stderr']}"
        expect_tainted = bool(expect_re) and redact_secrets(expect_re) != expect_re
        if expect_re:
            # 特征按原始输出匹配（特征本身可能含密钥，脱敏后就对不上了）；原文只在内存里，不打印不落盘
            try:
                matched = bool(re.search(expect_re, raw_out))
            except re.error as exc:
                raise BdError(f"--expect-error 正则非法：{redact_secrets(str(exc))}", "修正正则表达式后重试")
            if not matched:
                print(f"拦截: 命令输出未命中预期报错特征 `{redact_secrets(expect_re)}`，判定尚未稳定复现。")
                return EXIT_FLOW, "调整复现命令或 `--expect-error` 确认精准命中故障现象后重跑 `bd.py repro`"
        elif res["exit_code"] == 0:
            print("拦截: 复现命令返回退出码 0（绿灯），未复现故障；禁止在无红灯信号时进入定位。")
            return EXIT_FLOW, "构造能触发该故障失败的命令/最小单测后重跑 `bd.py repro`（若故障本身返回 0，可加 `--expect-error <特征>`）"

        # 含凭据的命令只存脱敏文本与指纹：verify 须用 --repro-cmd 原样重传
        redacted_cmd = redact_secrets(args.cmd)
        if log_disp not in ev_list:
            ev_list.append(log_disp)
        state["repro"] = {
            "status": "recorded",
            "mode": "cmd",
            "cmd": redacted_cmd,
            "cmd_sha256": sha256_text(args.cmd),
            "cmd_redacted": redacted_cmd != args.cmd,
            "expect_error": redact_secrets(expect_re),
            "expect_sha256": sha256_text(expect_re) if expect_re else "",
            "expect_redacted": expect_tainted,
            "exit_code": res["exit_code"],
            "duration_ms": res["duration_ms"],
            "timeout": args.timeout,
            "log_file": log_disp,
            "recorded_at": now_iso(),
            "evidence_files": ev_list,
            "repro_tests": repro_tests,
        }
        state["phase"] = "rca"
        save_ledger(repo, slug, state)
        _sync_evidence_in_rca(repo, state, log_disp, prev_log)
        print(f"红灯复现已落盘确认（证据：`{log_disp}`），推进至 rca 阶段。")
        return EXIT_FLOW, _hint_for_phase(state)


def _snapshot_non_git(repo: Path, state: dict, files: list[str]) -> None:
    """非 git 目录：记住白名单/复现测试文件此刻的内容哈希与已有调试打印（已记过的不覆盖）。"""
    base = state.setdefault("baseline", {})
    known = set(base.get("tracked_files") or {})
    fresh = [f for f in files if f not in known]
    if not fresh:
        return
    base.setdefault("tracked_files", {}).update(snapshot_tracked_files(repo, fresh))
    base.setdefault("debug_lines", {}).update(snapshot_debug_lines(repo, fresh))


def cmd_rca(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    if not args.submit:
        raise BdError("rca 子命令需要传 --submit 提交根因证据链", "运行 `bd.py rca --submit`")
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] not in ("repro", "rca", "await_approval"):
            raise BdError(
                f"当前阶段为 `{state['phase']}`，无需重复提交 RCA",
                f'如需修正根因，先执行 `bd.py reopen --case {slug} --to rca --reason "<原因>"`',
            )
        rca_text = _read_doc(repo, state.get("rca_doc"))
        items, _, _, norm_allowed = run_gates(repo, state, rca_text, stage="rca")
        _print_gates(items)
        if _has_fail(items):
            return EXIT_FLOW, f"修正上述 FAIL 项（编辑 `{state['rca_doc']}` 或还原越界修改）后重跑 `bd.py rca --submit --case {slug}`"

        if state.get("fix_released_at"):
            # 放行过修复（含 scope --add 扩围）后重新提交：白名单只增不减，不丢用户批准过的扩围
            merged = list(norm_allowed)
            for rel in state.get("allowed_files") or []:
                if rel not in merged:
                    merged.append(rel)
            norm_allowed = merged
        state["allowed_files"] = norm_allowed
        if not (state.get("baseline") or {}).get("is_git"):
            _snapshot_non_git(repo, state, norm_allowed + list((state.get("repro") or {}).get("repro_tests") or []))
            if state["baseline"].get("test_files") is None:
                state["baseline"]["test_files"] = snapshot_test_files(repo)

        needs_approval, reasons = evaluate_approval_risk(state, norm_allowed, force_require=args.require_approval)
        if needs_approval:
            state["phase"] = "await_approval"
            state["pending_approval"] = {"reasons": reasons, "at": now_iso()}
            save_ledger(repo, slug, state)
            print("分级放行判定：触发人工审批（暂停改码）")
            for r in reasons:
                print(f"  - 风险原因: {r}")
            print(f"  - 计划修改白名单: {', '.join(norm_allowed)}")
            return EXIT_FLOW, _hint_for_phase(state)

        state["phase"] = "fix"
        state["pending_approval"] = None
        state["fix_released_at"] = now_iso()
        save_ledger(repo, slug, state)
        print(
            f"RCA 门禁全过且为低风险（本地红灯 ∧ {len(norm_allowed)} 文件 ≤ {AUTO_APPROVE_MAX_FILES} ∧ 无高危路径），"
            "已自动放行进入 fix。"
        )
        print(f"锁定修复白名单: {', '.join(norm_allowed)}")
        return EXIT_FLOW, _hint_for_phase(state)


def cmd_approve(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    if not (args.because or "").strip():
        raise BdError("approve 必须提供 --because（用户批准原话摘要）", '补充 `--because "<用户原话>"` 后重试')
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] != "await_approval":
            raise BdError(
                f"当前阶段为 `{state['phase']}`，不在待审批状态（await_approval）",
                _hint_for_phase(state),
            )
        # 等待审批期间再复检一遍：没偷改生产源码，白名单也和提交时一致
        rca_text = _read_doc(repo, state.get("rca_doc"))
        items, _, _, norm_allowed = run_gates(repo, state, rca_text, stage="rca")
        if _has_fail(items):
            _print_gates(items)
            return EXIT_FLOW, f"审批前复检发现 FAIL 项，修正后重试 `bd.py approve --case {slug} --because \"...\"`"
        if sorted(norm_allowed) != sorted(state.get("allowed_files") or []):
            print("拦截: RCA 文档在等待审批期间被改动，「允许修改文件」与提交审批时不一致：")
            print(f"  - 提交时: {', '.join(state.get('allowed_files') or []) or '无'}")
            print(f"  - 文档现在: {', '.join(norm_allowed) or '无'}")
            return EXIT_FLOW, f"重新提交 `bd.py rca --submit --case {slug}`（按最新白名单重新判定风险）后再审批"

        pending = state.get("pending_approval") or {}
        state["approval"] = {
            "reasons": pending.get("reasons") or [],
            "because": _clean(args.because),
            "at": now_iso(),
        }
        state["pending_approval"] = None
        state["phase"] = "fix"
        state["fix_released_at"] = now_iso()
        save_ledger(repo, slug, state)
        print(f"已登记人工批准并放行进入 fix | 修复白名单: {', '.join(state['allowed_files'])}")
        return EXIT_FLOW, _hint_for_phase(state)


def cmd_scope(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    if not args.add:
        raise BdError("scope 需要提供 --add <文件路径>...", '示例：`bd.py scope --add src/b.py --reason "需同步调整调用方"`')
    reason = _clean(args.reason)
    if not reason:
        raise BdError("scope --add 必须提供 --reason 说明扩围原因", '补充 `--reason "<原因>"` 后重试')
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] not in ("fix", "verified"):
            raise BdError(
                f"当前阶段为 `{state['phase']}`，仅允许在 fix / verified 阶段调整修复白名单",
                _hint_for_phase(state),
            )
        new_files: list[str] = []
        for raw_p in args.add:
            rel = rel_inside(repo, raw_p, "--add 路径")
            if (repo.resolve() / rel).is_dir():
                raise BdError(
                    f"白名单须列出具体文件，`{rel}` 是目录",
                    "逐个列出要改的文件后重试",
                )
            if rel not in state["allowed_files"] and rel not in new_files:
                new_files.append(rel)
        if not new_files:
            print("指定路径均已在修复白名单内，无需扩围。")
            return EXIT_FLOW, _hint_for_phase(state)

        because = _clean(args.because)
        merged = list(state["allowed_files"]) + new_files
        hit_high = [f for f in new_files if is_high_risk_path(f)]
        if (len(merged) > AUTO_APPROVE_MAX_FILES or hit_high) and not because:
            reason_txt = []
            if len(merged) > AUTO_APPROVE_MAX_FILES:
                reason_txt.append(f"扩围后共 {len(merged)} 个文件超过 {AUTO_APPROVE_MAX_FILES}")
            if hit_high:
                reason_txt.append(f"新增高危路径：{', '.join(hit_high)}")
            print(f"拦截: 本次扩围触发风险升级（{'；'.join(reason_txt)}），须获用户同意后补 `--because \"<用户原话>\"`。")
            # 提示里的命令要能原样执行：用户文本与路径都按 shell 规则加引号
            quoted = " ".join(shlex.quote(f) for f in new_files)
            return (
                EXIT_FLOW,
                f"征得用户同意后执行 `bd.py scope --case {slug} --add {quoted} "
                f"--reason {shlex.quote(reason)} --because \"<用户原话>\"`",
            )

        state["allowed_files"] = merged
        state.setdefault("scope_history", []).append(
            {"at": now_iso(), "added": new_files, "reason": reason, "because": because}
        )
        if not (state.get("baseline") or {}).get("is_git"):
            _snapshot_non_git(repo, state, new_files)
        if state["phase"] == "verified":
            state["phase"] = "fix"
            state["verification"] = None
        save_ledger(repo, slug, state)
        print(f"已扩围修复白名单（新增：{', '.join(new_files)}；当前共 {len(merged)} 个文件）。")
        return EXIT_FLOW, _hint_for_phase(state)


def _resolve_repro_cmd(repro: dict, override: str | None) -> str | None:
    """verify 要重跑的复现命令：默认用台账登记的；--repro-cmd 只能原样重传（指纹一致），换不成别的命令。"""
    if repro.get("cmd_redacted"):
        if not override:
            print("拦截: 原复现命令含敏感信息、台账只存指纹，须用 `--repro-cmd \"<原命令>\"` 原样重传后才能验绿。")
            return None
    elif override is None:
        return repro.get("cmd") or ""
    if repro.get("cmd_sha256") and sha256_text(override) != repro.get("cmd_sha256"):
        print("拦截: `--repro-cmd` 与 `bd.py repro` 登记的复现命令不一致（指纹不同）：verify 只重跑同一条命令，不能换成别的命令。")
        return None
    return override


def _resolve_expect_error(repro: dict, override: str | None) -> str | None:
    """verify 用的报错特征：默认用台账登记的；传了 --expect-error 就必须与登记的一致。

    含敏感信息的特征只存了指纹，必须用 --expect-error 原样重传。
    """
    if override is None:
        if repro.get("expect_redacted"):
            print("拦截: 复现时的 `--expect-error` 含敏感信息、台账只存指纹，须用 `--expect-error \"<原特征>\"` 原样重传。")
            return None
        return repro.get("expect_error") or ""
    if repro.get("expect_sha256") and sha256_text(override) != repro.get("expect_sha256"):
        print("拦截: `--expect-error` 与 `bd.py repro` 登记的报错特征不一致（指纹不同）：verify 只认复现时登记的那条特征。")
        return None
    return override


_NOOP_CMDS = {"true", ":", "false", "echo", "printf", "exit", "pwd", "ls", "cd", "pass"}


_NOOP_CMDS = {"true", ":", "false", "echo", "printf", "exit", "pwd", "ls", "cd", "pass"}
# 只做转发的命令：不开 pipefail 时，管道前面那条命令的退出码会被它们吞掉
_PASSTHROUGH_CMDS = {"cat", "tee", "tail", "head", "more", "less"}
_SEG_OPERATORS = {"||", "&&", ";", "|", "(", ")"}


def _segments(cmd: str) -> list[tuple[str | None, list[str]]]:
    """把命令拆成 [(前置操作符或 None, [词…])]；引号不配对抛 ValueError。"""
    lex = shlex.shlex(cmd.replace("\n", ";"), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""   # 命令里的 # 多半是路径或参数的一部分，不当注释截断
    segments: list[tuple[str | None, list[str]]] = []
    prev: str | None = None
    words: list[str] = []
    for token in lex:
        if token in _SEG_OPERATORS:
            if words:
                segments.append((prev, words))
            prev = token
            words = []
        else:
            words.append(token)
    if words:
        segments.append((prev, words))
    return segments


def _is_noop_cmd(cmd: str) -> bool:
    """这条命令能不能充当回归验证。

    只看命令末尾那条（可能带 | 管道）：它的退出码就是整条命令的退出码。末尾是空命令（`|| true`、`; echo ok`），
    或者管道末端是 cat/tee 这类转发命令又没开 pipefail，前面的测试失败都会被吞掉。
    """
    try:
        segments = _segments(cmd)
    except ValueError:
        return True   # 引号不配对，判断不了就当它不合格
    if not segments:
        return True

    def base_name(words: list[str]) -> str:
        return words[0].rsplit("/", 1)[-1] if words else ""

    def noop(words: list[str]) -> bool:
        name = base_name(words)
        if words and words[-1] == "&":
            return True   # 放后台：命令立刻返回 0
        if name == "exit":
            return len(words) == 1 or words[1] == "0"
        return name in _NOOP_CMDS or name.startswith(">")

    tail = []
    for op, words in reversed(segments):
        tail.insert(0, (op, words))
        if op != "|":
            break
    lead_op, lead = tail[0]
    if noop(lead):
        return True
    if len(tail) > 1 and base_name(tail[-1][1]) in _PASSTHROUGH_CMDS:
        first = segments[0][1]
        pipefail = bool(first) and first[0] == "set" and "pipefail" in first
        return not pipefail
    return False


def _has_test_diff(diff_info: dict[str, list[str]], declared: set[str]) -> bool:
    """本次是否新增/修改了测试文件（删掉旧测试不算）。"""
    return any(is_test_file(f) or f in declared for f in diff_info["added"] + diff_info["modified"])


def cmd_verify(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        if state["phase"] not in ("fix", "verified"):
            raise BdError(
                f"当前阶段为 `{state['phase']}`，禁止绕过 RCA 放行直接执行 verify",
                _hint_for_phase(state),
            )
        rca_text = _read_doc(repo, state.get("rca_doc"))
        items, _, diff_info, _ = run_gates(repo, state, rca_text, stage="verify")
        if _has_fail(items):
            _print_gates(items)
            return EXIT_FLOW, f"修掉上述 diff/门禁 FAIL 后重跑 `bd.py verify --case {slug}`"

        repro = state.get("repro") or {}
        declared = set(repro.get("repro_tests") or [])
        reg_cmds = list(args.regression_cmd or [])
        degraded = repro.get("mode") == "unreproducible"
        if degraded:
            if not _has_test_diff(diff_info, declared):
                print("拦截 [repro-test-required]: 本次走了无本地复现降级模式，修复时必须新增或修改最小回归单测文件。")
                return EXIT_FLOW, f"新增或更新最小回归单测后重跑 `bd.py verify --case {slug} --regression-cmd \"<单测命令>\"`"
            if not reg_cmds:
                print("拦截: 降级模式验证必须传至少一条 `--regression-cmd` 实跑回归单测转绿。")
                return EXIT_FLOW, f'传入 `--regression-cmd "<单测命令>"` 重跑 `bd.py verify --case {slug}`'

        # 没给 --timeout 时：原复现命令沿用 repro 当时登记的超时（同一条命令不该第二次才超时），回归命令用默认值
        repro_timeout = args.timeout if args.timeout is not None else int(repro.get("timeout") or 120)
        reg_timeout = args.timeout if args.timeout is not None else 120
        ev_dir = evidence_dir(repo, slug)
        repro_recheck: dict | None = None
        manual_verify: dict | None = None

        # 活环境验绿只是补充证据：只认「init --from-smoke 导入的那条用例在重跑的冒烟里是 PASS」
        if args.manual_verify:
            because = _clean(args.because)
            if not args.evidence or not because:
                raise BdError(
                    "--manual-verify 必须同时提供 --evidence <重跑后的 smoke 运行目录或 state.json> 与 --because <说明>",
                    '示例：`bd.py verify --manual-verify --evidence <runs/<run_id>> --because "重跑冒烟 PASS"`',
                )
            tc_id = str((state.get("smoke_import") or {}).get("tc_id") or "")
            if not tc_id:
                raise BdError(
                    "--manual-verify 只适用于 `init --from-smoke` 导入的冒烟失败现场",
                    "须附重跑后的 smoke-tester 运行目录或 state.json（同一用例须为 PASS）；本地可复现的故障直接 `bd.py verify` 实跑",
                )
            status = smoke_tc_status(args.evidence, repo, tc_id)
            if status != "PASS":
                print(f"拦截: 活环境证据里用例 `{tc_id}` 的结论是 `{status or '缺失'}`，不是 PASS，不构成验绿证据。")
                return EXIT_FLOW, f"修复并重跑 `sm.py` 至 `{tc_id}` PASS 后，再带新的运行目录执行 `bd.py verify --case {slug}`"
            ev_abs = _resolve_existing_path(repo, args.evidence, "活环境验绿证据")
            manual_verify = {
                "evidence": format_artifact_path(ev_abs, repo),
                "because": because,
                "at": now_iso(),
            }
            print(f"已登记活环境验绿证据: `{tc_id}` PASS（{manual_verify['evidence']}）")

        # 原复现命令由脚本亲自重跑转绿（manual-verify 不能顶替）
        if repro.get("mode") == "cmd":
            cmd_to_run = _resolve_repro_cmd(repro, args.repro_cmd)
            if cmd_to_run is None:
                return EXIT_FLOW, f'用 `--repro-cmd "<原复现命令>"` 原样重传后重跑 `bd.py verify --case {slug}`'
            expect_re = _resolve_expect_error(repro, args.expect_error)
            if expect_re is None:
                return EXIT_FLOW, f'用 `--expect-error "<原报错特征>"` 原样重传后重跑 `bd.py verify --case {slug}`'
            res = _run_and_log(cmd_to_run, repo, ev_dir, "verify-repro", repro_timeout, "[复现转绿校验]")
            raw_out = f"{res['stdout']}\n{res['stderr']}"
            still_err = bool(expect_re and re.search(expect_re, raw_out))
            if res["timed_out"]:
                print(
                    f"拦截: 原复现命令重跑超时（超过 {repro_timeout}s 未结束；复现时登记的 --timeout 为 "
                    f"{repro.get('timeout') or 120}s），进程树已终止，尚不能判断是否转绿。"
                )
                return EXIT_FLOW, f'用 `bd.py verify --case {slug} --timeout <更长的秒数>` 重试'
            if res["exit_code"] != 0 or still_err:
                _print_tail(res)
                print("拦截: 原复现命令尚未转绿（退出码非 0 或仍命中原报错特征）。")
                return EXIT_FLOW, f"继续定位修复后再执行 `bd.py verify --case {slug}`"
            repro_recheck = {
                "cmd": redact_secrets(cmd_to_run),
                "exit_code": res["exit_code"],
                "duration_ms": res["duration_ms"],
                "log_file": res["log_disp"],
            }

        reg_runs: list[dict] = []
        for idx, rcmd in enumerate(reg_cmds, 1):
            if _is_noop_cmd(rcmd):
                print(
                    f"拦截: 回归命令 #{idx} `{redact_secrets(rcmd)}` 不执行任何检查，或会吞掉前面命令的退出码"
                    "（如 `|| true`、`; echo ok`、`| tee`），不能充当回归验证。"
                )
                return EXIT_FLOW, f'换成真正跑单测/构建、且退出码不被吞的 `--regression-cmd "<命令>"` 后重跑 `bd.py verify --case {slug}`'
            res = _run_and_log(rcmd, repo, ev_dir, f"verify-reg-{idx}", reg_timeout, f"[回归校验 {idx}/{len(reg_cmds)}]")
            if res["timed_out"] or res["exit_code"] != 0:
                _print_tail(res)
                what = f"超过 {reg_timeout}s 未结束" if res["timed_out"] else "执行失败"
                print(f"拦截: 回归命令 #{idx} {what}，禁止放行结单。")
                return EXIT_FLOW, f"修复回归失败后重跑 `bd.py verify --case {slug}`"
            reg_runs.append(
                {
                    "cmd": redact_secrets(rcmd),
                    "exit_code": res["exit_code"],
                    "duration_ms": res["duration_ms"],
                    "log_file": res["log_disp"],
                }
            )

        # 命令跑完再审计一次：验证命令自己写出的文件也要过白名单与探针检查
        items, _, diff_info, _ = run_gates(repo, state, rca_text, stage="verify")
        if _has_fail(items):
            _print_gates(items)
            return EXIT_FLOW, f"验证命令运行后工作区出现门禁 FAIL（如命令改写了白名单外文件或留下调试输出）：处理后重跑 `bd.py verify --case {slug}`"

        diff_fp = compute_changes_fingerprint(repo, state.get("baseline") or {}, keep_files(state))
        changed_all = all_changed_files(diff_info)
        state["verification"] = {
            "passed": True,
            "at": now_iso(),
            "diff_sha256": diff_fp,
            "has_test_diff": _has_test_diff(diff_info, declared),
            "repro_recheck": repro_recheck,
            "manual_verify": manual_verify,
            "regression_runs": reg_runs,
        }
        state["phase"] = "verified"
        save_ledger(repo, slug, state)
        print(f"回归验证全部转绿，已锁定变更指纹 `{diff_fp[:12]}`（变更文件 {len(changed_all)} 个）。")
        return EXIT_OK, _hint_for_phase(state)


def cmd_check(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_case(repo, getattr(args, "case", None))
    state = load_ledger(repo, slug)
    rca_text = _read_doc(repo, state.get("rca_doc"))
    items, _, _, _ = run_gates(repo, state, rca_text, stage="check", strict=args.strict)
    print(f"排障编号: {slug} | 阶段: {state['phase']} | 模式: {'strict' if args.strict else 'normal'}")
    _print_gates(items)
    code = EXIT_FLOW if (_has_fail(items) or state["phase"] != "done") else EXIT_OK
    return code, _hint_for_phase(state)


def _run_exports(repo: Path, state: dict, rca_doc, kind: str) -> list[str]:
    """导出回流草案：先把要导出的每一份都在内存里备好、过完检查，再一起落盘。"""
    slug = state["case"]
    plan = build_exports(exports_dir(repo), kind, slug, state, rca_doc)
    exports_dir(repo).mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for path, text, errs in plan:
        atomic_write_text(path, text)
        disp = format_artifact_path(path, repo)
        written.append(disp)
        if path.name.endswith("-pitfall.json"):
            if errs:
                print(f"避坑提案已写出（需补正 {len(errs)} 项）：{disp}")
                for e in errs:
                    print(f"  - {e}")
            else:
                print(f"已导出 function-bug-finder 兼容避坑提案（校验 PASS）：{disp}")
        else:
            print(f"已导出 test-case-generator 兼容回归用例草案：{disp}")
    return written


def cmd_finish(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        rca_text = _read_doc(repo, state.get("rca_doc"))
        items, rca_doc, diff_info, _ = run_gates(repo, state, rca_text, stage="finish", strict=True)
        if _has_fail(items):
            _print_gates(items)
            return EXIT_FLOW, "先满足全部终态门禁（尤其是重跑 `bd.py verify` 确保变更指纹一致）后再执行 `bd.py finish`"

        exported: list[str] = []
        if args.export and rca_doc is not None:
            exported = _run_exports(repo, state, rca_doc, args.export)

        rep_path = report_doc_path(repo, slug)
        render_final_report(rep_path, state, rca_doc, diff_info, exported)
        rep_disp = format_artifact_path(rep_path, repo)
        state["report_doc"] = rep_disp
        state["finished"] = {"at": now_iso(), "exports": exported}
        state["phase"] = "done"
        save_ledger(repo, slug, state)
        print(f"排障任务 `{slug}` 已结单 | 报告: {rep_disp}")
        if state.get("smoke_import"):
            print("提示：若本次源自 smoke-tester 失败，部署修复版本后可重跑 `sm.py` 闭环确认活环境。")
        return EXIT_OK, _hint_for_phase(state)


def cmd_export(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    if args.validate:
        target = _resolve_existing_file(repo, args.validate, "待校验避坑提案文件")
        try:
            data = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise BdError(f"JSON 读取失败：{exc}", "检查 JSON 语法后重试")
        errs = validate_pitfall_payload(data, target.name)
        if errs:
            print(f"避坑提案校验 FAIL（{len(errs)} 项）：")
            for e in errs:
                print(f"  - {e}")
            return EXIT_FLOW, f"修正 `{args.validate}` 后重跑 `bd.py export --validate {shlex.quote(args.validate)}`"
        print(f"避坑提案校验 PASS：{target.name}（可直接交给用户确认并入 function-bug-finder）")
        return EXIT_OK, "将提案呈给用户审阅，确认后再合入 function-bug-finder 知识库"

    if not args.kind:
        raise BdError("export 需要传 `--kind pitfall|test-case|all` 或 `--validate <file>`", "补充参数后重试")
    slug = resolve_case(repo, getattr(args, "case", None))
    state = load_ledger(repo, slug)
    rca_text = _read_doc(repo, state.get("rca_doc"))
    if not rca_text:
        raise BdError("RCA 文档不存在，无法导出草案", _hint_for_phase(state))
    if not state.get("allowed_files") and not state.get("fix_released_at"):
        raise BdError(
            "RCA 尚未提交通过，不能导出草案（现在导出的只是脚手架占位符）",
            f"先完成根因定位并执行 `bd.py rca --submit --case {slug}`",
        )
    # 单独导出不走门禁：至少把禁用词拦住（草案会原样带走 RCA 的措辞）
    if has_banned_word(rca_text):
        raise BdError(
            f"RCA 文档 `{state['rca_doc']}` 包含提示词禁用词，不能导出",
            "改写相关措辞（候选根因 / 推论 / 前提 / 若…则…）后再导出",
        )
    _run_exports(repo, state, parse_rca_doc(rca_text), args.kind)
    return EXIT_OK, "审阅并按需润色导出的草案（避坑提案可用 `bd.py export --validate <file>` 复检）"


def cmd_reopen(args: argparse.Namespace, repo: Path) -> tuple[int, str]:
    reason = _clean(args.reason)
    if not reason:
        raise BdError("reopen 必须提供 --reason 说明重开原因", '补充 `--reason "<原因>"` 后重试')
    slug = resolve_case(repo, getattr(args, "case", None))
    with ledger_lock(lock_path(repo, slug)):
        state = load_ledger(repo, slug)
        target_phase = args.to or "rca"
        if target_phase == "fix" and not state.get("fix_released_at"):
            # 白名单在 rca --submit 时就冻结了，待审批的任务也有：放行与否只认 fix_released_at
            raise BdError(
                f"任务还没放行过修复（当前阶段 `{state['phase']}`），不能 reopen 到 fix 绕过审批",
                f'待审批的任务先执行 `bd.py approve --case {slug} --because "<用户原话>"`；要重新定位用 `--to rca`',
            )
        prev = state["phase"]
        state["phase"] = target_phase
        state["verification"] = None
        state["finished"] = None
        if target_phase == "rca":
            state["pending_approval"] = None
        state.setdefault("reopen_history", []).append(
            {"at": now_iso(), "from": prev, "to": target_phase, "reason": reason}
        )
        save_ledger(repo, slug, state)
        print(f"已重开排障任务 `{slug}`：{prev} → {target_phase}（原因：{reason}）")
        return EXIT_FLOW, _hint_for_phase(state)


def _add_global_args(parser: argparse.ArgumentParser, suppress: bool) -> None:
    d_repo = argparse.SUPPRESS if suppress else None
    d_opt = argparse.SUPPRESS if suppress else None
    parser.add_argument("--repo", default=d_repo, help="目标代码仓库根目录（默认当前工作目录）")
    parser.add_argument(
        "-o", "--output-dir", dest="output_dir", default=d_opt,
        help="产物输出目录（默认 <WORKSPACE>/docs/agentspace/bug-debugger）",
    )
    parser.add_argument("--log", default=d_opt, help="详细日志路径（默认 <out_dir>/bd.log）")
    parser.add_argument("--case", default=d_opt, help="排障任务编号 slug")


def build_parser() -> argparse.ArgumentParser:
    common_parent = argparse.ArgumentParser(add_help=False)
    _add_global_args(common_parent, suppress=True)

    p = argparse.ArgumentParser(
        prog="bd.py",
        description="bug-debugger 故障排查与修复轻协议引擎（复现 → 根因 → 最小修复 → 回归转绿 → 结单）",
    )
    _add_global_args(p, suppress=False)
    subs = p.add_subparsers(dest="command", required=True)

    subs.add_parser("status", parents=[common_parent], help="查看台账状态与中断恢复下一步")

    p_init = subs.add_parser("init", parents=[common_parent], help="登记故障现场、拍摄基线并生成 RCA 脚手架")
    p_init.add_argument("--symptom", help="故障现象描述")
    p_init.add_argument("--from-smoke", dest="from_smoke", help="导入 smoke-tester 运行目录或 state.json")
    p_init.add_argument("--smoke-tc", dest="smoke_tc", help="当 smoke-tester 有多条失败用例时指定 TC 编号")
    p_init.add_argument("--evidence", action="append", default=[], help="附带初始现场证据文件（可多次指定）")
    p_init.add_argument("--reset", action="store_true", help="重置未结单的同名任务台账")
    p_init.add_argument(
        "--allow-no-git", dest="allow_no_git", action="store_true",
        help="目标目录是 git 仓库但 git 不可用时，经用户确认后按非 git 目录排障（防乱改门禁会失效）",
    )
    p_init.add_argument("--because", help="--allow-no-git 的用户确认原话")

    p_repro = subs.add_parser("repro", parents=[common_parent], help="实跑复现命令断言红灯，或登记受控降级")
    p_repro.add_argument("--cmd", help="在 --repo 下实跑的复现命令")
    p_repro.add_argument(
        "--expect-error", dest="expect_error",
        help="预期报错输出正则：给了就以命中为准（退出码不限，用于命令本身返回 0 的故障）",
    )
    p_repro.add_argument(
        "--repro-test", dest="repro_test", action="append", default=[],
        help="显式登记新增/修改的复现测试文件路径（只收测试文件）",
    )
    p_repro.add_argument("--timeout", type=int, default=120, help="命令超时秒数（默认 120）")
    p_repro.add_argument("--unreproducible", action="store_true", help="无法本地复现时的受控降级模式")
    p_repro.add_argument("--evidence", action="append", default=[], help="降级模式下的静态现场证据文件（可多次指定）")
    p_repro.add_argument("--because", help="用户确认降级的原话与阻断原因")

    p_rca = subs.add_parser("rca", parents=[common_parent], help="提交根因证据链并触发防乱改与分级放行门禁")
    p_rca.add_argument("--submit", action="store_true", help="校验并提交 RCA 文档")
    p_rca.add_argument(
        "--require-approval", dest="require_approval", action="store_true", help="强制要求人工审批后才放行改码"
    )

    p_app = subs.add_parser("approve", parents=[common_parent], help="批准高风险 RCA 方案并放行进入 fix")
    p_app.add_argument("--because", required=True, help="用户批准原话摘要")

    p_scope = subs.add_parser("scope", parents=[common_parent], help="修复期显式扩充允许修改文件白名单")
    p_scope.add_argument("--add", nargs="+", required=True, help="需新增允许修改的仓库内相对路径")
    p_scope.add_argument("--reason", required=True, help="扩围原因")
    p_scope.add_argument("--because", help="当扩围后超 3 文件或触及高危路径时的用户确认原话")

    p_ver = subs.add_parser("verify", parents=[common_parent], help="实跑复现转绿 + 关联回归测试，并锁死变更指纹")
    p_ver.add_argument(
        "--regression-cmd", dest="regression_cmd", action="append", default=[],
        help="关联回归测试/构建命令（可多次指定）",
    )
    p_ver.add_argument(
        "--repro-cmd", dest="repro_cmd",
        help="原样重传 `bd.py repro` 登记的复现命令（仅当该命令含敏感信息未落盘时必填；指纹须一致）",
    )
    p_ver.add_argument(
        "--manual-verify", dest="manual_verify", action="store_true",
        help="补充活环境验绿证据（仅限 --from-smoke 导入的用例，且不顶替脚本实跑）",
    )
    p_ver.add_argument(
        "--expect-error", dest="expect_error",
        help="原样重传复现时含敏感信息的 --expect-error（指纹须一致）",
    )
    p_ver.add_argument("--evidence", help="--manual-verify 附带的 smoke-tester 运行目录或 state.json")
    p_ver.add_argument("--because", help="--manual-verify 验绿说明")
    p_ver.add_argument(
        "--timeout", type=int, default=None,
        help="单条验证命令超时秒数（不给时：原复现命令沿用 repro 的 --timeout，回归命令 120）",
    )

    p_chk = subs.add_parser("check", parents=[common_parent], help="只读检查当前适用门禁")
    p_chk.add_argument("--strict", action="store_true", help="按终态严格口径检查")

    p_fin = subs.add_parser("finish", parents=[common_parent], help="校验终态门禁与指纹一致，输出报告并结单")
    p_fin.add_argument("--export", choices=("pitfall", "test-case", "all"), help="同时导出下游知识回流草案")

    p_exp = subs.add_parser("export", parents=[common_parent], help="独立导出或校验下游知识回流草案")
    p_exp.add_argument("--kind", choices=("pitfall", "test-case", "all"), help="导出草案类型")
    p_exp.add_argument("--validate", help="校验一份 function-bug-finder 避坑提案 JSON")

    p_reo = subs.add_parser("reopen", parents=[common_parent], help="重开已结单或需修正根因的排障任务")
    p_reo.add_argument("--reason", required=True, help="重开原因")
    p_reo.add_argument("--to", choices=("rca", "fix"), default="rca", help="回退目标阶段（默认 rca）")

    return p


_HANDLERS = {
    "status": cmd_status,
    "init": cmd_init,
    "repro": cmd_repro,
    "rca": cmd_rca,
    "approve": cmd_approve,
    "scope": cmd_scope,
    "verify": cmd_verify,
    "check": cmd_check,
    "finish": cmd_finish,
    "export": cmd_export,
    "reopen": cmd_reopen,
}


def run_argv(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_ERR
        return EXIT_OK if code == 0 else EXIT_ERR

    repo = (
        Path(os.path.expanduser(str(args.repo))).resolve() if getattr(args, "repo", None) else Path.cwd().resolve()
    )
    if not repo.is_dir():
        print(f"错误: 目标仓库目录不存在：{repo}")
        next_step("传入存在的 --repo 目录后重试")
        return EXIT_ERR

    out_dir = resolve_output_dir(getattr(args, "output_dir", None))
    set_active_output_dir(out_dir)
    log_path = Path(args.log).resolve() if getattr(args, "log", None) else (out_dir / "bd.log")
    create_dirs = args.command not in ("status", "check")
    setup_logging(log_path, create_dirs=create_dirs)

    try:
        LOG.info("cmd=%s repo=%s out=%s", args.command, repo, out_dir)
        code, hint = _HANDLERS[args.command](args, repo)
        LOG.info("exit=%s next=%s", code, hint)
        next_step(hint)
        return code
    except BdError as exc:
        LOG.warning("BdError: %s", exc.message)
        print(f"错误: {exc.message}")
        next_step(exc.hint)
        return EXIT_ERR
    except Exception as exc:  # pragma: no cover - 兜底未知异常
        LOG.exception("Unexpected error")
        print(f"内部错误: {redact_secrets(str(exc))}")
        next_step("检查 bd.log 排查原因后重试")
        return EXIT_ERR
    finally:
        set_active_output_dir(None)


if __name__ == "__main__":
    raise SystemExit(run_argv())
