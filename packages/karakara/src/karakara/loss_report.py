"""把 llp 的读写报告汇总成日志：这次读入或写出丢了什么。

llp 从 0.5.0 起把「哪些行被丢弃 / 哪些逐字标记被忽略 / 哪条行尾推断被丢弃 / 哪些东西写不
出来」从日志变成了结构化数据（``ParseReport`` 与 ``DumpReport``）。karakara 把它的日志压
到 INFO（见 ``karakara_runtime.logging.THIRD_PARTY_NOISE`` 与 ``karakara_runtime.logging``
里 ``setLevel(max(level, INFO))`` 那一行），所以它 DEBUG 级别的细节本来就看不到，而
「这份输入一共丢了什么」此前根本没有出口。这里是那个出口。

**级别由有没有真的丢信息决定，而不是照抄 llp 的 ``STRICT_ERROR_CODES``。**
``end-marker-ignored``（只有时间戳的行补不上行尾）丢的是一个时间点，不丢正文也不丢逐字
时间，所以降到 debug。实测 6659 个真实 LRC 里 672 个（10.1%）会产出它，共 2600 条；两种
实际形态都不带信息：

* 文件开头那种没有正文的占位时间戳行（``[00:00.00]`` 后面直接跟第一句歌词）；
* 文件结尾重复的结束标记（前一行已经是结束标记，它没有可收尾的对象）。

llp 在 0.5.0rc1 里独立得出同一结论：把 ``end-marker-ignored`` 移出了
``STRICT_ERROR_CODES``，并把最常见的「重复」那一类改成只计数
（``ParseReport.end_markers_redundant``），于是这些文件的报告直接变空。

实测序列化侧只有 ``bracket-first-tag-adds-token`` 命中（5 个文件、145 条），llp 自己也把
它排除在有损之外，因此那边直接用 ``DumpReport.lossy``。
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from lemony_lrc_parser import DumpReport, ParseReport

logger = logging.getLogger(__name__)

#: 读入侧「丢了也不丢信息」的事件代码，理由见模块 docstring。
BENIGN_PARSE_CODES = frozenset(
    {
        # 没有正文的占位时间戳行，或没有收尾对象的重复结束标记
        "end-marker-ignored",
        # 调用方用 line_filter 自己要求丢掉的行。本仓库没有用它，留着是为了判断完整
        "line-filtered",
    }
)


def _tally(codes: Iterable[str]) -> str:
    """把事件代码汇成 ``a 2, b 1``（按条数降序，同条数按代码排序保证可测）。"""
    counted = Counter(codes)
    return ", ".join(
        f"{code} {count}" for code, count in sorted(counted.items(), key=_rank)
    )


def _rank(item: tuple[str, int]) -> tuple[int, str]:
    code, count = item
    return (-count, code)


def report_parse(path: Path | str, report: ParseReport) -> None:
    """把一次读入的报告汇总成一行日志。

    ``report`` 为空（干净文件）时只记 debug：那一行本身是「检查过了，没问题」的证据，
    排查时有用，正常跑的时候不该占位置。
    """
    if not report:
        logger.debug(f"read {path}: nothing to report")
        return
    lost = [event for event in report if event.code not in BENIGN_PARSE_CODES]
    detail = _tally(event.code for event in report)
    if not lost:
        logger.debug(
            f"read {path}: {len(report)} declaration(s) ignored, "
            f"nothing lost ({detail})"
        )
        return
    logger.warning(
        f"read {path}: {len(lost)} declaration(s) dropped or ignored, "
        f"their content is not in the parse result ({detail}); "
        f"first: {lost[0].message}"
    )


def report_dump(path: Path | str, report: DumpReport) -> None:
    """把一次写出的报告汇总成一行日志。

    「有损」直接用 llp 的 ``DumpReport.lossy``：它已经把「改变了词元结构但正文与时间都还在」
    的那种（``bracket-first-tag-adds-token``）排除在外，而那一类正是本项目产物的常态。
    """
    if not report:
        logger.debug(f"wrote {path}: lossless")
        return
    lossy = report.lossy
    detail = _tally(event.code for event in report)
    if not lossy:
        logger.debug(
            f"wrote {path}: {len(report)} structural note(s), nothing lost ({detail})"
        )
        return
    logger.warning(
        f"wrote {path}: {len(lossy)} event(s) that re-reading cannot recover "
        f"({detail}); first: {lossy[0].message}"
    )
