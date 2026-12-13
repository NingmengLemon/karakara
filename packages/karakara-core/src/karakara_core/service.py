"""KaraokeService：把音频 + 行级歌词跑成结构化结果。

这是 core 的服务接口，不是另一套算法：逐行切段、对齐、零长度合并、偏移、裁剪仍然
走 :mod:`karakara_core.core` 里已经稳定的实现，服务层负责的是编排与**可观测性**——
进度、取消、逐行状态和整次运行报告。

``gen_kara`` 兼容包装已移除；CLI、engine
与 app 直接拿 :class:`AlignResult`，不再从日志里猜发生了什么。

设计依据见 ``docs/design/2026-12-08-engine-app-refactor.md`` §5.2 与 §9.1。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from lemony_lrc_parser import LyricLine, Lyrics

from karakara_core.aligner.abc import AbstractAligner, LangCode
from karakara_core.aligner.postprocess import DEGENERATE_RATIO_WARN, ZeroLengthStats
from karakara_core.backends import validate_separator_model
from karakara_core.cancel import CancelToken
from karakara_core.core import (
    FAILURE_WARN_MIN_ATTEMPTED,
    FAILURE_WARN_RATIO,
    ExistingBywordPolicy,
    _align_line,
    _apply_audio_preprocess,
    _apply_offset,
    _check_alignment_health,
    _line_sample_range,
    _preserve_reason,
    _preserved_line,
    _report_zero_length,
    _separate_vocals,
)
from karakara_core.debug import AudioDumper
from karakara_core.errors import Cancelled, InvalidOptions, NoWordTimingError
from karakara_core.offset import build_energy_curve, score_vocal_activity
from karakara_core.preprocess import AudioPreprocessConfig
from karakara_core.reports import (
    LineReport,
    LineStatus,
    ProgressCallback,
    ProgressEvent,
    RunCounts,
    RunReport,
)
from karakara_core.separator.abc import AbstractStemSeparator
from karakara_core.trim import TRIM_WINDOW_MS, TailTrimConfig, trim_window_end
from karakara_core.utils.io import ms2sample
from karakara_core.utils.lang import detect_dominant_lang
from karakara_core.utils.metadata import MetadataFilter

logger = logging.getLogger(__name__)

#: 进度事件里的阶段名。与设计稿 job 状态的 stage 取值一致。
STAGE_SEPARATING = "separating"
STAGE_PREPROCESSING = "preprocessing"
STAGE_OFFSET = "offset"
STAGE_ALIGNING = "aligning"
STAGE_DONE = "done"

#: 流水线阶段的固定顺序，方便调用方校验/渲染。
PIPELINE_STAGES = (
    STAGE_SEPARATING,
    STAGE_PREPROCESSING,
    STAGE_OFFSET,
    STAGE_ALIGNING,
    STAGE_DONE,
)

#: 元数据过滤的「什么都不拦」默认值。``AlignOptions`` 不要求调用方一定给过滤器；
#: CLI 会传入从 TOML 读出来的那个，engine/app 可以显式传自己的。
_EMPTY_METADATA_FILTER = MetadataFilter(
    keywords=[],
    id3_tags=frozenset(),
    parenthetical_markers=[],
    detect_id3_tags=False,
    detect_parenthetical=False,
    detect_pure_numbers=False,
    custom_patterns=[],
)


@dataclass(frozen=True)
class AlignOptions:
    """一次对齐的全部输入选项。

    默认值与现有 CLI 一致：不偏移、不自动估计、活动度阈值 0.01、
    既有逐字行重新对齐、不细分零长度、不裁剪行尾、预处理开启归一化与颤音抑制。

    Attributes:
        aligner_language: 送给对齐器的语言；``"auto"`` 按整首歌判定。
        target_lang: 只对齐该语言的行，其余行原样保留。
        only_lines: 只对齐这些 0-based 行号；其余行原样保留。``None`` 表示全部。
        ja_granularity: 日文片段粒度；``None`` 表示调用方未指定（CLI 会先解析成后端
            默认值，服务层原样透传）。
        offset_ms: **手动**全局偏移（ms）；``None`` 表示不偏移。
        estimate_offset: 是否自动估计偏移；与 ``offset_ms`` 互斥。
        min_vocal_activity: 低于该归一化活动度的行不对齐；``0`` 表示关闭。
        existing_byword_policy: 已有逐字标签的行的处理方式。
        refine_collapsed_words: 是否把零长度单元摊进其后的空隙。
        trim_line_tail: 行尾裁剪配置；``None`` 表示关闭。
        preprocess: 预处理配置。
        metadata_filter: 元数据行过滤器；``None`` 表示不过滤。
        dump_dir: 调试音频导出目录。
        separate_work_dir: 分离中间产物目录；``None`` 用系统临时目录。
        aligner_backend: 对齐后端名，仅写入报告（服务层不负责构造客户端）。
        separator_backend: 分离后端名，仅写入报告。
        separator_model: 分离模型名，写入报告的 ``model`` 字段。
    """

    aligner_language: Literal["auto"] | LangCode = "auto"
    target_lang: LangCode | None = None
    only_lines: tuple[int, ...] | None = None
    ja_granularity: str | None = None
    offset_ms: float | None = None
    estimate_offset: bool = False
    min_vocal_activity: float = 0.01
    existing_byword_policy: ExistingBywordPolicy = "realign"
    refine_collapsed_words: bool = False
    trim_line_tail: TailTrimConfig | None = None
    preprocess: AudioPreprocessConfig = field(default_factory=AudioPreprocessConfig)
    metadata_filter: MetadataFilter | None = None
    dump_dir: str | Path | None = None
    separate_work_dir: str | Path | None = None
    aligner_backend: str | None = None
    separator_backend: str | None = None
    separator_model: str | None = None


@dataclass(frozen=True)
class AlignResult:
    """一次对齐的返回值。

    Attributes:
        lyrics: 对齐后的歌词。core 不负责写盘；调用方自己决定输出路径与格式。
        report: 整次运行的结构化报告。
        vocals_path: 调用方传入的 ``vocals`` 路径；本次分离出来的临时人声轨在读入后
            即删除，因此不会出现在这里。
        duration_ms: 人声轨时长（毫秒）。
    """

    lyrics: Lyrics
    report: RunReport
    vocals_path: Path | None = None
    duration_ms: float = 0.0


class AlignService(Protocol):
    """批处理只依赖这一个方法：测试替身与 engine 适配器都能满足它。"""

    def align(
        self,
        audio: str | Path,
        lyrics: Lyrics,
        *,
        options: AlignOptions | None = None,
        progress: ProgressCallback | None = None,
        cancel: CancelToken | None = None,
        vocals: str | Path | None = None,
    ) -> AlignResult: ...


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


class KaraokeService:
    """编排一次人声分离、预处理、偏移与逐行对齐。

    服务实例持有对齐器与分离器（CLI 在批处理里复用同一对），本身无每首状态；同一
    实例可以连续调用 :meth:`align`。
    """

    def __init__(
        self,
        *,
        aligner: AbstractAligner,
        separator: AbstractStemSeparator | None = None,
    ) -> None:
        self._aligner = aligner
        self._separator = separator

    def align(
        self,
        audio: str | Path,
        lyrics: Lyrics,
        *,
        options: AlignOptions | None = None,
        progress: ProgressCallback | None = None,
        cancel: CancelToken | None = None,
        vocals: str | Path | None = None,
    ) -> AlignResult:
        """根据音频和行级歌词生成词级逐字歌词，并返回结构化报告。

        Args:
            audio: 源音频路径。
            lyrics: 行级歌词；不会被就地修改。
            options: 对齐选项；``None`` 用默认值。
            progress: 进度回调，在每个阶段边界与每处理完一行时调用。
            cancel: 协作式取消 token；在阶段之间与逐行循环里检查。
            vocals: 已分离的人声轨路径。给出时跳过人声分离，预处理照常执行，报告里的
                ``separation_elapsed_s`` 为 ``None``。

        Returns:
            对齐后的歌词、整次运行报告、可选的 vocals 路径与音频时长。

        Raises:
            InvalidOptions: 选项不合法（例如负的 ``min_vocal_activity``）。
            NoWordTimingError: 整首歌没有产出任何词级时间（P0 硬错误）；异常的
                ``report`` 属性带失败当时的逐行报告。
            Cancelled: 调用方取消了这次运行；异常的 ``stage``/``report`` 说明取消
                发生在哪个阶段、已经处理了哪些行。
        """
        options = options if options is not None else AlignOptions()
        validate_separator_model(options.separator_model)
        if options.min_vocal_activity < 0:
            raise InvalidOptions("min_vocal_activity must be non-negative")
        if options.existing_byword_policy not in ("realign", "preserve"):
            raise InvalidOptions(
                f"Unknown existing_byword_policy: {options.existing_byword_policy!r}"
            )

        metadata_filter = options.metadata_filter or _EMPTY_METADATA_FILTER
        working_lyrics = lyrics.copy()
        total_lines = len(working_lyrics)
        selected_lines: set[int] | None = None
        if options.only_lines is not None:
            if not options.only_lines:
                raise InvalidOptions("only_lines 不能是空列表")
            invalid = [
                index
                for index in options.only_lines
                if index < 0 or index >= total_lines
            ]
            if invalid:
                raise InvalidOptions(
                    f"only_lines 越界: {invalid}（共 {total_lines} 行）"
                )
            selected_lines = set(options.only_lines)
        # 只重对齐部分行时，未选中的行必须保持原来的时间；全局偏移只作用于选中的行。
        preserved_unselected = (
            {
                index: _preserved_line(line)
                for index, line in enumerate(working_lyrics)
                if index not in selected_lines
            }
            if selected_lines is not None
            else {}
        )
        dumper = AudioDumper(options.dump_dir)
        line_reports: list[LineReport] = []
        run_warnings: list[str] = []
        artifacts: dict[str, str] = {}
        if vocals is not None:
            artifacts["vocals"] = str(Path(vocals))

        language: LangCode | None = None
        applied_offset = 0.0
        separation_elapsed_s: float | None = None
        alignable = 0
        attempted = 0
        stats = ZeroLengthStats()

        def current_counts() -> RunCounts:
            return RunCounts(
                total_lines=total_lines,
                alignable=alignable,
                attempted=attempted,
                aligned=sum(1 for item in line_reports if item.status == "aligned"),
                preserved=sum(1 for item in line_reports if item.status == "preserved"),
                skipped=sum(1 for item in line_reports if item.status == "skipped"),
                failed=sum(1 for item in line_reports if item.status == "failed"),
                trimmed_lines=sum(1 for item in line_reports if item.trimmed),
                units=stats.units,
                zero_length=stats.zero_length,
            )

        def snapshot(error: str | None = None) -> RunReport:
            return RunReport(
                language=language,
                backend=options.aligner_backend,
                model=options.separator_model,
                offset_ms=applied_offset,
                separation_elapsed_s=separation_elapsed_s,
                counts=current_counts(),
                lines=tuple(line_reports),
                artifacts=dict(artifacts),
                error=error,
                warnings=tuple(run_warnings),
            )

        def check_cancel(stage: str) -> None:
            if cancel is not None and cancel.is_cancelled():
                message = f"cancelled during {stage}"
                raise Cancelled(message, stage=stage, report=snapshot(message))

        def emit(event: ProgressEvent) -> None:
            if progress is not None:
                progress(event)

        check_cancel(STAGE_SEPARATING)
        emit(ProgressEvent(STAGE_SEPARATING, 0, 1, "separating vocals"))
        separation_started = time.perf_counter()
        try:
            vocal_np, sample_rate = _separate_vocals(
                audio,
                separator=self._separator,
                dumper=dumper,
                separate_work_dir=options.separate_work_dir,
                vocals=vocals,
                cancel=cancel,
            )
        except Cancelled as exc:
            if exc.report is None:
                raise Cancelled(
                    str(exc),
                    stage=exc.stage or STAGE_SEPARATING,
                    report=snapshot(str(exc)),
                ) from exc
            raise
        if vocals is None:
            separation_elapsed_s = time.perf_counter() - separation_started
        emit(ProgressEvent(STAGE_SEPARATING, 1, 1, "vocals ready"))
        check_cancel(STAGE_SEPARATING)

        check_cancel(STAGE_PREPROCESSING)
        emit(ProgressEvent(STAGE_PREPROCESSING, 0, 1, "preprocessing vocals"))
        vocal_np = _apply_audio_preprocess(
            vocal_np,
            sample_rate,
            config=options.preprocess,
            dumper=dumper,
        )
        emit(ProgressEvent(STAGE_PREPROCESSING, 1, 1, "vocals preprocessed"))
        check_cancel(STAGE_PREPROCESSING)

        total_samples = vocal_np.shape[-1]
        logger.info(f"Total samples: {total_samples}")
        if options.aligner_language == "auto":
            language = detect_dominant_lang(
                line.text
                for line in working_lyrics
                if line.text and not metadata_filter(line.text)
            )
            if language is None:
                logger.info(
                    "aligner language unresolved, falling back to aligner default"
                )
        else:
            language = options.aligner_language
        logger.info(f"aligner language: {language or 'aligner default'}")

        check_cancel(STAGE_OFFSET)
        emit(ProgressEvent(STAGE_OFFSET, 0, 1, "building energy curves"))
        # 能量曲线只建一次：偏移校验与逐行人声活动度都用它。
        energy_curve = build_energy_curve(vocal_np, sample_rate)
        # 裁剪判定另建一条更细的曲线（20ms）。刻意不动上面那条：偏移估计的两道校验是在
        # 50ms 口径上验过的，换分辨率会动到已经被实测校准过的东西。
        #
        # 窗口不能细于一个采样（build_energy_curve 会把窗口取整成整数个采样），否则曲线
        # 的时间轴与真实时间对不上；采样率很低时要跟着放宽，并把同一个值传给判定函数。
        trim_window_ms = max(TRIM_WINDOW_MS, 1000.0 / sample_rate)
        trim_curve = (
            build_energy_curve(vocal_np, sample_rate, trim_window_ms)
            if options.trim_line_tail is not None
            else None
        )
        applied_offset = _apply_offset(
            working_lyrics,
            vocal_np,
            sample_rate,
            metadata_filter=metadata_filter,
            offset_ms=options.offset_ms,
            estimate=options.estimate_offset,
            energy_curve=energy_curve,
        )
        emit(ProgressEvent(STAGE_OFFSET, 1, 1, f"offset {applied_offset:+.0f}ms"))
        check_cancel(STAGE_OFFSET)

        def finish_line(
            index: int,
            text: str,
            output: LyricLine,
            status: LineStatus,
            reason: str | None,
            *,
            line_stats: ZeroLengthStats | None = None,
            trimmed: bool = False,
            warnings: tuple[str, ...] = (),
        ) -> None:
            line_reports.append(
                _build_line_report(
                    index=index,
                    text=text,
                    status=status,
                    reason=reason,
                    line=output,
                    line_stats=line_stats,
                    trimmed=trimmed,
                    warnings=warnings,
                )
            )
            detail = f" ({reason})" if reason else ""
            emit(
                ProgressEvent(
                    STAGE_ALIGNING,
                    index + 1,
                    total_lines,
                    f"{status} line {index}{detail}",
                    line_index=index,
                    line_text=text,
                )
            )

        result = Lyrics(metadata=working_lyrics.metadata)
        emit(ProgressEvent(STAGE_ALIGNING, 0, total_lines, "aligning lines"))
        for index, line in enumerate(working_lyrics):
            check_cancel(STAGE_ALIGNING)
            text = line.text
            if selected_lines is not None and index not in selected_lines:
                output = preserved_unselected.get(index) or _preserved_line(line)
                result.append(output)
                finish_line(index, text, output, "preserved", "not-selected")
                continue
            preserve_reason = _preserve_reason(
                line,
                text,
                index=index,
                target_lang=options.target_lang,
                metadata_filter=metadata_filter,
                existing_byword_policy=options.existing_byword_policy,
            )
            if preserve_reason is not None:
                output = _preserved_line(line)
                result.append(output)
                finish_line(index, text, output, "preserved", preserve_reason)
                continue

            alignable += 1
            start, end = _line_sample_range(working_lyrics, index, sample_rate)
            logger.info(f"aligning line {index}: sample_point[{start}, {end}] {text!r}")
            if start >= total_samples:
                logger.warning(
                    f"Line {index}: audio segment out of bounds: [{start}, {end}] "
                    f"(total samples: {total_samples}), preserving original"
                )
                output = _preserved_line(line)
                result.append(output)
                finish_line(index, text, output, "skipped", "out-of-bounds")
                continue
            if end is not None:
                if end <= start:
                    logger.warning(
                        f"Line {index}: invalid audio segment: "
                        f"[{start}, {end}], preserving original"
                    )
                    output = _preserved_line(line)
                    result.append(output)
                    finish_line(index, text, output, "skipped", "invalid-segment")
                    continue
                # 行尾正好等于音频末尾是合法区间；超过时夹到最后采样，不能整行跳过。
                end = min(end, total_samples)

            segment_end = end if end is not None else total_samples
            trimmed = False
            line_warnings: list[str] = []
            if options.trim_line_tail is not None and trim_curve is not None:
                decision = trim_window_end(
                    trim_curve,
                    start / sample_rate * 1000,
                    segment_end / sample_rate * 1000,
                    config=options.trim_line_tail,
                    window_ms=trim_window_ms,
                )
                if decision.trimmed:
                    logger.info(
                        f"trimmed line {index} tail: {decision.reason} "
                        f"({segment_end / sample_rate * 1000:.0f}ms -> "
                        f"{decision.end_ms:.0f}ms)"
                    )
                    segment_end = min(
                        segment_end, ms2sample(decision.end_ms, sample_rate)
                    )
                    trimmed = True
                    line_warnings.append(f"trimmed tail: {decision.reason}")
                else:
                    logger.debug(f"line {index} tail not trimmed: {decision.reason}")

            activity = score_vocal_activity(
                energy_curve,
                start_ms=start / sample_rate * 1000,
                end_ms=segment_end / sample_rate * 1000,
            )
            if options.min_vocal_activity > 0 and activity < options.min_vocal_activity:
                logger.info(
                    f"skip low vocal activity line {index}: "
                    f"activity={activity:.3f} "
                    f"< threshold={options.min_vocal_activity:.3f}: {text!r}"
                )
                line_warnings.append(
                    f"vocal activity {activity:.3f} < "
                    f"threshold {options.min_vocal_activity:.3f}"
                )
                output = _preserved_line(line)
                result.append(output)
                finish_line(
                    index,
                    text,
                    output,
                    "skipped",
                    "low-vocal-activity",
                    trimmed=trimmed,
                    warnings=tuple(line_warnings),
                )
                continue

            audio_piece = (
                vocal_np[:, start:segment_end]
                if segment_end < total_samples
                else vocal_np[:, start:]
            )
            aligned_line, line_stats = _align_line(
                line,
                text,
                index=index,
                audio=audio_piece,
                sample_rate=sample_rate,
                aligner=self._aligner,
                dumper=dumper,
                language=language,
                ja_granularity=options.ja_granularity,
                refine_collapsed=options.refine_collapsed_words,
            )
            stats = stats.merged_with(line_stats)
            attempted += 1
            line_warnings.extend(_zero_length_warnings(line_stats))
            if aligned_line is None:
                line_warnings.append(
                    "alignment result unusable; original line preserved"
                )
                output = _preserved_line(line)
                result.append(output)
                finish_line(
                    index,
                    text,
                    output,
                    "failed",
                    "no-word-timing",
                    line_stats=line_stats,
                    trimmed=trimmed,
                    warnings=tuple(line_warnings),
                )
                continue
            result.append(aligned_line)
            finish_line(
                index,
                text,
                aligned_line,
                "aligned",
                None,
                line_stats=line_stats,
                trimmed=trimmed,
                warnings=tuple(line_warnings),
            )

        check_cancel(STAGE_ALIGNING)
        word_timed = any(
            token.start is not None for line in result for token in line.content
        )
        failed = sum(1 for item in line_reports if item.status == "failed")
        try:
            _check_alignment_health(
                attempted=attempted,
                failed=failed,
                alignable=alignable,
                word_timed=word_timed,
            )
        except NoWordTimingError as exc:
            message = str(exc)
            raise NoWordTimingError(message, report=snapshot(message)) from exc

        if options.trim_line_tail is not None:
            trimmed_lines = sum(1 for item in line_reports if item.trimmed)
            logger.info(
                f"trimmed the tail of {trimmed_lines}/{attempted} aligned line(s) "
                f"(窗口右端提前到人声结束 + {options.trim_line_tail.margin_ms}ms)"
            )
        _report_zero_length(stats)
        if alignable == 0 and not word_timed:
            run_warnings.append("no alignable lines; output has no word-level timing")
        elif attempted == 0 and alignable > 0 and word_timed:
            run_warnings.append(
                "no lines were sent to the aligner; word timings come only "
                "from preserved lines"
            )
        if (
            attempted >= FAILURE_WARN_MIN_ATTEMPTED
            and failed / attempted >= FAILURE_WARN_RATIO
        ):
            run_warnings.append(
                f"{failed}/{attempted} line(s) failed alignment; originals preserved"
            )
        check_cancel(STAGE_DONE)
        emit(ProgressEvent(STAGE_DONE, 1, 1, "finished"))
        duration_ms = total_samples / sample_rate * 1000 if sample_rate else 0.0
        return AlignResult(
            lyrics=result,
            report=snapshot(),
            vocals_path=Path(vocals) if vocals is not None else None,
            duration_ms=duration_ms,
        )
