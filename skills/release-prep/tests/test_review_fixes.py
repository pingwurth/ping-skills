"""代码审查 28 条发现的全量回归测试（10 Important + 18 Nit）。"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from rp import gitdiff as gitdiff_mod
from rp.cli import main as rp_main
from rp.common import RpError
from rp.generators.generic_text import render_placeholders
from rp.gitdiff import ChangedFile, collect_diff
from rp.hooks import MARKER_BEGIN, MARKER_END, hook_status, install_hook, uninstall_hook
from rp.rules import load_ruleset
from rp.templates import TEXT_TEMPLATE_EXTS, find_template

SKILL_ROOT = Path(__file__).resolve().parents[1]
RP_SCRIPT = SKILL_ROOT / "scripts" / "rp.py"


# ── Important #1: always-on release_plan 在新提交/新分支上必须重新触发复核 ──

def test_imp01_always_material_reopens_on_new_commit_or_branch(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/rel-1")
    r.write("README.md", "rel 1\n")
    r.commit("rel 1 commit")

    assert rp_main(["scan", "--repo", str(r.path), "--json"]) == 1
    capsys.readouterr()
    assert rp_main(["done", "release_plan", "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()

    # 同一提交重跑 scan：稳稳留在已完成
    rp_main(["scan", "--repo", str(r.path), "--json"])
    out_same = json.loads(capsys.readouterr().out)
    assert any(x["id"] == "release_plan" for x in out_same["done"])

    # 新提交 / 新版本分支：release_plan 必须回到待完成区标 needs_review
    r.checkout_new("feat/rel-2")
    r.write("README.md", "rel 2\n")
    r.commit("rel 2 commit")

    rc = rp_main(["scan", "--repo", str(r.path), "--json"])
    assert rc == 1
    out_new = json.loads(capsys.readouterr().out)
    rp_item = next(x for x in out_new["unfinished"] if x["id"] == "release_plan")
    assert rp_item["status"] == "needs_review"


# ── Important #2: diff 截断必须透出告警 + content_digest 超过 300 行不碰撞 ──

def test_imp02_diff_truncation_surfaced_and_digest_covers_past_300_lines(make_repo, capsys, monkeypatch):
    # 超过 300 行的两份改动不得指纹碰撞
    f1 = ChangedFile(path="big.txt", status="M", added_count=400)
    f2 = ChangedFile(path="big.txt", status="M", added_count=400)
    for i in range(1, 401):
        f1.feed_digest_line("+", i, f"line-{i}")
        f2.feed_digest_line("+", i, f"line-{i}" if i != 350 else "line-350-CHANGED")
    assert f1.content_digest() != f2.content_digest()

    # 压低阈值模拟大 diff 截断，确认 scan payload、warnings 与 RELEASE_TODO.md 全部显式告警
    monkeypatch.setattr(gitdiff_mod, "MAX_LINES_PER_FILE", 5)
    r = make_repo(default_branch="main")
    r.checkout_new("feat/big")
    r.write("src/big.java", "\n".join(f"// line {i}" for i in range(20)) + "\n")
    r.commit("big file")

    rp_main(["scan", "--repo", str(r.path), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["truncated"] is True
    assert "src/big.java" in out["truncated_files"]
    assert any("截断" in w for w in out["warnings"])
    todo = (r.out_dir / "RELEASE_TODO.md").read_text(encoding="utf-8")
    assert "截断" in todo


# ── Important #3: add-item 的二次变更复核（带 --file 算指纹；无 --file 跨提交 recheck） ──

def test_imp03_add_item_drift_recheck_with_and_without_files(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/sem")
    r.write("src/payment/PayCore.java", "class PayCore { int v = 1; }\n")
    r.commit("init pay")

    rp_main(["scan", "--repo", str(r.path), "--json"])
    capsys.readouterr()

    # 场景 A：带 --file 的自定义补充项
    assert (
        rp_main(
            [
                "add-item",
                "--id",
                "canary_plan",
                "--name",
                "灰度方案",
                "--reason",
                "涉及支付主链路",
                "--file",
                "src/payment/PayCore.java",
                "--repo",
                str(r.path),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert rp_main(["done", "canary_plan", "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()

    # 场景 B：不带 --file 的规则内语义项（admin_params）
    assert (
        rp_main(
            [
                "add-item",
                "--id",
                "admin_params",
                "--reason",
                "需确认后台开关",
                "--repo",
                str(r.path),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert rp_main(["done", "admin_params", "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()

    # 后续提交重写了 PayCore.java
    r.write("src/payment/PayCore.java", "class PayCore { int v = 2; void refund() {} }\n")
    r.commit("rewrite pay")

    rp_main(["scan", "--repo", str(r.path), "--json"])
    out = json.loads(capsys.readouterr().out)
    # 带 --file 的 canary_plan 自动回到 needs_review
    cp = next(x for x in out["unfinished"] if x["id"] == "canary_plan")
    assert cp["status"] == "needs_review"
    # 不带 --file 的 admin_params 再次出现在 semantic_candidates 且 recheck=True
    sem_admin = next(c for c in out["semantic_candidates"] if c["id"] == "admin_params")
    assert sem_admin["recheck"] is True


# ── Important #4: 未捕获异常不以退出码 1 逃逸，--quiet-hook 永远 exit 0 ──

def test_imp04_unhandled_exceptions_return_exit_2_and_quiet_hook_returns_0(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.write(".release-prep/templates/release_plan.md", "# {{branch}}\n")
    r.write(
        ".release-prep/generators/release_plan.py",
        """
from rp.generators.base import BaseGenerator
class Generator(BaseGenerator):
    def __init__(self):
        raise RuntimeError("boom in init")
""",
    )
    r.commit("bad generator")
    r.checkout_new("feat/err")
    r.write("README.md", "hi\n")
    r.commit("c1")

    rc = rp_main(["generate", "release_plan", "--repo", str(r.path), "--json"])
    assert rc == 2
    err = json.loads(capsys.readouterr().out)
    assert "boom in init" in err["error"]

    # extracted_data 含不可默认 JSON 序列化的 Path 对象也不崩溃
    r.write(
        ".release-prep/generators/release_plan.py",
        """
from pathlib import Path
from rp.generators.base import BaseGenerator, GenerateContext, GenerateResult
class Generator(BaseGenerator):
    def extract(self, ctx: GenerateContext):
        return {"p": Path("foo/bar")}
    def render(self, ctx: GenerateContext, data):
        out = ctx.output_dir / "release_plan.md"
        ctx.output_dir.mkdir(parents=True, exist_ok=True)
        out.write_text("ok", encoding="utf-8")
        return GenerateResult(output_files=[out], summary="ok", extracted_data=data)
""",
    )
    rc2 = rp_main(["generate", "release_plan", "--repo", str(r.path), "--json"])
    assert rc2 == 0
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["extracted_data"]["p"] == "foo/bar"

    # --quiet-hook 在配置出错时也不返回非零，避免阻断 git commit
    r.write(".release-prep/rules.toml", "[settings\nbroken toml")
    rc_hook = rp_main(["scan", "--repo", str(r.path), "--quiet-hook"])
    assert rc_hook == 0
    capsys.readouterr()


# ── Important #5 & Nit #25: vendor 离线传递依赖完备 + install.sh set -u 安全 ──

def test_imp05_and_nit25_vendor_complete_and_install_sh_safe():
    vendor_dir = SKILL_ROOT / "vendor"
    have: set[str] = set()
    missing: list[str] = []
    for w in sorted(vendor_dir.glob("*.whl")):
        with zipfile.ZipFile(w) as zf:
            meta = next(n for n in zf.namelist() if n.endswith("METADATA"))
            txt = zf.read(meta).decode("utf-8")
            for line in txt.splitlines():
                if line.startswith("Name: "):
                    have.add(line[6:].strip().lower().replace("_", "-"))
    for w in sorted(vendor_dir.glob("*.whl")):
        with zipfile.ZipFile(w) as zf:
            meta = next(n for n in zf.namelist() if n.endswith("METADATA"))
            txt = zf.read(meta).decode("utf-8")
            for line in txt.splitlines():
                if line.startswith("Requires-Dist: ") and "extra ==" not in line:
                    dep = re.split(r"[ ;(<>=!~]", line[15:].strip(), 1)[0].lower().replace("_", "-")
                    if dep not in have:
                        missing.append(f"{w.name} -> {dep}")
    assert missing == [], f"vendor 离线包缺少传递依赖: {missing}"
    assert "exceptiongroup" in have

    # Nit #25: 未设 PYTHON 且 PATH 中无 python3 时报友好提示，不触发 unbound variable
    env = {"PATH": "/nonexistent_dir_xyz"}
    res = subprocess.run(
        ["/bin/bash", str(SKILL_ROOT / "install.sh")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert res.returncode == 1
    assert "unbound variable" not in res.stderr
    assert "找不到可用的" in res.stderr


# ── Important #6: 配置的 settings.base_branch 失效时不静默回退 ──

def test_imp06_invalid_config_base_branch_raises_error(make_repo):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/typo")
    r.write("README.md", "hi\n")
    r.commit("c1")
    with pytest.raises(RpError, match="base_branch='relese-1.2' 不存在"):
        collect_diff(r.path, config_base="relese-1.2")


# ── Important #7 & #8 & #9 & Nit #12 & #22: 规则排除、output_dir='.'、双引号控制符告警、无 repo 校验 ──

def test_imp07_08_09_and_nit12_22_rules_hardening(make_repo, capsys, tmp_path):
    r = make_repo(default_branch="main")
    r.write(
        ".release-prep/rules.toml",
        """
[settings]
default_exclude_globs = []
""",
    )
    r.commit("empty excludes")
    r.checkout_new("feat/self-artifacts")
    r.write("README.md", "small change\n")
    r.commit("small")

    # 连续 scan --include-uncommitted：引擎自产的 state.json / rp.log / RELEASE_TODO.md 不得计入变更或触发 review_checklist
    rp_main(["scan", "--repo", str(r.path), "--include-uncommitted", "--json"])
    capsys.readouterr()
    rp_main(["scan", "--repo", str(r.path), "--include-uncommitted", "--json"])
    out = json.loads(capsys.readouterr().out)
    paths = [f["path"] for f in out["changed_files"]]
    assert paths == ["README.md"]
    assert not any(x["id"] == "review_checklist" for x in out["unfinished"])

    # Nit #12: 提交 .claude/skills/release-prep/* 不触发 review_checklist
    r2 = make_repo(default_branch="main")
    r2.checkout_new("feat/install-skill")
    for i in range(5):
        r2.write(f".claude/skills/release-prep/file_{i}.py", "print(1)\n")
    r2.commit("commit installed skill")
    rp_main(["scan", "--repo", str(r2.path), "--json"])
    out2 = json.loads(capsys.readouterr().out)
    assert out2["changed_files"] == []
    assert [x["id"] for x in out2["unfinished"]] == ["release_plan"]

    # Important #8 & Nit #22: output_dir = "." 和 todo_file 穿越，无 --repo 也能被 rules --validate 拦截
    bad_dot = tmp_path / "dot.toml"
    bad_dot.write_text('[settings]\noutput_dir = "."\n', encoding="utf-8")
    with pytest.raises(RpError, match="根目录本身"):
        load_ruleset(repo=None, custom_rules=bad_dot)

    bad_escape = tmp_path / "escape.toml"
    bad_escape.write_text('[settings]\ntodo_file = "../RELEASE_TODO.md"\n', encoding="utf-8")
    rc_val = rp_main(["rules", "--validate", "--rules", str(bad_escape), "--json"])
    assert rc_val == 2
    assert "越出允许目录范围" in json.loads(capsys.readouterr().out)["error"]

    # Important #9: 双引号 "\bCREATE\b" 含退格符 \x08 发出警告
    ctrl_toml = tmp_path / "ctrl.toml"
    ctrl_toml.write_text(
        '[[materials]]\nid = "x_ctrl"\nname = "测试"\n[materials.when]\ndiff_regex = ["\\bCREATE\\b"]\n',
        encoding="utf-8",
    )
    rs = load_ruleset(repo=None, custom_rules=ctrl_toml)
    assert any("控制字符" in w and "单引号" in w for w in rs.warnings)


# ── Important #10 & Nit #11 (Angle C): 多行 note 注入防护 + needs_review 撤回不丢历史 ──

def test_imp10_and_nit11_note_sanitization_and_needs_review_stale_preserve(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.checkout_new("feat/note")
    r.write("db/v1.sql", "CREATE TABLE t1 (id INT);\n")
    r.commit("add sql")

    rp_main(["scan", "--repo", str(r.path), "--json"])
    capsys.readouterr()

    # 恶意多行 note 试图把 release_plan 伪造为 [x]
    rp_main(
        [
            "done",
            "sql_scripts",
            "--note",
            "第一行\n- [x] 假项 <!-- rp:id=release_plan -->",
            "--repo",
            str(r.path),
            "--json",
        ]
    )
    capsys.readouterr()

    rp_main(["scan", "--repo", str(r.path), "--json"])
    out = json.loads(capsys.readouterr().out)
    # release_plan 绝不能被注入成已完成
    assert any(x["id"] == "release_plan" for x in out["unfinished"])
    assert not any(x["id"] == "release_plan" for x in out["done"])
    todo = (r.out_dir / "RELEASE_TODO.md").read_text(encoding="utf-8")
    assert "第一行 - [x] 假项" in todo

    # Nit #11 (Angle C): 先改 SQL 让 sql_scripts 变 needs_review，再撤回 SQL，必须保留已完成历史而非硬删
    r.write("db/v1.sql", "CREATE TABLE t1 (id INT, b INT);\n")
    r.commit("modify sql")
    rp_main(["scan", "--repo", str(r.path), "--json"])
    out_nr = json.loads(capsys.readouterr().out)
    assert any(x["id"] == "sql_scripts" and x["status"] == "needs_review" for x in out_nr["unfinished"])

    (r.path / "db/v1.sql").unlink()
    r.commit("revert sql")
    rp_main(["scan", "--repo", str(r.path), "--json"])
    out_reverted = json.loads(capsys.readouterr().out)
    assert any(x["id"] == "sql_scripts" for x in out_reverted["done"])
    todo_rev = (r.out_dir / "RELEASE_TODO.md").read_text(encoding="utf-8")
    assert "[当前 diff 已无对应变更]" in todo_rev
    assert "<!-- rp:id=sql_scripts -->" in todo_rev


# ── Nit #11~#14 (hooks): shebang 防护、原字节/CRLF保真、heredoc 感知、Python 回退链 ──

def test_nit11_to_14_hooks_hardening(make_repo):
    # 1) Python shebang 拒绝追加 sh
    r_py = make_repo(default_branch="main")
    py_hook = r_py.path / ".git/hooks/post-commit"
    py_hook.write_text("#!/usr/bin/env python3\nprint('hello')\n", encoding="utf-8")
    with pytest.raises(RpError, match="非 POSIX shell"):
        install_hook(r_py.path, RP_SCRIPT)
    assert py_hook.read_text(encoding="utf-8") == "#!/usr/bin/env python3\nprint('hello')\n"

    # 2) 纯注释不算 has_other_content
    r_c = make_repo(default_branch="main")
    install_hook(r_c.path, RP_SCRIPT)
    assert hook_status(r_c.path)["has_other_content"] is False
    # 回退链包含 python3 / python / py -3
    installed_txt = (r_c.path / ".git/hooks/post-commit").read_text(encoding="utf-8")
    assert "command -v python3" in installed_txt
    assert "command -v python" in installed_txt
    assert "command -v py" in installed_txt

    # 3) CRLF + GBK 注释 + heredoc 同名 marker 原样保全
    r_gbk = make_repo(default_branch="main")
    gbk_hook = r_gbk.path / ".git/hooks/post-commit"
    gbk_comment = "# 中文GBK注释\r\n".encode("gbk")
    heredoc_body = (
        b"#!/usr/bin/env sh\r\n"
        + gbk_comment
        + b"cat >/dev/null <<'EOF'\r\n"
        + MARKER_BEGIN.encode("ascii") + b"\r\n"
        + b"keep_heredoc_payload\r\n"
        + MARKER_END.encode("ascii") + b"\r\n"
        + b"EOF\r\n"
    )
    gbk_hook.write_bytes(heredoc_body)
    if os.name != "nt":
        gbk_hook.chmod(gbk_hook.stat().st_mode | stat.S_IXUSR)

    install_hook(r_gbk.path, RP_SCRIPT)
    after_install = gbk_hook.read_bytes()
    assert gbk_comment in after_install
    assert b"keep_heredoc_payload" in after_install

    uninstall_hook(r_gbk.path)
    after_uninstall = gbk_hook.read_bytes()
    assert after_uninstall == heredoc_body


# ── Nit #15, #16, #17: 单函数 dry-run、导入子类不劫持 extract/render、未入账物料 generate 自动入清单 ──

def test_nit15_16_17_generators_and_auto_done(make_repo, capsys):
    r = make_repo(default_branch="main")
    r.write(".release-prep/templates/api_doc.md", "API {{custom}}\n")
    r.write(".release-prep/templates/release_plan.md", "PLAN {{branch}}\n")
    # Nit #15: 单函数 generate(ctx) 插件在 --dry-run 下绝不落盘
    r.write(
        ".release-prep/generators/release_plan.py",
        """
from rp.generators.base import GenerateResult
def generate(ctx):
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    p = ctx.output_dir / "release_plan.md"
    p.write_text("REAL_WRITE", encoding="utf-8")
    return GenerateResult(output_files=[p], summary="wrote")
""",
    )
    # Nit #16: 方式 B 函数式插件导入了 GenericTextGenerator，不能被误实例化
    r.write(
        ".release-prep/generators/api_doc.py",
        """
from rp.generators.base import GenerateResult
from rp.generators.generic_text import GenericTextGenerator  # 仅导入复用，非本模块定义

def extract(ctx):
    return {"custom": "FROM_FUNC_PAIR"}

def render(ctx, data):
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    out = ctx.output_dir / "api_doc.md"
    out.write_text(f"API {data['custom']}", encoding="utf-8")
    return GenerateResult(output_files=[out], summary="func pair ok", extracted_data=data)
""",
    )
    r.commit("add plugins")
    r.checkout_new("feat/gen-edge")
    r.write("README.md", "hello\n")
    r.commit("c1")

    # Nit #15: --dry-run 不落盘
    assert rp_main(["generate", "release_plan", "--dry-run", "--repo", str(r.path), "--json"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["output_files"] == []
    assert not (r.out_dir / "release-artifacts/release_plan.md").exists()

    # Nit #16 + #17: 未先 scan（台账为空）直接 generate api_doc，走函数对插件并自动落入 RELEASE_TODO.md 已完成区
    assert rp_main(["generate", "api_doc", "--repo", str(r.path), "--json"]) == 0
    gen_out = json.loads(capsys.readouterr().out)
    assert gen_out["auto_completed"] is True
    assert (r.out_dir / "release-artifacts/api_doc.md").read_text(encoding="utf-8") == "API FROM_FUNC_PAIR"
    todo_txt = (r.out_dir / "RELEASE_TODO.md").read_text(encoding="utf-8")
    _, done_sec = todo_txt.split("## 已完成", 1)
    assert "<!-- rp:id=api_doc -->" in done_sec


# ── Nit #18, #19, #20: 大未跟踪文件限流、diff.renames=false 重命名对齐、C-quoted 文件名 ──

def test_nit18_19_20_gitdiff_edge_cases(make_repo, monkeypatch):
    # Nit #18: 超大未跟踪文件跳过全量读入并标记 truncated + is_binary
    monkeypatch.setattr(gitdiff_mod, "MAX_UNTRACKED_BYTES", 64)
    r1 = make_repo(default_branch="main")
    r1.checkout_new("feat/large-untracked")
    r1.write("dump.csv", "a,b\n" * 100)
    d1 = collect_diff(r1.path, include_uncommitted=True)
    f_dump = next(f for f in d1.files if f.path == "dump.csv")
    assert f_dump.is_binary is True
    assert f_dump.truncated is True
    assert d1.truncated is True

    # Nit #19: diff.renames = false 下纯重命名 + 1 行改动仍只计 +1/-0
    r2 = make_repo(default_branch="main", initial_files={"src/A.java": "line1\nline2\nline3\nline4\n"})
    r2.git("config", "diff.renames", "false")
    r2.checkout_new("feat/rename-cfg")
    (r2.path / "src/A.java").unlink()
    r2.write("src/B.java", "line1\nline2\nline3\nline4\nline5\n")
    r2.commit("rename plus 1 line")
    d2 = collect_diff(r2.path)
    fb = next(f for f in d2.files if f.path == "src/B.java")
    assert fb.status == "R"
    assert fb.added_count == 1 and fb.removed_count == 0

    # Nit #20: 含双引号的文件名（git C-quote 头部）仍能正确挂接 patch 行
    r3 = make_repo(default_branch="main")
    r3.checkout_new("feat/quote-name")
    r3.write('src/foo"bar.sql', "CREATE TABLE t_q (id INT);\n")
    r3.commit("quoted filename")
    d3 = collect_diff(r3.path)
    fq = next(f for f in d3.files if f.path == 'src/foo"bar.sql')
    assert fq.added_count == 1
    assert fq.added_lines[0][1] == "CREATE TABLE t_q (id INT);"


# ── Nit #21, #23, #24: 绝对路径校验、模板回退、README 与占位符同步 ──

def test_nit21_23_24_paths_templates_and_docs(make_repo, capsys, tmp_path):
    # Nit #21: 仓内绝对路径自动规范为相对路径，仓外绝对路径报错拒绝
    r = make_repo(default_branch="main")
    r.checkout_new("feat/abs")
    r.write("README.md", "hi\n")
    r.commit("c1")
    rp_main(["scan", "--repo", str(r.path), "--json"])
    capsys.readouterr()

    in_repo_abs = str((r.out_dir / "release-artifacts" / "plan.xlsx").resolve())
    assert rp_main(["done", "release_plan", "--artifact", in_repo_abs, "--repo", str(r.path), "--json"]) == 0
    capsys.readouterr()
    todo = (r.out_dir / "RELEASE_TODO.md").read_text(encoding="utf-8")
    assert "`docs/agentspace/release-prep/release-artifacts/plan.xlsx`" in todo

    out_repo_abs = str((tmp_path / "outside.xlsx").resolve())
    rc_bad = rp_main(["done", "release_plan", "--artifact", out_repo_abs, "--repo", str(r.path), "--json"])
    assert rc_bad == 2
    assert "仓库外部" in json.loads(capsys.readouterr().out)["error"]

    # Nit #23: 显式 template 缺失时，仍回退命中内置/项目 <id>.* 模板
    builtin_dir = tmp_path / "builtin_tpls"
    builtin_dir.mkdir()
    (builtin_dir / "api_doc.md").write_text("# builtin api\n", encoding="utf-8")
    rs = load_ruleset(r.path)
    api_mat = rs.by_id()["api_doc"]
    api_mat.template = "nonexistent/custom_api.md"
    found = find_template(r.path, api_mat, builtin_dir=builtin_dir)
    assert found is not None
    assert found.source == "builtin"
    assert found.path.name == "api_doc.md"

    # Nit #24: README 覆盖全部 TEXT_TEMPLATE_EXTS 与占位符，且 list 渲染不输出 Python repr
    readme = (SKILL_ROOT / "templates" / "README.md").read_text(encoding="utf-8")
    for ext in TEXT_TEMPLATE_EXTS:
        assert ext in readme, f"templates/README.md 漏列扩展名 {ext}"
    assert "{{owner_hint}}" in readme
    assert "{{changed_file_list}}" in readme
    assert render_placeholders("Files: {{changed_file_list}}", {"changed_file_list": ["a.java", "b.java"]}) == "Files: a.java, b.java"
