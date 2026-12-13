#!/usr/bin/env python3
"""smoke-tester 单一命令行入口。"""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sm.cli import run_argv  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(run_argv())
