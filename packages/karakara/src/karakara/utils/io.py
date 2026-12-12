"""兼容转发：:mod:`karakara.utils.io` -> :mod:`karakara_core.utils.io`。"""

from __future__ import annotations

from karakara_core.utils.io import (
    DEFAULT_SAMPLE_RATE,
    SampleSubtype,
    load_audio,
    load_audio_native,
    ms2sample,
    sample2ms,
    save_audio,
)

__all__ = [
    "DEFAULT_SAMPLE_RATE",
    "SampleSubtype",
    "load_audio",
    "load_audio_native",
    "ms2sample",
    "sample2ms",
    "save_audio",
]
