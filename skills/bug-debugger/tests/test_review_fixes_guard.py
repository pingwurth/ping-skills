"""max 审查回修：git_guard / rca / gates / common 的单元级回归（编号对应审查清单序号）。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from bd import git_guard
from bd.common import redact_secrets, sha256_file
from bd.gates import run_gates
from bd.rca import parse_rca_doc
from _rf_helpers import DIVIDE_FIX, write_rca
from conftest import git


def _fails(items) -> set[str]:
    return {g.code for g in items if g.level == 'FAIL'}


def _state(repo: Path, phase: str = 'rca', mode: str = 'cmd', **extra) -> dict:
    base = {
        'case': 'case',
        'phase': phase,
        'rca_doc': 'rca/case.md',
        'baseline': git_guard.capture_baseline(repo),
        'repro': {
            'status': 'recorded',
            'mode': mode,
            'evidence_files': ['evidence/case/repro-01.log'],
            'repro_tests': [],
        },
        'allowed_files': [],
        'verification': None,
    }
    base.update(extra)
    return base


def _rca_text(tmp_path: Path, **kw) -> str:
    out = tmp_path / 'out'
    (out / 'rca').mkdir(parents=True, exist_ok=True)
    write_rca(out, 'case', 'repro-01.log', **kw)
    return (out / 'rca' / 'case.md').read_text(encoding='utf-8')


# F04：否定结论里的「成立/命中/根因/定位」不能算证实
def test_f04_negated_verdicts_do_not_count_as_confirmed(git_repo: Path, tmp_path: Path):
    state = _state(git_repo)
    for v1, v2 in (
        ('排除：该候选不成立', '排除：根因不在此处'),
        ('排除：未命中断言', '并非根因：无法定位'),
        ('不成立', '未证实'),
    ):
        items, _, _, _ = run_gates(git_repo, state, _rca_text(tmp_path, v1=v1, v2=v2), stage='rca')
        assert 'rca-candidates' in _fails(items), (v1, v2)


def test_verdict_must_lead_with_a_clear_ruling(git_repo: Path, tmp_path: Path):
    state = _state(git_repo)
    items, _, _, _ = run_gates(git_repo, state, _rca_text(tmp_path, v2='部分成立，仍需观察'), stage='rca')
    assert 'rca-candidates' in _fails(items)
    items, _, _, _ = run_gates(git_repo, state, _rca_text(tmp_path, v2='确认：第 2 行'), stage='rca')
    assert 'rca-candidates' not in _fails(items)


# F06：测试目录外仅凭 test_ 前缀命名的文件不算测试文件
def test_f06_test_prefix_outside_test_dirs_is_not_an_automatic_test():
    assert git_guard.is_test_file('src/test_utils.py') is False
    assert git_guard.is_test_file('app/src/test/java/OrderServiceTest.java') is True
    assert git_guard.is_test_file('web/src/role.spec.ts') is True
    assert git_guard.is_test_file('web/src/features/role.test.tsx') is True
    assert git_guard.is_test_file('api/OrderServiceTests.java') is True
    assert git_guard.is_test_file('pkg/order_test.go') is True
    # 显式登记为复现测试时可以收（留痕进台账），但不会被自动豁免
    assert git_guard.is_test_named('src/test_utils.py') is True
    assert git_guard.is_test_named('src/order_service.py') is False


# F09：单元格里的 \| 不能把列挤错位
def test_f09_escaped_pipe_in_candidate_row():
    text = r'''# case
## 候选根因排查
| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |
|---|---|---|---|
| C1 | 白名单 `a\|b` 校验缺失 | 若成立则请求被拒 | 排除：非根因 |
| C2 | 缺除零分支 | 若成立则 b=0 抛异常 | 证实：第 2 行 |
'''
    doc = parse_rca_doc(text)
    assert len(doc.candidates) == 2
    assert doc.candidates[0].theory == '白名单 `a|b` 校验缺失'
    assert doc.candidates[0].verdict == '排除：非根因'


# F14 / F15：只认「源码定位」字段里的 path:line，扩展名可省
def test_f14_f15_location_comes_only_from_the_location_field():
    doc = parse_rca_doc(
        '## 确认根因\n'
        '- 源码定位: `Dockerfile:7`、`src/a.py:L12`、`src/b.py#L3`\n'
        '- 因果链: 数据库连接串指向 10.0.0.1:3306 超时导致失败，db.internal:5432 也不通\n'
    )
    assert [(p.path, p.line_no) for p in doc.locations] == [
        ('Dockerfile', 7),
        ('src/a.py', 12),
        ('src/b.py', 3),
    ]


# F08：定位行号只在提交 RCA 时校验，修复后不拿修复后的行数重判
def test_f08_location_bounds_are_not_rechecked_after_the_fix(git_repo: Path, tmp_path: Path):
    big = git_repo / 'src' / 'big.py'
    big.write_text(''.join(f'x{i} = {i}\n' for i in range(60)), encoding='utf-8')
    git(git_repo, 'add', '.')
    git(git_repo, 'commit', '-m', 'big')
    base = _state(git_repo)
    text = _rca_text(tmp_path, loc='src/big.py:55', allowed='`src/big.py`')
    items, _, _, _ = run_gates(git_repo, base, text, stage='rca')
    assert 'rca-location' not in _fails(items)

    big.write_text(''.join(f'x{i} = {i}\n' for i in range(20, 60)), encoding='utf-8')
    fixed = _state(git_repo, phase='fix', allowed_files=['src/big.py'], fix_released_at='2026-12-12T00:00:00')
    for stage in ('verify', 'finish'):
        items, _, _, _ = run_gates(git_repo, fixed, text, stage=stage, strict=True)
        assert 'rca-location' not in _fails(items), stage
    # 提交阶段仍然校验行号越界
    items, _, _, _ = run_gates(git_repo, _state(git_repo), _rca_text(tmp_path, loc='src/big.py:999'), stage='rca')
    assert 'rca-location' in _fails(items)


# F36：已放行过修复后 reopen 回 rca，白名单内的改动不必回退
def test_f36_released_whitelist_is_exempt_from_premature_edit(git_repo: Path, tmp_path: Path):
    # 改文件之前先拍基线：还没放行过修复时，白名单不豁免
    unreleased = _state(git_repo, allowed_files=['src/calc.py'])
    state = _state(git_repo, allowed_files=['src/calc.py'], fix_released_at='2026-12-12T00:00:00')
    (git_repo / 'src' / 'calc.py').write_text(DIVIDE_FIX, encoding='utf-8')
    text = _rca_text(tmp_path)
    items, _, _, _ = run_gates(git_repo, state, text, stage='rca')
    assert 'premature-edit' not in _fails(items)
    items, _, _, _ = run_gates(git_repo, unreleased, text, stage='rca')
    assert 'premature-edit' in _fails(items)
    # 白名单外的改动仍然拦
    (git_repo / 'src' / 'helper.py').write_text('X = 1\n', encoding='utf-8')
    items, _, _, _ = run_gates(git_repo, state, text, stage='rca')
    assert 'premature-edit' in _fails(items)


# F25：白名单里的通配符要报清楚，不能被悄悄改写成别的路径
def test_f25_glob_in_whitelist_is_rejected_clearly(git_repo: Path, tmp_path: Path):
    for bad in ('src/*', '**/msg/*.py', 'src/**'):
        doc = parse_rca_doc(f'## 最小修复方案\n- 允许修改文件: {bad}\n')
        assert doc.allowed_files == [], bad
        assert doc.scope_errors and '通配符' in doc.scope_errors[0], bad
        items, _, _, _ = run_gates(git_repo, _state(git_repo), doc.text, stage='rca')
        msgs = [g.message for g in items if g.code == 'rca-scope']
        assert msgs and all('越出目标仓库' not in m for m in msgs), bad
    doc = parse_rca_doc('## 最小修复方案\n- 允许修改文件: **`src/a.py`**, `src/b.py`\n')
    assert doc.allowed_files == ['src/a.py', 'src/b.py']


# F19：带空格的引号值与 JSON 引号键也要脱敏
def test_f19_redaction_covers_quoted_values_and_json_keys():
    assert redact_secrets('password: "my s3cret ph"') == 'password: <REDACTED>'
    assert redact_secrets('{"password": "hunter2"}') == '{"password": <REDACTED>}'
    assert 'abc.def.ghi' not in redact_secrets("{'Authorization': 'Bearer abc.def.ghi', 'Accept': 'json'}")
    assert redact_secrets('api_key=abcd1234efgh rejected') == 'api_key=<REDACTED> rejected'
    assert redact_secrets('mysql://user:pa55@db:3306/x') == 'mysql://user:<REDACTED>@db:3306/x'
    assert redact_secrets('client_secret=s3cr3t; token_type=Bearer') == 'client_secret=<REDACTED>; token_type=Bearer'
    # 普通文本不该被误伤
    assert redact_secrets('token_count=3 divide(10, 0)') == 'token_count=3 divide(10, 0)'
    assert redact_secrets('File "app/authorization.py", line 10') == 'File "app/authorization.py", line 10'


# F26：git 用不了不能再变成「内部错误」——没有 .git 的目录照常走非 git 降级；
# 真 git 仓库则要明说并经确认（第二轮 R06 收紧了这一条）
def test_f26_missing_git_binary_degrades_to_non_git(git_repo: Path, tmp_path: Path, monkeypatch):
    from bd.common import BdError

    def boom(*args, **kwargs):
        raise FileNotFoundError(2, 'No such file or directory', 'git')

    monkeypatch.setattr(git_guard.subprocess, 'run', boom)
    plain = tmp_path / 'plain'
    plain.mkdir()
    assert git_guard.capture_baseline(plain)['is_git'] is False
    assert git_guard.diff_since_baseline(plain, {'is_git': False}) == {
        'added': [],
        'modified': [],
        'deleted': [],
    }
    with pytest.raises(BdError):
        git_guard.capture_baseline(git_repo)


# F27：读不了的文件按「无哈希」降级，不让整条命令崩掉
@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='root 读得了 chmod 000 的文件')
def test_f27_unreadable_file_hash_returns_none(tmp_path: Path):
    locked = tmp_path / 'server.key'
    locked.write_text('x', encoding='utf-8')
    locked.chmod(0)
    try:
        assert sha256_file(locked) is None
    finally:
        locked.chmod(0o644)


# F10 / F11：运行产物不计入变更；被跟踪的构建目录下源码照常计入
def test_f10_f11_runtime_artifacts_filtered_but_tracked_sources_kept(git_repo: Path):
    (git_repo / 'build').mkdir()
    (git_repo / 'build' / 'deploy.sh').write_text('echo hi\n', encoding='utf-8')
    git(git_repo, 'add', '.')
    git(git_repo, 'commit', '-m', 'build scripts')
    baseline = git_guard.capture_baseline(git_repo)

    for rel in ('target/surefire-reports/r.xml', 'svc/build/out.txt', 'logs/app.log', 'dist/a.js', 'x.class', 'y.log'):
        p = git_repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('generated', encoding='utf-8')
    (git_repo / 'src' / '__pycache__').mkdir()
    (git_repo / 'src' / '__pycache__' / 'calc.cpython-312.pyc').write_bytes(b'\x00')
    assert git_guard.all_changed_files(git_guard.diff_since_baseline(git_repo, baseline)) == []

    (git_repo / 'build' / 'deploy.sh').write_text('echo bye\n', encoding='utf-8')
    diff = git_guard.diff_since_baseline(git_repo, baseline)
    assert git_guard.all_changed_files(diff) == ['build/deploy.sh']

    # 产物被 git add -A 提交后同样不算本次改动
    (git_repo / 'build' / 'deploy.sh').write_text('echo hi\n', encoding='utf-8')
    git(git_repo, 'add', '-A')
    git(git_repo, 'commit', '-m', 'oops artifacts')
    assert git_guard.all_changed_files(git_guard.diff_since_baseline(git_repo, baseline)) == []


def test_committing_preexisting_dirty_files_is_not_a_session_change(git_repo: Path):
    (git_repo / 'src' / 'helper.py').write_text('def fmt(x):\n    return 1\n', encoding='utf-8')
    baseline = git_guard.capture_baseline(git_repo)
    (git_repo / 'src' / 'calc.py').write_text(DIVIDE_FIX, encoding='utf-8')
    git(git_repo, 'add', '-A')
    git(git_repo, 'commit', '-m', 'everything')
    diff = git_guard.diff_since_baseline(git_repo, baseline)
    assert git_guard.all_changed_files(diff) == ['src/calc.py']
    assert diff['modified'] == ['src/calc.py']


def test_fingerprint_ignores_head_movement(git_repo: Path):
    baseline = git_guard.capture_baseline(git_repo)
    (git_repo / 'src' / 'calc.py').write_text(DIVIDE_FIX, encoding='utf-8')
    before = git_guard.compute_changes_fingerprint(git_repo, baseline)
    git(git_repo, 'add', '.')
    git(git_repo, 'commit', '-m', 'fix')
    assert git_guard.compute_changes_fingerprint(git_repo, baseline) == before
