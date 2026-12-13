"""测试夹具：PRD / ledger.json / kw-workspace.json / cards index 的最小样例。"""
from __future__ import annotations

import json
from pathlib import Path

PRD_TEXT = """# 订单导出 PRD

## 背景
运营侧需要把订单批量导出为 Excel 文件用于对账。

## 功能需求
R01 用户在订单列表点击「导出订单」按钮，选择时间范围后创建导出任务。
R02 任务完成后可下载文件，文件保留 7 天。

## 验收标准
- 发起导出后 60 秒内生成文件并可下载
"""

LEDGER_DOC = {
    "kw_version": "0.4.0",
    "ontology_version": 1,
    "call_depth": 2,
    "nodes": [
        {"id": "feature:order-export", "type": "feature", "name": "订单导出"},
        {"id": "domain:trade", "type": "domain", "name": "交易"},
        {"id": "contract_method:OrderController.export", "type": "contract_method",
         "name": "OrderController.export", "path": "backend/order/src/main/java/com/x/OrderController.java"},
        {"id": "contract_method:FileClient.upload", "type": "contract_method",
         "name": "FileClient.upload", "path": "backend/file/src/main/java/com/x/FileClient.java"},
    ],
    "edges": [
        {"from": "feature:order-export", "to": "contract_method:OrderController.export", "rel": "part_of",
         "evidence": [["backend/order/src/main/java/com/x/OrderController.java", 10, 10]], "provenance": "declared"},
        {"from": "contract_method:OrderController.export", "to": "contract_method:FileClient.upload", "rel": "consumes",
         "evidence": [["backend/order/src/main/java/com/x/OrderController.java", 42, 42]], "provenance": "inferred",
         "elsewhere": ["repo-b:FileService"]},
    ],
    "features": {
        "order-export": {"title": "订单导出", "digest": "", "systems": ["backend/order"], "domain": "交易", "edges": 2},
    },
    "unresolved": [],
}

WORKSPACE_DOC = {
    "name": "ws",
    "domains": [{"id": "trade", "name": "交易"}],
    "vocab": {"订单导出": ["导出订单"]},
    "repos": [{"id": "repo-b", "path": "../repo-b"}],
    "identity": {},
    "rules": [],
}

CARDS_INDEX = """# 知识卡片 · 索引

每张卡开头的标签与卡片的位置，一张一行；文末按标签反查。

| 卡片 | 标题 | 标签 | 位置 |
|---|---|---|---|
| `order-export` | 订单导出 | 交易、导出 | [order-export.md](cards/order-export.md) |

## 标签 → 卡片

- 交易：[`order-export`](cards/order-export.md)
"""


def setup_repo(tmp: Path, prd_text: str = PRD_TEXT, with_kb: bool = True) -> Path:
    repo = tmp / "repo"
    (repo / "docs" / "prd").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "prd" / "order-export.md").write_text(prd_text, encoding="utf-8")
    if with_kb:
        (repo / "knowledge").mkdir(exist_ok=True)
        (repo / "knowledge" / "ledger.json").write_text(json.dumps(LEDGER_DOC, ensure_ascii=False, indent=2), encoding="utf-8")
        (repo / "kw-workspace.json").write_text(json.dumps(WORKSPACE_DOC, ensure_ascii=False, indent=2), encoding="utf-8")
        (repo / "knowledge" / "cards").mkdir(parents=True, exist_ok=True)
        (repo / "knowledge" / "cards" / "index.md").write_text(CARDS_INDEX, encoding="utf-8")
    return repo


PLAN_DRAFT = """# order-export 需求拆解计划

状态: Draft

## 影响面摘要

见 impact/order-export.md 与 review/order-export.md（命中功能 1、命中模块 2、跨仓 1 处）。

## 子特性拆解

### SF-01: 导出任务编排
- 范围: backend/order
- 依赖: 无
- 风险: 中
- 复杂度: 中
- 验收口径: 发起导出后 60 秒内生成文件并可在任务列表下载，失败时任务状态标记失败并可重试。

### SF-02: 跨仓文件对接
- 范围: backend/file
- 依赖: SF-01
- 风险: 高
- 复杂度: 中
- 验收口径: 对接 repo-b FileService 上传成功，失败自动重试一次并可人工触发补传。

## 不涉及范围

- frontend/web: 本次不改前端入口，按钮复用存量组件
"""
