"""audio-separator HTTP 节点服务的协议测试（不需要真实模型）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from karakara_sep_audio_separator.server import create_app


class FakeBackend:
    name = "fake-audio-separator"

    def info(
        self,
        model_dir: str | None,
        *,
        model: str | None = None,
        device: str | None = None,
    ) -> dict[str, Any]:
        return {
            "backend": self.name,
            "model_dir": model_dir,
            "model": model,
            "device": device,
        }

    def list_models(self, model_dir: str | None, list_filter: str | None) -> list[str]:
        return [f"{model_dir}:{list_filter}"]

    def separate(
        self,
        *,
        audio: Path,
        dest_dir: Path,
        stems: list[str] | None,
        model: str | None,
        device: str | None,
        model_dir: str | None,
    ) -> dict[str, Any]:
        del stems, model, device, model_dir
        output = dest_dir / "vocals.wav"
        output.write_bytes(audio.read_bytes())
        return {
            "stems": {"vocals": str(output)},
            "samplerate": 8000,
            "elapsed_s": 0.01,
        }


def test_list_models_and_health(tmp_path: Path) -> None:
    app = create_app(FakeBackend())
    with TestClient(app) as client:
        health = client.get("/v1/health")
        assert health.status_code == 200
        assert health.json()["backend"] == "fake-audio-separator"

        models = client.post(
            "/v1/list_models", json={"model_dir": "m", "list_filter": "vocals"}
        )
        assert models.status_code == 200
        assert models.json() == {"models": ["m:vocals"]}


def test_separate_round_trip(tmp_path: Path) -> None:
    app = create_app(FakeBackend())
    with TestClient(app) as client:
        response = client.post(
            "/v1/separate",
            headers={"X-Karakara-Request-Id": "req-2"},
            files={"audio": ("song.wav", b"bytes", "audio/wav")},
        )
        assert response.status_code == 200, response.text
        assert response.json()["stems"]["vocals"]["filename"] == "vocals.wav"
        artifact = client.get("/v1/requests/req-2/artifacts/vocals")
        assert artifact.content == b"bytes"
        assert client.delete("/v1/requests/req-2").status_code == 200
