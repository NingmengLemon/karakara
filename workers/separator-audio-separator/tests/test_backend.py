"""输出文件名的归类。

audio-separator 的命名模板随版本变化（`<track>_(Vocals)_<model>.wav` 之类），所以按关键字
识别比按模板解析更稳；这条规则错了会让「要 vocals 却拿到 instrumental」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from karakara_sep_audio_separator import backend
from karakara_sep_audio_separator.backend import AudioSeparatorBackend, classify_stem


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


class _FakeModel:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = str(output_dir)

    def separate(self, _source: str) -> list[str]:
        path = Path(self.output_dir) / "track_(Vocals)_model.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        # 上游返回相对文件名，由 backend 拼到本次的 out_dir 上。
        return ["track_(Vocals)_model.wav"]


class _FakeSeparator:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = str(output_dir)
        self.model_instance = _FakeModel(output_dir)
        self.loads = 0
        self.sample_rate = 44100

    def load_model(self, *, model_filename: str) -> str:
        self.loads += 1
        return model_filename

    def separate(self, source: str) -> list[str]:
        return self.model_instance.separate(source)


def test_separator_is_reused_across_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeSeparator(tmp_path / "first" / "audio_separator")
    created: list[Path] = []

    def make_separator(
        _model_dir: Path, output_dir: Path, _stems: list[str] | None
    ) -> _FakeSeparator:
        created.append(output_dir)
        return fake

    monkeypatch.setattr(backend, "prepare_float32_input", lambda audio, _work: audio)
    instance = AudioSeparatorBackend(default_model="m")
    monkeypatch.setattr(instance, "_make_separator", make_separator)

    first = instance.separate(
        audio=tmp_path / "one.wav",
        dest_dir=tmp_path / "first",
        stems=["vocals"],
        model="m",
        model_dir=None,
    )
    second = instance.separate(
        audio=tmp_path / "two.wav",
        dest_dir=tmp_path / "second",
        stems=["vocals"],
        model="m",
        model_dir=None,
    )

    assert created == [tmp_path / "first" / "audio_separator"]
    assert fake.loads == 1
    assert fake.output_dir == str(tmp_path / "second" / "audio_separator")
    assert first["stems"] == {
        "vocals": str(
            tmp_path / "first" / "audio_separator" / "track_(Vocals)_model.wav"
        )
    }
    assert second["stems"] == {
        "vocals": str(
            tmp_path / "second" / "audio_separator" / "track_(Vocals)_model.wav"
        )
    }


def test_info_does_not_call_slow_remote_list_models(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "UVR_MDXNET_KARA_2.onnx").write_bytes(b"")
    instance = AudioSeparatorBackend(default_model="UVR_MDXNET_KARA_2.onnx")

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("info() should not call remote list_models()")

    monkeypatch.setattr(instance, "list_models", _boom)
    payload = instance.info(str(tmp_path))
    assert payload["backend"] == "audio-separator"
    assert payload["model"] == "UVR_MDXNET_KARA_2.onnx"
    assert payload["model_available"] is True
