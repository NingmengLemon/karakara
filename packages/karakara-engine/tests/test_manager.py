from __future__ import annotations

import os
from pathlib import Path

import pytest
from karakara_core.utils.lrc import Lyrics
from karakara_engine.jobs.manager import JobManager, JobQueueFull
from karakara_engine.jobs.models import AlignJobInput, Job, JobOutcome
from karakara_engine.schemas import AlignOptionsModel


class _Runner:
    def run(self, job: Job, progress: object) -> JobOutcome:
        del job, progress
        return JobOutcome(result={}, artifacts={})


def _manager(tmp_path: Path) -> JobManager:
    return JobManager(runner=_Runner(), max_active_jobs=1, temp_dir=tmp_path)


def test_reservation_counts_until_released(tmp_path: Path) -> None:
    manager = _manager(tmp_path)

    reservation = manager.reserve_capacity()
    with pytest.raises(JobQueueFull):
        manager.reserve_capacity()

    reservation.release()
    manager.reserve_capacity().release()


def test_submit_consumes_a_reservation(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    reservation = manager.reserve_capacity()
    job_id, work_dir = manager.new_work_dir()
    payload = AlignJobInput(
        audio_path=tmp_path / "audio.wav",
        lyrics=Lyrics.loads("[00:00.000]hello"),
        options=AlignOptionsModel(),
    )

    manager.submit(
        job_id=job_id,
        work_dir=work_dir,
        payload=payload,
        reserved=True,
    )
    reservation.transfer()

    assert manager._in_flight == 0


def test_cleanup_orphans_removes_only_stale_job_directories(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    stale = tmp_path / ("a" * 32)
    fresh = tmp_path / ("b" * 32)
    unrelated = tmp_path / "stale-job"
    stale.mkdir()
    fresh.mkdir()
    unrelated.mkdir()
    os.utime(stale, (0, 0))
    os.utime(unrelated, (0, 0))

    removed = manager.cleanup_orphans(max_age_s=3600)

    assert removed == [stale]
    assert not stale.exists()
    assert fresh.exists()
    assert unrelated.exists()
