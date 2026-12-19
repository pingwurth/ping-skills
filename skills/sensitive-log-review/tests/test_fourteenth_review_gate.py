"""第十四轮 max 审查里门禁工具和测试夹具自己的回归测试（#5 #12 #13 #14）。

#5：第十三轮加的「--only 一个用例都没匹配上就退 2」把文档化的 `--only fuzz` 也拦了（272 个夹具名都不含 fuzz），随机对拍的快速入口成了死代码。
#12：命令行子进程那条路（区域设置用例）两棵树都崩时看不出来：不记 crashed、findings.json 缺席时载荷全空、回溯被丢，两种不同的崩溃载荷相同。
#13：钉值生成器认不出 test_tenth_review.py 里 `("p17_…", sorted([` 的写法，p17 被归进更早那一组。
#14：第十三轮的守卫测试用了 javac 不认的多模式 case 标签（一个标签里不能有两个绑定模式）；换成合法的单模式拼写，并且钉住「这些拼写编译得过」。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

import gen_corpus_pins
import test_thirteenth_review as thirteenth
import test_twelfth_review_gate as twelfth
from test_twelfth_review_gate import REPO, _corpus, _run_main


# ---- #5：`--only fuzz` ------------------------------------------------------------------------------------------


def test_only_fuzz_still_runs_the_randomized_comparison(monkeypatch, tmp_path: Path):
    rc, out = _run_main(monkeypatch, "diff", "--a", str(REPO), "--b", str(REPO), "--work", str(tmp_path), "--only", "fuzz")

    assert rc == 0 and "## fuzz" not in out and "合计：0 / 1 个用例结果不同" in out


def test_guard_an_only_filter_that_matches_no_case_still_refuses(monkeypatch, tmp_path: Path):
    rc, out = _run_main(monkeypatch, "diff", "--a", str(REPO), "--b", str(REPO), "--work", str(tmp_path), "--only", "t53_nonexistent")

    assert rc == 2 and "t53_nonexistent" in out


# ---- #12：命令行子进程那条路两棵树都崩 -----------------------------------------------------------------------------


def test_a_crashed_command_line_subprocess_is_recorded_as_crashed(monkeypatch, tmp_path: Path):
    dc = _corpus()
    case = next(c for c in dc.corpus() if c.name == "p01_non_utf8_file_name")
    repo = dc.build(case, tmp_path)
    real_run = subprocess.run
    traces = iter(("Traceback (most recent call last):\n  File x\nRecursionError: maximum recursion depth exceeded\n",
                   "Traceback (most recent call last):\n  File y\nKeyError: 'pojo_index'\n"))
    monkeypatch.setattr(dc.subprocess, "run",
                        lambda cmd, **kw: real_run(cmd, **kw) if "-o" not in cmd else subprocess.CompletedProcess(cmd, 1, stdout="", stderr=next(traces)))

    one = dc.run_cli(REPO, case, repo, tmp_path / "one")
    other = dc.run_cli(REPO, case, repo, tmp_path / "two")

    assert set(one) == {"crashed"} and "RecursionError" in one["crashed"]
    assert set(other) == {"crashed"} and other != one          # 崩因不同就是不同，门禁要看得见


def test_the_gate_fails_when_a_locale_case_crashes_on_both_trees(monkeypatch, tmp_path: Path):
    results = {"p01_non_utf8_file_name": {"crashed": "命令行子进程退 1、没有产出 findings.json： RecursionError: maximum recursion depth exceeded"}}
    dc = _corpus()
    monkeypatch.setattr(dc, "invalid_fixtures", lambda work: [])
    monkeypatch.setattr(dc.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=__import__("json").dumps(results), stderr=""))

    rc, out = _run_main(monkeypatch, "diff", "--a", "a", "--b", "b", "--work", str(tmp_path))

    assert rc == 2 and "两棵树都崩（这个形态没被验证）: p01_non_utf8_file_name" in out


# ---- #13：钉值生成器的分组 ----------------------------------------------------------------------------------------


def test_the_pin_generator_recognizes_every_round_10_case():
    t10 = (REPO / "tests" / "test_tenth_review.py").read_text(encoding="utf-8")
    block = t10[t10.index("_NEW_CASES = ["):t10.index('@pytest.mark.parametrize("name, expected", _NEW_CASES')]
    names = re.findall(r'^\s*\("([a-z]\d+[a-z]?(?:_[a-z0-9_]+)?)",', block, re.M)

    assert sorted(gen_corpus_pins.round10_names(t10)) == sorted(names) and len(names) > 20
    assert "p17_symlink_to_changed_pojo_file" in [name for name, _ in twelfth._ROUND10_CASES]


# ---- #14：守卫测试用的 case 标签是合法 Java -------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("javac") is None, reason="需要 javac")
@pytest.mark.parametrize("label, default", [("case String s ->", "default -> { }"), ("case java.lang.String s ->", "default -> { }"),
                                             ("case final String s ->", "default -> { }"), ("case String s:", "default: break;")])
def test_the_case_labels_pinned_in_the_guard_test_compile(label: str, default: str):
    """一个标签里不能有两个绑定模式：`case String s, Integer i ->` javac 不认，第十三轮的守卫测试就是钉在这种写法上的。"""
    src = "package p;\n\npublic class Svc {\n    void f(Object x) {\n        switch (x) {\n            " + label + " {\n                int z = 1;\n            }\n            " + default + "\n        }\n    }\n}\n"

    assert _corpus().javac_errors([{"src/p/Svc.java": src}]) == {}
    assert label in thirteenth.CASE_LABELS
