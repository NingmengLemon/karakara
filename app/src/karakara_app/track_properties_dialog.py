"""轨道属性对话框。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from karakara_app.align_dialog import LANGUAGES
from karakara_app.i18n import tr
from karakara_app.model import AudioTrack, LyricTrack, TrackKind


class TrackPropertiesDialog(QDialog):
    def __init__(
        self,
        kind: TrackKind,
        track: AudioTrack | LyricTrack,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.kind = kind
        self.track = track
        self.setWindowTitle(tr("Track Properties"))
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit(track.name)
        form.addRow(tr("Name"), self.name_edit)

        self.singer_edit: QLineEdit | None = None
        self.language_combo: QComboBox | None = None
        if kind == "lyric" and isinstance(track, LyricTrack):
            self.singer_edit = QLineEdit(track.singer)
            form.addRow(tr("Singer"), self.singer_edit)
            self.language_combo = QComboBox()
            self.language_combo.addItems(LANGUAGES)
            self.language_combo.setCurrentText(track.language)
            form.addRow(tr("Language"), self.language_combo)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, str]:
        result = {"name": self.name_edit.text().strip() or self.track.name}
        if self.singer_edit is not None:
            result["singer"] = self.singer_edit.text().strip()
        if self.language_combo is not None:
            result["language"] = self.language_combo.currentText()
        return result
