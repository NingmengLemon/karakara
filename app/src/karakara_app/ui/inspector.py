"""右侧检查器面板：显示当前选中的行/词并触发快捷编辑。"""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from karakara_app.i18n import tr
from karakara_app.model import LyricLine, Word
from karakara_app.theme import MUTED


def format_ms(value: float) -> str:
    value = max(0, round(value))
    minutes, remainder = divmod(value, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


class InspectorPanel(QWidget):
    set_start_requested = Signal()
    set_end_requested = Signal()
    nudge_requested = Signal(float)
    toggle_lock_requested = Signal()
    split_word_requested = Signal()
    merge_word_requested = Signal()
    delete_word_requested = Signal()
    edit_word_requested = Signal()
    word_selected = Signal(str)

    def __init__(self, nudge_step_ms: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._nudge_step_ms = nudge_step_ms
        self.setMinimumWidth(280)
        self.setMaximumWidth(360)
        layout = QVBoxLayout(self)

        self.inspector_title = QLabel(tr("ui.inspector"))
        self.inspector_title.setStyleSheet("font-weight: 600; font-size: 14px;")
        layout.addWidget(self.inspector_title)

        self.inspector_line = QLabel(tr("ui.no_line_selected"))
        self.inspector_line.setWordWrap(True)
        layout.addWidget(self.inspector_line)

        self.inspector_time = QLabel("")
        self.inspector_time.setStyleSheet(f"color: {MUTED};")
        layout.addWidget(self.inspector_time)

        row = QHBoxLayout()
        self.btn_start = QPushButton(tr("action.set_start"))
        self.btn_end = QPushButton(tr("action.set_end"))
        row.addWidget(self.btn_start)
        row.addWidget(self.btn_end)
        layout.addLayout(row)

        row2 = QHBoxLayout()
        self.btn_minus = QPushButton()
        self.btn_plus = QPushButton()
        self.btn_lock = QPushButton(tr("action.lock"))
        self.set_nudge_step(nudge_step_ms)
        row2.addWidget(self.btn_minus)
        row2.addWidget(self.btn_plus)
        row2.addWidget(self.btn_lock)
        layout.addLayout(row2)

        word_row = QHBoxLayout()
        self.btn_split = QPushButton(tr("action.split"))
        self.btn_merge = QPushButton(tr("action.merge"))
        self.btn_delete = QPushButton(tr("action.delete"))
        self.btn_split.setToolTip(tr("action.split_word"))
        self.btn_merge.setToolTip(tr("action.merge_word"))
        self.btn_delete.setToolTip(tr("action.delete_word"))
        word_row.addWidget(self.btn_split)
        word_row.addWidget(self.btn_merge)
        word_row.addWidget(self.btn_delete)
        layout.addLayout(word_row)

        self.btn_edit = QPushButton(tr("action.edit_text"))
        self.btn_edit.setToolTip(tr("action.edit_word"))
        layout.addWidget(self.btn_edit)

        self.words_title = QLabel(tr("ui.words"))
        self.words_title.setStyleSheet(f"color: {MUTED}; margin-top: 8px;")
        layout.addWidget(self.words_title)

        self.word_list = QListWidget()
        layout.addWidget(self.word_list, 1)

        self.btn_start.clicked.connect(self.set_start_requested.emit)
        self.btn_end.clicked.connect(self.set_end_requested.emit)
        self.btn_minus.clicked.connect(
            lambda: self.nudge_requested.emit(-self._nudge_step_ms)
        )
        self.btn_plus.clicked.connect(
            lambda: self.nudge_requested.emit(self._nudge_step_ms)
        )
        self.btn_lock.clicked.connect(self.toggle_lock_requested.emit)
        self.btn_split.clicked.connect(self.split_word_requested.emit)
        self.btn_merge.clicked.connect(self.merge_word_requested.emit)
        self.btn_delete.clicked.connect(self.delete_word_requested.emit)
        self.btn_edit.clicked.connect(self.edit_word_requested.emit)
        self.word_list.itemClicked.connect(self._on_item_clicked)

    def set_nudge_step(self, step_ms: float) -> None:
        self._nudge_step_ms = step_ms
        self.btn_minus.setText(f"-{step_ms:.0f}ms")
        self.btn_plus.setText(f"+{step_ms:.0f}ms")

    def retranslate_ui(self) -> None:
        self.inspector_title.setText(tr("ui.inspector"))
        self.words_title.setText(tr("ui.words"))
        self.btn_start.setText(tr("action.set_start"))
        self.btn_end.setText(tr("action.set_end"))
        self.btn_lock.setText(tr("action.lock"))
        self.btn_split.setText(tr("action.split"))
        self.btn_merge.setText(tr("action.merge"))
        self.btn_delete.setText(tr("action.delete"))
        self.btn_edit.setText(tr("action.edit_text"))
        self.btn_split.setToolTip(tr("action.split_word"))
        self.btn_merge.setToolTip(tr("action.merge_word"))
        self.btn_delete.setToolTip(tr("action.delete_word"))
        self.btn_edit.setToolTip(tr("action.edit_word"))

    def update_selection(
        self,
        line: LyricLine | None,
        word: Word | None,
        *,
        selected_count: int = 0,
        locked_count: int = 0,
    ) -> None:
        if selected_count > 1:
            self.inspector_line.setText(tr("ui.selected_lines", count=selected_count))
            self.inspector_time.setText(
                tr("ui.locked_lines_count", count=locked_count) if locked_count else ""
            )
            self.word_list.clear()
            for button in (
                self.btn_start,
                self.btn_end,
                self.btn_split,
                self.btn_merge,
                self.btn_delete,
                self.btn_edit,
            ):
                button.setEnabled(False)
            movable = locked_count < selected_count
            self.btn_minus.setEnabled(movable)
            self.btn_plus.setEnabled(movable)
            self.btn_lock.setEnabled(True)
            return
        target: LyricLine | Word | None = word if word is not None else line
        if target is None:
            self.inspector_line.setText(tr("ui.no_line_selected"))
            self.inspector_time.setText("")
            self.word_list.clear()
            for button in (
                self.btn_start,
                self.btn_end,
                self.btn_minus,
                self.btn_plus,
                self.btn_lock,
                self.btn_split,
                self.btn_merge,
                self.btn_delete,
                self.btn_edit,
            ):
                button.setEnabled(False)
            return
        for button in (
            self.btn_start,
            self.btn_end,
            self.btn_minus,
            self.btn_plus,
            self.btn_split,
            self.btn_merge,
            self.btn_delete,
            self.btn_edit,
        ):
            button.setEnabled(not target.locked)
        self.btn_lock.setEnabled(True)
        self.inspector_line.setText(line.text if line is not None else "")
        self.inspector_time.setText(
            f"{format_ms(target.start_ms)} -> {format_ms(target.end_ms)}"
            f"  ({target.end_ms - target.start_ms:.0f}ms)"
            + ("  [locked]" if target.locked else "")
        )
        blocker = QSignalBlocker(self.word_list)
        self.word_list.clear()
        if line is not None:
            for word_item in line.words:
                item = QListWidgetItem(
                    f"{format_ms(word_item.start_ms)}  {word_item.text}"
                )
                item.setData(Qt.ItemDataRole.UserRole, word_item.id)
                if word is not None and word_item.id == word.id:
                    item.setSelected(True)
                self.word_list.addItem(item)
        del blocker

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        word_id = item.data(Qt.ItemDataRole.UserRole)
        if word_id is not None:
            self.word_selected.emit(str(word_id))
