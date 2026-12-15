"""对齐服务 `/v1/align` 的轻量 HTTP 客户端。

服务端契约是「单个文件返回对象，多个文件返回数组」，语言字段同时接受
``Chinese`` 这类名字与 ``zh`` 这类短代码。这个客户端只认地址与响应形状，不绑定
具体对齐后端。
"""

from __future__ import annotations

import io
import logging
import os
import threading
import uuid
from os import PathLike
from pathlib import Path
from typing import Any

import requests
from karakara_runtime.node import parse_error_body
from typing_extensions import TypedDict

from karakara_core.compute.errors import (
    ComputeError,
    DecodeFailed,
    InternalError,
    InvalidRequest,
    ModelMissing,
    NodeUnreachable,
    OutOfMemory,
    ProtocolMismatch,
    RequestFailed,
)

logger = logging.getLogger(__name__)

_WIRE_ERROR_TYPES: dict[str, type[ComputeError]] = {
    "invalid_request": InvalidRequest,
    "protocol_mismatch": ProtocolMismatch,
    "model_missing": ModelMissing,
    "decode_failed": DecodeFailed,
    "out_of_memory": OutOfMemory,
    "request_failed": RequestFailed,
    "internal_error": InternalError,
}


def _raise_for_error(response: requests.Response) -> None:
    if response.ok:
        return
    try:
        payload = response.json()
    except ValueError:
        payload = None
    parsed = parse_error_body(payload)
    if parsed is not None:
        code, message, retryable = parsed
        error_type = _WIRE_ERROR_TYPES.get(code)
        if error_type is not None:
            raise error_type(message)
        raise ComputeError(message, code=code, retryable=retryable)
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise NodeUnreachable(
            f"对齐节点返回 HTTP {response.status_code}: {response.text[:200]}"
        ) from exc
    raise NodeUnreachable(f"对齐节点返回 HTTP {response.status_code}")


class AlignedWordPayload(TypedDict):
    """API 返回的单个对齐词。"""

    text: str
    start_time: float
    end_time: float


class AlignResponsePayload(TypedDict):
    """POST /v1/align 的 JSON 响应体。"""

    words: list[AlignedWordPayload]


class HttpAlignerClient:
    """对齐服务 HTTP 客户端。

    Example:
        client = HttpAlignerClient("http://127.0.0.1:8788")
        result = client.align_bytes(audio_bytes, "你好世界", language="zh")
        for word in result["words"]:
            print(word["text"], word["start_time"], word["end_time"])
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8788",
        timeout: float | None = 120.0,
        session: requests.Session | None = None,
        *,
        token: str | None = None,
    ) -> None:
        """
        :param base_url: 服务根地址（例如 http://127.0.0.1:8788）
        :param timeout: 默认单次请求超时（秒）。对可能耗时很长的对齐请求，可传 None。
        :param session: 可选的 requests.Session（便于复用连接）
        :param token: 节点 Bearer token；``None`` 时读 ``KARAKARA_NODE_TOKEN``。
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()
        self._token = (
            token if token is not None else os.environ.get("KARAKARA_NODE_TOKEN")
        )
        self._active_lock = threading.Lock()
        self._active_requests: set[str] = set()

    def _headers(self, request_id: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if request_id is not None:
            headers["X-Karakara-Request-Id"] = request_id
        return headers

    def close(self) -> None:
        """关闭底层 HTTP 会话并释放连接池。"""
        self.session.close()

    def cancel(self, request_id: str | None = None) -> None:
        """向节点发送协作式取消；不等待远端计算真正结束。"""
        with self._active_lock:
            ids = (
                [request_id] if request_id is not None else list(self._active_requests)
            )
        for item in ids:
            try:
                self.session.delete(
                    f"{self.base_url}/v1/requests/{item}",
                    headers=self._headers(),
                    timeout=2.0,
                )
            except requests.RequestException:
                logger.debug("对齐节点取消失败: %s", item, exc_info=True)

    def health(self, timeout: float | None = None) -> dict[str, Any]:
        """健康检查。

        :return: 服务器返回的 JSON（例如 {"status": "ok"}）
        :raises: requests.HTTPError
        """
        url = f"{self.base_url}/v1/health"
        resp = self.session.get(
            url,
            headers=self._headers(),
            timeout=(self.timeout if timeout is None else timeout),
        )
        _raise_for_error(resp)
        return resp.json()

    def info(self, timeout: float | None = None) -> dict[str, Any]:
        """询问节点协议版本、能力、后端与模型可用性（不加载模型）。"""
        url = f"{self.base_url}/v1/info"
        resp = self.session.post(
            url,
            json={},
            headers=self._headers(),
            timeout=(self.timeout if timeout is None else timeout),
        )
        _raise_for_error(resp)
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("节点 /v1/info 响应必须是 JSON 对象")
        return payload

    def align(
        self,
        audio_path: PathLike[str],
        text: str,
        language: str = "zh",
        timeout: float | None = None,
    ) -> AlignResponsePayload:
        """提交本地音频文件进行强制对齐。

        :param audio_path: 本地音频文件路径（wav/mp3/flac/m4a）
        :param text: 与音频对应的参考文本
        :param language: 语言短代码或服务端接受的名字（zh/ja/en 等）
        :param timeout: 覆盖默认超时
        :return: AlignResponse
        :raises: requests.HTTPError
        """
        url = f"{self.base_url}/v1/align"
        request_id = uuid.uuid4().hex
        with self._active_lock:
            self._active_requests.add(request_id)
        try:
            with open(str(audio_path), "rb") as file:
                files = {"audio": (Path(audio_path).name, file)}
                data: dict[str, str] = {"text": text, "language": language}
                resp = self.session.post(
                    url,
                    files=files,
                    data=data,
                    headers=self._headers(request_id),
                    timeout=(self.timeout if timeout is None else timeout),
                )
        finally:
            with self._active_lock:
                self._active_requests.discard(request_id)
        _raise_for_error(resp)
        return resp.json()

    def align_bytes(
        self,
        audio_bytes: bytes,
        text: str,
        language: str = "zh",
        filename: str = "upload.wav",
        timeout: float | None = None,
        ja_granularity: str | None = None,
    ) -> AlignResponsePayload:
        """提交内存中的音频字节进行强制对齐。

        :param audio_bytes: 音频文件的原始字节
        :param text: 与音频对应的参考文本
        :param language: 语言短代码或服务端接受的名字（zh/ja/en 等）
        :param filename: 上传时使用的文件名
        :param timeout: 覆盖默认超时
        :param ja_granularity: 日文片段粒度（word/char）。``None`` 表示不发这个字段，
            由服务端取默认值。
        :return: AlignResponse
        :raises: requests.HTTPError
        """
        url = f"{self.base_url}/v1/align"
        bio = io.BytesIO(audio_bytes)
        files = {"audio": (filename, bio)}
        data: dict[str, str] = {"text": text, "language": language}
        if ja_granularity is not None:
            data["ja_granularity"] = ja_granularity
        request_id = uuid.uuid4().hex
        with self._active_lock:
            self._active_requests.add(request_id)
        try:
            resp = self.session.post(
                url,
                files=files,
                data=data,
                headers=self._headers(request_id),
                timeout=(self.timeout if timeout is None else timeout),
            )
        finally:
            with self._active_lock:
                self._active_requests.discard(request_id)
        _raise_for_error(resp)
        return resp.json()
