from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

import pytest
from karakara_app.engine.client import EngineError
from karakara_app.engine.launcher import (
    EngineExecutableMissing,
    EngineLaunchCancelled,
    EngineLauncher,
    EngineSession,
)
from karakara_app.model import Project
from karakara_app.ui.main_window import MainWindow
from karakara_runtime.runtime_dir import (
    DISCOVERY_SCHEMA_VERSION,
    ENGINE_NAME,
    EngineDiscovery,
    engine_discovery_path,
    utc_now_iso,
    write_engine_discovery,
)
from PySide6.QtWidgets import QApplication

_FAKE_ENGINE = """
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from karakara_runtime.runtime_dir import (
    DISCOVERY_SCHEMA_VERSION,
    ENGINE_NAME,
    EngineDiscovery,
    remove_engine_discovery_if_owned,
    utc_now_iso,
    write_engine_discovery,
)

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
        elif self.path == "/v1/engine_manifest":
            self._json(
                200,
                {
                    "name": "karakara-engine",
                    "version": "test",
                    "port": self.server.server_port,
                    "defaults": {"shutdown_grace_s": 5.0},
                },
            )
        else:
            self._json(404, {"code": "not_found"})
    def do_POST(self):
        if self.path == "/v1/shutdown":
            self._json(202, {"status": "stopping"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._json(404, {"code": "not_found"})

host = os.environ.get("KARAKARA_ENGINE_HOST", "127.0.0.1")
port = int(os.environ.get("KARAKARA_ENGINE_PORT", "0"))
fallback = os.environ.get("KARAKARA_ENGINE_PORT_FALLBACK") == "1"
try:
    server = ThreadingHTTPServer((host, port), Handler)
except OSError:
    if not fallback:
        raise
    server = ThreadingHTTPServer((host, 0), Handler)
actual_port = server.server_port
url = f"http://{host}:{actual_port}"
if os.environ.get("KARAKARA_RUNTIME_DIR"):
    write_engine_discovery(
        EngineDiscovery(
            schema_version=DISCOVERY_SCHEMA_VERSION,
            name=ENGINE_NAME,
            version="test",
            pid=os.getpid(),
            host=host,
            port=actual_port,
            url=url,
            owner=os.environ.get("KARAKARA_ENGINE_OWNER", "external"),
            started_at=utc_now_iso(),
            log_file=os.environ.get("KARAKARA_ENGINE_LOG_PATH"),
        )
    )
if os.environ.get("KARAKARA_ENGINE_HANDSHAKE") == "1":
    print(
        json.dumps(
            {
                "schema_version": DISCOVERY_SCHEMA_VERSION,
                "name": ENGINE_NAME,
                "pid": os.getpid(),
                "host": host,
                "port": actual_port,
                "url": url,
            }
        ),
        flush=True,
    )
    sys.stdout = sys.stderr
try:
    server.serve_forever()
finally:
    if os.environ.get("KARAKARA_RUNTIME_DIR"):
        remove_engine_discovery_if_owned(os.getpid())
"""

_IMPOSTOR_SERVER = """
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        if self.path == "/v1/health":
            data = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.end_headers()

server = ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler)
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
        launcher = EngineLauncher(
            command=[sys.executable, "-c", _FAKE_ENGINE],
            runtime_base=tmp_path / "rt",
            logs_base=tmp_path / "logs",
        )
        session = launcher.ensure_running(url)
        assert session.owned is False
        assert session.process is None
        assert session.base_url == url
        assert session.shutdown_grace_s == 5.0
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
        runtime_base=tmp_path / "rt",
        logs_base=tmp_path / "logs",
    )
    session = launcher.ensure_running(url)
    try:
        assert session.owned is True
        assert session.process is not None
        assert session.process.poll() is None
        assert session.log_file is not None and session.log_file.is_file()
        assert _health(url)
        again = launcher.ensure_running(url, existing=session)
        assert again is session
    finally:
        launcher.close(session)
    assert session.process.wait(timeout=5) is not None
    assert not _health(url)


def test_engine_launcher_rejects_remote_url_without_engine(tmp_path: Path) -> None:
    launcher = EngineLauncher(
        runtime_base=tmp_path / "rt",
        logs_base=tmp_path / "logs",
    )
    with pytest.raises(EngineError, match="无法自动启动"):
        launcher.ensure_running("http://192.0.2.1:8790")


def test_engine_launcher_rejects_impostor_without_manifest(tmp_path: Path) -> None:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-c", _IMPOSTOR_SERVER],
        env={**os.environ, "PORT": str(port)},
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 5.0
        while not _health(url) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _health(url)
        launcher = EngineLauncher(
            runtime_base=tmp_path / "rt",
            logs_base=tmp_path / "logs",
        )
        assert launcher.probe_engine(url) is None
        assert launcher.health(url) is False
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_engine_launcher_auto_mode_concurrent_starts_only_one_engine(
    tmp_path: Path,
) -> None:
    rt = tmp_path / "rt"
    logs = tmp_path / "logs"
    launcher1 = EngineLauncher(
        command=[sys.executable, "-c", _FAKE_ENGINE],
        startup_timeout_s=10.0,
        runtime_base=rt,
        logs_base=logs,
    )
    launcher2 = EngineLauncher(
        command=[sys.executable, "-c", _FAKE_ENGINE],
        startup_timeout_s=10.0,
        runtime_base=rt,
        logs_base=logs,
    )
    sessions: list[EngineSession] = []
    errors: list[BaseException] = []

    def _run(launcher: EngineLauncher) -> None:
        try:
            sessions.append(launcher.ensure_running(""))
        except BaseException as exc:  # noqa: BLE001 - 记录并发错误
            errors.append(exc)

    t1 = threading.Thread(target=_run, args=(launcher1,))
    t2 = threading.Thread(target=_run, args=(launcher2,))
    t1.start()
    t2.start()
    t1.join(timeout=15.0)
    t2.join(timeout=15.0)
    try:
        assert not errors, errors
        assert len(sessions) == 2
        assert sessions[0].base_url == sessions[1].base_url
        assert sorted(s.owned for s in sessions) == [False, True]
    finally:
        for s in sessions:
            if s.owned:
                launcher1.close(s)


def test_engine_launcher_recovers_from_stale_discovery(tmp_path: Path) -> None:
    rt = tmp_path / "rt"
    dead_port = _free_port()
    write_engine_discovery(
        EngineDiscovery(
            schema_version=DISCOVERY_SCHEMA_VERSION,
            name=ENGINE_NAME,
            version="old",
            pid=999999,
            host="127.0.0.1",
            port=dead_port,
            url=f"http://127.0.0.1:{dead_port}",
            owner="app",
            started_at=utc_now_iso(),
            log_file=None,
        ),
        engine_discovery_path(rt),
    )
    launcher = EngineLauncher(
        command=[sys.executable, "-c", _FAKE_ENGINE],
        startup_timeout_s=10.0,
        runtime_base=rt,
        logs_base=tmp_path / "logs",
    )
    session = launcher.ensure_running("")
    try:
        assert session.owned is True
        assert launcher.health(session.base_url)
    finally:
        launcher.close(session)


def test_engine_launcher_cancel_cleans_up_half_started_process(tmp_path: Path) -> None:
    class _Token:
        def __init__(self) -> None:
            self.cancelled = False

        def is_cancelled(self) -> bool:
            return self.cancelled

    token = _Token()
    launcher = EngineLauncher(
        command=[sys.executable, "-c", "import time; time.sleep(30)"],
        startup_timeout_s=10.0,
        runtime_base=tmp_path / "rt",
        logs_base=tmp_path / "logs",
    )

    def _cancel_soon() -> None:
        time.sleep(0.2)
        token.cancelled = True

    threading.Thread(target=_cancel_soon, daemon=True).start()
    with pytest.raises(EngineLaunchCancelled):
        launcher.ensure_running("", cancel=token)


def test_engine_launcher_reports_log_tail_and_missing_executable(
    tmp_path: Path,
) -> None:
    missing = EngineLauncher(
        command=[str(tmp_path / "no-such-engine.exe")],
        runtime_base=tmp_path / "rt",
        logs_base=tmp_path / "logs",
    )
    with pytest.raises(EngineExecutableMissing):
        missing.ensure_running("")

    failing = EngineLauncher(
        command=[
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('boom-diagnostic-line\\n'); sys.exit(9)",
        ],
        startup_timeout_s=10.0,
        runtime_base=tmp_path / "rt2",
        logs_base=tmp_path / "logs2",
    )
    with pytest.raises(EngineError, match="boom-diagnostic-line"):
        failing.ensure_running(f"http://127.0.0.1:{_free_port()}")


def test_owned_engine_is_closed_but_attached_session_is_not(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[EngineSession] = []

    class FakeLauncher:
        def close(self, session: EngineSession) -> None:
            if session.owned:
                closed.append(session)

    window = MainWindow(Project.empty())
    window.engine.launcher = cast(Any, FakeLauncher())
    owned = EngineSession(base_url="http://127.0.0.1:8790", owned=True, process=None)
    window.engine.session = owned
    window.close()
    assert closed == [owned]

    attached = EngineSession(base_url="http://127.0.0.1:8790", owned=False)
    window2 = MainWindow(Project.empty())
    window2.engine.launcher = cast(Any, FakeLauncher())
    window2.engine.session = attached
    window2.close()
    assert closed == [owned]


def test_main_window_async_engine_launch_propagates_dynamic_port_without_blocking_ui(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QTimer

    dynamic_url = "http://127.0.0.1:54321"
    ticks = 0

    class SlowLauncher:
        def ensure_running(
            self,
            url: str = "",
            *,
            existing: EngineSession | None = None,
            cancel: Any = None,
        ) -> EngineSession:
            assert url == ""
            time.sleep(0.15)
            return EngineSession(base_url=dynamic_url, owned=True)

        def close(self, session: EngineSession) -> None:
            pass

    window = MainWindow(Project.empty())
    window.engine.launcher = cast(Any, SlowLauncher())
    received: list[str] = []

    timer = QTimer()
    timer.setInterval(20)

    def _on_tick() -> None:
        nonlocal ticks
        ticks += 1

    timer.timeout.connect(_on_tick)
    timer.start()
    try:
        window.engine.ensure_running_async(
            None, lambda session: received.append(session.base_url)
        )
        deadline = time.monotonic() + 3.0
        while not received and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        timer.stop()

    assert received == [dynamic_url]
    assert ticks >= 2, "后台启动期间 Qt 主线程应保持可响应"
    assert window.engine.session is not None
    assert window.engine.session.base_url == dynamic_url
    assert window.engine.status_key == "engine.status_owned"

    window.engine.on_shutdown_from_dialog()
    assert window.engine.session is None
    assert window.engine.status_key == "engine.status_not_started"
    window.close()


def test_explicit_loopback_url_rejects_when_other_engine_holds_lock(
    tmp_path: Path,
) -> None:
    """指定回环地址不健康，但本机已有其他端口 engine 持锁时应明确报错，不双起。"""
    from karakara_runtime.process import FileLock
    from karakara_runtime.runtime_dir import engine_lock_path

    rt = tmp_path / "rt"
    lock = FileLock(engine_lock_path(rt))
    assert lock.try_acquire() is True
    try:
        write_engine_discovery(
            EngineDiscovery(
                schema_version=DISCOVERY_SCHEMA_VERSION,
                name=ENGINE_NAME,
                version="test",
                pid=os.getpid(),
                host="127.0.0.1",
                port=8790,
                url="http://127.0.0.1:8790",
                owner="external",
                started_at=utc_now_iso(),
                log_file=None,
            ),
            engine_discovery_path(rt),
        )
        launcher = EngineLauncher(
            command=[sys.executable, "-c", _FAKE_ENGINE],
            runtime_base=rt,
            logs_base=tmp_path / "logs",
        )
        other_port = _free_port()
        with pytest.raises(EngineError, match="避免重复持池"):
            launcher.ensure_running(f"http://127.0.0.1:{other_port}")
    finally:
        lock.release()


def test_dialog_shutdown_reaps_owned_engine_without_killing_job_immediately(
    qapp: QApplication,
) -> None:
    """EngineDialog 关闭引擎时应经 close(send_shutdown=False) 优雅等待，不立刻关 Job。"""
    calls: list[tuple[EngineSession, bool]] = []
    done = threading.Event()

    class TrackingLauncher:
        def close(self, session: EngineSession, *, send_shutdown: bool = True) -> None:
            calls.append((session, send_shutdown))
            done.set()

    window = MainWindow(Project.empty())
    window.engine.launcher = cast(Any, TrackingLauncher())
    session = EngineSession(base_url="http://127.0.0.1:8790", owned=True)
    window.engine.session = session

    window.engine.on_shutdown_from_dialog()
    assert done.wait(timeout=2.0)
    assert calls == [(session, False)]
    window.close()
