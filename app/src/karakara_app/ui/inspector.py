"""右侧检查器面板：按当前选中对象（词 / 行 / 多选 / 音频轨 / 歌词轨）展示上下文操作。"""

from __future__ import annotations

from typing import Literal

from PySide6.QtCore import QSignalBlocker, Qt, Signal, SignalInstance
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
from karakara_app.model import AudioTrack, LyricLine, LyricTrack, Word
from karakara_app.theme import MUTED

InspectorMode = Literal["word", "line", "multi", "audio_track", "lyric_track", "empty"]

_CONTEXT_KEYS: dict[InspectorMode, str] = {
    "word": "inspector.context_word",
    "line": "inspector.context_line",
    "multi": "inspector.context_multi",
    "audio_track": "inspector.context_audio_track",
    "lyric_track": "inspector.context_lyric_track",
}


def format_ms(value: float) -> str:
    value = max(0, round(value))
    minutes, remainder = divmod(value, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def format_audio_track_subtitle(track: AudioTrack, children_count: int) -> str:
    if track.is_group:
        return tr("ui.audio_group", count=children_count)
    if track.stem_type:
        stem_key = f"stem.{track.stem_type}"
        stem_label = tr(stem_key)
        if stem_label == stem_key:
            stem_label = track.stem_type
        return f"{stem_label} · {tr('ui.audio')}"
    return tr("ui.audio")


def format_lyric_track_subtitle(track: LyricTrack) -> str:
    count = tr("ui.line_count", count=len(track.lines))
    return f"{track.singer} · {count}" if track.singer else count


def _format_span(start_ms: float, end_ms: float, *, locked: bool) -> str:
    base = f"{format_ms(start_ms)} -> {format_ms(end_ms)}  ({end_ms - start_ms:.0f}ms)"
    return f"{base}  {tr('ui.locked_tag')}" if locked else base


class InspectorPanel(QWidget):
    set_start_requested = Signal()
    set_end_requested = Signal()
    nudge_requested = Signal(float)
    toggle_lock_requested = Signal()
    split_word_requested = Signal()
    merge_word_requested = Signal()
    delete_word_requested = Signal()
    edit_word_requested = Signal()
    split_line_requested = Signal()
    merge_line_requested = Signal()
    delete_line_requested = Signal()
    edit_line_requested = Signal()
    split_line_words_requested = Signal()
    align_selected_requested = Signal()
    clear_selection_requested = Signal()
    select_parent_line_requested = Signal()
    word_selected = Signal(str)

    track_properties_requested = Signal()
    separate_audio_requested = Signal()
    ungroup_audio_requested = Signal()
    toggle_audio_enabled_requested = Signal()
    solo_audio_requested = Signal()
    text_draft_requested = Signal()
    align_all_requested = Signal()
    add_line_requested = Signal()
    paste_lyrics_requested = Signal()
    toggle_lyric_hidden_requested = Signal()
    toggle_lyric_solo_requested = Signal()
    add_lyric_track_requested = Signal()
    move_track_requested = Signal(int)
    remove_track_requested = Signal()

    def __init__(self, nudge_step_ms: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._nudge_step_ms = nudge_step_ms
        self._mode: InspectorMode = "empty"
        self.setMinimumWidth(280)
        self.setMaximumWidth(360)
        layout = QVBoxLayout(self)

        self.inspector_title = QLabel()
        self.inspector_title.setStyleSheet("font-weight: 600; font-size: 14px;")
        layout.addWidget(self.inspector_title)

        self.inspector_context = QLabel("")
        self.inspector_context.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        layout.addWidget(self.inspector_context)

        self.inspector_line = QLabel()
        self.inspector_line.setWordWrap(True)
        layout.addWidget(self.inspector_line)

        self.inspector_time = QLabel("")
        self.inspector_time.setStyleSheet(f"color: {MUTED};")
        layout.addWidget(self.inspector_time)

        # ----------------------------------------------------- block section
        self.block_section = QWidget(self)
        block_layout = QVBoxLayout(self.block_section)
        block_layout.setContentsMargins(0, 0, 0, 0)

        row = QHBoxLayout()
        self.btn_start = QPushButton()
        self.btn_end = QPushButton()
        row.addWidget(self.btn_start)
        row.addWidget(self.btn_end)
        block_layout.addLayout(row)

        row2 = QHBoxLayout()
        self.btn_minus = QPushButton()
        self.btn_plus = QPushButton()
        self.btn_lock = QPushButton()
        self.set_nudge_step(nudge_step_ms)
        row2.addWidget(self.btn_minus)
        row2.addWidget(self.btn_plus)
        row2.addWidget(self.btn_lock)
        block_layout.addLayout(row2)

        edit_row = QHBoxLayout()
        self.btn_split = QPushButton()
        self.btn_merge = QPushButton()
        self.btn_delete = QPushButton()
        edit_row.addWidget(self.btn_split)
        edit_row.addWidget(self.btn_merge)
        edit_row.addWidget(self.btn_delete)
        block_layout.addLayout(edit_row)

        self.btn_edit = QPushButton()
        block_layout.addWidget(self.btn_edit)

        self.line_extra_section = QWidget(self.block_section)
        line_extra_layout = QVBoxLayout(self.line_extra_section)
        line_extra_layout.setContentsMargins(0, 0, 0, 0)
        self.btn_split_line_words = QPushButton()
        self.btn_align_selected = QPushButton()
        self.btn_back_to_line = QPushButton()
        line_extra_layout.addWidget(self.btn_split_line_words)
        line_extra_layout.addWidget(self.btn_align_selected)
        line_extra_layout.addWidget(self.btn_back_to_line)
        block_layout.addWidget(self.line_extra_section)

        self.btn_clear_selection = QPushButton()
        block_layout.addWidget(self.btn_clear_selection)

        self.words_section = QWidget(self.block_section)
        words_layout = QVBoxLayout(self.words_section)
        words_layout.setContentsMargins(0, 0, 0, 0)
        self.words_title = QLabel()
        self.words_title.setStyleSheet(f"color: {MUTED}; margin-top: 8px;")
        words_layout.addWidget(self.words_title)
        self.word_list = QListWidget()
        words_layout.addWidget(self.word_list, 1)
        block_layout.addWidget(self.words_section, 1)

        layout.addWidget(self.block_section, 1)

        # ----------------------------------------------------- track section
        self.track_section = QWidget(self)
        track_layout = QVBoxLayout(self.track_section)
        track_layout.setContentsMargins(0, 4, 0, 0)

        self.btn_track_properties = QPushButton()
        track_layout.addWidget(self.btn_track_properties)

        self.audio_track_section = QWidget(self.track_section)
        audio_layout = QVBoxLayout(self.audio_track_section)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        self.btn_separate_audio = QPushButton()
        self.btn_ungroup_audio = QPushButton()
        audio_layout.addWidget(self.btn_separate_audio)
        audio_layout.addWidget(self.btn_ungroup_audio)
        audio_flags_row = QHBoxLayout()
        self.btn_audio_toggle_enabled = QPushButton()
        self.btn_audio_toggle_enabled.setCheckable(True)
        # 音频独奏是单向命令（SoloAudioCommand），因此不设 checkable，避免无法取消勾选。
        self.btn_audio_solo = QPushButton()
        audio_flags_row.addWidget(self.btn_audio_toggle_enabled)
        audio_flags_row.addWidget(self.btn_audio_solo)
        audio_layout.addLayout(audio_flags_row)
        track_layout.addWidget(self.audio_track_section)

        self.lyric_track_section = QWidget(self.track_section)
        lyric_layout = QVBoxLayout(self.lyric_track_section)
        lyric_layout.setContentsMargins(0, 0, 0, 0)
        self.btn_text_draft = QPushButton()
        self.btn_align_all = QPushButton()
        lyric_layout.addWidget(self.btn_text_draft)
        lyric_layout.addWidget(self.btn_align_all)
        lyric_add_row = QHBoxLayout()
        self.btn_add_line = QPushButton()
        self.btn_paste_lyrics = QPushButton()
        lyric_add_row.addWidget(self.btn_add_line)
        lyric_add_row.addWidget(self.btn_paste_lyrics)
        lyric_layout.addLayout(lyric_add_row)
        lyric_flags_row = QHBoxLayout()
        self.btn_lyric_toggle_hidden = QPushButton()
        self.btn_lyric_toggle_hidden.setCheckable(True)
        self.btn_lyric_solo = QPushButton()
        self.btn_lyric_solo.setCheckable(True)
        lyric_flags_row.addWidget(self.btn_lyric_toggle_hidden)
        lyric_flags_row.addWidget(self.btn_lyric_solo)
        lyric_layout.addLayout(lyric_flags_row)
        self.btn_add_lyric_track = QPushButton()
        lyric_layout.addWidget(self.btn_add_lyric_track)
        track_layout.addWidget(self.lyric_track_section)

        self.track_move_row_widget = QWidget(self.track_section)
        track_move_row = QHBoxLayout(self.track_move_row_widget)
        track_move_row.setContentsMargins(0, 0, 0, 0)
        self.btn_move_track_up = QPushButton()
        self.btn_move_track_down = QPushButton()
        track_move_row.addWidget(self.btn_move_track_up)
        track_move_row.addWidget(self.btn_move_track_down)
        track_layout.addWidget(self.track_move_row_widget)

        self.btn_remove_track = QPushButton()
        track_layout.addWidget(self.btn_remove_track)
        track_layout.addStretch(1)

        layout.addWidget(self.track_section, 1)

        # ----------------------------------------------------------- signals
        self.btn_start.clicked.connect(self.set_start_requested.emit)
        self.btn_end.clicked.connect(self.set_end_requested.emit)
        self.btn_minus.clicked.connect(
            lambda: self.nudge_requested.emit(-self._nudge_step_ms)
        )
        self.btn_plus.clicked.connect(
            lambda: self.nudge_requested.emit(self._nudge_step_ms)
        )
        self.btn_lock.clicked.connect(self.toggle_lock_requested.emit)
        self.btn_split.clicked.connect(self._on_split_clicked)
        self.btn_merge.clicked.connect(self._on_merge_clicked)
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        self.btn_edit.clicked.connect(self._on_edit_clicked)
        self.btn_split_line_words.clicked.connect(self.split_line_words_requested.emit)
        self.btn_align_selected.clicked.connect(self.align_selected_requested.emit)
        self.btn_back_to_line.clicked.connect(self.select_parent_line_requested.emit)
        self.btn_clear_selection.clicked.connect(self.clear_selection_requested.emit)
        self.word_list.itemClicked.connect(self._on_item_clicked)

        self.btn_track_properties.clicked.connect(self.track_properties_requested.emit)
        self.btn_separate_audio.clicked.connect(self.separate_audio_requested.emit)
        self.btn_ungroup_audio.clicked.connect(self.ungroup_audio_requested.emit)
        self.btn_audio_toggle_enabled.clicked.connect(
            self.toggle_audio_enabled_requested.emit
        )
        self.btn_audio_solo.clicked.connect(self.solo_audio_requested.emit)
        self.btn_text_draft.clicked.connect(self.text_draft_requested.emit)
        self.btn_align_all.clicked.connect(self.align_all_requested.emit)
        self.btn_add_line.clicked.connect(self.add_line_requested.emit)
        self.btn_paste_lyrics.clicked.connect(self.paste_lyrics_requested.emit)
        self.btn_lyric_toggle_hidden.clicked.connect(
            self.toggle_lyric_hidden_requested.emit
        )
        self.btn_lyric_solo.clicked.connect(self.toggle_lyric_solo_requested.emit)
        self.btn_add_lyric_track.clicked.connect(self.add_lyric_track_requested.emit)
        self.btn_move_track_up.clicked.connect(
            lambda: self.move_track_requested.emit(-1)
        )
        self.btn_move_track_down.clicked.connect(
            lambda: self.move_track_requested.emit(1)
        )
        self.btn_remove_track.clicked.connect(self.remove_track_requested.emit)

        self.retranslate_ui()
        self._show_empty()

    @property
    def mode(self) -> InspectorMode:
        return self._mode

    def _emit_for_mode(
        self,
        *,
        word_signal: SignalInstance,
        line_signal: SignalInstance,
        allow_multi: bool = False,
    ) -> None:
        if self._mode == "word":
            word_signal.emit()
        elif self._mode == "line" or (allow_multi and self._mode == "multi"):
            line_signal.emit()

    def _on_split_clicked(self) -> None:
        self._emit_for_mode(
            word_signal=self.split_word_requested,
            line_signal=self.split_line_requested,
        )

    def _on_merge_clicked(self) -> None:
        self._emit_for_mode(
            word_signal=self.merge_word_requested,
            line_signal=self.merge_line_requested,
        )

    def _on_delete_clicked(self) -> None:
        self._emit_for_mode(
            word_signal=self.delete_word_requested,
            line_signal=self.delete_line_requested,
            allow_multi=True,
        )

    def _on_edit_clicked(self) -> None:
        self._emit_for_mode(
            word_signal=self.edit_word_requested,
            line_signal=self.edit_line_requested,
        )

    def set_nudge_step(self, step_ms: float) -> None:
        self._nudge_step_ms = step_ms
        self.btn_minus.setText(f"-{step_ms:.0f}ms")
        self.btn_plus.setText(f"+{step_ms:.0f}ms")

    def _apply_action_tooltips(self) -> None:
        if self._mode == "word":
            self.btn_split.setToolTip(tr("action.split_word"))
            self.btn_merge.setToolTip(tr("action.merge_word"))
            self.btn_delete.setToolTip(tr("action.delete_word"))
            self.btn_edit.setToolTip(tr("action.edit_word"))
        else:
            self.btn_split.setToolTip(tr("action.split_line"))
            self.btn_merge.setToolTip(tr("action.merge_line"))
            self.btn_delete.setToolTip(tr("action.delete_line"))
            self.btn_edit.setToolTip(tr("action.edit_line"))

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
        self.btn_split_line_words.setText(tr("action.split_line_words"))
        self.btn_align_selected.setText(tr("action.align_selected"))
        self.btn_back_to_line.setText(tr("inspector.select_line"))
        self.btn_clear_selection.setText(tr("action.clear_selection"))
        self.btn_track_properties.setText(tr("action.track_properties"))
        self.btn_separate_audio.setText(tr("action.separate_audio"))
        self.btn_ungroup_audio.setText(tr("action.ungroup_audio"))
        self.btn_audio_toggle_enabled.setText(tr("action.toggle_track_enabled"))
        self.btn_audio_solo.setText(tr("action.toggle_track_solo"))
        self.btn_text_draft.setText(tr("action.text_draft"))
        self.btn_align_all.setText(tr("action.align_all"))
        self.btn_add_line.setText(tr("action.add_line"))
        self.btn_paste_lyrics.setText(tr("action.paste_lyrics"))
        self.btn_lyric_toggle_hidden.setText(tr("action.toggle_track_hidden"))
        self.btn_lyric_solo.setText(tr("action.toggle_track_solo"))
        self.btn_add_lyric_track.setText(tr("action.add_lyric_track"))
        self.btn_move_track_up.setText(tr("action.move_track_up"))
        self.btn_move_track_down.setText(tr("action.move_track_down"))
        self.btn_remove_track.setText(tr("action.remove_track"))
        context_key = _CONTEXT_KEYS.get(self._mode)
        if context_key is not None:
            self.inspector_context.setText(tr(context_key))
        elif self._mode == "empty":
            self.inspector_line.setText(tr("ui.no_line_selected"))
        self._apply_action_tooltips()

    def update_selection(
        self,
        line: LyricLine | None,
        word: Word | None,
        *,
        selected_count: int = 0,
        locked_count: int = 0,
        active_track: AudioTrack | LyricTrack | None = None,
        audio_group_children: int = 0,
    ) -> None:
        if selected_count > 1:
            self._show_multi(selected_count, locked_count)
            return
        if word is not None and line is not None:
            self._show_word(line, word)
            return
        if line is not None:
            self._show_line(line)
            return
        if isinstance(active_track, AudioTrack):
            self._show_audio_track(active_track, children_count=audio_group_children)
            return
        if isinstance(active_track, LyricTrack):
            self._show_lyric_track(active_track)
            return
        self._show_empty()

    def _show_multi(self, selected_count: int, locked_count: int) -> None:
        self._mode = "multi"
        self._apply_action_tooltips()
        self.track_section.hide()
        self.block_section.show()
        self.line_extra_section.hide()
        self.words_section.hide()
        self.btn_clear_selection.show()
        self.inspector_context.setText(tr("inspector.context_multi"))
        self.inspector_context.show()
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
            self.btn_edit,
        ):
            button.setEnabled(False)
        movable = locked_count < selected_count
        self.btn_minus.setEnabled(movable)
        self.btn_plus.setEnabled(movable)
        self.btn_delete.setEnabled(movable)
        self.btn_lock.setEnabled(True)

    def _show_word(self, line: LyricLine, word: Word) -> None:
        self._mode = "word"
        self._apply_action_tooltips()
        self.track_section.hide()
        self.block_section.show()
        self.line_extra_section.show()
        self.btn_split_line_words.hide()
        self.btn_align_selected.show()
        self.btn_back_to_line.show()
        self.words_section.show()
        self.btn_clear_selection.hide()
        self.inspector_context.setText(tr("inspector.context_word"))
        self.inspector_context.show()
        self.inspector_line.setText(word.text)
        self.inspector_time.setText(
            _format_span(word.start_ms, word.end_ms, locked=word.locked)
        )
        word_unlocked = not word.locked
        structure_unlocked = word_unlocked and not line.locked
        for button in (
            self.btn_start,
            self.btn_end,
            self.btn_minus,
            self.btn_plus,
        ):
            button.setEnabled(word_unlocked)
        for button in (
            self.btn_split,
            self.btn_merge,
            self.btn_delete,
            self.btn_edit,
        ):
            button.setEnabled(structure_unlocked)
        self.btn_lock.setEnabled(True)
        self.btn_align_selected.setEnabled(
            not line.locked and not any(item.locked for item in line.words)
        )
        self._populate_word_list(line, selected_word=word)

    def _show_line(self, line: LyricLine) -> None:
        self._mode = "line"
        self._apply_action_tooltips()
        self.track_section.hide()
        self.block_section.show()
        self.line_extra_section.show()
        self.btn_split_line_words.show()
        self.btn_align_selected.show()
        self.btn_back_to_line.hide()
        self.words_section.show()
        self.btn_clear_selection.hide()
        self.inspector_context.setText(tr("inspector.context_line"))
        self.inspector_context.show()
        self.inspector_line.setText(line.text)
        self.inspector_time.setText(
            _format_span(line.start_ms, line.end_ms, locked=line.locked)
        )
        unlocked = not line.locked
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
            button.setEnabled(unlocked)
        self.btn_lock.setEnabled(True)
        self.btn_split_line_words.setEnabled(unlocked and not line.words)
        self.btn_align_selected.setEnabled(
            unlocked and not any(item.locked for item in line.words)
        )
        self._populate_word_list(line, selected_word=None)

    def _show_audio_track(self, track: AudioTrack, *, children_count: int) -> None:
        self._mode = "audio_track"
        self.block_section.hide()
        self.track_section.show()
        self.audio_track_section.show()
        self.lyric_track_section.hide()
        self.inspector_context.setText(tr("inspector.context_audio_track"))
        self.inspector_context.show()
        self.inspector_line.setText(track.name)
        self.inspector_time.setText(format_audio_track_subtitle(track, children_count))
        self.btn_separate_audio.setVisible(
            not track.is_group and track.parent_id is None
        )
        self.btn_ungroup_audio.setVisible(track.is_group)
        blocker = QSignalBlocker(self.btn_audio_toggle_enabled)
        self.btn_audio_toggle_enabled.setChecked(track.enabled)
        del blocker
        self.track_move_row_widget.setVisible(track.parent_id is None)
        self.word_list.clear()

    def _show_lyric_track(self, track: LyricTrack) -> None:
        self._mode = "lyric_track"
        self.block_section.hide()
        self.track_section.show()
        self.audio_track_section.hide()
        self.lyric_track_section.show()
        self.inspector_context.setText(tr("inspector.context_lyric_track"))
        self.inspector_context.show()
        self.inspector_line.setText(track.name)
        self.inspector_time.setText(format_lyric_track_subtitle(track))
        hide_blocker = QSignalBlocker(self.btn_lyric_toggle_hidden)
        self.btn_lyric_toggle_hidden.setChecked(track.mute)
        del hide_blocker
        solo_blocker = QSignalBlocker(self.btn_lyric_solo)
        self.btn_lyric_solo.setChecked(track.solo)
        del solo_blocker
        self.track_move_row_widget.setVisible(True)
        self.word_list.clear()

    def _show_empty(self) -> None:
        self._mode = "empty"
        self._apply_action_tooltips()
        self.track_section.hide()
        self.block_section.show()
        self.line_extra_section.hide()
        self.words_section.show()
        self.btn_clear_selection.hide()
        self.inspector_context.hide()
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

    def _populate_word_list(
        self, line: LyricLine, *, selected_word: Word | None
    ) -> None:
        blocker = QSignalBlocker(self.word_list)
        self.word_list.clear()
        for word_item in line.words:
            item = QListWidgetItem(f"{format_ms(word_item.start_ms)}  {word_item.text}")
            item.setData(Qt.ItemDataRole.UserRole, word_item.id)
            if selected_word is not None and word_item.id == selected_word.id:
                item.setSelected(True)
            self.word_list.addItem(item)
        del blocker

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        word_id = item.data(Qt.ItemDataRole.UserRole)
        if word_id is not None:
            self.word_selected.emit(str(word_id))
