"""元信息：health / version / engine_manifest。``/openapi.json`` 由 FastAPI 生成。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from karakara_core.compute import Pool

from karakara_engine.app.dependencies import (
    get_job_manager,
    get_manifest,
    get_pool,
    get_settings,
)
from karakara_engine.config import Settings
from karakara_engine.jobs.manager import JobManager
from karakara_engine.schemas import (
    EngineManifestResponse,
    HealthResponse,
    PoolSummaryResponse,
    ShutdownResponse,
    VersionResponse,
)

router = APIRouter(tags=["meta"])


@router.get("/health", response_model=HealthResponse)
def health(
    manifest: Annotated[EngineManifestResponse, Depends(get_manifest)],
    pool: Annotated[Pool | None, Depends(get_pool)],
) -> HealthResponse:
    """存活、版本与池摘要；app 启动时用它判断 engine 是否就绪。"""
    if pool is None:
        summary = PoolSummaryResponse()
    else:
        value = pool.summary()
        summary = PoolSummaryResponse(
            instances=value.instances,
            busy=value.busy,
            waiting=value.waiting,
        )
    return HealthResponse(status="ok", version=manifest.version, pool=summary)


@router.get("/version", response_model=VersionResponse)
def version(
    manifest: Annotated[EngineManifestResponse, Depends(get_manifest)],
) -> VersionResponse:
    """简短版本信息。"""
    return VersionResponse(
        name=manifest.name,
        version=manifest.version,
        api_version=manifest.api_version,
    )


@router.get("/engine_manifest", response_model=EngineManifestResponse)
def engine_manifest(
    request: Request,
    manifest: Annotated[EngineManifestResponse, Depends(get_manifest)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> EngineManifestResponse:
    """名称、版本、API 版本、端口、能力与默认值；端口/并发按当前配置覆盖。"""
    defaults = dict(manifest.defaults)
    defaults.update(
        {
            "concurrency": settings.concurrency,
            "job_ttl_s": settings.job_ttl_s,
            "worker_idle_ttl_s": settings.worker_idle_ttl_s,
            "shutdown_grace_s": settings.shutdown_grace_s,
        }
    )
    actual_port = getattr(request.app.state, "actual_port", None)
    port = (
        actual_port
        if isinstance(actual_port, int) and actual_port > 0
        else settings.port
    )
    return manifest.model_copy(update={"port": port, "defaults": defaults})


@router.post(
    "/shutdown",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ShutdownResponse,
)
def shutdown(
    request: Request,
    manager: Annotated[JobManager, Depends(get_job_manager)],
) -> ShutdownResponse:
    """触发 engine 优雅退出；只置服务器退出标志，不在请求线程里关池。"""
    manager.begin_shutdown()
    server = getattr(request.app.state, "uvicorn_server", None)
    if server is not None:
        server.should_exit = True
    return ShutdownResponse()
