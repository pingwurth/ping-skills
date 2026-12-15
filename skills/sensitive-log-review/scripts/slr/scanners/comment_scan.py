"""Checkstyle 13.7.0 POJO 字段注释检查（SHA256 校验 + 120s 超时 + diff 行号过滤）。"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

from slr.java_parser import read_java_text
from slr.models import FailureRecord, Finding, extract_snippet, make_finding_id, split_lines

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent
CHECKSTYLE_JAR = SCRIPTS_DIR / "checkstyle" / "checkstyle-13.7.0-all.jar"
CHECKSTYLE_SHA256 = SCRIPTS_DIR / "checkstyle" / "checkstyle-13.7.0-all.jar.sha256"
CHECKSTYLE_CONFIG = SCRIPTS_DIR / "checkstyle" / "pojo-field-doc.xml"
CHECKSTYLE_TIMEOUT = 120
CHECKSTYLE_BATCH_SIZE = 500
CHECKSTYLE_BATCH_CHARS = 30000   # Windows 命令行上限 32767，留出 java -jar ... 前缀的余量

_CS_LINE_RE = re.compile(r"^\[(?:WARN|ERROR)\]\s+(?P<path>.+?):(?P<line>\d+)(?::\d+)?:\s+(?P<msg>.+)$")
_DOC_ANNOT_RE = re.compile(r"@(?:\w+\.)*(?:Schema\s*\([^)]*(?:description|title)\s*=|ApiModelProperty\s*\()")
_STATIC_FINAL_RE = re.compile(r"\bstatic\s+final\b|\bfinal\s+static\b")
_CS_EXCEPTION_RE = re.compile(r"CheckstyleException|Got an exception|Exception in thread")


def _is_exempt_comment_line(lines: list[str], line_no: int) -> bool:
    """豁免 static final 常量以及已通过 @Schema(description=...)/@ApiModelProperty 记录语义的字段。"""
    if not lines or line_no < 1 or line_no > len(lines):
        return False
    cur = lines[line_no - 1]
    if _STATIC_FINAL_RE.search(cur):
        return True
    # 向上检查紧邻的注解块（最多 10 行，遇空行/分号/花括号停止）
    block: list[str] = [cur]
    for i in range(line_no - 2, max(-1, line_no - 12), -1):
        s = lines[i].strip()
        if not s or s.endswith(";") or s.endswith("{") or s.endswith("}"):
            break
        block.append(lines[i])
    joined = "\n".join(reversed(block))
    return bool(_DOC_ANNOT_RE.search(joined))


def verify_checkstyle_jar() -> tuple[bool, str]:
    if not CHECKSTYLE_JAR.is_file():
        return False, f"Checkstyle jar 不存在: {CHECKSTYLE_JAR}"
    if not CHECKSTYLE_SHA256.is_file():
        return False, f"Checkstyle SHA256 基线缺失: {CHECKSTYLE_SHA256}"
    try:
        baseline = CHECKSTYLE_SHA256.read_text(encoding="utf-8", errors="replace").split()
        actual = hashlib.sha256(CHECKSTYLE_JAR.read_bytes()).hexdigest()
    except OSError as exc:                 # 读不了（权限/被并发删除）也算校验失败，不让 doctor 崩溃
        return False, f"读取 Checkstyle jar / SHA256 基线失败: {exc}"
    if not baseline:
        return False, f"Checkstyle SHA256 基线为空: {CHECKSTYLE_SHA256}"
    expected = baseline[0].lower()
    actual = actual.lower()
    if actual != expected:
        return False, f"Checkstyle jar SHA256 校验失败: expected={expected}, actual={actual}"
    return True, "ok"


def _checkstyle_batches(paths: list[str]) -> list[list[str]]:
    """同时按文件数与累计命令行长度切批：500 个深路径在 Windows 上会超过命令行上限。"""
    batches: list[list[str]] = []
    batch: list[str] = []
    chars = 0
    for path in paths:
        if batch and (len(batch) >= CHECKSTYLE_BATCH_SIZE or chars + len(path) + 1 > CHECKSTYLE_BATCH_CHARS):
            batches.append(batch)
            batch, chars = [], 0
        batch.append(path)
        chars += len(path) + 1
    return batches + [batch]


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

    # jar 不存在：只跳过本项，其余审查照常。file 必须保持非 <checkstyle> 标记，否则 slr.py 会让 scan 以 2 退出
    if not CHECKSTYLE_JAR.is_file():
        return [], [FailureRecord("comment_scan", str(CHECKSTYLE_JAR), f"Checkstyle jar 不存在: {CHECKSTYLE_JAR}")]

    ok, msg = verify_checkstyle_jar()
    if not ok:
        return [], [FailureRecord("comment_scan", str(CHECKSTYLE_JAR), msg)]

    abs_files = [str((repo / rel).resolve()) for rel in pojo_rel_files if (repo / rel).is_file()]
    if not abs_files:
        return [], []

    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    repo_resolved = repo.resolve()
    file_lines_cache: dict[str, list[str]] = {}

    for batch in _checkstyle_batches(abs_files):
        try:
            proc = subprocess.run(
                ["java", "-jar", str(CHECKSTYLE_JAR), "-c", str(CHECKSTYLE_CONFIG), *batch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CHECKSTYLE_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            failures.append(FailureRecord("comment_scan", "<checkstyle>", f"Checkstyle 执行超时 ({CHECKSTYLE_TIMEOUT}s)"))
            break
        except OSError as exc:
            failures.append(FailureRecord("comment_scan", "<checkstyle>", f"启动 Checkstyle 失败: {exc}"))
            break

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
                    file_lines_cache[rel] = split_lines(read_java_text(hit_path))
                except OSError:
                    file_lines_cache[rel] = []

            if _is_exempt_comment_line(file_lines_cache[rel], line_no):
                continue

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

        # Checkstyle 有违规时退出码非 0 且 stdout 有命中行；若存在异常 stderr 或无命中行但退出非 0，则记录失败
        stderr_text = proc.stderr.strip()
        if (proc.returncode != 0 and not matched_any) or (stderr_text and _CS_EXCEPTION_RE.search(stderr_text)):
            err_lines = (stderr_text or proc.stdout).strip().splitlines()[:2]
            detail = " | ".join(err_lines) if err_lines else f"exit code {proc.returncode}"
            failures.append(FailureRecord("comment_scan", "<checkstyle>", f"Checkstyle 执行异常: {detail}"))
            break                                  # 环境已坏，剩余批次不必再跑（同超时/启动失败）

    return findings, failures
