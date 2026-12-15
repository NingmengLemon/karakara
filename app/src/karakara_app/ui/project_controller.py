"""工程/音频/歌词读写、混音同步与轨道管理控制器。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMessageBox,
    QProgressDialog,
)

from karakara_app.audio import AudioData, AudioLoadCancelled, PlaybackTrack, load_audio
from karakara_app.dialogs.track_properties import TrackPropertiesDialog
from karakara_app.i18n import tr
from karakara_app.lrc import (
    export_lyric_tracks,
    import_into_project,
    load_text_draft,
    write_lrc,
)
from karakara_app.model import (
    AddAudioTrackCommand,
    AddLyricTrackCommand,
    AudioTrack,
    History,
    LyricTrack,
    MoveTrackCommand,
    Project,
    RemoveAudioTrackCommand,
    RemoveLyricTrackCommand,
    SetTrackPropertiesCommand,
    TrackKind,
    UngroupAudioCommand,
    new_id,
)

if TYPE_CHECKING:
    from karakara_app.ui.main_window import MainWindow


class ProjectController:
    """封装工程文件读写、音频加载与混音同步、歌词导入导出和轨道增删改。"""

    def __init__(self, window: MainWindow) -> None:
        self._window = window

    # ------------------------------------------------------------ audio & mix
    def sync_audio_mix(self) -> None:
        win = self._window
        playback: list[PlaybackTrack] = []
        for track in win.project.iter_audio_leaves():
            audio = win.audios.get(track.id)
            if audio is None or not win.project.audio_effective_enabled(track):
                continue
            playback.append(
                PlaybackTrack(
                    track_id=track.id,
                    audio=audio,
                    gain=track.gain,
                    offset_ms=track.offset_ms,
                )
            )
        win.player.set_tracks(playback)

    def ensure_audios(self) -> None:
        win = self._window
        valid_ids = {track.id for track in win.project.audio_tracks}
        win.audios = {
            track_id: audio
            for track_id, audio in win.audios.items()
            if track_id in valid_ids
        }
        for track in win.project.iter_audio_leaves():
            if track.id in win.audios or not track.path:
                continue
            try:
                win.audios[track.id] = self.load_audio_with_progress(
                    self.audio_file_path(track.path)
                )
            except AudioLoadCancelled:
                win.statusBar().showMessage(tr("status.audio_load_cancelled"))
                break
            except Exception as exc:  # noqa: BLE001
                win.statusBar().showMessage(
                    tr("status.track_not_loaded", name=track.name, error=exc)
                )
        win.timeline.audio = win.audio
        win.timeline.audios = win.audios
        self.sync_audio_mix()

    def load_audio_with_progress(self, path: Path) -> AudioData:
        win = self._window
        label = tr("status.loading_audio", name=path.name)
        progress = QProgressDialog(label, tr("action.cancel"), 0, 100, win)
        progress.setWindowTitle(label)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(200)
        progress.setAutoClose(False)
        progress.setAutoReset(False)

        def report(fraction: float) -> bool:
            percent = round(fraction * 100)
            progress.setValue(percent)
            progress.setLabelText(f"{label} {percent}%")
            QApplication.processEvents()
            return not progress.wasCanceled()

        try:
            return load_audio(path, progress=report)
        finally:
            progress.close()

    def audio_file_path(self, stored_path: str) -> Path:
        """工程里的音频路径：相对路径按工程文件所在目录解析。"""
        path = Path(stored_path)
        if path.is_absolute() or self._window.project_path is None:
            return path
        return self._window.project_path.parent / path

    # -------------------------------------------------------------- discard IO
    def _ask_discard(self) -> bool:
        win = self._window
        answer = QMessageBox.question(
            win,
            "Unsaved changes",
            "Save changes before continuing?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_project()
        return answer == QMessageBox.StandardButton.Discard

    def confirm_discard(self) -> bool:
        win = self._window
        return (
            True if not (win.history.dirty or win._draft_dirty) else self._ask_discard()
        )

    def confirm_lyrics_discard(self) -> bool:
        # 加载 LRC 只替换歌词，不丢 audio；只有歌词本身有未保存修改时才值得打断。
        return True if not self._window._lyrics_dirty else self._ask_discard()

    # ------------------------------------------------------------ project file
    def open_project(self) -> None:
        win = self._window
        if not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(
            win,
            tr("dialog.open_project"),
            str(Path.cwd()),
            "karakara project (*.json)",
        )
        if not path:
            return
        self.load_project_path(Path(path))

    def load_project_path(self, path: Path) -> None:
        win = self._window
        try:
            project = Project.load(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.open_project"), str(exc))
            return
        if not win._close_tap_workspace():
            return
        win.project = project
        win.project_path = project.path
        win.history = History()
        win._lyrics_dirty = False
        win._draft_dirty = False
        win.engine.reset_report()
        win.timeline.history = win.history
        win.timeline.set_project(project)
        win.audios = {}
        win.timeline.audio = None
        win.timeline.audios = {}
        win.player.close()
        for track in project.audio_tracks:
            if not track.path:
                continue
            try:
                audio = self.load_audio_with_progress(self.audio_file_path(track.path))
            except AudioLoadCancelled:
                win.statusBar().showMessage(tr("status.audio_load_cancelled"))
                break
            except Exception as exc:  # noqa: BLE001
                win.statusBar().showMessage(
                    tr("status.track_not_loaded", name=track.name, error=exc)
                )
                continue
            self.apply_audio(
                audio,
                track_id=track.id,
                mark_dirty=False,
                rename=False,
                persist_metadata=False,
            )
        win._refresh_all()
        win.seek(0.0)

    def open_audio(self) -> None:
        # 打开音频不会清掉歌词；即使歌词有未保存修改，也不该在这里打断。
        win = self._window
        path, _ = QFileDialog.getOpenFileName(
            win,
            tr("dialog.import_audio"),
            str(Path.cwd()),
            "Audio (*.wav *.flac *.mp3 *.ogg);;All files (*)",
        )
        if not path:
            return
        try:
            self.load_audio_path(Path(path))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.import_audio"), str(exc))

    def open_reference_audio(self) -> None:
        win = self._window
        path, _ = QFileDialog.getOpenFileName(
            win,
            tr("dialog.import_reference_audio"),
            str(Path.cwd()),
            "Audio (*.wav *.flac *.mp3 *.ogg);;All files (*)",
        )
        if not path:
            return
        try:
            audio = self.load_audio_with_progress(Path(path))
        except AudioLoadCancelled:
            win.statusBar().showMessage(tr("status.audio_load_cancelled"))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.import_reference_audio"), str(exc))
            return
        track = AudioTrack(
            id=new_id("audio"),
            name=Path(path).stem,
            height=110.0,
        )
        command = AddAudioTrackCommand(track, len(win.project.audio_tracks))
        if not win.history.execute(command, win.project):
            return
        self.apply_audio(audio, track_id=track.id, mark_dirty=True)
        win.timeline.refresh()
        win.timeline.fit_to_project()
        win.statusBar().showMessage(tr("status.added_reference_audio", name=track.name))

    def load_audio_path(
        self,
        path: str | Path,
        *,
        track_id: str | None = None,
        mark_dirty: bool = True,
    ) -> None:
        win = self._window
        try:
            audio = self.load_audio_with_progress(Path(path))
        except AudioLoadCancelled:
            win.statusBar().showMessage(tr("status.audio_load_cancelled"))
            return
        self.apply_audio(audio, track_id=track_id, mark_dirty=mark_dirty)

    def apply_audio(
        self,
        audio: AudioData,
        *,
        track_id: str | None = None,
        mark_dirty: bool = True,
        rename: bool = True,
        persist_metadata: bool = True,
    ) -> None:
        win = self._window
        source = audio.path
        track = win.project.find_audio_track(track_id) if track_id else None
        if track is None:
            track = AudioTrack(
                id=new_id("audio"),
                name=source.stem,
                path=str(source),
                duration_ms=audio.duration_ms,
                sample_rate=audio.sample_rate,
            )
            win.project.audio_tracks.append(track)
        if persist_metadata:
            track.path = str(source)
            track.duration_ms = audio.duration_ms
            track.sample_rate = audio.sample_rate
        if rename:
            track.name = source.stem
        win.audios[track.id] = audio
        win.timeline.audio = win.audio
        win.timeline.audios = win.audios
        self.sync_audio_mix()
        if win.player.error:
            win.statusBar().showMessage(
                tr("status.audio_loaded_playback_disabled", error=win.player.error)
            )
        else:
            win.statusBar().showMessage(tr("status.loaded_file", name=source.name))
        win.timeline.refresh()
        win.timeline.fit_to_project()
        if mark_dirty:
            win.history.mark_dirty()
        win._update_title()
        win._update_time()

    # ----------------------------------------------------------------- tracks
    def active_audio_track(self) -> AudioTrack | None:
        win = self._window
        target = win.timeline.active_track
        if target is None or target[0] != "audio":
            return None
        if not 0 <= target[1] < len(win.project.audio_tracks):
            return None
        return win.project.audio_tracks[target[1]]

    def active_lyric_track(self) -> tuple[int, LyricTrack]:
        win = self._window
        active_id = win.timeline.active_track_id
        if active_id is not None:
            track = win.project.find_track(active_id)
            if track is not None:
                return win.project.lyric_tracks.index(track), track
        active = win.timeline.active_track
        if active is not None and active[0] == "lyric":
            index = active[1]
            if 0 <= index < len(win.project.lyric_tracks):
                return index, win.project.lyric_tracks[index]
        track = win.project.ensure_lyric_track()
        return win.project.lyric_tracks.index(track), track

    def edit_track_properties(
        self, target: tuple[TrackKind, int] | None = None
    ) -> None:
        win = self._window
        if target is None:
            target = win.timeline.active_track
        if target is None:
            win.statusBar().showMessage(tr("status.select_track"))
            return
        kind, index = target
        tracks = (
            win.project.audio_tracks if kind == "audio" else win.project.lyric_tracks
        )
        track: AudioTrack | LyricTrack | None = None
        if win.timeline.active_track_id is not None:
            for position, candidate in enumerate(tracks):
                if candidate.id == win.timeline.active_track_id:
                    track = candidate
                    index = position
                    break
        if track is None:
            if not 0 <= index < len(tracks):
                win.statusBar().showMessage(tr("status.track_missing"))
                return
            track = tracks[index]
        dialog = TrackPropertiesDialog(
            kind, track, index, win, win.project.iter_audio_leaves()
        )
        if not dialog.exec():
            return
        new_values = dialog.values()
        old_values = {field: getattr(track, field) for field in new_values}
        command = SetTrackPropertiesCommand(kind, track.id, old_values, new_values)
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            if win._tap_workspace is not None:
                win._tap_workspace.refresh_binding()
            win._project_edited()
            win.statusBar().showMessage(tr("status.updated_track", name=track.name))

    def add_lyric_track(self) -> None:
        win = self._window
        index = len(win.project.lyric_tracks)
        track = LyricTrack(
            id=new_id("track"),
            name=f"Lyrics {index + 1}",
            height=180.0,
        )
        command = AddLyricTrackCommand(track, index)
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            win.timeline.select_track("lyric", index)
            win._project_edited()
            win.statusBar().showMessage(tr("status.added_track", name=track.name))

    def remove_active_track(self) -> None:
        win = self._window
        target = win.timeline.active_track or ("lyric", 0)
        kind, index = target
        if kind == "audio":
            if not 0 <= index < len(win.project.audio_tracks):
                return
            track = win.project.audio_tracks[index]
            subtree = win.project.audio_subtree(track)
            subtree_ids = {item.id for item in subtree}
            affected = [
                lyric
                for lyric in win.project.lyric_tracks
                if lyric.align_audio_track_id in subtree_ids
            ]
            if affected and track.is_group:
                win.statusBar().showMessage(tr("status.group_has_bindings"))
                return
            if affected:
                answer = QMessageBox.question(
                    win,
                    tr("action.remove_track"),
                    tr("status.clear_binding_confirm"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
            command = RemoveAudioTrackCommand(track, index)
            if win.history.execute(command, win.project):
                for item in subtree:
                    win.audios.pop(item.id, None)
                win.timeline.audio = win.audio
                win.timeline.audios = win.audios
                self.sync_audio_mix()
                win.timeline.refresh()
                win.timeline.select_track("lyric", 0)
                win._project_edited()
                win.statusBar().showMessage(tr("status.removed_track", name=track.name))
            return
        self.remove_active_lyric_track()

    def remove_active_lyric_track(self) -> None:
        win = self._window
        if len(win.project.lyric_tracks) <= 1:
            win.statusBar().showMessage(tr("status.keep_one_lyric_track"))
            return
        index, track = self.active_lyric_track()
        if (
            win._tap_workspace is not None
            and win._tap_workspace.track is track
            and not win._close_tap_workspace()
        ):
            return
        command = RemoveLyricTrackCommand(track, index)
        if win.history.execute(command, win.project):
            win.timeline.clear_selection()
            win.timeline.refresh()
            win.timeline.select_track(
                "lyric", min(index, len(win.project.lyric_tracks) - 1)
            )
            win._project_edited()
            win.statusBar().showMessage(tr("status.removed_track", name=track.name))

    def ungroup_active_audio(self) -> None:
        win = self._window
        track = self.active_audio_track()
        if track is None:
            win.statusBar().showMessage(tr("status.select_audio_track"))
            return
        group = track
        if track.parent_id is not None:
            parent = win.project.find_audio_track(track.parent_id)
            if parent is not None:
                group = parent
        if not group.is_group:
            win.statusBar().showMessage(tr("status.select_audio_group"))
            return
        index = win.project.audio_tracks.index(group)
        command = UngroupAudioCommand(group.id)
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            if win.project.audio_tracks:
                win.timeline.select_track(
                    "audio", min(index, len(win.project.audio_tracks) - 1)
                )
            self.sync_audio_mix()
            win._project_edited()
            win.statusBar().showMessage(tr("status.ungrouped_audio", name=group.name))

    def move_active_track(self, delta: int) -> None:
        win = self._window
        target = win.timeline.active_track
        if target is None:
            return
        kind, index = target
        tracks = (
            win.project.audio_tracks if kind == "audio" else win.project.lyric_tracks
        )
        if kind == "audio" and any(
            track.is_group for track in win.project.audio_tracks
        ):
            win.statusBar().showMessage(tr("status.grouped_audio_move_unavailable"))
            return
        new_index = index + delta
        if not 0 <= new_index < len(tracks):
            return
        command = MoveTrackCommand(kind, index, new_index)
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            win.timeline.select_track(kind, new_index)
            win._project_edited()
            win.statusBar().showMessage(tr("status.moved_track"))

    # --------------------------------------------------------- lyrics & save
    def open_lyrics(self) -> None:
        win = self._window
        if not self.confirm_lyrics_discard():
            return
        path, _ = QFileDialog.getOpenFileName(
            win,
            tr("dialog.import_lyrics"),
            str(Path.cwd()),
            "Lyrics (*.lrc *.srt *.vtt *.txt);;All files (*)",
        )
        if not path:
            return
        try:
            self.load_lyrics_path(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.import_lyrics"), str(exc))

    def load_lyrics_path(self, path: str | Path) -> None:
        win = self._window
        target = Path(path)
        _index, active_track = self.active_lyric_track()
        if target.suffix.lower() == ".txt":
            draft = load_text_draft(target)
            if not win._replace_draft(active_track, draft):
                return
            win.statusBar().showMessage(
                tr("status.loaded_draft", count=len(draft.lines))
            )
            win.open_text_draft()
            return
        track, imported = import_into_project(
            win.project,
            target,
            track_id=active_track.id,
            track_name=active_track.name,
        )
        win.project.title = target.stem
        win.history = History()
        win._lyrics_dirty = True
        win.engine.reset_report()
        win.timeline.history = win.history
        win.timeline.set_project(win.project)
        win.history.mark_dirty()
        win._refresh_all()
        if imported.warnings:
            win.statusBar().showMessage(
                tr(
                    "status.loaded_lines_warnings",
                    count=len(track.lines),
                    warnings=len(imported.warnings),
                )
            )
        else:
            win.statusBar().showMessage(
                tr("status.loaded_lines", count=len(track.lines))
            )

    def _copy_audio_assets(self, target: Path) -> None:
        win = self._window
        project_dir = target.resolve().parent
        plan: list[tuple[AudioTrack, Path, Path, str]] = []
        current_paths = {
            track.path for track in win.project.iter_audio_leaves() if track.path
        }
        for track in win.project.iter_audio_leaves():
            if not track.path:
                continue
            source = self.audio_file_path(track.path).resolve()
            if not source.is_file():
                raise FileNotFoundError(tr("status.audio_asset_missing", path=source))
            try:
                relative_path = source.relative_to(project_dir)
                destination = source
            except ValueError:
                destination = (
                    project_dir / "audio" / f"{track.id}{source.suffix.lower()}"
                )
                relative_path = destination.relative_to(project_dir)
            plan.append((track, source, destination, relative_path.as_posix()))
        # 撤销/重做栈里可能还引用当前不在工程中的素材，例如分离后的源 mix。
        # 相对路径按原样复制，保证撤销后路径仍然可解析。
        history_copies: list[tuple[Path, Path]] = []
        for raw in win.history.referenced_asset_paths():
            if not raw or raw in current_paths:
                continue
            stored = Path(raw)
            if stored.is_absolute():
                continue
            destination = (project_dir / stored).resolve()
            if not destination.is_relative_to(project_dir):
                continue
            source = self.audio_file_path(raw).resolve()
            if source.is_file() and source != destination:
                history_copies.append((source, destination))
        # 所有源文件先校验，复制完成后再改内存里的路径；任何一步失败都不会
        # 留下半改写的 track.path。
        for _track, source, destination, _relative in plan:
            if source != destination:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        for source, destination in history_copies:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        for track, _source, _destination, relative in plan:
            track.path = relative

    def save_to(self, target: Path) -> bool:
        win = self._window
        old_paths = {track.id: track.path for track in win.project.audio_tracks}
        try:
            self._copy_audio_assets(target)
            win.project.save(target)
        except Exception as exc:  # noqa: BLE001
            for track in win.project.audio_tracks:
                if track.id in old_paths:
                    track.path = old_paths[track.id]
            QMessageBox.critical(win, tr("dialog.save_project_as"), str(exc))
            return False
        return True

    def save_project(self) -> bool:
        win = self._window
        if win.project_path is None:
            return self.save_project_as()
        if not self.save_to(win.project_path):
            return False
        win.history.mark_saved()
        if win._tap_workspace is not None:
            win._tap_workspace.mark_saved()
        win._lyrics_dirty = False
        win._draft_dirty = False
        win._update_title()
        win.statusBar().showMessage(tr("status.saved_file", name=win.project_path.name))
        return True

    def save_project_as(self) -> bool:
        win = self._window
        path, _ = QFileDialog.getSaveFileName(
            win,
            tr("dialog.save_project_as"),
            str(win.project_path or Path.cwd() / "project.json"),
            "karakara project (*.json)",
        )
        if not path:
            return False
        target = Path(path)
        if not self.save_to(target):
            return False
        win.project_path = target
        win.history.mark_saved()
        if win._tap_workspace is not None:
            win._tap_workspace.mark_saved()
        win._lyrics_dirty = False
        win._draft_dirty = False
        win._update_title()
        win.statusBar().showMessage(tr("status.saved_file", name=target.name))
        return True

    def export_lrc(self) -> None:
        win = self._window
        path, _ = QFileDialog.getSaveFileName(
            win,
            tr("dialog.export_lrc"),
            str(Path.cwd() / "lyrics.kara.lrc"),
            "LRC (*.lrc)",
        )
        if not path:
            return
        _index, track = self.active_lyric_track()
        try:
            write_lrc(win.project, path, track_id=track.id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.export_lrc"), str(exc))
            return
        win.statusBar().showMessage(tr("status.exported_file", name=Path(path).name))

    def export_all_lrc(self) -> None:
        win = self._window
        directory = QFileDialog.getExistingDirectory(
            win, tr("dialog.export_all"), str(Path.cwd())
        )
        if not directory:
            return
        try:
            written = export_lyric_tracks(win.project, directory)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.export_all"), str(exc))
            return
        win.statusBar().showMessage(tr("status.exported_tracks", count=len(written)))
