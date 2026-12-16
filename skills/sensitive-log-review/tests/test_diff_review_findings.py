"""diff-review 评测报出、此前两轮审查没覆盖到的问题的回归测试。"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import pytest

import ensure_checkstyle as ensure
import slr.git_diff as git_diff
import slr.scanners.comment_scan as cs
from js_harness import NODE, run_report_js
from slr.dictionary import load_catalog
from slr.engine import _project_config_note, deduplicate_and_sort
from slr.java_parser import decode_java_source
from slr.llm_bridge import merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html, write_html_report
from slr.scanners.log_scan import load_log_config, scan_logs

SKILL_DIR = Path(__file__).resolve().parent.parent
_SRC = "class X {\n    /** 登录密码 */\n    private String mima;\n    // 中文备注\n}\n"
_POJO = {"UserDO": {"password"}}


def _hits(src: str, pojo: dict | None = None) -> list[str]:
    cfg = load_log_config()
    return sorted(f"{f.rule_id}:{f.severity}" for f in scan_logs("A.java", src, load_catalog(), cfg, pojo or {}))


def _logged(decl: str, pojo: dict | None = None) -> list[str]:
    """方法里声明 decl，紧接着把它记录到日志，返回命中的规则。"""
    # 变量名是初始化式之前最后一个词：泛型实参里有 ", "，不能按空格切
    var = re.search(r"([A-Za-z_$][\w$]*)\s*$", decl.split("=", 1)[0].rstrip(";")).group(1)
    return _hits(f"class S {{\n    void m() {{\n        {decl}\n        log.info(\"v={{}}\", {var});\n    }}\n}}\n", pojo)


def _finding(fid: str, **overrides) -> Finding:
    fields = dict(
        id=fid, rule_id="LOG_SENSITIVE_VAR", category="log", severity="P1", data_level="C2", data_category="敏感",
        confidence="high", file="A.java", line=10, end_line=10, symbol="pwd", reason="r", fix_suggestion="f",
        snippet=[], evidence="e",
    )
    fields.update(overrides)
    return Finding(**fields)


def _meta() -> ScanMeta:
    return ScanMeta(
        repo="r", branch="main", mode="full", timestamp="", duration_ms=0, scanned_java_files=1,
        scanned_pojo_files=0, fail_on=["P0", "P1"], gate_status="WARN",
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True,
    )


def _git_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "A.java").write_text("class A {\n    int x;\n}\n", encoding="utf-8")
    (repo / "Other.java").write_text("class Other { int o; }\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
    ).stdout.strip()
    return repo, base


# ---- 源码解码 -----------------------------------------------------------------

def test_mostly_utf8_file_keeps_its_chinese_comments(tmp_path: Path):
    """UTF-8 文件里混进一个坏字节：只坏那一个字符，不能整份按 GB18030 解成乱码、让注释类规则静默失效。"""
    raw = _SRC.encode("utf-8").replace("中文".encode("utf-8"), b"\xc3\xdc", 1)
    text, replaced = decode_java_source(raw)
    assert "登录密码" in text
    assert not replaced and "�" in text               # 坏字节如实留在原地，不算解不开


def test_utf8_file_with_a_pasted_legacy_comment_line_keeps_the_rest():
    raw = (_SRC * 20).encode("utf-8") + "    // 这是一行从别处粘贴进来的旧编码注释文本内容\n".encode("gbk")
    text = decode_java_source(raw)[0]
    assert text.count("登录密码") == 20 and text.count("中文备注") == 20


def test_legacy_file_with_a_pasted_utf8_line_still_uses_the_fallback():
    """旧编码文件占大头时照旧按兜底编码读：额度按比例算，不是「含合法 UTF-8 片段就算 UTF-8」。"""
    raw = (_SRC * 3).encode("gbk") + "    // 中文备注\n".encode("utf-8")
    text = decode_java_source(raw)[0]
    assert text.count("登录密码") == 3 and text.count("中文备注") == 3   # 末尾那行 UTF-8 的「中文备注」读不出来


def test_legacy_file_with_a_single_chinese_char_is_not_mistaken_for_utf8():
    raw = "// 中\n".encode("gbk")                       # 2 个坏字节：没有「至多 1 个」的额度可占
    assert decode_java_source(raw)[0] == "// 中\n"


def test_legacy_encoded_file_still_uses_the_fallback(tmp_path: Path):
    path = tmp_path / "X.java"
    path.write_bytes(_SRC.encode("gbk"))
    assert "登录密码" in decode_java_source(path.read_bytes())[0]


def test_valid_utf8_and_undecodable_files_are_untouched():
    assert decode_java_source(b"class A {}\n") == ("class A {}\n", False)
    raw = _SRC.encode("utf-8") + "�\n".encode("utf-8")        # 合法 UTF-8 里字面的 U+FFFD 不算解不开
    assert decode_java_source(raw) == (raw.decode("utf-8"), False)
    junk = bytes(range(0x80, 0x100)) * 4                             # GB18030 也解不开的字节汤
    text, replaced = decode_java_source(junk)
    assert replaced and "�" in text


# ---- 日志扫描 -----------------------------------------------------------------

def test_logging_a_non_printing_generic_of_a_pojo_is_not_a_whole_pojo_leak():
    """Comparator<T> / Class<T> / Stream<T> 的 toString() 不打印 POJO 字段，不能当整对象输出。"""
    for decl in (
        "Comparator<UserDO> byAmount = Comparator.comparing(UserDO::getId);",
        "Class<? extends UserDO> dtoClass = UserDO.class;",
        "Function<UserDO, String> fn = UserDO::getName;",
        "Map<String, Comparator<UserDO>> byName = new HashMap<>();",
        "Map<String, Comparator<Class<UserDO>>> nested = new HashMap<>();",
        "Stream<UserDO> stream = list.stream();",
        "Iterator<UserDO> it = list.iterator();",
        "Supplier<UserDO> sup = () -> user;",
        "UserDO[] arr = new UserDO[0];",                 # 数组本身的 toString() 只打印类型和哈希
    ):
        assert _logged(decl, _POJO) == [], decl


def test_logging_a_holder_of_a_pojo_is_still_a_whole_pojo_leak():
    for decl in (
        "List<UserDO> users = new ArrayList<>();",
        "Map<String, UserDO> byId = new HashMap<>();",
        "Map<String, List<UserDO>> byKey = new HashMap<>();",
        "Optional<UserDO> found = Optional.empty();",
        "AtomicReference<UserDO> ref = new AtomicReference<>();",
        "CommonResult<UserDO> result = service.get();",
    ):
        assert "LOG_WHOLE_POJO:P1" in _logged(decl, _POJO), decl


def test_unqualified_safe_name_call_does_not_hide_its_sensitive_argument():
    """接收者可缺省是为了掩码后的 "Y".equals(x)；没有点的裸调用（import static 进来的 matches）不能当成安全包装。"""
    static_import = "import static com.x.TokenUtil.matches;\nclass S {\n    void m(String secretKey) {\n        log.info(\"v={}\", matches(secretKey));\n    }\n}\n"
    assert _hits(static_import) == ["LOG_SENSITIVE_VAR:P0"]
    mid_identifier = "class S {\n    void m(String secretKey) {\n        log.info(\"v={}\", strcontains(secretKey));\n    }\n}\n"
    assert _hits(mid_identifier) == ["LOG_SENSITIVE_VAR:P0"]
    literal_receiver = "class S {\n    void m(String secretKey) {\n        log.info(\"v={}\", \"Y\".equals(secretKey));\n    }\n}\n"
    assert _hits(literal_receiver) == []
    dotted = "class S {\n    void m(String secretKey) {\n        log.info(\"v={}\", TokenUtil.matches(secretKey));\n    }\n}\n"
    assert _hits(dotted) == []                        # 有点的调用沿用原行为


# ---- merge-llm 与去重（去重保留已仲裁项：见 test_slr_v2.py 的 test_dedup_keeps_adjudicated_record_and_sorts_active_first）----

def test_open_finding_is_still_deduplicated():
    """同来源的 open 发现在同一位置仍然合并成一条；规则发现与 LLM 补漏项同位置时各留各的（见 test_fourth_review.py）。"""
    a = _finding("SLR-1", rule_id="LLM_SEMANTIC", source="llm")
    b = _finding("SLR-2", rule_id="LLM_SEMANTIC", source="llm")
    assert len(deduplicate_and_sort([a, b])) == 1                 # 同来源、同位置：仍然只留一条


def test_merging_the_same_payload_twice_does_not_duplicate_a_finding(tmp_path: Path):
    payload = {"new_findings": [{"file": "src/A.java", "line": 3, "symbol": "user", "reason": "x", "severity": "P1"}]}
    first, _, added_first = merge_llm_results(ReportData(_meta(), [], []), payload, repo_path=tmp_path)
    second, _, added_second = merge_llm_results(first, payload, repo_path=tmp_path)
    ids = [f.id for f in second.findings]
    assert (added_first, added_second) == (1, 0)
    assert len(ids) == len(set(ids)) == 1


# ---- 引擎与 git ---------------------------------------------------------------

def _timeout(*_args, **_kwargs):
    raise subprocess.TimeoutExpired(cmd="git", timeout=30)


def test_config_note_says_so_when_the_closing_git_call_fails(tmp_path: Path, monkeypatch):
    """收尾的 git 调用超时：附注只是提示，不能让整个扫描白跑。"""
    import slr.engine as engine
    config = tmp_path / ".slr.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(engine, "is_path_changed_since", _timeout)
    note = _project_config_note(tmp_path, config, {"whitelist": []}, "HEAD")
    assert "无法比对" in note and "whitelist" in note


def test_run_scan_still_returns_a_report_when_the_closing_git_calls_fail(tmp_path: Path, monkeypatch):
    import slr.engine as engine
    repo, _base = _git_repo(tmp_path)
    (repo / ".slr.json").write_text('{"whitelist": []}', encoding="utf-8")     # 空配置 {} 没有附注可言，要非空才走收尾的 git 调用
    monkeypatch.setattr(engine, "_project_config_note", _timeout)
    report = engine.run_scan(repo, full_scan=True)
    assert report.meta.config_note.startswith("项目配置") and "无法比对" in report.meta.config_note


def test_added_line_numbers_are_not_confused_by_exotic_line_separators(tmp_path: Path):
    """diff 正文里的换页符不能让 hunk 窗口提前关闭、把后面的行号算到别的文件头上。"""
    repo, base = _git_repo(tmp_path)
    lines = (repo / "A.java").read_text(encoding="utf-8").split("\n")
    body = [lines[0], "    int a;", "\f int b;", "++ b/Other.java;", lines[1], lines[2], "    int z;"]
    (repo / "A.java").write_text("\n".join(body + lines[3:]), encoding="utf-8")
    _git(repo, "commit", "-q", "-a", "-m", "change")
    assert git_diff.get_added_line_numbers(repo, base) == {"A.java": {2, 3, 4, 7}}


def test_is_path_changed_since_treats_a_git_error_as_changed(monkeypatch):
    class _Failed:
        returncode = 128
        stdout = ""

    monkeypatch.setattr(git_diff, "run_git", lambda *_a, **_k: _Failed())
    assert git_diff.is_path_changed_since(Path("."), "HEAD", ".slr.json") is True


def test_ref_with_a_trailing_newline_is_rejected_at_the_boundary():
    with pytest.raises(ValueError):
        git_diff.validate_ref("main\n")
    assert git_diff.validate_ref("main") == "main"


# ---- 产物写入 -----------------------------------------------------------------

def test_atomic_write_cleans_up_after_a_failed_write(tmp_path: Path):
    from slr.models import atomic_write_text

    with pytest.raises(TypeError):
        atomic_write_text(tmp_path / "report.html", None)      # 写到一半失败：不留半份临时文件
    assert list(tmp_path.iterdir()) == []


def test_findings_and_html_report_share_the_atomic_write(tmp_path: Path, monkeypatch):
    import slr.models as models
    import slr.report as report_mod

    written = []
    monkeypatch.setattr(models, "atomic_write_text", lambda path, text: written.append(path.name))
    monkeypatch.setattr(report_mod, "atomic_write_text", lambda path, text: written.append(path.name))
    ReportData(_meta(), [], []).save(tmp_path / "findings.json")
    write_html_report(ReportData(_meta(), [], []), tmp_path / "report.html")
    assert written == ["findings.json", "report.html"]


# ---- ensure_checkstyle -------------------------------------------------------

def _checkstyle_env(tmp_path: Path, monkeypatch) -> tuple[Path, bytes]:
    jar_dir = tmp_path / "checkstyle"
    jar_dir.mkdir()
    good = b"good-jar-" + bytes(range(256)) * 64
    baseline = jar_dir / "checkstyle-13.7.0-all.jar.sha256"
    baseline.write_text(hashlib.sha256(good).hexdigest() + "\n", encoding="utf-8")
    jar = jar_dir / "checkstyle-13.7.0-all.jar"
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", jar)
    monkeypatch.setattr(cs, "CHECKSTYLE_SHA256", baseline)
    monkeypatch.setattr(ensure, "CHECKSTYLE_DIR", jar_dir)
    monkeypatch.setattr(ensure, "CHECKSTYLE_URL", "https://example.invalid/x.jar")
    return jar, good


def test_concurrent_first_install_keeps_the_jar_another_process_installed(tmp_path: Path, monkeypatch):
    """我下载得慢、别的进程已经装好并校验过：不能覆盖它，更不能在校验失败后把它删掉。"""
    jar, good = _checkstyle_env(tmp_path, monkeypatch)

    def slow_download(_url, dest):
        dest.write_bytes(b"truncated")                 # 我这份是半截的
        jar.write_bytes(good)                          # 期间别的进程装好了
        return ""

    monkeypatch.setattr(ensure, "_download", slow_download)
    assert ensure.ensure_checkstyle().startswith("[OK]")
    assert jar.read_bytes() == good


# ---- 提示语与文档 -------------------------------------------------------------

def test_java_missing_messages_say_when_scan_exits_2(monkeypatch, capsys):
    import slr.doctor as doctor

    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/usr/bin/git" if name == "git" else None)
    monkeypatch.setattr(doctor, "verify_checkstyle_jar", lambda: (True, "ok"))
    doctor.run_doctor(SKILL_DIR)
    java_line = next(line for line in capsys.readouterr().out.splitlines() if "Java" in line)
    assert "[FAIL]" in java_line and "注释检查" in java_line
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "缺 Java 时 `scan` 同样以 2 退出" not in skill_md
    assert "需要做 POJO 注释检查" in skill_md


@pytest.mark.skipif(NODE is None, reason="需要 node")
def test_pr_summary_escapes_outside_code_spans_but_not_inside(tmp_path: Path):
    """代码块里 Markdown 不处理反斜杠转义：转义会原样显示成 "\\_"；代码块之外照旧转义，防止被审代码注入条目 / 注释。"""
    meta = _meta()
    meta.repo = "ping_skills"
    finding = _finding("SLR-1", file="src/User_VO.java", reason="输出 password *明文*")
    tail = (
        'copyText = t => { globalThis.__copied = t; };\n'
        'document.getElementById("copyMdBtn").on_click();\n'
        'process.stdout.write(JSON.stringify({ text: globalThis.__copied }));\n'
    )
    text = run_report_js(render_html(ReportData(meta, [finding], [])), tail, tmp_path)["text"]
    assert "`ping_skills`" in text and "`src/User_VO.java:10`" in text
    assert "\\_" not in text
    assert "输出 password \\*明文\\*" in text


@pytest.mark.skipif(NODE is None, reason="需要 node")
def test_backtick_in_a_file_name_cannot_break_out_of_the_pr_summary_code_span(tmp_path: Path):
    """路径里的反引号用更长的反引号串包住：它断不了代码块，后面的内容也就没法被当成 Markdown / HTML 渲染。"""
    tail = (
        'copyText = t => { globalThis.__copied = t; };\n'
        'document.getElementById("copyMdBtn").on_click();\n'
        'process.stdout.write(JSON.stringify({ text: globalThis.__copied }));\n'
    )
    finding = _finding("SLR-1", file="a`b`c/User.java")
    text = run_report_js(render_html(ReportData(_meta(), [finding], [])), tail, tmp_path)["text"]
    assert "``a`b`c/User.java:10``" in text


def test_skill_md_documents_the_pr_summary_escaping():
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "Markdown / HTML 记号已转义" in skill_md
