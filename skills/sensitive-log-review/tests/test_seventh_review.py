"""第七轮 max 审查的回归测试：两条 important 是第五、六轮回修带出来的（行尾注释的引号判断、重报时的 JR/T 分类），
另两条是第五轮新功能的边角（旧格式的 findings.json、「已复核」勾选换了存储 key）；
末尾是四条旧问题（doctor 遇符号链接环、路径里的 .. 段、粘连的数组括号、JVM 打不开的仓库路径）。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.scanners.comment_scan as cs
from js_harness import NODE, _STUB
from slr.engine import run_scan
from slr.java_parser import parse_java_source
from slr.llm_bridge import _normalised_path, merge_llm_results
from slr.models import Finding, ReportData, ScanMeta
from slr.report import render_html
from test_fourth_review import _plain_repo

SLR = Path(__file__).resolve().parents[1] / "scripts" / "slr.py"


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _trailing_comment(declaration: str) -> str:
    return parse_java_source("package dto;\npublic class CardDTO {\n    " + declaration + "\n}")[0].fields[0].comment


# ---- important：第五、六轮回修带出来的 ------------------------------------------------------

@pytest.mark.parametrize("declaration", [
    'private String remark; /* 卡号" */ // 银行卡号',               # 同行块注释里的引号
    'private String tpl = """ " """; // 密码',                     # 单行文本块：七个引号
    "private char[] seps = {'\\'', '\"'}; // 支付密码",              # 字符字面量里的引号
    'private String s = "a\\"//b"; // 支付密码',                    # 转义出来的引号（守卫）
    'private String u = "/*"; // 支付密码',                         # 字符串里的 /* 不是块注释（守卫）
    "private String v = '//'; // 支付密码",                         # 字符字面量里的 //（守卫）
], ids=["block-comment", "text-block", "char-literals", "escaped-quote", "slash-star-in-string", "slash-slash-in-char"])
def test_a_trailing_comment_is_read_even_when_quotes_appear_earlier_on_the_line(declaration: str):
    """行尾 `//` 是不是注释，只该由「它前面停没停在没闭合的字面量里」决定；同行闭合的块注释、文本块里的引号不算数。"""

    assert _trailing_comment(declaration) == declaration.rsplit("// ", 1)[1]


def test_a_double_slash_inside_an_open_string_is_not_a_comment():
    """第五轮加引号判断就是为了这个：声明续行、分号在下一行时掩码行尾也是空的，`//` 其实在字符串里。"""
    source = 'package dto;\npublic class CardDTO {\n    private String remark = "//密码"\n        ;\n}\n'

    assert parse_java_source(source)[0].fields[0].comment == ""


def test_fields_with_quotes_earlier_on_their_line_keep_their_comment_through_the_engine(tmp_path: Path):
    """解析器丢了注释，连锁的是 FIELD_COMMENT_SENSITIVE 漏报、POJO 敏感标签消失：门禁从 BLOCKED 掉到 WARN。"""
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", (
        "package dto;\n\n@lombok.Data\npublic class CardDTO {\n"
        '    private String remark; /* 卡号" */ // 银行卡号\n'
        '    private String tpl = """ " """; // 密码\n'
        "    private char[] seps = {'\\'', '\"'}; // 支付密码\n"
        "}\n"))

    report = run_scan(repo, skip_comments=True)

    assert sorted(f.line for f in report.findings if f.rule_id == "FIELD_COMMENT_SENSITIVE") == [5, 6, 7]


def test_a_re_report_that_omits_the_data_level_keeps_the_confirmed_classification(tmp_path: Path):
    """LLM 发现（P1/C3）被裁定「确认」后，同一位置按 P0 重报但没带 data_level：级别升了，JR/T 分类被缺省值降成 C2。"""
    meta = ScanMeta("demo", "main", "full", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(tmp_path))
    item = {"file": "src/A.java", "line": 3, "symbol": "card", "reason": "疑似", "severity": "P2", "data_level": "C1"}
    first, _, _ = merge_llm_results(ReportData(meta, []), {"new_findings": [item]}, repo_path=tmp_path)
    confirmed, _, _ = merge_llm_results(first, {"verdicts": [{"id": first.findings[0].id, "verdict": "confirmed", "reason": "看过"}]})

    omitted, _, _ = merge_llm_results(confirmed, {"new_findings": [{**item, "severity": "P0", "data_level": ""}]}, repo_path=tmp_path)

    assert (omitted.findings[0].severity, omitted.findings[0].data_level) == ("P0", "C1")       # 没给分类：沿用原来的


def test_a_re_report_with_a_valid_data_level_adopts_it(tmp_path: Path):
    meta = ScanMeta("demo", "main", "full", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(tmp_path))
    item = {"file": "src/A.java", "line": 3, "symbol": "card", "reason": "疑似", "severity": "P2", "data_level": "C1"}
    first, _, _ = merge_llm_results(ReportData(meta, []), {"new_findings": [item]}, repo_path=tmp_path)
    confirmed, _, _ = merge_llm_results(first, {"verdicts": [{"id": first.findings[0].id, "verdict": "confirmed", "reason": "看过"}]})

    upgraded, _, _ = merge_llm_results(confirmed, {"new_findings": [{**item, "severity": "P0", "data_level": "C3", "reason": "核实是银行卡号"}]}, repo_path=tmp_path)

    assert (upgraded.findings[0].severity, upgraded.findings[0].data_level) == ("P0", "C3")


# ---- nit：第五轮新功能的边角 ----------------------------------------------------------------

def test_merge_llm_finds_the_repo_behind_an_old_report_whose_path_contains_percent_hex(tmp_path: Path):
    """第五轮之前的 findings.json 把仓库根路径原样存进 meta.repo_root（没有 repo_key）。路径里有字面的 %hh（pct%af）时，
    新版 merge-llm 把它当成可显示名去解码，指向不存在的目录：补漏的片段全空，绝对路径也不归一、机器目录进了报告。"""
    repo = _plain_repo(tmp_path / "pct%af" / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String pwd;\n}\n")
    old_meta = ScanMeta("demo", "main", "diff", "t", 1, 1, 0, ["P0", "P1"], "BLOCKED", repo_root=str(repo))
    old = ReportData(old_meta, [Finding("SLR-A", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "src/main/java/dto/CardDTO.java", 5, 5,
                                       "CardDTO.pwd", "r", "f")])

    merged, _, _ = merge_llm_results(old, {"new_findings": [
        {"file": str(repo / "src/main/java/dto/CardDTO.java"), "line": 5, "symbol": "CardDTO.mark", "severity": "P2", "reason": "探针"}]})

    added = [f for f in merged.findings if f.source == "llm"]
    assert [(f.file, bool(f.snippet)) for f in added] == [("src/main/java/dto/CardDTO.java", True)]


@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_reviewed_checks_saved_before_the_repo_key_are_picked_up_after_rescanning(tmp_path: Path):
    """「已复核」勾选从按目录名存（slr_checked_<repo>）换成按 repo_key 存：技能升级后重扫同一仓库，升级前勾过的要还在。"""
    finding = Finding("SLR-X1", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "a/A.java", 3, 3, "U.pwd", "r", "f")
    before = render_html(ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "WARN"), [finding]))
    after = render_html(ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "WARN", repo_key="abc123def456"), [finding]))
    script = lambda html: html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    harness = tmp_path / "harness.js"
    harness.write_text(
        _STUB + "const store = {}; globalThis.localStorage = { getItem: k => (k in store ? store[k] : null), setItem(k, v) { store[k] = String(v); } };\n"
        "const out = [];\n"
        + "(function(){\n" + script(before) + "\nstate.checked['SLR-X1'] = true; saveChecked(); out.push(Object.keys(store));\n})();\n"
        + "(function(){\n" + script(after) + "\nout.push(state.checked['SLR-X1'] === true, store['slr_checked_abc123def456'] !== undefined);\n})();\n"
        + "process.stdout.write(JSON.stringify(out));\n", encoding="utf-8")

    result = subprocess.run([NODE, str(harness)], capture_output=True, text=True, timeout=30)

    assert result.returncode == 0, result.stderr
    assert __import__("json").loads(result.stdout) == [["slr_checked_demo"], True, True]      # 旧 key 存的勾选读得到，并搬到了新 key


# ---- 旧问题：doctor 遇到解析不了的仓库路径 ---------------------------------------------

def test_an_unresolvable_repo_path_is_reported_cleanly_by_doctor_and_scan(tmp_path: Path):
    """#3 `-r` 指向自己的符号链接：Python 3.12 及以前 `Path.resolve()` 抛 RuntimeError，doctor 带回溯、exit 1
    （文档写的是只有 0 和 2）。在共用的 resolve_repo 里按「目录不存在」处理，两个入口一起好。"""
    loop = tmp_path / "loop"
    os.symlink("loop", loop)

    doctor = subprocess.run([sys.executable, str(SLR), "doctor", "-r", str(loop)], capture_output=True, text=True)
    scan = subprocess.run([sys.executable, str(SLR), "scan", "--repo", str(loop), "-o", str(tmp_path / "out")], capture_output=True, text=True)

    assert (doctor.returncode, "Traceback" in doctor.stderr, "[WARN] Repo:" in doctor.stdout) == (0, False, True)
    assert (scan.returncode, "Traceback" in scan.stderr) == (2, False)
    # 路径明明存在：resolve() 会抛的 Python 上要说「解析不了」并带上原因；不抛的版本上 is_dir() 为假，只能按目录不存在报
    try:
        loop.resolve()
        wording = "目录不存在"
    except RuntimeError:
        wording = "目录解析不了"
    assert wording in scan.stderr and (wording == "目录不存在" or "Symlink loop" in scan.stderr)


# ---- 旧问题：LLM 写的路径里的 . 和 .. 段 --------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("src/../src/main/java/svc/A.java", "src/main/java/svc/A.java"),       # .. 段
    ("src/./dto/A.java", "src/dto/A.java"),                               # 中间的 . 段
    ("src/main/java/svc/A.java/", "src/main/java/svc/A.java"),             # 结尾的斜杠
    ("./src//main/java/svc/A.java", "src/main/java/svc/A.java"),           # 开头的 ./、重复的 /（原有行为）
    ("", ""),                                                             # 空路径还是空的：调用方按「格式不完整」跳过
    ("../outside/A.java", ""),                                             # 爬出仓库的相对路径等于没给：调用方按「格式不完整」跳过（第九轮之前原样入库）
    ("/etc/passwd", "/etc/passwd"),                                       # 仓库外的绝对路径同上
    (r"C:\work\repo\src\A.java", "src/A.java"),                           # 盘符开头的绝对路径（仓库在 C:/work/repo）
    (r"C:\work\repo\src\..\src\A.java", "src/A.java"),                # 盘符开头的绝对路径里的 .. 段也要折叠
], ids=["dotdot", "middle-dot", "trailing-slash", "leading-dot", "empty", "outside-relative", "outside-absolute", "windows-drive", "windows-drive-dotdot"])
def test_llm_path_spellings_fold_to_one_location(raw: str, expected: str):
    root = Path("/work/repo")

    assert _normalised_path(raw, Path("C:/work/repo") if raw.startswith("C:") else root) == expected


def test_three_spellings_of_one_path_merge_into_one_finding(tmp_path: Path):
    """同一个 file:line:symbol，LLM 写了三种拼法：只能是一条发现，不能多出一条活跃项重复计入报告和 PR 摘要。"""
    repo = _plain_repo(tmp_path / "repo")
    meta = ScanMeta("demo", "main", "full", "t", 1, 1, 0, ["P0", "P1"], "PASS", repo_root=str(repo))
    item = {"file": "src/A.java", "line": 7, "symbol": "svc.pwd", "reason": "r", "severity": "P2"}
    spellings = ["src/A.java", "./src//A.java", "src/../src/A.java"]

    merged, _, added = merge_llm_results(ReportData(meta, []), {"new_findings": [{**item, "file": f} for f in spellings]}, repo_path=repo)

    assert (added, [f.file for f in merged.findings]) == (1, ["src/A.java"])


# ---- 旧问题：粘连的数组括号 ----------------------------------------------------------

@pytest.mark.parametrize("declaration, names", [
    ("private String pwdMarks [][] = new String[3];", ["pwdMarks"]),
    ("private String names [][];", ["names"]),
    ("private java.util.List<String>[] cache [][];", ["cache"]),
    ("private String marks[][][];", ["marks"]),
    ("private String a [] = new String[1];", ["a"]),
    ("private String b [] [] = new String[2][2];", ["b"]),
    ("private String c[];", ["c"]),
    ("int a, b [][], c;", ["a", "b", "c"]),
], ids=["2d-glued", "2d-glued-field", "generic-2d", "3d-glued", "1d-spaced", "2d-spaced", "1d-attached", "multi-declarator"])
def test_c_style_array_declarators_keep_their_field(declaration: str, names: list[str]):
    """`String names [][]` 的括号粘成一个 token：以前整个字段被静默丢掉，FIELD_SENSITIVE / toString 联动都看不见它。"""

    assert [f.name for f in parse_java_source("public class X {\n    " + declaration + "\n}")[0].fields] == names


def test_a_c_style_array_field_is_still_a_sensitive_field_through_the_engine(tmp_path: Path):
    repo = _plain_repo(tmp_path / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String idCard [][];\n}\n")

    report = run_scan(repo, skip_comments=True)

    assert [(f.file, f.line) for f in report.findings if f.rule_id == "FIELD_SENSITIVE"] == [("src/main/java/dto/CardDTO.java", 5)]


# ---- 旧问题：JVM 打不开的仓库路径 ------------------------------------------------------

def _fake_checkstyle(monkeypatch, run) -> None:
    monkeypatch.setattr(cs.shutil, "which", lambda name: "/usr/bin/java")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", Path(__file__))
    monkeypatch.setattr(cs, "verify_checkstyle_jar", lambda: (True, "ok"))
    monkeypatch.setattr(cs.subprocess, "run", run)


def _repo_under_non_utf8_dir(tmp_path: Path) -> Path:
    repo = tmp_path / os.fsdecode(b"fix\xff5")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\npublic class CardDTO {\n    private String remark;\n}\n")
    return repo


def test_a_repo_under_a_path_the_jvm_cannot_open_is_checked_through_ascii_copies(tmp_path: Path, monkeypatch):
    """仓库根目录的字节 JVM 按当前区域设置解不了：以前 Checkstyle 一个文件都打不开，记成 <checkstyle> 环境失败，每次 scan 都 exit 2
    （这类仓库在 CI 上永远过不了）；第八轮改成送检前问 JVM 的字符集、预测打不开的就跳过并记一条 failure。现在不去猜 JVM 的编码：
    非 ASCII 路径的文件复制到纯 ASCII 的临时目录里去查，发现映射回原路径——注释检查照常产出，没有跳过记录，副本查完就删。"""
    repo = _repo_under_non_utf8_dir(tmp_path)
    _write(repo, "src/main/java/dto/OtherDTO.java", "package dto;\n\npublic class OtherDTO {\n    private String remark;\n}\n")
    work_dirs: list[Path] = []

    def run(cmd, **kw):
        paths = [a for a in cmd[4:] if a.endswith(".java")]
        assert all(p.isascii() for p in paths), paths                 # 交给 Checkstyle 的全是 ASCII 路径
        work_dirs.extend({Path(p).parent for p in paths})
        return subprocess.CompletedProcess(cmd, 1, stdout="".join(f"[ERROR] {p}:3:5: 缺少 Javadoc 。 [JavadocVariable]\n" for p in paths), stderr="")

    _fake_checkstyle(monkeypatch, run)

    findings, failures = cs.scan_pojo_comments(repo, ["src/main/java/dto/CardDTO.java", "src/main/java/dto/OtherDTO.java"], None)

    assert sorted(f.file for f in findings) == ["src/main/java/dto/CardDTO.java", "src/main/java/dto/OtherDTO.java"] and failures == []
    assert len(work_dirs) == 1 and not work_dirs[0].exists()          # 副本目录查完就删


def test_a_file_that_cannot_be_copied_is_skipped_with_a_record_and_the_rest_is_checked(tmp_path: Path, monkeypatch):
    """副本做不出来（文件在列出之后被删了、磁盘满了）：只跳过它、留一条记录，同批其余文件照查；记录里是可显示名。"""
    repo = _repo_under_non_utf8_dir(tmp_path)
    _write(repo, "src/main/java/dto/OtherDTO.java", "package dto;\n\npublic class OtherDTO {\n    private String remark;\n}\n")
    real_copy = shutil.copyfile

    def copy(src, dst):
        if str(src).endswith("OtherDTO.java"):
            raise OSError(28, "No space left on device")
        return real_copy(src, dst)

    _fake_checkstyle(monkeypatch, lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, stdout="".join(f"[ERROR] {p}:3:5: 缺少 Javadoc 。 [JavadocVariable]\n" for p in cmd[4:] if p.endswith(".java")), stderr=""))
    monkeypatch.setattr(cs.shutil, "copyfile", copy)

    findings, failures = cs.scan_pojo_comments(repo, ["src/main/java/dto/CardDTO.java", "src/main/java/dto/OtherDTO.java"], None)

    assert [f.file for f in findings] == ["src/main/java/dto/CardDTO.java"]
    assert [(e.step, e.file) for e in failures] == [("comment_scan", "src/main/java/dto/OtherDTO.java")] and "No space left" in failures[0].reason


def test_a_checkstyle_run_that_fails_for_every_file_is_still_an_environment_failure(tmp_path: Path, monkeypatch):
    """守卫：整批都跑不起来仍然是 <checkstyle> 环境失败、scan exit 2，不会因为换了做法被记成「跳过了几个文件」。"""
    repo = _repo_under_non_utf8_dir(tmp_path)
    _fake_checkstyle(monkeypatch, lambda cmd, **kw: subprocess.CompletedProcess(cmd, 255, stdout="", stderr="Files to process must be specified, found 0."))

    findings, failures = cs.scan_pojo_comments(repo, ["src/main/java/dto/CardDTO.java"], None)

    assert findings == [] and [(e.step, e.file) for e in failures] == [("comment_scan", "<checkstyle>")]


def test_a_comment_check_still_runs_when_the_jvm_can_open_the_repo_paths(tmp_path: Path, monkeypatch):
    """守卫：区域设置的编码和目录名一致的机器上（实测 zh_CN.GBK + GBK 字节的目录名）这些文件本来就能检查，
    换了做法不能反而把它们漏掉；发现落在仓库相对路径上。"""
    repo = _repo_under_non_utf8_dir(tmp_path)
    _write(repo, "src/main/java/dto/OtherDTO.java", "package dto;\n\npublic class OtherDTO {\n    private String remark;\n}\n")
    _fake_checkstyle(monkeypatch, lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, stdout="".join(f"[ERROR] {p}:3:5: 缺少 Javadoc 。 [JavadocVariable]\n" for p in cmd[4:] if p.endswith(".java")), stderr=""))

    findings, failures = cs.scan_pojo_comments(repo, ["src/main/java/dto/CardDTO.java", "src/main/java/dto/OtherDTO.java"], None)

    assert [f.file for f in findings] == ["src/main/java/dto/CardDTO.java", "src/main/java/dto/OtherDTO.java"] and failures == []


_HAS_GBK_LOCALE = shutil.which("locale") is not None and "zh_cn.gbk" in subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.lower()


@pytest.mark.skipif(shutil.which("java") is None or not _HAS_GBK_LOCALE, reason="需要真实 Checkstyle 和 zh_CN.GBK 区域设置")
def test_comment_check_works_where_the_locale_encoding_matches_the_directory_bytes(tmp_path: Path):
    """真 JVM + zh_CN.GBK 区域设置 + GBK 字节的目录名：整条链路本来就是对的（发现落在仓库相对路径上），回修不能弄坏它。"""
    repo = _plain_repo(tmp_path / os.fsdecode(b"gbk\xd6\xd0\xc4\xbf") / "repo")
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String pwd;\n}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANG", "LC_", "PYTHON"))}
    env.update(LANG="zh_CN.GBK", LC_ALL="zh_CN.GBK")
    out = tmp_path / "out"

    proc = subprocess.run([sys.executable, str(SLR), "scan", "--repo", str(repo), "-o", str(out)], capture_output=True, text=True, errors="replace", env=env)

    data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
    assert proc.returncode == 1                                       # 门禁 BLOCKED（P1），不是环境失败
    assert [(f["file"], f["line"]) for f in data["findings"] if f["rule_id"] == "POJO_MISSING_COMMENT"] == [("src/main/java/dto/CardDTO.java", 5)]
    assert data["failures"] == []


_HAS_C_UTF8_LOCALE = shutil.which("locale") is not None and "c.utf8" in subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.lower()


@pytest.mark.skipif(shutil.which("java") is None or not _HAS_C_UTF8_LOCALE, reason="需要真实 Checkstyle 和 C.UTF-8 区域设置")
def test_scan_of_a_repo_under_a_non_utf8_path_checks_comments_too(tmp_path: Path):
    """真 JVM、UTF-8 区域设置、目录名带非 UTF-8 字节：以前注释检查每次记 <checkstyle> 环境失败、scan 固定 exit 2；
    第八轮改成留一条警告级的跳过记录。现在经 ASCII 副本照常检查，发现落在仓库相对路径上，没有失败记录。"""
    repo = _plain_repo(tmp_path / os.fsdecode(b"fix\xff5"))                # 有基准提交；下面的 POJO 是未跟踪的变更
    _write(repo, "src/main/java/dto/CardDTO.java", "package dto;\n\n@lombok.Data\npublic class CardDTO {\n    private String pwd;\n}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANG", "LC_", "PYTHON"))}
    env.update(LANG="C.UTF-8", LC_ALL="C.UTF-8")
    out = tmp_path / "out"

    proc = subprocess.run([sys.executable, str(SLR), "scan", "--repo", str(repo), "-o", str(out)], capture_output=True, text=True, errors="replace", env=env)

    data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
    assert proc.returncode == 1 and "Traceback" not in proc.stderr          # 有 P1 发现所以 BLOCKED，不是环境失败
    assert [(f["rule_id"], f["file"], f["line"]) for f in data["findings"] if f["rule_id"] == "POJO_MISSING_COMMENT"] == [
        ("POJO_MISSING_COMMENT", "src/main/java/dto/CardDTO.java", 5)]
    assert data["failures"] == [] and "[comment_scan]" not in proc.stderr


def test_an_environment_failure_is_not_blamed_on_the_repo_path(tmp_path: Path, monkeypatch):
    """仓库路径带非 UTF-8 字节，但整批 / 抽查失败的原因是别的（这里是 JDK 版本太低）：仍然是环境失败，scan 照旧 exit 2。"""
    repo = _repo_under_non_utf8_dir(tmp_path)
    _fake_checkstyle(monkeypatch, lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="UnsupportedClassVersionError"))

    findings, failures = cs.scan_pojo_comments(repo, ["src/main/java/dto/CardDTO.java"], None)

    assert findings == [] and [(e.step, e.file) for e in failures] == [("comment_scan", "<checkstyle>")]


def _run_storage_scenario(tmp_path: Path, before_html: str, after_html: str, seed: str, tail: str):
    """先跑升级前的报告脚本（seed 预置存储），再跑升级后的报告脚本并执行 tail；返回 tail 输出的 JSON。"""
    import json

    script = lambda html: html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    harness = tmp_path / "harness.js"
    harness.write_text(
        _STUB + "const store = {}; globalThis.localStorage = { getItem: k => (k in store ? store[k] : null), setItem(k, v) { store[k] = String(v); } };\nconst out = [];\n"
        + seed + "\n"
        + "(function(){\n" + script(after_html) + "\n" + tail + "\n})();\n"
        + "process.stdout.write(JSON.stringify(out));\n", encoding="utf-8")
    result = subprocess.run([NODE, str(harness)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(NODE is None, reason="需要 node 执行报告内联脚本")
def test_corrupted_legacy_checked_state_is_not_copied_into_the_new_key(tmp_path: Path):
    """旧 key 里是坏 JSON：不搬进新 key（免得留下垃圾），按没有勾选处理。"""
    finding = Finding("SLR-X1", "FIELD_SENSITIVE", "field", "P1", "C2", "", "high", "a/A.java", 3, 3, "U.pwd", "r", "f")
    after = render_html(ReportData(ScanMeta("demo", "main", "diff", "t", 1, 1, 0, [], "WARN", repo_key="abc123def456"), [finding]))

    out = _run_storage_scenario(tmp_path, "", after, "store['slr_checked_demo'] = '{not json';",
                                "out.push(state.checked, store['slr_checked_abc123def456'] === undefined);")

    assert out == [{}, True]
