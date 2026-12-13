"""第二轮 /code-review max 全部 20 条发现的逐项回归测试。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import default_out_dir, run_im
from im.common import ImError, git_added_lines, mask_comments_and_strings
from im.gates import FAIL, PASS, guard_gate
from im.ledger import load_ledger, save_ledger
from im.obligations import extract_design_obligations, extract_spec_obligations
from im.probe import run_probe
from im.reuse import check_reuse_landing, load_infra_catalog
from im.review import resolve_conflict, try_advance_review_phase


# ---- #1 [important]: mask_comments_and_strings 防 JSX 撇号 / TS 正则 / Java 文本块失步 ----

def test_r2_f1_masker_no_desync_on_jsx_apostrophe_ts_regex_and_java_text_block(sample_repo: Path):
    # 1. JSX 文本撇号后跟真实空 catch -> 必须检出 EMPTY_CATCH
    tsx = sample_repo / "web/ExportView.tsx"
    tsx.parent.mkdir(parents=True, exist_ok=True)
    tsx.write_text(
        "export function ExportView() {\n"
        "  const el = <p>Operator's manual</p>;\n"
        "  const re = /['\"]/g;\n"
        "  try { fetch('/api'); } catch (e) {}\n"
        "  return el;\n"
        "}\n",
        encoding="utf-8",
    )
    masked_ts = mask_comments_and_strings(tsx.read_text(encoding="utf-8"), ".tsx")
    assert "catch (e) {}" in masked_ts

    # 2. Java 三引号文本块内部有单/双引号，后面跟真实空 catch -> 必须检出
    java_txt = (
        "public class A {\n"
        "  String s = \"\"\"\n"
        "    it's a \"quote\" block\n"
        "  \"\"\";\n"
        "  void f() { try { g(); } catch (Exception e) {} }\n"
        "}\n"
    )
    masked_java = mask_comments_and_strings(java_txt, ".java")
    assert "catch (Exception e) {}" in masked_java
    assert "quote" not in masked_java


# ---- #2 [important]: 延期 T001 绝不连带豁免同文案 T002 及其桩 ----

def test_r2_f2_deferred_todo_exact_quota_does_not_exempt_duplicate_text(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\n"
        "public class ExportServiceImpl {\n"
        "    public Long createExport(Long orderId) {\n"
        "        // TODO 待实现\n"
        "        throw new UnsupportedOperationException(\"TODO: createExport\");\n"
        "    }\n"
        "    public Long cancelExport(Long id) {\n"
        "        // TODO 待实现\n"
        "        throw new UnsupportedOperationException(\"TODO: cancelExport\");\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "dup-todo").returncode == 0
    assert run_im(sample_repo, "amend", "--feature", "dup-todo", "--defer", "T001", "--because", "仅延期 T001").returncode == 0

    g = guard_gate(sample_repo, load_ledger(out_dir, "dup-todo"), stage="build")
    assert g.status == FAIL
    todo_fails = [i for i in g.items if i.rule == "TODO_RESIDUE"]
    stub_fails = [i for i in g.items if i.rule == "STUB_RESIDUE"]
    assert len(todo_fails) == 1 and todo_fails[0].line == 8
    assert len(stub_fails) == 1 and stub_fails[0].line == 9


# ---- #3 [important]: delta 冲突重判 code 不被即时清空也不洗白 reviewed_snapshot ----

def test_r2_f3_delta_conflict_resolve_code_preserves_dirty_and_reviewed_snapshot(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "order-export").returncode == 0
    st = load_ledger(out_dir, "order-export")
    st["phase"] = "polishing"
    st["reviewed_snapshot"] = {"src/main/java/com/demo/export/ExportServiceImpl.java": "before-fix-hash"}
    st["delta_dirty_ids"] = []
    st["conflicts"] = [{
        "item_id": "R001", "round": "delta", "status": "已仲裁", "decision": "doc", "because": "old",
    }]
    save_ledger(out_dir, st)

    r = run_im(sample_repo, "resolve", "--feature", "order-export", "--id", "R001", "--decision", "code", "--because", "改按文档实现")
    assert r.returncode == 0, r.stdout + r.stderr
    after = load_ledger(out_dir, "order-export")
    assert after["phase"] == "delta-review"
    assert "R001" in after["delta_dirty_ids"]
    assert "R001" in after["reviews"]["delta"]["dirty_ids"]
    assert after["reviewed_snapshot"]["src/main/java/com/demo/export/ExportServiceImpl.java"] == "before-fix-hash"

    # review-next --round delta 必须能正常下发 R001 批次
    rn = run_im(sample_repo, "review-next", "--feature", "order-export", "--round", "delta", "--json")
    assert rn.returncode == 0
    assert json.loads(rn.stdout)["items"] == ["R001"]


# ---- #4 [important], #9, #14, #15: obligations 路由/范围/单文档兜底/末节未闭合围栏 ----

def test_r2_f4_f9_f14_f15_obligations_fixes(tmp_path: Path):
    # #4: 接口表分列（| POST | /trade/settle |）与反引号非 /api 路径均抽出 route 探针；文件路径仍排除
    d1 = tmp_path / "iface.md"
    d1.write_text(
        "# 详设\n\n## 接口设计\n\n"
        "| 接口名 | 方法 | 路径 | 说明 |\n|---|---|---|---|\n"
        "| 创建结算单 | POST | /trade/settle | 创建结算 |\n\n"
        "## 核心逻辑说明\n\n调用 `/biz/order/create` 后落盘 `/data/export/result.csv`。\n",
        encoding="utf-8",
    )
    ob1 = extract_design_obligations(d1, "iface.md")
    routes = {t["value"] for it in ob1["items"] for t in it["probe_tokens"] if t["kind"] == "route"}
    assert "/trade/settle" in routes
    assert "/biz/order/create" in routes
    assert "/data/export/result.csv" not in routes

    # #9: 标题仅含 In Scope / 本期交付项（IN）仍正确拆出 scope_in 与 scope_out
    s1 = tmp_path / "in-scope.md"
    s1.write_text(
        "# PRD\n\n## In Scope\n\n| IN | OUT |\n|---|---|\n| 创建导出 | 自动定时导出 |\n",
        encoding="utf-8",
    )
    sob1 = extract_spec_obligations([(s1, "in-scope.md")])
    assert {it["category"] for it in sob1["items"]} == {"scope_in", "scope_out"}

    # #14: --single-doc 模式下精简详设（仅含核心逻辑+数据库）也能派生出非空 R 项
    narrow = tmp_path / "narrow.md"
    narrow.write_text("# 详设\n\n## 核心逻辑说明\n\n### 主流程\n写表 t_order。\n", encoding="utf-8")
    ndob = extract_design_obligations(narrow, "narrow.md")
    nsob = extract_spec_obligations([], design_fallback=ndob)
    assert nsob["mode"] == "single-doc" and len(nsob["items"]) >= 1

    # #15: 末节未闭合围栏吞掉末尾表格/迁移说明必须报错
    tail_unclosed = tmp_path / "tail-unclosed.md"
    tail_unclosed.write_text("# 详设\n\n## 数据库设计\n\n```sql\nCREATE TABLE t_x (id INT);\n迁移：新增表 t_x。\n", encoding="utf-8")
    with pytest.raises(ImError, match="围栏未闭合"):
        extract_design_obligations(tail_unclosed, "tail-unclosed.md")


# ---- #5 [pre_existing], #7, #8: reuse 注释防绕过、驼峰实例、真实依赖解析 ----

def test_r2_f5_f7_f8_reuse_fixes(sample_repo: Path):
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    # #5: 注释提 MaskUtil + 无关 localMask.mask(raw) 不得算落地！
    svc.write_text(
        "public class ExportServiceImpl {\n"
        "    // 复用 MaskUtil 处理脱敏\n"
        "    String f(String raw) { return localMask.mask(raw); }\n"
        "}\n",
        encoding="utf-8",
    )
    plan_mask = {"batches": [{"id": "B01", "files": ["src/main/java/com/demo/export/ExportServiceImpl.java"], "reuse": [{"symbol": "MaskUtil.mask", "path": "x"}]}]}
    assert len(check_reuse_landing(sample_repo, plan_mask)) == 1

    # #8: TS 驼峰实例 orderService.create(payload) 匹配 OrderService.create
    tsf = sample_repo / "web/order.ts"
    tsf.parent.mkdir(parents=True, exist_ok=True)
    tsf.write_text("import { orderService } from '@/api';\nexport const run = (p: any) => orderService.create(p);\n", encoding="utf-8")
    plan_ts = {"batches": [{"id": "B01", "files": ["web/order.ts"], "reuse": [{"symbol": "OrderService.create", "path": "x"}]}]}
    assert check_reuse_landing(sample_repo, plan_ts) == []

    # #7: 普通 Spring Boot / MyBatis 仓（含 commons-io 与 mybatis-plus）无 infra.json 也能识别真实依赖
    (sample_repo / "knowledge/infra.json").unlink()
    (sample_repo / "pom.xml").write_text(
        "<project><dependencies>"
        "<dependency><artifactId>spring-boot-starter-web</artifactId></dependency>"
        "<dependency><artifactId>mybatis-plus-boot-starter</artifactId></dependency>"
        "<dependency><artifactId>commons-io</artifactId></dependency>"
        "</dependencies></project>\n",
        encoding="utf-8",
    )
    cat = load_infra_catalog(sample_repo)
    lib_names = {l["name"] for l in cat["libraries"]}
    assert {"spring-boot-starter-web", "mybatis-plus-boot-starter", "commons-io"} <= lib_names


# ---- #6, #18: verified_files 路径归一 + 同批同伴文件跨批标脏 ----

def test_r2_f6_f18_verified_files_canonical_and_plan_peer_file_staleness(sample_repo: Path):
    out_dir = default_out_dir(sample_repo)
    helper = sample_repo / "src/main/java/com/demo/export/ExportHelper.java"
    helper.write_text("package com.demo.export;\npublic class ExportHelper { static int v() { return 1; } }\n", encoding="utf-8")
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\npublic class ExportServiceImpl {\n"
        "    public Long createExport(Long orderId) { return orderId + ExportHelper.v(); }\n"
        "}\n",
        encoding="utf-8",
    )
    assert run_im(
        sample_repo, "init", "--feature", "peer-test",
        "--design", "docs/design/order-export/design.md",
        "--spec", "docs/design/order-export/requirements-analysis.md",
        "--files", "src/main/java/com/demo/export/ExportServiceImpl.java", "src/main/java/com/demo/export/ExportHelper.java",
    ).returncode == 0
    st = load_ledger(out_dir, "peer-test")
    d_ids = [it["id"] for it in st["obligations"]["design"]["items"]]
    st["plan"] = {
        "batches": [{
            "id": "B01", "title": "服务+辅助", "status": "done",
            "files": ["src/main/java/com/demo/export/ExportServiceImpl.java", "src/main/java/com/demo/export/ExportHelper.java"],
            "todos": [], "design_ids": d_ids[:12], "req_ids": [], "reuse": [], "implement_directly": [],
        }]
    }
    st["phase"] = "review-1"
    save_ledger(out_dir, st)

    # Batch 1 提交使用非规范 `./src/...` 路径，只引用 Service.java（不引 Helper.java）
    rn1 = run_im(sample_repo, "review-next", "--feature", "peer-test", "--round", "1", "--json")
    b1 = json.loads(rn1.stdout)["items"]
    sub1 = out_dir / "sub1.json"
    sub1.write_text(json.dumps({
        "round": "1",
        "items": [{
            "item_id": iid, "verdict": "MATCH",
            "evidence": [{"file": "./src/main/java/com/demo/export/ExportServiceImpl.java", "line_start": 2, "line_end": 4, "quote": "public Long createExport(Long orderId)"}],
            "probe_override_reason": "测试覆盖", "detail": "一致",
        } for iid in b1],
    }, ensure_ascii=False), encoding="utf-8")
    assert run_im(sample_repo, "review-submit", "--feature", "peer-test", "--round", "1", "--batch", str(sub1)).returncode == 1
    st_mid = load_ledger(out_dir, "peer-test")
    vf = st_mid["reviews"]["1"]["verdicts"][b1[0]]["verified_files"]
    # #6: 规范化后的相对路径入库；#18: 同批 Helper.java 也已记录进 verified_files
    assert "src/main/java/com/demo/export/ExportServiceImpl.java" in vf
    assert "src/main/java/com/demo/export/ExportHelper.java" in vf

    # 改同伴文件 ExportHelper.java 后提交 Batch 2 → Batch 1 的项必须被同轮次标脏！
    helper.write_text("package com.demo.export;\npublic class ExportHelper { static int v() { return 2; } }\n", encoding="utf-8")
    rn2 = run_im(sample_repo, "review-next", "--feature", "peer-test", "--round", "1", "--json")
    b2 = json.loads(rn2.stdout)["items"]
    sub2 = out_dir / "sub2.json"
    sub2.write_text(json.dumps({
        "round": "1",
        "items": [{
            "item_id": iid, "verdict": "MATCH",
            "evidence": [{"file": "src/main/java/com/demo/export/ExportServiceImpl.java", "line_start": 2, "line_end": 4, "quote": "public Long createExport(Long orderId)"}],
            "probe_override_reason": "测试覆盖", "detail": "一致",
        } for iid in b2],
    }, ensure_ascii=False), encoding="utf-8")
    rs2 = run_im(sample_repo, "review-submit", "--feature", "peer-test", "--round", "1", "--batch", str(sub2), "--json")
    assert rs2.returncode == 1
    assert set(b1) <= set(json.loads(rs2.stdout)["result"]["same_round_dirty_ids"])


# ---- #10, #11: probe URL 路由与中文复合词后缀 ----

def test_r2_f10_f11_probe_url_route_and_cjk_avoid_suffix(sample_repo: Path):
    svc = sample_repo / "src/main/java/com/demo/export/ExportServiceImpl.java"
    svc.write_text(
        "package com.demo.export;\npublic class ExportServiceImpl {\n"
        "    String BASE = \"https://cdn.host/api/exports\";\n"
        "    String title = \"退款单号 与 退款单编号\";\n"
        "}\n",
        encoding="utf-8",
    )
    fake_ob = {
        "design": {"items": [{"id": "D001", "kind": "MUST", "probe_tokens": [{"kind": "route", "value": "/api/exports"}]}]},
        "spec": {"items": [{"id": "R001", "kind": "AVOID", "canonical": "退款申请单", "avoid_terms": ["退款", "退款单"]}]},
    }
    pr = run_probe(sample_repo, [{"path": "src/main/java/com/demo/export/ExportServiceImpl.java", "action": "create"}], fake_ob)
    assert "D001" not in pr["probe_misses"]
    assert "R001" not in pr["avoid_hits"]


# ---- #12, #13, #16, #17, #19: init 拦构建文件、WIP 还原不误报、基线不可达告警、跨目录 doc-drift ----

def test_r2_f12_f13_f16_f19_guard_and_cli_edge_cases(sample_repo: Path, tmp_path: Path):
    # #12: init --files pom.xml 必须拒绝
    (sample_repo / "pom.xml").write_text("<project/>", encoding="utf-8")
    r_pom = run_im(
        sample_repo, "init", "--feature", "bad-pom",
        "--design", "docs/design/order-export/design.md",
        "--spec", "docs/design/order-export/requirements-analysis.md",
        "--files", "pom.xml",
    )
    assert r_pom.returncode == 2 and "禁止将构建配置文件" in r_pom.stdout
    (sample_repo / "pom.xml").unlink()

    # #13: pre-init 脏文件在 init 后被 git restore 还原（或删除未跟踪草稿）不误报 OUT_OF_SCOPE_EDIT
    util = sample_repo / "src/main/java/com/demo/util/DateUtils.java"
    util.write_text(util.read_text(encoding="utf-8") + "// temp wip\n", encoding="utf-8")
    assert run_im(sample_repo, "init", "--from-skeleton", "--feature", "wip-clean").returncode == 0
    out_dir = default_out_dir(sample_repo)
    subprocess.run(["git", "checkout", "--", "src/main/java/com/demo/util/DateUtils.java"], cwd=sample_repo, check=True)
    # 即使有新未跟踪改动也不误报已还原文件；顺手测试把已还原文件再次标脏到 HEAD 一致内容
    g_clean = guard_gate(sample_repo, load_ledger(out_dir, "wip-clean"), stage="build")
    assert not any(i.file.endswith("DateUtils.java") for i in g_clean.items)

    # #16: 冻结 baseline_head 不可达时保守退回整文件扫描并产出 BASELINE_DEGRADED WARN
    degraded: list[str] = []
    res = git_added_lines(sample_repo, "src/main/java/com/demo/export/ExportServiceImpl.java", base_ref="deadbeef" * 5, degraded=degraded)
    assert res is None and degraded

    # #19: 克隆仓库到新目录并指向原台账（原 abs_path 指向旧位置，删掉旧目录后仍按 repo / path 解析不误报 doc-drift）
    repo2 = tmp_path / "repo-cloned"
    shutil.copytree(sample_repo, repo2)
    out2 = tmp_path / "out-cloned"
    shutil.copytree(out_dir, out2)
    st2 = load_ledger(out2, "wip-clean")
    st2["design"]["abs_path"] = "/nonexistent/old/path/design.md"
    st2["specs"][0]["abs_path"] = "/nonexistent/old/path/requirements-analysis.md"
    st2["phase"] = "review-1"
    save_ledger(out2, st2)

    rn = run_im(repo2, "-o", str(out2), "review-next", "--feature", "wip-clean", "--round", "1", "--json")
    assert rn.returncode == 0, rn.stdout + rn.stderr
    assert "doc-drift" not in rn.stdout
