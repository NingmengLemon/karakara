"""本地节点进程启动、启动握手与进程树清理的平台测试。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from karakara_core.backends import SEPARATOR_BACKENDS
from karakara_core.compute.errors import ExecutableMissing, StartError
from karakara_core.compute.local_launch import LocalNodeProcess
from karakara_runtime.paths import venv_script_path


def _write_node(tmp_path: Path, *, grandchild_file: Path | None = None) -> Path:
    script = tmp_path / "fake_node.py"
    lines = [
        "import json",
        "import os",
        "import subprocess",
        "import sys",
        "import time",
        "from pathlib import Path",
    ]
    if grandchild_file is not None:
        lines.extend(
            [
                'child = subprocess.Popen([sys.executable, "-c", '
                '"import time; time.sleep(120)"])',
                f"Path({str(grandchild_file)!r}).write_text(str(child.pid), "
                'encoding="utf-8")',
            ]
        )
    lines.extend(
        [
            "print(json.dumps({",
            '    "protocol": 1,',
            '    "capability": "separator",',
            '    "backend": "fake",',
            '    "port": 1,',
            '    "pid": os.getpid(),',
            "}), flush=True)",
            "time.sleep(120)",
        ]
    )
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return script


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    kill = os.kill
    try:
        kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_pid_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def test_missing_executable_raises_executable_missing() -> None:
    process = LocalNodeProcess(["definitely-not-a-real-binary-xyz"])
    with pytest.raises(ExecutableMissing) as excinfo:
        process.start()
    assert excinfo.value.code == "executable_missing"
    assert "definitely-not-a-real-binary-xyz" in str(excinfo.value)


def test_handshake_is_read_and_process_is_reused(tmp_path: Path) -> None:
    process = LocalNodeProcess([sys.executable, str(_write_node(tmp_path))])
    handshake = process.start()
    try:
        assert handshake.capability == "separator"
        assert handshake.port == 1
        assert process.pid is not None
        assert _pid_alive(process.pid)
        assert process.wait(0.1) is False
    finally:
        process.terminate_force()
        process.release()
    assert process.pid is None


def test_force_stop_kills_grandchild_process_tree(tmp_path: Path) -> None:
    child_file = tmp_path / "child.pid"
    process = LocalNodeProcess(
        [sys.executable, str(_write_node(tmp_path, grandchild_file=child_file))]
    )
    process.start()
    pid = process.pid
    grandchild_pid = int(child_file.read_text(encoding="utf-8"))
    assert _pid_alive(grandchild_pid)
    try:
        process.terminate_force()
    finally:
        process.release()
    assert pid is not None
    assert _wait_pid_dead(pid)
    assert _wait_pid_dead(grandchild_pid)


def test_fallback_termination_kills_tree(tmp_path: Path) -> None:
    child_file = tmp_path / "child.pid"
    process = LocalNodeProcess(
        [sys.executable, str(_write_node(tmp_path, grandchild_file=child_file))],
        startup_timeout_s=10.0,
    )
    process.start()
    grandchild_pid = int(child_file.read_text(encoding="utf-8"))
    try:
        process.terminate_fallback()
    finally:
        process.release()
    assert _wait_pid_dead(grandchild_pid)


def test_worker_venv_console_script_is_launchable() -> None:
    """真实已同步 venv 的 console script 能直接执行（不经过 uv）。"""
    entry = SEPARATOR_BACKENDS["demucs"]
    script = venv_script_path(entry.project, entry.script)
    if not script.is_file():
        pytest.skip(f"worker venv 未同步: {script}")
    command = [str(script), "--help"]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        creationflags=creationflags,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--model" in completed.stdout


def test_missing_default_worker_entry_raises(tmp_path: Path) -> None:
    entry = SEPARATOR_BACKENDS["demucs"]
    script = tmp_path / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    script.mkdir(parents=True)
    process = LocalNodeProcess(
        [str(script / (entry.script + (".exe" if os.name == "nt" else "")))]
    )
    with pytest.raises(ExecutableMissing):
        process.start()


def test_handshake_failure_is_a_start_error(tmp_path: Path) -> None:
    script = tmp_path / "bad_node.py"
    script.write_text("print('not json', flush=True)\n", encoding="utf-8")
    process = LocalNodeProcess([sys.executable, str(script)])
    with pytest.raises(StartError) as excinfo:
        process.start()
    assert excinfo.value.code == "protocol_mismatch"
    assert "启动握手无效" in str(excinfo.value)


def test_handshake_timeout_kills_process(tmp_path: Path) -> None:
    script = tmp_path / "slow_node.py"
    script.write_text("import time; time.sleep(120)\n", encoding="utf-8")
    process = LocalNodeProcess([sys.executable, str(script)], startup_timeout_s=0.3)
    start = time.monotonic()
    with pytest.raises(StartError) as excinfo:
        process.start()
    assert excinfo.value.code == "timeout"
    assert time.monotonic() - start < 5.0
    assert process.pid is None
