#!/usr/bin/env python3
"""function-bug-finder 统一入口: python3 scripts/fbf.py <子命令> …

子命令: start / resume / submit / answer(发 NEXT_STEP 协议块), status / runs / report(直接输出)。
用 --help 看全部参数。
"""
import os
import sys

# 不在技能目录里生成 __pycache__(安装副本与仓库都保持干净)
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fbf.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
