"""参考 stem 分离设置。"""

from __future__ import annotations

from dataclasses import dataclass

from karakara_core.backends import DEFAULT_SEPARATOR_BACKEND, SEPARATOR_BACKENDS
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from karakara_app.i18n import tr


@dataclass(frozen=True)
class SeparateSettings:
    backend: str = DEFAULT_SEPARATOR_BACKEND
    model: str = ""
    engine_url: str = ""

    def resolved_engine_url(self) -> str:
        return self.engine_url.strip() or "http://127.0.0.1:8790"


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
            self.backend.setItemData(self.backend.count() - 1, backend.description, 3)
        self.backend.setCurrentText(initial.backend)
        form.addRow(tr("separate.backend"), self.backend)

        self.model = QLineEdit(initial.model)
        self.model.setPlaceholderText("UVR_Demucs_Model_1")
        form.addRow(tr("separate.model"), self.model)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def settings(self) -> SeparateSettings:
        return SeparateSettings(
            backend=self.backend.currentText(),
            model=self.model.text().strip(),
        )
