"""计算池：规格键、租约并发、等待/取消、停止与空闲回收。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from karakara_core.cancel import Cancellation
from karakara_core.compute import (
    ComputeError,
    EndpointSpec,
    InstanceState,
    Pool,
    StopMode,
)
from karakara_core.compute.errors import (
    AcquireCancelled,
    BusyTimeout,
    ModelMissing,
    NotManaged,
    PoolClosed,
    ProtocolMismatch,
)
from karakara_core.compute.registry import Registry


class FakeWorker:
    def __init__(self, spec: EndpointSpec) -> None:
        self.spec = spec
        self.info_calls = 0
        self.closed = False
        self.killed = False

    def info(self) -> dict[str, Any]:
        self.info_calls += 1
        return {
            "protocol": 1,
            "capability": self.spec.capability,
            "backend": self.spec.backend,
            "model_available": True,
        }

    def close(self) -> None:
        self.closed = True

    def force_stop(self) -> None:
        self.killed = True


class FakeRegistry(Registry):
    def __init__(
        self,
        worker_factory: Callable[[EndpointSpec], FakeWorker] | None = None,
        *,
        managed: Callable[[EndpointSpec], bool] | None = None,
    ) -> None:
        self.created: list[FakeWorker] = []
        self._factory = worker_factory or FakeWorker
        self._managed = managed or (lambda spec: spec.command is not None)

    def resolve(self, spec: EndpointSpec) -> EndpointSpec:
        return spec

    def build(self, spec: EndpointSpec) -> tuple[FakeWorker, bool]:
        worker = self._factory(spec)
        self.created.append(worker)
        return worker, self._managed(spec)


def separator_spec(**overrides: Any) -> EndpointSpec:
    base: dict[str, Any] = {
        "capability": "separator",
        "backend": "demucs",
        "command": ("fake-separator",),
    }
    base.update(overrides)
    return EndpointSpec(**base)


def aligner_spec(**overrides: Any) -> EndpointSpec:
    base: dict[str, Any] = {
        "capability": "aligner",
        "backend": "hfa",
        "url": "http://127.0.0.1:8788",
    }
    base.update(overrides)
    return EndpointSpec(**base)


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("条件在超时内没有成立")


# --------------------------------------------------------------------------
# 规格
# --------------------------------------------------------------------------


def test_spec_normalizes_and_key_excludes_timeouts() -> None:
    first = EndpointSpec(
        capability="separator",
        backend="demucs",
        model="",
        device="cpu",
        command=("uv", "run"),
        request_timeout_s=10.0,
        idle_ttl_s=5.0,
    )
    second = EndpointSpec(
        capability="separator",
        backend="demucs",
        model=None,
        device="cpu",
        command=("uv", "run"),
        request_timeout_s=99.0,
        idle_ttl_s=1.0,
    )

    assert first.model is None
    assert first.key() == second.key()


def test_spec_rejects_command_and_url_together() -> None:
    with pytest.raises(ValueError, match="不能同时给出"):
        EndpointSpec(
            capability="separator",
            backend="demucs",
            command=("x",),
            url="http://127.0.0.1:1",
        )


def test_spec_strips_url_trailing_slash() -> None:
    spec = aligner_spec(url="http://127.0.0.1:8788/")
    assert spec.url == "http://127.0.0.1:8788"


# --------------------------------------------------------------------------
# acquire / reuse / concurrency
# --------------------------------------------------------------------------


def test_acquire_reuses_same_instance_and_releases_to_idle() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        with pool.acquire(spec) as first:
            first_id = first.instance_id
            assert first.status().state is InstanceState.BUSY
            assert first.status().active_leases == 1
            assert pool.get(first_id).state is InstanceState.BUSY

        assert pool.get(first_id).state is InstanceState.IDLE
        with pool.acquire(spec) as second:
            assert second.instance_id == first_id
            assert second.capability is first.capability
        assert len(registry.created) == 1
    finally:
        pool.close()
    assert registry.created[0].closed


def test_warm_is_idempotent_and_acquire_reuses_it() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        first = pool.warm(spec)
        second = pool.warm(spec)
        assert first.instance_id == second.instance_id
        assert first.state is InstanceState.READY
        with pool.acquire(spec) as lease:
            assert lease.instance_id == first.instance_id
        assert len(registry.created) == 1
    finally:
        pool.close()


def test_busy_spec_times_out_without_spawning_a_second_instance() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        with pool.acquire(spec):
            with pytest.raises(BusyTimeout):
                with pool.acquire(spec, wait_s=0.05):
                    raise AssertionError("不应拿到第二个租约")
        assert len(registry.created) == 1
    finally:
        pool.close()


def test_waiter_gets_instance_when_current_lease_releases() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    result: list[str] = []

    def wait_for_lease() -> None:
        with pool.acquire(spec, wait_s=3.0) as lease:
            result.append(lease.instance_id)

    try:
        with pool.acquire(spec) as first:
            thread = threading.Thread(target=wait_for_lease)
            thread.start()
            time.sleep(0.05)
            assert result == []
            first_id = first.instance_id
        thread.join(timeout=3.0)
        assert not thread.is_alive()
        assert result == [first_id]
    finally:
        pool.close()


def test_waiting_acquire_can_be_cancelled_immediately() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    cancel = Cancellation()
    errors: list[BaseException] = []

    def wait_for_lease() -> None:
        try:
            with pool.acquire(spec, wait_s=5.0, cancel=cancel):
                pass
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        with pool.acquire(spec):
            thread = threading.Thread(target=wait_for_lease)
            thread.start()
            time.sleep(0.05)
            started = time.monotonic()
            cancel.cancel()
            thread.join(timeout=2.0)
            elapsed = time.monotonic() - started
        assert not thread.is_alive()
        assert errors and isinstance(errors[0], AcquireCancelled)
        assert elapsed < 1.0
    finally:
        pool.close()


def test_pre_cancelled_acquire_does_not_start_instance() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    cancel = Cancellation()
    cancel.cancel()
    try:
        with pytest.raises(AcquireCancelled):
            with pool.acquire(separator_spec(), cancel=cancel):
                pass
        assert registry.created == []
    finally:
        pool.close()


def test_cancel_while_holding_lease_force_stops_local_separator() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    cancel = Cancellation()
    try:
        with pool.acquire(separator_spec(), cancel=cancel) as lease:
            instance_id = lease.instance_id
            cancel.cancel()
            wait_until(lambda: pool.get(instance_id) is None)
            assert registry.created[0].killed or registry.created[0].closed
    finally:
        pool.close()


# --------------------------------------------------------------------------
# 启动校验
# --------------------------------------------------------------------------


def test_start_validates_protocol_capability_and_model() -> None:
    class BadInfoWorker(FakeWorker):
        def __init__(self, spec: EndpointSpec, info: dict[str, Any]) -> None:
            super().__init__(spec)
            self._info = info

        def info(self) -> dict[str, Any]:
            return self._info

    cases = [
        (
            {"protocol": 2, "capability": "separator", "backend": "demucs"},
            ProtocolMismatch,
        ),
        (
            {"protocol": 1, "capability": "aligner", "backend": "demucs"},
            ProtocolMismatch,
        ),
        (
            {"protocol": 1, "capability": "separator", "backend": "other"},
            ProtocolMismatch,
        ),
        (
            {
                "protocol": 1,
                "capability": "separator",
                "backend": "demucs",
                "model_available": False,
                "missing": ["model.onnx"],
            },
            ModelMissing,
        ),
    ]
    for info, expected in cases:
        registry = FakeRegistry(lambda spec, info=info: BadInfoWorker(spec, info))
        pool = Pool(registry=registry)
        try:
            with pytest.raises(expected):
                with pool.acquire(separator_spec()):
                    pass
            assert pool.list() == []
            assert registry.created[0].closed
        finally:
            pool.close()


# --------------------------------------------------------------------------
# stop / close / idle TTL / 外部节点
# --------------------------------------------------------------------------


def test_stop_idle_instance_gracefully_and_list_removes_it() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        status = pool.warm(spec)
        stopped = pool.stop(status.instance_id, StopMode.GRACEFUL)
        assert stopped.state is InstanceState.STOPPING
        wait_until(lambda: pool.get(status.instance_id) is None)
        assert registry.created[0].closed
        assert pool.list() == []
    finally:
        pool.close()


def test_stop_busy_instance_drains_then_stops() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        with pool.acquire(spec) as lease:
            drained = pool.stop(lease.instance_id, StopMode.GRACEFUL)
            assert drained.state is InstanceState.DRAINING
            assert registry.created[0].closed is False
        wait_until(lambda: pool.get(lease.instance_id) is None)
        assert registry.created[0].closed
    finally:
        pool.close()


def test_force_stop_busy_instance_kills_and_removes_it() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        with pool.acquire(spec) as lease:
            stopped = pool.stop(lease.instance_id, StopMode.FORCE)
            assert stopped.state is InstanceState.STOPPING
            wait_until(lambda: pool.get(lease.instance_id) is None)
            assert registry.created[0].killed
            # 泄漏租约仍可安全释放。
        assert pool.get(lease.instance_id) is None
    finally:
        pool.close()


def test_force_request_preempts_a_slow_graceful_close() -> None:
    release = threading.Event()
    forced = threading.Event()

    class SlowCloseWorker(FakeWorker):
        def close(self, grace_s: float | None = None) -> None:
            del grace_s
            release.wait(5.0)
            self.closed = True

        def force_stop(self) -> None:
            self.killed = True
            release.set()
            forced.set()

    registry = FakeRegistry(lambda spec: SlowCloseWorker(spec))
    pool = Pool(registry=registry, grace_s=1.0)
    spec = separator_spec()
    try:
        status = pool.warm(spec)
        pool.stop(status.instance_id, StopMode.GRACEFUL)
        worker = registry.created[0]
        wait_until(lambda: worker.closed is False)
        pool.stop(status.instance_id, StopMode.FORCE)
        assert forced.wait(2.0)
        wait_until(lambda: pool.get(status.instance_id) is None)
        assert worker.killed
    finally:
        pool.close()


def test_acquire_reprobes_and_rebuilds_unhealthy_instance() -> None:
    created: list[Any] = []

    class MutableWorker(FakeWorker):
        healthy = True

        def health(self) -> dict[str, Any]:
            return {"status": "ok" if self.healthy else "error"}

    def factory(spec: EndpointSpec) -> FakeWorker:
        worker = MutableWorker(spec)
        created.append(worker)
        return worker

    registry = FakeRegistry(factory)
    pool = Pool(registry=registry)
    try:
        with pool.acquire(separator_spec()) as lease:
            first_id = lease.instance_id
        created[0].healthy = False
        with pool.acquire(separator_spec()) as lease:
            assert lease.instance_id != first_id
        assert len(created) == 2
        assert created[0].closed is True
    finally:
        pool.close()


def test_registered_external_node_is_preferred_and_not_managed() -> None:
    registry = FakeRegistry(managed=lambda spec: False)
    pool = Pool(registry=registry)
    external_spec = EndpointSpec(
        capability="separator",
        backend="demucs",
        url="http://127.0.0.1:9100",
    )
    worker = FakeWorker(external_spec)
    try:
        status = pool.register_external(
            external_spec,
            worker,
            info={
                "protocol": 1,
                "capability": "separator",
                "backend": "demucs",
                "model_available": True,
            },
        )
        assert status.managed is False
        duplicate = FakeWorker(external_spec)
        again = pool.register_external(external_spec, duplicate)
        assert again.instance_id == status.instance_id
        assert duplicate.closed

        unspecified = EndpointSpec(capability="separator", backend="demucs")
        with pool.acquire(unspecified) as lease:
            assert lease.instance_id == status.instance_id
        assert registry.created == []
        with pytest.raises(NotManaged):
            pool.stop(status.instance_id, StopMode.GRACEFUL)
    finally:
        pool.close()
    assert worker.closed
    assert duplicate.closed


def test_external_node_is_removed_after_idle_ttl() -> None:
    registry = FakeRegistry(managed=lambda spec: False)
    pool = Pool(registry=registry, idle_ttl_s=0.1)
    spec = EndpointSpec(
        capability="aligner",
        backend="hfa",
        url="http://127.0.0.1:9199",
    )
    worker = FakeWorker(spec)
    try:
        status = pool.register_external(spec, worker)
        wait_until(lambda: pool.get(status.instance_id) is None)
    finally:
        pool.close()
    assert worker.closed


def test_external_node_is_not_managed_by_stop() -> None:
    registry = FakeRegistry(managed=lambda spec: False)
    pool = Pool(registry=registry)
    spec = aligner_spec()
    try:
        with pool.acquire(spec) as lease:
            instance_id = lease.instance_id
        with pytest.raises(NotManaged):
            pool.stop(instance_id, StopMode.GRACEFUL)
        # 外部节点不能被池的 stop 关闭；关闭池只清理本地句柄。
        assert registry.created[0].closed is False
    finally:
        pool.close()
    assert registry.created[0].closed is True


def test_close_is_idempotent_and_rejects_new_leases() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    pool.warm(spec)
    pool.close()
    pool.close()
    assert registry.created[0].closed
    with pytest.raises(PoolClosed):
        with pool.acquire(spec):
            pass


def test_close_timeout_forces_stuck_graceful_close() -> None:
    release = threading.Event()

    class StuckCloseWorker(FakeWorker):
        def close(self, grace_s: float | None = None) -> None:
            del grace_s
            release.wait(10.0)
            self.closed = True

        def force_stop(self) -> None:
            self.killed = True
            release.set()

    registry = FakeRegistry(lambda spec: StuckCloseWorker(spec))
    pool = Pool(registry=registry, grace_s=0.05)
    spec = separator_spec()
    pool.warm(spec)
    started = time.monotonic()
    try:
        pool.close()
    finally:
        release.set()
    assert time.monotonic() - started < 2.0
    assert registry.created[0].killed
    assert pool.list() == []


def test_idle_ttl_reclaims_managed_instance() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry, idle_ttl_s=0.1)
    spec = separator_spec()
    try:
        status = pool.warm(spec)
        wait_until(lambda: pool.get(status.instance_id) is None)
        assert registry.created[0].closed
    finally:
        pool.close()


def test_summary_counts_instances_busy_and_waiters() -> None:
    registry = FakeRegistry()
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        with pool.acquire(spec):
            summary = pool.summary()
            assert summary.instances == 1
            assert summary.busy == 1
            assert summary.waiting == 0
    finally:
        pool.close()


def test_compute_error_has_code() -> None:
    error = ModelMissing("模型缺失")
    assert isinstance(error, ComputeError)
    assert error.code == "model_missing"
    assert error.retryable is False


def test_registry_rejects_unknown_backend() -> None:
    from karakara_core.adapters import DefaultRegistry

    with pytest.raises(ComputeError):
        DefaultRegistry().resolve(
            EndpointSpec(capability="separator", backend="unknown-backend")
        )


def test_local_launch_spec_uses_explicit_command(tmp_path: Path) -> None:
    spec = separator_spec(model_dir=tmp_path)
    assert spec.model_dir == tmp_path


def test_cancelled_external_node_is_retired_and_not_reused() -> None:
    """外部节点取消是协作式的：取消后移出池，不假装远端立刻空闲。"""
    registry = FakeRegistry(managed=lambda _spec: False)
    pool = Pool(registry=registry)
    spec = aligner_spec()
    token = Cancellation()
    try:
        with pool.acquire(spec, cancel=token) as lease:
            first_id = lease.instance_id
            token.cancel()
        assert pool.get(first_id) is None
        assert registry.created[0].closed is True
        with pool.acquire(spec) as second:
            assert second.instance_id != first_id
    finally:
        pool.close()


def test_async_warm_returns_starting_with_real_id_and_supports_stop() -> None:
    """wait_ready=False 立即返回 STARTING + 真实 id，且可按 id 停止。"""
    gate = threading.Event()

    class SlowStartWorker(FakeWorker):
        def info(self) -> dict[str, Any]:
            gate.wait(timeout=5.0)
            return super().info()

    registry = FakeRegistry(SlowStartWorker)
    pool = Pool(registry=registry)
    spec = separator_spec()
    try:
        starting = pool.warm(spec, wait_ready=False)
        assert starting.instance_id
        assert starting.state is InstanceState.STARTING
        timed_out = pool.warm(spec, wait_ready=True, timeout_s=0.05)
        assert timed_out.instance_id == starting.instance_id
        assert timed_out.state is InstanceState.STARTING

        stopping = pool.stop(starting.instance_id, StopMode.FORCE)
        assert stopping.state is InstanceState.STOPPING
        gate.set()
        wait_until(lambda: pool.get(starting.instance_id) is None)
    finally:
        gate.set()
        pool.close()


def test_concurrent_warm_and_acquire_do_not_exceed_max_instances() -> None:
    """并发 warm + acquire 必须共享 STARTING 占位，不能突破 max_instances_per_spec=1。"""
    gate = threading.Event()
    entered = threading.Event()

    class SlowStartWorker(FakeWorker):
        def info(self) -> dict[str, Any]:
            entered.set()
            gate.wait(timeout=5.0)
            return super().info()

    registry = FakeRegistry(SlowStartWorker)
    pool = Pool(max_instances_per_spec=1, registry=registry)
    spec = separator_spec()
    acquired_ids: list[str] = []

    def _acquire() -> None:
        with pool.acquire(spec) as lease:
            acquired_ids.append(lease.instance_id)

    try:
        starting = pool.warm(spec, wait_ready=False)
        assert entered.wait(timeout=2.0)
        worker = threading.Thread(target=_acquire)
        worker.start()
        time.sleep(0.1)
        gate.set()
        worker.join(timeout=3.0)
        assert not worker.is_alive()
        assert len(registry.created) == 1
        assert acquired_ids == [starting.instance_id]
    finally:
        gate.set()
        pool.close()


def test_close_waits_for_starting_instance_cleanup() -> None:
    """STARTING 期间调用 close()，不会提前返回留下未清理的实例。"""
    gate = threading.Event()
    entered = threading.Event()

    class SlowStartWorker(FakeWorker):
        def info(self) -> dict[str, Any]:
            entered.set()
            gate.wait(timeout=5.0)
            return super().info()

    registry = FakeRegistry(SlowStartWorker)
    pool = Pool(registry=registry, grace_s=2.0)
    spec = separator_spec()
    pool.warm(spec, wait_ready=False)
    assert entered.wait(timeout=2.0)

    def _release() -> None:
        time.sleep(0.15)
        gate.set()

    threading.Thread(target=_release, daemon=True).start()
    pool.close(timeout_s=2.0)
    assert pool.list() == []
    assert registry.created[0].closed or registry.created[0].killed
