"""worker 侧日志配置，以及它跟主程序那套的一致性。

`scripts/worker_logging.py` 跑在 PEP 723 的独立环境里，import 不到 `karakara` 包，
所以格式串与环境变量名只能**各写一份**。这个文件就是那份重复的闸门：谁漂移了，
这里先红，而不是等到看日志时才发现两个进程的格式对不上。
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Iterator
from logging import DEBUG, INFO, WARNING
from pathlib import Path
from typing import Any

import pytest

from karakara import logging as klogging

ROOT = Path(__file__).resolve().parent.parent

#: worker 脚本 → 它应当使用的进程标签。标签必须互不相同，否则同一终端里
#: 分不清一行是谁写的。
_WORKERS = {
    "scripts/separator_worker.py": "demucs",
    "scripts/separator_worker_audio_separator.py": "audio-sep",
    "scripts/hubertfa_aligner_server.py": "hfa",
    "scripts/qwen3aligner_server.py": "qwen3",
}

_CALL = re.compile(r'setup_worker_logging\(\s*"([^"]+)"')


@pytest.fixture
def worker_logging(load_script: Any) -> Iterator[Any]:
    """加载 worker 侧的日志模块，并在用例后把全局状态放回去。"""
    module = load_script("scripts/worker_logging.py", "karakara_worker_logging")
    root = logging.getLogger()
    handlers_before = list(root.handlers)
    level_before = root.level
    installed_before = list(module._installed)
    watched = (*module.THIRD_PARTY_NOISE, "karakara.separator_worker")
    levels_before = {name: logging.getLogger(name).level for name in watched}

    yield module

    for handler in list(root.handlers):
        if handler not in handlers_before:
            root.removeHandler(handler)
            handler.close()
    module._installed[:] = installed_before
    root.setLevel(level_before)
    for name, level in levels_before.items():
        logging.getLogger(name).setLevel(level)


# --------------------------------------------------------------------------
# 与主程序的一致性
# --------------------------------------------------------------------------


def test_worker_format_and_env_names_match_the_package(worker_logging: Any) -> None:
    assert worker_logging.LOG_FORMAT == klogging.LOG_FORMAT
    assert worker_logging.LOG_DATE_FORMAT == klogging.LOG_DATE_FORMAT
    assert worker_logging.ENV_LEVEL == klogging.ENV_LEVEL
    assert worker_logging.ENV_FILE == klogging.ENV_FILE


@pytest.mark.parametrize("value", ["debug", "INFO", "10", " warning "])
def test_worker_resolve_level_agrees_with_the_package(
    worker_logging: Any, value: str
) -> None:
    assert worker_logging.resolve_level(value) == klogging.resolve_level(value)


def test_worker_resolve_level_rejects_unknown_names(worker_logging: Any) -> None:
    """环境变量写错了要炸，不要静默退回 INFO。"""
    with pytest.raises(ValueError, match="KARAKARA_LOG_LEVEL"):
        worker_logging.resolve_level("warnig")


# --------------------------------------------------------------------------
# 级别与文件
# --------------------------------------------------------------------------


def test_verbose_only_applies_without_an_env_level(
    worker_logging: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(worker_logging.ENV_LEVEL, raising=False)

    worker_logging.setup_worker_logging("demucs", stream=io.StringIO())
    assert logging.getLogger().level == INFO

    worker_logging.setup_worker_logging("demucs", verbose=True, stream=io.StringIO())
    assert logging.getLogger().level == DEBUG


def test_env_level_wins_over_the_scripts_own_verbose_flag(
    worker_logging: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """父进程说 warning，子进程的 `-v` 不该把它顶掉。"""
    monkeypatch.setenv(worker_logging.ENV_LEVEL, "warning")

    worker_logging.setup_worker_logging("demucs", verbose=True, stream=io.StringIO())

    assert logging.getLogger().level == WARNING


def test_env_log_file_is_created_with_its_directory(
    worker_logging: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """父进程给的路径通常已经建好了，但手动起服务时目录可能不存在。"""
    path = tmp_path / "run" / "hfa.log"
    monkeypatch.setenv(worker_logging.ENV_FILE, str(path))

    worker_logging.setup_worker_logging("hfa", stream=io.StringIO())
    logging.getLogger("karakara.hubertfa_server").info("模型已加载")

    assert "[hfa]" in path.read_text(encoding="utf-8")


def test_third_party_noise_is_pinned_to_info(
    worker_logging: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(worker_logging.ENV_LEVEL, raising=False)

    worker_logging.setup_worker_logging("demucs", verbose=True, stream=io.StringIO())

    assert not logging.getLogger("torch").isEnabledFor(DEBUG)
    assert logging.getLogger("karakara.separator_worker").isEnabledFor(DEBUG)


def test_setup_worker_logging_is_idempotent(
    worker_logging: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(worker_logging.ENV_LEVEL, raising=False)
    monkeypatch.delenv(worker_logging.ENV_FILE, raising=False)
    first, second = io.StringIO(), io.StringIO()

    worker_logging.setup_worker_logging("demucs", stream=first)
    logging.getLogger("karakara.separator_worker").warning("第一次")
    worker_logging.setup_worker_logging("demucs", stream=second)
    logging.getLogger("karakara.separator_worker").warning("第二次")

    assert first.getvalue().count("第一次") == 1
    assert "第二次" not in first.getvalue()
    assert second.getvalue().count("第二次") == 1


# --------------------------------------------------------------------------
# 机械检查：每个 worker 脚本都接上了
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("relative", "tag"), sorted(_WORKERS.items()))
def test_every_worker_script_wires_up_worker_logging(relative: str, tag: str) -> None:
    """新加一个 worker 时最容易漏的就是这一步。

    漏了不会报错，只是那个进程的诊断信息没有时间戳、级别也调不动，等到需要它
    的时候才发现。所以做成闸门而不是写在文档里。
    """
    text = (ROOT / relative).read_text(encoding="utf-8")

    import_line = next(
        line for line in text.splitlines() if line.startswith("from worker_logging")
    )
    assert "setup_worker_logging" in import_line
    assert "add_log_file_argument" in import_line
    assert "add_log_file_argument(parser)" in text
    # sys.path 必须在 import 之前改好：脚本由 `uv run --script <绝对路径>` 启动，
    # CWD 不一定是仓库，不能指望 scripts/ 自动在 sys.path 上。
    assert "sys.path.insert" in text
    assert text.index("sys.path.insert") < text.index("from worker_logging import")

    calls = _CALL.findall(text)
    assert calls == [tag]


def test_worker_tags_are_unique() -> None:
    """标签重复就等于没有标签。"""
    found: list[str] = []
    for relative in _WORKERS:
        found.extend(_CALL.findall((ROOT / relative).read_text(encoding="utf-8")))

    assert len(found) == len(set(found))
