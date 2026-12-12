from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from karakara_app.audio import (
    AudioData,
    MultiAudioPlayer,
    OutputDevice,
    PlaybackTrack,
    _stereo_at_rate,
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


def test_multi_audio_mixes_gain_mute_and_solo() -> None:
    left = PlaybackTrack("a", _audio([[0.1, 0.1], [0.2, 0.2]]), gain=1.0)
    right = PlaybackTrack("b", _audio([[0.3, 0.3], [0.4, 0.4]]), gain=0.5)
    player = _ready_player([left, right])

    out = np.zeros((2, 2), dtype=np.float32)
    player._callback(out, 2, None, None)
    assert np.allclose(out, [[0.25, 0.25], [0.4, 0.4]])

    player._frame = 0
    player._playing = True
    player._tracks["b"] = PlaybackTrack("b", right.audio, gain=0.5, solo=True)
    out.fill(0)
    player._callback(out, 2, None, None)
    assert np.allclose(out, [[0.15, 0.15], [0.2, 0.2]])

    player._frame = 0
    player._playing = True
    player._tracks["b"] = PlaybackTrack("b", right.audio, gain=0.5, mute=True)
    out.fill(0)
    player._callback(out, 2, None, None)
    assert np.allclose(out, [[0.1, 0.1], [0.2, 0.2]])


def test_output_device_key_uses_name_and_hostapi() -> None:
    device = OutputDevice(4, "FiiO KA13", "MME", 2)
    assert output_device_key(device) == "MME\x1fFiiO KA13"


def test_stereo_at_rate_handles_mono_and_resampling() -> None:
    audio = _audio([[0.5], [0.25], [0.0], [0.25]], rate=4)
    prepared = _stereo_at_rate(audio, 8)
    assert prepared.shape[1] == 2
    assert prepared.shape[0] == 8
    assert np.allclose(prepared[:, 0], prepared[:, 1])
