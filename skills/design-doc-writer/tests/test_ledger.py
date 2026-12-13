"""台账基建：init 建档 / 恢复模式 / 原子写 / 损坏与手编拒绝。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from conftest import read_ledger, write_ledger


def test_init_creates_ledger_and_defaults(dd, repo):
    code, out = dd("init", "--feature", "order-export")
    assert code == 0
    led = read_ledger(repo)
    assert led["phase"] == "intake"
    assert led["project"]["feature"] == "order-export"
    assert led["docs"]["analysis"]["path"] == "docs/agentspace/design-doc-writer/design/order-export/requirements-analysis.md"
    assert led["docs"]["design"]["path"] == "docs/agentspace/design-doc-writer/design/order-export/design.md"
    assert led["adrs_dir"] == "docs/agentspace/design-doc-writer/adr"
    assert len(led["manifest"]["sections"]) == 16  # 6 analysis + 10 design
    # shape=api 预置：ui 停用，cache/release 默认停用
    sec = {s["id"]: s["enabled"] for s in led["manifest"]["sections"]}
    assert sec["ui"] is False and sec["cache"] is False and sec["release"] is False
    assert sec["overview"] is True and sec["tdd"] is True
    assert led["history"][0]["event"] == "init"
    assert out.rstrip().splitlines()[-1].startswith("next_step: ")
    # 日志已建立
    assert (repo / "docs" / "agentspace" / "design-doc-writer" / "dd.log").is_file()


def test_init_shape_web_enables_ui_cache(dd, repo):
    assert dd("init", "--feature", "f", "--shape", "web")[0] == 0
    sec = {s["id"]: s["enabled"] for s in read_ledger(repo)["manifest"]["sections"]}
    assert sec["ui"] is True and sec["cache"] is True and sec["release"] is False


def test_init_rejects_bad_feature(dd, repo):
    code, out = dd("init", "--feature", "a b/c")
    assert code == 2
    assert "错误" in out


def test_init_resume_never_resets(dd, repo):
    import dd as ddmod
    dd("init", "--feature", "order-export")
    lp = ddmod.ledger_path(repo, "order-export")
    before = lp.read_text(encoding="utf-8")
    code, out = dd("init", "--feature", "order-export")  # 同 feature 重复 init 不重置
    assert code == 0
    after = lp.read_text(encoding="utf-8")
    assert before == after
    assert "恢复模式" in out


def test_init_warns_when_agent_not_ignored(dd, tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("node_modules\n", encoding="utf-8")
    code, out = dd("init", "--feature", "f", "--repo", tmp_path, cwd=tmp_path)
    assert code == 0
    assert "提醒" in out and ".gitignore" in out


def test_status_without_ledger_exit2(dd, repo):
    code, out = dd("status")
    assert code == 2
    assert "错误" in out and "init" in out
    assert out.rstrip().splitlines()[-1].startswith("next_step: ")


def test_corrupt_ledger_exit2(dd, booted):
    import dd as ddmod
    ddmod.ledger_path(booted).write_text("{oops", encoding="utf-8")
    code, out = dd("status")
    assert code == 2
    assert "损坏" in out


def test_hand_edited_version_exit2(dd, booted):
    led = read_ledger(booted)
    led["version"] = 99
    write_ledger(booted, led)
    code, out = dd("status")
    assert code == 2
    assert "禁止手编" in out or "version" in out


def test_missing_fields_exit2(dd, booted):
    led = read_ledger(booted)
    del led["docs"]
    write_ledger(booted, led)
    assert dd("status")[0] == 2


def test_atomic_write_survives_serialize_error(booted, monkeypatch):
    """序列化抛异常时原文件完好、无 .tmp 残留。"""
    import dd.ledger as ddmod  # save_ledger 与它的 json 落盘都在台账层

    lp = ddmod.ledger_path(booted)
    before = lp.read_text(encoding="utf-8")
    ledger = ddmod.load_ledger(booted)
    ledger["phase"] = "analyzing"

    def boom(*a, **k):
        raise RuntimeError("disk full simulation")

    monkeypatch.setattr(ddmod.json, "dump", boom)
    with pytest.raises(RuntimeError):
        ddmod.save_ledger(booted, ledger)
    assert lp.read_text(encoding="utf-8") == before
    assert not list((lp.parent).glob(f"{lp.name}.tmp-*"))


def test_imports_are_stdlib_only():
    """纯 stdlib 约束：AST 解析入口、dd/ 包各模块与 utils.py 的顶层 import，全部落在 stdlib。

    utils 是本技能 scripts/ 下的兄弟模块（镜像 sensors-analyze 的同名助手面），
    dd 是引擎自己的包；两者属白名单，第三方依赖一律不引入。
    """
    import ast

    import dd as ddmod  # noqa: N813
    pkg = Path(ddmod.__file__).parent
    local = {"utils", "dd"}
    files = [pkg.parent / "dd.py", pkg.parent / "utils.py", *sorted(pkg.glob("*.py"))]
    assert len(files) >= 6  # 入口 + utils + 包里至少 4 个模块
    for mod_file in files:
        src = mod_file.read_text(encoding="utf-8")
        mods: set[str] = set()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods.add(node.module.split(".")[0])
        nonstd = {m for m in mods if m not in set(sys.stdlib_module_names)} - local
        assert not nonstd, f"{mod_file.name} 非 stdlib 依赖：{nonstd}"


def test_engine_is_split_into_package_behind_thin_entry():
    """引擎按职责拆在 dd/ 包里，入口 dd.py 只负责导入与退出码透传；单个模块别再长回单文件。"""
    import dd as ddmod

    pkg = Path(ddmod.__file__).parent
    entry = (pkg.parent / "dd.py").read_text(encoding="utf-8")
    assert "def cmd_" not in entry and len(entry.splitlines()) < 40
    sizes = {f.name: len(f.read_text(encoding="utf-8").splitlines()) for f in pkg.glob("*.py")}
    assert max(sizes.values()) <= 700, sizes
