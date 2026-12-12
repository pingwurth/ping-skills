"""CLI 退出码、merge-base diff、纯重命名、.psr.json 覆盖、LLM 闭环、HTML XSS 转义与契约一致性测试。"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

from conftest import SCRIPTS_DIR, SKILL_ROOT, git_run
from psr.config import DEFAULT_RULES_FILE
from psr.models import ReportData

_SPEC = importlib.util.spec_from_file_location("psr_cli_entry", SCRIPTS_DIR / "psr.py")
assert _SPEC is not None and _SPEC.loader is not None
psr_cli = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(psr_cli)


def test_cli_diff_merge_base_rename_and_deleted_api(make_git_repo, tmp_path: Path, capsys):
    base_api = (
        "@RestController\n"
        "@RequestMapping(\"/api/v1/item\")\n"
        "public class ItemController {\n"
        "    @GetMapping(\"/get\")\n"
        "    public String get(Long id) { return \"ok\"; }\n"
        "}\n"
    )
    legacy_bad = (
        "public class LegacySvc {\n"
        "    private UserMapper userMapper;\n"
        "    public void oldBad(List<Long> ids) {\n"
        "        for (Long id : ids) { userMapper.selectById(id); }\n"
        "    }\n"
        "}\n"
    )
    repo = make_git_repo(
        initial_files={
            "src/main/java/com/acme/ItemController.java": base_api,
            "src/main/java/com/acme/LegacySvc.java": legacy_bad,
        }
    )

    # 切特性分支
    git_run(repo, "checkout", "-b", "feat/demo")

    # 主干同时往前推进一个含问题的提交，验证 merge-base 不会误报主干新增问题
    git_run(repo, "checkout", "main")
    (repo / "src/main/java/com/acme/MainOnly.java").write_text(
        "public class MainOnly { String password = \"MainBranchSecret999!\"; }\n",
        encoding="utf-8",
    )
    git_run(repo, "add", ".")
    git_run(repo, "commit", "-m", "main ahead")

    # 回到 feat/demo：纯重命名 LegacySvc（无内容改动），删除 ItemController
    git_run(repo, "checkout", "feat/demo")
    git_run(repo, "mv", "src/main/java/com/acme/LegacySvc.java", "src/main/java/com/acme/LegacySvcMoved.java")
    (repo / "src/main/java/com/acme/ItemController.java").unlink()

    out_dir = tmp_path / "out"
    rc = psr_cli.main(["scan", "-r", str(repo), "-o", str(out_dir), "--run-id", "r1"])
    out = capsys.readouterr().out
    assert rc == 1  # 删除对外 Controller 触发 P1 阻断
    assert f"OUT_DIR: {(out_dir / 'r1').resolve()}" in out
    assert (out_dir / "r1" / "findings.json").is_file()
    assert (out_dir / "r1" / "report.html").is_file()

    report = ReportData.load(out_dir / "r1" / "findings.json")
    rules = [(f.rule_id, f.file) for f in report.findings]
    assert ("CHG_BREAKING_API", "src/main/java/com/acme/ItemController.java") in rules
    # 纯重命名的存量 N+1 与主干新增的密钥均不应被本分支报出
    assert not any(f.file.endswith("LegacySvcMoved.java") for f in report.findings)
    assert not any(f.file.endswith("MainOnly.java") for f in report.findings)


def test_cli_review_export_and_merge_llm_flips_gate_and_escapes_html(make_git_repo, tmp_path: Path, capsys):
    repo = make_git_repo()
    git_run(repo, "checkout", "-b", "feat/p2")
    # 仅引入一条 P2 启发式（重复调用）且含潜在 XSS 注释字符
    svc = (
        "package com.acme;\n"
        "public class CouponService {\n"
        "    private CouponMapper couponMapper;\n"
        "    public void apply(Long cid) {\n"
        "        // <!-- <script>alert(1)</script> -->\n"
        "        couponMapper.selectById(cid);\n"
        "        couponMapper.selectById(cid);\n"
        "    }\n"
        "}\n"
    )
    target = repo / "src/main/java/com/acme/CouponService.java"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(svc, encoding="utf-8")

    out_dir = tmp_path / "psr-out"
    rc_scan = psr_cli.main(["scan", "-r", str(repo), "-o", str(out_dir)])
    assert rc_scan == 0  # 默认 P2 不阻断 CI（WARN）

    rc_exp = psr_cli.main(["review-export", "-o", str(out_dir)])
    assert rc_exp == 0
    bundle = json.loads((out_dir / "llm-review-input.json").read_text(encoding="utf-8"))
    assert bundle["adjudicate_total"] == 1
    fid = bundle["adjudicate_candidates"][0]["id"]

    # LLM 仲裁将 P2 重复查询升级为 P1 + 新增一条语义发现 + 塞入畸形与越界条目检验容错
    llm_input = out_dir / "llm-result.json"
    llm_input.write_text(
        json.dumps(
            {
                "verdicts": [
                    {"id": fid, "verdict": "confirmed", "severity": "P1", "reason": "热点接口双倍查库"},
                    {"id": "PSR-UNKNOWN", "verdict": "false_positive", "reason": "忽略未知ID"},
                ],
                "new_findings": [
                    {
                        "category": "security",
                        "rule_id": "LLM_IDOR",
                        "severity": "P1",
                        "file": "src/main/java/com/acme/CouponService.java",
                        "line": "5-6",
                        "symbol": "apply",
                        "reason": "未校验优惠券归属当前用户",
                        "fix_suggestion": "校验 coupon.userId == loginUserId",
                    },
                    {
                        "category": "security",
                        "severity": "P0",
                        "file": "../../etc/passwd",
                        "line": 1,
                        "symbol": "escape",
                        "reason": "路径穿越应被丢弃",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc_merge = psr_cli.main(["merge-llm", "--input", str(llm_input), "-o", str(out_dir)])
    assert rc_merge == 1  # 合并升级后门禁变为 BLOCKED

    merged = ReportData.load(out_dir / "findings.json")
    assert merged.meta.llm_merged is True
    assert merged.meta.gate_status == "BLOCKED"
    assert len(merged.findings) == 2
    llm_added = [f for f in merged.findings if f.source == "llm"][0]
    assert llm_added.line == 5 and llm_added.end_line == 6
    assert len(llm_added.snippet) > 0  # 自动回填源码上下文

    # HTML 内联 JSON 绝不能裸出 </script> 或 <!--
    html = (out_dir / "report.html").read_text(encoding="utf-8")
    script_body = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    assert "</script>" not in script_body
    assert "<!--" not in script_body


def test_cli_project_config_overrides_and_error_exit_codes(make_git_repo, tmp_path: Path):
    # 1. 无 main/master 分支时绝不静默回退 HEAD~1，直接退出 2
    repo_dev = make_git_repo(name="dev-only", branch="develop")
    assert psr_cli.main(["scan", "-r", str(repo_dev), "-o", str(tmp_path / "o1")]) == 2

    # 2. 非法 --fail-on 退出 2
    repo = make_git_repo(name="cfg-repo")
    assert psr_cli.main(["scan", "-r", str(repo), "--fail-on", "CRITICAL", "-o", str(tmp_path / "o2")]) == 2

    # 3. .psr.json 禁用与升级规则生效
    git_run(repo, "checkout", "-b", "feat/cfg")
    (repo / "src/main/java/App.java").parent.mkdir(parents=True, exist_ok=True)
    (repo / "src/main/java/App.java").write_text(
        "@RestController\npublic class App {\n  @GetMapping(\"/x\")\n  public String x() { return \"ok\"; }\n}\n",
        encoding="utf-8",
    )
    (repo / ".psr.json").write_text(
        json.dumps({"severity_overrides": {"SEC_MISSING_AUTH": "P1"}}),
        encoding="utf-8",
    )
    assert psr_cli.main(["scan", "-r", str(repo), "-o", str(tmp_path / "o3")]) == 1

    (repo / ".psr.json").write_text(json.dumps({"disable_rules": ["SEC_MISSING_AUTH"]}), encoding="utf-8")
    assert psr_cli.main(["scan", "-r", str(repo), "-o", str(tmp_path / "o4")]) == 0

    # 4. 未知规则 ID 退出 2
    (repo / ".psr.json").write_text(json.dumps({"disable_rules": ["NON_EXISTENT_RULE"]}), encoding="utf-8")
    assert psr_cli.main(["scan", "-r", str(repo), "-o", str(tmp_path / "o5")]) == 2

    # 5. 非法 --run-id 退出 2
    (repo / ".psr.json").unlink()
    assert psr_cli.main(["scan", "-r", str(repo), "-o", str(tmp_path / "o6"), "--run-id", "../escape"]) == 2


def test_doctor_and_contract_sync(make_git_repo):
    repo = make_git_repo(name="doc-repo")
    assert psr_cli.main(["doctor", "-r", str(repo)]) == 0

    # 契约测试：default-rules.json 中的所有规则 ID 都在 SKILL.md 中登记，且 SKILL.md 含全部 CLI 子命令
    rules = json.loads(DEFAULT_RULES_FILE.read_text(encoding="utf-8"))["rules"]
    skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for rid in rules:
        assert rid in skill_md, f"SKILL.md 缺少规则说明: {rid}"
    for subcmd in ("scan", "review-export", "merge-llm", "render", "doctor"):
        assert re.search(rf"\b{re.escape(subcmd)}\b", skill_md), f"SKILL.md 缺少子命令说明: {subcmd}"
    assert "假设" not in skill_md
    rubric_md = (SKILL_ROOT / "scripts/rules/review-rubric.md").read_text(encoding="utf-8")
    assert "假设" not in rubric_md
