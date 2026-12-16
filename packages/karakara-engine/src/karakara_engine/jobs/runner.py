"""align job 的执行：从池里取租约、装配 core 服务、跑对齐并写产物。

runner 只关心"一次 job 怎么跑完"，不碰 job 状态机；异常与取消由
:class:`karakara_engine.jobs.manager.JobManager` 统一收口。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from karakara_core.backends import resolve_timeout
from karakara_core.cancel import CancelToken
from karakara_core.compute import EndpointSpec, Pool
from karakara_core.reports import ProgressCallback, ProgressEvent
from karakara_core.service import AlignOptions, AlignResult, KaraokeService
from karakara_core.utils.lrc import Lyrics

from karakara_engine.config import Settings
from karakara_engine.jobs.artifacts import write_align_artifacts
from karakara_engine.jobs.models import (
    AlignJobInput,
    Job,
    JobOutcome,
    SeparateJobInput,
)
from karakara_engine.options import to_core_options
from karakara_engine.schemas import AlignOptionsModel


class AlignServiceProtocol(Protocol):
    """engine 只依赖 core 服务的这一个方法；测试用假实现替换它。"""

    def align(
        self,
        audio: str | Path,
        lyrics: Lyrics,
        *,
        options: AlignOptions | None = None,
        progress: ProgressCallback | None = None,
        cancel: CancelToken | None = None,
        vocals: str | Path | None = None,
    ) -> AlignResult: ...


def _noop() -> None:
    """默认的 close 回调：假服务没有需要释放的资源。"""


@dataclass(frozen=True)
class ServiceHandle:
    """一次 job 用的 core 服务及释放回调（测试注入路径仍使用）。"""

    service: AlignServiceProtocol
    close: Callable[[], None] = field(default_factory=lambda: _noop)


#: 测试注入的假服务工厂。
ServiceFactory = Callable[[AlignOptionsModel], ServiceHandle]


def build_job_specs(
    options: AlignOptionsModel, settings: Settings
) -> tuple[EndpointSpec, EndpointSpec]:
    """把 job 选项与 engine 配置转成对齐/分离两个端点规格。"""
    aligner_timeout = (
        options.aligner_timeout
        if options.aligner_timeout is not None
        else settings.aligner_timeout_s
    )
    # 对齐地址只来自 engine 配置或节点面注册；显式本地命令则拉起受管对齐节点。
    aligner_url = settings.aligner_url
    aligner_cmd = (
        None
        if aligner_url is not None
        else settings.command_for_aligner(options.aligner_backend)
    )
    aligner_spec = EndpointSpec(
        capability="aligner",
        backend=options.aligner_backend,
        model_dir=settings.model_dir_for_aligner(options.aligner_backend),
        command=aligner_cmd,
        url=aligner_url,
        request_timeout_s=resolve_timeout(aligner_timeout),
    )
    separator_spec = EndpointSpec(
        capability="separator",
        backend=options.separator_backend,
        model=options.separator_model,
        device=options.separator_device,
        model_dir=settings.model_dir_for_separator(options.separator_backend),
        command=settings.command_for_separator(options.separator_backend),
        request_timeout_s=resolve_timeout(settings.separator_timeout_s),
    )
    return aligner_spec, separator_spec


class AlignJobRunner:
    """``POST /v1/align`` 的 runner 实现。"""

    def __init__(
        self,
        *,
        pool: Pool | None = None,
        settings: Settings | None = None,
        service_factory: ServiceFactory | None = None,
    ) -> None:
        if service_factory is None and (pool is None or settings is None):
            raise ValueError("AlignJobRunner 需要 (pool, settings) 或 service_factory")
        self._pool = pool
        self._settings = settings
        self._service_factory = service_factory

    def run(self, job: Job, progress: ProgressCallback) -> JobOutcome:
        """跑完一次 align 或 separate，并返回结果 payload 与 artifact 路径。"""
        if job.kind == "separate":
            return self._run_separate(job, progress)
        return self._run_align(job, progress)

    def _run_align(self, job: Job, progress: ProgressCallback) -> JobOutcome:
        payload = job.payload
        if not isinstance(payload, AlignJobInput):
            raise TypeError(f"job {job.job_id} 的 payload 不是 align")
        core_options = to_core_options(payload.options, work_dir=job.work_dir)
        if self._service_factory is not None:
            handle = self._service_factory(payload.options)
            try:
                result = handle.service.align(
                    payload.audio_path,
                    payload.lyrics,
                    options=core_options,
                    progress=progress,
                    cancel=job.cancel,
                    vocals=payload.vocals_path,
                )
            finally:
                handle.close()
        else:
            assert self._pool is not None and self._settings is not None
            aligner_spec, separator_spec = build_job_specs(
                payload.options, self._settings
            )
            with ExitStack() as stack:
                aligner_lease = stack.enter_context(
                    self._pool.acquire(aligner_spec, cancel=job.cancel)
                )
                separator_capability = None
                if payload.vocals_path is None:
                    separator_lease = stack.enter_context(
                        self._pool.acquire(separator_spec, cancel=job.cancel)
                    )
                    separator_capability = separator_lease.capability
                service = KaraokeService(
                    aligner=aligner_lease.capability,
                    separator=separator_capability,
                )
                result = service.align(
                    payload.audio_path,
                    payload.lyrics,
                    options=core_options,
                    progress=progress,
                    cancel=job.cancel,
                    vocals=payload.vocals_path,
                )

        artifacts, lrc_text, report = write_align_artifacts(result, job.work_dir)
        return JobOutcome(
            result={
                "job_id": job.job_id,
                "status": "succeeded",
                "lrc": lrc_text,
                "report": report,
                "duration_ms": float(result.duration_ms),
            },
            artifacts=artifacts,
        )

    def _run_separate(self, job: Job, progress: ProgressCallback) -> JobOutcome:
        payload = job.payload
        if not isinstance(payload, SeparateJobInput):
            raise TypeError(f"job {job.job_id} 的 payload 不是 separate")
        if self._service_factory is not None or self._pool is None:
            raise RuntimeError("separate job 需要真实的计算池")
        assert self._settings is not None
        spec = EndpointSpec(
            capability="separator",
            backend=payload.options.separator_backend,
            model=payload.options.separator_model,
            device=payload.options.separator_device,
            model_dir=self._settings.model_dir_for_separator(
                payload.options.separator_backend
            ),
            command=self._settings.command_for_separator(
                payload.options.separator_backend
            ),
            request_timeout_s=resolve_timeout(self._settings.separator_timeout_s),
        )
        progress(ProgressEvent("separating", 0, 0, "separating audio"))
        with self._pool.acquire(spec, cancel=job.cancel) as lease:
            stems = lease.capability.separate(
                payload.audio_path, job.work_dir / "stems"
            )
        artifacts: dict[str, Path] = {}
        result_stems: dict[str, str] = {}
        for name, path in stems.items():
            target = job.work_dir / path.name
            if path.resolve() != target.resolve():
                path.replace(target)
            artifacts[target.name] = target
            result_stems[name] = target.name
        progress(ProgressEvent("separating", 1, 1, "separated"))
        return JobOutcome(
            result={
                "job_id": job.job_id,
                "status": "succeeded",
                "stems": result_stems,
            },
            artifacts=artifacts,
        )
