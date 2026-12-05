"""2026-12-04 max 审查的 35 条回修，每条一个用例（编号同 docs/code-review/2026-12-04-review-max.md）。

依赖真工具的用例在工具缺失时 skip；其余在进程内直接调 sk.py 的函数，外部命令一律用假 mvn / tsc。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import sk as skm
from conftest import (
    BASE, PLAN, POM, RULES, SKELETON, STUB_ANNOTATIONS,
    boot, design_doc, entry, fake_tool, needs_arch, needs_checkstyle, needs_eslint, state, write,
)

PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR
CTRL = f"{BASE}/controller/ExportController.java"
DOC = "docs/design/export/design.md"


def _files(*rels):
    return [{"path": r, "action": "create"} for r in rels]


def _on_path(monkeypatch, script: Path):
    monkeypatch.setenv("PATH", str(script.parent) + os.pathsep + os.environ.get("PATH", ""))


def _fake_mvnw(repo, canned="", rc=0, pom=True):
    """仓库根的假 mvnw：记下 cwd 与参数，再吐给定输出与退出码；默认顺手放一个根 pom。"""
    if pom:
        (repo / "pom.xml").write_text(POM, encoding="utf-8")
    log = repo / "mvn-args.txt"
    body = [f'echo "$(pwd) $@" > "{log}"']
    if canned:
        body.append("cat <<'CANNED'\n" + canned + "\nCANNED")
    body.append(f"exit {rc}")
    p = fake_tool(repo, "mvnw", "\n".join(body))
    p.rename(repo / "mvnw")
    return log


# ==================== important ====================


def test_01_ts_file_without_package_json_is_not_silently_skipped(repo):
    """计划里有 Java 也有 TS，TS 上面没有 package.json：不能因为 Maven 过了就整个编译关卡 PASS。"""
    _fake_mvnw(repo)
    g = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java", "scripts/b.ts"], None, 30)
    assert g.status == SKIPPED and "b.ts" in g.note and "package.json" in g.note
    assert "mvn compile 通过" in g.note            # Maven 那一半照样跑了、也过了，说清楚


def test_02_dip1_globs_follow_package_roots(sk, repo):
    """前端代码在子目录（yudao-ui/xxx/src/...）时 DIP-1 也要查得到；仓库根下的照旧。"""
    sub = "yudao-ui/yudao-ui-admin-vue3"
    write(repo, f"{sub}/package.json", json.dumps({"dependencies": {"vue": "3"}}))
    vue = ('<template><div /></template>\n<script setup lang="ts">\nimport axios from "axios"\n'
           "function load() {\n  // TODO 拉列表\n  throw new Error('TODO')\n}\n</script>\n")
    write(repo, f"{sub}/src/views/export/index.vue", vue)
    write(repo, "src/views/export/index.vue", vue)
    write(repo, "package.json", "{}")
    files = [f"{sub}/src/views/export/index.vue", "src/views/export/index.vue"]
    code, out = sk("rules", "--profile", "skeleton", "--files", *files, cwd=repo)
    assert code == 1
    assert f"  {sub}/src/views/export/index.vue:3 [DIP-1]" in out      # 子目录里的前端代码
    assert "\n  src/views/export/index.vue:3 [DIP-1]" in out           # 仓库根下的照旧


@needs_arch
def test_03_cycle_rule_is_not_dropped_when_packages_share_no_prefix(repo):
    """包名没有公共前缀（cn.aaa 与 com.bbb）时照样查环，说明也不许说成「都在同一个包」。"""
    a_src, b_src = "src/main/java/cn/aaa/mod/A.java", "src/main/java/com/bbb/mod/B.java"
    write(repo, b_src, """package com.bbb.mod;

import cn.aaa.mod.A;

/** B。 */
public class B {
    public void g(A a) {
        // TODO x
        throw new UnsupportedOperationException("TODO");
    }
}
""")
    write(repo, a_src, """package cn.aaa.mod;

import com.bbb.mod.B;

/** A。 */
public class A {
    public void f(B b) {
        // TODO x
        throw new UnsupportedOperationException("TODO");
    }
}
""")
    (repo / "stub-classes").mkdir()
    (repo / "target/classes").mkdir(parents=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "target/classes"),
                    str(repo / a_src), str(repo / "src/main/java/com/bbb/mod/B.java")], check=True)
    g = skm.arch_gate(repo, RULES, "impl", [a_src, b_src])
    assert g.status == FAIL and any(i.rule == "SRP-8" for i in g.items)
    assert "都在同一个包" not in g.note


@needs_checkstyle
def test_04_one_unparsable_file_does_not_wipe_the_others(repo):
    """一个语法坏的文件：它自己出一条 PARSE，其余文件的发现照常报，整体是 FAIL 不是「环境问题」。"""
    good, broken = "src/a/Good.java", "src/z/Broken.java"
    write(repo, good, "class Good {\n    public void f(int a, int b, int c, int d, int e, int f) {}\n}\n")
    write(repo, broken, "class Broken {\n  void f( { \n")
    g = skm.rules_gate(repo, RULES, "impl", [good, broken])
    assert g.status == FAIL
    assert [(i.file, i.rule) for i in g.items] == [(broken, "PARSE"), (good, "SRP-4")]
    assert "语法错误" in g.items[0].msg


def test_05_and_22_custom_compile_command_runs_through_shell_and_is_parsed(repo):
    """--compile-cmd "npm run build" 这类带参数的命令要跑得起来；输出里的编译错误要落到文件上（FAIL），不是「环境问题」。"""
    write(repo, f"{BASE}/service/ExportService.java", SKELETON[f"{BASE}/service/ExportService.java"])
    f = (repo / BASE / "service/ExportService.java").resolve()
    g = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java"], f"echo '[ERROR] {f}:[14,5] 找不到符号'; exit 1", 30)
    assert g.status == FAIL and [(i.file, i.line, i.msg) for i in g.items] == [(f"{BASE}/service/ExportService.java", 14, "找不到符号")]
    g = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java"], "npm run build", 30)
    assert g.status == ERROR and "__NOTOOL__" not in g.note and "npm" in g.note   # 没装 npm：是命令自己的输出，不是 shell 没启用


def test_06_maven_without_root_aggregator_compiles_in_module_dir(repo, monkeypatch):
    """根上没有聚合 pom（或根 pom 没列这个模块）：到模块目录里编，不带 -pl。"""
    for label, root_pom, want in (
            ("no root pom", None, None),
            ("root pom without the module", "<project/>", None),
            ("root pom listing the module", '<project><modules><module>mod-a</module></modules></project>', "reactor")):
        r = repo / label.replace(" ", "_")
        write(r, "mod-a/pom.xml", POM)
        write(r, "mod-a/src/main/java/com/Foo.java", "package com;\n\n/** Foo。 */\npublic class Foo {\n}\n")
        log = _fake_mvnw(r, pom=False)
        if root_pom:
            (r / "pom.xml").write_text(root_pom, encoding="utf-8")
        g = skm.compile_gate(r, RULES, ["mod-a/src/main/java/com/Foo.java"], None, 30)
        assert g.status == PASS, (label, g.note)
        cwd, *args = log.read_text().split()
        if want == "reactor":
            assert Path(cwd) == r and "-pl" in args and "mod-a" in args and "-am" in args, label
        else:
            assert Path(cwd) == r / "mod-a" and "-pl" not in args and "compile" in args, label


def test_07_gradle_falls_back_to_root_wrapper(repo):
    """模块目录里没有 gradlew 时用仓库根的，任务名带模块路径。"""
    fake_tool(repo, "gradlew", 'echo "$(pwd) $@" > args.txt\nexit 0\n').rename(repo / "gradlew")
    (repo / "build.gradle").write_text("", encoding="utf-8")
    write(repo, "mod-a/build.gradle", "")
    write(repo, "mod-a/src/main/java/com/Foo.java", "class Foo {}\n")
    g = skm.compile_gate(repo, RULES, ["mod-a/src/main/java/com/Foo.java"], None, 30)
    assert g.status == PASS and (repo / "args.txt").is_file()
    cwd, *args = (repo / "args.txt").read_text().split()
    assert Path(cwd) == repo and ":mod-a:compileJava" in args


def test_08_26_28_install_tools_makes_cache_dir_and_uses_mvnw(monkeypatch, repo, tmp_path):
    """自举：缓存目录先建出来再让 mvn 进去；优先用仓库的 mvnw；失败提示写对环境变量名。"""
    monkeypatch.setattr(skm, "SKILL_HOME", tmp_path / "skill")
    monkeypatch.setenv("SK_HOME", str(tmp_path / "cache"))          # 还不存在
    monkeypatch.setenv("MAVEN_REPO_LOCAL", str(tmp_path / "m2"))
    for key in ("SK_CHECKSTYLE_JAR", "SK_ARCHUNIT_JAR", "SK_SLF4J_JAR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))          # PATH 上没有 mvn
    wrapper = fake_tool(repo, "mvnw", "exit 1\n")
    wrapper.rename(repo / "mvnw")
    seen = []

    def spy(cmd, cwd, timeout, log=None):
        seen.append((cmd[0], Path(cwd).is_dir()))
        return 1, ""
    monkeypatch.setattr(skm, "_run", spy)
    failures, lines = skm.install_tools(RULES, repo)
    assert failures == 4 and [c for c, _ in seen] == [str(repo / "mvnw")] * 3      # 三个 jar + ESLint 工具链都没装上
    assert all(ok for _, ok in seen), "mvn 的 cwd（缓存目录）必须先建出来"
    joined = "\n".join(lines)
    for name in ("SK_CHECKSTYLE_JAR", "SK_ARCHUNIT_JAR", "SK_SLF4J_JAR"):
        assert name in joined
    assert "CHECKSTYLE_JAR" not in joined.replace("SK_CHECKSTYLE_JAR", "")   # 不带前缀的名字不算


@needs_eslint
def test_09_10_todo_rule_ignores_nested_and_block_comments(sk, repo):
    """函数套函数时内层的 TODO 不算外层的；块注释里的 TODO 不算（与 Java 侧一致）。"""
    write(repo, "src/a/nested.ts", """/** 外层。 */
export function outer() {
  // TODO 校验 → 调 api → 返回
  const inner = () => {
    // TODO 内层
    throw new Error('TODO')
  }
  return inner
}
""")
    write(repo, "src/a/block.ts", """export function withBlock() {
  // TODO 正常的那一条
  /* TODO: v2 之后删 */
  throw new Error('TODO')
}

export function onlyBlock() {
  /* TODO 只有块注释 */
  throw new Error('TODO')
}
""")
    code, out = sk("rules", "--profile", "skeleton", "--files", "src/a/nested.ts", "src/a/block.ts", cwd=repo)
    hits = [l for l in out.splitlines() if "[SKEL-1]" in l]
    assert code == 1 and len(hits) == 1 and "block.ts:7" in hits[0]      # 只有「只有块注释」的那个不过


def test_11_shape_gate_compares_the_top_level_type_only(repo):
    """顶层类型是包级私有、里面嵌着 public 类时不算；同名行上带注解也认得。"""
    write(repo, "src/main/java/com/x/Holder.java", "package com.x;\n\nclass Holder {\n    public static class Inner {\n    }\n}\n")
    write(repo, "src/main/java/com/x/Wired.java", "package com.x;\n\n@Service\npublic class Wired {\n}\n")
    assert skm.shape_gate(repo, _files("src/main/java/com/x/Holder.java", "src/main/java/com/x/Wired.java")).status == PASS
    write(repo, "src/main/java/com/x/Wired.java", "package com.x;\n\n@Service public class Other {\n}\n")
    g = skm.shape_gate(repo, _files("src/main/java/com/x/Wired.java"))
    assert "public 类型名 Other 与文件名 Wired.java 不符" in " ".join(i.msg for i in g.items)


def test_12_draft_status_line_is_found_anywhere(sk, repo):
    """状态行不在前 10 行（前面有长篇前言）时，Draft 照样拦。"""
    write(repo, DOC, "# 设计\n\n" + "\n".join(f"前言第 {i} 行" for i in range(12)) + "\n\n状态: Draft\n")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 1 and "Draft" in out and not skm.state_path(repo).exists()


def test_13_home_relative_sibling_dirs_are_expanded(monkeypatch, tmp_path):
    """sibling_dirs 里的 ~/…：先展开再拼，不能被拼到技能目录后面。"""
    real = skm.find_jar(RULES, "checkstyle")
    if not real:
        pytest.skip("本机没有 Checkstyle jar，没法拷一份当样本")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(skm, "SKILL_HOME", tmp_path / "skill")
    monkeypatch.setenv("SK_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("MAVEN_REPO_LOCAL", str(tmp_path / "m2"))
    monkeypatch.delenv("SK_CHECKSTYLE_JAR", raising=False)
    assert skm.find_jar(RULES, "checkstyle") is None
    target = home / ".agents/skills/sensitive-log-review/scripts/checkstyle/checkstyle-13.7.0-all.jar"
    target.parent.mkdir(parents=True)
    shutil.copyfile(real, target)
    assert skm.find_jar(RULES, "checkstyle") == target


def test_14_install_sh_allowlist_lists_the_skill():
    text = (skm.SKILL_HOME.parent / "install.sh").read_text(encoding="utf-8")
    block = text[text.index("INSTALLABLE_SKILLS=("):text.index(")", text.index("INSTALLABLE_SKILLS=("))]
    assert '"code-skeleton-generator"' in block


# ==================== nit ====================


def test_15_waive_at_round_cap_is_recorded(sk, repo, tmp_path):
    boot(sk, repo, PLAN)
    env = {"SK_HOME": str(tmp_path / "cache"), "PATH": str(tmp_path / "empty-bin")}
    for _ in range(skm.MAX_ROUNDS):
        assert sk("check", cwd=repo, env=env)[0] == 1
    code, out = sk("check", "--waive", "compile", "--because", "用户同意", cwd=repo, env=env)
    assert code == 1 and "轮还没过" in out
    assert "compile" in state(repo)["waived"], "到了轮次上限也不能把刚传的放行记录弄丢"


def test_16a_waiver_never_covers_a_real_failure(sk, repo):
    """FAIL 是真查出了问题，放行不了：放行记录留着，但关卡照样 FAIL。"""
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    f = (repo / CTRL).resolve()
    _fake_mvnw(repo, rc=1, canned=f"[ERROR] {f}:[3,5] 找不到符号\n")
    code, out = sk("check", "--waive", "compile", "--because", "用户同意", cwd=repo)
    assert code == 1 and re.search(r"(?m)^编译\s+FAIL", out) and "WAIVED" not in out
    assert "compile" not in state(repo)["waived"]      # 没用上的放行不记账（第三轮 R12）


@needs_eslint
def test_16b_waiver_is_dropped_once_the_gate_passes(sk, tmp_path):
    """关卡自己过了，之前的放行记录随之作废；别的关卡的放行不受影响。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    boot(sk, repo, [entry("src/api/a.ts")])
    write(repo, "package.json", "{}")
    write(repo, "src/api/a.ts", "/** 拉列表。 */\nexport function load() {\n  // TODO 拉列表\n  throw new Error('TODO')\n}\n")
    sk("check", "--waive", "rules", "--because", "内网没有 ESLint 工具链", cwd=repo,
       env={"SK_HOME": str(tmp_path / "cache"), "PATH": str(tmp_path / "empty-bin")})
    assert "rules" in state(repo)["waived"]
    code, out = sk("check", "--waive", "compile", "--because", "没有类型检查器", cwd=repo)   # 这回 ESLint 工具链在
    assert code == 0, out
    assert state(repo)["waived"] == {"compile": state(repo)["waived"]["compile"]}


def test_17_missing_design_doc_only_reminds(sk, repo, tmp_path):
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    (repo / DOC).unlink()
    code, out = sk("check", cwd=repo, env={"SK_HOME": str(tmp_path / "cache"), "PATH": str(tmp_path / "empty-bin")})
    assert code == 1 and "设计文档" in out and "IO 异常" not in out


def test_18_plan_without_batch_or_approve_is_a_usage_error(sk, repo):
    design_doc(repo)
    sk("init", "--design", DOC, cwd=repo)
    code, out = sk("plan", cwd=repo)
    assert code == 2 and "--batch" in out and "未预期的异常" not in out


def test_19_malformed_package_json_does_not_crash_init(sk, repo):
    design_doc(repo)
    (repo / "package.json").write_text('{"name":"x","dependencies":null,"devDependencies":[1]}', encoding="utf-8")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0 and "ts-vue" not in state(repo)["stacks"]


def test_20_deleted_lines_count_staged_changes_too(sk, repo, tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    router = write(repo, "src/router/index.ts", "a\nb\nc\nd\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)
    boot(sk, repo, [*PLAN, entry("src/router/index.ts", action="modify", role="router", reason="登记一条路由")])
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    router.write_text("a\nb\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/router/index.ts"], cwd=repo, check=True)      # 改动已经暂存
    code, out = sk("check", "--waive", "rules,compile,arch", "--because", "测试", cwd=repo, env=_stripped(tmp_path))
    assert code == 0 and "删了 2 行" in out


def test_21_rules_reuses_the_ledger_override(sk, repo, tmp_path):
    """init 登记过的项目覆盖，实现期复查（sk.py rules）不传 --rules 也要沿用。"""
    strict = write(tmp_path, "strict.json", json.dumps({"rules": {"SRP-4": {"max": 3}}}))
    design_doc(repo)
    assert sk("init", "--design", DOC, "--rules", str(strict), cwd=repo)[0] == 0
    write(repo, "A.java", "class A {\n    public void f(int a, int b, int c, int d) {}\n}\n")
    code, out = sk("rules", "--files", "A.java", cwd=repo)
    assert code == 1 and "[SRP-4]" in out and "台账里登记的" in out
    plain = write(tmp_path, "plain.json", "{}")
    assert "[SRP-4]" not in sk("rules", "--files", "A.java", "--rules", str(plain), cwd=repo)[1]   # 显式给了就以给的为准


def test_23_classes_can_be_cleared(sk, repo, tmp_path):
    boot(sk, repo, PLAN)
    sk("check", "--classes", "tmp-out", cwd=repo, env=_stripped(tmp_path))
    assert state(repo)["classes"] == "tmp-out"
    sk("check", "--classes", "", cwd=repo, env=_stripped(tmp_path))
    assert state(repo)["classes"] is None


def test_24_worst_status_wins_across_compile_jobs(repo):
    """一个任务是环境错误、另一个说明只是 SKIPPED 级：按最坏的报（ERROR），说明两边都留。
    （任务在计划文件上报了编译错的情况是 FAIL，见第二轮复审的 R7。）"""
    write(repo, "pom.xml", POM)
    _fake_mvnw(repo, rc=1, canned="[ERROR] Could not resolve dependencies ... offline mode\n", pom=False)
    g = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java", "scripts/b.ts"], None, 30)
    assert g.status == ERROR and g.items == []
    assert "依赖拉不下来" in g.note and "b.ts" in g.note


@needs_arch
def test_25_same_stem_classes_in_different_packages_are_told_apart(repo):
    """两个计划文件同名不同包：各查各的，违规归到对的文件上；没进计划的同名类不进范围。"""
    write(repo, "src/main/java/com/a/dal/OrderMapper.java", "package com.a.dal;\n\n/** Mapper。 */\npublic interface OrderMapper {}\n")
    src = {
        "src/main/java/com/a/CreateReq.java": """package com.a;

import org.springframework.web.bind.annotation.RestController;

/** 违规的那个。 */
@RestController
public class CreateReq {
    private com.a.dal.OrderMapper mapper;
}
""",
        "src/main/java/com/b/CreateReq.java": "package com.b;\n\n/** 干净的那个。 */\npublic class CreateReq {\n}\n",
        "src/main/java/com/c/CreateReq.java": """package com.c;

import org.springframework.web.bind.annotation.RestController;

/** 不在计划里的同名类，也违规。 */
@RestController
public class CreateReq {
    private com.a.dal.OrderMapper mapper;
}
""",
    }
    for rel, code in {**STUB_ANNOTATIONS, **src}.items():
        write(repo, rel, code)
    stubs = sorted(str(p) for p in (repo / "src/main/java/org").rglob("*.java"))
    rest = sorted(str(p) for p in (repo / "src/main/java/com").rglob("*.java"))
    (repo / "stub-classes").mkdir()
    (repo / "target/classes").mkdir(parents=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "stub-classes"), *stubs], check=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-cp", str(repo / "stub-classes"), "-d", str(repo / "target/classes"), *rest], check=True)
    g = skm.arch_gate(repo, RULES, "impl", ["src/main/java/com/a/CreateReq.java", "src/main/java/com/b/CreateReq.java"])
    assert g.status == FAIL and len(g.items) == 1
    assert g.items[0].file == "src/main/java/com/a/CreateReq.java" and g.items[0].rule == "DIP-1"


@needs_checkstyle
def test_29_skel2_counts_statements_not_braces(repo):
    """TODO + 两条语句是合规的桩（不提醒），三条才提醒。"""
    two = "class A {\n    /** 做。 */\n    public void f() {\n        // TODO x\n        int a = 1;\n        throw new UnsupportedOperationException(\"TODO\");\n    }\n}\n"
    three = two.replace('        int a = 1;\n', '        int a = 1;\n        int b = 2;\n')
    write(repo, "Two.java", two)
    write(repo, "Three.java", three)
    g = skm.rules_gate(repo, RULES, "skeleton", ["Two.java"])
    assert not any("SKEL-2" in i.msg for i in g.items)
    assert any(i.file == "Three.java" and i.rule == "SKEL-2" and i.warn for i in skm.rules_gate(repo, RULES, "skeleton", ["Three.java"]).items)


@needs_eslint
def test_30_and_32_file_length_counts_physical_lines_on_both_stacks(sk, repo):
    """SRP-5 两栈同口径：TS 里的空行照样算行数；ESLint 的输出要落日志。"""
    write(repo, "src/a.ts", "export const a = 1\n" + "\n" * 760)
    code, out = sk("rules", "--files", "src/a.ts", cwd=repo)
    assert code == 1 and "[SRP-5]" in out
    assert (skm.work_dir(repo) / "gen" / "eslint.log").is_file()


def test_27_compile_skipped_hint_does_not_point_at_tools_install(sk, repo, tmp_path):
    """编译关卡缺的是构建工具，tools --install 装不了：提示要指向 --compile-cmd。"""
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    env = _stripped(tmp_path, keep=["java", "node"])          # 有 java（Checkstyle 跑得了），没有 mvn
    code, out = sk("check", cwd=repo, env=env)
    last = out.rstrip().splitlines()[-1]
    assert code == 1 and re.search(r"(?m)^编译\s+SKIPPED", out)
    assert "tools --install" not in last and "编译关卡说明" in last and "init --reset" not in last


def test_31_ledger_commands_on_a_wrong_repo_create_nothing(sk, tmp_path):
    """--repo 拼错时 plan / check 也不该在别人目录里建出 .agent/。"""
    for args in (("check",), ("plan", "--approve", "--because", "x"), ("status",)):
        code, out = sk(*args, "--repo", str(tmp_path / "typo"), cwd=tmp_path)
        assert code == 2, args
    assert not (tmp_path / "typo").exists()


def test_33_timeout_kills_the_whole_process_group(repo):
    """超时后连 shell 起的子进程一起杀：mvnw / gradlew 是脚本，真干活的是它的孩子。"""
    marker = repo / "still-alive"
    g = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java"], f"sh -c 'sleep 3; touch {marker}'", 1)
    assert g.status == ERROR and "超过 1 秒" in g.note
    time.sleep(3.5)
    assert not marker.exists(), "超时之后子进程还在跑"


def test_34_ledger_lock_serialises_writers(sk, repo):
    """台账锁：锁文件留在那儿但没人持有（上一个进程正常退出）不算占用，照常流转。"""
    design_doc(repo)
    sk("init", "--design", DOC, cwd=repo)
    lock = skm.state_path(repo).with_name("state.json.lock")
    lock.write_text("", encoding="utf-8")
    code, out = sk("plan", "--approve", "--because", "x", cwd=repo)
    assert code == 1 and "计划还没登记" in out
    assert lock.is_file(), "锁文件不删：删了反倒有竞争，反正没人持有就不碍事"


def test_35_rules_hint_matches_the_status(sk, repo, tmp_path):
    write(repo, "A.java", "class A {\n}\n")
    (tmp_path / "empty").mkdir()
    code, out = sk("rules", "--files", "A.java", "--classes", str(tmp_path / "empty"), cwd=repo)
    last = out.rstrip().splitlines()[-1]
    assert code == 1 and "ERROR" in out.splitlines()[1]
    assert "tools --install" not in last and "日志" in last


def test_36_docs_match_behaviour():
    tooling = (skm.SKILL_HOME / "references" / "tooling.md").read_text(encoding="utf-8")
    assert "npm install --prefix" not in tooling and "npm install --omit=dev" in tooling


def _stripped(tmp_path, keep=()):
    """只留 git 与点名工具的环境（缓存是空的）。"""
    bin_dir = tmp_path / ("bin-" + "-".join(keep))
    bin_dir.mkdir(exist_ok=True)
    for name in ("git", *keep):
        if (real := shutil.which(name)) and not (bin_dir / name).exists():
            (bin_dir / name).symlink_to(real)
    return {"SK_HOME": str(tmp_path / "cache"), "PATH": str(bin_dir)}
