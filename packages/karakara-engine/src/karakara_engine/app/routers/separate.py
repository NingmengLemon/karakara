"""``POST /v1/separate``：上传音频、登记 separate job 并立即返回 202。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status

from karakara_engine.app.dependencies import get_job_manager
from karakara_engine.app.routers._uploads import (
    acquire_reservation,
    save_upload,
    submit_reserved_job,
)
from karakara_engine.jobs.manager import JobManager
from karakara_engine.jobs.models import SeparateJobInput
from karakara_engine.options import parse_separate_options, validate_separate_options
from karakara_engine.schemas import JobState

router = APIRouter(tags=["separate"])


@router.post(
    "/separate",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobState,
)
async def submit_separate(
    audio: Annotated[UploadFile, File(description="源音频文件")],
    manager: Annotated[JobManager, Depends(get_job_manager)],
    request: Request,
    options: Annotated[str, Form(description="SeparateOptionsModel 的 JSON")] = "{}",
) -> JobState:
    """提交一次人声/伴奏分离 job。"""
    options_model = parse_separate_options(options)
    validate_separate_options(options_model)
    reservation = acquire_reservation(request, manager)

    try:
        job_id, work_dir = manager.new_work_dir()
    except Exception:
        reservation.release()
        raise
    submitted = False
    try:
        audio_path = await save_upload(audio, work_dir)
        payload = SeparateJobInput(audio_path=audio_path, options=options_model)
        state = submit_reserved_job(
            manager,
            job_id=job_id,
            work_dir=work_dir,
            payload=payload,
            kind="separate",
        )
        submitted = True
        return state
    finally:
        if submitted:
            reservation.transfer()
        else:
            reservation.release()
            manager.discard_work_dir(work_dir)
