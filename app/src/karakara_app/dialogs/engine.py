"""engine 实例管理对话框：探测、预热、查看与停止本地受管实例。

所有网络请求都在后台 ``QThread`` 中执行，通过信号回写 UI，不阻塞 Qt 主线程。
后台线程不以对话框为 ``parent``，并在 ``finished`` 信号后才释放，避免关闭对话框时
触发 Qt 的 ``Destroyed while thread is still running`` 崩溃。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from karakara_app.engine.client import DEFAULT_ENGINE_URL, EngineClient
from karakara_app.engine.settings import AlignSettings
from karakara_app.i18n import tr

#: 托管尚未退出的后台线程引用，防止对话框关闭后 Python GC 提前回收正在运行的 QThread。
_ACTIVE_THREADS: set[_EngineRequestThread] = set()


class _EngineRequestThread(QThread):
    """在后台线程执行一次 EngineClient 调用并把结果或错误发回主线程。"""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        url: str,
        work: Callable[[EngineClient], Any],
    ) -> None:
        super().__init__(None)
        self._url = url
        self._work = work
        self._client_lock = threading.Lock()
        self._client: EngineClient | None = None

    def cancel_client(self) -> None:
        """对话框关闭时尽力关闭底层连接，加速后台线程退出。"""
        with self._client_lock:
            client = self._client
        if client is not None:
            with suppress(Exception):
                client.close()

    def run(self) -> None:
        client = EngineClient(self._url)
        with self._client_lock:
            self._client = client
        try:
            result = self._work(client)
        except Exception as exc:  # noqa: BLE001 - 后台线程错误经信号展示在 UI
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.succeeded.emit(result)
        finally:
            with self._client_lock:
                self._client = None
            with suppress(Exception):
                client.close()


class EngineDialog(QDialog):
    """读取 manifest 特性位后决定可用操作；engine 不可用时只报告状态。"""

    engine_shutdown_sent = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        engine_url: str = "",
        settings: AlignSettings | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings or AlignSettings()
        self.capabilities: set[str] = set()
        self.instances: list[dict[str, object]] = []
        self.last_error: str | None = None
        self._active_task: _EngineRequestThread | None = None
        self._busy = False
        self._closing = False
        self.setWindowTitle(tr("engine.title"))
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        self.url = QLineEdit(engine_url or DEFAULT_ENGINE_URL)
        row.addWidget(QLabel(tr("engine.url")))
        row.addWidget(self.url, 1)
        self.refresh_button = QPushButton(tr("engine.refresh"))
        self.refresh_button.clicked.connect(self.refresh)
        row.addWidget(self.refresh_button)
        layout.addLayout(row)

        self.status = QLabel(tr("engine.not_probed"))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(
            [
                tr("engine.column_capability"),
                tr("engine.column_backend"),
                tr("engine.column_state"),
                tr("engine.column_managed"),
                tr("engine.column_id"),
            ]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        actions = QHBoxLayout()
        self.warm_separator_button = QPushButton(tr("engine.warm_separator"))
        self.warm_separator_button.clicked.connect(self.warm_separator)
        self.warm_aligner_button = QPushButton(tr("engine.warm_aligner"))
        self.warm_aligner_button.clicked.connect(self.warm_aligner)
        self.stop_graceful_button = QPushButton(tr("engine.stop_graceful"))
        self.stop_graceful_button.clicked.connect(
            lambda: self.stop_selected("graceful")
        )
        self.stop_force_button = QPushButton(tr("engine.stop_force"))
        self.stop_force_button.clicked.connect(lambda: self.stop_selected("force"))
        for button in (
            self.warm_separator_button,
            self.warm_aligner_button,
            self.stop_graceful_button,
            self.stop_force_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)

        bottom = QHBoxLayout()
        self.shutdown_button = QPushButton(tr("engine.shutdown"))
        self.shutdown_button.clicked.connect(self.shutdown_engine)
        bottom.addWidget(self.shutdown_button)
        bottom.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)
        self._apply_capabilities()

    def _base_url(self) -> str:
        return self.url.text().strip() or DEFAULT_ENGINE_URL

    def _set_status(self, text: str) -> None:
        self.status.setText(text)

    def _apply_capabilities(self) -> None:
        enabled = not self._busy and not self._closing
        has_instances = enabled and "instances" in self.capabilities
        has_shutdown = enabled and "shutdown" in self.capabilities
        self.refresh_button.setEnabled(enabled)
        for button in (
            self.warm_separator_button,
            self.warm_aligner_button,
            self.stop_graceful_button,
            self.stop_force_button,
        ):
            button.setEnabled(has_instances)
        self.shutdown_button.setEnabled(has_shutdown)

    def _start_task(
        self,
        work: Callable[[EngineClient], Any],
        *,
        on_success: Callable[[Any], None],
        on_error: Callable[[str], None],
    ) -> bool:
        if self._closing:
            return False
        if self._active_task is not None and self._active_task.isRunning():
            return False
        self._busy = True
        self._apply_capabilities()
        task = _EngineRequestThread(self._base_url(), work)
        self._active_task = task
        _ACTIVE_THREADS.add(task)

        def _cleanup() -> None:
            _ACTIVE_THREADS.discard(task)
            task.deleteLater()

        def _finish() -> None:
            if self._active_task is task:
                self._active_task = None
                self._busy = False
                if not self._closing:
                    self._apply_capabilities()

        def _handle_success(result: Any) -> None:
            _finish()
            if self._closing:
                return
            on_success(result)

        def _handle_error(error: str) -> None:
            _finish()
            if self._closing:
                return
            on_error(error)

        task.finished.connect(_cleanup)
        task.succeeded.connect(_handle_success)
        task.failed.connect(_handle_error)
        task.start()
        return True

    def _begin_close(self) -> None:
        self._closing = True
        task = self._active_task
        self._active_task = None
        if task is not None and task.isRunning():
            task.cancel_client()

    def wait_for_idle(self, timeout_ms: int = 5000) -> bool:
        """等待当前后台请求及后续刷新结束（主要用于测试）。"""
        deadline = time.monotonic() + timeout_ms / 1000.0
        app = QApplication.instance()
        while time.monotonic() < deadline:
            if app is not None:
                app.processEvents()
            task = self._active_task
            if task is None or not task.isRunning():
                if app is not None:
                    app.processEvents()
                if self._active_task is None:
                    return True
            time.sleep(0.01)
        return self._active_task is None

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._closing = False
        self.refresh()

    def done(self, result: int) -> None:
        self._begin_close()
        super().done(result)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._begin_close()
        super().closeEvent(event)

    def refresh(self) -> None:
        def _work(client: EngineClient) -> dict[str, Any]:
            health = client.health()
            manifest = client.manifest()
            raw_caps = manifest.get("capabilities")
            caps = (
                {str(item) for item in raw_caps}
                if isinstance(raw_caps, list)
                else set()
            )
            items = (
                [item for item in client.instances() if isinstance(item, dict)]
                if "instances" in caps
                else []
            )
            return {
                "health": health,
                "manifest": manifest,
                "capabilities": caps,
                "instances": items,
            }

        def _on_success(payload: dict[str, Any]) -> None:
            health = payload["health"]
            manifest = payload["manifest"]
            self.capabilities = payload["capabilities"]
            self.instances = payload["instances"]
            self.last_error = None
            self._apply_capabilities()
            self._populate()
            pool = health.get("pool") if isinstance(health, dict) else None
            self._set_status(
                tr(
                    "engine.connected",
                    version=str(manifest.get("version", "")),
                    instances=(
                        int(pool.get("instances", 0)) if isinstance(pool, dict) else 0
                    ),
                )
            )

        def _on_error(error: str) -> None:
            self.last_error = error
            self.capabilities = set()
            self.instances = []
            self._apply_capabilities()
            self.table.setRowCount(0)
            self._set_status(tr("engine.unavailable", error=self.last_error))

        self._start_task(_work, on_success=_on_success, on_error=_on_error)

    def _populate(self) -> None:
        self.table.setRowCount(len(self.instances))
        for row, item in enumerate(self.instances):
            values = (
                str(item.get("capability", "")),
                str(item.get("backend", "")),
                str(item.get("state", "")),
                str(item.get("managed", "")),
                str(item.get("instance_id", "")),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, column, cell)

    def _selected_id(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 4)
        return None if item is None else item.text()

    def warm_separator(self) -> None:
        self._warm(
            "separator",
            self.settings.separator_backend,
            self.settings.separator_model or None,
        )

    def warm_aligner(self) -> None:
        self._warm("aligner", self.settings.aligner_backend, None)

    def _warm(self, capability: str, backend: str, model: str | None) -> None:
        def _work(client: EngineClient) -> dict[str, Any]:
            return client.warm_instance(
                capability,
                backend,
                model=model,
                wait_ready=True,
                timeout_s=60.0,
            )

        def _on_success(_result: Any) -> None:
            self.refresh()

        def _on_error(error: str) -> None:
            self.last_error = error
            self._set_status(tr("engine.error", error=self.last_error))

        if self._start_task(_work, on_success=_on_success, on_error=_on_error):
            self._set_status(tr("engine.warming", capability=capability))

    def stop_selected(self, mode: str) -> None:
        instance_id = self._selected_id()
        if instance_id is None:
            self._set_status(tr("engine.no_selection"))
            return

        def _work(client: EngineClient) -> dict[str, Any]:
            return client.stop_instance(instance_id, mode=mode)

        def _on_success(_result: Any) -> None:
            self.refresh()

        def _on_error(error: str) -> None:
            self.last_error = error
            self._set_status(tr("engine.error", error=self.last_error))

        self._start_task(_work, on_success=_on_success, on_error=_on_error)

    def shutdown_engine(self) -> None:
        def _work(client: EngineClient) -> dict[str, Any]:
            return client.shutdown()

        def _on_success(_result: Any) -> None:
            self._set_status(tr("engine.shutdown_sent"))
            self.engine_shutdown_sent.emit()

        def _on_error(error: str) -> None:
            self.last_error = error
            self._set_status(tr("engine.error", error=self.last_error))

        self._start_task(_work, on_success=_on_success, on_error=_on_error)
