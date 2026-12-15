"""端点规格：池、启动器与节点客户端之间交换的不可变描述。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CapabilityName = Literal["separator", "aligner"]


@dataclass(frozen=True)
class EndpointSpec:
    """一个计算节点实例的完整描述。

    ``command`` 表示由宿主拉起的本地受管节点；``url`` 表示已经启动的外部节点。
    两者都没有时由 :class:`karakara_core.compute.registry.Registry` 按登记表补全。
    超时与空闲 TTL 不参与实例身份键。
    """

    capability: CapabilityName
    backend: str
    model: str | None = None
    device: str | None = None
    model_dir: Path | None = None
    command: tuple[str, ...] | None = None
    url: str | None = None
    request_timeout_s: float | None = None
    idle_ttl_s: float | None = None

    def __post_init__(self) -> None:
        for field_name in ("model", "device", "url"):
            value = getattr(self, field_name)
            if isinstance(value, str) and not value:
                object.__setattr__(self, field_name, None)
        if self.model_dir is not None and not isinstance(self.model_dir, Path):
            object.__setattr__(self, "model_dir", Path(self.model_dir))
        if self.command is not None:
            command = tuple(str(part) for part in self.command)
            object.__setattr__(self, "command", command or None)
        if self.url is not None:
            object.__setattr__(self, "url", self.url.rstrip("/") or None)
        if self.command is not None and self.url is not None:
            raise ValueError("EndpointSpec 的 command 与 url 不能同时给出")

    def key(self) -> tuple[object, ...]:
        """影响实例身份的规范化字段；超时与 TTL 不参与。"""
        return (
            self.capability,
            self.backend,
            self.model,
            self.device,
            str(self.model_dir) if self.model_dir is not None else None,
            self.command,
            self.url,
        )
