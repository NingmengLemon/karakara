"""Demucs HTTP 节点服务的协议测试（不需要 torch 与真实模型）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from karakara_sep_demucs.server import create_app


class FakeBackend:
    name = "fake"

    def __init__(self, behaviour: str = "ok") -> None:
        self.behaviour = behaviour

    def info(
        self,
        model_dir: str | None,
        *,
        model: str | None = None,
        device: str | None = None,
    ) -> dict[str, Any]:
        return {
            "backend": "fake",
            "model_dir": model_dir,
            "model": model,
            "device": device,
            "extra": 1,
        }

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
        if self.behaviour == "systemexit":
            raise SystemExit(2)
        if self.behaviour == "exception":
            raise ValueError("模型不存在")
        output = dest_dir / "vocals.wav"
        output.write_bytes(audio.read_bytes())
        return {
            "stems": {"vocals": str(output)},
            "samplerate": 8000,
            "elapsed_s": 0.01,
        }


def test_health_info_and_artifact_round_trip(tmp_path: Path) -> None:
    app = create_app(FakeBackend(), token="secret")
    headers = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        assert client.get("/v1/health").status_code == 401
        health = client.get("/v1/health", headers=headers)
        assert health.status_code == 200
        assert health.json()["capability"] == "separator"

        info = client.post("/v1/info", headers=headers, json={"model_dir": "x"})
        assert info.status_code == 200
        assert info.json()["protocol"] == 1
        assert info.json()["backend"] == "fake"
        assert info.json()["extra"] == 1

        response = client.post(
            "/v1/separate",
            headers={**headers, "X-Karakara-Request-Id": "req-1"},
            data={"stems": '["vocals"]'},
            files={"audio": ("song.wav", b"audio-bytes", "audio/wav")},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["request_id"] == "req-1"
        assert payload["stems"]["vocals"]["filename"] == "vocals.wav"

        artifact = client.get("/v1/requests/req-1/artifacts/vocals", headers=headers)
        assert artifact.status_code == 200
        assert artifact.content == b"audio-bytes"

        released = client.delete("/v1/requests/req-1", headers=headers)
        assert released.status_code == 200
        assert released.json()["released"] is True
        missing = client.get("/v1/requests/req-1/artifacts/vocals", headers=headers)
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "invalid_request"


def test_backend_errors_use_the_error_envelope() -> None:
    app = create_app(FakeBackend("exception"))
    with TestClient(app) as client:
        response = client.post(
            "/v1/separate",
            files={"audio": ("song.wav", b"audio-bytes", "audio/wav")},
        )
        assert response.status_code == 500
        error = response.json()["error"]
        assert error["code"] == "request_failed"
        assert "模型不存在" in error["message"]
        assert error["retryable"] is False


def test_system_exit_in_backend_becomes_request_failed() -> None:
    app = create_app(FakeBackend("systemexit"))
    with TestClient(app) as client:
        response = client.post(
            "/v1/separate",
            files={"audio": ("song.wav", b"audio-bytes", "audio/wav")},
        )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "request_failed"
        assert "sys.exit" in response.json()["error"]["message"]


def test_demucs_info_checks_single_and_bag_model_lists(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from karakara_sep_demucs.backend import DemucsBackend

    backend = DemucsBackend(
        default_model="UVR_Demucs_Model_1",
        default_model_dir=tmp_path,
        default_device="cpu",
    )
    monkeypatch.setattr(
        backend,
        "list_models",
        lambda _repo: {
            "single": ["04573f0d"],
            "bag": ["UVR_Demucs_Model_1", "htdemucs"],
        },
    )

    found_bag = backend.info(None)
    assert found_bag["model_available"] is True
    assert found_bag["missing"] == []

    found_single = backend.info(None, model="04573f0d")
    assert found_single["model_available"] is True
    assert found_single["missing"] == []

    not_found = backend.info(None, model="no_such_model")
    assert not_found["model_available"] is False
    assert not_found["missing"] == ["model:no_such_model"]
