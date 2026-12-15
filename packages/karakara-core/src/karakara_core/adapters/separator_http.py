"""通过本地 HTTP 分离节点执行音轨分离的客户端。

本地节点由 :class:`SubprocessStemSeparator` 拉起，stdout 只用来读一行启动握手；
之后的请求、产物下载与取消都走 HTTP。节点进程的生命周期由本类负责（HTTP
shutdown，超时后强停）。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from queue import Empty, Queue
from typing import Any, ClassVar

import requests
from karakara_runtime.logging import worker_env
from karakara_runtime.node import Handshake, parse_error_body
from karakara_runtime.paths import uv_project_command

from karakara_core.errors import StemSeparationError

logger = logging.getLogger(__name__)

#: worker 在 argv 与 HTTP 中都使用 UTF-8；Windows 上必须显式指定，否则默认走
#: locale 编码（GBK/CP932），中文路径与日志都会出问题。
_ENCODING = "utf-8"

#: 优雅退出（请求 shutdown 后）等待节点结束的秒数。
_SHUTDOWN_TIMEOUT_S = 10.0

#: 启动握手的默认等待上限（秒）；请求超时值显式给出时优先使用它。
_HANDSHAKE_TIMEOUT_S = 120.0

#: 单次分离请求的默认超时（秒）。
DEFAULT_REQUEST_TIMEOUT_S = 900.0

#: 没给命令时用的默认 worker（与登记表的默认后端一致）。
DEFAULT_WORKER_PROJECT = "workers/separator-demucs"
DEFAULT_WORKER_MODULE = "karakara_sep_demucs"

_REQUEST_ID_HEADER = "X-Karakara-Request-Id"
_HTTP_ERROR_STATUS = 400


def _default_command() -> list[str]:
    """构造默认的 worker 启动命令。"""
    return uv_project_command(DEFAULT_WORKER_PROJECT, DEFAULT_WORKER_MODULE)


def _read_handshake_line(stream: Any, timeout: float) -> str | None:
    """在读线程里等一行启动握手，避免阻塞主线程拿不到超时。"""
    lines: Queue[str | None] = Queue(maxsize=1)

    def _read() -> None:
        try:
            text = stream.readline()
            lines.put(text if text else None)
        except Exception as exc:  # noqa: BLE001 - 读线程不能把异常抛给解释器
            logger.debug(f"读取 worker 启动握手失败: {exc}")
            lines.put(None)

    threading.Thread(
        target=_read, name="separator-worker-handshake", daemon=True
    ).start()
    try:
        return lines.get(timeout=timeout)
    except Empty:
        raise TimeoutError("等待分离 worker 启动握手超时") from None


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
    ) -> None:
        """
        Args:
            command: worker 启动命令。``None`` 时退回登记表里默认后端自己的 uv
                project；自定义命令必须由调用方显式传入，不读取环境变量。
            model: 传给节点的模型名；``None`` 用节点自身默认值。
            device: 传给节点的设备；``None`` 用节点自身默认值。
            model_dir: 模型仓库目录；``None`` 用节点自身默认值。
            stems: 默认只保留这些音轨；``None`` 表示节点自行决定。
            request_timeout: 单次分离请求与启动握手的超时秒数；``None`` 表示不超时
                （启动握手另有 120 秒上限）。
            extra_env: 追加到 worker 环境变量上的额外项。
        """
        if command is not None:
            self._command = list(command)
        else:
            self._command = _default_command()

        self._model = model
        self._device = device
        self._model_dir = str(model_dir) if model_dir is not None else None
        self._stems = list(stems) if stems is not None else None
        self._request_timeout = request_timeout
        self._extra_env = dict(extra_env or {})

        self._process: subprocess.Popen[str] | None = None
        self._session: requests.Session | None = None
        self._base_url: str | None = None
        self._token: str | None = None
        self._lock = threading.Lock()
        self._closed = False
        atexit.register(self.close)

    # ---------- 生命周期 ----------

    @property
    def command(self) -> list[str]:
        """当前使用的 worker 启动命令。"""
        return list(self._command)

    def _spawn(self) -> None:
        executable = self._command[0]
        if shutil.which(executable) is None and not Path(executable).exists():
            raise StemSeparationError(
                f"找不到分离 worker 的可执行文件 {executable!r}；"
                f"请用 --separator-cmd 或显式 command 指定 worker"
            )

        env = os.environ.copy()
        env.update(worker_env())
        env.update(self._extra_env)
        env.setdefault("PYTHONIOENCODING", _ENCODING)
        env.setdefault("PYTHONUTF8", "1")
        token = secrets.token_hex(32)
        env["KARAKARA_NODE_TOKEN"] = token

        logger.info(f"starting separator node: {' '.join(self._command)}")
        try:
            process = subprocess.Popen(
                self._command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                encoding=_ENCODING,
                bufsize=1,
                env=env,
            )
        except OSError as exc:
            raise StemSeparationError(f"启动分离 worker 失败: {exc}") from exc

        assert process.stdout is not None
        self._process = process
        self._token = token
        timeout = (
            self._request_timeout
            if self._request_timeout is not None
            else _HANDSHAKE_TIMEOUT_S
        )
        try:
            line = _read_handshake_line(process.stdout, timeout)
        except TimeoutError as exc:
            code = self._reap_process(process)
            self._kill_process()
            raise StemSeparationError(
                f"{exc}（returncode={code}），启动命令: {' '.join(self._command)}"
            ) from None
        if line is None:
            code = self._reap_process(process)
            self._kill_process()
            raise StemSeparationError(
                f"分离 worker 提前退出（returncode={code}），未返回启动握手。"
                f"启动命令: {' '.join(self._command)}；当前工作目录: {Path.cwd()}。"
                f"worker 自己的报错就在上面它继承的 stderr 里"
            )
        try:
            handshake = Handshake.from_dict(json.loads(line))
        except (json.JSONDecodeError, ValueError) as exc:
            self._kill_process()
            raise StemSeparationError(
                f"worker 启动握手无效: {exc}；收到 {line.strip()[:200]!r}"
            ) from exc
        if handshake.capability != "separator":
            self._kill_process()
            raise StemSeparationError(
                f"worker 能力不匹配: 期望 separator，收到 {handshake.capability}"
            )
        self._base_url = f"http://127.0.0.1:{handshake.port}"
        self._session = requests.Session()
        try:
            process.stdout.close()
        except OSError:
            pass

    @staticmethod
    def _reap_process(process: subprocess.Popen[str]) -> int | None:
        try:
            return process.wait(timeout=_SHUTDOWN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return process.poll()

    def _ensure_started(self) -> None:
        if self._closed:
            raise StemSeparationError("SubprocessStemSeparator 已关闭")
        if self._process is None:
            self._spawn()
        elif self._process.poll() is not None:
            raise StemSeparationError(
                f"分离 worker 已退出（returncode={self._process.returncode}）"
            )

    @property
    def usable(self) -> bool:
        """当前实例还能接受请求；关闭或 worker 已退出时为 False。"""
        if self._closed:
            return False
        process = self._process
        return process is None or process.poll() is None

    def close(self) -> None:
        """请求节点优雅退出；必要时强制终止。可重复调用。"""
        with self._lock:
            process, self._process = self._process, None
            session, self._session = self._session, None
            base_url, self._base_url = self._base_url, None
            token, self._token = self._token, None
            self._closed = True
            if process is None:
                if session is not None:
                    session.close()
                return
            try:
                if process.poll() is None and session is not None and base_url:
                    try:
                        session.post(
                            f"{base_url}/v1/shutdown",
                            headers=self._auth_headers(token),
                            timeout=2.0,
                        )
                    except requests.RequestException:
                        pass
                try:
                    process.wait(timeout=_SHUTDOWN_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    logger.warning("separator node 未在超时内退出，强制终止")
                    process.terminate()
                    try:
                        process.wait(timeout=_SHUTDOWN_TIMEOUT_S)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=_SHUTDOWN_TIMEOUT_S)
            finally:
                if process.stdout is not None:
                    try:
                        process.stdout.close()
                    except OSError:
                        pass
                if session is not None:
                    session.close()

    def _kill_process(self) -> None:
        """丢弃当前节点；下一次请求会重新拉起。"""
        process, self._process = self._process, None
        session, self._session = self._session, None
        self._base_url = None
        self._token = None
        if session is not None:
            session.close()
        if process is None:
            return
        try:
            if process.poll() is None:
                process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=_SHUTDOWN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            pass
        if process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass

    # ---------- HTTP ----------

    @staticmethod
    def _auth_headers(token: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _request_headers(self, request_id: str | None = None) -> dict[str, str]:
        headers = self._auth_headers(self._token)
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
        assert self._session is not None
        assert self._base_url is not None
        call_timeout = self._request_timeout if timeout is None else timeout
        try:
            response = self._session.request(
                method,
                f"{self._base_url}{path}",
                headers=self._request_headers(request_id),
                json=json_body,
                data=data,
                files=files,
                timeout=call_timeout,
            )
        except requests.Timeout as exc:
            self._kill_process()
            raise StemSeparationError("等待分离 worker 响应超时") from exc
        except requests.ConnectionError as exc:
            process = self._process
            code = self._reap_process(process) if process is not None else None
            self._kill_process()
            if code is not None:
                raise StemSeparationError(
                    f"分离 worker 提前退出（returncode={code}），未返回结果。"
                    f"启动命令: {' '.join(self._command)}；"
                    f"当前工作目录: {Path.cwd()}。"
                    f"worker 自己的报错就在上面它继承的 stderr 里"
                ) from exc
            raise StemSeparationError(f"无法连接分离 worker: {exc}") from exc
        except requests.RequestException as exc:
            raise StemSeparationError(f"分离 worker 请求失败: {exc}") from exc

        if response.status_code >= _HTTP_ERROR_STATUS:
            try:
                parsed = parse_error_body(response.json())
            except ValueError:
                parsed = None
            if parsed is not None:
                code, message, retryable = parsed
                retry = "可重试" if retryable else "不可重试"
                raise StemSeparationError(
                    f"worker 分离失败: [{code}] {message}（{retry}）"
                )
            text = response.text.strip()[:500]
            raise StemSeparationError(
                f"worker 返回 HTTP {response.status_code}: {text}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise StemSeparationError(f"worker 返回了非 JSON 响应: {exc}") from exc
        if not isinstance(payload, dict):
            raise StemSeparationError("worker 响应必须是 JSON 对象")
        return payload

    def _download_artifact(
        self,
        *,
        request_id: str,
        name: str,
        dest_dir: Path,
        meta: dict[str, Any],
    ) -> Path:
        assert self._session is not None
        assert self._base_url is not None
        filename = Path(str(meta.get("filename") or name)).name
        if not filename:
            raise StemSeparationError(f"artifact {name!r} 缺少文件名")
        url = f"{self._base_url}/v1/requests/{request_id}/artifacts/{name}"
        try:
            with self._session.get(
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
                        code, message, _ = parsed
                        raise StemSeparationError(
                            f"下载 artifact 失败: [{code}] {message}"
                        )
                    raise StemSeparationError(
                        f"下载 artifact 失败: HTTP {response.status_code}"
                    )
                target = dest_dir / filename
                with target.open("wb") as sink:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            sink.write(chunk)
        except requests.RequestException as exc:
            raise StemSeparationError(f"下载 artifact 失败: {exc}") from exc
        expected = meta.get("size")
        if expected is not None and target.stat().st_size != expected:
            raise StemSeparationError(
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
            raise StemSeparationError(f"源音频不存在: {audio}")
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
                    raise StemSeparationError("worker 返回的 request_id 不合法")
                node_request_id = returned_id
                raw_stems = response.get("stems")
                if not isinstance(raw_stems, dict) or not raw_stems:
                    raise StemSeparationError(f"worker 未返回任何音轨: {response!r}")
                resolved: dict[str, Path] = {}
                for name, meta in raw_stems.items():
                    if not isinstance(meta, dict):
                        raise StemSeparationError(
                            f"worker 返回的音轨描述不合法: {name!r}"
                        )
                    resolved[str(name)] = self._download_artifact(
                        request_id=node_request_id,
                        name=str(name),
                        dest_dir=dest,
                        meta=meta,
                    )
                if self.VOCAL_STEM_NAME not in resolved:
                    raise StemSeparationError(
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
