"""测试复用清单加载/降级扫描、reuse-plan 校验、guard 反作弊、白名单与契约漂移拦截。"""
from __future__ import annotations

import json
from pathlib import Path

from conftest import default_out_dir, run_im
from im.gates import FAIL, PASS, guard_gate
from im.ledger import load_ledger
from im.reuse import load_infra_catalog


def _init_and_approve(repo: Path) -> dict:
    out_dir = default_out_dir(repo)
    r = run_im(repo, "init", "--from-skeleton", "--feature", "order-export", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    plan_file = out_dir / "reuse-plan.json"
    plan_file.write_text(json.dumps({
        "batches": [{
            "id": "B01",
            "title": "导出主逻辑",
            "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"],
            "todos": ["T001"],
            "design_ids": ["D001"],
            "req_ids": ["R001"],
            "reuse": [{
                "symbol": "DateUtils.today",
                "path": "src/main/java/com/demo/util/DateUtils.java",
                "usage": "生成日期前缀",
            }],
            "implement_directly": [{"what": "判重状态检查", "reason": "本领域强相关"}],
        }]
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    r2 = run_im(repo, "plan", "--batch", str(plan_file), "--json")
    assert r2.returncode == 1, r2.stdout + r2.stderr
    r3 = run_im(repo, "plan", "--approve", "--because", "同意按 B01 实施", "--json")
    assert r3.returncode == 0, r3.stdout + r3.stderr
    return load_ledger(out_dir, "order-export")


def test_infra_fallback_scan_when_no_wiki(sample_repo: Path):
    (sample_repo / "knowledge/infra.json").unlink()
    cat = load_infra_catalog(sample_repo)
    assert "降级目录扫描" in cat["source"]
    assert any(it["symbol"] == "DateUtils" for it in cat["items"])


def test_plan_rejects_unclaimed_todo_and_missing_reuse_path(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    bad_plan = out_dir / "bad-plan.json"
    bad_plan.write_text(json.dumps({
        "batches": [{
            "id": "B01",
            "title": "缺认领且假复用路径",
            "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"],
            "todos": [],
            "reuse": [{"symbol": "FakeUtil.go", "path": "src/main/java/com/demo/util/FakeUtil.java"}],
        }]
    }), encoding="utf-8")
    r = run_im(sample_repo, "plan", "--batch", str(bad_plan))
    assert r.returncode == 2
    assert "未被任何批次认领" in r.stdout
    assert "声明复用的文件不存在" in r.stdout


def test_guard_blocks_stub_suppress_empty_catch_contract_drift_and_unlanded_reuse(sample_repo: Path):
    st = _init_and_approve(sample_repo)
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"

    # 1. 骨架原样（含 TODO 与 stub）-> guard FAIL
    g0 = guard_gate(sample_repo, st, batch_id="B01", stage="build")
    assert g0.status == FAIL
    assert {"TODO_RESIDUE", "STUB_RESIDUE"} <= {i.rule for i in g0.items}

    # 2. 加 @SuppressWarnings、空 catch、改坏公共签名、且未调用声明的 DateUtils -> 全部被拦！
    svc.write_text(
        "package com.demo.export;\n"
        "@SuppressWarnings(\"all\")\n"
        "public class ExportServiceImpl {\n"
        "    public String createExport(Long orderId) {\n"
        "        try { return String.valueOf(orderId); } catch (Exception e) { }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    g1 = guard_gate(sample_repo, st, stage="full")
    rules_hit = {i.rule for i in g1.items if not i.warn}
    assert {"ANTI_SUPPRESS", "EMPTY_CATCH", "CONTRACT_DRIFT", "REUSE_UNLANDED"} <= rules_hit

    # 3. 擅改计划外文件 & 构建文件 -> 拦截
    (sample_repo / "pom.xml").write_text("<project/>", encoding="utf-8")
    (sample_repo / "src/main/java/com/demo/util/DateUtils.java").write_text("// touched\n", encoding="utf-8")
    g2 = guard_gate(sample_repo, st, stage="full")
    rules_hit2 = {i.rule for i in g2.items if not i.warn}
    assert "BUILD_FILE_TOUCHED" in rules_hit2
    assert "OUT_OF_SCOPE_EDIT" in rules_hit2

    # 清理计划外修改，恢复合规代码（保留签名 + 真实调用 DateUtils.today() + 无抑制/空 catch）
    (sample_repo / "pom.xml").unlink()
    import subprocess
    subprocess.run(["git", "checkout", "--", "src/main/java/com/demo/util/DateUtils.java"], cwd=sample_repo, check=True)
    svc.write_text(
        "package com.demo.export;\n\n"
        "import com.demo.util.DateUtils;\n\n"
        "/** 订单导出服务实现。 */\n"
        "public class ExportServiceImpl {\n"
        "    /** 创建导出任务。 */\n"
        "    public Long createExport(Long orderId) {\n"
        "        // 按需规与详设使用公共工具生成日期前缀\n"
        "        String day = DateUtils.today();\n"
        "        return orderId + day.length();\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    g3 = guard_gate(sample_repo, st, stage="full")
    assert g3.status == PASS, [i.msg for i in g3.items]
