"""旧 ``karakara`` 包的兼容 shim。

只保留旧 GUI 还在用的两条 import 路径：

* :mod:`karakara.batch` -> :mod:`karakara_cli.batch`
* :mod:`karakara.utils.io` -> :mod:`karakara_core.utils.io`

新代码请直接 import ``karakara_core`` / ``karakara_cli``。这个包没有 console
script，``karakara`` 命令由 ``karakara-cli`` 提供；它会在旧 GUI 退役时一起删除。
"""

from __future__ import annotations
