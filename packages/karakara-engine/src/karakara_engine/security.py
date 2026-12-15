"""engine 的地址边界：控制面回环限制与节点 URL 白名单。"""

from __future__ import annotations

import ipaddress
from collections.abc import Collection
from urllib.parse import urlsplit

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def is_loopback_host(host: str) -> bool:
    """判断一个地址/主机名是否只指向本机回环。"""
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_control_host(host: str) -> None:
    """控制面只能绑定回环地址（127.0.0.1 或 ::1）。"""
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError(
            f"KARAKARA_ENGINE_HOST 只能是回环地址（127.0.0.1 或 ::1），当前 {host!r}"
        )


def validate_node_url(url: str, allowed_hosts: Collection[str]) -> str:
    """校验远程节点 URL：http/https、无凭据、host 在白名单内。"""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"节点 URL 只支持 http/https: {url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("节点 URL 不能带凭据")
    host = parsed.hostname
    if not host:
        raise ValueError(f"节点 URL 缺少 host: {url!r}")
    if host not in allowed_hosts:
        raise ValueError(f"节点 host 不在白名单内: {host!r}")
    return url.rstrip("/")
