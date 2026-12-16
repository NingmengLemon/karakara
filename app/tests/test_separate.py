from __future__ import annotations

from pathlib import Path

import karakara_app.workers.separate as separate_worker
import pytest
from karakara_app.dialogs.separate import SeparateDialog
from karakara_app.engine.settings import SeparateSettings
from PySide6.QtWidgets import QApplication


def test_separate_dialog_roundtrip(qapp: QApplication) -> None:
    dialog = SeparateDialog(
        settings=SeparateSettings(backend="demucs", model="m.onnx", device="cpu"),
        models_provider=lambda backend: (
            (["UVR_Demucs_Model_1", "htdemucs"], "UVR_Demucs_Model_1")
            if backend == "demucs"
            else (["UVR_MDXNET_KARA_2.onnx"], "UVR_MDXNET_KARA_2.onnx")
        ),
    )

    values = dialog.settings()

    assert values.backend == "demucs"
    assert values.model == "m.onnx"
    assert values.device == "cpu"

    dialog.backend.setCurrentText("audio-separator")
    switched = dialog.settings()
    assert switched.backend == "audio-separator"
    assert switched.model == "UVR_MDXNET_KARA_2.onnx"
    assert [dialog.model.itemText(i) for i in range(dialog.model.count())] == [
        "UVR_MDXNET_KARA_2.onnx"
    ]


def test_separate_worker_downloads_engine_stems(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class FakeEngineClient:
        options: dict[str, object] | None = None

        def __init__(self, base_url: str) -> None:
            self.base_url = base_url

        def start_separate(
            self, audio_path: Path, options: dict[str, object]
        ) -> dict[str, object]:
            type(self).options = options
            assert audio_path == tmp_path / "mix.wav"
            return {"job_id": "job-1"}

        def job(self, job_id: str) -> dict:
            del job_id
            return {"status": "succeeded"}

        def result(self, job_id: str) -> dict:
            del job_id
            return {"stems": {"vocals": "vocals.wav"}}

        def artifact(self, job_id: str, name: str) -> bytes:
            assert job_id == "job-1"
            assert name == "vocals.wav"
            return b"separated-audio"

        def close(self) -> None:
            pass

    monkeypatch.setattr(separate_worker, "EngineClient", FakeEngineClient)
    worker = separate_worker.SeparateWorker(
        tmp_path / "mix.wav",
        tmp_path / "stems",
        SeparateSettings(backend="demucs", model="m.onnx", device="cpu"),
    )
    results: list[object] = []
    failures: list[str] = []
    worker.finished.connect(results.append)
    worker.failed.connect(failures.append)

    worker.run()

    assert failures == []
    assert results == [{"vocals": tmp_path / "stems" / "vocals.wav"}]
    assert (tmp_path / "stems" / "vocals.wav").read_bytes() == b"separated-audio"
    assert FakeEngineClient.options == {
        "separator_backend": "demucs",
        "separator_model": "m.onnx",
        "separator_device": "cpu",
    }
