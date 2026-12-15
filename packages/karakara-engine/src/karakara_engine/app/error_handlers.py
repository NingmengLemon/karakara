"""把 FastAPI/Starlette 的错误统一成 ``ErrorResponse`` 形状。

客户端不应该在 404 时拿到纯文本、在 422 时拿到另一种结构：所有非 2xx 都带
``code`` / ``message`` / ``detail`` / ``remediation``，客户端保留 ``detail`` 供诊断。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.status import HTTP_404_NOT_FOUND, HTTP_413_CONTENT_TOO_LARGE

from karakara_engine.errors import ApiError

logger = logging.getLogger(__name__)


def _error_response(
    status_code: int,
    *,
    code: str,
    message: str,
    retryable: bool = False,
    detail: str | None = None,
    remediation: str | None = None,
    report: dict[str, Any] | None = None,
) -> JSONResponse:
    content: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": retryable,
        "detail": detail,
        "remediation": remediation,
    }
    if report is not None:
        content["report"] = report
    return JSONResponse(status_code=status_code, content=content)


async def _api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ApiError):
        return _internal_error(request, exc)
    return _error_response(
        exc.status_code,
        code=exc.code,
        message=exc.message,
        retryable=exc.retryable,
        detail=exc.detail,
        remediation=exc.remediation,
        report=exc.report,
    )


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        return _internal_error(request, exc)
    return _error_response(
        422,
        code="invalid_request",
        message="请求参数不合法",
        detail=json.dumps(exc.errors(), ensure_ascii=False, default=str),
        remediation=(
            "检查 multipart 字段 audio（文件）、lyrics（LRC 文本）与 options（JSON 字符串）；"
            "字段路径见 detail。"
        ),
    )


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        return _internal_error(request, exc)
    if exc.status_code == HTTP_413_CONTENT_TOO_LARGE:
        return _error_response(
            HTTP_413_CONTENT_TOO_LARGE,
            code="payload_too_large",
            message="请求体超过 engine 的大小上限",
            detail=None,
            remediation="缩小音频/歌词文件，或调大上传上限后再提交。",
        )
    code = "not_found" if exc.status_code == HTTP_404_NOT_FOUND else "http_error"
    message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return _error_response(exc.status_code, code=code, message=message)


def _internal_error(request: Request, exc: BaseException) -> JSONResponse:
    logger.error(
        "unhandled error on %s %s: %s: %s",
        request.method,
        request.url.path,
        type(exc).__name__,
        exc,
        exc_info=exc,
    )
    return _error_response(
        500,
        code="internal_error",
        message="engine 内部错误",
        retryable=True,
        detail=type(exc).__name__,
        remediation="查看 engine 的日志；这是未预期的内部错误。",
    )


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return _internal_error(request, exc)


def install_error_handlers(app: FastAPI) -> None:
    """注册全部错误处理器。"""
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
