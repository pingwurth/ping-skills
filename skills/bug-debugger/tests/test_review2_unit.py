"""第二轮 max 审查（28 条）回修：git_guard / gates / rca / common / export 的单元级回归。"""
from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from bd import export as export_mod
from bd import git_guard
from bd.common import BANNED_WORDS
from bd.gates import run_gates, verdict_kind
from bd.rca import parse_rca_doc
from _rf_helpers import DIVIDE_FIX, load_sibling, write_rca
from conftest import git

HYP = BANNED_WORDS[0]
ALT = chr(0x5047) + chr(0x5B9A)


def _fails(items) -> set[str]:
    return {g.code for g in items if g.level == 'FAIL'}


def _state(repo: Path, phase: str = 'rca', **extra) -> dict:
    base = {
        'case': 'case',
        'phase': phase,
        'rca_doc': 'rca/case.md',
        'baseline': git_guard.capture_baseline(repo),
        'repro': {
            'status': 'recorded',
            'mode': 'cmd',
            'evidence_files': ['evidence/case/repro-01.log'],
            'repro_tests': [],
        },
        'allowed_files': [],
        'verification': None,
    }
    base.update(extra)
    return base


def _text(tmp_path: Path, body: str = '- 现象描述: 除零\n- 复现证据: `repro-01.log`\n', **kw) -> str:
    out = tmp_path / 'out'
    (out / 'rca').mkdir(parents=True, exist_ok=True)
    write_rca(out, 'case', 'repro-01.log', **kw)
    text = (out / 'rca' / 'case.md').read_text(encoding='utf-8')
    old = '- 现象描述: 除数为 0 时未做防护抛出 ZeroDivisionError\n- 复现证据: `repro-01.log`\n'
    assert old in text
    return text.replace(old, body)


# R03 / R17：「确认排除」「证实不成立」是排除；加粗的「**结论**：」标签也要认
def test_r03_r17_verdict_classification():
    for refuted in ('确认排除：与缓存无关', '证实不成立：类型错误', '确认：不成立', '排除：该候选不成立', '**结论**：排除：缓存无关'):
        assert verdict_kind(refuted) == 'refuted', refuted
    for confirmed in ('证实：src/calc.py:2 直接执行 a / b', '确认根因：空指针', '**结论**：证实：空指针', '成立：第 2 行', '已确认'):
        assert verdict_kind(confirmed) == 'confirmed', confirmed
    assert verdict_kind('部分成立，仍需观察') == 'unclear'


def test_r03_all_refuted_table_cannot_release_editing(git_repo: Path, tmp_path: Path):
    text = _text(tmp_path, v1='排除：类型错误', v2='确认排除：与缓存无关')
    items, _, _, _ = run_gates(git_repo, _state(git_repo), text, stage='rca')
    assert 'rca-candidates' in _fails(items)


# R09：「故障现象与复现证据」章节被清空时，证据引用门禁不能跟着跳过
def test_r09_empty_evidence_section_fails_closed(git_repo: Path, tmp_path: Path):
    for body in ('', '- 现象描述: 只有现象没有证据\n'):
        items, _, _, _ = run_gates(git_repo, _state(git_repo), _text(tmp_path, body=body), stage='rca')
        assert 'rca-sections' in _fails(items), repr(body)
    items, _, _, _ = run_gates(git_repo, _state(git_repo), _text(tmp_path), stage='rca')
    assert 'rca-sections' not in _fails(items)


# R13：环境配置文件与 compose 变体都算高危路径
def test_r13_env_and_compose_variants_are_high_risk():
    for rel in (
        'config/prod.env',
        'settings.env',
        'deploy/Prod.env',
        'app/.env.local',
        'docker-compose.override.yml',
        'docker-compose.prod.yml',
        'Docker-Compose.yaml',
        'compose.prod.yml',
    ):
        assert git_guard.is_high_risk_path(rel), rel
    for rel in ('src/env_helper.py', 'environment.py', 'src/docker-compose-builder.py', 'app/envelope.ts'):
        assert not git_guard.is_high_risk_path(rel), rel


# R14：function-bug-finder 的禁用词扫描不豁免 file/where 字段，这边也一样
def test_r14_banned_word_scan_covers_every_field():
    for key in ('file', 'where', 'note'):
        payload = {'version': 1, 'pitfalls': [{'id': 'bd-x', 'title': 't', 'pitfall': 'p', 'check': ['a', 'b', 'c'], 'category': 'logic', 'source': 's', 'tech': ['python'], key: 'a' + HYP + 'b'}]}
        assert export_mod.validate_pitfall_payload(payload), key
        payload['pitfalls'][0][key] = 'a' + ALT + 'b'
        assert export_mod.validate_pitfall_payload(payload) == [], key


def test_r14_validator_still_agrees_with_function_bug_finder():
    fbf_knowledge = load_sibling('function-bug-finder', 'fbf.knowledge')
    if fbf_knowledge is None:
        pytest.skip('旁边没有 function-bug-finder，无法对拍')
    theirs = fbf_knowledge.validate_file
    for key in ('file', 'where'):
        entry = {'id': 'bd-x', 'title': 't', 'pitfall': 'p', 'check': ['a', 'b', 'c'], 'category': 'logic', 'source': 's', 'tech': ['python'], key: 'a' + HYP + 'b'}
        payload = {'version': 1, 'pitfalls': [entry]}
        assert bool(export_mod.validate_pitfall_payload(payload)) == bool(theirs('pitfalls', payload, 'x')), key


# R18：Windows 盘符路径也要能当源码定位
def test_r18_drive_letter_location_is_parsed():
    doc = parse_rca_doc('## 确认根因\n- 源码定位: `C:\\src\\calc.py:12`\n')
    assert [(loc.path, loc.line_no) for loc in doc.locations] == [('C:/src/calc.py', 12)]


# R23：白名单里的 `path#L12` 锚点要归一；带空格又没用反引号的路径要点出来，不能悄悄拆坏
def test_r23_whitelist_anchor_forms_are_normalized():
    doc = parse_rca_doc('## 最小修复方案\n- 允许修改文件: `src/b.py#L3`, `src/c.py:L7`, `src/d.py`\n')
    assert doc.allowed_files == ['src/b.py', 'src/c.py', 'src/d.py']
    doc = parse_rca_doc('## 最小修复方案\n- 允许修改文件: src/my file.py\n')
    assert doc.allowed_files == []
    assert doc.scope_errors and '反引号' in doc.scope_errors[0]


# R24：超过 1MB 的文件也要扫调试残留
def test_r24_large_files_are_still_scanned_for_debug_residue(git_repo: Path):
    baseline = git_guard.capture_baseline(git_repo)
    big = git_repo / 'src' / 'generated.py'
    big.write_text('x = 1\n' * 200000 + 'breakpoint()\n', encoding='utf-8')
    assert big.stat().st_size > 1024 * 1024
    diff = git_guard.diff_since_baseline(git_repo, baseline)
    assert 'src/generated.py' in git_guard.all_changed_files(diff)
    residue, too_large = git_guard.scan_debug_residue(git_repo, baseline, diff)
    assert too_large == []
    assert [r['file'] for r in residue] == ['src/generated.py']


# R25：台账锁文件打不开时不能「无锁继续」
def test_r25_lock_open_failure_fails_closed(tmp_path: Path, monkeypatch):
    import os as real_os

    from bd import common

    def refusing_open(path, *args, **kwargs):
        if str(path).endswith('.json.lock'):
            raise PermissionError(13, 'Permission denied', str(path))
        return real_os.open(path, *args, **kwargs)

    monkeypatch.setattr(common.os, 'open', refusing_open)
    with pytest.raises(common.BdError):
        with common.ledger_lock(tmp_path / 'cases' / 'x.json.lock'):
            pass


# R28：排障编号末尾带换行不能过校验
def test_r28_slug_with_trailing_newline_is_rejected():
    from bd.common import validate_slug

    for bad in ('order-npe\n', 'a\nb', 'x\r'):
        with pytest.raises(Exception):
            validate_slug(bad)
    assert validate_slug('order-npe.fix_1') == 'order-npe.fix_1'


# R27：-o / BD_OUTPUT_DIR 支持 ~
def test_r27_output_dir_expands_tilde(tmp_path: Path, monkeypatch):
    from bd.ledger import resolve_output_dir

    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    assert resolve_output_dir('~/bd-out') == home / 'bd-out'
    monkeypatch.setenv('BD_OUTPUT_DIR', '~/bd-env')
    assert resolve_output_dir(None) == home / 'bd-env'


# R05 / R06：git 读不了要「失败关闭」，真 git 仓库上 git 不可用不能悄悄降级
def test_r06_unusable_git_on_a_real_repo_needs_acknowledgement(git_repo: Path, tmp_path: Path, monkeypatch):
    from bd.common import BdError

    def boom(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory: 'git'")

    monkeypatch.setattr(git_guard.subprocess, 'run', boom)
    with pytest.raises(BdError):
        git_guard.capture_baseline(git_repo)
    acknowledged = git_guard.capture_baseline(git_repo, allow_no_git=True)
    assert acknowledged['is_git'] is False
    assert acknowledged['git_unavailable']
    plain = tmp_path / 'plain'
    plain.mkdir()
    assert git_guard.capture_baseline(plain)['is_git'] is False


def test_r05_diff_reports_git_failures_instead_of_clean(tmp_path: Path):
    (tmp_path / '.git').mkdir()
    (tmp_path / 'a.py').write_text('x = 1\n', encoding='utf-8')
    baseline = {'is_git': True, 'head': 'abc', 'dirty': {}, 'debug_lines': {}, 'tracked_files': {}, 'test_files': None}
    fake = subprocess.CompletedProcess(['git'], 128, '', "fatal: Unable to create '.git/index.lock': File exists.")
    monkey = git_guard._git
    git_guard._git = lambda repo, *args: fake
    try:
        assert git_guard.diff_since_baseline(tmp_path, baseline) is None
    finally:
        git_guard._git = monkey


def test_r24_oversized_files_are_reported_as_unscanned(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    (out / 'rca').mkdir(parents=True)
    write_rca(out, 'case', 'repro-01.log', allowed='`src/big.py`')
    text = (out / 'rca' / 'case.md').read_text(encoding='utf-8')
    state = _state(git_repo, phase='fix', allowed_files=['src/big.py'], fix_released_at='2026-12-13T00:00:00')
    big = git_repo / 'src' / 'big.py'
    big.write_text('breakpoint()\n', encoding='utf-8')
    with open(big, 'ab') as f:
        f.truncate(33 * 1024 * 1024)   # 稀疏文件：超过扫描上限，没必要真写 33MB
    items, _, _, _ = run_gates(git_repo, state, text, stage='verify')
    warns = [g for g in items if g.level == 'WARN' and g.code == 'debug-residue']
    assert warns and 'src/big.py' in warns[0].message and '扫描上限' in warns[0].message
