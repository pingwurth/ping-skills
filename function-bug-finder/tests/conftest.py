"""pytest 夹具: 把 scripts/ 与 tests/ 放进 sys.path, 提供端到端驱动。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from driver import Driver, make_repo  # noqa: E402


def _new_driver(root: Path, rich: bool = False) -> Driver:
    repo = root / "repo"
    repo.mkdir()
    make_repo(repo)
    return Driver(repo, root / "home", rich=rich)


@pytest.fixture
def driver(tmp_path) -> Driver:
    """全新的夹具仓库与空的 FBF_HOME; 还没有 start。"""
    return _new_driver(tmp_path)


@pytest.fixture(scope="module")
def plain_run(tmp_path_factory) -> Driver:
    """跑完整场(plain 剧本)的驱动, 供多个断言共用。"""
    drv = _new_driver(tmp_path_factory.mktemp("plain"))
    drv.start("OrderService.calculateTotal")          # 两个重载同名 → 第一步是追问
    rc, _ = drv.run_to_finish()
    assert rc == 0, drv.payload
    return drv


@pytest.fixture(scope="module")
def rich_run(tmp_path_factory) -> Driver:
    """跑完整场(rich 剧本: 候选各不相同、裁决混合、有验证失败、补漏有新发现)。"""
    drv = _new_driver(tmp_path_factory.mktemp("rich"), rich=True)
    drv.start("OrderService.calculateTotal")
    rc, _ = drv.run_to_finish()
    assert rc == 0, drv.payload
    return drv
