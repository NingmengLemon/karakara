"""``karakara-engine`` / ``python -m karakara_engine``：只负责拉起 uvicorn。"""

from __future__ import annotations

import logging
import os

import uvicorn
from karakara_runtime.logging import setup_logging

from karakara_engine.app.application import create_app
from karakara_engine.config import Settings

logger = logging.getLogger(__name__)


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


def main() -> None:
    """按 ``KARAKARA_*`` 环境变量启动 engine。"""
    settings = Settings.from_env()
    setup_logging(settings.log_level, tag="engine", log_file=settings.log_file)
    _warn_if_multi_worker_env()
    app = create_app(settings=settings)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level,
        )
    )
    app.state.uvicorn_server = server
    server.run()


if __name__ == "__main__":
    main()
