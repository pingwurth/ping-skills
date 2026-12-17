"""第五轮 max 审查的回归测试（两条 important 是第四轮回修带出来的回归，另有多条旧问题）。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import slr.engine as engine
import slr.java_parser as java_parser
import slr.scanners.comment_scan as cs
from slr.dictionary import load_catalog
from slr.engine import _is_excluded_path, _load_project_config, _project_config_note, run_scan
from slr.git_diff import resolve_repo
from slr.java_parser import parse_java_source
from slr.llm_bridge import merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html
from slr.scanners.comment_scan import scan_pojo_comments
from test_ensure_checkstyle import _scripts_without_jar  # noqa: E402  (辅助：拷一份不带 jar 的 scripts/)
from slr.scanners.log_scan import load_log_config, scan_logs
from test_ensure_checkstyle import GOOD_JAR, ensure, skill  # noqa: F401  (fixture：jar 目录、SHA256 基线、下载命令替身)
from test_fourth_review import _plain_repo, _LOG
from js_harness import NODE, run_report_js

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SKILL_MD = (SCRIPTS_DIR.parent / "SKILL.md").read_text(encoding="utf-8")


def _commit(repo: Path, path: Path, text: str, message: str = "wip") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", message], check=True, capture_output=True)


def _rule(fid: str, **kw) -> Finding:
    fields = dict(rule_id="FIELD_SENSITIVE", severity="P1", file="src/A.java", line=3, symbol="U.pwd")
    fields.update(kw)
    return Finding(fid, fields.pop("rule_id"), "field", fields.pop("severity"), "C2", "", "high", fields.pop("file"),
                   fields.pop("line"), 3, fields.pop("symbol"), "r", "f", **fields)


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ---- important：第四轮回修带出来的回归 --------------------------------------------------

def test_ensure_checkstyle_survives_an_ascii_stdout(tmp_path: Path):
    """`slr.py` 已经防了 PYTHONIOENCODING=ascii 的 CI，这个脚本还没防：打印中文结果时崩成回溯 + 退出码 1，
    而 SKILL.md 第 0 步靠的是它「永远以 0 退出、不中断流程」的承诺。"""
    scripts = _scripts_without_jar(tmp_path)             # 不带 jar、地址换成假地址：走「拿不到只提示」分支，输出里全是中文
    cli = scripts / "ensure_checkstyle.py"
    cli.write_text(re.sub(r"^CHECKSTYLE_URL = .*$", 'CHECKSTYLE_URL = "https://example.invalid/x.jar"',
                          cli.read_text(encoding="utf-8"), flags=re.M), encoding="utf-8")

    r = subprocess.run(
        [sys.executable, str(cli)], capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )

    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr
    assert "[WARN]" in r.stdout


def test_a_fully_qualified_type_picks_that_package_s_pojo(tmp_path: Path):
    """文件自己的包里有个同名但干净的 UserDO，代码用全限定名引用另一个包里带敏感字段的 UserDO：
    按「同包优先」把 UserDO 从索引里摘掉，这条整对象泄露就丢了（第四轮之前是报的）。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "a/src/main/java/a/UserDO.java", "package a;\npublic class UserDO {\n    /** 身份证号 */\n    private String idCard;\n}\n")
    _write(repo, "b/src/main/java/b/UserDO.java", "package b;\npublic class UserDO {\n    private String name;\n}\n")
    _write(repo, "b/src/main/java/b/RepoDTO.java", "package b;\npublic class RepoDTO {\n    private a.UserDO req;\n}\n")
    _write(repo, "b/src/main/java/b/Svc.java", (
        "package b;\npublic class Svc {\n"
        "    void f(a.UserDO req, UserDO own, RepoDTO repo) {\n"
        '        log.info("req={}", req);\n        log.info("own={}", own);\n        log.info("repo={}", repo);\n'
        "    }\n}\n"
    ))

    report = run_scan(repo, skip_comments=True)

    hits = sorted(f.symbol for f in report.findings if f.rule_id == "LOG_WHOLE_POJO")
    assert hits == ["repo (RepoDTO)", "req (UserDO)"], hits            # own 是同包那个干净的 UserDO：不报


def test_qualified_type_in_the_log_scanner_uses_the_named_package():
    src = 'class S {\n    void f(a.UserDO req, b.UserDO other, x.z.UserDO unknown) {\n        log.info("v={} | {} | {}", req, other, unknown);\n    }\n}\n'
    by_package = {"UserDO": {"a": {"idCard"}, "b": set()}}

    findings = scan_logs("A.java", src, load_catalog(), load_log_config(), {"UserDO": {"idCard"}}, None, pojo_by_package=by_package)

    assert [f.symbol for f in findings if f.rule_id == "LOG_WHOLE_POJO"] == ["req (UserDO)"]
    # b.UserDO 明确是干净的那个：不报。x.z 不在仓内定义里：写明了包名就以它为准，是仓库外的类，不报
    # （第九轮之前这里退回本文件的视图，仓库外的对象背上了同名 POJO 的敏感字段）


# ---- 静默漏报 / 误报的旧问题 -------------------------------------------------------------

@pytest.mark.parametrize("setting", ["diff.noprefix", "diff.mnemonicPrefix"])
def test_repo_diff_prefix_settings_do_not_blank_the_added_line_map(tmp_path: Path, setting):
    """仓库配了 diff.noprefix / mnemonicPrefix：`+++` 头没有 b/ 前缀，新增行号表整个是空的，
    每个文件都被当成「纯重命名」——加了 log.info(password) 也扫出零发现、退 0。"""
    repo = _plain_repo(tmp_path / "repo")
    _commit(repo, repo / "src/main/java/svc/A.java", "class A {}\n")
    _write(repo, "src/main/java/svc/A.java", _LOG.decode())
    subprocess.run(["git", "-C", str(repo), "config", setting, "true"], check=True)

    report = run_scan(repo, skip_comments=True)

    assert [(f.rule_id, f.line) for f in report.findings] == [("LOG_SENSITIVE_VAR", 1)], report.findings


def test_a_line_added_right_above_a_class_annotation_does_not_pull_the_class_into_the_diff(tmp_path: Path):
    """类上方紧挨着加一个空行：这个类一行没动，不该被扫。窗口多算了一行，会报出假的 TOSTRING_MISSING P1。"""
    repo = _plain_repo(tmp_path / "repo")
    before = "package dto;\nclass A {\n    private String remarkA;\n}\n@Data\nclass B {\n    private String password;\n}\n"
    _commit(repo, repo / "src/main/java/dto/PairDTO.java", before)
    _write(repo, "src/main/java/dto/PairDTO.java", before.replace("}\n@Data", "}\n\n@Data").replace(
        "    private String remarkA;\n", "    private String remarkA;\n    private String remarkB;\n"))
    assert [f.symbol for f in run_scan(repo, full_scan=True, skip_comments=True).findings if f.rule_id == "TOSTRING_MISSING"] == ["B"]

    diff = run_scan(repo, skip_comments=True)

    assert [f.symbol for f in diff.findings if f.rule_id.startswith("TOSTRING")] == []


def test_c_style_array_declarator_with_a_space_keeps_the_field():
    """`private String cardNo [];`：括号前多一个空格，整个字段连同注解、注释一起被丢掉。"""
    src = (
        "public class U {\n"
        "    @ToString.Exclude\n"
        "    private String cardNo [];\n"
        "    private String names[] , other [] = x;\n"
        "}\n"
    )

    fields = parse_java_source(src)[0].fields

    assert [(f.name, f.type_name) for f in fields] == [("cardNo", "String"), ("names", "String"), ("other", "String")]


def test_a_slash_slash_inside_a_string_literal_is_not_a_field_comment():
    """字面量里的 `//密码`（声明续行、分号在下一行）被当成了行尾注释：捏造出 FIELD_COMMENT_SENSITIVE P1。"""
    src = 'class U {\n    private String memo = "a",\n            remark = "//密码"\n            ;\n}\n'

    fields = parse_java_source(src)[0].fields

    assert (fields[1].name, fields[1].comment) == ("remark", "")
    ok = 'class U {\n    private String memo = "a"; // 备注\n}\n'
    assert parse_java_source(ok)[0].fields[0].comment == "备注"            # 真正的行尾注释照常取到


def test_dotted_annotation_names_do_not_trigger_exponential_backtracking():
    """`@a.a.a….NotSchema(x = 1)`：正则里的 `([\\w.]+\\.)*` 在失败时枚举 2^n 种切分，三十来个点就卡死扫描。"""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import time\n"
        "from slr.java_parser import extract_doc_annotation_text as f\n"
        "ann = '@' + '.'.join(['a'] * 40) + '.NotSchema(x = 1)'\n"
        "t = time.perf_counter(); assert f([ann]) == ''; print(time.perf_counter() - t)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(SCRIPTS_DIR)], capture_output=True, text=True, timeout=20)

    assert proc.returncode == 0, proc.stderr                              # 旧代码：超时被杀
    assert float(proc.stdout) < 0.5


def test_exclude_patterns_are_case_sensitive_on_every_platform(monkeypatch):
    """fnmatch 只在 Windows 上折叠大小写：同一份 .slr.json 的 exclude_paths 在两个平台上效果不一样。"""
    monkeypatch.setattr(engine.fnmatch.os.path, "normcase", str.lower)        # 模拟 Windows

    assert _is_excluded_path("Config/Legacy/X.java", ["Config/Legacy/*"])
    assert not _is_excluded_path("config/legacy/X.java", ["Config/Legacy/*"])


def test_repo_root_under_a_non_utf8_directory_is_resolved_to_the_real_path(tmp_path: Path):
    base = os.fsencode(str(tmp_path)) + b"/caf\xe9"
    repo = os.fsdecode(base) + "/repo"
    _plain_repo(Path(repo))

    resolved = resolve_repo(Path(repo))

    assert resolved.is_dir() and os.fsencode(resolved) == base + b"/repo"


def test_comment_findings_use_display_names_for_the_diff_line_filter(tmp_path: Path, monkeypatch):
    """文件名里带 `%`：可显示名是 `%25`，注释检查却拿原始名字去查新增行表——查不到，整份文件的旧字段全被当成新增。"""
    (tmp_path / "src/main/java/dto").mkdir(parents=True)
    (tmp_path / "src/main/java/dto/Pay50%DTO.java").write_text(
        "package dto;\npublic class Pay50DTO {\n    private String a;\n    private String b;\n    private String c;\n}\n", encoding="utf-8")
    _stub_checkstyle(monkeypatch, {"Pay50%DTO.java": [4, 5, 6]})
    display = "src/main/java/dto/Pay50%25DTO.java"

    findings, failures = scan_pojo_comments(tmp_path, [display], {display: {5}})

    assert [(f.file, f.line) for f in findings] == [(display, 5)] and failures == []


def test_doctor_reports_broken_environment_as_fail_instead_of_crashing(monkeypatch):
    """词典读不了、git 卡死超过 30 秒：doctor 的契约是只有 0 和 2，不能带着回溯以 1 退出。"""
    import slr.doctor as doctor

    def unreadable(path):
        raise OSError("denied")

    monkeypatch.setattr(doctor, "load_word_set", unreadable)
    assert doctor.run_doctor(Path(".")) == 2
    monkeypatch.undo()
    monkeypatch.setattr(doctor, "resolve_repo", lambda p: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 30)))
    assert doctor.run_doctor(Path(".")) == 2


# ---- 孤立代理字符：LLM 载荷与嵌套的配置值 --------------------------------------------------

def test_lone_surrogates_in_the_llm_payload_do_not_crash_the_save(tmp_path: Path):
    """裁决理由 / 补漏字段里写了 `\\ud800`：json.loads 照收，存盘时 UnicodeEncodeError——整批仲裁以 2 退出。"""
    report = ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(tmp_path)), [_rule("SLR-1")])
    payload = {
        "verdicts": [{"id": "SLR-1", "verdict": "false_positive", "reason": "\ud800"}],
        "new_findings": [{"file": "src/A.java", "line": 3, "symbol": "U.\ud800", "severity": "P0", "reason": "\ud800x"}],
    }

    merged, verdicts, added = merge_llm_results(report, payload, repo_path=tmp_path)
    merged.save(tmp_path / "findings.json")

    saved = {f.id: f for f in ReportData.load(tmp_path / "findings.json").findings}
    assert (verdicts, added) == (1, 1) and saved["SLR-1"].verdict_reason == "�"
    assert "�" in saved[next(i for i in saved if i != "SLR-1")].symbol       # 补漏发现里的代理字符也被换掉


def test_nested_config_values_with_undecodable_characters_are_rejected(tmp_path: Path):
    """顶层字符串查了，嵌套在对象里的没查：照样进 config_note，扫描跑完才在存盘时炸。"""
    cfg = tmp_path / ".slr.json"
    cfg.write_text('{"note": {"a": "\\ud800"}}', encoding="utf-8")

    with pytest.raises(ValueError, match="note"):
        _load_project_config(tmp_path, cfg)


# ---- 报告：复核痕迹与「已复核」状态的范围 --------------------------------------------------

def _card_html(meta: ScanMeta, findings: list[Finding], tmp_path: Path) -> str:
    return run_report_js(render_html(ReportData(meta, findings)), (
        'process.stdout.write(JSON.stringify({card: document.getElementById("listRoot").innerHTML}));'
    ), tmp_path)["card"]


@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_confirmed_verdicts_leave_a_trace_on_the_card(tmp_path: Path):
    """裁定「确认成立」和「open + 意见」在页面上没有任何痕迹：看报告的人分不出「复核过确认」和「没看过」。"""
    confirmed = _rule("SLR-A", verdict="confirmed", verdict_reason="确实是明文手机号")
    reasoned = _rule("SLR-B", file="src/B.java", line=4, verdict="open", verdict_reason="疑似拼音命名")
    untouched = _rule("SLR-C", file="src/C.java", line=5)

    html = _card_html(ScanMeta("demo", "main", "diff", "t", 3, 3, 0, [], "WARN"), [confirmed, reasoned, untouched], tmp_path)

    assert "确实是明文手机号" in html and "确认成立" in html
    assert "疑似拼音命名" in html


@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_checked_state_is_scoped_to_the_repository_not_its_directory_name(tmp_path: Path):
    """两个仓库的目录都叫 service、发现 id 相同：按目录名存的「已复核」会串，第二份报告里的 P1 看着像已经处理过。"""
    tail = "const keys = []; localStorage.setItem = (k, v) => keys.push(k); saveChecked(); process.stdout.write(JSON.stringify(keys));"

    def storage_key(**kw) -> str:
        return run_report_js(render_html(ReportData(ScanMeta("service", "main", "diff", "t", 0, 0, 0, [], "PASS", **kw), [])), tail, tmp_path)[0]

    assert storage_key(repo_key="111111111111") != storage_key(repo_key="222222222222")
    assert storage_key().endswith("service")                             # 旧的 findings.json 没带 repo_key：退回目录名


def test_scan_meta_carries_a_repo_key_that_does_not_reveal_the_path(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")

    meta = run_scan(repo, skip_comments=True).meta

    assert re.fullmatch(r"[0-9a-f]{12}", meta.repo_key) and str(tmp_path) not in meta.repo_key


# ---- LLM 补漏的路径归一 ------------------------------------------------------------------

def test_llm_finding_paths_are_normalised_before_the_id_is_computed(tmp_path: Path):
    """同一个位置写成 `./src/A.java`、`src//A.java`、绝对路径：三种拼法三个 id，合并几轮就攒出三份重复；
    绝对路径还会把扫描机的目录结构带进拿去分享的报告。"""
    base = {"line": 3, "symbol": "U.mima", "severity": "P0"}
    report = ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "PASS", repo_root=str(tmp_path)), [])
    for file in ("src/A.java", "./src/A.java", "src//A.java", str(tmp_path / "src/A.java")):
        report, _, _ = merge_llm_results(report, {"new_findings": [{**base, "file": file}]}, repo_path=tmp_path)

    assert [(f.file, f.source) for f in report.findings] == [("src/A.java", "llm")]


def test_config_note_does_not_expose_an_out_of_repo_config_path(tmp_path: Path):
    """`--config /home/ping/secret/bank-audit-rules.json`（仓库之外）：这个绝对路径被原样写进 CONFIG: 行和 report.html。"""
    repo = _plain_repo(tmp_path / "repo")
    config = tmp_path / "secret" / "bank-audit-rules.json"
    config.parent.mkdir()
    config.write_text("{}", encoding="utf-8")

    note = _project_config_note(repo, config, {"whitelist": []}, "HEAD")

    assert "bank-audit-rules.json" in note and "secret" not in note and "仓库外" in note


# ---- 进程级状态的还原 -------------------------------------------------------------------

def test_scan_and_merge_restore_the_process_wide_fallback_encodings(tmp_path: Path, monkeypatch):
    """兜底编码是进程级全局变量，按被扫仓库设了之后不还原：同一进程里后面的解码悄悄用上一个仓库的编码。"""
    monkeypatch.setattr(java_parser, "FALLBACK_ENCODINGS", ("gb18030",))
    repo = _plain_repo(tmp_path / "repo")
    (repo / ".slr.json").write_text('{"source_encoding": "big5"}', encoding="utf-8")

    run_scan(repo, skip_comments=True)
    assert java_parser.FALLBACK_ENCODINGS == ("gb18030",)

    meta = ScanMeta("demo", "main", "diff", "t", 0, 0, 0, [], "PASS", repo_root=str(repo), source_encoding="big5")
    merge_llm_results(ReportData(meta, []), {"verdicts": [], "new_findings": []}, repo_path=repo)
    assert java_parser.FALLBACK_ENCODINGS == ("gb18030",)


# ---- Checkstyle 安装的并发窗口 -----------------------------------------------------------

def test_only_a_verified_download_reaches_the_official_path(skill, capsys, monkeypatch):
    """先校验临时文件再上正式路径：正式路径上只会出现校验过的内容，并发跑着的 scan 不会读到坏 jar。"""
    jar, install, calls = skill
    events: list[tuple[str, str]] = []
    real_verify, real_link = cs.verify_checkstyle_jar, os.link
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda *a, **k: (events.append(("verify", str(a[0]) if a else "")), real_verify(*a, **k))[1])
    monkeypatch.setattr(ensure.os, "link", lambda src, dst: (events.append(("link", "")), real_link(src, dst))[1])
    install({"wget": 0, "curl": 0})

    code, out = _run_ensure(capsys)

    assert code == 0 and "[OK]" in out and jar.is_file()
    verified_part = [i for i, (kind, path) in enumerate(events) if kind == "verify" and path.endswith(".part")]
    assert verified_part and verified_part[0] < events.index(("link", "")), events


def test_fallback_without_hardlinks_never_clobbers_another_process_s_jar(skill, capsys, monkeypatch):
    """文件系统不支持硬链接时退回 os.replace：不能无条件覆盖——别的进程刚装好的 jar 会被换掉，校验失败后还被删掉。"""
    jar, install, calls = skill
    replaced: list[str] = []

    def racing_link(src, dst):
        jar.write_bytes(GOOD_JAR)                      # 另一个进程在我 link 之前装好了（校验过的）
        raise OSError(1, "Operation not permitted")    # 这个文件系统不支持硬链接

    monkeypatch.setattr(ensure.os, "link", racing_link)
    monkeypatch.setattr(ensure.os, "replace", lambda a, b: replaced.append(str(b)))
    install({"wget": 0, "curl": 0})

    code, out = _run_ensure(capsys)

    assert replaced == [] and code == 0 and "[OK]" in out and "已存在" in out


def test_fallback_without_hardlinks_still_installs_when_nobody_else_did(skill, capsys, monkeypatch):
    jar, install, calls = skill
    monkeypatch.setattr(ensure.os, "link", lambda src, dst: (_ for _ in ()).throw(OSError(1, "Operation not permitted")))
    install({"wget": 0, "curl": 0})

    code, out = _run_ensure(capsys)

    assert code == 0 and "[OK]" in out and jar.read_bytes() == GOOD_JAR


def _stub_checkstyle(monkeypatch, lines_by_name: dict[str, list[int]]) -> None:
    """假的 Checkstyle：对每个文件按 lines_by_name 报「缺 Javadoc」。"""
    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda: (True, "ok"))
    monkeypatch.setattr(cs.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, stdout="".join(f"[ERROR] {f}:{ln}:5: Missing a Javadoc comment. [JavadocVariable]\n"
                               for f in cmd if f.endswith(".java") for ln in lines_by_name.get(os.path.basename(f), [])), stderr=""))


def _run_ensure(capsys) -> tuple[int, str]:
    code = ensure.main()
    return code, capsys.readouterr().out


# ---- 文档 -------------------------------------------------------------------------------

def test_quick_start_does_not_pass_a_cwd_relative_config_path():
    """SKILL.md 自己禁止 cd 进目标仓库，快速上手却写 `--config .slr.json`：相对的是工作区，照着抄会直接退 2。"""
    assert "--config .slr.json" not in SKILL_MD
    assert "--config <目标仓库路径>/.slr.json" in SKILL_MD
