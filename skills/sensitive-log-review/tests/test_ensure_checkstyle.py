"""jar 缺失时的行为：ensure_checkstyle（已存在跳过、wget → curl 顺延、拿不到只提示）；scan 只跳过 POJO 注释检查、不以 2 退出。"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import slr.scanners.comment_scan as cs

ensure = importlib.import_module("ensure_checkstyle")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
ENSURE_CLI = SCRIPTS_DIR / "ensure_checkstyle.py"
JAR_NAME = "checkstyle-13.7.0-all.jar"
GOOD_JAR = b"fake checkstyle jar"
FAKE_URL = "https://example.invalid/download/all.jar?v=13.7.0"    # URL 里的名字故意和目标文件名不同


def _scripts_without_jar(dst: Path) -> Path:
    """把 scripts/ 拷到 dst 但不带 jar，模拟「装了技能、jar 不在」的目录。"""
    scripts = dst / "scripts"
    shutil.copytree(SCRIPTS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__", JAR_NAME))
    return scripts


class _Proc:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode
        self.stderr = "boom\n"


@pytest.fixture
def skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """保存目录、引擎的 jar 路径与 SHA256 基线都指到临时目录。→ (jar, install, calls)；calls 记录每条下载命令的完整参数

    install(plan) 装下载命令替身：plan 是 命令名 → 退出码（None = 该命令不存在，"timeout" = 超时，
    "partial" = 写了一半文件后以退出码 8 失败），退出码 0 或 partial 时把 content 写到 -O / -o 指向的文件。
    """
    cs_dir = tmp_path / "checkstyle"
    cs_dir.mkdir()
    jar = cs_dir / JAR_NAME
    baseline = cs_dir / f"{JAR_NAME}.sha256"
    baseline.write_text(f"{hashlib.sha256(GOOD_JAR).hexdigest()}  {JAR_NAME}\n", encoding="utf-8")
    monkeypatch.setattr(cs, "CHECKSTYLE_JAR", jar)
    monkeypatch.setattr(cs, "CHECKSTYLE_SHA256", baseline)
    monkeypatch.setattr(ensure, "CHECKSTYLE_URL", FAKE_URL)
    monkeypatch.setattr(ensure, "CHECKSTYLE_DIR", cs_dir)
    calls: list[list[str]] = []

    def install(plan: dict[str, object], content: bytes = GOOD_JAR) -> None:
        def which(name: str):
            return None if plan.get(name) is None else f"/usr/bin/{name}"

        def fake_run(cmd: list[str], **kwargs):
            calls.append(cmd)
            code = plan[cmd[0]]
            if code == "timeout":
                raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
            if code == 0 or code == "partial":
                out_flag = "-O" if cmd[0] == "wget" else "-o"
                Path(cmd[cmd.index(out_flag) + 1]).write_bytes(content)
            return _Proc(8 if code == "partial" else code)

        monkeypatch.setattr(ensure.shutil, "which", which)
        monkeypatch.setattr(ensure.subprocess, "run", fake_run)

    return jar, install, calls


def _run(capsys) -> tuple[int, str]:
    code = ensure.main()
    return code, capsys.readouterr().out


def test_existing_jar_is_left_alone(skill, capsys):
    jar, install, calls = skill
    jar.write_bytes(GOOD_JAR)
    install({"wget": 0, "curl": 0})

    code, out = _run(capsys)

    assert code == 0 and calls == [] and "已存在" in out


@pytest.mark.parametrize("broken", ["坏 jar", "缺基线"])
def test_existing_jar_failing_verification_only_warns_and_is_never_overwritten(skill, capsys, broken):
    """已存在的 jar 校验不过（截断 / 被替换 / 基线缺失）不能报 OK：scan 会带着它跳过注释检查。
    按既定取舍不自动覆盖已有文件——只提示，由人删掉后重跑再下载。"""
    jar, install, calls = skill
    jar.write_bytes(b"truncated" if broken == "坏 jar" else GOOD_JAR)
    if broken == "缺基线":
        cs.CHECKSTYLE_SHA256.unlink()
    before = jar.read_bytes()
    install({"wget": 0, "curl": 0})

    code, out = _run(capsys)

    assert code == 0 and calls == []
    assert "[WARN]" in out and "[OK]" not in out and ("SHA256 校验失败" if broken == "坏 jar" else "基线缺失") in out
    assert jar.read_bytes() == before


def test_ensure_existing_jar_with_missing_baseline_names_the_real_fix(skill, capsys):
    """基线文件缺失时「删掉 jar 重跑」是个死循环提示：重跑 → 下载 → 还是校验不过 → 被丢弃。"""
    jar, install, calls = skill
    jar.write_bytes(b"whatever")
    cs.CHECKSTYLE_SHA256.unlink()
    install({"wget": 0, "curl": 0})

    code, out = _run(capsys)

    assert code == 0 and calls == [] and jar.read_bytes() == b"whatever"
    assert "[WARN]" in out and "SHA256 基线缺失" in out and "删除" not in out


def test_interrupted_download_leaves_no_part_file(skill, capsys):
    """真实下载器中途失败会留下半截文件：.part 必须被清掉，否则下次会被当成完整 jar。"""
    jar, install, calls = skill
    install({"wget": "partial", "curl": None})

    code, out = _run(capsys)

    assert code == 0 and "[WARN]" in out and "wget 退出码 8" in out
    assert not jar.exists() and list(jar.parent.glob("*.part")) == []


@pytest.mark.parametrize(
    ("plan", "expected_calls", "downloaded", "missing"),
    [
        ({"wget": 0, "curl": 0}, ["wget"], True, ()),                    # wget 能用就只用 wget
        ({"wget": None, "curl": 0}, ["curl"], True, ()),                  # 没有 wget → curl
        ({"wget": 8, "curl": 0}, ["wget", "curl"], True, ()),             # wget 失败也顺延到 curl
        ({"wget": "timeout", "curl": 0}, ["wget", "curl"], True, ()),     # wget 超时同样顺延
        ({"wget": None, "curl": None}, [], False, ("wget 不存在", "curl 不存在")),   # 两个都不存在 → 放弃
        ({"wget": 4, "curl": 22}, ["wget", "curl"], False, ("wget 退出码 4", "curl 退出码 22")),  # 两个都失败 → 放弃
        ({"wget": "timeout", "curl": None}, ["wget"], False, ("wget 超时", "curl 不存在")),
    ],
)
def test_wget_then_curl_then_give_up(skill, capsys, plan, expected_calls, downloaded, missing):
    jar, install, calls = skill
    install(plan)

    code, out = _run(capsys)

    assert code == 0                                   # 拿不到也不中断流程
    assert [cmd[0] for cmd in calls] == expected_calls
    # 落盘路径由脚本写死（wget -O / curl -o），不从 URL 取名：都指向目标目录下的 .part 临时文件
    out_flags = {"wget": "-O", "curl": "-o"}
    part = jar.with_name(f"{jar.name}.{os.getpid()}.part")
    assert all(cmd[cmd.index(out_flags[cmd[0]]) + 1] == str(part) for cmd in calls)
    assert all(cmd[-1] == FAKE_URL for cmd in calls)
    assert jar.is_file() is downloaded
    assert ("[WARN]" in out) is not downloaded
    assert all(fragment in out for fragment in missing)
    assert list(jar.parent.glob("*.part")) == []      # 不留半截文件


def test_downloaded_jar_must_match_pinned_sha256(skill, capsys):
    jar, install, calls = skill
    install({"wget": 0, "curl": 0}, content=b"tampered")

    code, out = _run(capsys)

    assert code == 0 and not jar.exists()
    assert "[WARN]" in out and "SHA256" in out and "已丢弃" in out
    assert list(jar.parent.glob("*.part")) == []


def test_blank_url_only_warns(skill, capsys, monkeypatch):
    jar, install, calls = skill
    monkeypatch.setattr(ensure, "CHECKSTYLE_URL", "")
    install({"wget": 0, "curl": 0})

    code, out = _run(capsys)

    assert code == 0 and calls == [] and not jar.exists()
    assert "未配置下载地址" in out


def test_declared_dir_and_filename_are_where_scan_looks():
    """顶部声明的目录 + 文件名拼出的路径必须就是引擎查找的路径，否则下载了 scan 也用不上。"""
    assert ensure.CHECKSTYLE_DIR / ensure.CHECKSTYLE_FILENAME == cs.CHECKSTYLE_JAR


def test_standalone_run_exits_zero_without_download_tools(tmp_path: Path):
    """按真实用法跑临时副本：jar 缺失且没有 wget / curl → 只提示、exit 0，不碰仓库里的真 jar。"""
    scripts = _scripts_without_jar(tmp_path)
    # 副本里把地址常量换成假地址：仓库里的占位填没填，这里都走"两个命令都不存在"分支
    fake_url = f'CHECKSTYLE_URL = "https://example.invalid/{JAR_NAME}"'
    src, replaced = re.subn(r"^CHECKSTYLE_URL = .*$", fake_url, ENSURE_CLI.read_text(encoding="utf-8"), flags=re.M)
    assert replaced == 1
    (scripts / ENSURE_CLI.name).write_text(src, encoding="utf-8")
    cs_dir = scripts / "checkstyle"
    empty_path = tmp_path / "empty-bin"
    empty_path.mkdir()

    r = subprocess.run(
        [sys.executable, str(scripts / ENSURE_CLI.name)],
        capture_output=True, text=True, env={"PATH": str(empty_path)},
    )

    assert r.returncode == 0, r.stderr
    assert "[WARN] Checkstyle jar 取不到" in r.stdout
    assert "wget 不存在" in r.stdout and "curl 不存在" in r.stdout
    assert sorted(p.name for p in cs_dir.iterdir()) == [f"{JAR_NAME}.sha256", "pojo-field-doc.xml"]


def test_scan_skips_comment_check_instead_of_failing_when_jar_missing(tmp_path: Path):
    """jar 不在时 scan 的退出码仍按门禁走：没有发现就是 0，只把「跳过」记进 failures；显式 --strict 才算 2。"""
    if shutil.which("java") is None:
        pytest.skip("scan 先查 java 再查 jar，没有 java 走的是另一条分支")
    scripts = _scripts_without_jar(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    dto = repo / "src/main/java/com/demo/dto/OrderDTO.java"
    dto.parent.mkdir(parents=True)
    dto.write_text("package com.demo.dto;\npublic class OrderDTO {\n    private String remark;\n}\n", encoding="utf-8")

    def scan(*extra: str):
        return subprocess.run(
            [sys.executable, str(scripts / "slr.py"), "scan", "-r", str(repo), "-b", "main",
             "-o", str(tmp_path / "out"), *extra],
            capture_output=True, text=True,
        )

    r = scan()
    assert r.returncode == 0, r.stdout + r.stderr            # 不是 2：缺 jar 不算执行错误
    assert "[PASS]" in r.stdout and "failures=1" in r.stdout
    failures = json.loads((tmp_path / "out" / "findings.json").read_text(encoding="utf-8"))["failures"]
    assert len(failures) == 1 and failures[0]["step"] == "comment_scan"
    assert failures[0]["reason"].startswith("Checkstyle jar 不存在")

    assert scan("--strict").returncode == 2                  # 显式要严格时才把「跳过」当错误
