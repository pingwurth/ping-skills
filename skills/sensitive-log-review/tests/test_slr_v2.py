"""SLR v2 准确性、端到端流程、LLM 桥接、失败契约与 HTML 报告回归测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from slr.dictionary import load_catalog
from slr.engine import deduplicate_and_sort
from slr.java_parser import parse_java_source
from slr.llm_bridge import export_review_bundle, merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.pojo_config import is_pojo_file, load_pojo_config
from slr.report import render_html
from slr.scanners.comment_scan import _is_exempt_comment_line, scan_pojo_comments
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

def test_dedup_keeps_adjudicated_record_and_sorts_active_first():
    # 已仲裁项即使没写理由也是审计记录：不参与去重，不会被同位置的 LLM 补漏项挤掉
    f_fp = Finding("A", "R", "field", "P0", "C3", "", "high", "A.java", 4, 4, "U.pwd", "", "", verdict="false_positive")
    f_act = Finding("B", "R", "field", "P1", "C2", "", "high", "A.java", 4, 4, "U.pwd", "", "", source="llm", verdict="open")
    assert [f.id for f in deduplicate_and_sort([f_fp, f_act])] == ["B", "A"]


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
    assert "OUT_DIR:" in r_scan.stdout and "JSON:" in r_scan.stdout and "HTML:" in r_scan.stdout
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
    assert "OUT_DIR:" in r_merge.stdout and "JSON:" in r_merge.stdout and "HTML:" in r_merge.stdout
    merged_rd = ReportData.load(tmp_path / "o_mv/findings.json")
    assert merged_rd.meta.gate_status == "BLOCKED"
    assert len(merged_rd.findings) == 1 and merged_rd.findings[0].symbol == "UserVO2.mima"
    assert merged_rd.findings[0].snippet, "merge-llm 应基于 repo_root 自动填充代码上下文"


# ---------------------------------------------------------------------------
# 6. 大仓实测缺陷回归：注解花括号 / 成员访问 / 作用域 / 污点 / 嵌套 POJO / merge-base / 分页
# ---------------------------------------------------------------------------

def test_parser_brace_in_annotation_schema_doc_and_static_final():
    catalog = load_catalog()
    src = """
public class PayConfig {
    public static final String HEADER_API_KEY = "X-Api-Key";

    @NotBlank(message = "商户私钥不能为空", groups = {ModePublicKey.class})
    private String privateKey;

    @Schema(description = "登录密码")
    private String mima;

    private String[] tags = {"a", "b"};

    @Schema(description = "手机号", requiredMode = Schema.RequiredMode.REQUIRED)
    private String mobile;

    private String apiV3Key;

    /** 是否允许无密码匿名连接 */
    private Boolean securityNoneAllowed = false;
}
"""
    classes = parse_java_source(src)
    names = [f.name for f in classes[0].fields]
    assert names == ["HEADER_API_KEY", "privateKey", "mima", "tags", "mobile", "apiV3Key", "securityNoneAllowed"]
    findings, sens, _ = scan_pojo_fields("src/main/java/dto/PayConfig.java", src.splitlines(), classes, catalog)
    by_sym = {f.symbol: f for f in findings}
    assert "PayConfig.HEADER_API_KEY" not in by_sym
    assert "PayConfig.securityNoneAllowed" not in by_sym
    assert by_sym["PayConfig.privateKey"].severity == "P0"
    assert by_sym["PayConfig.apiV3Key"].severity == "P0"
    assert "PayConfig.mima" in by_sym
    assert "PayConfig.mobile" in by_sym
    assert {"privateKey", "mima", "mobile", "apiV3Key"}.issubset(sens["PayConfig"])


def test_log_scan_member_access_scope_taint_fluent_and_hutool():
    catalog = load_catalog()
    cfg = load_log_config()
    src = """
public class EdgeLogService {
    void safeCalls(Session session, ApiKeyDO apiKey, UserDTO userDto, Client client, String mobile) {
        log.info("sid={} kid={} uid={} mid={}", session.getId(), apiKey.getId(), userDto.getId(), client.model().getId());
        log.info("hutool={}", DesensitizedUtil.mobilePhone(mobile));
    }
    void realLeaks(UserDTO userDto, String password, String x, Map headers, String body) {
        log.info("trim={}", userDto.getPassword().trim());
        log.info("whole={}", userDto.toString());
        String msg = "pwd=" + password;
        log.info(msg);
        log.atInfo().addArgument(password).log("fluent={}");
        log.info("用户密码={}", x);
        log.info("http hdr={} body={}", headers, body);
        log.error("req={}", JsonUtils.toJsonString(x));
    }
    void m1(SafeDTO req) {
        log.info("safe={}", req);
    }
    void m2(UserDTO req) {
        log.info("id={}", req.getId());
    }
}
"""
    findings = scan_logs("src/main/java/EdgeLogService.java", src, catalog, cfg, {"UserDTO": {"password"}, "ApiKeyDO": {"apiKey"}})
    by_line = {}
    for f in findings:
        by_line.setdefault(f.line, []).append((f.rule_id, f.severity, f.symbol))

    # 第 4-5 行安全调用与 Hutool 脱敏不得误报 P0/P1
    assert not any(sev in ("P0", "P1") for ln in (4, 5) for _, sev, _ in by_line.get(ln, [])), by_line
    # 第 18 行 m1(SafeDTO req) 不得被第 20 行 m2(UserDTO req) 污染
    assert 18 not in by_line, by_line.get(18)
    assert 21 not in by_line, by_line.get(21)
    # 真实泄露全部命中
    assert any(r == "LOG_SENSITIVE_VAR" and s == "P0" for r, s, _ in by_line.get(8, []))
    assert any(r == "LOG_WHOLE_POJO" for r, _, _ in by_line.get(9, []))
    assert any(r == "LOG_SENSITIVE_VAR" and s == "P0" for r, s, _ in by_line.get(11, []))
    assert any(r == "LOG_SENSITIVE_VAR" and s == "P0" for r, s, _ in by_line.get(12, []))
    assert any(r == "LOG_SENSITIVE_TEMPLATE" for r, _, _ in by_line.get(13, []))
    assert any(r == "LOG_HTTP_PAYLOAD" for r, _, _ in by_line.get(14, []))
    assert any(r == "LOG_JSON_SERIALIZE" for r, _, _ in by_line.get(15, []))


def test_tostring_manual_leak_plain_class_and_per_class_diff():
    catalog = load_catalog()
    src = """
class PlainNoLombok {
    private String password;
}
class ManualLeak {
    private String password;
    public String toString() { return "pwd=" + password; }
}
class ManualMasked {
    private String password;
    public String toString() { return "pwd=" + MaskUtil.mask(password); }
}
@Data
class UntouchedInner {
    private String password;
}
@Data
class TouchedInner {
    private String password;
}
"""
    classes = parse_java_source(src)
    sens = {c.name: {"password"} for c in classes}
    all_hits = scan_tostring("src/main/java/dto/Ts.java", src.splitlines(), classes, catalog, sens)
    syms = {(f.rule_id, f.symbol) for f in all_hits}
    assert not any("PlainNoLombok" in s for _, s in syms)
    assert ("TOSTRING_SENSITIVE_FIELD", "ManualLeak.password") in syms
    assert not any("ManualMasked" in s for _, s in syms)
    # 按行号过滤时仅触及 TouchedInner，不误报 UntouchedInner
    touched_line = next(c.line for c in classes if c.name == "TouchedInner")
    diff_hits = scan_tostring("src/main/java/dto/Ts.java", src.splitlines(), classes, catalog, sens, added_lines={touched_line + 1})
    assert [(f.rule_id, f.symbol) for f in diff_hits] == [("TOSTRING_MISSING", "TouchedInner")]


def test_pojo_exclusion_and_nested_interface_propagation(tmp_path: Path):
    repo = _init_git_repo(tmp_path, branch="main")
    pojo_dirs, pojo_suffixes = load_pojo_config()
    # model/ 和 config/ 下的 Controller/ServiceImpl/Configuration 不是 POJO
    assert not is_pojo_file(repo / "src/main/java/a/controller/model/ApiKeyController.java", repo, pojo_dirs, pojo_suffixes)
    assert not is_pojo_file(repo / "src/main/java/a/service/model/ApiKeyServiceImpl.java", repo, pojo_dirs, pojo_suffixes)
    assert not is_pojo_file(repo / "src/main/java/a/config/SecurityConfiguration.java", repo, pojo_dirs, pojo_suffixes)

    # 嵌套接口传递：AlipayConfig implements PayClientConfig -> PayChannelDO.config -> Service log
    for rel, content in [
        ("src/main/java/pay/config/PayClientConfig.java", "package pay.config;\npublic interface PayClientConfig {}\n"),
        ("src/main/java/pay/config/AlipayConfig.java", "package pay.config;\n@Data\npublic class AlipayConfig implements PayClientConfig {\n    @NotBlank(groups = {A.class})\n    private String privateKey;\n}\n"),
        ("src/main/java/pay/do/PayChannelDO.java", "package pay.do;\nimport pay.config.PayClientConfig;\n@Data\npublic class PayChannelDO {\n    private PayClientConfig config;\n}\n"),
        ("src/main/java/pay/svc/PayOrderService.java", "package pay.svc;\nimport pay.do.PayChannelDO;\npublic class PayOrderService {\n    void submit(PayChannelDO channel) { log.warn(\"ch={}\", channel); }\n}\n"),
    ]:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    out = tmp_path / "nested-out"
    res = subprocess.run([sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "--full-scan", "--skip-comments", "-o", str(out)], capture_output=True, text=True)
    assert res.returncode == 1
    rd = ReportData.load(out / "findings.json")
    assert any(f.rule_id == "LOG_WHOLE_POJO" and "PayChannelDO" in f.symbol for f in rd.findings)


def test_merge_base_diff_excludes_main_drift_test_files_and_slr_json(tmp_path: Path):
    repo = _init_git_repo(tmp_path, branch="main")
    legacy = repo / "src/main/java/svc/LegacyService.java"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("package svc;\npublic class LegacyService { void f(String password) { log.info(\"p={}\", password); } }\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True, capture_output=True)

    # 创建 feat 分支，仅新增干净代码与含敏感日志的 src/test 文件
    subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat"], check=True, capture_output=True)
    (repo / "src/main/java/svc/CleanService.java").write_text("package svc;\npublic class CleanService {}\n", encoding="utf-8")
    tfile = repo / "src/test/java/svc/CleanServiceTest.java"
    tfile.parent.mkdir(parents=True)
    tfile.write_text("package svc;\npublic class CleanServiceTest { void t(String password) { log.info(\"p={}\", password); } }\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "feat"], check=True, capture_output=True)

    # main 领先修复了 LegacyService
    subprocess.run(["git", "-C", str(repo), "checkout", "main"], check=True, capture_output=True)
    legacy.write_text("package svc;\npublic class LegacyService {}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "main fix"], check=True, capture_output=True)

    # 切回 feat：merge-base diff 不应把 LegacyService 判成 feat 的变更，且默认跳过 src/test
    subprocess.run(["git", "-C", str(repo), "checkout", "feat"], check=True, capture_output=True)
    r_feat = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--skip-comments", "-o", str(tmp_path / "feat-out")],
        capture_output=True, text=True,
    )
    assert r_feat.returncode == 0, r_feat.stdout + r_feat.stderr

    # 开启 --include-tests 后可扫出 src/test 中的日志
    r_test = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--include-tests", "--skip-comments", "-o", str(tmp_path / "feat-test-out")],
        capture_output=True, text=True,
    )
    assert r_test.returncode == 1

    # 项目级 .slr.json 白名单生效
    (repo / ".slr.json").write_text(json.dumps({"whitelist": ["password"]}), encoding="utf-8")
    r_cfg = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--include-tests", "--skip-comments", "-o", str(tmp_path / "feat-cfg-out")],
        capture_output=True, text=True,
    )
    assert r_cfg.returncode == 0, r_cfg.stdout + r_cfg.stderr


def test_review_export_filtering_report_slim_and_comment_exemptions(tmp_path: Path):
    meta = ScanMeta("demo", "main", "diff", "2026-12-12", 1, 1, 1, ["P0", "P1"], "BLOCKED")
    findings = [
        Finding("SLR-P0", "LOG_SENSITIVE_VAR", "log", "P0", "C3", "认证", "high", "A.java", 1, 1, "pwd", "r", "f"),
        Finding("SLR-TS", "TOSTRING_MISSING", "tostring", "P2", "NONE", "", "medium", "B.java", 2, 2, "B", "r", "f"),
        Finding("SLR-CM", "POJO_MISSING_COMMENT", "comment", "P2", "NONE", "", "high", "B.java", 3, 3, "line:3", "r", "f"),
    ]
    rd = ReportData(meta=meta, findings=findings, pojo_summaries=[{"file": "B.java", "class": "B", "fields": []}])
    bundle = export_review_bundle(rd, tmp_path / "bundle.json")
    exported_ids = [c["id"] for c in bundle["adjudicate_candidates"]]
    assert "SLR-P0" in exported_ids
    assert "SLR-TS" not in exported_ids and "SLR-CM" not in exported_ids

    html = render_html(rd)
    assert "pojo_summaries" not in html
    assert "PAGE_SIZE" in html

    # Checkstyle 注释豁免：@Schema(description=...) 与 static final 常量不误报
    sample_lines = [
        '    public static final String K = "v";',
        '    @Schema(description = "用户手机号")',
        '    private String mobile;',
        '    private String bare;',
    ]
    assert _is_exempt_comment_line(sample_lines, 1)
    assert _is_exempt_comment_line(sample_lines, 3)
    assert not _is_exempt_comment_line(sample_lines, 4)

    # Checkstyle 语法错误必须记录失败，不可静默吞错
    broken_repo = _init_git_repo(tmp_path, branch="broken")
    bad_dto = broken_repo / "src/main/java/dto/BrokenDTO.java"
    bad_dto.parent.mkdir(parents=True)
    bad_dto.write_text("package dto;\npublic class BrokenDTO { private String x = ; }\n", encoding="utf-8")
    _, c_failures = scan_pojo_comments(broken_repo, ["src/main/java/dto/BrokenDTO.java"], None)
    assert len(c_failures) >= 1


def test_default_output_dir_under_workspace_agentspace(tmp_path: Path):
    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    repo = _init_git_repo(tmp_path, branch="main")
    sub = repo / "src" / "main" / "java" / "svc"
    sub.mkdir(parents=True)
    (sub / "Demo.java").write_text(
        "package svc;\npublic class Demo { void f(String password) { log.info(\"p={}\", password); } }\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "SLR_OUTPUT_DIR"}
    expected_dir = workspace.resolve() / "docs" / "agentspace" / "sensitive-log-review"

    # 未先 scan 时 review-export 报错且不凭空创建目录
    r_missing = subprocess.run(
        [sys.executable, str(SLR_CLI), "review-export"],
        capture_output=True, text=True, cwd=workspace, env=env,
    )
    assert r_missing.returncode == 2
    assert not expected_dir.exists()

    # 扫描独立目标仓库，产物应落在 Agent 工作空间的 docs/agentspace/sensitive-log-review/ 而非目标仓库下
    r_scan = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--skip-comments"],
        capture_output=True, text=True, cwd=workspace, env=env,
    )
    assert r_scan.returncode == 1, r_scan.stdout + r_scan.stderr
    assert f"OUT_DIR: {expected_dir}" in r_scan.stdout
    assert (expected_dir / "findings.json").is_file()
    assert (expected_dir / "report.html").is_file()
    assert not (repo / "docs").exists()

    # review-export / merge-llm / render 不传 -o 时自动命中同一工作空间产物目录
    r_exp = subprocess.run(
        [sys.executable, str(SLR_CLI), "review-export"],
        capture_output=True, text=True, cwd=workspace, env=env,
    )
    assert r_exp.returncode == 0, r_exp.stdout + r_exp.stderr
    assert (expected_dir / "llm-review-input.json").is_file()

    llm_res = expected_dir / "llm-result.json"
    llm_res.write_text(json.dumps({"verdicts": [], "new_findings": []}), encoding="utf-8")
    r_merge = subprocess.run(
        [sys.executable, str(SLR_CLI), "merge-llm", "--input", str(llm_res)],
        capture_output=True, text=True, cwd=workspace, env=env,
    )
    assert r_merge.returncode == 1, r_merge.stdout + r_merge.stderr
    assert f"OUT_DIR: {expected_dir}" in r_merge.stdout

    r_ren = subprocess.run(
        [sys.executable, str(SLR_CLI), "render"],
        capture_output=True, text=True, cwd=workspace, env=env,
    )
    assert r_ren.returncode == 0, r_ren.stdout + r_ren.stderr
    assert f"OUT_DIR: {expected_dir}" in r_ren.stdout

    # --run-id 作为子目录追加在工作空间的 docs/agentspace/sensitive-log-review/ 之下
    r_run = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "--skip-comments", "--run-id", "ci-42"],
        capture_output=True, text=True, cwd=workspace, env=env,
    )
    assert r_run.returncode == 1, r_run.stdout + r_run.stderr
    assert (expected_dir / "ci-42" / "report.html").is_file()


