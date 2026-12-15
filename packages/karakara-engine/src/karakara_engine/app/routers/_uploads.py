"""路由层共享的上传落盘、文件名收敛与 job 容量预留辅助。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import Request, UploadFile

from karakara_engine.config import MAX_UPLOAD_BYTES
from karakara_engine.errors import ApiError
from karakara_engine.jobs.manager import (
    CapacityReservation,
    EngineShuttingDown,
    JobManager,
    JobQueueFull,
)
from karakara_engine.schemas import JobState

_UPLOAD_CHUNK_BYTES = 1024 * 1024
_MAX_UPLOAD_BYTES = MAX_UPLOAD_BYTES

_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_upload_filename(filename: str | None) -> str:
    """把客户端文件名收敛成一个安全的 basename。"""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = _UNSAFE_FILENAME.sub("_", name).strip(" .")
    if not name:
        return "audio.bin"
    suffix = Path(name).suffix[:16]
    stem = (name[: -len(suffix)] if suffix else name).strip(" .")[:80] or "audio"
    first_component = stem.split(".", 1)[0].strip(" ").upper()
    if first_component in _RESERVED_NAMES:
        stem = f"audio_{stem}"
    return f"{stem}{suffix}"


async def save_upload(
    audio: UploadFile,
    work_dir: Path,
    *,
    subdir: str = "audio",
    filename: str | None = None,
) -> Path:
    """把上传流式写到 job 临时目录，返回落盘路径。"""
    audio_dir = work_dir / subdir
    audio_dir.mkdir(parents=True, exist_ok=True)
    destination = audio_dir / (
        filename if filename is not None else safe_upload_filename(audio.filename)
    )
    total = 0
    with destination.open("wb") as sink:
        while chunk := await audio.read(_UPLOAD_CHUNK_BYTES):
            total += len(chunk)
            if total > _MAX_UPLOAD_BYTES:
                sink.close()
                destination.unlink(missing_ok=True)
                raise ApiError(
                    413,
                    "audio_too_large",
                    "audio 超过 engine 的上传上限",
                    detail=f"limit={_MAX_UPLOAD_BYTES} bytes",
                    remediation="压缩音频或拆分后再提交。",
                )
            sink.write(chunk)
    if destination.stat().st_size == 0:
        raise ApiError(
            422,
            "invalid_audio",
            "audio 是空文件",
            detail=str(destination.name),
            remediation="上传一个可读的音频文件（WAV/FLAC/MP3 等）。",
        )
    return destination


def acquire_reservation(request: Request, manager: JobManager) -> CapacityReservation:
    """复用中间件预留的容量，或向 manager 新申请一个配额。"""
    existing = request.scope.get("karakara.reservation")
    if isinstance(existing, CapacityReservation):
        return existing
    try:
        return manager.reserve_capacity()
    except EngineShuttingDown as exc:
        raise ApiError(
            503,
            "shutting_down",
            str(exc),
            remediation="稍后重新启动 engine，或把请求发到另一个 engine 实例。",
        ) from exc
    except JobQueueFull as exc:
        raise ApiError(
            429,
            "queue_full",
            str(exc),
            remediation="等正在运行的 job 结束或调大 KARAKARA_MAX_ACTIVE_JOBS。",
        ) from exc


def submit_reserved_job(
    manager: JobManager,
    *,
    job_id: str,
    work_dir: Path,
    payload: Any,
    kind: str = "align",
) -> JobState:
    """提交已预留容量的 job，把关闭/队满异常转为对应 HTTP 错误。"""
    try:
        return manager.submit(
            job_id=job_id,
            work_dir=work_dir,
            payload=payload,
            kind=kind,
            reserved=True,
        )
    except EngineShuttingDown as exc:
        raise ApiError(
            503,
            "shutting_down",
            str(exc),
            remediation="稍后重新启动 engine，或把请求发到另一个 engine 实例。",
        ) from exc
    except JobQueueFull as exc:
        raise ApiError(
            429,
            "queue_full",
            str(exc),
            remediation="等正在运行的 job 结束或调大 KARAKARA_MAX_ACTIVE_JOBS。",
        ) from exc
