"""轨道属性对话框。"""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from karakara_app.engine.settings import ALIGN_LANGUAGES
from karakara_app.i18n import tr
from karakara_app.model import AudioTrack, LyricTrack, TrackKind
from karakara_app.theme import default_track_color


class TrackPropertiesDialog(QDialog):
    def __init__(
        self,
        kind: TrackKind,
        track: AudioTrack | LyricTrack,
        index: int = 0,
        parent: QWidget | None = None,
        audio_tracks: list[AudioTrack] | None = None,
    ) -> None:
        super().__init__(parent)
        self.kind = kind
        self.track = track
        self._picked_color = False
        self._default_color = track.color or default_track_color(kind, index)
        self.setWindowTitle(tr("track.title"))
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit(track.name)
        form.addRow(tr("track.name"), self.name_edit)

        self.color = self._default_color

        self.color_button = QPushButton(tr("track.color"))
        self._update_color_button()
        self.color_button.clicked.connect(self._pick_color)
        form.addRow(tr("track.color"), self.color_button)

        self.gain_spin: QDoubleSpinBox | None = None
        self.offset_spin: QDoubleSpinBox | None = None
        self.singer_edit: QLineEdit | None = None
        self.language_combo: QComboBox | None = None
        self.binding_combo: QComboBox | None = None
        if kind == "audio" and isinstance(track, AudioTrack) and not track.is_group:
            self.gain_spin = QDoubleSpinBox()
            self.gain_spin.setRange(0.0, 2.0)
            self.gain_spin.setSingleStep(0.1)
            self.gain_spin.setValue(track.gain)
            form.addRow(tr("track.gain"), self.gain_spin)
            self.offset_spin = QDoubleSpinBox()
            self.offset_spin.setRange(-60_000, 60_000)
            self.offset_spin.setSingleStep(10.0)
            self.offset_spin.setSuffix(" ms")
            self.offset_spin.setValue(track.offset_ms)
            form.addRow(tr("track.offset"), self.offset_spin)
        if kind == "lyric" and isinstance(track, LyricTrack):
            self.singer_edit = QLineEdit(track.singer)
            form.addRow(tr("track.singer"), self.singer_edit)
            self.language_combo = QComboBox()
            self.language_combo.addItems(ALIGN_LANGUAGES)
            if track.language not in ALIGN_LANGUAGES:
                self.language_combo.addItem(track.language)
            self.language_combo.setCurrentText(track.language)
            form.addRow(tr("track.language"), self.language_combo)
            self.binding_combo = QComboBox()
            self.binding_combo.addItem(tr("track.no_audio_binding"), None)
            current = track.align_audio_track_id
            found = False
            for audio in audio_tracks or []:
                if audio.is_group:
                    continue
                self.binding_combo.addItem(audio.name, audio.id)
                if audio.id == current:
                    found = True
                    self.binding_combo.setCurrentIndex(self.binding_combo.count() - 1)
            if current is not None and not found:
                self.binding_combo.addItem(current, current)
                self.binding_combo.setCurrentIndex(self.binding_combo.count() - 1)
            form.addRow(tr("track.align_audio"), self.binding_combo)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_color_button(self) -> None:
        self.color_button.setStyleSheet(
            f"background-color: {self.color}; color: #081018;"
        )
        self.color_button.setText(self.color)

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self.color), self, tr("track.color"))
        if color.isValid():
            self.color = color.name()
            self._picked_color = True
            self._update_color_button()

    def values(self) -> dict[str, object]:
        result: dict[str, object] = {
            "name": self.name_edit.text().strip() or self.track.name,
            "color": self.color if self._picked_color else self.track.color,
        }
        if self.gain_spin is not None:
            result["gain"] = self.gain_spin.value()
        if self.offset_spin is not None:
            result["offset_ms"] = self.offset_spin.value()
        if self.singer_edit is not None:
            result["singer"] = self.singer_edit.text().strip()
        if self.language_combo is not None:
            result["language"] = self.language_combo.currentText()
        if self.binding_combo is not None:
            result["align_audio_track_id"] = self.binding_combo.currentData()
        return result
