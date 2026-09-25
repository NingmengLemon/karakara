"""worker 与对齐服务的日志配置。

这几个脚本跑在**独立环境**里（`uv run --script` 按脚本头部的 PEP 723 内联依赖
准备），那个环境里没有本仓库的包，import 不到 `karakara.logging`。于是：

* 格式串与两个环境变量名在这里再写一份，必须与 `karakara.logging` 保持一致，
  由 `tests/test_worker_logging.py` 机械比对（谁漂移了测试就红）；
* 级别与日志文件由父进程通过环境变量传进来（父进程侧见
  `karakara.logging.worker_env`），手动起服务时也可以直接设环境变量或加 `-v`。

用法：脚本自己把本文件所在目录加进 `sys.path` 再 import。它们由
`uv run --script <绝对路径>` 启动，CWD 不一定是仓库，不能指望相对路径。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import IO

ENV_LEVEL = "KARAKARA_LOG_LEVEL"
ENV_FILE = "KARAKARA_LOG_FILE"

LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(tag)s] %(name)s: %(message)s"
LOG_DATE_FORMAT = "%H:%M:%S"

DEFAULT_LEVEL = logging.INFO

#: 压回 INFO 的第三方 logger。worker 侧比主进程更需要这个：它们 import 的
#: torch / numba / onnxruntime 在 DEBUG 下能刷出几十倍于本项目日志的量。
THIRD_PARTY_NOISE = (
    "PIL",
    "demucs",
    "librosa",
    "matplotlib",
    "numba",
    "onnxruntime",
    "torch",
    "torchaudio",
    "urllib3",
)

_installed: list[logging.Handler] = []


def resolve_level(value: str | int | None) -> int:
    """把 ``"debug"`` / ``"20"`` / ``None`` 统一成整数级别；认不出来就报错。"""
    if value is None or value == "":
        return DEFAULT_LEVEL
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lstrip("+-").isdigit():
        return int(text)
    resolved = logging.getLevelNamesMapping().get(text.upper())
    if resolved is None:
        raise ValueError(
            f"未知日志级别: {value!r}（检查环境变量 {ENV_LEVEL}，"
            f"可用: debug, info, warning, error）"
        )
    return resolved


def setup_worker_logging(
    tag: str,
    *,
    verbose: bool = False,
    log_file: str | Path | None = None,
    noisy: Sequence[str] = (),
    stream: IO[str] | None = None,
) -> logging.Logger:
    """配置根 logger 并返回它。

    Args:
        tag: 进程标签（``[demucs]`` / ``[hfa]`` …），出现在每一行里。
        verbose: 脚本自己的 ``-v``。**环境变量优先**：父进程明确要了 warning
            就不该被一个子进程的默认值顶掉。
        log_file: 显式的日志文件（脚本自己的 ``--log-file``），优先于环境变量。
            被 `main.py` 拉起时不用给，父进程会用环境变量传过来。
        noisy: 额外要压回 INFO 的 logger 名（在 :data:`THIRD_PARTY_NOISE` 之外）。
        stream: 控制台目的地；``None`` 表示 stderr。

    重复调用安全：上一次装的 handler 会先被摘掉。
    """
    env_level = os.environ.get(ENV_LEVEL)
    level = (
        resolve_level(env_level)
        if env_level
        else (logging.DEBUG if verbose else DEFAULT_LEVEL)
    )

    root = logging.getLogger()
    for handler in _installed:
        root.removeHandler(handler)
        handler.close()
    _installed.clear()

    formatter = logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT, defaults={"tag": tag})

    console = logging.StreamHandler(sys.stderr if stream is None else stream)
    console.setFormatter(formatter)
    root.addHandler(console)
    _installed.append(console)

    env_file = os.environ.get(ENV_FILE)
    target = log_file if log_file is not None else (env_file or None)
    path = Path(target) if target is not None else None
    if path is not None:
        # 目录不存在就建（父进程给的是绝对路径，通常已经建过了；手动起服务时
        # 可能没有）。追加模式：与父进程、别的 worker 写同一个文件时谁也不覆盖谁。
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, mode="a", encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
        _installed.append(file_handler)

    root.setLevel(level)
    for name in (*THIRD_PARTY_NOISE, *noisy):
        logging.getLogger(name).setLevel(max(level, logging.INFO))

    return root


def add_log_file_argument(parser: argparse.ArgumentParser) -> None:
    """给 worker 脚本加上 ``--log-file``（与 `main.py` 的那个同名同义）。

    被 `main.py` 拉起时其实用不上：父进程会用 :data:`ENV_FILE` 传过来。这个开关
    是给**手动起服务**用的，对齐服务常常一开就是一整天，日志落在文件里才留得住。
    """
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help=f"诊断日志写到这个文件（追加、UTF-8）；缺省看环境变量 {ENV_FILE}",
    )
