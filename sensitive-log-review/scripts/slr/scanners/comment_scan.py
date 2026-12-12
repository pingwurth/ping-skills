"""Checkstyle 13.7.0 POJO 字段注释检查（SHA256 校验 + 120s 超时 + diff 行号过滤）。"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

from slr.models import FailureRecord, Finding, extract_snippet, make_finding_id

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent
CHECKSTYLE_JAR = SCRIPTS_DIR / "checkstyle" / "checkstyle-13.7.0-all.jar"
CHECKSTYLE_SHA256 = SCRIPTS_DIR / "checkstyle" / "checkstyle-13.7.0-all.jar.sha256"
CHECKSTYLE_CONFIG = SCRIPTS_DIR / "checkstyle" / "pojo-field-doc.xml"
CHECKSTYLE_TIMEOUT = 120

_CS_LINE_RE = re.compile(r"^\[(?:WARN|ERROR)\]\s+(?P<path>.+?):(?P<line>\d+)(?::\d+)?:\s+(?P<msg>.+)$")


def verify_checkstyle_jar() -> tuple[bool, str]:
    if not CHECKSTYLE_JAR.is_file():
        return False, f"Checkstyle jar 不存在: {CHECKSTYLE_JAR}"
    if not CHECKSTYLE_SHA256.is_file():
        return False, f"Checkstyle SHA256 基线缺失: {CHECKSTYLE_SHA256}"
    expected = CHECKSTYLE_SHA256.read_text(encoding="utf-8").strip().split()[0].lower()
    actual = hashlib.sha256(CHECKSTYLE_JAR.read_bytes()).hexdigest().lower()
    if actual != expected:
        return False, f"Checkstyle jar SHA256 校验失败: expected={expected}, actual={actual}"
    return True, "ok"


def scan_pojo_comments(
    repo: Path,
    pojo_rel_files: list[str],
    added_lines_map: dict[str, set[int]] | None,
) -> tuple[list[Finding], list[FailureRecord]]:
    """对变更 POJO 文件运行 Checkstyle 注释检查，返回 P2 Finding 列表。"""
    if not pojo_rel_files:
        return [], []

    if shutil.which("java") is None:
        return [], [FailureRecord("comment_scan", "<env>", "未找到 java 运行时，跳过 POJO 注释检查")]

    ok, msg = verify_checkstyle_jar()
    if not ok:
        return [], [FailureRecord("comment_scan", str(CHECKSTYLE_JAR), msg)]

    abs_files = [str((repo / rel).resolve()) for rel in pojo_rel_files if (repo / rel).is_file()]
    if not abs_files:
        return [], []

    try:
        proc = subprocess.run(
            ["java", "-jar", str(CHECKSTYLE_JAR), "-c", str(CHECKSTYLE_CONFIG), *abs_files],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CHECKSTYLE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return [], [FailureRecord("comment_scan", "<checkstyle>", f"Checkstyle 执行超时 ({CHECKSTYLE_TIMEOUT}s)")]
    except OSError as exc:
        return [], [FailureRecord("comment_scan", "<checkstyle>", f"启动 Checkstyle 失败: {exc}")]

    findings: list[Finding] = []
    repo_resolved = repo.resolve()
    file_lines_cache: dict[str, list[str]] = {}
    matched_any = False

    for raw in proc.stdout.splitlines():
        m = _CS_LINE_RE.match(raw.strip())
        if not m:
            continue
        matched_any = True
        hit_path = Path(m.group("path")).resolve()
        try:
            rel = hit_path.relative_to(repo_resolved).as_posix()
        except ValueError:
            rel = m.group("path").replace("\\", "/")
        line_no = int(m.group("line"))
        if added_lines_map is not None:
            file_added = added_lines_map.get(rel)
            if file_added is not None and line_no not in file_added:
                continue

        if rel not in file_lines_cache:
            try:
                file_lines_cache[rel] = hit_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            except OSError:
                file_lines_cache[rel] = []

        findings.append(
            Finding(
                id=make_finding_id("POJO_MISSING_COMMENT", rel, line_no, "javadoc"),
                rule_id="POJO_MISSING_COMMENT",
                category="comment",
                severity="P2",
                data_level="NONE",
                data_category="",
                confidence="high",
                file=rel,
                line=line_no,
                end_line=line_no,
                symbol=f"line:{line_no}",
                reason=f"POJO 字段缺少文档注释（{m.group('msg').strip()}）",
                fix_suggestion="补充清晰字段注释，便于人工与工具判断该字段是否涉及敏感数据。",
                snippet=extract_snippet(file_lines_cache[rel], line_no, line_no),
                evidence=m.group("msg").strip(),
            )
        )

    # Checkstyle 有违规时退出码为非 0 且 stdout 有 [ERROR]/[WARN] 行；若非 0 且无命中行，说明 JVM/配置执行失败
    if proc.returncode != 0 and not matched_any:
        err_msg = (proc.stderr or proc.stdout).strip().splitlines()[:2]
        detail = " | ".join(err_msg) if err_msg else f"exit code {proc.returncode}"
        return [], [FailureRecord("comment_scan", "<checkstyle>", f"Checkstyle 执行异常: {detail}")]

    return findings, []
