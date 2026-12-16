"""针对首轮 /code-review max（25 条）及自查缺陷的逐条回归测试。"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from conftest import SCRIPTS_DIR, git_run
from psr.config import build_config
from psr.engine import deduplicate_and_sort, run_scan
from psr.git_diff import _parse_added_lines, is_test_file
from psr.llm_bridge import merge_llm_results
from psr.models import Finding, ReportData, ScanMeta
from psr.parser import parse_java_source
from psr.report import render_html
from psr.scanners.change_scan import scan_java_breaking_api, scan_sql_change_risks
from psr.scanners.perf_scan import scan_java_perf, scan_mybatis_xml_perf
from psr.scanners.security_scan import (
    scan_java_security,
    scan_js_ts_security,
    scan_python_security,
    scan_secrets,
)

_SPEC = importlib.util.spec_from_file_location("psr_cli_review_test", SCRIPTS_DIR / "psr.py")
assert _SPEC is not None and _SPEC.loader is not None
psr_cli = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(psr_cli)


def test_01_production_java_ending_in_it_or_test_not_treated_as_test():
    for prod in (
        "src/main/java/demo/Edit.java",
        "src/main/java/demo/Submit.java",
        "src/main/java/demo/Latest.java",
        "src/main/java/demo/Audit.java",
        "src/main/java/demo/Deposit.java",
        "src/main/java/demo/Limit.java",
    ):
        assert is_test_file(prod) is False, f"{prod} 不应被误判为测试文件"
    for tst in (
        "src/main/java/demo/OrderTest.java",
        "src/main/java/demo/OrderTests.java",
        "src/main/java/demo/OrderIT.java",
        "src/test/java/demo/AnyHelper.java",
        "web/app.spec.ts",
    ):
        assert is_test_file(tst) is True


def test_02_braceless_loop_and_this_qualified_receivers_detected():
    cfg = build_config()
    src = """
    public class Svc {
        private OrderMapper orderMapper;
        private PayFeign payFeign;
        public void run(List<Long> ids) {
            for (Long id : ids) orderMapper.updateStatus(id);
            for (Long id : ids) {
                this.orderMapper.selectById(id);
                this.payFeign.query(id);
            }
        }
    }
    """
    masked, ls, types = parse_java_source(src)
    findings, _ = scan_java_perf("src/main/java/Svc.java", src, masked, ls, types, cfg, None)
    hits = {(f.rule_id, f.symbol) for f in findings}
    assert ("PERF_LOOP_DB_CALL", "orderMapper.updateStatus") in hits
    assert ("PERF_LOOP_DB_CALL", "orderMapper.selectById") in hits
    assert ("PERF_LOOP_RPC_CALL", "payFeign.query") in hits


def test_03_js_regex_exec_not_flagged_even_when_child_process_imported():
    cfg = build_config()
    src = """
    const { exec } = require("child_process");
    const cp = require("child_process");
    const m = pattern.exec(userInput);
    const m2 = /foo/.exec(userInput);
    const gitLog = cp.execSync('git log -1 --pretty="%an: %s"', { encoding: 'utf8' });
    exec(cmdVar);
    cp.execSync(cmdVar2);
    """
    findings = scan_js_ts_security("web/run.js", src, cfg, None)
    assert len(findings) == 2
    assert all(f.rule_id == "SEC_COMMAND_INJECTION" for f in findings)
    hit_lines = {f.line for f in findings}
    assert 4 not in hit_lines and 5 not in hit_lines and 6 not in hit_lines


def test_04_decimal_two_arg_not_null_with_default_not_p1():
    cfg = build_config()
    sql = """
    ALTER TABLE trade_order ADD COLUMN amount DECIMAL(16,2) NOT NULL DEFAULT 0;
    ALTER TABLE trade_order ADD COLUMN fee NUMERIC(10, 2) NOT NULL, ADD COLUMN tag VARCHAR(16) DEFAULT '';
    """
    findings, _ = scan_sql_change_risks("sql/V2__order.sql", sql, cfg, None)
    by_sym = {f.symbol: f for f in findings}
    assert "trade_order.amount" not in by_sym  # 有 DEFAULT 0，不应报 P1 ADD_NOT_NULL_NO_DEFAULT
    assert by_sym["trade_order.fee"].severity == "P1"


def test_05_multiline_cmd_yaml_eval_calls_detected():
    cfg = build_config()
    java_src = """
    public class Runner {
        void run(String user) throws Exception {
            Runtime.getRuntime().exec(
                buildCmd(user)
            );
        }
    }
    """
    m, ls, types = parse_java_source(java_src)
    jf, _ = scan_java_security("src/main/java/Runner.java", java_src, m, ls, types, cfg, None)
    assert any(f.rule_id == "SEC_COMMAND_INJECTION" for f in jf)

    py_src = "doc = yaml.load(\n    raw_text\n)\nsubprocess.run(\n    cmd_var,\n    shell=True\n)\n"
    pf = scan_python_security("app/load.py", py_src, cfg, None)
    assert {f.rule_id for f in pf} == {"SEC_UNSAFE_DESERIALIZATION", "SEC_COMMAND_INJECTION"}

    js_src = "const out = eval(\n  userCode\n);\n"
    jsf = scan_js_ts_security("web/eval.ts", js_src, cfg, None)
    assert [f.rule_id for f in jsf] == ["SEC_UNSAFE_DESERIALIZATION"]


def test_06_xml_property_and_element_secrets_detected():
    cfg = build_config()
    xml = """<beans>
        <!-- <property name="password" value="CommentedOut123456"/> -->
        <property name="password" value="SuperRealProdPassword2026"/>
        <property value="${DB_PASSWORD}" name="password"/>
        <clientSecret>prod_secret_9876543210</clientSecret>
    </beans>
    """
    findings = scan_secrets("src/main/resources/spring-db.xml", xml, cfg, None)
    assert {f.symbol for f in findings} == {"password", "clientSecret"}
    assert all(f.severity == "P0" for f in findings)


def test_07_allow_order_by_dollar_requires_strict_bool(make_git_repo):
    repo = make_git_repo(name="bool-cfg")
    (repo / ".psr.json").write_text(json.dumps({"allow_order_by_dollar": "false"}), encoding="utf-8")
    with pytest.raises(ValueError, match="allow_order_by_dollar"):
        build_config(repo)


def test_08_public_path_uses_segment_boundaries_and_idor_uses_word_tokens():
    cfg = build_config()
    src = """
    @RestController
    @RequestMapping("/admin")
    public class AdminController {
        @PostMapping("/loginLog/clear")
        public void clearLoginLog(@RequestParam Boolean valid) {}

        @PostMapping("/notifyUrl/reset")
        public void resetNotify(@RequestParam Long accountId) {}

        @PostMapping("/auth/login")
        public void doLogin(String user) {}
    }
    """
    m, ls, types = parse_java_source(src)
    findings, hotspots = scan_java_security("src/main/java/AdminController.java", src, m, ls, types, cfg, None)
    missing_auth = {f.symbol for f in findings if f.rule_id == "SEC_MISSING_AUTH"}
    assert "AdminController.clearLoginLog" in missing_auth
    assert "AdminController.resetNotify" in missing_auth
    assert "AdminController.doLogin" not in missing_auth
    # Boolean valid 不应误判为 IDOR，Long accountId 应命中
    assert [h["symbol"] for h in hotspots] == ["AdminController.resetNotify"]


def test_09_unannotated_simple_controller_param_triggers_breaking_api():
    cfg = build_config()
    old_c = """
    @RestController
    @RequestMapping("/api/v1/demo")
    public class DemoController {
        @GetMapping("/get")
        public String get(Long id) { return "ok"; }
    }
    """
    new_c = """
    @RestController
    @RequestMapping("/api/v1/demo")
    public class DemoController {
        @GetMapping("/get")
        public String get(Long id, Long newFlag, HttpServletRequest req) { return "ok"; }
    }
    """
    findings = scan_java_breaking_api("src/main/java/DemoController.java", old_c, new_c, cfg)
    assert [f.symbol for f in findings] == ["GET /api/v1/demo/get:newFlag"]


def test_10_and_21_annotation_only_diff_and_class_level_tx_hotspot():
    cfg = build_config()
    src = (
        "package com.acme;\n"            # L1
        "@Service\n"                     # L2
        "public class SyncSvc {\n"       # L3
        "    private PayFeign pay;\n"    # L4
        "    @Transactional\n"           # L5 <- diff only adds this line
        "    public void sync() {\n"     # L6
        "        pay.callRemote();\n"    # L7
        "    }\n"                        # L8
        "}\n"
    )
    m, ls, types = parse_java_source(src)
    findings, hotspots = scan_java_perf("src/main/java/SyncSvc.java", src, m, ls, types, cfg, added_lines={5})
    assert [f.rule_id for f in findings] == ["PERF_TX_REMOTE_CALL"]
    assert len(hotspots) == 1

    # 类级 @Transactional 同样应导出 transactional_method 热点
    class_tx_src = (
        "@Service\n"
        "@Transactional\n"
        "public class OrderSvc {\n"
        "    public void syncAll() { int x = 1; }\n"
        "}\n"
    )
    m2, ls2, types2 = parse_java_source(class_tx_src)
    _, hs2 = scan_java_perf("src/main/java/OrderSvc.java", class_tx_src, m2, ls2, types2, cfg, added_lines={4})
    assert [h["symbol"] for h in hs2] == ["OrderSvc.syncAll"]


def test_11_form_feed_character_does_not_shift_line_numbers():
    cfg = build_config()
    src = "public class A {\n\x0c// form feed on line 2\nString q = \"SELECT * FROM t WHERE id = \" + id;\n}\n"
    m, ls, types = parse_java_source(src)
    findings, _ = scan_java_security("src/main/java/A.java", src, m, ls, types, cfg, added_lines={3})
    assert len(findings) == 1
    assert findings[0].line == 3


def test_12_13_and_hunk_added_lines_quoted_spaces_typechange_and_header_spoof(make_git_repo):
    # 1. 新增行本身含 `++ b/` 不应破坏当前文件归属
    diff_text = (
        "diff --git a/A.java b/A.java\n"
        "--- a/A.java\n"
        "+++ b/A.java\n"
        "@@ -1,0 +2,2 @@\n"
        "+++ b/fake.java\n"
        "+real();\n"
    )
    assert _parse_added_lines(diff_text) == {"A.java": {2, 3}}

    # 2. 含空格/双引号路径 + 符号链接转普通文件(T)均应被正确扫出
    repo = make_git_repo(name="weird-paths")
    sym_link = repo / "app/link.py"
    sym_link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink("README.md", sym_link)
    spaced = repo / "my app/Bad.java"
    spaced.parent.mkdir(parents=True, exist_ok=True)
    spaced.write_text("public class Bad {}\n", encoding="utf-8")
    git_run(repo, "add", ".")
    git_run(repo, "commit", "-m", "add symlink and spaced file")

    git_run(repo, "checkout", "-b", "feat/weird")
    spaced.write_text('public class Bad { String password = "SuperRealPassword999!"; }\n', encoding="utf-8")
    sym_link.unlink()
    sym_link.write_text('import os\nos.system("rm -rf " + user_path)\n', encoding="utf-8")

    report = run_scan(repo)
    files_hit = {(f.file, f.rule_id) for f in report.findings}
    assert ("my app/Bad.java", "SEC_HARDCODED_SECRET") in files_hit
    assert ("app/link.py", "SEC_COMMAND_INJECTION") in files_hit


def test_14_and_23_merge_llm_validates_hallucinations_and_allows_rerun_downgrade(make_git_repo):
    repo = make_git_repo(
        name="llm-val",
        initial_files={
            "src/main/java/Foo.java": "public class Foo {\n    void run() {}\n}\n",
            ".psr.json": json.dumps({"disable_rules": ["SEC_MISSING_AUTH"]}),
        },
    )
    meta = ScanMeta(
        repo="llm-val", branch="main", mode="diff", timestamp="2026-12-12T00:00:00Z",
        duration_ms=1, scanned_files=1, file_breakdown={"java": 1},
        fail_on=["P0", "P1"], gate_status="PASS", repo_root=str(repo),
    )
    report = ReportData(meta=meta)
    payload_a = {
        "new_findings": [
            {"file": "src/DoesNotExist.java", "line": 1, "symbol": "x", "severity": "P0", "rule_id": "LLM_SEMANTIC"},
            {"file": "src/main/java/Foo.java", "line": 999, "symbol": "x", "severity": "P0", "rule_id": "LLM_SEMANTIC"},
            {"file": "src/main/java/Foo.java", "line": 2, "symbol": "x", "severity": "P0", "rule_id": "TOTALLY_MADE_UP"},
            {"file": "src/main/java/Foo.java", "line": 2, "symbol": "x", "severity": "P0", "rule_id": "SEC_MISSING_AUTH"},
            {"file": "src/main/java/Foo.java", "line": 2, "symbol": "noSev", "category": "perf", "rule_id": "LLM_SEMANTIC"},
            {"file": "src/main/java/Foo.java", "line": 2, "symbol": "run", "category": "perf", "severity": "P1", "rule_id": "LLM_N_PLUS_ONE", "reason": "初判高危"},
        ]
    }
    report, _, added = merge_llm_results(report, payload_a, repo_path=repo)
    assert added == 2  # 仅 noSev(降级 P2) 与 run(P1) 合法
    by_sym = {f.symbol: f for f in report.findings}
    assert by_sym["noSev"].severity == "P2"
    assert by_sym["run"].severity == "P1"
    assert report.meta.gate_status == "BLOCKED"

    # 重跑 merge-llm 将同一 LLM 发现降级为 P2，必须覆盖旧 P1 并解锁门禁
    payload_b = {
        "new_findings": [
            {"file": "src/main/java/Foo.java", "line": 2, "symbol": "run", "category": "perf", "severity": "P2", "rule_id": "LLM_N_PLUS_ONE", "reason": "复核降级"},
        ]
    }
    report, _, _ = merge_llm_results(report, payload_b, repo_path=repo)
    run_f = [f for f in report.findings if f.symbol == "run"]
    assert len(run_f) == 1
    assert run_f[0].severity == "P2"
    assert run_f[0].reason == "复核降级"
    assert report.meta.gate_status == "WARN"


def test_15_and_22_mybatis_token_boundary_and_multiline_open_tag_line_numbers():
    cfg = build_config()
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<mapper namespace="com.acme.MoneyMapper">\n'
        '    <select\n'
        '        id="selectMoneyRecords"\n'
        '        resultType="Money">\n'
        "        SELECT id FROM t_money WHERE memo LIKE '%bonus%'\n"
        '    </select>\n'
        '    <select id="listPhoneOrders" resultType="Order">\n'
        '        SELECT id FROM t_order WHERE status = #{status}\n'
        '    </select>\n'
        '    <select id="selectTop10Users" resultType="User">\n'
        '        SELECT id FROM t_user\n'
        '    </select>\n'
        '</mapper>\n'
    )
    # LIKE 位于第 6 行（多行 <select> 开始标签占第 3-5 行）
    findings = scan_mybatis_xml_perf("mapper/MoneyMapper.xml", xml, cfg, added_lines={6, 9})
    like_hits = [f for f in findings if f.rule_id == "PERF_LEADING_WILDCARD_LIKE"]
    assert len(like_hits) == 1
    assert like_hits[0].line == 6

    unbounded = {f.symbol for f in findings if f.rule_id == "PERF_UNBOUNDED_QUERY"}
    assert "selectMoneyRecords" in unbounded
    assert "listPhoneOrders" in unbounded
    assert "selectTop10Users" not in unbounded


def test_16_duplicate_call_braceless_if_else_and_arrow_switch_no_false_positive():
    cfg = build_config()
    src = """
    public class BranchSvc {
        private UserMapper userMapper;
        public void noBraces(boolean flag, Long id) {
            if (flag)
                userMapper.selectById(id);
            else
                userMapper.selectById(id);
        }
        public void arrowSwitch(String kind, Long id) {
            switch (kind) {
                case "A" -> userMapper.selectById(id);
                case "B" -> userMapper.selectById(id);
                default -> userMapper.selectById(id);
            }
        }
    }
    """
    m, ls, types = parse_java_source(src)
    findings, _ = scan_java_perf("src/main/java/BranchSvc.java", src, m, ls, types, cfg, None)
    assert not any(f.rule_id == "PERF_DUPLICATE_CALL" for f in findings)


def test_18_19_24_25_bom_json_pr_markdown_storage_key_and_pure_rename_count(make_git_repo, tmp_path: Path):
    # BOM JSON（.psr.json 与 llm-result.json）均可正常解析
    repo = make_git_repo(
        name="bom-rename",
        initial_files={"src/main/java/Old.java": "public class Old { int x = 1; }\n"},
    )
    (repo / ".psr.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"exclude_paths": ["ignored/**"]}).encode("utf-8"))
    git_run(repo, "checkout", "-b", "feat/rename")
    git_run(repo, "mv", "src/main/java/Old.java", "src/main/java/Renamed.java")

    out_dir = tmp_path / "out"
    assert psr_cli.main(["scan", "-r", str(repo), "-o", str(out_dir)]) == 0
    rep = ReportData.load(out_dir / "findings.json")
    # 纯重命名未实际触发任何扫描规则，scanned_files 应为 0（#25 / S7）
    assert rep.meta.scanned_files == 0

    bom_llm = out_dir / "llm-result.json"
    bom_llm.write_bytes(b"\xef\xbb\xbf" + json.dumps({"verdicts": [], "new_findings": []}).encode("utf-8"))
    assert psr_cli.main(["merge-llm", "--input", str(bom_llm), "-o", str(out_dir)]) == 0

    # HTML 报告包含 mdSafe 防换行/反引号破坏、含时间戳/分支的 storage key 与免 404 favicon
    html = render_html(
        ReportData(
            meta=rep.meta,
            findings=[
                Finding(
                    id="PSR-1", rule_id="LLM_SEMANTIC", category="perf", severity="P2",
                    confidence="medium", file="a.java", line=1, end_line=1, symbol="s",
                    reason="line1\nline2 with `order_by`", fix_suggestion="fix",
                )
            ],
        )
    )
    assert 'rel="icon" href="data:,"' in html
    assert "REPORT.meta.timestamp" in html
    assert "function mdSafe(" in html
    assert "/[\\r\\n]+/g" in html
    # 若系统存在 node，校验生成报告内联 JS 无语法错误（防止 Python f-string 误展开正则转义）
    import shutil, subprocess
    if shutil.which("node"):
        script_body = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        proc = subprocess.run(["node", "-e", "new Function(require('fs').readFileSync(0,'utf8'))"], input=script_body, text=True, capture_output=True)
        assert proc.returncode == 0, proc.stderr


def test_dedup_keeps_adjudicated_finding_beside_same_key_active_one():
    """已仲裁的发现是审计痕迹：同一位置再来一条活跃项（如 LLM 补漏）时不能把它挤掉。"""
    adjudicated = Finding("SLR-R", "RULE", "perf", "P0", "high", "A.java", 4, 4, "U.x", "r", "f",
                          verdict="false_positive", verdict_reason="已确认安全")
    active = Finding("SLR-L", "RULE", "perf", "P1", "medium", "A.java", 4, 4, "U.x", "r", "f", source="llm")
    assert sorted(f.id for f in deduplicate_and_sort([adjudicated, active])) == ["SLR-L", "SLR-R"]
