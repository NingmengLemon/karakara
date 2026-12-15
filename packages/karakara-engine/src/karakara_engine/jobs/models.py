"""job 的内部模型：manager 与 runner 之间传递的可变状态。

对外只暴露 :class:`karakara_engine.schemas.JobState`；这里刻意保留 mutable 的
:class:`Job`，让 worker 线程能在锁内更新进度与终态。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from karakara_core.cancel import Cancellation
from karakara_core.utils.lrc import Lyrics

from karakara_engine.errors import JobFailure
from karakara_engine.schemas import (
    AlignOptionsModel,
    JobStatus,
    SeparateOptionsModel,
)

#: job 已经结束、不会再变的状态。
TERMINAL_STATUSES: frozenset[JobStatus] = frozenset(
    {"succeeded", "failed", "cancelled"}
)


@dataclass(frozen=True)
class AlignJobInput:
    """一次 align job 的全部输入；在提交阶段落盘/解析完成。"""

    audio_path: Path
    lyrics: Lyrics
    options: AlignOptionsModel
    #: 已分离好的人声轨；给出时跳过分离。
    vocals_path: Path | None = None


@dataclass(frozen=True)
class SeparateJobInput:
    """一次 separate job 的输入。"""

    audio_path: Path
    options: SeparateOptionsModel


@dataclass
class Job:
    """内存 job 表里的一条记录，由 :class:`karakara_engine.jobs.manager.JobManager` 加锁更新。"""

    job_id: str
    kind: str
    payload: AlignJobInput | SeparateJobInput
    work_dir: Path
    status: JobStatus = "queued"
    stage: str = "queued"
    current: int = 0
    total: int = 0
    message: str = "job queued"
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: JobFailure | None = None
    result: dict[str, Any] | None = None
    artifacts: dict[str, Path] = field(default_factory=dict)
    cancel: Cancellation = field(default_factory=Cancellation)
    revision: int = 0


@dataclass(frozen=True)
class JobOutcome:
    """runner 成功结束后交给 manager 的结果与 artifact 路径。"""

    result: dict[str, Any]
    artifacts: dict[str, Path]
