"""engine 的进程配置：只从环境变量读，不从命令行读。

命令行只负责拉起 uvicorn（``karakara-engine`` / ``python -m karakara_engine``），
业务参数全部来自环境变量。app 控制面只允许绑定本机回环地址；需要接入远程节点时，
通过 ``KARAKARA_NODE_HOST`` / ``KARAKARA_NODE_PORT`` 与 ``KARAKARA_NODE_TOKEN``
显式开启独立的节点面。
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from karakara_core.backends import resolve_timeout
from karakara_core.compute import EndpointSpec
from karakara_runtime.process import split_command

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


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_command(name: str) -> tuple[str, ...] | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        tokens = split_command(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 命令格式非法: {exc}") from exc
    return tokens or None


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    return Path(raw) if raw else None


@dataclass(frozen=True)
class Settings:
    """engine 的启动配置。

    Attributes:
        host: app 控制面绑定地址；只能是回环地址（``127.0.0.1`` / ``::1`` /
            ``localhost``），显式配置非回环地址时启动直接失败。
        port: uvicorn 端口；默认 8790。
        temp_dir: job 临时目录的根；``None`` 用系统临时目录下的 ``karakara-engine``。
        aligner_url: engine 连接的对齐服务地址；HTTP 请求不能覆盖。
        concurrency: 同时执行的 job 数；默认 1（GPU 分离/对齐会抢显存）。
        job_ttl_s: job 结束后临时产物保留秒数；默认 1800。
        max_active_jobs: queued + running 的 job 上限；超出直接 429，不无限排队。
        aligner_timeout_s: 对齐 HTTP 请求默认超时；``<= 0`` 表示不超时。
        separator_timeout_s: 单次人声分离请求默认超时；``<= 0`` 表示不超时。
        separator_cmd: 分离 worker 的兜底启动命令；低于 ``separator_cmds``、高于后端默认命令。
        separator_cmds: 按分离后端覆盖的启动命令（``KARAKARA_SEPARATOR_CMD_DEMUCS`` 等）。
        aligner_cmd: 对齐节点的显式本地启动命令；``None`` 且未配置 ``aligner_url`` 时
            按后端登记表默认命令拉起受管本地对齐节点（``--port 0``）。
        separator_model_dirs: 按分离后端覆盖的模型目录（``KARAKARA_DEMUCS_MODEL_DIR`` 等）。
        aligner_model_dir: 对齐模型目录覆盖（``KARAKARA_ALIGNER_MODEL_DIR``）。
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
    port_fallback: bool = False
    temp_dir: Path | None = None
    aligner_url: str | None = None
    concurrency: int = DEFAULT_CONCURRENCY
    job_ttl_s: float = DEFAULT_JOB_TTL_S
    max_active_jobs: int = DEFAULT_MAX_ACTIVE_JOBS
    aligner_timeout_s: float = DEFAULT_ALIGNER_TIMEOUT_S
    separator_timeout_s: float = DEFAULT_SEPARATOR_TIMEOUT_S
    separator_cmd: tuple[str, ...] | None = None
    separator_cmds: tuple[tuple[str, tuple[str, ...]], ...] = ()
    aligner_cmd: tuple[str, ...] | None = None
    separator_model_dirs: tuple[tuple[str, Path], ...] = ()
    aligner_model_dir: Path | None = None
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
        hosts = {
            "127.0.0.1",
            "localhost",
            "::1",
            *(item.lower() for item in self.node_allowed_hosts),
        }
        if self.aligner_url:
            host = urlsplit(self.aligner_url).hostname
            if host:
                hosts.add(host.lower())
        if self.node_host and self.node_host not in {"0.0.0.0", "::"}:
            hosts.add(self.node_host.lower())
        return frozenset(hosts)

    def command_for_separator(self, backend: str) -> tuple[str, ...] | None:
        for name, cmd in self.separator_cmds:
            if name == backend:
                return cmd
        return self.separator_cmd

    def model_dir_for_separator(self, backend: str) -> Path | None:
        for name, path in self.separator_model_dirs:
            if name == backend:
                return path
        return None

    def command_for_aligner(self, backend: str) -> tuple[str, ...] | None:
        del backend
        return self.aligner_cmd

    def model_dir_for_aligner(self, backend: str) -> Path | None:
        del backend
        return self.aligner_model_dir

    def build_separator_spec(
        self,
        backend: str,
        *,
        model: str | None = None,
        device: str | None = None,
        model_dir: str | Path | None = None,
        timeout_s: float | None = None,
    ) -> EndpointSpec:
        """按统一规则构造分离端点规格，保证 warm 与 job 命中同一计算池键。"""
        effective_dir = _override_model_dir(
            model_dir, self.model_dir_for_separator(backend)
        )
        effective_timeout = self.separator_timeout_s if timeout_s is None else timeout_s
        return EndpointSpec(
            capability="separator",
            backend=backend,
            model=model,
            device=device,
            model_dir=effective_dir,
            command=self.command_for_separator(backend),
            url=None,
            request_timeout_s=resolve_timeout(effective_timeout),
        )

    def build_aligner_spec(
        self,
        backend: str,
        *,
        model: str | None = None,
        device: str | None = None,
        model_dir: str | Path | None = None,
        timeout_s: float | None = None,
    ) -> EndpointSpec:
        """按统一规则构造对齐端点规格，保证 warm 与 job 命中同一计算池键。"""
        effective_dir = _override_model_dir(
            model_dir, self.model_dir_for_aligner(backend)
        )
        effective_timeout = self.aligner_timeout_s if timeout_s is None else timeout_s
        command = (
            None if self.aligner_url is not None else self.command_for_aligner(backend)
        )
        return EndpointSpec(
            capability="aligner",
            backend=backend,
            model=model,
            device=device,
            model_dir=effective_dir,
            command=command,
            url=self.aligner_url,
            request_timeout_s=resolve_timeout(effective_timeout),
        )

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
            item.strip().lower() for item in allowed_raw.split(",") if item.strip()
        )
        aligner_cmd = _env_command("KARAKARA_ALIGNER_CMD")
        separator_cmd = _env_command("KARAKARA_SEPARATOR_CMD")
        separator_cmds: list[tuple[str, tuple[str, ...]]] = []
        for backend, env_name in (
            ("demucs", "KARAKARA_SEPARATOR_CMD_DEMUCS"),
            ("audio-separator", "KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR"),
        ):
            cmd = _env_command(env_name)
            if cmd is not None:
                separator_cmds.append((backend, cmd))
        separator_model_dirs: list[tuple[str, Path]] = []
        for backend, env_name in (
            ("demucs", "KARAKARA_DEMUCS_MODEL_DIR"),
            ("audio-separator", "KARAKARA_AUDIO_SEPARATOR_MODEL_DIR"),
        ):
            model_dir = _env_path(env_name)
            if model_dir is not None:
                separator_model_dirs.append((backend, model_dir))
        aligner_model_dir = _env_path("KARAKARA_ALIGNER_MODEL_DIR")
        return cls(
            host=_env_text("KARAKARA_ENGINE_HOST", DEFAULT_HOST),
            port=_env_int(
                "KARAKARA_ENGINE_PORT",
                DEFAULT_PORT,
                minimum=0,
                maximum=65535,
            ),
            port_fallback=_env_bool("KARAKARA_ENGINE_PORT_FALLBACK", False),
            temp_dir=Path(temp_raw) if temp_raw else None,
            aligner_url=_env_text("KARAKARA_ALIGNER_URL", "") or None,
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
            separator_cmds=tuple(separator_cmds),
            aligner_cmd=aligner_cmd,
            separator_model_dirs=tuple(separator_model_dirs),
            aligner_model_dir=aligner_model_dir,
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


def _override_model_dir(
    override: str | Path | None, default: Path | None
) -> Path | None:
    if isinstance(override, Path):
        return override
    if isinstance(override, str) and override.strip():
        return Path(override.strip())
    return default
