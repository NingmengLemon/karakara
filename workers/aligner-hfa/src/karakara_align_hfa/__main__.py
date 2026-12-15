"""命令行入口：起 uvicorn 服务。

uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload
"""

from __future__ import annotations

import argparse
import logging

from karakara_runtime.logging import add_log_file_argument, setup_worker_logging

from karakara_align_hfa.inference import _load_inference
from karakara_align_hfa.server import DEFAULT_HOST, DEFAULT_PORT, app

logger = logging.getLogger("karakara.align_hfa")


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(description="HubertFA 对齐服务（歌声专用）")
    parser.add_argument("--host", default=DEFAULT_HOST, help="监听地址")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口")
    parser.add_argument(
        "--preload",
        action="store_true",
        help="启动时就把模型加载好（否则首次请求才加载）",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="调试日志")
    add_log_file_argument(parser)
    args = parser.parse_args(argv)

    setup_worker_logging(default="hfa", verbose=args.verbose, log_file=args.log_file)
    if args.preload:
        try:
            _load_inference()
        except Exception as exc:  # noqa: BLE001 - 顶层入口要把任何加载失败变成退出码
            detail = getattr(exc, "detail", str(exc) or type(exc).__name__)
            logger.error("预加载模型失败：%s", detail)
            return 1
    logger.info("serving on http://%s:%d", args.host, args.port)
    server = uvicorn.Server(
        uvicorn.Config(app, host=args.host, port=args.port, log_level="info")
    )
    app.state.node_server = server
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
