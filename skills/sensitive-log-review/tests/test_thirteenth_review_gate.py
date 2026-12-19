"""第十三轮 max 审查里门禁工具和钉值的回归测试（#10 #17 #18 #19）。

#10：钉住的期望行只有规则 / 文件 / 行（合并后的再加裁定和来源），severity / data_level 丢了——m01（重报 P0 不带级别，回填 C1）和
    m02（重报 P0 带 C3）钉得逐字节相同，「重报升级 / 级别回填」等于零断言。钉值行改成 [规则, 文件, 行, severity, data_level]
    （合并后的 [规则, 文件, 行, severity, data_level, 裁定, 来源]），由 tests/gen_corpus_pins.py 按工作区的 emit 输出生成。
#17：命令行子进程那条路比 failures 时不比原因文字，stderr 的兜底也停在第一个冒号；带 exit 的用例只断言 exit。
#18：`--only` 没匹配上任何用例时静默退 0。
#19：两个随机对拍「查了多少份」没有断言，生成器退化成空就空转全绿。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import test_twelfth_review_gate as gate
from test_tenth_review import NEED_JAVA
from test_twelfth_review_gate import REPO, _corpus, _run_main


def _pins() -> dict[str, dict]:
    return dict(gate._ALL_CASES)


# ---- #10：钉住的行带上 severity / data_level --------------------------------------------------------------------


ROW = ["rule_id", "file", "line", "severity", "data_level", "confidence"]                     # 钉住的发现行（合并后的再加 verdict / source）


def test_the_pinned_rows_carry_severity_data_level_and_confidence():
    pins = _pins()

    for name, want in pins.items():
        assert all(len(row) == len(ROW) for row in want["findings"]), name
        assert all(len(row) == len(ROW) + 2 for row in want.get("after_merge", [])), name
    assert sorted(pins) == sorted(c.name for c in _corpus().corpus())      # 第十轮那批也在这里带全字段钉一遍


def _llm_row(name: str) -> dict:
    (row,) = [r for r in _pins()[name]["after_merge"] if r[0] == "LLM_SEMANTIC"]
    return dict(zip(ROW + ["verdict", "source"], row))


def test_rereporting_a_p0_without_a_level_backfills_c1_and_with_a_level_keeps_c3():
    """m01 和 m02 原先钉得逐字节相同：「重报升级 / 级别回填」在钉期望里没有断言。"""
    m01, m02 = _llm_row("m01_rereport_p0_without_level"), _llm_row("m02_rereport_p0_with_level")
    assert (m01["severity"], m01["data_level"], m01["verdict"]) == ("P0", "C1", "confirmed")
    assert (m02["severity"], m02["data_level"], m02["verdict"]) == ("P0", "C3", "confirmed")
    assert {k: v for k, v in m01.items() if k != "data_level"} == {k: v for k, v in m02.items() if k != "data_level"}


def test_an_old_artefact_found_by_location_is_upgraded_to_the_rereported_p0_c3():
    m15 = _llm_row("m15_legacy_found_by_location_upgraded")
    assert (m15["severity"], m15["data_level"], m15["verdict"]) == ("P0", "C3", "open")


def test_the_fixture_pin_comparison_notices_a_changed_severity_or_data_level(monkeypatch, tmp_path: Path):
    """钉值的比对本身要把这两个字段比进去，不然钉了也是摆设。"""
    dc = _corpus()
    real_scan = dc.scan_inproc
    name = "l01_sensitive_var"
    for field, value in (("severity", "P9"), ("data_level", "C9")):
        def changed(tree, case, repo, field=field, value=value):
            out = real_scan(tree, case, repo)
            out["findings"] = [json.dumps(dict(json.loads(r), **{field: value}), sort_keys=True, ensure_ascii=False) for r in out["findings"]]
            return out

        monkeypatch.setattr(dc, "scan_inproc", changed)
        with pytest.raises(AssertionError):
            gate.test_the_corpus_fixtures_behave_as_intended(tmp_path, name, _pins()[name])


# ---- #17：命令行那条路要比失败的原因 ------------------------------------------------------------------------------


def _cli_run(monkeypatch, tmp_path: Path, tag: str, *, report: dict, stderr: str) -> dict:
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "p01_non_utf8_file_name")
    repo = dc.build(case, tmp_path)

    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if "-o" not in cmd:                      # 建基准提交的 git 调用照常跑（上一次调用打上的补丁还留着）
            return real_run(cmd, **kw)
        out = Path(cmd[cmd.index("-o") + 1])
        out.mkdir(parents=True)
        (out / "findings.json").write_text(json.dumps(report), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 2, stdout="[BLOCKED] x\n", stderr=stderr)

    monkeypatch.setattr(dc.subprocess, "run", fake_run)
    return dc.run_cli(REPO, case, repo, tmp_path / tag)


def test_the_command_line_path_of_the_gate_compares_failure_reasons(monkeypatch, tmp_path: Path):
    """以前只比 step / file：同一个检查换了原因文字（超时变成内存不够）两棵树算相同。"""
    def report(reason: str) -> dict:
        return {"findings": [], "failures": [{"step": "comment_scan", "file": "<checkstyle>", "reason": reason}]}

    one = _cli_run(monkeypatch, tmp_path, "a", report=report("Checkstyle 执行超时 (60s)"), stderr="")
    other = _cli_run(monkeypatch, tmp_path, "b", report=report("Checkstyle 内存不够"), stderr="")
    here = _cli_run(monkeypatch, tmp_path, "c", report=report("打不开 /tmp/slr-ascii-abc/x.java"), stderr="")
    there = _cli_run(monkeypatch, tmp_path, "d", report=report("打不开 /tmp/slr-javac-xyz/x.java"), stderr="")

    assert one["failures"] != other["failures"]
    assert here["failures"] == there["failures"]      # 临时目录每跑一次换地方，不算


def test_the_command_line_path_of_the_gate_compares_the_rest_of_a_stderr_line(monkeypatch, tmp_path: Path):
    """stderr 的兜底以前停在第一个冒号：`错误: [comment_scan] <checkstyle>: …` 后面的原因没比。"""
    line = "错误: [comment_scan] <checkstyle>: {reason}\n"
    empty = {"findings": [], "failures": []}
    one = _cli_run(monkeypatch, tmp_path, "a", report=empty, stderr=line.format(reason="Checkstyle 执行超时 (60s)"))
    other = _cli_run(monkeypatch, tmp_path, "b", report=empty, stderr=line.format(reason="Checkstyle 内存不够"))
    here = _cli_run(monkeypatch, tmp_path, "c", report=empty, stderr=line.format(reason="打不开 /tmp/slr-ascii-abc/x.java"))
    there = _cli_run(monkeypatch, tmp_path, "d", report=empty, stderr=line.format(reason="打不开 /tmp/slr-javac-xyz/x.java"))

    assert one["stderr"] != other["stderr"]
    assert here["stderr"] == there["stderr"]


@pytest.mark.skipif(NEED_JAVA or shutil.which("locale") is None, reason="需要 java 和区域设置")
def test_a_locale_case_pin_that_disagrees_on_failures_fails(tmp_path: Path):
    """走命令行子进程的用例以前只断言 exit 和发现，failures 一律钉成 []。"""
    name = "p01_non_utf8_file_name"
    wrong = {**_pins()[name], "failures": [["comment_scan", "x/A.java"]]}

    with pytest.raises(AssertionError):
        gate.test_the_corpus_fixtures_behave_as_intended(tmp_path, name, wrong)


# ---- #18：`--only` 没匹配上任何用例 -------------------------------------------------------------------------------


def test_the_gate_refuses_to_compare_when_only_matches_no_case(monkeypatch, tmp_path: Path):
    """实跑 `diff --only t53_nonexistent`：0 / 0，exit 0。"""
    rc, out = _run_main(monkeypatch, "diff", "--a", "a", "--b", "b", "--work", str(tmp_path), "--only", "t53_nonexistent")

    assert rc == 2 and "t53_nonexistent" in out


# ---- #19：随机对拍的份数 ---------------------------------------------------------------------------------------


def test_the_fuzz_generators_produce_what_they_say_they_produce():
    dc = _corpus()

    assert len(dc.fuzz_sources(1500)) == 1500
    assert len(dc.fuzz_taint(800)) == 800
    assert dc.fuzz_declarators()


def test_the_gate_fails_loudly_when_a_fuzz_generator_degenerates(monkeypatch):
    dc = _corpus()
    monkeypatch.setattr(dc, "fuzz_taint", lambda count, seed=dc.FUZZ_SEED: [])

    with pytest.raises(RuntimeError, match="生成器"):
        dc.run_fuzz(REPO)
