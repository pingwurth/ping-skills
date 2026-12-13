"""通用安全专项扫描器正反例回归测试（Java / MyBatis XML / Config / Python / JS/TS）。"""

from __future__ import annotations

from psr.config import build_config
from psr.parser import parse_java_source
from psr.scanners.security_scan import (
    scan_java_security,
    scan_js_ts_security,
    scan_mybatis_xml_security,
    scan_python_security,
    scan_secrets,
)


def test_mybatis_dollar_sql_injection_and_order_by_tier():
    cfg = build_config()
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <mapper namespace="com.acme.UserMapper">
        <!-- ${commented_out_safe} -->
        <select id="search" resultType="User">
            SELECT ${@cn.iocoder.yudao.SqlDialectUtils@formatDate('create_time')} AS d, id
            FROM sys_user
            WHERE name = '${keyword}'
            ORDER BY ${sortField} DESC
        </select>
    </mapper>
    """
    findings = scan_mybatis_xml_security("mapper/UserMapper.xml", xml, cfg, None)
    assert len(findings) == 2
    by_sym = {f.symbol: f for f in findings}
    assert by_sym["${keyword}"].severity == "P0"
    assert by_sym["${sortField}"].severity == "P1"
    assert by_sym["${sortField}"].confidence == "medium"

    cfg.allow_order_by_dollar = True
    findings2 = scan_mybatis_xml_security("mapper/UserMapper.xml", xml, cfg, None)
    assert [f.symbol for f in findings2] == ["${keyword}"]


def test_secret_exempts_locales_ui_labels_and_header_constants():
    cfg = build_config()
    locale_ts = "export default { password: 'Password', confirmPassword: 'Confirm Password' };\n"
    assert scan_secrets("src/locales/en.ts", locale_ts, cfg, None) == []

    ui_ts = "const map = { password: 'password', label: 'Confirm password' };\n"
    assert scan_secrets("src/core/utils.ts", ui_ts, cfg, None) == []

    hdr_java = 'public class Api { private static final String HEADER_API_KEY = "X-Api-Key"; }\n'
    assert scan_secrets("src/main/java/Api.java", hdr_java, cfg, None) == []


def test_java_sql_concat_deser_cmd_and_controller_auth():
    cfg = build_config()
    src = """
    package com.acme;
    @RestController
    @RequestMapping("/api/order")
    public class OrderController {
        @DeleteMapping("/{id}")
        public void deleteOrder(@PathVariable Long id) {
            String sql = "SELECT * FROM t_order WHERE id = " + id;
            log.info("SELECT * FROM t_order failed for " + id);
            new ObjectInputStream(in);
            ParserConfig.getGlobalInstance().setAutoTypeSupport(true);
            new Yaml();
            Runtime.getRuntime().exec("sh -c " + id);
            Runtime.getRuntime().exec(new String[]{"ls", "-la"});
        }

        @PreAuthorize("hasAuthority('order:read')")
        @GetMapping("/detail")
        public Order detail(Long id) { return null; }

        @GetMapping("/health")
        public String health() { return "ok"; }
    }
    """
    masked, line_starts, types = parse_java_source(src)
    findings, hotspots = scan_java_security("src/main/java/com/acme/OrderController.java", src, masked, line_starts, types, cfg, None)
    rules = [f.rule_id for f in findings]
    assert rules.count("SEC_SQL_INJECTION") == 1  # log.info 不误报
    assert rules.count("SEC_UNSAFE_DESERIALIZATION") == 3
    assert rules.count("SEC_COMMAND_INJECTION") == 1  # 纯字面量数组不误报
    assert rules.count("SEC_MISSING_AUTH") == 1  # detail 有注解、health 是公开路径
    assert len(hotspots) == 1
    assert hotspots[0]["kind"] == "idor_candidate"


def test_hardcoded_secrets_across_languages_and_placeholder_exemptions():
    cfg = build_config()
    yml = """
    spring:
      datasource:
        password: SuperRealProdPassword!2026
        url: jdbc:mysql://db.prod:3306/app?password=${DB_PASS}
      redis:
        password: ${REDIS_PASSWORD}
        passwordType: bcrypt_sha256
      mock:
        password: changeme_example
    # password: commented_out_secret_value
    """
    yf = scan_secrets("src/main/resources/application.yml", yml, cfg, None)
    assert len(yf) == 1
    assert yf[0].rule_id == "SEC_HARDCODED_SECRET"
    assert yf[0].severity == "P0"
    assert yf[0].symbol == "password"

    java_src = """
    public class PayCfg {
        private static final String SECRET_HEADER = "X-Pay-Sign-Header";
        private static final String AK = "AKIAIOSFODNN7EXAMPLE";
        private static final String apiKey = "plain_weak_key_value_999";
    }
    """
    jf = scan_secrets("src/main/java/PayCfg.java", java_src, cfg, None)
    by_sym = {f.symbol: f for f in jf}
    assert "SECRET_HEADER" not in by_sym
    assert by_sym["AWS_ACCESS_KEY"].severity == "P0"
    assert by_sym["apiKey"].severity == "P2"
    assert by_sym["apiKey"].confidence == "low"


def test_python_and_js_ts_security_rules():
    cfg = build_config()
    py_src = """
import pickle, yaml, subprocess, os
# pickle.loads(commented)
cursor.execute(f"SELECT * FROM users WHERE id = {uid}")
obj = pickle.loads(raw)
doc = yaml.load(data)
safe = yaml.load(data, Loader=yaml.SafeLoader)
subprocess.run(cmd, shell=True)
subprocess.run(["ls", "-l"], shell=False)
os.system("rm -rf " + target)
"""
    pf = scan_python_security("app/worker.py", py_src, cfg, None)
    by_rule = {}
    for f in pf:
        by_rule.setdefault(f.rule_id, []).append(f.symbol)
    assert by_rule["SEC_SQL_INJECTION"] == ["python_sql_concat"]
    assert set(by_rule["SEC_UNSAFE_DESERIALIZATION"]) == {"pickle.load", "yaml.load"}
    assert set(by_rule["SEC_COMMAND_INJECTION"]) == {"subprocess(shell=True)", "os.system/popen"}

    js_src = """
import { exec } from 'child_process';
const q = db.query(`SELECT * FROM orders WHERE id = ${req.params.id}`);
const fn = eval(userInput);
exec(`convert ${filePath}`);
const ok = /abc/.exec(str);
"""
    jf = scan_js_ts_security("web/api.ts", js_src, cfg, None)
    assert {f.rule_id for f in jf} == {
        "SEC_SQL_INJECTION",
        "SEC_UNSAFE_DESERIALIZATION",
        "SEC_COMMAND_INJECTION",
    }
    # RegExp.exec 在不导入 child_process 时绝不误报
    js_regex_only = "const m = /foo/.exec(bar);\n"
    assert scan_js_ts_security("web/util.ts", js_regex_only, cfg, None) == []
