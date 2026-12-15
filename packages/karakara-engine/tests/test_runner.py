"""runner 把 job 选项转成端点规格并从池里取租约。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest
from karakara_core.compute import EndpointSpec
from karakara_core.reports import RunReport
from karakara_core.service import AlignOptions, AlignResult
from karakara_core.utils.lrc import Lyrics
from karakara_engine.config import Settings
from karakara_engine.jobs import runner
from karakara_engine.jobs.models import AlignJobInput, Job
from karakara_engine.schemas import AlignOptionsModel


class _Lease:
    def __init__(self, capability: object) -> None:
        self.capability = capability


class _FakePool:
    def __init__(self) -> None:
        self.acquired: list[tuple[EndpointSpec, object]] = []

    @contextmanager
    def acquire(
        self, spec: EndpointSpec, *, wait_s: float | None = None, cancel: object = None
    ) -> Iterator[_Lease]:
        del wait_s
        self.acquired.append((spec, cancel))
        yield _Lease(f"cap-{spec.capability}")


class _FakeService:
    instances: ClassVar[list[_FakeService]] = []

    def __init__(self, *, aligner: object, separator: object) -> None:
        self.aligner = aligner
        self.separator = separator
        type(self).instances.append(self)

    def align(
        self,
        audio: str | Path,
        lyrics: Lyrics,
        *,
        options: AlignOptions | None = None,
        progress: object = None,
        cancel: object = None,
        vocals: str | Path | None = None,
    ) -> AlignResult:
        del audio, options, progress, cancel, vocals
        return AlignResult(lyrics=lyrics, report=RunReport(), duration_ms=1.0)


def _job(tmp_path: Path, options: AlignOptionsModel | None = None) -> Job:
    work_dir = tmp_path / "job"
    work_dir.mkdir(parents=True, exist_ok=True)
    audio = work_dir / "audio.wav"
    audio.write_bytes(b"audio")
    payload = AlignJobInput(
        audio_path=audio,
        lyrics=Lyrics.loads("[00:00.00]hello\n"),
        options=options or AlignOptionsModel(),
    )
    return Job(job_id="job-1", kind="align", payload=payload, work_dir=work_dir)


def test_build_job_specs_maps_options_and_settings() -> None:
    settings = Settings(
        aligner_url="http://127.0.0.1:9000",
        separator_cmd=("fake-worker", "--flag"),
        aligner_timeout_s=30.0,
        separator_timeout_s=60.0,
    )
    options = AlignOptionsModel(
        aligner_backend="hfa",
        separator_backend="demucs",
        separator_model="m1.onnx",
        separator_device="cpu",
    )

    aligner, separator = runner.build_job_specs(options, settings)

    assert aligner.capability == "aligner"
    assert aligner.backend == "hfa"
    assert aligner.url == "http://127.0.0.1:9000"
    assert aligner.request_timeout_s == 30.0
    assert separator.capability == "separator"
    assert separator.backend == "demucs"
    assert separator.model == "m1.onnx"
    assert separator.device == "cpu"
    assert separator.command == ("fake-worker", "--flag")
    assert separator.request_timeout_s == 60.0


def test_build_job_specs_uses_aligner_cmd_when_url_absent() -> None:
    settings = Settings(aligner_cmd=("fake-aligner", "--flag"))
    options = AlignOptionsModel(aligner_backend="hfa")

    aligner, _separator = runner.build_job_specs(options, settings)

    assert aligner.url is None
    assert aligner.command == ("fake-aligner", "--flag")


def test_build_job_specs_uses_explicit_aligner_url_and_timeout() -> None:
    settings = Settings(aligner_url="http://127.0.0.1:9000", aligner_timeout_s=30.0)
    options = AlignOptionsModel(
        aligner_url="http://127.0.0.1:9100",
        aligner_timeout=5.0,
    )

    aligner, _separator = runner.build_job_specs(options, settings)

    assert aligner.url == "http://127.0.0.1:9100"
    assert aligner.request_timeout_s == 5.0


def test_runner_acquires_aligner_then_separator_and_passes_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool = _FakePool()
    _FakeService.instances.clear()
    job = _job(tmp_path)
    monkeypatch.setattr(runner, "KaraokeService", _FakeService)
    monkeypatch.setattr(
        runner,
        "write_align_artifacts",
        lambda _result, _work_dir: ({}, "[00:00.000]hello\n", {"ok": True}),
    )

    runner_obj = runner.AlignJobRunner(
        pool=cast(Any, pool),
        settings=Settings(separator_cmd=("fake",)),
    )
    outcome = runner_obj.run(job, lambda _event: None)

    assert [spec.capability for spec, _cancel in pool.acquired] == [
        "aligner",
        "separator",
    ]
    assert all(cancel is job.cancel for _spec, cancel in pool.acquired)
    service = _FakeService.instances[0]
    assert service.aligner == "cap-aligner"
    assert service.separator == "cap-separator"
    assert outcome.result["job_id"] == "job-1"
    assert outcome.result["lrc"] == "[00:00.000]hello\n"


def test_runner_still_supports_injected_service_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[Path, Lyrics]] = []

    class FakeService:
        def align(
            self,
            audio: str | Path,
            lyrics: Lyrics,
            *,
            options: AlignOptions | None = None,
            progress: object = None,
            cancel: object = None,
            vocals: str | Path | None = None,
        ) -> AlignResult:
            del options, progress, cancel, vocals
            calls.append((Path(audio), lyrics))
            return AlignResult(lyrics=lyrics, report=RunReport(), duration_ms=2.0)

    closed: list[bool] = []

    def factory(_options: AlignOptionsModel) -> runner.ServiceHandle:
        return runner.ServiceHandle(
            service=FakeService(), close=lambda: closed.append(True)
        )

    monkeypatch.setattr(
        runner,
        "write_align_artifacts",
        lambda _result, _work_dir: ({}, "lrc", {}),
    )
    job = _job(tmp_path)
    runner_obj = runner.AlignJobRunner(service_factory=factory)

    outcome = runner_obj.run(job, lambda _event: None)

    assert len(calls) == 1
    assert closed == [True]
    assert outcome.result["duration_ms"] == 2.0


def test_runner_requires_pool_or_factory() -> None:
    with pytest.raises(ValueError, match="pool"):
        runner.AlignJobRunner()
