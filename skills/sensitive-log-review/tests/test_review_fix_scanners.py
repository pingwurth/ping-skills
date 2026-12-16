"""2026-12-15 全量 max 审查回修的回归测试：扫描器 / 解析器 / 注释检查 / doctor。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import slr.scanners.comment_scan as cs
from slr import doctor as doctor_mod
from slr.dictionary import load_catalog
from slr.java_parser import mask_comments_and_literals, parse_java_file, parse_java_source
from slr.scanners.comment_scan import scan_pojo_comments, verify_checkstyle_jar
from slr.scanners.field_scan import scan_pojo_fields
from slr.scanners.log_scan import load_log_config, scan_logs
from slr.scanners.tostring_scan import scan_tostring

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
_POJO = {"UserVO": {"password"}, "UserDO": {"password"}}


def _hits(src: str, pojo: dict | None = None, cfg_extra: dict | None = None) -> list[tuple[str, str, str]]:
    cfg = dict(load_log_config())
    cfg.update(cfg_extra or {})
    return sorted((f.rule_id, f.severity, f.symbol) for f in scan_logs("A.java", src, load_catalog(), cfg, pojo or {}))


# ---- log_scan ---------------------------------------------------------------

def test_strip_balanced_calls_terminates_on_zero_width_match():
    """能匹配空串的模式不得让剥离循环死循环（防御兜底；常规写法在配置加载时就被拒绝）。"""
    code = (
        "import re, sys; sys.path.insert(0, sys.argv[1]);"
        "from slr.scanners.log_scan import _strip_balanced_calls as s;"
        "print(s('aa', re.compile(r'(?<=a)x*')))"
    )
    r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS_DIR)], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "aa"


def test_log_whole_pojo_in_enhanced_for_and_var():
    src = """
class A {
    void f(List users) {
        for (UserVO user : users) { log.info("u={}", user); }
        for (final UserVO u2 : users) log.info("u={}", u2);
    }
    void g() {
        var user = new UserVO();
        log.info("u={}", user);
    }
}
"""
    assert _hits(src, _POJO) == [("LOG_WHOLE_POJO", "P1", "u2 (UserVO)")] + [("LOG_WHOLE_POJO", "P1", "user (UserVO)")] * 2


def test_log_scan_literal_receiver_comparisons_are_safe():
    safe = 'log.info("r={}", "Y".equals(password)); log.info("s={}", "lit".startsWith(cardNo));'
    assert _hits(f"class A {{ void f(String password, String cardNo) {{ {safe} }} }}") == []
    # 仅做比较才豁免；字面量接收者的保值拼接仍然泄露
    leak = 'log.info("c={}", "abc".concat(password));'
    assert [h[:2] for h in _hits(f"class A {{ void f(String password) {{ {leak} }} }}")] == [("LOG_SENSITIVE_VAR", "P0")]


def test_log_http_payload_flags_uppercase_vars_like_lowercase():
    src = "class A { void f(Map HEADERS, String BODY) { log.info(\"h={} b={}\", HEADERS, BODY); } }"
    assert _hits(src) == [("LOG_HTTP_PAYLOAD", "P2", "HEADERS, BODY")]


def test_log_whole_pojo_generic_container_elements():
    src = (
        "class A { void f() { Map<String, List<UserDO>> m = x; List<UserVO> l = y; log.info(\"m={} l={}\", m, l); }\n"
        "  void h(List<UserDO> rows) { log.info(\"r={}\", rows); } }"
    )
    syms = sorted(h[2] for h in _hits(src, _POJO) if h[0] == "LOG_WHOLE_POJO")
    assert syms == ["l (UserVO)", "m (UserDO)", "rows (UserDO)"]


def test_log_scan_line_numbers_follow_java_line_terminators():
    """\\f 是合法 Java 空白但不是行终止符：行号与代码片段必须与 Checkstyle / IDE 一致。"""
    src = 'class A {\f\n    void f(String password) { log.info("p={}", password); }\n}\n'
    hits = scan_logs("A.java", src, load_catalog(), load_log_config(), {})
    assert [f.line for f in hits] == [2]
    assert [s["code"] for s in hits[0].snippet if s["hit"]] == ['    void f(String password) { log.info("p={}", password); }']


# ---- java_parser ------------------------------------------------------------

def test_field_comment_line_number_ignores_form_feed():
    catalog = load_catalog()
    src = "public class LoginReq {\n    private String a;\n\f    /** 登录密码 */\n    private String mima;\n}\n"
    classes = parse_java_source(src)
    mima = next(f for f in classes[0].fields if f.name == "mima")
    assert (mima.line, "登录密码" in mima.comment) == (4, True)
    findings, _, _ = scan_pojo_fields("src/main/java/dto/LoginReq.java", src.split("\n"), classes, catalog)
    assert any(f.rule_id == "FIELD_COMMENT_SENSITIVE" and f.symbol == "LoginReq.mima" for f in findings)


def test_gbk_source_is_decoded_instead_of_replaced(tmp_path: Path):
    p = tmp_path / "LoginReqDTO.java"
    p.write_bytes("public class LoginReqDTO {\n    /** 用户登录密码 */\n    private String mima;\n}\n".encode("gbk"))
    source, classes = parse_java_file(p)
    assert "登录密码" in source
    findings, _, _ = scan_pojo_fields("x", source.split("\n"), classes, load_catalog())
    assert any(f.rule_id == "FIELD_COMMENT_SENSITIVE" and f.symbol.endswith(".mima") for f in findings)


def test_parser_multi_declarator_with_comparison_initializer():
    classes = parse_java_source("public class A {\n    private boolean low = a < b, payPwd = c;\n}\n")
    assert [f.name for f in classes[0].fields] == ["low", "payPwd"]


def test_parser_annotations_on_non_sealed_class():
    src = "@Data\npublic non-sealed class PayA { private String payPwd; }\n@Service\nnon-sealed class PaySvc { private String x; }\n"
    a, svc = parse_java_source(src)
    assert a.generates_tostring and svc.is_spring_bean_only


def test_parser_text_block_escaped_quote_does_not_end_block():
    src = 'class A {\n    String s = """\n        a\\"""b\n        """;\n    private String payPwd;\n}\n'
    assert [f.name for f in parse_java_source(src)[0].fields] == ["s", "payPwd"]      # s 是真实字段，必须保留


def test_parser_text_block_ending_in_backslash_at_eof_does_not_crash():
    """未闭合文本块以反斜杠结尾（文件被截断）：不得 IndexError，否则整个 scan 以 2 退出。"""
    src = 'class A {\n    String s = """\n        a\\'
    masked = mask_comments_and_literals(src)
    assert len(masked) == len(src)                         # 等长掩码契约
    assert '"""' not in masked and "class A {" in masked


# ---- tostring_scan ----------------------------------------------------------

def test_tostring_comment_only_sensitive_field_capped_at_p1():
    """注释初筛识别的敏感字段：字段规则封顶 P1，@ToString 白名单路径不得硬编码 P0/C3。"""
    catalog = load_catalog()
    src = '@ToString(of = {"memo"})\nclass MemoVO {\n    /** 交易密码找回留言 */\n    private String memo;\n}\n'
    classes = parse_java_source(src)
    f_hits, sens, _ = scan_pojo_fields("src/main/java/dto/MemoVO.java", src.split("\n"), classes, catalog)
    field = next(f for f in f_hits if f.rule_id == "FIELD_COMMENT_SENSITIVE")
    assert field.severity == "P1"                        # 命中 JR_AUTH（C3/P0）但被字段规则封顶
    ts = scan_tostring("src/main/java/dto/MemoVO.java", src.split("\n"), classes, catalog, sens)
    assert [(f.rule_id, f.symbol, f.severity, f.data_level, f.confidence) for f in ts] == [
        ("TOSTRING_SENSITIVE_FIELD", "MemoVO.memo", "P1", field.data_level, "medium")
    ]


# ---- comment_scan / doctor --------------------------------------------------

def test_verify_checkstyle_jar_blank_baseline_fails_soft(tmp_path: Path, monkeypatch, capsys):
    jar, sha = tmp_path / "all.jar", tmp_path / "all.jar.sha256"
    jar.write_bytes(b"jar")
    sha.write_text("  \n", encoding="utf-8")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", jar)
    monkeypatch.setattr(cs, "CHECKSTYLE_SHA256", sha)
    ok, msg = verify_checkstyle_jar()
    assert ok is False and "基线为空" in msg
    assert doctor_mod.run_doctor(tmp_path) == 2           # doctor 不因堆栈跟踪崩溃，保持 0/2 契约
    out = capsys.readouterr().out
    assert "[FAIL] Checkstyle JAR" in out and "基线为空" in out


def test_doctor_reports_missing_java_as_fail(tmp_path: Path, monkeypatch, capsys):
    """scan 缺 java 时以 2 退出，doctor 必须报 FAIL 而不是「将被跳过」的 WARN。"""
    monkeypatch.setattr(doctor_mod.shutil, "which", lambda name: None if name == "java" else "/usr/bin/tool")
    assert doctor_mod.run_doctor(tmp_path) == 2
    assert "[FAIL] Java:" in capsys.readouterr().out


def test_checkstyle_batches_by_command_line_length_and_stops_after_error(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    rel_files = []
    for i in range(600):
        rel = Path("src/main/java/com/demo/dto") / f"DtoWithAnExtremelyLongClassNameForBatchingPurposes{i:03d}.java"
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x", encoding="utf-8")
        rel_files.append(rel.as_posix())
    cmds: list[list[str]] = []
    monkeypatch.setattr(cs, "CHECKSTYLE_BATCH_CHARS", 30000)      # 长度上限只在 Windows 上默认启用，这里显式打开

    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda: (True, "ok"))
    def run(returncode: int):
        cmds.clear()
        fake = lambda cmd, **kw: (cmds.append(cmd) or subprocess.CompletedProcess(cmd, returncode, stdout="", stderr=""))
        monkeypatch.setattr(cs.subprocess, "run", fake)
        return scan_pojo_comments(repo, rel_files, None)

    assert run(0) == ([], [])                                                     # 正常退出：所有批次都跑、无失败
    file_args = [a for cmd in cmds for a in cmd[5:]]
    assert sorted(file_args) == sorted(str((repo / rel).resolve()) for rel in rel_files)
    assert len(cmds) >= 2 and all(len(" ".join(cmd)) <= 32000 for cmd in cmds)   # Windows 命令行上限 32767
    assert len(run(1)[1]) == 1 and len(cmds) == 4                                # 首批异常 → 抽查 3 个文件都失败 = 环境坏了 → 不再空跑


def test_scan_pojo_comments_bad_jar_only_skips_comment_check(tmp_path: Path, monkeypatch):
    """jar 在但 SHA256 不符：只跳过 POJO 注释检查并记 failures，不走让 scan 以 2 退出的环境标记。"""
    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))                  # 内容与基线必然不符
    findings, failures = scan_pojo_comments(tmp_path, ["A.java"], None)
    assert findings == [] and len(failures) == 1
    assert failures[0].file == str(cs.CHECKSTYLE_JAR) and "SHA256 校验失败" in failures[0].reason
    assert failures[0].file not in {"<env>", "<checkstyle>"}
