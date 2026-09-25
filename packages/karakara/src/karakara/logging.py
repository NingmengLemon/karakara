"""诊断日志的配置入口。

两条通道刻意分开，别混：

* **stdout 是界面**：进度、``saved: <path>``、批处理汇总。给人看的、不带时间戳，
  可以整条管道消费。
* **stderr 是诊断流**：谁在哪一步做了什么、哪一步退让了。带时间戳与进程标签，
  ``--log-file`` 把它再复制一份到文件。逐项的失败也走这里。

所以 ``--log-level`` / ``-v`` 只作用于诊断流，``--log-file`` 也只是复制，
两者都不改变 stdout 上看到的任何东西。

worker 与对齐服务跑在**别的环境**里（PEP 723 内联依赖，见
``docs/current/environments.md``），import 不到本模块，所以父进程的日志设置靠
环境变量传过去：:func:`worker_env` 产出，``scripts/worker_logging.py`` 消费。
两边的格式串与环境变量名必须一致，由 ``tests/test_worker_logging.py`` 机械比对。
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import IO

#: 父进程 → 子进程（worker / 对齐服务）传递日志设置的环境变量。
ENV_LEVEL = "KARAKARA_LOG_LEVEL"
ENV_FILE = "KARAKARA_LOG_FILE"

#: 默认级别。刻意是 INFO：DEBUG 会把每一行的切段与对齐细节都打出来，
#: 一首几百行的歌能刷几千行。
DEFAULT_LEVEL = logging.INFO

#: 日志格式。``%(tag)s`` 是进程标签（``[main]`` / ``[demucs]`` / ``[hfa]`` …），
#: 由 :func:`setup_logging` 的 ``tag`` 参数注入：父进程与 worker 的 stderr 混在
#: 同一个终端里，没有标签就分不清一行是谁写的。
LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(tag)s] %(name)s: %(message)s"
LOG_DATE_FORMAT = "%H:%M:%S"

#: 无论级别调到多低都压回 INFO 的第三方 logger。它们 DEBUG 起来能刷几千行，
#: 而且与本项目的行为无关（torch 的算子选择、urllib3 的连接复用等）。
#: 调低级别是为了看**本项目的**细节，不是看它们的。
#:
#: 测量：一首 62 行的歌在 `--log-level debug` 下共 582 行 DEBUG，其中 256 行
#: （44%）是 ``lemony_lrc_parser.parser`` 的逐行内部动作，对排查没有增量信息
#: （同一个文件里 `karakara.core` 已经把每行的文本、时间窗与对齐结果都打出来了）。
#: 这个库的告警与错误不受影响，照常输出。
THIRD_PARTY_NOISE = (
    "av",
    "httpx",
    "lemony_lrc_parser",
    "matplotlib",
    "numba",
    "PIL",
    "torch",
    "torchaudio",
    "urllib3",
)

#: 可选的级别名。给 argparse 的 choices 用，也决定了 ``--log-level`` 的取值集合。
LEVEL_CHOICES = ("debug", "info", "warning", "error")


@dataclass(frozen=True)
class _Config:
    level: int
    log_file: Path | None


#: 本模块装上去的 handler。``setup_logging`` 靠它做到幂等。
_installed: list[logging.Handler] = []
_config: _Config | None = None


def resolve_level(level: int | str | None) -> int:
    """把 ``"debug"`` / ``"WARNING"`` / ``20`` / ``None`` 统一成整数级别。

    认不出来就抛 ``ValueError``。静默退回默认值会把 ``--log-level warnig`` 这种
    拼写错误变成「以为开了 verbose、其实没开」，比直接报错难查得多。
    """
    if level is None:
        return DEFAULT_LEVEL
    if isinstance(level, int):
        return level
    text = level.strip()
    if text.lstrip("+-").isdigit():
        return int(text)
    resolved = logging.getLevelNamesMapping().get(text.upper())
    if resolved is None:
        raise ValueError(f"未知日志级别: {level!r}（可用: {', '.join(LEVEL_CHOICES)}）")
    return resolved


def setup_logging(
    level: int | str | None = None,
    *,
    tag: str = "main",
    log_file: str | Path | None = None,
    stream: IO[str] | None = None,
) -> logging.Logger:
    """配置根 logger 并返回它。

    Args:
        level: 诊断流的级别；``None`` 表示 :data:`DEFAULT_LEVEL`。
        tag: 进程标签，出现在每一行的 ``[tag]`` 里。
        log_file: 额外把诊断流写进这个文件（追加、UTF-8）。目录不存在会创建。
        stream: 控制台目的地；``None`` 表示 stderr。

    重复调用是安全的：上一次装的 handler 会先被摘掉。不这么做的话每调一次就多
    一份重复输出，而「测试里反复配置」「包被不同入口 import」都很容易触发。
    """
    resolved = resolve_level(level)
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

    path = Path(log_file) if log_file is not None else None
    if path is not None:
        # 目录不存在就建，但**不吞**打不开文件的错误：日志落不下去却继续跑，
        # 等于事后没有任何证据。
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, mode="a", encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
        _installed.append(file_handler)

    root.setLevel(resolved)
    for name in THIRD_PARTY_NOISE:
        logging.getLogger(name).setLevel(max(resolved, logging.INFO))

    global _config
    _config = _Config(level=resolved, log_file=path)
    return root


def worker_env() -> dict[str, str]:
    """给子进程（分离 worker、对齐服务）用的日志环境变量。

    没配置过就返回空字典：不要把一个凭空捏造的默认值塞进碰巧继承本进程环境的
    子进程里。调用方应当把它**垫在**自己的显式设置之下。
    """
    if _config is None:
        return {}
    name = logging.getLevelName(_config.level)
    # getLevelName 对自定义整数返回 "Level 15" 这种非字母串，那种情况下直接传数字。
    env = {ENV_LEVEL: name.lower() if name.isalpha() else str(_config.level)}
    if _config.log_file is not None:
        # 给绝对路径：worker 由 Popen 拉起、CWD 与父进程相同，但手动起服务时不是。
        # 相对路径会让 worker 把日志写到另一个目录里去。
        env[ENV_FILE] = str(_config.log_file.resolve())
    return env


def add_logging_arguments(parser: argparse.ArgumentParser) -> None:
    """给一个入口加上统一的日志开关（CLI 与图形工具共用同一份定义）。

    加上的是三个平级的开关：``--log-level`` / ``-v`` / ``--log-file``。
    前两个互斥（``-v`` 就是 ``--log-level debug`` 的简写）。
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--log-level",
        choices=LEVEL_CHOICES,
        default="info",
        help="诊断日志级别，写到 stderr（默认: info）",
    )
    group.add_argument(
        "-v",
        "--verbose",
        action="store_const",
        const="debug",
        dest="log_level",
        default=argparse.SUPPRESS,
        help="等价于 --log-level debug",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help=(
            "把诊断日志再写一份到这个文件（追加、UTF-8，目录不存在会创建）。"
            "批处理跑几十上百首时控制台会刷过去，落文件才留得住。"
            "分离 worker 会跟着一起写；对齐服务是另外起的，"
            "要它写同一个文件得自己给它 --log-file"
        ),
    )
