"""max 审查回修回归测试的公共步骤（被 test_review_fixes_*.py 复用）。"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sys

from bd.cli import run_argv

SKILL_ROOT = Path(__file__).resolve().parent.parent
SIBLINGS = SKILL_ROOT.parent

DIVIDE_FIX = '''def divide(a, b):
    return 0 if b == 0 else a / b
'''


def run(repo: Path, out_dir: Path, *args: str) -> int:
    return run_argv(['--repo', str(repo), '-o', str(out_dir), *args])


def state(out_dir: Path, slug: str) -> dict:
    return json.loads((out_dir / 'cases' / f'{slug}.json').read_text(encoding='utf-8'))


def red_cmd() -> str:
    """稳定红灯：直接触发除零异常。"""
    return f"{sys.executable} -c 'import src.calc; src.calc.divide(1, 0)'"


def write_rca(
    out_dir: Path,
    slug: str,
    ev: str,
    loc: str = 'src/calc.py:2',
    allowed: str = '`src/calc.py`',
    v1: str = '排除：异常类型不是 TypeError',
    v2: str = '证实：第 2 行直接执行 a / b',
    chain: str = 'divide 未拦截 b == 0 分支导致除零异常。',
) -> None:
    text = f'''# {slug} 故障排查与根因分析

## 故障现象与复现证据
- 现象描述: 除数为 0 时未做防护抛出 ZeroDivisionError
- 复现证据: `{ev}`

## 候选根因排查
| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |
|---|---|---|---|
| C1 | 调用方传参类型错误 | 若成立则报 TypeError | {v1} |
| C2 | divide 缺少除零分支 | 若成立则 b=0 直接触发 ZeroDivisionError | {v2} |

## 确认根因
- 源码定位: `{loc}`
- 因果链: {chain}

## 最小修复方案
- 允许修改文件: {allowed}
- 修复思路: b == 0 时返回 0。
- 回归验证计划: 重跑复现命令转绿。
'''
    (out_dir / 'rca' / f'{slug}.md').write_text(text, encoding='utf-8')


def to_fix(repo: Path, out_dir: Path, slug: str = 'case') -> None:
    """init → repro（实跑红灯）→ 填 RCA → rca --submit，停在 fix 阶段。"""
    assert run(repo, out_dir, 'init', '--case', slug, '--symptom', 'divide 除零崩溃') == 1
    assert run(repo, out_dir, 'repro', '--cmd', red_cmd()) == 1
    write_rca(out_dir, slug, 'repro-01.log')
    assert run(repo, out_dir, 'rca', '--submit') == 1
    assert state(out_dir, slug)['phase'] == 'fix'


def apply_fix(repo: Path) -> None:
    (repo / 'src' / 'calc.py').write_text(DIVIDE_FIX, encoding='utf-8')


def load_sibling(skill: str, module: str):
    """按需加载兄弟技能的包或子模块（如 function-bug-finder 的 fbf.knowledge）；技能目录不存在时返回 None。"""
    scripts = SIBLINGS / skill / 'scripts'
    if not (scripts / module.split('.')[0]).is_dir():
        return None
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    return importlib.import_module(module)


def make_smoke_run(
    dir_: Path,
    tc_id: str = 'TC-002',
    status: str = 'FAIL',
    with_shot: bool = False,
    http_spec: dict | None = None,
    steps: str | None = None,
) -> Path:
    """构造一份 smoke-tester 运行目录（state.json + 证据 JSON + 可选截图）。"""
    (dir_ / 'evidence').mkdir(parents=True)
    evidence = {
        'tc_id': tc_id,
        'exec_mode': 'HTTP',
        'response': {'http_status': 500, 'body_text': 'divide by zero'},
        'console_errors': ['Unhandled 500 on /api/calc'],
    }
    (dir_ / 'evidence' / f'{tc_id}.json').write_text(json.dumps(evidence, ensure_ascii=False), encoding='utf-8')
    if with_shot:
        (dir_ / 'screenshots').mkdir()
        (dir_ / 'screenshots' / f'{tc_id}.png').write_bytes(b'fake-png')
    case = {
        'tc_id': tc_id,
        'title': '除零接口返回 500',
        'status': status,
        'exec_mode': 'HTTP',
        'role': 'admin',
        'entry': 'POST /api/calc/divide',
        'source': '需规#R01 | 代码:`src/calc.py:2`',
        'verdict_reason': 'HTTP 500 divide by zero',
        'steps': steps or '',
        'evidence_file': str(dir_ / 'evidence' / f'{tc_id}.json'),
        'http_spec': http_spec,
    }
    payload = {
        'version': 1,
        'run_id': '20261212-100000-abcd',
        'env_name': 'staging',
        'cases_doc': 'cases/calc.md',
        'cases': [case],
    }
    (dir_ / 'state.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    return dir_
