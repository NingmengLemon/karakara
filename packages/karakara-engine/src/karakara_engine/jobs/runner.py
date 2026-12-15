"""align job 的执行：装配 core 服务、跑 ``KaraokeService.align``、写产物。

runner 只关心"一次 job 怎么跑完"，不碰 job 状态机；异常与取消由
:class:`karakara_engine.jobs.manager.JobManager` 统一收口。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from karakara_core.aligner import HttpAligner
from karakara_core.backends import (
    build_separator,
    resolve_aligner_url,
    resolve_timeout,
)
from karakara_core.cancel import CancelToken
from karakara_core.reports import ProgressCallback
from karakara_core.separator import SubprocessStemSeparator
from karakara_core.service import AlignOptions, AlignResult, KaraokeService
from karakara_core.utils.lrc import Lyrics

from karakara_engine.config import Settings
from karakara_engine.jobs.artifacts import write_align_artifacts
from karakara_engine.jobs.models import AlignJobInput, Job, JobOutcome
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
    """一次 job 用的 core 服务及释放回调。

    ``KaraokeService`` 自己不持有可关闭的客户端；HTTP 对齐客户端由工厂创建，
    因此由工厂提供 ``close``。分离 worker 是跨 job 复用的，生命周期由工厂统一管理。
    """

    service: AlignServiceProtocol
    close: Callable[[], None] = field(default_factory=lambda: _noop)


#: engine 的服务工厂；测试注入假工厂。
ServiceFactory = Callable[[AlignOptionsModel], ServiceHandle]


class _DefaultServiceFactory:
    """按 job 复用 HttpAligner，按后端/模型/设备复用分离 worker。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._separators: dict[tuple[str, str, str], SubprocessStemSeparator] = {}

    def _build_separator(self, options: AlignOptionsModel) -> SubprocessStemSeparator:
        command = (
            list(self._settings.separator_cmd)
            if self._settings.separator_cmd is not None
            else None
        )
        return build_separator(
            options.separator_backend,
            command=command,
            model=options.separator_model,
            device=options.separator_device,
            request_timeout=resolve_timeout(self._settings.separator_timeout_s),
        )

    def _separator(
        self, options: AlignOptionsModel
    ) -> tuple[SubprocessStemSeparator, bool]:
        """返回分离 worker 及是否由工厂共享。

        并发 1 时缓存一个实例以便跨 job 复用；取消会关闭它，所以下次发现
        ``usable=False`` 就重建。并发大于 1 时每个 job 独占一个，避免一个 job 的
        取消关掉另一个 job 正在使用的 worker。
        """
        key = (
            options.separator_backend,
            options.separator_model or "",
            options.separator_device or "",
        )
        if self._settings.concurrency > 1:
            return self._build_separator(options), False
        stale: SubprocessStemSeparator | None = None
        with self._lock:
            separator = self._separators.get(key)
            if separator is not None and separator.usable:
                return separator, True
            if separator is not None:
                self._separators.pop(key)
                stale = separator
            separator = self._build_separator(options)
            self._separators[key] = separator
        if stale is not None:
            stale.close()
        return separator, True

    def __call__(self, options: AlignOptionsModel) -> ServiceHandle:
        timeout = (
            options.aligner_timeout
            if options.aligner_timeout is not None
            else self._settings.aligner_timeout_s
        )
        aligner = HttpAligner(
            base_url=resolve_aligner_url(
                options.aligner_backend,
                options.aligner_url or self._settings.aligner_url,
            ),
            timeout=resolve_timeout(timeout),
        )
        try:
            separator, shared = self._separator(options)
        except Exception:
            aligner.close()
            raise
        service = KaraokeService(aligner=aligner, separator=separator)
        if shared:

            def close() -> None:
                aligner.close()

        else:

            def close() -> None:
                separator.close()
                aligner.close()

        return ServiceHandle(service=service, close=close)

    def close(self) -> None:
        with self._lock:
            separators = list(self._separators.values())
            self._separators.clear()
        for separator in separators:
            separator.close()


def build_default_service_factory(settings: Settings) -> ServiceFactory:
    """按 engine 配置构造真实的 ``HttpAligner`` + 分离 worker。

    工厂在 job 线程里才被调用：选项已经过预检，不会为一个非法请求白拉起 worker。
    """
    return _DefaultServiceFactory(settings)


class AlignJobRunner:
    """``POST /v1/align`` 的 runner 实现。"""

    def __init__(self, service_factory: ServiceFactory) -> None:
        self._service_factory = service_factory

    def run(self, job: Job, progress: ProgressCallback) -> JobOutcome:
        """跑完一次 align 并返回结果 payload 与 artifact 路径。"""
        payload: AlignJobInput = job.payload
        core_options = to_core_options(payload.options, work_dir=job.work_dir)
        handle = self._service_factory(payload.options)
        try:
            result = handle.service.align(
                payload.audio_path,
                payload.lyrics,
                options=core_options,
                progress=progress,
                cancel=job.cancel,
            )
        finally:
            handle.close()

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
