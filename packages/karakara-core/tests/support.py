"""`karakara-core` 测试用的 core 入口。

生产代码不再保留 `gen_kara` 兼容包装；这层只把测试需要的旧参数形状映射到
`KaraokeService.align`，避免测试重复构造选项。
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from karakara_core.aligner.abc import AbstractAligner, LangCode
from karakara_core.preprocess import AudioPreprocessConfig
from karakara_core.separator.abc import AbstractStemSeparator
from karakara_core.service import AlignOptions, KaraokeService
from karakara_core.trim import TailTrimConfig
from karakara_core.utils.metadata import MetadataFilter
from lemony_lrc_parser import Lyrics

ExistingBywordPolicy = Literal["realign", "preserve"]


def run_core(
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
    return (
        KaraokeService(aligner=aligner, separator=separator)
        .align(audio, lyrics, options=options)
        .lyrics
    )
