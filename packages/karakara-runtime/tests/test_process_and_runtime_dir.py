"""karakara_runtime.process 与 karakara_runtime.runtime_dir 的单元测试。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from karakara_runtime.process import (
    FileLock,
    FileLockCancelled,
    FileLockTimeout,
    WindowsJob,
    terminate_process_tree,
)
from karakara_runtime.runtime_dir import (
    DISCOVERY_SCHEMA_VERSION,
    ENGINE_NAME,
    EngineDiscovery,
    allocate_engine_log_file,
    format_http_url,
    read_engine_discovery,
    read_log_tail,
    remove_engine_discovery_if_owned,
    rotate_engine_logs,
    utc_now_iso,
    write_engine_discovery,
)


class _DummyCancel:
    def __init__(self, cancelled: bool = False) -> None:
        self._cancelled = cancelled

    def is_cancelled(self) -> bool:
        return self._cancelled


def test_file_lock_mutual_exclusion_and_timeout(tmp_path: Path) -> None:
    lock_path = tmp_path / "engine.lock"
    first = FileLock(lock_path)
    second = FileLock(lock_path)
    assert first.try_acquire() is True
    try:
        assert second.try_acquire() is False
        with pytest.raises(FileLockTimeout):
            second.acquire(timeout_s=0.08, poll_interval_s=0.02)
        with pytest.raises(FileLockCancelled):
            second.acquire(timeout_s=1.0, cancel=_DummyCancel(True))
    finally:
        first.release()
    assert second.try_acquire() is True
    second.release()


def test_file_lock_is_not_inherited_by_child_process(tmp_path: Path) -> None:
    """子进程不应继承锁句柄，父进程释放锁后另一个进程能立刻获取。"""
    lock_path = tmp_path / "engine.lock"
    lock = FileLock(lock_path)
    assert lock.try_acquire() is True
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        lock.release()
        other = FileLock(lock_path)
        assert other.try_acquire() is True
        other.release()
    finally:
        terminate_process_tree(child)


def test_discovery_atomic_round_trip_and_pid_guard(tmp_path: Path) -> None:
    path = tmp_path / "engine.json"
    record = EngineDiscovery(
        schema_version=DISCOVERY_SCHEMA_VERSION,
        name=ENGINE_NAME,
        version="0.1.0",
        pid=os.getpid(),
        host="::1",
        port=8790,
        url=format_http_url("::1", 8790),
        owner="app",
        started_at=utc_now_iso(),
        log_file=None,
    )
    assert record.url == "http://[::1]:8790"
    assert record.started_at.endswith("Z")

    write_engine_discovery(record, path)
    loaded = read_engine_discovery(path)
    assert loaded == record

    assert remove_engine_discovery_if_owned(os.getpid() + 1, path) is False
    assert path.is_file()
    assert remove_engine_discovery_if_owned(os.getpid(), path) is True
    assert not path.exists()


def test_log_rotation_and_tail(tmp_path: Path) -> None:
    for i in range(5):
        f = tmp_path / f"engine-20261215-00000{i}.log"
        f.write_text(f"line-{i}\n", encoding="utf-8")
        os.utime(f, (1000 + i, 1000 + i))

    rotate_engine_logs(tmp_path, keep=3)
    remaining = sorted(p.name for p in tmp_path.glob("engine-*.log"))
    assert remaining == [
        "engine-20261215-000002.log",
        "engine-20261215-000003.log",
        "engine-20261215-000004.log",
    ]

    allocated = allocate_engine_log_file(directory=tmp_path, max_files=3)
    allocated.write_text("\n".join(f"row-{i}" for i in range(30)), encoding="utf-8")
    tail = read_log_tail(allocated, max_lines=5)
    assert tail.splitlines() == [f"row-{i}" for i in range(25, 30)]


def test_discovery_write_retries_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows 下 os.replace 遇瞬时 PermissionError 时应重试并最终成功。"""
    path = tmp_path / "engine.json"
    record = EngineDiscovery(
        schema_version=DISCOVERY_SCHEMA_VERSION,
        name=ENGINE_NAME,
        version="0.1.0",
        pid=os.getpid(),
        host="127.0.0.1",
        port=8790,
        url="http://127.0.0.1:8790",
        owner="app",
        started_at=utc_now_iso(),
        log_file=None,
    )
    real_replace = os.replace
    attempts = 0

    def _flaky_replace(src: Any, dst: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("transient lock")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    write_engine_discovery(record, path)
    assert attempts == 3
    assert read_engine_discovery(path) == record


@pytest.mark.skipif(os.name != "nt", reason="Windows nested Job Object test")
def test_windows_nested_job_kills_grandchild_on_outer_close(tmp_path: Path) -> None:
    """关闭外层 Job 句柄时，应穿透内层 Job 终止最底层孙进程。"""
    grandchild_pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "from karakara_runtime.process import WindowsJob\n"
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "inner = WindowsJob.attach(gc.pid)\n"
        f"Path({str(grandchild_pid_file)!r}).write_text(str(gc.pid), encoding='utf-8')\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    outer = WindowsJob.attach(proc.pid)
    assert outer is not None
    try:
        deadline = time.monotonic() + 5.0
        while not grandchild_pid_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert grandchild_pid_file.is_file()
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8"))
        # 关闭外层 Job 句柄（模拟 app 异常退出）
        outer.close()
        proc.wait(timeout=3.0)
        # 验证孙进程也已退出
        check_deadline = time.monotonic() + 3.0
        still_alive = True
        while time.monotonic() < check_deadline:
            res = subprocess.run(
                ["tasklist", "/FI", f"PID eq {grandchild_pid}", "/NH"],
                capture_output=True,
                text=True,
                check=False,
            )
            if str(grandchild_pid) not in res.stdout:
                still_alive = False
                break
            time.sleep(0.05)
        assert not still_alive
    finally:
        outer.close()
        terminate_process_tree(proc)
