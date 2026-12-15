"""engine 实例管理对话框：探测、预热、查看与停止本地受管实例。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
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

from karakara_app.align_dialog import AlignSettings
from karakara_app.engine_client import DEFAULT_ENGINE_URL, EngineClient
from karakara_app.i18n import tr


class EngineDialog(QDialog):
    """读取 manifest 特性位后决定可用操作；engine 不可用时只报告状态。"""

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

    def _client(self) -> EngineClient:
        return EngineClient(self.url.text().strip() or DEFAULT_ENGINE_URL)

    def _set_status(self, text: str) -> None:
        self.status.setText(text)

    def _apply_capabilities(self) -> None:
        has_instances = "instances" in self.capabilities
        has_shutdown = "shutdown" in self.capabilities
        for button in (
            self.warm_separator_button,
            self.warm_aligner_button,
            self.stop_graceful_button,
            self.stop_force_button,
        ):
            button.setEnabled(has_instances)
        self.shutdown_button.setEnabled(has_shutdown)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        client = self._client()
        try:
            health = client.health()
            manifest = client.manifest()
            capabilities = manifest.get("capabilities")
            self.capabilities = (
                {str(item) for item in capabilities}
                if isinstance(capabilities, list)
                else set()
            )
            self.last_error = None
            if "instances" in self.capabilities:
                items = client.instances()
                self.instances = [item for item in items if isinstance(item, dict)]
            else:
                self.instances = []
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
        except Exception as exc:  # noqa: BLE001 - UI 只显示错误
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.capabilities = set()
            self.instances = []
            self._apply_capabilities()
            self.table.setRowCount(0)
            self._set_status(tr("engine.unavailable", error=self.last_error))
        finally:
            client.close()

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
        client = self._client()
        try:
            self._set_status(tr("engine.warming", capability=capability))
            client.warm_instance(
                capability,
                backend,
                model=model,
                wait_ready=True,
                timeout_s=60.0,
            )
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._set_status(tr("engine.error", error=self.last_error))
            return
        finally:
            client.close()
        self.refresh()

    def stop_selected(self, mode: str) -> None:
        instance_id = self._selected_id()
        if instance_id is None:
            self._set_status(tr("engine.no_selection"))
            return
        client = self._client()
        try:
            client.stop_instance(instance_id, mode=mode)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._set_status(tr("engine.error", error=self.last_error))
            return
        finally:
            client.close()
        self.refresh()

    def shutdown_engine(self) -> None:
        client = self._client()
        try:
            client.shutdown()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._set_status(tr("engine.error", error=self.last_error))
            return
        finally:
            client.close()
        self._set_status(tr("engine.shutdown_sent"))
