"""实例管理：列出、预热、查看与停止计算节点实例。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from karakara_core.compute import EndpointSpec, Pool, StopMode
from karakara_core.compute.errors import ComputeError, NotManaged

from karakara_engine.app.dependencies import get_pool, get_settings
from karakara_engine.config import Settings
from karakara_engine.errors import ApiError
from karakara_engine.schemas import InstanceStatusResponse, InstanceWarmRequest

router = APIRouter(tags=["instances"])

DEFAULT_WAIT_TIMEOUT_S = 30.0

_COMPUTE_STATUS: dict[str, int] = {
    "invalid_request": 422,
    "model_missing": 422,
    "protocol_mismatch": 422,
    "executable_missing": 422,
    "not_implemented": 422,
    "spawn_failed": 500,
    "node_unreachable": 502,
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
        remediation="检查计算节点是否已同步/已启动，以及模型与设备配置。",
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
    command = (
        settings.separator_cmd
        if request.capability == "separator"
        else (settings.aligner_cmd if settings.aligner_url is None else None)
    )
    url = settings.aligner_url if request.capability == "aligner" else None
    return EndpointSpec(
        capability=request.capability,
        backend=request.backend,
        model=request.model,
        device=request.device,
        model_dir=Path(request.model_dir) if request.model_dir else None,
        command=command,
        url=url,
        request_timeout_s=(
            settings.separator_timeout_s
            if request.capability == "separator"
            else settings.aligner_timeout_s
        ),
    )


def _synthetic_starting(
    request: InstanceWarmRequest,
    status_obj: Any | None,
    *,
    managed: bool,
) -> InstanceStatusResponse:
    if status_obj is not None:
        return _status_response(status_obj)
    return InstanceStatusResponse(
        instance_id="",
        capability=request.capability,
        backend=request.backend,
        model=request.model,
        device=request.device,
        model_dir=request.model_dir,
        state="starting",
        managed=managed,
        active_leases=0,
    )


def _is_managed_spec(spec: EndpointSpec) -> bool:
    if spec.url is not None:
        return False
    if spec.command is not None:
        return True
    # 未显式配置 command/url 时沿用 Registry 的默认：分离默认拉本地节点，
    # 对齐默认连已有外部服务。
    return spec.capability == "separator"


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
    if wait != "ready":
        try:
            status_obj = resolved.warm(spec)
        except ComputeError as exc:
            raise _compute_api_error(exc) from exc
        return _status_response(status_obj)
    box: dict[str, Any] = {}
    error_box: list[BaseException] = []

    def _warm() -> None:
        try:
            box["status"] = resolved.warm(spec)
        except BaseException as exc:  # noqa: BLE001 - 传回请求线程
            error_box.append(exc)

    thread = threading.Thread(target=_warm, name="karakara-warm-instance", daemon=True)
    thread.start()
    effective_timeout = timeout_s if timeout_s is not None else DEFAULT_WAIT_TIMEOUT_S
    thread.join(effective_timeout)
    if not thread.is_alive():
        if error_box:
            exc = error_box[0]
            if isinstance(exc, ComputeError):
                raise _compute_api_error(exc) from exc
            raise exc
        response.status_code = 200
        return _status_response(box["status"])
    # 超时：返回当前状态，后台线程继续把实例带就绪。
    current = None
    for item in resolved.list(capability=request.capability):
        if item.spec.key() == spec.key():
            current = item
            break
    return _synthetic_starting(request, current, managed=_is_managed_spec(spec))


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
            remediation="外部节点由它自己的宿主关闭，engine 只清理本地句柄。",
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
