#!/usr/bin/env python3
"""dd.py — design-doc-writer 唯一 CLI 入口。

实现按职责拆在同目录的 dd/ 包里：
  ledger     台账层（常量单一事实源、路径 / 校验 / 原子读写、frontier、ADR 编号）
  gates      文档门禁（围栏、正文指纹、章节 / mermaid / 标记 / 决策对账）
  netcall    网络调用清单 ↔ sequenceDiagram 双向对账
  questions  提问与作答（q-add / q-answer / frontier）
  lifecycle  阶段流转（init / kb-scan / phase / manifest / status）
  cards      知识卡关联（解析 knowledge/cards/index.md、按 tag 检索、确认落账、intake 关卡）
  confirm    文档确认链（check / confirm / reopen / finish）
  cli        参数解析与轻协议出口

轻协议（对齐 sensors-analyze）：stdout = 人类可读摘要 + 末行唯一
`next_step: <指令>`；详细日志走 --log；退出码契约——
  0 = 完成 / 门禁全 PASS
  1 = 正常流转信号（frontier 有待办 / check 有 FAIL / confirm 被拒 / finish 未双确认）
  2 = 执行异常（参数错 / 台账缺失或损坏 / 非法状态流转 / IO 错误）

纯 stdlib。
"""
import os
import sys

sys.dont_write_bytecode = True   # 技能目录里不留 __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dd.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
