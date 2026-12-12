from __future__ import annotations

import tempfile
import threading
from logging import getLogger
from pathlib import Path
from typing import Literal

from lemony_lrc_parser import BasicLyricLine, LyricLine, Lyrics, LyricToken
from lemony_lrc_parser.offset import apply_delta
from numpy.typing import NDArray

from karakara_core.aligner.abc import AbstractAligner, AlignedWord, LangCode
from karakara_core.aligner.postprocess import (
    DEGENERATE_RATIO_WARN,
    ZeroLengthStats,
    count_zero_length,
    refine_collapsed_words,
)
from karakara_core.cancel import CancelToken
from karakara_core.debug import AudioDumper
from karakara_core.errors import Cancelled, NoWordTimingError
from karakara_core.offset import (
    DEFAULT_ANCHOR_TOLERANCE_MS,
    estimate_offset,
    suggest_offset_from_onset,
    validate_estimated_offset,
)
from karakara_core.preprocess import (
    AudioPreprocessConfig,
    compress_dynamic_range,
    normalize_loudness,
    suppress_vibrato,
)
from karakara_core.separator.abc import AbstractStemSeparator
from karakara_core.trim import TailTrimConfig
from karakara_core.utils.io import load_audio_native, ms2sample
from karakara_core.utils.lang import detect_lang
from karakara_core.utils.metadata import MetadataFilter

logger = getLogger(__name__)

ExistingBywordPolicy = Literal["realign", "preserve"]


def _separate_vocals(
    audio: str | Path,
    *,
    separator: AbstractStemSeparator,
    dumper: AudioDumper,
    separate_work_dir: str | Path | None = None,
    vocals: str | Path | None = None,
    cancel: CancelToken | None = None,
) -> tuple[NDArray, int]:
    """取得人声轨（必要时先分离），返回 ``(channels, samples)`` 数组与采样率。

    人声轨先由分离器写到临时目录，读回内存后立即删除。采样率取音轨文件的原生值，
    不再假设某个固定值——不同分离模型（Demucs / MDX / RoFormer…）各有自己的
    采样率，主进程没有必要、也不应该替它决定。

    调用方已经持有分离好的人声时传 ``vocals``：跳过分离器，直接读该文件。后续预处理
    照常进行（缓存键包含预处理配置，见设计稿 §6.2）。
    """
    if vocals is not None:
        vocal_np, sample_rate = load_audio_native(vocals)
    else:
        work_root = Path(separate_work_dir) if separate_work_dir is not None else None
        if work_root is not None:
            work_root.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(
            prefix="karakara-sep-", dir=str(work_root) if work_root else None
        ) as tmp:
            if cancel is None:
                stems = separator.separate(
                    audio, tmp, stems=(separator.VOCAL_STEM_NAME,)
                )
            else:
                if cancel.is_cancelled():
                    raise Cancelled("cancelled before separation", stage="separating")
                result: list[dict[str, Path]] = []
                errors: list[BaseException] = []

                def run_separation() -> None:
                    try:
                        result.append(
                            separator.separate(
                                audio, tmp, stems=(separator.VOCAL_STEM_NAME,)
                            )
                        )
                    except BaseException as exc:  # noqa: BLE001 - 传回调用线程
                        errors.append(exc)

                thread = threading.Thread(
                    target=run_separation,
                    name="karakara-separation",
                    daemon=True,
                )
                thread.start()
                while thread.is_alive():
                    thread.join(timeout=0.1)
                    if cancel.is_cancelled():
                        close = getattr(separator, "close", None)
                        if close is not None:
                            close()
                        thread.join(timeout=2.0)
                        raise Cancelled(
                            "cancelled during separation", stage="separating"
                        )
                if errors:
                    raise errors[0]
                stems = result[0]
            vocal_np, sample_rate = load_audio_native(stems[separator.VOCAL_STEM_NAME])

    dumper.dump("01_vocal_stem", vocal_np, sample_rate)

    if vocal_np.ndim != 2:
        raise ValueError(
            f"Vocal stem must have shape (channels, samples), got {vocal_np.shape}"
        )
    return vocal_np, sample_rate


def _apply_audio_preprocess(
    vocal_np: NDArray,
    sample_rate: int,
    *,
    config: AudioPreprocessConfig,
    dumper: AudioDumper,
) -> NDArray:
    """对已读入的人声轨依次应用配置的预处理步骤。"""
    if config.normalize:
        vocal_np = normalize_loudness(vocal_np, config.target_dbfs)
        dumper.dump("02_normalized", vocal_np, sample_rate)
    if config.suppress_vibrato:
        vocal_np = suppress_vibrato(
            vocal_np,
            sample_rate,
            threshold_hz=config.vibrato_threshold_hz,
            smooth_window_ms=config.vibrato_smooth_window_ms,
        )
        dumper.dump("03_vibrato_suppressed", vocal_np, sample_rate)
    if config.compress:
        vocal_np = compress_dynamic_range(
            vocal_np,
            sample_rate,
            threshold_dbfs=config.comp_threshold_dbfs,
            ratio=config.comp_ratio,
            attack_ms=config.comp_attack_ms,
            release_ms=config.comp_release_ms,
        )
        dumper.dump("04_compressed", vocal_np, sample_rate)
    return vocal_np


def _preprocess_vocals(
    audio: str | Path,
    *,
    separator: AbstractStemSeparator,
    config: AudioPreprocessConfig,
    dumper: AudioDumper,
    separate_work_dir: str | Path | None = None,
    vocals: str | Path | None = None,
) -> tuple[NDArray, int]:
    """分离人声并应用配置的预处理步骤。

    保留这个组合入口给旧调用方；服务层把两个阶段拆开跑，以便分别报进度与耗时。
    """
    vocal_np, sample_rate = _separate_vocals(
        audio,
        separator=separator,
        dumper=dumper,
        separate_work_dir=separate_work_dir,
        vocals=vocals,
    )
    return (
        _apply_audio_preprocess(vocal_np, sample_rate, config=config, dumper=dumper),
        sample_rate,
    )


def _validate_auto_offset(
    lyrics: Lyrics,
    energy_curve: NDArray,
    candidate_ms: float,
    *,
    metadata_filter: MetadataFilter,
    anchor_tolerance_ms: float = DEFAULT_ANCHOR_TOLERANCE_MS,
) -> float:
    """校验自动估计出来的偏移：不通过就返回 ``0.0``（不偏移）。

    两道校验互相独立，各自都能单独否决：

    1. **行区间对比度**：估计值必须比「不偏移」更能让整段行区间落在人声里。
    2. **首次人声锚点**：``第一次持续人声`` 与 ``第一条歌词行`` 之差给出一个物理
       锚点，它与估计值分歧过大时说明两者无法调和——典型情形是 LRC 与音频属于
       不同剪辑（实测有一首需要 +17 秒），此时任何全局常量偏移都是错的。

    判据退化（算不出对比度 / 检不出人声）时不否决，交由另一道校验决定。
    """
    accepted, base, updated = validate_estimated_offset(
        energy_curve, lyrics, candidate_ms, metadata_filter=metadata_filter
    )
    if not accepted:
        logger.warning(
            f"自动偏移估计 {candidate_ms:+.0f}ms 未通过校验"
            f"（行区间对比度 {updated:.4f} 不优于不偏移的 {base:.4f}），"
            f"按不偏移处理；如需强制，请显式传 --offset {candidate_ms:+.0f}"
        )
        return 0.0

    anchor = suggest_offset_from_onset(
        lyrics, energy_curve, metadata_filter=metadata_filter
    )
    if anchor is not None and abs(anchor - candidate_ms) > anchor_tolerance_ms:
        logger.warning(
            f"自动偏移估计 {candidate_ms:+.0f}ms 与「首次持续人声」锚点 "
            f"{anchor:+.0f}ms 分歧超过 {anchor_tolerance_ms:.0f}ms，按不偏移处理。"
            f"这通常意味着该 LRC 与音频属于不同剪辑（此时任何全局偏移都不成立），"
            f"建议用 --dump-dir 检查产物后再用 --offset 手动指定"
        )
        return 0.0

    logger.info(
        f"自动偏移 {candidate_ms:+.0f}ms 通过校验"
        + (f"（锚点 {anchor:+.0f}ms）" if anchor is not None else "（锚点不可用）")
    )
    return candidate_ms


def _clamp_negative_timestamps(
    lyrics: Lyrics, *, metadata_filter: MetadataFilter
) -> tuple[int, list[int]]:
    """把所有负时间戳夹到 0，返回 ``(被夹个数, 被夹且参与对齐的行号)``。

    ``lemony-lrc-parser`` 的 ``format_timetag`` 遇到负值直接抛
    ``TimestampUnderflowError``，所以输出前必须保证时间轴非负。

    "参与对齐的行" 只用于告警：连它们都被夹住，说明偏移估计本身就过大。
    """

    def clamp_tokens(words: BasicLyricLine) -> int:
        count = 0
        for word in words:
            if word.start is not None and word.start < 0:
                word.start = 0
                count += 1
            if word.end is not None and word.end < 0:
                word.end = 0
                count += 1
        return count

    def clamp_tokens_to_line(words: BasicLyricLine, minimum: int) -> int:
        count = 0
        for word in words:
            if word.start is not None and word.start < minimum:
                word.start = minimum
                count += 1
            if word.end is not None and word.end < minimum:
                word.end = minimum
                count += 1
        return count

    clamped = 0
    alignable_lines: list[int] = []
    last_start: int | None = None
    for index, line in enumerate(lyrics):
        line_clamped = 0
        if line.start < 0:
            line.start = 0
            line_clamped += 1
        if line.end is not None and line.end < 0:
            line.end = 0
            line_clamped += 1
        # 两行一起被夹到 0 会产生重复行起点，app 导出时会把它当成翻译行丢掉。
        # 行起点顺延后，已夹到 0 的 token 也要跟着顺延，否则词级标签会越界被丢弃。
        bumped = False
        if last_start is not None and line.start <= last_start:
            line.start = last_start + 1
            if line.end is not None and line.end < line.start:
                line.end = line.start
            line_clamped += 1
            bumped = True
        last_start = line.start
        line_clamped += clamp_tokens(line.content)
        for reference in line.reference_lines:
            line_clamped += clamp_tokens(reference)
        if bumped:
            line_clamped += clamp_tokens_to_line(line.content, line.start)
            for reference in line.reference_lines:
                line_clamped += clamp_tokens_to_line(reference, line.start)
        if line_clamped:
            clamped += line_clamped
            if line.text and not metadata_filter(line.text):
                alignable_lines.append(index)
    return clamped, alignable_lines


def _apply_offset(
    lyrics: Lyrics,
    audio: NDArray,
    sample_rate: int,
    *,
    metadata_filter: MetadataFilter,
    offset_ms: float | None = None,
    estimate: bool = False,
    energy_curve: NDArray | None = None,
) -> float:
    """就地应用全局时间偏移，返回实际生效的偏移量（ms）。

    偏移有三种来源，优先级从高到低：

    1. **手动** ``offset_ms``（对应 ``--offset``）：直接用，不受任何校验约束。
    2. **自动估计**（``estimate=True``，对应 ``--estimate-offset``）：估一个值，再过两道
       互相独立的校验，任一不通过就按不偏移处理。
    3. **什么都不做**（默认）：按不偏移处理。

    自动估计**默认关闭**是刻意的：实测它误判偏多（两条能量判据各自都会错、且错在不同的
    歌上，见 :func:`~karakara_core.offset.validate_estimated_offset` 的表格），而错一次的代价
    是把整首歌的切段推离人声。要偏移请用 ``--offset`` 手动指定，或者在 app 里逐行微调。

    另两处刻意的行为：

    * **负时间戳逐个夹到 0**，而不是把整条时间轴回退。回退会让修正彻底失效：LRC 里几乎
      总有一条 ``[00:00.000]`` 的元数据行（如「作词 : xxx」），它不参与对齐，却会把任何
      负偏移完整抵消掉，连手动指定的负值也会被静默丢弃（实测：含 0ms 行的文件上
      ``--offset -200`` 的净偏移为 0）。
    * 自动估计的两道校验是：行区间对比度（:func:`~karakara_core.offset.validate_estimated_offset`）
      与「第一次持续人声」锚点（:func:`~karakara_core.offset.suggest_offset_from_onset`）。
    """
    if offset_ms is not None and estimate:
        raise ValueError(
            "offset_ms 与 estimate 只能给一个：手动偏移优先，不该同时要求自动估计"
        )

    applied_offset = 0.0
    if offset_ms is not None:
        applied_offset = float(offset_ms)
    elif estimate:
        if energy_curve is None:
            raise ValueError("自动偏移估计需要 energy_curve 做两道校验")
        applied_offset = estimate_offset(
            audio,
            lyrics,
            sample_rate,
            metadata_filter=metadata_filter,
            energy_curve=energy_curve,
        )
        if applied_offset != 0:
            applied_offset = _validate_auto_offset(
                lyrics,
                energy_curve,
                applied_offset,
                metadata_filter=metadata_filter,
            )
    else:
        logger.info(
            "自动偏移估计未启用（默认关闭，误判偏多）；按不偏移处理。"
            "要偏移请用 --offset 手动指定，或在 app 里逐行微调，"
            "也可以显式加 --estimate-offset 让它自己估（不保证准）"
        )

    if applied_offset == 0:
        return 0.0

    delta = int(applied_offset)
    apply_delta(lyrics, delta)
    clamped, alignable_lines = _clamp_negative_timestamps(
        lyrics, metadata_filter=metadata_filter
    )
    logger.info(f"Applied global offset: {delta:+d}ms")
    if clamped:
        logger.info(
            f"Clamped {clamped} negative timestamp(s) to 0 "
            f"(the offset is kept instead of reverting the whole timeline)"
        )
    if alignable_lines:
        # 「偏移估计过大」的信号：参与对齐的行本不该被推出歌外。
        logger.warning(
            f"{len(alignable_lines)} line(s) that participate in alignment were "
            f"pushed before 0ms by offset {delta:+d}ms and clamped: "
            f"{alignable_lines[:10]}"
            + (" ..." if len(alignable_lines) > 10 else "")
            + " — the offset estimate is probably too large"
        )
    return float(delta)


def _is_byword_line(line: LyricLine) -> bool:
    """判断行中是否已有词级时间标签。

    只看 ``token.start``。行尾标签会给末词元的 ``end`` 赋值，但那是**行边界**，
    不是词级边界；把 ``end is not None`` 也算进来，会让每条带显式行尾的普通行级
    LRC 都被 ``--existing-byword-policy preserve`` 当成逐字行、整首跳过对齐。
    """
    return any(token.start is not None for token in line.content)


def _preserve_reason(
    line: LyricLine,
    text: str,
    *,
    index: int,
    target_lang: LangCode | None,
    metadata_filter: MetadataFilter,
    existing_byword_policy: ExistingBywordPolicy,
) -> str | None:
    """该行不参与对齐的原因代码；需要对齐时返回 ``None``。

    这套判断原来直接内联在逐行循环里，服务层要把它写进逐行报告，所以抽成一个返回
    原因的函数。原因代码是稳定的机器可读值，日志仍打在同一个地方。
    """
    if not text:
        return "empty"
    if existing_byword_policy == "preserve" and _is_byword_line(line):
        logger.info(f"preserve existing byword line {index}: {text!r}")
        return "existing-byword"
    language = detect_lang(text)
    if target_lang is not None and language != target_lang:
        logger.debug(f"skip line {index}: lang={language!r} != target={target_lang!r}")
        return "target-language"
    if metadata_filter(text):
        logger.info(f"skip metadata line {index}: {text!r}")
        return "metadata"
    return None


def _should_preserve_line(
    line: LyricLine,
    text: str,
    *,
    index: int,
    target_lang: LangCode | None,
    metadata_filter: MetadataFilter,
    existing_byword_policy: ExistingBywordPolicy,
) -> bool:
    """判断该行是否应跳过对齐并保留原样。"""
    return (
        _preserve_reason(
            line,
            text,
            index=index,
            target_lang=target_lang,
            metadata_filter=metadata_filter,
            existing_byword_policy=existing_byword_policy,
        )
        is not None
    )


def _line_sample_range(
    lyrics: Lyrics,
    index: int,
    sample_rate: int,
) -> tuple[int, int | None]:
    """计算一行歌词对应的样本区间：有显式行尾时用它，否则用下一行起点。"""
    line = lyrics[index]
    start = ms2sample(max(line.start, 0), sample_rate)
    if line.end is not None:
        return start, ms2sample(line.end, sample_rate)
    if index < len(lyrics) - 1 and lyrics[index + 1].start is not None:
        return start, ms2sample(lyrics[index + 1].start, sample_rate)
    return start, None


def _build_aligned_content(
    text: str,
    words: list[AlignedWord],
    *,
    line_start: int,
    line_index: int,
) -> BasicLyricLine | None:
    """将对齐器输出映射回原始歌词文本，失败时返回 ``None``。

    返回 ``None`` 的判据是**没有任何带 ``start`` 的词**。对齐器返回空词表、所有词都
    没有 ``position``、或返回的词在文本里一个都找不到时，不能再把全文包成一个无时间
    的 tail token 当成成功：那会让调用方拿到一个只有行级标签、退出码却为 0 的产物。
    """
    tokens: list[LyricToken] = []
    text_index = 0
    for word in words:
        if word.position is None:
            continue
        next_index = text.find(word.word, text_index)
        if next_index == -1:
            logger.warning(
                f"aligned word {word.word!r} not found in text "
                f"at pos {text_index}, skipping"
            )
            continue
        start, end = word.position
        if next_index > text_index:
            tokens.append(
                LyricToken(
                    start=tokens[-1].end if tokens else None,
                    end=start + line_start,
                    content=text[text_index:next_index],
                )
            )
        logger.debug(
            f"got aligned word: {word.word!r}, at time {word.position!r}ms "
            f"at line {line_index} [{next_index}, {next_index + len(word.word)}]"
        )
        tokens.append(
            LyricToken(
                start=start + line_start, end=end + line_start, content=word.word
            )
        )
        text_index = next_index + len(word.word)

    tail = text[text_index:]
    if tail:
        tokens.append(
            LyricToken(
                start=tokens[-1].end if tokens else None,
                end=None,
                content=tail,
            )
        )
    tokens = _merge_zero_length_tokens(tokens, line_start=line_start)
    if not any(token.start is not None for token in tokens):
        return None
    return BasicLyricLine(tokens)


def _canonicalise(
    words: BasicLyricLine,
    *,
    line_start: int | None = None,
    line_end: int | None = None,
) -> BasicLyricLine:
    """合并 ``words`` 里不贡献时长的 token，返回（必要时新的）``BasicLyricLine``。

    既用于我们生成的行，也用于**原样保留的行**：输入 LRC 本身可能就是逐字文件、自己就
    带着零时长的逐字标记，原样吐出去只会把同一份毛病传下去（两条真实形态见
    `packages/karakara-core/tests/test_zero_length.py` 里「原样保留」与「对齐留下尾部 token」
    那两个用例）。
    """
    tokens = _merge_zero_length_tokens(
        list(words), line_start=line_start, line_end=line_end
    )
    return words if len(tokens) == len(words) else BasicLyricLine(tokens)


def _preserved_line(line: LyricLine) -> LyricLine:
    """原样保留一行——但仍然把不贡献时长的 token 合并掉，保证产物规范。"""
    copied = line.copy()
    copied.content = _canonicalise(
        copied.content, line_start=copied.start, line_end=copied.end
    )
    copied.reference_lines = [
        _canonicalise(reference, line_start=copied.start, line_end=copied.end)
        for reference in copied.reference_lines
    ]
    return copied


def _merge_zero_length_tokens(
    tokens: list[LyricToken],
    *,
    line_start: int | None = None,
    line_end: int | None = None,
) -> list[LyricToken]:
    """把「不贡献任何时长」的 token 并进相邻 token，保证产物里不出现重复时间标签。

    为什么必须做：序列化器按 ``[start]文本[end]`` 写标签，并对"与前一词相接的起点"
    做省略优化；于是任何"写出来与前一个标签相同"的时间戳都会变成**重复时间标签**
    （实测某首歌 67 处，形如 ``[00:15.990]  [00:15.990]君``）。解析器会把这种重复
    标签当异常丢掉（自带 ``Unordered time tag dropped`` 告警），丢掉之后该 token 的
    文本会并进前一个 token——也就是说"并进前一个"正是产物本来的语义。

    这里只是把它显式化：**文本一个字符不变**（这些 token 本来就不贡献时长），
    但文件变规范、告警消失、round-trip 无损。

    三类 token 会写出重复标签，都要合并：

    1. ``start == end``——时长不足一帧的单元（本模块存在的主因）；
    2. ``start is None`` 且 ``end <= 上一个时间戳``——解析器对「已有逐字标签的行」
       会产出这种 token（例如 ``(None, 0)``），它的 ``end`` 标签同样会与行首/前一个
       标签重复。
    3. **末词元的 ``end is None`` 且 ``start == line_end``**——它的结束时间由行尾
       标签给出，于是时长恰好为零。这一类不是词元自带的，只有把 ``line_end`` 一起
       传进来才看得见，因此**必须在对齐/保留两条路径上都传**（见 ``_align_line``
       的第二次调用）。实测两个来源：``--existing-byword-policy preserve`` 保留下来
       的行（输入 LRC 的逐字标记自己就写成了零时长），以及对齐器没有覆盖到行尾文本
       时留下的那个空白 token。

    合并规则：并进前一个 token；它是行首 token 时并进后一个。孤立零长度 token
    （与前后都不相接，约 20%）并进前一个后会丢掉它那个**瞬时**标记——它本来就没有
    时长，因此不损失任何区间，只损失一个时间点。
    """

    def collapsible(index: int) -> bool:
        token = tokens[index]
        if token.start is not None and token.end is not None:
            return token.start == token.end
        if token.start is not None and token.end is None:
            # 末词元的 end 缺省，由行尾标签收尾；与行尾重合即零时长
            return (
                line_end is not None
                and index == len(tokens) - 1
                and token.start == line_end
            )
        if token.start is None and token.end is not None:
            reference = tokens[index - 1].end if index > 0 else line_start
            return reference is not None and token.end <= reference
        return False

    if not any(collapsible(index) for index in range(len(tokens))):
        return tokens

    merged: list[LyricToken] = []
    prefix_text: list[str] = []
    for index, token in enumerate(tokens):
        if collapsible(index):
            if merged:
                merged[-1].content += token.content
            else:
                # 行首就是这类 token：先攒着，等第一个正常 token 到来时并进去
                prefix_text.append(token.content)
            continue
        if prefix_text:
            token.content = "".join(prefix_text) + token.content
            prefix_text = []
        merged.append(token)

    if prefix_text:
        # 整行全是这类 token（实测：某行两个词都塌成 0 长度，且对齐器还多吐了几个
        # 文本里根本没有的词）。合成**一个** token：时间取行首与最后一个已知终点，
        # 行首标签与行末标签会分别兜住它们，因此不会产生重复标签。
        last_end = next(
            (item.end for item in reversed(tokens) if item.end is not None), None
        )
        start = line_start if line_start is not None else tokens[0].start
        merged.append(
            LyricToken(content="".join(prefix_text), start=start, end=last_end)
        )
    return merged


def _word_positions_are_sane(words: list[AlignedWord], *, segment_ms: float) -> bool:
    """对齐器返回的边界必须非负、有序、落在本段内。

    单行失败可以降级为保留原样，但不能把反向或越界的边界写进产物：行尾是按最后一个
    单元算的，乱序会让行尾比首个单元还早，播放器随后丢掉越界的词级标签。
    """
    previous_start = 0.0
    for word in words:
        position = word.position
        if position is None:
            continue
        start, end = position
        if start < 0 or end < start or start < previous_start:
            return False
        if end > segment_ms + 1.0:
            return False
        previous_start = start
    return True


def _align_line(
    line: LyricLine,
    text: str,
    *,
    index: int,
    audio: NDArray,
    sample_rate: int,
    aligner: AbstractAligner,
    dumper: AudioDumper,
    language: LangCode | None,
    ja_granularity: str | None = None,
    refine_collapsed: bool = False,
) -> tuple[LyricLine | None, ZeroLengthStats]:
    """对单行执行对齐，不能可靠映射时返回 ``(None, stats)``。

    这里刻意捕获所有异常：单行失败只应降级为该行保留原样，不该中断整首歌。
    "整首歌都失败" 由 :func:`_check_alignment_health` 兜住并升级为硬错误；对齐器
    返回空词表或所有词都没有 ``position`` 时，``_build_aligned_content`` 会返回
    ``None``，同样按单行失败计。

    ``refine_collapsed`` 打开时，对齐器返回的零长度单元会被摊进其后的空隙
    （见 :func:`karakara_core.aligner.postprocess.refine_collapsed_words`）；无论开关与否，
    零长度单元的文本都会在 ``_build_aligned_content`` 里被并进相邻 token。

    ``ja_granularity`` 原样转给对齐器：它只改变后端**把モーラ归回哪一段**，不改变
    送进模型的内容，所以这里不需要任何额外处理。
    """
    audio_piece = audio
    dumper.dump(f"05_line_{index}", audio_piece, sample_rate)
    try:
        words = aligner.align(
            audio_piece,
            text,
            sample_rate,
            language=language,
            ja_granularity=ja_granularity,
        )
    except Exception as exc:  # noqa: BLE001 - 见 docstring：逐行降级是设计行为
        logger.error(f"Error occurred while aligning line {index}: {exc}")
        return None, ZeroLengthStats()

    segment_ms = audio_piece.shape[-1] / sample_rate * 1000
    if not _word_positions_are_sane(words, segment_ms=segment_ms):
        logger.warning(
            f"Line {index}: aligner returned non-monotonic or out-of-range "
            f"positions for a {segment_ms:.0f}ms segment; preserving original"
        )
        return None, ZeroLengthStats()

    stats = count_zero_length(words)
    if refine_collapsed and stats.zero_length:
        segment_ms = audio_piece.shape[-1] / sample_rate * 1000
        words, refined = refine_collapsed_words(words, total_ms=segment_ms)
        stats = ZeroLengthStats(
            units=stats.units, zero_length=stats.zero_length, refined=refined
        )
        if refined:
            logger.debug(
                f"line {index}: refined {refined}/{stats.zero_length} zero-length unit(s)"
            )

    content = _build_aligned_content(
        text, words, line_start=line.start, line_index=index
    )
    if content is None:
        logger.warning(f"Line {index}: no usable alignment result, preserving original")
        return None, stats
    end = content[-1].end if content and content[-1].end is not None else line.end
    if content and content[-1].end is not None:
        content[-1].end = None
    # 第二次合并：此时行尾时间已经定了，才能看出「末词元的 end 缺省、起点又正好落在
    # 行尾」那种**由行尾标签造出来**的零时长（对齐器没覆盖到行尾文本时会留一个这样的
    # 尾巴）。第一次合并在 `_build_aligned_content` 里做，那时只看得到词元自带的零时长。
    content = _canonicalise(content, line_start=line.start, line_end=end)
    return (
        LyricLine(
            start=line.start,
            end=end,
            content=content,
            reference_lines=[
                _canonicalise(reference.copy(), line_start=line.start, line_end=end)
                for reference in line.reference_lines
            ],
        ),
        stats,
    )


def gen_kara(
    lyrics: Lyrics,
    audio: str | Path,
    aligner: AbstractAligner,
    separator: AbstractStemSeparator,
    *,
    metadata_filter: MetadataFilter,
    target_lang: LangCode | None = None,
    aligner_language: Literal["auto"] | LangCode = "auto",
    preprocess_config: AudioPreprocessConfig | None = None,
    dump_dir: str | Path | None = None,
    separate_work_dir: str | Path | None = None,
    offset_ms: float | None = None,
    estimate_offset: bool = False,
    min_vocal_activity: float = 0.01,
    existing_byword_policy: ExistingBywordPolicy = "realign",
    refine_collapsed_words: bool = False,
    ja_granularity: str | None = None,
    trim_line_tail: TailTrimConfig | None = None,
) -> Lyrics:
    """根据音频和行级歌词生成词级逐字歌词。

    已有逐字时间标签的行由 ``existing_byword_policy`` 控制：``"realign"`` 会
    将所有 token 文本拼接后重新对齐；``"preserve"`` 则原样保留。

    ``offset_ms`` 是**手动**全局偏移（``None`` 表示不偏移）；``estimate_offset`` 才是
    要求自动估计。两者互斥，同时给会报错。自动估计默认关闭：实测它误判偏多，要偏移应当
    用 ``offset_ms`` 手动指定或在 app 里逐行微调。

    ``target_lang`` 用于**跳过**语言不符的行（例如夹在日文歌词里的中文翻译行）；
    ``aligner_language`` 决定**送给对齐器**的语言，``"auto"`` 时按整首歌的
    规则判定：出现假名判日语，否则出现汉字判中文，否则出现拉丁字母判英语。

    ``ja_granularity`` 对应 ``--aligner-ja-granularity``：日文片段按 pykakasi 的词
    聚合（``"word"``）还是按字符聚合（``"char"``）。默认 ``None`` 表示不指定、由服务端
    取自己的默认值（``hfa`` 是 ``char``）。它只改变**把モーラ
    归回哪一段**，送进模型的 ``.lab`` 完全相同，因此对齐质量与耗时都不受影响
    （见 :mod:`karakara_align_hfa.languages`）。

    ``separate_work_dir`` 是分离中间产物的落盘位置；``None`` 用系统临时目录。

    ``refine_collapsed_words`` 对应 ``--refine-collapsed-words``：把对齐器返回的
    零长度单元摊进其后的空隙（详见 :mod:`karakara_core.aligner.postprocess`）。默认关闭是
    因为那是**推断值**——模型只说了"这两个边界落在同一帧里"（HubertFA 是 10ms 帧）。
    无论开关与否，零长度单元的**文本**都不会丢，
    只会并进相邻 token。

    ``trim_line_tail`` 对应 ``--trim-line-tail``：把窗口右端（下一行起点，或显式行尾）
    提前到「人声结束 + 余量」，免得尾部间奏被对齐器摊给最后一个单元、把行尾拖到间奏里
    （参数、守卫与实测依据见 :mod:`karakara_core.trim`）。``None`` 表示关闭。
    """
    from karakara_core.service import AlignOptions, KaraokeService

    options = AlignOptions(
        aligner_language=aligner_language,
        target_lang=target_lang,
        ja_granularity=ja_granularity,
        offset_ms=offset_ms,
        estimate_offset=estimate_offset,
        min_vocal_activity=min_vocal_activity,
        existing_byword_policy=existing_byword_policy,
        refine_collapsed_words=refine_collapsed_words,
        trim_line_tail=trim_line_tail,
        preprocess=(
            preprocess_config
            if preprocess_config is not None
            else AudioPreprocessConfig()
        ),
        metadata_filter=metadata_filter,
        dump_dir=dump_dir,
        separate_work_dir=separate_work_dir,
    )
    service = KaraokeService(aligner=aligner, separator=separator)
    return service.align(audio, lyrics, options=options).lyrics


def _report_zero_length(stats: ZeroLengthStats) -> None:
    """把零长度词占比当质量信号报出来。

    零长度单元在播放器里无法单独高亮，而它有多少取决于**后端的帧移**：HubertFA
    是 10ms，实测日文只有 1.9%。这是一个「这首歌有没有顶到当前后端的能力边界」的
    信号，而不是跨后端可比的绝对刻度。
    根因与实测数据见 :mod:`karakara_core.aligner.postprocess`。
    """
    if not stats.units:
        return
    message = (
        f"aligner returned {stats.units} unit(s), {stats.zero_length} zero-length "
        f"({stats.ratio:.1%})"
    )
    if stats.refined:
        message += f", refined {stats.refined} into the following gap"
    if stats.ratio >= DEGENERATE_RATIO_WARN:
        logger.warning(
            f"{message} — above the {DEGENERATE_RATIO_WARN:.0%} warn threshold; "
            f"those units cannot be highlighted individually (try "
            f"--refine-collapsed-words, or a different aligner)"
        )
    else:
        logger.info(message)


def _check_alignment_health(
    *,
    attempted: int,
    failed: int,
    alignable: int,
    word_timed: bool,
) -> None:
    """把「整首歌没有任何词级时间」从静默成功变成显式失败。

    逐行失败仍是设计好的降级：部分行失败时该行原样保留，产物里其他行仍有词级时间。
    但下面三种情况都不能写盘：

    * 所有可对齐行都失败（异常、空词表、所有词都没有 ``position``）；
    * 有可对齐行，但没有任何一行真正送进对齐器（全部被低活动度或越界条件跳过）；
    * 所有已尝试的行都没有产出带 ``start`` 的词。

    判据不是「异常数」，而是**产物里到底有没有任何带词级起点的 token**：对齐器返回
    空词表时不会抛异常，逐行异常计数会漏掉它。
    """
    if alignable == 0:
        if not word_timed:
            logger.warning(
                "输出没有任何词级时间标签：输入里没有可对齐的行"
                "（全部是元数据/空行/按策略保留的行）。"
            )
        return
    if attempted == 0:
        if not word_timed:
            raise NoWordTimingError(
                f"有 {alignable} 行需要对齐，但没有任何一行真正送进对齐器，"
                f"产物里也没有任何词级时间标签。请检查 --min-vocal-activity、"
                f"行时间戳/--offset 或音频长度（例如整首歌被低活动度跳过）。"
                f"已放弃写盘，避免产出一个「没有词级时间」的假成功文件。"
            )
        logger.warning(
            f"有 {alignable} 行需要对齐，但没有任何一行送进对齐器；"
            f"产物里的词级时间只来自保留的既有序行，请检查 --min-vocal-activity、"
            f"行时间戳/--offset 或音频长度。"
        )
        return
    if failed == attempted and not word_timed:
        raise NoWordTimingError(
            f"全部 {attempted} 行的对齐都失败了（异常、空词表或无 position 都算失败），"
            f"没有任何一行拿到词级时间戳。这通常不是歌词问题，而是对齐环境问题："
            f"请检查对齐服务是否在 --aligner-url 上运行、服务端版本是否与客户端契约"
            f"一致（见上方日志里的每行错误）。已放弃写盘，避免产出一个「没有词级时间」"
            f"的假成功文件。"
        )
    if not word_timed:
        raise NoWordTimingError(
            f"尝试对齐 {attempted} 行，没有任何一行产出带 start 的词级时间；"
            f"已放弃写盘，避免产出一个「没有词级时间」的假成功文件。"
        )
    if attempted >= 4 and failed * 2 >= attempted:
        logger.warning(
            f"{failed}/{attempted} 行对齐失败，产物中这些行会保留原样，请检查对齐服务"
        )
