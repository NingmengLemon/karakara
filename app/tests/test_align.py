from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import karakara_app.align_worker as align_worker
from karakara_app.align_dialog import AlignDialog, AlignSettings
from karakara_app.align_worker import AlignFailure
from karakara_app.engine_client import align_result_from_payload
from karakara_app.lrc import lines_from_lyrics
from karakara_app.model import (
    History,
    LyricLine,
    Project,
    ReplaceLinesCommand,
    new_id,
)
from karakara_app.report_dialog import ReportDialog
from karakara_core.errors import NoWordTimingError
from karakara_core.reports import LineReport, ProgressEvent, RunCounts, RunReport
from karakara_core.service import AlignResult
from lemony_lrc_parser import BasicLyricLine, Lyrics, LyricToken
from lemony_lrc_parser import LyricLine as LrcLine


def _core_lyrics() -> Lyrics:
    lyrics = Lyrics()
    content = BasicLyricLine(
        [LyricToken("hello", 1_000, 2_000), LyricToken("world", 2_000, 3_000)]
    )
    reference = BasicLyricLine([LyricToken("你好", None, None)])
    lyrics.add_line(
        LrcLine(
            start=1_000,
            end=None,
            content=content,
            reference_lines=[reference],
        )
    )
    return lyrics


def test_lines_from_lyrics_preserves_ids_and_locked_lines() -> None:
    existing = LyricLine(
        id="keep-me",
        text="old",
        start_ms=900,
        end_ms=4_000,
        end_explicit=False,
    )
    mapped = lines_from_lyrics(_core_lyrics(), [existing])
    assert len(mapped) == 1
    line = mapped[0]
    assert line.id == "keep-me"
    assert [word.text for word in line.words] == ["hello", "world"]
    assert line.references == ["你好"]
    assert not line.end_explicit

    locked = LyricLine(
        id="locked",
        text="manual",
        start_ms=900,
        end_ms=4_000,
        end_explicit=False,
        locked=True,
    )
    mapped_locked = lines_from_lyrics(_core_lyrics(), [locked])
    assert mapped_locked[0].text == "manual"
    assert mapped_locked[0].id == "locked"


def test_replace_lines_command_undo() -> None:
    project = Project.empty()
    track = project.ensure_lyric_track()
    old = LyricLine(new_id("line"), "old", 0, 1_000)
    new = LyricLine(new_id("line"), "new", 0, 2_000)
    track.lines = [old]
    history = History()
    command = ReplaceLinesCommand(track.id, list(track.lines), [new])
    assert history.execute(command, project)
    assert project.lyric_tracks[0].lines[0].text == "new"
    history.undo(project)
    assert project.lyric_tracks[0].lines[0].text == "old"


class _FakeAligner:
    def close(self) -> None:
        pass


class _FakeSeparator:
    def close(self) -> None:
        pass


class _FakeService:
    def __init__(self, *, aligner, separator) -> None:  # noqa: ANN001
        del aligner, separator

    def align(
        self,
        audio: object,
        lyrics: Lyrics,
        *,
        options: object,
        progress: Callable[[ProgressEvent], None],
        cancel: object,
    ) -> AlignResult:
        del audio, options, cancel
        progress(ProgressEvent("aligning", 1, 1, "done", 0, "hello"))
        report = RunReport(
            counts=RunCounts(total_lines=1, alignable=1, attempted=1, aligned=1),
            lines=(
                LineReport(
                    index=0,
                    text="hello",
                    status="aligned",
                    start_ms=1_000,
                    end_ms=2_000,
                    units=1,
                ),
            ),
        )
        return AlignResult(lyrics=lyrics, report=report)


class _FakeEngineClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def start_align(self, audio, lyrics, options) -> dict[str, object]:  # noqa: ANN001
        del audio, lyrics, options
        return {"job_id": "job-1"}

    def job(self, job_id: str) -> dict:
        del job_id
        return {
            "status": "succeeded",
            "stage": "done",
            "progress": {"current": 1, "total": 1},
        }

    def result(self, job_id: str) -> dict:
        del job_id
        return {
            "lrc": "[00:01.000]hello\n",
            "report": {
                "counts": {
                    "total_lines": 1,
                    "alignable": 1,
                    "attempted": 1,
                    "aligned": 1,
                },
                "lines": [
                    {
                        "index": 0,
                        "text": "hello",
                        "status": "aligned",
                        "start_ms": 1000,
                        "end_ms": 2000,
                        "units": 1,
                    }
                ],
            },
            "duration_ms": 2000,
        }

    def cancel(self, job_id: str) -> None:
        del job_id

    def close(self) -> None:
        pass


def test_align_worker_engine_result(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(align_worker, "EngineClient", _FakeEngineClient)
    results: list[AlignResult] = []
    progress: list[ProgressEvent] = []
    worker = align_worker.AlignWorker(
        Path("unused.flac"),
        _core_lyrics(),
        AlignSettings(engine_url="http://127.0.0.1:8790"),
    )
    worker.finished.connect(results.append)
    worker.progress.connect(progress.append)
    worker.run()
    assert len(results) == 1
    assert results[0].report.counts.aligned == 1
    assert progress


def test_engine_payload_parses_into_align_result() -> None:
    result = align_result_from_payload(
        {
            "lrc": "[00:01.000]hello\n",
            "report": {
                "counts": {
                    "total_lines": 1,
                    "alignable": 1,
                    "attempted": 1,
                    "aligned": 1,
                },
                "lines": [
                    {
                        "index": 0,
                        "text": "hello",
                        "status": "aligned",
                        "start_ms": 1000,
                        "end_ms": 2000,
                        "units": 1,
                    }
                ],
            },
            "duration_ms": 2000,
        }
    )
    assert len(result.lyrics) == 1
    assert result.report.counts.aligned == 1


def test_align_worker_keeps_no_word_timing_report(monkeypatch) -> None:  # noqa: ANN001
    report = RunReport(
        counts=RunCounts(total_lines=1, alignable=1, attempted=1, failed=1)
    )

    def fail(self: object, *args: object, **kwargs: object) -> None:
        del self, args, kwargs
        raise NoWordTimingError("no words", report=report)

    monkeypatch.setattr(_FakeService, "align", fail)
    monkeypatch.setattr(align_worker, "HttpAligner", lambda **kwargs: _FakeAligner())
    monkeypatch.setattr(
        align_worker, "build_separator", lambda *args, **kwargs: _FakeSeparator()
    )
    monkeypatch.setattr(align_worker, "KaraokeService", _FakeService)
    failures: list[AlignFailure] = []
    worker = align_worker.AlignWorker(
        Path("unused.flac"), _core_lyrics(), AlignSettings()
    )
    worker.failed.connect(failures.append)

    worker.run()

    assert len(failures) == 1
    assert failures[0].report is report


def test_align_worker_emits_result(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(align_worker, "HttpAligner", lambda **kwargs: _FakeAligner())
    monkeypatch.setattr(
        align_worker, "build_separator", lambda *args, **kwargs: _FakeSeparator()
    )
    monkeypatch.setattr(align_worker, "KaraokeService", _FakeService)
    results: list[AlignResult] = []
    failures: list[str] = []
    worker = align_worker.AlignWorker(
        Path("unused.flac"), _core_lyrics(), AlignSettings()
    )
    worker.finished.connect(results.append)
    worker.failed.connect(failures.append)
    worker.run()
    assert not failures
    assert len(results) == 1
    assert results[0].report.counts.aligned == 1


def test_report_dialog_lists_lines(qapp) -> None:  # noqa: ANN001
    report = RunReport(
        counts=RunCounts(total_lines=1, alignable=1, attempted=1, aligned=1),
        lines=(
            LineReport(
                index=0,
                text="hello",
                status="aligned",
                start_ms=1_000,
                end_ms=2_000,
                units=1,
                coverage=1.0,
            ),
        ),
    )
    dialog = ReportDialog(report)
    assert dialog.table.rowCount() == 1
    item = dialog.table.item(0, 1)
    assert item is not None
    assert item.text() == "aligned"
    dialog.close()


def test_align_settings_maps_to_core_options() -> None:
    settings = AlignSettings(
        aligner_backend="hfa",
        aligner_language="ja",
        separator_backend="demucs",
        offset_ms=120,
        trim_line_tail=True,
    )
    options = settings.to_options()
    assert options.aligner_language == "ja"
    assert options.ja_granularity == "char"
    assert options.offset_ms == 120
    assert options.trim_line_tail is not None
    assert options.aligner_backend == "hfa"
    assert options.separator_backend == "demucs"
    request = settings.to_request_options()
    assert request["aligner_url"] is None
    assert request["aligner_timeout"] is None
    assert request["only_lines"] is None


def test_align_dialog_restores_previous_settings(qapp: object) -> None:
    initial = AlignSettings(
        engine_url="http://127.0.0.1:8790",
        aligner_url="http://127.0.0.1:8788",
        aligner_language="en",
        separator_model="model.onnx",
        offset_ms=120,
        min_vocal_activity=0.2,
        existing_byword_policy="preserve",
        trim_line_tail=True,
    )

    dialog = AlignDialog(settings=initial)
    restored = dialog.settings()

    assert restored.engine_url == initial.engine_url
    assert restored.aligner_url == initial.aligner_url
    assert restored.aligner_language == initial.aligner_language
    assert restored.separator_model == initial.separator_model
    assert restored.offset_ms == initial.offset_ms
    assert restored.min_vocal_activity == initial.min_vocal_activity
    assert restored.existing_byword_policy == initial.existing_byword_policy
    assert restored.trim_line_tail is True


def test_align_settings_limits_lines() -> None:
    settings = AlignSettings(only_lines=(1, 3))
    assert settings.to_options().only_lines == (1, 3)
    assert settings.to_request_options()["only_lines"] == [1, 3]


def test_align_settings_passes_explicit_engine_values() -> None:
    settings = AlignSettings(
        engine_url="http://127.0.0.1:8790",
        aligner_backend="hfa",
        aligner_url="http://127.0.0.1:8788",
    )
    request = settings.to_request_options()
    assert request["aligner_url"] == "http://127.0.0.1:8788"
    assert request["aligner_backend"] == "hfa"
