"""音频载入、峰值包络和播放。

播放走 sounddevice/PortAudio，优先 Windows WASAPI；没有音频设备时 app 仍可编辑和导出。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf
from numpy.typing import NDArray

DEFAULT_BUCKET_MS = 10.0


@dataclass
class AudioData:
    path: Path
    samples: NDArray[np.float32]
    sample_rate: int
    peaks: NDArray[np.float32]
    duration_ms: float


def load_audio(path: str | Path, *, bucket_ms: float = DEFAULT_BUCKET_MS) -> AudioData:
    source = Path(path).resolve()
    samples, sample_rate = sf.read(source, dtype="float32", always_2d=True)
    if samples.size == 0:
        raise ValueError(f"音频没有采样: {source}")
    if samples.shape[1] > 2:
        samples = samples[:, :2]
    stereo = np.asarray(samples, dtype=np.float32)
    mono = np.max(np.abs(stereo), axis=1)
    bucket = max(1, int(sample_rate * bucket_ms / 1000))
    padded = np.pad(mono, (0, (-len(mono)) % bucket))
    peaks = padded.reshape(-1, bucket).max(axis=1).astype(np.float32)
    return AudioData(
        path=source,
        samples=stereo,
        sample_rate=int(sample_rate),
        peaks=peaks,
        duration_ms=len(stereo) / sample_rate * 1000.0,
    )


def _select_output() -> tuple[int | None, bool]:
    """优先 WASAPI 输出；返回 (device_index, is_wasapi)。"""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    default_output = sd.default.device[1]
    fallback: int | None = None
    for index, device in enumerate(devices):
        if device["max_output_channels"] < 2:
            continue
        hostapi_name = hostapis[device["hostapi"]]["name"]
        if "WASAPI" not in hostapi_name:
            continue
        if index == default_output:
            return index, True
        if fallback is None:
            fallback = index
    if fallback is not None:
        return fallback, True
    if default_output is not None and default_output >= 0:
        return int(default_output), False
    return None, False


class AudioPlayer:
    def __init__(self) -> None:
        self._audio: AudioData | None = None
        self._stream: sd.OutputStream | None = None
        self._lock = threading.Lock()
        self._frame = 0
        self._playing = False
        self.available = False
        self.error = ""

    @property
    def audio(self) -> AudioData | None:
        return self._audio

    def set_audio(self, audio: AudioData) -> None:
        self.close()
        self._audio = audio
        self._frame = 0
        self._open()

    def _open(self) -> None:
        audio = self._audio
        if audio is None:
            return
        try:
            device, wasapi = _select_output()
            extra = sd.WasapiSettings(exclusive=False) if wasapi else None
            stream = sd.OutputStream(
                device=device,
                samplerate=audio.sample_rate,
                channels=audio.samples.shape[1],
                dtype="float32",
                blocksize=256,
                latency="low",
                callback=self._callback,
                extra_settings=extra,
            )
            try:
                stream.start()
            except Exception:
                stream.close()
                raise
            self._stream = stream
            self.available = True
            self.error = ""
        except Exception as exc:  # noqa: BLE001
            self.available = False
            self.error = repr(exc)
            self._stream = None

    def _callback(self, outdata, frames, time_info, status) -> None:  # noqa: ANN001
        del time_info, status
        with self._lock:
            audio = self._audio
            if audio is None or not self._playing:
                outdata.fill(0)
                return
            start = self._frame
            end = min(start + frames, len(audio.samples))
            chunk = audio.samples[start:end]
            outdata.fill(0)
            if len(chunk):
                outdata[: len(chunk)] = chunk
            self._frame = end
            if end >= len(audio.samples):
                self._playing = False

    def play(self) -> bool:
        if not self.available or self._audio is None:
            return False
        with self._lock:
            if self._frame >= len(self._audio.samples):
                self._frame = 0
            self._playing = True
        return True

    def pause(self) -> None:
        with self._lock:
            self._playing = False

    def toggle(self) -> bool:
        if self.is_playing:
            self.pause()
            return False
        return self.play()

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    def seek(self, position_ms: float) -> None:
        audio = self._audio
        if audio is None:
            return
        frame = int(max(0.0, position_ms) / 1000.0 * audio.sample_rate)
        with self._lock:
            self._frame = min(frame, len(audio.samples))

    def position_ms(self) -> float:
        audio = self._audio
        if audio is None:
            return 0.0
        with self._lock:
            frame = self._frame
            playing = self._playing
        position = frame / audio.sample_rate * 1000.0
        if playing and self._stream is not None:
            try:
                position -= float(self._stream.latency) * 1000.0
            except Exception:  # noqa: BLE001
                pass
        return max(0.0, min(position, audio.duration_ms))

    def close(self) -> None:
        stream = self._stream
        self._stream = None
        with self._lock:
            self._playing = False
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        self.available = False
