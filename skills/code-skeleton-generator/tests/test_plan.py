"""plan：一次报齐所有问题、模板解析、批准与重新登记。"""
from __future__ import annotations

from conftest import design_doc, entry, plan_file, state, write

DOC = "docs/design/export/design.md"


def _init(sk, repo):
    design_doc(repo)
    code, out = sk("init", "--design", DOC, cwd=repo)
    assert code == 0, out


def test_plan_reports_every_problem_at_once(sk, repo):
    _init(sk, repo)
    write(repo, "exists.java", "x")
    write(repo, "old.java", "x")
    plan_file(repo, [
        entry("exists.java"),                                   # create 的文件已存在
        entry("missing.java", action="modify", reason="r"),     # modify 的文件不存在
        entry("old.java", action="modify"),                     # modify 没写 reason
        entry("a.java", action="delete"),                       # 动作不认
        entry("b.java"), entry("b.java"),                       # 路径重复
        entry("../outside.java"),                               # 越界
        entry("c.java", role=""),                               # 缺 role
        "not an object",
    ])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2
    for want in ("已经存在", "modify 的文件不存在", "必须写 reason", "action 只能是", "路径重复",
                 "越出仓库", "缺 role", "不是对象"):
        assert want in out, want
    assert state(repo)["phase"] == "init" and state(repo)["files"] == []


def test_plan_batch_must_be_non_empty(sk, repo):
    _init(sk, repo)
    plan_file(repo, [])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "至少一条" in out
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/nope.json", cwd=repo)
    assert code == 2 and "读不了" in out


def test_template_resolution(sk, repo):
    _init(sk, repo)
    write(repo, "knowledge/template/roles/mod-a/service.java.tmpl", "// t")
    write(repo, "knowledge/template/roles/mod-a/mapper.java.tmpl", "// t")
    write(repo, "knowledge/template/roles/_root/controller.java.tmpl", "// t")
    plan_file(repo, [
        {"path": "src/main/java/x/AService.java", "action": "create", "role": "service",
         "template": "mod-a::service", "from": "接口设计"},       # from 是 Python 关键字，只能用字典写
        entry("src/main/java/x/RootController.java", role="controller", template=".::controller"),
        entry("src/main/java/x/B.java", role="bo"),
    ])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0, out
    a, root, b = state(repo)["files"]
    assert a["tmpl"].endswith("knowledge/template/roles/mod-a/service.java.tmpl") and a["from"] == "接口设计"
    assert root["tmpl"].endswith("roles/_root/controller.java.tmpl")       # 模块「.」的目录叫 _root
    assert b["tmpl"] is None and b["template"] is None
    assert "手写" in out and "手写（没套模板）的角色：bo" in out
    # 找不到的角色：报错里列出该模块有的角色，并提示 null 手写
    plan_file(repo, [entry("src/main/java/x/C.java", role="service", template="mod-a::nope")])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "找不到模板 mod-a::nope" in out and "mapper、service" in out and "template 写 null" in out


def test_root_template_dir_follows_kw_collision_escape(sk, repo):
    """真有个模块叫 _root 时 kw 把根模块模板目录逃逸成 __root：消费侧同规则跟进，不误拿字面 _root 模块的模板。"""
    _init(sk, repo)
    write(repo, "knowledge/template/roles/_root/controller.java.tmpl", "// 字面 _root 模块")
    write(repo, "knowledge/template/roles/__root/service.java.tmpl", "// 根模块")
    plan_file(repo, [
        entry("src/main/java/x/AService.java", role="service", template=".::service"),
        entry("src/main/java/x/BController.java", role="controller", template="_root::controller"),
    ])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0, out
    a, b = state(repo)["files"]
    assert a["tmpl"].endswith("roles/__root/service.java.tmpl")
    assert b["tmpl"].endswith("roles/_root/controller.java.tmpl")
    # 报错里列「该模块有的角色」也走同一逃逸：根模块缺的角色报 __root 里的清单，不是字面 _root 的
    plan_file(repo, [entry("src/main/java/x/C.java", role="mapper", template=".::mapper")])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "找不到模板 .::mapper" in out and "该模块有的角色：service" in out


def test_manual_template_in_the_first_level_wins(sk, repo):
    """第一层的 <角色>.<扩展名>.tmpl（人工维护）优先于 roles/ 下的自动模板：不分模块、只认同扩展名、不进子目录。"""
    _init(sk, repo)
    write(repo, "knowledge/template/roles/mod-a/service.java.tmpl", "// auto")
    write(repo, "knowledge/template/service.ts.tmpl", "// manual，别的扩展名")
    write(repo, "knowledge/template/sub/service.java.tmpl", "// manual，子目录里的")
    plan, a = "docs/agentspace/code-skeleton-generator/plan.json", "src/main/java/x/A.java"

    def run(ref):
        plan_file(repo, [entry(a, role="service", template=ref)])
        code, out = sk("plan", "--batch", plan, cwd=repo)
        return code, out, (state(repo)["files"][0]["tmpl"] if code == 0 else None)

    code, out, tmpl = run("mod-a::service")                 # 第一层只有别的扩展名：同扩展名的自动模板照用
    assert code == 0 and tmpl.endswith("roles/mod-a/service.java.tmpl"), out
    code, out, _ = run("mod-b::service")                    # 子目录里的不算，mod-b 也没有
    assert code == 2 and "找不到模板 mod-b::service" in out
    write(repo, "knowledge/template/service.java.tmpl", "// manual")
    code, out, tmpl = run("mod-b::service")                 # 有了：不分模块，哪个模块的引用都能用
    assert code == 0 and tmpl.endswith("knowledge/template/service.java.tmpl"), out
    assert "第一层的人工模板" in out
    code, out, tmpl = run("mod-a::service")                 # roles/ 下有同名的也用第一层的
    assert code == 0 and tmpl.endswith("knowledge/template/service.java.tmpl"), out


def test_role_must_match_the_template_role(sk, repo):
    _init(sk, repo)
    write(repo, "knowledge/template/roles/mod-a/service.java.tmpl", "// t")
    plan_file(repo, [entry("src/main/java/x/AController.java", role="controller", template="mod-a::service")])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "role 与模板角色对不上" in out and "'controller'" in out and "'service'" in out
    assert state(repo)["files"] == []                    # 对不上的不进台账
    plan_file(repo, [entry("src/main/java/x/AService.java", role="service", template="mod-a::service")])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0, out


def test_template_ref_without_knowledge_dir_is_an_error(sk, repo):
    _init(sk, repo)                                               # 没有 knowledge/template/
    plan_file(repo, [entry("a.java", template="m::service")])
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "没有 knowledge/template/" in out


def test_approve_is_required_and_replanning_revokes_it(sk, repo):
    _init(sk, repo)
    plan_file(repo, [entry("a.java")])
    code, out = sk("check", cwd=repo)
    assert code == 1 and "计划还没批准" in out
    code, out = sk("plan", "--approve", "--because", "x", cwd=repo)
    assert code == 1 and "计划还没登记" in out
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0 and state(repo)["phase"] == "planned" and "把计划表原样给用户看" in out
    code, out = sk("check", cwd=repo)
    assert code == 1 and "计划还没批准" in out                     # 登记了但没批准，照样不许 check
    code, out = sk("plan", "--approve", cwd=repo)
    assert code == 2 and "--because" in out
    code, out = sk("plan", "--approve", "--because", "测试：计划没问题", cwd=repo)
    assert code == 0
    st = state(repo)
    assert st["phase"] == "approved" and st["approved"]["because"] == "测试：计划没问题"
    code, out = sk("plan", "--approve", "--because", "再来", cwd=repo)
    assert code == 1 and "已批准" in out
    code, out = sk("plan", "--batch", "docs/agentspace/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0 and "之前的批准作废" in out
    assert state(repo)["phase"] == "planned" and state(repo)["approved"] is None
