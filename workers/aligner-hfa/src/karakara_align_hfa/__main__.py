"""命令行入口：起 uvicorn 服务。

uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys

from karakara_runtime.logging import add_log_file_argument, setup_worker_logging
from karakara_runtime.node import PROTOCOL_VERSION, Capability, Handshake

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
    parser.add_argument(
        "--token",
        default=None,
        help="节点 Bearer token；缺省读 KARAKARA_NODE_TOKEN",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="调试日志")
    add_log_file_argument(parser)
    args = parser.parse_args(argv)

    setup_worker_logging(default="hfa", verbose=args.verbose, log_file=args.log_file)
    token = args.token or os.environ.get("KARAKARA_NODE_TOKEN")
    if args.host not in {"127.0.0.1", "localhost", "::1"} and not token:
        logger.error("非回环节点监听必须显式配置 --token 或 KARAKARA_NODE_TOKEN")
        return 2
    if args.token:
        os.environ["KARAKARA_NODE_TOKEN"] = args.token
    if args.preload:
        try:
            _load_inference()
        except Exception as exc:  # noqa: BLE001 - 顶层入口要把任何加载失败变成退出码
            detail = getattr(exc, "detail", str(exc) or type(exc).__name__)
            logger.error("预加载模型失败：%s", detail)
            return 1
    family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((args.host, args.port))
        sock.listen(128)
        sock.setblocking(False)
        actual_port = int(sock.getsockname()[1])
        handshake = Handshake(
            protocol=PROTOCOL_VERSION,
            capability=str(Capability.ALIGNER),
            backend="hfa",
            port=actual_port,
            pid=os.getpid(),
        )
        print(json.dumps(handshake.to_dict(), ensure_ascii=False), flush=True)
        sys.stdout = sys.stderr
        logger.info("serving on http://%s:%d", args.host, actual_port)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_config=None,
                access_log=False,
                lifespan="off",
            )
        )
        app.state.node_server = server
        server.run(sockets=[sock])
        return 0
    finally:
        try:
            sock.close()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
