"""已知限制与潜在风险的收口：比较运算符 / 任意层泛型 / var 取值器 / 源码编码 / 退 2 的错误行 / 批次预算 / 配置类型。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.java_parser as jp
import slr.java_parser as java_parser
import slr.scanners.comment_scan as cs
from slr.dictionary import load_catalog
from slr.engine import _load_project_config, run_scan
from slr.java_parser import parse_java_source, read_java_text
from slr.llm_bridge import merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.scanners import tostring_scan
from slr.scanners.log_scan import load_log_config, scan_logs

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SLR_CLI = SCRIPTS_DIR / "slr.py"
_POJO = {"UserVO": {"password"}, "UserDO": {"password"}}


def _pojo_hits(src: str) -> list[tuple[str, str]]:
    return sorted((f.rule_id, f.symbol) for f in scan_logs("A.java", src, load_catalog(), load_log_config(), _POJO))


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    return repo


# ---- 解析 / 类型识别：不再依赖空格与嵌套层数 -----------------------------------

@pytest.mark.parametrize(
    "decl",
    [
        "private boolean low = a<b, payPwd = c;",
        "private boolean low = a <= b, payPwd = c;",
        "private int shifted = x << 2, payPwd = c;",
        "private boolean ok = (a < b), payPwd = c;",
        "private Map<String, Integer> m = new HashMap<String, Integer>(), payPwd = null;",
    ],
)
def test_parser_multi_declarator_survives_comparison_operators(decl: str):
    names = [f.name for f in parse_java_source(f"public class A {{\n    {decl}\n}}\n")[0].fields]
    assert names == [names[0], "payPwd"] and len(names) == 2, names


def test_log_whole_pojo_deeply_nested_generic():
    src = 'class A { void f() { Map<String, List<Map<String, UserDO>>> m = x; log.info("m={}", m); } }'
    assert _pojo_hits(src) == [("LOG_WHOLE_POJO", "m (UserDO)")]


def test_log_whole_pojo_var_from_typed_getter():
    """var 没有声明类型：初始化式是按类名命名的取值器（getUserVO / getUserVOList）时按该类型处理。"""
    src = (
        "class A { void f(Svc svc) {\n"
        '        var user = svc.getUserVO(); log.info("u={}", user);\n'
        '        var req = getUserVO(); log.info("r={}", req);\n'
        '        var rows = svc.getUserVOList(); log.info("o={}", rows);\n'
        '        var other = svc.load(); log.info("x={}", other);\n'
        "    } }"
    )
    assert _pojo_hits(src) == [("LOG_WHOLE_POJO", "req (UserVO)"), ("LOG_WHOLE_POJO", "rows (UserVO)"), ("LOG_WHOLE_POJO", "user (UserVO)")]


# ---- 源码编码 -----------------------------------------------------------------

def test_utf16_source_with_bom_is_decoded(tmp_path: Path):
    p = tmp_path / "A.java"
    p.write_bytes("public class A {\n    /** 登录密码 */\n    private String mima;\n}\n".encode("utf-16"))
    assert "登录密码" in read_java_text(p)


def test_project_source_encoding_overrides_the_fallback(tmp_path: Path):
    """默认兜底是 GB18030：繁体（Big5）仓库会解成乱码或替换字符，项目可以用 source_encoding 指定。"""
    src = "package dto;\npublic class LoginReqDTO {\n    /** 用戶登入密碼 */\n    private String mima;\n}\n"
    repo = _git_repo(tmp_path)
    dto = repo / "src/main/java/dto/LoginReqDTO.java"
    dto.parent.mkdir(parents=True)
    dto.write_bytes(src.encode("big5"))

    def comment_of(scan) -> str:
        return scan.pojo_summaries[0]["fields"][0]["comment"]

    assert "用戶登入密碼" not in comment_of(run_scan(repo, full_scan=True, skip_comments=True))
    (repo / ".slr.json").write_text(json.dumps({"source_encoding": "big5"}), encoding="utf-8")
    assert comment_of(run_scan(repo, full_scan=True, skip_comments=True)) == "用戶登入密碼"


@pytest.mark.parametrize("value", ["no-such-codec", ["gbk"], 123])
def test_project_source_encoding_must_be_a_known_codec_name(tmp_path: Path, value):
    cfg = tmp_path / ".slr.json"
    cfg.write_text(json.dumps({"source_encoding": value}), encoding="utf-8")
    with pytest.raises(ValueError, match="source_encoding"):
        _load_project_config(tmp_path, cfg)


def test_source_that_literally_contains_replacement_char_is_not_flagged(tmp_path: Path):
    """合法 UTF-8 里本来就有的 U+FFFD 不算解码失败。"""
    repo = _git_repo(tmp_path)
    src = repo / "src/main/java/svc/A.java"
    src.parent.mkdir(parents=True)
    src.write_text("class A {\n    // \ufffd\n}\n", encoding="utf-8")
    assert run_scan(repo, full_scan=True, skip_comments=True).failures == []


_UNDECODABLE = b"\xff" * 12       # 坏字节多到不算「混进少量坏字节的 UTF-8」，GB18030 也解不开


def test_undecodable_source_is_recorded_not_silently_mangled(tmp_path: Path):
    """哪种编码都解不开的文件：注释规则必然失效，必须记进 failures，而不是悄悄扫出「无发现」。"""
    src = b'public class LoginReqDTO {\n    /** ' + _UNDECODABLE + b' */\n    private String remark;\n}\n'
    repo = _git_repo(tmp_path)
    dto = repo / "src/main/java/dto/LoginReqDTO.java"
    dto.parent.mkdir(parents=True)
    dto.write_bytes(src)
    report = run_scan(repo, full_scan=True, skip_comments=True)
    assert [f.step for f in report.failures] == ["source_decode"]
    assert "LoginReqDTO.java" in report.failures[0].file and report.findings == []


# ---- CLI：退 2 时给出错误行，跳过时给出提示行 ----------------------------------

def _scan_env(tmp_path: Path) -> dict[str, str]:
    """PATH 里只留 git：scan 能跑，但找不到 java。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    os.symlink(shutil.which("git"), bin_dir / "git")
    return {"PATH": str(bin_dir)}


def test_scan_env_failure_prints_error_lines(tmp_path: Path):
    repo = _git_repo(tmp_path)
    (repo / "src/main/java/dto/OrderDTO.java").parent.mkdir(parents=True)
    (repo / "src/main/java/dto/OrderDTO.java").write_text("package dto;\npublic class OrderDTO {\n    private String remark;\n}\n", encoding="utf-8")
    bad = repo / "src/main/java/svc/Bad.java"                      # 解不开的文件：只影响它自己的检查
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"class Bad {\n    // " + _UNDECODABLE + b"\n}\n")
    r = subprocess.run(
        [sys.executable, str(SLR_CLI), "scan", "-r", str(repo), "-b", "main", "-o", str(tmp_path / "out")],
        capture_output=True, text=True, env=_scan_env(tmp_path), timeout=60,
    )
    assert r.returncode == 2, r.stdout + r.stderr
    assert "错误: [comment_scan] <env>: 未找到 java" in r.stderr and "--skip-comments" in r.stderr, r.stderr
    assert "警告: [source_decode]" in r.stderr, r.stderr            # 只跳过检查的记录仍是「警告」，不被同批的「错误」带偏


def test_scan_warns_on_stderr_when_a_check_was_skipped(tmp_path: Path):
    """jar 缺失只跳过注释检查（退出码照门禁走），但必须在 stderr 上说一声，不能只藏在报告里。"""
    if shutil.which("java") is None:
        pytest.skip("没有 java 时走的是 <env> 分支，不是 jar 缺失分支")
    scripts = tmp_path / "scripts"
    shutil.copytree(SCRIPTS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__", cs.CHECKSTYLE_JAR.name))
    repo = _git_repo(tmp_path)
    dto = repo / "src/main/java/dto/OrderDTO.java"                     # 未跟踪 → 进 diff
    dto.parent.mkdir(parents=True)
    dto.write_text("package dto;\npublic class OrderDTO {\n    private String remark;\n}\n", encoding="utf-8")
    r = subprocess.run(
        [sys.executable, str(scripts / "slr.py"), "scan", "-r", str(repo), "-b", "main", "-o", str(tmp_path / "out")],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0 and "failures=1" in r.stdout, r.stdout + r.stderr
    assert "警告: [comment_scan]" in r.stderr and "Checkstyle jar 不存在" in r.stderr, r.stderr


# ---- 批次 / 配置 / LLM 输入 / jar 提示 ------------------------------------------

def test_checkstyle_char_budget_applies_only_on_windows():
    """命令行长度上限是 Windows 独有的；类 Unix 上不限，免得全量扫描多起一批 JVM。"""
    assert cs.CHECKSTYLE_BATCH_CHARS == (30000 if os.name == "nt" else None)


def test_log_scanner_config_rejects_mistyped_values(tmp_path: Path):
    cfg = tmp_path / "log-scanner.json"
    for data in ({"safe_wrapper_methods": "isEmpty"}, {"logger_names": ["log", 1]}, {"detect_system_out": "false"}):
        cfg.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ValueError, match=next(iter(data))):
            load_log_config(cfg)


def test_merge_llm_validates_data_level():
    rule = Finding("SLR-R", "FIELD_SENSITIVE", "field", "P1", "C2", "x", "high", "A.java", 4, 4, "U.mima", "r", "f")
    payload = {"verdicts": [], "new_findings": [
        {"file": "B.java", "line": 7, "symbol": "U.other", "data_level": "<b>C9</b>"},
        {"file": "B.java", "line": 8, "symbol": "U.third", "data_level": "C3"},
    ]}
    report, _, _ = merge_llm_results(ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "PASS"), [rule]), payload)
    assert sorted(f.data_level for f in report.findings) == ["C2", "C2", "C3"]


# ---- tostring：手写 toString() 复用日志侧的安全表达式剥离 -------------------------

def test_manual_tostring_safe_member_calls_are_not_leaks():
    """带点的成员调用（password.length() / words.contains(password)）和 is* / has* 谓词不算泄漏；
    没有点的裸调用语义未知（可能是 import static 进来的），和日志侧一致照报。"""
    catalog = load_catalog()
    head = (
        "class ManualSafe {\n    private String password;\n    private List<String> words;\n"
        "    public String toString() { return "
    )
    tail = "; }\n}\n"

    def rules(expr: str) -> list[str]:
        src = head + expr + tail
        return [f.rule_id for f in tostring_scan.scan_tostring("A.java", src.split("\n"), parse_java_source(src), catalog, {"ManualSafe": {"password"}})]

    assert rules('"p=" + password.length() + ", s=" + password.startsWith("1") + ", c=" + words.contains(password) + ", ok=" + isValid(password)') == []
    assert rules('"c=" + contains(password)') == ["TOSTRING_SENSITIVE_FIELD"]


# ---- 第二轮 max 审查：风险收口这一轮自己引入的回归 -----------------------------

def test_record_header_and_declarators_keep_annotated_type_arguments():
    """类型用途注解里的括号和等号（@Size(max = 8)）不是比较运算，也不能让泛型声明被丢弃。"""
    src = (
        "record R(Map<String, @Size(max = 8) Integer> cache, int count) {}\n"
        "class C { private Map<String, @Size(max = 8) UserDO> m = x, other = y; }\n"
    )
    rec, cls = parse_java_source(src)
    assert [(f.name, f.type_name) for f in rec.fields] == [("cache", "Map<String, Integer>"), ("count", "int")]   # 类型名不含注解
    assert [f.name for f in cls.fields] == ["m", "other"]


def test_log_whole_pojo_annotated_type_argument():
    src = 'class A { void f() { Map<String, @Size(max = 8) UserDO> m = b(); log.info("m={}", m); } }'
    assert _pojo_hits(src) == [("LOG_WHOLE_POJO", "m (UserDO)")]


def test_var_getter_prefers_exact_class_name_before_stripping_list_suffix():
    """BlackList / WhiteList 这类本身就是以 List 结尾的类名，不能先被砍成 Black。"""
    src = 'class A { void f(RuleSvc ruleSvc) { var black = ruleSvc.getBlackList(); log.info("{}", black); } }'
    hits = scan_logs("A.java", src, load_catalog(), load_log_config(), {"BlackList": {"idCardNo"}})
    assert [(f.rule_id, f.symbol) for f in hits] == [("LOG_WHOLE_POJO", "black (BlackList)")]


@pytest.mark.parametrize("value", ["hex", "base64", "zlib"])
def test_project_source_encoding_rejects_byte_transform_codecs(tmp_path: Path, value):
    """codecs.lookup 认 hex / base64 这类非文本编解码器，但 bytes.decode 遇到非 UTF-8 文件时会抛 LookupError。"""
    cfg = tmp_path / ".slr.json"
    cfg.write_text(json.dumps({"source_encoding": value}), encoding="utf-8")
    with pytest.raises(ValueError, match="source_encoding"):
        _load_project_config(tmp_path, cfg)


def test_unchanged_undecodable_pojo_is_recorded_in_diff_mode(tmp_path: Path):
    """diff 模式会索引未变更的 POJO：它解不开时基于注释的敏感度会静默丢失，同样要记 failure。"""
    repo = _git_repo(tmp_path)
    dto = repo / "src/main/java/dto/UserDTO.java"          # 已提交、本次未变更、解不开
    dto.parent.mkdir(parents=True)
    dto.write_bytes(b'package dto;\npublic class UserDTO {\n    /** ' + _UNDECODABLE + b' */\n    private String remark;\n}\n')
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "dto"],
                   check=True, capture_output=True)
    svc = repo / "src/main/java/svc/Svc.java"              # 未跟踪 → 进 diff
    svc.parent.mkdir(parents=True)
    svc.write_text('package svc;\nimport dto.UserDTO;\npublic class Svc { void f(UserDTO user) { log.info("u={}", user); } }\n',
                   encoding="utf-8")
    report = run_scan(repo, skip_comments=True)
    assert [(f.step, f.file) for f in report.failures] == [("source_decode", "src/main/java/dto/UserDTO.java")]


def test_merge_llm_honours_project_source_encoding(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(java_parser, "FALLBACK_ENCODINGS", java_parser.FALLBACK_ENCODINGS)   # 进程级设置，测完还原
    """merge-llm 是独立进程：项目声明的编码要随 findings.json 带过去，否则补漏发现的代码片段是乱码。"""
    repo = tmp_path / "repo"
    dto = repo / "src/main/java/dto/UserDTO.java"
    dto.parent.mkdir(parents=True)
    dto.write_bytes("package dto;\npublic class UserDTO {\n    /** 用戶登入密碼 */\n    private String mima;\n}\n".encode("big5"))
    meta = ScanMeta("repo", "main", "diff", "t", 1, 1, 0, [], "PASS", repo_root=str(repo), source_encoding="big5")
    payload = {"verdicts": [], "new_findings": [
        {"file": "src/main/java/dto/UserDTO.java", "line": 4, "symbol": "UserDTO.mima", "severity": "P0"},
    ]}
    report, _, _ = merge_llm_results(ReportData(meta), payload)
    assert "用戶登入密碼" in "\n".join(part["code"] for part in report.findings[0].snippet)
