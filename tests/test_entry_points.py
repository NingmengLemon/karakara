"""两个入口（CLI 与图形工具）的开关集合必须一致。

它们的日志开关共用 `karakara_runtime.logging.add_logging_arguments`，但「有没有调用它」只能
这样查：漏掉的那个入口在图形界面下根本看不到 stderr，出了问题会毫无线索。放在仓库根的
`tests/` 里是因为它跨包（`karakara_cli` + `karakara-gui`）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from karakara_cli import cli as cli_module
from karakara_gui import cli as gui_module


@pytest.mark.parametrize(
    ("entry", "module", "extra"),
    [("main", cli_module, []), ("offset_gui", gui_module, ["song.lrc"])],
)
def test_every_entry_point_offers_the_same_logging_switches(
    entry: str, module: Any, extra: list[str]
) -> None:
    parser = module.build_parser()

    defaults = parser.parse_args(extra)
    assert defaults.log_level == "info"
    assert defaults.log_file is None

    assert parser.parse_args([*extra, "-v"]).log_level == "debug"

    configured = parser.parse_args(
        [*extra, "--log-level", "warning", "--log-file", "r.log"]
    )
    assert configured.log_level == "warning"
    assert configured.log_file == Path("r.log")
