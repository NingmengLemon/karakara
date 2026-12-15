"""``karakara-engine`` / ``python -m karakara_engine``：只负责拉起 uvicorn。"""

from __future__ import annotations

import uvicorn
from karakara_runtime.logging import setup_logging

from karakara_engine.app.application import create_app
from karakara_engine.config import Settings


def main() -> None:
    """按 ``KARAKARA_*`` 环境变量启动 engine。"""
    settings = Settings.from_env()
    setup_logging(settings.log_level, tag="engine", log_file=settings.log_file)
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
