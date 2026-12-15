"""通过本地 HTTP 分离节点执行音轨分离的客户端。

节点进程直接执行已同步 venv 的 console script 或显式 command；stdout 只用来读一行
启动握手，之后的请求、产物下载与取消都走 HTTP。进程树清理在
:mod:`karakara_core.compute.local_launch` 里，由本类在关闭/取消时调用。
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

import requests
from karakara_runtime.logging import worker_env
from karakara_runtime.node import parse_error_body
from karakara_runtime.paths import venv_script_path

from karakara_core.compute.errors import (
    ComputeError,
    ComputeTimeout,
    DecodeFailed,
    InternalError,
    InvalidRequest,
    ModelMissing,
    NodeExited,
    NodeUnreachable,
    OutOfMemory,
    ProtocolMismatch,
    RequestFailed,
    StartError,
    StopFailed,
    Stopped,
)
from karakara_core.compute.errors import (
    NotImplementedError as ComputeNotImplementedError,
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

_REQUEST_ID_HEADER = "X-Karakara-Request-Id"
_HTTP_ERROR_STATUS = 400


def _default_command() -> list[str]:
    """构造默认的 worker 启动命令：直接执行 worker venv 的 console script。"""
    return [str(venv_script_path(DEFAULT_WORKER_PROJECT, DEFAULT_WORKER_SCRIPT))]


def _wire_error(code: str, message: str, retryable: bool) -> ComputeError:
    """把节点错误信封映射成客户端侧 :class:`ComputeError`。"""
    classes: dict[str, type[ComputeError]] = {
        "invalid_request": InvalidRequest,
        "protocol_mismatch": ProtocolMismatch,
        "model_missing": ModelMissing,
        "decode_failed": DecodeFailed,
        "out_of_memory": OutOfMemory,
        "request_failed": RequestFailed,
        "internal_error": InternalError,
        "not_implemented": ComputeNotImplementedError,
    }
    cls = classes.get(code)
    if cls is None:
        return ComputeError(message, code=code, retryable=retryable)
    return cls(message, code=code, retryable=retryable)


class SubprocessStemSeparator:
    """本地 HTTP 分离节点的拉起点与客户端。

    构造时不启动进程；首次请求或 ``info()`` 时拉起节点、读取启动握手，再把音频上传
    到节点、下载产物到本地 ``dest_dir``。
    """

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
        """
        Args:
            command: 节点启动命令。``None`` 时使用默认后端 venv 的 console script；
                自定义命令必须由调用方显式传入，不读取环境变量。
            model: 传给节点的模型名；``None`` 用节点自身默认值。
            device: 传给节点的设备；``None`` 用节点自身默认值。
            model_dir: 模型仓库目录；``None`` 用节点自身默认值。
            stems: 默认只保留这些音轨；``None`` 表示节点自行决定。
            request_timeout: 单次分离请求与启动握手的超时秒数；``None`` 表示不超时
                （启动握手另有 120 秒上限）。
            extra_env: 追加到 worker 环境变量上的额外项。
            worker_tag: 设置 ``KARAKARA_WORKER_TAG``，用于区分节点日志标签。
        """
        self._command = list(command) if command is not None else _default_command()
        self._model = model
        self._device = device
        self._model_dir = str(model_dir) if model_dir is not None else None
        self._stems = list(stems) if stems is not None else None
        self._request_timeout = request_timeout
        self._extra_env = dict(extra_env or {})
        self._worker_tag = worker_tag

        self._local: LocalNodeProcess | None = None
        self._session: requests.Session | None = None
        self._base_url: str | None = None
        self._token: str | None = None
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
        """兼容旧测试的进程句柄访问。"""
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
            self._request_timeout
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
        session = requests.Session()
        with self._state_lock:
            if self._local is not local:
                session.close()
                local.release()
                raise Stopped("SubprocessStemSeparator 已关闭")
            self._base_url = base_url
            self._session = session
            self._token = token

    def _ensure_started(self) -> None:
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
            session, self._session = self._session, None
            self._base_url = None
            self._token = None
        if local is not None:
            try:
                local.terminate_force()
            except StopFailed:
                logger.warning("分离节点强停失败", exc_info=True)
            local.release()
        if session is not None:
            session.close()

    def _kill_process(self) -> None:
        """丢弃当前节点；下一次请求会重新拉起。"""
        self._discard_local()

    def force_stop(self) -> None:
        """立即强停整棵进程树；可打断正在进行的优雅关闭。"""
        with self._state_lock:
            self._closed = True
            local = self._local
            session = self._session
            self._session = None
            self._base_url = None
            self._token = None
        if local is not None:
            try:
                local.terminate_force()
            except StopFailed:
                logger.warning("分离节点强停失败", exc_info=True)
            local.release()
            with self._state_lock:
                if self._local is local:
                    self._local = None
        if session is not None:
            session.close()

    def close(self, grace_s: float | None = None) -> None:
        """分级停止：HTTP shutdown -> 预算内等退出 -> 平台兜底杀进程树。幂等。"""
        budget = _SHUTDOWN_TIMEOUT_S if grace_s is None else max(0.0, grace_s)
        deadline = time.monotonic() + budget
        with self._state_lock:
            self._closed = True
            local = self._local
            session, self._session = self._session, None
            base_url, self._base_url = self._base_url, None
            token, self._token = self._token, None
        if local is None:
            if session is not None:
                session.close()
            return
        try:
            remaining = max(0.0, deadline - time.monotonic())
            if (
                local.is_running()
                and session is not None
                and base_url
                and remaining > 0
            ):
                try:
                    session.post(
                        f"{base_url}/v1/shutdown",
                        headers=self._auth_headers(token),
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
            if session is not None:
                session.close()

    # ---------- HTTP ----------

    @staticmethod
    def _auth_headers(token: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _request_headers(
        self, request_id: str | None = None, *, token: str | None = None
    ) -> dict[str, str]:
        headers = self._auth_headers(self._token if token is None else token)
        if request_id is not None:
            headers[_REQUEST_ID_HEADER] = request_id
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
        request_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        session = self._session
        base_url = self._base_url
        if session is None or base_url is None:
            raise Stopped("分离节点尚未启动")
        call_timeout = self._request_timeout if timeout is None else timeout
        try:
            response = session.request(
                method,
                f"{base_url}{path}",
                headers=self._request_headers(request_id),
                json=json_body,
                data=data,
                files=files,
                timeout=call_timeout,
            )
        except requests.Timeout as exc:
            self._discard_local()
            raise ComputeTimeout("等待分离 worker 响应超时") from exc
        except requests.ConnectionError as exc:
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
            raise NodeUnreachable(f"无法连接分离 worker: {exc}") from exc
        except requests.RequestException as exc:
            raise NodeUnreachable(f"分离 worker 请求失败: {exc}") from exc

        if response.status_code >= _HTTP_ERROR_STATUS:
            try:
                parsed = parse_error_body(response.json())
            except ValueError:
                parsed = None
            if parsed is not None:
                code, message, retryable = parsed
                raise _wire_error(code, message, retryable)
            text = response.text.strip()[:500]
            raise RequestFailed(f"worker 返回 HTTP {response.status_code}: {text}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise RequestFailed(f"worker 返回了非 JSON 响应: {exc}") from exc
        if not isinstance(payload, dict):
            raise RequestFailed("worker 响应必须是 JSON 对象")
        return payload

    def _download_artifact(
        self,
        *,
        request_id: str,
        name: str,
        dest_dir: Path,
        meta: dict[str, Any],
    ) -> Path:
        session = self._session
        base_url = self._base_url
        if session is None or base_url is None:
            raise Stopped("分离节点尚未启动")
        filename = Path(str(meta.get("filename") or name)).name
        if not filename:
            raise RequestFailed(f"artifact {name!r} 缺少文件名")
        url = f"{base_url}/v1/requests/{request_id}/artifacts/{name}"
        try:
            with session.get(
                url,
                headers=self._request_headers(),
                stream=True,
                timeout=self._request_timeout,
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
        expected = meta.get("size")
        if expected is not None and target.stat().st_size != expected:
            raise RequestFailed(
                f"artifact {name!r} 大小不符: 期望 {expected}，"
                f"实际 {target.stat().st_size}"
            )
        return target

    def _release_request(self, request_id: str) -> None:
        session = self._session
        base_url = self._base_url
        if session is None or base_url is None:
            return
        try:
            session.delete(
                f"{base_url}/v1/requests/{request_id}",
                headers=self._request_headers(),
                timeout=2.0,
            )
        except requests.RequestException:
            pass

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
        dest = Path(dest_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)
        requested = list(stems) if stems is not None else self._stems

        with self._lock:
            self._ensure_started()
            request_id = uuid.uuid4().hex
            data: dict[str, str] = {}
            if self._model is not None:
                data["model"] = self._model
            if self._device is not None:
                data["device"] = self._device
            if self._model_dir is not None:
                data["model_dir"] = self._model_dir
            if requested is not None:
                data["stems"] = json.dumps(requested, ensure_ascii=False)
            node_request_id = request_id
            try:
                with audio.open("rb") as handle:
                    response = self._request_json(
                        "POST",
                        "/v1/separate",
                        data=data,
                        files={"audio": (audio.name, handle)},
                        request_id=request_id,
                    )
                returned_id = response.get("request_id") or request_id
                if not isinstance(returned_id, str):
                    raise RequestFailed("worker 返回的 request_id 不合法")
                node_request_id = returned_id
                raw_stems = response.get("stems")
                if not isinstance(raw_stems, dict) or not raw_stems:
                    raise RequestFailed(f"worker 未返回任何音轨: {response!r}")
                resolved: dict[str, Path] = {}
                for name, meta in raw_stems.items():
                    if not isinstance(meta, dict):
                        raise RequestFailed(f"worker 返回的音轨描述不合法: {name!r}")
                    resolved[str(name)] = self._download_artifact(
                        request_id=node_request_id,
                        name=str(name),
                        dest_dir=dest,
                        meta=meta,
                    )
                if self.VOCAL_STEM_NAME not in resolved:
                    raise RequestFailed(
                        f"worker 结果缺少 {self.VOCAL_STEM_NAME!r} 音轨，"
                        f"实际得到: {sorted(resolved)}"
                    )
                elapsed = response.get("elapsed_s")
                logger.info(
                    f"separated {audio.name} -> {sorted(resolved)}"
                    + (
                        f" in {elapsed:.1f}s"
                        if isinstance(elapsed, (int, float))
                        else ""
                    )
                )
                return resolved
            finally:
                self._release_request(node_request_id)

    def health(self) -> dict[str, Any]:
        """询问节点是否存活；失败时由调用方按探活失败处理。"""
        with self._lock:
            self._ensure_started()
            return self._request_json("GET", "/v1/health", timeout=5.0)

    def info(self) -> dict[str, Any]:
        """询问节点的后端信息（后端名、可用模型、设备等）。"""
        with self._lock:
            self._ensure_started()
            payload: dict[str, Any] = {}
            if self._model is not None:
                payload["model"] = self._model
            if self._device is not None:
                payload["device"] = self._device
            if self._model_dir is not None:
                payload["model_dir"] = self._model_dir
            return self._request_json("POST", "/v1/info", json_body=payload)
