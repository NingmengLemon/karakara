"""行/词编辑、边界微调与草稿工作区控制器。"""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from PySide6.QtWidgets import QInputDialog, QMessageBox

from karakara_app.i18n import tr
from karakara_app.lrc import PLACEHOLDER_LINE_MS, text_to_draft
from karakara_app.model import (
    BatchReplaceLinesCommand,
    LyricLine,
    LyricTrack,
    ReplaceLinesCommand,
    ReplaceWordsCommand,
    SetLineBoundaryCommand,
    SetLockedCommand,
    SetWordBoundaryCommand,
    ShiftLineCommand,
    ShiftWordCommand,
    TextDraft,
    Word,
    merge_words,
    new_id,
    shift_line_copy,
    split_line_into_words,
    split_word,
)
from karakara_app.ui.tap_workspace import TapWorkspace

if TYPE_CHECKING:
    from karakara_app.ui.main_window import MainWindow

MIN_WORDS_TO_MERGE = 2


class LyricEditor:
    """封装主窗口的行/词编辑、微调、锁定和 TextDraft 粗打工作区逻辑。"""

    def __init__(self, window: MainWindow) -> None:
        self._window = window

    def _selected_target(self) -> tuple[LyricLine, Word | None] | None:
        line = self._window.timeline.selected_line()
        if line is None:
            return None
        return line, self._window.timeline.selected_word()

    def _line_start_taken(self, line: LyricLine, start_ms: float) -> bool:
        found = self._window.project.find_line(line.id)
        if found is None:
            return False
        track = found[0]
        target = round(start_ms)
        return any(
            other.id != line.id and round(other.start_ms) == target
            for other in track.lines
        )

    @staticmethod
    def _free_line_start(track: LyricTrack, preferred_ms: float) -> float:
        taken = {round(line.start_ms) for line in track.lines}
        start = max(0.0, preferred_ms)
        while round(start) in taken:
            start += 1.0
        return start

    def _commit_line_change(
        self,
        track: LyricTrack,
        new_lines: list[LyricLine],
        select_id: str | None,
        status_key: str,
    ) -> None:
        win = self._window
        command_labels = {
            "status.pasted_lyrics": "command.paste_lyrics",
            "status.added_line": "command.add_line",
            "status.split_line": "command.split_line",
            "status.merged_line": "command.merge_lines",
            "status.deleted_line": "command.delete_line",
            "status.edited_line": "command.edit_line",
        }
        command = ReplaceLinesCommand(
            track.id,
            copy.deepcopy(track.lines),
            copy.deepcopy(new_lines),
            command_labels.get(status_key, "command.replace_lines"),
        )
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            win.timeline.select_line(select_id)
            win._project_edited()
            win.statusBar().showMessage(tr(status_key))

    # -------------------------------------------------------------- line edits
    def paste_lyrics(self) -> None:
        win = self._window
        text, ok = QInputDialog.getMultiLineText(
            win,
            tr("dialog.paste_lyrics"),
            tr("dialog.paste_lyrics_prompt"),
        )
        if not ok or not text.strip():
            return
        _index, track = win._active_lyric_track()
        draft = text_to_draft(text)
        if not self.replace_draft(track, draft):
            return
        win.statusBar().showMessage(tr("status.loaded_draft", count=len(draft.lines)))
        self.open_text_draft()

    def add_line(self) -> None:
        win = self._window
        text, ok = QInputDialog.getText(
            win,
            tr("dialog.add_line"),
            tr("dialog.add_line_prompt"),
        )
        text = text.strip()
        if not ok or not text:
            return
        _index, track = win._active_lyric_track()
        start = self._free_line_start(track, win.timeline.playhead_ms)
        line = LyricLine(
            id=new_id("line"),
            text=text,
            start_ms=start,
            end_ms=start + PLACEHOLDER_LINE_MS,
            source="manual",
        )
        self._commit_line_change(
            track,
            [*copy.deepcopy(track.lines), line],
            line.id,
            "status.added_line",
        )

    def split_selected_line(self) -> None:
        win = self._window
        line = win.timeline.selected_line()
        if line is None:
            win.statusBar().showMessage(tr("status.select_line_first"))
            return
        found = win.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        if target.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        if target.words:
            win.statusBar().showMessage(tr("status.line_has_words"))
            return
        split_ms = win.timeline.playhead_ms
        if not target.start_ms + 1.0 < split_ms < target.end_ms - 1.0:
            win.statusBar().showMessage(tr("status.playhead_inside_line"))
            return
        text = target.text
        ratio = (split_ms - target.start_ms) / (target.end_ms - target.start_ms)
        cut = round(len(text) * ratio)
        if not text or cut <= 0 or cut >= len(text):
            win.statusBar().showMessage(tr("status.line_text_required"))
            return
        first = copy.deepcopy(target)
        first.text = text[:cut].rstrip()
        first.end_ms = split_ms
        first.end_explicit = True
        second = LyricLine(
            id=new_id("line"),
            text=text[cut:].lstrip(),
            start_ms=split_ms,
            end_ms=target.end_ms,
            end_explicit=True,
            source=target.source,
        )
        if not first.text or not second.text:
            win.statusBar().showMessage(tr("status.line_text_required"))
            return
        new_lines = copy.deepcopy(track.lines)
        index = track.lines.index(target)
        new_lines[index : index + 1] = [first, second]
        self._commit_line_change(track, new_lines, first.id, "status.split_line")

    def merge_selected_line(self) -> None:
        win = self._window
        line = win.timeline.selected_line()
        if line is None:
            win.statusBar().showMessage(tr("status.select_line_first"))
            return
        found = win.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        index = track.lines.index(target)
        if index + 1 >= len(track.lines):
            win.statusBar().showMessage(tr("status.no_next_line"))
            return
        following = track.lines[index + 1]
        if target.locked or following.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        merged = copy.deepcopy(target)
        merged.text = f"{target.text} {following.text}".strip()
        merged.end_ms = max(target.end_ms, following.end_ms)
        merged.end_explicit = target.end_explicit or following.end_explicit
        merged.words = [
            *copy.deepcopy(target.words),
            *copy.deepcopy(following.words),
        ]
        merged.translation = target.translation or following.translation
        merged.references = list(
            dict.fromkeys([*target.references, *following.references])
        )
        new_lines = copy.deepcopy(track.lines)
        new_lines[index : index + 2] = [merged]
        self._commit_line_change(track, new_lines, merged.id, "status.merged_line")

    def delete_selected_line(self) -> None:
        win = self._window
        if win.timeline.is_multi_selected():
            self._delete_selected_lines()
            return
        line = win.timeline.selected_line()
        if line is None:
            win.statusBar().showMessage(tr("status.select_line_first"))
            return
        found = win.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        if target.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        index = track.lines.index(target)
        new_lines = copy.deepcopy(track.lines)
        del new_lines[index]
        next_id = new_lines[min(index, len(new_lines) - 1)].id if new_lines else None
        self._commit_line_change(track, new_lines, next_id, "status.deleted_line")

    def _delete_selected_lines(self) -> None:
        win = self._window
        selected = win.timeline.selected_lines()
        deletable_ids = {line.id for _track, line in selected if not line.locked}
        skipped = len(selected) - len(deletable_ids)
        if not deletable_ids:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        changes: list[tuple[str, list[LyricLine], list[LyricLine]]] = []
        for track in win.project.lyric_tracks:
            if not any(line.id in deletable_ids for line in track.lines):
                continue
            new_lines = [
                copy.deepcopy(line)
                for line in track.lines
                if line.id not in deletable_ids
            ]
            changes.append((track.id, copy.deepcopy(track.lines), new_lines))
        if not changes:
            return
        command = BatchReplaceLinesCommand(tuple(changes), "command.delete_lines")
        if win.history.execute(command, win.project):
            win.timeline.clear_selection()
            win.timeline.refresh()
            win._project_edited()
            if skipped:
                win.statusBar().showMessage(
                    tr(
                        "status.deleted_lines_skipped",
                        count=len(deletable_ids),
                        skipped=skipped,
                    )
                )
            else:
                win.statusBar().showMessage(
                    tr("status.deleted_lines", count=len(deletable_ids))
                )

    def edit_selected_line_text(self) -> None:
        win = self._window
        line = win.timeline.selected_line()
        if line is None:
            win.statusBar().showMessage(tr("status.select_line_first"))
            return
        if line.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        text, ok = QInputDialog.getText(
            win,
            tr("dialog.edit_line"),
            tr("dialog.edit_line_prompt"),
            text=line.text,
        )
        text = text.strip()
        if not ok or not text or text == line.text:
            if ok and not text:
                win.statusBar().showMessage(tr("status.line_text_required"))
            return
        if line.words:
            answer = QMessageBox.question(
                win,
                tr("dialog.edit_line"),
                tr("dialog.text_clears_words"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        found = win.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        new_lines = copy.deepcopy(track.lines)
        index = track.lines.index(target)
        updated = copy.deepcopy(target)
        updated.text = text
        updated.words = []
        updated.source = "manual"
        new_lines[index] = updated
        self._commit_line_change(track, new_lines, updated.id, "status.edited_line")

    # ----------------------------------------------------------- draft & tap
    def close_tap_workspace(self) -> bool:
        win = self._window
        if win._tap_workspace is None:
            return True
        workspace = win._tap_workspace
        workspace.close()
        if workspace.isVisible():
            return False
        win._tap_workspace = None
        win.clear_draft_preview()
        return True

    def _on_tap_workspace_destroyed(self, workspace: object) -> None:
        if self._window._tap_workspace is workspace:
            self._window._tap_workspace = None

    def replace_draft(self, track: LyricTrack, draft: TextDraft) -> bool:
        win = self._window
        if track.draft is not None and track.draft.lines:
            answer = QMessageBox.question(
                win,
                tr("tap.paste"),
                tr("tap.replace_draft_confirm"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        if (
            win._tap_workspace is not None
            and win._tap_workspace.track is track
            and not self.close_tap_workspace()
        ):
            return False
        track.draft = draft
        win._draft_dirty = True
        win._update_title()
        return True

    def open_text_draft(self) -> None:
        win = self._window
        _index, track = win._active_lyric_track()
        if win._tap_workspace is not None:
            if (
                win._tap_workspace.track is track
                and win._tap_workspace.draft is track.draft
            ):
                win._tap_workspace.show()
                win._tap_workspace.raise_()
                win._tap_workspace.activateWindow()
                return
            if not self.close_tap_workspace():
                return
        if track.draft is None:
            track.draft = TextDraft()
        workspace = TapWorkspace(win, track)
        workspace.destroyed.connect(
            lambda _=None, value=workspace: self._on_tap_workspace_destroyed(value)
        )
        win._tap_workspace = workspace
        workspace.show()

    # -------------------------------------------------------- boundary & lock
    def set_boundary(self, field: Literal["start_ms", "end_ms"]) -> None:
        win = self._window
        target = self._selected_target()
        if target is None:
            win.statusBar().showMessage(tr("status.select_line_or_word"))
            return
        line, word = target
        item: LyricLine | Word = word if word is not None else line
        if item.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        old_ms = item.start_ms if field == "start_ms" else item.end_ms
        new_ms = win.timeline.playhead_ms
        if field == "start_ms":
            new_ms = min(new_ms, max(0.0, item.end_ms - 1.0))
        else:
            new_ms = max(new_ms, item.start_ms + 1.0)
        if (
            word is None
            and field == "start_ms"
            and self._line_start_taken(line, new_ms)
        ):
            win.statusBar().showMessage(tr("status.duplicate_line_start"))
            return
        if word is None:
            command = SetLineBoundaryCommand(
                line.id, field, old_ms, new_ms, line.end_explicit
            )
        else:
            command = SetWordBoundaryCommand(line.id, word.id, field, old_ms, new_ms)
        if win.history.execute(command, win.project):
            win._project_edited()

    def nudge(self, delta_ms: float) -> None:
        win = self._window
        if win.timeline.is_multi_selected():
            self._nudge_selected_lines(delta_ms)
            return
        target = self._selected_target()
        if target is None:
            return
        line, word = target
        item: LyricLine | Word = word if word is not None else line
        if item.locked:
            return
        old_start = item.start_ms
        old_end = item.end_ms
        new_start = max(0.0, old_start + delta_ms)
        applied_delta = new_start - old_start
        new_end = max(new_start + 1.0, old_end + applied_delta)
        if word is None and self._line_start_taken(line, new_start):
            win.statusBar().showMessage(tr("status.duplicate_line_start"))
            return
        if word is None:
            command = ShiftLineCommand(line.id, old_start, old_end, new_start, new_end)
        else:
            command = ShiftWordCommand(
                line.id, word.id, old_start, old_end, new_start, new_end
            )
        if win.history.execute(command, win.project):
            win._project_edited()

    def _nudge_selected_lines(self, delta_ms: float) -> None:
        win = self._window
        selected = win.timeline.selected_lines()
        movable = [line for _track, line in selected if not line.locked]
        skipped = len(selected) - len(movable)
        if not movable:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        min_start = min(line.start_ms for line in movable)
        applied = max(-min_start, delta_ms)
        if applied == 0.0:
            return
        movable_ids = {line.id for line in movable}
        changes: list[tuple[str, list[LyricLine], list[LyricLine]]] = []
        for track in win.project.lyric_tracks:
            if not any(line.id in movable_ids for line in track.lines):
                continue
            new_lines = [
                shift_line_copy(line, applied)
                if line.id in movable_ids
                else copy.deepcopy(line)
                for line in track.lines
            ]
            starts = [round(line.start_ms) for line in new_lines]
            if len(starts) != len(set(starts)):
                win.statusBar().showMessage(tr("status.duplicate_line_start"))
                return
            changes.append((track.id, copy.deepcopy(track.lines), new_lines))
        if not changes:
            return
        command = BatchReplaceLinesCommand(tuple(changes), "command.shift_lines")
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            win._project_edited()
            if skipped:
                win.statusBar().showMessage(
                    tr(
                        "status.shifted_lines_skipped",
                        count=len(movable_ids),
                        skipped=skipped,
                    )
                )
            else:
                win.statusBar().showMessage(
                    tr("status.shifted_lines", count=len(movable_ids))
                )

    def toggle_lock(self) -> None:
        win = self._window
        if win.timeline.is_multi_selected():
            self._toggle_lock_selected_lines()
            return
        target = self._selected_target()
        if target is None:
            return
        line, word = target
        item: LyricLine | Word = word if word is not None else line
        command = SetLockedCommand(
            line.id, word.id if word is not None else None, item.locked, not item.locked
        )
        if win.history.execute(command, win.project):
            win._project_edited()

    def _toggle_lock_selected_lines(self) -> None:
        win = self._window
        selected = win.timeline.selected_lines()
        if not selected:
            return
        target_locked = any(not line.locked for _track, line in selected)
        selected_ids = {line.id for _track, line in selected}
        changes: list[tuple[str, list[LyricLine], list[LyricLine]]] = []
        for track in win.project.lyric_tracks:
            if not any(line.id in selected_ids for line in track.lines):
                continue
            new_lines = copy.deepcopy(track.lines)
            for line in new_lines:
                if line.id in selected_ids:
                    line.locked = target_locked
            changes.append((track.id, copy.deepcopy(track.lines), new_lines))
        if not changes:
            return
        command = BatchReplaceLinesCommand(tuple(changes), "command.toggle_lock_lines")
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            win._project_edited()
            key = "status.locked_lines" if target_locked else "status.unlocked_lines"
            win.statusBar().showMessage(tr(key, count=len(selected_ids)))

    # -------------------------------------------------------------- word edits
    def _selected_word_context(self) -> tuple[LyricLine, Word, int] | None:
        line = self._window.timeline.selected_line()
        word = self._window.timeline.selected_word()
        if line is None or word is None:
            return None
        try:
            return line, word, line.words.index(word)
        except ValueError:
            return None

    def split_selected_line_into_words(self) -> None:
        win = self._window
        line = win.timeline.selected_line()
        if line is None:
            win.statusBar().showMessage(tr("ui.select_line_first"))
            return
        if line.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        if line.words:
            win.statusBar().showMessage(tr("status.line_has_words"))
            return
        words = split_line_into_words(line)
        if not words:
            win.statusBar().showMessage(tr("status.line_no_text"))
            return
        command = ReplaceWordsCommand(
            line.id, copy.deepcopy(line.words), words, "command.split_line_words"
        )
        if win.history.execute(command, win.project):
            win._project_edited()
            win.timeline.select_word(line.id, words[0].id)
            win.statusBar().showMessage(tr("status.split_line_words", count=len(words)))

    def split_selected_word(self) -> None:
        win = self._window
        context = self._selected_word_context()
        if context is None:
            win.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, index = context
        if line.locked or word.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        parts = split_word(word, win.timeline.playhead_ms)
        if parts is None:
            win.statusBar().showMessage(tr("status.playhead_in_word"))
            return
        old_words = copy.deepcopy(line.words)
        new_words = list(line.words)
        new_words[index : index + 1] = [parts[0], parts[1]]
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.split_word"
        )
        if win.history.execute(command, win.project):
            win._project_edited()
            win.timeline.select_word(line.id, parts[1].id)
            win.statusBar().showMessage(tr("status.split_word"))

    def merge_selected_word(self) -> None:
        win = self._window
        context = self._selected_word_context()
        if context is None:
            win.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, index = context
        if line.locked or word.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        if len(line.words) < MIN_WORDS_TO_MERGE:
            win.statusBar().showMessage(tr("status.line_one_word"))
            return
        left_index = index if index + 1 < len(line.words) else index - 1
        right_index = left_index + 1
        left, right = line.words[left_index], line.words[right_index]
        if left.locked or right.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        merged = merge_words(left, right)
        old_words = copy.deepcopy(line.words)
        new_words = list(line.words)
        new_words[left_index : right_index + 1] = [merged]
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.merge_word"
        )
        if win.history.execute(command, win.project):
            win._project_edited()
            win.timeline.select_word(line.id, merged.id)
            win.statusBar().showMessage(tr("status.merged_word"))

    def delete_selected_word(self) -> None:
        win = self._window
        context = self._selected_word_context()
        if context is None:
            win.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, index = context
        if line.locked or word.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        old_words = copy.deepcopy(line.words)
        new_words = list(line.words)
        new_words.pop(index)
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.delete_word"
        )
        if not win.history.execute(command, win.project):
            return
        win._project_edited()
        if new_words:
            target = new_words[min(index, len(new_words) - 1)]
            win.timeline.select_word(line.id, target.id)
        else:
            win.timeline.select_line(line.id)
            win.statusBar().showMessage(tr("status.deleted_last_word"))
            return
        win.statusBar().showMessage(tr("status.deleted_word"))

    def edit_selected_word_text(self) -> None:
        win = self._window
        context = self._selected_word_context()
        if context is None:
            win.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, _index = context
        if line.locked or word.locked:
            win.statusBar().showMessage(tr("ui.target_locked"))
            return
        text, accepted = QInputDialog.getText(
            win, "Edit Word Text", "Word text:", text=word.text
        )
        if not accepted or not text or text == word.text:
            return
        old_words = copy.deepcopy(line.words)
        new_words = [
            replace(item, text=text) if item.id == word.id else item
            for item in line.words
        ]
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.edit_word_text"
        )
        if win.history.execute(command, win.project):
            win._project_edited()
            win.timeline.select_word(line.id, word.id)
            win.statusBar().showMessage(tr("status.edited_word"))
