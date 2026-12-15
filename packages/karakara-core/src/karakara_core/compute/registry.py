"""后端登记表的计算侧入口：补全 spec 默认值并构造节点客户端。"""

from __future__ import annotations

import importlib
from dataclasses import replace
from typing import Any


def _build_capability(spec: Any, *, node_token: str | None = None) -> tuple[Any, bool]:
    """返回 ``(能力实现, 是否受管本地节点)``；按需加载适配器避免反向依赖。"""
    adapters = importlib.import_module("karakara_core.adapters")
    HttpAligner = adapters.HttpAligner
    HttpSeparator = adapters.HttpSeparator
    SubprocessAligner = adapters.SubprocessAligner
    SubprocessStemSeparator = adapters.SubprocessStemSeparator

    if spec.capability == "separator":
        if spec.url is not None:
            return (
                HttpSeparator(
                    spec.url,
                    token=node_token,
                    request_timeout_s=spec.request_timeout_s,
                ),
                False,
            )
        if spec.command is None:
            from karakara_core.compute.errors import InvalidRequest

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
            return (
                SubprocessAligner(
                    command=list(spec.command),
                    timeout=spec.request_timeout_s,
                    worker_tag=f"{spec.capability}-{spec.backend}",
                ),
                True,
            )
        if spec.url is None:
            from karakara_core.compute.errors import InvalidRequest

            raise InvalidRequest("对齐节点缺少 url")
        return (
            HttpAligner(
                base_url=spec.url,
                timeout=spec.request_timeout_s,
                token=node_token,
            ),
            False,
        )
    from karakara_core.compute.errors import InvalidRequest

    raise InvalidRequest(f"未知能力: {spec.capability!r}")


class Registry:
    """把 :class:`EndpointSpec` 补成可创建执行节点的形状。"""

    def __init__(self, *, node_token: str | None = None) -> None:
        self._node_token = node_token

    def resolve(self, spec: Any) -> Any:
        """补全默认命令/URL，并校验后端已登记。

        分离默认命令是已同步 venv 里的 console script，池按普通可执行入口启动。
        """
        backends = importlib.import_module("karakara_core.backends")
        ALIGNER_BACKENDS = backends.ALIGNER_BACKENDS
        SEPARATOR_BACKENDS = backends.SEPARATOR_BACKENDS
        worker_command = backends.worker_command
        from karakara_core.compute.errors import InvalidRequest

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
                spec = replace(spec, url=entry_al.default_url)
            return spec
        raise InvalidRequest(f"未知能力: {spec.capability!r}")

    def build(self, spec: Any) -> tuple[Any, bool]:
        """构造节点客户端并返回 ``(capability, managed)``。"""
        return _build_capability(spec, node_token=self._node_token)
