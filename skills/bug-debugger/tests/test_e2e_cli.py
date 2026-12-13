"""端到端 CLI 测试：覆盖单测失败、smoke-tester FAIL、受控降级及非 git 目录四类完整闭环。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

from bd.cli import run_argv
from conftest import git


def _run(repo: Path, out_dir: Path, *args: str) -> int:
    return run_argv(["--repo", str(repo), "-o", str(out_dir), *args])


def _fill_rca(out_dir: Path, slug: str, ev_name: str, loc: str, allowed: str) -> None:
    rca_file = out_dir / "rca" / f"{slug}.md"
    rca_file.write_text(
        f"# {slug} 故障排查与根因分析\n\n"
        "## 故障现象与复现证据\n"
        "- 现象描述: 除数为 0 时未做防护抛出 ZeroDivisionError\n"
        f"- 复现证据: `{ev_name}`\n\n"
        "## 候选根因排查\n"
        "| 编号 | 候选根因 | 证伪/证实预期 | 排查结论 |\n"
        "|---|---|---|---|\n"
        "| C1 | 测试用例断言写错 | 若成立则业务要求抛异常 | 排除：规格明确要求除零返回 0 |\n"
        "| C2 | divide 函数缺少除零分支 | 若成立则 b=0 直接触发 ZeroDivisionError | 证实：定位在源码第 2 行 |\n\n"
        "## 确认根因\n"
        f"- 源码定位: `{loc}`\n"
        "- 因果链: divide 直接执行 a / b，b == 0 触发未捕获异常。\n\n"
        "## 最小修复方案\n"
        f"- 允许修改文件: {allowed}\n"
        "- 修复思路: 在 divide 中判断 b == 0 返回 0。\n"
        "- 回归验证计划: 重跑 pytest 复现用例并全绿。\n",
        encoding="utf-8",
    )


def _load_fbf_validate_file():
    """直接加载仓库内 function-bug-finder 的校验函数，验证导出避坑 JSON 零误差兼容。"""
    fbf_scripts = Path(__file__).resolve().parents[2] / "function-bug-finder" / "scripts"
    if not (fbf_scripts / "fbf" / "knowledge.py").is_file():
        return None
    if str(fbf_scripts) not in sys.path:
        sys.path.insert(0, str(fbf_scripts))
    spec = importlib.util.spec_from_file_location("fbf_kn_check", fbf_scripts / "fbf" / "knowledge.py")
    assert spec is not None
    import fbf.knowledge as fbf_kn  # type: ignore

    return fbf_kn.validate_file


def test_e2e_unit_test_failure_and_fbf_export_compat(git_repo: Path, tmp_path: Path, capsys):
    out_dir = tmp_path / "out"
    # 排障前已有无关脏文件，验证全程不被误伤
    (git_repo / "unrelated.txt").write_text("preexisting\n", encoding="utf-8")

    # 1. init
    assert _run(git_repo, out_dir, "init", "--case", "div-zero", "--symptom", "divide 除零崩溃") == 1
    assert (out_dir / "rca" / "div-zero.md").is_file()

    # 2. 尝试在 repro 前偷改生产代码 → 拦截
    (git_repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0\n", encoding="utf-8")
    assert _run(git_repo, out_dir, "repro", "--cmd", f"{sys.executable} -m pytest tests/test_calc.py") == 1
    assert "premature-edit" in capsys.readouterr().out
    git(git_repo, "checkout", "--", "src/calc.py")

    # 3. 实跑红灯复现（并携带模拟密钥验证脱敏）
    repro_cmd = (
        f'{sys.executable} -c "import sys; '
        "print('Authorization: Bearer super_secret_token_9999 password=my_pwd'); "
        'import src.calc; src.calc.divide(1, 0)"'
    )
    assert _run(git_repo, out_dir, "repro", "--cmd", repro_cmd) == 1
    repro_log = (out_dir / "evidence" / "div-zero" / "repro-01.log").read_text(encoding="utf-8")
    assert "super_secret_token_9999" not in repro_log
    assert "my_pwd" not in repro_log
    assert "<REDACTED>" in repro_log

    # 4. 填写 RCA 并提交 → 低风险自动放行进入 fix
    _fill_rca(out_dir, "div-zero", "repro-01.log", "src/calc.py:2", "`src/calc.py`")
    assert _run(git_repo, out_dir, "rca", "--submit") == 1
    state = json.loads((out_dir / "cases" / "div-zero.json").read_text(encoding="utf-8"))
    assert state["phase"] == "fix"

    # 5. 修复中误留调试探针 → verify 拦截 debug-residue
    (git_repo / "src" / "calc.py").write_text(
        'def divide(a, b):\n    print("[DEBUG-a1] b=", b)\n    return 0 if b == 0 else a / b\n',
        encoding="utf-8",
    )
    assert _run(
        git_repo, out_dir, "verify", "--repro-cmd", repro_cmd,
        "--regression-cmd", f"{sys.executable} -m pytest tests/test_calc.py",
    ) == 1
    assert "debug-residue" in capsys.readouterr().out

    # 6. 清理探针后重新 verify → 转绿并锁指纹
    (git_repo / "src" / "calc.py").write_text(
        "def divide(a, b):\n    return 0 if b == 0 else a / b\n",
        encoding="utf-8",
    )
    assert _run(
        git_repo, out_dir, "verify", "--repro-cmd", repro_cmd,
        "--regression-cmd", f"{sys.executable} -m pytest tests/test_calc.py",
    ) == 0

    # 7. finish + 导出两份下游草案
    assert _run(git_repo, out_dir, "finish", "--export", "all") == 0
    assert (out_dir / "reports" / "div-zero.md").is_file()
    pitfall_path = out_dir / "exports" / "div-zero-pitfall.json"
    tc_path = out_dir / "exports" / "div-zero-tc.md"
    assert pitfall_path.is_file()
    assert tc_path.is_file()
    assert "### TC-901:" in tc_path.read_text(encoding="utf-8")

    # 8. bd.py export --validate 与 function-bug-finder 真校验双重确认
    assert _run(git_repo, out_dir, "export", "--validate", str(pitfall_path)) == 0
    fbf_validate = _load_fbf_validate_file()
    if fbf_validate is not None:
        payload = json.loads(pitfall_path.read_text(encoding="utf-8"))
        assert fbf_validate("pitfalls", payload, str(pitfall_path)) == []


def test_e2e_smoke_tester_import_and_approval_and_scope(git_repo: Path, tmp_path: Path, capsys):
    out_dir = tmp_path / "out"
    # 增加一个高危配置文件
    (git_repo / "application.yml").write_text("calc:\n  zero_safe: false\n", encoding="utf-8")
    git(git_repo, "add", "application.yml")
    git(git_repo, "commit", "-m", "add config")

    # 构造真实 smoke-tester 运行目录（2 条 FAIL，先验多 FAIL 需 --smoke-tc）
    sm_run = tmp_path / "smoke-run"
    (sm_run / "evidence").mkdir(parents=True)
    (sm_run / "evidence" / "TC-002.json").write_text(
        json.dumps(
            {
                "response": {"http_status": 500, "body_text": '{"code":500,"msg":"divide by zero"}'},
                "console_errors": ["Unhandled 500 on /api/calc"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (sm_run / "state.json").write_text(
        json.dumps(
            {
                "version": 1,
                "run_id": "20261212-100000-abcd",
                "env_name": "staging",
                "cases_doc": "cases/calc.md",
                "cases": [
                    {"tc_id": "TC-001", "title": "其他失败", "status": "FAIL", "exec_mode": "HTTP", "entry": "GET /a"},
                    {
                        "tc_id": "TC-002",
                        "title": "除零接口返回 500",
                        "status": "FAIL",
                        "exec_mode": "HTTP",
                        "role": "admin",
                        "entry": "POST /api/calc/divide",
                        "source": "src/calc.py:2",
                        "verdict_reason": "HTTP 500 divide by zero",
                        "evidence_file": str(sm_run / "evidence" / "TC-002.json"),
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 未指定 --smoke-tc 时报错并列出失败清单
    assert _run(git_repo, out_dir, "init", "--case", "smoke-div", "--from-smoke", str(sm_run)) == 2
    assert "TC-002" in capsys.readouterr().out

    # 指定 --smoke-tc 导入成功
    assert _run(git_repo, out_dir, "init", "--case", "smoke-div", "--from-smoke", str(sm_run), "--smoke-tc", "TC-002") == 1
    assert (out_dir / "evidence" / "smoke-div" / "smoke-import.json").is_file()

    # 传生产文件给 --repro-test 必须被拒收
    assert _run(git_repo, out_dir, "repro", "--cmd", "false", "--repro-test", "src/calc.py") == 2

    # 新建最小复现测试并用 --repro-test 豁免
    (git_repo / "tests" / "test_repro_smoke.py").write_text(
        "from src.calc import divide\ndef test_smoke_repro():\n    assert divide(5, 0) == 0\n",
        encoding="utf-8",
    )
    assert (
        _run(
            git_repo,
            out_dir,
            "repro",
            "--cmd",
            f"{sys.executable} -m pytest tests/test_repro_smoke.py",
            "--repro-test",
            "tests/test_repro_smoke.py",
        )
        == 1
    )

    # RCA 声明触及高危配置 application.yml → 停在 await_approval
    _fill_rca(out_dir, "smoke-div", "repro-01.log", "src/calc.py:2", "`src/calc.py`, `application.yml`")
    assert _run(git_repo, out_dir, "rca", "--submit") == 1
    st = json.loads((out_dir / "cases" / "smoke-div.json").read_text(encoding="utf-8"))
    assert st["phase"] == "await_approval"

    # 跳过 approve 直接 verify → 拦截
    assert _run(git_repo, out_dir, "verify") == 2

    # 人工批准进入 fix
    assert _run(git_repo, out_dir, "approve", "--because", "同意修改配置与 calc.py") == 1

    # 修改 calc.py 与未在白名单的 helper.py → verify 拦 scope-creep
    (git_repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0 if b == 0 else a / b\n", encoding="utf-8")
    (git_repo / "src" / "helper.py").write_text("def fmt(x):\n    return f'val={x}'\n", encoding="utf-8")
    assert _run(git_repo, out_dir, "verify") == 1
    assert "scope-creep" in capsys.readouterr().out

    # 显式 scope --add 扩围（共 3 文件且非高危，无需 --because）
    assert _run(git_repo, out_dir, "scope", "--add", "src/helper.py", "--reason", "同步格式化输出") == 1
    assert _run(git_repo, out_dir, "verify", "--regression-cmd", f"{sys.executable} -m pytest tests/test_calc.py") == 0
    assert _run(git_repo, out_dir, "finish") == 0


def test_e2e_unreproducible_degraded_and_verify_stale_and_reopen(git_repo: Path, tmp_path: Path, capsys):
    out_dir = tmp_path / "out"
    log_file = tmp_path / "prod-stack.log"
    log_file.write_text("ZeroDivisionError: division by zero at src/calc.py:2\n", encoding="utf-8")

    assert _run(git_repo, out_dir, "init", "--case", "prod-log", "--symptom", "线上偶发除零堆栈") == 1
    assert (
        _run(
            git_repo,
            out_dir,
            "repro",
            "--unreproducible",
            "--evidence",
            str(log_file),
            "--because",
            "线上专用数据隔离无法本地复现，用户同意按堆栈排查",
        )
        == 1
    )

    _fill_rca(out_dir, "prod-log", "prod-stack.log", "src/calc.py:2", "`src/calc.py`")
    # 降级模式强制触发 await_approval
    assert _run(git_repo, out_dir, "rca", "--submit") == 1
    st = json.loads((out_dir / "cases" / "prod-log.json").read_text(encoding="utf-8"))
    assert st["phase"] == "await_approval"

    assert _run(git_repo, out_dir, "approve", "--because", "同意按堆栈实施最小修复") == 1

    # 只改生产源码不补单测 → verify 拦 repro-test-required
    (git_repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0 if b == 0 else a / b\n", encoding="utf-8")
    assert _run(git_repo, out_dir, "verify", "--regression-cmd", f"{sys.executable} -m pytest tests/test_calc.py") == 1
    assert "repro-test-required" in capsys.readouterr().out

    # 补写最小回归单测后 verify 转绿
    (git_repo / "tests" / "test_prod_reg.py").write_text(
        "from src.calc import divide\ndef test_zero_guard():\n    assert divide(9, 0) == 0\n",
        encoding="utf-8",
    )
    assert _run(git_repo, out_dir, "verify", "--regression-cmd", f"{sys.executable} -m pytest tests/test_prod_reg.py") == 0

    # verify 后再偷偷改一行源码 → finish 拦 verify-stale
    (git_repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0 if b == 0 else a / b  # tweak\n", encoding="utf-8")
    assert _run(git_repo, out_dir, "finish") == 1
    assert "verify-stale" in capsys.readouterr().out

    # 重跑 verify 后 finish 结单
    assert _run(git_repo, out_dir, "verify", "--regression-cmd", f"{sys.executable} -m pytest tests/test_prod_reg.py") == 0
    assert _run(git_repo, out_dir, "finish") == 0
    assert _run(git_repo, out_dir, "status") == 0

    # 已 done 禁止直接 init --reset；reopen 后恢复到 fix
    assert _run(git_repo, out_dir, "init", "--case", "prod-log", "--symptom", "retry", "--reset") == 2
    assert _run(git_repo, out_dir, "reopen", "--to", "fix", "--reason", "补充负数除零边界") == 1
    st2 = json.loads((out_dir / "cases" / "prod-log.json").read_text(encoding="utf-8"))
    assert st2["phase"] == "fix"
    assert st2["verification"] is None


def test_e2e_non_git_directory_degrades_cleanly(tmp_path: Path):
    repo = tmp_path / "plain"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "calc.py").write_text("def divide(a, b):\n    return a / b\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    assert _run(repo, out_dir, "init", "--case", "nogit", "--symptom", "除零异常") == 1
    assert _run(repo, out_dir, "repro", "--cmd", f'{sys.executable} -c "import src.calc; src.calc.divide(1, 0)"') == 1
    _fill_rca(out_dir, "nogit", "repro-01.log", "src/calc.py:2", "`src/calc.py`")
    assert _run(repo, out_dir, "rca", "--submit") == 1
    (repo / "src" / "calc.py").write_text("def divide(a, b):\n    return 0 if b == 0 else a / b\n", encoding="utf-8")
    assert _run(repo, out_dir, "verify") == 0
    assert _run(repo, out_dir, "finish") == 0
    rep = (out_dir / "reports" / "nogit.md").read_text(encoding="utf-8")
    assert "非 git 仓库" in rep


def test_expect_error_green_repro_block_high_risk_scope_and_trailing_opts(git_repo: Path, tmp_path: Path, capsys):
    out_dir = tmp_path / "out"
    (git_repo / "application.yml").write_text("mode: dev\n", encoding="utf-8")
    git(git_repo, "add", "application.yml")
    git(git_repo, "commit", "-m", "add cfg")

    # 全局选项放在子命令后面（SKILL.md 推荐写法）
    assert run_argv(["init", "--case", "edge-opts", "--symptom", "业务码报错", "--repo", str(git_repo), "-o", str(out_dir)]) == 1

    # 命令直接 exit 0 且无 --expect-error → 拦截未复现
    assert run_argv(["repro", "--cmd", f'{sys.executable} -c "print(123)"', "--repo", str(git_repo), "-o", str(out_dir)]) == 1
    st = json.loads((out_dir / "cases" / "edge-opts.json").read_text(encoding="utf-8"))
    assert st["phase"] == "repro"

    # exit 0 但命中 --expect-error → 确认红灯进入 rca
    # 命令本身返回 0、靠输出特征判红：有 bug 时除零失败 → 打印 ERR_CODE=500；修好后什么都不打印
    err_cmd = (
        f"{sys.executable} -c 'import src.calc; src.calc.divide(1, 0)' >/dev/null 2>&1; test $? -ne 0 && echo ERR_CODE=500; true"
    )
    assert run_argv(["repro", "--cmd", err_cmd, "--expect-error", "ERR_CODE=500", "--repo", str(git_repo), "-o", str(out_dir)]) == 1
    st = json.loads((out_dir / "cases" / "edge-opts.json").read_text(encoding="utf-8"))
    assert st["phase"] == "rca"

    _fill_rca(out_dir, "edge-opts", "repro-02.log", "src/calc.py:2", "`src/calc.py`")
    assert run_argv(["rca", "--submit", "--repo", str(git_repo), "-o", str(out_dir)]) == 1

    # 扩围高危文件不带 --because → 拦截；带上 --because → 放行
    assert run_argv(["scope", "--add", "application.yml", "--reason", "改开关", "--repo", str(git_repo), "-o", str(out_dir)]) == 1
    assert "触发风险升级" in capsys.readouterr().out
    assert (
        run_argv(
            [
                "scope",
                "--add",
                "application.yml",
                "--reason",
                "改开关",
                "--because",
                "用户同意改配置开关",
                "--repo",
                str(git_repo),
                "-o",
                str(out_dir),
            ]
        )
        == 1
    )

    # 改码后脚本重跑原复现命令：不再出现 ERR_CODE=500 才算转绿
    (git_repo / "src" / "calc.py").write_text(
        "def divide(a, b):\n    return 0 if b == 0 else a / b\n", encoding="utf-8"
    )
    assert (
        run_argv(
            [
                "verify",
                "--regression-cmd",
                f"{sys.executable} -m pytest tests/test_calc.py",
                "--repo",
                str(git_repo),
                "-o",
                str(out_dir),
            ]
        )
        == 0
    )
    assert run_argv(["finish", "--repo", str(git_repo), "-o", str(out_dir)]) == 0
    rep = (out_dir / "reports" / "edge-opts.md").read_text(encoding="utf-8")
    assert "白名单扩围" in rep
