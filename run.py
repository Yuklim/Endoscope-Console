#!/usr/bin/env python3
"""便捷启动脚本：`.venv/bin/python run.py` 即可打开内窥镜采集 Console。"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from endoscope_console.app import main

if __name__ == "__main__":
    raise SystemExit(main())
