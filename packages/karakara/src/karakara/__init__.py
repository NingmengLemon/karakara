"""旧 ``karakara`` 包的兼容 shim。

只给仓库外调用方保留两条 import 路径：

* :mod:`karakara.batch` -> :mod:`karakara_cli.batch`
* :mod:`karakara.utils.io` -> :mod:`karakara_core.utils.io`

新代码请直接 import ``karakara_core`` / ``karakara_cli``。这个包没有 console
script，``karakara`` 命令由 ``karakara-cli`` 提供；``python -m karakara`` 仍转发
到 CLI。仓库内已经没有消费者，它会在阶段 5 与旧 GUI 一起删除。
"""

from __future__ import annotations
