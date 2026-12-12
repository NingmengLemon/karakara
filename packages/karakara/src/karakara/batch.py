"""兼容转发：:mod:`karakara.batch` -> :mod:`karakara_cli.batch`。"""

from __future__ import annotations

from karakara_cli.batch import (
    AUDIO_SUFFIXES,
    BatchJob,
    DiscoveryResult,
    UnpairedLyrics,
    discover_batch_jobs,
    process_job,
    release_item_resources,
)

__all__ = [
    "AUDIO_SUFFIXES",
    "BatchJob",
    "DiscoveryResult",
    "UnpairedLyrics",
    "discover_batch_jobs",
    "process_job",
    "release_item_resources",
]
