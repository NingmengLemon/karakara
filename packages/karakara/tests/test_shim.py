"""兼容 shim 的两条转发路径必须与新包保持同一对象。"""

from __future__ import annotations

import karakara.batch as shim_batch
import karakara.utils.io as shim_io
from karakara_cli import batch as cli_batch
from karakara_core.utils import io as core_io

BATCH_NAMES = (
    "AUDIO_SUFFIXES",
    "BatchJob",
    "DiscoveryResult",
    "UnpairedLyrics",
    "discover_batch_jobs",
    "process_job",
    "release_item_resources",
)
IO_NAMES = (
    "DEFAULT_SAMPLE_RATE",
    "SampleSubtype",
    "load_audio",
    "load_audio_native",
    "ms2sample",
    "sample2ms",
    "save_audio",
)


def test_batch_shim_forwards_every_public_name() -> None:
    for name in BATCH_NAMES:
        assert getattr(shim_batch, name) is getattr(cli_batch, name)


def test_io_shim_forwards_every_public_name() -> None:
    for name in IO_NAMES:
        assert getattr(shim_io, name) is getattr(core_io, name)
