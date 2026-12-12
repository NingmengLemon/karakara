"""模型加载与单片段推理（上游 HubertFA 的 ONNX 路径）。

这一层是唯一需要 onnxruntime 与上游代码的地方，也是唯一有状态的地方（模型常驻、
推理串行化）。
"""

from __future__ import annotations

import logging
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from karakara_align_hfa.languages import (
    DEFAULT_JA_GRANULARITY,
    dictionary_for,
    g2p,
)
from karakara_align_hfa.paths import HUBERTFA_CODE, HUBERTFA_ROOT
from karakara_align_hfa.units import build_units, parse_textgrid

logger = logging.getLogger("karakara.align_hfa.inference")

#: 模型实例常驻在这里，进程生命周期内只加载一次；`:data:`_INFERENCE_LOCK` 把推理串行化
#: （逐行调用本来就是串行的，并发只会互相抢显存）。
_inference: Any = None
_INFERENCE_LOCK = threading.Lock()


def _load_inference() -> Any:
    """惰性加载模型（第一次请求时），并复用上游 `onnx_infer.py` 的实现。"""
    global _inference
    if _inference is not None:
        return _inference
    model_path = HUBERTFA_ROOT / "model.onnx"
    if not model_path.is_file():
        raise HTTPException(
            status_code=503,
            detail=(
                f"HubertFA 模型不存在：{model_path}。"
                f"下载方式见 models/aligner/HubertFA/SOURCE.md"
            ),
        )
    if not (HUBERTFA_CODE / "onnx_infer.py").is_file():
        raise HTTPException(
            status_code=503,
            detail=(
                f"HubertFA 上游代码未就绪：{HUBERTFA_CODE}（git submodule）。"
                f"先运行：git submodule update --init third_party/HubertFA"
            ),
        )
    sys.path.insert(0, str(HUBERTFA_CODE))
    # 上游代码是运行时由上一行塞进 sys.path 的，静态解析看不到（它不在任何包索引里）。
    from onnx_infer import InferenceOnnx  # ty: ignore[unresolved-import]

    inference = InferenceOnnx(onnx_path=model_path)
    inference.load_config()
    inference.init_decoder()
    inference.load_model()
    _inference = inference
    logger.info("HubertFA model loaded: %s", model_path)
    return inference


def _get_inference() -> Any:
    """惰性加载模型；并发首请求只允许一个线程真正加载。"""
    if _inference is not None:
        return _inference
    with _INFERENCE_LOCK:
        if _inference is None:
            return _load_inference()
        return _inference


def align_one(
    audio_bytes: bytes,
    text: str,
    language: str,
    *,
    ja_granularity: str = DEFAULT_JA_GRANULARITY,
) -> list[tuple[str, float, float]]:
    """单个片段：写临时 wav + lab → 跑模型 → 解析 TextGrid → 聚合回原文片段。

    ``ja_granularity`` 只影响**把モーラ归回哪一段**（见 :func:`karakara_align_hfa
    .languages.g2p`）：两种粒度下的 ``.lab`` 完全相同，所以模型的输出与耗时都不变。
    """
    chunks = g2p(text, language, ja_granularity=ja_granularity)
    if not chunks:
        logger.debug("g2p 没有产出任何单元，跳过: language=%s text=%r", language, text)
        return []
    inference = _get_inference()
    work = Path(tempfile.mkdtemp(prefix="hfa-align-"))
    started = time.perf_counter()
    try:
        wav_path = work / "clip.wav"
        wav_path.write_bytes(audio_bytes)
        (work / "clip.lab").write_text(
            " ".join(s for chunk in chunks for s in chunk.syllables), encoding="utf-8"
        )
        with _INFERENCE_LOCK:
            # 上游的 dataset 与 predictions 都是**累加**的（__init__ 里各初始化一次，
            # get_dataset / infer 只 append），常驻服务里必须每次清空：
            # * dataset 不清会重复处理上一批请求的（已删除的）临时路径；
            # * predictions 不清则更隐蔽——`Exporter.save_textgrids()` 会遍历**全部**
            #   predictions 逐个写 TextGrid，于是第 k 次请求要写 k 份（都写成同一个
            #   clip.TextGrid，结果仍对但工作量线性增长）。实测固定输入连发 150 次：
            #   不清时前 10 次 623ms、后 10 次 834ms（1.34×），内存 680MB→1054MB；
            #   清了之后两者都平（见 docs/records/2026-09-24-aligner-long-run-degradation.md）。
            inference.dataset.clear()
            inference.predictions.clear()
            inference.get_dataset(
                wav_folder=work,
                language=language,
                g2p="dictionary",
                dictionary_path=dictionary_for(language),
            )
            inference.infer(non_lexical_phonemes="AP")
            inference.export(output_folder=work, output_format=["textgrid"])
        grid = work / "TextGrid" / "clip.TextGrid"
        if not grid.is_file():
            raise RuntimeError(f"HubertFA 没有产出 TextGrid: {list(work.rglob('*'))}")
        units = build_units(chunks, parse_textgrid(grid))
        # 每次请求的耗时与规模。这一行是「服务是不是越跑越慢」的直接证据，
        # 出问题时不至于只能靠猜（实测过一例，见 docs/records/）。
        logger.debug(
            "aligned %.1fKB audio, %d char(s) -> %d unit(s) in %.0fms "
            "(language=%s, ja_granularity=%s)",
            len(audio_bytes) / 1024,
            len(text),
            len(units),
            (time.perf_counter() - started) * 1000,
            language,
            ja_granularity,
        )
        return units
    finally:
        shutil.rmtree(work, ignore_errors=True)
