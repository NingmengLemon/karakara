"""粗打工作区：TextDraft 的独立、非模态窗口。"""

from __future__ import annotations

import copy
import math
from dataclasses import replace
from itertools import pairwise
from typing import TYPE_CHECKING

import shiboken6
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSlider,
    QVBoxLayout,
)

from karakara_app.i18n import tr
from karakara_app.lrc import draft_to_alignment_lyrics
from karakara_app.model import (
    AudioTrack,
    Command,
    DraftLine,
    FillNewLyricTrackCommand,
    History,
    LyricTrack,
    ReplaceLinesCommand,
    SetDraftAnchorCommand,
    SetDraftAnchorsCommand,
    SetDraftTextCommand,
    TextDraft,
    draft_to_lyric_lines,
    new_id,
)
from karakara_app.workers.align import AlignFailure, AlignWorker
from karakara_app.workers.draft_gap import DraftGapAligned, DraftGapSpec, DraftGapWorker

if TYPE_CHECKING:
    from karakara_app.ui.main_window import MainWindow


class TapWorkspace(QDialog):
    def __init__(self, main_window: MainWindow, track: LyricTrack) -> None:
        super().__init__(main_window)
        self.main_window = main_window
        self.track = track
        if track.draft is None:
            track.draft = TextDraft()
        self.draft = track.draft
        self.history = History()
        self._local_dirty = False
        self._align_thread: QThread | None = None
        self._align_worker: AlignWorker | DraftGapWorker | None = None
        self._align_progress: QProgressDialog | None = None
        self._gap_thread: QThread | None = None
        self._gap_worker: DraftGapWorker | None = None
        self._gap_progress: QProgressDialog | None = None
        self._current_row = 0
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.finished.connect(self._clear_preview)
        self.setWindowTitle(tr("tap.title", name=track.name))
        self.setModal(False)
        self.resize(760, 520)
        layout = QVBoxLayout(self)

        self.header = QLabel(tr("tap.track", name=track.name))
        layout.addWidget(self.header)
        self.lines = QListWidget()
        self.lines.currentRowChanged.connect(self._row_changed)
        layout.addWidget(self.lines, 1)

        transport = QHBoxLayout()
        self.btn_play = QPushButton(tr("action.play"))
        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_jump = QPushButton(tr("tap.jump"))
        self.btn_jump.clicked.connect(self._jump_to_line)
        transport.addWidget(self.btn_play)
        transport.addWidget(self.btn_jump)
        transport.addStretch(1)
        layout.addLayout(transport)

        self.time_label = QLabel("00:00.000 / 00:00.000")
        layout.addWidget(self.time_label)
        self.progress = QSlider(Qt.Orientation.Horizontal)
        self.progress.sliderReleased.connect(self._seek_from_slider)
        layout.addWidget(self.progress)

        edit_row = QHBoxLayout()
        self.btn_tap = QPushButton(tr("tap.tap"))
        self.btn_tap.clicked.connect(self.tap_current)
        self.btn_prev = QPushButton(tr("tap.previous"))
        self.btn_prev.clicked.connect(self.previous_line)
        self.btn_clear = QPushButton(tr("tap.clear_anchor"))
        self.btn_clear.clicked.connect(self.clear_anchor)
        self.btn_text = QPushButton(tr("tap.edit_text"))
        self.btn_text.clicked.connect(self.edit_text)
        edit_row.addWidget(self.btn_tap)
        edit_row.addWidget(self.btn_prev)
        edit_row.addWidget(self.btn_clear)
        edit_row.addWidget(self.btn_text)
        layout.addLayout(edit_row)

        action_row = QHBoxLayout()
        self.btn_paste = QPushButton(tr("tap.paste"))
        self.btn_paste.clicked.connect(self.paste_text)
        self.btn_undo = QPushButton(tr("action.undo"))
        self.btn_undo.clicked.connect(self.undo_draft)
        self.btn_redo = QPushButton(tr("action.redo"))
        self.btn_redo.clicked.connect(self.redo_draft)
        self.btn_align = QPushButton(tr("tap.align"))
        self.btn_align.clicked.connect(self.align_draft)
        self.btn_fill = QPushButton(tr("tap.fill"))
        self.btn_fill.clicked.connect(self.fill_track)
        action_row.addWidget(self.btn_paste)
        action_row.addWidget(self.btn_undo)
        action_row.addWidget(self.btn_redo)
        action_row.addWidget(self.btn_align)
        action_row.addStretch(1)
        action_row.addWidget(self.btn_fill)
        layout.addLayout(action_row)
        self.fill_hint = QLabel("")
        self.fill_hint.setWordWrap(True)
        layout.addWidget(self.fill_hint)

        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._shortcuts: list[QShortcut] = []
        self._install_shortcuts()
        self._reload()

    def refresh_shortcuts(self) -> None:
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._shortcuts = []
        self._install_shortcuts()

    def _install_shortcuts(self) -> None:
        prefs = self.main_window.preferences
        bindings = (
            (prefs.tap_key, self.tap_current),
            (prefs.tap_back_key, self.previous_line),
            (prefs.tap_fill_key, self.fill_track),
            (prefs.tap_exit_key, self.close),
            ("Ctrl+Z", self.undo_draft),
            ("Ctrl+Shift+Z", self.redo_draft),
        )
        for text, callback in bindings:
            shortcut = QShortcut(QKeySequence(text), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)
            self._shortcuts.append(shortcut)

    def _reload(self) -> None:
        self.lines.blockSignals(True)
        self.lines.clear()
        for line in self.draft.lines:
            anchor = (
                f"[{line.anchor_ms / 1000:.3f}]"
                if line.anchor_ms is not None
                else "[    ]"
            )
            item = QListWidgetItem(f"{anchor} {line.text}")
            item.setData(Qt.ItemDataRole.UserRole, line.id)
            self.lines.addItem(item)
        self.lines.blockSignals(False)
        if self.draft.lines:
            self._current_row = max(
                0, min(self._current_row, len(self.draft.lines) - 1)
            )
            self.lines.setCurrentRow(self._current_row)
        missing = sum(1 for line in self.draft.lines if line.anchor_ms is None)
        self.btn_fill.setEnabled(bool(self.draft.lines) and missing == 0)
        if not self.draft.lines:
            hint = tr("tap.fill_need_text")
        elif missing:
            hint = tr("tap.fill_need_anchors", count=missing)
        else:
            hint = ""
        self.fill_hint.setText(hint)
        self.btn_fill.setToolTip(hint)
        self._update_preview()
        audio = self._audio_track()
        all_unanchored = all(line.anchor_ms is None for line in self.draft.lines)
        can_align = (
            bool(self.draft.lines)
            and (all_unanchored or bool(self._gap_specs()))
            and audio is not None
            and audio.is_leaf
            and bool(audio.path)
            and audio.duration_ms > 0
        )
        self.btn_align.setEnabled(can_align)
        self.btn_align.setToolTip(
            "" if can_align else tr("tap.align_needs_unanchored_audio")
        )

    def _row_changed(self, row: int) -> None:
        if row >= 0:
            self._current_row = row

    def _update_preview(self) -> None:
        preview: list[tuple[float, float, str]] = []
        end_audio = self._audio_end_ms() or self.main_window.project.duration_ms()
        for index, line in enumerate(self.draft.lines):
            if line.anchor_ms is None:
                continue
            start = float(line.anchor_ms)
            next_anchor = next(
                (
                    candidate.anchor_ms
                    for candidate in self.draft.lines[index + 1 :]
                    if candidate.anchor_ms is not None
                ),
                None,
            )
            end = max(start + 1.0, float(next_anchor or end_audio or start + 1.0))
            preview.append((start, end, line.text))
        self.main_window.set_draft_preview(self.track.id, preview)

    def _current_line(self) -> DraftLine | None:
        if 0 <= self._current_row < len(self.draft.lines):
            return self.draft.lines[self._current_row]
        return None

    def _mark_dirty(self) -> None:
        self.main_window._draft_dirty = self.history.dirty or self._local_dirty
        self.main_window._update_title()
        self._reload()

    def mark_saved(self) -> None:
        self.history.mark_saved()
        self._local_dirty = False
        self.main_window._draft_dirty = False
        self.main_window._update_title()

    def _execute(self, command: Command) -> bool:
        if self.history.execute(command, self.main_window.project):
            self._mark_dirty()
            return True
        return False

    def tap_current(self) -> None:
        line = self._current_line()
        if line is None:
            return
        anchor = round(self.main_window.timeline.playhead_ms)
        self._execute(
            SetDraftAnchorCommand(self.track.id, line.id, line.anchor_ms, anchor)
        )
        if self._current_row + 1 < len(self.draft.lines):
            self.lines.setCurrentRow(self._current_row + 1)

    def previous_line(self) -> None:
        if self._current_row > 0:
            self.lines.setCurrentRow(self._current_row - 1)

    def clear_anchor(self) -> None:
        line = self._current_line()
        if line is not None:
            self._execute(
                SetDraftAnchorCommand(self.track.id, line.id, line.anchor_ms, None)
            )

    def edit_text(self) -> None:
        line = self._current_line()
        if line is None:
            return
        text, accepted = QInputDialog.getText(
            self, tr("tap.edit_text"), tr("tap.text_prompt"), text=line.text
        )
        if accepted and text != line.text:
            self._execute(SetDraftTextCommand(self.track.id, line.id, line.text, text))

    def paste_text(self) -> None:
        if self.draft.lines:
            answer = QMessageBox.question(
                self,
                tr("tap.paste"),
                tr("tap.replace_draft_confirm"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        text, accepted = QInputDialog.getMultiLineText(
            self, tr("tap.paste"), tr("tap.paste_prompt")
        )
        if not accepted:
            return
        lines = [
            DraftLine(new_id("draft"), value.strip())
            for value in text.splitlines()
            if value.strip()
        ]
        self.draft.lines = lines
        self.draft.detached = False
        self.history = History()
        self._local_dirty = True
        self._current_row = 0
        self._mark_dirty()

    def undo_draft(self) -> None:
        if self.history.undo(self.main_window.project):
            self._mark_dirty()

    def redo_draft(self) -> None:
        if self.history.redo(self.main_window.project):
            self._mark_dirty()

    def _audio_end_ms(self) -> float:
        track = self.main_window.project.find_audio_track(
            self.track.align_audio_track_id or ""
        )
        if track is not None and track.duration_ms > 0:
            return track.duration_ms + track.offset_ms
        return 0.0

    def _clear_preview(self, _result: int = 0) -> None:
        self.main_window.clear_draft_preview()

    def refresh_binding(self) -> None:
        self._reload()

    def has_running_align(self) -> bool:
        return self._align_thread is not None or self._gap_thread is not None

    def _audio_track(self) -> AudioTrack | None:
        audio = self.main_window.project.find_audio_track(
            self.track.align_audio_track_id or ""
        )
        if audio is None or audio.is_group:
            return None
        return audio

    def _gap_specs(self) -> list[DraftGapSpec]:
        audio = self._audio_track()
        if audio is None or audio.duration_ms <= 0:
            return []
        timeline_start = max(0.0, audio.offset_ms)
        timeline_end = audio.offset_ms + audio.duration_ms
        lines = self.draft.lines
        anchored = [
            index for index, line in enumerate(lines) if line.anchor_ms is not None
        ]
        if not anchored:
            return []
        specs: list[DraftGapSpec] = []
        first = anchored[0]
        if first > 0:
            specs.append(
                DraftGapSpec(
                    tuple(lines[:first]),
                    tuple(line.id for line in lines[:first]),
                    timeline_start,
                    float(lines[first].anchor_ms or 0.0),
                    clamp_first=True,
                )
            )
        for left_index, right_index in pairwise(anchored):
            if right_index > left_index + 1:
                chunk = lines[left_index:right_index]
                specs.append(
                    DraftGapSpec(
                        tuple(chunk),
                        tuple(line.id for line in chunk[1:]),
                        float(lines[left_index].anchor_ms or 0.0),
                        float(lines[right_index].anchor_ms or 0.0),
                    )
                )
        last = anchored[-1]
        if last + 1 < len(lines):
            chunk = lines[last:]
            specs.append(
                DraftGapSpec(
                    tuple(chunk),
                    tuple(line.id for line in chunk[1:]),
                    float(lines[last].anchor_ms or 0.0),
                    timeline_end,
                )
            )
        return specs

    def align_draft(self) -> None:
        if self._align_thread is not None or self._gap_thread is not None:
            return
        if not self.btn_align.isEnabled():
            QMessageBox.information(
                self, tr("tap.align"), tr("tap.align_needs_unanchored_audio")
            )
            return
        audio = self._audio_track()
        if audio is None or not audio.path or audio.duration_ms <= 0:
            QMessageBox.warning(self, tr("tap.align"), tr("tap.align_no_audio"))
            return
        if not self.main_window.engine.confirm_non_vocal_alignment(audio):
            return
        if all(line.anchor_ms is None for line in self.draft.lines):
            self._start_whole_align(audio)
            return
        specs = self._gap_specs()
        if not specs:
            QMessageBox.information(self, tr("tap.align"), tr("tap.align_no_gaps"))
            return
        self._start_gap_align(audio, specs)

    def _start_whole_align(self, audio: AudioTrack) -> None:
        try:
            lyrics = draft_to_alignment_lyrics(
                self.draft, duration_ms=max(1.0, audio.duration_ms)
            )
        except ValueError as exc:
            QMessageBox.warning(self, tr("tap.align"), str(exc))
            return

        def _launch(session: object) -> None:
            if not shiboken6.isValid(self):
                return
            base_url = str(getattr(session, "base_url", ""))
            worker = AlignWorker(
                self.main_window._audio_file_path(audio.path),
                lyrics,
                replace(
                    self.main_window.last_align_settings,
                    engine_url=base_url,
                    only_lines=None,
                    trim_line_tail=False,
                    offset_ms=0.0,
                ),
            )
            thread = QThread(self)
            worker.moveToThread(thread)
            progress = QProgressDialog(
                tr("tap.aligning"),
                tr("action.cancel"),
                0,
                len(self.draft.lines),
                self,
            )
            progress.setWindowTitle(tr("tap.align"))
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            progress.canceled.connect(worker.request_cancel)
            progress.show()
            self._align_worker = worker
            self._align_thread = thread
            self._align_progress = progress
            thread.started.connect(worker.run)
            worker.progress.connect(self._on_align_progress)
            worker.finished.connect(self._on_align_finished)
            worker.failed.connect(self._on_align_failed)
            worker.cancelled.connect(self._on_align_cancelled)
            worker.finished.connect(thread.quit)
            worker.failed.connect(thread.quit)
            worker.cancelled.connect(thread.quit)
            thread.finished.connect(self._on_align_thread_finished)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.start()

        self.main_window.engine.ensure_running_async(None, _launch)

    def _start_gap_align(self, audio: AudioTrack, specs: list[DraftGapSpec]) -> None:
        def _launch(session: object) -> None:
            if not shiboken6.isValid(self):
                return
            base_url = str(getattr(session, "base_url", ""))
            worker = DraftGapWorker(
                self.main_window._audio_file_path(audio.path),
                specs,
                audio.offset_ms,
                replace(
                    self.main_window.last_align_settings,
                    engine_url=base_url,
                    only_lines=None,
                    trim_line_tail=False,
                    offset_ms=0.0,
                ),
            )
            thread = QThread(self)
            worker.moveToThread(thread)
            progress = QProgressDialog(
                tr("tap.gap_aligning"),
                tr("action.cancel"),
                0,
                len(specs),
                self,
            )
            progress.setWindowTitle(tr("tap.align"))
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            progress.canceled.connect(worker.request_cancel)
            progress.show()
            self._gap_worker = worker
            self._gap_thread = thread
            self._gap_progress = progress
            thread.started.connect(worker.run)
            worker.progress.connect(self._on_gap_progress)
            worker.finished.connect(self._on_gap_finished)
            worker.failed.connect(self._on_gap_failed)
            worker.cancelled.connect(self._on_gap_cancelled)
            worker.finished.connect(thread.quit)
            worker.failed.connect(thread.quit)
            worker.cancelled.connect(thread.quit)
            thread.finished.connect(self._on_gap_thread_finished)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.start()

        self.main_window.engine.ensure_running_async(None, _launch)

    def _on_gap_progress(self, event) -> None:  # noqa: ANN001
        if self._gap_progress is None:
            return
        total = max(1, int(getattr(event, "total", 0)))
        self._gap_progress.setMaximum(total)
        self._gap_progress.setValue(int(getattr(event, "current", 0) or 0))

    def _on_gap_finished(self, results: object) -> None:
        if not isinstance(results, list):
            self._on_gap_failed(AlignFailure(tr("tap.align_line_count_mismatch")))
            return
        audio = self._audio_track()
        offset_ms = audio.offset_ms if audio is not None else 0.0
        changes: list[tuple[str, float | None, float | None]] = []
        try:
            for aligned in results:
                if not isinstance(aligned, DraftGapAligned):
                    raise ValueError(tr("tap.align_line_count_mismatch"))
                starts = self._anchors_for_lines(
                    aligned.lyrics, list(aligned.spec.lines), offset_ms
                )
                by_id = {
                    line.id: start
                    for line, start in zip(aligned.spec.lines, starts, strict=True)
                }
                if aligned.spec.clamp_first and aligned.spec.target_ids:
                    by_id[aligned.spec.target_ids[0]] = aligned.spec.left_ms
                for target_id in aligned.spec.target_ids:
                    line = next(
                        (item for item in self.draft.lines if item.id == target_id),
                        None,
                    )
                    if line is None:
                        raise ValueError(tr("tap.align_line_missing"))
                    start = by_id.get(target_id)
                    if start is None:
                        raise ValueError(tr("tap.align_line_missing"))
                    changes.append((line.id, line.anchor_ms, start))
        except ValueError as exc:
            self._on_gap_failed(AlignFailure(str(exc)))
            return
        try:
            candidate = {line.id: line.anchor_ms for line in self.draft.lines}
            for line_id, _old, new in changes:
                candidate[line_id] = new
            values = [value for value in candidate.values() if value is not None]
            if len(values) != len(set(values)) or values != sorted(values):
                raise ValueError(tr("tap.align_invalid_timing"))
            audio = self._audio_track()
            if (
                audio is not None
                and audio.duration_ms > 0
                and values
                and values[-1] > audio.duration_ms + audio.offset_ms + 1
            ):
                raise ValueError(tr("tap.align_invalid_timing"))
            command = SetDraftAnchorsCommand(self.track.id, changes)
            changed = self.history.execute(command, self.main_window.project)
        except ValueError as exc:
            self._on_gap_failed(AlignFailure(str(exc)))
            return
        if not changed:
            self._on_gap_failed(AlignFailure(tr("tap.align_no_changes")))
            return
        self._mark_dirty()
        self.main_window.statusBar().showMessage(tr("tap.gap_aligned"))

    def _on_gap_failed(self, failure: AlignFailure) -> None:
        self._close_gap_progress()
        QMessageBox.warning(self, tr("tap.align"), failure.message)

    def _on_gap_cancelled(self, message: str) -> None:
        self._close_gap_progress()
        self.main_window.statusBar().showMessage(
            tr("status.alignment_cancelled", message=message)
        )

    def _close_gap_progress(self) -> None:
        if self._gap_progress is not None:
            self._gap_progress.close()
            self._gap_progress = None

    def _on_gap_thread_finished(self) -> None:
        self._close_gap_progress()
        self._gap_worker = None
        self._gap_thread = None

    def _on_align_progress(self, event) -> None:  # noqa: ANN001
        if self._align_progress is None:
            return
        total = max(1, int(getattr(event, "total", 0) or len(self.draft.lines)))
        self._align_progress.setMaximum(total)
        self._align_progress.setValue(int(getattr(event, "current", 0) or 0))

    def _anchors_for_lines(
        self, lyrics: Lyrics, lines: list, offset_ms: float
    ) -> list[float]:
        parsed = list(lyrics)
        if len(parsed) != 1:
            raise ValueError(tr("tap.align_line_count_mismatch"))
        full_text = "\n".join(line.text for line in lines)
        tokens = list(parsed[0].content)
        joined = "".join(str(token.content) for token in tokens)
        if joined != full_text:
            raise ValueError(tr("tap.align_line_count_mismatch"))
        token_starts: list[tuple[int, float]] = []
        cursor = 0
        for token in tokens:
            content = str(token.content)
            if token.start is not None:
                token_starts.append((cursor, float(token.start)))
            cursor += len(content)
        line_offsets: list[int] = []
        offset = 0
        for index, line in enumerate(lines):
            line_offsets.append(offset)
            offset += len(line.text) + (1 if index + 1 < len(lines) else 0)
        anchors: list[float] = []
        for index, line_offset in enumerate(line_offsets):
            line_end = (
                line_offsets[index + 1]
                if index + 1 < len(line_offsets)
                else len(full_text)
            )
            found = next(
                (
                    start
                    for text_start, start in token_starts
                    if line_offset <= text_start < line_end
                ),
                None,
            )
            if found is None:
                raise ValueError(tr("tap.align_line_missing"))
            value = float(round(found + offset_ms))
            if not math.isfinite(value) or value < 0:
                raise ValueError(tr("tap.align_invalid_timing"))
            anchors.append(value)
        if anchors != sorted(set(anchors)):
            raise ValueError(tr("tap.align_invalid_timing"))
        return anchors

    def _anchors_from_result(self, result) -> list[float]:  # noqa: ANN001
        audio = self._audio_track()
        offset_ms = audio.offset_ms if audio is not None else 0.0
        anchors = self._anchors_for_lines(result.lyrics, self.draft.lines, offset_ms)
        if (
            audio is not None
            and audio.duration_ms > 0
            and anchors[-1] > audio.duration_ms + audio.offset_ms + 1
        ):
            raise ValueError(tr("tap.align_invalid_timing"))
        return anchors

    def _on_align_finished(self, result) -> None:  # noqa: ANN001
        try:
            starts = self._anchors_from_result(result)
        except ValueError as exc:
            self._on_align_failed(AlignFailure(str(exc)))
            return
        anchors: list[tuple[str, float | None, float | None]] = [
            (line.id, line.anchor_ms, start)
            for line, start in zip(self.draft.lines, starts, strict=True)
        ]
        try:
            command = SetDraftAnchorsCommand(self.track.id, anchors)
            changed = self.history.execute(command, self.main_window.project)
        except ValueError as exc:
            self._on_align_failed(AlignFailure(str(exc)))
            return
        if not changed:
            self._on_align_failed(AlignFailure(tr("tap.align_no_changes")))
            return
        self._mark_dirty()
        self.main_window.statusBar().showMessage(tr("tap.aligned"))

    def _on_align_failed(self, failure: AlignFailure) -> None:
        self._close_align_progress()
        QMessageBox.warning(self, tr("tap.align"), failure.message)

    def _on_align_cancelled(self, message: str) -> None:
        self._close_align_progress()
        self.main_window.statusBar().showMessage(
            tr("status.alignment_cancelled", message=message)
        )

    def _close_align_progress(self) -> None:
        if self._align_progress is not None:
            self._align_progress.close()
            self._align_progress = None

    def _on_align_thread_finished(self) -> None:
        self._close_align_progress()
        self._align_worker = None
        self._align_thread = None

    def fill_track(self) -> None:
        if self.track not in self.main_window.project.lyric_tracks:
            QMessageBox.warning(self, tr("tap.fill"), tr("status.draft_track_missing"))
            self.close()
            return
        if not self.btn_fill.isEnabled():
            QMessageBox.information(
                self, tr("tap.fill"), self.fill_hint.text() or tr("tap.fill_blocked")
            )
            return
        try:
            new_lines = draft_to_lyric_lines(
                self.draft, audio_end_ms=self._audio_end_ms()
            )
        except ValueError as exc:
            QMessageBox.warning(self, tr("tap.fill"), str(exc))
            return
        if not new_lines:
            return
        mode = "replace"
        if self.track.lines:
            box = QMessageBox(self)
            box.setWindowTitle(tr("tap.fill"))
            box.setText(tr("tap.fill_existing"))
            replace_button = box.addButton(
                tr("tap.replace"), QMessageBox.ButtonRole.AcceptRole
            )
            new_button = box.addButton(
                tr("tap.new_track"), QMessageBox.ButtonRole.ActionRole
            )
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is replace_button:
                mode = "replace"
            elif box.clickedButton() is new_button:
                mode = "new"
            else:
                return
        index = self.main_window.project.lyric_tracks.index(self.track)
        if mode == "new":
            target = LyricTrack(
                id=new_id("track"),
                name=f"{self.track.name} ({tr('tap.new_track_suffix')})",
                language=self.track.language,
                singer=self.track.singer,
                height=self.track.height,
                color=self.track.color,
                align_audio_track_id=self.track.align_audio_track_id,
            )
            command = FillNewLyricTrackCommand(target, index + 1, new_lines)
        else:
            target = self.track
            command = ReplaceLinesCommand(
                target.id,
                copy.deepcopy(target.lines),
                new_lines,
                "command.fill_draft",
            )
        if not self.main_window.history.execute(command, self.main_window.project):
            return
        self.draft.detached = True
        self._local_dirty = True
        self.main_window._draft_dirty = True
        self.main_window.timeline.refresh()
        self.main_window.timeline.select_track(
            "lyric", self.main_window.project.lyric_tracks.index(target)
        )
        self.main_window._project_edited()
        self.main_window.statusBar().showMessage(tr("tap.filled", name=target.name))
        self._reload()

    def _toggle_play(self) -> None:
        self.main_window.toggle_play()

    def _jump_to_line(self) -> None:
        line = self._current_line()
        if line is not None and line.anchor_ms is not None:
            self.main_window.seek(line.anchor_ms)

    def _seek_from_slider(self) -> None:
        self.main_window.seek(float(self.progress.value()))

    def _tick(self) -> None:
        duration = max(1, int(self.main_window.project.duration_ms()))
        position = int(self.main_window.player.position_ms())
        self.progress.setRange(0, duration)
        if not self.progress.isSliderDown():
            self.progress.setValue(position)
        self.time_label.setText(f"{_format_ms(position)} / {_format_ms(duration)}")
        self.btn_play.setText(
            tr("action.pause")
            if self.main_window.player.is_playing
            else tr("action.play")
        )

    def closeEvent(self, event) -> None:  # noqa: ANN001
        if self._align_thread is not None or self._gap_thread is not None:
            QMessageBox.information(
                self, tr("tap.align"), tr("status.wait_for_alignment")
            )
            event.ignore()
            return
        self._timer.stop()
        self.main_window.clear_draft_preview()
        super().closeEvent(event)


def _format_ms(value: float) -> str:
    minutes = int(value // 60_000)
    seconds = (value % 60_000) / 1000.0
    return f"{minutes:02d}:{seconds:06.3f}"
