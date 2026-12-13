"""规范条例审查汇总（rules-brief.md）、骨架 TODO/桩提取与公共契约快照。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .common import (
    atomic_write_text,
    git_added_lines,
    odd_breaks,
    read_json,
    read_raw,
)

_HOST_LINT_PATS = (
    "checkstyle*.xml",
    "pmd-rules*.xml",
    ".eslintrc*",
    "eslint.config.*",
    "detekt*.yml",
    ".editorconfig",
    "pyproject.toml",
)
_SKIP_DIRS = {"node_modules", "target", "build", "dist", ".git", "agentspace", "knowledge", "__pycache__"}

_TODO_COMMENT_RE = re.compile(r"//\s*TODO\b[:：\s]*(.*)")
# 支持跨多行书写的骨架桩 throw new UnsupportedOperationException(\n "TODO..."\n)
_STUB_THROW_RE = re.compile(
    r'throw\s+new\s+(?:UnsupportedOperationException|Error)\s*\(\s*["\']TODO[^"\']*["\']\s*\)',
    re.DOTALL,
)

# 公共契约签名抽取（顶层 public Java 方法 / export TS 函数 / 顶层 Python def）
_JAVA_PUB_SIG_RE = re.compile(
    r"^\s*public\s+(?:(?:static|final|synchronized|default)\s+)*"
    r"(?:<[^>]+>\s+)?([\w<>\[\], ?]+?)\s+([a-zA-Z_$][\w$]*)\s*\(([^)]*)\)"
)
_TS_EXPORT_SIG_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\s+([a-zA-Z_$][\w$]*)\s*(?:<[^>]+>)?\s*\(([^)]*)\)|"
    r"const\s+([a-zA-Z_$][\w$]*)\s*=\s*(?:async\s+)?(?:<[^>]+>)?\s*\(([^)]*)\)\s*=>)"
)
_PY_DEF_SIG_RE = re.compile(r"^def\s+([a-zA-Z][a-zA-Z0-9_]*)\s*\(([^)]*)\)")


def scan_host_lint_configs(repo: Path) -> list[str]:
    out: list[str] = []
    base = len(repo.parts)
    for root, dirs, files in os.walk(repo):
        depth = len(Path(root).parts) - base
        dirs[:] = [] if depth >= 3 else sorted(d for d in dirs if d not in _SKIP_DIRS)
        for fn in sorted(files):
            if any(Path(fn).match(p) for p in _HOST_LINT_PATS):
                out.append(Path(root, fn).relative_to(repo).as_posix())
    return out[:20]


def discover_dd_context(repo: Path, design_path: Path, out_dir: Path | None = None) -> dict[str, Any]:
    """尝试从 design-doc-writer 台账与同目录自动发现关联需规文档与规范文档。"""
    found_specs: list[str] = []
    found_standards: list[str] = []
    design_res = design_path.resolve()

    # 1. 同目录 requirements-analysis.md
    sibling = design_res.parent / "requirements-analysis.md"
    if sibling.is_file() and sibling != design_res:
        try:
            found_specs.append(sibling.relative_to(repo.resolve()).as_posix())
        except ValueError:
            found_specs.append(str(sibling))

    # 2. design-doc-writer 特性台账（优先工作空间 docs/agentspace/design-doc-writer/features）
    dd_dirs: list[Path] = []
    if out_dir is not None:
        dd_dirs.append(out_dir.parent / "design-doc-writer" / "features")
    dd_dirs.append(repo / "docs" / "agentspace" / "design-doc-writer" / "features")
    seen_dirs: set[Path] = set()
    for dd_fdir in dd_dirs:
        res_dir = dd_fdir.resolve()
        if res_dir in seen_dirs or not dd_fdir.is_dir():
            continue
        seen_dirs.add(res_dir)
        for p in sorted(dd_fdir.glob("*.json")):
            try:
                data = read_json(p, p.name)
            except Exception:
                continue
            docs = data.get("docs") if isinstance(data, dict) else None
            if not isinstance(docs, dict):
                continue
            dd_design = (docs.get("design") or {}).get("path")
            if not dd_design:
                continue
            if (repo / dd_design).resolve() != design_res:
                continue
            ana = (docs.get("analysis") or {}).get("path")
            if ana and (repo / ana).is_file() and ana not in found_specs:
                found_specs.append(ana)
            kb = data.get("kb") or {}
            for item in kb.get("standards_docs") or []:
                sp = item.get("path") if isinstance(item, dict) else str(item)
                if sp and sp not in found_standards:
                    found_standards.append(sp)
            for item in kb.get("ref_docs") or []:
                rp = item.get("path") if isinstance(item, dict) else str(item)
                if rp and rp not in found_standards:
                    found_standards.append(rp)

    return {"specs": found_specs, "standards": found_standards}


def collect_standards_sources(
    repo: Path,
    design_path: Path,
    sk_rules_file: str | None,
    dd_standards: list[str],
) -> dict[str, Any]:
    host_lints = scan_host_lint_configs(repo)
    notes_file = "knowledge/template/NOTES.md" if (repo / "knowledge/template/NOTES.md").is_file() else None
    agents_docs = [name for name in ("AGENTS.md", "CLAUDE.md") if (repo / name).is_file()]
    return {
        "host_lint_configs": host_lints,
        "standards_docs": sorted(set(dd_standards)),
        "rules_override": sk_rules_file,
        "template_notes": notes_file,
        "repo_guides": agents_docs,
    }


def render_rules_brief(out_dir: Path, slug: str, sources: dict[str, Any], infra_summary: dict[str, Any]) -> Path:
    """落盘规范条例审查清单 rules-brief-<slug>.md（编码前必读）。"""
    lines = [
        f"# 本次实现规范条例清单（{slug}）",
        "",
        "> 由 `im.py init` 自动审查目标库现有代码规则并冻结。编写实现前先对照本清单拆细逻辑、查复用、补关键注释。",
        "",
        "## 1. 目标库既有规则来源（目标库惯例优先于默认基线）",
        "",
        f"- **项目规矩覆盖文件（sk.py rules）**：`{sources.get('rules_override') or '无（沿用默认阿里/Sonar 基线）'}`",
        f"- **宿主 Lint 配置**：{', '.join(f'`{p}`' for p in sources.get('host_lint_configs') or []) or '未发现'}",
        f"- **团队规范与参考文档**：{', '.join(f'`{p}`' for p in sources.get('standards_docs') or []) or '未登记'}",
        f"- **代码模板补注**：`{sources.get('template_notes') or '无'}`",
        f"- **仓库导引文档**：{', '.join(f'`{p}`' for p in sources.get('repo_guides') or []) or '无'}",
        "",
        "## 2. 实现期硬门禁指标（`sk.py rules --profile impl` + `guard` 自动拦截）",
        "",
        "- **体量与拆细**：函数 ≤ 80 行（`SRP-1`）、圈复杂度 ≤ 10（`SRP-2`）、嵌套 ≤ 3 层（`SRP-3`）、参数 ≤ 5 个（`SRP-4`）、文件 ≤ 750 行（`SRP-5`）、方法数 ≤ 35（`SRP-6`）、类扇出 ≤ 20（`SRP-7`）、instanceof 分支 < 3（`OCP-1`）。",
        "- **依赖与架构**：包间无环（`SRP-8`）、分层方向严格（`DIP-1`）、面向接口不依赖 Impl（`DIP-2`）、禁 `System.out`/`System.err`（`BASE-5`）。",
        "- **基础卫生**：阿里命名规范（`BASE-1`）、禁魔法值（`BASE-2`）、禁未使用与 `*` import（`BASE-3`，实现期为硬错）、类与公共方法 Javadoc（`BASE-4`）。",
        "- **反作弊红线**：禁止新增 `@SuppressWarnings`、`CHECKSTYLE:OFF`、`eslint-disable`、`@ts-ignore`、`@ts-expect-error` 与空 `catch` 块；禁止擅改已冻结公共契约签名。",
        "",
        "## 3. 复用与注释准则",
        "",
        f"- **基础设施复用源**：`{infra_summary.get('source')}`（工具类 {infra_summary.get('item_count', 0)} 项，已引入公共库 {infra_summary.get('lib_count', 0)} 个）。",
        "- **先查复用再实现**：日期/字符串/集合/拷贝/校验/加解密/脱敏/锁/缓存/HTTP 封装等确定性高且业务无关的小逻辑，必须先查复用清单；确认无现成则直接写私有小方法，不为单次调用硬造通用框架。",
        "- **关键位置补注释**：状态流转、事务边界、并发/幂等控制、非显然业务规则与边界兜底必须补简洁中文“为什么”注释（不复述代码字面）。",
        "",
    ]
    out = out_dir / f"rules-brief-{slug}.md"
    atomic_write_text(out, "\n".join(lines))
    return out


def normalize_todo_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def extract_todos(
    repo: Path,
    file_entries: list[dict[str, Any]],
    base_ref: str | None = None,
) -> list[dict[str, Any]]:
    """提取目标文件中所有待实现骨架 TODO / 桩（支持多行桩；modify 文件按冻结基线行集扫描）。"""
    todos: list[dict[str, Any]] = []
    idx = 0
    for fe in file_entries:
        rel = fe["path"]
        fp = repo / rel
        if not fp.is_file():
            continue
        raw = read_raw(fp)
        lines = raw.split("\n")
        added = None
        if fe.get("action") == "modify" and not odd_breaks(repo, rel):
            added = git_added_lines(repo, rel, base_ref=base_ref)

        # 先收集全部多行桩位置 [(start_line, end_line, normalized_text)]
        stub_spans: list[tuple[int, int, str]] = []
        for m in _STUB_THROW_RE.finditer(raw):
            ls = raw.count("\n", 0, m.start()) + 1
            le = raw.count("\n", 0, m.end()) + 1
            if added is not None and not any(ln in added for ln in range(ls, le + 1)):
                continue
            stub_spans.append((ls, le, normalize_todo_text(m.group(0))))

        paired_stub_starts: set[int] = set()
        for lineno, line in enumerate(lines, 1):
            if added is not None and lineno not in added:
                continue
            m_todo = _TODO_COMMENT_RE.search(line)
            if m_todo:
                idx += 1
                todo_txt = normalize_todo_text(m_todo.group(1) or line)
                # 关联紧随其后（3 行内）的骨架桩，便于 defer 时整对豁免
                paired_stub = None
                for sls, sle, stxt in stub_spans:
                    if lineno < sls <= lineno + 3:
                        paired_stub = stxt
                        paired_stub_starts.add(sls)
                        break
                todos.append({
                    "id": f"T{idx:03d}",
                    "file": rel,
                    "line": lineno,
                    "kind": "todo",
                    "text": todo_txt,
                    "paired_stub": paired_stub,
                })

        for sls, _, stxt in stub_spans:
            if sls in paired_stub_starts:
                continue
            idx += 1
            todos.append({
                "id": f"T{idx:03d}",
                "file": rel,
                "line": sls,
                "kind": "stub",
                "text": stxt,
                "paired_stub": stxt,
            })
    return todos


def _normalize_sig(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip())


def capture_contract_snapshot(repo: Path, file_entries: list[dict[str, Any]]) -> dict[str, list[str]]:
    """冻结每个目标文件的公共/导出方法签名集合（用于拦截擅改已确认契约）。"""
    snap: dict[str, list[str]] = {}
    for fe in file_entries:
        rel = fe["path"]
        fp = repo / rel
        if not fp.is_file():
            continue
        ext = fp.suffix.lower()
        lines = read_raw(fp).split("\n")
        sigs: list[str] = []
        if ext == ".java":
            for ln in lines:
                m = _JAVA_PUB_SIG_RE.match(ln)
                if m:
                    ret, name, params = m.group(1), m.group(2), m.group(3)
                    if ret in ("class", "interface", "enum", "record"):
                        continue
                    sigs.append(_normalize_sig(f"{ret} {name}({params})"))
        elif ext in (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs"):
            for ln in lines:
                m = _TS_EXPORT_SIG_RE.match(ln)
                if m:
                    name = m.group(1) or m.group(3)
                    params = m.group(2) if m.group(1) else m.group(4)
                    sigs.append(_normalize_sig(f"export {name}({params})"))
        elif ext == ".py":
            for ln in lines:
                m = _PY_DEF_SIG_RE.match(ln)
                if m and not m.group(1).startswith("_"):
                    sigs.append(_normalize_sig(f"def {m.group(1)}({m.group(2)})"))
        if sigs:
            snap[rel] = sorted(set(sigs))
    return snap
