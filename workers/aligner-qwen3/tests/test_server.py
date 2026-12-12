"""`/align` 的响应形状契约（服务端那半边）。

单文件 → 对象，多文件 → 数组，单个 language/text 广播到每个音频，条数不匹配报 400。
形状错了不会崩，只会让客户端逐行静默降级（见
`packages/karakara-core/tests/test_qwen3_client.py` 的说明），所以必须钉住。

推理被换成替身：这里验证的是**响应形状**，与模型权重无关。
"""

from __future__ import annotations

from typing import Any

import pytest
from karakara_align_qwen3 import server


class _FakeUpload:
    """够用的 UploadFile 替身。"""

    def __init__(self, name: str, payload: bytes = b"RIFF") -> None:
        import io

        self.filename = name
        self.file = io.BytesIO(payload)


def _stub_model(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把常驻模型换成固定结果的替身。"""

    class _Word:
        def __init__(self, text: str) -> None:
            self.text = text
            self.start_time = 0.1
            self.end_time = 0.2

    class _StubAligner:
        def align(
            self, *, audio: list[str], text: list[str], language: list[str]
        ) -> Any:
            assert len(audio) == len(text) == len(language), "长度必须已经对齐"
            return [[_Word("w")] for _ in audio]

    monkeypatch.setattr(server, "_aligner", _StubAligner())
    return server


# ==========================================================================
# 服务端：单文件必须返回对象
# ==========================================================================


class _FakeUpload:
    """够用的 UploadFile 替身。"""

    def __init__(self, name: str, payload: bytes = b"RIFF") -> None:
        import io

        self.filename = name
        self.file = io.BytesIO(payload)


def _align(**kwargs: Any) -> Any:
    """直接调路由函数，并把表单默认值补齐。

    真 fastapi 的 ``Form(...)`` 默认值只在 HTTP 那一层被解析，直接调函数拿到的是
    ``Form`` 对象本身。所以这里显式给全，理由只写这一处。
    """
    kwargs.setdefault("language", "Chinese")
    kwargs.setdefault("ja_granularity", "word")
    return server.align(**kwargs)


def test_server_returns_object_for_a_single_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单个文件 → 对象。这正是客户端 ``response["words"]`` 依赖的形状。"""
    server = _stub_model(monkeypatch)

    result = _align(audio=_FakeUpload("a.wav"), text="hello")

    # FastAPI 会把它序列化成 {"words": [...]}，即客户端 response["words"] 需要的形状。
    assert not isinstance(result, list), (
        "单文件必须返回对象；返回数组会让客户端的 response['words'] 抛 TypeError"
    )
    assert isinstance(result, server.AlignResponse)
    assert [w.text for w in result.words] == ["w"]


def test_server_returns_array_for_multiple_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_model(monkeypatch)

    result = _align(
        audio=[_FakeUpload("a.wav"), _FakeUpload("b.wav")],
        text=["one", "two"],
    )

    assert isinstance(result, list)
    assert len(result) == 2


def test_server_broadcasts_single_language_and_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单个 language 应被广播到每个音频，而不是只作用于第一个。"""
    _stub_model(monkeypatch)

    result = _align(
        audio=[_FakeUpload("a.wav"), _FakeUpload("b.wav")],
        text="same text",
        language="Japanese",
    )

    assert len(result) == 2


def test_server_rejects_mismatched_text_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_model(monkeypatch)

    with pytest.raises(Exception, match="不匹配"):
        _align(
            audio=[_FakeUpload("a.wav"), _FakeUpload("b.wav")],
            text=["one", "two", "three"],
        )


def test_server_rejects_a_non_default_ja_granularity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本后端没有 G2P 层，拿不到逐字粒度。

    必须明确报错而不是静默按 ``word`` 返回：静默忽略会让用户以为拿到了逐字产物。
    """
    _stub_model(monkeypatch)

    with pytest.raises(Exception, match="ja_granularity"):
        _align(
            audio=_FakeUpload("a.wav"),
            text="hello",
            language="Japanese",
            ja_granularity="char",
        )


def test_align_endpoint_is_sync_so_inference_cannot_wedge_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端点必须是同步 `def`。

    推理是阻塞的：写成 ``async def`` 就会在事件循环里跑完整个生成过程，于是实测
    一个异常耗时的请求把 ``/health`` 和所有后续请求一起堵死，客户端超时断开后服务端
    还在算，最后连监听套接字都废掉（WinError 64）。同步端点由 FastAPI 丢进线程池。
    """
    import inspect

    server = _stub_model(monkeypatch)

    assert not inspect.iscoroutinefunction(server.align), (
        "align 端点退化回 async def 会让一个慢请求堵死整个服务"
    )
    # 推理本身要串行（GPU 并发只会互相抢显存），但锁不能放在事件循环里。
    assert hasattr(server, "_INFERENCE_LOCK")
