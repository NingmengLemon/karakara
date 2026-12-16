"""实例接口、节点面注册、shutdown 与控制面边界测试。"""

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

import pytest
import requests
from engine_support import FakeServiceFactory
from fastapi.testclient import TestClient
from karakara_engine.app.application import create_app
from karakara_engine.config import Settings

ROOT = Path(__file__).resolve().parents[3]
FAKE_NODE = ROOT / "tests" / "support" / "fake_http_node.py"
FAKE_SEPARATOR = ROOT / "tests" / "support" / "fake_separator_node.py"


@contextmanager
def _running_node(
    *args: str,
) -> Iterator[tuple[subprocess.Popen[str], dict[str, Any]]]:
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
        struct.pack("<h", int(1000 * math.sin(2 * math.pi * 440 * i / sample_rate)))
        for i in range(sample_rate)
    )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(sample_rate)
        sink.writeframes(frames)
    return buffer.getvalue()


def _wait_instances(client: TestClient, count: int, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get("/v1/instances")
        if response.status_code == 200 and len(response.json()) == count:
            return
        time.sleep(0.05)
    raise AssertionError(f"instances count did not become {count}")


def test_instances_warm_list_idempotent_and_stop(tmp_path: Path) -> None:
    settings = Settings(
        temp_dir=tmp_path / "engine",
        separator_cmd=(sys.executable, str(FAKE_SEPARATOR)),
        separator_timeout_s=30.0,
        max_active_jobs=4,
    )
    app = create_app(settings=settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        body = {"capability": "separator", "backend": "demucs"}
        response = client.post("/v1/instances", json=body)
        assert response.status_code == 202, response.text
        first = response.json()
        assert first["state"] in ("starting", "ready")
        assert first["managed"] is True
        assert first["instance_id"]

        again = client.post("/v1/instances", params={"wait": "ready"}, json=body)
        assert again.status_code == 200
        assert again.json()["instance_id"] == first["instance_id"]
        assert again.json()["state"] == "ready"

        listed = client.get("/v1/instances", params={"capability": "separator"})
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert client.get("/v1/health").json()["pool"]["instances"] == 1

        stopped = client.delete(
            f"/v1/instances/{first['instance_id']}", params={"mode": "graceful"}
        )
        assert stopped.status_code == 200
        _wait_instances(client, 0)
        assert client.get(f"/v1/instances/{first['instance_id']}").status_code == 404


def test_instances_warm_managed_local_aligner_and_stop(tmp_path: Path) -> None:
    settings = Settings(
        temp_dir=tmp_path / "engine",
        aligner_cmd=(
            sys.executable,
            str(FAKE_NODE),
            "--capability",
            "aligner",
            "--backend",
            "hfa",
        ),
        aligner_timeout_s=0.0,
        max_active_jobs=4,
    )
    app = create_app(settings=settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/v1/instances",
            params={"wait": "ready"},
            json={"capability": "aligner", "backend": "hfa"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["capability"] == "aligner"
        assert body["backend"] == "hfa"
        assert body["managed"] is True
        assert body["state"] == "ready"

        stopped = client.delete(
            f"/v1/instances/{body['instance_id']}", params={"mode": "graceful"}
        )
        assert stopped.status_code == 200
        _wait_instances(client, 0)


def test_instances_reject_command_and_url_in_body(tmp_path: Path) -> None:
    app = create_app(
        settings=Settings(temp_dir=tmp_path / "engine"),
        service_factory=FakeServiceFactory(),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        for field, value in (
            ("command", ["echo"]),
            ("url", "http://127.0.0.1:1"),
        ):
            response = client.post(
                "/v1/instances",
                json={
                    "capability": "separator",
                    "backend": "demucs",
                    field: value,
                },
            )
            assert response.status_code == 422
            assert response.json()["code"] == "invalid_request"


def test_control_plane_rejects_non_loopback_clients(tmp_path: Path) -> None:
    app = create_app(
        settings=Settings(temp_dir=tmp_path / "engine"),
        service_factory=FakeServiceFactory(),
    )
    with TestClient(
        app, raise_server_exceptions=False, client=("192.0.2.5", 12345)
    ) as client:
        response = client.get("/v1/health")
        assert response.status_code == 403
        assert response.json()["code"] == "control_local_only"


def test_shutdown_endpoint_is_idempotent_and_blocks_new_jobs(tmp_path: Path) -> None:
    app = create_app(
        settings=Settings(temp_dir=tmp_path / "engine"),
        service_factory=FakeServiceFactory(),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        first = client.post("/v1/shutdown")
        assert first.status_code == 202
        assert first.json() == {"status": "stopping"}
        assert client.post("/v1/shutdown").status_code == 202
        blocked = client.post(
            "/v1/align",
            data={"lyrics": "[00:00.00]hello\n", "options": "{}"},
            files={"audio": ("song.wav", _wav_bytes(), "audio/wav")},
        )
        assert blocked.status_code == 503
        assert blocked.json()["code"] == "shutting_down"


def test_remote_node_registration_and_job_reuse(tmp_path: Path) -> None:
    with _running_node("--backend", "hfa", "--token", "secret-token") as (_, handshake):
        node_url = f"http://127.0.0.1:{handshake['port']}"
        settings = Settings(
            temp_dir=tmp_path / "engine",
            node_host="127.0.0.1",
            node_port=0,
            node_token="secret-token",
            max_active_jobs=4,
        )
        app = create_app(settings=settings)
        with TestClient(app, raise_server_exceptions=False) as client:
            node_plane_port = app.state.node_plane_port
            assert node_plane_port
            base = f"http://127.0.0.1:{node_plane_port}"
            body = {
                "capability": "aligner",
                "backend": "hfa",
                "protocol": 1,
                "url": node_url,
            }
            headers = {"Authorization": "Bearer secret-token"}
            response = requests.post(
                f"{base}/v1/nodes/register",
                json=body,
                headers=headers,
                timeout=5,
            )
            assert response.status_code == 200, response.text
            external_id = response.json()["instance_id"]
            again = requests.post(
                f"{base}/v1/nodes/register",
                json=body,
                headers=headers,
                timeout=5,
            )
            assert again.json()["instance_id"] == external_id

            listed = client.get("/v1/instances").json()
            external = next(
                item for item in listed if item["instance_id"] == external_id
            )
            assert external["managed"] is False
            assert external["capability"] == "aligner"

            assert (
                requests.post(
                    f"{base}/v1/nodes/register",
                    json=body,
                    headers={"Authorization": "Bearer wrong"},
                    timeout=5,
                ).status_code
                == 401
            )
            bad_host = requests.post(
                f"{base}/v1/nodes/register",
                json={**body, "url": "http://192.0.2.10:8788"},
                headers=headers,
                timeout=5,
            )
            assert bad_host.status_code == 400
            assert bad_host.json()["code"] == "registration_rejected"

            stopped = client.delete(
                f"/v1/instances/{external_id}", params={"mode": "graceful"}
            )
            assert stopped.status_code == 409
            assert stopped.json()["code"] == "not_managed"

            job = client.post(
                "/v1/align",
                data={
                    "lyrics": "[00:00.00]hello world\n",
                    "options": json.dumps({"min_vocal_activity": 0}),
                },
                files={"vocals": ("vocals.wav", _wav_bytes(), "audio/wav")},
            )
            assert job.status_code == 202, job.text
            job_id = job.json()["job_id"]
            deadline = time.monotonic() + 15
            state: dict[str, Any] = {}
            while time.monotonic() < deadline:
                state = client.get(f"/v1/jobs/{job_id}").json()
                if state["status"] in {"succeeded", "failed", "cancelled"}:
                    break
                time.sleep(0.05)
            assert state["status"] == "succeeded", state
            assert (
                client.get(f"/v1/jobs/{job_id}/result").json()["lrc"].count("hello")
                >= 1
            )


def test_settings_reject_bad_control_and_node_plane_config(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="回环"):
        Settings(temp_dir=tmp_path, host="0.0.0.0")
    with pytest.raises(ValueError, match="同时配置"):
        Settings(temp_dir=tmp_path, node_host="127.0.0.1", node_token="secret-token")
    with pytest.raises(ValueError, match="KARAKARA_NODE_TOKEN"):
        Settings(
            temp_dir=tmp_path,
            node_host="127.0.0.1",
            node_port=0,
            node_token=None,
        )


def test_instances_reject_unsafe_separator_model(tmp_path: Path) -> None:
    settings = Settings(
        temp_dir=tmp_path / "engine",
        separator_cmd=(sys.executable, str(FAKE_SEPARATOR)),
    )
    app = create_app(settings=settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        for bad_model in ("hf://org/model", "../escape", "a/b"):
            response = client.post(
                "/v1/instances",
                json={
                    "capability": "separator",
                    "backend": "demucs",
                    "model": bad_model,
                },
            )
            assert response.status_code == 422
            assert response.json()["code"] == "invalid_request"


def test_instances_wait_ready_reports_model_missing_as_422(tmp_path: Path) -> None:
    fake_node = FAKE_SEPARATOR.parent / "fake_http_node.py"
    settings = Settings(
        temp_dir=tmp_path / "engine",
        separator_cmd=(
            sys.executable,
            str(fake_node),
            "--capability",
            "separator",
            "--backend",
            "demucs",
            "--missing-model",
        ),
    )
    app = create_app(settings=settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/v1/instances",
            params={"wait": "ready"},
            json={"capability": "separator", "backend": "demucs"},
        )
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "model_missing"
        assert body["retryable"] is False
        assert body["remediation"]


def test_compute_error_mapping_covers_all_protocol_codes() -> None:
    from karakara_core.compute.errors import ComputeError
    from karakara_engine.errors import (
        COMPUTE_ERROR_REMEDIATIONS,
        failure_from_exception,
    )
    from karakara_runtime.node import ErrorCode

    client_codes = {
        "spawn_failed",
        "executable_missing",
        "node_exited",
        "crashed",
        "timeout",
        "stopped",
        "busy_timeout",
        "pool_closed",
        "not_managed",
        "stop_failed",
        "node_unreachable",
        "registration_rejected",
    }
    expected_codes = {str(code) for code in ErrorCode} | client_codes
    assert expected_codes <= set(COMPUTE_ERROR_REMEDIATIONS)

    for code in sorted(expected_codes):
        failure = failure_from_exception(
            ComputeError(f"boom {code}", code=code, retryable=(code == "out_of_memory"))
        )
        assert failure.code == code
        assert failure.remediation == COMPUTE_ERROR_REMEDIATIONS[code]
        assert failure.retryable is (code == "out_of_memory")


def test_shutdown_cancels_running_job_during_lifespan(tmp_path: Path) -> None:
    import threading

    from karakara_core.errors import Cancelled
    from karakara_engine.jobs.runner import ServiceHandle

    started = threading.Event()
    cancelled_seen = threading.Event()

    class BlockingService:
        def align(self, *_args: Any, **kwargs: Any) -> Any:
            started.set()
            token = kwargs["cancel"]
            if token.wait(timeout=5.0):
                cancelled_seen.set()
                raise Cancelled("align")
            raise AssertionError("expected shutdown to cancel running job")

    app = create_app(
        settings=Settings(temp_dir=tmp_path / "engine", shutdown_grace_s=0.3),
        service_factory=lambda _options: ServiceHandle(
            service=BlockingService(), close=lambda: None
        ),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        submitted = client.post(
            "/v1/align",
            data={"lyrics": "[00:00.00]hello\n"},
            files={"vocals": ("vocals.wav", _wav_bytes(), "audio/wav")},
        )
        assert submitted.status_code == 202
        assert started.wait(timeout=3.0)
        resp = client.post("/v1/shutdown")
        assert resp.status_code == 202
    assert cancelled_seen.is_set()


def test_models_endpoint_scans_configured_dirs_and_validates_backend(
    tmp_path: Path,
) -> None:
    demucs_dir = tmp_path / "demucs"
    demucs_dir.mkdir()
    (demucs_dir / "UVR_Demucs_Model_1.yaml").write_text("", encoding="utf-8")
    (demucs_dir / "htdemucs.yaml").write_text("", encoding="utf-8")

    audio_sep_dir = tmp_path / "audio_sep"
    audio_sep_dir.mkdir()
    (audio_sep_dir / "UVR_MDXNET_KARA_2.onnx").write_bytes(b"")

    hfa_dir = tmp_path / "hfa"
    hfa_dir.mkdir()
    (hfa_dir / "model.onnx").write_bytes(b"")

    settings = Settings(
        temp_dir=tmp_path / "engine",
        separator_model_dirs=(
            ("demucs", demucs_dir),
            ("audio-separator", audio_sep_dir),
        ),
        aligner_model_dir=hfa_dir,
    )
    app = create_app(settings=settings, service_factory=FakeServiceFactory())
    with TestClient(app, raise_server_exceptions=False) as client:
        manifest = client.get("/v1/engine_manifest").json()
        assert "models" in manifest["capabilities"]

        demucs = client.get(
            "/v1/models", params={"capability": "separator", "backend": "demucs"}
        )
        assert demucs.status_code == 200
        assert demucs.json() == {
            "capability": "separator",
            "backend": "demucs",
            "model_dir": str(demucs_dir),
            "exists": True,
            "models": ["UVR_Demucs_Model_1", "htdemucs"],
            "default_model": "UVR_Demucs_Model_1",
        }

        audio_sep = client.get(
            "/v1/models",
            params={"capability": "separator", "backend": "audio-separator"},
        )
        assert audio_sep.status_code == 200
        assert audio_sep.json()["models"] == ["UVR_MDXNET_KARA_2.onnx"]
        assert audio_sep.json()["default_model"] == "UVR_MDXNET_KARA_2.onnx"

        hfa = client.get(
            "/v1/models", params={"capability": "aligner", "backend": "hfa"}
        )
        assert hfa.status_code == 200
        assert hfa.json()["models"] == ["model.onnx"]

        bad = client.get(
            "/v1/models", params={"capability": "separator", "backend": "unknown"}
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "invalid_request"
