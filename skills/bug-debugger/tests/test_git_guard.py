"""git_guard 单元测试：脏工作区基线隔离、偷提交检测、路径分类与探针残留扫描。"""
from __future__ import annotations

from pathlib import Path

from conftest import git
from bd.git_guard import (
    all_changed_files,
    capture_baseline,
    compute_changes_fingerprint,
    diff_since_baseline,
    is_high_risk_path,
    is_test_file,
    scan_debug_residue,
)


def test_baseline_isolates_preexisting_dirty_files(git_repo: Path):
    # 排障开始前已有一处未提交修改和一处未跟踪文件（含原有调试打印）
    (git_repo / "src" / "helper.py").write_text(
        'def fmt(x):\n    print("[DEBUG-OLD] keep")\n    return f"[{x}]"\n',
        encoding="utf-8",
    )
    (git_repo / "notes.tmp").write_text("scratch\n", encoding="utf-8")

    baseline = capture_baseline(git_repo)
    diff0 = diff_since_baseline(git_repo, baseline)
    assert all_changed_files(diff0) == []

    # 排障中只修改 src/calc.py，不应牵连 helper.py 与 notes.tmp
    (git_repo / "src" / "calc.py").write_text(
        "def divide(a, b):\n    return 0 if b == 0 else a / b\n",
        encoding="utf-8",
    )
    diff1 = diff_since_baseline(git_repo, baseline)
    assert diff1["modified"] == ["src/calc.py"]
    assert diff1["added"] == []

    # 若排障中又进一步改动原本就脏的 helper.py，必须被检测到
    (git_repo / "src" / "helper.py").write_text(
        'def fmt(x):\n    print("[DEBUG-OLD] keep")\n    print("[DEBUG-NEW] leak")\n    return f"<{x}>"\n',
        encoding="utf-8",
    )
    diff2 = diff_since_baseline(git_repo, baseline)
    assert "src/helper.py" in diff2["modified"]

    # 残留扫描只报新增的 DEBUG-NEW，不误报基线已有的 DEBUG-OLD
    residues, _too_large = scan_debug_residue(git_repo, baseline, diff2)
    assert len(residues) == 1
    assert "DEBUG-NEW" in residues[0]["snippet"]


def test_commit_during_debug_still_captured_and_changes_fingerprint(git_repo: Path):
    baseline = capture_baseline(git_repo)
    fp0 = compute_changes_fingerprint(git_repo, baseline)

    (git_repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0\n", encoding="utf-8")
    git(git_repo, "add", "src/calc.py")
    git(git_repo, "commit", "-m", "sneaky commit")

    diff = diff_since_baseline(git_repo, baseline)
    assert "src/calc.py" in all_changed_files(diff)
    assert compute_changes_fingerprint(git_repo, baseline) != fp0


def test_path_classification():
    assert is_test_file("tests/test_order.py")
    assert is_test_file("app/src/test/java/OrderServiceTest.java")
    assert is_test_file("web/src/role.spec.ts")
    assert not is_test_file("src/order/service.py")

    assert is_high_risk_path("pom.xml")
    assert is_high_risk_path("src/main/resources/application-prod.yml")
    assert is_high_risk_path("db/migrations/V2__alter.sql")
    assert is_high_risk_path("service/common/auth.py")
    assert not is_high_risk_path("src/calc.py")


def test_debug_residue_catches_breakpoint_and_debugger(git_repo: Path):
    baseline = capture_baseline(git_repo)
    (git_repo / "src" / "calc.py").write_text(
        "def divide(a, b):\n    breakpoint()\n    return 0 if b == 0 else a / b\n",
        encoding="utf-8",
    )
    diff = diff_since_baseline(git_repo, baseline)
    hits, _too_large = scan_debug_residue(git_repo, baseline, diff)
    assert any(h["kind"] == "py-debugger" for h in hits)
