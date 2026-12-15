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
from contextlib import suppress
from dataclasses import dataclass, field
from os import PathLike
from pathlib import Path
from typing import Any

import requests
from karakara_runtime.node import parse_error_body
from typing_extensions import TypedDict

from karakara_core.adapters.wire import wire_error
from karakara_core.compute.errors import (
    ComputeTimeout,
    Crashed,
    NodeUnreachable,
    RequestFailed,
    Stopped,
)

logger = logging.getLogger(__name__)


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
        raise wire_error(code, message, retryable)
    raise RequestFailed(
        f"对齐节点返回 HTTP {response.status_code}: {response.text.strip()[:200]}"
    )


class AlignedWordPayload(TypedDict):
    """API 返回的单个对齐词。"""

    text: str
    start_time: float
    end_time: float


class AlignResponsePayload(TypedDict):
    """POST /v1/align 的 JSON 响应体。"""

    words: list[AlignedWordPayload]


@dataclass
class _InFlightRequest:
    request_id: str
    done: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False
    session: requests.Session | None = None
    response: requests.Response | None = None
    error: BaseException | None = None


class HttpAlignerClient:
    """对齐服务 HTTP 客户端。"""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8788",
        timeout: float | None = 120.0,
        session: requests.Session | None = None,
        *,
        token: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._custom_session = session is not None
        self.session = session or requests.Session()
        self._token = (
            token if token is not None else os.environ.get("KARAKARA_NODE_TOKEN")
        )
        self._active_lock = threading.Lock()
        self._active_requests: dict[str, _InFlightRequest] = {}

    def _headers(self, request_id: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if request_id is not None:
            headers["X-Karakara-Request-Id"] = request_id
        return headers

    def close(self) -> None:
        """关闭底层 HTTP 会话并释放连接池。"""
        self.cancel()
        self.session.close()

    def cancel(self, request_id: str | None = None) -> None:
        """非阻塞地取消当前对齐请求：立即唤醒等待线程并在后台通知服务端。"""
        with self._active_lock:
            if request_id is not None:
                entry = self._active_requests.get(request_id)
                candidates = [entry] if entry is not None else []
            else:
                candidates = list(self._active_requests.values())
            targets = [item for item in candidates if not item.cancelled]
            for item in targets:
                item.cancelled = True
                item.done.set()
        if not targets:
            return

        def _notify(items: list[_InFlightRequest]) -> None:
            with requests.Session() as cancel_session:
                for item in items:
                    try:
                        cancel_session.delete(
                            f"{self.base_url}/v1/requests/{item.request_id}",
                            headers=self._headers(),
                            timeout=2.0,
                        )
                    except requests.RequestException:
                        logger.debug(
                            "对齐节点取消失败: %s", item.request_id, exc_info=True
                        )

        threading.Thread(
            target=_notify,
            args=(targets,),
            name="karakara-aligner-cancel",
            daemon=True,
        ).start()

    @staticmethod
    def _decode_json(resp: requests.Response, label: str) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            raise RequestFailed(f"对齐节点 {label} 返回了非 JSON 响应: {exc}") from exc

    def health(self, timeout: float | None = None) -> dict[str, Any]:
        """健康检查。"""
        url = f"{self.base_url}/v1/health"
        try:
            resp = self.session.get(
                url,
                headers=self._headers(),
                timeout=(self.timeout if timeout is None else timeout),
            )
        except requests.Timeout as exc:
            raise ComputeTimeout(
                f"等待对齐节点 {self.base_url} /v1/health 超时"
            ) from exc
        except requests.RequestException as exc:
            raise NodeUnreachable(f"无法连接对齐节点 {self.base_url}: {exc}") from exc
        _raise_for_error(resp)
        payload = self._decode_json(resp, "/v1/health")
        if not isinstance(payload, dict):
            raise RequestFailed("节点 /v1/health 响应必须是 JSON 对象")
        return payload

    def info(self, timeout: float | None = None) -> dict[str, Any]:
        """询问节点协议版本、能力、后端与模型可用性（不加载模型）。"""
        url = f"{self.base_url}/v1/info"
        try:
            resp = self.session.post(
                url,
                json={},
                headers=self._headers(),
                timeout=(self.timeout if timeout is None else timeout),
            )
        except requests.Timeout as exc:
            raise ComputeTimeout(f"等待对齐节点 {self.base_url} /v1/info 超时") from exc
        except requests.RequestException as exc:
            raise NodeUnreachable(f"无法连接对齐节点 {self.base_url}: {exc}") from exc
        _raise_for_error(resp)
        payload = self._decode_json(resp, "/v1/info")
        if not isinstance(payload, dict):
            raise RequestFailed("节点 /v1/info 响应必须是 JSON 对象")
        return payload

    def _post_align(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        data: dict[str, str],
        timeout: float | None,
    ) -> AlignResponsePayload:
        url = f"{self.base_url}/v1/align"
        request_id = uuid.uuid4().hex
        req_session = self.session if self._custom_session else requests.Session()
        in_flight = _InFlightRequest(request_id=request_id, session=req_session)
        call_timeout = self.timeout if timeout is None else timeout
        headers = self._headers(request_id)

        def _run() -> None:
            try:
                bio = io.BytesIO(audio_bytes)
                in_flight.response = req_session.post(
                    url,
                    files={"audio": (filename, bio)},
                    data=data,
                    headers=headers,
                    timeout=call_timeout,
                )
            except BaseException as exc:  # noqa: BLE001 - 跨线程转发全部异常给调用线程
                in_flight.error = exc
            finally:
                if not self._custom_session:
                    with suppress(Exception):
                        req_session.close()
                in_flight.done.set()

        with self._active_lock:
            self._active_requests[request_id] = in_flight
        thread = threading.Thread(
            target=_run,
            name=f"karakara-align-req-{request_id[:8]}",
            daemon=True,
        )
        thread.start()
        try:
            in_flight.done.wait()
        finally:
            with self._active_lock:
                self._active_requests.pop(request_id, None)

        if in_flight.cancelled:
            raise Stopped("对齐请求已取消")
        if in_flight.error is not None:
            exc = in_flight.error
            if isinstance(exc, requests.Timeout):
                raise ComputeTimeout("等待对齐节点响应超时") from exc
            if isinstance(exc, requests.RequestException):
                raise Crashed(f"对齐请求中途连接中断: {exc}") from exc
            raise exc
        resp = in_flight.response
        if resp is None:
            raise Crashed("对齐请求未收到响应")
        _raise_for_error(resp)
        return self._decode_json(resp, "/v1/align")

    def align(
        self,
        audio_path: PathLike[str],
        text: str,
        language: str = "zh",
        timeout: float | None = None,
    ) -> AlignResponsePayload:
        """提交本地音频文件进行强制对齐。"""
        path = Path(audio_path)
        return self._post_align(
            audio_bytes=path.read_bytes(),
            filename=path.name,
            data={"text": text, "language": language},
            timeout=timeout,
        )

    def align_bytes(
        self,
        audio_bytes: bytes,
        text: str,
        language: str = "zh",
        filename: str = "upload.wav",
        timeout: float | None = None,
        ja_granularity: str | None = None,
    ) -> AlignResponsePayload:
        """提交内存中的音频字节进行强制对齐。"""
        data: dict[str, str] = {"text": text, "language": language}
        if ja_granularity is not None:
            data["ja_granularity"] = ja_granularity
        return self._post_align(
            audio_bytes=audio_bytes,
            filename=filename,
            data=data,
            timeout=timeout,
        )
