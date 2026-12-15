"""诊断日志的配置入口（CLI 与三个 worker 共用这一份）。

两条通道刻意分开，别混：

* **stdout 是界面**：进度、``saved: <path>``、批处理汇总。给人看的、不带时间戳，
  可以整条管道消费。
* **stderr 是诊断流**：谁在哪一步做了什么、哪一步退让了。带时间戳与进程标签，
  ``--log-file`` 把它再复制一份到文件。逐项的失败也走这里。

所以 ``--log-level`` / ``-v`` / ``--log-file`` 只作用于诊断流，不会改变 stdout 上看到的
任何东西。

两个入口，各对应一类进程：

* :func:`setup_logging`：主进程（CLI）。级别由命令行给。
* :func:`setup_worker_logging`：worker 与服务。级别由**父进程通过环境变量**传进来
  （:func:`worker_env` 产出），脚本自己的 ``-v`` 只是兜底。

放在 `karakara_runtime` 而不是核心包里的原因：worker 跑在自己的环境里，装不下整个
核心栈（`karakara-core`；CLI 是它的 `cli` 子包，numpy 的版本诉求与分离侧相反），但日志格式
必须与主进程一致，否则同一个终端里两边的行没法一起读。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import IO

#: 父进程 → 子进程（worker / 计算节点）传递日志设置的环境变量。
ENV_LEVEL = "KARAKARA_LOG_LEVEL"
ENV_FILE = "KARAKARA_LOG_FILE"
ENV_TAG = "KARAKARA_WORKER_TAG"

#: 默认级别。刻意是 INFO：DEBUG 会把每一行的切段与对齐细节都打出来，
#: 一首几百行的歌能刷几千行。
DEFAULT_LEVEL = logging.INFO

#: 日志格式。``%(tag)s`` 是进程标签（``[main]`` / ``[demucs]`` / ``[hfa]`` …），
#: 由 ``tag`` 参数注入：父进程与 worker 的 stderr 混在同一个终端里，没有标签就分不清
#: 一行是谁写的。
LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(tag)s] %(name)s: %(message)s"
LOG_DATE_FORMAT = "%H:%M:%S"

#: 无论级别调到多低都压回 INFO 的第三方 logger。它们 DEBUG 起来能刷几千行，而且与本项目
#: 的行为无关（torch 的算子选择、urllib3 的连接复用等）。调低级别是为了看**本项目的**细节。
#:
#: 这一份是核心侧与 worker 侧的**并集**：名单里出现一个没装的包只是多设置一个占位 logger
#: 的级别，代价为零，换来的是同一条纪律只需要在一处维护（以前两边各一份，靠测试比对）。
#:
#: 测量：一首 62 行的歌在 `--log-level debug` 下共 582 行 DEBUG，其中 256 行（44%）是
#: ``lemony_lrc_parser.parser`` 的逐行内部动作，对排查没有增量信息（同一个文件里
#: `karakara_core.pipeline` 已经把每行的文本、时间窗与对齐结果都打出来了）。它的告警不受影响。
THIRD_PARTY_NOISE = (
    "PIL",
    "audio_separator",
    "av",
    "demucs",
    "httpx",
    "lemony_lrc_parser",
    "librosa",
    "matplotlib",
    "numba",
    "onnxruntime",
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


#: 本模块装上去的 handler。``setup_*`` 靠它做到幂等。
_installed: list[logging.Handler] = []
_config: _Config | None = None


def resolve_level(level: int | str | None) -> int:
    """把 ``"debug"`` / ``"WARNING"`` / ``"20"`` / ``None`` 统一成整数级别。

    认不出来就抛 ``ValueError``。静默退回默认值会把 ``--log-level warnig`` 这种拼写错误
    变成「以为开了 verbose、其实没开」，比直接报错难查得多。
    """
    if level is None or level == "":
        return DEFAULT_LEVEL
    if isinstance(level, int):
        return level
    text = str(level).strip()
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
    """配置主进程的根 logger 并返回它。

    Args:
        level: 诊断流的级别；``None`` 表示 :data:`DEFAULT_LEVEL`。
        tag: 进程标签，出现在每一行的 ``[tag]`` 里。
        log_file: 额外把诊断流写进这个文件（追加、UTF-8）。目录不存在会创建。
        stream: 控制台目的地；``None`` 表示 stderr。
    """
    return _install(resolve_level(level), tag=tag, log_file=log_file, stream=stream)


def setup_worker_logging(
    tag: str | None = None,
    *,
    default: str = "worker",
    verbose: bool = False,
    log_file: str | Path | None = None,
    stream: IO[str] | None = None,
) -> logging.Logger:
    """配置 worker / 计算节点进程的根 logger 并返回它。

    级别来自环境变量 :data:`ENV_LEVEL`（父进程给的），**优先于**脚本自己的 ``-v``：
    父进程明确要了 ``warning``，不该被一个子进程的默认值顶掉。

    tag 的优先级是「显式参数 > 环境变量 :data:`ENV_TAG` > 字面量 ``default``」。入口
    不传 ``tag``，只传自己的字面量 ``default``，这样父进程可以为同一后端的不同节点
    实例指定不同标签。

    Args:
        tag: 显式进程标签；给出时优先于环境变量。
        default: 字面量默认标签（``demucs`` / ``hfa`` …）。
        verbose: 脚本自己的 ``-v``；没有环境变量时才是 DEBUG。
        log_file: 脚本自己的 ``--log-file``，优先于环境变量 :data:`ENV_FILE`。
        stream: 控制台目的地；``None`` 表示 stderr。
    """
    env_level = os.environ.get(ENV_LEVEL)
    level = (
        resolve_level(env_level)
        if env_level
        else (logging.DEBUG if verbose else DEFAULT_LEVEL)
    )
    env_file = os.environ.get(ENV_FILE)
    target = log_file if log_file is not None else (env_file or None)
    resolved_tag = tag or os.environ.get(ENV_TAG) or default
    return _install(level, tag=resolved_tag, log_file=target, stream=stream)


def _install(
    level: int,
    *,
    tag: str,
    log_file: str | Path | None,
    stream: IO[str] | None,
) -> logging.Logger:
    """两个入口的实现：装 handler、定级别、压第三方噪声。

    重复调用是安全的：上一次装的 handler 会先被摘掉。不这么做的话每调一次就多一份重复
    输出，而「测试里反复配置」「包被不同入口 import」都很容易触发。
    """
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
        # 追加模式：父进程与各个 worker 写同一个文件时，谁也不覆盖谁。
        file_handler = logging.FileHandler(path, mode="a", encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
        _installed.append(file_handler)

    root.setLevel(level)
    for name in THIRD_PARTY_NOISE:
        logging.getLogger(name).setLevel(max(level, logging.INFO))

    global _config
    _config = _Config(level=level, log_file=path)
    return root


def worker_env() -> dict[str, str]:
    """给子进程（分离 worker、对齐服务）用的日志环境变量。

    没配置过就返回空字典：不要把一个凭空捏造的默认值塞进碰巧继承本进程环境的子进程里。
    调用方应当把它**垫在**自己的显式设置之下。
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
    """给一个入口加上统一的日志开关。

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


def add_log_file_argument(parser: argparse.ArgumentParser) -> None:
    """只加 ``--log-file``（worker 脚本用）。

    被 `karakara` 拉起时其实用不上：父进程会用 :data:`ENV_FILE` 传过来。这个开关是给
    **手动起服务**用的，对齐服务常常一开就是一整天，日志落在文件里才留得住。
    """
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help=f"诊断日志写到这个文件（追加、UTF-8）；缺省看环境变量 {ENV_FILE}",
    )
