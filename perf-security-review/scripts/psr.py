#!/usr/bin/env python3
"""性能 / SQL / 安全 / 变更风险专项审查 CLI（PSR v1）。

子命令:
  scan           执行确定性规则扫描，产出 findings.json 与单文件 report.html
  review-export  导出待 LLM 复核的候选与热点数据包（llm-review-input.json）
  merge-llm      合并 LLM 仲裁与语义发现并重算门禁与 HTML 报告
  render         从已有 findings.json 重新渲染 report.html
  doctor         检查 Python / Git / 规则集 / 项目配置环境
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from psr.doctor import run_doctor  # noqa: E402
from psr.engine import run_scan  # noqa: E402
from psr.llm_bridge import export_review_bundle, merge_llm_results  # noqa: E402
from psr.models import VALID_SEVERITIES, ReportData  # noqa: E402
from psr.report import write_html_report  # noqa: E402

_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
DEFAULT_OUTPUT_REL = Path("docs") / "agentspace" / "perf-security-review"


def resolve_output_dir(
    output_dir: str | None,
    run_id: str | None = None,
    *,
    create: bool = False,
) -> Path:
    raw = output_dir or os.environ.get("PSR_OUTPUT_DIR")
    base = Path(raw).expanduser().resolve() if raw else (Path.cwd() / DEFAULT_OUTPUT_REL).resolve()
    if run_id is not None:
        rid = run_id.strip()
        if not rid or rid in (".", "..") or not _SAFE_RUN_ID_RE.match(rid):
            raise ValueError(f"非法的 --run-id: {run_id!r}（仅允许字母/数字/._-）")
        base = base / rid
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
        cfg_override = Path(args.config) if args.config else None
        report = run_scan(
            Path(args.repo),
            branch=args.branch,
            full_scan=args.full_scan,
            fail_on=fail_on,
            include_tests=args.include_tests,
            config_path=cfg_override,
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
        f"[{report.meta.gate_status}] {report.meta.repo} ({report.meta.mode} vs {report.meta.branch}) | "
        f"files={report.meta.scanned_files} | P0={p0} P1={p1} P2={p2} | "
        f"failures={len(report.failures)} | {report.meta.duration_ms}ms"
    )
    print(f"OUT_DIR: {out_dir}")
    print(f"JSON: {findings_path}")
    print(f"HTML: {html_path}")

    if args.strict and report.failures:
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
            f"热点={len(bundle['hotspot_summaries'])}/{bundle['hotspot_total']})"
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
        payload = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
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
        if not findings_path.is_file():
            print(f"错误: 找不到 {findings_path}，请先运行 scan", file=sys.stderr)
            return 2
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


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = Path(args.config) if args.config else None
    return run_doctor(Path(args.repo), cfg)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="psr.py", description="性能 / SQL / 安全 / 变更风险专项审查引擎")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="执行确定性规则扫描并产出 findings.json 与 report.html")
    p_scan.add_argument("-r", "--repo", default=".", help="目标 Git 仓库路径（默认当前目录）")
    p_scan.add_argument("-b", "--branch", default=None, help="对比基准分支/提交（默认自动探测 origin/HEAD、main、master）")
    p_scan.add_argument("--full-scan", action="store_true", help="全量扫描仓库可扫描文件（默认仅扫描 diff 增量）")
    p_scan.add_argument("-o", "--output-dir", default=None, help="产物输出目录（默认 <WORKSPACE>/docs/agentspace/perf-security-review）")
    p_scan.add_argument("--run-id", default=None, help="可选并行隔离运行 ID，输出写入 <output-dir>/<run-id>/")
    p_scan.add_argument("--fail-on", default="P0,P1", help="触发退出码 1 的严重级别列表，逗号分隔（空串表示不阻断，默认 P0,P1）")
    p_scan.add_argument("--strict", action="store_true", help="严格模式：存在解析/读取失败文件时返回退出码 2")
    p_scan.add_argument("--include-tests", action="store_true", help="将测试目录与测试文件纳入扫描（默认排除）")
    p_scan.add_argument("--config", default=None, help="项目级覆盖配置 JSON 路径（默认自动读取 <repo>/.psr.json）")
    p_scan.set_defaults(func=_cmd_scan)

    p_exp = sub.add_parser("review-export", help="导出待 LLM 复核的紧凑数据包")
    p_exp.add_argument("-o", "--output-dir", default=None)
    p_exp.add_argument("--run-id", default=None)
    p_exp.set_defaults(func=_cmd_review_export)

    p_merge = sub.add_parser("merge-llm", help="合并 LLM 复核结果并重渲染报告")
    p_merge.add_argument("--input", required=True, help="LLM 输出的 JSON 文件路径")
    p_merge.add_argument("-r", "--repo", default=None, help="目标仓库路径（用于为 LLM 新增发现填充代码上下文）")
    p_merge.add_argument("-o", "--output-dir", default=None)
    p_merge.add_argument("--run-id", default=None)
    p_merge.set_defaults(func=_cmd_merge_llm)

    p_render = sub.add_parser("render", help="从已有 findings.json 重新渲染 HTML 报告")
    p_render.add_argument("-o", "--output-dir", default=None)
    p_render.add_argument("--run-id", default=None)
    p_render.set_defaults(func=_cmd_render)

    p_doc = sub.add_parser("doctor", help="检查 Python / Git / 规则集 / 项目配置环境")
    p_doc.add_argument("-r", "--repo", default=".")
    p_doc.add_argument("--config", default=None)
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
