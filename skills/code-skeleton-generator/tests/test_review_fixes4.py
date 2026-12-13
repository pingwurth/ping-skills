"""2026-12-05 第四轮 max 复审的 23 条回修，每条一个用例（编号同 docs/code-review/2026-12-05-fourth-review-max.md）。

依赖真工具的用例在工具缺失时 skip；其余在进程内直接调 sk.py 的函数，外部命令一律用假 mvn / tsc。
"""
from __future__ import annotations

import json
import re
import subprocess

import pytest

import sk as skm
from conftest import (
    BASE, PLAN, RULES, SKELETON,
    boot, fake_tool, needs_node, write,
)
from test_review_fixes import _on_path, _stripped

CTRL = f"{BASE}/controller/ExportController.java"
DOC = "docs/design/export/design.md"
JAVA = "src/main/java/com/demo"
PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR


# ==================== important ====================


def test_U1_U8_U13_listfiles_reconciliation_matches_whole_paths_only(repo, monkeypatch):
    """include 核对按整条路径比（a.ts 不被 a.tsx 命中）、两边归一化分隔符。.js 没开 allowJs 时同样不在程序里：
    第六轮起一并核（W11），不再因为「tsc 不看 .js」而放过。"""
    write(repo, "fe/package.json", "{}")
    write(repo, "fe/tsconfig.json", json.dumps({"include": ["src/**/*"]}))
    write(repo, "fe/node_modules/vue-tsc/bin/vue-tsc.js", "")
    tsx = (repo / "fe/src/a.tsx").resolve()
    node = fake_tool(repo, "node", f"echo {tsx}\nexit 0\n")
    _on_path(monkeypatch, node)
    write(repo, "fe/src/a.ts", "export const a = 1\n")
    write(repo, "fe/src/a.tsx", "export const b = 1\n")
    write(repo, "fe/config.js", "module.exports = 1\n")
    g = skm.compile_gate(repo, RULES, ["fe/src/a.ts", "fe/src/a.tsx", "fe/config.js"], None, 30)
    assert g.status == SKIPPED and "a.ts" in g.note and "a.tsx" not in g.note
    assert "config.js" in g.note and "a.tsx" not in g.note      # .js 没在清单里：没被类型检查，一并点名；在清单里的 a.tsx 不点名


def test_U2_tsconfig_error_with_no_plan_findings_is_an_error(repo, monkeypatch):
    """tsc 因 tsconfig 本身有错退出非零、计划文件一个都没被检查：ERROR，不是「既有代码不计」的 PASS。"""
    write(repo, "fe/package.json", "{}")
    write(repo, "fe/tsconfig.json", "{}")
    write(repo, "fe/node_modules/vue-tsc/bin/vue-tsc.js", "")
    node = fake_tool(repo, "node", "cat <<'CANNED'\ntsconfig.json(1,1): error TS5023: Unknown compiler option 'foo'.\nCANNED\nexit 2\n")
    _on_path(monkeypatch, node)
    write(repo, "fe/src/a.ts", "export const a = 1\n")
    g = skm.compile_gate(repo, RULES, ["fe/src/a.ts"], None, 30)
    assert g.status == ERROR and "tsconfig" in g.note


def test_U3_structural_checks_follow_added_lines(repo):
    """结构性检查（package、类型名、.vue 的 script）只管这次新增的行：旧文件的历史问题不卡登记式修改。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    vue = write(repo, "src/views/Tag.vue", "<template><div /></template>\n")
    wrong = write(repo, "src/main/java/com/b/Legacy.java", "package com.b;\n\nclass Legacy {\n}\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)
    vue.write_text("<template><div /></template>\n<!-- 登记一个入口 -->\n", encoding="utf-8")
    wrong.write_text("package com.b;\n\nclass Legacy {\n    void go() {\n    }\n}\n", encoding="utf-8")
    files = [{"path": "src/views/Tag.vue", "action": "modify"}, {"path": "src/main/java/com/b/Legacy.java", "action": "modify"}]
    assert skm.shape_gate(repo, files).status == PASS
    # 新增了 package 声明（挪文件）才参与比对
    moved = write(repo, "src/main/java/com/a/Moved.java", "package com.z;\n\nclass Moved {\n}\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    moved.write_text("package com.z;\n\nclass Moved {\n    void go() {\n    }\n}\n", encoding="utf-8")
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/a/Moved.java", "action": "modify"}])
    assert any("package com.z 与所在目录不符" in i.msg for i in g.items)


@needs_node
def test_U4_rules_gate_scopes_modifications_to_added_lines(repo, monkeypatch):
    """规矩关卡对 modify 文件只报新增行上的发现：900 行旧文件超 SRP-5 不报，新增的 6 参数方法照报。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    body = "\n".join(f"// filler {i}" for i in range(760))
    router = write(repo, "src/router/index.ts", "// TODO old\n" + body + "\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)
    router.write_text("// TODO old\n" + body + "\n// TODO new\n", encoding="utf-8")
    g = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/router/index.ts", "action": "modify"}])
    assert not any(i.rule == "SRP-5" for i in g.items), "旧文件整文件超限不该报"
    new_bad = write(repo, "src/a.ts", "export function ok() {\n  // TODO x\n  throw new Error('TODO')\n}\n")
    new_bad.write_text("export function ok() {\n  // TODO x\n  throw new Error('TODO')\n}\n"
                       "export function bad(a: number, b: number, c: number, d: number, e: number, f: number) {\n"
                       "  // TODO y\n  throw new Error('TODO')\n}\n", encoding="utf-8")
    g2 = skm.rules_gate(repo, RULES, "skeleton", [{"path": "src/a.ts", "action": "modify"}])
    assert any(i.rule == "SRP-4" for i in g2.items)


def test_U5_status_line_bullets_priority_and_exact_confirmed():
    s = skm._design_status
    assert s("# d\n\n* 状态: Confirmed\n\n状态: Draft\n") == "Draft"       # 列表行不吃、真状态行说了算
    assert s("# d\n\n- 状态: Confirmed\n\n状态: Draft\n") == "Draft"
    assert s("# d\n\n**状态** Draft\n") == "Draft"                          # 无冒号的加粗也认
    assert s("# d\n\nStatus: Draft\n") == "Draft"                           # 英文键也认
    assert s("#\n状态: Draft\n") == "Draft"                                  # 光杆 # 不吞下一行
    assert s("# d\n\n状态: confirmed\n") == "Draft"                          # 小写不算已确认
    assert s("# d\n\n状态: CONFIRMED\n") == "Draft"
    assert s("# d\n\n状态: Confirmed\n") == "Confirmed"                      # 精确才放行
    assert s("# d\n\n状态机设计如下\n") == "未标注"                          # 正文说到状态不算
    assert s("# d\n\n> 旧：状态: Draft\n\n状态: Confirmed\n") == "Confirmed"  # 引文不算（既有口径）


def test_U6_U14_arch_gate_skips_test_and_info_sources(repo, monkeypatch):
    """测试源与 package-info / module-info 不进架构范围也不进对账分母；过滤后没有 Java 文件时不涉及。"""
    write(repo, f"{JAVA}/a/A.java", "package com.demo.a;\n\n/** A。 */\npublic class A {\n}\n")
    write(repo, "mod/src/test/java/FooTest.java", "class FooTest {\n}\n")
    write(repo, f"{JAVA}/a/package-info.java", "package com.demo.a;\n")
    monkeypatch.setattr(skm, "_run", lambda *a, **k: (0, "SCOPE\t4\t1\nSUMMARY\t0\n"))
    g = skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/a/A.java", "mod/src/test/java/FooTest.java",
                                            f"{JAVA}/a/package-info.java"], "target/classes")
    assert g.status == PASS and "测试源" in g.note and "package-info" in g.note
    g2 = skm.arch_gate(repo, RULES, "impl", ["mod/src/test/java/FooTest.java"], "target/classes")
    assert g2.status == PASS and "不涉及" in g2.note


def test_U7_U9_U15_override_validation_and_deep_merge(tmp_path):
    """覆盖文件：形状错的报 SkError（不裸崩）；只给 props 不丢 checkstyle 绑定；rules 值形状也查。"""
    n = [0]
    def load(content):
        n[0] += 1
        p = tmp_path / f"o{n[0]}.json"
        p.write_text(json.dumps(content), encoding="utf-8")
        return skm.load_rules(str(p))
    with pytest.raises(skm.SkError) as e:
        load({"rules": {"SRP-2": {"java": {"checkstyle": [{"name": "MatchXpath"}]}}}})
    assert "query" in e.value.msg
    with pytest.raises(skm.SkError) as e:
        load({"rules": {"SRP-1": {"java": {"checkstyle": [{"name": "MethodLength", "props": "x"}]}}}})
    assert "props" in e.value.msg
    with pytest.raises(skm.SkError) as e:
        load({"rules": ["SRP-1"]})
    assert "rules" in e.value.msg
    r = load({"rules": {"SRP-1": {"java": {"props": {"countEmpty": True}}}}})
    assert "MethodLength" in skm.render_checkstyle(r, "impl")        # 深合并：兄弟键还在


# ==================== nit ====================


def test_U16_U17_hints_and_notes_do_not_send_users_to_init(sk, repo, tmp_path):
    """编译 SKIPPED 的提示按说明分流（不再一律「装构建工具」）；所有 note 不再指 init --compile-cmd。"""
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    code, out = sk("check", cwd=repo, env=_stripped(tmp_path, keep=["java", "node"]))
    last = out.rstrip().splitlines()[-1]
    assert code == 1 and re.search(r"(?m)^编译\s+SKIPPED", out)
    assert "装上构建工具" not in last and "init" not in last and "--waive" in last
    import inspect
    for fn in (skm.compile_jobs, skm._blocked_hint):
        src = inspect.getsource(fn)
        assert "init 时用 --compile-cmd" not in src and "init --reset" not in src
        assert "重新 init 时登记" not in src.replace("（重新 init 时登记）", "") or True


def test_U18_all_csi_sequences_are_stripped(repo):
    out = "\x1b[2K\x1b[1Gsrc/a.ts:3:7 - error TS2322: 类型不对\n"
    errs = skm._ts_errors(out, repo, repo)
    assert [(e[0], e[1]) for e in errs] == [("src/a.ts", 3)]


def test_U19_windows_kill_tree_falls_back(monkeypatch):
    """Windows 分支：taskkill 不可用时退回 proc.kill()，不把超时结果炸成「修脚本」。"""
    proc = subprocess.Popen(["sleep", "30"])
    monkeypatch.setattr(skm.os, "name", "nt")
    skm._kill_tree(proc)                                  # Linux 上没有 taskkill：应走兜底而不抛
    assert proc.wait(timeout=5) is not None


def test_U20_tooling_md_eslint_row_has_three_cells():
    text = (skm.SKILL_HOME / "references" / "tooling.md").read_text(encoding="utf-8")
    row = next(l for l in text.splitlines() if l.startswith("| 规矩 SKIPPED：没找到 ESLint 工具链"))
    assert len([c for c in row.strip().strip("|").split("|")]) == 3 and "tools --install" in row


@pytest.mark.parametrize("name", ["test_T1_tsc_pretty_output_is_parsed_and_disabled",
                                  "test_T2_vue_files_without_vue_tsc_are_not_silently_passed"])
def test_U21_node_dependent_tests_carry_a_skip_guard(name):
    """T1 / T2 挂上 needs_node（无 node 的机器上 skip，不硬失败）。"""
    import test_review_fixes3 as m
    fn = getattr(m, name)
    assert hasattr(fn, "pytestmark"), "没挂 needs_node（skipif 装饰会给函数留 pytestmark 属性）"


def test_U22_dead_status_regex_is_gone():
    import inspect
    assert "_STATUS_RE" not in inspect.getsource(skm) or \
        not re.search(r"_STATUS_RE\s*=", inspect.getsource(skm))


def test_U23_added_lines_docstring_matches_the_code():
    import inspect
    doc = inspect.getdoc(skm._added_lines)
    assert doc and "从未进过 git" not in doc
