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
        elif h == "决策与 ADR 索引":
            parts.append(f"## {h}\n\n内容：{h}的实质内容。\n\n| — | 范围 | Q001 |")  # single 模式：已答的 Q001 要对账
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


def test_net_call_arrows_may_use_alias_when_table_lists_id(dd, repo):
    """mermaid 允许箭头写别名：清单写 id、箭头写别名（或反过来）都算该参与方有调用。"""
    _boot_design(dd, repo)
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | ORD | RPC | 调用银行 |\n"
        "| PaySvc | DB | DB | 写支付单 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant SVC as PaySvc\n"
        "    participant ORD as BankAPI\n"
        "    participant DB as MySQL\n"
        "    PaySvc->>BankAPI: pay\n"
        "    BankAPI-->>PaySvc: 200 OK\n"
        "    PaySvc->>MySQL: INSERT\n"
        "```\n"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "[PASS] net-call-ok" in out


def test_net_call_in_tilde_fences_recognized(dd, repo):
    """~~~mermaid 与 ```mermaid 等价：图要被认出来，不能报「未体现」。"""
    _boot_design(dd, repo)
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | MySQL | DB | 写支付单 |\n\n"
        "~~~mermaid\n"
        "sequenceDiagram\n"
        "    participant DB as MySQL\n"
        "    PaySvc->>DB: INSERT\n"
        "~~~\n"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "net-call-sequence" not in out and "mermaid-none" not in out


def test_net_call_kind_column_accepts_product_names(dd, repo):
    """提示语说「补充 Cache/Redis 目标」：类型列写 Redis / MySQL / 数据库 也要按类型认。"""
    _boot_design(dd, repo, shape="backend")  # db + cache 章节都启用
    doc = _build_design(
        "### 网络调用清单\n\n"
        "| 调用方 | 目标（participant） | 类型 | 调用说明 |\n"
        "|---|---|---|---|\n"
        "| PaySvc | MySQL | MySQL | 写支付单 |\n"
        "| PaySvc | Redis | Redis | 写幂等锁 |\n\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    PaySvc->>MySQL: INSERT\n"
        "    PaySvc->>Redis: SETNX\n"
        "```\n"
    )
    write_doc(repo, doc, analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "net-call-db" not in out and "net-call-cache" not in out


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


def test_unlisted_middleware_participant_fails_until_listed(dd, repo):
    """时序图里画了 Kafka 却没登记：实打实的漏列。清单写 id（MQ）也算登记了别名 Kafka。"""
    _boot_design(dd, repo)
    head = ("### 网络调用清单\n\n| 调用方 | 目标（participant） | 类型 | 调用说明 |\n|---|---|---|---|\n"
            "| PaySvc | MySQL | DB | 写支付单 |\n")
    seq = ("\n```mermaid\nsequenceDiagram\n    participant PaySvc\n    participant DB as MySQL\n"
           "    participant MQ as Kafka\n    PaySvc->>DB: INSERT\n    PaySvc-)MQ: publish\n```\n")
    write_doc(repo, _build_design(head + seq), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "[FAIL] net-call-unlisted" in out and "Kafka" in out
    write_doc(repo, _build_design(head + "| PaySvc | MQ | MQ | 发事件 |\n" + seq), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0, out
    assert "net-call-unlisted" not in out and "[WARN]" not in out


def test_prose_only_middleware_mention_warns_even_glued_to_chinese(dd, repo):
    """只在行文里提到（含紧贴汉字的写法、不算参与方）：WARN 不挡。"""
    _boot_design(dd, repo)
    write_doc(repo, _build_design(
        "### 网络调用清单\n\n| 调用方 | 目标（participant） | 类型 | 调用说明 |\n|---|---|---|---|\n"
        "| PaySvc | MySQL | DB | 写支付单 |\n\n```mermaid\nsequenceDiagram\n    PaySvc->>MySQL: INSERT\n```\n\n"
        "失败时发送Kafka通知消息。\n"), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 0 and "[WARN] net-call-hint" in out and "Kafka" in out


def test_unlisted_middleware_in_flowchart_fails_until_listed_and_drawn(dd, repo):
    """架构总览 flowchart 里画了 Kafka 也没登记：同样 FAIL；登记后还得在时序图里有真实调用箭头。"""
    _boot_design(dd, repo)
    head = ("### 网络调用清单\n\n| 调用方 | 目标（participant） | 类型 | 调用说明 |\n|---|---|---|---|\n"
            "| PaySvc | MySQL | DB | 写支付单 |\n")
    seq_only_db = "\n```mermaid\nsequenceDiagram\n    PaySvc->>MySQL: INSERT\n```\n"
    overview = "\n```mermaid\nflowchart TD\n    P[PaySvc] --> K[(Kafka)]\n```\n"
    write_doc(repo, _build_design(head + seq_only_db + overview), analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "[FAIL] net-call-unlisted" in out and "Kafka" in out
    # 只登记不画时序：net-call-sequence 挡下；登记且画出才过
    write_doc(repo, _build_design(head + "| PaySvc | Kafka | MQ | 发事件 |\n" + seq_only_db + overview),
              analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "net-call-unlisted" not in out and "net-call-sequence" in out
    seq_both = ("\n```mermaid\nsequenceDiagram\n    PaySvc->>MySQL: INSERT\n    PaySvc-)Kafka: publish\n```\n")
    write_doc(repo, _build_design(head + "| PaySvc | Kafka | MQ | 发事件 |\n" + seq_both + overview),
              analysis=False)
    assert dd("check", "--doc", "design")[0] == 0


def test_declaring_no_network_calls_still_checked_against_diagrams(dd, repo):
    """声明「无网络调用」却在图里画了 Kafka：自相矛盾，要拦（以前这个声明会让反向对账直接短路）。"""
    _boot_design(dd, repo, shape="library")
    write_doc(repo, _build_design(
        "无网络调用（纯本地计算）。\n\n```mermaid\nflowchart TD\n    A[服务] --> K[(Kafka)]\n```\n"),
        analysis=False)
    code, out = dd("check", "--doc", "design")
    assert code == 1 and "[FAIL] net-call-unlisted" in out and "声明了无网络调用" in out
