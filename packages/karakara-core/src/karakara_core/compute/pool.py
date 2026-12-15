"""计算节点池：按 :class:`EndpointSpec` 复用、排队、回收与停止实例。

engine 与 CLI 各持有一个池；app 不持有。池只关心节点生命周期与租约，不知道
job、HTTP API 或业务进度。
"""

from __future__ import annotations

import atexit
import inspect
import logging
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast

from karakara_runtime.node import PROTOCOL_VERSION

from karakara_core.compute.errors import (
    AcquireCancelled,
    BusyTimeout,
    ComputeError,
    InvalidRequest,
    ModelMissing,
    NotManaged,
    PoolClosed,
    ProtocolMismatch,
    SpawnFailed,
    StartError,
)
from karakara_core.compute.instance import (
    InstanceState,
    InstanceStatus,
    NodeInstance,
    StopMode,
)
from karakara_core.compute.registry import Registry
from karakara_core.compute.spec import EndpointSpec

logger = logging.getLogger(__name__)

DEFAULT_IDLE_TTL_S = 900.0
DEFAULT_GRACE_S = 10.0


@dataclass(frozen=True)
class PoolSummary:
    """健康检查用的池摘要；不暴露 spec 细节。"""

    instances: int
    busy: int
    waiting: int


class Lease:
    """一次实例租约；退出上下文时归还实例。"""

    def __init__(self, pool: Pool, entry: NodeInstance) -> None:
        self._pool = pool
        self._entry = entry
        self.instance_id = entry.instance_id
        self._cancel_subscription: tuple[object, Any] | None = None

    @property
    def capability(self) -> Any:
        return self._entry.worker

    def status(self) -> Any:
        return self._entry.status()

    def cancel(self) -> None:
        """非阻塞地请求取消当前请求（本地分离节点走强停）。"""
        self._pool._cancel_lease(self)

    def _subscribe(self, cancel: Any) -> None:
        if cancel is None or not hasattr(cancel, "subscribe"):
            return
        callback = self.cancel
        self._cancel_subscription = (cancel, callback)
        cast(Any, cancel).subscribe(callback)

    def _unsubscribe(self) -> None:
        subscription = self._cancel_subscription
        if subscription is None:
            return
        self._cancel_subscription = None
        token, callback = subscription
        unsubscribe = getattr(token, "unsubscribe", None)
        if callable(unsubscribe):
            unsubscribe(callback)


class Pool:
    """一个节点规格最多一个常驻实例（可配置多个），按租约独占。"""

    def __init__(
        self,
        *,
        max_instances_per_spec: int = 1,
        idle_ttl_s: float = DEFAULT_IDLE_TTL_S,
        grace_s: float = DEFAULT_GRACE_S,
        registry: Registry | None = None,
    ) -> None:
        if max_instances_per_spec < 1:
            raise ValueError("max_instances_per_spec must be >= 1")
        if grace_s <= 0:
            raise ValueError("grace_s must be positive")
        self._max_instances_per_spec = max_instances_per_spec
        self._idle_ttl_s = idle_ttl_s
        self._grace_s = grace_s
        self._registry = registry or Registry()
        self._cond = threading.Condition(threading.RLock())
        self._instances: dict[str, NodeInstance] = {}
        self._starting: set[tuple[object, ...]] = set()
        self._waiters = 0
        self._closed = False
        self._reaper = threading.Thread(
            target=self._reaper_loop, name="karakara-pool-reaper", daemon=True
        )
        self._reaper.start()
        # 最后手段：宿主忘了 close 时至少不要留下孤儿节点进程。
        atexit.register(self.close)

    # ---------- 公共 API ----------

    @contextmanager
    def acquire(
        self,
        spec: EndpointSpec,
        *,
        wait_s: float | None = None,
        cancel: Any = None,
    ) -> Iterator[Lease]:
        lease = self._acquire_lease(spec, wait_s=wait_s, cancel=cancel)
        try:
            yield lease
        finally:
            self._release_lease(lease)

    def warm(
        self,
        spec: EndpointSpec,
        *,
        wait_ready: bool = True,
        timeout_s: float | None = None,
    ) -> InstanceStatus:
        """幂等预热。

        ``wait_ready=False`` 时把 ``STARTING`` 实例入池并在后台启动，立即返回带真实
        ``instance_id`` 的状态；``wait_ready=True`` 时等待就绪（``timeout_s`` 到期后
        返回当前 ``STARTING`` 状态，启动失败则抛出对应 :class:`ComputeError`）。
        """
        prefer_external = spec.command is None and spec.url is None
        resolved = self._registry.resolve(spec)
        key = resolved.key()
        deadline = None if timeout_s is None else time.monotonic() + max(0.0, timeout_s)
        entry: NodeInstance | None = None
        should_spawn = False
        with self._cond:
            if self._closed:
                raise PoolClosed("池已关闭")
            if prefer_external:
                external = self._find_compatible_external_locked(spec)
                if external is not None:
                    return external.status()
            existing = [
                instance
                for instance in self._instances.values()
                if instance.spec.key() == key
                and instance.state
                in (
                    InstanceState.STARTING,
                    InstanceState.READY,
                    InstanceState.IDLE,
                    InstanceState.BUSY,
                )
            ]
            if existing:
                entry = existing[0]
            else:
                should_spawn = True
        if should_spawn:
            try:
                worker, managed = self._registry.build(resolved)
            except ComputeError:
                raise
            except Exception as exc:
                raise SpawnFailed(f"构造节点客户端失败: {exc}") from exc
            with self._cond:
                if self._closed:
                    self._close_worker_quietly(worker)
                    raise PoolClosed("池已关闭")
                existing = [
                    instance
                    for instance in self._instances.values()
                    if instance.spec.key() == key
                    and instance.state
                    in (
                        InstanceState.STARTING,
                        InstanceState.READY,
                        InstanceState.IDLE,
                        InstanceState.BUSY,
                    )
                ]
                if existing:
                    entry = existing[0]
                    discard_worker = worker
                else:
                    discard_worker = None
                    entry = NodeInstance(
                        instance_id=uuid.uuid4().hex,
                        spec=resolved,
                        worker=worker,
                        managed=managed,
                        state=InstanceState.STARTING,
                        url=resolved.url if not managed else None,
                    )
                    self._instances[entry.instance_id] = entry
                    self._cond.notify_all()
                    threading.Thread(
                        target=self._finish_start,
                        args=(entry,),
                        name=f"karakara-pool-start-{entry.instance_id[:8]}",
                        daemon=True,
                    ).start()
            if discard_worker is not None:
                self._close_worker_quietly(discard_worker)

        assert entry is not None
        if not wait_ready:
            return entry.status()

        with self._cond:
            while entry.state is InstanceState.STARTING:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return entry.status()
                    self._cond.wait(timeout=remaining)
                else:
                    self._cond.wait(timeout=0.5)
            if entry.state is InstanceState.FAILED:
                if entry.start_error is not None:
                    raise entry.start_error
                raise StartError(entry.error or "节点启动失败")
            if self._closed and entry.state in (
                InstanceState.STOPPING,
                InstanceState.EXITED,
            ):
                raise PoolClosed("启动期间池已关闭")
            return entry.status()

    def _finish_start(self, entry: NodeInstance) -> None:
        try:
            info = entry.worker.info()
            self._validate_info(entry.spec, info)
            pid = getattr(entry.worker, "pid", None) if entry.managed else None
            url = (
                entry.spec.url
                if not entry.managed
                else getattr(entry.worker, "url", None)
            )
            now = time.monotonic()
        except BaseException as exc:  # noqa: BLE001 - 后台启动线程需捕获全部异常并转发给等待方
            converted = self._convert_start_error(exc)
            with self._cond:
                entry.start_error = converted
                entry.error = str(converted)
                entry.state = InstanceState.FAILED
                self._instances.pop(entry.instance_id, None)
                self._cond.notify_all()
            self._close_worker_quietly(entry.worker)
            return

        with self._cond:
            if self._closed or entry.state in (
                InstanceState.STOPPING,
                InstanceState.EXITED,
                InstanceState.FAILED,
            ):
                entry.state = InstanceState.READY
                self._trigger_stop_locked(
                    entry, force=entry.force_requested or self._closed
                )
                self._cond.notify_all()
                return
            entry.pid = pid
            entry.url = url
            entry.info = info if isinstance(info, dict) else None
            entry.started_at = now
            entry.last_used_at = now
            entry.state = InstanceState.READY
            self._cond.notify_all()

    @staticmethod
    def _convert_start_error(exc: BaseException) -> BaseException:
        if isinstance(exc, ComputeError):
            return exc
        from karakara_core.errors import StemSeparationError

        if isinstance(exc, StemSeparationError):
            return StartError(str(exc), code="spawn_failed")
        return StartError(str(exc), code="node_unreachable")

    def register_external(
        self,
        spec: EndpointSpec,
        worker: Any,
        *,
        info: dict[str, Any] | None = None,
    ) -> Any:
        """登记一个已经启动的外部节点；同一 URL 重复登记幂等。"""
        duplicate_status: InstanceStatus | None = None
        with self._cond:
            if self._closed:
                raise PoolClosed("池已关闭")
            for entry in self._instances.values():
                if (
                    not entry.managed
                    and entry.spec.capability == spec.capability
                    and entry.spec.backend == spec.backend
                    and entry.spec.url == spec.url
                ):
                    duplicate_status = entry.status()
                    break
            if duplicate_status is None:
                now = time.monotonic()
                entry = NodeInstance(
                    instance_id=uuid.uuid4().hex,
                    spec=spec,
                    worker=worker,
                    managed=False,
                    state=InstanceState.READY,
                    started_at=now,
                    last_used_at=now,
                    info=info,
                    url=spec.url,
                )
                self._instances[entry.instance_id] = entry
                self._cond.notify_all()
                return entry.status()
        self._close_worker_quietly(worker)
        return duplicate_status

    @staticmethod
    def _external_compatible(entry: NodeInstance, spec: EndpointSpec) -> bool:
        if entry.managed:
            return False
        external = entry.spec
        if external.capability != spec.capability or external.backend != spec.backend:
            return False
        # 注册接口只带 capability/backend/url；外部节点的模型、设备、目录字段
        # 视为通配。显式给出的字段仍要一致。
        for field_name in ("model", "device", "model_dir"):
            expected = getattr(external, field_name)
            actual = getattr(spec, field_name)
            if expected is not None and expected != actual:
                return False
        # 注册接口不带模型/设备；若节点 /v1/info 报告了实际值，则请求指定了
        # 不同模型/设备时不能命中这个外部实例。
        info = entry.info if isinstance(entry.info, dict) else {}
        for field_name in ("model", "device"):
            requested = getattr(spec, field_name)
            reported = info.get(field_name)
            if requested is not None and reported is not None and reported != requested:
                return False
        return True

    def _find_compatible_external_locked(
        self, spec: EndpointSpec
    ) -> NodeInstance | None:
        for entry in self._instances.values():
            if self._external_compatible(entry, spec) and entry.state not in (
                InstanceState.STOPPING,
                InstanceState.EXITED,
                InstanceState.FAILED,
            ):
                return entry
        return None

    def _pick_compatible_external_locked(
        self, spec: EndpointSpec
    ) -> NodeInstance | None:
        for entry in self._instances.values():
            if (
                self._external_compatible(entry, spec)
                and entry.state in (InstanceState.READY, InstanceState.IDLE)
                and entry.active_leases == 0
            ):
                return entry
        return None

    def list(self, *, capability: str | None = None) -> Sequence[InstanceStatus]:
        with self._cond:
            return [
                entry.status()
                for entry in self._instances.values()
                if capability is None or entry.spec.capability == capability
            ]

    def get(self, instance_id: str) -> Any:
        with self._cond:
            entry = self._instances.get(instance_id)
            return None if entry is None else entry.status()

    def stop(self, instance_id: str, mode: StopMode | str) -> Any:
        """请求停止受管实例；中文说明见设计 §5.5。"""
        resolved_mode = StopMode(mode)
        with self._cond:
            entry = self._instances.get(instance_id)
            if entry is None:
                raise InvalidRequest(f"实例不存在: {instance_id}")
            if not entry.managed:
                raise NotManaged(f"实例 {instance_id} 是外部节点，不受宿主管理")
            if entry.state in (InstanceState.STOPPING, InstanceState.EXITED):
                if (
                    resolved_mode is StopMode.FORCE
                    and entry.state is InstanceState.STOPPING
                ):
                    self._trigger_stop_locked(entry, force=True)
                return entry.status()
            if entry.state is InstanceState.STARTING:
                entry.state = InstanceState.STOPPING
                entry.force_requested = resolved_mode is StopMode.FORCE
                self._cond.notify_all()
                return entry.status()
            if resolved_mode is StopMode.FORCE:
                self._trigger_stop_locked(entry, force=True)
            else:
                if entry.state is InstanceState.DRAINING:
                    return entry.status()
                entry.stop_deadline = time.monotonic() + self._grace_s
                if entry.active_leases > 0:
                    entry.state = InstanceState.DRAINING
                else:
                    self._trigger_stop_locked(entry, force=False)
                self._cond.notify_all()
            return entry.status()

    def close(self, *, timeout_s: float | None = None) -> None:
        """拒绝新租约并关闭全部实例；幂等。"""
        deadline = time.monotonic() + (
            self._grace_s if timeout_s is None else timeout_s
        )
        to_close: list[NodeInstance] = []
        force_entries: list[NodeInstance] = []
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            for entry in list(self._instances.values()):
                if not entry.managed:
                    self._instances.pop(entry.instance_id, None)
                    entry.state = InstanceState.EXITED
                    to_close.append(entry)
                elif entry.state not in (InstanceState.STOPPING, InstanceState.EXITED):
                    entry.stop_deadline = deadline
                    if entry.active_leases > 0:
                        entry.state = InstanceState.DRAINING
                    else:
                        self._trigger_stop_locked(entry, force=False)
            self._cond.notify_all()
        for entry in to_close:
            self._close_worker_quietly(entry.worker)
        deadline_reached = False
        with self._cond:
            while self._instances and time.monotonic() < deadline:
                self._cond.wait(timeout=max(0.0, deadline - time.monotonic()))
            if self._instances:
                deadline_reached = True
                for entry in list(self._instances.values()):
                    if entry.managed:
                        entry.force_requested = True
                        self._trigger_stop_locked(entry, force=True)
                    else:
                        self._instances.pop(entry.instance_id, None)
                        entry.state = InstanceState.EXITED
                self._cond.notify_all()
                force_entries = [
                    entry for entry in list(self._instances.values()) if entry.managed
                ]
        if deadline_reached:
            # 正在优雅关闭的节点可能在 adapter 的预算等待里；直接强停，
            # 以便打断它；池的截止时间才是硬上限。
            for entry in force_entries:
                self._force_close_worker(entry.worker)
            with self._cond:
                self._cond.notify_all()
                force_deadline = time.monotonic() + 3.0
                while self._instances and time.monotonic() < force_deadline:
                    self._cond.wait(timeout=max(0.0, force_deadline - time.monotonic()))
        self._unregister_atexit()

    def summary(self) -> PoolSummary:
        with self._cond:
            entries = list(self._instances.values())
            return PoolSummary(
                instances=len(entries),
                busy=sum(1 for entry in entries if entry.active_leases > 0),
                waiting=self._waiters,
            )

    # ---------- 租约 ----------

    @staticmethod
    def _probe_worker(worker: Any) -> bool:
        """复用实例前的轻量探活；失败由调用方标 FAILED 并移出池。"""
        usable = getattr(worker, "usable", None)
        if usable is False:
            return False
        health = getattr(worker, "health", None)
        if callable(health):
            try:
                payload = health()
            except Exception:  # noqa: BLE001 - 任何探活失败都视为节点不可用
                return False
            if isinstance(payload, dict):
                return payload.get("status") in (None, "ok")
            return True
        return True

    def _acquire_lease(
        self,
        spec: EndpointSpec,
        *,
        wait_s: float | None,
        cancel: Any,
    ) -> Lease:
        prefer_external = spec.command is None and spec.url is None
        resolved = self._registry.resolve(spec)
        key = resolved.key()
        if cancel is not None and cancel.is_cancelled():
            raise AcquireCancelled("等待租约前已取消")
        deadline = None if wait_s is None else time.monotonic() + wait_s
        wake_callback: Any = None
        if cancel is not None and hasattr(cancel, "subscribe"):
            wake_callback = self._wake_condition
            cast(Any, cancel).subscribe(wake_callback)
        try:
            while True:
                lease: Lease | None = None
                start_needed = False
                with self._cond:
                    if self._closed:
                        raise PoolClosed("池已关闭")
                    if cancel is not None and cancel.is_cancelled():
                        raise AcquireCancelled("等待租约时被取消")
                    entry = None
                    if prefer_external:
                        entry = self._pick_compatible_external_locked(spec)
                    if entry is None:
                        entry = self._pick_available_locked(key)
                    if entry is not None:
                        entry.active_leases = 1
                        entry.state = InstanceState.BUSY
                        entry.last_used_at = time.monotonic()
                        self._cond.notify_all()
                        lease = Lease(self, entry)
                        lease._subscribe(cancel)
                    else:
                        blocking_external = (
                            prefer_external
                            and self._find_compatible_external_locked(spec) is not None
                        )
                        if not blocking_external and self._can_start_locked(key):
                            self._starting.add(key)
                            start_needed = True
                        else:
                            self._waiters += 1
                            try:
                                timeout = self._wait_timeout(deadline, cancel)
                                if timeout is not None and timeout <= 0:
                                    raise BusyTimeout("等待计算实例超时")
                                self._cond.wait(timeout=timeout)
                            finally:
                                self._waiters -= 1
                            continue
                if lease is not None:
                    entry = lease._entry
                    if self._probe_worker(entry.worker):
                        return lease
                    lease._unsubscribe()
                    with self._cond:
                        entry.active_leases = 0
                        entry.state = InstanceState.FAILED
                        entry.error = "节点探活失败"
                        self._instances.pop(entry.instance_id, None)
                        self._cond.notify_all()
                    self._close_worker_quietly(entry.worker)
                    continue
                assert start_needed
                # 启动放在锁外：握手/模型检查可能耗时，不能阻塞其它 spec。
                try:
                    entry = self._start_for_spec(resolved)
                except BaseException:
                    with self._cond:
                        self._starting.discard(key)
                        self._cond.notify_all()
                    raise
                with self._cond:
                    self._starting.discard(key)
                    if self._closed:
                        entry.state = InstanceState.STOPPING
                        self._trigger_stop_locked(entry, force=True)
                        self._cond.notify_all()
                        raise PoolClosed("启动期间池已关闭")
                    self._instances[entry.instance_id] = entry
                    entry.active_leases = 1
                    entry.state = InstanceState.BUSY
                    entry.last_used_at = time.monotonic()
                    self._cond.notify_all()
                    lease = Lease(self, entry)
                    lease._subscribe(cancel)
                    return lease
        finally:
            if wake_callback is not None and cancel is not None:
                unsubscribe = getattr(cancel, "unsubscribe", None)
                if callable(unsubscribe):
                    unsubscribe(wake_callback)

    def _wait_timeout(self, deadline: float | None, cancel: Any) -> float | None:
        timeouts: list[float] = []
        if deadline is not None:
            timeouts.append(max(0.0, deadline - time.monotonic()))
        if cancel is not None and not hasattr(cancel, "subscribe"):
            timeouts.append(0.05)
        return min(timeouts) if timeouts else None

    def _pick_available_locked(self, key: tuple[object, ...]) -> NodeInstance | None:
        for entry in self._instances.values():
            if entry.spec.key() != key or entry.active_leases > 0:
                continue
            if entry.state in (InstanceState.READY, InstanceState.IDLE):
                return entry
        return None

    def _can_start_locked(self, key: tuple[object, ...]) -> bool:
        if key in self._starting:
            return False
        count = sum(
            1
            for entry in self._instances.values()
            if entry.spec.key() == key
            and entry.state
            not in (InstanceState.STOPPING, InstanceState.EXITED, InstanceState.FAILED)
        )
        return count < self._max_instances_per_spec

    def _release_lease(self, lease: Lease) -> None:
        lease._unsubscribe()
        entry = lease._entry
        close_worker: Any = None
        with self._cond:
            entry.active_leases = max(0, entry.active_leases - 1)
            if entry.retired and entry.active_leases == 0:
                self._instances.pop(entry.instance_id, None)
                entry.state = InstanceState.EXITED
                close_worker = entry.worker
            elif entry.state is InstanceState.DRAINING:
                if entry.active_leases == 0:
                    self._trigger_stop_locked(entry, force=False)
            elif entry.state is InstanceState.BUSY and entry.active_leases == 0:
                entry.state = InstanceState.IDLE
                entry.last_used_at = time.monotonic()
            self._cond.notify_all()
        if close_worker is not None:
            self._close_worker_quietly(close_worker)

    def _cancel_lease(self, lease: Lease) -> None:
        entry = lease._entry
        cancel = getattr(entry.worker, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:
                logger.debug("节点取消失败", exc_info=True)
        if entry.managed and entry.spec.capability == "separator":
            # 分离请求是阻塞模型调用；本地取消直接丢弃热节点，不等 grace。
            with self._cond:
                if entry.state not in (
                    InstanceState.STOPPING,
                    InstanceState.EXITED,
                    InstanceState.FAILED,
                ):
                    entry.active_leases = 0
                    self._trigger_stop_locked(entry, force=True)
                self._cond.notify_all()
        elif not entry.managed:
            # 外部节点是协作式取消：不假装远端资源已空闲，移出池避免立刻复用。
            with self._cond:
                entry.retired = True
                self._instances.pop(entry.instance_id, None)
                self._cond.notify_all()

    def _trigger_stop_locked(self, entry: NodeInstance, *, force: bool) -> None:
        if entry.state in (
            InstanceState.STOPPING,
            InstanceState.EXITED,
            InstanceState.FAILED,
        ):
            if force:
                entry.force_requested = True
                if entry.stop_thread is not None and not entry.force_thread_started:
                    entry.force_thread_started = True
                    threading.Thread(
                        target=self._force_close_worker,
                        args=(entry.worker,),
                        name=f"karakara-pool-force-{entry.instance_id[:8]}",
                        daemon=True,
                    ).start()
            return
        entry.state = InstanceState.STOPPING
        entry.force_requested = entry.force_requested or force
        thread = threading.Thread(
            target=self._finish_stop,
            args=(entry,),
            name=f"karakara-pool-stop-{entry.instance_id[:8]}",
            daemon=True,
        )
        entry.stop_thread = thread
        thread.start()

    def _finish_stop(self, entry: NodeInstance) -> None:
        try:
            if entry.force_requested or not entry.managed:
                self._force_close_worker(entry.worker)
            else:
                deadline = entry.stop_deadline
                remaining = (
                    self._grace_s
                    if deadline is None
                    else max(0.0, deadline - time.monotonic())
                )
                if remaining <= 0:
                    self._force_close_worker(entry.worker)
                else:
                    try:
                        self._close_worker_gracefully(entry.worker, remaining)
                    except Exception:
                        logger.exception("节点优雅退出失败，改为强停")
                        self._force_close_worker(entry.worker)
        finally:
            with self._cond:
                entry.state = InstanceState.EXITED
                self._instances.pop(entry.instance_id, None)
                self._cond.notify_all()

    @staticmethod
    def _close_worker_gracefully(worker: Any, grace_s: float) -> None:
        close = getattr(worker, "close", None)
        if not callable(close):
            return
        try:
            parameters = inspect.signature(close).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "grace_s" in parameters:
            close(grace_s=grace_s)
        else:
            close()

    def _force_close_worker(self, worker: Any) -> None:
        stop = getattr(worker, "force_stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                logger.exception("强停节点失败")
        self._close_worker_quietly(worker)

    @staticmethod
    def _close_worker_quietly(worker: Any) -> None:
        close = getattr(worker, "close", None)
        if not callable(close):
            return
        try:
            close()
        except Exception:
            logger.debug("关闭节点失败", exc_info=True)

    # ---------- 启动 ----------

    def _start_for_spec(self, spec: EndpointSpec) -> NodeInstance:
        try:
            worker, managed = self._registry.build(spec)
        except ComputeError:
            raise
        except Exception as exc:
            raise SpawnFailed(f"构造节点客户端失败: {exc}") from exc
        try:
            info = worker.info()
            self._validate_info(spec, info)
            pid = getattr(worker, "pid", None) if managed else None
            url = spec.url if not managed else getattr(worker, "url", None)
            now = time.monotonic()
            entry = NodeInstance(
                instance_id=uuid.uuid4().hex,
                spec=spec,
                worker=worker,
                managed=managed,
                state=InstanceState.READY,
                started_at=now,
                last_used_at=now,
                info=info if isinstance(info, dict) else None,
                pid=pid,
                url=url,
            )
            return entry
        except BaseException as exc:
            self._close_worker_quietly(worker)
            raise self._convert_start_error(exc) from exc

    @staticmethod
    def _validate_info(spec: EndpointSpec, info: Any) -> None:
        if not isinstance(info, dict):
            raise ProtocolMismatch("节点 /v1/info 响应不是 JSON 对象")
        protocol = info.get("protocol")
        if protocol != PROTOCOL_VERSION:
            raise ProtocolMismatch(f"节点协议版本不匹配: 收到 {protocol!r}")
        capability = info.get("capability")
        if capability != spec.capability:
            raise ProtocolMismatch(
                f"节点能力不匹配: 期望 {spec.capability}，收到 {capability!r}"
            )
        backend = info.get("backend")
        if backend != spec.backend:
            raise ProtocolMismatch(
                f"节点后端不匹配: 期望 {spec.backend}，收到 {backend!r}"
            )
        if info.get("model_available") is False:
            missing = info.get("missing")
            raise ModelMissing(f"节点模型不可用: {missing or '未知缺失'}")

    # ---------- 回收线程 ----------

    def _wake_condition(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _reaper_loop(self) -> None:
        while True:
            now = time.monotonic()
            scan_interval = (
                min(self._idle_ttl_s, 60.0) if self._idle_ttl_s > 0 else 60.0
            ) / 2.0
            wait_for = max(0.05, scan_interval)
            external_to_close: list[Any] = []
            with self._cond:
                if self._closed and not self._instances and not self._starting:
                    return
                for entry in list(self._instances.values()):
                    if entry.state is InstanceState.DRAINING:
                        deadline = entry.stop_deadline
                        if deadline is not None:
                            if now >= deadline:
                                entry.force_requested = True
                                self._trigger_stop_locked(entry, force=True)
                            else:
                                wait_for = min(wait_for, max(0.0, deadline - now))
                        continue
                    if entry.state not in (InstanceState.READY, InstanceState.IDLE):
                        continue
                    ttl = (
                        entry.spec.idle_ttl_s
                        if entry.spec.idle_ttl_s is not None
                        else self._idle_ttl_s
                    )
                    if ttl <= 0:
                        continue
                    last_used = entry.last_used_at or entry.started_at or now
                    remaining = last_used + ttl - now
                    if remaining <= 0:
                        if entry.managed:
                            self._trigger_stop_locked(entry, force=False)
                        else:
                            self._instances.pop(entry.instance_id, None)
                            entry.state = InstanceState.EXITED
                            external_to_close.append(entry.worker)
                    else:
                        wait_for = min(wait_for, remaining)
                if not external_to_close:
                    self._cond.wait(timeout=wait_for)
            for worker in external_to_close:
                self._close_worker_quietly(worker)

    def _unregister_atexit(self) -> None:
        try:
            atexit.unregister(self.close)
        except Exception:
            logger.debug("注销 atexit 失败", exc_info=True)
