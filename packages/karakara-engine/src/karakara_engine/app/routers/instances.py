"""实例管理：列出、预热、查看与停止计算节点实例。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from karakara_core.backends import (
    resolve_timeout,
    scan_local_models,
    validate_separator_model,
)
from karakara_core.compute import EndpointSpec, InstanceState, Pool, StopMode
from karakara_core.compute.errors import ComputeError, NotManaged
from karakara_core.errors import InvalidOptions

from karakara_engine.app.dependencies import get_pool, get_settings
from karakara_engine.config import Settings
from karakara_engine.errors import ApiError, remediation_for_compute_code
from karakara_engine.schemas import (
    InstanceStatusResponse,
    InstanceWarmRequest,
    ModelsResponse,
)

router = APIRouter(tags=["instances"])

DEFAULT_WAIT_TIMEOUT_S = 30.0

_COMPUTE_STATUS: dict[str, int] = {
    "invalid_request": 422,
    "model_missing": 422,
    "protocol_mismatch": 422,
    "executable_missing": 422,
    "not_implemented": 422,
    "decode_failed": 422,
    "cancelled": 409,
    "stopped": 409,
    "spawn_failed": 500,
    "node_exited": 502,
    "crashed": 502,
    "node_unreachable": 502,
    "timeout": 504,
    "out_of_memory": 503,
    "pool_closed": 503,
    "busy_timeout": 503,
}


def _compute_api_error(exc: ComputeError) -> ApiError:
    status_code = _COMPUTE_STATUS.get(exc.code, 500)
    return ApiError(
        status_code,
        exc.code,
        str(exc),
        retryable=exc.retryable,
        detail=type(exc).__name__,
        remediation=remediation_for_compute_code(exc.code),
    )


def _status_response(status_obj: Any) -> InstanceStatusResponse:
    spec = status_obj.spec
    return InstanceStatusResponse(
        instance_id=status_obj.instance_id,
        capability=status_obj.capability,
        backend=spec.backend,
        model=spec.model,
        device=spec.device,
        model_dir=str(spec.model_dir) if spec.model_dir is not None else None,
        state=str(status_obj.state),
        managed=status_obj.managed,
        active_leases=status_obj.active_leases,
        info=status_obj.info,
        error=status_obj.error,
    )


def _require_pool(pool: Pool | None) -> Pool:
    if pool is None:
        raise ApiError(
            503,
            "pool_unavailable",
            "engine 当前没有计算池（测试注入模式）",
            remediation="用默认服务工厂启动 engine。",
        )
    return pool


def _spec_from_request(
    request: InstanceWarmRequest, settings: Settings
) -> EndpointSpec:
    if request.capability == "separator":
        try:
            validate_separator_model(request.model)
        except InvalidOptions as exc:
            raise ApiError(
                422,
                "invalid_request",
                str(exc),
                remediation=remediation_for_compute_code("invalid_request"),
            ) from exc
    if request.capability == "separator":
        command = settings.command_for_separator(request.backend)
        configured_model_dir = settings.model_dir_for_separator(request.backend)
        url = None
    else:
        command = (
            settings.command_for_aligner(request.backend)
            if settings.aligner_url is None
            else None
        )
        configured_model_dir = settings.model_dir_for_aligner(request.backend)
        url = settings.aligner_url
    effective_model_dir = (
        Path(request.model_dir) if request.model_dir else configured_model_dir
    )
    return EndpointSpec(
        capability=request.capability,
        backend=request.backend,
        model=request.model,
        device=request.device,
        model_dir=effective_model_dir,
        command=command,
        url=url,
        request_timeout_s=resolve_timeout(
            settings.separator_timeout_s
            if request.capability == "separator"
            else settings.aligner_timeout_s
        ),
    )


@router.get("/models", response_model=ModelsResponse)
def list_models(
    settings: Annotated[Settings, Depends(get_settings)],
    capability: Annotated[Literal["separator", "aligner"], Query()],
    backend: Annotated[str, Query()],
) -> ModelsResponse:
    """扫描当前配置目录，返回本机可用模型名列表（不拉起计算节点）。"""
    configured_dir = (
        settings.model_dir_for_separator(backend)
        if capability == "separator"
        else settings.model_dir_for_aligner(backend)
    )
    try:
        resolved_dir, models, default_model = scan_local_models(
            capability, backend, configured_dir
        )
    except InvalidOptions as exc:
        raise ApiError(
            422,
            "invalid_request",
            str(exc),
            remediation=remediation_for_compute_code("invalid_request"),
        ) from exc
    return ModelsResponse(
        capability=capability,
        backend=backend,
        model_dir=str(resolved_dir),
        exists=resolved_dir.is_dir(),
        models=models,
        default_model=default_model,
    )


@router.get("/instances", response_model=list[InstanceStatusResponse])
def list_instances(
    pool: Annotated[Pool | None, Depends(get_pool)],
    capability: Annotated[Literal["separator", "aligner"] | None, Query()] = None,
) -> list[InstanceStatusResponse]:
    """全部实例状态；可按能力过滤。"""
    resolved = _require_pool(pool)
    return [_status_response(item) for item in resolved.list(capability=capability)]


@router.post(
    "/instances",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=InstanceStatusResponse,
)
def warm_instance(
    request: InstanceWarmRequest,
    response: Response,
    pool: Annotated[Pool | None, Depends(get_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
    wait: Annotated[Literal["ready"] | None, Query()] = None,
    timeout_s: Annotated[float | None, Query(gt=0)] = None,
) -> InstanceStatusResponse:
    """预热一个本地受管实例；同 spec 幂等。"""
    resolved = _require_pool(pool)
    spec = _spec_from_request(request, settings)
    wait_ready = wait == "ready"
    effective_timeout = (
        (timeout_s if timeout_s is not None else DEFAULT_WAIT_TIMEOUT_S)
        if wait_ready
        else None
    )
    try:
        status_obj = resolved.warm(
            spec,
            wait_ready=wait_ready,
            timeout_s=effective_timeout,
        )
    except ComputeError as exc:
        raise _compute_api_error(exc) from exc
    if wait_ready and status_obj.state is not InstanceState.STARTING:
        response.status_code = status.HTTP_200_OK
    return _status_response(status_obj)


@router.get("/instances/{instance_id}", response_model=InstanceStatusResponse)
def get_instance(
    instance_id: str,
    pool: Annotated[Pool | None, Depends(get_pool)],
) -> InstanceStatusResponse:
    resolved = _require_pool(pool)
    status_obj = resolved.get(instance_id)
    if status_obj is None:
        raise ApiError(
            404,
            "instance_not_found",
            f"实例不存在或已退出: {instance_id}",
            remediation="GET /v1/instances 查看当前实例列表。",
        )
    return _status_response(status_obj)


@router.delete("/instances/{instance_id}", response_model=InstanceStatusResponse)
def stop_instance(
    instance_id: str,
    pool: Annotated[Pool | None, Depends(get_pool)],
    mode: Annotated[Literal["graceful", "force"], Query()] = "graceful",
) -> InstanceStatusResponse:
    resolved = _require_pool(pool)
    try:
        status_obj = resolved.stop(instance_id, StopMode(mode))
    except NotManaged as exc:
        raise ApiError(
            409,
            "not_managed",
            str(exc),
            remediation=remediation_for_compute_code("not_managed"),
        ) from exc
    except ComputeError as exc:
        if exc.code == "invalid_request":
            raise ApiError(
                404,
                "instance_not_found",
                str(exc),
                remediation="GET /v1/instances 查看当前实例列表。",
            ) from exc
        raise _compute_api_error(exc) from exc
    return _status_response(status_obj)
