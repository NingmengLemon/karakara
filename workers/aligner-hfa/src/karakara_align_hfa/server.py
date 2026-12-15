"""`/v1/align` 的 HTTP 服务：HubertFA 后端。

契约：单文件返回对象、多文件返回数组、`language` 同时接受名字与短代码。客户端与
服务端的表单字段漂移由
``packages/karakara-core/tests/test_aligner_backends.py`` 机械检查。

服务不持有模型状态：推理在 :mod:`karakara_align_hfa.inference` 里，模型常驻在那里。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from karakara_runtime.node import (
    PROTOCOL_VERSION,
    Capability,
    ErrorCode,
    error_body,
)
from karakara_runtime.node_server import (
    classify_backend_error,
    verify_bearer_token,
)
from pydantic import BaseModel

from karakara_align_hfa.inference import align_one
from karakara_align_hfa.languages import (
    DEFAULT_JA_GRANULARITY,
    JA_GRANULARITIES,
    LANGUAGE_ALIASES,
    LanguageError,
)
from karakara_align_hfa.paths import HUBERTFA_ROOT

logger = logging.getLogger("karakara.align_hfa.server")

DEFAULT_HOST = "127.0.0.1"
#: 固定 8788，避开引擎的 8790 与旧服务端口。
DEFAULT_PORT = 8788


_HTTP_SERVER_ERROR = 500


def _require_token(request: Request) -> None:
    token = os.environ.get("KARAKARA_NODE_TOKEN")
    if not verify_bearer_token(request.headers.get("authorization"), token):
        raise HTTPException(status_code=401, detail="unauthorized")


app = FastAPI(
    title="HubertFA Aligner Service",
    version="1.0.0",
    dependencies=[Depends(_require_token)],
)
app.state.node_server = None


class _AlignApiError(Exception):
    def __init__(self, status_code: int, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@app.exception_handler(_AlignApiError)
async def _align_api_error_handler(
    _request: Request, exc: _AlignApiError
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.code, exc.message),
    )


@app.exception_handler(HTTPException)
async def _http_exception_handler(
    _request: Request, exc: HTTPException
) -> JSONResponse:
    code = (
        ErrorCode.INVALID_REQUEST
        if exc.status_code < _HTTP_SERVER_ERROR
        else ErrorCode.INTERNAL_ERROR
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(code, str(exc.detail)),
    )


@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=error_body(
            ErrorCode.INVALID_REQUEST, f"请求字段不合法: {exc.errors()}"
        ),
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(
    _request: Request, exc: Exception
) -> JSONResponse:
    logger.exception("对齐节点未处理异常")
    return JSONResponse(
        status_code=500,
        content=error_body(ErrorCode.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"),
    )


class AlignedWord(BaseModel):
    text: str
    start_time: float
    end_time: float


class AlignResponse(BaseModel):
    words: list[AlignedWord]


def _normalise_list(value: list[str] | str, count: int, field: str) -> list[str]:
    values = value if isinstance(value, list) else [value]
    if len(values) == 1:
        return values * count
    if len(values) != count:
        raise HTTPException(
            status_code=400,
            detail=f"{field} 的数量({len(values)})与音频数量({count})不匹配",
        )
    return values


@app.post("/v1/align", response_model=list[AlignResponse] | AlignResponse)
def align(
    audio: list[UploadFile] | UploadFile = File(
        ..., description="音频文件 (wav/mp3/flac/m4a)"
    ),
    text: list[str] | str = Form(..., description="与音频对应的参考文本"),
    language: list[str] | str = Form(
        "Chinese", description="语言 (Chinese/Japanese/English 或 zh/ja/en)"
    ),
    ja_granularity: str = Form(
        DEFAULT_JA_GRANULARITY,
        description=(
            f"日文的片段粒度（{'/'.join(JA_GRANULARITIES)}；其他语言忽略此字段）"
        ),
    ),
) -> list[AlignResponse] | AlignResponse:
    """对音频和文本做强制对齐，返回逐单元的 `(text, start, end)`。

     单文件返回对象，多文件返回数组。`language` 既接受 ``Chinese`` 这类名字，
    也接受 ``zh`` 这类短代码。

     `ja_granularity="char"` 把日文片段从 pykakasi 的分词细到**字符**：模型给的是
    モーラ级区间，这里只改「把モーラ归回哪一段」。``.lab`` 不变，所以对齐结果与耗时
     与 `word` 完全相同，只是产物里的单元更多、更细。
    """
    audios = audio if isinstance(audio, list) else [audio]
    is_batch = len(audios) > 1
    texts = _normalise_list(text, len(audios), "text")
    raw_languages = _normalise_list(language, len(audios), "language")
    if ja_granularity not in JA_GRANULARITIES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"未知的日文粒度 {ja_granularity!r}；可用: {list(JA_GRANULARITIES)}"
            ),
        )

    languages = []
    for item in raw_languages:
        key = LANGUAGE_ALIASES.get(item.strip().lower())
        if key is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"HubertFA 不支持的语言 {item!r}；"
                    f"可用: {sorted(set(LANGUAGE_ALIASES.values()))}"
                ),
            )
        languages.append(key)

    responses: list[AlignResponse] = []
    for item, line_text, lang in zip(audios, texts, languages, strict=True):
        try:
            units = align_one(
                item.file.read(), line_text, lang, ja_granularity=ja_granularity
            )
        except HTTPException:
            raise
        except LanguageError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("对齐失败")
            status_code, code = classify_backend_error(exc)
            raise _AlignApiError(
                status_code, code, f"{type(exc).__name__}: {exc}"
            ) from exc
        responses.append(
            AlignResponse(
                words=[
                    AlignedWord(
                        text=chunk_text,
                        start_time=round(start / 1000.0, 4),
                        end_time=round(end / 1000.0, 4),
                    )
                    for chunk_text, start, end in units
                ]
            )
        )
    if not responses:
        raise HTTPException(status_code=500, detail="对齐器没有返回任何结果")
    return responses if is_batch else responses[0]


def _supported_languages() -> list[str]:
    return sorted(set(LANGUAGE_ALIASES.values()))


@app.get("/supported_languages")
async def supported_languages() -> list[str]:
    """本服务能处理的语言（短代码）。

    返回的是**短代码**，即 ``LANGUAGE_ALIASES`` 的值域。主程序侧的语言能力登记表
    与此处的漂移由 ``packages/karakara-core/tests/test_aligner_backends.py`` 机械检查。
    这个端点不碰推理，保持 ``async``，不会和 ``/v1/align`` 抢线程池。
    """
    return _supported_languages()


@app.get("/v1/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "capability": str(Capability.ALIGNER),
        "backend": "hfa",
        "pid": os.getpid(),
    }


@app.post("/v1/info")
async def info(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"JSON 不合法: {exc}") from exc
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    model_path = HUBERTFA_ROOT / "model.onnx"
    missing = [] if model_path.is_file() else ["model.onnx"]
    return {
        "protocol": PROTOCOL_VERSION,
        "capability": str(Capability.ALIGNER),
        "backend": "hfa",
        "model_available": not missing,
        "missing": missing,
        "languages": _supported_languages(),
        "granularities": list(JA_GRANULARITIES),
        "default_granularity": DEFAULT_JA_GRANULARITY,
    }


@app.post("/v1/shutdown")
async def shutdown(request: Request) -> dict[str, bool]:
    server = getattr(request.app.state, "node_server", None)
    if server is not None:
        server.should_exit = True
    return {"ok": True}


@app.delete("/v1/requests/{request_id}")
async def cancel_request(request_id: str) -> dict[str, Any]:
    del request_id
    return {"ok": True, "cancelled": True}
