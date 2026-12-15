"""CLI 的日志开关必须真的接上公共定义。

`karakara_runtime.logging.add_logging_arguments` 是共享的，但「CLI 有没有调用它」只能
这样查：漏掉入口时，出问题的人拿不到日志线索。图形工具已经删除，这个检查只覆盖 CLI。
"""

from __future__ import annotations

from pathlib import Path

from karakara_core.cli import cli as cli_module


def test_cli_offers_the_shared_logging_switches() -> None:
    parser = cli_module.build_parser()
    base = ["align", "-l", "a.lrc", "-a", "a.flac"]

    defaults = parser.parse_args(base)
    assert defaults.log_level == "info"
    assert defaults.log_file is None

    assert parser.parse_args([*base, "-v"]).log_level == "debug"

    configured = parser.parse_args(
        [*base, "--log-level", "warning", "--log-file", "r.log"]
    )
    assert configured.log_level == "warning"
    assert configured.log_file == Path("r.log")
