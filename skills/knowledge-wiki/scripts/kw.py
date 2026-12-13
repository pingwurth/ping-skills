#!/usr/bin/env python3
"""kw —— knowledge-wiki 的确定性引擎（入口）。

实现按职责拆在同目录的 kw/ 包里，模块清单见 DEVELOPERS.md。
用法：python3 kw.py <子命令> [--repo <仓库>] [--write]
"""

import os
import sys

# 技能目录里不留 __pycache__；把 scripts/ 加进 import 路径后再引包。
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from kw.cli import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
