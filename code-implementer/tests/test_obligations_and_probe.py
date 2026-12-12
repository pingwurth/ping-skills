"""测试义务账本解析、确定性硬探针与复核盘面 quote 验真。"""
from __future__ import annotations

from pathlib import Path

from im.obligations import extract_design_obligations, extract_spec_obligations
from im.probe import run_probe, verify_evidence_list


def test_design_and_spec_obligations_parse_and_ignore_fenced_headings(sample_repo: Path):
    design_p = sample_repo / "docs/design/order-export/design.md"
    spec_p = sample_repo / "docs/design/order-export/requirements-analysis.md"

    dob = extract_design_obligations(design_p, "docs/design/order-export/design.md")
    sob = extract_spec_obligations([(spec_p, "docs/design/order-export/requirements-analysis.md")], design_fallback=dob)

    # 围栏代码块里的 ## 伪标题绝对不能被切进章节
    sec_titles = [s["title"] for s in dob["sections"]]
    assert not any("围栏内的伪标题" in t for t in sec_titles)

    d_cats = {it["category"] for it in dob["items"]}
    assert {"interface", "signature", "netcall", "core_logic", "state_transition", "database", "cache", "ui", "tdd_case", "decision"} <= d_cats

    # 探针字面量应抽到路由、表名、缓存键、权限串
    all_toks = {(t["kind"], t["value"]) for it in dob["items"] for t in it["probe_tokens"]}
    assert ("route", "/api/exports") in all_toks
    assert ("table", "t_export_task") in all_toks
    assert ("cache_key", "demo:export:progress") in all_toks
    assert ("permission", "export:run") in all_toks

    # 需规应区分 IN(MUST) / OUT / AVOID / DEFERRED
    r_kinds = {it["kind"] for it in sob["items"]}
    assert {"MUST", "OUT", "AVOID", "DEFERRED"} <= r_kinds
    avoid_item = next(it for it in sob["items"] if it["kind"] == "AVOID")
    assert "导出流水" in avoid_item["avoid_terms"] and "export_flow" in avoid_item["avoid_terms"]


def test_single_doc_mode_derives_round2_obligations(sample_repo: Path):
    design_p = sample_repo / "docs/design/order-export/design.md"
    dob = extract_design_obligations(design_p, "docs/design/order-export/design.md")
    sob = extract_spec_obligations([], design_fallback=dob)
    assert sob["mode"] == "single-doc"
    assert len(sob["items"]) >= 3
    assert all(it["id"].startswith("R") for it in sob["items"])


def test_probe_catches_missing_literals_and_avoid_terms(sample_repo: Path):
    design_p = sample_repo / "docs/design/order-export/design.md"
    spec_p = sample_repo / "docs/design/order-export/requirements-analysis.md"
    dob = extract_design_obligations(design_p, "docs/design/order-export/design.md")
    sob = extract_spec_obligations([(spec_p, "docs/design/order-export/requirements-analysis.md")])

    # 写入一段带禁用别名 export_flow 且漏掉 /api/exports 与 export:run 的实现
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\npublic class ExportServiceImpl {\n"
        "    // export_flow 注释\n"
        "    public Long createExport(Long orderId) {\n"
        "        String sql = \"INSERT INTO t_export_task\";\n"
        "        return orderId;\n"
        "    }\n}\n",
        encoding="utf-8",
    )

    probe = run_probe(sample_repo, [{"path": "src/main/java/com/demo/export/ExportServiceImpl.java", "action": "create"}], {"design": dob, "spec": sob})
    assert probe["miss_count"] >= 2
    assert probe["avoid_hit_count"] == 1
    missed_vals = {t["value"] for lst in probe["probe_misses"].values() for t in lst}
    assert "/api/exports" in missed_vals
    assert "export:run" in missed_vals
    assert "t_export_task" not in missed_vals


def test_verify_evidence_rejects_fabricated_quote_and_unexplained_probe_miss(sample_repo: Path):
    rel = "src/main/java/com/demo/export/ExportServiceImpl.java"
    # 1. 空 evidence 标 MATCH -> 拒绝
    errs = verify_evidence_list(sample_repo, "D001", "MATCH", [], [], "")
    assert any("至少 1 条" in e for e in errs)

    # 2. 编造不存在于磁盘对应行的 quote -> 拒绝
    errs2 = verify_evidence_list(
        sample_repo, "D001", "MATCH",
        [{"file": rel, "line_start": 1, "line_end": 5, "quote": "nonExistentMethodCall(409)"}],
        [], "",
    )
    assert any("盘面验真失败" in e for e in errs2)

    # 3. 真实存在但带 PROBE_MISS 却未写 override 说明 -> 拒绝
    errs3 = verify_evidence_list(
        sample_repo, "D001", "MATCH",
        [{"file": rel, "line_start": 15, "line_end": 18, "quote": "public Long createExport(Long orderId)"}],
        [{"kind": "route", "value": "/api/exports"}], "",
    )
    assert any("probe_override_reason" in e for e in errs3)

    # 4. 真实 quote + 合理解释 -> 通过
    errs4 = verify_evidence_list(
        sample_repo, "D001", "MATCH",
        [{"file": rel, "line_start": 15, "line_end": 18, "quote": "public Long createExport(Long orderId)"}],
        [{"kind": "route", "value": "/api/exports"}], "路由注解位于独立 Controller 中由注解拼接",
    )
    assert errs4 == []
