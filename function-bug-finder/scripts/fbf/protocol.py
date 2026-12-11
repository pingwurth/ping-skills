"""NEXT_STEP 协议: 负载构建、结构自检与 stdout 输出。

协议块是脚本与调用方(LLM/编排器)之间的唯一契约, Schema 以
protocol/next-step.schema.json 为准。运行期不依赖第三方 jsonschema,
仅在 emit 前做轻量结构自检(必填键 + 枚举值), 不符记 warning 不阻断。

本模块存在四个近同副本(skill 需自包含安装, 无法共享文件):
  java-unit-test-generator/scripts/jaut/protocol.py
  batch-unit-test-generator/scripts/jaut/protocol.py   (与 java 副本字节相同,
      由两侧 tests/test_protocol_parity.py 锁定)
  code-review-p/scripts/crp/protocol.py                (枚举已分化: 增 do_work,
      无 write_code; 本副本由它复制而来)
修改任一副本的 emit/self_check/结构约定时必须同步另外三处 —— 只改一处,
其余 skill 的发射器会带着半套契约继续运行, 滞后的 self_check 是唯一
能发现的地方(P3-5 序列化修复曾三处各付一次)。

本副本相对 crp 的差异只有一段: emit 前过一遍提示词禁用词(guard_text 与 emit 里
# --- fbf … 标出的那几行)。tests/test_parity.py 把这一段摘掉之后与 crp 副本逐字比对。
"""

from __future__ import annotations

import json
from typing import Any, Optional

from . import config
from .logutil import module_logger
from .models import Decision
from .words import banned_hits, mask_banned

# 负载必填键与类型自检规则
_REQUIRED_KEYS = ("protocol_version", "script", "status", "exit_code",
                  "summary", "artifacts", "next_step")


def make_next_step(step_type: str, reason: str, **extra: Any) -> dict:
    """构建 next_step 对象; extra 按类型携带 script/params、instructions、
    question、deliverables 等。"""
    return {"type": step_type, "reason": reason, **extra}


def build_payload(script: str, status: str, exit_code: int, summary: str,
                  next_step: dict, artifacts: Optional[list] = None,
                  metrics: Optional[dict] = None) -> dict:
    """构建 NEXT_STEP 负载, 统一字段顺序与缺省值。"""
    payload: dict[str, Any] = {
        "protocol_version": config.NEXT_STEP_PROTOCOL_VERSION,
        "script": script,
        "status": status,
        "exit_code": exit_code,
        "summary": summary,
        "artifacts": artifacts or [],
    }
    if metrics:
        payload["metrics"] = metrics
    payload["next_step"] = next_step
    return payload


def payload_from_decision(script_name: str, decision: Decision, next_step: dict) -> dict:
    """由 Decision + 已解析的 next_step 组装协议负载。"""
    return build_payload(
        script=script_name,
        status=decision.status,
        exit_code=decision.exit_code,
        summary=decision.summary,
        next_step=next_step,
        artifacts=decision.artifacts,
        metrics=decision.metrics,
    )


def self_check(payload: dict) -> None:
    """轻量结构自检: 校验必填键与枚举取值, 不符仅告警(不抛异常)。"""
    log = module_logger()
    for key in _REQUIRED_KEYS:
        if key not in payload:
            log.warning(f"NEXT_STEP 负载缺少必填键: {key}")
    status = payload.get("status")
    if status is not None and status not in config.NEXT_STEP_STATUSES:
        log.warning(f"NEXT_STEP status 非法: {status}(允许 {config.NEXT_STEP_STATUSES})")
    next_step = payload.get("next_step") or {}
    step_type = next_step.get("type")
    if step_type not in config.NEXT_STEP_TYPES:
        log.warning(f"NEXT_STEP next_step.type 非法: {step_type}(允许 {config.NEXT_STEP_TYPES})")


def guard_text(label: str, text: object) -> None:
    """提示词禁用词的出口强制: 指令类文本含禁用词即抛 ValueError(调用方转 exit 2)。

    这是脚本写给 LLM 的最后一道关口 —— 压力语句、章程、任务说明、子代理提交的
    文本都在这里过一遍; 命中即说明上游校验有洞, 宁可停下也不带病下发。
    """
    hits = banned_hits(text)
    if hits:
        # 不回显原词: 错误说明本身会进协议块
        raise ValueError(f"{label} 含提示词禁用词(共 {len(hits)} 处), 拒绝下发")


def _no_markers(value):
    """被审仓库的原文可能带着协议标记本身(比如审的就是实现了这套协议的代码): 在标记后补一个空格,
    调用方按标记截取协议块时才不会截在半截 JSON 上。非字符串原样返回。"""
    if not isinstance(value, str) or not value:
        return value
    for marker in (config.NEXT_STEP_BEGIN_MARKER, config.NEXT_STEP_END_MARKER):
        if marker in value:
            value = value.replace(marker, marker[:3] + " " + marker[3:])
    return value


def emit(payload: dict) -> None:
    """在 stdout 末尾输出标记包裹的协议 JSON 块; 输出后不应再打印任何内容。"""
    self_check(payload)
    # --- fbf: 提示词禁用词的出口强制 ---
    next_step = payload.get("next_step") or {}
    for key in ("instructions", "question", "message"):
        guard_text(f"next_step.{key}", next_step.get(key))
        if next_step.get(key):
            next_step[key] = _no_markers(next_step[key])
    # 摘要与报告混着仓库原文(文件路径): 遮蔽后下发, 不拦
    payload["summary"] = _no_markers(mask_banned(payload.get("summary")))
    if next_step.get("report"):
        next_step["report"] = _no_markers(mask_banned(next_step["report"]))
    # --- fbf end ---
    try:
        body = json.dumps(payload, ensure_ascii=False, indent=2)
    except (TypeError, ValueError) as exc:
        module_logger().warning(f"NEXT_STEP 负载序列化失败: {exc}")
        # 输出错误协议块而非静默返回, 避免调用方无限等待
        script = payload.get("script", "<unknown>")
        error_payload = {
            "protocol_version": config.NEXT_STEP_PROTOCOL_VERSION,
            "script": script,
            "status": "failed",
            "exit_code": config.EXIT_ERROR,
            "summary": f"协议块序列化失败: {exc}",
            "artifacts": [],
            "next_step": {
                "type": "ask_user",
                "reason": f"脚本 {script} 序列化协议块时出错，请检查日志",
                "question": f"协议块序列化失败: {exc}\n是否继续?"
            }
        }
        try:
            body = json.dumps(error_payload, ensure_ascii=False, indent=2)
        except Exception:
            # 兜底：连错误协议都无法序列化，输出最小 JSON
            body = '{"status":"failed","exit_code":2,"summary":"protocol emit failed"}'
    print()
    print(config.NEXT_STEP_BEGIN_MARKER)
    print(body)
    print(config.NEXT_STEP_END_MARKER)
