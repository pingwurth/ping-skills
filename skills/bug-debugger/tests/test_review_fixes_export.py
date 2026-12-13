"""max 审查回修：下游回流草案与 smoke 现场导入的回归（编号对应审查清单序号）。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import pytest

from bd import export as export_mod
from bd.common import BANNED_WORDS
from bd.rca import parse_rca_doc
from _rf_helpers import (
    SIBLINGS,
    SKILL_ROOT,
    apply_fix,
    load_sibling,
    make_smoke_run,
    red_cmd,
    run,
    state,
    to_fix,
    write_rca,
)

HYP = BANNED_WORDS[0]
ALT = chr(0x5047) + chr(0x5B9A)  # 「假定」：function-bug-finder 不禁，导出校验也不该拦


def _entry(**over) -> dict:
    entry = {
        'id': 'bd-x',
        'title': 't',
        'pitfall': 'p',
        'check': ['a', 'b', 'c'],
        'category': 'logic',
        'source': 's',
        'tech': ['python'],
    }
    entry.update(over)
    return entry


CORPUS = [
    ({'version': 1, 'pitfalls': []}, 'F32 空数组'),
    ({'version': 1, 'pitfalls': [_entry()]}, '正常条目'),
    ({'version': 1, 'pitfalls': [_entry(check=['x' * 850, 'b', 'c'])]}, 'F28 check 单条超 800'),
    ({'version': 1, 'pitfalls': [_entry(versions=['spring-boot 2.7'])]}, 'F29 versions 是数组'),
    ({'version': 1, 'pitfalls': [_entry(versions='spring-boot 2.7')]}, 'versions 是字符串'),
    ({'version': 1, 'pitfalls': [_entry(versions='v' * 161)]}, 'F29 versions 超长'),
    ({'version': 1, 'pitfalls': [_entry(tech=['a' * 801])]}, 'tech 单条超长'),
    ({'version': 1, 'pitfalls': [_entry(tech=['a', 'a'])]}, 'tech 未查重的照常放行'),
    ({'version': 1, 'pitfalls': [_entry(title='x' * 121)]}, 'title 超长'),
    ({'version': 1, 'pitfalls': [_entry(category='other')]}, 'category 非法'),
    ({'version': 1, 'pitfalls': [_entry(id='Bad_Id')]}, 'id 非法'),
    ({'version': 1, 'pitfalls': [_entry(pitfall='接口' + ALT + '调用方已完成鉴权')]}, 'F30 含「假定」'),
    ({'version': 1, 'pitfalls': [_entry(pitfall='a' + HYP + 'b')]}, '含禁用词'),
    ({'version': 'x', 'pitfalls': [_entry()]}, 'version 非整数'),
    ({'version': 1, 'pitfalls': [_entry(), _entry()]}, 'id 重复'),
    ({'version': 1, 'pitfalls': [_entry(check=['a', 'b', 'c', 'd', 'e', 'f', 'g'])]}, 'check 超过 6 条'),
    ({'version': 1, 'pitfalls': [_entry(check=['', 'b', 'c'])]}, 'check 有空串'),
    ({'version': 1, 'pitfalls': [_entry(source='')]}, 'source 为空'),
    ({'version': 1, 'pitfalls': [_entry(extra_field='x')]}, '多余字段'),
    ({'version': 1}, '缺 pitfalls 键'),
]


def _fbf(module: str):
    mod = load_sibling('function-bug-finder', 'fbf.' + module)
    if mod is None:
        pytest.skip('旁边没有 function-bug-finder，无法对拍')
    return mod


# F28 / F29 / F30 / F32：避坑提案校验与 function-bug-finder 的 validate_file 同口径
def test_pitfall_validator_agrees_with_function_bug_finder():
    fbf_validate = _fbf('knowledge').validate_file
    for payload, label in CORPUS:
        mine = export_mod.validate_pitfall_payload(payload, label)
        theirs = fbf_validate('pitfalls', payload, label)
        assert bool(mine) == bool(theirs), (label, mine, theirs)


def test_f30_banned_words_match_function_bug_finder():
    assert BANNED_WORDS == tuple(_fbf('config').BANNED_PROMPT_WORDS)
    assert export_mod.validate_pitfall_payload({'version': 1, 'pitfalls': [_entry(pitfall='接口' + ALT + '已鉴权')]}) == []


# F31：长编号截断后不能撞 id
def test_f31_long_slugs_get_distinct_pitfall_ids():
    rca = parse_rca_doc('## 最小修复方案\n- 允许修改文件: `src/a.py`\n')
    stem = 'order-refund-amount-mismatch-after-tax-rounding-fix-'
    a = export_mod.build_pitfall_draft(stem + 'a', {}, rca)['pitfalls'][0]['id']
    b = export_mod.build_pitfall_draft(stem + 'b', {}, rca)['pitfalls'][0]['id']
    assert a != b
    for value in (a, b):
        assert re.fullmatch(r'[a-z0-9][a-z0-9-]{1,48}', value), value
        assert value.startswith('bd-')


# F33：回归用例草案同样要过禁用词检查
def test_f33_regression_case_draft_rejects_banned_words(git_repo: Path, tmp_path: Path, capsys):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    write_rca(out, 'case', 'repro-01.log', chain='接口' + HYP + '调用方已完成鉴权，导致越权写入')
    assert run(git_repo, out, 'export', '--kind', 'test-case') == 2
    assert not (out / 'exports' / 'case-tc.md').exists()
    assert run(git_repo, out, 'export', '--kind', 'pitfall') == 2
    assert not (out / 'exports' / 'case-pitfall.json').exists()


def test_banned_pitfall_text_is_never_written(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    # 根因字段本身干净，但用户润色后的提案文本含禁用词：复检必须拦
    draft = out / 'polished.json'
    draft.write_text(json.dumps({'version': 1, 'pitfalls': [_entry(pitfall='a' + HYP + 'b')]}, ensure_ascii=False), encoding='utf-8')
    assert run(git_repo, out, 'export', '--validate', str(draft)) == 1


# F34（复核不成立）：`{{SMOKE_PREFIX}}` 就是 test-case-generator 文档里的占位符写法，草案沿用
def test_f34_smoke_prefix_placeholder_follows_case_format(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify') == 0
    assert run(git_repo, out, 'finish', '--export', 'test-case') == 0
    draft = (out / 'exports' / 'case-tc.md').read_text(encoding='utf-8')
    assert '{{SMOKE_PREFIX}}' in draft
    fmt = SIBLINGS / 'test-case-generator' / 'references' / 'case-format.md'
    if fmt.is_file():
        assert '{{SMOKE_PREFIX}}' in fmt.read_text(encoding='utf-8')


# F16：回归用例草案要能被 test-case-generator 解析并通过用例级门禁
def test_f16_regression_case_draft_is_parseable_by_test_case_generator(git_repo: Path, tmp_path: Path):
    tc_parser = load_sibling('test-case-generator', 'tc.parser')
    tc_gates = load_sibling('test-case-generator', 'tc.gates')
    out = tmp_path / 'out'
    to_fix(git_repo, out)
    apply_fix(git_repo)
    assert run(git_repo, out, 'verify') == 0
    assert run(git_repo, out, 'finish', '--export', 'test-case') == 0
    draft = (out / 'exports' / 'case-tc.md').read_text(encoding='utf-8')
    assert 'TC-REG' not in draft
    tc_id = re.search(r'^### (TC-\d+):', draft, re.M).group(1)
    if tc_parser is None or tc_gates is None:
        pytest.skip('旁边没有 test-case-generator，无法对拍')
    block = draft[draft.index('### ' + tc_id):]
    doc_text = (
        '# 回归用例\n格式版本: 1\n状态: Draft\n需规文档: spec.md\n代码范围: src\n\n'
        '## 测试范围与输入\n- 需规文档：spec.md\n\n'
        '## 需规与代码偏差仲裁\n无偏差\n\n'
        '## 需求条款追溯矩阵\n| 条款ID | 需规要点 | 对应案例ID | 覆盖说明 |\n|---|---|---|---|\n'
        f'| R01 | 除零防护 | {tc_id} | 回归防护 |\n\n'
        '## 环境与前置约定\n- 逻辑角色：`user`；凭据由本地 `env.json` 提供。\n\n'
        '## 测试案例清单\n\n' + block + '\n## 复核记录\n- 第一轮（需规反向追溯）：略。\n- 第二轮（代码实证与对抗边界）：略。\n'
    )
    doc = tc_parser.parse_cases_doc(doc_text)
    assert [c.tc_id for c in doc.cases] == [tc_id]
    assert doc.bad_case_headings == []
    items = tc_gates.run_gates(doc, git_repo, None, strict=False)
    mine = [
        g.message
        for g in items
        if g.level == 'FAIL' and (tc_id in g.message or g.code in ('case-schema', 'case-deps-dag'))
    ]
    assert mine == []
    case = doc.cases[0]
    assert case.code_refs, '来源须带仓库内真实代码位置'


def test_regression_case_draft_reuses_smoke_entry_and_http_spec(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    http_spec = {
        'body': {'a': 1, 'b': 0},
        'expect': {'http_status': 200, 'business_code': 0},
    }
    sm = make_smoke_run(tmp_path / 'sm-run', http_spec=http_spec)
    assert run(git_repo, out, 'init', '--case', 'smk', '--from-smoke', str(sm)) == 1
    assert run(git_repo, out, 'repro', '--unreproducible', '--because', '只有测试环境能复现') == 1
    write_rca(out, 'smk', 'smoke-import.json')
    assert run(git_repo, out, 'rca', '--submit') == 1
    assert run(git_repo, out, 'approve', '--because', '同意') == 1
    apply_fix(git_repo)
    (git_repo / 'tests' / 'test_reg.py').write_text(
        'from src.calc import divide\n\n\ndef test_zero():\n    assert divide(9, 0) == 0\n', encoding='utf-8'
    )
    assert run(git_repo, out, 'verify', '--regression-cmd', f'{sys.executable} -m pytest tests/test_reg.py') == 0
    assert run(git_repo, out, 'finish', '--export', 'test-case') == 0
    draft = (out / 'exports' / 'smk-tc.md').read_text(encoding='utf-8')
    assert '- **冒烟**: 是' in draft
    assert '- **执行方式**: HTTP' in draft
    assert '- **入口**: `POST /api/calc/divide`' in draft
    assert '```smoke-http' in draft
    assert 'TC-901' in draft


# F17：截图按 smoke-tester 的固定落点 screenshots/<tc_id>.png 解析
def test_f17_smoke_import_resolves_the_screenshot(git_repo: Path, tmp_path: Path):
    out = tmp_path / 'out'
    sm = make_smoke_run(tmp_path / 'sm-run', with_shot=True)
    assert run(git_repo, out, 'init', '--case', 'shot', '--from-smoke', str(sm)) == 1
    imported = json.loads((out / 'evidence' / 'shot' / 'smoke-import.json').read_text(encoding='utf-8'))
    assert imported['evidence']['screenshot']
    assert Path(imported['evidence']['screenshot']).name == 'TC-002.png'
    # 没有截图时为空而不是编一个路径
    bare = make_smoke_run(tmp_path / 'sm-bare')
    assert run(git_repo, out, 'init', '--case', 'bare', '--from-smoke', str(bare)) == 1
    imported = json.loads((out / 'evidence' / 'bare' / 'smoke-import.json').read_text(encoding='utf-8'))
    assert imported['evidence']['screenshot'] is None
