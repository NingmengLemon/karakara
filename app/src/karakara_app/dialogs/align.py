"""对齐选项对话框。"""

from __future__ import annotations

from karakara_core.backends import ALIGNER_BACKENDS
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from karakara_app.engine.settings import (
    ALIGN_LANGUAGES,
    BYWORD_POLICIES,
    AlignSettings,
)
from karakara_app.i18n import tr


class AlignDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        settings: AlignSettings | None = None,
    ) -> None:
        super().__init__(parent)
        initial = settings or AlignSettings()
        self._initial_separator_backend = initial.separator_backend
        self._initial_separator_model = initial.separator_model
        self._initial_separator_device = initial.separator_device
        self.setWindowTitle(tr("align.title"))
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.engine_url = QLineEdit(initial.engine_url)
        self.engine_url.setPlaceholderText(tr("align.engine_url_hint"))
        form.addRow(tr("align.engine_url"), self.engine_url)

        self.aligner_backend = QComboBox()
        for name, backend in ALIGNER_BACKENDS.items():
            self.aligner_backend.addItem(name)
            self.aligner_backend.setItemData(
                self.aligner_backend.count() - 1, backend.description, 3
            )
        self.aligner_backend.setCurrentText(initial.aligner_backend)
        form.addRow(tr("align.aligner_backend"), self.aligner_backend)

        self.language = QComboBox()
        self.language.addItems(ALIGN_LANGUAGES)
        self.language.setCurrentText(initial.aligner_language)
        form.addRow(tr("align.language"), self.language)

        self.offset = QDoubleSpinBox()
        self.offset.setRange(-30_000, 30_000)
        self.offset.setDecimals(0)
        self.offset.setSuffix(" ms")
        self.offset.setValue(initial.offset_ms)
        form.addRow(tr("align.manual_offset"), self.offset)

        self.min_activity = QDoubleSpinBox()
        self.min_activity.setRange(0.0, 1.0)
        self.min_activity.setDecimals(3)
        self.min_activity.setSingleStep(0.01)
        self.min_activity.setValue(initial.min_vocal_activity)
        form.addRow(tr("align.min_activity"), self.min_activity)

        self.policy = QComboBox()
        self.policy.addItems(BYWORD_POLICIES)
        self.policy.setCurrentText(initial.existing_byword_policy)
        form.addRow(tr("align.existing_byword"), self.policy)

        self.trim = QCheckBox(tr("align.trim_tail"))
        self.trim.setChecked(initial.trim_line_tail)
        form.addRow("", self.trim)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def settings(self) -> AlignSettings:
        return AlignSettings(
            engine_url=self.engine_url.text().strip(),
            aligner_backend=self.aligner_backend.currentText(),
            aligner_language=self.language.currentText(),
            separator_backend=self._initial_separator_backend,
            separator_model=self._initial_separator_model,
            separator_device=self._initial_separator_device,
            offset_ms=self.offset.value(),
            min_vocal_activity=self.min_activity.value(),
            existing_byword_policy=self.policy.currentText(),
            trim_line_tail=self.trim.isChecked(),
        )
