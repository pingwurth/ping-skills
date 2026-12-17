"""Checkstyle 13.7.0 POJO 字段注释检查（SHA256 校验 + 120s 超时 + diff 行号过滤）。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from slr.git_diff import real_rel, to_display_path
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


def verify_checkstyle_jar(jar_path: Path | None = None) -> tuple[bool, str]:
    """校验 jar 的 SHA256。默认校验引擎用的那个；ensure_checkstyle 传入还没上正式路径的临时文件。"""
    jar = CHECKSTYLE_JAR if jar_path is None else jar_path
    if not jar.is_file():
        return False, f"Checkstyle jar 不存在: {jar}"
    if not CHECKSTYLE_SHA256.is_file():
        return False, f"Checkstyle SHA256 基线缺失: {CHECKSTYLE_SHA256}"
    try:
        baseline = CHECKSTYLE_SHA256.read_text(encoding="utf-8", errors="replace").split()
        actual = hashlib.sha256(jar.read_bytes()).hexdigest()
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
    # jar 的路径也可能带非 UTF-8 字节（技能装在了这样的目录下）：failure 里只放可显示名
    jar_shown = to_display_path(str(CHECKSTYLE_JAR))
    if not CHECKSTYLE_JAR.is_file():
        return [], [FailureRecord("comment_scan", jar_shown, f"Checkstyle jar 不存在: {jar_shown}")]

    ok, msg = verify_checkstyle_jar()
    if not ok:
        return [], [FailureRecord("comment_scan", jar_shown, to_display_path(msg))]

    # JVM 按区域设置解码命令行参数：路径里有它解不了的字节时（LANG=C 的 CI 镜像遇上中文目录名、非 UTF-8 的文件名），Checkstyle 打不开
    # 这个文件，混在一批里还不报错（JDK 21 实测：直接忽略）。不去猜 JVM 的编码——问不出来或字符集名对不上时照样会无声丢检查——
    # 非 ASCII 路径的文件原样复制到一个纯 ASCII 的临时目录里去查，发现和失败记录映射回原路径。副本按字节复制，行号和原文件一致。
    failures: list[FailureRecord] = []
    shown_of: dict[str, str] = {}               # 交给 Checkstyle 的路径（原件和副本） → 原文件的可显示相对路径
    check_paths: list[str] = []
    work: Path | None = None
    try:
        for rel in pojo_rel_files:
            path = repo / real_rel(rel)          # 扫描用的是可显示名，读文件要换回真实路径
            if not path.is_file():
                continue
            # 不解析符号链接：路径换成链接的文件也在 diff 范围里，发现要归在 diff 列出的这个路径上。解析了就归到它指向的文件头上——
            # 那个文件可能根本没改（整套缺注释全报在它身上，diff 行过滤也被绕过），指向仓库外时还会把机器上的绝对路径带进报告
            abs_path = str(path)
            shown_of[abs_path] = rel
            if abs_path.isascii():
                check_paths.append(abs_path)
                continue
            if work is None:
                work = Path(tempfile.mkdtemp(prefix="slr-checkstyle-")).resolve()
            copy = str(work / f"F{len(shown_of)}.java")
            try:
                shutil.copyfile(abs_path, copy)
            except OSError as exc:
                failures.append(FailureRecord("comment_scan", rel, f"复制到临时目录失败，已跳过该文件的注释检查: {to_display_path(str(exc))}"))
                continue
            shown_of[copy] = rel
            check_paths.append(copy)
        found, run_failures = _run_checkstyle(repo, check_paths, shown_of, added_lines_map)
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)      # 副本里有源码，查完就删
    # shortcut: 进程被杀时副本目录会留下来（0700，只有本用户能读）；系统临时目录本身带非 ASCII 字符时（Windows 的用户目录）副本路径
    # 还是非 ASCII——Windows 没有实跑过，真遇到了改成在仓库的上级目录里建临时目录
    return found, failures + run_failures


def _run_checkstyle(
    repo: Path, check_paths: list[str], shown_of: dict[str, str], added_lines_map: dict[str, set[int]] | None,
) -> tuple[list[Finding], list[FailureRecord]]:
    """对（必要时已经是 ASCII 副本的）文件跑 Checkstyle，收集 POJO_MISSING_COMMENT。shown_of：交给它的路径 → 原文件的可显示相对路径。"""
    abs_files = list(check_paths)
    if not abs_files:
        return [], []
    repo_resolved = repo.resolve()
    findings: list[Finding] = []
    failures: list[FailureRecord] = []
    file_lines_cache: dict[str, list[str]] = {}
    isolation_runs = 0

    def rel_of(path: str) -> str:
        shown = shown_of.get(path)
        if shown:
            return shown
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
            # Checkstyle 打印的就是交给它的路径：先按它对，发现归在 diff 列出的那个路径上
            display = shown_of.get(m.group("path"))
            hit_path = Path(m.group("path"))
            if not display:
                # 打印的写法和交给它的不一样（分隔符、相对化了）：退回按位置——仓库里的哪个文件
                hit_path = hit_path.resolve()
                try:
                    rel = hit_path.relative_to(repo_resolved).as_posix()
                except ValueError:
                    rel = m.group("path").replace("\\", "/")
                # 新增行表和报告里都是可显示名（文件名里的 % 转义成 %25）；读文件仍按 Checkstyle 打印的路径
                display = to_display_path(rel)
            line_no = int(m.group("line"))
            if added_lines_map is not None:
                file_added = added_lines_map.get(display)
                if file_added is not None and line_no not in file_added:
                    continue

            if display not in file_lines_cache:
                try:
                    file_lines_cache[display] = split_lines(read_java_text(hit_path))
                except OSError:
                    file_lines_cache[display] = []

            if _is_exempt_comment_line(file_lines_cache[display], line_no):
                continue

            findings.append(
                Finding(
                    id=make_finding_id("POJO_MISSING_COMMENT", display, line_no, "javadoc"),
                    rule_id="POJO_MISSING_COMMENT",
                    category="comment",
                    severity="P2",
                    data_level="NONE",
                    data_category="",
                    confidence="high",
                    file=display,
                    line=line_no,
                    end_line=line_no,
                    symbol=f"line:{line_no}",
                    reason=f"POJO 字段缺少文档注释（{m.group('msg').strip()}）",
                    fix_suggestion="补充清晰字段注释，便于人工与工具判断该字段是否涉及敏感数据。",
                    snippet=extract_snippet(file_lines_cache[display], line_no, line_no),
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
