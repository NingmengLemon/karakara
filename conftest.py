"""仓库级的共用夹具。

放在仓库根（而不是某个包的 ``tests/`` 里）是刻意的：pytest 只加载从 rootdir 到
测试文件路径上的 conftest，所以 ``packages/*/tests/`` 与 ``tests/`` 要共用夹具就
必须收在这里。

这里放两样东西：

* 日志全局状态的自动复位。`setup_logging` 改的是**进程级**配置，谁在用例里跑了一次
  CLI，往后所有用例都会受影响，症状可以离原因很远。
* :func:`_load_script`：按路径加载**不在任何包里**的脚本。目前只剩 ``scripts/`` 下
  那几个跑在独立环境里的 worker（它们 import 的 torch 等不属于根环境，不能当包导入）。
  以前它还用来加载 ``main.py`` 与 ``scripts/offset_gui.py``，那两个现在是
  `karakara_cli.cli` 与 `karakara_gui.cli`，直接 import 即可。
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from karakara_runtime import logging as klogging

ROOT = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def _isolate_logging() -> Iterator[None]:
    """每个用例前后都把日志的全局状态放回去。"""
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
    """按路径加载仓库里的一个独立脚本，并登记进 ``sys.modules``。"""
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def load_script() -> Callable[[str, str], Any]:
    """加载仓库里的独立脚本（worker、stdlib-only 的日志模块等）。"""
    return _load_script
