from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from karakara_app.engine_client import EngineClient, EngineError


class _Response:
    def __init__(
        self,
        payload: dict[str, Any],
        *,
        ok: bool = True,
        status_code: int = 200,
        text: str = "",
    ) -> None:
        self.payload = payload
        self.ok = ok
        self.status_code = status_code
        self.text = text

    def json(self) -> dict[str, Any]:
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
