from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

import pytest
from karakara_app.engine_client import EngineError
from karakara_app.engine_launcher import EngineLauncher, EngineSession
from karakara_app.main_window import MainWindow
from karakara_app.model import Project
from PySide6.QtWidgets import QApplication

_FAKE_ENGINE = """
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def _json(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.path == "/v1/health":
            self._json(200, {"status": "ok", "version": "test"})
        else:
            self._json(404, {"code": "not_found"})
    def do_POST(self):
        if self.path == "/v1/shutdown":
            self._json(202, {"status": "stopping"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._json(404, {"code": "not_found"})

host = os.environ.get("KARAKARA_ENGINE_HOST", "127.0.0.1")
port = int(os.environ["KARAKARA_ENGINE_PORT"])
server = ThreadingHTTPServer((host, port), Handler)
server.serve_forever()
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _health(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/v1/health", timeout=0.5) as response:
            return response.status == 200
    except OSError:
        return False


def test_engine_launcher_attaches_to_existing_engine(tmp_path: Path) -> None:
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, "-c", _FAKE_ENGINE],
        env={
            **os.environ,
            "KARAKARA_ENGINE_HOST": "127.0.0.1",
            "KARAKARA_ENGINE_PORT": str(port),
        },
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 5
        while not _health(url) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _health(url)
        launcher = EngineLauncher(command=[sys.executable, "-c", _FAKE_ENGINE])
        session = launcher.ensure_running(url)
        assert session.owned is False
        assert session.process is None
        assert session.base_url == url
        launcher.close(session)
        assert _health(url), "attached engine 不应被 app 关闭"
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_engine_launcher_owns_and_shuts_down_started_engine(tmp_path: Path) -> None:
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    assert not _health(url)
    launcher = EngineLauncher(
        command=[sys.executable, "-c", _FAKE_ENGINE],
        startup_timeout_s=10.0,
    )
    session = launcher.ensure_running(url)
    try:
        assert session.owned is True
        assert session.process is not None
        assert session.process.poll() is None
        assert _health(url)
        again = launcher.ensure_running(url, existing=session)
        assert again is session
    finally:
        launcher.close(session)
    assert session.process.wait(timeout=5) is not None
    assert not _health(url)


def test_engine_launcher_rejects_remote_url_without_engine() -> None:
    launcher = EngineLauncher()
    with pytest.raises(EngineError, match="无法自动启动"):
        launcher.ensure_running("http://192.0.2.1:8790")


def test_owned_engine_is_closed_but_attached_session_is_not(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[EngineSession] = []

    class FakeLauncher:
        def close(self, session: EngineSession) -> None:
            if session.owned:
                closed.append(session)

    window = MainWindow(Project.empty())
    window._engine_launcher = cast(Any, FakeLauncher())
    owned = EngineSession(base_url="http://127.0.0.1:8790", owned=True, process=None)
    window._engine_session = owned
    window.close()
    assert closed == [owned]

    attached = EngineSession(base_url="http://127.0.0.1:8790", owned=False)
    window2 = MainWindow(Project.empty())
    window2._engine_launcher = cast(Any, FakeLauncher())
    window2._engine_session = attached
    window2.close()
    assert closed == [owned]
