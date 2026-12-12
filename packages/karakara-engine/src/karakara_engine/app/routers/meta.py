"""元信息：health / version / engine_manifest。``/openapi.json`` 由 FastAPI 生成。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from karakara_engine.app.dependencies import get_manifest
from karakara_engine.schemas import (
    EngineManifestResponse,
    HealthResponse,
    VersionResponse,
)

router = APIRouter(tags=["meta"])


@router.get("/health", response_model=HealthResponse)
def health(
    manifest: Annotated[EngineManifestResponse, Depends(get_manifest)],
) -> HealthResponse:
    """存活与版本；app 启动时用它判断 engine 是否就绪。"""
    return HealthResponse(status="ok", version=manifest.version)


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
    manifest: Annotated[EngineManifestResponse, Depends(get_manifest)],
) -> EngineManifestResponse:
    """名称、版本、API 版本、端口、能力与默认值。"""
    return manifest
