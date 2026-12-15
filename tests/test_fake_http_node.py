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


def test_aligner_cancel_unblocks_client_without_killing_server() -> None:
    """对齐请求中取消：客户端线程立刻退出，服务端不受影响。"""
    import threading

    from karakara_core.adapters.aligner_http_client import HttpAlignerClient
    from karakara_core.compute.errors import Stopped

    with running_fake_node("--capability", "aligner", "--request-delay", "3.0") as (
        _,
        handshake,
    ):
        client = HttpAlignerClient(_base_url(handshake), timeout=10.0)
        try:
            errors: list[BaseException] = []

            def _run() -> None:
                try:
                    client.align_bytes(b"RIFFfake", "hello", language="en")
                except BaseException as exc:  # noqa: BLE001 - 记录供主线程断言
                    errors.append(exc)

            started = time.monotonic()
            worker = threading.Thread(target=_run)
            worker.start()
            time.sleep(0.15)
            client.cancel()
            worker.join(timeout=1.5)
            elapsed = time.monotonic() - started
            assert not worker.is_alive()
            assert elapsed < 1.5
            assert errors and isinstance(errors[0], Stopped)
            assert client.health(timeout=5.0)["status"] == "ok"
        finally:
            client.close()


def test_http_clients_map_mid_request_disconnect_to_crashed(tmp_path: Path) -> None:
    """请求中途连接断开应映射为 Crashed，而不是 NodeUnreachable。"""
    import socket
    import threading

    from karakara_core.adapters.aligner_http_client import HttpAlignerClient
    from karakara_core.adapters.separator_http_client import HttpSeparator
    from karakara_core.compute.errors import Crashed

    def _run_drop_server() -> tuple[int, threading.Thread]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        port = int(sock.getsockname()[1])

        def _serve() -> None:
            try:
                for _ in range(2):
                    conn, _ = sock.accept()
                    conn.recv(1024)
                    conn.close()
            finally:
                sock.close()

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        return port, thread

    port, server_thread = _run_drop_server()
    base = f"http://127.0.0.1:{port}"
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"RIFFfake")

    sep = HttpSeparator(base, request_timeout_s=5.0)
    aligner = HttpAlignerClient(base, timeout=5.0)
    try:
        with pytest.raises(Crashed) as sep_exc:
            sep.separate(audio, tmp_path / "out")
        assert sep_exc.value.code == "crashed"

        with pytest.raises(Crashed) as al_exc:
            aligner.align_bytes(b"RIFFfake", "hi", language="en")
        assert al_exc.value.code == "crashed"
    finally:
        sep.close()
        aligner.close()
        server_thread.join(timeout=2.0)


def test_local_separator_cancel_kills_process_within_two_seconds(
    tmp_path: Path,
) -> None:
    """延迟 30s 的本地受管分离节点取消后，2 秒内进程消失，不依赖 grace_s。"""
    import threading

    from karakara_core.adapters import DefaultRegistry
    from karakara_core.cancel import Cancellation
    from karakara_core.compute import EndpointSpec, Pool

    fake_node = Path(__file__).resolve().parent / "support" / "fake_http_node.py"
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"RIFFfake")
    spec = EndpointSpec(
        capability="separator",
        backend="demucs",
        command=(
            sys.executable,
            str(fake_node),
            "--capability",
            "separator",
            "--backend",
            "demucs",
            "--request-delay",
            "30.0",
        ),
        request_timeout_s=40.0,
    )
    pool = Pool(grace_s=30.0, registry=DefaultRegistry())
    token = Cancellation()
    errors: list[BaseException] = []
    try:
        with pool.acquire(spec, cancel=token) as lease:
            instance_id = lease.instance_id

            def _run() -> None:
                try:
                    lease.capability.separate(audio, tmp_path / "out")
                except BaseException as exc:  # noqa: BLE001 - 记录取消引发的中断
                    errors.append(exc)

            worker = threading.Thread(target=_run)
            worker.start()
            time.sleep(0.25)
            t0 = time.monotonic()
            token.cancel()
            worker.join(timeout=2.0)
            elapsed = time.monotonic() - t0
            assert not worker.is_alive()
            assert elapsed < 2.0
            assert errors
            deadline = time.monotonic() + 2.0
            while pool.get(instance_id) is not None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert pool.get(instance_id) is None
    finally:
        pool.close()
