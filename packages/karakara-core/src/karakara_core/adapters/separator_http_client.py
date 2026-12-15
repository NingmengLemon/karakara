"""已启动的 HTTP 分离节点客户端（远程节点或手动启动的本地节点）。

与 :class:`karakara_core.adapters.SubprocessStemSeparator` 共用节点协议，但不负责
拉起或杀掉进程：外部节点只由它自己的宿主管理。
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

import requests
from karakara_runtime.node import parse_error_body

from karakara_core.adapters.separator_http import _wire_error
from karakara_core.compute.errors import (
    ComputeTimeout,
    NodeUnreachable,
    RequestFailed,
    Stopped,
)

logger = logging.getLogger(__name__)

_HTTP_ERROR_STATUS = 400
_REQUEST_ID_HEADER = "X-Karakara-Request-Id"


class HttpSeparator:
    """通过 HTTP 调用的非受管分离节点。"""

    VOCAL_STEM_NAME: ClassVar[str] = "vocals"

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        request_timeout_s: float | None = 900.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = (
            token if token is not None else os.environ.get("KARAKARA_NODE_TOKEN")
        )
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

    def info(self) -> dict[str, Any]:
        try:
            response = self._session.post(
                f"{self.base_url}/v1/info",
                json={},
                headers=self._headers(),
                timeout=min(self._timeout or 30.0, 30.0),
            )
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
                raise _wire_error(code, message, retryable)
            raise RequestFailed(
                f"分离节点返回 HTTP {response.status_code}: {response.text[:500]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RequestFailed(f"分离节点返回了非 JSON 响应: {exc}") from exc
        if not isinstance(payload, dict):
            raise RequestFailed("分离节点响应必须是 JSON 对象")
        return payload

    def cancel(self) -> None:
        """协作式取消当前请求；只发信号，不等待远端空闲。"""
        with self._lock:
            request_id = self._active_request_id
        if request_id is None:
            return

        def _send() -> None:
            try:
                self._session.delete(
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
            raise RequestFailed(f"源音频不存在: {audio}")
        dest = Path(dest_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)
        request_id = uuid.uuid4().hex
        data: dict[str, str] = {}
        if stems is not None:
            import json

            data["stems"] = json.dumps(list(stems), ensure_ascii=False)
        with self._lock:
            self._active_request_id = request_id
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
                raise NodeUnreachable(f"分离节点请求失败: {exc}") from exc
            payload = self._json(response)
            node_request_id = payload.get("request_id") or request_id
            raw_stems = payload.get("stems")
            if not isinstance(raw_stems, dict) or not raw_stems:
                raise RequestFailed(f"worker 未返回任何音轨: {payload!r}")
            resolved: dict[str, Path] = {}
            for name, meta in raw_stems.items():
                if not isinstance(meta, dict):
                    raise RequestFailed(f"worker 返回的音轨描述不合法: {name!r}")
                resolved[str(name)] = self._download_artifact(
                    node_request_id=str(node_request_id),
                    name=str(name),
                    dest_dir=dest,
                    meta=meta,
                )
            if self.VOCAL_STEM_NAME not in resolved:
                raise RequestFailed(
                    f"worker 结果缺少 {self.VOCAL_STEM_NAME!r} 音轨，"
                    f"实际得到: {sorted(resolved)}"
                )
            return resolved
        finally:
            with self._lock:
                if self._active_request_id == request_id:
                    self._active_request_id = None
            try:
                self._session.delete(
                    f"{self.base_url}/v1/requests/{request_id}",
                    headers=self._headers(),
                    timeout=2.0,
                )
            except requests.RequestException:
                pass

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
                        raise _wire_error(code, message, retryable)
                    raise RequestFailed(
                        f"下载 artifact 失败: HTTP {response.status_code}"
                    )
                target = dest_dir / filename
                with target.open("wb") as sink:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            sink.write(chunk)
        except requests.RequestException as exc:
            raise NodeUnreachable(f"下载 artifact 失败: {exc}") from exc
        return target
