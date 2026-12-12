#!/usr/bin/env python3
"""投产准备工作自动复核引擎（单入口 CLI）。"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from rp.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
