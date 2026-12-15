"""FastAPI 应用工厂。

``create_app`` 是唯一组装点：配置、manifest、job manager 与路由都在这里接起来。
测试通过 ``service_factory`` 注入假服务，不碰真实 HFA/Demucs。
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from karakara_core.compute import Pool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from karakara_engine import __version__
from karakara_engine.app.error_handlers import install_error_handlers
from karakara_engine.app.routers import align, jobs, meta, separate
from karakara_engine.config import (
    MAX_FORM_FIELDS,
    MAX_FORM_FILES,
    MAX_FORM_PART_BYTES,
    MAX_REQUEST_BODY_BYTES,
    Settings,
)
from karakara_engine.engine_manifest import load_engine_manifest
from karakara_engine.jobs.manager import JobManager, JobQueueFull
from karakara_engine.jobs.runner import AlignJobRunner, ServiceFactory


class _BodyLimitMiddleware:
    """在读取 multipart 之前限制请求体，并走统一的 JSON 错误响应。"""

    def __init__(self, app: ASGIApp, max_body_size: int) -> None:
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        content_length = _content_length(scope)
        if content_length is not None and content_length > self.max_body_size:
            await _send_payload_too_large(send)
            return
        total = 0

        async def receive_wrapper() -> Message:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_body_size:
                    raise HTTPException(status_code=413, detail="Content Too Large")
            return message

        await self.app(scope, receive_wrapper, send)


def _content_length(scope: Scope) -> int | None:
    for key, value in scope.get("headers", []):
        if key.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _send_payload_too_large(send: Send) -> None:
    await _send_json(
        send,
        413,
        {
            "code": "payload_too_large",
            "message": "请求体超过 engine 的大小上限",
            "detail": None,
            "remediation": "缩小音频/歌词文件，或调大上传上限后再提交。",
        },
    )


async def _send_json(send: Send, status: int, payload: dict[str, object]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class _UploadReservationMiddleware:
    """在读取上传前占一个 job 槽位，避免大文件先落盘再收到 429。"""

    def __init__(self, app: ASGIApp, manager: JobManager) -> None:
        self.app = app
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") not in {"/v1/align", "/v1/separate"}
        ):
            await self.app(scope, receive, send)
            return
        try:
            reservation = self.manager.reserve_capacity()
        except JobQueueFull as exc:
            await _send_json(
                send,
                429,
                {
                    "code": "queue_full",
                    "message": str(exc),
                    "detail": None,
                    "remediation": "等正在运行的 job 结束或调大 KARAKARA_MAX_ACTIVE_JOBS。",
                },
            )
            return
        scope["karakara.reservation"] = reservation
        try:
            await self.app(scope, receive, send)
        finally:
            reservation.release()


def create_app(
    *,
    settings: Settings | None = None,
    service_factory: ServiceFactory | None = None,
    max_body_size: int | None = MAX_REQUEST_BODY_BYTES,
) -> FastAPI:
    """构造 engine 应用。

    Args:
        settings: 启动配置；``None`` 时读 ``KARAKARA_*`` 环境变量。
        service_factory: core 服务工厂；``None`` 时用真实 ``HttpAligner`` +
            分离 worker。测试注入假工厂后不会加载任何模型或网络。
        max_body_size: 请求体总上限；``None`` 表示不限制（只给测试用）。
    """
    resolved_settings = settings or Settings.from_env()
    manifest = load_engine_manifest()
    pool: Pool | None = None
    if service_factory is None:
        pool = Pool(
            idle_ttl_s=resolved_settings.worker_idle_ttl_s,
            grace_s=resolved_settings.shutdown_grace_s,
        )
        runner = AlignJobRunner(pool=pool, settings=resolved_settings)
    else:
        runner = AlignJobRunner(service_factory=service_factory)
    manager = JobManager(
        runner=runner,
        concurrency=resolved_settings.concurrency,
        job_ttl_s=resolved_settings.job_ttl_s,
        max_active_jobs=resolved_settings.max_active_jobs,
        temp_dir=resolved_settings.resolved_temp_dir(),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        manager.cleanup_orphans()
        try:
            yield
        finally:
            if pool is not None:
                pool.close()
            elif service_factory is not None:
                close = getattr(service_factory, "close", None)
                if callable(close):
                    close()

    app = FastAPI(
        title="karakara-engine",
        version=__version__,
        description="karakara 的无状态 HTTP 后端：align job、进度、取消与产物下载。",
        # body limit 由 _BodyLimitMiddleware 负责，以便统一 413 的 JSON 形状。
        max_body_size=None,
        form_limits={
            "max_files": MAX_FORM_FILES,
            "max_fields": MAX_FORM_FIELDS,
            "max_part_size": MAX_FORM_PART_BYTES,
        },
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.manifest = manifest
    app.state.job_manager = manager
    app.state.pool = pool
    app.state.service_factory = service_factory

    if max_body_size is not None:
        app.add_middleware(_BodyLimitMiddleware, max_body_size=max_body_size)
    app.add_middleware(_UploadReservationMiddleware, manager=manager)
    install_error_handlers(app)
    app.include_router(meta.router, prefix="/v1")
    app.include_router(align.router, prefix="/v1")
    app.include_router(separate.router, prefix="/v1")
    app.include_router(jobs.router, prefix="/v1")
    return app
