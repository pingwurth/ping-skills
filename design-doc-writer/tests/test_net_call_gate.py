"""网络调用清单 ↔ sequenceDiagram 100% 覆盖硬门禁测试。"""
from __future__ import annotations

from conftest import DESIGN_H2S, enter_design_doc, make_analysis, write_doc


def _boot_design(dd, repo, shape: str = "api") -> None:
    assert dd("init", "--feature", "pay-flow", "--shape", shape, "--mode", "single")[0] == 0
    assert dd("phase", "analyzing")[0] == 0
    assert dd("q-add", "--dimension", "scope", "--title", "范围？",
              "--body", "范围", "--recommendation", "最小")[0] == 0
    assert dd("q-answer", "Q001", "--answer", "最小")[0] == 0
    assert dd("phase", "design-doc")[0] == 0


def _build_design(core_body: str) -> str:
    parts = []
    for h in DESIGN_H2S:
        if h == "核心逻辑说明":
            parts.append(f"## 核心逻辑说明\n\n{core_body}")
        else:
            parts.append(f"## {h}\n\n内容：{h}的实质内容。")
    return "# 特性 详细设计\n\n状态: Draft\n\n" + "\n\n".join(parts) + "\n"


def test_net_call_all_covered_passes(dd, repo):
    _boot_design(dd, repo, shape="backend")
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | MySQL | DB | 写支付单 |\n"
        "| PaySvc | Redis | Cache | 写幂等锁 |\n"
        "| PaySvc | BankAPI | RPC | 调用银行渠道 |\n"
        "| PaySvc | Kafka | MQ | 发送支付事件 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant SVC as PaySvc\n"
        "    participant DB as MySQL\n"
        "    participant R as Redis\n"
        "    participant B as BankAPI\n"
        "    participant MQ as Kafka\n"
        "    SVC->>R: SETNX lock\n"
        "    SVC->>B: POST /pay\n"
        "    B-->>SVC: 200 OK\n"
        "    SVC->>DB: INSERT t_pay\n"
        "    SVC-)MQ: publish pay.done\n"
        "```"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "[PASS] net-call-ok" in out


def test_net_call_missing_in_sequence_fails(dd, repo):
    _boot_design(dd, repo, shape="api")
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | MySQL | DB | 写支付单 |\n"
        "| PaySvc | BankAPI | RPC | 调用银行渠道 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant SVC as PaySvc\n"
        "    participant DB as MySQL\n"
        "    SVC->>DB: INSERT t_pay\n"
        "```"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1, out
    assert "[FAIL] net-call-sequence" in out
    assert "BankAPI" in out


def test_net_call_declared_without_arrow_fails(dd, repo):
    _boot_design(dd, repo, shape="api")
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | MySQL | DB | 写支付单 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant SVC as PaySvc\n"
        "    participant DB as MySQL\n"
        "    SVC->>SVC: 本地计算\n"
        "```"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1, out
    assert "[FAIL] net-call-sequence" in out
    assert "无调用箭头" in out


def test_net_call_db_and_cache_enabled_require_entries(dd, repo):
    _boot_design(dd, repo, shape="backend")
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | BankAPI | RPC | 调用银行 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    PaySvc->>BankAPI: pay\n"
        "```"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1, out
    assert "[FAIL] net-call-db" in out
    assert "[FAIL] net-call-cache" in out


def test_net_call_library_explicit_none_passes(dd, repo):
    _boot_design(dd, repo, shape="library")
    doc = _build_design("无网络调用（纯本地算法库）。\n\n```mermaid\nflowchart TD\n    A[输入] --> B[输出]\n```")
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "[PASS] net-call-ok" in out


def test_net_call_multi_sequence_and_chinese_alias_passes(dd, repo):
    _boot_design(dd, repo, shape="api")
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | 订单库 | DB | 写订单 |\n"
        "| PaySvc | 支付中心 | RPC | 预下单 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant SVC as PaySvc\n"
        "    participant DB as 订单库\n"
        "    SVC->>+DB: INSERT\n"
        "    DB-->>-SVC: ok\n"
        "```\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant SVC as PaySvc\n"
        "    participant PAY as 支付中心\n"
        "    SVC->>PAY: prepay\n"
        "```"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "[PASS] net-call-ok" in out
