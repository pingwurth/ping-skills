"""第二轮 max 审查（28 条）回修：CLI 端到端回归。"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

from bd import cli as cli_mod
from bd import git_guard
from bd.cli import run_argv
from _rf_helpers import DIVIDE_FIX, apply_fix, make_smoke_run, red_cmd, run, state, to_fix, write_rca
from conftest import git

PYTEST = f'{sys.executable} -m pytest tests/test_calc.py'
HYP = chr(0x5047) + chr(0x8BBE)
REG_TEST = 'from src.calc import divide\n\n\ndef test_zero():\n    assert divide(9, 0) == 0\n'


def _phase(out: Path, slug: str = 'case') -> str:
    return state(out, slug)['phase']


def _to_awaiting_approval(git_repo: Path, out: Path, slug: str = 'deg', because: str = '仅线上复现') -> None:
    """降级（无本地复现）→ 高风险，停在待审批。"""
    log = out.parent / f'{slug}-stack.log'
    log.write_text('ZeroDivisionError: division by zero\n', encoding='utf-8')
    assert run(git_repo, out, 'init', '--case', slug, '--symptom', '线上除零') == 1
    assert run(git_repo, out, 'repro', '--unreproducible', '--evidence', str(log), '--because', because) == 1
    write_rca(out, slug, f'{slug}-stack.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert _phase(out, slug) == 'await_approval'


# R01：await_approval 不能靠 reopen --to fix 跳过审批
def test_r01_reopen_to_fix_cannot_skip_approval(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    _to_awaiting_approval(git_repo, out)
    assert run(git_repo, out, 'reopen', '--to', 'fix', '--reason', '想跳过审批') == 2
    assert _phase(out, 'deg') == 'await_approval'
    assert run(git_repo, out, 'verify', '--regression-cmd', PYTEST) == 2
    # 放行过之后 reopen --to fix 才成立
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    assert run(git_repo, out, 'reopen', '--to', 'fix', '--reason', '补充边界') == 1
    assert _phase(out, 'deg') == 'fix'


# R02：把退出码吞掉的「回归命令」不能充当回归验证
def test_r02_exit_code_masking_regression_commands_are_rejected(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    apply_fix(git_repo)
    failing = f"{sys.executable} -c 'import sys; sys.exit(1)'"
    masked = (
        f'{failing} || true',
        'false; true',
        f'{failing}; echo ok',
        f'{failing} && echo done',
        f'{failing} | cat',
        f'{failing} | tee out.log',
        "echo 'unbalanced",
        '',
    )
    for cmd in masked:
        assert run(git_repo, out, 'verify', '--regression-cmd', cmd) == 1, cmd
        assert _phase(out) == 'fix', cmd
    assert run(git_repo, out, 'verify', '--regression-cmd', f'true && {PYTEST}') == 0


def test_r02_pipefail_pipelines_are_still_allowed(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--regression-cmd', f'set -o pipefail; {PYTEST} | cat') == 0


# R04：登记过实跑红灯的任务不能事后降级成「无法复现」
def test_r04_recorded_red_light_cannot_be_retro_downgraded(git_repo, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    assert run(git_repo, out, 'reopen', '--to', 'rca', '--reason', '复现不稳定') == 1
    log = tmp_path / 'stack.log'
    log.write_text('x\n', encoding='utf-8')
    assert run(git_repo, out, 'repro', '--unreproducible', '--evidence', str(log), '--because', '环境变了') == 2
    assert state(out, 'case')['repro']['mode'] == 'cmd'
    assert _phase(out) == 'rca'


# R05：git 状态读不了时所有依赖 diff 的门禁都要中止，而不是当成「没有改动」
def test_r05_unreadable_git_state_blocks_every_gate(git_repo: Path, tmp_path: Path, monkeypatch, capsys):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'gitfail', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    write_rca(out, 'gitfail', 'repro-01.log')
    (git_repo / 'src' / 'helper.py').write_text('X = 1\n', encoding='utf-8')  # 未经批准的改动
    real = git_guard._git
    locked = "fatal: Unable to create '.git/index.lock': File exists."

    def broken(repo, *args, _failing):
        if args[0] in _failing:
            return subprocess.CompletedProcess(args, 128, '', locked)
        return real(repo, *args)

    # 未提交的越界改动：status / rev-parse 读不了时不能放行
    for failing in (('status',), ('rev-parse',)):
        monkeypatch.setattr(git_guard, '_git', lambda repo, *a, _f=failing: broken(repo, *a, _failing=_f))
        assert run(git_repo, out, 'rca', '--submit') == 2, failing
        assert _phase(out, 'gitfail') == 'rca', failing
        assert '不可读' in capsys.readouterr().out, failing
    # 越界改动被提交后：提交区间的 diff 读不了时同样不能当成干净
    git(git_repo, 'add', '-A')
    git(git_repo, 'commit', '-m', 'sneaky')
    monkeypatch.setattr(git_guard, '_git', lambda repo, *a: broken(repo, *a, _failing=('diff',)))
    assert run(git_repo, out, 'rca', '--submit') == 2
    assert '不可读' in capsys.readouterr().out
    assert _phase(out, 'gitfail') == 'rca'


# R06：真 git 仓库上 git 不可用，要明说并经确认，不能悄悄切到无保护模式
def test_r06_init_on_git_repo_with_broken_git_needs_a_flag(git_repo: Path, tmp_path: Path, monkeypatch, capsys):
    out = tmp_path / 'out'

    def boom(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory: 'git'")

    monkeypatch.setattr(git_guard.subprocess, 'run', boom)
    assert run(git_repo, out, 'init', '--case', 'nogit', '--symptom', 'x') == 2
    assert 'git 不可用' in capsys.readouterr().out
    assert run(
        git_repo, out, 'init', '--case', 'nogit', '--symptom', 'x',
        '--allow-no-git', '--because', '容器里没有 git，用户同意按非 git 目录排障',
    ) == 1
    assert state(out, 'nogit')['baseline']['git_unavailable']


# R07：init --reset 不能把「未定位就改的代码」洗成排障前就有的脏改动
def test_r07_reset_cannot_launder_premature_edits(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 't', '--symptom', 'x') == 1
    (git_repo / 'src' / 'calc.py').write_text(DIVIDE_FIX, encoding='utf-8')
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    assert run(git_repo, out, 'init', '--case', 't', '--symptom', 'x', '--reset') == 2
    git(git_repo, 'checkout', '--', 'src/calc.py')
    assert run(git_repo, out, 'init', '--case', 't', '--symptom', 'x', '--reset') == 1
    assert _phase(out, 't') == 'repro'


# R08：不带 --strict 的 check 也要审 fix/verified 阶段的越界、漂移
def test_r08_plain_check_audits_the_fix_phase(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    (git_repo / 'src' / 'helper.py').write_text('X = 1\n', encoding='utf-8')
    assert run(git_repo, out, 'check') == 1
    assert 'scope-creep' in capsys.readouterr().out
    git(git_repo, 'checkout', '--', 'src/helper.py')
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--regression-cmd', PYTEST) == 0
    (git_repo / 'src' / 'calc.py').write_text(DIVIDE_FIX + '# tweak after verify\n', encoding='utf-8')
    assert run(git_repo, out, 'check') == 1
    assert 'verify-stale' in capsys.readouterr().out
    assert run(git_repo, out, 'finish') == 1


# R10：reopen 回 rca 重新提交时，不能把用户批准过的扩围丢掉
def test_r10_resubmit_keeps_the_approved_scope_extension(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    (git_repo / 'pom.xml').write_text('<project/>\n', encoding='utf-8')
    git(git_repo, 'add', '.')
    git(git_repo, 'commit', '-m', 'pom')
    to_fix(git_repo, out)
    assert run(git_repo, out, 'scope', '--add', 'pom.xml', '--reason', '要改构建配置', '--because', '用户同意') == 1
    assert run(git_repo, out, 'reopen', '--to', 'rca', '--reason', '重新定位') == 1
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert sorted(state(out, 'case')['allowed_files']) == ['pom.xml', 'src/calc.py']
    assert _phase(out) == 'await_approval'  # 并回了高危文件，要重新审批


# R11：verify 重跑原复现命令时沿用 repro 记下的超时；超时要按超时报
def test_r11_verify_reuses_the_recorded_repro_timeout(git_repo: Path, tmp_path: Path, monkeypatch):
    out = tmp_path / 'out'
    seen: list[int] = []
    real = cli_mod.run_shell_cmd

    def spy(cmd, cwd, timeout=120):
        seen.append(timeout)
        return real(cmd, cwd, timeout)

    monkeypatch.setattr(cli_mod, 'run_shell_cmd', spy)
    assert run(git_repo, out, 'init', '--case', 'slow', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd(), '--timeout', '77') == 1
    write_rca(out, 'slow', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    apply_fix(git_repo)
    seen.clear()
    assert run(git_repo, out, 'verify', '--regression-cmd', PYTEST) == 0
    assert seen[0] == 77
    assert seen[1] == 120
    assert state(out, 'slow')['repro']['timeout'] == 77


def test_r11_timeout_at_verify_is_reported_as_timeout(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    slow = f'{sys.executable} -c "import time; time.sleep(3); import src.calc; src.calc.divide(1, 0)"'
    assert run(git_repo, out, 'init', '--case', 'slow2', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', slow) == 1
    write_rca(out, 'slow2', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--timeout', '1') == 1
    text = capsys.readouterr().out
    assert '超时' in text
    assert '尚未转绿' not in text


# R12：白名单文件落在构建输出同名目录（bin/）下也要照常审计并计入指纹
def test_r12_whitelisted_files_under_artifact_dirs_stay_audited(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'binfix', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    write_rca(out, 'binfix', 'repro-01.log', allowed='`src/calc.py`, `bin/fix.sh`')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert _phase(out, 'binfix') == 'fix'
    apply_fix(git_repo)
    (git_repo / 'bin').mkdir()
    (git_repo / 'bin' / 'fix.sh').write_text('echo fix\n', encoding='utf-8')
    makes_reports = (
        f"{sys.executable} -c \"import os; os.makedirs('test-results', exist_ok=True); "
        "os.makedirs('playwright-report', exist_ok=True); open('test-results/r.xml', 'w').write('x'); "
        "open('playwright-report/index.html', 'w').write('x')\""
    )
    assert run(git_repo, out, 'verify', '--regression-cmd', PYTEST, '--regression-cmd', makes_reports) == 0
    (git_repo / 'bin' / 'fix.sh').write_text('echo edited after verify\n', encoding='utf-8')
    assert run(git_repo, out, 'finish') == 1
    assert 'verify-stale' in capsys.readouterr().out
    assert _phase(out, 'binfix') == 'verified'


# R15：重新复现时只改「复现证据」那一行，不动用户写在别处的引用
def test_r15_resync_only_touches_the_evidence_line(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'resync', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    doc = out / 'rca' / 'resync.md'
    doc.write_text(
        doc.read_text(encoding='utf-8').replace(
            '- 因果链: <结合复现证据与代码调用链说明直接原因与根本原因>',
            '- 因果链: repro-01.log 的堆栈指向 src/calc.py:2',
        ),
        encoding='utf-8',
    )
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    evidence_lines = [ln for ln in doc.read_text(encoding='utf-8').splitlines() if ln.startswith('- 复现证据:')]
    assert len(evidence_lines) == 1 and 'repro-02.log' in evidence_lines[0]
    assert '- 因果链: repro-01.log 的堆栈指向 src/calc.py:2' in doc.read_text(encoding='utf-8')


# R16：复现命令超时后，它的子进程不能还在后台跑
@pytest.mark.skipif(os.name == 'nt', reason='POSIX 进程组杀法；Windows 走 taskkill /T，本机不验证')
def test_r16_timeout_kills_the_whole_process_tree(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    marker = tmp_path / 'late-marker.txt'
    child = tmp_path / 'child.py'
    child.write_text(
        f'import time\nfrom pathlib import Path\ntime.sleep(2.5)\nPath({str(marker)!r}).write_text("alive")\n',
        encoding='utf-8',
    )
    parent = f'{sys.executable} -c "import subprocess, sys; subprocess.run([sys.executable, {str(child)!r}])"'
    assert run(git_repo, out, 'init', '--case', 'tree', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', parent, '--timeout', '1') == 1
    time.sleep(3.2)
    assert not marker.exists()


# R19：RCA 文档不是 UTF-8 时报清楚，不是「内部错误」
def test_r19_non_utf8_rca_doc_is_reported_not_crashed(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'gbk', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    (out / 'rca' / 'gbk.md').write_bytes('# gbk 故障排查与根因分析\n'.encode('gbk'))
    assert run(git_repo, out, 'rca', '--submit') == 2
    text = capsys.readouterr().out
    assert '编码' in text
    assert '内部错误' not in text


# R20：finish --export 要么两份草案都落盘，要么一份都不落
def test_r20_finish_export_is_all_or_nothing(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    sm = make_smoke_run(tmp_path / 'sm-run', steps='1. 点击「' + HYP + '」后提交')
    assert run(git_repo, out, 'init', '--case', 'smk', '--from-smoke', str(sm)) == 1
    assert run(git_repo, out, 'repro', '--unreproducible', '--because', '仅测试环境复现') == 1
    write_rca(out, 'smk', 'smoke-import.json')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    apply_fix(git_repo)
    (git_repo / 'tests' / 'test_reg.py').write_text(REG_TEST, encoding='utf-8')
    assert run(git_repo, out, 'verify', '--regression-cmd', f'{sys.executable} -m pytest tests/test_reg.py') == 0
    assert run(git_repo, out, 'finish', '--export', 'all') == 2
    assert not (out / 'exports' / 'smk-pitfall.json').exists()
    assert not (out / 'exports' / 'smk-tc.md').exists()
    assert not (out / 'reports' / 'smk.md').exists()
    assert _phase(out, 'smk') == 'verified'


# R21：verify 的 --expect-error 覆盖值要么校验一致，要么拒绝，不能悄悄丢弃
def test_r21_expect_error_override_is_checked_not_dropped(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    sig_cmd = (
        f"{sys.executable} -c 'import src.calc; src.calc.divide(1, 0)' >/dev/null 2>&1; "
        'test $? -ne 0 && echo ERR_SIG; true'
    )
    assert run(git_repo, out, 'init', '--case', 'sig', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', sig_cmd, '--expect-error', 'ERR_SIG') == 1
    write_rca(out, 'sig', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify', '--expect-error', 'SOMETHING_ELSE') == 1
    assert '不一致' in capsys.readouterr().out
    assert run(git_repo, out, 'verify', '--expect-error', 'ERR_SIG') == 0


# R22：拦截提示里回显的命令要能原样执行（用户文本带引号、路径带空格）
def test_r22_scope_hint_is_a_runnable_command(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'quote', '--symptom', 'x') == 1
    assert run(git_repo, out, 'repro', '--cmd', red_cmd()) == 1
    write_rca(out, 'quote', 'repro-01.log')
    assert run(git_repo, out, 'rca', '--submit') == 1
    (git_repo / 'pom.xml').write_text('<project/>\n', encoding='utf-8')
    reason = '触发"超时"分支'
    assert run(git_repo, out, 'scope', '--add', 'pom.xml', '--reason', reason) == 1
    hint = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith('next_step:')][-1]
    argv = shlex.split(hint.split('`')[1])
    assert argv[argv.index('--reason') + 1] == reason
    assert argv[argv.index('--add') + 1] == 'pom.xml'


# R26：--because / --reason 的自由文本进台账和报告前要脱敏
def test_r26_free_text_reasons_are_redacted(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    leaky = '见 https://user:ci_token@ci.internal/job/1 再看'
    _to_awaiting_approval(git_repo, out, because=leaky)
    assert run(git_repo, out, 'approve', '--because', leaky) == 1
    apply_fix(git_repo)
    (git_repo / 'tests' / 'test_reg.py').write_text(REG_TEST, encoding='utf-8')
    assert run(git_repo, out, 'verify', '--regression-cmd', f'{sys.executable} -m pytest tests/test_reg.py') == 0
    assert run(git_repo, out, 'reopen', '--to', 'fix', '--reason', leaky) == 1
    assert run(git_repo, out, 'verify', '--regression-cmd', f'{sys.executable} -m pytest tests/test_reg.py') == 0
    assert run(git_repo, out, 'finish') == 0
    assert 'ci_token@' not in (out / 'cases' / 'deg.json').read_text(encoding='utf-8')
    assert 'ci_token@' not in (out / 'reports' / 'deg.md').read_text(encoding='utf-8')


def test_r26_scope_reason_is_redacted(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    assert run(git_repo, out, 'scope', '--add', 'src/helper.py', '--reason', 'password=hunter2!! 泄露') == 1
    assert 'hunter2!!' not in (out / 'cases' / 'case.json').read_text(encoding='utf-8')


# R27 / R28
def test_r27_cli_expands_tilde_in_output_dir(git_repo: Path, tmp_path: Path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    code = run_argv(['init', '--case', 'tilde', '--symptom', 'x', '--repo', str(git_repo), '-o', '~/bd-out'])
    assert code == 1
    assert (home / 'bd-out' / 'cases' / 'tilde.json').is_file()


def test_r28_slug_with_trailing_newline_is_rejected(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    assert run(git_repo, out, 'init', '--case', 'order-npe\n', '--symptom', 'x') == 2
    assert not (out / 'cases').exists() or not any('order-npe' in p.name for p in (out / 'cases').iterdir())
