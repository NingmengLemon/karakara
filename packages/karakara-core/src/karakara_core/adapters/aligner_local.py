"""本地受管对齐节点：拉起进程、读启动握手，再用 HTTP 做对齐。"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Mapping, Sequence
from io import BytesIO
from typing import Any

import numpy as np
import requests
from karakara_runtime.logging import worker_env

from karakara_core.adapters.aligner_http import (
    DEFAULT_LANGUAGE,
    DEFAULT_TIMEOUT_S,
    extract_words,
)
from karakara_core.adapters.aligner_http_client import HttpAlignerClient
from karakara_core.capability import AlignedWord, LangCode
from karakara_core.compute.errors import (
    NodeExited,
    StartError,
    StopFailed,
    Stopped,
)
from karakara_core.compute.local_launch import LocalNodeProcess
from karakara_core.typ import AUDIO_NDIM, NpAudioData, NpAudioSamples
from karakara_core.utils.io import DEFAULT_SAMPLE_RATE, save_audio

logger = logging.getLogger(__name__)

_SHUTDOWN_TIMEOUT_S = 10.0
_HANDSHAKE_TIMEOUT_S = 120.0


class SubprocessAligner:
    """由本地启动器拉起的对齐节点。"""

    def __init__(
        self,
        command: Sequence[str],
        *,
        language: str = DEFAULT_LANGUAGE,
        timeout: float | None = DEFAULT_TIMEOUT_S,
        extra_env: Mapping[str, str] | None = None,
        worker_tag: str | None = None,
    ) -> None:
        self._command = list(command)
        self._language = language
        self._timeout = timeout
        self._extra_env = dict(extra_env or {})
        self._worker_tag = worker_tag
        self._local: LocalNodeProcess | None = None
        self._client: HttpAlignerClient | None = None
        self._base_url: str | None = None
        self._token: str | None = None
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._closed = False

    @property
    def command(self) -> list[str]:
        return list(self._command)

    @property
    def pid(self) -> int | None:
        local = self._local
        return None if local is None else local.pid

    @property
    def url(self) -> str | None:
        return self._base_url

    def _spawn(self) -> None:
        if self._closed:
            raise Stopped("SubprocessAligner 已关闭")
        token = secrets.token_hex(32)
        env = dict(worker_env())
        env.update(self._extra_env)
        if self._worker_tag is not None:
            env.setdefault("KARAKARA_WORKER_TAG", self._worker_tag)
        env["KARAKARA_NODE_TOKEN"] = token
        timeout = (
            self._timeout
            if (self._timeout is not None and self._timeout > 0)
            else _HANDSHAKE_TIMEOUT_S
        )
        local = LocalNodeProcess(
            self._command,
            env=env,
            startup_timeout_s=timeout,
            label="aligner",
        )
        with self._state_lock:
            if self._closed:
                raise Stopped("SubprocessAligner 已关闭")
            self._local = local
        try:
            handshake = local.start()
        except BaseException:
            with self._state_lock:
                if self._local is local:
                    self._local = None
            local.release()
            raise
        if handshake.capability != "aligner":
            local.terminate_force()
            local.release()
            with self._state_lock:
                self._local = None
            raise StartError(
                f"worker 能力不匹配: 期望 aligner，收到 {handshake.capability}",
                code="protocol_mismatch",
            )
        base_url = f"http://127.0.0.1:{handshake.port}"
        client = HttpAlignerClient(
            base_url=base_url, timeout=self._timeout, token=token
        )
        with self._state_lock:
            if self._local is not local:
                client.close()
                local.release()
                raise Stopped("SubprocessAligner 已关闭")
            self._base_url = base_url
            self._client = client
            self._token = token

    @property
    def usable(self) -> bool:
        """当前实例还能接受请求；关闭或 worker 已退出时为 False。"""
        if self._closed:
            return False
        local = self._local
        return local is None or local.is_running()

    def _ensure_started(self) -> None:
        if self._closed:
            raise Stopped("SubprocessAligner 已关闭")
        local = self._local
        if local is None:
            self._spawn()
        elif not local.is_running():
            code = local.returncode
            raise NodeExited(
                f"对齐 worker 已退出（returncode={code}），启动命令: "
                f"{' '.join(self._command)}"
            )

    def cancel(self) -> None:
        """非阻塞地请求节点取消当前对齐请求；不停止本地对齐服务。"""
        client = self._client
        if client is not None:
            client.cancel()

    def info(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            assert self._client is not None
            return self._client.info()

    def health(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            assert self._client is not None
            return self._client.health(timeout=5.0)

    def align(
        self,
        audio: NpAudioData | NpAudioSamples,
        text: str,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        *,
        language: LangCode | None = None,
        ja_granularity: str | None = None,
    ) -> list[AlignedWord]:
        if audio.ndim == 1:
            audio = np.expand_dims(audio, axis=0)
        elif audio.ndim != AUDIO_NDIM:
            raise ValueError(f"bad audio ndarray dim: {audio.ndim}, 1 or 2 expected")
        service_language = self._language if language is None else language
        buffer = BytesIO()
        save_audio(buffer, audio, sample_rate, subtype="float32")
        with self._lock:
            self._ensure_started()
            assert self._client is not None
            response = self._client.align_bytes(
                buffer.getvalue(),
                text=text,
                language=service_language,
                ja_granularity=ja_granularity,
            )
        return [
            AlignedWord(
                word=str(word["text"]),
                position=(
                    int(word["start_time"] * 1e3),
                    int(word["end_time"] * 1e3),
                ),
            )
            for word in extract_words(response)
        ]

    def _discard_local(self) -> None:
        with self._state_lock:
            local, self._local = self._local, None
            client, self._client = self._client, None
            self._base_url = None
            self._token = None
        if local is not None:
            try:
                local.terminate_force()
            except StopFailed:
                logger.warning("对齐节点强停失败", exc_info=True)
            local.release()
        if client is not None:
            client.close()

    def force_stop(self) -> None:
        with self._state_lock:
            self._closed = True
        self._discard_local()

    def close(self, grace_s: float | None = None) -> None:
        budget = _SHUTDOWN_TIMEOUT_S if grace_s is None else max(0.0, grace_s)
        deadline = time.monotonic() + budget
        with self._state_lock:
            self._closed = True
            local = self._local
            client, self._client = self._client, None
            base_url, self._base_url = self._base_url, None
            token, self._token = self._token, None
        if local is None:
            if client is not None:
                client.close()
            return
        try:
            remaining = max(0.0, deadline - time.monotonic())
            if local.is_running() and client is not None and base_url and remaining > 0:
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                try:
                    requests.post(
                        f"{base_url}/v1/shutdown",
                        headers=headers,
                        timeout=max(0.1, min(2.0, remaining)),
                    )
                except requests.RequestException:
                    pass
            if not local.await_exit(deadline):
                local.terminate_fallback()
        finally:
            local.release()
            with self._state_lock:
                if self._local is local:
                    self._local = None
            if client is not None:
                client.close()
