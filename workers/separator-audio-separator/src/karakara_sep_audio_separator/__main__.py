"""命令行入口：常驻子进程 + stdin/stdout 行分隔 JSON 协议（与 demucs 版相同）。

一般不需要手动运行（父进程 ``SubprocessStemSeparator`` 会用 ``uv --project`` 拉起它）。
自检与手动调试：

    uv --project workers/separator-audio-separator run python -m karakara_sep_audio_separator --info
    uv --project workers/separator-audio-separator run python -m karakara_sep_audio_separator \\
        --list-models --list-filter vocals
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from karakara_runtime.logging import add_log_file_argument, setup_worker_logging
from karakara_runtime.protocol import separator_handler, serve

from karakara_sep_audio_separator.backend import (
    DEFAULT_MODEL_DIR,
    LIST_FILTERS,
    AudioSeparatorBackend,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="karakara-sep-audio-separator",
        description="audio-separator 分离 worker（由主程序拉起）",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="默认模型文件名（如 UVR_MDXNET_KARA_2.onnx）；缺省交给 audio-separator 自己选",
    )
    parser.add_argument(
        "--model-dir",
        default=str(DEFAULT_MODEL_DIR),
        help="扁平的模型目录（缺省 models/sep-audio-separator）",
    )
    parser.add_argument(
        "--info", action="store_true", help="打印后端信息后退出（自检用）"
    )
    parser.add_argument(
        "--list-models", action="store_true", help="打印可用模型列表后退出"
    )
    parser.add_argument(
        "--list-filter", default=None, choices=LIST_FILTERS, help="按音轨过滤模型列表"
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="调试日志")
    add_log_file_argument(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_worker_logging("audio-sep", verbose=args.verbose, log_file=args.log_file)

    backend = AudioSeparatorBackend(
        default_model=args.model,
        default_model_dir=Path(args.model_dir) if args.model_dir else None,
    )

    if args.info:
        payload = backend.info(args.model_dir)
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0
    if args.list_models:
        models = backend.list_models(args.model_dir, args.list_filter)
        sys.stdout.write(json.dumps(models, ensure_ascii=False, indent=2) + "\n")
        return 0

    def list_models_command(request: dict[str, Any]) -> dict[str, Any]:
        model_dir = request.get("model_dir")
        list_filter = request.get("list_filter")
        return {
            "models": backend.list_models(
                str(model_dir) if model_dir else None,
                str(list_filter) if list_filter else None,
            )
        }

    return serve(
        separator_handler(backend, extra={"list_models": list_models_command}),
        label="audio-separator worker",
    )


if __name__ == "__main__":
    raise SystemExit(main())
