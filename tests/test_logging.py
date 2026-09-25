"""诊断日志的**配置**行为。

测的全是「怎么配」：级别怎么解析、重复调用会不会重复输出、文件落不落得下来、
传给 worker 的环境变量对不对。至于谁在哪一步记了什么，不在这一层测。

这个模块改的是**全局状态**（根 logger 的 handler 与级别、模块里的已装列表），
所以每个用例前后都要复位，否则会串到别的测试文件里去。
"""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
from collections.abc import Iterator
from logging import DEBUG, INFO, WARNING
from pathlib import Path

import pytest
from karakara import cli as main_module
from karakara import logging as klogging
from karakara.logging import (
    ENV_FILE,
    ENV_LEVEL,
    LEVEL_CHOICES,
    add_logging_arguments,
    resolve_level,
    setup_logging,
    worker_env,
)
from karakara_gui import cli as offset_gui_module

_LOGGERS = ("karakara.core", "torch")


@pytest.fixture(autouse=True)
def _restore_third_party_levels() -> Iterator[None]:
    """把第三方 logger 的级别放回去。

    根 logger 的 handler、级别以及 `karakara.logging` 的模块状态由 `conftest.py`
    的自动夹具统一复位；这里补的是它管不到的第三方 logger 级别
    （`setup_logging` 会把它们压到 INFO）。
    """
    levels_before = {name: logging.getLogger(name).level for name in _LOGGERS}

    yield

    for name, level in levels_before.items():
        logging.getLogger(name).setLevel(level)


# --------------------------------------------------------------------------
# resolve_level
# --------------------------------------------------------------------------


def test_resolve_level_accepts_names_numbers_and_none() -> None:
    assert resolve_level(None) == INFO
    assert resolve_level("info") == INFO
    assert resolve_level("INFO") == INFO
    assert resolve_level(" warning ") == WARNING
    assert resolve_level(DEBUG) == DEBUG
    assert resolve_level("10") == DEBUG
    assert resolve_level("30") == WARNING


def test_resolve_level_rejects_unknown_names() -> None:
    """拼错的级别必须报错。

    静默退回默认值会把 `--log-level warnig` 变成「以为开了 verbose、其实没开」，
    这种偏差在事后翻日志时几乎不可能被发现。
    """
    with pytest.raises(ValueError, match="warnig"):
        resolve_level("warnig")


def test_level_choices_cover_every_name_resolve_accepts() -> None:
    for name in LEVEL_CHOICES:
        assert resolve_level(name) == logging.getLevelNamesMapping()[name.upper()]


# --------------------------------------------------------------------------
# setup_logging：幂等、级别、标签
# --------------------------------------------------------------------------


def test_setup_logging_is_idempotent_and_replaces_the_old_handler() -> None:
    """重复配置不能留下两份 handler。

    否则每调一次就多打一行，而「测试里反复配置」「包被不同入口 import」都很容易
    走到这条路径上，且症状（输出翻倍）离原因很远。
    """
    first = io.StringIO()
    setup_logging("info", stream=first)
    logging.getLogger("karakara.core").warning("第一次")

    second = io.StringIO()
    setup_logging("info", stream=second)
    logging.getLogger("karakara.core").warning("第二次")

    # 只数**我们自己**装的 handler：pytest 的 logging 插件也会往根 logger 上挂
    # handler（默认还有个写 NUL 设备的 FileHandler），数全部会误判。
    ours = [h for h in logging.getLogger().handlers if h in klogging._installed]
    assert len(klogging._installed) == 1, "重复调用 setup_logging 不该累积 handler"
    assert len(ours) == 1, "装上去的 handler 必须正好挂在根 logger 上一次"
    assert first.getvalue().count("第一次") == 1
    assert "第二次" not in first.getvalue(), "旧 handler 必须被摘掉"
    assert second.getvalue().count("第二次") == 1


def test_level_filters_records_below_it() -> None:
    stream = io.StringIO()
    setup_logging("warning", stream=stream)
    logger = logging.getLogger("karakara.core")

    logger.info("不该出现")
    logger.warning("该出现")

    value = stream.getvalue()
    assert "该出现" in value
    assert "不该出现" not in value


def test_third_party_noise_stays_at_info_even_on_debug() -> None:
    """调低级别是为了看本项目的细节，不是看 torch 的细节。"""
    setup_logging("debug", stream=io.StringIO())

    assert logging.getLogger("karakara.core").isEnabledFor(DEBUG)
    assert not logging.getLogger("torch").isEnabledFor(DEBUG)
    assert logging.getLogger("torch").isEnabledFor(INFO)


def test_tag_is_rendered_in_every_line() -> None:
    stream = io.StringIO()
    setup_logging("info", tag="demucs", stream=stream)

    logging.getLogger("karakara.separator_worker").info("模型已加载")

    assert "[demucs]" in stream.getvalue()
    assert "karakara.separator_worker" in stream.getvalue()


# --------------------------------------------------------------------------
# setup_logging：文件
# --------------------------------------------------------------------------


def test_log_file_gets_a_copy_of_the_diagnostics(tmp_path: Path) -> None:
    path = tmp_path / "run.log"
    setup_logging("info", log_file=path, stream=io.StringIO())

    logging.getLogger("karakara.core").info("中文也要能落盘")

    assert path.read_text(encoding="utf-8").count("中文也要能落盘") == 1


def test_log_file_is_appended_and_its_directory_is_created(tmp_path: Path) -> None:
    """目录不存在要建、文件要追加。

    跑两次批处理指向同一个 `--log-file` 时，第二次把第一次的记录截掉会
    直接毁掉排查依据。
    """
    path = tmp_path / "nested" / "deeper" / "run.log"

    setup_logging("info", log_file=path, stream=io.StringIO())
    logging.getLogger("karakara.core").info("第一次")
    setup_logging("info", log_file=path, stream=io.StringIO())
    logging.getLogger("karakara.core").info("第二次")

    content = path.read_text(encoding="utf-8")
    assert content.count("第一次") == 1
    assert content.count("第二次") == 1


# --------------------------------------------------------------------------
# worker_env
# --------------------------------------------------------------------------


def test_worker_env_is_empty_before_setup() -> None:
    """没配置过就别凭空造环境变量塞给子进程。"""
    assert worker_env() == {}


def test_worker_env_carries_level_name_and_absolute_log_file(tmp_path: Path) -> None:
    relative = tmp_path / "run.log"
    setup_logging("debug", log_file=relative, stream=io.StringIO())

    env = worker_env()

    assert env[ENV_LEVEL] == "debug"
    assert Path(env[ENV_FILE]).is_absolute()
    assert Path(env[ENV_FILE]) == relative


def test_worker_env_omits_the_file_when_there_is_none() -> None:
    setup_logging("warning", stream=io.StringIO())

    env = worker_env()

    assert env == {ENV_LEVEL: "warning"}


# --------------------------------------------------------------------------
# 命令行开关
# --------------------------------------------------------------------------


def _logging_parser() -> argparse.ArgumentParser:
    # prog 写死：argparse 缺省取 sys.argv[0]，在 pytest 下会渲染成 "usage: pytest"，
    # 让下面两条「本该报错」的用例看起来像 pytest 自己出问题了。
    parser = argparse.ArgumentParser(prog="karakara-logging-test")
    add_logging_arguments(parser)
    return parser


def _expect_rejected(argv: list[str]) -> None:
    """断言这次解析被 argparse 拒绝（退出码 2）。

    顺带把 argparse 自己往 stderr 打的 usage 吞掉，免得每次全量测试都刷出来一段
    看着像 pytest 崩了的输出。
    """
    with contextlib.redirect_stderr(io.StringIO()), pytest.raises(SystemExit) as info:
        _logging_parser().parse_args(argv)
    assert info.value.code == 2


def test_logging_switches_default_to_info_without_a_file() -> None:
    args = _logging_parser().parse_args([])

    assert args.log_level == "info"
    assert args.log_file is None


def test_verbose_is_shorthand_for_debug() -> None:
    assert _logging_parser().parse_args(["-v"]).log_level == "debug"
    assert _logging_parser().parse_args(["--verbose"]).log_level == "debug"


def test_verbose_and_explicit_level_are_mutually_exclusive() -> None:
    _expect_rejected(["-v", "--log-level", "info"])


def test_unknown_level_is_rejected_by_argparse() -> None:
    _expect_rejected(["--log-level", "warnig"])


@pytest.mark.parametrize("entry", ["main", "offset_gui"])
def test_every_entry_point_offers_the_same_logging_switches(entry: str) -> None:
    """两个入口的日志开关必须一致。

    它们的定义共用 `add_logging_arguments`，但「有没有调用它」只能这样查：
    漏掉的那个入口（图形界面下根本看不到 stderr）出了问题会毫无线索。
    """
    module = main_module if entry == "main" else offset_gui_module
    parser = module.build_parser()
    extra = [] if entry == "main" else ["song.lrc"]

    defaults = parser.parse_args(extra)
    assert defaults.log_level == "info"
    assert defaults.log_file is None

    verbose = parser.parse_args([*extra, "-v"])
    assert verbose.log_level == "debug"

    configured = parser.parse_args(
        [*extra, "--log-level", "warning", "--log-file", "r.log"]
    )
    assert configured.log_level == "warning"
    assert configured.log_file == Path("r.log")
