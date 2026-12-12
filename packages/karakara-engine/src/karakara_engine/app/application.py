"""FastAPI 应用工厂。

``create_app`` 是唯一组装点：配置、manifest、job manager 与路由都在这里接起来。
测试通过 ``service_factory`` 注入假服务，不碰真实 HFA/Demucs。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from karakara_engine import __version__
from karakara_engine.app.error_handlers import install_error_handlers
from karakara_engine.app.routers import align, jobs, meta
from karakara_engine.config import (
    MAX_FORM_FIELDS,
    MAX_FORM_FILES,
    MAX_FORM_PART_BYTES,
    MAX_REQUEST_BODY_BYTES,
    Settings,
)
from karakara_engine.engine_manifest import load_engine_manifest
from karakara_engine.jobs.manager import JobManager
from karakara_engine.jobs.runner import (
    AlignJobRunner,
    ServiceFactory,
    build_default_service_factory,
)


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
    factory = service_factory or build_default_service_factory(resolved_settings)
    manager = JobManager(
        runner=AlignJobRunner(factory),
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
            close = getattr(factory, "close", None)
            if callable(close):
                close()

    app = FastAPI(
        title="karakara-engine",
        version=__version__,
        description="karakara 的无状态 HTTP 后端：align job、进度、取消与产物下载。",
        max_body_size=max_body_size,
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
    app.state.service_factory = factory

    install_error_handlers(app)
    app.include_router(meta.router, prefix="/v1")
    app.include_router(align.router, prefix="/v1")
    app.include_router(jobs.router, prefix="/v1")
    return app
