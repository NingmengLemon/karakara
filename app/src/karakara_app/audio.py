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
    bucket_ms: float = DEFAULT_BUCKET_MS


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
        bucket_ms=bucket_ms,
    )


@dataclass(frozen=True)
class OutputDevice:
    index: int
    name: str
    hostapi: str
    channels: int


def output_devices() -> list[OutputDevice]:
    """列出可播放的输出设备；同名设备的不同 host API 会各出现一次。"""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    result: list[OutputDevice] = []
    for index, device in enumerate(devices):
        channels = int(device["max_output_channels"])
        if channels < 1:
            continue
        hostapi = str(hostapis[device["hostapi"]]["name"])
        result.append(
            OutputDevice(
                index=index,
                name=str(device["name"]),
                hostapi=hostapi,
                channels=channels,
            )
        )
    return result


def default_output_device() -> int | None:
    """Windows 默认输出设备；优先尊重系统默认，而不是第一个 WASAPI 设备。"""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    default_output = sd.default.device[1]
    if default_output is not None and default_output >= 0:
        device = devices[default_output]
        if int(device["max_output_channels"]) >= 2:
            return int(default_output)
    for hostapi in hostapis:
        if "WASAPI" not in str(hostapi["name"]):
            continue
        index = hostapi.get("default_output_device")
        if index is not None and index >= 0:
            device = devices[index]
            if int(device["max_output_channels"]) >= 2:
                return int(index)
    for index, device in enumerate(devices):
        if int(device["max_output_channels"]) >= 2:
            return index
    return None


def _select_output() -> tuple[int | None, bool]:
    """返回默认输出设备及是否 WASAPI。"""
    device = default_output_device()
    if device is None:
        return None, False
    hostapi_index = int(sd.query_devices(device)["hostapi"])
    name = str(sd.query_hostapis(hostapi_index)["name"])
    return device, "WASAPI" in name


class AudioPlayer:
    def __init__(self, device: int | None = None) -> None:
        self._audio: AudioData | None = None
        self._stream: sd.OutputStream | None = None
        self._lock = threading.Lock()
        self._frame = 0
        self._playing = False
        self._device = device
        self._muted = False
        self.available = False
        self.error = ""

    @property
    def audio(self) -> AudioData | None:
        return self._audio

    @property
    def device(self) -> int | None:
        return self._device

    def set_device(self, device: int | None) -> None:
        """切换输出设备；已载入音频时立即重开 stream。"""
        self._device = device
        if self._audio is None:
            return
        position = self.position_ms()
        self.close()
        self._frame = 0
        self._open()
        self.seek(position)

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = muted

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
            if self._device is None:
                device, wasapi = _select_output()
            else:
                device = self._device
                hostapi_index = int(sd.query_devices(device)["hostapi"])
                name = str(sd.query_hostapis(hostapi_index)["name"])
                wasapi = "WASAPI" in name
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
            if len(chunk) and not self._muted:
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
