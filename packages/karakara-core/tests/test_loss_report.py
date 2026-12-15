"""读写丢失汇总的日志级别与措辞。

分两半：一半用**真实输入**触发 llp 的事件（这样代码表与 llp 的实际行为绑在一起，而不是
我凭文档抄的），一半钉住分级策略本身。

起因：llp 从 0.5.0 起给出结构化报告，而 karakara 把它的日志压到 INFO，逐行细节只剩一半
可见。接上报告之后必须把「什么算丢信息」定下来，否则真实语料里 10.1% 的文件会因为
``end-marker-ignored`` 这种良性事件而刷告警（数字与依据见 karakara_core/loss_report.py）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import get_args

import pytest
from karakara_core import loss_report
from karakara_core.utils.lrc import SERIALIZE, save_lyrics_with_report
from lemony_lrc_parser import (
    BasicLyricLine,
    DumpReport,
    LyricLine,
    Lyrics,
    LyricToken,
    ParseReport,
    dump_with_report,
    parse_lrc,
    parse_with_report,
)
from lemony_lrc_parser.report import ParseEventCode

LOGGER = "karakara_core.loss_report"
PATH = Path("song.lrc")


def _parse(raw: str) -> ParseReport:
    _lyrics, report = parse_with_report(raw)
    return report


def _dump(lyrics: Lyrics) -> DumpReport:
    _text, report = dump_with_report(lyrics, options=SERIALIZE)
    return report


def _levels(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == LOGGER]


# --------------------------------------------------------------------------
# 读入侧
# --------------------------------------------------------------------------


def test_clean_file_only_logs_debug(caplog: pytest.LogCaptureFixture) -> None:
    report = _parse("[00:05.00]hello\n")
    assert not report, "干净文件的报告应当是空的"

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_parse(PATH, report)

    levels = _levels(caplog)
    assert [level for level, _ in levels] == [logging.DEBUG]
    assert "nothing to report" in levels[0][1]


def test_lone_end_marker_is_benign(caplog: pytest.LogCaptureFixture) -> None:
    """文件开头那条没有正文的占位时间戳行：实测占真实语料的 10.1%，不该告警。

    llp 在 0.5.0b3 把它算进 ``STRICT_ERROR_CODES``（strict 模式会因此拒绝文件），但它丢掉
    的不是信息：没有正文的时间戳行本来就不承载歌词，丢的只是一个时间点。llp 在 0.5.0rc1 里
    也改成了同样的判断（移出 strict）。
    """
    report = _parse("[00:00.00]\n[00:05.00]hello\n")
    assert [event.code for event in report] == ["end-marker-ignored"]

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_parse(PATH, report)

    levels = _levels(caplog)
    assert [level for level, _ in levels] == [logging.DEBUG]
    assert "nothing lost" in levels[0][1]
    assert "end-marker-ignored 1" in levels[0][1]


def test_orphaned_line_warns(caplog: pytest.LogCaptureFixture) -> None:
    """整行没有时间锚点会被丢掉，那是真的少了一句歌词。"""
    report = _parse("hello\n[00:05.00]world\n")
    assert [event.code for event in report] == ["orphaned-line"]

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_parse(PATH, report)

    levels = _levels(caplog)
    assert [level for level, _ in levels] == [logging.WARNING]
    assert "orphaned-line 1" in levels[0][1]
    assert "orphaned lyric line" in levels[0][1], "首条事件的可读描述应当带上"


def test_ignored_byword_tag_warns(caplog: pytest.LogCaptureFixture) -> None:
    """越界的逐字标记被忽略，丢掉的是词级时间。"""
    report = _parse("[00:05.00]a<00:04.00>b\n")
    assert [event.code for event in report] == ["byword-before-line-start"]

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_parse(PATH, report)

    assert [level for level, _ in _levels(caplog)] == [logging.WARNING]


def test_benign_codes_are_a_deliberate_short_list() -> None:
    """豁免清单必须短且经过实测，改它就得改这里。

    默认方向是安全的：llp 将来新增的事件代码不在这个集合里，就会走 warning 那一档，
    不会静默。所以要豁免只能显式加一行，并带上实测依据（``end-marker-ignored`` 的依据
    见 karakara_core/loss_report.py 的模块 docstring：它只丢一个时间点，真实语料里 10.1% 的
    文件命中它，共 2600 条）。
    """
    assert loss_report.BENIGN_PARSE_CODES == {"end-marker-ignored", "line-filtered"}


def test_benign_codes_are_ones_llp_can_actually_emit() -> None:
    """豁免的代码必须真的在 llp 的代码表里。

    否则 llp 给某个事件改名之后，这里的豁免会变成一条永远不命中的死规则，而那个事件会
    悄悄回到 warning 或者悄悄漏掉。
    """
    assert loss_report.BENIGN_PARSE_CODES <= set(get_args(ParseEventCode))


# --------------------------------------------------------------------------
# 写出侧
# --------------------------------------------------------------------------


def test_lossless_dump_only_logs_debug(caplog: pytest.LogCaptureFixture) -> None:
    lyrics = parse_lrc("[00:05.00]hello\n")
    report = _dump(lyrics)
    assert not report

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_dump(PATH, report)

    levels = _levels(caplog)
    assert [level for level, _ in levels] == [logging.DEBUG]
    assert "lossless" in levels[0][1]


def test_structural_note_is_benign(caplog: pytest.LogCaptureFixture) -> None:
    """首词元延迟的方括号写法：读回来多一个零文本词元，正文与时间都不丢。

    这正是本项目产物的常态（实测 6659 个真实文件里 5 个命中，共 145 条），不能告警。
    """
    lyrics = Lyrics(
        [LyricLine(start=1000, content=BasicLyricLine([LyricToken("abc", 2000, 3000)]))]
    )
    report = _dump(lyrics)
    assert [event.code for event in report] == ["bracket-first-tag-adds-token"]

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_dump(PATH, report)

    levels = _levels(caplog)
    assert [level for level, _ in levels] == [logging.DEBUG]
    assert "nothing lost" in levels[0][1]


def test_lines_that_would_split_on_re_read_warn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """首词元延迟且后面没有别的标签：读回来会变成两行、正文重复，那是真丢结构。"""
    lyrics = Lyrics(
        [LyricLine(start=1000, content=BasicLyricLine([LyricToken("abc", 2000, None)]))]
    )
    report = _dump(lyrics)
    assert [event.code for event in report] == ["bracket-first-tag-splits-line"]

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_dump(PATH, report)

    levels = _levels(caplog)
    assert [level for level, _ in levels] == [logging.WARNING]
    assert "re-reading cannot recover" in levels[0][1]


def test_textless_reference_warns(caplog: pytest.LogCaptureFixture) -> None:
    """没有正文的参考行写不出来，成品里会少一行翻译。"""
    lyrics = Lyrics(
        [
            LyricLine(
                start=0,
                content=BasicLyricLine([LyricToken("a", None, None)]),
                reference_lines=[BasicLyricLine([])],
            )
        ]
    )
    report = _dump(lyrics)
    assert [event.code for event in report] == ["textless-reference-skipped"]

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        loss_report.report_dump(PATH, report)

    assert [level for level, _ in _levels(caplog)] == [logging.WARNING]


# --------------------------------------------------------------------------
# 与 llp 的接口
# --------------------------------------------------------------------------


def test_save_returns_the_report_and_still_writes_the_file(tmp_path: Path) -> None:
    """带上报告之后文本必须与原来一字不差。"""
    lyrics = parse_lrc("[00:05.00]hello\n")
    target = tmp_path / "out.lrc"

    report = save_lyrics_with_report(lyrics, target)

    assert not report
    assert target.read_text(encoding="utf-8") == lyrics.dumps(options=SERIALIZE)


def test_save_creates_missing_parents(tmp_path: Path) -> None:
    target = tmp_path / "deep" / "out.lrc"

    save_lyrics_with_report(parse_lrc("[00:05.00]hello\n"), target)

    assert target.is_file()


def test_process_job_reports_both_sides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """接线：流水线里读入与写出各要报一行。

    把服务层换成直通，于是这个用例只考「有没有把报告接出去」，不碰音频链路。
    摘掉 ``process_job`` 里任何一半报告调用都会红。
    """
    from karakara_core.cancel import CancelToken
    from karakara_core.cli import batch
    from karakara_core.reports import ProgressCallback, RunReport
    from karakara_core.service import AlignOptions, AlignResult
    from karakara_core.utils.metadata import MetadataFilter

    lyrics_path = tmp_path / "song.lrc"
    lyrics_path.write_text("[00:00.00]\n[00:05.00]hello\n", encoding="utf-8")
    audio_path = tmp_path / "song.mp3"
    audio_path.write_bytes(b"audio")
    output_path = tmp_path / "out.lrc"

    seen: list[str] = []
    monkeypatch.setattr(
        loss_report, "report_parse", lambda path, _r: seen.append(f"parse {path.name}")
    )
    monkeypatch.setattr(
        loss_report, "report_dump", lambda path, _r: seen.append(f"dump {path.name}")
    )

    class FakeService:
        def align(
            self,
            audio: object,
            lyrics: Lyrics,
            *,
            options: AlignOptions | None = None,
            progress: ProgressCallback | None = None,
            cancel: CancelToken | None = None,
            vocals: object = None,
        ) -> AlignResult:
            return AlignResult(lyrics=lyrics, report=RunReport(), duration_ms=0.0)

    batch.process_job(
        batch.BatchJob(lyrics_path, audio_path, output_path),
        service=FakeService(),
        options=AlignOptions(
            metadata_filter=MetadataFilter(
                keywords=[],
                id3_tags=frozenset(),
                parenthetical_markers=[],
                detect_id3_tags=False,
                detect_parenthetical=False,
                detect_pure_numbers=False,
                custom_patterns=[],
            ),
            min_vocal_activity=0,
        ),
    )

    assert seen == ["parse song.lrc", "dump out.lrc"]
    assert output_path.is_file(), "接上报告之后产物照旧要写出来"
