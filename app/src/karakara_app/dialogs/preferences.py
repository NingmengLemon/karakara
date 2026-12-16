"""首选项对话框。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from karakara_app.i18n import tr
from karakara_app.preferences import Preferences, clean_path


class PreferencesDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        preferences: Preferences | None = None,
    ) -> None:
        super().__init__(parent)
        current = preferences or Preferences()
        self._current = current
        self.setWindowTitle(tr("dialog.preferences"))
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)

        tabs = QTabWidget(self)
        editing_tab = QWidget(self)
        editing_layout = QVBoxLayout(editing_tab)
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

        self.snap_threshold = _spin(2.0, 30.0, 1.0, " px")
        self.snap_threshold.setValue(current.snap_threshold_px)
        form.addRow(tr("preferences.snap_threshold"), self.snap_threshold)

        self.tap_key = QKeySequenceEdit(QKeySequence(current.tap_key))
        form.addRow(tr("preferences.tap_key"), self.tap_key)
        self.tap_back_key = QKeySequenceEdit(QKeySequence(current.tap_back_key))
        form.addRow(tr("preferences.tap_back_key"), self.tap_back_key)
        self.tap_fill_key = QKeySequenceEdit(QKeySequence(current.tap_fill_key))
        form.addRow(tr("preferences.tap_fill_key"), self.tap_fill_key)
        self.tap_exit_key = QKeySequenceEdit(QKeySequence(current.tap_exit_key))
        form.addRow(tr("preferences.tap_exit_key"), self.tap_exit_key)

        editing_layout.addLayout(form)
        self.confirm_non_vocal = QCheckBox(tr("preferences.confirm_non_vocal"))
        self.confirm_non_vocal.setChecked(current.confirm_non_vocal_alignment)
        editing_layout.addWidget(self.confirm_non_vocal)
        editing_layout.addStretch(1)
        tabs.addTab(editing_tab, tr("preferences.tab_editing"))

        paths_tab = QWidget(self)
        paths_form = QFormLayout(paths_tab)
        self.engine_executable = self._add_path_row(
            paths_form,
            tr("preferences.engine_executable"),
            current.engine_executable,
            directory=False,
        )
        self.demucs_executable = self._add_path_row(
            paths_form,
            tr("preferences.demucs_executable"),
            current.demucs_executable,
            directory=False,
        )
        self.audio_separator_executable = self._add_path_row(
            paths_form,
            tr("preferences.audio_separator_executable"),
            current.audio_separator_executable,
            directory=False,
        )
        self.aligner_executable = self._add_path_row(
            paths_form,
            tr("preferences.aligner_executable"),
            current.aligner_executable,
            directory=False,
        )
        self.demucs_model_dir = self._add_path_row(
            paths_form,
            tr("preferences.demucs_model_dir"),
            current.demucs_model_dir,
            directory=True,
        )
        self.audio_separator_model_dir = self._add_path_row(
            paths_form,
            tr("preferences.audio_separator_model_dir"),
            current.audio_separator_model_dir,
            directory=True,
        )
        self.aligner_model_dir = self._add_path_row(
            paths_form,
            tr("preferences.aligner_model_dir"),
            current.aligner_model_dir,
            directory=True,
        )
        tabs.addTab(paths_tab, tr("preferences.tab_engine_models"))
        layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _add_path_row(
        self,
        form: QFormLayout,
        label: str,
        value: str,
        *,
        directory: bool,
    ) -> QLineEdit:
        row = QHBoxLayout()
        edit = QLineEdit(value, self)
        edit.setPlaceholderText(tr("preferences.path_default_hint"))
        browse = QPushButton(tr("preferences.browse"), self)

        def _pick() -> None:
            start = edit.text().strip() or str(Path.cwd())
            if directory:
                chosen = QFileDialog.getExistingDirectory(self, label, start)
            else:
                chosen, _ = QFileDialog.getOpenFileName(self, label, start)
            if chosen:
                edit.setText(chosen)

        browse.clicked.connect(_pick)
        row.addWidget(edit, 1)
        row.addWidget(browse)
        form.addRow(label, row)
        return edit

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
            snap_enabled=self._current.snap_enabled,
            snap_block_to_playhead=self._current.snap_block_to_playhead,
            snap_block_to_blocks=self._current.snap_block_to_blocks,
            snap_playhead_to_blocks=self._current.snap_playhead_to_blocks,
            snap_threshold_px=self.snap_threshold.value(),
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
            engine_executable=clean_path(self.engine_executable.text()),
            demucs_executable=clean_path(self.demucs_executable.text()),
            audio_separator_executable=clean_path(
                self.audio_separator_executable.text()
            ),
            aligner_executable=clean_path(self.aligner_executable.text()),
            demucs_model_dir=clean_path(self.demucs_model_dir.text()),
            audio_separator_model_dir=clean_path(self.audio_separator_model_dir.text()),
            aligner_model_dir=clean_path(self.aligner_model_dir.text()),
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
    spin.setDecimals(0 if step >= 1.0 and suffix in (" ms", " %", " px") else 1)
    spin.setSuffix(suffix)
    return spin
