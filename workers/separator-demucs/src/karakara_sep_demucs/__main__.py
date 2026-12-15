"""命令行入口：HTTP 分离节点。

本地节点由宿主拉起时监听回环地址的临时端口，并向 stdout 写一行启动握手；之后所有
请求走 HTTP，stdout 不再输出其他内容。自检与手动调试：

    uv --project workers/separator-demucs run python -m karakara_sep_demucs --info
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from karakara_runtime.logging import add_log_file_argument, setup_worker_logging
from karakara_runtime.node import Capability

from karakara_sep_demucs.backend import (
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    DemucsBackend,
)
from karakara_sep_demucs.server import create_app, run_node

logger = logging.getLogger("karakara.sep_demucs")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="karakara-sep-demucs",
        description="Demucs 分离 worker（由主程序拉起）",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="默认模型名")
    parser.add_argument(
        "--model-dir",
        default=str(DEFAULT_MODEL_DIR),
        help="模型仓库目录（默认指向仓库根的 models/sep/Demucs_Models/v3_v4_repo）",
    )
    parser.add_argument(
        "--device",
        default=None,
        help="默认设备，如 cuda:0 / cpu；缺省交给后端按 CUDA 可用性选，并在降级时告警",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="只打印后端信息后退出（自检用，不需要父进程）",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="监听地址（本地节点默认只监听回环）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="监听端口；0 表示自动分配并在启动握手里报告",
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_worker_logging(default="demucs", verbose=args.verbose, log_file=args.log_file)

    model_dir = Path(args.model_dir) if args.model_dir else None
    backend = DemucsBackend(
        default_model=args.model,
        default_model_dir=model_dir,
        default_device=args.device,
    )

    if args.info:
        payload = backend.info(str(model_dir) if model_dir else None)
        # 自检走 stdout 是给人看的，不启动节点
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0

    token = args.token or os.environ.get("KARAKARA_NODE_TOKEN")
    if args.host not in {"127.0.0.1", "localhost", "::1"} and not token:
        logger.error("非回环节点监听必须显式配置 --token 或 KARAKARA_NODE_TOKEN")
        return 2
    app = create_app(backend, token=token)
    return run_node(
        app,
        capability=Capability.SEPARATOR,
        backend=backend.name,
        host=args.host,
        port=args.port,
        label="demucs separator node",
        engine_url=args.engine_url or os.environ.get("KARAKARA_ENGINE_URL"),
        token=token,
        advertise_url=args.advertise_url,
    )


if __name__ == "__main__":
    raise SystemExit(main())
