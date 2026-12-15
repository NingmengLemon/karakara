"""``POST /v1/align``：接收 multipart、预检选项、登记 job 后立即返回 202。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from karakara_core.utils.lrc import Lyrics, load_lyrics

from karakara_engine.app.dependencies import get_job_manager, get_settings
from karakara_engine.config import MAX_UPLOAD_BYTES, Settings
from karakara_engine.errors import ApiError
from karakara_engine.jobs.manager import (
    CapacityReservation,
    EngineShuttingDown,
    JobManager,
    JobQueueFull,
)
from karakara_engine.jobs.models import AlignJobInput
from karakara_engine.options import (
    parse_align_options,
    validate_align_options,
    validate_aligner_url,
)
from karakara_engine.schemas import JobState

router = APIRouter(tags=["align"])

#: 上传分块大小：不把整首音频读进内存。
_UPLOAD_CHUNK_BYTES = 1024 * 1024
#: 单个音频的上限；超过时返回 413，避免磁盘被一个请求打满。请求体总上限在
#: :mod:`karakara_engine.app.application` 里更早生效，覆盖 multipart 开销。
_MAX_UPLOAD_BYTES = MAX_UPLOAD_BYTES

#: 文件名里不允许出现的字符（Windows 的保留字符 + 控制字符）。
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
    """把客户端文件名收敛成一个安全的 basename。

    只保留路径最后一段、替换保留字符、拒绝 Windows 设备名、限制长度；空名退回
    ``audio.bin``。扩展名保留，方便下游按容器识别。目录穿越在这里不会发生：目标
    目录由 engine 决定。
    """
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


async def _save_upload(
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


def _parse_lyrics(lyrics: str, work_dir: Path) -> Lyrics:
    """把 LRC 文本落盘并交给 core 的解析器；失败时抛 422。"""
    if not lyrics.strip():
        raise ApiError(
            422,
            "invalid_lyrics",
            "lyrics 为空",
            remediation="传完整的行级 LRC 文本。",
        )
    lyrics_path = work_dir / "input.lrc"
    lyrics_path.write_text(lyrics, encoding="utf-8")
    try:
        return load_lyrics(lyrics_path)
    except Exception as exc:
        raise ApiError(
            422,
            "invalid_lyrics",
            "lyrics 不是可解析的 LRC 文本",
            detail=f"{type(exc).__name__}: {exc}",
            remediation="检查 LRC 的行标签与编码，确保是 UTF-8 文本。",
        ) from exc


@router.post(
    "/align",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobState,
)
async def submit_align(
    lyrics: Annotated[str, Form(description="完整行级 LRC 文本")],
    manager: Annotated[JobManager, Depends(get_job_manager)],
    settings: Annotated[Settings, Depends(get_settings)],
    request: Request,
    audio: Annotated[UploadFile | None, File(description="源音频文件")] = None,
    vocals: Annotated[
        UploadFile | None, File(description="已分离的人声轨；给出时跳过分离")
    ] = None,
    options: Annotated[str, Form(description="AlignOptionsModel 的 JSON")] = "{}",
) -> JobState:
    """提交一次对齐 job；返回 202 与 queued 状态，不阻塞到完成。"""
    options_model = parse_align_options(options)
    validate_align_options(options_model)
    validate_aligner_url(options_model.aligner_url, settings)

    existing = request.scope.get("karakara.reservation")
    if isinstance(existing, CapacityReservation):
        reservation = existing
    else:
        try:
            reservation = manager.reserve_capacity()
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

    try:
        job_id, work_dir = manager.new_work_dir()
    except Exception:
        reservation.release()
        raise
    submitted = False
    try:
        if audio is None and vocals is None:
            raise ApiError(
                422,
                "invalid_audio",
                "audio 与 vocals 至少要传一个",
                remediation="传音频文件 audio，或已分离的 vocals。",
            )
        audio_path = await _save_upload(audio, work_dir) if audio is not None else None
        vocals_path = (
            None
            if vocals is None
            else await _save_upload(
                vocals, work_dir, subdir="vocals", filename="vocals.wav"
            )
        )
        if audio_path is None:
            assert vocals_path is not None
            audio_path = vocals_path
        parsed_lyrics = _parse_lyrics(lyrics, work_dir)
        payload = AlignJobInput(
            audio_path=audio_path,
            lyrics=parsed_lyrics,
            options=options_model,
            vocals_path=vocals_path,
        )
        try:
            state = manager.submit(
                job_id=job_id,
                work_dir=work_dir,
                payload=payload,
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
        submitted = True
        return state
    finally:
        if submitted:
            reservation.transfer()
        else:
            reservation.release()
            manager.discard_work_dir(work_dir)
