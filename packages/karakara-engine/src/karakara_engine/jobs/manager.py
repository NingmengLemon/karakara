"""内存 job 表、并发上限、TTL 与取消。

engine 是无状态的：job 表只是短生命周期的执行状态，进程重启后旧 job 可以丢，app
需要重新提交。默认并发 1（GPU 分离/对齐会抢显存），queued + running 超过上限直接
拒绝，不无限排队；每个 job 一个独立临时目录，结束后按 TTL 清理。
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from karakara_core.errors import Cancelled
from karakara_core.reports import ProgressCallback, ProgressEvent

from karakara_engine.config import (
    DEFAULT_CONCURRENCY,
    DEFAULT_JOB_TTL_S,
    DEFAULT_MAX_ACTIVE_JOBS,
)
from karakara_engine.errors import JobFailure, failure_from_exception
from karakara_engine.jobs.models import (
    TERMINAL_STATUSES,
    AlignJobInput,
    Job,
    JobOutcome,
    SeparateJobInput,
)
from karakara_engine.schemas import JobErrorState, JobProgress, JobState

logger = logging.getLogger(__name__)

#: ``uuid.uuid4().hex`` 生成的 job 目录名；只清这种名字，避免误删共享临时根目录。
_JOB_DIR_RE = re.compile(r"[0-9a-f]{32}")


class JobQueueFull(RuntimeError):
    """queued + running 的 job 已达到上限。"""


class EngineShuttingDown(RuntimeError):
    """engine 已进入关闭流程，不再接受新 job。"""


class CapacityReservation:
    """上传阶段的容量预留；成功提交后 ``transfer()``，失败则 ``release()``。"""

    def __init__(self, manager: JobManager) -> None:
        self._manager = manager
        self._done = False

    def release(self) -> None:
        if self._done:
            return
        self._done = True
        self._manager.release_reserved()

    def transfer(self) -> None:
        self._done = True


class JobRunner(Protocol):
    """manager 只要求 runner 同步跑完一个 job 或抛异常。"""

    def run(self, job: Job, progress: ProgressCallback) -> JobOutcome: ...


class JobManager:
    """线程池式的最小 job manager。

    ``runner.run`` 在独立线程里同步执行；进度通过回调写回 job 状态。Semaphore 控制
    实际并发，排队中的 job 仍可被取消（线程在等待许可时会轮询取消 token）。
    """

    def __init__(
        self,
        *,
        runner: JobRunner,
        concurrency: int = DEFAULT_CONCURRENCY,
        job_ttl_s: float = DEFAULT_JOB_TTL_S,
        max_active_jobs: int = DEFAULT_MAX_ACTIVE_JOBS,
        temp_dir: Path | None = None,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if max_active_jobs < 1:
            raise ValueError("max_active_jobs must be >= 1")
        if job_ttl_s < 0:
            raise ValueError("job_ttl_s must be >= 0")
        self._runner = runner
        self._semaphore = threading.Semaphore(concurrency)
        self._job_ttl_s = job_ttl_s
        self._max_active_jobs = max_active_jobs
        self._temp_dir = temp_dir or (Path(tempfile.gettempdir()) / "karakara-engine")
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        # 上传阶段的预留槽位：请求体落盘可能持续很久，不能等 submit 时才计数。
        self._in_flight = 0
        self._shutting_down = False

    # -- 提交 -------------------------------------------------------------

    def reserve_capacity(self) -> CapacityReservation:
        """在读取上传前预留一个容量槽位。

        Returns:
            必须 ``release()`` 或随成功提交 ``transfer()`` 的预留对象。
        """
        self._cleanup()
        with self._lock:
            if self._shutting_down:
                raise EngineShuttingDown("engine 正在关闭，不接受新 job")
            self._ensure_capacity_locked()
            self._in_flight += 1
        return CapacityReservation(self)

    def release_reserved(self) -> None:
        """归还一个上传预留槽位（重复调用安全）。"""
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)

    def new_work_dir(self) -> tuple[str, Path]:
        """生成 job_id 与独立临时目录；目录已创建。"""
        job_id = uuid.uuid4().hex
        work_dir = self._temp_dir / job_id
        work_dir.mkdir(parents=True, exist_ok=False)
        return job_id, work_dir

    def submit(
        self,
        *,
        job_id: str,
        work_dir: Path,
        payload: AlignJobInput | SeparateJobInput,
        kind: str = "align",
        reserved: bool = False,
    ) -> JobState:
        """登记 job 并立即返回 queued 状态；真正执行在后台线程。

        ``reserved`` 表示调用方已经通过 :meth:`reserve_capacity` 占了一个槽位，
        提交成功后由这里归还预留计数。

        Raises:
            JobQueueFull: 并发队列已满。
        """
        self._cleanup()
        with self._lock:
            if self._shutting_down:
                raise EngineShuttingDown("engine 正在关闭，不接受新 job")
            if not reserved:
                self._ensure_capacity_locked()
            job = Job(
                job_id=job_id,
                kind=kind,
                payload=payload,
                work_dir=work_dir,
            )
            self._jobs[job_id] = job
            state = self._state_locked(job)
            try:
                threading.Thread(
                    target=self._execute,
                    args=(job,),
                    name=f"karakara-job-{job_id[:8]}",
                    daemon=True,
                ).start()
            except Exception:
                self._jobs.pop(job_id, None)
                raise
            if reserved:
                self._in_flight = max(0, self._in_flight - 1)
            return state

    def discard_work_dir(self, work_dir: Path) -> None:
        """提交失败时清掉已经落盘的上传；不抛异常。"""
        shutil.rmtree(work_dir, ignore_errors=True)

    @property
    def shutting_down(self) -> bool:
        with self._lock:
            return self._shutting_down

    def begin_shutdown(self) -> None:
        """拒绝新 job；可在 ``/v1/shutdown`` 里立即置位。"""
        with self._lock:
            self._shutting_down = True

    def shutdown(self, grace_s: float) -> None:
        """lifespan 收尾：取消 queued、等 running 到预算，再取消剩余 job。"""
        self.begin_shutdown()
        with self._lock:
            queued = [
                job_id for job_id, job in self._jobs.items() if job.status == "queued"
            ]
        for job_id in queued:
            self.cancel(job_id)
        deadline = time.monotonic() + max(0.0, grace_s)
        while time.monotonic() < deadline:
            with self._lock:
                active = self._active_locked()
            if active == 0:
                break
            time.sleep(0.05)
        with self._lock:
            remaining = [
                job_id
                for job_id, job in self._jobs.items()
                if job.status not in TERMINAL_STATUSES
            ]
        for job_id in remaining:
            self.cancel(job_id)
        drain_deadline = time.monotonic() + 2.0
        while time.monotonic() < drain_deadline:
            with self._lock:
                if self._active_locked() == 0:
                    break
            time.sleep(0.05)

    # -- 查询 / 取消 ------------------------------------------------------

    def get(self, job_id: str) -> JobState | None:
        """返回 job 状态；不存在或已过 TTL 时 ``None``。"""
        self._cleanup()
        with self._lock:
            job = self._jobs.get(job_id)
            return None if job is None else self._state_locked(job)

    def get_with_revision(self, job_id: str) -> tuple[JobState, int] | None:
        """状态 + 内部 revision；SSE 用它去重。"""
        # SSE 在事件循环里调用，不能在这里做可能很慢的目录清理。
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return self._state_locked(job), job.revision

    def cancel(self, job_id: str) -> JobState | None:
        """请求取消；queued job 立即转 cancelled，running job 只设 token。"""
        self._cleanup()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.status in TERMINAL_STATUSES:
                return self._state_locked(job)
            was_queued = job.status == "queued"
        # 订阅者（池的等待者、租约取消）会做自己的加锁与通知；不能占着
        # manager 锁调用 cancel，否则空出来的 job 线程与等待者会互相等。
        job.cancel.cancel()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.status in TERMINAL_STATUSES:
                return self._state_locked(job)
            if was_queued and job.status == "queued":
                self._mark_cancelled_locked(job, "cancelled before start")
            else:
                job.message = "cancellation requested"
                job.revision += 1
            return self._state_locked(job)

    def result(self, job_id: str) -> dict[str, object] | None:
        """成功 job 的结果 payload；不存在/未完成时为 ``None``。"""
        self._cleanup()
        with self._lock:
            job = self._jobs.get(job_id)
            return None if job is None else job.result

    def artifact(self, job_id: str, name: str) -> Path | None:
        """已登记且仍存在的 artifact 路径。"""
        self._cleanup()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            path = job.artifacts.get(name)
            if path is None or not path.is_file():
                return None
            return path

    def cleanup_expired(self, now: datetime | None = None) -> list[str]:
        """删除超过 TTL 的已完成 job 与临时目录，返回被删的 job_id。"""
        return self._cleanup(now)

    def cleanup_orphans(self, *, max_age_s: float | None = None) -> list[Path]:
        """删除临时根目录下没有对应 job 的旧目录（进程重启后的遗留）。"""
        cutoff = time.time() - (self._job_ttl_s if max_age_s is None else max_age_s)
        with self._lock:
            active = {job.work_dir.resolve() for job in self._jobs.values()}
        removed: list[Path] = []
        for path in self._temp_dir.iterdir():
            if not path.is_dir() or path.is_symlink():
                continue
            if _JOB_DIR_RE.fullmatch(path.name) is None:
                # 只删本 engine 的 job 目录；临时根目录可能被用户配置成别的共享目录。
                continue
            try:
                resolved = path.resolve()
                if resolved in active or path.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path)
        return removed

    @property
    def active_count(self) -> int:
        """queued + running 的 job 数（测试与运维观察用）。"""
        with self._lock:
            return self._active_locked()

    # -- 内部 -------------------------------------------------------------

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def _active_locked(self) -> int:
        return sum(
            1 for job in self._jobs.values() if job.status not in TERMINAL_STATUSES
        )

    def _ensure_capacity_locked(self) -> None:
        if self._active_locked() + self._in_flight >= self._max_active_jobs:
            raise JobQueueFull(
                f"engine 的并发队列已满（{self._max_active_jobs} 个 queued/running job）"
            )

    def _cleanup(self, now: datetime | None = None) -> list[str]:
        """摘掉过期 job 后，在锁外删除目录，避免大目录阻塞所有请求。"""
        with self._lock:
            expired = self._cleanup_locked(now)
        for job_id, work_dir in expired:
            logger.info("cleaning expired job %s: %s", job_id, work_dir)
            shutil.rmtree(work_dir, ignore_errors=True)
        return [job_id for job_id, _work_dir in expired]

    def _cleanup_locked(self, now: datetime | None = None) -> list[tuple[str, Path]]:
        current = self._now() if now is None else now
        expired = [
            (job_id, job.work_dir)
            for job_id, job in self._jobs.items()
            if job.finished_at is not None
            and (current - job.finished_at).total_seconds() >= self._job_ttl_s
        ]
        for job_id, _work_dir in expired:
            self._jobs.pop(job_id)
        return expired

    def _state_locked(self, job: Job) -> JobState:
        error = (
            None
            if job.error is None
            else JobErrorState(
                code=job.error.code,
                message=job.error.message,
                retryable=job.error.retryable,
                detail=job.error.detail,
                remediation=job.error.remediation,
                report=job.error.report,
            )
        )
        return JobState(
            job_id=job.job_id,
            kind=job.kind,
            status=job.status,
            stage=job.stage,
            progress=JobProgress(current=job.current, total=job.total),
            message=job.message,
            created_at=job.created_at,
            finished_at=job.finished_at,
            error=error,
        )

    def _mark_cancelled_locked(
        self, job: Job, message: str, failure: JobFailure | None = None
    ) -> None:
        if job.status in TERMINAL_STATUSES:
            return
        job.status = "cancelled"
        job.stage = "cancelled"
        job.message = message
        job.error = failure or JobFailure(
            code="cancelled",
            message=message,
            remediation="需要结果请重新提交 job。",
        )
        job.finished_at = self._now()
        job.revision += 1

    def _mark_failed_locked(self, job: Job, failure: JobFailure) -> None:
        if job.status in TERMINAL_STATUSES:
            return
        job.status = "failed"
        job.stage = "failed"
        job.message = failure.message
        job.error = failure
        job.finished_at = self._now()
        job.revision += 1

    def _on_progress(self, job: Job, event: ProgressEvent) -> None:
        with self._lock:
            if job.status != "running":
                return
            job.stage = event.stage
            job.current = event.current
            job.total = event.total
            job.message = event.message
            job.revision += 1

    def _execute(self, job: Job) -> None:
        acquired = False
        try:
            while not job.cancel.is_cancelled():
                if self._semaphore.acquire(timeout=0.05):
                    acquired = True
                    break
            if job.cancel.is_cancelled():
                with self._lock:
                    self._mark_cancelled_locked(job, "cancelled before start")
                return

            with self._lock:
                if job.status != "queued":
                    return
                job.status = "running"
                job.stage = "starting"
                job.message = f"starting {job.kind} job"
                job.started_at = self._now()
                job.revision += 1

            try:
                outcome = self._runner.run(
                    job,
                    lambda event: self._on_progress(job, event),
                )
            except Cancelled as exc:
                with self._lock:
                    failure = failure_from_exception(exc)
                    self._mark_cancelled_locked(
                        job, failure.message or "cancelled", failure
                    )
            except Exception as exc:
                logger.exception("job %s failed", job.job_id)
                with self._lock:
                    if job.cancel.is_cancelled():
                        failure = failure_from_exception(
                            Cancelled(str(exc), stage=job.stage)
                        )
                        self._mark_cancelled_locked(
                            job, failure.message or "cancelled", failure
                        )
                    else:
                        self._mark_failed_locked(job, failure_from_exception(exc))
            else:
                with self._lock:
                    if job.status in TERMINAL_STATUSES:
                        return
                    job.status = "succeeded"
                    job.stage = "done"
                    job.message = f"{job.kind} finished"
                    job.result = outcome.result
                    job.artifacts = outcome.artifacts
                    job.finished_at = self._now()
                    job.revision += 1
        finally:
            if acquired:
                self._semaphore.release()
