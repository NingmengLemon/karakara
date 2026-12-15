"""服务层可识别的错误类型。

CLI 把它们映射成退出码，engine 把它们映射成 HTTP 状态码，app 映射成 UI。
P0 的「没有词级时间仍算成功」在这里有专门的类型：错误对象自带 ``report``，调用方
既能看到失败原因，也能拿到逐行状态，不必回头去解析日志。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from karakara_core.reports import RunReport


class KaraokeError(Exception):
    """服务层错误的基类。"""


class InvalidOptions(KaraokeError, ValueError):
    """调用方给出的选项不合法（例如负的活动度阈值）。"""


class NoWordTimingError(KaraokeError, RuntimeError):
    """整首歌没有产出任何词级时间，已放弃写盘。

    这是 P0 的硬错误，不能降级成「成功但只有行级标签」。``report`` 是失败当时的
    逐行报告（``error`` 字段与异常消息一致）。
    """

    def __init__(self, message: str, *, report: RunReport | None = None) -> None:
        super().__init__(message)
        self.report = report


class StemSeparationError(RuntimeError):
    """音轨分离失败。"""


class Cancelled(KaraokeError):
    """调用方在阶段之间或行之间取消了这次运行。"""

    def __init__(
        self,
        message: str,
        *,
        stage: str | None = None,
        report: RunReport | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.report = report
