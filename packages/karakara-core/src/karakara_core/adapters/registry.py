"""默认计算节点登记表：把 backends 登记信息与 adapters 客户端装配到 Pool。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from karakara_core.backends import (
    ALIGNER_BACKENDS,
    SEPARATOR_BACKENDS,
    worker_command,
)
from karakara_core.compute.errors import InvalidRequest
from karakara_core.compute.registry import Registry
from karakara_core.compute.spec import EndpointSpec

from .aligner_http import HttpAligner
from .aligner_local import SubprocessAligner
from .separator_http import SubprocessStemSeparator
from .separator_http_client import HttpSeparator


class DefaultRegistry(Registry):
    """基于仓库后端登记表与 HTTP/本地适配器的默认实现。"""

    def __init__(self, *, node_token: str | None = None) -> None:
        super().__init__(node_token=node_token)

    def resolve(self, spec: EndpointSpec) -> EndpointSpec:
        """补全默认命令/URL，并校验后端已登记。"""
        if spec.capability == "separator":
            entry = SEPARATOR_BACKENDS.get(spec.backend)
            if entry is None:
                raise InvalidRequest(f"未登记的分离后端: {spec.backend!r}")
            if spec.command is None and spec.url is None:
                spec = replace(
                    spec, command=tuple(worker_command(entry.project, entry.script))
                )
            return spec
        if spec.capability == "aligner":
            entry_al = ALIGNER_BACKENDS.get(spec.backend)
            if entry_al is None:
                raise InvalidRequest(f"未登记的对齐后端: {spec.backend!r}")
            if spec.command is None and spec.url is None:
                spec = replace(
                    spec,
                    command=(
                        *worker_command(entry_al.project, entry_al.script),
                        "--port",
                        "0",
                    ),
                )
            return spec
        raise InvalidRequest(f"未知能力: {spec.capability!r}")

    def build(self, spec: EndpointSpec) -> tuple[Any, bool]:
        """构造节点客户端并返回 ``(capability, managed)``。"""
        if spec.capability == "separator":
            if spec.url is not None:
                return (
                    HttpSeparator(
                        spec.url,
                        token=self._node_token,
                        model=spec.model,
                        device=spec.device,
                        model_dir=spec.model_dir,
                        request_timeout_s=spec.request_timeout_s,
                    ),
                    False,
                )
            if spec.command is None:
                raise InvalidRequest("分离节点缺少 command")
            return (
                SubprocessStemSeparator(
                    command=list(spec.command),
                    model=spec.model,
                    device=spec.device,
                    model_dir=spec.model_dir,
                    request_timeout=spec.request_timeout_s,
                    worker_tag=f"{spec.capability}-{spec.backend}",
                ),
                True,
            )
        if spec.capability == "aligner":
            if spec.command is not None:
                extra_env = (
                    {"KARAKARA_ALIGNER_MODEL_DIR": str(spec.model_dir)}
                    if spec.model_dir is not None
                    else None
                )
                return (
                    SubprocessAligner(
                        command=list(spec.command),
                        timeout=spec.request_timeout_s,
                        extra_env=extra_env,
                        worker_tag=f"{spec.capability}-{spec.backend}",
                    ),
                    True,
                )
            if spec.url is None:
                raise InvalidRequest("对齐节点缺少 url")
            return (
                HttpAligner(
                    base_url=spec.url,
                    timeout=spec.request_timeout_s,
                    token=self._node_token,
                ),
                False,
            )
        raise InvalidRequest(f"未知能力: {spec.capability!r}")
