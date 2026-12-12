"""``karakara-engine`` / ``python -m karakara_engine``：只负责拉起 uvicorn。"""

from __future__ import annotations

import uvicorn

from karakara_engine.app.application import create_app
from karakara_engine.config import Settings


def main() -> None:
    """按 ``KARAKARA_*`` 环境变量启动 engine。"""
    settings = Settings.from_env()
    uvicorn.run(
        create_app(settings=settings),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
    )


if __name__ == "__main__":
    main()
