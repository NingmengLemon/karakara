from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from karakara_app.align_dialog import AlignSettings
from karakara_app.draft_gap_worker import DraftGapSpec, DraftGapWorker
from karakara_app.model import DraftLine


def test_gap_worker_uses_raw_audio_ranges(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[float, float, str]] = []

    class FakeAligner:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            pass

    class FakeService:
        def __init__(self, *, aligner: object, separator: object = None) -> None:
            pass

        def align(self, audio: Path, lyrics: Any, **kwargs: Any) -> SimpleNamespace:
            assert kwargs["vocals"] == audio
            line = next(iter(lyrics))
            calls.append((line.start, line.end, line.text))
            return SimpleNamespace(lyrics=lyrics)

    monkeypatch.setattr("karakara_app.draft_gap_worker.HttpAligner", FakeAligner)
    monkeypatch.setattr("karakara_app.draft_gap_worker.KaraokeService", FakeService)
    results: list[object] = []
    worker = DraftGapWorker(
        tmp_path / "audio.wav",
        [
            DraftGapSpec(
                (DraftLine("a", "first"),),
                ("a",),
                1_000.0,
                2_000.0,
            ),
            DraftGapSpec(
                (DraftLine("b", "second"),),
                ("b",),
                2_000.0,
                3_000.0,
            ),
        ],
        500.0,
        AlignSettings(),
    )
    worker.finished.connect(results.append)

    worker.run()

    assert calls == [
        (500, 1_500, "first"),
        (1_500, 2_500, "second"),
    ]
    assert len(results) == 1
