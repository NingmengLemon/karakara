"""参考 stem 分离选项对话框。"""

from __future__ import annotations

from karakara_core.backends import SEPARATOR_BACKENDS
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from karakara_app.engine.settings import SeparateSettings
from karakara_app.i18n import tr


class SeparateDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        settings: SeparateSettings | None = None,
    ) -> None:
        super().__init__(parent)
        initial = settings or SeparateSettings()
        self.setWindowTitle(tr("separate.title"))
        self.setMinimumWidth(380)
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

        self.model = QLineEdit(initial.model)
        self.model.setPlaceholderText("UVR_Demucs_Model_1")
        form.addRow(tr("separate.model"), self.model)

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

    def settings(self) -> SeparateSettings:
        raw_device = self.device.currentData()
        return SeparateSettings(
            backend=self.backend.currentText(),
            model=self.model.text().strip(),
            device=str(raw_device) if raw_device else "",
        )
