"""``karakara-engine`` / ``python -m karakara_engine``：单实例锁、端口绑定与 uvicorn 启动。"""

from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import socket
import sys

import uvicorn
from karakara_runtime.logging import setup_logging
from karakara_runtime.process import FileLock
from karakara_runtime.runtime_dir import (
    DISCOVERY_SCHEMA_VERSION,
    ENGINE_NAME,
    EngineDiscovery,
    engine_lock_path,
    format_http_url,
    read_engine_discovery,
    remove_engine_discovery_if_owned,
    utc_now_iso,
    write_engine_discovery,
)

from karakara_engine import __version__
from karakara_engine.app.application import create_app
from karakara_engine.config import Settings, _env_bool

logger = logging.getLogger(__name__)

_WIN_EACCES_RESERVED = 10013


def _warn_if_multi_worker_env() -> None:
    """engine 的资源池在进程内，多 uvicorn worker 会导致重复持池。"""
    for env_name in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        try:
            count = int(raw)
        except ValueError:
            continue
        if count > 1:
            logger.warning(
                "检测到 %s=%d：karakara-engine 必须以单 uvicorn worker 运行，"
                "多进程会各自持有一份计算池与显存占用。",
                env_name,
                count,
            )


def _bind_control_socket(
    host: str, port: int, *, allow_fallback: bool
) -> tuple[socket.socket, int]:
    """绑定控制面回环 socket；``port == 0`` 或 ``allow_fallback`` 时允许回退动态端口。"""
    bind_host = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET

    def _try_bind(target_port: int) -> tuple[socket.socket, int]:
        sock = socket.socket(family, socket.SOCK_STREAM)
        if os.name == "nt":
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind_host, target_port))
            sock.listen(128)
            sock.setblocking(False)
            return sock, int(sock.getsockname()[1])
        except BaseException:
            sock.close()
            raise

    if port == 0:
        return _try_bind(0)
    try:
        return _try_bind(port)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        is_port_conflict = (
            exc.errno in {errno.EADDRINUSE, errno.EACCES}
            or winerror == _WIN_EACCES_RESERVED
        )
        if allow_fallback and is_port_conflict:
            logger.info(
                "首选端口 %s:%d 不可用（%s），回退到系统分配端口",
                bind_host,
                port,
                exc,
            )
            return _try_bind(0)
        if winerror == _WIN_EACCES_RESERVED:
            logger.error(
                "无法绑定 %s:%d（WinError 10013：可能落在 Windows Hyper-V/WinNAT "
                "动态保留端口区间）；请更换 KARAKARA_ENGINE_PORT 或开启 "
                "KARAKARA_ENGINE_PORT_FALLBACK=1。",
                bind_host,
                port,
            )
        else:
            logger.error("无法绑定 %s:%d: %s", bind_host, port, exc)
        raise


def _redirect_stdout_to_stderr() -> None:
    """写完握手行后重定向底层 fd 1 到 stderr，防止管道关闭后触发 BrokenPipeError。"""
    try:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    except (AttributeError, OSError):
        pass
    sys.stdout = sys.stderr


def main(argv: list[str] | None = None) -> int:
    """按 ``KARAKARA_*`` 环境变量启动 engine。"""
    parser = argparse.ArgumentParser(
        prog="karakara-engine",
        description="karakara 本地计算引擎服务",
    )
    parser.add_argument(
        "--no-single-instance",
        action="store_true",
        help="禁用用户级 engine.lock 单实例锁（仅用于开发调试多实例）",
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    setup_logging(settings.log_level, tag="engine", log_file=settings.log_file)
    _warn_if_multi_worker_env()

    instance_lock: FileLock | None = None
    if not args.no_single_instance:
        instance_lock = FileLock(engine_lock_path())
        if not instance_lock.try_acquire():
            existing = read_engine_discovery()
            if existing is not None:
                logger.error(
                    "已有本机 karakara-engine 正在运行（pid=%d, url=%s）；"
                    "请复用该实例，或指定独立的 KARAKARA_RUNTIME_DIR。",
                    existing.pid,
                    existing.url,
                )
            else:
                logger.error(
                    "已有本机 karakara-engine 持有单实例锁（%s）；"
                    "请稍后重试或指定独立的 KARAKARA_RUNTIME_DIR。",
                    instance_lock.path,
                )
            return 2

    sock: socket.socket | None = None
    pid = os.getpid()
    discovery_written = False
    try:
        try:
            sock, actual_port = _bind_control_socket(
                settings.host,
                settings.port,
                allow_fallback=settings.port_fallback,
            )
        except OSError:
            return 1

        bind_host = "127.0.0.1" if settings.host == "localhost" else settings.host
        url = format_http_url(bind_host, actual_port)
        app = create_app(settings=settings)
        app.state.actual_port = actual_port

        handshake_mode = _env_bool("KARAKARA_ENGINE_HANDSHAKE", False)
        owner = (
            os.environ.get("KARAKARA_ENGINE_OWNER", "external").strip() or "external"
        )
        log_path_env = os.environ.get("KARAKARA_ENGINE_LOG_PATH", "").strip()
        log_file = settings.log_file or log_path_env or None

        if not args.no_single_instance:
            write_engine_discovery(
                EngineDiscovery(
                    schema_version=DISCOVERY_SCHEMA_VERSION,
                    name=ENGINE_NAME,
                    version=__version__,
                    pid=pid,
                    host=bind_host,
                    port=actual_port,
                    url=url,
                    owner=owner,
                    started_at=utc_now_iso(),
                    log_file=log_file,
                )
            )
            discovery_written = True

        if handshake_mode:
            handshake = {
                "schema_version": DISCOVERY_SCHEMA_VERSION,
                "name": ENGINE_NAME,
                "pid": pid,
                "host": bind_host,
                "port": actual_port,
                "url": url,
            }
            print(json.dumps(handshake, ensure_ascii=False), flush=True)
            _redirect_stdout_to_stderr()
            config = uvicorn.Config(
                app,
                log_config=None,
                access_log=False,
            )
        else:
            config = uvicorn.Config(
                app,
                host=bind_host,
                port=actual_port,
                log_level=settings.log_level,
            )

        server = uvicorn.Server(config)
        app.state.uvicorn_server = server
        server.run(sockets=[sock])
        return 0
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if discovery_written:
            remove_engine_discovery_if_owned(pid)
        if instance_lock is not None:
            instance_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
