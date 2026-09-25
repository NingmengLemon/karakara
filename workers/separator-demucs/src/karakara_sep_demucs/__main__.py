"""命令行入口：常驻子进程 + stdin/stdout 行分隔 JSON 协议。

一般不需要手动运行（父进程 ``SubprocessStemSeparator`` 会用 ``uv --project`` 拉起它）。
自检与手动调试：

    uv --project workers/separator-demucs run python -m karakara_sep_demucs --info
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from karakara_runtime.logging import add_log_file_argument, setup_worker_logging
from karakara_runtime.protocol import separator_handler, serve

from karakara_sep_demucs.backend import (
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    DemucsBackend,
)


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
    parser.add_argument("--verbose", "-v", action="store_true", help="调试日志")
    add_log_file_argument(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_worker_logging("demucs", verbose=args.verbose, log_file=args.log_file)

    model_dir = Path(args.model_dir) if args.model_dir else None
    backend = DemucsBackend(
        default_model=args.model,
        default_model_dir=model_dir,
        default_device=args.device,
    )

    if args.info:
        payload = backend.info(str(model_dir) if model_dir else None)
        # 自检走 stdout 是给人看的，这里不用协议格式
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0

    return serve(separator_handler(backend), label="demucs separator worker")


if __name__ == "__main__":
    raise SystemExit(main())
