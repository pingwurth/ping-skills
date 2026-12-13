"""四道关卡：形态、规矩（Checkstyle / ESLint）、编译（假 mvn / tsc）、架构（ArchUnit），以及 check 的流转。

不依赖工具的用例在进程内直接调 sk.py 的函数；依赖真工具的在工具缺失时 skip，不假过。
"""
from __future__ import annotations

import json
import os
import re
import subprocess

import pytest

import sk as skm
from conftest import (
    BASE, PLAN, POM, RULES, SKELETON, STUB_ANNOTATIONS,
    bad_java, boot, entry, fake_tool, good_java, maven_skeleton_repo, state, write,
    needs_arch, needs_checkstyle, needs_eslint, needs_mvn,
)

PASS, FAIL, SKIPPED, ERROR = skm.PASS, skm.FAIL, skm.SKIPPED, skm.ERROR


def _files(*rels):
    return [{"path": r, "action": "create"} for r in rels]


def _msgs(g):
    return "\n".join(i.msg for i in g.items)


# ==================== 关卡 1：形态 ====================


def test_shape_gate_flags_residue_and_mismatches(repo):
    write(repo, "src/main/java/com/x/Bad.java",
          "// ============ 知识库·代码模板（自动生成，勿手改） ============\n"
          "package com.y;\npublic class Bad {\n    private $TYPE$ a;\n}\n")
    g = skm.shape_gate(repo, _files("src/main/java/com/x/Bad.java"))
    assert (g.status, g.note) == (FAIL, "3 条")
    assert "残留模板占位符 $TYPE$" in _msgs(g)
    assert "package com.y 与所在目录不符" in _msgs(g)
    assert "模板的文件头说明" in _msgs(g)


def test_shape_gate_type_name_and_file_state(repo):
    write(repo, "src/main/java/com/x/Wrong.java", "package com.x;\npublic class Right {}\n")
    write(repo, "src/main/java/com/x/Empty.java", "\n\n")
    g = skm.shape_gate(repo, _files("src/main/java/com/x/Wrong.java", "src/main/java/com/x/Empty.java",
                                    "src/main/java/com/x/Missing.java"))
    assert g.status == FAIL
    assert "public 类型名 Right 与文件名 Wrong.java 不符" in _msgs(g)
    assert "文件是空的" in _msgs(g) and "文件不存在" in _msgs(g)


def test_shape_gate_passes_clean_skeleton_and_ignores_ordinary_dollar(repo):
    """正常代码里的 $ 不误报：只认模板的那八个占位符（Java 标识符本身可以带 $）。"""
    maven_skeleton_repo(repo)
    write(repo, f"{BASE}/util/Dollar.java",
          "package com.demo.export.util;\n\n/** 工具。 */\npublic class Dollar {\n    private int a$b = 1;\n}\n")
    g = skm.shape_gate(repo, _files(*SKELETON, f"{BASE}/util/Dollar.java"))
    assert g.status == PASS and g.items == []


def test_shape_gate_vue_needs_a_script_block(repo):
    write(repo, "src/views/a/index.vue", "<template><div /></template>\n")
    assert ".vue 文件里没有 <script> 块" in _msgs(skm.shape_gate(repo, _files("src/views/a/index.vue")))
    write(repo, "src/views/a/index.vue", '<template><div /></template>\n<script setup lang="ts">\n</script>\n')
    assert skm.shape_gate(repo, _files("src/views/a/index.vue")).status == PASS


# ==================== 关卡 2：规矩 ====================

CHECKSTYLE_IMPL_IDS = {"SRP-1", "SRP-2", "SRP-3", "SRP-4", "SRP-5", "SRP-6", "SRP-7",
                       "OCP-1", "BASE-1", "BASE-2", "BASE-3", "BASE-4"}


@needs_checkstyle
def test_checkstyle_good_passes_and_bad_hits_every_rule(sk, repo):
    write(repo, "Good.java", good_java())
    write(repo, "Bad.java", bad_java())
    for profile in ("impl", "skeleton"):
        code, out = sk("rules", "--profile", profile, "--files", "Good.java", cwd=repo)
        assert code == 0 and "Checkstyle PASS（0 条）" in out, out
    code, out = sk("rules", "--profile", "impl", "--files", "Bad.java", cwd=repo)
    assert code == 1
    assert set(re.findall(r"\[([A-Z]+-\d)\]", out)) == CHECKSTYLE_IMPL_IDS
    code, out = sk("rules", "--profile", "skeleton", "--files", "Bad.java", cwd=repo)
    ids = set(re.findall(r"\[([A-Z]+-\d)\]", out))
    assert code == 1 and "SKEL-1" in ids and "SKEL-2" in ids
    assert not (ids & {"SRP-1", "SRP-2", "SRP-3", "OCP-1", "BASE-2"})      # 实现期的规矩不在骨架期
    hard, soft = out.split("提醒（不计失败）")                              # SKEL-2 与骨架期未使用的 import 只提醒
    assert "[SKEL-2]" in soft and "[BASE-3]" in soft and "[BASE-3]" not in hard


@needs_checkstyle
def test_override_changes_threshold(sk, repo, tmp_path):
    write(repo, "A.java", "class A {\n    public void f(int a, int b, int c, int d) {}\n}\n")   # 4 个参数
    code, out = sk("rules", "--files", "A.java", cwd=repo)
    assert "[SRP-4]" not in out                                           # 默认 ≤ 5
    strict = write(tmp_path, "strict.json", json.dumps({"rules": {"SRP-4": {"max": 3}}}))
    code, out = sk("rules", "--files", "A.java", "--rules", str(strict), cwd=repo)
    assert code == 1
    assert "[SRP-4] More than 3 parameters (found 4)." in out


@needs_eslint
def test_eslint_profiles_and_rule_mapping(sk, repo):
    good_ts = ("import request from '@/config/axios'\n\n/** 创建导出任务。 */\n"
               "export function createExportTask(orderId: string): Promise<string> {\n"
               "  // TODO 校验订单 → 提交 → 返回 taskId\n  throw new Error('TODO')\n}\n")
    bad_ts = ("import axios from 'axios'\n\nexport function fine(a: string, b: string, c: string, d: string, e: string, f: string) {\n"
              "  return a\n}\n\nconst Snake_case = 1\n\nexport function busy() {\n"
              "  const x = 1\n  const y = 2\n  return x + y\n}\n")
    bad_vue = ('<template><div /></template>\n<script setup lang="ts">\nimport axios from "axios"\n'
               "function load() {\n  axios.get('/x')\n}\n</script>\n")
    broken_vue = '<template><div /></template>\n<script setup lang="ts">\nfunction f( { a, b\n</script>\n'
    write(repo, "src/api/export/index.ts", good_ts)
    write(repo, "src/api/export/bad.ts", bad_ts)
    write(repo, "src/views/export/index.vue", bad_vue)
    write(repo, "src/views/export/broken.vue", broken_vue)
    code, out = sk("rules", "--profile", "skeleton", "--files", "src/api/export/index.ts", cwd=repo)
    assert code == 0 and "提醒（不计失败）" in out and "[BASE-3] 'request'" in out   # 骨架期的桩用不到 import：只提醒
    code, out = sk("rules", "--profile", "skeleton", "--files", "src/api/export/bad.ts",
                   "src/views/export/index.vue", cwd=repo)
    ids = set(re.findall(r"\[([A-Z]+-\d)\]", out))
    assert code == 1 and {"SRP-4", "SKEL-1", "BASE-1", "DIP-1"} <= ids
    assert "src/views/export/index.vue:3 [DIP-1]" in out and "[SKEL-2]" in out
    code, out = sk("rules", "--profile", "impl", "--files", "src/api/export/bad.ts", cwd=repo)
    assert code == 1 and "bad.ts:1 [BASE-3] 'axios'" in out and "SKEL" not in out   # 实现期未使用的 import 是硬错
    code, out = sk("rules", "--files", "src/views/export/broken.vue", cwd=repo)
    assert code == 1 and "[PARSE] Parsing error" in out


def test_checkstyle_gap_reports_old_jdk(repo, monkeypatch):
    """JDK 太旧时规矩关卡 SKIPPED 并说明原因，而不是跑起来炸一堆栈。"""
    assert skm._parse_java_version('openjdk version "21.0.2" 2024-01-16') == 21
    assert skm._parse_java_version('java version "1.8.0_392"') == 8
    assert skm._parse_java_version('openjdk version "17-ea"') == 17
    assert skm._parse_java_version("别的东西") is None
    monkeypatch.setattr(skm, "_java_major", lambda: 17)
    g = skm.rules_gate(repo, RULES, "impl", ["A.java"])
    assert g.status == SKIPPED and "JDK 17 太旧：Checkstyle 13.7.0 要 JDK 21 及以上" in g.note
    assert {name: status for name, status, _ in skm.tools_report(RULES)}["checkstyle"] == "缺"


def test_rules_gate_lists_unchecked_extensions(sk, repo):
    write(repo, "a.kt", "class A\n")
    write(repo, "schema.sql", "select 1;\n")
    code, out = sk("rules", "--files", "a.kt", "schema.sql", cwd=repo)
    assert code == 1 and "1 个 Kotlin 文件没查" in out and "非代码文件不做规矩检查：schema.sql" in out


# ==================== 关卡 3：编译 ====================

CTRL = f"{BASE}/controller/ExportController.java"


def _fake_mvnw(repo, canned="", rc=0, sleep=0):
    """仓库根放一个假 mvnw：把收到的参数记下来，再吐给定的输出与退出码。"""
    log = repo / "mvn-args.txt"
    body = [f'echo "$@" > "{log}"']
    if canned:
        body.append("cat <<'CANNED'\n" + canned + "\nCANNED")
    if sleep:
        body.append(f"sleep {sleep}")
    body.append(f"exit {rc}")
    (repo / "pom.xml").write_text(POM, encoding="utf-8")
    p = fake_tool(repo, "mvnw", "\n".join(body))
    p.rename(repo / "mvnw")
    return log


def test_compile_gate_maven_pass_and_root_scope(repo):
    log = _fake_mvnw(repo)
    g = skm.compile_gate(repo, RULES, [CTRL], None, 60)
    assert (g.status, g.items) == (PASS, []) and "mvn compile 通过" in g.note
    args = log.read_text().split()
    assert args.count("compile") == 1 and "-q" in args and "-B" in args
    assert "-pl" not in args and "-am" not in args            # 文件就在根模块：不加 -pl / -am


def test_compile_gate_maven_nested_module_gets_pl_and_am(repo):
    """根 pom 逐层列到的嵌套模块：从仓库根 -pl <模块> -am（根 pom 由 _fake_mvnw 放）。"""
    rel = "mod-a/api/src/main/java/com/Foo.java"
    write(repo, "mod-a/pom.xml", POM.replace("<properties>", "<modules><module>api</module></modules><properties>"))
    write(repo, "mod-a/api/pom.xml", POM)
    log = _fake_mvnw(repo, rc=0)                                         # 它会放一个空的根 pom，再改成列了 mod-a 的
    (repo / "pom.xml").write_text(POM.replace("<properties>", "<modules><module>mod-a</module></modules><properties>"),
                                  encoding="utf-8")
    assert skm.compile_gate(repo, RULES, [rel], None, 60).status == PASS
    args = log.read_text().split()
    assert args[args.index("-pl") + 1] == "mod-a/api" and "-am" in args


def test_compile_gate_maven_errors_in_plan_files_fail_with_dedupe(repo):
    f = repo / CTRL
    other = repo / "src/main/java/other/Bar.java"
    log = _fake_mvnw(repo, rc=1, canned=(
        f"[ERROR] {f}:[3,5] 找不到符号\n[ERROR] {other}:[9,1] 别的错\n[ERROR] {f}:[3,5] 找不到符号\n"))
    g = skm.compile_gate(repo, RULES, [CTRL], None, 60)
    assert g.status == FAIL                                              # 本次文件的错是骨架的问题：FAIL，不是环境问题
    assert [(i.file, i.line, i.msg) for i in g.items] == [(CTRL, 3, "找不到符号")]   # 同一条错误 Maven 会打印两遍
    assert "另有 1 条编译错误不在本次文件里" in g.note and "compile-0.log" in g.note
    assert log.exists()
    # 错全在别的文件里：骨架没被证明可编译，但这不是骨架的错 → ERROR（放行得了）
    only_other = skm.compile_gate(repo, RULES, [f"{BASE}/service/ExportService.java"], None, 60)
    assert only_other.status == ERROR and only_other.items == [] and "另有 2 条" in only_other.note


@pytest.mark.parametrize("canned, needle", [
    ("[ERROR] Failed to execute goal: Could not resolve dependencies: offline mode", "依赖拉不下来"),
    ("[ERROR] Non-resolvable import POM: Could not transfer artifact", "依赖拉不下来"),
    ("[ERROR] Failed to execute goal ...Something else went wrong", "退出码 1"),
])
def test_compile_gate_maven_env_errors(repo, canned, needle):
    _fake_mvnw(repo, rc=1, canned=canned)
    g = skm.compile_gate(repo, RULES, [CTRL], None, 60)
    assert g.status == ERROR and needle in g.note and g.items == []


def test_compile_gate_timeout_and_missing_tool(repo, monkeypatch):
    _fake_mvnw(repo, rc=0, sleep=3)
    g = skm.compile_gate(repo, RULES, [CTRL], None, 1)
    assert g.status == ERROR and "超过 1 秒" in g.note
    monkeypatch.setattr(skm, "_mvn_tool", lambda r: None)
    (repo / "mvnw").unlink()
    g = skm.compile_gate(repo, RULES, [CTRL], None, 60)
    assert g.status == SKIPPED and "没找到 mvn" in g.note


def test_compile_gate_custom_command(repo):
    assert skm.compile_gate(repo, RULES, [CTRL], "true", 30).status == PASS
    g = skm.compile_gate(repo, RULES, [CTRL], "echo boom; false", 30)
    assert g.status == ERROR and "boom" in g.note


def test_compile_gate_tsc_counts_only_plan_files(monkeypatch, repo):
    write(repo, "package.json", "{}")
    write(repo, "tsconfig.json", "{}")
    write(repo, "node_modules/typescript/bin/tsc", "#!/usr/bin/env node\n")   # typescript 的 bin 没有扩展名
    fake = fake_tool(repo, "node", "cat <<'CANNED'\nsrc/a.ts(3,5): error TS2322: 类型不对\n"
                                "src/old.ts(1,1): error TS1000: 既有错误\nCANNED\nexit 2\n")
    monkeypatch.setenv("PATH", str(fake.parent) + os.pathsep + os.environ.get("PATH", ""))
    g = skm.compile_gate(repo, RULES, ["src/a.ts"], None, 60)
    assert g.status == FAIL and (g.items[0].file, g.items[0].line, g.items[0].msg) == ("src/a.ts", 3, "TS2322: 类型不对")
    g = skm.compile_gate(repo, RULES, ["src/new.ts"], None, 60)
    assert g.status == PASS and "既有代码有 2 条类型错误，不在本次文件里，不计" in g.note


def test_compile_gate_skips_when_no_type_checker(repo):
    """Vue 2 项目：没有 vue-tsc / tsc，编译关卡 SKIPPED，并说明 .vue 只过了语法解析。"""
    write(repo, "package.json", json.dumps({"dependencies": {"vue": "2"}}))
    g = skm.compile_gate(repo, RULES, ["src/views/a.vue"], None, 60)
    assert g.status == SKIPPED and "自定义编译命令" in g.note


# ==================== 关卡 4：架构（ArchUnit） ====================

DEMO = "src/main/java/com/demo"
# 样本用的桩注解在 conftest 的 STUB_ANNOTATIONS 里：ArchUnit 按全限定名认注解，不需要真依赖
ARCH_SOURCES = {
    f"{DEMO}/service/OrderService.java":
        "package com.demo.service; public interface OrderService { Long create(String x); }",
    f"{DEMO}/dal/mysql/OrderMapper.java":
        "package com.demo.dal.mysql; public interface OrderMapper {}",
    f"{DEMO}/dal/dataobject/OrderDO.java":
        "package com.demo.dal.dataobject; public class OrderDO {}",
    f"{DEMO}/controller/OrderController.java": """package com.demo.controller;
import org.springframework.web.bind.annotation.RestController;
import com.demo.dal.mysql.OrderMapper;
import com.demo.service.OrderService;
@RestController
public class OrderController {
    private OrderService orderService;
    private OrderMapper orderMapper;
    private com.demo.dal.dataobject.OrderDO cache;
    public Long create(String x) { return orderService.create(x); }
}
""",
    f"{DEMO}/controller/ReportController.java": """package com.demo.controller;
import org.springframework.web.bind.annotation.RestController;
import com.demo.service.impl.OrderServiceImpl;
@RestController
public class ReportController {
    private OrderServiceImpl orderService;
    public Long create(String x) { return orderService.create(x); }
}
""",
    f"{DEMO}/service/impl/OrderServiceImpl.java": """package com.demo.service.impl;
import org.springframework.stereotype.Service;
import com.demo.service.OrderService;
@Service
public class OrderServiceImpl implements OrderService {
    private OrderServiceImpl self;
    public Long create(String x) { return 1L; }
}
""",
    f"{DEMO}/service/impl/PlainService.java": """package com.demo.service.impl;
import org.springframework.stereotype.Service;
import com.demo.controller.ReportController;
@Service
public class PlainService {
    private ReportController controller;
    public void run() { controller.create("x"); System.out.println("x"); }
}
""",
    f"{DEMO}/controller/GoodController.java": """package com.demo.controller;
import org.springframework.web.bind.annotation.RestController;
import com.demo.service.OrderService;
@RestController
public class GoodController {
    private final OrderService orderService;
    public GoodController(OrderService orderService) { this.orderService = orderService; }
    public Long create(String x) { return orderService.create(x); }
}
""",
}


def _compile(repo, sources):
    for rel, code in {**STUB_ANNOTATIONS, **sources}.items():
        write(repo, rel, code)
    stubs = sorted(str(p) for p in (repo / "src/main/java/org").rglob("*.java"))
    rest = sorted(str(p) for p in (repo / DEMO).rglob("*.java"))
    subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(repo / "stub-classes"), *stubs], check=True)
    (repo / "target/classes").mkdir(parents=True, exist_ok=True)
    subprocess.run(["javac", "-encoding", "UTF-8", "-cp", str(repo / "stub-classes"), "-d", str(repo / "target/classes"), *rest],
                   check=True)


@needs_arch
def test_arch_gate_catches_layering_and_interface_violations(repo):
    _compile(repo, ARCH_SOURCES)
    files = list(ARCH_SOURCES)
    g = skm.arch_gate(repo, RULES, "impl", files)
    assert g.status == FAIL
    assert {i.rule for i in g.items} == {"DIP-1", "DIP-2", "SRP-8", "BASE-5"}
    dip1 = [i for i in g.items if i.rule == "DIP-1"]
    assert any(i.file == f"{DEMO}/controller/OrderController.java" and "com.demo.dal.dataobject.OrderDO" in i.msg for i in dip1)  # 全限定名写的依赖也查得出
    assert any(i.file == f"{DEMO}/service/impl/PlainService.java" and i.line == 7 for i in dip1)                            # 其他类不依赖 controller
    assert any(i.rule == "DIP-2" and "ReportController" in i.msg and "OrderServiceImpl" in i.msg for i in g.items)          # 依赖了具体实现类
    assert not any("self" in i.msg for i in g.items)                                                                      # 自身代理不算
    assert any(i.rule == "BASE-5" and "System.out" in i.msg for i in g.items)


@needs_arch
def test_arch_gate_passes_clean_and_skips_single_package_cycle_rule(repo, monkeypatch):
    good = [k for k in ARCH_SOURCES if k.endswith("GoodController.java")]
    _compile(repo, ARCH_SOURCES)                                   # 全部编译，只把好的那个类划进检查范围
    g = skm.arch_gate(repo, RULES, "impl", good)
    assert g.status == PASS and "SRP-8 不涉及" in g.note
    only = skm.arch_gate(repo, RULES, "impl", [f"{DEMO}/controller/OrderController.java"])   # 只看一个类时它照样违规
    assert only.status == FAIL and {i.rule for i in only.items} == {"DIP-1"}
    # --classes 给相对路径时按仓库根解析，不看进程的 cwd；BASE-5 开着且没人用 System.out 也算过（零匹配不报错）
    monkeypatch.chdir(repo.parent)
    assert skm.arch_gate(repo, RULES, "impl", good, "target/classes").status == PASS


@needs_arch
def test_field_injection_rule_is_opt_in(repo):
    wired = {**ARCH_SOURCES, f"{DEMO}/service/WiredService.java": """package com.demo.service;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
@Service
public class WiredService {
    @Autowired
    private OrderService orderService;
}
"""}
    _compile(repo, wired)
    files = list(wired)
    assert all(i.rule != "DIP-3" for i in skm.arch_gate(repo, RULES, "impl", files).items)
    on = {**RULES, "rules": [{**r, "enabled": True} if r["id"] == "DIP-3" else r for r in RULES["rules"]]}
    g = skm.arch_gate(repo, on, "impl", files)
    assert any(i.rule == "DIP-3" and i.file == f"{DEMO}/service/WiredService.java" for i in g.items)
    clean = skm.arch_gate(repo, on, "impl", [f"{DEMO}/controller/GoodController.java"])   # 没人字段注入：不能因为零匹配报错
    assert clean.status == PASS and "DIP-3" in clean.note
    missing = skm.arch_gate(repo, on, "impl", [f"{DEMO}/controller/NopeController.java"], "target/classes")
    assert missing.status == ERROR and "一个都不在编译产物里" in missing.note


def test_arch_gate_needs_jars_and_compiled_classes(repo, monkeypatch):
    files = [f"{DEMO}/controller/GoodController.java"]
    write(repo, files[0], ARCH_SOURCES[files[0]])
    monkeypatch.setattr(skm, "find_archunit", lambda rules: None)
    g = skm.arch_gate(repo, RULES, "impl", files)
    assert g.status == SKIPPED and "sk.py tools --install" in g.note
    monkeypatch.setattr(skm, "find_archunit", lambda rules: (repo / "a.jar", repo / "b.jar"))
    monkeypatch.setattr(skm.shutil, "which", lambda name: "/usr/bin/java")
    g = skm.arch_gate(repo, RULES, "impl", files)
    assert g.status == ERROR and "还没有编译产物" in g.note
    assert skm.arch_gate(repo, RULES, "impl", ["src/a.kt"]).note == "计划内没有 Java / TS 文件，不涉及"


def test_ts_arch_gate_catches_deep_module_and_cycles(repo):
    """TS / Vue 架构关卡：SRP-8 计划内循环依赖（默认开，跳过 type-only）；DIP-4 深度模块边界（默认关，打开才查）。"""
    write(repo, "package.json", '{"name": "demo"}\n')
    write(repo, "src/packages/auth/index.ts", 'export { login } from "./lib/core";\nexport type { Token } from "./lib/types";\n')
    write(repo, "src/packages/auth/lib/core.ts", 'import { helper } from "./helper";\nexport function login() { return helper(); }\n')
    write(repo, "src/packages/auth/lib/helper.ts", 'export function helper() { return "ok"; }\n')
    write(repo, "src/packages/auth/lib/types.ts", 'export interface Token { id: string; }\n')
    write(repo, "src/packages/auth/tests/fixture.ts", 'export const fx = 1;\n')
    # 合法：外部走入口、包内互调、测试走入口和自己的 fixture
    write(repo, "src/app.ts", 'import { login } from "./packages/auth";\nexport const x = login();\n')
    write(repo, "src/packages/auth/tests/auth.test.ts", 'import { login } from "../index";\nimport { fx } from "./fixture";\nexport const t = [login, fx];\n')
    clean = [
        "src/app.ts",
        "src/packages/auth/index.ts",
        "src/packages/auth/lib/core.ts",
        "src/packages/auth/lib/helper.ts",
        "src/packages/auth/tests/auth.test.ts",
    ]
    dip4_on = {**RULES, "rules": [{**r, "enabled": True} if r["id"] == "DIP-4" else r for r in RULES["rules"]]}
    g_ok = skm.arch_gate(repo, dip4_on, "impl", clean)
    assert g_ok.status == PASS and not g_ok.items

    # 违规 1：外部文件穿透导入子目录实现（含 Vue <script> 与 import type）
    write(repo, "src/views/Login.vue", '<template><div/></template>\n<script setup lang="ts">\nimport type { Token } from "@/packages/auth/lib/types";\nimport { helper } from "../packages/auth/lib/helper";\n</script>\n')
    # 违规 2：测试直接导入自己包内的 lib/
    write(repo, "src/packages/auth/tests/bad.test.ts", 'import { helper } from "../lib/helper";\nexport const b = helper;\n')
    # DIP-4 默认关：普通 monorepo（packages/foo/src/...）不会误报
    assert skm.arch_gate(repo, RULES, "impl", ["src/views/Login.vue", "src/packages/auth/tests/bad.test.ts"]).status == PASS
    # DIP-4 打开后精准拦截
    g_dip = skm.arch_gate(repo, dip4_on, "impl", ["src/views/Login.vue", "src/packages/auth/tests/bad.test.ts"])
    assert g_dip.status == FAIL
    assert all(i.rule == "DIP-4" for i in g_dip.items)
    assert any(i.file == "src/views/Login.vue" and i.line == 3 for i in g_dip.items)
    assert any(i.file == "src/views/Login.vue" and i.line == 4 for i in g_dip.items)
    assert any(i.file == "src/packages/auth/tests/bad.test.ts" and i.line == 1 for i in g_dip.items)

    # 违规 3：计划内文件运行时循环依赖（SRP-8）；仅 import type 或行内 { type B } 互引不误报
    write(repo, "src/cycle/a.ts", 'import { b } from "./b";\nexport const a = () => b;\n')
    write(repo, "src/cycle/b.ts", 'import { a } from "./a";\nexport const b = () => a;\n')
    g_cyc = skm.arch_gate(repo, RULES, "impl", ["src/cycle/a.ts", "src/cycle/b.ts"])
    assert g_cyc.status == FAIL and any(i.rule == "SRP-8" for i in g_cyc.items)
    # 计划只含 a.ts（b.ts 是计划外存量文件）：不把存量环算到计划头上
    assert skm.arch_gate(repo, RULES, "impl", ["src/cycle/a.ts"]).status == PASS

    write(repo, "src/typecyc/a.ts", 'import type { B } from "./b";\nexport interface A { b?: B }\n')
    write(repo, "src/typecyc/b.ts", 'import { type A } from "./a";\nexport interface B { a?: A }\n')
    g_tcyc = skm.arch_gate(repo, RULES, "impl", ["src/typecyc/a.ts", "src/typecyc/b.ts"])
    assert g_tcyc.status == PASS and not g_tcyc.items


# ==================== check 的流转 ====================

def _no_tools(tmp_path):
    """java / mvn / node 都找不到的环境（缓存也空）：工具类关卡一律 SKIPPED。留一个 git 给摘要算删除行数。"""
    bin_dir = tmp_path / "empty-bin"
    bin_dir.mkdir(exist_ok=True)
    if (git := skm.shutil.which("git")):
        (bin_dir / "git").symlink_to(git)
    return {"SK_HOME": str(tmp_path / "cache"), "PATH": str(bin_dir)}


def test_check_stops_at_first_failure_and_waiver_finishes(sk, repo, tmp_path):
    boot(sk, repo, PLAN)
    env = _no_tools(tmp_path)
    code, out = sk("check", cwd=repo, env=env)                         # 骨架还没写：形态就挂，后面的关卡不跑
    assert code == 1 and "形态    FAIL" in out and "文件不存在" in out
    assert out.count("未跑") == 3 and "第 1/8 轮" in out
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    write(repo, CTRL, SKELETON[CTRL].replace("private final ExportService exportService;", "private final $TYPE$ exportService;"))
    code, out = sk("check", cwd=repo, env=env)
    assert code == 1 and "残留模板占位符 $TYPE$" in out and out.count("未跑") == 3
    write(repo, CTRL, SKELETON[CTRL])
    code, out = sk("check", cwd=repo, env=env)                         # 没工具：三道关卡 SKIPPED，不算过
    assert code == 1 and state(repo)["phase"] == "approved"
    assert len(re.findall(r"(?m)^\S+\s+SKIPPED", out)) == 3 and "sk.py tools --install" in out
    code, out = sk("check", "--waive", "rules,compile,arch", cwd=repo, env=env)
    assert code == 2 and "--because" in out
    code, out = sk("check", "--waive", "nonsense", "--because", "x", cwd=repo, env=env)
    assert code == 2 and "只认" in out
    code, out = sk("check", "--waive", "rules,compile,arch", "--because", "内网装不了，用户同意跳过", cwd=repo, env=env)
    assert code == 0, out
    assert len(re.findall(r"(?m)^\S+\s+WAIVED", out)) == 3 and "交付摘要" in out and "TODO 2 条" in out
    st = state(repo)
    assert st["phase"] == "done" and set(st["waived"]) == {"rules", "compile", "arch"}
    todos = (skm.work_dir(repo) / "todos.md").read_text(encoding="utf-8")
    assert "ExportServiceImpl.java:14` TODO 校验订单存在" in todos and "ExportController.java:20` TODO" in todos


def test_check_round_cap_and_reset(sk, repo, tmp_path):
    boot(sk, repo, PLAN)
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    env = _no_tools(tmp_path)
    for _ in range(skm.MAX_ROUNDS):
        assert sk("check", cwd=repo, env=env)[0] == 1
    code, out = sk("check", cwd=repo, env=env)
    assert code == 1 and f"已经修了 {skm.MAX_ROUNDS} 轮还没过" in out and state(repo)["check_rounds"] == skm.MAX_ROUNDS
    code, out = sk("check", "--reset-rounds", cwd=repo, env=env)
    assert code == 1 and "第 1/8 轮" in out


def test_summary_reports_deleted_lines_of_modified_files(sk, repo, tmp_path):
    """OCP-2 只做加法：改既有文件要登记理由，摘要里报删了多少行。"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    router = write(repo, "src/router/index.ts", "export const routes = [\n  { path: '/a' },\n  { path: '/b' },\n  { path: '/c' },\n]\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True)
    boot(sk, repo, [*PLAN, entry("src/router/index.ts", action="modify", role="router", reason="登记一条路由")])
    for rel, code_ in SKELETON.items():
        write(repo, rel, code_)
    router.write_text("export const routes = [\n  { path: '/a' },\n]\n", encoding="utf-8")     # 顺手删了两行
    code, out = sk("check", "--waive", "rules,compile,arch", "--because", "测试", cwd=repo, env=_no_tools(tmp_path))
    assert code == 0 and "删了 2 行——只该做登记式修改" in out and "（登记一条路由" in out


def test_corrupted_state_is_reported_not_overwritten(sk, repo):
    skm.state_path(repo).parent.mkdir(parents=True)
    skm.state_path(repo).write_text("{broken", encoding="utf-8")
    code, out = sk("status", cwd=repo)
    assert code == 2 and "台账 state.json读不了" in out
    assert skm.state_path(repo).read_text(encoding="utf-8") == "{broken"


@needs_mvn
def test_full_flow_on_a_real_maven_project(sk, repo):
    """真 mvn compile + 真 ArchUnit：从 init 走到 done，中途靠架构关卡抓住「controller 依赖具体实现类」。"""
    maven_skeleton_repo(repo, {})            # 先只放 pom 和桩注解，骨架文件要等计划批准后再写
    boot(sk, repo, PLAN)
    bad = SKELETON[CTRL].replace("import com.demo.export.service.ExportService;",
                                 "import com.demo.export.service.impl.ExportServiceImpl;").replace(
        "ExportService exportService", "ExportServiceImpl exportService")
    for rel, code_ in SKELETON.items():
        write(repo, rel, bad if rel == CTRL else code_)
    code, out = sk("check", "--timeout", "300", cwd=repo)
    assert code == 1 and "编译    PASS" in out and "架构    FAIL" in out
    assert any(f"{CTRL}:0 [DIP-2]" in line and "ExportServiceImpl" in line for line in out.splitlines())
    write(repo, CTRL, SKELETON[CTRL])
    code, out = sk("check", "--timeout", "300", cwd=repo)
    assert code == 0, out
    assert "架构    PASS" in out and "手写 3 个" in out and state(repo)["phase"] == "done"
    code, out = sk("rules", "--files", f"{BASE}/service/impl/ExportServiceImpl.java", "--classes", "target/classes", cwd=repo)
    assert code == 0 and "ArchUnit PASS" in out


def test_rendered_checkstyle_modules_all_carry_a_rule_id():
    """渲染出来的配置里，每个模块都带规矩 ID（违规回映靠它）。"""
    xml = skm.render_checkstyle(RULES, "skeleton")
    modules = re.findall(r'<module name="([^"]+)">\s*<property name="id" value="([^"]+)"/>', xml)
    assert modules and all(rid for _, rid in modules)
    assert {rid for _, rid in modules} == {"SRP-4", "SRP-5", "SRP-6", "SRP-7", "BASE-1", "BASE-3", "BASE-4", "SKEL-1", "SKEL-2"}
