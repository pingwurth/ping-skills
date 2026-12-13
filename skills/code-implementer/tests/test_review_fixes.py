"""第一轮 /code-review max 30 条发现的逐项回归测试（覆盖 #2–#30；#1 在 sk.py 侧验证）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import default_out_dir, run_im
from im.common import ImError, git_dirty_files
from im.gates import ERROR, FAIL, PASS, guard_gate, run_sk_bridge
from im.ledger import load_ledger, save_ledger
from im.obligations import extract_design_obligations, extract_spec_obligations
from im.probe import run_probe, verify_evidence_list
from im.reuse import check_reuse_landing, load_infra_catalog
from im.rules_brief import extract_todos


def _impl_body(tag: str = "") -> str:
    return (
        "package com.demo.export;\n\n"
        "import com.demo.util.DateUtils;\n\n"
        "/**\n * 订单导出服务实现。\n */\n"
        "public class ExportServiceImpl {\n"
        "    private static final String ROUTE = \"/api/exports\";\n"
        "    private static final String TABLE = \"t_export_task\";\n"
        "    private static final String CACHE = \"demo:export:progress\";\n"
        "    private static final String PERM = \"export:run\";\n\n"
        "    /**\n     * 创建导出任务。\n     *\n     * @param orderId 订单 ID\n     * @return 任务 ID\n     */\n"
        "    public Long createExport(Long orderId) {\n"
        f"        // 正常逻辑 {tag}\n"
        "        String d = DateUtils.today();\n"
        "        return orderId + (ROUTE + TABLE + CACHE + PERM + d).length();\n"
        "    }\n"
        "}\n"
    )


def _sub_match(out_dir: Path, round_name: str, ids: list[str], rel: str = "src/main/java/com/demo/export/ExportServiceImpl.java", quote: str = "public Long createExport(Long orderId)") -> Path:
    p = out_dir / f"sub-r{round_name}.json"
    p.write_text(json.dumps({
        "round": round_name,
        "items": [{
            "item_id": iid,
            "verdict": "MATCH",
            "evidence": [{"file": rel, "line_start": 18, "line_end": 22, "quote": quote}],
            "probe_override_reason": "已在目标类中覆盖",
            "detail": "核对一致",
        } for iid in ids],
    }, ensure_ascii=False), encoding="utf-8")
    return p


# ---- #2, #3, #4, #6, #15, #16: 状态机、防绕过、同轮跨批标脏、二次 delta、文档漂移、仲裁回退 ----

def test_f2_f3_review_phase_and_active_batch_gates(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")
    d_ids = [it["id"] for it in st["obligations"]["design"]["items"]]

    # #3: init 阶段直接 review-submit 必须拒收（exit 2），不能跳过 plan/编写
    fake_sub = _sub_match(out_dir, "1", d_ids[:12])
    r = run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(fake_sub))
    assert r.returncode == 2 and "阶段门禁拦截" in r.stdout

    # #3: 就算在 review-1，未先 review-next 下发批次也必须拒收
    st["phase"] = "review-1"
    save_ledger(out_dir, st)
    r2 = run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(fake_sub))
    assert r2.returncode == 2 and "尚未通过" in r2.stdout

    # #2: 在 polishing / done / review-2 阶段误调 review-next --round 1 绝不能覆盖快照或回退阶段
    for phase in ("review-2", "polishing", "done"):
        st = load_ledger(out_dir, "order-export")
        st["phase"] = phase
        st["reviews"]["1"]["snapshot"] = {"src/main/java/com/demo/export/ExportServiceImpl.java": "old-hash"}
        save_ledger(out_dir, st)
        r_bad = run_im(sample_repo, "review-next", "--round", "1")
        assert r_bad.returncode == 1 and "复核次序门禁" in r_bad.stdout
        after = load_ledger(out_dir, "order-export")
        assert after["phase"] == phase
        assert after["reviews"]["1"]["snapshot"]["src/main/java/com/demo/export/ExportServiceImpl.java"] == "old-hash"


def test_f4_within_round_batch_staleness_and_r1_to_r2_backcheck(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(_impl_body("v1"), encoding="utf-8")

    st = load_ledger(out_dir, "order-export")
    st["phase"] = "review-1"
    save_ledger(out_dir, st)

    # Batch 1 在 v1 上判 MATCH
    rn1 = run_im(sample_repo, "review-next", "--round", "1", "--json")
    b1_ids = json.loads(rn1.stdout)["items"]
    assert len(b1_ids) == 12
    sub1 = _sub_match(out_dir, "1", b1_ids)
    assert run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(sub1)).returncode == 1

    # Batch 2 开始前修改了 ExportServiceImpl（模拟修 MISMATCH 改了同文件）
    svc.write_text(_impl_body("v2-changed"), encoding="utf-8")
    rn2 = run_im(sample_repo, "review-next", "--round", "1", "--json")
    b2_ids = json.loads(rn2.stdout)["items"]
    assert b2_ids
    sub2 = _sub_match(out_dir, "1", b2_ids)
    rs2 = run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(sub2), "--json")
    assert rs2.returncode == 1
    res2 = json.loads(rs2.stdout)["result"]
    assert set(b1_ids) <= set(res2["same_round_dirty_ids"])
    assert load_ledger(out_dir, "order-export")["phase"] == "review-1"


def test_f6_second_polish_edit_still_triggers_delta_review(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(_impl_body("r0"), encoding="utf-8")

    st = load_ledger(out_dir, "order-export")
    d_ids = [it["id"] for it in st["obligations"]["design"]["items"]]
    r_ids = [it["id"] for it in st["obligations"]["spec"]["items"]]
    st["phase"] = "polishing"
    st["reviewed_snapshot"] = {"src/main/java/com/demo/export/ExportServiceImpl.java": "orig-snap"}
    for iid in d_ids:
        st["reviews"]["1"]["verdicts"][iid] = {"item_id": iid, "verdict": "MATCH", "evidence": [{"file": "src/main/java/com/demo/export/ExportServiceImpl.java"}]}
    for iid in r_ids:
        st["reviews"]["2"]["verdicts"][iid] = {"item_id": iid, "verdict": "MATCH", "evidence": [{"file": "src/main/java/com/demo/export/ExportServiceImpl.java"}]}
    save_ledger(out_dir, st)

    # 第一次精修改码 → 进入 delta-review 并完成全部 delta 批次
    svc.write_text(_impl_body("polish-1"), encoding="utf-8")
    r_c1 = run_im(sample_repo, "check", "--stage", "full", "--waive", "rules,arch", "--because", "测试环境放行")
    assert r_c1.returncode == 1 and load_ledger(out_dir, "order-export")["phase"] == "delta-review"
    while load_ledger(out_dir, "order-export")["phase"] == "delta-review":
        dn = run_im(sample_repo, "review-next", "--round", "delta", "--json")
        d_items = json.loads(dn.stdout).get("items") or []
        assert d_items
        sub = _sub_match(out_dir, "delta", d_items)
        assert run_im(sample_repo, "review-submit", "--round", "delta", "--batch", str(sub)).returncode in (0, 1)
    assert load_ledger(out_dir, "order-export")["phase"] == "polishing"

    # 第二次再改同一文件 → 必须再次进入 delta-review 且 review-next 必须给出非空待审项（绝不静默跳过！）
    svc.write_text(_impl_body("polish-2"), encoding="utf-8")
    r_c2 = run_im(sample_repo, "check", "--stage", "full")
    assert r_c2.returncode == 1 and load_ledger(out_dir, "order-export")["phase"] == "delta-review"
    dn2 = run_im(sample_repo, "review-next", "--round", "delta", "--json")
    assert dn2.returncode == 0
    assert json.loads(dn2.stdout).get("items"), "第二次精修改码必须重新下发 delta 复核批次"


def test_f15_doc_drift_blocks_review_check_and_finish(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")
    st["phase"] = "review-1"
    save_ledger(out_dir, st)

    # 中途修改详设文档 → review-next 与 finish 必须报 doc-drift 拦截
    design_p = sample_repo / "docs/design/order-export/design.md"
    design_p.write_text(design_p.read_text(encoding="utf-8") + "\n补充变更\n", encoding="utf-8")
    r1 = run_im(sample_repo, "review-next", "--round", "1")
    assert r1.returncode == 1 and "doc-drift" in r1.stdout
    rf = run_im(sample_repo, "finish")
    assert rf.returncode == 1 and "doc-drift" in rf.stdout


def test_f16_resolve_code_from_polishing_rolls_back_phase(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")
    st["phase"] = "polishing"
    st["conflicts"] = [{"item_id": "R001", "round": "2", "status": "已仲裁", "decision": "doc", "because": "old"}]
    save_ledger(out_dir, st)

    rr = run_im(sample_repo, "resolve", "--id", "R001", "--decision", "code", "--because", "改按文档实现")
    assert rr.returncode == 0
    after = load_ledger(out_dir, "order-export")
    assert after["phase"] == "review-2"
    assert "R001" in after["reviews"]["2"]["dirty_ids"]


# ---- #5, #7, #10, #13, #14, #17, #25, #26, #27, #28, #29, #30: 桥接、守卫、白名单、延期、迁移 ----

def test_f5_sk_bridge_failure_marks_every_requested_gate_error(sample_repo: Path, tmp_path: Path, monkeypatch):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")

    bad_sk = tmp_path / "broken_sk.py"
    bad_sk.write_text("import sys; sys.stderr.write('boom'); sys.exit(1)\n", encoding="utf-8")
    monkeypatch.setenv("CODE_SKELETON_DIR", str(bad_sk))

    res = run_sk_bridge(sample_repo, st, want_rules=True, want_compile=True, want_arch=True)
    assert [g.key for g in res] == ["rules", "compile", "arch"]
    assert all(g.status == ERROR for g in res)


def test_f7_contract_drift_stays_active_after_amend(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(_impl_body(), encoding="utf-8")
    assert run_im(sample_repo, "amend", "--contract-change", "确认签名说明", "--because", "用户确认").returncode == 0

    # amend 之后再擅自把 public Long createExport 改为 public void createExport → 仍必须报 CONTRACT_DRIFT！
    svc.write_text(_impl_body().replace("public Long createExport", "public void createExport"), encoding="utf-8")
    st = load_ledger(out_dir, "order-export")
    g = guard_gate(sample_repo, st, stage="full")
    assert any(i.rule == "CONTRACT_DRIFT" for i in g.items)


def test_f10_modify_mode_survives_midrun_git_commit(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    # init 时冻结 baseline_head（此时 svc 已有干净提交）
    r_init = run_im(
        sample_repo, "init", "--feature", "mod-test",
        "--design", "docs/design/order-export/design.md",
        "--spec", "docs/design/order-export/requirements-analysis.md",
        "--files", "src/main/java/com/demo/export/ExportServiceImpl.java",
        "--modify-mode",
    )
    assert r_init.returncode == 0, r_init.stdout + r_init.stderr
    st = load_ledger(out_dir, "mod-test")
    assert st.get("baseline_head")

    # 中途新增 @SuppressWarnings 并执行 git commit -am wip
    svc.write_text(svc.read_text(encoding="utf-8").replace("public class", "@SuppressWarnings(\"all\")\npublic class"), encoding="utf-8")
    subprocess.run(["git", "commit", "-q", "-am", "wip"], cwd=sample_repo, check=True)

    # 即使已提交，按冻结 baseline_head 仍必须检出 ANTI_SUPPRESS！
    g = guard_gate(sample_repo, st, stage="full")
    assert any(i.rule == "ANTI_SUPPRESS" for i in g.items)


def test_f13_f14_amend_blocks_build_files_and_plan_preserves_extra_files(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0

    # #13: amend --add-file pom.xml 必须拒绝
    r_pom = run_im(sample_repo, "amend", "--add-file", "pom.xml", "--reason", "add dep")
    assert r_pom.returncode == 2 and "禁止" in r_pom.stdout

    # #14: amend 新增辅助类后重跑 plan --batch，不得丢弃辅助类且允许批次引用
    helper = sample_repo / "src/main/java/com/demo/export/ExportHelper.java"
    helper.write_text("package com.demo.export;\npublic class ExportHelper {}\n", encoding="utf-8")
    assert run_im(sample_repo, "amend", "--add-file", "src/main/java/com/demo/export/ExportHelper.java", "--reason", "拆出辅助类").returncode == 0

    plan_p = out_dir / "reuse-plan.json"
    plan_p.write_text(json.dumps({
        "batches": [{
            "id": "B01",
            "title": "含 amend 文件",
            "files": [
                "src/main/java/com/demo/export/ExportServiceImpl.java",
                "src/main/java/com/demo/export/ExportHelper.java",
            ],
            "todos": ["T001"],
        }]
    }, ensure_ascii=False), encoding="utf-8")
    rp = run_im(sample_repo, "plan", "--batch", str(plan_p))
    assert rp.returncode == 1, rp.stdout + rp.stderr
    st = load_ledger(out_dir, "order-export")
    assert any(e["path"].endswith("ExportHelper.java") for e in st["extra_files"])


def test_f17_f28_deferred_todo_survives_line_shift_and_multiline_stub_detected(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\n"
        "public class ExportServiceImpl {\n"
        "    public Long createExport(Long orderId) {\n"
        "        // TODO 延期的导出任务实现\n"
        "        throw new UnsupportedOperationException(\n"
        "            \"TODO: createExport\"\n"
        "        );\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")
    assert len(st["todos"]) == 1 and st["todos"][0]["paired_stub"]

    # 未延期时多行桩必须被检出 STUB_RESIDUE
    g0 = guard_gate(sample_repo, st, stage="build")
    assert {"TODO_RESIDUE", "STUB_RESIDUE"} <= {i.rule for i in g0.items}

    # 延期 T001，并在上方插入 10 行代码使行号整体下移 → TODO 与配对多行桩都应被准确豁免！
    assert run_im(sample_repo, "amend", "--defer", "T001", "--because", "用户同意暂缓").returncode == 0
    svc.write_text("\n" * 10 + svc.read_text(encoding="utf-8"), encoding="utf-8")
    g1 = guard_gate(sample_repo, load_ledger(out_dir, "order-export"), stage="build")
    assert not any(i.rule in ("TODO_RESIDUE", "STUB_RESIDUE") for i in g1.items)


def test_f25_f26_f27_baseline_dirty_hash_empty_catch_comment_and_cjk_path(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    # #25: init 前已有脏文件 DateUtils.java；init 后再修改它必须触发 OUT_OF_SCOPE_EDIT
    util = sample_repo / "src/main/java/com/demo/util/DateUtils.java"
    util.write_text(util.read_text(encoding="utf-8") + "// pre-existing wip\n", encoding="utf-8")
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")
    g_before = guard_gate(sample_repo, st, stage="build")
    assert not any(i.rule == "OUT_OF_SCOPE_EDIT" and i.file.endswith("DateUtils.java") for i in g_before.items)

    util.write_text(util.read_text(encoding="utf-8") + "// touched after init!\n", encoding="utf-8")
    g_after = guard_gate(sample_repo, st, stage="build")
    assert any(i.rule == "OUT_OF_SCOPE_EDIT" and i.file.endswith("DateUtils.java") for i in g_after.items)

    # #26: 注释里的空 catch 示例不得误报 EMPTY_CATCH
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\n"
        "public class ExportServiceImpl {\n"
        "    // 反例注释: try { x(); } catch (Exception e) { }\n"
        "    public Long createExport(Long orderId) { return orderId; }\n"
        "}\n",
        encoding="utf-8",
    )
    g_cmt = guard_gate(sample_repo, st, stage="build")
    assert not any(i.rule == "EMPTY_CATCH" for i in g_cmt.items)

    # #27: 中文文件名不被 git 八进制转义破坏
    cjk_file = sample_repo / "docs/中文测试文件.md"
    cjk_file.write_text("# 中文\n", encoding="utf-8")
    dirty = git_dirty_files(sample_repo)
    assert dirty is not None and "docs/中文测试文件.md" in dirty


def test_f29_f30_check_no_side_effect_on_reject_and_out_dir_migration(sample_repo: Path, tmp_path: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    # #29: init 阶段误调 check --stage full --waive compile → 拒绝且不能把 waive 落盘
    r_rej = run_im(sample_repo, "check", "--stage", "full", "--waive", "compile", "--because", "误操作")
    assert r_rej.returncode == 1
    assert load_ledger(out_dir, "order-export").get("waived") == {}

    # #29: --waive guard 必须报错拒绝
    st = load_ledger(out_dir, "order-export")
    st["phase"] = "polishing"
    save_ledger(out_dir, st)
    r_wg = run_im(sample_repo, "check", "--stage", "full", "--waive", "guard", "--because", "想绕过守卫")
    assert r_wg.returncode == 2 and "guard" in r_wg.stdout

    # #30: 迁移产物目录到新 -o 路径，prompt 与 result_path 必须统一落在新的 out_dir
    st["phase"] = "review-1"
    save_ledger(out_dir, st)
    new_out = tmp_path / "migrated-agentspace" / "code-implementer"
    shutil.copytree(out_dir, new_out)
    rn = run_im(sample_repo, "-o", str(new_out), "review-next", "--round", "1", "--json")
    assert rn.returncode == 0, rn.stdout + rn.stderr
    data = json.loads(rn.stdout)
    assert str(new_out.resolve()) in data["prompt"]
    assert str(new_out.resolve()) in data["result_path"]
    assert Path(data["prompt"]).is_file()


# ---- #8, #9, #11, #12, #18, #19, #20, #21, #22, #23, #24: 义务解析、探针边界、验真与复用精度 ----

def test_f8_f9_f18_f19_f20_obligations_hardening(tmp_path: Path):
    # #8: 未闭合围栏吞掉 H2 章节 → 必须抛 ImError
    unclosed = tmp_path / "unclosed.md"
    unclosed.write_text("# 详设\n\n## 接口设计\n\n```java\nint x = 1;\n\n## 数据库设计\n\n**t_order**\n", encoding="utf-8")
    with pytest.raises(ImError, match="围栏未闭合"):
        extract_design_obligations(unclosed, "unclosed.md")

    # #18: 多张数据库表各自归属其前置粗体表名
    db_doc = tmp_path / "db.md"
    db_doc.write_text(
        "# 详设\n\n## 数据库设计\n\n"
        "**t_user**\n\n| 列 | 类型 |\n|---|---|\n| uid | BIGINT |\n\n"
        "**t_order**\n\n| 列 | 类型 |\n|---|---|\n| oid | BIGINT |\n",
        encoding="utf-8",
    )
    dob = extract_design_obligations(db_doc, "db.md")
    db_texts = [it["text"] for it in dob["items"] if it["category"] == "database"]
    assert len(db_texts) == 2
    assert "t_user" in db_texts[0] and "t_order" not in db_texts[0]
    assert "t_order" in db_texts[1]

    # #19: 英文 Interaction 节不误触发 IN/OUT 范围解析
    en_prd = tmp_path / "prd.md"
    en_prd.write_text(
        "# PRD\n\n## Interaction Design\n\n| Interaction | Account | Response |\n|---|---|---|\n| Click | Admin | Show modal |\n",
        encoding="utf-8",
    )
    sob = extract_spec_obligations([(en_prd, "prd.md")])
    assert all(it["category"] != "scope_in" and it["category"] != "scope_out" for it in sob["items"])

    # #20: 文件路径 /data/export/result.csv 与 /var/log/order 不误抽为 route 探针
    path_doc = tmp_path / "paths.md"
    path_doc.write_text("# 详设\n\n## 缓存设计\n\n导出落盘到 /data/export/result.csv，日志写 /var/log/order。\n", encoding="utf-8")
    pob = extract_design_obligations(path_doc, "paths.md")
    route_toks = [t["value"] for it in pob["items"] for t in it["probe_tokens"] if t["kind"] == "route"]
    assert route_toks == []


def test_f9_init_refuses_empty_spec_obligations(sample_repo: Path):
    h1_only = sample_repo / "docs/design/order-export/h1-only-prd.md"
    h1_only.write_text("# 只有一级标题\n\n纯段落无二级标题\n", encoding="utf-8")
    r = run_im(
        sample_repo, "init", "--feature", "empty-spec",
        "--design", "docs/design/order-export/design.md",
        "--spec", "docs/design/order-export/h1-only-prd.md",
        "--files", "src/main/java/com/demo/export/ExportServiceImpl.java",
    )
    assert r.returncode == 2 and "未拆出任何义务项" in r.stdout


def test_f11_f12_f21_f22_probe_and_evidence_hardening(sample_repo: Path):
    # #11: allowed_files 强制拦截引用设计文档自身作为源码证据
    errs = verify_evidence_list(
        sample_repo, "D001", "MATCH",
        [{"file": "docs/design/order-export/design.md", "line_start": 1, "line_end": 5, "quote": "# 订单导出 详细设计"}],
        [], "",
        allowed_files={"src/main/java/com/demo/export/ExportServiceImpl.java"},
    )
    assert any("不在目标实现文件白名单内" in e for e in errs)

    # #12: avoid_hits 未写 override_reason 判 MATCH 必须拒收
    errs_av = verify_evidence_list(
        sample_repo, "R005", "MATCH",
        [{"file": "src/main/java/com/demo/export/ExportServiceImpl.java", "line_start": 13, "line_end": 16, "quote": "public class ExportServiceImpl"}],
        [], "",
        allowed_files={"src/main/java/com/demo/export/ExportServiceImpl.java"},
        avoid_hits_for_item=[{"file": "src/main/java/com/demo/export/ExportServiceImpl.java", "line": 14, "alias": "export_flow"}],
    )
    assert any("禁用术语" in e for e in errs_av)

    # #21: t_order_item 不得误满足 table:t_order
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\npublic class ExportServiceImpl {\n"
        "    String s = \"t_order_item\";\n"
        "    String title = \"退款单号生成\";\n"
        "}\n",
        encoding="utf-8",
    )
    fake_ob = {
        "design": {"items": [{"id": "D001", "kind": "MUST", "probe_tokens": [{"kind": "table", "value": "t_order"}]}]},
        "spec": {"items": [{"id": "R001", "kind": "AVOID", "canonical": "退款申请单", "avoid_terms": ["退款单"]}]},
    }
    pr = run_probe(sample_repo, [{"path": "src/main/java/com/demo/export/ExportServiceImpl.java", "action": "create"}], fake_ob)
    assert "D001" in pr["probe_misses"], "t_order_item 不应误满足 table:t_order"
    # #22: 退款单号 不应误报禁用别名 退款单
    assert "R001" not in pr["avoid_hits"], "合法复合词 退款单号 不应误触发 退款单 AVOID_HIT"


def test_f23_f24_reuse_whole_token_and_empty_known_libs_validation(sample_repo: Path):
    # #23: maskData(raw) 不得误满足 MaskUtil.mask
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text("public class ExportServiceImpl { String f(String raw) { return maskData(raw); } }\n", encoding="utf-8")
    plan = {"batches": [{"id": "B01", "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"], "reuse": [{"symbol": "MaskUtil.mask", "path": "x"}]}]}
    assert len(check_reuse_landing(sample_repo, plan)) == 1

    # #24: 无 knowledge/infra.json 且无 pom/gradle 依赖时，声明未引入的 hutool 必须报错；有 build.gradle 时自动识别
    (sample_repo / "knowledge/infra.json").unlink()
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "lib-test").returncode == 0
    out_dir = default_out_dir(sample_repo)
    plan_p = out_dir / "lib-plan.json"
    plan_p.write_text(json.dumps({
        "batches": [{
            "id": "B01", "title": "测试库校验",
            "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"],
            "todos": [],
            "reuse": [{"symbol": "StrUtil.isBlank", "library": "hutool"}],
        }]
    }), encoding="utf-8")
    r_bad = run_im(sample_repo, "plan", "--feature", "lib-test", "--batch", str(plan_p))
    assert r_bad.returncode == 2 and "未在仓库依赖中发现" in r_bad.stdout

    # 加上 build.gradle 声明 hutool 后通过降级扫描识别
    (sample_repo / "build.gradle").write_text("dependencies { implementation 'cn.hutool:hutool-all:5.8.25' }\n", encoding="utf-8")
    cat = load_infra_catalog(sample_repo)
    assert any(l["name"] == "hutool" for l in cat["libraries"])
