"""``engine_manifest.json`` 的定位、加载与校验。

manifest 是 app 判断 engine 能力与 API 版本的依据，不是第二个版本来源：文件里的
``version`` 必须与 ``pyproject.toml`` / :data:`karakara_engine.__version__` 同步，
engine 的测试会钉住这一点。
"""

from __future__ import annotations

import json
from pathlib import Path

from karakara_engine.schemas import EngineManifestResponse

#: manifest 放在包根，随模块一起进 wheel（uv_build 会带上模块目录下的数据文件）。
MANIFEST_PATH = Path(__file__).with_name("engine_manifest.json")


def load_engine_manifest(path: Path | None = None) -> EngineManifestResponse:
    """读取并校验 manifest。

    Args:
        path: 显式路径；``None`` 用包内的 ``engine_manifest.json``。

    Raises:
        FileNotFoundError: manifest 不存在。
        pydantic.ValidationError: 字段缺失或类型不对。
    """
    target = path if path is not None else MANIFEST_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    return EngineManifestResponse.model_validate(raw)
