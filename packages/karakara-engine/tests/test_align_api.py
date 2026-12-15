"""align job 的端到端形状：202、状态机、结果、artifact、SSE、取消与错误映射。"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Timer

import pytest
from engine_support import (
    AUDIO_BYTES,
    ApiHelper,
    FakeBehavior,
    FakeServiceFactory,
    create_api,
)
from fastapi.testclient import TestClient
from karakara_core.errors import InvalidOptions, NoWordTimingError
from karakara_core.reports import ProgressEvent, RunReport
from karakara_engine.app.application import create_app
from karakara_engine.app.routers.align import safe_upload_filename

#: job 状态的固定字段集合。
JOB_KEYS = {
    "job_id",
    "kind",
    "status",
    "stage",
    "progress",
    "message",
    "created_at",
    "finished_at",
    "error",
}


class WorkerUnavailable(Exception):
    """core 还没有这个具体类型；按类名映射的兼容路径用它验证。"""


def test_align_returns_202_and_succeeds(api: ApiHelper) -> None:
    job = api.submit()

    assert set(job) == JOB_KEYS
    assert job["kind"] == "align"
    assert job["status"] == "queued"
    assert job["created_at"].endswith("Z")
    assert job["finished_at"] is None
    assert job["error"] is None

    finished = api.wait(job["job_id"])
    assert finished["status"] == "succeeded"
    assert finished["stage"] == "done"
    assert finished["finished_at"].endswith("Z")
    assert api.factory.services[0].calls[0].audio.read_bytes() == AUDIO_BYTES

    response = api.client.get(f"/v1/jobs/{job['job_id']}/result")
    assert response.status_code == 200
    body = response.json()
    assert body["job_id"] == job["job_id"]
    assert body["status"] == "succeeded"
    assert "[00:01.000]hello" in body["lrc"]
    assert "[00:03.000]world" in body["lrc"]
    assert body["report"]["language"] == "ja"
    assert body["report"]["counts"]["total_lines"] == 2
    assert body["report"]["lines"][0]["status"] == "aligned"
    assert body["duration_ms"] == 1234.5


def test_running_job_reports_progress(api: ApiHelper) -> None:
    release = Event()
    behavior = FakeBehavior(
        progress_events=[
            ProgressEvent(
                "aligning",
                1,
                2,
                "aligned line 0",
                line_index=0,
                line_text="hello",
            )
        ],
        release=release,
    )
    job = api.submit(behavior=behavior)
    running = api.wait_status(job["job_id"], "running")

    assert running["stage"] in {"starting", "aligning"}
    release.set()
    assert api.wait(job["job_id"])["status"] == "succeeded"


def test_result_is_409_until_the_job_finishes(api: ApiHelper) -> None:
    release = Event()
    job = api.submit(behavior=FakeBehavior(release=release))
    api.wait_status(job["job_id"], "running")

    response = api.client.get(f"/v1/jobs/{job['job_id']}/result")
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "job_not_finished"
    for key in ("code", "message", "detail", "remediation"):
        assert key in body

    release.set()
    assert api.wait(job["job_id"])["status"] == "succeeded"


@pytest.mark.parametrize(
    "options",
    [
        "{",
        '["not-an-object"]',
        '{"nope": 1}',
        '{"aligner_backend": "nope"}',
        '{"separator_backend": "nope"}',
        '{"aligner_backend": "hfa", "language": "ko"}',
        '{"separator_model": "hf://attacker/evil"}',
        '{"separator_model": "../evil.ckpt"}',
        '{"aligner_url": "http://169.254.169.254/"}',
        '{"aligner_url": "ftp://127.0.0.1:8788"}',
        '{"aligner_url": "http://user:pass@127.0.0.1:8788"}',
        '{"aligner_url": "not-a-url"}',
        '{"aligner_backend": "hfa", "ja_granularity": "syllable"}',
        '{"min_vocal_activity": -1}',
        '{"only_lines": []}',
        '{"only_lines": [-1]}',
    ],
)
def test_invalid_options_are_rejected_before_a_job_is_created(
    api: ApiHelper,
    options: str,
) -> None:
    response = api.post(options=options)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_options"
    for key in ("code", "message", "detail", "remediation"):
        assert key in body
    assert api.factory.services == []


def test_options_are_mapped_to_core(api: ApiHelper) -> None:
    job = api.submit(
        options={
            "aligner_backend": "hfa",
            "aligner_url": "http://127.0.0.1:9999",
            "aligner_timeout": 30.0,
            "separator_backend": "demucs",
            "separator_model": "UVR_Demucs_Model_1",
            "separator_device": "cpu",
            "language": "ja",
            "target_lang": "ja",
            "only_lines": [1, 3],
            "ja_granularity": "word",
            "offset_ms": 120.5,
            "estimate_offset": True,
            "min_vocal_activity": 0.02,
            "existing_byword_policy": "preserve",
            "refine_collapsed_words": True,
            "trim_line_tail": {"margin_ms": 500},
        }
    )
    assert api.wait(job["job_id"])["status"] == "succeeded"

    call_options = api.factory.services[0].calls[0].options
    assert call_options is not None
    assert call_options.aligner_language == "ja"
    assert call_options.target_lang == "ja"
    assert call_options.only_lines == (1, 3)
    assert call_options.ja_granularity == "word"
    assert call_options.offset_ms == 120.5
    assert call_options.estimate_offset is True
    assert call_options.min_vocal_activity == 0.02
    assert call_options.existing_byword_policy == "preserve"
    assert call_options.refine_collapsed_words is True
    assert call_options.trim_line_tail is not None
    assert call_options.trim_line_tail.margin_ms == 500
    assert call_options.metadata_filter is None
    assert call_options.separate_work_dir == (
        api.settings.resolved_temp_dir() / job["job_id"] / "separate"
    )
    assert api.factory.options[0].aligner_url == "http://127.0.0.1:9999"


def test_upload_filename_is_sanitized(api: ApiHelper) -> None:
    job = api.submit(filename="../evil.wav")
    assert api.wait(job["job_id"])["status"] == "succeeded"

    audio = api.factory.services[0].calls[0].audio
    assert audio.name == "evil.wav"
    assert audio.parent.name == "audio"
    assert audio.parent.parent.name == job["job_id"]
    assert audio.read_bytes() == AUDIO_BYTES


def test_artifacts_are_written_and_downloadable(api: ApiHelper) -> None:
    job = api.submit()
    assert api.wait(job["job_id"])["status"] == "succeeded"
    job_id = job["job_id"]

    lrc = api.client.get(f"/v1/jobs/{job_id}/artifacts/lyrics.lrc")
    assert lrc.status_code == 200
    assert "[00:01.000]hello" in lrc.text

    report = api.client.get(f"/v1/jobs/{job_id}/artifacts/report.json")
    assert report.status_code == 200
    report_body = json.loads(report.text)
    assert report_body["counts"]["total_lines"] == 2

    missing = api.client.get(f"/v1/jobs/{job_id}/artifacts/nope.json")
    assert missing.status_code == 404
    assert missing.json()["code"] == "artifact_not_found"


def test_no_word_timing_maps_to_failed_job(api: ApiHelper) -> None:
    failure_report = RunReport(error="no word timing")
    behavior = FakeBehavior(
        error=NoWordTimingError("no word timing", report=failure_report)
    )
    job = api.submit(behavior=behavior)

    state = api.wait(job["job_id"])
    assert state["status"] == "failed"
    assert state["error"]["code"] == "no_word_timing"
    assert state["error"]["message"] == "no word timing"
    assert state["error"]["report"]["error"] == "no word timing"

    response = api.client.get(f"/v1/jobs/{job['job_id']}/result")
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "no_word_timing"
    assert body["message"] == "no word timing"
    assert body["report"]["error"] == "no word timing"
    for key in ("code", "message", "detail", "remediation"):
        assert key in body


def test_service_invalid_options_maps_to_failed_job(api: ApiHelper) -> None:
    job = api.submit(behavior=FakeBehavior(error=InvalidOptions("bad threshold")))

    state = api.wait(job["job_id"])
    assert state["status"] == "failed"
    assert state["error"]["code"] == "invalid_options"
    assert "bad threshold" in state["error"]["message"]


def test_internal_error_hides_the_message(api: ApiHelper) -> None:
    job = api.submit(behavior=FakeBehavior(error=RuntimeError("boom")))

    state = api.wait(job["job_id"])
    assert state["status"] == "failed"
    assert state["error"]["code"] == "internal_error"
    assert state["error"]["message"] == "engine job failed due to an internal error"
    assert state["error"]["detail"] == "RuntimeError"


def test_worker_unavailable_is_mapped_by_class_name(api: ApiHelper) -> None:
    job = api.submit(behavior=FakeBehavior(error=WorkerUnavailable("no worker")))

    state = api.wait(job["job_id"])
    assert state["status"] == "failed"
    assert state["error"]["code"] == "worker_unavailable"
    assert "no worker" in state["error"]["message"]


def test_cancel_running_job(api: ApiHelper) -> None:
    job = api.submit(behavior=FakeBehavior(wait_for_cancel=True))
    api.wait_status(job["job_id"], "running")

    response = api.client.post(f"/v1/jobs/{job['job_id']}/cancel")
    assert response.status_code == 202
    assert response.json()["status"] in {"running", "cancelled"}

    state = api.wait(job["job_id"], statuses={"cancelled"})
    assert state["error"]["code"] == "cancelled"

    result = api.client.get(f"/v1/jobs/{job['job_id']}/result")
    assert result.status_code == 422
    assert result.json()["code"] == "job_cancelled"


def test_cancel_queued_job(api: ApiHelper) -> None:
    release = Event()
    first = api.submit(behavior=FakeBehavior(release=release))
    api.wait_status(first["job_id"], "running")
    second = api.submit()
    api.wait_status(second["job_id"], "queued")

    response = api.client.post(f"/v1/jobs/{second['job_id']}/cancel")
    assert response.status_code == 202
    assert response.json()["status"] == "cancelled"

    release.set()
    assert api.wait(first["job_id"])["status"] == "succeeded"
    assert api.client.get(f"/v1/jobs/{second['job_id']}").json()["status"] == (
        "cancelled"
    )


def test_queue_limit_returns_429(
    make_api: Callable[..., AbstractContextManager[ApiHelper]],
) -> None:
    with make_api(max_active_jobs=2) as api:
        release = Event()
        first = api.submit(behavior=FakeBehavior(release=release))
        api.wait_status(first["job_id"], "running")
        second = api.submit()
        api.wait_status(second["job_id"], "queued")

        response = api.post()
        assert response.status_code == 429
        body = response.json()
        assert body["code"] == "queue_full"
        for key in ("code", "message", "detail", "remediation"):
            assert key in body

        release.set()
        assert api.wait(first["job_id"])["status"] == "succeeded"
        assert api.wait(second["job_id"])["status"] == "succeeded"


def test_sse_streams_snapshot_then_terminal(api: ApiHelper) -> None:
    release = Event()
    behavior = FakeBehavior(
        progress_events=[
            ProgressEvent(
                "aligning",
                1,
                2,
                "aligned line 0",
                line_index=0,
                line_text="hello",
            )
        ],
        release=release,
    )
    job = api.submit(behavior=behavior)
    api.wait_status(job["job_id"], "running")
    Timer(0.2, release.set).start()

    with api.client.stream(
        "GET",
        f"/v1/jobs/{job['job_id']}/events",
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]

    assert events, "SSE 至少应该先发当前快照"
    assert events[0]["job_id"] == job["job_id"]
    assert events[-1]["status"] == "succeeded"
    assert any(event["progress"] == {"current": 1, "total": 2} for event in events)


def test_expired_jobs_are_removed(api: ApiHelper) -> None:
    job = api.submit()
    assert api.wait(job["job_id"])["status"] == "succeeded"

    removed = api.manager.cleanup_expired(now=datetime.now(UTC) + timedelta(days=1))
    assert job["job_id"] in removed

    response = api.client.get(f"/v1/jobs/{job['job_id']}")
    assert response.status_code == 404
    assert response.json()["code"] == "job_not_found"


def test_upload_filename_rejects_windows_device_names() -> None:
    assert safe_upload_filename("CON.wav") == "audio_CON.wav"
    assert safe_upload_filename("CON..wav") == "audio_CON.wav"
    assert safe_upload_filename("CON .wav") == "audio_CON.wav"
    assert safe_upload_filename("CON.audio.wav") == "audio_CON.audio.wav"
    assert safe_upload_filename("AUX.tar.gz") == "audio_AUX.tar.gz"
    assert safe_upload_filename("COM1.x.wav") == "audio_COM1.x.wav"
    assert safe_upload_filename("nul") == "audio_nul"
    assert safe_upload_filename("../evil.wav") == "evil.wav"
    assert safe_upload_filename("input.lrc") == "input.lrc"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/jobs/unknown"),
        ("GET", "/v1/jobs/unknown/events"),
        ("GET", "/v1/jobs/unknown/result"),
        ("GET", "/v1/jobs/unknown/artifacts/lyrics.lrc"),
        ("POST", "/v1/jobs/unknown/cancel"),
    ],
)
def test_unknown_job_returns_404(
    api: ApiHelper,
    method: str,
    path: str,
) -> None:
    response = api.client.request(method, path)

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "job_not_found"
    for key in ("code", "message", "detail", "remediation"):
        assert key in body


def test_lyrics_must_not_be_empty(api: ApiHelper) -> None:
    response = api.post(lyrics="   ")

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_lyrics"


def test_empty_audio_is_rejected(api: ApiHelper) -> None:
    response = api.post(audio=b"")

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_audio"


def test_queue_full_is_rejected_before_the_body(tmp_path: Path) -> None:
    factory = FakeServiceFactory()
    client, api = create_api(tmp_path, factory, max_active_jobs=1)
    with client:
        reservation = api.manager.reserve_capacity()
        try:
            response = api.post()
        finally:
            reservation.release()

    assert response.status_code == 429
    assert response.json()["code"] == "queue_full"


def test_request_body_limit_is_enforced_before_form_parsing() -> None:
    """请求体上限必须早于 multipart 解析生效，避免先落盘再 413。"""
    app = create_app(max_body_size=1024)

    with TestClient(app) as client:
        response = client.post("/v1/align", content=b"x" * 2048)

    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
    assert app.state.job_manager._in_flight == 0
