"""以 separator 能力启动 ``fake_http_node.py`` 的薄包装。

CLI 的 ``--separator-cmd`` 后面不能直接跟以 ``-`` 开头的参数（会被 argparse 当成
CLI 自己的选项），所以用这个无参数包装脚本提供假分离节点。
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path


def main() -> None:
    script = Path(__file__).with_name("fake_http_node.py")
    sys.argv = [
        str(script),
        "--capability",
        "separator",
        "--backend",
        "demucs",
        *sys.argv[1:],
    ]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
