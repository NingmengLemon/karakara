"""对齐服务 `/v1/align` 的轻量 HTTP 客户端。

服务端契约是「单个文件返回对象，多个文件返回数组」，语言字段同时接受
``Chinese`` 这类名字与 ``zh`` 这类短代码。这个客户端只认地址与响应形状，不绑定
具体对齐后端。
"""

from __future__ import annotations

import io
import logging
import os
from os import PathLike
from pathlib import Path
from typing import Any

import requests
from typing_extensions import TypedDict

logger = logging.getLogger(__name__)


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

    def _headers(self) -> dict[str, str]:
        if self._token:
            return {"Authorization": f"Bearer {self._token}"}
        return {}

    def close(self) -> None:
        """关闭底层 HTTP 会话并释放连接池。"""
        self.session.close()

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
        resp.raise_for_status()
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
        resp.raise_for_status()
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
        with open(str(audio_path), "rb") as file:
            files = {"audio": (Path(audio_path).name, file)}
            data: dict[str, str] = {"text": text, "language": language}
            resp = self.session.post(
                url,
                files=files,
                data=data,
                headers=self._headers(),
                timeout=(self.timeout if timeout is None else timeout),
            )
        resp.raise_for_status()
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
        resp = self.session.post(
            url,
            files=files,
            data=data,
            headers=self._headers(),
            timeout=(self.timeout if timeout is None else timeout),
        )
        resp.raise_for_status()
        return resp.json()
