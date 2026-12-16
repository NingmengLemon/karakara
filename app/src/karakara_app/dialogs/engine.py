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

from karakara_core.backends import ALIGNER_BACKENDS, SEPARATOR_BACKENDS
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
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

#: 实例表列索引。
_COL_ID = 6
_DEVICE_OPTIONS: tuple[tuple[str, str | None], ...] = (
    ("engine.device_auto", None),
    ("cuda", "cuda"),
    ("cpu", "cpu"),
)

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
    separator_warmed = Signal(str, str, str)
    aligner_warmed = Signal(str)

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
        self._models_by_backend: dict[str, tuple[list[str], str | None]] = {}
        self.last_error: str | None = None
        self._active_task: _EngineRequestThread | None = None
        self._busy = False
        self._closing = False
        self.setWindowTitle(tr("engine.title"))
        self.setMinimumWidth(760)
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

        self.table = QTableWidget(0, 7, self)
        self.table.setHorizontalHeaderLabels(
            [
                tr("engine.column_capability"),
                tr("engine.column_backend"),
                tr("engine.column_model"),
                tr("engine.column_device"),
                tr("engine.column_state"),
                tr("engine.column_managed"),
                tr("engine.column_id"),
            ]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        launch_group = QGroupBox(tr("engine.launch_workers"), self)
        launch_layout = QVBoxLayout(launch_group)

        sep_row = QHBoxLayout()
        sep_row.addWidget(QLabel(tr("engine.separator_backend")))
        self.separator_backend_combo = QComboBox(self)
        for name, backend in SEPARATOR_BACKENDS.items():
            self.separator_backend_combo.addItem(name)
            self.separator_backend_combo.setItemData(
                self.separator_backend_combo.count() - 1,
                backend.description,
                Qt.ItemDataRole.ToolTipRole,
            )
        self.separator_backend_combo.setCurrentText(self.settings.separator_backend)
        self.separator_backend_combo.currentTextChanged.connect(
            self._on_separator_backend_changed
        )
        sep_row.addWidget(self.separator_backend_combo)

        sep_row.addWidget(QLabel(tr("engine.column_model")))
        self.separator_model_combo = QComboBox(self)
        self.separator_model_combo.setEditable(True)
        self.separator_model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.separator_model_combo.setMinimumWidth(200)
        line_edit = self.separator_model_combo.lineEdit()
        if line_edit is not None:
            line_edit.setPlaceholderText(tr("engine.model_hint"))
        self.separator_model_combo.setCurrentText(self.settings.separator_model)
        sep_row.addWidget(self.separator_model_combo, 1)

        sep_row.addWidget(QLabel(tr("engine.column_device")))
        self.separator_device_combo = QComboBox(self)
        for label_or_key, value in _DEVICE_OPTIONS:
            label = tr(label_or_key) if value is None else label_or_key
            self.separator_device_combo.addItem(label, value)
        if self.settings.separator_device:
            dev_idx = self.separator_device_combo.findData(
                self.settings.separator_device
            )
            if dev_idx < 0:
                self.separator_device_combo.addItem(
                    self.settings.separator_device, self.settings.separator_device
                )
                dev_idx = self.separator_device_combo.count() - 1
            self.separator_device_combo.setCurrentIndex(dev_idx)
        sep_row.addWidget(self.separator_device_combo)

        self.warm_separator_button = QPushButton(tr("engine.warm_separator"))
        self.warm_separator_button.clicked.connect(self.warm_separator)
        sep_row.addWidget(self.warm_separator_button)
        launch_layout.addLayout(sep_row)

        align_row = QHBoxLayout()
        align_row.addWidget(QLabel(tr("engine.aligner_backend")))
        self.aligner_backend_combo = QComboBox(self)
        for name, backend in ALIGNER_BACKENDS.items():
            self.aligner_backend_combo.addItem(name)
            self.aligner_backend_combo.setItemData(
                self.aligner_backend_combo.count() - 1,
                backend.description,
                Qt.ItemDataRole.ToolTipRole,
            )
        self.aligner_backend_combo.setCurrentText(self.settings.aligner_backend)
        align_row.addWidget(self.aligner_backend_combo)
        align_row.addStretch(1)
        self.warm_aligner_button = QPushButton(tr("engine.warm_aligner"))
        self.warm_aligner_button.clicked.connect(self.warm_aligner)
        align_row.addWidget(self.warm_aligner_button)
        launch_layout.addLayout(align_row)
        layout.addWidget(launch_group)

        actions = QHBoxLayout()
        self.stop_graceful_button = QPushButton(tr("engine.stop_graceful"))
        self.stop_graceful_button.clicked.connect(
            lambda: self.stop_selected("graceful")
        )
        self.stop_force_button = QPushButton(tr("engine.stop_force"))
        self.stop_force_button.clicked.connect(lambda: self.stop_selected("force"))
        actions.addWidget(self.stop_graceful_button)
        actions.addWidget(self.stop_force_button)
        actions.addStretch(1)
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
        for widget in (
            self.separator_backend_combo,
            self.separator_model_combo,
            self.separator_device_combo,
            self.aligner_backend_combo,
            self.warm_separator_button,
            self.warm_aligner_button,
            self.stop_graceful_button,
            self.stop_force_button,
        ):
            widget.setEnabled(has_instances)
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
        self._busy = False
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
            models_by_backend: dict[str, tuple[list[str], str | None]] = {}
            if "models" in caps:
                for backend_name in SEPARATOR_BACKENDS:
                    with suppress(Exception):
                        model_payload = client.models("separator", backend_name)
                        raw_models = model_payload.get("models")
                        names = (
                            [str(name) for name in raw_models]
                            if isinstance(raw_models, list)
                            else []
                        )
                        raw_default = model_payload.get("default_model")
                        default_name = (
                            str(raw_default)
                            if isinstance(raw_default, str) and raw_default
                            else None
                        )
                        models_by_backend[backend_name] = (names, default_name)
            return {
                "health": health,
                "manifest": manifest,
                "capabilities": caps,
                "instances": items,
                "models_by_backend": models_by_backend,
            }

        def _on_success(payload: dict[str, Any]) -> None:
            health = payload["health"]
            manifest = payload["manifest"]
            self.capabilities = payload["capabilities"]
            self.instances = payload["instances"]
            self._models_by_backend = payload["models_by_backend"]
            self.last_error = None
            self._apply_capabilities()
            self._populate()
            self._populate_separator_models(preserve_current=True)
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
            self._models_by_backend = {}
            self._apply_capabilities()
            self.table.setRowCount(0)
            self._set_status(tr("engine.unavailable", error=self.last_error))

        self._start_task(_work, on_success=_on_success, on_error=_on_error)

    def _on_separator_backend_changed(self, _backend: str) -> None:
        self._populate_separator_models(preserve_current=False)

    def _populate_separator_models(self, *, preserve_current: bool) -> None:
        backend = self.separator_backend_combo.currentText()
        models, default_model = self._models_by_backend.get(backend, ([], None))
        current = self.separator_model_combo.currentText().strip()
        self.separator_model_combo.blockSignals(True)
        try:
            self.separator_model_combo.clear()
            self.separator_model_combo.addItems(models)
            line_edit = self.separator_model_combo.lineEdit()
            if line_edit is not None:
                line_edit.setPlaceholderText(default_model or tr("engine.model_hint"))
            if preserve_current and current:
                idx = self.separator_model_combo.findText(current)
                if idx >= 0:
                    self.separator_model_combo.setCurrentIndex(idx)
                else:
                    self.separator_model_combo.setCurrentIndex(-1)
                    self.separator_model_combo.setEditText(current)
            elif default_model and default_model in models:
                self.separator_model_combo.setCurrentText(default_model)
            else:
                self.separator_model_combo.setCurrentIndex(-1)
                self.separator_model_combo.setEditText("")
        finally:
            self.separator_model_combo.blockSignals(False)

    def _populate(self) -> None:
        self.table.setRowCount(len(self.instances))
        for row, item in enumerate(self.instances):
            values = (
                str(item.get("capability", "")),
                str(item.get("backend", "")),
                str(item.get("model") or ""),
                str(item.get("device") or ""),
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
        item = self.table.item(row, _COL_ID)
        return None if item is None else item.text()

    def warm_separator(self) -> None:
        backend = (
            self.separator_backend_combo.currentText()
            or self.settings.separator_backend
        )
        model = self.separator_model_combo.currentText().strip() or None
        raw_device = self.separator_device_combo.currentData()
        device = str(raw_device) if raw_device else None
        self._warm(
            "separator",
            backend,
            model,
            device=device,
            on_warmed=lambda: self.separator_warmed.emit(
                backend, model or "", device or ""
            ),
        )

    def warm_aligner(self) -> None:
        backend = (
            self.aligner_backend_combo.currentText() or self.settings.aligner_backend
        )
        self._warm(
            "aligner",
            backend,
            None,
            on_warmed=lambda: self.aligner_warmed.emit(backend),
        )

    def _warm(
        self,
        capability: str,
        backend: str,
        model: str | None,
        *,
        device: str | None = None,
        on_warmed: Callable[[], None] | None = None,
    ) -> None:
        def _work(client: EngineClient) -> dict[str, Any]:
            return client.warm_instance(
                capability,
                backend,
                model=model,
                device=device,
                wait_ready=True,
                timeout_s=60.0,
            )

        def _on_success(_result: Any) -> None:
            if on_warmed is not None:
                on_warmed()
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
