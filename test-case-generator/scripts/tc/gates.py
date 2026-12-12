"""test-cases.md 确定性门禁引擎（13 项检查码，check 与 confirm 共用）。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .common import review_body_sha256, sha256_text
from .parser import ParsedDoc, REQUIRED_SECTIONS, TC_ID_RE

GATE_CODES = (
    "fence-unclosed",
    "header-status",
    "section-manifest",
    "review-rounds",
    "placeholder-residue",
    "case-schema",
    "case-deps-dag",
    "smoke-executable",
    "evidence-files",
    "traceability-refs",
    "conflict-resolved",
    "no-secrets-leak",
    "confirmed-drift",
)

VALID_PRIORITIES = {"P0", "P1", "P2"}
VALID_SMOKE = {"是", "否"}
VALID_EXEC_MODES = {"UI", "HTTP", "MANUAL"}
VALID_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
HTTP_ENTRY_RE = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+/\S+$")
UI_ENTRY_RE = re.compile(r"^(?:/\S*|https?://\S+)$")

VALID_CONFLICT_STATUS = {"待仲裁", "以需规为准", "以代码为准", "已知缺陷暂记", "移出范围"}
TRACE_EXCLUSION_RE = re.compile(r"(?:不可测|延后|移出范围|仅文档)")

PLACEHOLDER_RES = [
    ("TODO", re.compile(r"(?<![A-Za-z0-9_])TODO(?![A-Za-z0-9_])")),
    ("TBD", re.compile(r"(?<![A-Za-z0-9_])TBD(?![A-Za-z0-9_])")),
    ("FIXME", re.compile(r"(?<![A-Za-z0-9_])FIXME(?![A-Za-z0-9_])")),
    ("待补充", re.compile(r"待补充")),
    ("待定", re.compile(r"待定(?!义|稿|时)")),
    ("<占位", re.compile(r"<占位")),
    ("<动态", re.compile(r"<动态")),
    ("<特性名>", re.compile(r"<特性名>")),
]

SECRET_RES = [
    ("Bearer Token", re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}")),
    ("API Key", re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9]{16,}")),
    ("Private Key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]
PLAIN_PWD_RE = re.compile(r"(?:密码|password|passwd)\s*[:：=]\s*([^\s,，;；|]+)", re.I)
PWD_INPUT_RE = re.compile(r"(?:密码框输入|输入密码|密码填[写为]?)\s*[`\"'「]?([A-Za-z0-9!@#$%^&*_./-]{4,})[`\"'」]?")
JSON_LINE_PWD_RE = re.compile(r'"(?:password|passwd|pwd|secret|token|accessToken|refreshToken|apiKey)"\s*:\s*"([^"]+)"', re.I)
JSON_SECRET_KEYS = {"password", "passwd", "pwd", "secret", "token", "accesstoken", "refreshtoken", "apikey"}
TEMPLATE_ONLY_RE = re.compile(r"^\{\{[A-Za-z0-9_.-]+\}\}$")
SAFE_PWD_PLACEHOLDER_RE = re.compile(
    r"(?:^\{\{.*\}\}$|^<.*>$|环境变量|env\.json|password_env|SMOKE_|测试环境配置|不入库|由环境变量|为空|错误|非法|超长|过短)",
    re.I,
)

REQUIRED_CASE_FIELDS = (
    "priority",
    "smoke",
    "exec_mode",
    "role",
    "source",
    "entry",
    "steps",
    "expected",
    "cleanup",
)
FIELD_CN = {
    "priority": "优先级",
    "smoke": "冒烟",
    "exec_mode": "执行方式",
    "role": "角色",
    "source": "来源",
    "entry": "入口",
    "steps": "步骤",
    "expected": "预期结果",
    "cleanup": "清理",
}


@dataclass
class GateItem:
    code: str
    level: str  # "FAIL" | "WARN"
    message: str
    line: int | None = None


def _check_header(doc: ParsedDoc, items: list[GateItem]) -> None:
    if doc.unclosed_fence:
        items.append(GateItem("fence-unclosed", "FAIL", "存在未闭合的代码围栏（``` 或 ~~~）"))
    if doc.status not in ("Draft", "Confirmed"):
        items.append(
            GateItem(
                "header-status",
                "FAIL",
                f"头部区缺少合法 `状态: Draft|Confirmed` 行（当前：{doc.status or '缺失'}）",
                doc.status_line or 1,
            )
        )
    if doc.format_version != "1":
        items.append(
            GateItem(
                "header-status",
                "FAIL",
                f"头部区缺少 `格式版本: 1`（当前：{doc.format_version or '缺失'}）",
                1,
            )
        )


def _check_sections(doc: ParsedDoc, items: list[GateItem]) -> None:
    for dup in doc.duplicate_sections:
        if dup in REQUIRED_SECTIONS:
            items.append(GateItem("section-manifest", "FAIL", f"必备章节 `## {dup}` 重复出现，请合并为唯一章节"))
    for name in REQUIRED_SECTIONS:
        sec = doc.sections.get(name)
        if sec is None:
            items.append(GateItem("section-manifest", "FAIL", f"缺少必备章节 `## {name}`"))
            continue
        non_empty = [ln for ln in sec.lines if ln.strip()]
        if not non_empty:
            items.append(GateItem("section-manifest", "FAIL", f"章节 `## {name}` 为空", sec.start_line))


def _check_reviews(doc: ParsedDoc, ledger: dict | None, strict: bool, items: list[GateItem]) -> None:
    lvl = "FAIL" if strict else "WARN"
    reviews = (ledger or {}).get("reviews") or {}
    r1 = reviews.get("round1")
    r2 = reviews.get("round2")
    if not r1:
        items.append(GateItem("review-rounds", lvl, "尚未完成第一轮复核（需规反向追溯），需执行 `tc.py review --round 1`"))
    if not r2:
        items.append(GateItem("review-rounds", lvl, "尚未完成第二轮复核（代码实证与对抗边界），需执行 `tc.py review --round 2`"))
    elif isinstance(r2, dict):
        expected_body_sha = r2.get("body_sha256") or r2.get("doc_sha256")
        cur_body_sha = review_body_sha256(doc.raw_text)
        if not expected_body_sha or expected_body_sha != cur_body_sha:
            items.append(
                GateItem(
                    "review-rounds",
                    lvl,
                    "第二轮复核后文档正文已变更，需重跑 `tc.py review --round 2 --summary \"...\"` 复验当前文本",
                )
            )
    rev_sec = doc.sections.get("复核记录")
    if rev_sec is not None and r1 and r2:
        body = "\n".join(rev_sec.lines)
        if "第一轮" not in body or "第二轮" not in body:
            items.append(
                GateItem(
                    "review-rounds",
                    lvl,
                    "`## 复核记录` 需明确记录「第一轮」与「第二轮」复核结论",
                    rev_sec.start_line,
                )
            )


def _check_placeholders(doc: ParsedDoc, items: list[GateItem]) -> None:
    for idx, (line, in_fence) in enumerate(zip(doc.raw_lines, doc.fence_states), 1):
        if in_fence:
            continue
        for label, pat in PLACEHOLDER_RES:
            if pat.search(line):
                items.append(
                    GateItem("placeholder-residue", "FAIL", f"存在未清理占位符 `{label}`", idx)
                )
                break


def _check_cases_and_smoke(doc: ParsedDoc, items: list[GateItem]) -> None:
    if not doc.cases:
        items.append(GateItem("case-schema", "FAIL", "`## 测试案例清单` 中没有任何 `### TC-NNN: <标题>` 用例"))
        return
    for line_no, heading in doc.bad_case_headings:
        items.append(
            GateItem("case-schema", "FAIL", f"案例标题格式非法：`### {heading}`（须为 `### TC-NNN: <标题>`）", line_no)
        )
    for dup in doc.duplicate_ids:
        items.append(GateItem("case-schema", "FAIL", f"用例编号重复：{dup}"))

    case_map = {c.tc_id: c for c in doc.cases}
    for c in doc.cases:
        for fk in REQUIRED_CASE_FIELDS:
            if not c.fields.get(fk, "").strip():
                items.append(
                    GateItem("case-schema", "FAIL", f"{c.tc_id} 缺少必填字段 `{FIELD_CN[fk]}`", c.line_no)
                )
        prio = c.fields.get("priority", "").strip()
        if prio and prio not in VALID_PRIORITIES:
            items.append(
                GateItem("case-schema", "FAIL", f"{c.tc_id} 优先级非法 `{prio}`（允许 P0/P1/P2）", c.line_no)
            )
        smoke = c.fields.get("smoke", "").strip()
        if smoke and smoke not in VALID_SMOKE:
            items.append(
                GateItem("case-schema", "FAIL", f"{c.tc_id} 冒烟标记非法 `{smoke}`（允许 是/否）", c.line_no)
            )
        mode = c.fields.get("exec_mode", "").strip()
        if mode and mode not in VALID_EXEC_MODES:
            items.append(
                GateItem("case-schema", "FAIL", f"{c.tc_id} 执行方式非法 `{mode}`（允许 UI/HTTP/MANUAL）", c.line_no)
            )

        # 所有用例（含非冒烟）只要写了 smoke-http / smoke-cleanup 围栏，都必须合法，避免 sm.py init 解析崩溃
        if c.http_spec_error:
            items.append(GateItem("smoke-executable", "FAIL", f"{c.tc_id} {c.http_spec_error}", c.line_no))
        elif c.http_spec is not None:
            _validate_http_spec(c.tc_id, c.http_spec, c.line_no, items)
        if c.cleanup_spec_error:
            items.append(GateItem("smoke-executable", "FAIL", f"{c.tc_id} {c.cleanup_spec_error}", c.line_no))
        elif c.cleanup_spec is not None and mode != "HTTP":
            _validate_cleanup_spec(c.tc_id, c.cleanup_spec, c.line_no, items)

        # 冒烟可执行性门禁
        if smoke == "是":
            entry = c.fields.get("entry", "").strip().strip("`")
            if mode == "MANUAL":
                items.append(
                    GateItem("smoke-executable", "FAIL", f"{c.tc_id} 标为冒烟但执行方式为 MANUAL（不可自动化用例禁止纳入冒烟）", c.line_no)
                )
            elif mode == "HTTP":
                if not HTTP_ENTRY_RE.match(entry):
                    items.append(
                        GateItem(
                            "smoke-executable",
                            "FAIL",
                            f"{c.tc_id} HTTP 冒烟入口格式非法 `{entry}`（须为 `METHOD /path`）",
                            c.line_no,
                        )
                    )
                if c.http_spec is None and not c.http_spec_error:
                    items.append(
                        GateItem(
                            "smoke-executable",
                            "FAIL",
                            f"{c.tc_id} 为 HTTP 冒烟用例，必须包含 ` ```smoke-http ` JSON 规约块",
                            c.line_no,
                        )
                    )
                if c.cleanup_spec is not None or c.cleanup_spec_error:
                    items.append(
                        GateItem(
                            "smoke-executable",
                            "FAIL",
                            f"{c.tc_id} 为 HTTP 用例，清理动作须写在 `smoke-http` 的 `cleanup` 字段内，禁止使用顶层 `smoke-cleanup` 围栏",
                            c.line_no,
                        )
                    )
            elif mode == "UI":
                if not UI_ENTRY_RE.match(entry):
                    items.append(
                        GateItem(
                            "smoke-executable",
                            "FAIL",
                            f"{c.tc_id} UI 冒烟入口格式非法 `{entry}`（须以 `/` 或 `http(s)://` 开头）",
                            c.line_no,
                        )
                    )

    # 依赖 DAG 校验
    for c in doc.cases:
        for dep in c.depends_on:
            if dep == c.tc_id:
                items.append(GateItem("case-deps-dag", "FAIL", f"{c.tc_id} 不能依赖自身", c.line_no))
            elif dep not in case_map:
                items.append(GateItem("case-deps-dag", "FAIL", f"{c.tc_id} 依赖不存在的用例 `{dep}`", c.line_no))
            elif c.fields.get("smoke", "").strip() == "是":
                target = case_map[dep]
                if target.fields.get("smoke", "").strip() != "是":
                    items.append(
                        GateItem("case-deps-dag", "FAIL", f"冒烟用例 {c.tc_id} 依赖了非冒烟用例 `{dep}`", c.line_no)
                    )
                if target.fields.get("exec_mode", "").strip() == "MANUAL":
                    items.append(
                        GateItem("case-deps-dag", "FAIL", f"冒烟用例 {c.tc_id} 依赖了 MANUAL 用例 `{dep}`", c.line_no)
                    )

    # 环检测（Kahn / 三色 DFS）
    color: dict[str, int] = {}
    cycle_reported: set[str] = set()

    def dfs(node: str, stack: list[str]) -> None:
        color[node] = 1
        for dep in case_map[node].depends_on:
            if dep not in case_map or dep == node:
                continue
            st = color.get(dep, 0)
            if st == 1:
                cycle = " -> ".join(stack[stack.index(dep) :] + [dep])
                if cycle not in cycle_reported:
                    cycle_reported.add(cycle)
                    items.append(
                        GateItem("case-deps-dag", "FAIL", f"用例依赖成环：{cycle}", case_map[node].line_no)
                    )
            elif st == 0:
                dfs(dep, stack + [dep])
        color[node] = 2

    for cid in case_map:
        if color.get(cid, 0) == 0:
            dfs(cid, [cid])


def _validate_cleanup_spec(tc_id: str, spec: dict, line_no: int, items: list[GateItem]) -> None:
    method = str(spec.get("method", "")).upper()
    path = str(spec.get("path", ""))
    if method not in VALID_HTTP_METHODS or not path.startswith("/"):
        items.append(
            GateItem(
                "smoke-executable",
                "FAIL",
                f"{tc_id} cleanup 规约需含合法 `method`（如 DELETE）和以 `/` 开头的 `path`",
                line_no,
            )
        )
    _validate_kv_dict(tc_id, "cleanup.headers", spec.get("headers"), line_no, items)
    if "role" in spec and spec["role"] is not None and not isinstance(spec["role"], str):
        items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} cleanup.role 必须是字符串", line_no))


def _validate_kv_dict(tc_id: str, field_name: str, val: object, line_no: int, items: list[GateItem]) -> None:
    if val is None:
        return
    if not isinstance(val, dict):
        items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} smoke-http.{field_name} 必须是键值对象（dict）", line_no))
        return
    for k, v in val.items():
        if not isinstance(k, str) or isinstance(v, (dict, list)):
            items.append(
                GateItem(
                    "smoke-executable",
                    "FAIL",
                    f"{tc_id} smoke-http.{field_name} 的键须为字符串且值须为标量（键 `{k}` 非法）",
                    line_no,
                )
            )


def _validate_http_spec(tc_id: str, spec: dict, line_no: int, items: list[GateItem]) -> None:
    _validate_kv_dict(tc_id, "query", spec.get("query"), line_no, items)
    _validate_kv_dict(tc_id, "headers", spec.get("headers"), line_no, items)
    if "expect" in spec and spec["expect"] is not None:
        if not isinstance(spec["expect"], dict):
            items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} smoke-http.expect 必须是对象", line_no))
        else:
            exp = spec["expect"]
            hs = exp.get("http_status")
            if hs is not None:
                ok_int = isinstance(hs, int) and not isinstance(hs, bool)
                ok_list = isinstance(hs, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in hs)
                if not (ok_int or ok_list):
                    items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} smoke-http.expect.http_status 须为整数或整数数组", line_no))
            if "json_equals" in exp and exp["json_equals"] is not None and not isinstance(exp["json_equals"], dict):
                items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} smoke-http.expect.json_equals 必须是对象", line_no))
    if "extract" in spec and spec["extract"] is not None:
        if not isinstance(spec["extract"], dict):
            items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} smoke-http.extract 必须是对象", line_no))
    if "cleanup" in spec and spec["cleanup"] is not None:
        if not isinstance(spec["cleanup"], dict):
            items.append(GateItem("smoke-executable", "FAIL", f"{tc_id} smoke-http.cleanup 必须是对象", line_no))
        else:
            _validate_cleanup_spec(tc_id, spec["cleanup"], line_no, items)


def _check_evidence_files(doc: ParsedDoc, repo: Path, items: list[GateItem]) -> None:
    repo_res = repo.resolve()
    for c in doc.cases:
        if not c.code_refs:
            src = c.fields.get("source", "")
            if c.fields.get("exec_mode", "").strip() != "MANUAL" and "未实现" not in src:
                items.append(
                    GateItem("evidence-files", "WARN", f"{c.tc_id} `来源` 未引用具体代码文件（`path:line`）", c.line_no)
                )
            continue
        for ref in c.code_refs:
            target = (repo_res / ref).resolve()
            try:
                target.relative_to(repo_res)
            except ValueError:
                items.append(
                    GateItem("evidence-files", "FAIL", f"{c.tc_id} 引用的代码路径越出仓库：`{ref}`", c.line_no)
                )
                continue
            if not target.exists():
                items.append(
                    GateItem("evidence-files", "FAIL", f"{c.tc_id} 引用的代码文件不存在：`{ref}`", c.line_no)
                )


def _check_traceability(doc: ParsedDoc, items: list[GateItem]) -> None:
    sec = doc.sections.get("需求条款追溯矩阵")
    if sec is None:
        return
    if doc.trace_missing_cols:
        items.append(
            GateItem("traceability-refs", "FAIL", "`## 需求条款追溯矩阵` 表格缺少 `条款ID` / `对应案例ID` 列", sec.start_line)
        )
        return
    if not doc.trace_has_table or not doc.trace_rows:
        items.append(
            GateItem("traceability-refs", "FAIL", "`## 需求条款追溯矩阵` 必须包含至少一行追溯表记录", sec.start_line)
        )
        return
    case_ids = {c.tc_id for c in doc.cases}
    referenced: set[str] = set()
    for row in doc.trace_rows:
        clause = row.cells.get("条款ID", "").strip()
        mapped = row.cells.get("对应案例ID", "")
        note = row.cells.get("覆盖说明", "")
        ids = TC_ID_RE.findall(mapped)
        if not ids:
            if not TRACE_EXCLUSION_RE.search(f"{mapped} {note}"):
                items.append(
                    GateItem(
                        "traceability-refs",
                        "FAIL",
                        f"需求条款 `{clause or '(空)'}` 未映射到任何 TC-NNN，且未标注 不可测/延后/移出范围",
                        row.line_no,
                    )
                )
        for cid in ids:
            referenced.add(cid)
            if cid not in case_ids:
                items.append(
                    GateItem(
                        "traceability-refs",
                        "FAIL",
                        f"追溯矩阵引用了不存在的用例 `{cid}`",
                        row.line_no,
                    )
                )
    for c in doc.cases:
        if c.tc_id not in referenced:
            items.append(
                GateItem(
                    "traceability-refs",
                    "WARN",
                    f"用例 {c.tc_id} 未出现在 `## 需求条款追溯矩阵` 中（若为代码隐含分支请补充追溯行）",
                    c.line_no,
                )
            )


def _check_conflicts(doc: ParsedDoc, strict: bool, items: list[GateItem]) -> None:
    sec = doc.sections.get("需规与代码偏差仲裁")
    if sec is None:
        return
    if doc.conflict_missing_status_col:
        items.append(
            GateItem("conflict-resolved", "FAIL", "`## 需规与代码偏差仲裁` 中的表格缺少 `裁决状态` 列", sec.start_line)
        )
        return
    if not doc.conflict_has_table:
        body = "\n".join(ln.strip() for ln in sec.lines if ln.strip())
        if "无偏差" not in body and body != "无":
            items.append(
                GateItem(
                    "conflict-resolved",
                    "FAIL",
                    "`## 需规与代码偏差仲裁` 既无仲裁表格也未明确声明「无偏差」",
                    sec.start_line,
                )
            )
        return
    pending_lvl = "FAIL" if strict else "WARN"
    for row in doc.conflicts:
        cid = row.cells.get("编号", "").strip() or "(未编号)"
        st = row.cells.get("裁决状态", "").strip()
        decision = row.cells.get("最终口径", "").strip()
        if st not in VALID_CONFLICT_STATUS:
            items.append(
                GateItem(
                    "conflict-resolved",
                    "FAIL",
                    f"偏差 {cid} 裁决状态非法 `{st}`（允许：{', '.join(sorted(VALID_CONFLICT_STATUS))}）",
                    row.line_no,
                )
            )
        elif st == "待仲裁":
            items.append(
                GateItem(
                    "conflict-resolved",
                    pending_lvl,
                    f"偏差 {cid} 仍为 `待仲裁`（人工确认前必须完成裁决）",
                    row.line_no,
                )
            )
        elif not decision or decision in ("-", "待定"):
            items.append(
                GateItem(
                    "conflict-resolved",
                    pending_lvl,
                    f"偏差 {cid} 已标 `{st}` 但缺少 `最终口径` 说明",
                    row.line_no,
                )
            )


def _scan_json_secrets(obj: object, tc_id: str, block_name: str, line_no: int, items: list[GateItem]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            norm_k = re.sub(r"[^a-z0-9]", "", str(k).lower())
            if norm_k in JSON_SECRET_KEYS and isinstance(v, str) and v.strip():
                sv = v.strip()
                if not TEMPLATE_ONLY_RE.match(sv) and not SAFE_PWD_PLACEHOLDER_RE.search(sv):
                    items.append(
                        GateItem(
                            "no-secrets-leak",
                            "FAIL",
                            f"{tc_id} 的 {block_name} 中 `{k}` 字段疑似写死明文凭据，请改用 `{{{{VAR}}}}` 模板占位",
                            line_no,
                        )
                    )
            else:
                _scan_json_secrets(v, tc_id, block_name, line_no, items)
    elif isinstance(obj, list):
        for x in obj:
            _scan_json_secrets(x, tc_id, block_name, line_no, items)


def _check_secrets(doc: ParsedDoc, items: list[GateItem]) -> None:
    for idx, (line, in_fence) in enumerate(zip(doc.raw_lines, doc.fence_states), 1):
        hit = False
        for label, pat in SECRET_RES:
            if pat.search(line):
                items.append(
                    GateItem("no-secrets-leak", "FAIL", f"文档疑似包含真实密钥/令牌（{label}），请改为环境变量占位", idx)
                )
                hit = True
                break
        if hit:
            continue
        if in_fence:
            jm = JSON_LINE_PWD_RE.search(line)
            if jm:
                val = jm.group(1).strip()
                if val and not TEMPLATE_ONLY_RE.match(val) and not SAFE_PWD_PLACEHOLDER_RE.search(val):
                    items.append(
                        GateItem(
                            "no-secrets-leak",
                            "FAIL",
                            "代码块内疑似写死明文凭据，请改为 `{{VAR}}` 或环境变量占位",
                            idx,
                        )
                    )
                    continue
        m = PLAIN_PWD_RE.search(line)
        if m:
            val = m.group(1).strip("`\"'*,}")
            if val and not SAFE_PWD_PLACEHOLDER_RE.search(val):
                items.append(
                    GateItem(
                        "no-secrets-leak",
                        "FAIL",
                        "文档疑似写死明文密码，请改为逻辑角色名或 `{{VAR}}` / 环境变量引用",
                        idx,
                    )
                )
                continue
        m2 = PWD_INPUT_RE.search(line)
        if m2:
            val = m2.group(1).strip("`\"'*")
            if val and not SAFE_PWD_PLACEHOLDER_RE.search(val):
                items.append(
                    GateItem(
                        "no-secrets-leak",
                        "FAIL",
                        "测试步骤疑似写死明文密码，请改为逻辑角色/环境变量引用",
                        idx,
                    )
                )
    for c in doc.cases:
        if isinstance(c.http_spec, dict):
            _scan_json_secrets(c.http_spec, c.tc_id, "smoke-http", c.line_no, items)
        if isinstance(c.cleanup_spec, dict):
            _scan_json_secrets(c.cleanup_spec, c.tc_id, "smoke-cleanup", c.line_no, items)


def _check_confirmed_drift(doc: ParsedDoc, ledger: dict | None, items: list[GateItem]) -> None:
    if not ledger or not ledger.get("confirmed"):
        return
    expected_sha = ledger["confirmed"].get("sha256")
    if not expected_sha:
        return
    actual_sha = sha256_text(doc.raw_text)
    if actual_sha != expected_sha:
        items.append(
            GateItem(
                "confirmed-drift",
                "FAIL",
                "已确认文档的正文指纹与台账不一致（疑似绕过 reopen 直接编辑），请先执行 `tc.py reopen --reason`",
            )
        )


def run_gates(
    doc: ParsedDoc,
    repo: Path,
    ledger: dict | None = None,
    strict: bool = False,
) -> list[GateItem]:
    """执行全部 13 项确定性门禁，返回 FAIL/WARN 列表。"""
    items: list[GateItem] = []
    _check_header(doc, items)
    _check_sections(doc, items)
    _check_reviews(doc, ledger, strict, items)
    _check_placeholders(doc, items)
    _check_cases_and_smoke(doc, items)
    _check_evidence_files(doc, repo, items)
    _check_traceability(doc, items)
    _check_conflicts(doc, strict, items)
    _check_secrets(doc, items)
    _check_confirmed_drift(doc, ledger, items)
    return items
