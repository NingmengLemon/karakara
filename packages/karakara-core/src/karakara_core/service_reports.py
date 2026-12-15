"""由对齐产物构造逐行报告的小工具。"""

from __future__ import annotations

from lemony_lrc_parser import LyricLine

from karakara_core.postprocess import DEGENERATE_RATIO_WARN, ZeroLengthStats
from karakara_core.reports import LineReport, LineStatus


def _token_extents(line: LyricLine) -> tuple[float | None, float | None]:
    """返回产物里第一个显式词级起点与最后一个可确定的词级结束时间。

    末词元的 ``end`` 可能缺省，此时它的结束时间由行尾标签给出，所以用 ``line.end``
    补齐；这也是序列化后它真正占到的区间。
    """
    first = next(
        (float(token.start) for token in line.content if token.start is not None),
        None,
    )
    last: float | None = None
    for token in line.content:
        end = token.end if token.end is not None else line.end
        if end is not None:
            last = float(end) if last is None else max(last, float(end))
    return first, last


def _coverage(
    start_ms: int,
    end_ms: int | None,
    first_token_start: float | None,
    last_token_end: float | None,
) -> float | None:
    """词级时间覆盖行窗口的比例；窗口或词级时间不完整时为 ``None``。"""
    if (
        end_ms is None
        or first_token_start is None
        or last_token_end is None
        or end_ms <= start_ms
        or last_token_end <= first_token_start
    ):
        return None
    return min(
        1.0, max(0.0, (last_token_end - first_token_start) / (end_ms - start_ms))
    )


def _build_line_report(
    *,
    index: int,
    text: str,
    status: LineStatus,
    reason: str | None,
    line: LyricLine,
    line_stats: ZeroLengthStats | None = None,
    trimmed: bool = False,
    warnings: tuple[str, ...] = (),
) -> LineReport:
    """由产物行与对齐器统计生成一条逐行报告。"""
    stats = line_stats if line_stats is not None else ZeroLengthStats()
    first, last = _token_extents(line)
    return LineReport(
        index=index,
        text=text,
        status=status,
        reason=reason,
        start_ms=float(line.start),
        end_ms=None if line.end is None else float(line.end),
        units=stats.units,
        zero_length=stats.zero_length,
        trimmed=trimmed,
        first_token_start=first,
        last_token_end=last,
        coverage=_coverage(line.start, line.end, first, last),
        warnings=warnings,
    )


def _zero_length_warnings(stats: ZeroLengthStats) -> tuple[str, ...]:
    """零长度占比超过告警线时给一条逐行提示。"""
    if stats.units and stats.ratio >= DEGENERATE_RATIO_WARN:
        return (
            f"{stats.zero_length}/{stats.units} unit(s) zero-length "
            f"({stats.ratio:.1%})",
        )
    return ()
