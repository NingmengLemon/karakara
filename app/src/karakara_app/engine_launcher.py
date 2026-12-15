"""app 侧的 engine 启动器：区分 app 拉起的 owned engine 与外部 attached engine。

- 地址上已有健康 engine：作为 attached 连接，app 退出时不动它。
- 地址是本机回环但没有 engine：直接执行已同步 venv 的 ``karakara-engine``
  console script 拉起子进程，作为 owned engine；退出时先请求 ``/v1/shutdown``，
  必要时再终止进程树。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from karakara_app.engine_client import EngineError

DEFAULT_STARTUP_TIMEOUT_S = 30.0
DEFAULT_HEALTH_TIMEOUT_S = 0.5
DEFAULT_POLL_INTERVAL_S = 0.1
DEFAULT_SHUTDOWN_TIMEOUT_S = 15.0
DEFAULT_PORT = 8790
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CREATE_NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class EngineSession:
    """一次 app 与 engine 的连接及其归属。"""

    base_url: str
    owned: bool
    process: subprocess.Popen[bytes] | None = None


def default_engine_command() -> list[str]:
    """当前同步环境里的 engine console script；找不到时退回当前解释器 -m。"""
    executable = "karakara-engine.exe" if os.name == "nt" else "karakara-engine"
    candidate = Path(sys.executable).resolve().with_name(executable)
    if candidate.is_file():
        return [str(candidate)]
    found = shutil.which("karakara-engine")
    if found:
        return [found]
    return [sys.executable, "-m", "karakara_engine"]


def normalize_engine_url(url: str) -> str:
    text = url.strip().rstrip("/")
    if not text:
        return f"http://127.0.0.1:{DEFAULT_PORT}"
    return text


def _local_bind_target(base_url: str) -> tuple[str, int] | None:
    """本机回环 http URL 返回 (bind_host, port)；否则返回 None。"""
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.username or parsed.password:
        return None
    if parsed.path not in ("", "/"):
        return None
    host = parsed.hostname
    if host not in _LOOPBACK_HOSTS:
        return None
    port = parsed.port or DEFAULT_PORT
    bind_host = "127.0.0.1" if host == "localhost" else host
    return bind_host, port


class EngineLauncher:
    """探测、必要时启动本机 engine，并管理 owned 会话的退出。"""

    def __init__(
        self,
        *,
        command: Sequence[str] | None = None,
        env: Mapping[str, str] | None = None,
        startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
        health_timeout_s: float = DEFAULT_HEALTH_TIMEOUT_S,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        shutdown_timeout_s: float = DEFAULT_SHUTDOWN_TIMEOUT_S,
        log_file: Path | None = None,
    ) -> None:
        self._command = (
            list(command) if command is not None else default_engine_command()
        )
        self._env = dict(env or {})
        self._startup_timeout_s = startup_timeout_s
        self._health_timeout_s = health_timeout_s
        self._poll_interval_s = poll_interval_s
        self._shutdown_timeout_s = shutdown_timeout_s
        self._log_file = log_file

    def health(self, base_url: str) -> bool:
        try:
            response = requests.get(
                f"{base_url}/v1/health", timeout=self._health_timeout_s
            )
        except requests.RequestException:
            return False
        if not response.ok:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and payload.get("status") == "ok"

    def ensure_running(
        self, url: str, *, existing: EngineSession | None = None
    ) -> EngineSession:
        """返回健康 engine 的会话；已有本机 engine 时复用，否则拉起 owned。"""
        base_url = normalize_engine_url(url)
        if existing is not None and existing.base_url == base_url:
            if self.health(base_url):
                if (
                    not existing.owned
                    or existing.process is None
                    or existing.process.poll() is None
                ):
                    return existing
            if existing.owned:
                self.close(existing)
        if self.health(base_url):
            return EngineSession(base_url=base_url, owned=False)
        target = _local_bind_target(base_url)
        if target is None:
            raise EngineError(
                f"engine 不可用（{base_url}），且该地址不是本机回环，无法自动启动"
            )
        bind_host, port = target
        process = self._spawn(bind_host, port)
        deadline = time.monotonic() + self._startup_timeout_s
        while time.monotonic() < deadline:
            code = process.poll()
            if code is not None:
                log_hint = (
                    f"；日志见 {self._log_file}" if self._log_file is not None else ""
                )
                raise EngineError(f"engine 启动失败（returncode={code}）{log_hint}")
            if self.health(base_url):
                return EngineSession(base_url=base_url, owned=True, process=process)
            time.sleep(self._poll_interval_s)
        self._terminate_process(process)
        raise EngineError(
            f"等待 engine 启动超时（{self._startup_timeout_s:.1f}s）: {base_url}"
        )

    def _spawn(self, bind_host: str, port: int) -> subprocess.Popen[bytes]:
        env = os.environ.copy()
        env.update(self._env)
        env["KARAKARA_ENGINE_HOST"] = bind_host
        env["KARAKARA_ENGINE_PORT"] = str(port)
        stderr: object = None
        log_handle = None
        if self._log_file is not None:
            self._log_file.parent.mkdir(parents=True, exist_ok=True)
            log_handle = self._log_file.open("ab")
            stderr = log_handle
        kwargs: dict[str, object] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": stderr,
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        try:
            popen: Any = subprocess.Popen
            return popen(self._command, **kwargs)
        except OSError as exc:
            raise EngineError(f"无法启动 engine（{self._command[0]}）: {exc}") from exc
        finally:
            if log_handle is not None:
                log_handle.close()

    def close(self, session: EngineSession) -> None:
        """关闭 owned engine；attached engine 保持不动。幂等。"""
        if not session.owned or session.process is None:
            return
        process = session.process
        if process.poll() is None:
            try:
                requests.post(f"{session.base_url}/v1/shutdown", timeout=5.0)
            except requests.RequestException:
                pass
            try:
                process.wait(timeout=self._shutdown_timeout_s)
            except subprocess.TimeoutExpired:
                self._terminate_process(process)
        else:
            process.wait()

    @staticmethod
    def _terminate_process(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            killpg = getattr(os, "killpg", None)
            if callable(killpg):
                try:
                    killpg(process.pid, signal.SIGTERM)
                except OSError:
                    pass
                try:
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
                if process.poll() is None:
                    try:
                        killpg(process.pid, signal.SIGKILL)
                    except OSError:
                        pass
        try:
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
