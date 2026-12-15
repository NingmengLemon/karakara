from __future__ import annotations

from pathlib import Path

import pytest
from karakara_app.engine.settings import AlignSettings
from karakara_app.model import DraftLine
from karakara_app.workers.draft_gap import DraftGapSpec, DraftGapWorker
from lemony_lrc_parser import loads


def test_gap_worker_aligns_each_gap_through_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[float, float, str]] = []

    class FakeEngineClient:
        def __init__(self, base_url: str) -> None:
            self.base_url = base_url
            self.last_lyrics = ""
            self.vocals_path: Path | None = None
            self._jobs = 0

        def start_align(
            self,
            audio: Path | None,
            lyrics: str,
            options: dict[str, object],
            *,
            vocals_path: Path | None = None,
        ) -> dict[str, object]:
            del audio, options
            assert vocals_path == tmp_path / "audio.wav"
            self.last_lyrics = lyrics
            self.vocals_path = vocals_path
            self._jobs += 1
            parsed = loads(lyrics)
            for line in parsed:
                calls.append((line.start, line.end or 0.0, line.text))
            return {"job_id": f"job-{self._jobs}"}

        def job(self, job_id: str) -> dict:
            del job_id
            return {"status": "succeeded"}

        def result(self, job_id: str) -> dict:
            del job_id
            return {"lrc": self.last_lyrics, "report": {}, "duration_ms": 0.0}

        def cancel(self, job_id: str) -> None:
            del job_id

        def close(self) -> None:
            pass

    monkeypatch.setattr("karakara_app.workers.draft_gap.EngineClient", FakeEngineClient)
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
        (500.0, 1_500.0, "first"),
        (1_500.0, 2_500.0, "second"),
    ]
    assert len(results) == 1
