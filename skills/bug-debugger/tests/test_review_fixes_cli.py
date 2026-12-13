"""max 审查回修：CLI 端到端回归（编号对应审查清单序号）。"""
from __future__ import annotations

from pathlib import Path
import sys

from bd.cli import run_argv
from _rf_helpers import (
    SKILL_ROOT,
    apply_fix,
    make_smoke_run,
    red_cmd,
    run,
    state,
    to_fix,
    write_rca,
)
from conftest import git

PYTEST = f'{sys.executable} -m pytest tests/test_calc.py'
SECRET = 'super_secret_token_9999'


def _phase(out: Path, slug: str = 'case') -> str:
    return state(out, slug)['phase']


# F01：默认产物目录落在目标仓库内时，台账/RCA/日志不能被当成「未定位根因就改了代码」
def test_f01_default_in_repo_output_dir_is_not_a_code_change(git_repo: Path, monkeypatch):
    monkeypatch.chdir(git_repo)
    out = git_repo / 'docs' / 'agentspace' / 'bug-debugger'
    assert run_argv(['init', '--case', 'div', '--symptom', 'divide 除零崩溃']) == 1
    assert run_argv(['repro', '--cmd', red_cmd()]) == 1
    assert _phase(out, 'div') == 'rca'
    write_rca(out, 'div', 'repro-01.log')
    assert run_argv(['rca', '--submit']) == 1
    assert _phase(out, 'div') == 'fix'


# F02：--manual-verify 不能顶掉脚本实跑，也不能拿任意文件充当验绿证据
def test_f02_manual_verify_cannot_replace_scripted_evidence(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    (git_repo / 'src' / 'calc.py').write_text(
        'def divide(a, b):\n    return a / b  # TODO nothing fixed\n', encoding='utf-8'
    )
    bogus = tmp_path / 'hostname'
    bogus.write_text('localhost', encoding='utf-8')
    code = run(git_repo, out, 'verify', '--manual-verify', '--evidence', str(bogus), '--because', '冒烟已过')
    assert code != 0
    assert _phase(out) == 'fix'


def test_f02b_manual_verify_needs_a_passing_smoke_run(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    sm = make_smoke_run(tmp_path / 'sm-run')
    assert run(git_repo, out, 'init', '--case', 'smk', '--from-smoke', str(sm)) == 1
    assert run(git_repo, out, 'repro', '--unreproducible', '--because', '只有测试环境数据能复现') == 1
    write_rca(out, 'smk', 'smoke-import.json')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert _phase(out, 'smk') == 'await_approval'
    assert run(git_repo, out, 'approve', '--because', '同意修复') == 1
    apply_fix(git_repo)
    (git_repo / 'tests' / 'test_reg.py').write_text(
        'from src.calc import divide\n\n\ndef test_zero():\n    assert divide(9, 0) == 0\n', encoding='utf-8'
    )
    still_failing = make_smoke_run(tmp_path / 'sm-still', status='FAIL')
    assert (
        run(
            git_repo,
            out,
            'verify',
            '--manual-verify',
            '--evidence',
            str(still_failing),
            '--because',
            '重跑了',
            '--regression-cmd',
            PYTEST,
        )
        == 1
    )
    assert 'FAIL' in capsys.readouterr().out
    passed = make_smoke_run(tmp_path / 'sm-pass', status='PASS')
    assert (
        run(
            git_repo,
            out,
            'verify',
            '--manual-verify',
            '--evidence',
            str(passed),
            '--because',
            '重跑冒烟 PASS',
            '--regression-cmd',
            PYTEST,
        )
        == 0
    )


def test_f02c_manual_verify_keeps_the_scripted_repro_rerun(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    sm = make_smoke_run(tmp_path / 'sm-run')
    assert run(git_repo, out, 'init', '--case', 'smk', '--from-smoke', str(sm)) == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    write_rca(out, 'smk', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    passed = make_smoke_run(tmp_path / 'sm-pass', status='PASS')
    # 代码没修：活环境证据写 PASS 也不算，原复现命令必须亲自转绿
    assert run(git_repo, out, 'verify', '--manual-verify', '--evidence', str(passed), '--because', 'x') == 1
    assert _phase(out, 'smk') == 'fix'
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--manual-verify', '--evidence', str(passed), '--because', 'x') == 0
    assert state(out, 'smk')['verification']['repro_recheck']['exit_code'] == 0


# F03：--repro-cmd 只能原样重传，不能换成一条必过的命令
def test_f03_verify_repro_cmd_cannot_swap_the_command(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    # 代码没修好（只动了注释），想换一条必过的命令蒙混转绿
    (git_repo / 'src' / 'calc.py').write_text('def divide(a, b):\n    return a / b  # not fixed\n', encoding='utf-8')
    assert run(git_repo, out, 'verify', '--repro-cmd', 'true') == 1
    assert '不一致' in capsys.readouterr().out
    assert _phase(out) == 'fix'
    # 原样重传同一条命令可以，但代码没修好照样不绿
    assert run(git_repo, out, 'verify', '--repro-cmd', red_cmd()) == 1
    assert _phase(out) == 'fix'
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--repro-cmd', red_cmd()) == 0


# F05：降级模式下删掉一个旧测试不算「补了回归单测」
def test_f05_deleting_a_test_does_not_satisfy_the_regression_requirement(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    log = tmp_path / 'stack.log'
    log.write_text('ZeroDivisionError: division by zero\n', encoding='utf-8')
    assert run(git_repo, out, 'init', '--case', 'deg', '--symptom', '线上除零') == 1
    assert run(git_repo, out, 'repro', '--unreproducible', '--evidence', str(log), '--because', '仅线上复现') == 1
    write_rca(out, 'deg', 'stack.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    apply_fix(git_repo)
    (git_repo / 'tests' / 'test_calc.py').unlink()
    assert run(git_repo, out, 'verify', '--regression-cmd', 'true') == 1
    assert 'repro-test-required' in capsys.readouterr().out
    assert _phase(out, 'deg') == 'fix'


# F07：含密钥的命令只存指纹，台账、证据日志、stdout 与报告里都不能出现原文
def test_f07_ledger_never_stores_secret_bearing_commands(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    leaky = f'''{sys.executable} -c "import src.calc; print('Authorization: Bearer {SECRET}'); src.calc.divide(1, 0)"'''
    assert run(git_repo, out, 'init', '--case', 'leak', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', leaky) == 1
    assert SECRET not in (out / 'cases' / 'leak.json').read_text(encoding='utf-8')
    assert SECRET not in (out / 'evidence' / 'leak' / 'repro-01.log').read_text(encoding='utf-8')
    assert SECRET not in capsys.readouterr().out
    assert state(out, 'leak')['repro']['cmd_redacted'] is True

    write_rca(out, 'leak', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    apply_fix(git_repo)
    # 原命令没落盘：必须原样重传，且指纹一致
    assert run(git_repo, out, 'verify') == 1
    assert run(git_repo, out, 'verify', '--repro-cmd', leaky + ' ', '--regression-cmd', PYTEST) == 1
    assert _phase(out, 'leak') == 'fix'
    assert run(git_repo, out, 'verify', '--repro-cmd', leaky, '--regression-cmd', leaky) == 0
    assert SECRET not in (out / 'cases' / 'leak.json').read_text(encoding='utf-8')
    assert SECRET not in capsys.readouterr().out
    assert run(git_repo, out, 'finish') == 0
    assert SECRET not in (out / 'reports' / 'leak.md').read_text(encoding='utf-8')


# F12 / F13：非 git 目录的降级模式要看得见新写的回归单测，也不能把早就存在的调试打印算成残留
def test_f12_f13_non_git_degraded_flow(tmp_path: Path):
    repo = tmp_path / 'plain'
    (repo / 'src').mkdir(parents=True)
    (repo / 'src' / 'calc.py').write_text(
        '''def divide(a, b):
    print("[DEBUG-legacy] b=", b)
    return a / b
''',
        encoding='utf-8',
    )
    out = tmp_path / 'out'
    log = tmp_path / 'stack.log'
    log.write_text('ZeroDivisionError: division by zero\n', encoding='utf-8')
    assert run(repo, out, 'init', '--case', 'ng', '--symptom', '除零') == 1
    assert run(repo, out, 'repro', '--unreproducible', '--evidence', str(log), '--because', '仅线上复现') == 1
    write_rca(out, 'ng', 'stack.log')
    assert run(repo, out, 'rca', '--submit') == 1
    assert run(repo, out, 'approve', '--because', '同意') == 1
    (repo / 'src' / 'calc.py').write_text(
        '''def divide(a, b):
    print("[DEBUG-legacy] b=", b)
    return 0 if b == 0 else a / b
''',
        encoding='utf-8',
    )
    (repo / 'tests').mkdir()
    (repo / 'tests' / 'test_reg.py').write_text(
        'from src.calc import divide\n\n\ndef test_zero():\n    assert divide(9, 0) == 0\n', encoding='utf-8'
    )
    assert run(repo, out, 'verify', '--regression-cmd', f'{sys.executable} -m pytest tests/test_reg.py') == 0
    assert run(repo, out, 'finish') == 0


# F10 / F18：verify 之后提交（哪怕把 __pycache__ 一起 add -A 进去）不应让 finish 误报
def test_f18_commit_between_verify_and_finish_does_not_invalidate(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    (git_repo / 'src' / 'helper.py').write_text('def fmt(x):\n    return 1\n', encoding='utf-8')  # 排障前就脏
    to_fix(git_repo, out)
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--regression-cmd', PYTEST) == 0
    assert (git_repo / 'src' / '__pycache__').is_dir()
    git(git_repo, 'add', '-A')
    git(git_repo, 'commit', '-m', 'fix everything')
    assert run(git_repo, out, 'finish') == 0


# F11：验证命令自己写出的构建产物（仓库没忽略 target/）不能让 finish 误报越界
def test_f11_build_outputs_of_verified_commands_do_not_break_finish(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    apply_fix(git_repo)
    makes_target = (
        f"{sys.executable} -c \"import os; os.makedirs('target/surefire-reports', exist_ok=True); "
        "open('target/surefire-reports/report.xml', 'w').write('<r/>')\""
    )
    assert run(git_repo, out, 'verify', '--regression-cmd', PYTEST, '--regression-cmd', makes_target) == 0
    assert (git_repo / 'target' / 'surefire-reports' / 'report.xml').is_file()
    assert run(git_repo, out, 'finish') == 0


# F20：等待审批期间改了白名单，approve 必须拦住
def test_f20_approve_rejects_whitelist_drift(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    (git_repo / 'application.yml').write_text('a: 1\n', encoding='utf-8')
    git(git_repo, 'add', '.')
    git(git_repo, 'commit', '-m', 'cfg')
    assert run(git_repo, out, 'init', '--case', 'cfg', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    write_rca(out, 'cfg', 'repro-01.log', allowed='`src/calc.py`, `application.yml`')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert _phase(out, 'cfg') == 'await_approval'
    write_rca(out, 'cfg', 'repro-01.log', allowed='`src/calc.py`')
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    assert '不一致' in capsys.readouterr().out
    assert _phase(out, 'cfg') == 'await_approval'
    write_rca(out, 'cfg', 'repro-01.log', allowed='`src/calc.py`, `application.yml`')
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    assert _phase(out, 'cfg') == 'fix'


# F23：重跑 repro 不必每次重复 --repro-test
def test_f23_rerunning_repro_keeps_registered_repro_tests_exempt(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'rt', '--symptom', 'x') == 1
    repro_test = git_repo / 'tests' / 'test_repro.py'
    repro_test.write_text('from src.calc import divide\n\n\ndef test_a():\n    assert divide(5, 0) == 0\n', encoding='utf-8')
    repro_pytest = f'{sys.executable} -m pytest tests/test_repro.py'
    assert run(git_repo, out, 'repro', '--cmd', repro_pytest, '--repro-test', 'tests/test_repro.py') == 1
    repro_test.write_text('from src.calc import divide\n\n\ndef test_b():\n    assert divide(7, 0) == 0\n', encoding='utf-8')
    assert run(git_repo, out, 'repro', '--cmd', repro_pytest) == 1
    assert 'premature-edit' not in capsys.readouterr().out
    assert _phase(out, 'rt') == 'rca'
    assert state(out, 'rt')['repro']['repro_tests'] == ['tests/test_repro.py']


# F24：--expect-error 按原始输出匹配（特征本身含密钥时也能命中），落盘的仍是脱敏后的
def test_f24_expect_error_matches_the_unredacted_output(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    cmd = f'''{sys.executable} -c "print('api_key=abcd1234efgh rejected')"'''
    assert run(git_repo, out, 'init', '--case', 'sig', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', cmd, '--expect-error', 'api_key=abcd1234efgh') == 1
    assert _phase(out, 'sig') == 'rca'
    assert 'abcd1234efgh' not in (out / 'evidence' / 'sig' / 'repro-01.log').read_text(encoding='utf-8')


# F35：第二次复现后，文档里引用的上一份红灯证据仍然有效
def test_f35_second_repro_keeps_earlier_evidence_referenced(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'twice', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    assert (out / 'evidence' / 'twice' / 'repro-02.log').is_file()
    write_rca(out, 'twice', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert 'rca-sections' not in capsys.readouterr().out
    assert _phase(out, 'twice') == 'fix'


def test_f35_repro_updates_the_scaffold_evidence_line(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'sync', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    doc = (out / 'rca' / 'sync.md').read_text(encoding='utf-8')
    assert 'repro-02.log' in doc


# F36：reopen 回 rca 重新定位时，已放行的白名单修复不必回退
def test_f36_reopen_to_rca_does_not_force_reverting_the_fix(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    apply_fix(git_repo)
    assert run(git_repo, out, 'reopen', '--to', 'rca', '--reason', '根因判断有误') == 1
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert 'premature-edit' not in capsys.readouterr().out
    assert _phase(out) == 'fix'


# F21 / F22：文档要与脚本行为一致
def test_f21_f22_skill_md_matches_script_behaviour():
    md = (SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
    assert 'premature-edit' in md
    # 非 git 目录下定位前的生产代码改动拦不住，要写明
    assert md.count('非 git') >= 2
    # 红灯口径：非 0 退出码；给了 --expect-error 时以命中特征为准
    assert '非 0 退出码或命中' not in md
    assert '退出码不限' in md


SIG_SECRET = 'abcd1234efgh'


# 回修中补的同类漏洞：含密钥的 --expect-error 只存指纹，verify 须原样重传
def test_secret_bearing_expect_error_is_hash_bound(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    # 命令本身返回 0：有 bug 时打印带密钥的报错特征，修好后什么都不打印
    sig = f'api_key={SIG_SECRET} rejected'
    sig_file = tmp_path / 'sig.txt'
    sig_file.write_text(sig + '\n', encoding='utf-8')
    # 命令本身不含密钥（特征从仓库外的文件读出），密钥只出现在 --expect-error 里
    cmd = (
        f"{sys.executable} -c 'import src.calc; src.calc.divide(1, 0)' >/dev/null 2>&1; "
        f'test $? -ne 0 && cat {sig_file}; true'
    )
    assert run(git_repo, out, 'init', '--case', 'sig2', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', cmd, '--expect-error', sig) == 1
    assert _phase(out, 'sig2') == 'rca'
    assert SIG_SECRET not in (out / 'cases' / 'sig2.json').read_text(encoding='utf-8')
    assert SIG_SECRET not in capsys.readouterr().out

    write_rca(out, 'sig2', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify') == 1
    assert '原样重传' in capsys.readouterr().out
    assert run(git_repo, out, 'verify', '--expect-error', 'api_key=other rejected') == 1
    assert '不一致' in capsys.readouterr().out
    assert _phase(out, 'sig2') == 'fix'
    # 没修好时即使原样重传也不绿
    (git_repo / 'src' / 'calc.py').write_text('def divide(a, b):\n    return a / b\n', encoding='utf-8')
    assert run(git_repo, out, 'verify', '--expect-error', sig) == 1
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--expect-error', sig) == 0
    assert SIG_SECRET not in (out / 'cases' / 'sig2.json').read_text(encoding='utf-8')


def test_scope_rejects_directories(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    assert run(git_repo, out, 'scope', '--add', 'src', '--reason', '整个目录都要改') == 2
    assert state(out, 'case')['allowed_files'] == ['src/calc.py']


def test_export_needs_a_submitted_rca(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'early', '--symptom', 'x') == 1
    assert run(git_repo, out, 'export', '--kind', 'all') == 2
    assert not (out / 'exports').exists() or not any((out / 'exports').iterdir())


def test_symptom_is_redacted_before_it_reaches_the_ledger(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'leaky-symptom', '--symptom', '登录失败 password=hunter2!! 请排查') == 1
    assert 'hunter2!!' not in (out / 'cases' / 'leaky-symptom.json').read_text(encoding='utf-8')
    assert 'hunter2!!' not in (out / 'rca' / 'leaky-symptom.md').read_text(encoding='utf-8')
    assert state(out, 'leaky-symptom')['symptom'] == '登录失败 password=<REDACTED> 请排查'


def test_noop_regression_command_is_rejected(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    log = tmp_path / 'stack.log'
    log.write_text('ZeroDivisionError\n', encoding='utf-8')
    assert run(git_repo, out, 'init', '--case', 'noop', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--unreproducible', '--evidence', str(log), '--because', '仅线上复现') == 1
    write_rca(out, 'noop', 'stack.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    apply_fix(git_repo)
    (git_repo / 'tests' / 'test_reg.py').write_text(
        'from src.calc import divide\n\n\ndef test_zero():\n    assert divide(9, 0) == 0\n', encoding='utf-8'
    )
    for noop in ('true', '/bin/true', 'echo all good', 'cd . && :'):
        assert run(git_repo, out, 'verify', '--regression-cmd', noop) == 1, noop
        assert '不执行任何检查' in capsys.readouterr().out, noop
    assert _phase(out, 'noop') == 'fix'
    # 正常命令里带着 cd 前缀不算空命令
    assert run(git_repo, out, 'verify', '--regression-cmd', f'cd . && {sys.executable} -m pytest tests/test_reg.py') == 0
