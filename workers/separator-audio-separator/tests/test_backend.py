"""输出文件名的归类。

audio-separator 的命名模板随版本变化（`<track>_(Vocals)_<model>.wav` 之类），所以按关键字
识别比按模板解析更稳；这条规则错了会让「要 vocals 却拿到 instrumental」。
"""

from __future__ import annotations

import pytest
from karakara_sep_audio_separator.backend import classify_stem


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("track_(Vocals)_model.wav", "vocals"),
        ("track_(Instrumental)_model.wav", "instrumental"),
        ("song_(Drums)_htdemucs.wav", "drums"),
        ("mystery_output.wav", None),
    ],
)
def test_stem_classification(filename: str, expected: str | None) -> None:
    assert classify_stem(filename) == expected
