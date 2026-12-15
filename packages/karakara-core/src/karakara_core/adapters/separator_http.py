"""本地受管 HTTP 分离节点：拉起进程、读启动握手，再委托 HttpSeparator 执行。

进程树清理在 :mod:`karakara_core.compute.local_launch` 里，HTTP 传输与错误映射
全部复用 :class:`karakara_core.adapters.separator_http_client.HttpSeparator`。
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from karakara_runtime.logging import worker_env
from karakara_runtime.paths import venv_script_path

from karakara_core.adapters.separator_http_client import HttpSeparator
from karakara_core.compute.errors import (
    ComputeTimeout,
    Crashed,
    InvalidRequest,
    NodeExited,
    StartError,
    StopFailed,
    Stopped,
)
from karakara_core.compute.local_launch import LocalNodeProcess

logger = logging.getLogger(__name__)

#: 优雅退出（请求 shutdown 后）等待节点结束的默认秒数。
_SHUTDOWN_TIMEOUT_S = 10.0

#: 启动握手的默认等待上限（秒）；请求超时值显式给出时优先使用它。
_HANDSHAKE_TIMEOUT_S = 120.0

#: 单次分离请求的默认超时（秒）。
DEFAULT_REQUEST_TIMEOUT_S = 900.0

#: 没给命令时用的默认 worker（与登记表的默认后端一致）。
DEFAULT_WORKER_PROJECT = "workers/separator-demucs"
DEFAULT_WORKER_SCRIPT = "karakara-sep-demucs"


def _default_command() -> list[str]:
    """构造默认的 worker 启动命令：直接执行 worker venv 的 console script。"""
    return [str(venv_script_path(DEFAULT_WORKER_PROJECT, DEFAULT_WORKER_SCRIPT))]


class SubprocessStemSeparator:
    """本地 HTTP 分离节点的拉起点；HTTP 传输委托给 :class:`HttpSeparator`。"""

    VOCAL_STEM_NAME: ClassVar[str] = "vocals"

    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        model: str | None = None,
        device: str | None = None,
        model_dir: str | Path | None = None,
        stems: Sequence[str] | None = None,
        request_timeout: float | None = DEFAULT_REQUEST_TIMEOUT_S,
        extra_env: Mapping[str, str] | None = None,
        worker_tag: str | None = None,
    ) -> None:
        self._command = list(command) if command is not None else _default_command()
        self._model = model
        self._device = device
        self._model_dir = str(model_dir) if model_dir is not None else None
        self._stems = list(stems) if stems is not None else None
        self._request_timeout = request_timeout
        self._extra_env = dict(extra_env or {})
        self._worker_tag = worker_tag

        self._local: LocalNodeProcess | None = None
        self._client: HttpSeparator | None = None
        self._base_url: str | None = None
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._closed = False

    # ---------- 生命周期 ----------

    @property
    def command(self) -> list[str]:
        """当前使用的 worker 启动命令。"""
        return list(self._command)

    @property
    def pid(self) -> int | None:
        local = self._local
        return None if local is None else local.pid

    @property
    def url(self) -> str | None:
        return self._base_url

    @property
    def _process(self) -> Any:
        """兼容测试的进程句柄访问。"""
        local = self._local
        return None if local is None else local.process

    def _spawn(self) -> None:
        if self._closed:
            raise Stopped("SubprocessStemSeparator 已关闭")
        token = secrets.token_hex(32)
        env = dict(worker_env())
        env.update(self._extra_env)
        if self._worker_tag is not None:
            env.setdefault("KARAKARA_WORKER_TAG", self._worker_tag)
        env["KARAKARA_NODE_TOKEN"] = token
        timeout = (
            max(self._request_timeout, 5.0)
            if self._request_timeout is not None
            else _HANDSHAKE_TIMEOUT_S
        )
        local = LocalNodeProcess(
            self._command,
            env=env,
            startup_timeout_s=timeout,
            label="separator",
        )
        with self._state_lock:
            if self._closed:
                raise Stopped("SubprocessStemSeparator 已关闭")
            self._local = local
        try:
            handshake = local.start()
        except BaseException:
            with self._state_lock:
                if self._local is local:
                    self._local = None
            local.release()
            raise
        if handshake.capability != "separator":
            local.terminate_force()
            local.release()
            with self._state_lock:
                self._local = None
            raise StartError(
                f"worker 能力不匹配: 期望 separator，收到 {handshake.capability}",
                code="protocol_mismatch",
            )
        base_url = f"http://127.0.0.1:{handshake.port}"
        client = HttpSeparator(
            base_url,
            token=token,
            model=self._model,
            device=self._device,
            model_dir=self._model_dir,
            stems=self._stems,
            request_timeout_s=self._request_timeout,
        )
        with self._state_lock:
            if self._local is not local:
                client.close()
                local.release()
                raise Stopped("SubprocessStemSeparator 已关闭")
            self._base_url = base_url
            self._client = client

    def _ensure_started(self) -> HttpSeparator:
        if self._closed:
            raise Stopped("SubprocessStemSeparator 已关闭")
        local = self._local
        if local is None:
            self._spawn()
        elif not local.is_running():
            code = local.returncode
            raise NodeExited(
                f"分离 worker 已退出（returncode={code}），启动命令: "
                f"{' '.join(self._command)}"
            )
        client = self._client
        if client is None:
            raise Stopped("分离节点尚未启动")
        return client

    @property
    def usable(self) -> bool:
        """当前实例还能接受请求；关闭或 worker 已退出时为 False。"""
        if self._closed:
            return False
        local = self._local
        return local is None or local.is_running()

    def _discard_local(self) -> None:
        """丢弃当前节点并强停；不把客户端标成永久关闭。"""
        with self._state_lock:
            local, self._local = self._local, None
            client, self._client = self._client, None
            self._base_url = None
        if local is not None:
            try:
                local.terminate_force()
            except StopFailed:
                logger.warning("分离节点强停失败", exc_info=True)
            local.release()
        if client is not None:
            client.close()

    def force_stop(self) -> None:
        """立即强停整棵进程树；可打断正在进行的优雅关闭。"""
        with self._state_lock:
            self._closed = True
            local = self._local
            client, self._client = self._client, None
            self._base_url = None
        if local is not None:
            try:
                local.terminate_force()
            except StopFailed:
                logger.warning("分离节点强停失败", exc_info=True)
            local.release()
            with self._state_lock:
                if self._local is local:
                    self._local = None
        if client is not None:
            client.close()

    def close(self, grace_s: float | None = None) -> None:
        """分级停止：HTTP shutdown -> 预算内等退出 -> 平台兜底杀进程树。幂等。"""
        budget = _SHUTDOWN_TIMEOUT_S if grace_s is None else max(0.0, grace_s)
        deadline = time.monotonic() + budget
        with self._state_lock:
            self._closed = True
            local = self._local
            client, self._client = self._client, None
            self._base_url = None
        if local is None:
            if client is not None:
                client.close()
            return
        try:
            remaining = max(0.0, deadline - time.monotonic())
            if local.is_running() and client is not None and remaining > 0:
                client.shutdown(timeout_s=min(2.0, remaining))
            if not local.await_exit(deadline):
                local.terminate_fallback()
        finally:
            local.release()
            with self._state_lock:
                if self._local is local:
                    self._local = None
            if client is not None:
                client.close()

    def cancel(self) -> None:
        """非阻塞地请求节点取消当前请求。"""
        client = self._client
        if client is not None:
            client.cancel()

    # ---------- 公共 API ----------

    def separate(
        self,
        audio_path: str | Path,
        dest_dir: str | Path,
        *,
        stems: Sequence[str] | None = None,
    ) -> dict[str, Path]:
        audio = Path(audio_path).resolve()
        if not audio.is_file():
            raise InvalidRequest(f"源音频不存在: {audio}")
        with self._lock:
            client = self._ensure_started()
            try:
                return client.separate(audio, dest_dir, stems=stems)
            except ComputeTimeout:
                self._discard_local()
                raise
            except Crashed as exc:
                local = self._local
                code = local.returncode if local is not None else None
                if code is None and local is not None and local.wait(1.0):
                    code = local.returncode
                if code is not None:
                    self._discard_local()
                    raise NodeExited(
                        f"分离 worker 提前退出（returncode={code}），未返回结果。"
                        f"启动命令: {' '.join(self._command)}；"
                        f"当前工作目录: {Path.cwd()}。"
                        f"worker 自己的报错就在上面它继承的 stderr 里"
                    ) from exc
                raise

    def health(self) -> dict[str, Any]:
        """询问节点是否存活；失败时由调用方按探活失败处理。"""
        with self._lock:
            client = self._ensure_started()
            return client.health()

    def info(self) -> dict[str, Any]:
        """询问节点的后端信息（后端名、可用模型、设备等）。"""
        with self._lock:
            client = self._ensure_started()
            return client.info()
