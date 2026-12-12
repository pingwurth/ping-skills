"""端到端主流程（骨架交接 → 编写 → Round 1 详设复核 + 冲突仲裁 → Round 2 需规复核 + R1 回检 → 完整门禁 + 精修增量复核 → finish）与契约测试。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from conftest import SKILL_ROOT, default_out_dir, run_im
from im.cli import build_parser
from im.ledger import load_ledger, save_ledger


def _clean_impl_code(extra_comment: str = "") -> str:
    return (
        "package com.demo.export;\n\n"
        "import com.demo.util.DateUtils;\n\n"
        "/**\n * 订单导出服务实现。\n */\n"
        "public class ExportServiceImpl {\n\n"
        "    private static final String ROUTE = \"/api/exports\";\n"
        "    private static final String TABLE = \"t_export_task\";\n"
        "    private static final String CACHE_KEY = \"demo:export:progress\";\n"
        "    private static final String PERM = \"export:run\";\n\n"
        "    /**\n"
        "     * 创建导出任务。\n"
        "     *\n"
        "     * @param orderId 订单 ID\n"
        "     * @return 任务 ID\n"
        "     */\n"
        "    public Long createExport(Long orderId) {\n"
        f"        // 复用公共工具生成导出日期并保证幂等{extra_comment}\n"
        "        String day = DateUtils.today();\n"
        "        if (orderId == null || day.isEmpty()) {\n"
        "            throw new IllegalArgumentException(ROUTE + TABLE + CACHE_KEY + PERM);\n"
        "        }\n"
        "        return orderId;\n"
        "    }\n"
        "}\n"
    )


def _make_match_submission(out_dir: Path, round_name: str, item_ids: list[str], conflict_id: str | None = None) -> Path:
    rel = "src/main/java/com/demo/export/ExportServiceImpl.java"
    items = []
    for iid in item_ids:
        if iid == conflict_id:
            items.append({
                "item_id": iid,
                "verdict": "DOC_CONFLICT",
                "evidence": [{"file": rel, "line_start": 21, "line_end": 26, "quote": "public Long createExport(Long orderId)"}],
                "detail": "文档该条款需由人工确认口径",
                "fix_hint": "",
            })
        else:
            items.append({
                "item_id": iid,
                "verdict": "MATCH",
                "evidence": [{"file": rel, "line_start": 21, "line_end": 27, "quote": "public Long createExport(Long orderId)"}],
                "probe_override_reason": "已在目标类中覆盖对应字面量或等价实现",
                "detail": "代码与条款核对一致",
                "fix_hint": "",
            })
    out = out_dir / f"sub-r{round_name}.json"
    out.write_text(json.dumps({"round": round_name, "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def test_full_e2e_flow_including_r1_conflict_r2_backcheck_and_polish_delta(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    # 1. init --from-skeleton 自动发现同目录 requirements-analysis.md
    r = run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    init_data = json.loads(r.stdout)
    assert Path(init_data["out_dir"]) == out_dir
    assert init_data["obligations_counts"]["design"] >= 8
    assert init_data["obligations_counts"]["spec"] >= 4

    # 2. plan + approve
    st = load_ledger(out_dir, "order-export")
    d_ids = [it["id"] for it in st["obligations"]["design"]["items"]]
    r_ids = [it["id"] for it in st["obligations"]["spec"]["items"]]
    plan_p = out_dir / "reuse-plan.json"
    plan_p.write_text(json.dumps({
        "batches": [{
            "id": "B01",
            "title": "导出主逻辑",
            "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"],
            "todos": ["T001"],
            "design_ids": d_ids[:3],
            "req_ids": r_ids[:2],
            "reuse": [{"symbol": "DateUtils.today", "path": "src/main/java/com/demo/util/DateUtils.java"}],
            "implement_directly": [{"what": "导出参数校验", "reason": "业务强相关"}],
        }]
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    assert run_im(sample_repo, "plan", "--batch", str(plan_p)).returncode == 1
    assert run_im(sample_repo, "plan", "--approve", "--because", "同意方案").returncode == 0

    # 3. next 生成含详设与需规切片的简报
    rn = run_im(sample_repo, "next", "--json")
    assert rn.returncode == 0
    brief_path = Path(json.loads(rn.stdout)["brief"])
    assert brief_path.is_relative_to(out_dir)
    brief_txt = brief_path.read_text(encoding="utf-8")
    assert "本批关联详设义务" in brief_txt and "DateUtils.today" in brief_txt

    # 4. 编写实现 + 编写期最小编译闭环
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(_clean_impl_code(), encoding="utf-8")
    rb = run_im(sample_repo, "check", "--stage", "build", "--batch", "B01", "--json")
    assert rb.returncode == 0, rb.stdout + rb.stderr
    assert load_ledger(out_dir, "order-export")["phase"] == "review-1"

    # 5. 硬次序门禁：复核未完时禁止 check --stage full 与 review-next --round 2
    assert run_im(sample_repo, "check", "--stage", "full").returncode == 1
    assert run_im(sample_repo, "review-next", "--round", "2").returncode == 1

    # 6. Round 1 详设一致性复核（故意对首条标 DOC_CONFLICT，验证多批次全部审完后仍被仲裁锁拦在 review-1）
    first_conflict = d_ids[0]
    while True:
        r1n = run_im(sample_repo, "review-next", "--round", "1", "--json")
        data1 = json.loads(r1n.stdout)
        if not data1.get("items"):
            break
        sub1 = _make_match_submission(
            out_dir, "1", data1["items"],
            conflict_id=first_conflict if first_conflict in data1["items"] else None,
        )
        r1s = run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(sub1), "--json")
        assert r1s.returncode in (0, 1), r1s.stdout + r1s.stderr

    # 全部批次均已提交，但因 first_conflict 仍为待仲裁，阶段必须停留在 review-1
    assert load_ledger(out_dir, "order-export")["phase"] == "review-1"
    # 人工仲裁 DOC_CONFLICT -> doc，自动清零并推进至 review-2
    rr = run_im(sample_repo, "resolve", "--id", first_conflict, "--decision", "doc", "--because", "以实现口径为准，稍后补文档")
    assert rr.returncode == 0, rr.stdout + rr.stderr
    assert load_ledger(out_dir, "order-export")["phase"] == "review-2"

    # 7. Round 2 需规全覆盖复核（中途改一次代码验证 R2→R1 脏项自动回检！）
    svc.write_text(_clean_impl_code("（R2 补强）"), encoding="utf-8")
    r2_backcheck_seen = False
    while True:
        r2n = run_im(sample_repo, "review-next", "--round", "2", "--json")
        data2 = json.loads(r2n.stdout)
        if not data2.get("items"):
            break
        sub2 = _make_match_submission(out_dir, "2", data2["items"])
        r2s = run_im(sample_repo, "review-submit", "--round", "2", "--batch", str(sub2), "--json")
        assert r2s.returncode in (0, 1), r2s.stdout + r2s.stderr
        res2 = json.loads(r2s.stdout)["result"]
        if res2.get("r1_backcheck_ids"):
            r2_backcheck_seen = True
            break
    assert r2_backcheck_seen, "Round 2 期间改了代码，应自动标脏并触发 Round 1 增量回检"
    assert load_ledger(out_dir, "order-export")["phase"] == "review-1"

    # 完成 Round 1 回检（可能超过 1 批）→ 进入 review-2 并放行至 polishing
    while load_ledger(out_dir, "order-export")["phase"] == "review-1":
        r1b_next = run_im(sample_repo, "review-next", "--round", "1", "--json")
        r1b_items = json.loads(r1b_next.stdout).get("items") or []
        if not r1b_items:
            break
        sub1b = _make_match_submission(out_dir, "1", r1b_items)
        assert run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(sub1b)).returncode in (0, 1)
    assert load_ledger(out_dir, "order-export")["phase"] == "review-2"
    # R2 已无待审且代码相对刚锁的 R1 快照无新变更 → review-next --round 2 直接推进 polishing
    assert run_im(sample_repo, "review-next", "--round", "2").returncode == 0
    assert load_ledger(out_dir, "order-export")["phase"] == "polishing"

    # 8. 规范精修阶段改动代码 → full check 过 5 关后应自动触发 delta-review！
    # （若本机无编译产物目录，arch 为 SKIPPED，用 --waive arch 演示合规放行；rules 若缺 checkstyle 则一并处理）
    svc.write_text(_clean_impl_code("（规范精修微调）"), encoding="utf-8")
    rf = run_im(
        sample_repo, "check", "--stage", "full",
        "--waive", "rules,arch", "--because", "单测夹具无 Maven target/classes，放行静态与字节码环境",
        "--json",
    )
    assert rf.returncode == 1, rf.stdout + rf.stderr
    rf_data = json.loads(rf.stdout)
    assert rf_data.get("delta_dirty_ids"), rf.stdout
    assert load_ledger(out_dir, "order-export")["phase"] == "delta-review"

    # 9. 执行轻量 delta 复核（可能超过 1 批）→ 重跑 full check（此时无新代码改动）→ finish！
    while load_ledger(out_dir, "order-export")["phase"] == "delta-review":
        rdn = run_im(sample_repo, "review-next", "--round", "delta", "--json")
        d_delta_items = json.loads(rdn.stdout).get("items") or []
        if not d_delta_items:
            break
        sub_delta = _make_match_submission(out_dir, "delta", d_delta_items)
        assert run_im(sample_repo, "review-submit", "--round", "delta", "--batch", str(sub_delta)).returncode in (0, 1)
    assert load_ledger(out_dir, "order-export")["phase"] == "polishing"

    rf2 = run_im(sample_repo, "check", "--stage", "full", "--json")
    assert rf2.returncode == 0, rf2.stdout + rf2.stderr

    rfin = run_im(sample_repo, "finish")
    assert rfin.returncode == 0, rfin.stdout + rfin.stderr
    assert "详细逻辑实现交付摘要" in rfin.stdout
    assert load_ledger(out_dir, "order-export")["phase"] == "done"


def test_no_convergence_circuit_breaker(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    # 直接切到 polishing 模拟 2 轮完全相同失败
    st = load_ledger(out_dir, "order-export")
    st["phase"] = "polishing"
    save_ledger(out_dir, st)

    # 代码仍有 stub/TODO，连跑 2 轮 full check 应在第 2 轮触发熔断
    r1 = run_im(sample_repo, "check", "--stage", "full")
    assert r1.returncode == 1 and "熔断" not in r1.stdout
    r2 = run_im(sample_repo, "check", "--stage", "full")
    assert r2.returncode == 1 and "熔断提醒" in r2.stdout


def test_amend_obligations_and_verify_gate(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0

    # 1. obligations --batch 补充自由格式条目
    extra = out_dir / "extra-ob.json"
    extra.write_text(json.dumps({
        "design": [{"section": "安全补充", "text": "导出文件链接 24 小时后过期"}],
        "spec": [{"section": "补充约束", "text": "单次导出上限 10 万行"}],
    }, ensure_ascii=False), encoding="utf-8")
    ro = run_im(sample_repo, "obligations", "--batch", str(extra))
    assert ro.returncode == 0 and "详设 +1" in ro.stdout and "需规 +1" in ro.stdout

    # 2. amend 登记延期 TODO + 新增文件 + 契约变更
    helper = sample_repo / "src/main/java/com/demo/export/ExportHelper.java"
    helper.write_text("package com.demo.export;\npublic class ExportHelper {}\n", encoding="utf-8")
    ra = run_im(
        sample_repo, "amend",
        "--add-file", "src/main/java/com/demo/export/ExportHelper.java", "--reason", "拆出辅助类",
        "--defer", "T001", "--because", "用户同意暂缓实现",
    )
    assert ra.returncode == 0, ra.stdout + ra.stderr
    st = load_ledger(out_dir, "order-export")
    assert "T001" in st["deferred_todos"]
    assert any(e["path"].endswith("ExportHelper.java") for e in st["extra_files"])

    # 3. review-submit 编造 quote 必须 exit 2 整批拒收且不落账
    st["phase"] = "review-1"
    save_ledger(out_dir, st)
    rn = run_im(sample_repo, "review-next", "--round", "1", "--json")
    ids = json.loads(rn.stdout)["items"]
    bad_sub = out_dir / "bad-sub.json"
    bad_sub.write_text(json.dumps({
        "round": "1",
        "items": [{
            "item_id": iid,
            "verdict": "MATCH",
            "evidence": [{"file": "src/main/java/com/demo/export/ExportServiceImpl.java", "line_start": 1, "line_end": 3, "quote": "FABRICATED_CODE_XYZ"}],
            "detail": "编造证据",
        } for iid in ids],
    }), encoding="utf-8")
    rs = run_im(sample_repo, "review-submit", "--round", "1", "--batch", str(bad_sub))
    assert rs.returncode == 2 and "盘面验真失败" in rs.stdout
    assert load_ledger(out_dir, "order-export")["reviews"]["1"]["verdicts"] == {}

    # 4. verify_gate 真实命令（失败→FAIL，通过→PASS）
    from im.gates import FAIL, PASS, verify_gate
    vf = verify_gate(sample_repo, load_ledger(out_dir, "order-export"), test_cmd="echo 'AssertionError' && exit 1")
    assert vf.status == FAIL and vf.items[0].rule == "REGRESSION_TEST"
    vp = verify_gate(sample_repo, load_ledger(out_dir, "order-export"), test_cmd="true")
    assert vp.status == PASS


def test_workspace_agentspace_isolation_separate_from_repo(sample_repo: Path, tmp_path: Path):
    """在独立工作空间目录运行 im.py 操作另一目标仓库时，骨架交接与全部产物都在工作空间 docs/agentspace/ 下。"""
    import shutil

    workspace = tmp_path / "agent-workspace"
    workspace.mkdir()
    ws_out = default_out_dir(workspace)
    # 将上游骨架台账移到独立工作空间的 docs/agentspace/code-skeleton-generator/，确保目标仓下无 docs/agentspace
    shutil.move(
        str(sample_repo / "docs" / "agentspace" / "code-skeleton-generator"),
        str(workspace / "docs" / "agentspace" / "code-skeleton-generator"),
    )
    (sample_repo / "docs" / "agentspace").rmdir()

    # 未初始化时只读 status 不凭空创建目录
    r0 = run_im(sample_repo, "status", cwd=workspace)
    assert r0.returncode == 2
    assert not ws_out.exists()

    # init / plan / next / review-next 全部落盘在 workspace 下，目标仓内无残留
    r_init = run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export", "--json", cwd=workspace)
    assert r_init.returncode == 0, r_init.stdout + r_init.stderr
    assert Path(json.loads(r_init.stdout)["out_dir"]) == ws_out
    assert (ws_out / "features" / "order-export.json").is_file()
    assert (ws_out / "rules-brief-order-export.md").is_file()
    assert (ws_out / "im.log").is_file()
    assert not (sample_repo / "docs" / "agentspace").exists()
    assert not (sample_repo / ".agent" / "code-implementer").exists()

    # 显式 -o 覆盖（即便从仓库子目录执行，也精准命中工作空间产物目录）
    sub_cwd = sample_repo / "src"
    plan_p = ws_out / "reuse-plan.json"
    plan_p.write_text(json.dumps({
        "batches": [{
            "id": "B01",
            "title": "导出主逻辑",
            "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"],
            "todos": ["T001"],
            "reuse": [{"symbol": "DateUtils.today", "path": "src/main/java/com/demo/util/DateUtils.java"}],
        }]
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    assert run_im(sample_repo, "plan", "--batch", str(plan_p), "-o", str(ws_out), cwd=sub_cwd).returncode == 1
    assert run_im(sample_repo, "plan", "--approve", "--because", "同意", "-o", str(ws_out), cwd=sub_cwd).returncode == 0
    rn = run_im(sample_repo, "next", "-o", str(ws_out), "--json", cwd=sub_cwd)
    assert rn.returncode == 0, rn.stdout + rn.stderr
    brief_p = Path(json.loads(rn.stdout)["brief"])
    assert brief_p.is_file() and brief_p.is_relative_to(ws_out)
    assert not (sub_cwd / "docs").exists()

    # 进入 review-1 并验证独立复核 prompt 与结果路径全部指向 workspace 产物目录（不会因跨目录 relative_to 报错）
    st = load_ledger(ws_out, "order-export")
    st["phase"] = "review-1"
    save_ledger(ws_out, st)
    rrev = run_im(sample_repo, "review-next", "--round", "1", "-o", str(ws_out), "--json", cwd=sub_cwd)
    assert rrev.returncode == 0, rrev.stdout + rrev.stderr
    rev_data = json.loads(rrev.stdout)
    assert Path(rev_data["prompt"]).is_file() and Path(rev_data["prompt"]).is_relative_to(ws_out)
    assert Path(rev_data["result_path"]).is_relative_to(ws_out)


def test_contract_skill_md_and_no_banned_hedge_word():
    skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    # 每个子命令都在 SKILL.md 中有文档
    subparser_action = next(a for a in build_parser()._actions if hasattr(a, "choices") and isinstance(a.choices, dict))
    for cmd in subparser_action.choices:
        assert f"im.py {cmd}" in skill_md, f"SKILL.md 漏写子命令 im.py {cmd}"
    for token in ("next_step:", "| 0 |", "| 1 |", "| 2 |", "docs/agentspace/code-implementer", "-o/--output-dir", "impl-reviewer"):
        assert token in skill_md, token

    # 提示词铁律：SKILL.md、agents/、references/ 绝不出现「假设」
    banned = "假设"
    for p in [SKILL_ROOT / "SKILL.md", *(SKILL_ROOT / "agents").glob("*.md"), *(SKILL_ROOT / "references").glob("*.md")]:
        txt = p.read_text(encoding="utf-8")
        assert banned not in txt, f"{p.name} 出现禁用弱化词"
