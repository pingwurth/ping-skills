"""按 case 隔离的台账存储、知识库探测与 smoke-tester 失败现场导入。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import SKILL_NAME, STATE_VERSION
from .common import BdError, atomic_write_text, now_iso, validate_slug

DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / SKILL_NAME
_ACTIVE_OUT_DIR: Path | None = None


def resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    """解析执行产物目录：-o/--output-dir > BD_OUTPUT_DIR > <当前工作空间>/docs/agentspace/bug-debugger。"""
    if output_dir:
        return Path(os.path.expanduser(str(output_dir))).resolve()
    env_dir = os.environ.get("BD_OUTPUT_DIR")
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return Path.cwd().resolve() / DEFAULT_OUTPUT_REL


def set_active_output_dir(path: Path | None) -> None:
    global _ACTIVE_OUT_DIR
    _ACTIVE_OUT_DIR = path


def work_dir(repo: Path) -> Path:
    if _ACTIVE_OUT_DIR is not None:
        return _ACTIVE_OUT_DIR
    return repo / DEFAULT_OUTPUT_REL


def format_artifact_path(path: Path, repo: Path) -> str:
    """若路径位于 repo 内返回 POSIX 相对路径，否则返回绝对路径。"""
    resolved = path.resolve()
    try:
        return resolved.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def cases_dir(repo: Path) -> Path:
    return work_dir(repo) / "cases"


def active_path(repo: Path) -> Path:
    return work_dir(repo) / "active"


def case_path(repo: Path, slug: str) -> Path:
    return cases_dir(repo) / f"{slug}.json"


def lock_path(repo: Path, slug: str) -> Path:
    return cases_dir(repo) / f"{slug}.json.lock"


def rca_doc_path(repo: Path, slug: str) -> Path:
    return work_dir(repo) / "rca" / f"{slug}.md"


def evidence_dir(repo: Path, slug: str) -> Path:
    return work_dir(repo) / "evidence" / slug


def report_doc_path(repo: Path, slug: str) -> Path:
    return work_dir(repo) / "reports" / f"{slug}.md"


def exports_dir(repo: Path) -> Path:
    return work_dir(repo) / "exports"


def get_active_case(repo: Path) -> str | None:
    p = active_path(repo)
    if not p.is_file():
        return None
    val = p.read_text(encoding="utf-8").strip()
    return val or None


def set_active_case(repo: Path, slug: str) -> None:
    atomic_write_text(active_path(repo), slug + "\n")


def resolve_case(repo: Path, explicit: str | None) -> str:
    if explicit:
        return validate_slug(explicit)
    act = get_active_case(repo)
    if act:
        return validate_slug(act)
    raise BdError(
        "未找到活跃的排障台账",
        '先执行 `bd.py init --case <编号> --symptom "<现象>"` 或 `--from-smoke <run_dir>`',
    )


def list_cases(repo: Path) -> list[str]:
    cdir = cases_dir(repo)
    if not cdir.is_dir():
        return []
    return sorted(p.stem for p in cdir.glob("*.json"))


def load_ledger(repo: Path, slug: str) -> dict:
    p = case_path(repo, slug)
    if not p.is_file():
        raise BdError(
            f"排障任务 '{slug}' 的台账不存在（{p}）",
            f'先执行 `bd.py init --case {slug} --symptom "<现象>"`',
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BdError(f"台账读取失败（{p}）：{exc}", "检查或用 `bd.py init --reset` 重建台账")
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        raise BdError(
            f"台账 version 不匹配（期望 {STATE_VERSION}）",
            "移走旧台账或用 `bd.py init --reset` 重建",
        )
    return data


def save_ledger(repo: Path, slug: str, state: dict, update_active: bool = False) -> None:
    state["updated_at"] = now_iso()
    text = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(case_path(repo, slug), text)
    if update_active or get_active_case(repo) is None:
        set_active_case(repo, slug)


def scan_kb(repo: Path) -> dict:
    """探测目标仓库可用的代码知识库（辅助 RCA 定位，不强依赖）。"""
    repo_res = repo.resolve()
    candidates = [
        ("codegraph", repo_res / ".codegraph"),
        ("repowise", repo_res / ".repowise"),
        ("knowledge-cards", repo_res / "knowledge" / "cards" / "index.md"),
        ("knowledge-wiki", repo_res / "knowledge" / "wiki.json"),
        ("openwiki", repo_res / "openwiki"),
    ]
    found: list[str] = [name for name, p in candidates if p.exists()]
    return {"available": found, "primary": found[0] if found else None}


# --------------------------------------------------------------------------- #
# smoke-tester 运行目录读取
# --------------------------------------------------------------------------- #
def _resolve_smoke_state_file(smoke_raw: str, repo: Path) -> Path:
    """smoke-tester 的运行目录或 state.json → state.json 的实际路径。"""
    p = Path(smoke_raw)
    if not p.is_absolute():
        cand_cwd = (Path.cwd() / p).resolve()
        cand_repo = (repo.resolve() / p).resolve()
        p = cand_cwd if cand_cwd.exists() else cand_repo
    state_file = p / "state.json" if p.is_dir() else p
    if not state_file.is_file():
        raise BdError(
            f"未找到 smoke-tester 台账文件：{smoke_raw}",
            "传入 `smoke-tester` 的运行目录（runs/<run_id>）或其中的 state.json 路径",
        )
    return state_file


def _load_smoke_cases(state_file: Path) -> list[dict]:
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BdError(f"smoke-tester state.json 读取失败：{exc}", "确认文件未损坏后重试")
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list):
        raise BdError("smoke-tester state.json 缺少 cases 列表", "确认传入的是 smoke-tester 产物")
    return [c for c in cases if isinstance(c, dict)]


def smoke_tc_status(smoke_raw: str, repo: Path, tc_id: str) -> str | None:
    """某次 smoke-tester 运行里指定用例的结论（PASS / FAIL / BLOCKED / …）；该运行里没有这条用例返回 None。"""
    for case in _load_smoke_cases(_resolve_smoke_state_file(smoke_raw, repo)):
        if str(case.get("tc_id") or "") == tc_id:
            return str(case.get("status") or "") or None
    return None


def _resolve_smoke_evidence(ev_rel: str, state_file: Path, repo: Path) -> Path | None:
    p = Path(ev_rel)
    if p.is_absolute() and p.is_file():
        return p
    for base in (repo.resolve(), state_file.parent.resolve(), Path.cwd().resolve()):
        cand = base / ev_rel
        if cand.is_file():
            return cand
    # smoke-tester 证据通常在 run_dir/evidence/<basename>
    by_name = state_file.parent / "evidence" / p.name
    if by_name.is_file():
        return by_name
    return None


def import_smoke_failure(smoke_raw: str, repo: Path, smoke_tc: str | None = None) -> dict:
    """从 smoke-tester 的 run 目录或 state.json 读取 FAIL 用例现场与证据详情。"""
    state_file = _resolve_smoke_state_file(smoke_raw, repo)
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BdError(f"smoke-tester state.json 读取失败：{exc}", "确认文件未损坏后重试")
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list):
        raise BdError("smoke-tester state.json 缺少 cases 列表", "确认传入的是 smoke-tester 产物")

    picked: dict | None = None
    if smoke_tc:
        for c in cases:
            if isinstance(c, dict) and str(c.get("tc_id") or "") == smoke_tc:
                picked = c
                break
        if picked is None:
            avail = ", ".join(str(c.get("tc_id")) for c in cases if isinstance(c, dict))
            raise BdError(f"smoke-tester 运行中找不到用例 `{smoke_tc}`", f"可选用例：{avail}")
        if picked.get("status") == "PASS":
            raise BdError(f"用例 `{smoke_tc}` 在该次冒烟中状态为 PASS，无需排障", "请指定失败的 --smoke-tc")
    else:
        failed = [c for c in cases if isinstance(c, dict) and c.get("status") == "FAIL"]
        if not failed:
            non_pass = [c for c in cases if isinstance(c, dict) and c.get("status") not in ("PASS", "PENDING")]
            hint = (
                "若要排查 BLOCKED/INFRA_ERROR 用例，请显式指定 `--smoke-tc <TC-ID>`"
                if non_pass
                else "该次冒烟没有失败用例"
            )
            raise BdError("该次 smoke-tester 运行中没有状态为 FAIL 的用例", hint)
        if len(failed) > 1:
            listing = "；".join(f"{c.get('tc_id')}({c.get('title', '')})" for c in failed)
            raise BdError(
                f"该次冒烟包含 {len(failed)} 条 FAIL 用例，请指定要排查的一条：{listing}",
                f"追加 `--smoke-tc {failed[0].get('tc_id')}` 重试",
            )
        picked = failed[0]

    ev_detail: dict = {}
    ev_rel = picked.get("evidence_file")
    ev_abs = _resolve_smoke_evidence(str(ev_rel), state_file, repo) if ev_rel else None
    if ev_abs is not None:
        try:
            raw_ev = json.loads(ev_abs.read_text(encoding="utf-8"))
            if isinstance(raw_ev, dict):
                ev_detail = {
                    "evidence_source": str(ev_abs),
                    "screenshot": raw_ev.get("screenshot"),
                    "console_errors": (raw_ev.get("console_errors") or [])[:10],
                    "page_errors": (raw_ev.get("page_errors") or [])[:10],
                    "response": raw_ev.get("response") or {},
                }
        except (OSError, ValueError):
            ev_detail = {"evidence_source": str(ev_abs)}
    # smoke-tester 的截图固定落在 <run_dir>/screenshots/<tc_id>.png，证据 JSON 里不一定写
    if not ev_detail.get("screenshot"):
        shot = state_file.parent / "screenshots" / f"{picked.get('tc_id')}.png"
        if shot.is_file():
            ev_detail["screenshot"] = str(shot)

    return {
        "run_id": str(data.get("run_id") or ""),
        "smoke_state": str(state_file.resolve()),
        "env_name": str(data.get("env_name") or ""),
        "cases_doc": str(data.get("cases_doc") or ""),
        "tc_id": str(picked.get("tc_id") or ""),
        "title": str(picked.get("title") or ""),
        "status": str(picked.get("status") or ""),
        "exec_mode": str(picked.get("exec_mode") or ""),
        "role": str(picked.get("role") or ""),
        "entry": str(picked.get("entry") or ""),
        "source": str(picked.get("source") or ""),
        "verdict_reason": str(picked.get("verdict_reason") or ""),
        "steps": picked.get("steps") or [],
        "expected": picked.get("expected") or [],
        "http_spec": picked.get("http_spec") if isinstance(picked.get("http_spec"), dict) else None,
        "evidence": ev_detail,
    }
