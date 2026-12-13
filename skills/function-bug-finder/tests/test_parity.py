"""与 code-review-p 的对拍: 共享用例集逐字节相同; 协议发射器只比 crp 多禁用词那一段。

两个技能各自带一份副本(技能要自包含安装, 不能 import)。此前「口径一致」只靠两份用例集
恰好相同、两份 protocol.py 恰好只差一处 —— 都没有测试守着: 一侧改了, 两侧照样全绿。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
_SKILL = Path(__file__).resolve().parents[1]
REPO = _SKILL.parent
PEER_FIXTURES = REPO / "code-review-p" / "tests" / "fixtures"
PEER_PROTOCOL = REPO / "code-review-p" / "scripts" / "crp" / "protocol.py"
OURS_PROTOCOL = _SKILL / "scripts" / "fbf" / "protocol.py"


@pytest.mark.parametrize("name", ["dedup_cases.json", "aggregate_cases.json"])
@pytest.mark.skipif(not PEER_FIXTURES.is_dir(), reason="仓库布局里没有 code-review-p(单独安装时)")
def test_共享用例集与_code_review_p_逐字节相同(name):
    ours, theirs = (FIXTURES / name).read_bytes(), (PEER_FIXTURES / name).read_bytes()
    assert ours == theirs, (
        f"{name} 与 code-review-p 的那份不一致: 去重 / 聚合的口径要两侧同改, 否则「与 code-review-p 一致」只是空话")


def _normalized(path: Path) -> str:
    """摘掉模块说明、禁用词与协议标记中和那两段之后的发射器源码。"""
    text = path.read_text(encoding="utf-8")
    text = text[text.index("from __future__"):]                          # 模块说明各自成文, 不比
    text = re.sub(r"(?m)^from \.words import .*\n", "", text)
    text = re.sub(r"(?ms)^def guard_text\(.*?\n\n\n", "", text)
    text = re.sub(r"(?ms)^def _no_markers\(.*?\n\n\n", "", text)         # 协议标记中和: 同属 fbf 独有的出口处理
    text = re.sub(r"(?ms)^    # --- fbf:.*?# --- fbf end ---\n", "", text)
    return text


@pytest.mark.skipif(not PEER_PROTOCOL.is_file(), reason="仓库布局里没有 code-review-p(单独安装时)")
def test_协议发射器只比_crp_多禁用词那一段():
    assert _normalized(OURS_PROTOCOL) == _normalized(PEER_PROTOCOL), (
        "fbf/protocol.py 与 crp/protocol.py 在禁用词那一段之外出现了差异: 发射器的结构约定要同步两份")
    raw = OURS_PROTOCOL.read_text(encoding="utf-8")                      # 摘掉的那段确实还在
    assert "def guard_text(" in raw and raw.count("# --- fbf: ") == 1 and "# --- fbf end ---" in raw
