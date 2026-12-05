"""2026-12-04 第三轮 max 复审的 21 条回修，每条一个用例（编号同 docs/code-review/2026-12-04-third-review-max.md）。

依赖真工具的用例在工具缺失时 skip；其余在进程内直接调 sk.py 的函数，外部命令一律用假 mvn / tsc。
"""
from __future__ import annotations

import json
import re
import subprocess

import pytest

import sk as skm
from conftest import (
    BASE, PLAN, RULES, SKELETON, STUB_ANNOTATIONS,
    boot, entry, fake_tool, needs_arch, needs_eslint, needs_node, state, write,
)
from test_review_fixes import _fake_mvnw, _on_path, _stripped

CTRL = f"{BASE}/controller/ExportController.java"
DOC = "docs/design/export/design.md"
JAVA = "src/main/java/com/demo"
PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR


# ==================== important ====================


@needs_node
def test_T1_tsc_pretty_output_is_parsed_and_disabled(repo, monkeypatch):
    """a) tsc / vue-tsc 任务自己带 --pretty false --listFiles；b) pretty 形状（含 ANSI）的输出也解析得出条目。"""
    write(repo, "package.json", "{}")
    write(repo, "tsconfig.json", "{}")
    write(repo, "node_modules/typescript/bin/tsc", "#!/usr/bin/env node\n")
    plan_ts = ["src/a.ts", "src/b.ts"]
    jobs, _ = skm.compile_jobs(repo, RULES, plan_ts, None)
    args = jobs[0].cmd
    assert "--pretty" in args and args[args.index("--pretty") + 1] == "false" and "--listFiles" in args
    ansi = "\x1b[35msrc/a.ts\x1b[0m:3:5 - \x1b[31merror\x1b[0m TS2322: 类型不对"
    errs = skm._ts_errors(ansi + "\n普通输出", repo, repo)
    assert [(e[0], e[1], e[2]) for e in errs] == [("src/a.ts", 3, "TS2322: 类型不对")]


@needs_node
def test_T2_vue_files_without_vue_tsc_are_not_silently_passed(repo):
    """该 package 根只有 tsc 没有 vue-tsc 且计划里有 .vue：不出 tsc 任务，说明点名，关卡 SKIPPED。"""
    write(repo, "package.json", "{}")            # 仓库根
    write(repo, "fe/package.json", "{}")
    write(repo, "fe/tsconfig.json", "{}")
    write(repo, "fe/node_modules/typescript/bin/tsc", "#!/usr/bin/env node\n")
    g = skm.compile_gate(repo, RULES, ["fe/src/Bad.vue", "fe/ok.ts"], None, 30)
    assert g.status == SKIPPED and ".vue" in g.note and "vue-tsc" in g.note
    # 根下（仓库根）没有 .vue 时纯 tsc 任务照常
    write(repo, "fe2/package.json", "{}")
    write(repo, "fe2/tsconfig.json", "{}")
    write(repo, "fe2/node_modules/typescript/bin/tsc", "#!/usr/bin/env node\n")
    jobs2, _ = skm.compile_jobs(repo, RULES, ["fe2/a.ts"], None)
    assert jobs2 and jobs2[0].kind == "tsc"        # 没有 .vue 时纯 tsc 任务照常建


def test_T3_files_outside_the_tsconfig_program_are_reported(repo, monkeypatch):
    """tsc exit 0 但计划文件不在 tsconfig 程序里（--listFiles 没列它）：点名，关卡 SKIPPED 不是 PASS。"""
    write(repo, "fe/package.json", "{}")
    write(repo, "fe/tsconfig.json", json.dumps({"include": ["src/**/*"]}))
    write(repo, "fe/node_modules/vue-tsc/bin/vue-tsc.js", "")
    inside = (repo / "fe/src/ok.ts").resolve()
    node = fake_tool(repo, "node", f"echo {inside}\nexit 0\n")
    _on_path(monkeypatch, node)
    g = skm.compile_gate(repo, RULES, ["fe/src/ok.ts", "fe/tools/out.ts"], None, 30)
    assert g.status == SKIPPED and "out.ts" in g.note and "tsconfig" in g.note
    g2 = skm.compile_gate(repo, RULES, ["fe/src/ok.ts"], None, 30)
    assert g2.status == PASS


def test_T4_arch_scope_is_reconciled_with_the_plan(repo, monkeypatch):
    """SCOPE 的「计划内 N 个」要与计划条数对账：少了说明有类没进范围，ERROR。"""
    write(repo, f"{JAVA}/a/A.java", "package com.demo.a;\n\n/** A。 */\npublic class A {\n}\n")
    write(repo, f"{JAVA}/b/B.java", "package com.demo.b;\n\n/** B。 */\npublic class B {\n}\n")
    fake_out = "SCOPE\t414\t1\nPASS\tDIP-1\nPASS\tDIP-2\nSUMMARY\t0\n"
    monkeypatch.setattr(skm, "_run", lambda *a, **k: (0, fake_out))
    g = skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/a/A.java", f"{JAVA}/b/B.java"], "target/classes")
    assert g.status == ERROR and "计划内 1" in g.note and "2" in g.note
    fake_out2 = "SCOPE\t414\t2\nSUMMARY\t0\n"
    monkeypatch.setattr(skm, "_run", lambda *a, **k: (0, fake_out2))
    assert skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/a/A.java", f"{JAVA}/b/B.java"], "target/classes").status == PASS
    fake_out3 = "SCOPE\t414\t5\nSUMMARY\t0\n"          # 嵌套类跟着外层一起进范围：多了不算错
    monkeypatch.setattr(skm, "_run", lambda *a, **k: (0, fake_out3))
    assert skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/a/A.java", f"{JAVA}/b/B.java"], "target/classes").status == PASS


def test_T5_replanning_clears_waivers_and_classes(sk, repo, tmp_path):
    """重新登记计划作废的不只是批准，还有放行记录与 --classes。"""
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    env = _stripped(tmp_path)
    sk("check", "--waive", "compile", "--because", "内网", "--classes", "tmp-out", cwd=repo, env=env)
    assert state(repo)["waived"].get("compile") and state(repo)["classes"] == "tmp-out"
    plan_file = repo / ".agent/code-skeleton-generator/plan.json"
    plan_file.write_text(json.dumps({"entries": [entry("Other.java", role="service")]}), encoding="utf-8")
    assert sk("plan", "--batch", str(plan_file), cwd=repo)[0] == 0
    st = state(repo)
    assert st["phase"] == "planned" and st["waived"] == {} and st["classes"] is None


def test_T6_status_line_variants_do_not_bypass_the_draft_gate(sk, repo):
    """状态行的非规范写法（小写、中文、加粗、大写）一律按 Draft 拦；引文与正文里的不算状态行。"""
    for raw in ("draft", "草稿", "DRAFT", "已定稿待确认"):
        assert skm._design_status(f"# d\n\n状态: {raw}\n") == "Draft", raw
    assert skm._design_status("# d\n\n**状态**: draft\n") == "Draft"
    assert skm._design_status("# d\n\n状态：草稿\n") == "Draft"
    assert skm._design_status("# d\n\n状态: Confirmed\n") == "Confirmed"
    assert skm._design_status("# d\n\n## 正文\n\n- 旧版：状态: Draft\n") == "未标注"
    assert skm._design_status("# d\n\n> 旧：状态: Draft\n\n状态: Confirmed\n") == "Confirmed"
    write(repo, DOC, "# d\n\n状态: draft\n")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 1 and "Draft" in out and not skm.state_path(repo).exists()


def test_T7_shape_gate_checks_only_added_lines_of_modified_files(repo):
    """modify 的既有文件：git 能给出新增行时只查新增行（历史里的模板头不卡人）；非 git 仓库才整文件扫。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    old = write(repo, "src/router/index.ts", "// 自动生成，勿手改\nexport const r = []\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)
    old.write_text("// 自动生成，勿手改\nexport const r = []\nexport const more = 1\n", encoding="utf-8")
    assert skm.shape_gate(repo, [{"path": "src/router/index.ts", "action": "modify"}]).status == PASS


def test_T8_todo_collection_falls_back_to_whole_file_without_git(repo, tmp_path):
    """非 git 仓库、untracked 文件：modify 文件的 TODO 回退整文件计数，不清零。"""
    write(repo, "f.ts", "// TODO new one\n")
    assert skm.collect_todos(repo, [{"path": "f.ts", "action": "modify"}]) == [("f.ts", 1, "TODO new one")]
    git_repo = tmp_path / "g"
    git_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=git_repo, check=True)
    write(git_repo, "h.ts", "// TODO here\n")           # 从未 add：git diff 看不见
    assert skm.collect_todos(git_repo, [{"path": "h.ts", "action": "modify"}]) == [("h.ts", 1, "TODO here")]


def test_T9_kill_tree_survives_a_stubborn_child(repo):
    """超时后子进程树被杀、sk.py 能返回（Linux 上进程组；实现里另有 Windows 的 taskkill 分支）。"""
    marker = repo / "still-alive"
    g = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java"],
                         f"sh -c 'sleep 5; touch {marker}'", 1)
    assert g.status == ERROR and "超过 1 秒" in g.note
    import time
    time.sleep(1.5)
    assert not marker.exists()


# ==================== nit ====================


def test_T10_test_sources_are_reported(repo):
    _fake_mvnw(repo)
    g = skm.compile_gate(repo, RULES, ["mod/src/test/java/FooTest.java", f"{JAVA}/a/A.java"], None, 30)
    assert g.status == SKIPPED and "FooTest.java" in g.note and "测试源" in g.note


def test_T11_plan_without_compilable_files_passes_compile(sk, repo, tmp_path):
    write(repo, "docs/note.txt", "一行\n")
    boot(sk, repo, [entry("docs/note.txt", action="modify", role="router", reason="登记")])
    code, out = sk("check", "--waive", "rules,arch", "--because", "测试", cwd=repo, env=_stripped(tmp_path))
    assert code == 0, out
    assert re.search(r"(?m)^编译\s+PASS", out) and "不涉及" in out


def test_T12_waive_only_lands_on_gates_that_actually_used_it(sk, repo, tmp_path):
    """--waive 给了不可放行（FAIL）或不需要放行（PASS）的关卡时不留死账；真转成 WAIVED 的才留。"""
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    write(repo, CTRL, "package x;\n")                     # 形态 FAIL：占位符之外的语法垃圾
    code, out = sk("check", "--waive", "shape,compile", "--because", "想放", cwd=repo, env=_stripped(tmp_path))
    assert code == 1 and re.search(r"(?m)^形态\s+FAIL", out)
    assert "shape" not in state(repo)["waived"] and "compile" in state(repo)["waived"]


def test_T13_archgate_error_line_is_parsed(repo, monkeypatch):
    monkeypatch.setattr(skm, "_run", lambda *a, **k: (2, "SLF4J(W): noise\nERROR\t编译产物目录里一个类都没有：/x\n"))
    write(repo, f"{JAVA}/a/A.java", "package com.demo.a;\n\n/** A。 */\npublic class A {\n}\n")
    g = skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/a/A.java"], "target/classes")
    assert g.status == ERROR and g.note == "ArchGate：编译产物目录里一个类都没有：/x"


def test_T14_skipped_hint_does_not_send_users_to_init_reset(sk, repo, tmp_path):
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    code, out = sk("check", cwd=repo, env=_stripped(tmp_path, keep=["java", "node"]))
    last = out.rstrip().splitlines()[-1]
    assert code == 1 and "init --reset" not in last and "--waive" in last


def test_T15_eslint_toolchain_pins_its_manifest(monkeypatch, tmp_path):
    """工具链目录带 .pinned（package.json 的哈希）：钉子变了旧缓存不再算「已装」。"""
    chain = tmp_path / "node"
    (chain / "node_modules/eslint/bin").mkdir(parents=True)
    (chain / "node_modules/eslint/bin/eslint.js").write_text("", encoding="utf-8")
    (chain / "node_modules/.bin").mkdir(parents=True)
    (chain / "node_modules/.bin/eslint").write_text("", encoding="utf-8")
    real_node = skm.shutil.which("node")
    if real_node:
        (chain / "bin-node").symlink_to(real_node)
    monkeypatch.setattr(skm, "SKILL_HOME", tmp_path / "skill")
    monkeypatch.setattr(skm, "cache_home", lambda: tmp_path)
    manifest = tmp_path / "skill/rules/ts/package.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"dependencies":{"eslint":"10.16.0"}}', encoding="utf-8")
    import hashlib
    good = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (chain / ".pinned").write_text(good, encoding="utf-8")
    if real_node:
        assert skm.node_toolchain() is not None
        (chain / ".pinned").write_text("stale", encoding="utf-8")
        assert skm.node_toolchain() is None
    else:
        assert skm.node_toolchain() is None          # 没有 node：本来就不算装了


def test_T16_malformed_checkstyle_override_is_a_config_error(tmp_path):
    bad = write(tmp_path, "bad.json", json.dumps({"rules": {"SRP-1": {"java": {"checkstyle": [{"props": {"max": 3}}]}}}}))
    with pytest.raises(skm.SkError) as e:
        skm.load_rules(str(bad))
    assert "name" in e.value.msg


def test_T17_unknown_top_level_override_sections_are_rejected(tmp_path):
    for label, ov in (("大小写", {"TS": {"view_globs": ["x/**"]}}), ("多余节", {"tools": {"checkstyle": {}}})):
        p = write(tmp_path, f"o{abs(hash(label)) % 1000}.json", json.dumps(ov))
        with pytest.raises(skm.SkError) as e:
            skm.load_rules(str(p))
        assert label in e.value.msg or "不认识" in e.value.msg


def test_T18_metric_and_source_are_not_claimed_overridable(tmp_path):
    p = write(tmp_path, "m.json", json.dumps({"rules": {"SRP-1": {"metric": "x", "source": "y"}}}))
    with pytest.raises(skm.SkError) as e:
        skm.load_rules(str(p))
    assert "metric" in e.value.msg


@needs_eslint
def test_T19_stub_only_zero_max_is_honoured(repo, tmp_path):
    """对象形态 {max: 0}（任何有体函数都提醒）不再被 falsy 吞回 2——手工复用本地规则时用得上。"""
    src = (skm.SKILL_HOME / "rules/ts/local-rules.mjs").read_text(encoding="utf-8")
    cfg = tmp_path / "cfg.mjs"
    cfg.write_text(src + "\nexport default [{files:['**/*.ts'],plugins:{skeleton:skeletonPlugin},"
                          "rules:{'skeleton/stub-only':['warn',{max:0}]}}];\n", encoding="utf-8")
    target = write(repo, "a.ts", "export function f() {\n  const x = 1\n}\n")
    chain = skm.node_toolchain()
    node, bin_js = chain
    r = subprocess.run([node, str(bin_js), "--no-config-lookup", "--config", str(cfg), "--format", "json", str(target)],
                       cwd=repo, capture_output=True, text=True)
    assert "stub-only" in r.stdout


@needs_arch
def test_T20_impl_suffixed_interfaces_are_not_reported(repo):
    """以 Impl 结尾的接口/枚举不是「具体实现类」，依赖它们不报 DIP-2。"""
    sources = {
        f"{JAVA}/svc/Svc.java": "package com.demo.svc;\n\n/** 接口。 */\npublic interface Svc {\n}\n",
        f"{JAVA}/util/ConvertImpl.java": "package com.demo.util;\n\n/** 名字带 Impl 的接口。 */\npublic interface ConvertImpl {\n}\n",
        f"{JAVA}/util/StatusImpl.java": "package com.demo.util;\n\n/** 名字带 Impl 的枚举。 */\npublic enum StatusImpl {\n    A\n}\n",
        f"{JAVA}/svc/Holder.java": """package com.demo.svc;

import com.demo.util.ConvertImpl;
import com.demo.util.StatusImpl;

/** 用到上面两个的类。 */
public class Holder implements Svc {
    private ConvertImpl convert;
    private StatusImpl status;
    private com.demo.svc.OrderServiceImpl real;
}
""",
        f"{JAVA}/svc/OrderServiceImpl.java": """package com.demo.svc;

/** 真的实现类。 */
public class OrderServiceImpl {
}
""",
    }
    for rel, code in {**STUB_ANNOTATIONS, **sources}.items():
        write(repo, rel, code)
    stubs = sorted(str(p) for p in (repo / "src/main/java/org").rglob("*.java"))
    rest = sorted(str(p) for p in (repo / JAVA).rglob("*.java"))
    (repo / "stub-classes").mkdir()
    (repo / "target/classes").mkdir(parents=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "stub-classes"), *stubs], check=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-cp", str(repo / "stub-classes"), "-d", str(repo / "target/classes"), *rest],
                   check=True)
    g = skm.arch_gate(repo, RULES, "impl", list(sources))
    hit = [i for i in g.items if i.rule == "DIP-2"]
    assert [(i.file.rsplit("/", 1)[-1], "OrderServiceImpl" in i.msg) for i in hit] == [("Holder.java", True)]


def test_T21_contract_locks_the_markdown_thresholds_too():
    """coding-rules.md 表里的阈值数字与 rules.json 对得上（ID 列早就双向锁了，数字列现在也锁）。"""
    text = (skm.SKILL_HOME / "references" / "coding-rules.md").read_text(encoding="utf-8")
    md = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and re.fullmatch(r"[A-Z]+-\d", cells[0]):
            m = re.search(r"[≤<]\s*(\d+)|(?:不超过|超过)\s*(\d+)", cells[2])
            if m:
                md[cells[0]] = int(m.group(1) or m.group(2))
    js_ = {r["id"]: r.get("max") for r in RULES["rules"]}
    assert md, "coding-rules.md 的表没解析出阈值——解析器坏了"
    assert md == {k: v for k, v in js_.items() if v is not None}
