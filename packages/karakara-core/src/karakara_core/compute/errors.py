"""计算资源的错误类型与线格式错误码。

节点协议返回 ``{"error": {"code", "message", "retryable"}}``；宿主本地也会产生
资源池、启动与取消相关的错误。两者共用这里的错误码名，不再各写一套字符串。
"""

from __future__ import annotations


class ComputeError(RuntimeError):
    """计算资源错误的基类。"""

    code: str = "internal_error"
    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable


class InvalidRequest(ComputeError):
    code = "invalid_request"


class ProtocolMismatch(ComputeError):
    code = "protocol_mismatch"


class ModelMissing(ComputeError):
    code = "model_missing"


class DecodeFailed(ComputeError):
    code = "decode_failed"


class OutOfMemory(ComputeError):
    code = "out_of_memory"
    retryable = True


class RequestFailed(ComputeError):
    code = "request_failed"


class InternalError(ComputeError):
    code = "internal_error"
    retryable = True


class ComputeNotImplemented(ComputeError):
    code = "not_implemented"


class SpawnFailed(ComputeError):
    code = "spawn_failed"


class ExecutableMissing(ComputeError):
    code = "executable_missing"


class NodeExited(ComputeError):
    code = "node_exited"


class Crashed(ComputeError):
    code = "crashed"


class ComputeTimeout(ComputeError):
    code = "timeout"


class Stopped(ComputeError):
    code = "stopped"


class BusyTimeout(ComputeError):
    code = "busy_timeout"


class AcquireCancelled(ComputeError):
    code = "cancelled"


class PoolClosed(ComputeError):
    code = "pool_closed"


class NotManaged(ComputeError):
    code = "not_managed"


class StopFailed(ComputeError):
    code = "stop_failed"


class NodeUnreachable(ComputeError):
    code = "node_unreachable"


class StartError(ComputeError):
    """启动失败；具体 code 由调用点给出（protocol_mismatch / model_missing 等）。"""

    def __init__(self, message: str, *, code: str = "node_unreachable") -> None:
        super().__init__(message, code=code)
