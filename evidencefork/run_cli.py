"""evidencefork 根级启动入口（兼容 python -I run_cli.py 的调用方式）。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from evidencefork.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
