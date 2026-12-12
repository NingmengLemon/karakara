"""qwen3 客户端的响应形状归一化。

这里盯的是一个真实发生过的静默失效：服务端用 ``audio: list[UploadFile] | UploadFile``
这样的联合类型签名时，FastAPI 对**单个**上传也会走 list 分支，于是 ``/align`` 返回**数组**；
客户端读 ``response["words"]`` 直接 ``TypeError``，而 ``core._align_line`` 会逐行吞掉它，
最终产出一个「没有任何词级时间戳、退出码却是 0」的文件。

服务端那半边（同一个契约的另一侧）在 `workers/aligner-qwen3/tests/test_server.py`。
"""

from __future__ import annotations

import numpy as np
import pytest
from karakara_core.aligner.q3fa.impl import (
    Q3FAProtocolError,
    Qwen3ForcedAligner,
    extract_words,
)

# ==========================================================================
# 客户端：响应形状归一化
# ==========================================================================


def test_extract_words_accepts_the_object_form() -> None:
    words = extract_words(
        {"words": [{"text": "a", "start_time": 0.0, "end_time": 0.5}]}
    )

    assert [w["text"] for w in words] == ["a"]


def test_extract_words_accepts_a_single_element_array() -> None:
    """旧/新版服务端返回数组时也要能用——这正是线上旧的 8787 服务的行为。"""
    words = extract_words(
        [{"words": [{"text": "a", "start_time": 0.0, "end_time": 0.5}]}]
    )

    assert [w["text"] for w in words] == ["a"]


def test_extract_words_rejects_a_multi_element_array() -> None:
    with pytest.raises(Q3FAProtocolError, match="只提交了一个音频"):
        extract_words([{"words": []}, {"words": []}])


def test_extract_words_rejects_a_missing_words_key() -> None:
    with pytest.raises(Q3FAProtocolError, match="缺少 words"):
        extract_words({"nope": []})


def test_extract_words_rejects_an_unexpected_type() -> None:
    with pytest.raises(Q3FAProtocolError, match="无法识别"):
        extract_words("not json")


def test_aligner_handles_an_array_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """端到端形状：客户端收到数组时不应再抛 TypeError。"""
    aligner = Qwen3ForcedAligner()
    monkeypatch.setattr(
        aligner._client,
        "align_bytes",
        lambda *_args, **_kwargs: [
            {"words": [{"text": "你", "start_time": 0.5, "end_time": 0.75}]}
        ],
    )
    try:
        words = aligner.align(np.zeros((1, 1000), dtype=np.float32), "你", 1000)
    finally:
        aligner.close()

    assert [(w.word, w.position) for w in words] == [("你", (500, 750))]


def test_aligner_handles_the_object_response(monkeypatch: pytest.MonkeyPatch) -> None:
    aligner = Qwen3ForcedAligner()
    monkeypatch.setattr(
        aligner._client,
        "align_bytes",
        lambda *_args, **_kwargs: {
            "words": [{"text": "hi", "start_time": 0.0, "end_time": 0.5}]
        },
    )
    try:
        words = aligner.align(np.zeros((1, 1000), dtype=np.float32), "hi", 1000)
    finally:
        aligner.close()

    assert [(w.word, w.position) for w in words] == [("hi", (0, 500))]


def test_aligner_has_a_finite_default_timeout() -> None:
    """默认必须有限超时：一个卡住的服务不该让批处理永久挂住。"""
    aligner = Qwen3ForcedAligner()
    try:
        assert aligner._client.timeout == 120.0
    finally:
        aligner.close()


def test_aligner_timeout_can_be_disabled_explicitly() -> None:
    aligner = Qwen3ForcedAligner(timeout=None)
    try:
        assert aligner._client.timeout is None
    finally:
        aligner.close()
