#!/usr/bin/env python3
"""sensitive-log-review (SLR) v2 唯一 CLI 入口。

子命令:
  scan           运行确定性扫描，输出 findings.json 与 report.html（CI 退出码 0/1/2）
  review-export  导出低/中置信待仲裁项与变更 POJO 摘要，供 LLM 语义复核
  merge-llm      合并 LLM 仲裁与补漏结果并重新渲染 report.html
  render         从已有 findings.json 重新渲染 report.html
  doctor         检查运行环境（Python/Git/Java/Checkstyle SHA256/规则词典）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from slr.doctor import run_doctor  # noqa: E402
from slr.engine import run_scan  # noqa: E402
from slr.llm_bridge import export_review_bundle, merge_llm_results  # noqa: E402
from slr.models import VALID_SEVERITIES, ReportData  # noqa: E402
from slr.report import write_html_report  # noqa: E402

_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")      # `$` 会被尾随换行骗过
# 让 scan 以 2 退出的环境问题（java 缺失 / Checkstyle 执行异常）；jar 缺失或校验不过只跳过注释检查，见 scan_pojo_comments
_ENV_FAILURE_MARKERS = frozenset({"<env>", "<checkstyle>"})
DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / "sensitive-log-review"


def resolve_output_dir(
    output_dir: str | None,
    run_id: str | None = None,
    *,
    create: bool = True,
) -> Path:
    if output_dir:
        base = Path(output_dir).resolve()
    elif os.environ.get("SLR_OUTPUT_DIR"):
        base = Path(os.environ["SLR_OUTPUT_DIR"]).resolve()
    else:
        base = Path.cwd().resolve() / DEFAULT_OUTPUT_REL
    if run_id:
        if not _SAFE_RUN_ID_RE.match(run_id) or ".." in run_id:
            raise ValueError(f"非法 run_id: {run_id!r}")
        base = base / run_id
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def _parse_fail_on(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    levels = [s.strip().upper() for s in raw.split(",") if s.strip()]
    invalid = [lv for lv in levels if lv not in VALID_SEVERITIES]
    if invalid:
        valid_str = ",".join(sorted(VALID_SEVERITIES))
        raise ValueError(f"非法的 --fail-on 级别: {','.join(invalid)}（仅支持 {valid_str} 或空串）")
    return levels


def _cmd_scan(args: argparse.Namespace) -> int:
    try:
        out_dir = resolve_output_dir(args.output_dir, args.run_id, create=False)
        fail_on = _parse_fail_on(args.fail_on)
        report = run_scan(
            Path(args.repo),
            branch=args.branch,
            full_scan=args.full_scan,
            fail_on=fail_on,
            skip_comments=args.skip_comments,
            include_tests=args.include_tests,
            config_path=Path(args.config) if args.config else None,
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        findings_path = out_dir / "findings.json"
        html_path = out_dir / "report.html"
        report.save(findings_path)
        write_html_report(report, html_path)
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2

    active = [f for f in report.findings if f.is_active()]
    p0 = sum(1 for f in active if f.severity == "P0")
    p1 = sum(1 for f in active if f.severity == "P1")
    p2 = sum(1 for f in active if f.severity == "P2")
    print(
        f"[{report.meta.gate_status}] repo={report.meta.repo} branch={report.meta.branch} "
        f"files={report.meta.scanned_java_files} P0={p0} P1={p1} P2={p2} failures={len(report.failures)}"
    )
    print(f"OUT_DIR: {out_dir}")
    print(f"JSON: {findings_path}")
    print(f"HTML: {html_path}")
    if report.meta.config_note:
        print(f"CONFIG: {report.meta.config_note}")

    has_env_failure = any(f.file in _ENV_FAILURE_MARKERS for f in report.failures)
    if report.failures:
        # 失败 / 跳过的检查要摆到 stderr 上：否则退 2 时只有一行 failures=N，原因得打开报告才看得到
        for failure in report.failures:      # 前缀逐条判定：让 scan 以 2 结束的记「错误」，只跳过检查的记「警告」
            prefix = "错误" if args.strict or failure.file in _ENV_FAILURE_MARKERS else "警告"
            print(f"{prefix}: [{failure.step}] {failure.file}: {failure.reason}", file=sys.stderr)
    if has_env_failure or (args.strict and report.failures):
        return 2
    return 1 if report.meta.gate_status == "BLOCKED" else 0


def _cmd_review_export(args: argparse.Namespace) -> int:
    try:
        out_dir = resolve_output_dir(args.output_dir, args.run_id, create=False)
        findings_path = out_dir / "findings.json"
        if not findings_path.is_file():
            print(f"错误: 找不到 {findings_path}，请先运行 scan", file=sys.stderr)
            return 2
        report = ReportData.load(findings_path)
        bundle_path = out_dir / "llm-review-input.json"
        bundle = export_review_bundle(report, bundle_path)
        print(
            f"已导出 LLM 待复核包: {bundle_path} "
            f"(待仲裁={len(bundle['adjudicate_candidates'])}/{bundle['adjudicate_total']}, "
            f"变更POJO={len(bundle['pojo_summaries'])}/{bundle['pojo_summaries_total']})"
        )
        print(f"OUT_DIR: {out_dir}")
        print(f"BUNDLE: {bundle_path}")
        return 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


def _cmd_merge_llm(args: argparse.Namespace) -> int:
    try:
        out_dir = resolve_output_dir(args.output_dir, args.run_id, create=False)
        findings_path = out_dir / "findings.json"
        if not findings_path.is_file():
            print(f"错误: 找不到 {findings_path}，请先运行 scan", file=sys.stderr)
            return 2
        report = ReportData.load(findings_path)
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        repo_override = Path(args.repo) if args.repo else None
        report, n_verdicts, n_added = merge_llm_results(report, payload, repo_path=repo_override)
        report.save(findings_path)
        html_path = out_dir / "report.html"
        write_html_report(report, html_path)
        print(f"已合并 LLM 复核: 仲裁={n_verdicts}, 新增={n_added}, 门禁={report.meta.gate_status}")
        print(f"OUT_DIR: {out_dir}")
        print(f"JSON: {findings_path}")
        print(f"HTML: {html_path}")
        return 1 if report.meta.gate_status == "BLOCKED" else 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


def _cmd_render(args: argparse.Namespace) -> int:
    try:
        out_dir = resolve_output_dir(args.output_dir, args.run_id, create=False)
        findings_path = out_dir / "findings.json"
        report = ReportData.load(findings_path)
        html_path = out_dir / "report.html"
        write_html_report(report, html_path)
        print(f"OUT_DIR: {out_dir}")
        print(f"JSON: {findings_path}")
        print(f"HTML: {html_path}")
        return 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="slr.py", description="Java 敏感日志审查引擎 (SLR v2)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="运行确定性扫描并生成 findings.json 与 report.html")
    p_scan.add_argument("-r", "--repo", default=".", help="Git 仓库路径（默认当前目录）")
    p_scan.add_argument("-b", "--branch", default=None, help="对比基准分支（默认自动探测 origin/HEAD、main、master）")
    p_scan.add_argument("--full-scan", action="store_true", help="全量扫描所有 Java 文件")
    p_scan.add_argument(
        "-o", "--output-dir", default=None,
        help="产物输出目录（默认 <当前工作空间>/docs/agentspace/sensitive-log-review）",
    )
    p_scan.add_argument("--run-id", default=None, help="CI 并行运行隔离子目录")
    p_scan.add_argument("--fail-on", default="P0,P1", help="触发门禁拦截的严重级别（P0/P1/P2，逗号分隔；空串关闭）")
    p_scan.add_argument("--strict", action="store_true", help="存在任何失败或被跳过的检查记录（failures 非空）时以退出码 2 结束")
    p_scan.add_argument("--skip-comments", action="store_true", help="跳过 Checkstyle POJO 注释检查")
    p_scan.add_argument("--include-tests", action="store_true", help="将 src/test/ 下的测试代码纳入日志扫描")
    p_scan.add_argument("--config", default=None, help="项目级覆盖配置 JSON 路径（默认自动读取 <repo>/.slr.json）")
    p_scan.set_defaults(func=_cmd_scan)

    p_exp = sub.add_parser("review-export", help="导出待 LLM 复核的紧凑数据包")
    p_exp.add_argument("-o", "--output-dir", default=None)
    p_exp.add_argument("--run-id", default=None)
    p_exp.set_defaults(func=_cmd_review_export)

    p_merge = sub.add_parser("merge-llm", help="合并 LLM 复核结果并重渲染报告")
    p_merge.add_argument("--input", required=True, help="LLM 输出的 JSON 文件路径")
    p_merge.add_argument("-r", "--repo", default=None, help="Git 仓库路径（用于为 LLM 新增发现填充代码上下文）")
    p_merge.add_argument("-o", "--output-dir", default=None)
    p_merge.add_argument("--run-id", default=None)
    p_merge.set_defaults(func=_cmd_merge_llm)

    p_ren = sub.add_parser("render", help="从 findings.json 重新渲染 report.html")
    p_ren.add_argument("-o", "--output-dir", default=None)
    p_ren.add_argument("--run-id", default=None)
    p_ren.set_defaults(func=_cmd_render)

    p_doc = sub.add_parser("doctor", help="检查运行环境与依赖完整性")
    p_doc.add_argument("-r", "--repo", default=".")
    p_doc.set_defaults(func=lambda a: run_doctor(Path(a.repo)))

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # PYTHONIOENCODING=ascii / C locale 的 CI：提示里的中文不能把进程打成回溯 + 退出码 1（会被当成门禁 BLOCKED）
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
