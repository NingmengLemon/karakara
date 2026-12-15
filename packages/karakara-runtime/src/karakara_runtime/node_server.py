"""计算节点服务端公共运行时：鉴权、错误分类、握手启动与向 engine 主动注册。

与纯数据契约模块 :mod:`karakara_runtime.node` 分离，避免把 socket / uvicorn /
urllib 带入仅需协议数据结构的调用方。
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
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from karakara_runtime.node import PROTOCOL_VERSION, Capability, ErrorCode, Handshake

logger = logging.getLogger(__name__)
_HTTP_OK = 200
_REGISTER_ATTEMPTS = 3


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


def _wait_local_health(
    host: str, port: int, token: str | None, timeout_s: float = 15.0
) -> bool:
    connect_host = (
        "127.0.0.1" if host in {"0.0.0.0", ""} else ("::1" if host == "::" else host)
    )
    if ":" in connect_host and not connect_host.startswith("["):
        connect_host = f"[{connect_host}]"
    url = f"http://{connect_host}:{port}/v1/health"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            req = urllib_request.Request(url, headers=headers, method="GET")
            with urllib_request.urlopen(req, timeout=1.0) as resp:
                if resp.status == _HTTP_OK:
                    return True
        except (OSError, urllib_error.URLError):
            time.sleep(0.1)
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
    original_stdout = sys.stdout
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
                if not _wait_local_health(host, actual_port, token):
                    logger.error("节点本地 HTTP 未就绪，跳过向 %s 注册", engine_url)
                    return
                for attempt in range(_REGISTER_ATTEMPTS):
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
                        return
                    except Exception:
                        if attempt == _REGISTER_ATTEMPTS - 1:
                            logger.exception("向 engine %s 注册节点失败", engine_url)
                        else:
                            time.sleep(0.5 * (attempt + 1))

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
        sys.stdout = original_stdout
        try:
            sock.close()
        except OSError:
            pass
        cleanup = getattr(app.state, "registry", None)
        if cleanup is not None:
            cleanup.cleanup()
