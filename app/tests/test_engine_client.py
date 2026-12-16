from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from karakara_app.engine.client import EngineClient, EngineError


class _Response:
    def __init__(
        self,
        payload: Any,
        *,
        ok: bool = True,
        status_code: int = 200,
        text: str = "",
    ) -> None:
        self.payload = payload
        self.ok = ok
        self.status_code = status_code
        self.text = text

    def json(self) -> Any:
        return self.payload


def test_start_align_sends_the_engine_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = EngineClient("http://engine.test/")
    calls: list[tuple[str, dict[str, Any]]] = []

    def post(url: str, **kwargs: Any) -> _Response:
        calls.append((url, kwargs))
        return _Response({"job_id": "job-1"})

    monkeypatch.setattr(client.session, "post", post)
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"wav")

    result = client.start_align(audio, "[00:01.000]hello", {"offset_ms": 120})

    assert result == {"job_id": "job-1"}
    url, kwargs = calls[0]
    assert url == "http://engine.test/v1/align"
    assert kwargs["data"]["lyrics"] == "[00:01.000]hello"
    assert json.loads(kwargs["data"]["options"]) == {"offset_ms": 120}
    name, _handle, content_type = kwargs["files"]["audio"]
    assert name == "song.wav"
    assert content_type == "application/octet-stream"
    assert kwargs["timeout"] == client.timeout


def test_start_align_can_send_vocals_without_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = EngineClient("http://engine.test")
    calls: list[tuple[str, dict[str, Any]]] = []

    def post(url: str, **kwargs: Any) -> _Response:
        calls.append((url, kwargs))
        return _Response({"job_id": "job-1"})

    monkeypatch.setattr(client.session, "post", post)
    vocals = tmp_path / "vocals.wav"
    vocals.write_bytes(b"wav")

    result = client.start_align(
        None,
        "[00:01.000]hello",
        {"only_lines": [0]},
        vocals_path=vocals,
    )

    assert result == {"job_id": "job-1"}
    url, kwargs = calls[0]
    assert url == "http://engine.test/v1/align"
    assert set(kwargs["files"]) == {"vocals"}
    assert kwargs["files"]["vocals"][0] == "vocals.wav"
    assert kwargs["data"]["lyrics"] == "[00:01.000]hello"


def test_start_separate_and_artifact_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = EngineClient("http://engine.test")
    calls: list[tuple[str, dict[str, Any]]] = []

    def post(url: str, **kwargs: Any) -> _Response:
        calls.append((url, kwargs))
        return _Response({"job_id": "sep-1"})

    class ArtifactResponse(_Response):
        content = b"stem-bytes"

    def get(url: str, **kwargs: Any) -> _Response:
        calls.append((url, kwargs))
        return ArtifactResponse({})

    monkeypatch.setattr(client.session, "post", post)
    monkeypatch.setattr(client.session, "get", get)
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"wav")

    response = client.start_separate(audio, {"separator_backend": "demucs"})
    payload = client.artifact("sep-1", "vocals.wav")

    assert response == {"job_id": "sep-1"}
    assert payload == b"stem-bytes"
    assert calls[0][0] == "http://engine.test/v1/separate"
    assert json.loads(calls[0][1]["data"]["options"]) == {"separator_backend": "demucs"}
    assert calls[1][0] == "http://engine.test/v1/jobs/sep-1/artifacts/vocals.wav"


def test_instance_and_shutdown_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = EngineClient("http://engine.test")
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def post(url: str, **kwargs: Any) -> _Response:
        calls.append(("POST", url, kwargs))
        return _Response({"job_id": "x"})

    def get(url: str, **kwargs: Any) -> _Response:
        calls.append(("GET", url, kwargs))
        return _Response([])

    def delete(url: str, **kwargs: Any) -> _Response:
        calls.append(("DELETE", url, kwargs))
        return _Response({"instance_id": "i1", "state": "stopping"})

    monkeypatch.setattr(client.session, "post", post)
    monkeypatch.setattr(client.session, "get", get)
    monkeypatch.setattr(client.session, "delete", delete)

    client.manifest()
    client.instances("aligner")
    client.warm_instance(
        "separator",
        "demucs",
        model="m.onnx",
        wait_ready=True,
        timeout_s=5.0,
    )
    client.stop_instance("i1", mode="force")
    client.shutdown()

    assert calls[0][0:2] == ("GET", "http://engine.test/v1/engine_manifest")
    assert calls[1][2]["params"] == {"capability": "aligner"}
    warm_method, warm_url, warm_kwargs = calls[2]
    assert (warm_method, warm_url) == ("POST", "http://engine.test/v1/instances")
    assert warm_kwargs["json"]["capability"] == "separator"
    assert warm_kwargs["json"]["backend"] == "demucs"
    assert "command" not in warm_kwargs["json"]
    assert "url" not in warm_kwargs["json"]
    assert warm_kwargs["params"] == {"wait": "ready", "timeout_s": 5.0}
    assert calls[3][1] == "http://engine.test/v1/instances/i1"
    assert calls[3][2]["params"] == {"mode": "force"}
    assert calls[4][0:2] == ("POST", "http://engine.test/v1/shutdown")


def test_engine_error_keeps_structured_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = EngineClient("http://engine.test")
    response = _Response(
        {
            "code": "queue_full",
            "message": "queue is full",
            "detail": "1/1",
            "remediation": "wait",
        },
        ok=False,
        status_code=429,
        text="queue is full",
    )
    monkeypatch.setattr(client.session, "get", lambda *_a, **_k: response)

    with pytest.raises(EngineError) as info:
        client.health()

    assert info.value.code == "queue_full"
    assert info.value.detail == "1/1"
    assert info.value.remediation == "wait"
    assert "429" in str(info.value)


def test_job_urls_are_built_from_the_configured_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = EngineClient("http://engine.test")
    urls: list[str] = []

    def get(url: str, **_kwargs: Any) -> _Response:
        urls.append(url)
        return _Response({"status": "queued"})

    def post(url: str, **_kwargs: Any) -> _Response:
        urls.append(url)
        return _Response({"status": "cancelled"})

    monkeypatch.setattr(client.session, "get", get)
    monkeypatch.setattr(client.session, "post", post)

    client.job("abc")
    client.cancel("abc")

    assert urls == [
        "http://engine.test/v1/jobs/abc",
        "http://engine.test/v1/jobs/abc/cancel",
    ]


def test_models_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    client = EngineClient("http://engine.test")
    calls: list[tuple[str, dict[str, Any]]] = []

    def get(url: str, **kwargs: Any) -> _Response:
        calls.append((url, kwargs))
        return _Response(
            {
                "capability": "separator",
                "backend": "demucs",
                "model_dir": "/models",
                "exists": True,
                "models": ["UVR_Demucs_Model_1"],
                "default_model": "UVR_Demucs_Model_1",
            }
        )

    monkeypatch.setattr(client.session, "get", get)
    payload = client.models("separator", "demucs", timeout=1.5)

    assert payload["models"] == ["UVR_Demucs_Model_1"]
    assert calls[0][0] == "http://engine.test/v1/models"
    assert calls[0][1]["params"] == {"capability": "separator", "backend": "demucs"}
    assert calls[0][1]["timeout"] == 1.5
