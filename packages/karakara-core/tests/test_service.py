"""服务层（``KaraokeService``）的行为：报告、进度、取消与 P0 失败路径。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest
import soundfile as sf
from karakara_core.cancel import Cancellation
from karakara_core.capability import AlignedWord, LangCode
from karakara_core.errors import Cancelled, InvalidOptions, NoWordTimingError
from karakara_core.pipeline import ExistingBywordPolicy
from karakara_core.preprocess import AudioPreprocessConfig
from karakara_core.reports import ProgressEvent, RunCounts
from karakara_core.service import AlignOptions, KaraokeService
from karakara_core.trim import TailTrimConfig
from karakara_core.utils.metadata import MetadataFilter
from lemony_lrc_parser import BasicLyricLine, LyricLine, Lyrics, LyricToken

#: 与 test_core 一样取一个非 44100 的采样率：能证明主进程用的是人声轨的原生采样率。
TEST_SAMPLE_RATE = 10


class FakeSeparator:
    """把预先准备好的数组写成 WAV 当作人声轨，并记录调用。"""

    VOCAL_STEM_NAME: ClassVar[str] = "vocals"

    def __init__(self, vocal: np.ndarray) -> None:
        self._vocal = vocal
        self.calls: list[tuple[Path, Path, list[str] | None]] = []

    def separate(
        self,
        audio_path: str | Path,
        dest_dir: str | Path,
        *,
        stems: Sequence[str] | None = None,
    ) -> dict[str, Path]:
        requested = list(stems) if stems is not None else [self.VOCAL_STEM_NAME]
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / f"{self.VOCAL_STEM_NAME}.wav"
        data = self._vocal.T if self._vocal.ndim == 2 else self._vocal
        sf.write(str(path), data, TEST_SAMPLE_RATE, subtype="FLOAT")
        self.calls.append((Path(audio_path), dest, requested))
        return {self.VOCAL_STEM_NAME: path}


class FakeAligner:
    """按文本决定对齐结果；记录收到的文本与音频。"""

    def __init__(self, impl: Callable[[str], list[AlignedWord]]) -> None:
        self._impl = impl
        self.received_texts: list[str] = []
        self.received_audio: list[np.ndarray] = []

    def align(
        self,
        audio: np.ndarray,
        text: str,
        sample_rate: int = 44100,
        *,
        language: LangCode | None = None,
        ja_granularity: str | None = None,
    ) -> list[AlignedWord]:
        self.received_texts.append(text)
        self.received_audio.append(audio)
        return self._impl(text)


def _metadata_filter(*keywords: str) -> MetadataFilter:
    return MetadataFilter(
        keywords=list(keywords),
        id3_tags=frozenset(),
        parenthetical_markers=[],
        detect_id3_tags=False,
        detect_parenthetical=False,
        detect_pure_numbers=False,
        custom_patterns=[],
    )


def _options(
    *,
    target_lang: str | None = None,
    existing_byword_policy: ExistingBywordPolicy = "realign",
    aligner_language: str = "ja",
    trim_line_tail: TailTrimConfig | None = None,
    refine_collapsed_words: bool = False,
    min_vocal_activity: float = 0.0,
    offset_ms: float | None = 0.0,
    metadata_filter: MetadataFilter | None = None,
    aligner_backend: str | None = "hfa",
    separator_model: str | None = None,
    only_lines: tuple[int, ...] | None = None,
) -> AlignOptions:
    return AlignOptions(
        aligner_language=aligner_language,
        target_lang=target_lang,
        only_lines=only_lines,
        existing_byword_policy=existing_byword_policy,
        trim_line_tail=trim_line_tail,
        refine_collapsed_words=refine_collapsed_words,
        min_vocal_activity=min_vocal_activity,
        offset_ms=offset_ms,
        metadata_filter=metadata_filter,
        aligner_backend=aligner_backend,
        separator_model=separator_model,
        preprocess=AudioPreprocessConfig(
            normalize=False, suppress_vibrato=False, compress=False
        ),
    )


def _words(*specs: tuple[str, int, int]) -> list[AlignedWord]:
    return [AlignedWord(word=text, position=(start, end)) for text, start, end in specs]


def _service(
    vocal: np.ndarray,
    impl: Callable[[str], list[AlignedWord]],
) -> tuple[KaraokeService, FakeAligner, FakeSeparator]:
    aligner = FakeAligner(impl)
    separator = FakeSeparator(vocal)
    return KaraokeService(aligner=aligner, separator=separator), aligner, separator


# --------------------------------------------------------------------------
# 默认值
# --------------------------------------------------------------------------


def test_service_can_use_supplied_vocals_without_a_separator(tmp_path: Path) -> None:
    vocals = np.ones((2, 100), dtype=np.float32) * 0.1
    vocals_path = tmp_path / "vocals.wav"
    sf.write(str(vocals_path), vocals.T, TEST_SAMPLE_RATE, subtype="FLOAT")
    aligner = FakeAligner(lambda text: _words((text, 0, 100)))
    service = KaraokeService(aligner=aligner, separator=None)

    result = service.align(
        vocals_path,
        Lyrics.loads("[00:00.00]A\n"),
        options=_options(),
        vocals=vocals_path,
    )

    assert result.report.counts.aligned == 1
    assert aligner.received_texts == ["A"]


def test_unsafe_separator_model_is_rejected_before_separation() -> None:
    audio = np.ones((2, 10), dtype=np.float32)
    service, aligner, separator = _service(audio, lambda _text: [])

    with pytest.raises(InvalidOptions, match="非法分离模型名"):
        service.align(
            "ignored.wav",
            Lyrics.loads("[00:00.00]hello"),
            options=_options(separator_model="hf://attacker/evil"),
        )

    assert separator.calls == []
    assert aligner.received_texts == []


def test_align_options_defaults_match_the_existing_pipeline() -> None:
    options = AlignOptions()

    assert options.aligner_language == "auto"
    assert options.target_lang is None
    assert options.ja_granularity is None
    assert options.offset_ms is None
    assert options.estimate_offset is False
    assert options.min_vocal_activity == 0.01
    assert options.existing_byword_policy == "realign"
    assert options.refine_collapsed_words is False
    assert options.trim_line_tail is None
    assert options.metadata_filter is None
    assert options.preprocess.normalize is True
    assert options.preprocess.suppress_vibrato is True
    assert options.preprocess.compress is False


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------


def test_only_lines_aligns_selected_lines_and_preserves_others() -> None:
    audio = np.ones((2, 100), dtype=np.float32)
    lyrics = Lyrics.loads("[00:01.00]A\n[00:02.00]B\n[00:03.00]C\n")
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    result = service.align(
        "ignored.wav",
        lyrics,
        options=_options(only_lines=(1,)),
    )

    assert aligner.received_texts == ["B"]
    assert [line.status for line in result.report.lines] == [
        "preserved",
        "aligned",
        "preserved",
    ]
    assert [line.reason for line in result.report.lines] == [
        "not-selected",
        None,
        "not-selected",
    ]
    assert result.report.counts == RunCounts(
        total_lines=3,
        alignable=1,
        attempted=1,
        aligned=1,
        preserved=2,
        units=1,
    )


def test_only_lines_keeps_unselected_times_when_offset_is_set() -> None:
    audio = np.ones((2, 100), dtype=np.float32)
    lyrics = Lyrics.loads("[00:01.00]A\n[00:02.00]B\n[00:03.00]C\n")
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    result = service.align(
        "ignored.wav",
        lyrics,
        options=_options(only_lines=(1,), offset_ms=500.0),
    )

    assert aligner.received_texts == ["B"]
    assert [line.start for line in result.lyrics] == [1_000, 2_500, 3_000]


def test_only_lines_rejects_out_of_range() -> None:
    audio = np.ones((2, 100), dtype=np.float32)
    lyrics = Lyrics.loads("[00:01.00]A\n")
    service, _aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    with pytest.raises(InvalidOptions):
        service.align("ignored.wav", lyrics, options=_options(only_lines=(1,)))


class _SlowSeparator:
    VOCAL_STEM_NAME: ClassVar[str] = "vocals"

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = False

    def separate(
        self,
        audio_path: str | Path,
        dest_dir: str | Path,
        *,
        stems: Sequence[str] | None = None,
    ) -> dict[str, Path]:
        del audio_path, dest_dir, stems
        self.started.set()
        self.release.wait(timeout=5.0)
        return {self.VOCAL_STEM_NAME: Path("unused.wav")}

    def close(self) -> None:
        self.closed = True
        self.release.set()


def test_cancel_terminates_blocking_separator() -> None:
    separator = _SlowSeparator()
    service = KaraokeService(
        aligner=FakeAligner(lambda text: _words((text, 0, 100))),
        separator=separator,
    )
    cancel = Cancellation()
    errors: list[BaseException] = []

    def run() -> None:
        try:
            service.align(
                "ignored.wav",
                Lyrics.loads("[00:01.00]A\n"),
                options=_options(),
                cancel=cancel,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert separator.started.wait(timeout=5.0)
    cancel.cancel()
    thread.join(timeout=5.0)

    assert not thread.is_alive()
    assert errors and isinstance(errors[0], Cancelled)
    assert errors[0].report is not None
    assert not separator.closed, "core 只抛出取消，不再直接关闭节点"
    separator.release.set()


def test_report_tracks_line_statuses_reasons_and_counts() -> None:
    audio = np.ones((2, 100), dtype=np.float32)
    lyrics = Lyrics.loads(
        "[00:00.00]作词 : someone\n"
        "[00:01.00]bad\n"
        "[00:02.00]あいつも\n"
        "[00:03.00]he[00:03.10]llo[00:03.20]\n"
        "[00:20.00]out"
    )

    def impl(text: str) -> list[AlignedWord]:
        if text == "bad":
            raise RuntimeError("aligner unavailable")
        return _words((text, 0, 100))

    service, aligner, _separator = _service(audio, impl)
    result = service.align(
        "ignored.wav",
        lyrics,
        options=_options(
            existing_byword_policy="preserve",
            metadata_filter=_metadata_filter("作词"),
        ),
    )

    report = result.report
    assert [item.status for item in report.lines] == [
        "preserved",
        "failed",
        "aligned",
        "preserved",
        "skipped",
    ]
    assert [item.reason for item in report.lines] == [
        "metadata",
        "no-word-timing",
        None,
        "existing-byword",
        "out-of-bounds",
    ]
    assert report.counts == RunCounts(
        total_lines=5,
        alignable=3,
        attempted=2,
        aligned=1,
        preserved=2,
        skipped=1,
        failed=1,
        trimmed_lines=0,
        units=1,
        zero_length=0,
    )
    assert report.language == "ja"
    assert report.backend == "hfa"
    assert report.model is None
    assert report.offset_ms == 0.0
    assert report.separation_elapsed_s is not None
    assert report.separation_elapsed_s >= 0.0
    assert report.artifacts == {}
    assert report.error is None
    assert report.succeeded
    assert result.duration_ms == pytest.approx(10_000.0)
    assert aligner.received_texts == ["bad", "あいつも"]

    aligned = report.lines[2]
    assert aligned.start_ms == 2000.0
    assert aligned.end_ms == 2100.0
    assert aligned.units == 1
    assert aligned.zero_length == 0
    assert aligned.first_token_start == 2000.0
    assert aligned.last_token_end == 2100.0
    assert aligned.coverage == pytest.approx(1.0)
    assert not aligned.trimmed
    assert aligned.warnings == ()

    metadata_line = report.lines[0]
    assert metadata_line.start_ms == 0.0
    assert metadata_line.end_ms is None
    assert metadata_line.first_token_start is None
    assert metadata_line.last_token_end is None
    assert metadata_line.coverage is None

    existing_byword = report.lines[3]
    # 首词元的 start 由行首标签继承（解析器用 ``None`` 表示），所以第一个**显式**
    # 词级起点是 3100；覆盖率也只按显式时间算。
    assert existing_byword.first_token_start == 3100.0
    assert existing_byword.last_token_end == 3200.0
    assert existing_byword.coverage == pytest.approx(0.5)

    failed = report.lines[1]
    assert failed.first_token_start is None
    assert failed.last_token_end is None
    assert failed.coverage is None


def test_target_language_lines_are_reported_as_preserved() -> None:
    audio = np.ones((2, 20), dtype=np.float32)
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.00]hello"),
        options=_options(target_lang="ja"),
    )

    report = result.report
    assert [item.status for item in report.lines] == ["preserved"]
    assert report.lines[0].reason == "target-language"
    assert report.counts.total_lines == 1
    assert report.counts.preserved == 1
    assert report.counts.alignable == 0
    assert aligner.received_texts == []
    assert any("no alignable lines" in item for item in report.warnings)


def test_audio_window_problems_are_skipped_with_reasons() -> None:
    audio = np.ones((2, 100), dtype=np.float32)
    service, _aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))
    # 解析器会丢弃「行尾早于行首」的标签，也会按时间排序，所以这个分支只能由
    # 程序化构造的歌词触发（engine/app 可能带着自己的编辑结果来）。
    lyrics = Lyrics(
        [
            LyricLine(
                start=5000,
                end=1000,
                content=BasicLyricLine([LyricToken(content="late")]),
            ),
            LyricLine(
                start=1000,
                content=BasicLyricLine([LyricToken(content="early")]),
            ),
        ]
    )

    result = service.align("ignored.wav", lyrics, options=_options())

    report = result.report
    assert report.lines[0].status == "skipped"
    assert report.lines[0].reason == "invalid-segment"
    assert report.lines[1].status == "aligned"
    assert report.counts.skipped == 1


def test_low_vocal_activity_lines_are_skipped_with_reason() -> None:
    audio = np.zeros((2, 100), dtype=np.float32)
    audio[:, :20] = 1.0
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.00]first\n[00:05.00]silent"),
        options=_options(min_vocal_activity=0.01),
    )

    report = result.report
    assert report.lines[0].status == "aligned"
    assert report.lines[1].status == "skipped"
    assert report.lines[1].reason == "low-vocal-activity"
    assert any("vocal activity" in item for item in report.lines[1].warnings)
    assert aligner.received_texts == ["first"]


def test_trim_is_reported_per_line() -> None:
    audio = np.zeros((2, 200), dtype=np.float32)
    audio[:, :30] = 0.5
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.00]first\n[00:10.00]second"),
        options=_options(trim_line_tail=TailTrimConfig()),
    )

    report = result.report
    assert report.lines[0].status == "aligned"
    assert report.lines[0].trimmed
    assert any("trimmed tail" in item for item in report.lines[0].warnings)
    assert report.counts.trimmed_lines == 1
    assert aligner.received_audio[0].shape == (2, 33)


def test_zero_length_units_are_reported_per_line() -> None:
    audio = np.ones((2, 10), dtype=np.float32)
    service, _aligner, _separator = _service(
        audio,
        lambda _text: _words(("あ", 0, 200), ("い", 200, 200), ("うえお", 200, 600)),
    )

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.00]あいうえお"),
        options=_options(),
    )

    line = result.report.lines[0]
    assert line.status == "aligned"
    assert line.units == 3
    assert line.zero_length == 1
    assert any("zero-length" in item for item in line.warnings)
    assert result.report.counts.units == 3
    assert result.report.counts.zero_length == 1


# --------------------------------------------------------------------------
# 进度
# --------------------------------------------------------------------------


def test_progress_events_follow_the_stage_order_and_per_line_counts() -> None:
    audio = np.ones((2, 20), dtype=np.float32)
    service, _aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))
    events: list[ProgressEvent] = []

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.00]one\n[00:01.00]two"),
        options=_options(aligner_language="en"),
        progress=events.append,
    )

    assert [event.stage for event in events] == [
        "separating",
        "separating",
        "preprocessing",
        "preprocessing",
        "offset",
        "offset",
        "aligning",
        "aligning",
        "aligning",
        "done",
    ]
    assert [(event.current, event.total) for event in events] == [
        (0, 1),
        (1, 1),
        (0, 1),
        (1, 1),
        (0, 1),
        (1, 1),
        (0, 2),
        (1, 2),
        (2, 2),
        (1, 1),
    ]
    aligning = [event for event in events if event.stage == "aligning"]
    assert [event.line_index for event in aligning] == [None, 0, 1]
    assert [event.line_text for event in aligning] == [None, "one", "two"]
    assert [event.message for event in aligning] == [
        "aligning lines",
        "aligned line 0",
        "aligned line 1",
    ]
    assert result.report.counts.aligned == 2


# --------------------------------------------------------------------------
# 取消
# --------------------------------------------------------------------------


def test_pre_cancelled_token_stops_before_the_first_stage() -> None:
    cancel = Cancellation()
    cancel.cancel()
    audio = np.ones((2, 20), dtype=np.float32)
    service, aligner, separator = _service(audio, lambda text: _words((text, 0, 100)))
    events: list[ProgressEvent] = []

    with pytest.raises(Cancelled) as info:
        service.align(
            "ignored.wav",
            Lyrics.loads("[00:00.00]one"),
            options=_options(),
            progress=events.append,
            cancel=cancel,
        )

    assert info.value.stage == "separating"
    assert info.value.report is not None
    assert "cancelled during separating" in str(info.value)
    assert info.value.report.error == "cancelled during separating"
    assert info.value.report.lines == ()
    assert events == []
    assert aligner.received_texts == []
    assert separator.calls == []


def test_cancel_between_lines_raises_and_reports_completed_lines() -> None:
    cancel = Cancellation()
    audio = np.ones((2, 20), dtype=np.float32)
    service, _aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    def progress(event: ProgressEvent) -> None:
        if event.stage == "aligning" and event.line_index == 0:
            cancel.cancel()

    with pytest.raises(Cancelled) as info:
        service.align(
            "ignored.wav",
            Lyrics.loads("[00:00.00]one\n[00:01.00]two"),
            options=_options(aligner_language="en"),
            progress=progress,
            cancel=cancel,
        )

    assert info.value.stage == "aligning"
    report = info.value.report
    assert report is not None
    assert report.error == "cancelled during aligning"
    assert [item.status for item in report.lines] == ["aligned"]
    assert report.counts.total_lines == 2
    assert report.counts.aligned == 1


def test_cancellation_token_can_be_queried_and_waited_on() -> None:
    cancel = Cancellation()

    assert cancel.is_cancelled() is False
    assert cancel.wait(0) is False

    cancel.cancel()

    assert cancel.is_cancelled() is True
    assert cancel.wait(0) is True


# --------------------------------------------------------------------------
# P0：没有词级时间仍是硬错误，且错误带报告
# --------------------------------------------------------------------------


def test_all_empty_alignments_raise_no_word_timing_with_report() -> None:
    audio = np.ones((2, 10), dtype=np.float32)
    service, _aligner, _separator = _service(audio, lambda _text: [])

    with pytest.raises(NoWordTimingError, match="全部 1 行") as info:
        service.align(
            "ignored.wav",
            Lyrics.loads("[00:00.00]hello"),
            options=_options(),
        )

    report = info.value.report
    assert report is not None
    assert report.error is not None and "全部 1 行" in report.error
    assert report.lines[0].status == "failed"
    assert report.lines[0].reason == "no-word-timing"
    assert report.counts.attempted == 1
    assert report.counts.failed == 1
    assert not report.succeeded


def test_last_line_ending_at_audio_end_is_still_aligned() -> None:
    """下一行起点正好等于音频末尾时，上一行仍是合法区间，不能整行跳过。"""
    audio = np.ones((2, 10), dtype=np.float32)
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.000]first\n[00:01.000]second"),
        options=_options(),
    )

    assert [item.status for item in result.report.lines] == ["aligned", "skipped"]
    assert result.report.lines[1].reason == "out-of-bounds"
    assert aligner.received_texts == ["first"]


def test_non_monotonic_aligner_positions_are_rejected() -> None:
    audio = np.ones((2, 20), dtype=np.float32)
    service, _aligner, _separator = _service(
        audio,
        lambda _text: [
            AlignedWord("a", (1_000, 1_200)),
            AlignedWord("b", (500, 800)),
        ],
    )

    with pytest.raises(NoWordTimingError, match="全部 1 行") as info:
        service.align(
            "ignored.wav",
            Lyrics.loads("[00:00.000]ab"),
            options=_options(),
        )

    report = info.value.report
    assert report is not None
    assert report.lines[0].status == "failed"
    assert report.lines[0].reason == "no-word-timing"


def test_all_lines_out_of_bounds_raise_no_word_timing_with_report() -> None:
    audio = np.ones((2, 10), dtype=np.float32)
    service, aligner, _separator = _service(audio, lambda text: _words((text, 0, 100)))

    with pytest.raises(NoWordTimingError, match="没有任何一行真正送进对齐器") as info:
        service.align(
            "ignored.wav",
            Lyrics.loads("[00:05.00]hello"),
            options=_options(),
        )

    report = info.value.report
    assert report is not None
    assert report.error is not None
    assert "没有任何一行真正送进对齐器" in report.error
    assert report.lines[0].status == "skipped"
    assert report.lines[0].reason == "out-of-bounds"
    assert report.counts.attempted == 0
    assert aligner.received_texts == []


# --------------------------------------------------------------------------
# vocals：跳过分离
# --------------------------------------------------------------------------


def test_vocals_path_skips_separation_and_is_reported(
    tmp_path: Path,
) -> None:
    vocals_path = tmp_path / "vocals.wav"
    vocal = np.ones(20, dtype=np.float32)
    sf.write(str(vocals_path), vocal, TEST_SAMPLE_RATE, subtype="FLOAT")
    service, _aligner, separator = _service(
        np.ones((2, 20), dtype=np.float32),
        lambda text: _words((text, 0, 100)),
    )

    result = service.align(
        "ignored.wav",
        Lyrics.loads("[00:00.00]hello"),
        options=_options(aligner_language="en"),
        vocals=vocals_path,
    )

    assert separator.calls == []
    assert result.vocals_path == vocals_path
    assert result.report.separation_elapsed_s is None
    assert result.report.artifacts == {"vocals": str(vocals_path)}
    assert result.duration_ms == pytest.approx(2000.0)
    assert result.report.lines[0].status == "aligned"
