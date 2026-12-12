"""测试 sk.py rules 的 --json / --compile / --skip-rules 桥接能力（供 code-implementer 与 CI 复用）。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SK = Path(__file__).resolve().parent.parent / "scripts" / "sk.py"


def _run_sk(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SK), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_rules_json_skip_rules_with_custom_compile_pass(tmp_path: Path):
    src = tmp_path / "src/main/java/com/demo/Demo.java"
    src.parent.mkdir(parents=True)
    src.write_text("package com.demo;\npublic class Demo {}\n", encoding="utf-8")

    r = _run_sk(
        tmp_path, "rules",
        "--files", "src/main/java/com/demo/Demo.java",
        "--skip-rules", "--compile", "--compile-cmd", "true", "--json",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(r.stdout)
    assert data["exit"] == 0
    assert data["status"] == "PASS"
    assert [g["key"] for g in data["gates"]] == ["compile"]
    assert data["gates"][0]["status"] == "PASS"


def test_rules_json_compile_error_returns_structured_json(tmp_path: Path):
    src = tmp_path / "src/main/java/com/demo/Bad.java"
    src.parent.mkdir(parents=True)
    src.write_text("package com.demo;\npublic class Bad {}\n", encoding="utf-8")

    r = _run_sk(
        tmp_path, "rules",
        "--files", "src/main/java/com/demo/Bad.java",
        "--skip-rules", "--compile", "--compile-cmd", "echo 'src/main/java/com/demo/Bad.java:2: error: missing semi' && exit 1",
        "--json",
    )
    assert r.returncode == 1
    data = json.loads(r.stdout)
    assert data["exit"] == 1
    assert data["status"] in ("FAIL", "ERROR")
    assert data["gates"][0]["key"] == "compile"


def test_rules_json_missing_file_returns_exit2_json(tmp_path: Path):
    r = _run_sk(tmp_path, "rules", "--files", "no/such/File.java", "--json")
    assert r.returncode == 2
    data = json.loads(r.stdout)
    assert data["exit"] == 2
    assert "文件不存在" in data["error"]
