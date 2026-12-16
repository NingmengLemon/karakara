"""Demucs 分离后端：把混音里的人声轨取出来。

这个模块只管「怎么分离」，不管协议与命令行：请求的解析、计时、错误兜底在
:mod:`karakara_sep_demucs.server` 里，命令行在 :mod:`karakara_sep_demucs.__main__`。

约定
----
* 模型按 ``(model, model_dir, device)`` 缓存，**只加载一次**并在整个进程生命周期内复用。
* 音轨写成 **32 位浮点 WAV**：16 位量化会在下游的归一化/颤音抑制之前就引入量化噪声，
  白白损失动态范围。
* 解码**容忍零星坏包**（见 :func:`decode_audio`）。
* 设备绝不静默降级：CUDA 不可用时会明确告警（GPU 与 CPU 差一个数量级）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from karakara_runtime.paths import repo_root

LOGGER = logging.getLogger("karakara.sep_demucs")
AUDIO_NDIM = 2
BATCHED_AUDIO_NDIM = 3

#: 与主程序一致的默认值。
#:
#: 默认模型选 ``UVR_Demucs_Model_1`` 而不是 ``htdemucs_6s``：在 4 首真实歌曲上
#: 前者人声泄漏更低（0.481 vs 0.533）、区间对比度更高（0.1771 vs 0.1650），
#: 而且更快（6.7s vs 8.0s，GPU）。度量方法与局限见 scripts/compare_separators.py。
DEFAULT_MODEL = "UVR_Demucs_Model_1"
#: 模型仓库在**仓库根**下（`models/` 不进 git，见 docs/current/environments.md）。
DEFAULT_MODEL_DIR = repo_root() / "models" / "sep" / "Demucs_Models" / "v3_v4_repo"
DEFAULT_DEVICE = "cuda:0"
DEFAULT_FORMAT = "FLOAT"
DEFAULT_SUBTYPE = "FLOAT"

_separator_cache: dict[tuple[str, str, str], Any] = {}


# --------------------------------------------------------------------------
# 音频 I/O
#
# 刻意内联一份最小实现，让 worker 完全自包含：它跑在与主程序不同的虚拟环境里，
# 不能假设主程序的包（`karakara_core`）可用。
# --------------------------------------------------------------------------


def decode_audio(path: Path, sample_rate: int) -> Any:
    """解码为 (channels, samples) 的 float32 数组，并重采样到 sample_rate。

    单个损坏的 packet 只跳过并告警，不让整首歌失败。真实曲库里确实存在这种文件
    （真实语料里某首 mp3 有 5 个坏包 / 9569 个好包，位置在文件尾部），为它们
    整体报错等于把一首本来能对齐的歌白白丢掉。主进程侧的
    ``karakara_core.utils.io._decode`` 早就是这个行为（``skip_invalid`` 默认开），
    这里与它对齐。

    **全部**包都解不出来仍然报错：那是文件本身不可用，不是零星损坏。
    """
    import av
    import numpy as np

    resampler = av.AudioResampler("fltp", rate=sample_rate)
    frames: list[Any] = []
    skipped = 0
    with av.open(str(path), "r") as container:
        stream = container.streams.audio[0]
        for packet in container.demux(stream):
            try:
                decoded = packet.decode()
            except av.InvalidDataError as exc:
                skipped += 1
                if skipped == 1:
                    LOGGER.warning(f"跳过损坏的音频包 @ {packet.pts}: {exc}")
                continue
            for frame in decoded:
                for resampled in resampler.resample(frame):
                    frames.append(resampled.to_ndarray())
        for resampled in resampler.resample(None):
            frames.append(resampled.to_ndarray())

    if skipped:
        LOGGER.warning(f"{path.name}: 共跳过 {skipped} 个损坏的音频包")
    if not frames:
        raise ValueError(
            f"未能从 {path} 解码出任何音频帧"
            + (f"（{skipped} 个包全部无法解码）" if skipped else "")
        )
    return np.concatenate(frames, axis=1).astype(np.float32)


def write_float_wav(path: Path, audio: Any, sample_rate: int) -> None:
    """把 (channels, samples) 的浮点音频写成 32 位浮点 WAV。"""
    import soundfile as sf

    if audio.ndim != AUDIO_NDIM:
        raise ValueError(f"音轨维度应为 (channels, samples)，实际 {audio.shape}")
    # soundfile 期望 (samples, channels)
    sf.write(str(path), audio.T, sample_rate, format="WAV", subtype=DEFAULT_SUBTYPE)


# --------------------------------------------------------------------------
# Demucs 后端
# --------------------------------------------------------------------------


class DemucsBackend:
    """Demucs 分离后端。"""

    name = "demucs"

    def __init__(
        self,
        *,
        default_model: str = DEFAULT_MODEL,
        default_model_dir: Path | None = DEFAULT_MODEL_DIR,
        default_device: str | None = None,
    ) -> None:
        self._default_model = default_model
        self._default_model_dir = default_model_dir
        self._default_device = default_device or self._pick_device()

    @staticmethod
    def _pick_device() -> str:
        try:
            import torch
        except ImportError:  # pragma: no cover - 依赖缺失时给出明确报错
            raise RuntimeError("缺少 torch，无法运行 demucs 后端") from None
        if torch.cuda.is_available():
            return "cuda:0"
        # 绝不静默降级：本项目原先从 pytorch 的 cu130 索引装 torch，分离跑在 GPU 上；
        # 改成 worker 独立 project 后，torch 默认从 PyPI 解析（Windows 上是 CPU 版），
        # 于是设备悄悄变成 cpu、分离慢一个数量级。这里必须明确告警。
        LOGGER.warning(
            "CUDA 不可用，分离将在 CPU 上运行（会慢很多）。"
            "当前 torch=%s。若要用 GPU，请让本 worker 的环境改用 PyTorch 的 CUDA 索引："
            "在 workers/separator-demucs/pyproject.toml 里加 "
            '\'[[tool.uv.index]] name="pytorch_cu130" url="https://download.pytorch.org/whl/cu130"'
            " explicit=true' 与 '[tool.uv.sources] torch = { index = \"pytorch_cu130\" }'，"
            "再 uv lock，或用 --separator-cmd 指向一个已装 CUDA 版 torch 的解释器",
            getattr(torch, "__version__", "?"),
        )
        return "cpu"

    def _resolve_model_dir(self, model_dir: str | None) -> Path | None:
        if model_dir is not None:
            path = Path(model_dir)
            return path if path.exists() else None
        if self._default_model_dir is not None and self._default_model_dir.exists():
            return self._default_model_dir
        # 本地没有模型仓库时交给 demucs 自己下载
        return None

    def get_separator(self, model: str, model_dir: Path | None, device: str) -> Any:
        import demucs.api

        key = (model, str(model_dir), device)
        cached = _separator_cache.get(key)
        if cached is not None:
            return cached

        LOGGER.info(
            "loading demucs model: model=%s dir=%s device=%s", model, model_dir, device
        )
        separator = demucs.api.Separator(
            model=model,
            repo=model_dir,
            device=device,
            progress=False,
        )
        _separator_cache[key] = separator
        LOGGER.info("demucs model loaded, samplerate=%d", separator.samplerate)
        return separator

    def list_models(self, model_dir: Path | None) -> dict[str, list[str]] | None:
        import demucs.api

        if model_dir is None:
            return None
        return {
            name: sorted(values)
            for name, values in demucs.api.list_models(model_dir).items()
        }

    def separate(
        self,
        *,
        audio: Path,
        dest_dir: Path,
        stems: list[str] | None,
        model: str | None,
        device: str | None,
        model_dir: str | None,
    ) -> dict[str, Any]:
        import numpy as np

        resolved_model = model or self._default_model
        resolved_dir = self._resolve_model_dir(model_dir)
        resolved_device = device or self._default_device

        separator = self.get_separator(resolved_model, resolved_dir, resolved_device)
        sample_rate = int(separator.samplerate)

        waveform = decode_audio(audio, sample_rate)
        if waveform.ndim == 1:
            waveform = np.expand_dims(waveform, axis=0)

        import torch

        _, raw_stems = separator.separate_tensor(
            torch.from_numpy(waveform), sr=sample_rate
        )

        wanted = list(stems) if stems else None
        if wanted:
            missing = [name for name in wanted if name not in raw_stems]
            if missing:
                raise ValueError(
                    f"模型 {resolved_model!r} 没有这些音轨: {missing}；"
                    f"可用: {sorted(raw_stems)}"
                )

        dest_dir.mkdir(parents=True, exist_ok=True)
        written: dict[str, str] = {}
        for name, tensor in raw_stems.items():
            if wanted and name not in wanted:
                continue
            data = tensor.detach().cpu().contiguous().numpy()
            if data.ndim == BATCHED_AUDIO_NDIM:
                if data.shape[0] != 1:
                    raise ValueError(f"音轨 {name!r} 返回了意外的批次形状 {data.shape}")
                data = data[0]
            out_path = dest_dir / f"{name}.wav"
            write_float_wav(out_path, data, sample_rate)
            written[name] = str(out_path)

        return {
            "stems": written,
            "samplerate": sample_rate,
            "model": resolved_model,
            # 实际用上的设备（请求没给就是默认值）。父进程不读它，但它是
            # 「到底跑在 CPU 还是 GPU 上」这个问题的直接答案。
            "device": resolved_device,
        }

    def info(
        self,
        model_dir: str | None,
        *,
        model: str | None = None,
        device: str | None = None,
    ) -> dict[str, Any]:
        resolved_model = model or self._default_model
        resolved_device = device or self._default_device
        resolved_dir = self._resolve_model_dir(model_dir)
        models: dict[str, list[str]] | None
        try:
            models = self.list_models(resolved_dir)
        except Exception as exc:  # noqa: BLE001 - 模型仓库不可读不应让自检整体失败
            LOGGER.warning("无法枚举模型仓库: %s", exc)
            models = None
        missing: list[str] = []
        if resolved_dir is None:
            if model_dir is not None or (
                self._default_model_dir is not None
                and not self._default_model_dir.exists()
            ):
                missing.append(f"model_dir:{model_dir or self._default_model_dir}")
        elif models is not None:
            available_models = {name for names in models.values() for name in names}
            if resolved_model not in available_models:
                missing.append(f"model:{resolved_model}")
        if resolved_device.startswith("cuda"):
            torch_info = self._torch_info()
            if not torch_info.get("cuda_available", False):
                missing.append(f"device:{resolved_device}")
        return {
            "backend": self.name,
            "device": resolved_device,
            "model": resolved_model,
            "model_dir": str(resolved_dir) if resolved_dir is not None else None,
            "model_available": not missing,
            "missing": missing,
            "models": models,
            "loaded": [list(key) for key in _separator_cache],
            "torch": self._torch_info(),
        }

    @staticmethod
    def _torch_info() -> dict[str, Any]:
        """报告 torch/CUDA 情况。

        "分离悄悄退化到 CPU" 是这套架构最容易踩的坑：worker 是独立环境，它的 torch
        依赖由脚本头部的内联依赖决定；若从 PyPI 解析到 CPU 版，分离会慢一个数量级
        而且看不出原因。把这些信息放进 ``--info`` 是最省事的排查手段。
        """
        try:
            import torch
        except ImportError:
            return {"installed": False}
        cuda_available = False
        error: str | None = None
        try:
            cuda_available = bool(torch.cuda.is_available())
        except Exception as exc:  # noqa: BLE001 - CUDA 初始化失败本身就是要报告的信息
            error = f"{type(exc).__name__}: {exc}"
        return {
            "installed": True,
            "version": getattr(torch, "__version__", None),
            "cuda_build": getattr(torch.version, "cuda", None),
            "cuda_available": cuda_available,
            "device_count": (torch.cuda.device_count() if cuda_available else 0),
            "error": error,
        }
