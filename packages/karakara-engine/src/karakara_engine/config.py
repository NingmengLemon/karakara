"""engine 的进程配置：只从环境变量读，不从命令行读。

命令行只负责拉起 uvicorn（``karakara-engine`` / ``python -m karakara_engine``），
业务参数全部来自环境变量。默认只监听 localhost；监听 ``0.0.0.0`` 时没有鉴权，
必须由使用者明确设置，见 :class:`Settings` 的注释。

设计依据见 ``docs/design/2026-12-08-engine-app-refactor.md`` §6.5。
"""

from __future__ import annotations

import os
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from karakara_engine.security import validate_control_host

#: 默认只绑定本机回环地址，避开对齐服务的 8787/8788。
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8790
DEFAULT_CONCURRENCY = 1
DEFAULT_JOB_TTL_S = 1800.0
DEFAULT_MAX_ACTIVE_JOBS = 16
DEFAULT_ALIGNER_TIMEOUT_S = 120.0
DEFAULT_SEPARATOR_TIMEOUT_S = 900.0
DEFAULT_WORKER_IDLE_TTL_S = 900.0
DEFAULT_SHUTDOWN_GRACE_S = 15.0
DEFAULT_LOG_LEVEL = "info"
MAX_PORT = 65535

#: 单个音频文件的上传上限；超过时 endpoint 返回 413。
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
#: HTTP 请求体的总上限，给 multipart 边界与 lyrics/options 字段留出余量。
MAX_REQUEST_BODY_BYTES = MAX_UPLOAD_BYTES + 8 * 1024 * 1024
#: `/v1/align` 接受 audio（以及可选的 vocals）与两个文本字段（lyrics/options）。
MAX_FORM_FILES = 2
MAX_FORM_FIELDS = 2
MAX_FORM_PART_BYTES = 8 * 1024 * 1024


def _env_text(name: str, default: str) -> str:
    raw = os.environ.get(name)
    return raw if raw else default


def _env_int(
    name: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    """读一个整数环境变量；非法值直接报错，不静默退回默认值。"""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是整数，当前值 {raw!r}") from exc
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ValueError(f"{name} 必须在 {bounds} 内，当前值 {value}")
    return value


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    """读一个浮点环境变量；非法值直接报错，不静默退回默认值。"""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是数字，当前值 {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} 必须 >= {minimum}，当前值 {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """engine 的启动配置。

    Attributes:
        host: uvicorn 绑定地址；默认 ``127.0.0.1``。改成 ``0.0.0.0`` 等于把无鉴权
            的计算接口暴露到网络，必须由部署方显式承担。
        port: uvicorn 端口；默认 8790。
        temp_dir: job 临时目录的根；``None`` 用系统临时目录下的 ``karakara-engine``。
        aligner_url: engine 连接的对齐服务地址；HTTP 请求不能覆盖。
        aligner_allowed_hosts: 旧版客户端 aligner_url 白名单遗留字段；HTTP 请求
            现在不接受 aligner_url，保留字段仅为配置兼容。
        concurrency: 同时执行的 job 数；默认 1（GPU 分离/对齐会抢显存）。
        job_ttl_s: job 结束后临时产物保留秒数；默认 1800。
        max_active_jobs: queued + running 的 job 上限；超出直接 429，不无限排队。
        aligner_timeout_s: 对齐 HTTP 请求默认超时；``<= 0`` 表示不超时。
        separator_timeout_s: 单次人声分离请求默认超时；``<= 0`` 表示不超时。
        separator_cmd: 分离 worker 的显式启动命令；``None`` 用后端登记表的默认命令。
        aligner_cmd: 对齐节点的显式本地启动命令；给出且未配置 aligner_url 时
            engine 拉起受管本地对齐节点，而不是连默认地址。
        worker_idle_ttl_s: 空闲实例回收秒数；``0`` 表示不回收。
        shutdown_grace_s: 关闭时等待在跑请求完成的秒数。
        node_host / node_port: 显式开启的节点面监听地址与端口；两者都不配置时节点面关闭。
        node_token: 节点面预共享令牌，同时用于 engine 调用远程节点。
        node_allowed_hosts: 远程节点 URL 允许的 host 白名单（回环始终允许）。
        log_level: 诊断日志级别。
        log_file: 额外写一份诊断日志的文件路径。
    """

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    temp_dir: Path | None = None
    aligner_url: str | None = None
    aligner_allowed_hosts: frozenset[str] = frozenset()
    concurrency: int = DEFAULT_CONCURRENCY
    job_ttl_s: float = DEFAULT_JOB_TTL_S
    max_active_jobs: int = DEFAULT_MAX_ACTIVE_JOBS
    aligner_timeout_s: float = DEFAULT_ALIGNER_TIMEOUT_S
    separator_timeout_s: float = DEFAULT_SEPARATOR_TIMEOUT_S
    separator_cmd: tuple[str, ...] | None = None
    aligner_cmd: tuple[str, ...] | None = None
    worker_idle_ttl_s: float = DEFAULT_WORKER_IDLE_TTL_S
    shutdown_grace_s: float = DEFAULT_SHUTDOWN_GRACE_S
    node_host: str | None = None
    node_port: int | None = None
    node_token: str | None = None
    node_allowed_hosts: frozenset[str] = frozenset()
    log_level: str = DEFAULT_LOG_LEVEL
    log_file: str | None = None

    def __post_init__(self) -> None:
        validate_control_host(self.host)
        if (self.node_host is None) != (self.node_port is None):
            raise ValueError("KARAKARA_NODE_HOST 与 KARAKARA_NODE_PORT 必须同时配置")
        if self.node_host is not None and not self.node_token:
            raise ValueError("开启节点面必须设置 KARAKARA_NODE_TOKEN")
        if self.node_port is not None and not 0 <= self.node_port <= MAX_PORT:
            raise ValueError("KARAKARA_NODE_PORT 必须在 0..65535 内")

    @property
    def node_plane_enabled(self) -> bool:
        return self.node_host is not None and self.node_port is not None

    def allowed_node_hosts(self) -> frozenset[str]:
        hosts = {"127.0.0.1", "localhost", "::1", *self.node_allowed_hosts}
        if self.aligner_url:
            host = urlsplit(self.aligner_url).hostname
            if host:
                hosts.add(host)
        if self.node_host and self.node_host not in {"0.0.0.0", "::"}:
            hosts.add(self.node_host)
        return frozenset(hosts)

    @classmethod
    def from_env(cls) -> Settings:
        """按 ``KARAKARA_*`` 环境变量构造配置。"""
        temp_raw = os.environ.get("KARAKARA_TEMP_DIR")
        node_host_raw = os.environ.get("KARAKARA_NODE_HOST") or None
        node_port_raw = os.environ.get("KARAKARA_NODE_PORT")
        node_port = (
            _env_int(
                "KARAKARA_NODE_PORT",
                0,
                minimum=0,
                maximum=MAX_PORT,
            )
            if node_port_raw
            else None
        )
        allowed_raw = os.environ.get("KARAKARA_NODE_ALLOWED_HOSTS", "")
        allowed = frozenset(
            item.strip() for item in allowed_raw.split(",") if item.strip()
        )
        aligner_cmd_raw = os.environ.get("KARAKARA_ALIGNER_CMD", "").strip()
        aligner_cmd = (
            tuple(shlex.split(aligner_cmd_raw, posix=os.name != "nt"))
            if aligner_cmd_raw
            else None
        )
        separator_cmd_raw = os.environ.get("KARAKARA_SEPARATOR_CMD", "").strip()
        separator_cmd = (
            tuple(shlex.split(separator_cmd_raw, posix=os.name != "nt"))
            if separator_cmd_raw
            else None
        )
        return cls(
            host=_env_text("KARAKARA_ENGINE_HOST", DEFAULT_HOST),
            port=_env_int(
                "KARAKARA_ENGINE_PORT",
                DEFAULT_PORT,
                minimum=1,
                maximum=65535,
            ),
            temp_dir=Path(temp_raw) if temp_raw else None,
            aligner_url=_env_text("KARAKARA_ALIGNER_URL", "") or None,
            aligner_allowed_hosts=frozenset(
                part.strip().lower()
                for part in os.environ.get("KARAKARA_ALIGNER_ALLOWED_HOSTS", "").split(
                    ","
                )
                if part.strip()
            ),
            concurrency=_env_int(
                "KARAKARA_CONCURRENCY", DEFAULT_CONCURRENCY, minimum=1
            ),
            job_ttl_s=_env_float("KARAKARA_JOB_TTL_S", DEFAULT_JOB_TTL_S),
            max_active_jobs=_env_int(
                "KARAKARA_MAX_ACTIVE_JOBS", DEFAULT_MAX_ACTIVE_JOBS, minimum=1
            ),
            aligner_timeout_s=_env_float(
                "KARAKARA_ALIGNER_TIMEOUT", DEFAULT_ALIGNER_TIMEOUT_S
            ),
            separator_timeout_s=_env_float(
                "KARAKARA_SEPARATOR_TIMEOUT", DEFAULT_SEPARATOR_TIMEOUT_S
            ),
            separator_cmd=separator_cmd,
            aligner_cmd=aligner_cmd,
            worker_idle_ttl_s=_env_float(
                "KARAKARA_WORKER_IDLE_TTL_S", DEFAULT_WORKER_IDLE_TTL_S
            ),
            shutdown_grace_s=_env_float(
                "KARAKARA_SHUTDOWN_GRACE_S", DEFAULT_SHUTDOWN_GRACE_S
            ),
            node_host=node_host_raw,
            node_port=node_port,
            node_token=os.environ.get("KARAKARA_NODE_TOKEN") or None,
            node_allowed_hosts=allowed,
            log_level=_env_text("KARAKARA_LOG_LEVEL", DEFAULT_LOG_LEVEL),
            log_file=_env_text("KARAKARA_LOG_FILE", "") or None,
        )

    def resolved_temp_dir(self) -> Path:
        """job 临时目录根：显式配置优先，否则用系统临时目录。"""
        if self.temp_dir is not None:
            return self.temp_dir
        return Path(tempfile.gettempdir()) / "karakara-engine"

    def allowed_aligner_hosts(self) -> frozenset[str]:
        """允许的 aligner host；回环地址始终允许，另加配置的 host。"""
        hosts = {"127.0.0.1", "localhost", "::1"}
        hosts.update(self.aligner_allowed_hosts)
        if self.aligner_url:
            hostname = urlsplit(self.aligner_url).hostname
            if hostname:
                hosts.add(hostname.lower())
        return frozenset(hosts)
