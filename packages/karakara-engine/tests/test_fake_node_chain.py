"""engine 走假 HTTP 对齐节点与假分离 worker 的真实链路测试。"""

from __future__ import annotations

import io
import json
import math
import struct
import subprocess
import sys
import threading
import time
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from karakara_engine.app.application import create_app
from karakara_engine.config import Settings

ROOT = Path(__file__).resolve().parents[3]
FAKE_NODE = ROOT / "tests" / "support" / "fake_http_node.py"
FAKE_SEPARATOR = ROOT / "tests" / "support" / "fake_separator_node.py"


@contextmanager
def _running_node(*args: str) -> Iterator[tuple[subprocess.Popen[str], dict[str, Any]]]:
    process = subprocess.Popen(
        [sys.executable, str(FAKE_NODE), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    lines: list[str] = []

    def _read() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.append(line)

    threading.Thread(target=_read, daemon=True).start()
    deadline = time.monotonic() + 5
    while not lines and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    if not lines:
        stderr = process.stderr.read() if process.stderr is not None else ""
        process.kill()
        process.wait(timeout=5)
        raise AssertionError(f"fake node failed to start: {stderr}")
    try:
        yield process, json.loads(lines[0])
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def _wav_bytes() -> bytes:
    sample_rate = 44100
    frames = b"".join(
        struct.pack(
            "<h",
            int(1000 * math.sin(2 * math.pi * 440 * index / sample_rate)),
        )
        for index in range(sample_rate)
    )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(sample_rate)
        sink.writeframes(frames)
    return buffer.getvalue()


def _wait_terminal(
    client: TestClient, job_id: str, timeout: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/v1/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"succeeded", "failed", "cancelled"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"job did not settle: {last}")


def test_engine_align_through_fake_http_node(tmp_path: Path) -> None:
    with _running_node("--backend", "hfa") as (_, handshake):
        settings = Settings(
            temp_dir=tmp_path / "engine",
            aligner_url=f"http://127.0.0.1:{handshake['port']}",
            aligner_timeout_s=10.0,
            separator_cmd=(sys.executable, str(FAKE_SEPARATOR)),
            separator_timeout_s=30.0,
            max_active_jobs=4,
        )
        app = create_app(settings=settings)
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                "/v1/align",
                data={
                    "lyrics": "[00:00.00]hello world\n",
                    "options": json.dumps({"min_vocal_activity": 0}),
                },
                files={"audio": ("song.wav", _wav_bytes(), "audio/wav")},
            )
            assert response.status_code == 202, response.text
            job = _wait_terminal(client, response.json()["job_id"])
            assert job["status"] == "succeeded", job
            result = client.get(f"/v1/jobs/{job['job_id']}/result")
            assert result.status_code == 200, result.text
            assert "hello world" in result.json()["lrc"]


def test_engine_align_accepts_vocals_and_skips_separation(tmp_path: Path) -> None:
    with _running_node("--backend", "hfa") as (_, handshake):
        settings = Settings(
            temp_dir=tmp_path / "engine",
            aligner_url=f"http://127.0.0.1:{handshake['port']}",
            aligner_timeout_s=10.0,
            # 如果错误地尝试分离，这个命令会直接失败。
            separator_cmd=(sys.executable, "-c", "raise SystemExit(3)"),
            max_active_jobs=4,
        )
        app = create_app(settings=settings)
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                "/v1/align",
                data={
                    "lyrics": "[00:00.00]hello world\n",
                    "options": json.dumps({"min_vocal_activity": 0}),
                },
                files={
                    "vocals": ("vocals.wav", _wav_bytes(), "audio/wav"),
                },
            )
            assert response.status_code == 202, response.text
            job = _wait_terminal(client, response.json()["job_id"])
            assert job["status"] == "succeeded", job


def test_engine_separate_job_produces_downloadable_stem(tmp_path: Path) -> None:
    settings = Settings(
        temp_dir=tmp_path / "engine",
        separator_cmd=(sys.executable, str(FAKE_SEPARATOR)),
        separator_timeout_s=30.0,
        max_active_jobs=4,
    )
    app = create_app(settings=settings)
    audio = _wav_bytes()
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/v1/separate",
            data={"options": json.dumps({"separator_backend": "demucs"})},
            files={"audio": ("song.wav", audio, "audio/wav")},
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        job = _wait_terminal(client, job_id)
        assert job["status"] == "succeeded", job
        result = client.get(f"/v1/jobs/{job_id}/result")
        assert result.status_code == 200, result.text
        stems = result.json()["stems"]
        assert "vocals" in stems
        artifact = client.get(f"/v1/jobs/{job_id}/artifacts/{stems['vocals']}")
        assert artifact.status_code == 200
        assert artifact.content == audio
