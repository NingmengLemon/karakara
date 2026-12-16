"""模型与上游代码在仓库里的位置。

单独一个模块是为了打断循环：G2P 要读词典（在 `models/` 下），推理要读模型与上游代码
（`models/` 与 `third_party/`），两边都不该定义这些路径。

`models/` 不进 git（来源与下载命令见 models/aligner/HubertFA/SOURCE.md），
`third_party/HubertFA` 是 git submodule。
"""

from __future__ import annotations

import os
from pathlib import Path

from karakara_runtime.paths import repo_root


def hubertfa_root() -> Path:
    """模型位置：优先读取 ``KARAKARA_ALIGNER_MODEL_DIR``，否则回退仓库默认目录。"""
    override = os.environ.get("KARAKARA_ALIGNER_MODEL_DIR", "").strip()
    if override:
        return Path(override)
    return repo_root() / "models" / "aligner" / "HubertFA"


#: 模型位置（worker 启动时按环境变量或默认路径确定）。
HUBERTFA_ROOT = hubertfa_root()
#: 上游代码位置。**git submodule**，钉在 v0.0.7 之后、本服务验证过的那次提交上
#: （`b3f0869`，2026-03-19）。没初始化时 `inference._load_inference` 会给出可执行的补救命令。
HUBERTFA_CODE = repo_root() / "third_party" / "HubertFA"
