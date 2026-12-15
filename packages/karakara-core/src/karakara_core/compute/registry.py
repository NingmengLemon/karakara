"""计算资源层的登记表抽象：由外层适配器注入具体的 spec 解析与客户端构造。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karakara_core.compute.errors import InvalidRequest
from karakara_core.compute.spec import EndpointSpec

SpecResolver = Callable[[EndpointSpec], EndpointSpec]
CapabilityBuilder = Callable[[EndpointSpec], tuple[Any, bool]]


class Registry:
    """把 :class:`EndpointSpec` 补成可创建执行节点的形状。

    ``compute`` 层本身不依赖具体适配器或后端登记表；生产宿主传入
    :class:`karakara_core.adapters.DefaultRegistry`，测试可继承或传入
    ``resolver``/``builder`` 回调。
    """

    def __init__(
        self,
        *,
        node_token: str | None = None,
        resolver: SpecResolver | None = None,
        builder: CapabilityBuilder | None = None,
    ) -> None:
        self._node_token = node_token
        self._resolver = resolver
        self._builder = builder

    def resolve(self, spec: EndpointSpec) -> EndpointSpec:
        """补全默认命令/URL，并校验后端已登记。"""
        if self._resolver is not None:
            return self._resolver(spec)
        return spec

    def build(self, spec: EndpointSpec) -> tuple[Any, bool]:
        """构造节点客户端并返回 ``(capability, managed)``。"""
        if self._builder is not None:
            return self._builder(spec)
        raise InvalidRequest(
            "Registry 未配置 builder；请使用 DefaultRegistry 或注入自定义 builder"
        )
