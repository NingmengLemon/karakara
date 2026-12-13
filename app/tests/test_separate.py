from __future__ import annotations

from pathlib import Path

import karakara_app.separate_worker as separate_worker
import pytest
from karakara_app.separate_dialog import SeparateDialog, SeparateSettings
from PySide6.QtWidgets import QApplication


def test_separate_dialog_roundtrip(qapp: QApplication) -> None:
    dialog = SeparateDialog(settings=SeparateSettings(backend="demucs", model="m.onnx"))

    values = dialog.settings()

    assert values.backend == "demucs"
    assert values.model == "m.onnx"


def test_separate_worker_emits_stems(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stems = {"vocals": tmp_path / "vocals.wav"}

    class FakeSeparator:
        def separate(self, _audio: Path, _dest: Path) -> dict[str, Path]:
            return stems

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        separate_worker, "build_separator", lambda *_args, **_kwargs: FakeSeparator()
    )
    worker = separate_worker.SeparateWorker(
        tmp_path / "mix.wav", tmp_path / "stems", SeparateSettings()
    )
    results: list[object] = []
    failures: list[str] = []
    worker.finished.connect(results.append)
    worker.failed.connect(failures.append)

    worker.run()

    assert results == [stems]
    assert failures == []
