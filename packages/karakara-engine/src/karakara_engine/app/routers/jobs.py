"""job 查询、SSE 进度、取消、结果与 artifact 下载。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import FileResponse, StreamingResponse

from karakara_engine.app.dependencies import get_job_manager
from karakara_engine.errors import ApiError
from karakara_engine.jobs.artifacts import ARTIFACT_MEDIA_TYPES
from karakara_engine.jobs.manager import JobManager
from karakara_engine.jobs.models import TERMINAL_STATUSES
from karakara_engine.schemas import (
    AlignResultResponse,
    JobState,
    SeparateResultResponse,
)

router = APIRouter(tags=["jobs"])

#: SSE 轮询 job 状态的间隔（秒）。job 在后台线程里跑，这里只读快照。
_SSE_POLL_INTERVAL_S = 0.05


def _require_job(manager: JobManager, job_id: str) -> JobState:
    """取 job 状态；未知或过期时抛 404。"""
    state = manager.get(job_id)
    if state is None:
        raise ApiError(
            404,
            "job_not_found",
            f"job 不存在或已过期: {job_id}",
            detail="engine 重启或 TTL 过期后旧 job 会丢",
            remediation="重新提交 job；短 TTL 是 engine 无状态设计的一部分。",
        )
    return state


@router.get("/jobs/{job_id}", response_model=JobState)
def get_job(
    job_id: str,
    manager: Annotated[JobManager, Depends(get_job_manager)],
) -> JobState:
    """job 状态、阶段、进度与错误。"""
    return _require_job(manager, job_id)


@router.get("/jobs/{job_id}/events")
async def get_job_events(
    job_id: str,
    request: Request,
    manager: Annotated[JobManager, Depends(get_job_manager)],
) -> StreamingResponse:
    """SSE 进度：先发当前快照，再在变化时发新快照，终态后关闭。

    客户端断开只结束这条流，不影响后台 job；重连会重新拿到当前快照。
    """
    _require_job(manager, job_id)
    return StreamingResponse(
        _event_stream(manager, job_id, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _event_stream(
    manager: JobManager,
    job_id: str,
    request: Request,
) -> AsyncIterator[str]:
    last_revision = -1
    while True:
        snapshot = manager.get_with_revision(job_id)
        if snapshot is None:
            return
        state, revision = snapshot
        if revision != last_revision:
            last_revision = revision
            yield f"data: {state.model_dump_json()}\n\n"
        if state.status in TERMINAL_STATUSES:
            return
        if await request.is_disconnected():
            return
        await asyncio.sleep(_SSE_POLL_INTERVAL_S)


@router.post(
    "/jobs/{job_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobState,
)
def cancel_job(
    job_id: str,
    manager: Annotated[JobManager, Depends(get_job_manager)],
) -> JobState:
    """请求取消；queued 立即转 cancelled，running 由 core 在阶段/行之间观察 token。"""
    state = manager.cancel(job_id)
    if state is None:
        raise ApiError(
            404,
            "job_not_found",
            f"job 不存在或已过期: {job_id}",
            remediation="重新提交 job。",
        )
    return state


@router.get(
    "/jobs/{job_id}/result",
    response_model=AlignResultResponse | SeparateResultResponse,
)
def get_job_result(
    job_id: str,
    manager: Annotated[JobManager, Depends(get_job_manager)],
) -> AlignResultResponse | SeparateResultResponse:
    """成功 job 的 LRC 文本、report 与时长；未完成 409，失败/取消 422。"""
    state = _require_job(manager, job_id)
    if state.status == "queued" or state.status == "running":
        raise ApiError(
            409,
            "job_not_finished",
            f"job 尚未完成（当前 {state.status}）",
            detail=f"job_id={job_id}",
            remediation="轮询 /v1/jobs/{job_id} 或订阅 events，完成后再取结果。",
        )
    if state.status == "cancelled":
        raise ApiError(
            422,
            "job_cancelled",
            "job 已被取消",
            detail=None if state.error is None else state.error.message,
            remediation="需要结果请重新提交 job。",
        )
    if state.status == "failed":
        failure = state.error
        raise ApiError(
            422,
            failure.code if failure is not None else "internal_error",
            failure.message if failure is not None else "job 失败",
            detail=None if failure is None else failure.detail,
            remediation=None if failure is None else failure.remediation,
            report=None if failure is None else failure.report,
        )
    payload = manager.result(job_id)
    if payload is None:
        raise ApiError(
            500,
            "internal_error",
            "job 标记成功但结果不存在",
            detail=f"job_id={job_id}",
            remediation="查看 engine 日志；这不该发生。",
        )
    if state.kind == "separate":
        return SeparateResultResponse.model_validate(payload)
    return AlignResultResponse.model_validate(payload)


@router.get("/jobs/{job_id}/artifacts/{name}")
def get_job_artifact(
    job_id: str,
    name: str,
    manager: Annotated[JobManager, Depends(get_job_manager)],
) -> FileResponse:
    """下载 ``lyrics.lrc`` / ``report.json``。"""
    _require_job(manager, job_id)
    path = manager.artifact(job_id, name)
    if path is None:
        raise ApiError(
            404,
            "artifact_not_found",
            f"artifact 不存在: {name}",
            detail="可用产物见 job 的 result（align: lyrics.lrc/report.json；separate: 各个音轨文件）",
            remediation="先 GET /v1/jobs/{job_id}/result 确认 job 已成功。",
        )
    return FileResponse(
        path,
        media_type=ARTIFACT_MEDIA_TYPES.get(name, "application/octet-stream"),
        filename=name,
    )
