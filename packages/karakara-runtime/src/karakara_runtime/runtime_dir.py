"""用户级运行时目录、engine 发现文件与日志轮转（仅使用 Python 标准库）。

目录按当前登录用户隔离，支持通过 ``KARAKARA_RUNTIME_DIR`` 与 ``KARAKARA_LOG_DIR``
覆盖以便测试隔离。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DISCOVERY_SCHEMA_VERSION = 1
ENGINE_NAME = "karakara-engine"
DEFAULT_MAX_ENGINE_LOGS = 10
_MAX_PORT = 65535

_WINDOWS_RETRY_ATTEMPTS = 8
_WINDOWS_RETRY_DELAY_S = 0.025


def utc_now_iso() -> str:
    """UTC ISO-8601 字符串，末尾带 ``Z``。"""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def format_http_url(host: str, port: int) -> str:
    """构造 http:// URL，IPv6 字面量自动加方括号。"""
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{display_host}:{port}"


def runtime_dir() -> Path:
    """返回本机运行时状态目录（存放锁文件与 ``engine.json``）。"""
    override = os.environ.get("KARAKARA_RUNTIME_DIR", "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data)
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base / "karakara" / "runtime"
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_runtime:
        return Path(xdg_runtime) / "karakara"
    return Path.home() / ".cache" / "karakara" / "runtime"


def logs_dir() -> Path:
    """返回本机诊断日志目录（存放 ``engine-*.log``）。"""
    override = os.environ.get("KARAKARA_LOG_DIR", "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data)
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base / "karakara" / "logs"
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        return Path(xdg_state) / "karakara" / "logs"
    return Path.home() / ".local" / "state" / "karakara" / "logs"


def engine_lock_path(base: Path | None = None) -> Path:
    return (base if base is not None else runtime_dir()) / "engine.lock"


def launcher_lock_path(base: Path | None = None) -> Path:
    return (base if base is not None else runtime_dir()) / "launcher.lock"


def engine_discovery_path(base: Path | None = None) -> Path:
    return (base if base is not None else runtime_dir()) / "engine.json"


@dataclass(frozen=True)
class EngineDiscovery:
    """``runtime/engine.json`` 中记录的本机 engine 运行时信息。"""

    schema_version: int
    name: str
    version: str
    pid: int
    host: str
    port: int
    url: str
    owner: str
    started_at: str
    log_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "version": self.version,
            "pid": self.pid,
            "host": self.host,
            "port": self.port,
            "url": self.url,
            "owner": self.owner,
            "started_at": self.started_at,
            "log_file": self.log_file,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> EngineDiscovery | None:
        schema_version = payload.get("schema_version")
        name = payload.get("name")
        version = payload.get("version")
        pid = payload.get("pid")
        host = payload.get("host")
        port = payload.get("port")
        url = payload.get("url")
        owner = payload.get("owner")
        started_at = payload.get("started_at")
        log_file = payload.get("log_file")
        if schema_version != DISCOVERY_SCHEMA_VERSION:
            return None
        if name != ENGINE_NAME or not isinstance(version, str):
            return None
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return None
        if not isinstance(host, str) or not host:
            return None
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= _MAX_PORT
        ):
            return None
        if not isinstance(url, str) or not url:
            return None
        if not isinstance(owner, str) or not owner:
            return None
        if not isinstance(started_at, str) or not started_at:
            return None
        if log_file is not None and not isinstance(log_file, str):
            return None
        return cls(
            schema_version=schema_version,
            name=name,
            version=version,
            pid=pid,
            host=host,
            port=port,
            url=url.rstrip("/"),
            owner=owner,
            started_at=started_at,
            log_file=log_file,
        )


def _retry_windows_fs(action: Any) -> None:
    """Windows 上对瞬时 ``PermissionError``（读占用/杀毒扫描）做短退避重试。"""
    for attempt in range(_WINDOWS_RETRY_ATTEMPTS):
        try:
            action()
            return
        except PermissionError:
            if attempt == _WINDOWS_RETRY_ATTEMPTS - 1:
                raise
            time.sleep(_WINDOWS_RETRY_DELAY_S)


def read_engine_discovery(path: Path | None = None) -> EngineDiscovery | None:
    target = path if path is not None else engine_discovery_path()
    raw_box: list[str] = []
    try:
        _retry_windows_fs(lambda: raw_box.append(target.read_text(encoding="utf-8")))
    except OSError:
        return None
    if not raw_box:
        return None
    try:
        payload = json.loads(raw_box[0])
    except ValueError:
        return None
    if not isinstance(payload, Mapping):
        return None
    return EngineDiscovery.from_dict(payload)


def write_engine_discovery(record: EngineDiscovery, path: Path | None = None) -> Path:
    """以同目录临时文件 + ``os.replace`` 原子写出 ``engine.json``。"""
    target = path if path is not None else engine_discovery_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    content = json.dumps(record.to_dict(), ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(content, encoding="utf-8")
        _retry_windows_fs(lambda: os.replace(tmp, target))
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return target


def remove_engine_discovery_if_owned(pid: int, path: Path | None = None) -> bool:
    """仅当 ``engine.json`` 里的 ``pid`` 等于给定值时才删除，避免误删新实例。"""
    target = path if path is not None else engine_discovery_path()
    current = read_engine_discovery(target)
    if current is None or current.pid != pid:
        return False
    try:
        _retry_windows_fs(lambda: target.unlink(missing_ok=True))
    except OSError:
        return False
    return True


def rotate_engine_logs(
    directory: Path | None = None,
    *,
    keep: int = DEFAULT_MAX_ENGINE_LOGS,
) -> None:
    """清理过旧的 ``engine-*.log``，最多保留 ``keep`` 份；并发删除或被占用文件跳过。"""
    root = directory if directory is not None else logs_dir()
    if not root.is_dir():
        return
    entries: list[tuple[float, Path]] = []
    for candidate in root.glob("engine-*.log"):
        try:
            stat = candidate.stat()
        except OSError:
            continue
        if candidate.is_file():
            entries.append((stat.st_mtime, candidate))
    entries.sort(key=lambda item: item[0], reverse=True)
    for _, stale in entries[max(0, keep) :]:
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            pass


def allocate_engine_log_file(
    *,
    directory: Path | None = None,
    max_files: int = DEFAULT_MAX_ENGINE_LOGS,
) -> Path:
    """分配一份新的 owned engine 日志路径并轮转旧日志。"""
    root = directory if directory is not None else logs_dir()
    root.mkdir(parents=True, exist_ok=True)
    rotate_engine_logs(root, keep=max(0, max_files - 1))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for seq in range(1000):
        suffix = "" if seq == 0 else f"-{seq}"
        candidate = root / f"engine-{stamp}-{os.getpid()}{suffix}.log"
        if not candidate.exists():
            return candidate
    return root / f"engine-{stamp}-{os.getpid()}-{time.time_ns()}.log"


def read_log_tail(
    path: Path | str | None,
    *,
    max_lines: int = 20,
    max_bytes: int = 4096,
) -> str:
    """读取日志文件尾部摘要（用于启动失败提示），读取失败返回空串。"""
    if path is None:
        return ""
    target = Path(path)
    try:
        with target.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(0, size - max_bytes)
            handle.seek(start)
            raw = handle.read(max_bytes)
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])
