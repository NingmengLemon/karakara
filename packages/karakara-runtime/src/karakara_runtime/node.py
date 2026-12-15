"""计算节点的公共协议数据：版本、能力名、错误信封与启动握手。

这里只放标准库的数据结构与校验；HTTP 服务端和客户端分别在 worker 与 core 侧。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

PROTOCOL_VERSION = 1
_MAX_PORT = 65535


class Capability(StrEnum):
    """节点提供的能力名。"""

    SEPARATOR = "separator"
    ALIGNER = "aligner"


class ErrorCode(StrEnum):
    """节点响应使用的错误码。"""

    INVALID_REQUEST = "invalid_request"
    PROTOCOL_MISMATCH = "protocol_mismatch"
    MODEL_MISSING = "model_missing"
    DECODE_FAILED = "decode_failed"
    OUT_OF_MEMORY = "out_of_memory"
    REQUEST_FAILED = "request_failed"
    INTERNAL_ERROR = "internal_error"
    NOT_IMPLEMENTED = "not_implemented"
    CANCELLED = "cancelled"


_RETRYABLE: dict[ErrorCode, bool] = {
    ErrorCode.INVALID_REQUEST: False,
    ErrorCode.PROTOCOL_MISMATCH: False,
    ErrorCode.MODEL_MISSING: False,
    ErrorCode.DECODE_FAILED: False,
    ErrorCode.OUT_OF_MEMORY: True,
    ErrorCode.REQUEST_FAILED: False,
    ErrorCode.INTERNAL_ERROR: True,
    ErrorCode.NOT_IMPLEMENTED: False,
    ErrorCode.CANCELLED: False,
}


def error_body(
    code: str | ErrorCode,
    message: str,
    *,
    retryable: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """构造统一的节点错误信封。"""
    key = str(code)
    if retryable is None:
        try:
            retryable = _RETRYABLE[ErrorCode(key)]
        except ValueError:
            retryable = False
    return {
        "error": {
            "code": key,
            "message": message,
            "retryable": bool(retryable),
        }
    }


def parse_error_body(payload: Any) -> tuple[str, str, bool] | None:
    """从响应 JSON 中取出 ``(code, message, retryable)``；形状不对时返回 ``None``。"""
    if not isinstance(payload, Mapping):
        return None
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None
    code = error.get("code")
    message = error.get("message")
    retryable = error.get("retryable")
    if not isinstance(code, str) or not isinstance(message, str):
        return None
    if not isinstance(retryable, bool):
        return None
    return code, message, retryable


@dataclass(frozen=True)
class Handshake:
    """本地节点启动时写到 stdout 的一行握手。"""

    protocol: int
    capability: str
    backend: str
    port: int
    pid: int

    def to_dict(self) -> dict[str, int | str]:
        return {
            "protocol": self.protocol,
            "capability": self.capability,
            "backend": self.backend,
            "port": self.port,
            "pid": self.pid,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Handshake:
        protocol = payload.get("protocol")
        capability = payload.get("capability")
        backend = payload.get("backend")
        port = payload.get("port")
        pid = payload.get("pid")
        if not isinstance(protocol, int) or isinstance(protocol, bool):
            raise ValueError("握手缺少整数 protocol")
        if not isinstance(capability, str) or capability not in set(Capability):
            raise ValueError(f"握手 capability 不合法: {capability!r}")
        if not isinstance(backend, str) or not backend:
            raise ValueError("握手缺少 backend")
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= _MAX_PORT
        ):
            raise ValueError(f"握手 port 不合法: {port!r}")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid < 0:
            raise ValueError(f"握手 pid 不合法: {pid!r}")
        if protocol != PROTOCOL_VERSION:
            raise ValueError(
                f"节点协议版本不匹配: 期望 {PROTOCOL_VERSION}，收到 {protocol}"
            )
        return cls(
            protocol=protocol,
            capability=capability,
            backend=backend,
            port=port,
            pid=pid,
        )


def info_body(
    *,
    capability: str | Capability,
    backend: str,
    model_available: bool = True,
    missing: Sequence[str] = (),
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 ``POST /v1/info`` 的基础响应字段，后端可以再附加自己的信息。"""
    payload: dict[str, Any] = {
        "protocol": PROTOCOL_VERSION,
        "capability": str(capability),
        "backend": backend,
        "model_available": bool(model_available),
        "missing": list(missing),
    }
    if extra:
        payload.update(extra)
    return payload
