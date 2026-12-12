"""SLR v2 准确性、端到端流程、LLM 桥接、失败契约与 HTML 报告回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from slr.dictionary import load_catalog
from slr.engine import deduplicate_and_sort
from slr.java_parser import parse_java_source
from slr.llm_bridge import merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring

SLR_CLI = Path(__file__).resolve().parent.parent / "scripts" / "slr.py"


def _init_git_repo(tmp_path: Path, branch: str = "main") -> Path:
    repo = tmp_path / f"demo-{branch}"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", branch], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    return repo


# ---------------------------------------------------------------------------
# 1. 解析器：带参数注解 / 多声明符 / record / 注释边界 / 字符串内 //
# ---------------------------------------------------------------------------

def test_parser_annotated_fields_and_multi_declarator():
    src = """
public class UserPO {
    @TableId(value = "id", type = IdType.AUTO)
    private Long id;
    @Column(name = "user_mobile")
    private String mobile;
    @JsonProperty("cardNo")
    private String cardNo;
    @ApiModelProperty("用户登录密码")
    private String mima;
    private String phone, email;
    private String smsUrl = "http://gw/a//b";
}
"""
    classes = parse_java_source(src)
    assert len(classes) == 1
    names = [f.name for f in classes[0].fields]
    assert names == ["id", "mobile", "cardNo", "mima", "phone", "email", "smsUrl"]
    # 字符串里的 // 不能污染注释
    sms_url = next(f for f in classes[0].fields if f.name == "smsUrl")
    assert sms_url.comment == ""


def test_parser_record_components_and_tostring():
    catalog = load_catalog()
    src = "package dto;\npublic record LoginReq(String password, String phone) {}\n"
    classes = parse_java_source(src)
    assert classes[0].kind == "record"
    assert [f.name for f in classes[0].fields] == ["password", "phone"]
    f_hits, sens, _ = scan_pojo_fields("src/main/java/dto/LoginReq.java", src.splitlines(), classes, catalog)
    assert any(f.symbol == "LoginReq.password" and f.severity == "P0" for f in f_hits)
    ts_hits = scan_tostring("src/main/java/dto/LoginReq.java", src.splitlines(), classes, catalog, sens)
    assert len(ts_hits) == 1 and ts_hits[0].rule_id == "TOSTRING_MISSING" and ts_hits[0].severity == "P1"


# ---------------------------------------------------------------------------
# 2. 日志扫描：脱敏豁免 / 解密不豁免 / 安全谓词 / 多行 diff / 词典分级
# ---------------------------------------------------------------------------

def test_log_scan_exempts_masked_and_predicates_but_not_decrypt():
    catalog = load_catalog()
    cfg = load_log_config()
    src = """
public class PayService {
    void handle(String phone, String cardNo, String password, String email) {
        log.info("phone={}", MaskUtil.maskPhone(phone));
        log.info("card={}", desensitize(cardNo));
        log.info("overlay={}", StringUtils.overlay(cardNo, "****", 4, 12));
        log.info("jsonMask={}", JSON.toJSONString(MaskUtil.mask(cardNo)));
        log.info("len={}", cardNo.length());
        log.info("hasPhone={}", phone != null);
        log.info("empty={}", StringUtils.isEmpty(password));
        log.info("starts={}", cardNo.startsWith("62"));
        log.info("eq={}", email.equals("a@b.com"));
        log.info("valid={}", isValidCardNo(cardNo));
        log.info("decrypt={}", SecureUtil.decrypt(cardNo));
        log.info("unmask={}", MaskUtil.unmask(phone));
    }
}
"""
    findings = scan_logs("src/main/java/PayService.java", src, catalog, cfg, {})
    assert len(findings) == 2
    syms = {f.symbol for f in findings}
    assert any("cardNo" in s for s in syms) and any("phone" in s for s in syms)


def test_log_scan_catches_multiline_and_multiple_sensitive_vars():
    catalog = load_catalog()
    cfg = load_log_config()
    src = """
public class PayService {
    void pay(String password, String cardNo) {
        log.info(
            "pay pwd={}, card={}",
            password,
            cardNo
        );
    }
}
"""
    findings = scan_logs("src/main/java/PayService.java", src, catalog, cfg, {}, added_lines={6})
    assert len(findings) == 1
    assert findings[0].severity == "P0"
    assert "password" in findings[0].symbol and "cardNo" in findings[0].symbol


def test_log_scan_metadata_suffix_no_p0_noise():
    catalog = load_catalog()
    cfg = load_log_config()
    src = """
public class AuthService {
    void check(int tokenExpireSeconds, String accountStatus, String cookiePath, String pinYin) {
        log.info("exp={} st={} path={} py={}", tokenExpireSeconds, accountStatus, cookiePath, pinYin);
    }
}
"""
    findings = scan_logs("src/main/java/AuthService.java", src, catalog, cfg, {})
    assert not any(f.severity in ("P0", "P1") for f in findings), findings


# ---------------------------------------------------------------------------
# 3. 字段规则与注释初筛：词边界 / idCardNo 归类 / orderNo 交易 / 注释不跨空行
# ---------------------------------------------------------------------------

def test_field_scan_word_boundary_and_categories():
    catalog = load_catalog()
    src = """
public class BizDTO {
    private String interfaceName;
    private String ipAddress;
    private String loadBalance;
    private String tradeType;
    private String idCardNo;
    private String orderNo;
    /** 验证码发送次数 */
    private Integer sendCount;

    // ===== 手机号 =====

    private Boolean enabled;
}
"""
    classes = parse_java_source(src)
    findings, _, _ = scan_pojo_fields("src/main/java/dto/BizDTO.java", src.splitlines(), classes, catalog)
    by_sym = {f.symbol: f for f in findings}
    # 非敏感不误报 P0/P1
    for ok_field in ("BizDTO.interfaceName", "BizDTO.ipAddress", "BizDTO.loadBalance", "BizDTO.tradeType", "BizDTO.sendCount", "BizDTO.enabled"):
        assert ok_field not in by_sym or by_sym[ok_field].severity == "P2"
    # idCardNo 正确归为个人身份，orderNo 归为交易与行为信息
    assert by_sym["BizDTO.idCardNo"].data_category == "个人身份与联系方式"
    assert by_sym["BizDTO.orderNo"].data_category == "交易与行为信息"


def test_field_scan_chinese_comment_catches_pinyin_capped_p1():
    catalog = load_catalog()
    src = """
public class LoginReqDTO {
    /** 用户登录密码 */
    private String mima;
}
"""
    classes = parse_java_source(src)
    findings, sens, _ = scan_pojo_fields("src/main/java/dto/LoginReqDTO.java", src.splitlines(), classes, catalog)
    assert len(findings) == 1
    assert findings[0].rule_id == "FIELD_COMMENT_SENSITIVE"
    assert findings[0].severity == "P1"
    assert sens["LoginReqDTO"] == {"mima"}


# ---------------------------------------------------------------------------
# 4. @ToString：@JsonIgnore 不豁免 / final toString / onlyExplicitlyIncluded / of 含注释敏感字段
# ---------------------------------------------------------------------------

def test_tostring_rules_accuracy():
    catalog = load_catalog()
    src = """
import lombok.ToString;
import lombok.Data;

@Data
class JsonIgnoreNotSafe {
    @JsonIgnore
    private String password;
}

class FinalToStringSafe {
    private String password;
    @Override
    public final String toString() { return "safe"; }
}

@ToString(onlyExplicitlyIncluded = true)
class ExplicitSafe {
    @ToString.Include
    private String name;
    private String password;
}

@ToString(of = {"id", "mima"})
class CommentSensInOf {
    private Long id;
    /** 登录密码 */
    private String mima;
}
"""
    classes = parse_java_source(src)
    sens = {
        "JsonIgnoreNotSafe": {"password"},
        "FinalToStringSafe": {"password"},
        "ExplicitSafe": {"password"},
        "CommentSensInOf": {"mima"},
    }
    findings = scan_tostring("src/main/java/dto/Cases.java", src.splitlines(), classes, catalog, sens)
    by_sym = {(f.rule_id, f.symbol) for f in findings}
    assert ("TOSTRING_MISSING", "JsonIgnoreNotSafe") in by_sym
    assert ("TOSTRING_SENSITIVE_FIELD", "CommentSensInOf.mima") in by_sym
    assert not any("FinalToStringSafe" in s or "ExplicitSafe" in s for _, s in by_sym)


# ---------------------------------------------------------------------------
# 5. 去重、端到端 CLI 契约、未变更 POJO 联动、纯重命名、LLM 合并、报告安全转义
# ---------------------------------------------------------------------------

def test_dedup_prefers_active_over_inactive():
    f_fp = Finding("A", "R", "field", "P0", "C3", "", "high", "A.java", 4, 4, "U.pwd", "", "", verdict="false_positive")
    f_act = Finding("B", "R", "field", "P1", "C2", "", "high", "A.java", 4, 4, "U.pwd", "", "", source="llm", verdict="open")
    out = deduplicate_and_sort([f_fp, f_act])
    assert len(out) == 1 and out[0].id == "B" and out[0].is_active()


def test_report_html_escapes_comment_and_script_combo():
    meta = ScanMeta("demo", "main", "diff", "2026-12-12", 1, 1, 1, ["P0"], "WARN")
    f = Finding("SLR-1", "R", "log", "P1", "C2", "x", "high", "A.java", 1, 1, "s",
                "x <!-- y <script> z", "fix", snippet=[{"line": 1, "code": "<!-- <script>", "hit": True}])
    html = render_html(ReportData(meta=meta, findings=[f]))
    # 内联 JSON 中不得出现裸 < 或 >
    script_body = html.split("const REPORT = ", 1)[1].split(";\n", 1)[0]
    assert "<" not in script_body and ">" not in script_body


def test_e2e_cli_contracts_rename_unchanged_pojo_and_llm_merge(tmp_path: Path):
    # 1) 非 main/master 分支不静默回退 HEAD~1 -> exit 2
    dev_repo = _init_git_repo(tmp_path, branch="develop")
    r_dev = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(dev_repo), "-o", str(tmp_path / "o_dev")],
        capture_output=True, text=True,
    )
    assert r_dev.returncode == 2

    # 2) 主仓库：已有未变更 POJO + 仅修改 Service 打印整对象 -> 应联动报 LOG_WHOLE_POJO
    repo = _init_git_repo(tmp_path, branch="main")
    vo = repo / "src/main/java/com/demo/dto/UserVO.java"
    vo.parent.mkdir(parents=True)
    vo.write_text("package com.demo.dto;\npublic class UserVO {\n    private String mobilePhone;\n}\n", encoding="utf-8")
    svc = repo / "src/main/java/com/demo/svc/UserService.java"
    svc.parent.mkdir(parents=True)
    svc.write_text("package com.demo.svc;\npublic class UserService { void run() {} }\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add vo"], check=True, capture_output=True)

    # 非法 --fail-on -> exit 2
    r_bad_fail = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-o", str(tmp_path / "o_bad"), "--fail-on", "violation,sensitive"],
        capture_output=True, text=True,
    )
    assert r_bad_fail.returncode == 2

    # 仅改 Service 打印未变更的 UserVO -> 命中 LOG_WHOLE_POJO (P1) -> exit 1
    svc.write_text(
        "package com.demo.svc;\nimport com.demo.dto.UserVO;\npublic class UserService {\n    void run(UserVO user) { log.info(\"u={}\", user); }\n}\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    r_scan = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-o", str(out_dir), "--skip-comments"],
        capture_output=True, text=True,
    )
    assert r_scan.returncode == 1, r_scan.stdout + r_scan.stderr
    rd = ReportData.load(out_dir / "findings.json")
    assert any(f.rule_id == "LOG_WHOLE_POJO" for f in rd.findings)

    # 3) 写报告失败（report.html 是目录）-> exit 2
    bad_out = tmp_path / "bad_out"
    (bad_out / "report.html").mkdir(parents=True)
    r_io = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-o", str(bad_out), "--skip-comments"],
        capture_output=True, text=True,
    )
    assert r_io.returncode == 2

    # 4) 纯重命名（内容不变）-> 0 发现, exit 0
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "mv", "src/main/java/com/demo/dto/UserVO.java", "src/main/java/com/demo/dto/UserVO2.java"], check=True)
    r_mv = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-o", str(tmp_path / "o_mv"), "--skip-comments"],
        capture_output=True, text=True,
    )
    assert r_mv.returncode == 0, r_mv.stdout + r_mv.stderr
    assert ReportData.load(tmp_path / "o_mv/findings.json").findings == []

    # 5) merge-llm：LLM 发现 P0 触发 BLOCKED (exit 1)，畸形 line 跳过不整次崩溃
    llm_in = tmp_path / "llm.json"
    llm_in.write_text(
        json.dumps({
            "verdicts": [{"id": "SLR-UNKNOWN", "verdict": "false_positive", "reason": "x"}],
            "new_findings": [
                {"file": "src/main/java/com/demo/dto/UserVO2.java", "line": "3-4", "symbol": "Bad.line"},
                {"file": "src/main/java/com/demo/dto/UserVO2.java", "line": 3, "symbol": "UserVO2.mima", "severity": "P0"},
            ],
        }),
        encoding="utf-8",
    )
    r_merge = subprocess.run(
        [sys.executable, str(SLR_CLI), "merge-llm", "--input", str(llm_in), "-o", str(tmp_path / "o_mv")],
        capture_output=True, text=True,
    )
    assert r_merge.returncode == 1, r_merge.stdout + r_merge.stderr
    merged_rd = ReportData.load(tmp_path / "o_mv/findings.json")
    assert merged_rd.meta.gate_status == "BLOCKED"
    assert len(merged_rd.findings) == 1 and merged_rd.findings[0].symbol == "UserVO2.mima"
