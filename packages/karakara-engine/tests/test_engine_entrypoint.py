"""``karakara_engine.__main__`` 的单实例锁、动态端口回退、握手与发现文件集成测试。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests
from karakara_runtime.process import terminate_process_tree
from karakara_runtime.runtime_dir import engine_discovery_path, read_engine_discovery


def _base_env(runtime_dir: Path, temp_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("KARAKARA_"):
            env.pop(key, None)
    env["KARAKARA_RUNTIME_DIR"] = str(runtime_dir)
    env["KARAKARA_TEMP_DIR"] = str(temp_dir)
    env["KARAKARA_ENGINE_HOST"] = "127.0.0.1"
    env["KARAKARA_ENGINE_HANDSHAKE"] = "1"
    return env


def _wait_health(url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            resp = requests.get(f"{url}/v1/health", timeout=1.0)
            if resp.status_code == 200 and resp.json().get("status") == "ok":
                return
        except requests.RequestException:
            pass
        time.sleep(0.05)
    raise AssertionError(f"engine 未在 {timeout_s}s 内就绪: {url}")


def test_engine_handshake_dynamic_port_manifest_discovery_and_single_instance(
    tmp_path: Path,
) -> None:
    rt = tmp_path / "runtime"
    env = _base_env(rt, tmp_path / "temp")
    env["KARAKARA_ENGINE_PORT"] = "0"
    env["KARAKARA_ENGINE_OWNER"] = "app"
    env["KARAKARA_ENGINE_LOG_PATH"] = str(tmp_path / "engine.log")

    proc = subprocess.Popen(
        [sys.executable, "-m", "karakara_engine"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        proc.stdout.close()
        handshake = json.loads(line)
        assert handshake["name"] == "karakara-engine"
        # Windows uv venv 的 python.exe 是 shim，实际进程 PID 在其子进程里。
        assert isinstance(handshake["pid"], int) and handshake["pid"] > 0
        assert handshake["port"] > 0
        url = handshake["url"]
        _wait_health(url)

        manifest = requests.get(f"{url}/v1/engine_manifest", timeout=3.0).json()
        assert manifest["port"] == handshake["port"]

        discovery = read_engine_discovery(engine_discovery_path(rt))
        assert discovery is not None
        assert discovery.pid == handshake["pid"]
        assert discovery.port == handshake["port"]
        assert discovery.url == url
        assert discovery.owner == "app"
        assert discovery.log_file == str(tmp_path / "engine.log")

        # 第二个实例在同一 KARAKARA_RUNTIME_DIR 下应被单实例锁拒绝。
        second = subprocess.run(
            [sys.executable, "-m", "karakara_engine"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=15.0,
            check=False,
        )
        assert second.returncode == 2

        shutdown = requests.post(f"{url}/v1/shutdown", timeout=3.0)
        assert shutdown.status_code == 202
        assert proc.wait(timeout=15.0) == 0
        assert not engine_discovery_path(rt).exists()
    finally:
        terminate_process_tree(proc)


def test_engine_port_fallback_and_strict_port_conflict(tmp_path: Path) -> None:
    occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    occupier.bind(("127.0.0.1", 0))
    occupier.listen(1)
    busy_port = int(occupier.getsockname()[1])
    try:
        # 不开 fallback：严格失败
        strict_env = _base_env(tmp_path / "rt_strict", tmp_path / "tmp_strict")
        strict_env["KARAKARA_ENGINE_PORT"] = str(busy_port)
        strict_env["KARAKARA_ENGINE_PORT_FALLBACK"] = "0"
        strict = subprocess.run(
            [sys.executable, "-m", "karakara_engine"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=strict_env,
            timeout=15.0,
            check=False,
        )
        assert strict.returncode != 0

        # 开启 fallback：自动改绑到其他空闲端口
        fb_rt = tmp_path / "rt_fb"
        fb_env = _base_env(fb_rt, tmp_path / "tmp_fb")
        fb_env["KARAKARA_ENGINE_PORT"] = str(busy_port)
        fb_env["KARAKARA_ENGINE_PORT_FALLBACK"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "karakara_engine"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=fb_env,
        )
        try:
            assert proc.stdout is not None
            handshake = json.loads(proc.stdout.readline())
            proc.stdout.close()
            assert handshake["port"] != busy_port
            _wait_health(handshake["url"])
            requests.post(f"{handshake['url']}/v1/shutdown", timeout=3.0)
            assert proc.wait(timeout=15.0) == 0
        finally:
            terminate_process_tree(proc)
    finally:
        occupier.close()
