"""``python -m karakara_gui`` 的入口：等价于命令行上的 ``karakara-gui``。"""

from __future__ import annotations

from karakara_gui.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
