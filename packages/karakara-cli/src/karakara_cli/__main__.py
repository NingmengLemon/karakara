"""``python -m karakara_cli`` 的入口：等价于命令行上的 ``karakara``。

`[project.scripts]` 之外的这条路径是给「不想记命令名」和调试用的
（``python -m karakara_cli --help``、``python -X dev -m karakara_cli ...``）。
"""

from __future__ import annotations

from karakara_cli.cli import main

if __name__ == "__main__":
    main()
