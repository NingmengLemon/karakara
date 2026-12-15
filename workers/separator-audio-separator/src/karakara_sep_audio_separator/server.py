"""audio-separator 分离节点的 HTTP 服务（薄封装，复用 karakara_runtime.separator_node）。"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from karakara_runtime.node import Capability
from karakara_runtime.node_server import run_uvicorn_node
from karakara_runtime.separator_node import (
    ApiError,
    SeparatorBackend,
    create_separator_app,
    read_json_body,
)
from starlette.concurrency import run_in_threadpool

__all__ = ["ApiError", "SeparatorBackend", "create_app", "run_node"]


def create_app(
    backend: SeparatorBackend,
    *,
    token: str | None = None,
) -> FastAPI:
    app = create_separator_app(
        backend,
        token=token,
        logger_name="karakara.sep_audio_separator.node",
    )

    @app.post("/v1/list_models")
    async def list_models(request: Request) -> dict[str, Any]:
        data = await read_json_body(request)
        list_fn = getattr(backend, "list_models", None)
        if not callable(list_fn):
            raise ApiError(501, "not_implemented", "后端不支持 list_models")
        models = await run_in_threadpool(
            list_fn, data.get("model_dir"), data.get("list_filter")
        )
        return {"models": models}

    return app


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
