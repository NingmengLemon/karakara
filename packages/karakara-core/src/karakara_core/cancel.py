"""协作式取消。

core 只做**查询**：调用方（CLI、engine 的 job runner、app）持有 token，core 在阶段
边界与逐行循环里问一次 ``is_cancelled()``，命中就抛 :class:`karakara_core.errors.Cancelled`。
core 不负责杀线程/进程，那是适配器的职责（尤其是卡在模型推理里的分离 worker）。

``CancelToken`` 是协议而不是具体类：engine 可以用自己的 job 状态、asyncio Event 或
别的同步机制来实现 ``is_cancelled``/``wait``。:class:`Cancellation` 是最小实现，够
CLI 与测试用。
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Event, RLock
from typing import Protocol, runtime_checkable


@runtime_checkable
class CancelToken(Protocol):
    """取消协议：可查询、可等待。"""

    def is_cancelled(self) -> bool:
        """是否已经请求取消。"""
        ...

    def wait(self, timeout: float | None = None) -> bool:
        """阻塞等待取消，返回是否已取消；``timeout`` 为 ``None`` 时一直等。"""
        ...


class Cancellation:
    """基于 :class:`threading.Event` 的最小取消实现。

    ``subscribe``/``unsubscribe`` 让池在等待租约时能被立即唤醒，而不是轮询
    Event；回调只应做非阻塞的通知。
    """

    def __init__(self) -> None:
        self._event = Event()
        self._lock = RLock()
        self._subscribers: list[Callable[[], None]] = []

    def cancel(self) -> None:
        """请求取消（可重复调用）；订阅者只触发一次。"""
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks = list(self._subscribers)
            self._subscribers.clear()
        for callback in callbacks:
            callback()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def subscribe(self, callback: Callable[[], None]) -> None:
        """订阅取消；已经取消时立刻回调一次。"""
        with self._lock:
            if self._event.is_set():
                already_cancelled = True
            else:
                already_cancelled = False
                if callback not in self._subscribers:
                    self._subscribers.append(callback)
        if already_cancelled:
            callback()

    def unsubscribe(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)
