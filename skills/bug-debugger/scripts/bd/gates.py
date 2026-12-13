"""12 项确定性门禁引擎（check / rca / verify / finish 共用）与分级审批判定。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .common import BdError, has_banned_word, parse_fences, rel_inside
from .git_guard import (
    all_changed_files,
    compute_changes_fingerprint,
    diff_since_baseline,
    git_status_error,
    is_high_risk_path,
    is_test_file,
    scan_debug_residue,
)
from .rca import REQUIRED_SECTIONS, RcaDoc, parse_rca_doc

AUTO_APPROVE_MAX_FILES = 3

GATE_CODES = (
    "fence-unclosed",
    "repro-missing",
    "premature-edit",
    "rca-sections",
    "rca-candidates",
    "rca-location",
    "rca-scope",
    "scope-creep",
    "no-fix-diff",
    "debug-residue",
    "verify-stale",
    "banned-word",
)

UNRESOLVED_RE = re.compile(r"待排查|待定|待确认|待验证|待补充|(?<![A-Za-z0-9_])(?:TODO|TBD|FIXME)(?![A-Za-z0-9_])")
# 「**结论**：」「排查结论:」这类前置标签（加粗、冒号都可能有）
_VERDICT_HEAD_RE = re.compile(r"^\s*(?:\*\*)*(?:结论|排查结论)?(?:\*\*)?\s*[:：]?\s*")
_HEAD_SEP_RE = re.compile(r"^(?:\*\*)*[:：，,、\s]*")
# 排查结论以判定词开头才算数：否定词里的「成立 / 命中 / 根因 / 定位」不能反过来当成证实
CONFIRMED_PREFIX_RE = re.compile(r"^(?:已)?(?:证实|确认|认定|命中|成立|是根因|为根因|根因(?:是|为|[:：])|定位到?)")
REFUTED_PREFIX_RE = re.compile(
    r"^(?:已)?(?:排除|否定|不成立|未成立|未命中|未证实|未确认|未复现|非根因|不是根因|并非根因|不相关|无关)"
)


@dataclass
class GateItem:
    code: str
    level: str  # FAIL / WARN
    message: str
    line: int | None = None


def verdict_kind(verdict: str) -> str:
    """候选根因的排查结论属于哪一类：confirmed / refuted / unclear（看不出定论）。

    否定词打头算排除；「确认排除」「证实不成立」这种否定词跟在证实动词后面的，同样算排除。
    """
    head = _VERDICT_HEAD_RE.sub("", verdict).strip("`* ")
    if REFUTED_PREFIX_RE.match(head):
        return "refuted"
    confirmed = bool(CONFIRMED_PREFIX_RE.match(head))
    if confirmed:
        rest = _HEAD_SEP_RE.sub("", CONFIRMED_PREFIX_RE.sub("", head, count=1))
        if REFUTED_PREFIX_RE.match(rest):
            return "refuted"
    return "confirmed" if confirmed else "unclear"


def keep_files(state: dict) -> set[str]:
    """永不当作运行产物的路径：修复白名单与登记的复现测试（它们要照常进变更集和指纹）。"""
    repro = state.get("repro") or {}
    return set(state.get("allowed_files") or []) | set(repro.get("repro_tests") or [])


def changed_since_baseline(repo: Path, state: dict) -> dict[str, list[str]]:
    """本次排障的变更集；git 状态读不到时直接中止——当成「没有改动」等于把所有门禁关掉。"""
    diff_info = diff_since_baseline(repo, state.get("baseline") or {}, keep_files(state))
    if diff_info is None:
        raise BdError(
            f"git 状态不可读，无法核对本次改动：{git_status_error(repo)}",
            "处理占用 .git 的操作（残留的 .git/index.lock、正在跑的 git 进程、损坏的仓库）后重试；读不到真实状态时不继续",
        )
    return diff_info


def exempt_files(state: dict) -> set[str]:
    """定位阶段允许存在的改动：登记的复现测试文件；已放行过修复（含 reopen 回 rca）时再加上已批准的白名单。"""
    repro = state.get("repro") or {}
    exempt = set(repro.get("repro_tests") or [])
    if state.get("fix_released_at"):
        exempt |= set(state.get("allowed_files") or [])
    return exempt


def evaluate_approval_risk(
    state: dict,
    allowed_files: list[str],
    force_require: bool = False,
) -> tuple[bool, list[str]]:
    """分级放行判定：本地红灯 ∧ ≤3 文件 ∧ 无高危路径自动放行，否则需人工审批。"""
    reasons: list[str] = []
    repro = state.get("repro") or {}
    if repro.get("mode") == "unreproducible":
        reasons.append("本次走了无本地复现降级模式（--unreproducible）")
    if len(allowed_files) > AUTO_APPROVE_MAX_FILES:
        reasons.append(f"最小修复范围共 {len(allowed_files)} 个文件（超过自动放行阈值 {AUTO_APPROVE_MAX_FILES}）")
    high_risk = [p for p in allowed_files if is_high_risk_path(p)]
    if high_risk:
        reasons.append("触及高危配置/构建/DDL/公共核心路径：" + "、".join(high_risk))
    if force_require:
        reasons.append("显式指定了 --require-approval")
    return bool(reasons), reasons


def _file_line_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return 0


def run_gates(
    repo: Path,
    state: dict,
    rca_text: str | None,
    stage: str = "check",
    strict: bool = False,
) -> tuple[list[GateItem], RcaDoc | None, dict[str, list[str]], list[str]]:
    """执行适用门禁，返回 (gate_items, parsed_rca, diff_info, normalized_allowed_files)。"""
    items: list[GateItem] = []
    phase = state.get("phase") or "repro"
    baseline = state.get("baseline") or {}
    repro = state.get("repro") or {}
    keep = keep_files(state)
    diff_info = changed_since_baseline(repo, state)
    changed_all = all_changed_files(diff_info)
    repo_res = repo.resolve()

    # 1. 文档围栏与禁用词检查
    rca_doc: RcaDoc | None = None
    if rca_text is not None:
        _, _, unclosed = parse_fences(rca_text.splitlines())
        if unclosed:
            items.append(GateItem("fence-unclosed", "FAIL", "RCA 文档存在未闭合的代码围栏"))
        if has_banned_word(rca_text):
            items.append(
                GateItem(
                    "banned-word",
                    "FAIL",
                    "RCA 文档包含提示词禁用词（请改用「候选根因」「推论」「前提」「若…则…」）",
                )
            )
        rca_doc = parse_rca_doc(rca_text)

    # 2. 复现门禁
    if not repro or repro.get("status") != "recorded":
        if stage in ("rca", "verify", "finish") or strict:
            items.append(
                GateItem(
                    "repro-missing",
                    "FAIL",
                    "尚未完成复现取证：请先执行 `bd.py repro --cmd \"...\"` 实跑红灯（或经用户同意走 `--unreproducible` 降级）",
                )
            )

    # 3. 防未定位根因即修改生产代码（在进入 fix 前严格拦截）
    if stage == "rca" or phase in ("repro", "rca", "await_approval"):
        exempt = exempt_files(state)
        illegal = [f for f in changed_all if f not in exempt]
        if illegal:
            preview = "、".join(illegal[:6])
            more = f" 等 {len(illegal)} 个文件" if len(illegal) > 6 else ""
            items.append(
                GateItem(
                    "premature-edit",
                    "FAIL",
                    f"尚未通过根因定位与放行即修改了代码：{preview}{more}（排查期如加过临时探针，请先还原回基线再提交 RCA）",
                )
            )

    # 4. RCA 证据链门禁
    need_rca = stage in ("rca", "verify", "finish") or strict or phase in ("await_approval", "fix", "verified", "done")
    norm_allowed: list[str] = []
    if need_rca:
        if rca_doc is None:
            items.append(GateItem("rca-sections", "FAIL", f"RCA 文档缺失：`{state.get('rca_doc')}`"))
        else:
            missing_secs = [s for s in REQUIRED_SECTIONS if s not in rca_doc.sections]
            if missing_secs:
                items.append(
                    GateItem(
                        "rca-sections",
                        "FAIL",
                        "RCA 文档缺少必备章节：" + "、".join(f"`## {s}`" for s in missing_secs),
                    )
                )
            ev_files = repro.get("evidence_files") or []
            sym_body = rca_doc.section_bodies.get("故障现象与复现证据", "")
            # 章节被清空同样算没引用：不能因为正文为空就跳过检查
            if ev_files and not any(Path(ef).name in sym_body or ef in sym_body for ef in ev_files):
                items.append(
                    GateItem(
                        "rca-sections",
                        "FAIL",
                        f"「## 故障现象与复现证据」未引用已落盘的复现证据（章节为空或没写证据文件名，应引用如 `{ev_files[-1]}`）",
                    )
                )

            # 候选根因表：>= 2 条、每条有以判定词开头的结论、至少 1 条证实
            if len(rca_doc.candidates) < 2:
                items.append(
                    GateItem(
                        "rca-candidates",
                        "FAIL",
                        f"候选根因排查表至少需要 2 条对比排查（当前仅 {len(rca_doc.candidates)} 条），避免单一锚定",
                    )
                )
            else:
                bad_rows: list[str] = []
                unclear_rows: list[str] = []
                has_confirmed = False
                for row in rca_doc.candidates:
                    if (
                        not row.theory
                        or not row.prediction
                        or not row.verdict
                        or UNRESOLVED_RE.search(row.verdict)
                        or "<填写" in row.theory
                        or "<填写" in row.prediction
                    ):
                        bad_rows.append(f"{row.cid}(L{row.line})")
                        continue
                    kind = verdict_kind(row.verdict)
                    if kind == "confirmed":
                        has_confirmed = True
                    elif kind == "unclear":
                        unclear_rows.append(f"{row.cid}(L{row.line})")
                if bad_rows:
                    items.append(
                        GateItem(
                            "rca-candidates",
                            "FAIL",
                            f"候选根因存在空缺或未决结论：{'、'.join(bad_rows[:6])}",
                        )
                    )
                elif unclear_rows:
                    items.append(
                        GateItem(
                            "rca-candidates",
                            "FAIL",
                            "排查结论须以判定词开头（证实：/确认：… 或 排除：/否定：/不成立…），"
                            f"以下几行看不出定论：{'、'.join(unclear_rows[:6])}",
                        )
                    )
                elif not has_confirmed:
                    items.append(
                        GateItem(
                            "rca-candidates",
                            "FAIL",
                            "候选根因表全部被排除，没有任何一行以「证实 / 确认」定论：根因还没定位，不能放行改码",
                        )
                    )

            # 源码定位：路径始终须在仓库内；文件存在与行号范围只在提交 RCA 时校验
            # （修复本身会增删行，事后拿修复后的行数重判会把准确的定位判成越界）
            if not rca_doc.locations:
                items.append(
                    GateItem(
                        "rca-location",
                        "FAIL",
                        "「## 确认根因」的「源码定位」缺少有效的 path:line（格式如 `src/foo/bar.py:42`）",
                    )
                )
            else:
                for loc in rca_doc.locations:
                    try:
                        rel = rel_inside(repo, loc.path, "源码定位")
                    except BdError as exc:
                        items.append(GateItem("rca-location", "FAIL", exc.message, line=loc.doc_line))
                        continue
                    if stage != "rca":
                        continue
                    target = repo_res / rel
                    if not target.is_file():
                        items.append(
                            GateItem("rca-location", "FAIL", f"源码定位指向的文件不存在：`{rel}`", line=loc.doc_line)
                        )
                        continue
                    total_lines = _file_line_count(target)
                    if loc.line_no < 1 or loc.line_no > total_lines:
                        items.append(
                            GateItem(
                                "rca-location",
                                "FAIL",
                                f"源码定位行号越界：`{rel}:{loc.line_no}`（文件共 {total_lines} 行）",
                                line=loc.doc_line,
                            )
                        )

            # 修复范围白名单
            for msg in rca_doc.scope_errors:
                items.append(GateItem("rca-scope", "FAIL", msg))
            if not rca_doc.allowed_files:
                items.append(
                    GateItem(
                        "rca-scope",
                        "FAIL",
                        "「## 最小修复方案」未声明允许修改文件清单（写成「- 允许修改文件: `path/to/file`」，逐个列出具体文件）",
                    )
                )
            else:
                for raw_p in rca_doc.allowed_files:
                    try:
                        rel = rel_inside(repo, raw_p, "修复白名单路径")
                    except BdError as exc:
                        items.append(GateItem("rca-scope", "FAIL", exc.message))
                        continue
                    if stage == "rca" and (repo_res / rel).is_dir():
                        items.append(
                            GateItem(
                                "rca-scope",
                                "FAIL",
                                f"修复白名单须列出具体文件，`{rel}` 是目录：请逐个列出要改的文件",
                            )
                        )
                        continue
                    if rel not in norm_allowed:
                        norm_allowed.append(rel)

    # 若台账已冻结白名单，以台账为准（含 scope --add 的增补）
    effective_allowed = list(state.get("allowed_files") or norm_allowed)

    # 5. 修复后 diff 审计与调试残留检查
    # 进入 fix 之后的只读 check 也要照常审越界与漂移，不能只在 --strict 时才看
    need_fix_audit = stage in ("verify", "finish") or phase in ("fix", "verified", "done")
    if need_fix_audit:
        if not changed_all:
            items.append(
                GateItem(
                    "no-fix-diff",
                    "FAIL",
                    "相对基线未检测到任何代码变更（不能在未修复代码的情况下验绿或结单）",
                )
            )
        else:
            allowed_set = set(effective_allowed) | set(repro.get("repro_tests") or [])
            extra_prod = [f for f in changed_all if f not in allowed_set and not is_test_file(f)]
            if extra_prod:
                items.append(
                    GateItem(
                        "scope-creep",
                        "FAIL",
                        "改动超出最小修复白名单："
                        + "、".join(extra_prod[:6])
                        + '（回退无关改动，或用 `bd.py scope --add <file> --reason "..."` 显式扩围；'
                        "若是排障期间其他会话/他人的提交，先与用户确认）",
                    )
                )
            residues, too_large = scan_debug_residue(repo, baseline, diff_info)
            if residues:
                sample = "；".join(f"{r['file']}({r['kind']})" for r in residues[:5])
                items.append(
                    GateItem(
                        "debug-residue",
                        "FAIL",
                        f"变更中残留临时调试探针：{sample}（清理后重新验证）",
                    )
                )
            if too_large:
                items.append(
                    GateItem(
                        "debug-residue",
                        "WARN",
                        "以下文件超过扫描上限，没检查调试残留（请人工确认没留探针）：" + "、".join(too_large[:6]),
                    )
                )

    # 6. 验证完成与指纹防漂移检查
    # verify 自己就是在产出新的验证记录：那一刻不拿旧记录的指纹拦它
    need_verify_fresh = stage != "verify" and (
        stage == "finish" or phase in ("verified", "done") or bool(state.get("verification"))
    )
    if need_verify_fresh:
        ver = state.get("verification") or {}
        if not ver or not ver.get("passed"):
            items.append(
                GateItem(
                    "verify-stale",
                    "FAIL",
                    "尚未通过回归验证：禁止跳过 `bd.py verify` 直接结单",
                )
            )
        else:
            cur_fp = compute_changes_fingerprint(repo, baseline, keep)
            if cur_fp != ver.get("diff_sha256"):
                items.append(
                    GateItem(
                        "verify-stale",
                        "FAIL",
                        "代码在 `bd.py verify` 通过后再次被修改（指纹漂移），须重跑 `bd.py verify` 后再结单",
                    )
                )
            if repro.get("mode") == "unreproducible":
                if not ver.get("has_test_diff") or not ver.get("regression_runs"):
                    items.append(
                        GateItem(
                            "verify-stale",
                            "FAIL",
                            "降级模式结单必须包含新增/修改的回归测试文件并至少跑绿一条 `--regression-cmd`",
                        )
                    )

    return items, rca_doc, diff_info, norm_allowed
