"""节点实例的状态与对外状态快照。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from karakara_core.compute.spec import EndpointSpec


class InstanceState(StrEnum):
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    IDLE = "idle"
    DRAINING = "draining"
    STOPPING = "stopping"
    EXITED = "exited"
    FAILED = "failed"


class StopMode(StrEnum):
    GRACEFUL = "graceful"
    FORCE = "force"


@dataclass(frozen=True)
class InstanceStatus:
    """实例状态的不可变快照。"""

    instance_id: str
    capability: str
    spec: EndpointSpec
    state: InstanceState
    managed: bool
    pid: int | None
    url: str | None
    active_leases: int
    started_at: float | None
    last_used_at: float | None
    info: dict[str, Any] | None
    error: str | None


@dataclass
class NodeInstance:
    """池内部的可变实例记录；对外只暴露 :class:`InstanceStatus`。"""

    instance_id: str
    spec: EndpointSpec
    worker: Any
    managed: bool
    state: InstanceState = InstanceState.STARTING
    active_leases: int = 0
    started_at: float | None = None
    last_used_at: float | None = None
    info: dict[str, Any] | None = None
    error: str | None = None
    pid: int | None = None
    url: str | None = None
    stop_deadline: float | None = None
    stop_thread: object | None = field(default=None, repr=False)
    stop_requested: bool = False
    force_requested: bool = False
    force_thread_started: bool = False
    start_error: BaseException | None = field(default=None, repr=False)
    retired: bool = False

    def status(self) -> InstanceStatus:
        effective_state = (
            InstanceState.STOPPING
            if self.state is InstanceState.STARTING and self.stop_requested
            else self.state
        )
        return InstanceStatus(
            instance_id=self.instance_id,
            capability=self.spec.capability,
            spec=self.spec,
            state=effective_state,
            managed=self.managed,
            pid=self.pid,
            url=self.url,
            active_leases=self.active_leases,
            started_at=self.started_at,
            last_used_at=self.last_used_at,
            info=self.info,
            error=self.error,
        )
