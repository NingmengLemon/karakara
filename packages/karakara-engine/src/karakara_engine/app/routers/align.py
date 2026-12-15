"""``POST /v1/align``：接收 multipart、预检选项、登记 job 后立即返回 202。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from karakara_core.utils.lrc import Lyrics, load_lyrics

from karakara_engine.app.dependencies import get_job_manager
from karakara_engine.app.routers._uploads import (
    acquire_reservation,
    safe_upload_filename,
    save_upload,
    submit_reserved_job,
)
from karakara_engine.errors import ApiError
from karakara_engine.jobs.manager import JobManager
from karakara_engine.jobs.models import AlignJobInput
from karakara_engine.options import (
    parse_align_options,
    validate_align_options,
)
from karakara_engine.schemas import JobState

__all__ = ["router", "safe_upload_filename"]

router = APIRouter(tags=["align"])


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
    reservation = acquire_reservation(request, manager)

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
        audio_path = await save_upload(audio, work_dir) if audio is not None else None
        vocals_path = (
            None
            if vocals is None
            else await save_upload(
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
        state = submit_reserved_job(
            manager,
            job_id=job_id,
            work_dir=work_dir,
            payload=payload,
            kind="align",
        )
        submitted = True
        return state
    finally:
        if submitted:
            reservation.transfer()
        else:
            reservation.release()
            manager.discard_work_dir(work_dir)
