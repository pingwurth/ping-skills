"""Checkstyle 13.7.0 POJO 字段注释检查（SHA256 校验 + 120s 超时 + diff 行号过滤）。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from slr.git_diff import has_undecodable_bytes, real_rel, to_display_path
from slr.java_parser import (
    extract_annotations_in_text,
    extract_doc_annotation_text,
    has_doc_annotation_reference,
    mask_comments_and_literals,
    read_java_text,
)
from slr.models import FailureRecord, Finding, extract_snippet, make_finding_id, split_lines

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent
CHECKSTYLE_JAR = SCRIPTS_DIR / "checkstyle" / "checkstyle-13.7.0-all.jar"
CHECKSTYLE_SHA256 = SCRIPTS_DIR / "checkstyle" / "checkstyle-13.7.0-all.jar.sha256"
CHECKSTYLE_CONFIG = SCRIPTS_DIR / "checkstyle" / "pojo-field-doc.xml"
CHECKSTYLE_TIMEOUT = 120
CHECKSTYLE_ISOLATION_RUNS = 80   # 整批异常后二分重跑的次数上限：防止大量坏文件时空跑
CHECKSTYLE_BATCH_SIZE = 500
# 命令行长度上限是 Windows 独有的（32767 字符，留出 java -jar ... 前缀的余量）；类 Unix 由 ARG_MAX 兜底，不设限
CHECKSTYLE_BATCH_CHARS = 30000 if os.name == "nt" else None

_CS_LINE_RE = re.compile(r"^\[(?:WARN|ERROR)\]\s+(?P<path>.+?):(?P<line>\d+)(?::\d+)?:\s+(?P<msg>.+)$")
_STATIC_FINAL_RE = re.compile(r"\bstatic\s+final\b|\bfinal\s+static\b")
_CS_EXCEPTION_RE = re.compile(r"CheckstyleException|Got an exception|Exception in thread")


def _is_exempt_comment_line(lines: list[str], line_no: int) -> bool:
    """豁免 static final 常量以及已通过 @Schema(description=...)/@ApiModelProperty 记录语义的字段。"""
    if not lines or line_no < 1 or line_no > len(lines):
        return False
    # Checkstyle 把注解算进变量声明：报告行可能是多行注解 / 跨行修饰符的第一行，所以向下读到声明结束（分号）为止
    # （行数上限只是防御性的，十几行的文档注解很常见）
    declaration = [lines[line_no - 1]]
    for i in range(line_no, min(len(lines), line_no + 200)):
        if declaration[-1].strip().endswith(";"):
            break
        declaration.append(lines[i])
    if _STATIC_FINAL_RE.search("\n".join(declaration)):
        return True
    # 上方紧邻的注解块（遇空行/分号/花括号停止）也要一起看：文档注解可能在报告行的上方
    block: list[str] = []
    for i in range(line_no - 2, max(-1, line_no - 202), -1):
        s = lines[i].strip()
        if not s or s.endswith(";") or s.endswith("{") or s.endswith("}"):
            break
        block.append(lines[i])
    joined = "\n".join([*reversed(block), *declaration])
    annots = extract_annotations_in_text(joined, mask_comments_and_literals(joined))
    return bool(extract_doc_annotation_text(annots)) or has_doc_annotation_reference(annots)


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
        too_long = CHECKSTYLE_BATCH_CHARS is not None and chars + len(path) + 1 > CHECKSTYLE_BATCH_CHARS
        if batch and (len(batch) >= CHECKSTYLE_BATCH_SIZE or too_long):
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
        return [], [FailureRecord("comment_scan", "<env>", "未找到 java 运行时：POJO 注释检查依赖 java，scan 以退出码 2 结束；只需日志审查可加 --skip-comments")]

    # jar 不存在：只跳过本项，其余审查照常。file 必须保持非 <checkstyle> 标记，否则 slr.py 会让 scan 以 2 退出
    if not CHECKSTYLE_JAR.is_file():
        return [], [FailureRecord("comment_scan", str(CHECKSTYLE_JAR), f"Checkstyle jar 不存在: {CHECKSTYLE_JAR}")]

    ok, msg = verify_checkstyle_jar()
    if not ok:
        return [], [FailureRecord("comment_scan", str(CHECKSTYLE_JAR), msg)]

    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    abs_files: list[str] = []
    for rel in pojo_rel_files:
        real = real_rel(rel)                      # 扫描用的是可显示名，读文件要换回真实路径
        if has_undecodable_bytes(real):
            # Checkstyle 打不开非 UTF-8 文件名：UTF-8 locale 的 JVM 直接忽略它（实测 JDK 21，不报错也没输出），
            # 别的 locale 又会把路径打印成别的样子。不交给它，记一条只跳过这个文件的 failure。
            # shortcut: 这类文件做不了注释检查，真遇到再改成「用 ASCII 文件名的副本去跑」
            failures.append(FailureRecord("comment_scan", rel, "文件名含非 UTF-8 字节，Checkstyle 打不开，已跳过该文件的注释检查"))
        elif (repo / real).is_file():
            abs_files.append(str((repo / real).resolve()))
    if not abs_files:
        return [], failures
    repo_resolved = repo.resolve()
    file_lines_cache: dict[str, list[str]] = {}
    isolation_runs = 0

    def rel_of(path: str | Path) -> str:
        try:
            rel = Path(path).resolve().relative_to(repo_resolved).as_posix()
        except ValueError:
            rel = str(path).replace("\\", "/")
        return to_display_path(rel)             # failure / 发现里只放可显示名：带代理字符的路径会让整份报告写不出来

    def collect(stdout: str) -> None:
        for raw in stdout.splitlines():
            m = _CS_LINE_RE.match(raw.strip())
            if not m:
                continue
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

    def run_batch(paths: list[str]) -> tuple[str, str]:
        """跑一趟 Checkstyle → (状态, 错误摘要)。ok = 正常完成（发现已收集）；env = 环境坏了（失败已记录，调用方直接停）；
        failed = 这一批没跑完。有违规时退出码非 0 且 stdout 有命中行；无命中行但退出非 0，或 stderr 有异常，就是没跑完。"""
        try:
            proc = subprocess.run(
                ["java", "-jar", str(CHECKSTYLE_JAR), "-c", str(CHECKSTYLE_CONFIG), *paths],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CHECKSTYLE_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            failures.append(FailureRecord("comment_scan", "<checkstyle>", f"Checkstyle 执行超时 ({CHECKSTYLE_TIMEOUT}s)"))
            return "env", ""
        except OSError as exc:
            failures.append(FailureRecord("comment_scan", "<checkstyle>", f"启动 Checkstyle 失败: {exc}"))
            return "env", ""
        stdout_lines = proc.stdout.splitlines()
        stderr_text = proc.stderr.strip()
        if (proc.returncode != 0 and not any(_CS_LINE_RE.match(raw.strip()) for raw in stdout_lines)) or (
            stderr_text and _CS_EXCEPTION_RE.search(stderr_text)
        ):
            err_lines = (stderr_text or proc.stdout).strip().splitlines()[:2]
            return "failed", " | ".join(err_lines) if err_lines else f"exit code {proc.returncode}"
        collect(proc.stdout)
        return "ok", ""

    def skip(paths: list[str], error: str) -> None:
        where = rel_of(paths[0]) + (f" 等 {len(paths)} 个文件" if len(paths) > 1 else "")
        failures.append(
            FailureRecord("comment_scan", where, f"Checkstyle 处理时抛异常，已跳过这些文件的注释检查（同批其余文件照常）: {error}")
        )

    def singles(paths: list[str], error: str) -> None:
        """二分预算用完：剩下的逐个文件跑，只跳过真正让 Checkstyle 抛异常的，不整批放弃。"""
        for path in paths:
            state, single_error = run_batch([path])
            if state == "env":
                return
            if state == "failed":
                skip([path], single_error)

    def isolate(paths: list[str], error: str) -> None:
        """这一批没跑完：二分重跑，把让 Checkstyle 抛异常的文件单独挑出来跳过，健康文件的发现照常收集。"""
        nonlocal isolation_runs
        if len(paths) == 1:
            skip(paths, error)
            return
        if isolation_runs >= CHECKSTYLE_ISOLATION_RUNS:
            singles(paths, error)
            return
        isolation_runs += 1
        mid = len(paths) // 2
        for half in (paths[:mid], paths[mid:]):
            state, half_error = run_batch(half)
            if state == "env":
                return
            if state == "failed":
                isolate(half, half_error)

    for batch in _checkstyle_batches(abs_files):
        state, error = run_batch(batch)
        if state == "ok":
            continue
        if state == "env":
            break
        if not any(path in error for path in batch):
            # 错误里没有点名具体文件：先抽查首 / 中 / 尾三个文件，都失败才是环境坏了（记一条 <checkstyle> 并停）
            probes = sorted({batch[0], batch[len(batch) // 2], batch[-1]})
            probes_failed = True
            for path in probes:
                probe_state, _probe_error = run_batch([path])
                if probe_state == "env":
                    probes_failed = None
                    break
                if probe_state == "ok":
                    probes_failed = False
            if probes_failed is None:
                break
            if probes_failed:
                failures.append(FailureRecord("comment_scan", "<checkstyle>", f"Checkstyle 执行异常: {error}"))
                break
        skipped_before = len(failures)
        isolate(batch, error)                     # 点名了具体文件 / 只在大批量下才失败：隔离坏文件，其余照常
        if len(failures) == skipped_before:
            # 整批跑不起来、拆小后全部成功（常见于内存不足）：结果完整，但这件事要留痕
            failures.append(FailureRecord("comment_scan", "<batch>", f"整批运行 Checkstyle 失败，拆小批重跑后完成（{error[:120]}）"))

    # 抽查成功的文件在二分重跑时还会再收一次：按 id 去重
    unique: dict[str, Finding] = {}
    for finding in findings:
        unique.setdefault(finding.id, finding)
    return list(unique.values()), failures
