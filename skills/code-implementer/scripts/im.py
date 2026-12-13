#!/usr/bin/env python3
"""code-implementer 统一 CLI 入口（薄壳，主逻辑在 scripts/im/ 包中）。"""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from im.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
