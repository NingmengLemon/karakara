"""FastAPI 依赖：从 ``app.state`` 取配置、job manager 与 manifest。"""

from __future__ import annotations

from typing import cast

from fastapi import Request
from karakara_core.compute import Pool

from karakara_engine.config import Settings
from karakara_engine.jobs.manager import JobManager
from karakara_engine.schemas import EngineManifestResponse


def get_settings(request: Request) -> Settings:
    """当前 engine 的启动配置。"""
    return cast(Settings, request.app.state.settings)


def get_job_manager(request: Request) -> JobManager:
    """进程级 job manager。"""
    return cast(JobManager, request.app.state.job_manager)


def get_manifest(request: Request) -> EngineManifestResponse:
    """启动时加载并校验过的 manifest。"""
    return cast(EngineManifestResponse, request.app.state.manifest)


def get_pool(request: Request) -> Pool | None:
    """进程级计算池；测试注入 service_factory 时可能为 ``None``。"""
    return cast(Pool | None, request.app.state.pool)
