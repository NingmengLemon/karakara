"""audio-separator 分离节点的 HTTP 服务。

节点把分离能力暴露为统一 HTTP 契约：健康探活、能力/模型预检、按请求上传音频、
下载产物与协作式取消。推理仍由
:class:`~karakara_sep_audio_separator.backend.AudioSeparatorBackend` 完成；这里只
负责把输入输出换成不依赖主机路径的 HTTP 传输。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from karakara_runtime.node import (
    PROTOCOL_VERSION,
    Capability,
    ErrorCode,
    Handshake,
    error_body,
    info_body,
)

logger = logging.getLogger("karakara.sep_demucs.node")

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_UPLOAD_CHUNK = 1024 * 1024


class SeparatorBackend(Protocol):
    name: str

    def info(
        self,
        model_dir: str | None,
        *,
        model: str | None = None,
        device: str | None = None,
    ) -> dict[str, Any]: ...

    def separate(
        self,
        *,
        audio: Path,
        dest_dir: Path,
        stems: list[str] | None,
        model: str | None,
        device: str | None,
        model_dir: str | None,
    ) -> dict[str, Any]: ...

    def list_models(self, model_dir: str | None, list_filter: str | None) -> Any: ...


class ApiError(Exception):
    """节点内部用于产生统一错误信封的异常。"""

    def __init__(
        self,
        status_code: int,
        code: str | ErrorCode,
        message: str,
        *,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = str(code)
        self.message = message
        self.retryable = retryable


@dataclass
class _RequestState:
    request_id: str
    work_dir: Path
    cancel: threading.Event = field(default_factory=threading.Event)
    running: bool = True
    artifacts: dict[str, Path] = field(default_factory=dict)


class _Registry:
    """请求临时目录与产物的生命周期。"""

    def __init__(self) -> None:
        self._root = Path(tempfile.mkdtemp(prefix="karakara-sep-node-"))
        self._lock = threading.Lock()
        self._requests: dict[str, _RequestState] = {}

    def start(self, request_id: str) -> _RequestState:
        if not _REQUEST_ID_RE.fullmatch(request_id):
            raise ApiError(400, ErrorCode.INVALID_REQUEST, "request id 不合法")
        with self._lock:
            if request_id in self._requests:
                raise ApiError(409, ErrorCode.INVALID_REQUEST, "request id 已存在")
            work_dir = self._root / request_id
            work_dir.mkdir(parents=True, exist_ok=True)
            state = _RequestState(request_id=request_id, work_dir=work_dir)
            self._requests[request_id] = state
            return state

    def get(self, request_id: str) -> _RequestState | None:
        with self._lock:
            return self._requests.get(request_id)

    def finish(self, state: _RequestState) -> None:
        with self._lock:
            state.running = False
            if state.cancel.is_set():
                self._requests.pop(state.request_id, None)
                shutil.rmtree(state.work_dir, ignore_errors=True)

    def delete(self, request_id: str) -> bool:
        with self._lock:
            state = self._requests.get(request_id)
            if state is None:
                return False
            state.cancel.set()
            if not state.running:
                self._requests.pop(request_id, None)
                shutil.rmtree(state.work_dir, ignore_errors=True)
            return True

    def fail(self, state: _RequestState) -> None:
        with self._lock:
            state.running = False
            self._requests.pop(state.request_id, None)
            shutil.rmtree(state.work_dir, ignore_errors=True)

    def cleanup(self) -> None:
        with self._lock:
            self._requests.clear()
        shutil.rmtree(self._root, ignore_errors=True)


def _safe_filename(name: str | None) -> str:
    raw = Path(name or "audio.bin").name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).strip(" .")
    return cleaned or "audio.bin"


def _parse_stems(raw: str | None) -> list[str] | None:
    if raw is None or raw == "":
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(
            400, ErrorCode.INVALID_REQUEST, f"stems 不是合法 JSON: {exc}"
        ) from exc
    if not isinstance(parsed, list) or not all(
        isinstance(item, str) for item in parsed
    ):
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "stems 必须是字符串数组")
    return parsed


def _token_dependency(token: str | None) -> Callable[[Request], None]:
    def _check(request: Request) -> None:
        if token is None:
            return
        if request.headers.get("authorization") != f"Bearer {token}":
            raise ApiError(401, ErrorCode.INVALID_REQUEST, "unauthorized")

    return _check


def create_app(
    backend: SeparatorBackend,
    *,
    token: str | None = None,
) -> FastAPI:
    """构造分离节点 FastAPI 应用。"""
    registry = _Registry()
    app = FastAPI(dependencies=[Depends(_token_dependency(token))])
    app.state.registry = registry
    app.state.node_server = None

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.code, exc.message, retryable=exc.retryable),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_body(
                ErrorCode.INVALID_REQUEST, f"请求字段不合法: {exc.errors()}"
            ),
        )

    @app.exception_handler(Exception)
    async def _unhandled_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("分离节点未处理异常")
        return JSONResponse(
            status_code=500,
            content=error_body(
                ErrorCode.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"
            ),
        )

    @app.get("/v1/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "capability": str(Capability.SEPARATOR),
            "backend": backend.name,
            "pid": os.getpid(),
        }

    @app.post("/v1/info")
    async def info(request: Request) -> dict[str, Any]:
        data = await _json_body(request)
        info_result = backend.info(
            data.get("model_dir"),
            model=data.get("model"),
            device=data.get("device"),
        )
        extra = {key: value for key, value in info_result.items() if key != "backend"}
        return info_body(
            capability=Capability.SEPARATOR,
            backend=str(info_result.get("backend", backend.name)),
            extra=extra,
        )

    @app.post("/v1/separate")
    def separate(
        request: Request,
        audio: UploadFile = File(...),
        model: str | None = Form(None),
        device: str | None = Form(None),
        model_dir: str | None = Form(None),
        stems: str | None = Form(None),
    ) -> dict[str, Any]:
        request_id = request.headers.get("x-karakara-request-id") or uuid.uuid4().hex
        wanted = _parse_stems(stems)
        state = registry.start(request_id)
        input_dir = state.work_dir / "input"
        output_dir = state.work_dir / "output"
        input_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        audio_path = input_dir / _safe_filename(audio.filename)
        try:
            with audio_path.open("wb") as sink:
                while chunk := audio.file.read(_UPLOAD_CHUNK):
                    sink.write(chunk)
            if state.cancel.is_set():
                raise ApiError(409, ErrorCode.CANCELLED, "请求已取消")
            started = time.perf_counter()
            try:
                result = backend.separate(
                    audio=audio_path,
                    dest_dir=output_dir,
                    stems=wanted,
                    model=model,
                    device=device,
                    model_dir=model_dir,
                )
            except SystemExit as exc:
                raise ApiError(
                    500,
                    ErrorCode.REQUEST_FAILED,
                    f"依赖调用了 sys.exit({exc.code!r})，请检查 worker 环境的依赖是否完整",
                ) from exc
            except Exception as exc:
                logger.exception("分离失败")
                raise ApiError(
                    500,
                    ErrorCode.REQUEST_FAILED,
                    f"{type(exc).__name__}: {exc}",
                ) from exc
            if state.cancel.is_set():
                raise ApiError(409, ErrorCode.CANCELLED, "请求已取消")
            raw_stems = result.get("stems")
            if not isinstance(raw_stems, dict) or not raw_stems:
                raise ApiError(
                    500, ErrorCode.REQUEST_FAILED, f"worker 未返回任何音轨: {result!r}"
                )
            artifacts: dict[str, dict[str, Any]] = {}
            saved: dict[str, Path] = {}
            for name, value in raw_stems.items():
                path = Path(str(value))
                if not path.is_file():
                    raise ApiError(
                        500,
                        ErrorCode.REQUEST_FAILED,
                        f"worker 声称已写出音轨 {name!r}，但文件不存在",
                    )
                saved[str(name)] = path
                artifacts[str(name)] = {
                    "filename": path.name,
                    "size": path.stat().st_size,
                }
            state.artifacts = saved
            response: dict[str, Any] = {
                key: value for key, value in result.items() if key != "stems"
            }
            response.update(
                {
                    "request_id": request_id,
                    "stems": artifacts,
                    "elapsed_s": result.get(
                        "elapsed_s",
                        round(time.perf_counter() - started, 3),
                    ),
                }
            )
            registry.finish(state)
            return response
        except Exception:
            registry.fail(state)
            raise
        finally:
            shutil.rmtree(input_dir, ignore_errors=True)

    @app.get("/v1/requests/{request_id}/artifacts/{name}")
    def artifact(request_id: str, name: str) -> FileResponse:
        state = registry.get(request_id)
        if state is None:
            raise ApiError(404, ErrorCode.INVALID_REQUEST, "request 不存在")
        path = state.artifacts.get(name)
        if path is None or not path.is_file():
            raise ApiError(404, ErrorCode.INVALID_REQUEST, "artifact 不存在")
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=path.name,
        )

    @app.delete("/v1/requests/{request_id}")
    def cancel_or_cleanup(request_id: str) -> dict[str, Any]:
        existed = registry.delete(request_id)
        if not existed:
            return {"ok": True, "released": False}
        return {"ok": True, "released": True}

    @app.post("/v1/list_models")
    async def list_models(request: Request) -> dict[str, Any]:
        data = await _json_body(request)
        model_dir = data.get("model_dir")
        list_filter = data.get("list_filter")
        return {
            "models": backend.list_models(
                str(model_dir) if model_dir else None,
                str(list_filter) if list_filter else None,
            )
        }

    @app.post("/v1/shutdown")
    def shutdown(request: Request) -> dict[str, Any]:
        server = request.app.state.node_server
        if server is not None:
            server.should_exit = True
        return {"ok": True}

    return app


async def _json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(400, ErrorCode.INVALID_REQUEST, f"JSON 不合法: {exc}") from exc
    if not isinstance(data, dict):
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "请求体必须是 JSON 对象")
    return data


def run_node(
    app: FastAPI,
    *,
    capability: Capability,
    backend: str,
    host: str,
    port: int,
    label: str,
) -> int:
    """绑定端口、打印一行启动握手，然后运行 uvicorn 到退出。"""
    import uvicorn

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(128)
        sock.setblocking(False)
        actual_port = int(sock.getsockname()[1])
        handshake = Handshake(
            protocol=PROTOCOL_VERSION,
            capability=str(capability),
            backend=backend,
            port=actual_port,
            pid=os.getpid(),
        )
        print(json.dumps(handshake.to_dict(), ensure_ascii=False), flush=True)
        sys.stdout = sys.stderr
        logger.info("%s listening on http://%s:%d", label, host, actual_port)
        config = uvicorn.Config(
            app,
            log_config=None,
            access_log=False,
            lifespan="off",
        )
        server = uvicorn.Server(config)
        app.state.node_server = server
        server.run(sockets=[sock])
        return 0
    finally:
        try:
            sock.close()
        except OSError:
            pass
        cleanup = getattr(app.state, "registry", None)
        if cleanup is not None:
            cleanup.cleanup()
