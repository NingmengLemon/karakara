"""共用夹具。

仓库里有几个**不在包内**的独立入口：根目录的 ``main.py``（CLI）、
``scripts/offset_gui.py``（图形工具）、``scripts/worker_logging.py``（worker 侧的
日志配置）。它们不是 `karakara` 包的一部分，pytest 的默认导入模式找不到，只能按
路径加载。以前每个测试文件各写一份加载代码，现在收在这里。
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from karakara import logging as klogging

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _isolate_logging() -> Iterator[None]:
    """每个用例前后都把日志的全局状态放回去。

    `setup_logging` 改的是**进程级**配置：根 logger 的 handler 与级别，外加
    `karakara.logging` 里记着的那份（worker 的环境变量就是从它推出来的）。
    谁在用例里跑了一次 `main()`，往后所有用例都会受影响，症状可以离原因很远
    （日志格式变了、或者一个「没配置过」的用例突然拿到别人的配置）。
    """
    root = logging.getLogger()
    handlers_before = list(root.handlers)
    level_before = root.level
    installed_before = list(klogging._installed)
    config_before = klogging._config

    yield

    for handler in list(root.handlers):
        if handler not in handlers_before:
            root.removeHandler(handler)
            handler.close()
    for handler in handlers_before:
        if handler not in root.handlers:
            root.addHandler(handler)
    klogging._installed[:] = installed_before
    klogging._config = config_before
    root.setLevel(level_before)


def _load_script(relative: str, name: str) -> Any:
    """按路径加载仓库里的一个独立入口脚本，并登记进 ``sys.modules``。"""
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def main_module() -> Any:
    """已加载的 ``main.py`` 模块对象。"""
    return _load_script("main.py", "karakara_cli_main")


@pytest.fixture(scope="session")
def offset_gui_module() -> Any:
    """已加载的 ``scripts/offset_gui.py`` 模块对象。"""
    return _load_script("scripts/offset_gui.py", "karakara_offset_gui")


@pytest.fixture(scope="session")
def load_script() -> Callable[[str, str], Any]:
    """加载任意独立入口脚本（stdlib-only 的 ``scripts/worker_logging.py`` 也走它）。"""
    return _load_script
