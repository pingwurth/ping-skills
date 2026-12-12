"""5 道实现门禁：guard（完成度/契约/防作弊/复用落地）+ 零复制桥接 sk.py（rules/compile/arch）+ verify（既有单测回归）。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import (
    ImError,
    SKILL_HOME,
    git_added_lines,
    git_dirty_files,
    odd_breaks,
    read_raw,
)
from .ledger import all_target_file_entries, all_target_paths
from .reuse import check_reuse_landing
from .rules_brief import capture_contract_snapshot

PASS, WAIVED, SKIPPED, FAIL, ERROR = "PASS", "WAIVED", "SKIPPED", "FAIL", "ERROR"
_WORST = {PASS: 0, WAIVED: 0, SKIPPED: 1, FAIL: 2, ERROR: 3}

ALL_GATES = ("guard", "rules", "compile", "arch", "verify")
BUILD_GATES = ("guard", "compile")
GATE_LABELS = {
    "guard": "守卫",
    "rules": "规矩",
    "compile": "编译",
    "arch": "架构",
    "verify": "回归",
}

MAX_BATCH_ROUNDS = 6
MAX_FULL_ROUNDS = 8
DEFAULT_COMPILE_TIMEOUT = 900
DEFAULT_TEST_TIMEOUT = 300

_TODO_LINE_RE = re.compile(r"//\s*TODO\b")
_STUB_RE = re.compile(r'throw\s+new\s+(?:UnsupportedOperationException|Error)\s*\(\s*["\']TODO[^"\']*["\']\s*\)')
_SUPPRESS_PATTERNS = [
    ("ANTI_SUPPRESS", re.compile(r"@SuppressWarnings\b")),
    ("ANTI_SUPPRESS", re.compile(r"//\s*CHECKSTYLE:OFF\b", re.I)),
    ("ANTI_SUPPRESS", re.compile(r"(?://|/\*)\s*eslint-disable\b")),
    ("ANTI_SUPPRESS", re.compile(r"//\s*@ts-(?:ignore|expect-error|nocheck)\b")),
]
_EMPTY_CATCH_RE = re.compile(r"catch\s*\([^)]*\)\s*\{\s*(?://[^\n]*)?\s*\}")
_BUILD_CONFIG_NAMES = {
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "pyproject.toml",
}
_COMPLEX_METHOD_HINT_RE = re.compile(r"@Transactional\b|synchronized\b|lock\(|tryLock\(|setStatus\(|updateStatus\(")
_COMMENT_LINE_RE = re.compile(r"^\s*(?://|/\*|\*|#)")


@dataclass
class GateItem:
    file: str
    line: int
    rule: str
    msg: str
    warn: bool = False


@dataclass
class GateResult:
    key: str
    name: str
    status: str = PASS
    note: str = ""
    items: list[GateItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "status": self.status,
            "note": self.note,
            "items": [
                {"file": i.file, "line": i.line, "rule": i.rule, "warn": i.warn, "msg": i.msg}
                for i in self.items
            ],
        }


def find_sk_script() -> Path | None:
    """按环境变量 > 同级技能目录 > 用户全局技能目录探测 code-skeleton-generator/scripts/sk.py。"""
    env_dir = os.environ.get("CODE_SKELETON_DIR")
    candidates: list[Path] = []
    if env_dir:
        p = Path(env_dir).expanduser()
        candidates.append(p / "scripts" / "sk.py" if p.is_dir() else p)
    candidates.append(SKILL_HOME.parent / "code-skeleton-generator" / "scripts" / "sk.py")
    for tool_dir in (".claude", ".qwen", ".qoder", ".opencode", ".agents"):
        candidates.append(Path.home() / tool_dir / "skills" / "code-skeleton-generator" / "scripts" / "sk.py")
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def guard_gate(
    repo: Path,
    ledger: dict[str, Any],
    batch_id: str | None = None,
    stage: str = "full",
) -> GateResult:
    """守卫关卡：TODO/桩清零、写入白名单、公共契约漂移、防作弊抑制注释/空 catch、复用落地与关键注释提醒。"""
    g = GateResult("guard", GATE_LABELS["guard"])
    entries = all_target_file_entries(ledger)
    plan = ledger.get("plan") or {}
    deferred_todos = set((ledger.get("deferred_todos") or {}).keys())
    allowed_suppress = bool(ledger.get("allow_suppress"))
    contract_changes = ledger.get("contract_changes") or []

    if batch_id:
        batch = next((b for b in plan.get("batches", []) if b["id"] == batch_id), None)
        batch_files = set(batch.get("files") or []) if batch else set()
        scoped_entries = [e for e in entries if e["path"] in batch_files]
    else:
        scoped_entries = entries

    # 1. 目标文件存在性 + TODO / 桩残留 + 防作弊抑制注释 / 空 catch
    todo_by_loc = {(t["file"], t["line"]): t["id"] for t in (ledger.get("todos") or [])}
    for fe in scoped_entries:
        rel = fe["path"]
        fp = repo / rel
        if not fp.is_file():
            g.items.append(GateItem(rel, 0, "MISSING_FILE", "计划内的目标文件不存在"))
            continue
        raw = read_raw(fp)
        if not raw.strip():
            g.items.append(GateItem(rel, 0, "EMPTY_FILE", "目标文件为空"))
            continue
        lines = raw.split("\n")
        added = None
        if fe.get("action") == "modify" and not odd_breaks(repo, rel):
            added = git_added_lines(repo, rel)

        for lineno, line in enumerate(lines, 1):
            if added is not None and lineno not in added:
                continue
            tid = todo_by_loc.get((rel, lineno))
            if _STUB_RE.search(line):
                if not (tid and tid in deferred_todos):
                    g.items.append(GateItem(rel, lineno, "STUB_RESIDUE", "残留骨架桩 throw TODO，请补齐真实逻辑"))
            elif _TODO_LINE_RE.search(line):
                if not (tid and tid in deferred_todos):
                    g.items.append(GateItem(rel, lineno, "TODO_RESIDUE", "残留骨架 // TODO，请实现或通过 `im.py amend --defer` 显式延期"))
            if not allowed_suppress:
                for rule_id, rx in _SUPPRESS_PATTERNS:
                    if rx.search(line):
                        g.items.append(GateItem(
                            rel, lineno, rule_id,
                            f"禁止新增规则抑制标记（{line.strip()[:50]}）来绕过门禁；确有正当理由请经用户同意后用 `im.py amend --allow-suppress --because`",
                        ))

        # 空 catch 检查（在整文件或新增行范围内）
        for m in _EMPTY_CATCH_RE.finditer(raw):
            lineno = raw.count("\n", 0, m.start()) + 1
            if added is not None and lineno not in added:
                continue
            g.items.append(GateItem(rel, lineno, "EMPTY_CATCH", "发现空 catch 块吞异常：请记录日志、转换业务异常或显式处理"))

        # 关键位置注释提醒（WARN，不阻塞；鼓励对含事务/锁/状态变更或较长文件补“为什么”注释）
        if stage == "full" and len(lines) >= 35 and _COMPLEX_METHOD_HINT_RE.search(raw):
            comment_cnt = sum(1 for ln in lines if _COMMENT_LINE_RE.match(ln))
            if comment_cnt == 0:
                g.items.append(GateItem(
                    rel, 1, "KEY_COMMENT",
                    "包含事务/锁/状态流转逻辑但全文无注释：建议在关键业务判断与边界处补充简洁“为什么”注释",
                    warn=True,
                ))

    # 2. 写入白名单检查（相对 init 时工作区脏文件基线，防止擅改计划外文件或构建配置）
    baseline_dirty = set(ledger.get("baseline_dirty_files") or [])
    cur_dirty = git_dirty_files(repo)
    if cur_dirty is not None:
        allowed_set = set(all_target_paths(ledger))
        out_rel_prefix: str | None = None
        if ledger.get("out_dir"):
            try:
                out_rel_prefix = Path(ledger["out_dir"]).resolve().relative_to(repo.resolve()).as_posix().rstrip("/") + "/"
            except ValueError:
                out_rel_prefix = None
        for changed in sorted(cur_dirty - baseline_dirty):
            if (
                changed.startswith("docs/agentspace/")
                or (out_rel_prefix and changed.startswith(out_rel_prefix))
            ):
                continue
            if changed in allowed_set:
                continue
            if Path(changed).name in _BUILD_CONFIG_NAMES:
                g.items.append(GateItem(changed, 0, "BUILD_FILE_TOUCHED", "禁止修改项目构建配置文件（pom.xml/package.json 等）"))
            else:
                g.items.append(GateItem(
                    changed, 0, "OUT_OF_SCOPE_EDIT",
                    "修改了计划外文件：请撤销无关改动，或通过 `im.py amend --add-file <path> --reason \"...\"` 登记",
                ))

    # 3. 公共契约签名漂移检测（禁止擅改冻结的 public/export 签名，除非显式 amend --contract-change）
    frozen_snap: dict[str, list[str]] = ledger.get("contract_snapshot") or {}
    if frozen_snap and not contract_changes:
        cur_snap = capture_contract_snapshot(repo, scoped_entries)
        for fe in scoped_entries:
            rel = fe["path"]
            if rel not in frozen_snap:
                continue
            old_sigs = set(frozen_snap[rel])
            new_sigs = set(cur_snap.get(rel, []))
            removed = sorted(old_sigs - new_sigs)
            for sig in removed:
                g.items.append(GateItem(
                    rel, 0, "CONTRACT_DRIFT",
                    f"冻结的公共契约签名被修改或删除：`{sig}`；若确需变更请执行 `im.py amend --contract-change \"<原因>\"` 并同步设计文档",
                ))

    # 4. 复用落地核验（计划声明了 reuse 的符号必须在实现中真实出现）
    if plan and stage == "full":
        missing_reuse = check_reuse_landing(repo, plan, batch_id=batch_id)
        for mr in missing_reuse:
            g.items.append(GateItem(
                mr["files"][0] if mr["files"] else "",
                0,
                "REUSE_UNLANDED",
                f"批次 {mr['batch']} 计划声明复用 `{mr['symbol']}`（{mr['path']}），但对应源码中未检出引用；请改为复用或通过 `im.py plan` 更新复用说明",
            ))

    hard_cnt = sum(1 for i in g.items if not i.warn)
    warn_cnt = sum(1 for i in g.items if i.warn)
    if hard_cnt:
        g.status = FAIL
        g.note = f"{hard_cnt} 条硬问题" + (f"，{warn_cnt} 条提醒" if warn_cnt else "")
    else:
        g.status = PASS
        g.note = f"通过" + (f"（{warn_cnt} 条提醒）" if warn_cnt else "")
    return g


def run_sk_bridge(
    repo: Path,
    ledger: dict[str, Any],
    *,
    want_rules: bool,
    want_compile: bool,
    want_arch: bool,
    files_subset: list[str] | None = None,
    timeout: int = DEFAULT_COMPILE_TIMEOUT,
) -> list[GateResult]:
    """零复制调用 code-skeleton-generator/scripts/sk.py rules --json 执行规矩/编译/架构关卡。"""
    requested = []
    if want_rules:
        requested.append("rules")
    if want_compile:
        requested.append("compile")
    if want_arch:
        requested.append("arch")
    if not requested:
        return []

    sk_path = find_sk_script()
    if sk_path is None:
        return [
            GateResult(
                k, GATE_LABELS[k], SKIPPED,
                "未找到同级 code-skeleton-generator/scripts/sk.py（可设 CODE_SKELETON_DIR 或安装 code-skeleton-generator）",
            )
            for k in requested
        ]

    entries = all_target_file_entries(ledger)
    if files_subset is not None:
        sub = set(files_subset)
        entries = [e for e in entries if e["path"] in sub]
    existing_entries = [e for e in entries if (repo / e["path"]).is_file()]
    if not existing_entries:
        return [GateResult(k, GATE_LABELS[k], SKIPPED, "没有可送检的既有实现文件") for k in requested]

    files = [e["path"] for e in existing_entries]
    mod_files = [e["path"] for e in existing_entries if e.get("action") == "modify"]

    cmd = [sys.executable, str(sk_path), "--repo", str(repo), "rules", "--files", *files, "--profile", "impl", "--json"]
    if ledger.get("out_dir"):
        sk_out = Path(ledger["out_dir"]).resolve().parent / "code-skeleton-generator"
        cmd += ["-o", str(sk_out)]
    if mod_files:
        cmd += ["--modify-files", *mod_files]
    if not want_rules:
        cmd.append("--skip-rules")
    if want_compile:
        cmd += ["--compile", "--timeout", str(timeout)]
        if ledger.get("compile_cmd"):
            cmd += ["--compile-cmd", str(ledger["compile_cmd"])]
    if want_arch:
        cmd.append("--arch")
        if ledger.get("classes"):
            cmd += ["--classes", str(ledger["classes"])]
    if ledger.get("rules_file"):
        cmd += ["--rules", str(ledger["rules_file"])]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout + 120,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return [GateResult(requested[0], GATE_LABELS[requested[0]], ERROR, f"调用 sk.py 失败：{e}")]

    try:
        payload = json.loads(proc.stdout.strip())
    except ValueError:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        return [GateResult(requested[0], GATE_LABELS[requested[0]], ERROR, f"sk.py 输出非 JSON（exit={proc.returncode}）：{tail}")]

    if "error" in payload and not payload.get("gates"):
        return [GateResult(requested[0], GATE_LABELS[requested[0]], ERROR, str(payload["error"]))]

    results: list[GateResult] = []
    for gd in payload.get("gates") or []:
        key = gd.get("key") or "rules"
        gr = GateResult(
            key=key,
            name=GATE_LABELS.get(key, gd.get("name") or key),
            status=gd.get("status") or ERROR,
            note=gd.get("note") or "",
            items=[
                GateItem(
                    file=str(it.get("file") or ""),
                    line=int(it.get("line") or 0),
                    rule=str(it.get("rule") or ""),
                    msg=str(it.get("msg") or ""),
                    warn=bool(it.get("warn", False)),
                )
                for it in (gd.get("items") or [])
            ],
        )
        results.append(gr)
    return results


def verify_gate(
    repo: Path,
    ledger: dict[str, Any],
    test_cmd: str | None = None,
    timeout: int = DEFAULT_TEST_TIMEOUT,
) -> GateResult:
    """既有单测防回归关卡（只跑已有单测、绝不代写新单测）。"""
    g = GateResult("verify", GATE_LABELS["verify"])
    eff_cmd = test_cmd if test_cmd is not None else ledger.get("test_cmd")
    if not eff_cmd:
        # 仅当目标仓中存在与目标文件同名的既有测试类时提示/尝试，否则记 PASS（不涉及既有单测）
        matched_tests: list[str] = []
        for rel in all_target_paths(ledger):
            stem = Path(rel).stem
            if rel.endswith(".java"):
                trel = rel.replace("src/main/java/", "src/test/java/").replace(".java", "Test.java")
                if trel != rel and (repo / trel).is_file():
                    matched_tests.append(Path(trel).stem)
            elif rel.endswith((".ts", ".tsx")):
                for suf in (".test.ts", ".spec.ts"):
                    cand = Path(rel).with_name(stem + suf)
                    if (repo / cand).is_file():
                        matched_tests.append(cand.as_posix())
        if not matched_tests:
            g.status = PASS
            g.note = "无受影响的既有单测（新单测留给下游单元测试技能）"
            return g
        g.status = SKIPPED
        g.note = f"发现既有测试 {', '.join(matched_tests[:5])}，但未配置 --test-cmd；请传 `--test-cmd \"...\"` 跑回归或确认放行"
        return g

    try:
        proc = subprocess.run(
            eff_cmd,
            shell=True,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        g.status = ERROR
        g.note = f"既有测试命令超时（>{timeout}s）：{eff_cmd}"
        return g
    except OSError as e:
        g.status = ERROR
        g.note = f"执行既有测试命令失败：{e}"
        return g

    if proc.returncode == 0:
        g.status = PASS
        g.note = f"既有单测回归通过（{eff_cmd}）"
        return g
    tail = " ⏎ ".join(ln.strip() for ln in (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-6:])
    g.status = FAIL
    g.note = f"既有单测失败（exit={proc.returncode}）"
    g.items.append(GateItem("", 0, "REGRESSION_TEST", tail[:320] or f"命令 `{eff_cmd}` 退出码 {proc.returncode}"))
    return g


def failure_signature(gates: list[GateResult]) -> str:
    """归一化本轮失败指纹，用于连续无收敛熔断检测。"""
    sig_items = []
    for g in gates:
        if g.status in (FAIL, ERROR):
            for it in g.items:
                if not it.warn:
                    sig_items.append(f"{g.key}|{it.file}|{it.rule}|{it.msg[:80]}")
            if not g.items:
                sig_items.append(f"{g.key}|{g.status}|{g.note[:80]}")
    raw = "\n".join(sorted(set(sig_items)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16] if raw else ""


def format_gate_lines(g: GateResult) -> list[str]:
    lines = [f"{g.name:<6}{g.status:<8}{g.note}"]
    for it in g.items[:30]:
        tag = "WARN" if it.warn else "FAIL"
        loc = f"{it.file}:{it.line}" if it.line else (it.file or "-")
        lines.append(f"  [{tag}] {it.rule} ({loc}): {it.msg}")
    if len(g.items) > 30:
        lines.append(f"  … 另 {len(g.items) - 30} 条发现")
    return lines
