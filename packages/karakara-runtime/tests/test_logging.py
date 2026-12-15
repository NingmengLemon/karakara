"""诊断日志的**配置**行为。

测的全是「怎么配」：级别怎么解析、重复调用会不会重复输出、文件落不落得下来、传给 worker
的环境变量对不对、worker 那侧怎么读环境变量。至于谁在哪一步记了什么，不在这一层测。

这个模块改的是**全局状态**（根 logger 的 handler 与级别、模块里的已装列表），根 logger 与
模块状态由仓库根的 `conftest.py` 统一复位；这里只补第三方 logger 的级别（`setup_*` 会把
它们压到 INFO）。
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
from karakara_runtime import logging as klogging
from karakara_runtime.logging import (
    ENV_FILE,
    ENV_LEVEL,
    ENV_TAG,
    LEVEL_CHOICES,
    add_logging_arguments,
    resolve_level,
    setup_logging,
    setup_worker_logging,
    worker_env,
)

_LOGGERS = ("karakara_core.pipeline", "karakara.worker.protocol", "torch")


@pytest.fixture(autouse=True)
def _restore_third_party_levels() -> Iterator[None]:
    levels_before = {name: logging.getLogger(name).level for name in _LOGGERS}

    yield

    for name, level in levels_before.items():
        logging.getLogger(name).setLevel(level)


@pytest.fixture(autouse=True)
def _clean_log_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认当作「父进程没给过日志环境变量」。"""
    monkeypatch.delenv(ENV_LEVEL, raising=False)
    monkeypatch.delenv(ENV_FILE, raising=False)
    monkeypatch.delenv(ENV_TAG, raising=False)


# --------------------------------------------------------------------------
# resolve_level
# --------------------------------------------------------------------------


def test_resolve_level_accepts_names_numbers_and_none() -> None:
    assert resolve_level(None) == INFO
    assert resolve_level("") == INFO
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

    否则每调一次就多打一行，而「测试里反复配置」「包被不同入口 import」都很容易走到这条
    路径上，且症状（输出翻倍）离原因很远。
    """
    first = io.StringIO()
    setup_logging("info", stream=first)
    logging.getLogger("karakara_core.pipeline").warning("第一次")

    second = io.StringIO()
    setup_logging("info", stream=second)
    logging.getLogger("karakara_core.pipeline").warning("第二次")

    # 只数**我们自己**装的 handler：pytest 的 logging 插件也会往根 logger 上挂 handler
    # （默认还有个写 NUL 设备的 FileHandler），数全部会误判。
    ours = [h for h in logging.getLogger().handlers if h in klogging._installed]
    assert len(klogging._installed) == 1, "重复调用 setup_logging 不该累积 handler"
    assert len(ours) == 1, "装上去的 handler 必须正好挂在根 logger 上一次"
    assert first.getvalue().count("第一次") == 1
    assert "第二次" not in first.getvalue(), "旧 handler 必须被摘掉"
    assert second.getvalue().count("第二次") == 1


def test_level_filters_records_below_it() -> None:
    stream = io.StringIO()
    setup_logging("warning", stream=stream)
    logger = logging.getLogger("karakara_core.pipeline")

    logger.info("不该出现")
    logger.warning("该出现")

    value = stream.getvalue()
    assert "该出现" in value
    assert "不该出现" not in value


def test_third_party_noise_stays_at_info_even_on_debug() -> None:
    """调低级别是为了看本项目的细节，不是看 torch 的细节。"""
    setup_logging("debug", stream=io.StringIO())

    assert logging.getLogger("karakara_core.pipeline").isEnabledFor(DEBUG)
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

    logging.getLogger("karakara_core.pipeline").info("中文也要能落盘")

    assert path.read_text(encoding="utf-8").count("中文也要能落盘") == 1


def test_log_file_is_appended_and_its_directory_is_created(tmp_path: Path) -> None:
    """目录不存在要建、文件要追加。

    跑两次批处理指向同一个 `--log-file` 时，第二次把第一次的记录截掉会直接毁掉排查依据。
    """
    path = tmp_path / "nested" / "deeper" / "run.log"

    setup_logging("info", log_file=path, stream=io.StringIO())
    logging.getLogger("karakara_core.pipeline").info("第一次")
    setup_logging("info", log_file=path, stream=io.StringIO())
    logging.getLogger("karakara_core.pipeline").info("第二次")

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

    assert worker_env() == {ENV_LEVEL: "warning"}


# --------------------------------------------------------------------------
# setup_worker_logging：worker 侧读环境变量
# --------------------------------------------------------------------------


def test_worker_verbose_only_applies_without_an_env_level() -> None:
    setup_worker_logging("demucs", stream=io.StringIO())
    assert logging.getLogger().level == INFO

    setup_worker_logging("demucs", verbose=True, stream=io.StringIO())
    assert logging.getLogger().level == DEBUG


def test_worker_env_level_wins_over_the_scripts_own_verbose_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """父进程说 warning，子进程的 `-v` 不该把它顶掉。"""
    monkeypatch.setenv(ENV_LEVEL, "warning")

    setup_worker_logging("demucs", verbose=True, stream=io.StringIO())

    assert logging.getLogger().level == WARNING


def test_worker_env_log_file_is_created_with_its_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """父进程给的路径通常已经建好了，但手动起服务时目录可能不存在。"""
    path = tmp_path / "run" / "hfa.log"
    monkeypatch.setenv(ENV_FILE, str(path))

    setup_worker_logging("hfa", stream=io.StringIO())
    logging.getLogger("karakara.hubertfa_server").info("模型已加载")

    assert "[hfa]" in path.read_text(encoding="utf-8")


def test_worker_tag_env_overrides_the_default_literal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_TAG, "sep-custom")
    stream = io.StringIO()

    setup_worker_logging(default="demucs", stream=stream)
    logging.getLogger("karakara.sep_demucs").info("hello")

    assert "[sep-custom]" in stream.getvalue()
    assert "[demucs]" not in stream.getvalue()


def test_worker_explicit_tag_beats_the_env_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_TAG, "sep-custom")
    stream = io.StringIO()

    setup_worker_logging("explicit", stream=stream)
    logging.getLogger("karakara.sep_demucs").info("hello")

    assert "[explicit]" in stream.getvalue()
    assert "[sep-custom]" not in stream.getvalue()


def test_worker_default_literal_is_used_without_tag_env() -> None:
    stream = io.StringIO()

    setup_worker_logging(default="demucs", stream=stream)
    logging.getLogger("karakara.sep_demucs").info("hello")

    assert "[demucs]" in stream.getvalue()


def test_worker_flag_log_file_beats_the_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """脚本自己的 `--log-file` 是更明确的意图。"""
    from_env = tmp_path / "env.log"
    explicit = tmp_path / "explicit.log"
    monkeypatch.setenv(ENV_FILE, str(from_env))

    setup_worker_logging("hfa", log_file=explicit, stream=io.StringIO())

    assert explicit.exists()
    assert not from_env.exists()


def test_worker_third_party_noise_is_pinned_to_info() -> None:
    setup_worker_logging("demucs", verbose=True, stream=io.StringIO())

    assert not logging.getLogger("torch").isEnabledFor(DEBUG)
    assert logging.getLogger("karakara.worker.protocol").isEnabledFor(DEBUG)


def test_setup_worker_logging_is_idempotent() -> None:
    first, second = io.StringIO(), io.StringIO()

    setup_worker_logging("demucs", stream=first)
    logging.getLogger("karakara.separator_worker").warning("第一次")
    setup_worker_logging("demucs", stream=second)
    logging.getLogger("karakara.separator_worker").warning("第二次")

    assert first.getvalue().count("第一次") == 1
    assert "第二次" not in first.getvalue()
    assert second.getvalue().count("第二次") == 1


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

    顺带把 argparse 自己往 stderr 打的 usage 吞掉，免得每次全量测试都刷出来一段看着像
    pytest 崩了的输出。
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
