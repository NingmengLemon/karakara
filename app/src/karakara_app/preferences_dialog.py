"""首选项对话框。"""

from __future__ import annotations

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QKeySequenceEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from karakara_app.i18n import tr
from karakara_app.preferences import Preferences


class PreferencesDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        preferences: Preferences | None = None,
    ) -> None:
        super().__init__(parent)
        current = preferences or Preferences()
        self.setWindowTitle(tr("dialog.preferences"))
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.auto_page = _spin(10.0, 90.0, 1.0, " %")
        self.auto_page.setValue(current.auto_page_anchor * 100.0)
        form.addRow(tr("preferences.auto_page"), self.auto_page)

        self.nudge = _spin(1.0, 500.0, 1.0, " ms")
        self.nudge.setValue(current.nudge_step_ms)
        form.addRow(tr("preferences.nudge"), self.nudge)

        self.view_tail = _spin(0.0, 30.0, 0.5, " s")
        self.view_tail.setValue(current.view_tail_ms / 1000.0)
        form.addRow(tr("preferences.view_tail"), self.view_tail)

        self.min_span = _spin(20.0, 5_000.0, 10.0, " ms")
        self.min_span.setValue(current.min_span_ms)
        form.addRow(tr("preferences.min_span"), self.min_span)

        self.word_lod = _spin(5.0, 200.0, 1.0, " ms/px")
        self.word_lod.setValue(current.word_lod_ms_per_px)
        form.addRow(tr("preferences.word_lod"), self.word_lod)

        layout.addLayout(form)
        self.confirm_non_vocal = QCheckBox(tr("preferences.confirm_non_vocal"))
        self.confirm_non_vocal.setChecked(current.confirm_non_vocal_alignment)
        layout.addWidget(self.confirm_non_vocal)
        self.tap_key = QKeySequenceEdit(QKeySequence(current.tap_key))
        form.addRow(tr("preferences.tap_key"), self.tap_key)
        self.tap_back_key = QKeySequenceEdit(QKeySequence(current.tap_back_key))
        form.addRow(tr("preferences.tap_back_key"), self.tap_back_key)
        self.tap_fill_key = QKeySequenceEdit(QKeySequence(current.tap_fill_key))
        form.addRow(tr("preferences.tap_fill_key"), self.tap_fill_key)
        self.tap_exit_key = QKeySequenceEdit(QKeySequence(current.tap_exit_key))
        form.addRow(tr("preferences.tap_exit_key"), self.tap_exit_key)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self) -> None:
        sequences = [
            self.tap_key.keySequence(),
            self.tap_back_key.keySequence(),
            self.tap_fill_key.keySequence(),
            self.tap_exit_key.keySequence(),
        ]
        texts = [
            sequence.toString(QKeySequence.SequenceFormat.PortableText)
            for sequence in sequences
        ]
        if any(
            sequence.isEmpty() or not text
            for sequence, text in zip(sequences, texts, strict=True)
        ):
            QMessageBox.warning(
                self,
                tr("dialog.preferences"),
                tr("preferences.shortcuts_invalid"),
            )
            return
        if len(set(texts)) != len(texts):
            QMessageBox.warning(
                self,
                tr("dialog.preferences"),
                tr("preferences.shortcuts_duplicate"),
            )
            return
        super().accept()

    def preferences(self) -> Preferences:
        return Preferences(
            auto_page_anchor=self.auto_page.value() / 100.0,
            nudge_step_ms=self.nudge.value(),
            view_tail_ms=self.view_tail.value() * 1000.0,
            min_span_ms=self.min_span.value(),
            word_lod_ms_per_px=self.word_lod.value(),
            confirm_non_vocal_alignment=self.confirm_non_vocal.isChecked(),
            tap_key=self.tap_key.keySequence().toString(
                QKeySequence.SequenceFormat.PortableText
            ),
            tap_back_key=self.tap_back_key.keySequence().toString(
                QKeySequence.SequenceFormat.PortableText
            ),
            tap_fill_key=self.tap_fill_key.keySequence().toString(
                QKeySequence.SequenceFormat.PortableText
            ),
            tap_exit_key=self.tap_exit_key.keySequence().toString(
                QKeySequence.SequenceFormat.PortableText
            ),
        )


def _spin(
    minimum: float,
    maximum: float,
    step: float,
    suffix: str,
) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSingleStep(step)
    spin.setDecimals(0 if step >= 1.0 and suffix in (" ms", " %") else 1)
    spin.setSuffix(suffix)
    return spin
