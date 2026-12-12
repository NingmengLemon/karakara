"""兼容入口：``python -m karakara`` 仍转发到 :mod:`karakara_cli`。"""

from __future__ import annotations

from karakara_cli.cli import main

if __name__ == "__main__":
    main()
