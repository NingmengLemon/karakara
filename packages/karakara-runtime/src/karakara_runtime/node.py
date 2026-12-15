"""计算节点的公共协议数据：版本、能力名、错误信封与启动握手。

这里只放标准库的数据结构与校验；HTTP 服务端和客户端分别在 worker 与 core 侧。
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import socket
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

logger = logging.getLogger(__name__)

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


def verify_bearer_token(header: str | None, expected: str | None) -> bool:
    """常量时间比对 ``Authorization: Bearer <token>``。``expected`` 为空时放行。"""
    if not expected:
        return True
    if not header:
        return False
    return hmac.compare_digest(header, f"Bearer {expected}")


def classify_backend_error(exc: BaseException) -> tuple[int, ErrorCode]:
    """按异常类型与信息粗分节点错误码，避免把 OOM/缺模型/解码失败全糊成同一码。"""
    name = type(exc).__name__.lower()
    message = str(exc).lower()
    if (
        isinstance(exc, MemoryError)
        or "out of memory" in message
        or "outofmemory" in name
    ):
        return 503, ErrorCode.OUT_OF_MEMORY
    if isinstance(exc, FileNotFoundError):
        return 404, ErrorCode.MODEL_MISSING
    if any(
        hint in name or hint in message
        for hint in ("decode", "libsndfile", "soundfile", "audioread", "invalid data")
    ):
        return 422, ErrorCode.DECODE_FAILED
    return 500, ErrorCode.REQUEST_FAILED


def register_with_engine(
    *,
    engine_url: str,
    capability: str | Capability,
    backend: str,
    node_url: str,
    token: str | None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """向 engine 节点面 ``POST /v1/nodes/register`` 主动注册当前节点。"""
    body = json.dumps(
        {
            "capability": str(capability),
            "backend": backend,
            "protocol": PROTOCOL_VERSION,
            "url": node_url.rstrip("/"),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib_request.Request(
        f"{engine_url.rstrip('/')}/v1/nodes/register",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw else {}
            return parsed if isinstance(parsed, dict) else {}
    except urllib_error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(
            f"向 engine 注册节点失败（HTTP {exc.code}）: {detail}"
        ) from exc
    except urllib_error.URLError as exc:
        raise RuntimeError(f"无法连接 engine 节点面 {engine_url}: {exc}") from exc


def _resolve_advertise_url(host: str, port: int, advertise_url: str | None) -> str:
    if advertise_url:
        return advertise_url.rstrip("/")
    connect_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    if ":" in connect_host and not connect_host.startswith("["):
        connect_host = f"[{connect_host}]"
    return f"http://{connect_host}:{port}"


def _wait_local_port(host: str, port: int, timeout_s: float = 10.0) -> bool:
    connect_host = (
        "127.0.0.1" if host in {"0.0.0.0", ""} else ("::1" if host == "::" else host)
    )
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((connect_host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def run_uvicorn_node(
    app: Any,
    *,
    capability: str | Capability,
    backend: str,
    host: str,
    port: int,
    label: str,
    engine_url: str | None = None,
    token: str | None = None,
    advertise_url: str | None = None,
) -> int:
    """绑定端口、打印一行启动握手，并在需要时向 engine 主动注册，再运行 uvicorn。"""
    import uvicorn

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(128)
        sock.setblocking(False)
        actual_port = int(sock.getsockname()[1])
        handshake = Handshake(
            protocol=PROTOCOL_VERSION,
            capability=str(capability),
            backend=backend,
            port=actual_port,
            pid=os.getpid(),
        )
        print(json.dumps(handshake.to_dict(), ensure_ascii=False), flush=True)
        sys.stdout = sys.stderr
        logger.info("%s listening on http://%s:%d", label, host, actual_port)
        if engine_url:
            node_url = _resolve_advertise_url(host, actual_port, advertise_url)

            def _register_when_ready() -> None:
                if not _wait_local_port(host, actual_port):
                    logger.error("节点本地端口未就绪，跳过向 %s 注册", engine_url)
                    return
                try:
                    result = register_with_engine(
                        engine_url=engine_url,
                        capability=capability,
                        backend=backend,
                        node_url=node_url,
                        token=token,
                    )
                    logger.info(
                        "registered node %s at %s (instance_id=%s)",
                        node_url,
                        engine_url,
                        result.get("instance_id", ""),
                    )
                except Exception:
                    logger.exception("向 engine %s 注册节点失败", engine_url)

            threading.Thread(
                target=_register_when_ready,
                name="karakara-node-register",
                daemon=True,
            ).start()
        config = uvicorn.Config(
            app,
            log_config=None,
            access_log=False,
            lifespan="off",
        )
        server = uvicorn.Server(config)
        app.state.node_server = server
        server.run(sockets=[sock])
        return 0
    finally:
        try:
            sock.close()
        except OSError:
            pass
        cleanup = getattr(app.state, "registry", None)
        if cleanup is not None:
            cleanup.cleanup()
