"""结单报告渲染与下游知识回流草案（function-bug-finder 避坑提案 + test-case-generator 回归用例）。"""
from __future__ import annotations

import json
from pathlib import Path
import re

from .common import BdError, atomic_write_text, has_banned_word, now_iso, redact_secrets, sha256_text
from .git_guard import all_changed_files
from .rca import RcaDoc

# 与 function-bug-finder/scripts/fbf/config.py CATEGORY_KEYS 保持一致
FBF_CATEGORY_KEYS = (
    "logic",
    "boundary",
    "data",
    "time",
    "concurrency",
    "transaction",
    "error-resource",
    "io",
    "security",
    "performance",
    "contract",
)
# 与 function-bug-finder/scripts/fbf/knowledge.py 的上限保持一致（tests 里有与它逐条对拍的用例）
_FBF_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}\Z")
_MAX_TEXT = {"title": 120, "category": 40, "source": 600, "pitfall": 2000, "versions": 160}
_MAX_LIST_ITEMS = 12
_MAX_ITEM_CHARS = 800
_PITFALL_CHECK_RANGE = (3, 6)

# 回归用例草案的预留编号：test-case-generator 只认 ### TC-NNN:（纯数字），并入目标用例集时再顺延
REGRESSION_TC_ID = "TC-901"

_EXT_TECH = {
    ".py": ["python"],
    ".java": ["java", "jdk"],
    ".kt": ["kotlin", "jdk"],
    ".ts": ["typescript", "javascript"],
    ".tsx": ["typescript", "react"],
    ".vue": ["vue", "typescript", "javascript"],
    ".js": ["javascript", "nodejs"],
    ".mjs": ["javascript", "nodejs"],
    ".go": ["go"],
    ".rs": ["rust"],
    ".sql": ["sql"],
}


def _scan_banned_obj(val: object, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(val, str):
        if has_banned_word(val):
            hits.append(f"{path}(含提示词禁用词)")
    elif isinstance(val, dict):
        for k, v in val.items():
            hits.extend(_scan_banned_obj(v, f"{path}.{k}"))   # fbf 的 scan_banned 不豁免任何字段，这里也一样
    elif isinstance(val, list):
        for i, item in enumerate(val):
            hits.extend(_scan_banned_obj(item, f"{path}[{i}]"))
    return hits


def _text(entry: dict, key: str, where: str, errors: list[str], required: bool = True) -> None:
    value = entry.get(key)
    if value is None or value == "":
        if required:
            errors.append(f"{where}.{key} 必须是非空字符串")
        return
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}.{key} 必须是非空字符串")
    elif len(value) > _MAX_TEXT[key]:
        errors.append(f"{where}.{key} 长度超上限 {_MAX_TEXT[key]}")


def _str_list(entry: dict, key: str, where: str, errors: list[str]) -> None:
    value = entry.get(key)
    if not isinstance(value, list) or not value:
        errors.append(f"{where}.{key} 必须是非空数组")
        return
    if len(value) > _MAX_LIST_ITEMS:
        errors.append(f"{where}.{key} 条数超上限 {_MAX_LIST_ITEMS}")
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{where}.{key}[{i}] 必须是非空字符串")
        elif len(item) > _MAX_ITEM_CHARS:
            errors.append(f"{where}.{key}[{i}] 长度超上限 {_MAX_ITEM_CHARS}")


def validate_pitfall_payload(data: object, where: str = "pitfall") -> list[str]:
    """按 function-bug-finder/scripts/fbf/knowledge.py::validate_file 同口径校验避坑提案文件。"""
    if not isinstance(data, dict):
        return [f"{where}: 必须是 JSON 对象"]
    errors: list[str] = []
    ver = data.get("version")
    if not isinstance(ver, int) or isinstance(ver, bool):
        errors.append(f"{where}.version 必须是整数")
    entries = data.get("pitfalls")
    if not isinstance(entries, list):
        return errors + [f"{where}.pitfalls 必须是数组"]
    seen_ids: set[str] = set()
    for i, entry in enumerate(entries):
        ep = f"{where}.pitfalls[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{ep}: 必须是对象")
            continue
        eid = entry.get("id")
        if not isinstance(eid, str) or not _FBF_ID_RE.match(eid):
            errors.append(f"{ep}.id 必须是小写字母数字加连字符、2-49 位(得到 {eid!r})")
        elif eid in seen_ids:
            errors.append(f"{ep}.id 重复: {eid}")
        else:
            seen_ids.add(eid)
        _text(entry, "title", ep, errors)
        _text(entry, "category", ep, errors)
        if entry.get("category") not in FBF_CATEGORY_KEYS:
            errors.append(f"{ep}.category 必须是 {'/'.join(FBF_CATEGORY_KEYS)} 之一")
        _text(entry, "source", ep, errors)
        _text(entry, "pitfall", ep, errors)
        _str_list(entry, "check", ep, errors)
        count = len(entry["check"]) if isinstance(entry.get("check"), list) else 0
        if count and not _PITFALL_CHECK_RANGE[0] <= count <= _PITFALL_CHECK_RANGE[1]:
            errors.append(
                f"{ep}.check 要 {_PITFALL_CHECK_RANGE[0]} 到 {_PITFALL_CHECK_RANGE[1]} 条(收到 {count} 条)"
            )
        tech = entry.get("tech")
        if not isinstance(tech, list) or not tech:
            errors.append(f"{ep}.tech 必须是非空数组(技术名与别名)")
        else:
            for i_tech, item in enumerate(tech):
                if not isinstance(item, str) or not re.sub(r"[\s_]+", "-", item.strip().lower()):
                    errors.append(f"{ep}.tech[{i_tech}] 必须是非空字符串")
        _text(entry, "versions", ep, errors, required=False)
        errors.extend(_scan_banned_obj(entry, ep))
    return errors


def _infer_tech(files: list[str]) -> list[str]:
    found: list[str] = []
    for f in files:
        ext = Path(f).suffix.lower()
        for t in _EXT_TECH.get(ext, []):
            if t not in found:
                found.append(t)
    return found or ["general"]


def _infer_category(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("null", "none", "empty", "边界", "越界", "空指针", "indexerror", "keyerror")):
        return "boundary"
    if any(k in low for k in ("lock", "race", "thread", "并发", "竞态", "死锁")):
        return "concurrency"
    if any(k in low for k in ("transact", "事务", "回滚", "一致性")):
        return "transaction"
    if any(k in low for k in ("time", "zone", "date", "时区", "过期")):
        return "time"
    if any(k in low for k in ("sql", "http", "timeout", "rpc", "redis", "缓存", "网络")):
        return "io"
    if any(k in low for k in ("auth", "token", "越权", "注入", "密钥", "权限")):
        return "security"
    if any(k in low for k in ("decimal", "精度", "编码", "utf", "json", "序列化")):
        return "data"
    if any(k in low for k in ("leak", "close", "异常", "吞掉", "资源")):
        return "error-resource"
    return "logic"


def _make_fbf_id(slug: str) -> str:
    """`bd-<slug>`；截断时补一段 slug 的哈希，长编号不会撞 id。"""
    cleaned = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-")) or "case"
    base = f"bd-{cleaned}"
    if len(base) > 49:
        base = base[:40].rstrip("-") + "-" + sha256_text(slug)[:8]
    return base


def build_pitfall_draft(slug: str, state: dict, rca_doc: RcaDoc) -> dict:
    """构造与 function-bug-finder/knowledge/tech-pitfalls.json 兼容的避坑提案草案。"""
    files = list(state.get("allowed_files") or rca_doc.allowed_files)
    locs = ", ".join(f"{l.path}:{l.line_no}" for l in rca_doc.locations[:3]) or ", ".join(files[:3])
    symptom = (state.get("symptom") or slug).strip()
    root_cause = (rca_doc.root_cause or f"{symptom}（根因定位见 {locs}）").strip()
    fix_idea = (rca_doc.fix_idea or "按已确认根因完成最小修复并补齐回归测试").strip()

    return {
        "version": 1,
        "pitfalls": [
            {
                "id": _make_fbf_id(slug),
                "title": f"排查沉淀：{symptom}"[:118],
                "pitfall": f"{root_cause}；本次最小修复：{fix_idea}"[:1980],
                "check": [
                    f"核查 {locs} 及同类调用路径是否存在相同的边界或状态处理缺失",
                    f"核对触发条件与异常分支，确认不会再次引发「{symptom[:80]}」",
                    f"核实已按「{fix_idea[:80]}」落实防护并具备对应的自动化回归断言",
                ],
                "category": _infer_category(f"{symptom} {root_cause}"),
                "source": f"bug-debugger 排障案例 {slug}（定位：{locs}）"[:580],
                "tech": _infer_tech(files),
            }
        ],
    }


def build_exports(
    edir: Path, kind: str, slug: str, state: dict, rca_doc: RcaDoc
) -> list[tuple[Path, str, list[str]]]:
    """在内存里备好全部草案，返回 [(落盘路径, 文本, 校验待补正项)]。

    任何一份有问题都在落盘前抛出：不会出现「避坑提案写出了一半、回归用例报错、报告没出」的半截状态。
    """
    plan: list[tuple[Path, str, list[str]]] = []
    if kind in ("pitfall", "all"):
        payload = build_pitfall_draft(slug, state, rca_doc)
        name = f"{slug}-pitfall.json"
        errs = validate_pitfall_payload(payload, name)
        if any("含提示词禁用词" in e for e in errs):
            raise BdError(
                "避坑提案里出现提示词禁用词（来自 RCA 根因/现象）",
                "改写 `rca/<slug>.md` 与 `--symptom` 中的相关措辞后再导出",
            )
        plan.append((edir / name, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", errs))
    if kind in ("test-case", "all"):
        text = build_regression_case_draft(slug, state, rca_doc)
        if has_banned_word(text):
            raise BdError(
                "回归用例草案里出现提示词禁用词（来自 RCA 根因/现象或导入的冒烟步骤）",
                "改写 `rca/<slug>.md`、`--symptom` 或来源用例文档中的相关措辞后再导出",
            )
        plan.append((edir / f"{slug}-tc.md", text, []))
    return plan


def _indent(text: str) -> str:
    return "\n".join(f"  {ln}".rstrip() for ln in str(text).splitlines() if str(ln).strip())


def build_regression_case_draft(slug: str, state: dict, rca_doc: RcaDoc) -> str:
    """贴合 test-case-generator case-format.md 的单条回归用例块。"""
    smoke = state.get("smoke_import") or {}
    repro = state.get("repro") or {}
    # 落盘的命令必须是脱敏后的
    safe_cmd = redact_secrets(repro.get("cmd") or "")
    symptom = (state.get("symptom") or slug).strip()
    root_cause = (rca_doc.root_cause or "见 RCA 文档").strip()

    locs = "、".join(f"`{l.path}:{l.line_no}`" for l in rca_doc.locations[:4])
    if not locs:
        locs = "、".join(f"`{p}`" for p in (state.get("allowed_files") or rca_doc.allowed_files)[:4])

    # 源自冒烟失败的用例沿用原入口（HTTP 须带原 smoke-http 规约才进冒烟集）；其余按开发本地回归处理
    exec_mode = smoke.get("exec_mode") if smoke.get("exec_mode") in ("UI", "HTTP") else "MANUAL"
    http_spec = smoke.get("http_spec") if exec_mode == "HTTP" else None
    is_smoke = exec_mode == "UI" or bool(http_spec)
    if exec_mode == "HTTP" and not http_spec:
        exec_mode = "MANUAL"
    role = smoke.get("role") or "user"
    if smoke.get("entry"):
        entry = f"`{str(smoke['entry']).strip('`')}`"
    elif safe_cmd:
        entry = f"回归单测 `{safe_cmd}`"
    else:
        entry = f"回归对象 {locs.split('、')[0]}"

    steps = _indent(smoke.get("steps")) if smoke.get("steps") else (
        f"  1. 按原故障触发条件执行：{safe_cmd or symptom}\n  2. 核对业务返回结果与异常边界处理"
    )
    expected = _indent(smoke.get("expected")) if smoke.get("expected") else (
        f"  - 原故障不再复现（根因已修复：{root_cause[:120]}）\n  - 关联断言与回归测试全部通过，无未捕获异常或错误日志"
    )
    if exec_mode == "HTTP":
        cleanup = "清理动作写在 `smoke-http` 的 `cleanup` 字段内；无写入数据则无清理"
    else:
        # `{{SMOKE_PREFIX}}` 是 test-case-generator 文档里数据隔离前缀的既定写法
        cleanup = "无写入（若测试环境产生写入数据，按 `{{SMOKE_PREFIX}}` 前缀回收）"

    lines = [
        f"# {slug} 回归测试案例草案（人工审阅后并入 test-case-generator）",
        "",
        f"> 用例编号 `{REGRESSION_TC_ID}` 为预留段位：并入目标用例集时按该文档顺延编号，并同步「需求条款追溯矩阵」。",
        "",
        f"### {REGRESSION_TC_ID}: 回归防护 - {symptom[:60]}",
        "- **优先级**: P0",
        f"- **冒烟**: {'是' if is_smoke else '否'}",
        f"- **执行方式**: {exec_mode}",
        f"- **角色**: {role}",
        f"- **来源**: 排障案例#{slug} | 代码:{locs}",
        "- **前置条件**: 对应模块已部署含本次修复的版本",
        "- **依赖**: 无",
        f"- **入口**: {entry}",
        "- **步骤**:",
        steps,
        "- **预期结果**:",
        expected,
        f"- **清理**: {cleanup}",
    ]
    if http_spec:
        lines += ["", "```smoke-http", json.dumps(http_spec, ensure_ascii=False, indent=2), "```"]
    return "\n".join(lines) + "\n"




def render_final_report(
    out_path: Path,
    state: dict,
    rca_doc: RcaDoc | None,
    diff_info: dict[str, list[str]],
    exported_files: list[str],
) -> Path:
    """渲染最终《故障排查与修复报告》。"""
    slug = state["case"]
    repro = state.get("repro") or {}
    ver = state.get("verification") or {}
    baseline = state.get("baseline") or {}
    changed = all_changed_files(diff_info)

    lines = [
        f"# 故障排查与修复报告：{slug}",
        f"- 生成时间：{now_iso()}",
        f"- 故障现象：{state.get('symptom') or '-'}",
        f"- RCA 文档：`{state.get('rca_doc')}`",
        f"- 复现模式：`{repro.get('mode') or '-'}`",
        "",
        "## 1. 复现与根因结论",
    ]
    if repro.get("cmd"):
        shown_cmd = repro["cmd"] + ("（已脱敏）" if repro.get("cmd_redacted") else "")
        lines.append(
            f"- 原复现命令：`{shown_cmd}`（初始红灯退出码 `{repro.get('exit_code')}`，证据：`{repro.get('log_file')}`）"
        )
    elif repro.get("mode") == "unreproducible":
        lines.append(
            f"- 受控降级原因：{repro.get('because') or '-'}（静态证据：`{', '.join(repro.get('evidence_files') or [])}`）"
        )

    if rca_doc:
        locs = "、".join(f"`{l.path}:{l.line_no}`" for l in rca_doc.locations) or "-"
        lines.append(f"- 源码定位：{locs}")
        lines.append(f"- 根因因果链：{rca_doc.root_cause or '-'}")
        lines.append(f"- 最小修复思路：{rca_doc.fix_idea or '-'}")

    approval = state.get("approval")
    if approval:
        lines += [
            "",
            "## 2. 风险分级与审批记录",
            f"- 触发原因：{'；'.join(approval.get('reasons') or [])}",
            f"- 批准时间：{approval.get('at') or '-'}",
            f"- 用户批准依据：{approval.get('because') or '-'}",
        ]

    lines += ["", "## 变更与白名单审计"]
    lines.append(f"- 批准修复白名单：{', '.join(f'`{f}`' for f in (state.get('allowed_files') or [])) or '无'}")
    for hist in state.get("scope_history") or []:
        lines.append(f"- 白名单扩围：{hist['at']} 新增 `{', '.join(hist['added'])}`（原因：{hist['reason']}）")
    lines.append(f"- 实际变更文件（{len(changed)} 个）：")
    for f in diff_info["added"]:
        lines.append(f"  - [A] `{f}`")
    for f in diff_info["modified"]:
        lines.append(f"  - [M] `{f}`")
    for f in diff_info["deleted"]:
        lines.append(f"  - [D] `{f}`")
    if not baseline.get("is_git"):
        lines.append(
            "- 提示：目标目录非 git 仓库，本次只对白名单、复现测试与测试文件做了比对，"
            "无法做全仓越界扫描，定位前改动的生产代码也拦不住。"
        )

    lines += ["", "## 回归验证明细"]
    lines.append(f"- 验证时间：{ver.get('at') or '-'}")
    lines.append(f"- 变更指纹：`{str(ver.get('diff_sha256') or '')[:16]}`")
    repro_recheck = ver.get("repro_recheck")
    if repro_recheck:
        lines.append(
            f"- 原复现转绿：`{redact_secrets(repro_recheck['cmd'])}` → 退出码 `{repro_recheck['exit_code']}`"
            f"（{repro_recheck['duration_ms']}ms，日志：`{repro_recheck['log_file']}`）"
        )
    manual = ver.get("manual_verify")
    if manual:
        lines.append(f"- 活环境复验：{manual['because']}（证据：`{manual['evidence']}`）")
    for r in ver.get("regression_runs") or []:
        lines.append(
            f"- 回归命令：`{redact_secrets(r['cmd'])}` → 退出码 `{r['exit_code']}`（{r['duration_ms']}ms，日志：`{r['log_file']}`）"
        )

    if exported_files:
        lines += ["", "## 知识回流草案（待用户确认后合入下游）"]
        for ef in exported_files:
            lines.append(f"- `{ef}`")

    lines.append("")
    atomic_write_text(out_path, "\n".join(lines))
    return out_path
