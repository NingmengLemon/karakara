"""LRC 的读与写。

写出格式刻意选 **foobar2000 兼容**的逐字标签（``[mm:ss.xxx]`` 包住每个词）加 3 位
小数，那是本项目产物的主要消费方。读入与写出都交给 ``lemony_lrc_parser``。

``*_with_report`` 两个变体额外返回 llp 的结构化报告（读入侧 ``ParseReport``、写出侧
``DumpReport``）：汇总成日志的活由 :mod:`karakara_core.loss_report` 干，这里只把报告带出来。
"""

from __future__ import annotations

from pathlib import Path

from lemony_lrc_parser import (
    DumpReport,
    Lyrics,
    ParseReport,
    SerializationOptions,
    dump_with_report,
    parse_with_report,
)

#: 本项目固定的写出选项：foobar2000 兼容的逐字标签加 3 位小数。
SERIALIZE = SerializationOptions(
    use_bracket_for_byword_tag=True,
    line_tag_decimal_length=3,
    word_tag_decimal_length=3,
)


def load_lyrics_with_report(path: str | Path) -> tuple[Lyrics, ParseReport]:
    """读入一个 UTF-8 的 LRC 文件，并带回读入报告。"""
    return parse_with_report(Path(path).read_text(encoding="utf-8"))


def load_lyrics(path: str | Path) -> Lyrics:
    """读入一个 UTF-8 的 LRC 文件。"""
    return load_lyrics_with_report(path)[0]


def save_lyrics_with_report(lyrics: Lyrics, path: str | Path) -> DumpReport:
    """写入逐字 LRC（父目录不存在时一并创建），并带回写出报告。"""
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    text, report = dump_with_report(lyrics, options=SERIALIZE)
    output_path.write_text(text, encoding="utf-8")
    return report


def save_lyrics(lyrics: Lyrics, path: str | Path) -> None:
    """写入逐字 LRC；父目录不存在时一并创建。"""
    save_lyrics_with_report(lyrics, path)
