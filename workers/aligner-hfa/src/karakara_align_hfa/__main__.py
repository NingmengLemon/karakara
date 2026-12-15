"""命令行入口：起 uvicorn 服务。

uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload
"""

from __future__ import annotations

import argparse
import logging
import os

from karakara_runtime.logging import add_log_file_argument, setup_worker_logging
from karakara_runtime.node import Capability
from karakara_runtime.node_server import run_uvicorn_node

from karakara_align_hfa.inference import _load_inference
from karakara_align_hfa.server import DEFAULT_HOST, DEFAULT_PORT, app

logger = logging.getLogger("karakara.align_hfa")


def main(argv: list[str] | None = None) -> int:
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
    parser.add_argument(
        "--engine-url",
        default=None,
        help="可选：启动后向该 engine 节点面（/v1/nodes/register）主动注册",
    )
    parser.add_argument(
        "--advertise-url",
        default=None,
        help="可选：向 engine 注册时声明的可达 URL（缺省按 host:port 推导）",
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
    return run_uvicorn_node(
        app,
        capability=Capability.ALIGNER,
        backend="hfa",
        host=args.host,
        port=args.port,
        label="hfa aligner node",
        engine_url=args.engine_url or os.environ.get("KARAKARA_ENGINE_URL"),
        token=token,
        advertise_url=args.advertise_url,
    )


if __name__ == "__main__":
    raise SystemExit(main())
