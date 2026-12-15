"""假 HTTP 计算节点自身的测试，以及经真实 HTTP 调用的对齐客户端链路。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import requests
from karakara_core.adapters import HttpAligner, HttpSeparator
from karakara_runtime.paths import REPO_ROOT

FAKE_NODE = REPO_ROOT / "tests" / "support" / "fake_http_node.py"


@contextmanager
def running_fake_node(
    *args: str,
    wait_handshake: float = 5.0,
) -> Iterator[tuple[subprocess.Popen[str], dict[str, Any]]]:
    process = subprocess.Popen(
        [sys.executable, str(FAKE_NODE), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    lines: list[str] = []
    done = threading.Event()

    def _read_stdout() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.append(line)
        done.set()

    reader = threading.Thread(target=_read_stdout, daemon=True)
    reader.start()
    deadline = time.monotonic() + wait_handshake
    while not lines and not done.is_set() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not lines:
        stderr = process.stderr.read() if process.stderr is not None else ""
        process.kill()
        process.wait(timeout=5)
        raise AssertionError(
            f"fake node 没有写出握手行（returncode={process.returncode}）: {stderr}"
        )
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


def _base_url(handshake: dict[str, Any]) -> str:
    return f"http://127.0.0.1:{handshake['port']}"


def test_fake_node_handshake_and_health(tmp_path: Path) -> None:
    with running_fake_node("--capability", "aligner", "--backend", "fake-1") as (
        _,
        handshake,
    ):
        assert handshake["protocol"] == 1
        assert handshake["capability"] == "aligner"
        assert handshake["backend"] == "fake-1"
        assert isinstance(handshake["port"], int)
        response = requests.get(f"{_base_url(handshake)}/v1/health", timeout=5)
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


def test_real_http_aligner_chain(tmp_path: Path) -> None:
    """HttpAligner 走真实 HTTP multipart，而不是 mock 掉 align_bytes。"""
    with running_fake_node() as (_, handshake):
        aligner = HttpAligner(base_url=_base_url(handshake), timeout=5.0)
        try:
            words = aligner.align(
                np.zeros((1, 1000), dtype=np.float32), "hello world", 1000
            )
        finally:
            aligner.close()
    assert [(word.word, word.position) for word in words] == [("hello world", (0, 500))]


def test_real_http_separator_chain(tmp_path: Path) -> None:
    """HttpSeparator 走真实 HTTP multipart、产物下载与 request 清理。"""
    audio = tmp_path / "source.wav"
    audio.write_bytes(b"fake-audio")
    with running_fake_node(
        "--capability", "separator", "--backend", "demucs", "--token", "secret"
    ) as (_, handshake):
        separator = HttpSeparator(
            _base_url(handshake), token="secret", request_timeout_s=5.0
        )
        try:
            info = separator.info()
            assert info["backend"] == "demucs"
            stems = separator.separate(audio, tmp_path / "out", stems=["vocals"])
        finally:
            separator.close()
    assert stems["vocals"].read_bytes() == b"fake-audio"


def test_fake_node_slow_start_delays_handshake(tmp_path: Path) -> None:
    started = time.monotonic()
    with running_fake_node("--startup-delay", "0.35") as (
        _,
        handshake,
    ):
        elapsed = time.monotonic() - started
        assert handshake["protocol"] == 1
    assert elapsed >= 0.3


def test_fake_node_request_delay(tmp_path: Path) -> None:
    with running_fake_node("--request-delay", "0.25") as (
        _,
        handshake,
    ):
        started = time.monotonic()
        response = requests.get(f"{_base_url(handshake)}/v1/health", timeout=5)
        elapsed = time.monotonic() - started
        assert response.status_code == 200
    assert elapsed >= 0.2


def test_fake_node_crash_on_start(tmp_path: Path) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            str(FAKE_NODE),
            "--crash-on-start",
            "--exit-code",
            "9",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 9
    assert completed.stdout == ""


def test_fake_node_crash_on_request(tmp_path: Path) -> None:
    with running_fake_node("--crash-on-request", "--exit-code", "9") as (
        process,
        handshake,
    ):
        with pytest.raises(requests.RequestException):
            requests.post(f"{_base_url(handshake)}/v1/align", data=b"{}", timeout=5)
        assert process.wait(timeout=5) == 9


def test_fake_node_requires_bearer_token(tmp_path: Path) -> None:
    with running_fake_node("--token", "secret") as (_, handshake):
        url = f"{_base_url(handshake)}/v1/health"
        assert requests.get(url, timeout=5).status_code == 401
        authorized = requests.get(
            url, headers={"Authorization": "Bearer secret"}, timeout=5
        )
        assert authorized.status_code == 200


def test_fake_node_spawns_grandchild_with_pid_file(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    with running_fake_node(
        "--spawn-grandchild",
        "--grandchild-pid-file",
        str(pid_file),
    ) as (_, handshake):
        deadline = time.monotonic() + 5
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert pid_file.exists()
        grandchild_pid = int(pid_file.read_text(encoding="utf-8"))
        assert grandchild_pid != handshake["pid"]
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(grandchild_pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            os.kill(grandchild_pid, 9)
