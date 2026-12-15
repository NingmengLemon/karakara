"""Demucs 分离节点的 HTTP 服务（薄封装，复用 karakara_runtime.separator_node）。"""

from __future__ import annotations

from fastapi import FastAPI
from karakara_runtime.node import Capability
from karakara_runtime.node_server import run_uvicorn_node
from karakara_runtime.separator_node import (
    ApiError,
    SeparatorBackend,
    create_separator_app,
)

__all__ = ["ApiError", "SeparatorBackend", "create_app", "run_node"]


def create_app(
    backend: SeparatorBackend,
    *,
    token: str | None = None,
) -> FastAPI:
    return create_separator_app(
        backend,
        token=token,
        logger_name="karakara.sep_demucs.node",
    )


def run_node(
    app: FastAPI,
    *,
    capability: Capability,
    backend: str,
    host: str,
    port: int,
    label: str,
    engine_url: str | None = None,
    token: str | None = None,
    advertise_url: str | None = None,
) -> int:
    return run_uvicorn_node(
        app,
        capability=capability,
        backend=backend,
        host=host,
        port=port,
        label=label,
        engine_url=engine_url,
        token=token,
        advertise_url=advertise_url,
    )
