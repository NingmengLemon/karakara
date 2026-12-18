from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from karakara_app.audio import (
    AudioData,
    AudioLoadCancelled,
    MultiAudioPlayer,
    OutputDevice,
    PlaybackTrack,
    _stereo_at_rate,
    load_audio,
    output_device_key,
)


def _audio(samples: Any, rate: int = 10) -> AudioData:
    stereo = np.asarray(samples, dtype=np.float32)
    return AudioData(
        path=Path("unused.wav"),
        samples=stereo,
        sample_rate=rate,
        peaks=np.max(np.abs(stereo), axis=1),
        duration_ms=len(stereo) / rate * 1000.0,
        bucket_ms=100.0,
    )


def _ready_player(tracks: list[PlaybackTrack]) -> MultiAudioPlayer:
    player = MultiAudioPlayer()
    player._tracks = {track.track_id: track for track in tracks}
    player._prepared = {
        track.track_id: np.asarray(track.audio.samples, dtype=np.float32)
        for track in tracks
    }
    player._rate = tracks[0].audio.sample_rate
    player._duration_frames = max(len(track.audio.samples) for track in tracks)
    player._playing = True
    return player


def test_load_audio_reports_progress(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    samples = np.zeros((48_000, 2), dtype=np.float32)
    sf.write(path, samples, 48_000, subtype="PCM_16")
    reported: list[float] = []

    audio = load_audio(path, progress=reported.append)

    assert audio.duration_ms == pytest.approx(1_000.0)
    assert audio.samples.shape == (48_000, 2)
    assert reported[0] == 0.0
    assert reported[-1] == 1.0


def test_load_audio_can_be_cancelled(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    samples = np.zeros((48_000, 2), dtype=np.float32)
    sf.write(path, samples, 48_000, subtype="PCM_16")

    with pytest.raises(AudioLoadCancelled):
        load_audio(path, progress=lambda _fraction: False)


def test_multi_audio_mixes_gain() -> None:
    left = PlaybackTrack("a", _audio([[0.1, 0.1], [0.2, 0.2]]), gain=1.0)
    right = PlaybackTrack("b", _audio([[0.3, 0.3], [0.4, 0.4]]), gain=0.5)
    player = _ready_player([left, right])

    out = np.zeros((2, 2), dtype=np.float32)
    player._callback(out, 2, None, None)
    assert np.allclose(out, [[0.25, 0.25], [0.4, 0.4]])


def test_empty_mix_keeps_playhead_position() -> None:
    player = MultiAudioPlayer()
    player._tracks = {
        "a": PlaybackTrack("a", _audio(np.zeros((100, 2), dtype=np.float32)))
    }
    player._prepared = {"a": np.zeros((100, 2), dtype=np.float32)}
    player._rate = 10
    player._duration_frames = 100
    player._frame = 42

    player.set_tracks([])

    assert player._frame == 42


def test_output_device_key_uses_name_and_hostapi() -> None:
    device = OutputDevice(4, "FiiO KA13", "MME", 2)
    assert output_device_key(device) == "MME\x1fFiiO KA13"


def test_stereo_at_rate_handles_mono_and_resampling() -> None:
    audio = _audio([[0.5], [0.25], [0.0], [0.25]], rate=4)
    prepared = _stereo_at_rate(audio, 8)
    assert prepared.shape[1] == 2
    assert prepared.shape[0] == 8
    assert np.allclose(prepared[:, 0], prepared[:, 1])


def test_set_tracks_rescales_position_on_rate_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = MultiAudioPlayer()
    monkeypatch.setattr(player, "_reopen", lambda: None)
    old = PlaybackTrack("a", _audio(np.zeros((100, 2)), rate=10))
    player.set_tracks([old])
    player._frame = 20

    new = PlaybackTrack("a", _audio(np.zeros((100, 2)), rate=20))
    player.set_tracks([new])

    assert player._frame == 40


def test_failed_reopen_does_not_leave_player_playing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = MultiAudioPlayer()
    player._tracks = {"a": PlaybackTrack("a", _audio(np.zeros((100, 2)), rate=10))}
    player._prepared = {"a": np.zeros((100, 2), dtype=np.float32)}
    player._rate = 10
    player._duration_frames = 100
    player._playing = True
    monkeypatch.setattr(player, "_device_settings", lambda: (None, False))
    monkeypatch.setattr(
        "karakara_app.audio.sd.OutputStream",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("no device")),
    )

    player._reopen()

    assert not player.available
    assert not player.is_playing


def test_close_resets_position() -> None:
    player = MultiAudioPlayer()
    player._frame = 123

    player.close()

    assert player.position_ms() == 0.0


def test_position_ms_does_not_regress_before_play_or_seek_anchor() -> None:
    class _FakeStream:
        latency = 0.08  # 80ms 输出延迟

    player = _ready_player(
        [PlaybackTrack("a", _audio(np.zeros((2_000, 2), dtype=np.float32), rate=1_000))]
    )
    player._stream = _FakeStream()  # ty: ignore[invalid-assignment]
    player.available = True
    player.seek(500.0)
    assert player.play()

    # 起播瞬间回调尚未推进，扣除 80ms 延迟后也不应倒退到 500ms 之前
    assert player.position_ms() == 500.0

    # 回调推进 50ms（仍小于 80ms 延迟）保持在 500ms；推进 120ms 后正常按延迟补偿输出 540ms
    player._frame = 550
    assert player.position_ms() == 500.0
    player._frame = 620
    assert player.position_ms() == 540.0

    # 播放中再次 seek 到 700ms，同样不倒退
    player.seek(700.0)
    assert player.position_ms() == 700.0
