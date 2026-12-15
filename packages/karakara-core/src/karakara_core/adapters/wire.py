"""计算节点 HTTP 线格式错误到 ComputeError 的统一映射。"""

from __future__ import annotations

from karakara_core.compute.errors import (
    ComputeError,
    ComputeNotImplemented,
    DecodeFailed,
    InternalError,
    InvalidRequest,
    ModelMissing,
    OutOfMemory,
    ProtocolMismatch,
    RequestFailed,
)

_WIRE_ERROR_CLASSES: dict[str, type[ComputeError]] = {
    "invalid_request": InvalidRequest,
    "protocol_mismatch": ProtocolMismatch,
    "model_missing": ModelMissing,
    "decode_failed": DecodeFailed,
    "out_of_memory": OutOfMemory,
    "request_failed": RequestFailed,
    "internal_error": InternalError,
    "not_implemented": ComputeNotImplemented,
}


def wire_error(code: str, message: str, retryable: bool) -> ComputeError:
    """把节点错误信封 ``(code, message, retryable)`` 映射成客户端异常。"""
    cls = _WIRE_ERROR_CLASSES.get(code)
    if cls is None:
        return ComputeError(message, code=code, retryable=retryable)
    return cls(message, code=code, retryable=retryable)
