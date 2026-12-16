"""app 侧的 engine 启动器：单实例发现、动态端口握手、归属管理与孤儿防护。

- 自动本机模式（``url=""``）：优先读取 ``runtime/engine.json`` 探活并校验 manifest
  身份；无可用实例时在 ``launcher.lock`` 保护下拉起 owned engine（优先 8790，冲突时
  回退动态端口）。
- 指定地址模式（``url="http://..."``）：优先连接该地址；若不健康且为回环地址且本机
  没有其他 engine 持锁，则按该精确端口拉起 owned engine。
- Windows 下使用嵌套友好的 Job Object（``KILL_ON_JOB_CLOSE``），确保 app 退出或崩溃
  时 owned engine 与其拉起的计算节点进程树全部回收。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from urllib.parse import urlsplit

import requests
from karakara_runtime.process import (
    CREATE_NO_WINDOW,
    FileLock,
    FileLockCancelled,
    FileLockTimeout,
    WindowsJob,
    split_command,
    terminate_process_tree,
)
from karakara_runtime.runtime_dir import (
    ENGINE_NAME,
    allocate_engine_log_file,
    engine_discovery_path,
    engine_lock_path,
    format_http_url,
    launcher_lock_path,
    read_engine_discovery,
    read_log_tail,
)

from karakara_app.engine.client import EngineError

logger = logging.getLogger(__name__)

DEFAULT_STARTUP_TIMEOUT_S = 30.0
DEFAULT_HEALTH_TIMEOUT_S = 0.5
DEFAULT_POLL_INTERVAL_S = 0.05
DEFAULT_SHUTDOWN_GRACE_S = 15.0
DEFAULT_PORT = 8790
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class EngineExecutableMissing(EngineError):
    """找不到 karakara-engine 可执行入口。"""


class EngineLockTimeout(EngineError):
    """等待 launcher.lock 超时。"""


class EngineLaunchCancelled(EngineError):
    """等待 engine 启动期间被取消。"""


@dataclass(frozen=True)
class EngineSession:
    """一次 app 与 engine 的连接及其归属。"""

    base_url: str
    owned: bool
    process: subprocess.Popen[bytes] | None = None
    job: WindowsJob | None = None
    log_file: Path | None = None
    shutdown_grace_s: float | None = None


def default_engine_command() -> list[str]:
    """按确定顺序定位 engine 可执行入口，不调用 uv。"""
    explicit = os.environ.get("KARAKARA_ENGINE_CMD", "").strip()
    if explicit:
        tokens = split_command(explicit)
        if tokens:
            return list(tokens)

    executable = "karakara-engine.exe" if os.name == "nt" else "karakara-engine"
    if getattr(sys, "frozen", False):
        bundled = Path(sys.executable).with_name(executable)
        if bundled.is_file():
            return [str(bundled)]
        raise EngineExecutableMissing(
            f"找不到随包 engine 可执行文件: {bundled}；请重新安装应用。"
        )

    # 先查不 resolve() 的同级目录，避免 venv symlink 跳出 .venv。
    sibling = Path(sys.executable).with_name(executable)
    if sibling.is_file():
        return [str(sibling)]
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    prefix_candidate = Path(sys.prefix) / scripts_dir / executable
    if prefix_candidate.is_file():
        return [str(prefix_candidate)]
    found = shutil.which("karakara-engine")
    if found:
        return [found]
    return [sys.executable, "-m", "karakara_engine"]


def normalize_engine_url(url: str) -> str:
    """规范化显式配置的 URL；空串保持为空串（代表自动本机模式）。"""
    return url.strip().rstrip("/")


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


def _extract_shutdown_grace_s(manifest: Mapping[str, Any] | None) -> float | None:
    if not isinstance(manifest, Mapping):
        return None
    defaults = manifest.get("defaults")
    if not isinstance(defaults, Mapping):
        return None
    value = defaults.get("shutdown_grace_s")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def _validate_command_exists(command: Sequence[str]) -> None:
    if not command:
        raise EngineExecutableMissing("engine 启动命令为空")
    first = command[0]
    if os.path.sep in first or (os.path.altsep and os.path.altsep in first):
        if not Path(first).is_file():
            raise EngineExecutableMissing(
                f"找不到 engine 可执行入口: {first}；请确认环境已同步（uv sync）。"
            )
    elif shutil.which(first) is None and not Path(first).is_file():
        raise EngineExecutableMissing(
            f"找不到 engine 可执行入口: {first}；请确认环境已同步（uv sync）。"
        )


def _read_handshake_line(
    stream: Any,
    *,
    deadline: float,
    cancel: Any = None,
) -> str | None:
    """在后台读线程读取一行握手 JSON，支持总超时与取消。"""
    queue: Queue[str | None] = Queue(maxsize=1)

    def _reader() -> None:
        try:
            raw = stream.readline()
            if not raw:
                queue.put(None)
                return
            text = (
                raw.decode("utf-8", errors="replace")
                if isinstance(raw, bytes)
                else str(raw)
            )
            queue.put(text)
        except Exception:  # noqa: BLE001 - 读线程不能把异常抛给解释器
            queue.put(None)

    threading.Thread(
        target=_reader, name="karakara-engine-handshake", daemon=True
    ).start()
    while True:
        if cancel is not None and cancel.is_cancelled():
            raise EngineLaunchCancelled("启动 engine 已取消")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("等待 engine 启动握手超时")
        try:
            return queue.get(timeout=min(0.05, remaining))
        except Empty:
            continue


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
        shutdown_timeout_s: float | None = None,
        log_file: Path | None = None,
        runtime_base: Path | None = None,
        logs_base: Path | None = None,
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
        self._runtime_base = runtime_base
        self._logs_base = logs_base

    def probe_engine(self, base_url: str) -> dict[str, Any] | None:
        """双步身份校验：``/v1/health`` 存活且 ``/v1/engine_manifest`` 确认为 karakara-engine。"""
        url = base_url.rstrip("/")
        try:
            health_resp = requests.get(
                f"{url}/v1/health", timeout=self._health_timeout_s
            )
        except requests.RequestException:
            return None
        if not health_resp.ok:
            return None
        try:
            health_payload = health_resp.json()
        except ValueError:
            return None
        if not isinstance(health_payload, dict) or health_payload.get("status") != "ok":
            return None

        try:
            manifest_resp = requests.get(
                f"{url}/v1/engine_manifest", timeout=max(self._health_timeout_s, 1.0)
            )
        except requests.RequestException:
            return None
        if not manifest_resp.ok:
            return None
        try:
            manifest = manifest_resp.json()
        except ValueError:
            return None
        if not isinstance(manifest, dict) or manifest.get("name") != ENGINE_NAME:
            return None
        return manifest

    def health(self, base_url: str) -> bool:
        """返回 ``base_url`` 上是否有合法且健康的 karakara-engine。"""
        return self.probe_engine(base_url) is not None

    def ensure_running(
        self,
        url: str = "",
        *,
        existing: EngineSession | None = None,
        cancel: Any = None,
    ) -> EngineSession:
        """返回健康 engine 的会话；自动模式优先发现复用，缺失时持锁拉起 owned。"""
        if cancel is not None and cancel.is_cancelled():
            raise EngineLaunchCancelled("启动 engine 前已取消")

        configured = normalize_engine_url(url)
        auto_mode = configured == ""

        if existing is not None and (auto_mode or existing.base_url == configured):
            manifest = self.probe_engine(existing.base_url)
            if manifest is not None and (
                not existing.owned
                or existing.process is None
                or existing.process.poll() is None
            ):
                return existing

        if not auto_mode:
            manifest = self.probe_engine(configured)
            if manifest is not None:
                return EngineSession(
                    base_url=configured,
                    owned=False,
                    shutdown_grace_s=_extract_shutdown_grace_s(manifest),
                )
            target = _local_bind_target(configured)
            if target is None:
                raise EngineError(
                    f"engine 不可用（{configured}），且该地址不是本机回环，无法自动启动"
                )
            return self._ensure_with_lock(
                configured=configured,
                bind_host=target[0],
                port=target[1],
                allow_fallback=False,
                cancel=cancel,
            )

        return self._ensure_with_lock(
            configured="",
            bind_host="127.0.0.1",
            port=DEFAULT_PORT,
            allow_fallback=True,
            cancel=cancel,
        )

    def _ensure_with_lock(
        self,
        *,
        configured: str,
        bind_host: str,
        port: int,
        allow_fallback: bool,
        cancel: Any,
    ) -> EngineSession:
        lock = FileLock(launcher_lock_path(self._runtime_base))
        try:
            lock.acquire(
                timeout_s=self._startup_timeout_s + 5.0,
                poll_interval_s=0.05,
                cancel=cancel,
            )
        except FileLockCancelled as exc:
            raise EngineLaunchCancelled("等待启动器锁时已取消") from exc
        except FileLockTimeout as exc:
            raise EngineLockTimeout(
                f"等待启动器锁超时（{lock.path}）；可能有另一窗口正在启动 engine"
            ) from exc

        try:
            if configured:
                manifest = self.probe_engine(configured)
                if manifest is not None:
                    return EngineSession(
                        base_url=configured,
                        owned=False,
                        shutdown_grace_s=_extract_shutdown_grace_s(manifest),
                    )
                self._reject_if_other_engine_locked(configured)
            else:
                discovered = read_engine_discovery(
                    engine_discovery_path(self._runtime_base)
                )
                if discovered is not None:
                    manifest = self.probe_engine(discovered.url)
                    if manifest is not None:
                        return EngineSession(
                            base_url=discovered.url,
                            owned=False,
                            log_file=(
                                Path(discovered.log_file)
                                if discovered.log_file
                                else None
                            ),
                            shutdown_grace_s=_extract_shutdown_grace_s(manifest),
                        )

            return self._spawn_and_wait(
                bind_host=bind_host,
                port=port,
                allow_fallback=allow_fallback,
                cancel=cancel,
            )
        finally:
            lock.release()

    def _reject_if_other_engine_locked(self, requested_url: str) -> None:
        probe_lock = FileLock(engine_lock_path(self._runtime_base))
        if probe_lock.try_acquire():
            probe_lock.release()
            return
        discovered = read_engine_discovery(engine_discovery_path(self._runtime_base))
        if discovered is not None:
            raise EngineError(
                f"指定地址 {requested_url} 不可用，且本机已有另一个 karakara-engine "
                f"正在运行（pid={discovered.pid}, url={discovered.url}）；"
                f"为避免重复持池，请改连该地址或留空使用自动模式。"
            )
        raise EngineError(
            f"指定地址 {requested_url} 不可用，且本机已有另一个 karakara-engine "
            f"持有单实例锁（{probe_lock.path}）。"
        )

    def _spawn_and_wait(
        self,
        *,
        bind_host: str,
        port: int,
        allow_fallback: bool,
        cancel: Any,
    ) -> EngineSession:
        _validate_command_exists(self._command)
        log_file = (
            self._log_file
            if self._log_file is not None
            else allocate_engine_log_file(directory=self._logs_base)
        )
        process, job = self._spawn(
            bind_host=bind_host,
            port=port,
            allow_fallback=allow_fallback,
            log_file=log_file,
        )
        deadline = time.monotonic() + self._startup_timeout_s
        try:
            actual_url = self._read_handshake_url(
                process,
                fallback_url=format_http_url(bind_host, port),
                deadline=deadline,
                cancel=cancel,
                log_file=log_file,
            )
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_cancelled():
                    raise EngineLaunchCancelled("等待 engine 就绪期间已取消")
                code = process.poll()
                if code is not None:
                    raise self._startup_exit_error(code, log_file)
                manifest = self.probe_engine(actual_url)
                if manifest is not None:
                    return EngineSession(
                        base_url=actual_url,
                        owned=True,
                        process=process,
                        job=job,
                        log_file=log_file,
                        shutdown_grace_s=_extract_shutdown_grace_s(manifest),
                    )
                time.sleep(self._poll_interval_s)
            raise EngineError(
                f"等待 engine 启动超时（{self._startup_timeout_s:.1f}s）: "
                f"{actual_url}{self._format_log_suffix(log_file)}"
            )
        except BaseException:
            terminate_process_tree(process, job)
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            raise

    @staticmethod
    def _format_log_suffix(log_file: Path) -> str:
        tail = read_log_tail(log_file)
        if tail:
            return f"\n最近日志（{log_file}）:\n{tail}"
        return f"（日志见 {log_file}）"

    def _read_handshake_url(
        self,
        process: subprocess.Popen[bytes],
        *,
        fallback_url: str,
        deadline: float,
        cancel: Any,
        log_file: Path,
    ) -> str:
        stream = process.stdout
        if stream is None:
            return fallback_url
        while True:
            try:
                line = _read_handshake_line(stream, deadline=deadline, cancel=cancel)
            except TimeoutError as exc:
                raise EngineError(f"{exc}{self._format_log_suffix(log_file)}") from exc
            if line is None:
                try:
                    stream.close()
                except OSError:
                    pass
                code = process.poll()
                if code is not None:
                    raise self._startup_exit_error(code, log_file)
                return fallback_url
            stripped = line.strip()
            if not stripped:
                continue
            try:
                payload = json.loads(stripped)
            except ValueError:
                logger.warning("忽略 engine stdout 非 JSON 噪声行: %r", stripped[:200])
                continue
            if (
                isinstance(payload, dict)
                and payload.get("name") == ENGINE_NAME
                and isinstance(payload.get("pid"), int)
                and not isinstance(payload.get("pid"), bool)
                and payload["pid"] > 0
                and isinstance(payload.get("url"), str)
                and payload["url"]
            ):
                try:
                    stream.close()
                except OSError:
                    pass
                return payload["url"].rstrip("/")
            logger.warning("忽略不匹配的 engine stdout JSON 行: %r", stripped[:200])

    @staticmethod
    def _startup_exit_error(code: int, log_file: Path) -> EngineError:
        return EngineError(
            f"engine 启动失败（returncode={code}）{EngineLauncher._format_log_suffix(log_file)}"
        )

    def _spawn(
        self,
        *,
        bind_host: str,
        port: int,
        allow_fallback: bool,
        log_file: Path,
    ) -> tuple[subprocess.Popen[bytes], WindowsJob | None]:
        env = os.environ.copy()
        env.update(self._env)
        env["KARAKARA_ENGINE_HOST"] = bind_host
        env["KARAKARA_ENGINE_PORT"] = str(port)
        env["KARAKARA_ENGINE_PORT_FALLBACK"] = "1" if allow_fallback else "0"
        env["KARAKARA_ENGINE_HANDSHAKE"] = "1"
        env["KARAKARA_ENGINE_OWNER"] = "app"
        env["KARAKARA_ENGINE_LOG_PATH"] = str(log_file)
        if self._runtime_base is not None:
            env["KARAKARA_RUNTIME_DIR"] = str(self._runtime_base)
        if self._logs_base is not None:
            env["KARAKARA_LOG_DIR"] = str(self._logs_base)
        # 不设置 KARAKARA_LOG_FILE，避免 StreamHandler(stderr) 与 FileHandler 双写同一文件。

        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_handle = log_file.open("ab")
        kwargs: dict[str, object] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": log_handle,
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        try:
            popen: Any = subprocess.Popen
            process: subprocess.Popen[bytes] = popen(self._command, **kwargs)
        except OSError as exc:
            raise EngineError(f"无法启动 engine（{self._command[0]}）: {exc}") from exc
        finally:
            log_handle.close()

        job = WindowsJob.attach(process.pid) if os.name == "nt" else None
        return process, job

    def close(self, session: EngineSession, *, send_shutdown: bool = True) -> None:
        """关闭 owned engine；attached engine 保持不动。幂等。"""
        if not session.owned or session.process is None:
            return
        process = session.process
        wait_budget = (
            self._shutdown_timeout_s
            if self._shutdown_timeout_s is not None
            else (session.shutdown_grace_s or DEFAULT_SHUTDOWN_GRACE_S) + 5.0
        )
        try:
            if process.poll() is None:
                if send_shutdown:
                    try:
                        requests.post(f"{session.base_url}/v1/shutdown", timeout=5.0)
                    except requests.RequestException:
                        pass
                try:
                    process.wait(timeout=wait_budget)
                except subprocess.TimeoutExpired:
                    terminate_process_tree(process, session.job)
            else:
                process.wait()
        finally:
            if session.job is not None:
                session.job.close()
