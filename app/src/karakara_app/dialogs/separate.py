"""参考 stem 分离选项对话框。"""

from __future__ import annotations

from collections.abc import Callable

from karakara_core.backends import SEPARATOR_BACKENDS, scan_local_models
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QVBoxLayout,
    QWidget,
)

from karakara_app.engine.settings import SeparateSettings
from karakara_app.i18n import tr

ModelsProvider = Callable[[str], tuple[list[str], str | None]]


def _default_models_provider(backend: str) -> tuple[list[str], str | None]:
    _, models, default_model = scan_local_models("separator", backend)
    return models, default_model


class SeparateDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        settings: SeparateSettings | None = None,
        *,
        models_provider: ModelsProvider | None = None,
    ) -> None:
        super().__init__(parent)
        initial = settings or SeparateSettings()
        self._models_provider = models_provider or _default_models_provider
        self.setWindowTitle(tr("separate.title"))
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.backend = QComboBox()
        for name, backend in SEPARATOR_BACKENDS.items():
            self.backend.addItem(name)
            self.backend.setItemData(
                self.backend.count() - 1,
                backend.description,
                Qt.ItemDataRole.ToolTipRole,
            )
        self.backend.setCurrentText(initial.backend)
        form.addRow(tr("separate.backend"), self.backend)

        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        form.addRow(tr("separate.model"), self.model)

        self._populate_models(self.backend.currentText(), initial_model=initial.model)
        self.backend.currentTextChanged.connect(
            lambda backend: self._populate_models(backend, initial_model=None)
        )

        self.device = QComboBox()
        self.device.addItem(tr("engine.device_auto"), "")
        self.device.addItem("cuda", "cuda")
        self.device.addItem("cpu", "cpu")
        device_idx = self.device.findData(initial.device)
        if device_idx < 0 and initial.device:
            self.device.addItem(initial.device, initial.device)
            device_idx = self.device.count() - 1
        self.device.setCurrentIndex(max(0, device_idx))
        form.addRow(tr("engine.column_device"), self.device)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _populate_models(self, backend: str, *, initial_model: str | None) -> None:
        try:
            models, default_model = self._models_provider(backend)
        except Exception:  # noqa: BLE001 - 扫描异常不阻塞打开分离对话框
            models, default_model = [], None
        self.model.blockSignals(True)
        try:
            self.model.clear()
            self.model.addItems(models)
            line_edit = self.model.lineEdit()
            if line_edit is not None:
                line_edit.setPlaceholderText(default_model or tr("engine.model_hint"))
            if initial_model:
                idx = self.model.findText(initial_model)
                if idx >= 0:
                    self.model.setCurrentIndex(idx)
                else:
                    self.model.setCurrentIndex(-1)
                    self.model.setEditText(initial_model)
            elif default_model and default_model in models:
                self.model.setCurrentText(default_model)
            else:
                self.model.setCurrentIndex(-1)
                self.model.setEditText("")
        finally:
            self.model.blockSignals(False)

    def settings(self) -> SeparateSettings:
        raw_device = self.device.currentData()
        return SeparateSettings(
            backend=self.backend.currentText(),
            model=self.model.currentText().strip(),
            device=str(raw_device) if raw_device else "",
        )
