"""命令行入口：起 uvicorn 服务。

uv --project workers/aligner-qwen3 run python -m karakara_align_qwen3
"""

from __future__ import annotations

import argparse
from pathlib import Path

import torch
import uvicorn
from karakara_runtime.logging import add_log_file_argument, setup_worker_logging
from qwen_asr import Qwen3ForcedAligner

from karakara_align_qwen3 import server

logger = server.logger
DEFAULT_HOST = server.DEFAULT_HOST
DEFAULT_PORT = server.DEFAULT_PORT
MODEL_PATH = server.MODEL_PATH


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Qwen3-ForcedAligner HTTP 服务（与 karakara --aligner-url 对接）"
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"监听地址（默认 {DEFAULT_HOST}；跨机访问才用 0.0.0.0，注意服务无鉴权）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"监听端口（默认 {DEFAULT_PORT}，与 karakara 的默认值一致）",
    )
    parser.add_argument("--model", default=str(MODEL_PATH), help="模型目录")
    parser.add_argument("--device", default=None, help="推理设备，如 cuda:0 / cpu")
    parser.add_argument("--verbose", "-v", action="store_true", help="调试日志")
    add_log_file_argument(parser)
    args = parser.parse_args(argv)

    setup_worker_logging("qwen3", verbose=args.verbose, log_file=args.log_file)

    model_path = Path(args.model)
    if not model_path.is_dir():
        raise SystemExit(f"模型目录不存在: {model_path}")

    device = server._pick_device(args.device)
    dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32

    logger.info("loading model from %s on %s ...", model_path, device)
    # 模型实例挂在 server 模块上：路由读的就是它那份引用（current_aligner）。
    server._aligner = Qwen3ForcedAligner.from_pretrained(
        str(model_path),
        dtype=dtype,
        device_map=device,
    )
    logger.info("model loaded successfully on %s", device)

    logger.info("serving on http://%s:%d", args.host, args.port)
    uvicorn.run(server.app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
