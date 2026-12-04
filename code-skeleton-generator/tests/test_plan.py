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
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2
    for want in ("已经存在", "modify 的文件不存在", "必须写 reason", "action 只能是", "路径重复",
                 "越出仓库", "缺 role", "不是对象"):
        assert want in out, want
    assert state(repo)["phase"] == "init" and state(repo)["files"] == []


def test_plan_batch_must_be_non_empty(sk, repo):
    _init(sk, repo)
    plan_file(repo, [])
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "至少一条" in out
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/nope.json", cwd=repo)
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
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0, out
    a, root, b = state(repo)["files"]
    assert a["tmpl"].endswith("knowledge/template/roles/mod-a/service.java.tmpl") and a["from"] == "接口设计"
    assert root["tmpl"].endswith("roles/_root/controller.java.tmpl")       # 模块「.」的目录叫 _root
    assert b["tmpl"] is None and b["template"] is None
    assert "手写" in out and "手写（没套模板）的角色：bo" in out
    # 找不到的角色：报错里列出该模块有的角色，并提示 null 手写
    plan_file(repo, [entry("src/main/java/x/C.java", role="service", template="mod-a::nope")])
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "找不到模板 mod-a::nope" in out and "mapper、service" in out and "template 写 null" in out


def test_template_ref_without_knowledge_dir_is_an_error(sk, repo):
    _init(sk, repo)                                               # 没有 knowledge/template/
    plan_file(repo, [entry("a.java", template="m::service")])
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 2 and "没有 knowledge/template/" in out


def test_approve_is_required_and_replanning_revokes_it(sk, repo):
    _init(sk, repo)
    plan_file(repo, [entry("a.java")])
    code, out = sk("check", cwd=repo)
    assert code == 1 and "计划还没批准" in out
    code, out = sk("plan", "--approve", "--because", "x", cwd=repo)
    assert code == 1 and "计划还没登记" in out
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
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
    code, out = sk("plan", "--batch", ".agent/code-skeleton-generator/plan.json", cwd=repo)
    assert code == 0 and "之前的批准作废" in out
    assert state(repo)["phase"] == "planned" and state(repo)["approved"] is None
