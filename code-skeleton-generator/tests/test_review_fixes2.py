"""2026-12-04 第二轮 max 复审的 29 条回修，每条一个用例（编号同 docs/code-review/2026-12-04-second-review-max.md）。

依赖真工具的用例在工具缺失时 skip；其余在进程内直接调 sk.py 的函数，外部命令一律用假 mvn / tsc。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import sk as skm
from conftest import (
    BASE, PLAN, POM, RULES, SKELETON, STUB_ANNOTATIONS,
    boot, design_doc, entry, fake_tool, needs_arch, needs_checkstyle, needs_eslint, state, write,
)
from test_review_fixes import _fake_mvnw, _on_path, _stripped

PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR
CTRL = f"{BASE}/controller/ExportController.java"
DOC = "docs/design/export/design.md"
JAVA = "src/main/java/com/demo"


def _compile(repo, sources, stubs=False):
    """javac 编样本：桩注解先单独编出来再进 classpath。"""
    for rel, code in {**(STUB_ANNOTATIONS if stubs else {}), **sources}.items():
        write(repo, rel, code)
    stub_src = sorted(str(p) for p in (repo / "src/main/java/org").rglob("*.java")) if stubs else []
    rest = sorted(str(p) for p in (repo / JAVA).rglob("*.java"))
    (repo / "stub-classes").mkdir(exist_ok=True)
    (repo / "target/classes").mkdir(parents=True, exist_ok=True)
    if stub_src:
        subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "stub-classes"), *stub_src], check=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-cp", str(repo / "stub-classes"), "-d", str(repo / "target/classes"), *rest],
                   check=True)


# ==================== important ====================


@needs_eslint
def test_R01_ts_constructors_do_not_need_a_todo(sk, repo):
    """构造函数不算（与 Java 侧、文档一致）；类属性上的箭头函数也不是方法。"""
    write(repo, "src/store/order-store.ts", """/** 订单 store。 */
export class OrderStore {
  private api: Api

  constructor(api: Api) {
    this.api = api
  }

  private handleChange = () => {
    this.api.ping()
  }

  /** 拉订单。 */
  load(): Promise<void> {
    // TODO 调 api 拉列表 → 落到 state
    throw new Error('TODO: load')
  }
}
""")
    code, out = sk("rules", "--profile", "skeleton", "--files", "src/store/order-store.ts", cwd=repo)
    assert code == 0, out


def test_R02_compile_errors_in_paths_with_spaces_are_matched(repo):
    """仓库路径里有空格时，编译错误也要对得上文件：对不上的话会被当成环境问题放过去。"""
    home = repo / "My Project"
    (home / "pom.xml").parent.mkdir()
    rel = "src/main/java/com/Foo.java"
    broken = (home / rel).resolve()
    _fake_mvnw(home, rc=1, canned=f"[ERROR] {broken}:[3,5] 找不到符号\n")
    g = skm.compile_gate(home, RULES, [rel], None, 30)
    assert g.status == FAIL and [(i.file, i.line, i.msg) for i in g.items] == [(rel, 3, "找不到符号")]


def test_R03_plan_rejects_approve_together_with_batch(sk, repo):
    """`--approve` 和 `--batch` 同时给：不许静默批准旧计划。"""
    boot(sk, repo, PLAN)
    plan_file = repo / ".agent/code-skeleton-generator/plan.json"
    plan_file.write_text(json.dumps({"entries": [entry("Other.java", role="service")]}), encoding="utf-8")
    code, out = sk("plan", "--approve", "--because", "批准", "--batch", str(plan_file), cwd=repo)
    assert code == 2 and "不能同时" in out
    assert state(repo)["phase"] == "approved" and [f["path"] for f in state(repo)["files"]] == [f["path"] for f in PLAN]


def test_R04_stderr_noise_does_not_turn_eslint_json_into_an_error(repo, monkeypatch):
    """stderr 上有 Node 的弃用告警（方括号里带编号）时，stdout 的 JSON 结果照样要解析出来。"""
    write(repo, "package.json", "{}")
    write(repo, "tsconfig.json", "{}")
    write(repo, "node_modules/vue-tsc/bin/vue-tsc.js", "")
    write(repo, "src/a.ts", "export function f() {}\n")
    result = json.dumps([{"filePath": str((repo / "src/a.ts").resolve()), "messages": [
        {"ruleId": "max-params", "severity": 2, "message": "too many", "line": 1}], "errorCount": 1}])
    node = fake_tool(repo, "node", "cat <<'CANNED'\n" + result + "\nCANNED\n"
                                "echo '(node:1) [DEP0040] DeprecationWarning: x' >&2\nexit 1\n")
    _on_path(monkeypatch, node)
    g = skm.run_eslint(repo, RULES, "impl", ["src/a.ts"])
    assert g.status == FAIL and [(i.file, i.rule) for i in g.items] == [("src/a.ts", "SRP-4")]


def test_R05_java_file_outside_any_build_module_is_not_dropped(repo):
    """Java 文件不在任何构建模块里（别的文件有模块）：不能因为别的任务过了就整个 PASS。"""
    write(repo, "mod-a/pom.xml", POM)
    write(repo, "mod-a/src/main/java/A.java", "class A {}\n")
    write(repo, "tools/T.java", "class T {\n")
    log = _fake_mvnw(repo, pom=False)
    g = skm.compile_gate(repo, RULES, ["mod-a/src/main/java/A.java", "tools/T.java"], None, 30)
    assert g.status == SKIPPED and "T.java" in g.note and log.is_file()      # Maven 那一半照样跑了


@needs_arch
def test_R06_cycle_between_a_package_and_its_subpackage_is_found(repo):
    """com.demo 与 com.demo.controller 互相依赖：基包里的类也要进环的检查。"""
    _compile(repo, {
        f"{JAVA}/Top.java": """package com.demo;

import com.demo.controller.A;

/** 顶层。 */
public class Top {
    public void f(A a) {
        // TODO x
        throw new UnsupportedOperationException("TODO");
    }
}
""",
        f"{JAVA}/controller/A.java": """package com.demo.controller;

import com.demo.Top;

/** 子包。 */
public class A {
    public void g(Top t) {
        // TODO x
        throw new UnsupportedOperationException("TODO");
    }
}
""",
    })
    g = skm.arch_gate(repo, RULES, "impl", [f"{JAVA}/Top.java", f"{JAVA}/controller/A.java"])
    assert g.status == FAIL and {i.rule for i in g.items} == {"SRP-8"}
    assert sorted(i.file for i in g.items) == [f"{JAVA}/Top.java", f"{JAVA}/controller/A.java"]


def test_R07_a_gate_with_real_findings_cannot_be_waived(sk, repo):
    """一个任务环境出错、另一个任务在计划文件上报了编译错：整体是 FAIL，放行不了。"""
    write(repo, "pom.xml", POM)
    _fake_mvnw(repo, rc=1, canned="[ERROR] Could not resolve dependencies: offline mode\n", pom=False)
    write(repo, "package.json", "{}")
    write(repo, "tsconfig.json", "{}")
    write(repo, "node_modules/typescript/bin/tsc",                     # 真 node 跑一个假的 tsc：ESLint 那边还要用真 node
                         "process.stdout.write('src/a.ts(3,5): error TS2322: 类型不对\\n'); process.exit(2)\n")
    boot(sk, repo, [*PLAN, entry("src/a.ts", role="api")])
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    write(repo, "src/a.ts", "/** 拉列表。 */\nexport function load(): Promise<void> {\n  // TODO 拉列表\n  throw new Error('TODO')\n}\n")
    code, out = sk("check", "--waive", "compile", "--because", "用户同意跳过环境问题", cwd=repo)
    assert code == 1 and re.search(r"(?m)^编译\s+FAIL", out) and "WAIVED" not in out
    assert any("src/a.ts" in l and "[COMPILE]" in l for l in out.splitlines())
    assert state(repo)["phase"] == "approved"


# ==================== nit ====================


def test_R08_skill_md_does_not_claim_check_looks_for_standard_streams():
    text = (skm.SKILL_HOME / "SKILL.md").read_text(encoding="utf-8")
    row = next(l for l in text.splitlines() if l.startswith("| 架构 |"))
    assert "标准输出" not in row or "impl" in row


def test_R09_tooling_md_counts_the_jars_right():
    text = (skm.SKILL_HOME / "references" / "tooling.md").read_text(encoding="utf-8")
    assert "两个 jar" not in text and "三个 jar" in text


@needs_arch
def test_R10_self_proxy_exemption_is_by_qualified_name_and_covers_arrays(repo):
    """不同包里的同名 Impl 不算自身代理；`XxxImpl[]` 这种数组写法也要认。"""
    _compile(repo, {
        f"{JAVA}/svc/OrderServiceImpl.java": """package com.demo.svc;

import com.demo.svc.Svc;
import org.springframework.stereotype.Service;

/** a 的实现。 */
@Service
public class OrderServiceImpl implements Svc {
    private com.demo.other.OrderServiceImpl other;
}
""",
        f"{JAVA}/other/OrderServiceImpl.java": """package com.demo.other;

import com.demo.svc.Svc;
import org.springframework.stereotype.Service;

/** b 的实现，自己引用自己的数组。 */
@Service
public class OrderServiceImpl implements Svc {
    private OrderServiceImpl[] selves;
}
""",
        f"{JAVA}/svc/Holder.java": """package com.demo.svc;

import org.springframework.stereotype.Service;

/** 用数组字段依赖实现类。 */
@Service
public class Holder implements Svc {
    private com.demo.other.OrderServiceImpl[] others;
}
""",
        f"{JAVA}/svc/Svc.java": "package com.demo.svc;\n\n/** 接口。 */\npublic interface Svc {\n}\n",
    }, stubs=True)
    files = [f"{JAVA}/svc/OrderServiceImpl.java", f"{JAVA}/other/OrderServiceImpl.java", f"{JAVA}/svc/Holder.java"]
    g = skm.arch_gate(repo, RULES, "impl", files)
    hit = sorted(i.file for i in g.items if i.rule == "DIP-2")
    assert hit == [f"{JAVA}/svc/Holder.java", f"{JAVA}/svc/OrderServiceImpl.java"]     # 自己引用自己的数组那一处放过


@needs_checkstyle
def test_R11_java_todo_rule_ignores_nested_lambdas(repo):
    """Java 侧与 TS 侧同口径：嵌套 lambda 里的 TODO 不算外层方法的。"""
    write(repo, "A.java", """class A {
    /** 做。 */
    public void f() {
        // TODO 外层
        Runnable r = () -> {
            // TODO 内层
        };
        throw new UnsupportedOperationException("TODO");
    }
}
""")
    g = skm.rules_gate(repo, RULES, "skeleton", ["A.java"])
    assert not any(i.rule == "SKEL-1" for i in g.items), [i.msg for i in g.items]


def test_R12_top_type_regex_allows_nested_parens_in_annotations(repo):
    write(repo, "src/main/java/com/x/Right.java", "package com.x;\n\n@Foo(bar(1)) public class Wrong {\n}\n")
    g = skm.shape_gate(repo, [{"path": "src/main/java/com/x/Right.java"}])
    assert any("public 类型名 Wrong 与文件名 Right.java 不符" in i.msg for i in g.items)


def test_R13_tooling_md_documents_xdg_cache_home():
    text = (skm.SKILL_HOME / "references" / "tooling.md").read_text(encoding="utf-8")
    assert text.count("XDG_CACHE_HOME") >= 2            # 环境变量表一行、离线拷贝说明一行


def test_R14_ledger_lock_follows_the_process(sk, repo):
    """台账锁跟着进程走：进程一退出（哪怕被 -9）系统就放锁，不会留下陈旧锁、也没有接管时的竞争。"""
    fcntl = pytest.importorskip("fcntl")              # 没有 flock 的平台走 msvcrt，这条用例不适用
    design_doc(repo)
    sk("init", "--design", DOC, cwd=repo)
    lock = skm.state_path(repo).with_name("state.json.lock")
    with open(lock, "a") as fh:                          # 另一个 sk.py 正拿着锁（这里用本进程代演）
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, out = sk("plan", "--approve", "--because", "x", cwd=repo)
        assert code == 2 and "另一个 sk.py" in out
    code, out = sk("plan", "--approve", "--because", "x", cwd=repo)
    assert code == 1 and "计划还没登记" in out           # 句柄一关锁就没了：正常流转
    holder = subprocess.Popen([sys.executable, "-c", (
        f"import fcntl, time\nf = open({str(lock)!r}, 'a')\nfcntl.flock(f, fcntl.LOCK_EX)\n"
        "print('locked', flush=True)\ntime.sleep(60)"), "w"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert "另一个 sk.py" in sk("plan", "--approve", "--because", "x", cwd=repo)[1]
    finally:
        holder.kill()
        holder.wait()
    code, out = sk("plan", "--approve", "--because", "x", cwd=repo)   # 持锁的进程被杀了：内核放锁
    assert code == 1 and "计划还没登记" in out


def test_R15_override_rejects_unknown_keys(sk, repo, tmp_path):
    design_doc(repo)
    typo = write(tmp_path, "typo.json", json.dumps({"rules": {"SRP-1": {"maximum": 50}}}))
    code, out = sk("init", "--design", DOC, "--rules", str(typo), cwd=repo)
    assert code == 2 and "maximum" in out and "SRP-1" in out and "不认识" in out


def test_R16_wiki_json_with_string_stacks_does_not_split_into_chars(sk, repo):
    design_doc(repo)
    (repo / "knowledge").mkdir()
    (repo / "knowledge/wiki.json").write_text(json.dumps({"modules": [{"path": "a", "stacks": "java-spring"}]}), encoding="utf-8")
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0 and state(repo)["stacks"] == []


def test_R17_init_on_existing_ledger_points_to_reset_even_with_a_bad_rules_path(sk, repo, tmp_path):
    design_doc(repo)
    assert sk("init", "--design", DOC, cwd=repo)[0] == 0
    code, out = sk("init", "--design", DOC, "--rules", str(tmp_path / "nope.json"), cwd=repo)
    assert code == 1 and "已有台账" in out and "--reset" in out


def test_R18_status_line_is_taken_from_the_header(sk, repo, tmp_path):
    """状态行以 H1 下第一个非空行为准；它不是状态行时在第一个二级标题之前找，那里出现过 Draft 就按 Draft。"""
    def status_of(doc_text):
        r = tmp_path / f"d{abs(hash(doc_text)) % 10000}"
        r.mkdir()
        write(r, DOC, doc_text)
        code, _ = sk("init", "--design", DOC, cwd=r)
        return code, (state(r)["design"]["status"] if code == 0 else "拒")
    assert status_of("# 设计\n\n## 变更记录\n\n- 旧版：状态: Draft\n") == (0, "未标注")
    assert status_of("# 设计\n\n状态: Confirmed\n\n## 备注\n\n上一版 状态: Draft\n") == (0, "Confirmed")
    assert status_of("# 设计\n\n状态: Draft\n\n状态: Confirmed\n\n## 正文\n") == (1, "拒")   # 头部区出现过 Draft：按 Draft，宁可多拦
    assert status_of("# 设计\n\n> 旧：状态: Draft\n\n状态: Confirmed\n\n## 正文\n") == (0, "Confirmed")   # 引文里顺带一提的不算状态行
    assert status_of("# 设计\n\n状态: Confirmed\n\n## 正文\n") == (0, "Confirmed")


def test_R19_template_ref_with_wildcards_is_rejected(sk, repo):
    design_doc(repo)
    sk("init", "--design", DOC, cwd=repo)
    write(repo, "knowledge/template/roles/mod-a/service.java.tmpl", "// t")
    plan_file = repo / ".agent/code-skeleton-generator/plan.json"
    for ref in ("mod-a::servic?", "mod-a::cont*", "mod-a::[ab]"):
        plan_file.write_text(json.dumps({"entries": [entry("src/main/java/x/A.java", role="service", template=ref)]}), encoding="utf-8")
        code, out = sk("plan", "--batch", str(plan_file), cwd=repo)
        assert code == 2 and "通配符" in out, ref


@needs_checkstyle
def test_R20_R21_parse_evidence_is_kept_and_only_the_broken_file_is_flagged(repo):
    """坏文件的异常留在自己的日志里；路径是别的计划文件路径后缀的健康文件不被误标。"""
    write(repo, "java/Foo.java", "class Foo {\n    public void f(int a, int b, int c, int d, int e, int f) {}\n}\n")
    write(repo, "src/main/java/Foo.java", "class Foo {\n  void f( { \n")
    gen = skm.work_dir(repo) / "gen"
    g = skm.rules_gate(repo, RULES, "impl", ["java/Foo.java", "src/main/java/Foo.java"])
    assert g.status == FAIL
    assert [(i.file, i.rule) for i in g.items] == [("src/main/java/Foo.java", "PARSE"), ("java/Foo.java", "SRP-4")]
    logs = sorted(p.name for p in gen.glob("checkstyle*.log"))
    assert any("Foo.java" in (gen / n).read_text(encoding="utf-8") and "Caused by" in (gen / n).read_text(encoding="utf-8")
               for n in logs), logs
    assert any(re.search(r"gen[/\\]checkstyle[^ ]*\.log", i.msg) for i in g.items if i.rule == "PARSE")


@needs_eslint
def test_R22_rules_dedupes_repeated_paths(sk, repo):
    write(repo, "package.json", "{}")
    write(repo, "src/a.ts", "/** 拉列表。 */\nexport function load() {\n  // TODO 拉列表\n  throw new Error('TODO')\n}\n")
    code, out = sk("rules", "--profile", "skeleton", "--files", "src/a.ts", "src/a.ts", cwd=repo)
    assert code == 0 and "有文件没被" not in out, out


def test_R23_R24_kotlin_files_are_reported_and_enforcer_is_skipped(repo):
    write(repo, "pom.xml", POM)
    write(repo, "mod-a/pom.xml", POM)
    write(repo, "mod-a/src/main/java/A.java", "class A {}\n")
    log = _fake_mvnw(repo, pom=False)
    g = skm.compile_gate(repo, RULES, ["mod-a/src/main/java/A.java", "mod-a/src/main/kotlin/B.kt"], None, 30)
    assert g.status == SKIPPED and "B.kt" in g.note and "Kotlin" in g.note
    args = log.read_text().split()
    assert "-Denforcer.skip=true" in args
    g = skm.compile_gate(repo, RULES, ["mod-a/src/main/kotlin/B.kt"], None, 30)
    assert g.status == SKIPPED and "Kotlin" in g.note


@needs_arch
def test_R25_two_plan_files_declaring_the_same_class_fail_the_arch_gate(repo):
    a, b = "src/mod-a/java/com/x/Thing.java", "src/mod-b/java/com/x/Thing.java"
    write(repo, a, "package com.x;\n\n/** a。 */\npublic class Thing {\n}\n")
    write(repo, b, "package com.x;\n\n/** b。 */\npublic class Thing {\n}\n")
    (repo / "target/classes").mkdir(parents=True)
    for rel in (a, b):                                  # 同名类分别编进同一个输出目录
        subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "target/classes"), str(repo / rel)], check=True)
    g = skm.arch_gate(repo, RULES, "impl", [a, b], "target/classes")
    assert g.status == FAIL and "com.x.Thing" in g.note and "mod-a" in g.note and "mod-b" in g.note


def test_R26_todos_of_modified_files_only_count_new_lines(sk, repo, tmp_path):
    """改既有文件时，它里面历史遗留的 TODO 不算这次骨架的交接单。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    router = write(repo, "src/router/index.ts", "// TODO pre-existing work\nexport const routes = []\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)
    boot(sk, repo, [*PLAN, entry("src/router/index.ts", action="modify", role="router", reason="登记一条路由")])
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    router.write_text("// TODO pre-existing work\nexport const routes = []\n// TODO 这次新加的路由还没接\n", encoding="utf-8")
    code, out = sk("check", "--waive", "rules,compile,arch", "--because", "测试", cwd=repo, env=_stripped(tmp_path))
    assert code == 0, out
    todos = (skm.work_dir(repo) / "todos.md").read_text(encoding="utf-8")
    assert "pre-existing" not in todos and "这次新加的路由还没接" in todos and "TODO 3 条" in out


def test_R27_inline_todos_are_collected(repo):
    write(repo, "A.java", "class A {\n    public Long f() {\n        throw new UnsupportedOperationException(\"TODO\"); // TODO 校验 → 落库 → 返回 id\n    }\n}\n")
    todos = skm.collect_todos(repo, [{"path": "A.java", "action": "create"}])
    assert todos == [("A.java", 3, "TODO 校验 → 落库 → 返回 id")]


def test_R28_done_is_recorded_only_after_todos_md_is_written(sk, repo, tmp_path, monkeypatch):
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    real = skm._atomic_write_text

    def flaky(path, text):
        if Path(path).name == "todos.md":
            raise OSError(28, "No space left on device")
        return real(path, text)
    monkeypatch.setattr(skm, "_atomic_write_text", flaky)
    args = skm.build_parser().parse_args(["check", "--waive", "rules,compile,arch", "--because", "测试"])
    with pytest.raises(OSError):
        skm.cmd_check(args, repo)
    assert state(repo)["phase"] == "approved"            # 清单没写出来，就不能算交付


def test_R29_rules_on_a_wrong_repo_creates_nothing(sk, tmp_path):
    code, out = sk("rules", "--files", "a.java", "--repo", str(tmp_path / "typo"), cwd=tmp_path)
    assert code == 2 and not (tmp_path / "typo").exists()
