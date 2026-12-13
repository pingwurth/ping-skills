"""门禁正例（references/example.md）与 13 项变异矩阵测试。"""
from __future__ import annotations

from pathlib import Path
import pytest

from tc.common import review_body_sha256, sha256_text
from tc.gates import GATE_CODES, run_gates
from tc.parser import parse_cases_doc

SKILL_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_MD = SKILL_ROOT / "references" / "example.md"


def _make_repo(tmp_path: Path) -> Path:
    (tmp_path / "backend").mkdir(parents=True)
    (tmp_path / "backend" / "role_controller.py").write_text("# role controller\n", encoding="utf-8")
    (tmp_path / "frontend" / "src" / "views" / "role").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "views" / "role" / "index.vue").write_text("<template/>\n", encoding="utf-8")
    return tmp_path


def _full_ledger(text: str | None = None, sha: str | None = None) -> dict:
    body_sha = review_body_sha256(text) if text is not None else review_body_sha256(EXAMPLE_MD.read_text(encoding="utf-8"))
    return {
        "reviews": {
            "round1": {"at": "2026-12-12T10:00:00", "summary": "r1", "body_sha256": body_sha},
            "round2": {"at": "2026-12-12T10:05:00", "summary": "r2", "body_sha256": body_sha},
        },
        "confirmed": {"sha256": sha} if sha else None,
    }


def test_example_doc_passes_all_gates_strict(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8")
    doc = parse_cases_doc(text)
    items = run_gates(doc, repo, ledger=_full_ledger(text), strict=True)
    assert items == [], f"example.md 不应有任何 FAIL/WARN：{items}"
    assert len(doc.cases) == 6
    assert sum(1 for c in doc.cases if c.fields["smoke"] == "是") == 4


def _fail_codes(text: str, repo: Path, ledger: dict | None = None, strict: bool = True) -> set[str]:
    doc = parse_cases_doc(text)
    items = run_gates(doc, repo, ledger=ledger if ledger is not None else _full_ledger(text), strict=strict)
    return {i.code for i in items if i.level == "FAIL"}


def test_mutation_fence_unclosed(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8") + "\n```json\n{\"a\": 1}\n"
    assert "fence-unclosed" in _fail_codes(text, repo)


def test_mutation_header_status_and_version(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("状态: Draft", "状态: 草稿")
    assert "header-status" in _fail_codes(text, repo)

    text2 = EXAMPLE_MD.read_text(encoding="utf-8").replace("格式版本: 1\n", "")
    assert "header-status" in _fail_codes(text2, repo)


def test_mutation_missing_section(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("## 复核记录", "## 备注")
    assert "section-manifest" in _fail_codes(text, repo)


def test_mutation_missing_review_rounds(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8")
    ledger = {"reviews": {"round1": {"summary": "r1"}, "round2": None}}
    assert "review-rounds" in _fail_codes(text, repo, ledger=ledger, strict=True)
    # 非 strict 模式下为 WARN 而非 FAIL
    assert "review-rounds" not in _fail_codes(text, repo, ledger=ledger, strict=False)


def test_mutation_placeholder_residue(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("分页", "TODO").replace("二期需求", "待补充")
    assert "placeholder-residue" in _fail_codes(text, repo)


def test_mutation_case_schema_duplicate_and_bad_enum(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("### TC-003:", "### TC-002:")
    assert "case-schema" in _fail_codes(text, repo)

    text2 = EXAMPLE_MD.read_text(encoding="utf-8").replace("- **优先级**: P0", "- **优先级**: P9", 1)
    assert "case-schema" in _fail_codes(text2, repo)


def test_mutation_deps_cycle_and_smoke_depends_non_smoke(tmp_path: Path):
    repo = _make_repo(tmp_path)
    # TC-002 -> TC-003 -> TC-002 成环
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace(
        "### TC-002: 接口创建角色并校验响应结构\n- **优先级**: P0\n- **冒烟**: 是\n- **执行方式**: HTTP\n- **角色**: admin\n- **来源**: 需规#R02 | 代码:`backend/role_controller.py:22`\n- **前置条件**: `admin` 已通过自动登录拿到有效 token\n- **依赖**: 无",
        "### TC-002: 接口创建角色并校验响应结构\n- **优先级**: P0\n- **冒烟**: 是\n- **执行方式**: HTTP\n- **角色**: admin\n- **来源**: 需规#R02 | 代码:`backend/role_controller.py:22`\n- **前置条件**: `admin` 已通过自动登录拿到有效 token\n- **依赖**: TC-003",
    )
    assert "case-deps-dag" in _fail_codes(text, repo)

    # 冒烟用例依赖 MANUAL 非冒烟用例 TC-006
    text2 = EXAMPLE_MD.read_text(encoding="utf-8").replace("- **依赖**: TC-002", "- **依赖**: TC-006")
    assert "case-deps-dag" in _fail_codes(text2, repo)


def test_mutation_smoke_manual_and_missing_http_spec(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace(
        "- **优先级**: P2\n- **冒烟**: 否\n- **执行方式**: MANUAL",
        "- **优先级**: P2\n- **冒烟**: 是\n- **执行方式**: MANUAL",
    )
    assert "smoke-executable" in _fail_codes(text, repo)

    # 删除 smoke-http 块
    text2 = EXAMPLE_MD.read_text(encoding="utf-8").replace("```smoke-http", "```json")
    assert "smoke-executable" in _fail_codes(text2, repo)


def test_mutation_missing_evidence_file(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("backend/role_controller.py:22", "backend/ghost_file.py:22")
    assert "evidence-files" in _fail_codes(text, repo)


def test_mutation_traceability_dangling_and_uncovered(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("| R01 | 管理员可通过页面新增角色并在列表可见 | TC-001 |", "| R01 | 管理员可通过页面新增角色并在列表可见 | TC-999 |")
    assert "traceability-refs" in _fail_codes(text, repo)

    text2 = EXAMPLE_MD.read_text(encoding="utf-8").replace("| R01 | 管理员可通过页面新增角色并在列表可见 | TC-001 | UI 冒烟主流程，含网络业务码与控制台断言 |", "| R01 | 管理员可通过页面新增角色并在列表可见 | - | 稍后看 |")
    assert "traceability-refs" in _fail_codes(text2, repo)


def test_mutation_unresolved_conflict(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("| 以需规为准 | 保持 30 字符上限口径", "| 待仲裁 | -")
    assert "conflict-resolved" in _fail_codes(text, repo, strict=True)
    assert "conflict-resolved" not in _fail_codes(text, repo, strict=False)


def test_mutation_secrets_leak(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8") + "\nAuthorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig\n"
    assert "no-secrets-leak" in _fail_codes(text, repo)

    text2 = EXAMPLE_MD.read_text(encoding="utf-8").replace(
        "严禁明文密码入库。",
        "admin 密码: SuperSecret123!",
    )
    assert "no-secrets-leak" in _fail_codes(text2, repo)


def test_mutation_confirmed_drift(tmp_path: Path):
    repo = _make_repo(tmp_path)
    text = EXAMPLE_MD.read_text(encoding="utf-8").replace("状态: Draft", "状态: Confirmed")
    ledger = _full_ledger(text, sha=sha256_text(text))
    assert "confirmed-drift" not in _fail_codes(text, repo, ledger=ledger)
    tampered = text + "\n- 私自追加一行\n"
    assert "confirmed-drift" in _fail_codes(tampered, repo, ledger=ledger)


def test_review_round2_stale_after_edit_fails(tmp_path: Path):
    """#6: 第二轮复核后修改正文必须被 review-rounds 拦截。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")
    ledger = _full_ledger(orig)
    edited = orig.replace("角色新增、查询", "重写了范围与用例")
    assert "review-rounds" in _fail_codes(edited, repo, ledger=ledger, strict=True)


def test_duplicate_h2_section_and_pending_conflict_not_hidden(tmp_path: Path):
    """#7: 重复 H2 章节不得被后者覆盖；待仲裁与重复章节同时检出。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")
    dup = orig.replace(
        "## 需规与代码偏差仲裁\n",
        "## 需规与代码偏差仲裁\n| 编号 | 偏差类型 | 需规表述 | 代码现实 | 建议裁决 | 裁决状态 | 最终口径 |\n"
        "|---|---|---|---|---|---|---|\n"
        "| D99 | 需规与代码冲突 | A | B | 以需规为准 | 待仲裁 | - |\n\n"
        "## 需规与代码偏差仲裁\n",
        1,
    )
    codes = _fail_codes(dup, repo)
    assert "section-manifest" in codes
    assert "conflict-resolved" in codes


def test_multi_table_in_traceability_and_glossary_before_conflict(tmp_path: Path):
    """#8: 同章多张表全扫描；仲裁表前的说明表不遮蔽真实仲裁表。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")
    # 追溯矩阵拆两张表，第二张表含未覆盖条款 R99
    split_trace = orig.replace(
        "## 环境与前置约定",
        "\n### 二期追溯表\n| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |\n|---|---|---|---|\n| R99 | 漏测条款 | - | 稍后补 |\n\n## 环境与前置约定",
    )
    assert "traceability-refs" in _fail_codes(split_trace, repo)

    # 仲裁表前放一张术语表，同时仲裁表里有待仲裁项
    with_glossary = orig.replace(
        "## 需规与代码偏差仲裁\n",
        "## 需规与代码偏差仲裁\n| 术语 | 含义 |\n|---|---|\n| 角色 | 权限集合 |\n\n",
    ).replace("| 以需规为准 | 保持 30 字符上限口径", "| 待仲裁 | -")
    assert "conflict-resolved" in _fail_codes(with_glossary, repo, strict=True)


def test_unknown_bullet_does_not_corrupt_entry_and_step_fence_preserved(tmp_path: Path):
    """#9 & #30: 未知字段 `- **备注**:` 不拼进 entry；步骤里的 ```json 围栏保留在 steps 内。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")
    modified = orig.replace(
        "- **入口**: `POST /api/roles`\n- **步骤**:\n  1. 以 `admin` 身份调用 `POST /api/roles`，提交带 `{{SMOKE_PREFIX}}` 前缀的新角色",
        "- **入口**: `POST /api/roles`\n- **备注**: 仅用于接口冒烟\n- **步骤**:\n  1. 以 `admin` 身份调用 `POST /api/roles`，提交带 `{{SMOKE_PREFIX}}` 前缀的新角色\n```json\n{\"demo\": 1}\n```",
        1,
    )
    doc = parse_cases_doc(modified)
    tc2 = next(c for c in doc.cases if c.tc_id == "TC-002")
    assert tc2.fields["entry"] == "`POST /api/roles`"
    assert '{"demo": 1}' in tc2.fields["steps"]
    assert _fail_codes(modified, repo) == set()


def test_http_spec_query_headers_validation_and_top_level_cleanup_rejected(tmp_path: Path):
    """#5 & #29: smoke-http 的 query/headers 须为标量键值对象；HTTP 禁挂顶层 smoke-cleanup。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")
    bad_hdr = orig.replace('"body": {', '"headers": ["X-Trace: 1"],\n  "body": {', 1)
    assert "smoke-executable" in _fail_codes(bad_hdr, repo)

    bad_q = orig.replace('"body": {', '"query": [{"k": "v"}],\n  "body": {', 1)
    assert "smoke-executable" in _fail_codes(bad_q, repo)

    top_clean = orig.replace(
        "- **清理**: `DELETE /api/roles/{{role_id}}`",
        '- **清理**: `DELETE /api/roles/{{role_id}}`\n\n```smoke-cleanup\n{"method": "DELETE", "path": "/api/roles/{{role_id}}"}\n```',
    )
    assert "smoke-executable" in _fail_codes(top_clean, repo)


def test_secrets_in_steps_and_smoke_http_and_chinese_tbd(tmp_path: Path):
    """#10 & #20: 步骤/请求体明文密码全文档检出；中文前接「待定」检出且不误伤「等待定时」。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")
    step_pwd = orig.replace("刷新列表，检索", "在密码框输入 Admin@2026! 后刷新列表，检索")
    assert "no-secrets-leak" in _fail_codes(step_pwd, repo)

    json_pwd = orig.replace('"code": "{{SMOKE_PREFIX}}_api_role"', '"code": "{{SMOKE_PREFIX}}_api_role", "password": "PlainPassword99"')
    assert "no-secrets-leak" in _fail_codes(json_pwd, repo)

    tbd_cn = orig.replace("二期需求", "验收标准待定")
    assert "placeholder-residue" in _fail_codes(tbd_cn, repo)

    safe_cn = orig.replace("二期需求", "等待定时任务触发")
    assert "placeholder-residue" not in _fail_codes(safe_cn, repo)


def test_non_smoke_bad_json_and_cleanup_headers_and_fenced_secrets_and_step_bullet(tmp_path: Path):
    """二轮复审 #4, #5, #6, #7: 非冒烟坏 JSON 须拦截、cleanup.headers 须为 dict、围栏与 smoke-cleanup 明文密码须拦截、步骤中顶格非别名 bullet 不截断。"""
    repo = _make_repo(tmp_path)
    orig = EXAMPLE_MD.read_text(encoding="utf-8")

    # #5: 非冒烟用例 TC-005 含坏 smoke-http JSON -> smoke-executable FAIL
    bad_non_smoke = orig.replace(
        "### TC-005: 禁止删除系统内置超级管理员角色",
        '### TC-005: 禁止删除系统内置超级管理员角色',
    ).replace(
        "  1. 以 `admin` 身份请求删除内置超级管理员角色 ID=1",
        '  1. 以 `admin` 身份请求删除内置超级管理员角色 ID=1\n\n```smoke-http\n{"broken": \n```',
    )
    assert "smoke-executable" in _fail_codes(bad_non_smoke, repo)

    # #4: smoke-cleanup 的 headers 写成数组 -> smoke-executable FAIL
    bad_clean_hdr = orig.replace(
        '"path": "/api/roles/{{created_id}}"',
        '"path": "/api/roles/{{created_id}}",\n  "headers": ["X-Trace: 1"]',
    )
    assert "smoke-executable" in _fail_codes(bad_clean_hdr, repo)

    # #6: smoke-cleanup body 含明文密码 + 步骤 ```json 含明文密码 -> 均报 no-secrets-leak
    clean_pwd = orig.replace(
        '"path": "/api/roles/{{created_id}}"',
        '"path": "/api/roles/{{created_id}}",\n  "body": {"password": "LivePassword123!"}',
    )
    assert "no-secrets-leak" in _fail_codes(clean_pwd, repo)

    fence_pwd = orig.replace(
        "  3. 刷新列表，检索 `{{SMOKE_PREFIX}}_UI角色`",
        '  3. 刷新列表，检索 `{{SMOKE_PREFIX}}_UI角色`\n```json\n{"password": "StepSecret999!"}\n```',
    )
    assert "no-secrets-leak" in _fail_codes(fence_pwd, repo)

    # #7: 步骤中出现顶格非别名 `- 输入编码：xxx` 及后续步骤不得被截断
    unindented_step = orig.replace(
        "  1. 打开 `/system/role`，点击「新增角色」按钮\n  2. 输入角色名称",
        "  1. 打开 `/system/role`，点击「新增角色」按钮\n- 输入编码：abc 后确认\n  2. 输入角色名称",
    )
    doc = parse_cases_doc(unindented_step)
    tc1 = next(c for c in doc.cases if c.tc_id == "TC-001")
    assert "输入编码：abc 后确认" in tc1.fields["steps"]
    assert "输入角色名称" in tc1.fields["steps"]
    assert "刷新列表" in tc1.fields["steps"]


def test_all_gate_codes_documented():
    assert len(GATE_CODES) == 13
