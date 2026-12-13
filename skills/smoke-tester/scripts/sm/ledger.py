"""运行台账与会话存储（默认 <WORKSPACE>/docs/agentspace/smoke-tester/runs/<run_id>/）。"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

from . import SKILL_NAME, STATE_VERSION
from .common import SmError, atomic_write_text, now_iso

DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME
_ACTIVE_OUT_DIR: Path | None = None


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > SM_OUTPUT_DIR > <当前工作空间>/docs/agentspace/smoke-tester。"""
    if output_dir:
        return Path(output_dir).resolve()
    env_dir = os.environ.get("SM_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def work_dir(repo: Path) -> Path:
    if _ACTIVE_OUT_DIR is not None:
        return _ACTIVE_OUT_DIR
    return repo / DEFAULT_OUTPUT_REL


def format_artifact_path(path: Path, repo: Path) -> str:
    """若路径位于 repo 内返回 POSIX 相对路径，否则返回绝对路径（跨仓库工作空间使用）。"""
    resolved = path.resolve()
    try:
        return resolved.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def runs_dir(repo: Path) -> Path:
    return work_dir(repo) / "runs"


def active_path(repo: Path) -> Path:
    return work_dir(repo) / "active"


def run_dir(repo: Path, run_id: str) -> Path:
    return runs_dir(repo) / run_id


def state_path(repo: Path, run_id: str) -> Path:
    return run_dir(repo, run_id) / "state.json"


def lock_path(repo: Path, run_id: str) -> Path:
    return run_dir(repo, run_id) / "state.json.lock"


def sessions_path(repo: Path, run_id: str) -> Path:
    return run_dir(repo, run_id) / "sessions.json"


def evidence_dir(repo: Path, run_id: str) -> Path:
    return run_dir(repo, run_id) / "evidence"


def screenshots_dir(repo: Path, run_id: str) -> Path:
    return run_dir(repo, run_id) / "screenshots"


def report_path(repo: Path, run_id: str) -> Path:
    return run_dir(repo, run_id) / "report.md"


def new_run_id() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


def get_active_run(repo: Path) -> str | None:
    p = active_path(repo)
    if not p.is_file():
        return None
    val = p.read_text(encoding="utf-8").strip()
    return val or None


def resolve_run_id(repo: Path, explicit: str | None) -> str:
    rid = explicit or get_active_run(repo)
    if not rid:
        raise SmError(
            "未找到活跃的冒烟运行台账",
            "先执行 `sm.py init --cases <test-cases.md> --env <env.json>`",
        )
    if "/" in rid or "\\" in rid or ".." in rid:
        raise SmError(f"非法 run_id：{rid}", "使用 status 列出的合法 run_id")
    return rid


def load_state(repo: Path, run_id: str) -> dict:
    p = state_path(repo, run_id)
    if not p.is_file():
        raise SmError(
            f"冒烟运行台账不存在（{p}）",
            "先执行 `sm.py init --cases <test-cases.md> --env <env.json>`",
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SmError(f"台账读取失败（{p}）：{e}", "检查台账文件或重新 init")
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        raise SmError(f"台账 version 不匹配（期望 {STATE_VERSION}）", "重新执行 init")
    return data


def save_state(repo: Path, run_id: str, state: dict, update_active: bool = False) -> None:
    state["updated_at"] = now_iso()
    atomic_write_text(state_path(repo, run_id), json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    if update_active or get_active_run(repo) is None:
        atomic_write_text(active_path(repo), run_id + "\n")


def load_sessions(repo: Path, run_id: str) -> dict:
    p = sessions_path(repo, run_id)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SmError(f"会话文件读取失败（{p}）：{e}", "重新执行 `sm.py auth`")


def save_sessions(repo: Path, run_id: str, sessions: dict) -> None:
    text = json.dumps(sessions, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(sessions_path(repo, run_id), text, mode=0o600)


def collect_secrets(env_cfg: dict, sessions: dict) -> list[str]:
    """汇总已知密码与会话 token，供脱敏器屏蔽。"""
    vals: list[str] = []
    for acc in (env_cfg.get("accounts") or {}).values():
        if isinstance(acc, dict):
            pwd = acc.get("password")
            if isinstance(pwd, str) and pwd:
                vals.append(pwd)
            env_k = acc.get("password_env")
            if isinstance(env_k, str) and env_k:
                import os

                ev = os.environ.get(env_k)
                if ev:
                    vals.append(ev)
    for sess in sessions.values():
        if isinstance(sess, dict):
            for k in ("token", "cookie", "header_value"):
                v = sess.get(k)
                if isinstance(v, str) and v:
                    vals.append(v)
    return vals


def propagate_dep_blocks(state: dict) -> list[str]:
    """任一上游依赖非 PASS 时，把下游 PENDING 用例直接标为 BLOCKED（支持多级级联）。"""
    newly_blocked: list[str] = []
    by_id = {c["tc_id"]: c for c in state["cases"]}
    changed = True
    while changed:
        changed = False
        for c in state["cases"]:
            if c["status"] != "PENDING":
                continue
            for dep in c.get("depends_on") or []:
                up = by_id.get(dep)
                if up and up["status"] in ("FAIL", "BLOCKED", "INFRA_ERROR"):
                    c["status"] = "BLOCKED"
                    c["verdict_reason"] = f"上游依赖 {dep} 未通过（{up['status']}）"
                    c["blocked_by_dep"] = dep
                    if up.get("blocked_by_auth"):
                        c["blocked_by_auth"] = True
                    newly_blocked.append(c["tc_id"])
                    changed = True
                    break
    return newly_blocked
