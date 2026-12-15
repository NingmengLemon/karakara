"""节点面：显式开启的远程节点注册入口。

节点面与控制面分开监听；只有配置了 ``KARAKARA_NODE_HOST`` /
``KARAKARA_NODE_PORT`` 才会启动。注册要求预共享令牌，并探测节点
``/v1/info`` 与 ``/v1/health`` 后才把非受管实例放进池。
"""

from __future__ import annotations

import logging
from typing import Any

import requests
from fastapi import Depends, FastAPI, Request
from karakara_core.adapters import DefaultRegistry
from karakara_core.compute import EndpointSpec, Pool
from karakara_core.compute.errors import ComputeError
from karakara_runtime.node import PROTOCOL_VERSION
from karakara_runtime.node_server import verify_bearer_token

from karakara_engine.app.error_handlers import install_error_handlers
from karakara_engine.config import Settings
from karakara_engine.errors import ApiError
from karakara_engine.schemas import (
    NodeRegistrationRequest,
    NodeRegistrationResponse,
)

logger = logging.getLogger(__name__)


def _authorize(request: Request, settings: Settings) -> None:
    token = settings.node_token
    if not token or not verify_bearer_token(
        request.headers.get("authorization"), token
    ):
        raise ApiError(
            401,
            "unauthorized",
            "节点面令牌缺失或不匹配",
            remediation="请求头带 Authorization: Bearer <KARAKARA_NODE_TOKEN>。",
        )


def _probe(url: str, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}"}
    try:
        info_response = requests.post(
            f"{url}/v1/info", json={}, headers=headers, timeout=5.0
        )
        health_response = requests.get(f"{url}/v1/health", headers=headers, timeout=5.0)
    except requests.RequestException as exc:
        raise ApiError(
            502,
            "node_unreachable",
            f"无法连接远程节点 {url}: {exc}",
            remediation="确认节点已启动、地址可达，并检查防火墙/VPN。",
        ) from exc
    for label, response in (("info", info_response), ("health", health_response)):
        if not response.ok:
            raise ApiError(
                502,
                "node_unreachable",
                f"远程节点 {label} 探测失败: HTTP {response.status_code}",
                detail=response.text[:300],
                remediation="检查节点令牌与节点状态。",
            )
    try:
        info = info_response.json()
        health = health_response.json()
    except ValueError as exc:
        raise ApiError(
            502,
            "registration_rejected",
            f"远程节点返回了非 JSON 响应: {exc}",
            remediation="确认目标地址运行的是 karakara 计算节点且版本匹配。",
        ) from exc
    if not isinstance(info, dict) or not isinstance(health, dict):
        raise ApiError(
            502,
            "registration_rejected",
            "远程节点探测响应必须是 JSON 对象",
            remediation="确认目标地址运行的是 karakara 计算节点且版本匹配。",
        )
    return info, health


def create_node_app(pool: Pool, settings: Settings) -> FastAPI:
    """构造节点面 FastAPI 应用。"""
    if not settings.node_token:
        raise ValueError("节点面需要 KARAKARA_NODE_TOKEN")
    app = FastAPI(title="karakara-engine-node-plane", version="1.0.0")
    install_error_handlers(app)

    def require_token(request: Request) -> None:
        _authorize(request, settings)

    @app.get("/v1/health")
    def node_plane_health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(
        "/v1/nodes/register",
        response_model=NodeRegistrationResponse,
    )
    def register(
        body: NodeRegistrationRequest,
        _: Any = Depends(require_token),
    ) -> NodeRegistrationResponse:
        """登记一个已启动的远程节点；同一 URL 重复登记幂等。"""
        from karakara_core.backends import ALIGNER_BACKENDS, SEPARATOR_BACKENDS

        from karakara_engine.security import validate_node_url

        if body.protocol != PROTOCOL_VERSION:
            raise ApiError(
                400,
                "protocol_mismatch",
                f"节点协议版本不匹配: 期望 {PROTOCOL_VERSION}，收到 {body.protocol}",
                remediation="升级节点或 engine 到同一协议版本。",
            )
        registry = (
            SEPARATOR_BACKENDS if body.capability == "separator" else ALIGNER_BACKENDS
        )
        if body.backend not in registry:
            raise ApiError(
                400,
                "registration_rejected",
                f"未登记的 {body.capability} 后端: {body.backend!r}",
                remediation="检查节点声明的 capability/backend。",
            )
        try:
            url = validate_node_url(body.url, settings.allowed_node_hosts())
        except ValueError as exc:
            raise ApiError(
                400,
                "registration_rejected",
                str(exc),
                remediation=(
                    "把节点 host 加入 KARAKARA_NODE_ALLOWED_HOSTS，并使用 http/https URL。"
                ),
            ) from exc
        info, health = _probe(url, settings.node_token or "")
        if health.get("status") != "ok":
            raise ApiError(
                502,
                "registration_rejected",
                f"远程节点 health 状态异常: {health.get('status')!r}",
                remediation="检查远程节点日志并确认节点健康后重新注册。",
            )
        if info.get("protocol") != PROTOCOL_VERSION:
            raise ApiError(
                400,
                "protocol_mismatch",
                f"节点 /v1/info 协议版本不匹配: {info.get('protocol')!r}",
                remediation="升级节点或 engine 到同一协议版本。",
            )
        if info.get("capability") != body.capability:
            raise ApiError(
                400,
                "registration_rejected",
                f"节点能力不匹配: 期望 {body.capability}，收到 {info.get('capability')!r}",
                remediation="检查节点启动参数与注册请求中的 capability。",
            )
        if info.get("backend") != body.backend:
            raise ApiError(
                400,
                "registration_rejected",
                f"节点后端不匹配: 期望 {body.backend}，收到 {info.get('backend')!r}",
                remediation="检查节点启动参数与注册请求中的 backend。",
            )
        spec = EndpointSpec(
            capability=body.capability,
            backend=body.backend,
            url=url,
        )
        worker, managed = DefaultRegistry(node_token=settings.node_token).build(spec)
        if managed:
            worker.close()  # type: ignore[attr-defined]
            raise ApiError(
                500,
                "internal_error",
                "远程节点被误判为受管节点",
            )
        try:
            status_obj = pool.register_external(spec, worker, info=info)
        except ComputeError as exc:
            try:
                worker.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            raise ApiError(503, exc.code, str(exc), retryable=exc.retryable) from exc
        return NodeRegistrationResponse(
            instance_id=status_obj.instance_id,
            capability=status_obj.capability,
            backend=spec.backend,
            state=str(status_obj.state),
        )

    return app
