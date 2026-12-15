"""HTTP 分离节点客户端（本地受管节点与远程节点共用）。

负责 `/v1/health`、`/v1/info`、`/v1/separate`、产物下载与校验、请求释放与取消。
不负责拉起或杀掉进程；本地受管节点由 :class:`SubprocessStemSeparator` 组合本类。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

import requests
from karakara_runtime.node import parse_error_body

from karakara_core.adapters.wire import wire_error
from karakara_core.compute.errors import (
    ComputeTimeout,
    Crashed,
    InvalidRequest,
    NodeUnreachable,
    RequestFailed,
    Stopped,
)

logger = logging.getLogger(__name__)

_HTTP_ERROR_STATUS = 400
_REQUEST_ID_HEADER = "X-Karakara-Request-Id"


class HttpSeparator:
    """通过 HTTP 调用分离节点的统一客户端。"""

    VOCAL_STEM_NAME: ClassVar[str] = "vocals"

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        model: str | None = None,
        device: str | None = None,
        model_dir: str | Path | None = None,
        stems: Sequence[str] | None = None,
        request_timeout_s: float | None = 900.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = (
            token if token is not None else os.environ.get("KARAKARA_NODE_TOKEN")
        )
        self._model = model
        self._device = device
        self._model_dir = str(model_dir) if model_dir is not None else None
        self._stems = list(stems) if stems is not None else None
        self._timeout = request_timeout_s
        self._session = requests.Session()
        self._active_request_id: str | None = None
        self._closed = False
        self._lock = threading.Lock()

    @property
    def url(self) -> str:
        return self.base_url

    def _headers(self, request_id: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if request_id is not None:
            headers[_REQUEST_ID_HEADER] = request_id
        return headers

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self._session.close()

    def shutdown(self, *, timeout_s: float = 2.0) -> None:
        """向受管节点发送 ``POST /v1/shutdown``；忽略网络错误。"""
        try:
            self._session.post(
                f"{self.base_url}/v1/shutdown",
                headers=self._headers(),
                timeout=max(0.1, timeout_s),
            )
        except requests.RequestException:
            pass

    def info(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self._model is not None:
            payload["model"] = self._model
        if self._device is not None:
            payload["device"] = self._device
        if self._model_dir is not None:
            payload["model_dir"] = self._model_dir
        try:
            response = self._session.post(
                f"{self.base_url}/v1/info",
                json=payload,
                headers=self._headers(),
                timeout=min(self._timeout or 30.0, 30.0),
            )
        except requests.Timeout as exc:
            raise ComputeTimeout(f"等待分离节点 {self.base_url} /v1/info 超时") from exc
        except requests.RequestException as exc:
            raise NodeUnreachable(f"无法连接分离节点 {self.base_url}: {exc}") from exc
        return self._json(response)

    def health(self) -> dict[str, Any]:
        try:
            response = self._session.get(
                f"{self.base_url}/v1/health",
                headers=self._headers(),
                timeout=5.0,
            )
        except requests.Timeout as exc:
            raise ComputeTimeout(
                f"等待分离节点 {self.base_url} /v1/health 超时"
            ) from exc
        except requests.RequestException as exc:
            raise NodeUnreachable(f"无法连接分离节点 {self.base_url}: {exc}") from exc
        return self._json(response)

    def _json(self, response: requests.Response) -> dict[str, Any]:
        if response.status_code >= _HTTP_ERROR_STATUS:
            try:
                parsed = parse_error_body(response.json())
            except ValueError:
                parsed = None
            if parsed is not None:
                code, message, retryable = parsed
                raise wire_error(code, message, retryable)
            raise RequestFailed(
                f"分离节点返回 HTTP {response.status_code}: {response.text.strip()[:500]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RequestFailed(f"分离节点返回了非 JSON 响应: {exc}") from exc
        if not isinstance(payload, dict):
            raise RequestFailed("分离节点响应必须是 JSON 对象")
        return payload

    def cancel(self) -> None:
        """协作式取消当前请求；只发信号，不阻塞调用线程。"""
        with self._lock:
            request_id = self._active_request_id
        if request_id is None:
            return

        def _send() -> None:
            with requests.Session() as cancel_session:
                try:
                    cancel_session.delete(
                        f"{self.base_url}/v1/requests/{request_id}",
                        headers=self._headers(),
                        timeout=2.0,
                    )
                except requests.RequestException:
                    pass

        threading.Thread(
            target=_send, name="karakara-remote-cancel", daemon=True
        ).start()

    def force_stop(self) -> None:
        """外部节点不由 engine 强停，只清理本地 HTTP 句柄。"""
        self.close()

    def _release_request(self, request_id: str) -> None:
        try:
            self._session.delete(
                f"{self.base_url}/v1/requests/{request_id}",
                headers=self._headers(),
                timeout=2.0,
            )
        except requests.RequestException:
            pass

    def separate(
        self,
        audio_path: str | Path,
        dest_dir: str | Path,
        *,
        stems: Sequence[str] | None = None,
    ) -> dict[str, Path]:
        with self._lock:
            if self._closed:
                raise Stopped("HttpSeparator 已关闭")
        audio = Path(audio_path).resolve()
        if not audio.is_file():
            raise InvalidRequest(f"源音频不存在: {audio}")
        dest = Path(dest_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)
        requested = list(stems) if stems is not None else self._stems
        request_id = uuid.uuid4().hex
        node_request_id = request_id
        data: dict[str, str] = {}
        if self._model is not None:
            data["model"] = self._model
        if self._device is not None:
            data["device"] = self._device
        if self._model_dir is not None:
            data["model_dir"] = self._model_dir
        if requested is not None:
            data["stems"] = json.dumps(requested, ensure_ascii=False)
        with self._lock:
            self._active_request_id = request_id
        should_release = False
        try:
            try:
                with audio.open("rb") as handle:
                    response = self._session.post(
                        f"{self.base_url}/v1/separate",
                        headers=self._headers(request_id),
                        files={"audio": (audio.name, handle)},
                        data=data,
                        timeout=self._timeout,
                    )
            except requests.Timeout as exc:
                raise ComputeTimeout("等待分离节点响应超时") from exc
            except requests.RequestException as exc:
                raise Crashed(f"分离请求中途连接中断: {exc}") from exc
            payload = self._json(response)
            should_release = True
            returned_id = payload.get("request_id") or request_id
            if not isinstance(returned_id, str):
                raise RequestFailed("worker 返回的 request_id 不合法")
            node_request_id = returned_id
            raw_stems = payload.get("stems")
            if not isinstance(raw_stems, dict) or not raw_stems:
                raise RequestFailed(f"worker 未返回任何音轨: {payload!r}")
            resolved: dict[str, Path] = {}
            for name, meta in raw_stems.items():
                if not isinstance(meta, dict):
                    raise RequestFailed(f"worker 返回的音轨描述不合法: {name!r}")
                try:
                    resolved[str(name)] = self._download_artifact(
                        node_request_id=node_request_id,
                        name=str(name),
                        dest_dir=dest,
                        meta=meta,
                    )
                except Crashed:
                    should_release = False
                    raise
            if self.VOCAL_STEM_NAME not in resolved:
                raise RequestFailed(
                    f"worker 结果缺少 {self.VOCAL_STEM_NAME!r} 音轨，"
                    f"实际得到: {sorted(resolved)}"
                )
            elapsed = payload.get("elapsed_s")
            logger.info(
                f"separated {audio.name} -> {sorted(resolved)}"
                + (f" in {elapsed:.1f}s" if isinstance(elapsed, (int, float)) else "")
            )
            return resolved
        finally:
            with self._lock:
                if self._active_request_id == request_id:
                    self._active_request_id = None
                closed = self._closed
            if should_release and not closed:
                self._release_request(node_request_id)

    def _download_artifact(
        self,
        *,
        node_request_id: str,
        name: str,
        dest_dir: Path,
        meta: dict[str, Any],
    ) -> Path:
        filename = Path(str(meta.get("filename") or name)).name
        if not filename:
            raise RequestFailed(f"artifact {name!r} 缺少文件名")
        url = f"{self.base_url}/v1/requests/{node_request_id}/artifacts/{name}"
        try:
            with self._session.get(
                url,
                headers=self._headers(),
                stream=True,
                timeout=self._timeout,
            ) as response:
                if response.status_code >= _HTTP_ERROR_STATUS:
                    try:
                        parsed = parse_error_body(response.json())
                    except ValueError:
                        parsed = None
                    if parsed is not None:
                        code, message, retryable = parsed
                        raise wire_error(code, message, retryable)
                    raise RequestFailed(
                        f"下载 artifact 失败: HTTP {response.status_code}"
                    )
                target = dest_dir / filename
                with target.open("wb") as sink:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            sink.write(chunk)
        except requests.Timeout as exc:
            raise ComputeTimeout(f"下载 artifact {name!r} 超时") from exc
        except requests.RequestException as exc:
            raise Crashed(f"下载 artifact {name!r} 中途连接中断: {exc}") from exc
        expected = meta.get("size")
        if expected is not None and target.stat().st_size != expected:
            raise RequestFailed(
                f"artifact {name!r} 大小不符: 期望 {expected}，"
                f"实际 {target.stat().st_size}"
            )
        return target
