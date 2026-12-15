"""PySide6 主窗口、检查器和传输控制。"""

from __future__ import annotations

import copy
import shutil
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

import soundfile as sf
from karakara_core.reports import ProgressEvent, RunReport
from karakara_core.service import AlignResult
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from karakara_app.audio import (
    AudioData,
    AudioLoadCancelled,
    MultiAudioPlayer,
    PlaybackTrack,
    default_output_device,
    load_audio,
    output_device_key,
    output_devices,
)
from karakara_app.dialogs.align import AlignDialog
from karakara_app.dialogs.engine import EngineDialog
from karakara_app.dialogs.preferences import PreferencesDialog
from karakara_app.dialogs.report import ReportDialog
from karakara_app.dialogs.separate import SeparateDialog
from karakara_app.dialogs.track_properties import TrackPropertiesDialog
from karakara_app.engine.launcher import (
    EngineLaunchCancelled,
    EngineLauncher,
    EngineSession,
)
from karakara_app.engine.settings import AlignSettings, SeparateSettings
from karakara_app.i18n import current_language, set_language, tr
from karakara_app.lrc import (
    PLACEHOLDER_LINE_MS,
    export_lyric_tracks,
    import_into_project,
    lines_from_lyrics,
    load_text_draft,
    project_to_lyrics,
    text_to_draft,
    write_lrc,
)
from karakara_app.model import (
    AddAudioTrackCommand,
    AddLyricTrackCommand,
    AudioTrack,
    History,
    LyricLine,
    LyricTrack,
    MoveTrackCommand,
    Project,
    RemoveAudioTrackCommand,
    RemoveLyricTrackCommand,
    ReplaceLinesCommand,
    ReplaceWordsCommand,
    SeparateAudioCommand,
    SetLineBoundaryCommand,
    SetLockedCommand,
    SetLyricAudioBindingCommand,
    SetTrackPropertiesCommand,
    SetWordBoundaryCommand,
    ShiftLineCommand,
    ShiftWordCommand,
    TextDraft,
    TrackKind,
    UngroupAudioCommand,
    Word,
    merge_words,
    new_id,
    split_line_into_words,
    split_word,
    touches_lyrics,
)
from karakara_app.preferences import Preferences
from karakara_app.theme import (
    ACCENT,
    BG,
    HIGHLIGHT,
    MUTED,
    PANEL,
    PANEL_ALT,
    RULER,
    SELECTED,
    TEXT,
    TOOLTIP_BG,
    TOOLTIP_BORDER,
)
from karakara_app.ui.preview import LyricsPreview
from karakara_app.ui.tap_workspace import TapWorkspace
from karakara_app.ui.timeline import Selection, TimelineWidget
from karakara_app.workers.align import AlignFailure, AlignWorker
from karakara_app.workers.separate import SeparateWorker

APP_NAME = "karakara"
PLAYBACK_TIMER_MS = 33
MIN_WORDS_TO_MERGE = 2


def _format_ms(value: float) -> str:
    value = max(0, round(value))
    minutes, remainder = divmod(value, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def apply_dark_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(PANEL))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(PANEL_ALT))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(TOOLTIP_BG))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(RULER))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(HIGHLIGHT))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(SELECTED))
    app.setPalette(palette)
    app.setStyleSheet(
        f"QToolTip {{ color: {TEXT}; background: {TOOLTIP_BG};"
        f" border: 1px solid {TOOLTIP_BORDER}; }}"
        "QPushButton { padding: 5px 9px; }"
        f"QListWidget {{ border: 1px solid {RULER}; }}"
    )


class _LaunchCancel:
    """跨线程取消引擎启动的轻量令牌。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()


class _EngineLaunchThread(QThread):
    """在后台线程调用 EngineLauncher.ensure_running，不阻塞 Qt 主线程。"""

    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        launcher: EngineLauncher,
        url: str,
        existing: EngineSession | None,
        cancel: _LaunchCancel,
    ) -> None:
        super().__init__(None)
        self._launcher = launcher
        self._url = url
        self._existing = existing
        self._cancel = cancel

    def run(self) -> None:
        try:
            session = self._launcher.ensure_running(
                self._url,
                existing=self._existing,
                cancel=self._cancel,
            )
        except BaseException as exc:  # noqa: BLE001 - 经信号回传主线程处理
            self.failed.emit(exc)
            return
        if self._cancel.is_cancelled():
            if session.owned and session is not self._existing:
                try:
                    self._launcher.close(session)
                except Exception:  # noqa: BLE001 - 取消收尾不再外抛
                    pass
            self.failed.emit(EngineLaunchCancelled("启动 engine 已取消"))
            return
        self.succeeded.emit(session)


_ACTIVE_LAUNCH_THREADS: set[_EngineLaunchThread] = set()


class MainWindow(QMainWindow):
    def __init__(
        self,
        project: Project | None = None,
        *,
        audio: AudioData | None = None,
        project_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.project = project or Project.empty()
        self.project_path = project_path
        self.history = History()
        self.audios: dict[str, AudioData] = {}
        self.player = MultiAudioPlayer()
        self._settings = QSettings("karakara", "karakara")
        self.preferences = Preferences.load(self._settings)
        self.timeline = TimelineWidget(self.project, self.history, audio)
        self.timeline.set_preferences(self.preferences)
        self._current_line_id: str | None = None
        self._current_word_id: str | None = None
        self._align_thread: QThread | None = None
        self._align_worker: AlignWorker | None = None
        self._align_progress: QProgressDialog | None = None
        self._align_track_id: str | None = None
        self._last_align_settings = AlignSettings()
        self._separate_thread: QThread | None = None
        self._separate_worker: SeparateWorker | None = None
        self._separate_progress: QProgressDialog | None = None
        self._separate_source_id: str | None = None
        self._last_separate_settings = SeparateSettings()
        self.last_report: RunReport | None = None
        self._lyrics_dirty = False
        self._draft_dirty = False
        self._tap_workspace: TapWorkspace | None = None
        self._shutting_down = False
        self._engine_launcher = EngineLauncher()
        self._engine_session: EngineSession | None = None
        self._engine_launch_thread: _EngineLaunchThread | None = None
        self._engine_launch_cancel: _LaunchCancel | None = None
        self._engine_launch_progress: QProgressDialog | None = None
        self._engine_status_key = "engine.status_not_started"
        self._action_keys: list[tuple[QAction, str]] = []
        self._language_actions: dict[str, QAction] = {}
        # audio 是派生值，唯一 owner 是 audios + project.audio_tracks。
        self._build_actions()
        self._build_ui()
        self._connect()
        if audio is not None:
            self._apply_audio(audio)
        self._refresh_all()
        self._timer = QTimer(self)
        self._timer.setInterval(PLAYBACK_TIMER_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _primary_audio_track(self) -> AudioTrack | None:
        return self.project.primary_audio_track()

    @property
    def audio(self) -> AudioData | None:
        track = self._primary_audio_track()
        return None if track is None else self.audios.get(track.id)

    # ----------------------------------------------------------------- actions
    def _action(
        self,
        key: str,
        *,
        shortcut: str | None = None,
        slot: Callable[[], object] | None = None,
        checkable: bool = False,
    ) -> QAction:
        action = QAction(tr(key), self)
        self._action_keys.append((action, key))
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if checkable:
            action.setCheckable(True)
        if slot is not None:
            action.triggered.connect(lambda _checked=False, callback=slot: callback())
        return action

    def _build_actions(self) -> None:
        self.action_open_project = self._action(
            "action.open_project", shortcut="Ctrl+O", slot=self.open_project
        )
        self.action_open_audio = self._action(
            "action.import_audio", shortcut="Ctrl+Shift+A", slot=self.open_audio
        )
        self.action_open_reference = self._action(
            "action.import_reference_audio", slot=self.open_reference_audio
        )
        self.action_open_lyrics = self._action(
            "action.import_lyrics", shortcut="Ctrl+Shift+L", slot=self.open_lyrics
        )
        self.action_paste_lyrics = self._action(
            "action.paste_lyrics", shortcut="Ctrl+Shift+V", slot=self.paste_lyrics
        )
        self.action_save_project = self._action(
            "action.save_project", shortcut="Ctrl+S", slot=self.save_project
        )
        self.action_save_project_as = self._action(
            "action.save_project_as", shortcut="Ctrl+Shift+S", slot=self.save_project_as
        )
        self.action_export_lrc = self._action(
            "action.export_lrc", shortcut="Ctrl+E", slot=self.export_lrc
        )
        self.action_export_all_lrc = self._action(
            "action.export_all_lrc", slot=self.export_all_lrc
        )
        self.action_quit = self._action(
            "action.quit", shortcut="Ctrl+Q", slot=self.close
        )
        self.action_undo = self._action(
            "action.undo", shortcut="Ctrl+Z", slot=self.undo
        )
        self.action_redo = self._action(
            "action.redo", shortcut="Ctrl+Shift+Z", slot=self.redo
        )
        self.action_preferences = self._action(
            "action.preferences", shortcut="Ctrl+,", slot=self.open_preferences
        )
        self.action_add_lyric_track = self._action(
            "action.add_lyric_track", slot=self.add_lyric_track
        )
        self.action_remove_lyric_track = self._action(
            "action.remove_track", slot=self.remove_active_track
        )
        self.action_move_track_up = self._action(
            "action.move_track_up",
            shortcut="Ctrl+Alt+Up",
            slot=lambda: self.move_active_track(-1),
        )
        self.action_move_track_down = self._action(
            "action.move_track_down",
            shortcut="Ctrl+Alt+Down",
            slot=lambda: self.move_active_track(1),
        )
        self.action_track_properties = self._action(
            "action.track_properties",
            shortcut="Ctrl+Alt+P",
            slot=self.edit_track_properties,
        )
        self.action_separate_audio = self._action(
            "action.separate_audio", slot=self.open_separate_audio
        )
        self.action_ungroup_audio = self._action(
            "action.ungroup_audio", slot=self.ungroup_active_audio
        )
        self.action_play = self._action(
            "action.play", shortcut="Space", slot=self.toggle_play
        )
        self.action_stop = self._action("action.stop", slot=self.stop)
        self.action_fit = self._action(
            "action.fit", shortcut="F", slot=self.timeline.fit_to_project
        )
        self.action_set_start = self._action(
            "action.set_start", shortcut="T", slot=self._set_start
        )
        self.action_set_end = self._action(
            "action.set_end", shortcut="Shift+T", slot=self._set_end
        )
        self.action_lock = self._action("action.lock", slot=self.toggle_lock)
        self.action_add_line = self._action(
            "action.add_line", shortcut="Ctrl+Alt+N", slot=self.add_line
        )
        self.action_split_line = self._action(
            "action.split_line", shortcut="Ctrl+Alt+S", slot=self.split_selected_line
        )
        self.action_merge_line = self._action(
            "action.merge_line", shortcut="Ctrl+Alt+J", slot=self.merge_selected_line
        )
        self.action_delete_line = self._action(
            "action.delete_line",
            shortcut="Ctrl+Alt+Delete",
            slot=self.delete_selected_line,
        )
        self.action_edit_line = self._action(
            "action.edit_line", shortcut="F3", slot=self.edit_selected_line_text
        )
        self.action_text_draft = self._action(
            "action.text_draft", slot=self.open_text_draft
        )
        self.action_split_line_words = self._action(
            "action.split_line_words",
            shortcut="Ctrl+Alt+W",
            slot=self.split_selected_line_into_words,
        )
        self.action_split_word = self._action(
            "action.split_word",
            shortcut="Ctrl+Alt+Return",
            slot=self.split_selected_word,
        )
        self.action_merge_word = self._action(
            "action.merge_word",
            shortcut="Ctrl+Alt+M",
            slot=self.merge_selected_word,
        )
        self.action_delete_word = self._action(
            "action.delete_word",
            shortcut="Ctrl+Delete",
            slot=self.delete_selected_word,
        )
        self.action_edit_word = self._action(
            "action.edit_word",
            shortcut="F2",
            slot=self.edit_selected_word_text,
        )
        self.action_align = self._action(
            "action.align_all", shortcut="Ctrl+Return", slot=self.open_align_dialog
        )
        self.action_align_selected = self._action(
            "action.align_selected",
            shortcut="Ctrl+Shift+Return",
            slot=self.align_selected,
        )
        self.action_report = self._action(
            "action.show_report", shortcut="Ctrl+R", slot=self.show_last_report
        )
        self.action_report.setEnabled(False)
        self.action_engine_instances = self._action(
            "action.engine_instances", slot=self.open_engine_instances
        )

        file_menu = self.file_menu = self.menuBar().addMenu(tr("menu.file"))
        file_menu.addAction(self.action_open_project)
        file_menu.addAction(self.action_open_audio)
        file_menu.addAction(self.action_open_lyrics)
        file_menu.addAction(self.action_paste_lyrics)
        file_menu.addSeparator()
        file_menu.addAction(self.action_save_project)
        file_menu.addAction(self.action_save_project_as)
        file_menu.addAction(self.action_export_lrc)
        file_menu.addAction(self.action_export_all_lrc)
        file_menu.addSeparator()
        file_menu.addAction(self.action_quit)

        edit_menu = self.edit_menu = self.menuBar().addMenu(tr("menu.edit"))
        edit_menu.addAction(self.action_undo)
        edit_menu.addAction(self.action_redo)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_preferences)

        track_menu = self.track_menu = self.menuBar().addMenu(tr("menu.track"))
        track_menu.addAction(self.action_open_reference)
        track_menu.addSeparator()
        track_menu.addAction(self.action_add_lyric_track)
        track_menu.addAction(self.action_remove_lyric_track)
        track_menu.addSeparator()
        track_menu.addAction(self.action_move_track_up)
        track_menu.addAction(self.action_move_track_down)
        track_menu.addSeparator()
        track_menu.addAction(self.action_separate_audio)
        track_menu.addAction(self.action_ungroup_audio)
        track_menu.addSeparator()
        track_menu.addAction(self.action_track_properties)

        timing_menu = self.timing_menu = self.menuBar().addMenu(tr("menu.timing"))
        timing_menu.addAction(self.action_align)
        timing_menu.addAction(self.action_align_selected)
        timing_menu.addAction(self.action_report)
        timing_menu.addSeparator()
        timing_menu.addAction(self.action_set_start)
        timing_menu.addAction(self.action_set_end)
        timing_menu.addAction(self.action_lock)
        timing_menu.addSeparator()
        timing_menu.addAction(self.action_add_line)
        timing_menu.addAction(self.action_split_line)
        timing_menu.addAction(self.action_merge_line)
        timing_menu.addAction(self.action_delete_line)
        timing_menu.addAction(self.action_edit_line)
        timing_menu.addSeparator()
        timing_menu.addAction(self.action_text_draft)
        word_menu = self.word_menu = timing_menu.addMenu(tr("menu.word"))
        word_menu.addAction(self.action_split_line_words)
        word_menu.addAction(self.action_split_word)
        word_menu.addAction(self.action_merge_word)
        word_menu.addAction(self.action_delete_word)
        word_menu.addAction(self.action_edit_word)

        view_menu = self.view_menu = self.menuBar().addMenu(tr("menu.view"))
        view_menu.addAction(self.action_fit)

        engine_menu = self.engine_menu = self.menuBar().addMenu(tr("menu.engine"))
        engine_menu.addAction(self.action_engine_instances)

        self.language_menu = self.menuBar().addMenu(tr("menu.language"))
        for code, key in (("en", "language.english"), ("zh", "language.chinese")):
            action = self._action(key, checkable=True)
            action.setChecked(current_language() == code)
            action.triggered.connect(
                lambda _checked, language=code: self.set_ui_language(language)
            )
            self._language_actions[code] = action
            self.language_menu.addAction(action)

    def _set_start(self) -> None:
        self.set_boundary("start_ms")

    def _set_end(self) -> None:
        self.set_boundary("end_ms")

    def _build_ui(self) -> None:
        toolbar = self.toolbar = QToolBar(tr("ui.transport"), self)
        toolbar.setMovable(False)
        toolbar.addAction(self.action_play)
        toolbar.addAction(self.action_stop)
        toolbar.addSeparator()
        self.time_label = QLabel("00:00.000 / 00:00.000")
        self.time_label.setMinimumWidth(190)
        toolbar.addWidget(self.time_label)
        toolbar.addSeparator()
        self.output_label = QLabel(tr("ui.output"))
        toolbar.addWidget(self.output_label)
        self.output_combo = QComboBox()
        self.output_combo.setMinimumWidth(220)
        self.output_combo.setToolTip("Audio output device")
        self._populate_output_devices()
        self.output_combo.currentIndexChanged.connect(self._output_changed)
        toolbar.addWidget(self.output_combo)
        toolbar.addSeparator()
        toolbar.addAction(self.action_fit)
        toolbar.addSeparator()
        toolbar.addAction(self.action_align)
        toolbar.addAction(self.action_report)
        self.addToolBar(toolbar)

        self.preview = LyricsPreview(self.project, self)
        self.preview.set_active_track(self.timeline.active_track)
        self.left_splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.left_splitter.addWidget(self.timeline)
        self.left_splitter.addWidget(self.preview)
        self.left_splitter.setStretchFactor(0, 1)
        self.left_splitter.setStretchFactor(1, 0)
        self.left_splitter.setSizes([650, 170])

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.addWidget(self.left_splitter)
        self.splitter.addWidget(self._build_inspector())
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([1_000, 300])
        self.setCentralWidget(self.splitter)
        self.resize(1_500, 900)

        self.btn_engine_status = QPushButton(tr(self._engine_status_key), self)
        self.btn_engine_status.setFlat(True)
        self.btn_engine_status.clicked.connect(self.open_engine_instances)
        self.statusBar().addPermanentWidget(self.btn_engine_status)
        self.statusBar().showMessage(tr("ui.hint_start"))

    def set_ui_language(self, language: str) -> None:
        set_language(language)
        for code, action in self._language_actions.items():
            action.setChecked(code == current_language())
        self.retranslate_ui()
        self.statusBar().showMessage(
            tr(
                "status.language_switched",
                language=tr(f"language.{current_language()}"),
            )
        )

    def _update_nudge_labels(self) -> None:
        step = self.preferences.nudge_step_ms
        self.btn_minus.setText(f"-{step:.0f}ms")
        self.btn_plus.setText(f"+{step:.0f}ms")

    def open_preferences(self) -> None:
        dialog = PreferencesDialog(self, self.preferences)
        if dialog.exec():
            self._apply_preferences(dialog.preferences())

    def _apply_preferences(self, preferences: Preferences) -> None:
        self.preferences = preferences
        preferences.save(self._settings)
        self.timeline.set_preferences(preferences)
        if self._tap_workspace is not None:
            self._tap_workspace.refresh_shortcuts()
        self._update_nudge_labels()
        self.statusBar().showMessage(tr("status.preferences_saved"))

    def retranslate_ui(self) -> None:
        self._set_engine_status_key(self._engine_status_key)
        for action, key in self._action_keys:
            if action is self.action_play:
                action.setText(
                    tr("action.pause") if self.player.is_playing else tr("action.play")
                )
            else:
                action.setText(tr(key))
        for menu, key in (
            (self.file_menu, "menu.file"),
            (self.edit_menu, "menu.edit"),
            (self.track_menu, "menu.track"),
            (self.timing_menu, "menu.timing"),
            (self.word_menu, "menu.word"),
            (self.view_menu, "menu.view"),
            (self.engine_menu, "menu.engine"),
            (self.language_menu, "menu.language"),
        ):
            menu.setTitle(tr(key))
        self.toolbar.setWindowTitle(tr("ui.transport"))
        self.output_label.setText(tr("ui.output"))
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
        self._update_inspector()
        self._update_preview()
        self.timeline.update()

    def _populate_output_devices(self) -> None:
        try:
            devices = output_devices()
        except Exception as exc:  # noqa: BLE001
            devices = []
            self.statusBar().showMessage(
                tr("status.audio_devices_unavailable", error=exc)
            )
        saved_key = self._settings.value("audio/output_device_key", "")
        default_index = default_output_device()
        self.output_combo.blockSignals(True)
        for device in devices:
            self.output_combo.addItem(
                f"{device.name}  [{device.hostapi}]", device.index
            )
        if devices:
            target = default_index
            if isinstance(saved_key, str):
                for device in devices:
                    if output_device_key(device) == saved_key:
                        target = device.index
                        break
            position = self.output_combo.findData(target)
            if position < 0:
                position = 0
            self.output_combo.setCurrentIndex(position)
            self.player.set_device(int(self.output_combo.currentData()))
        else:
            self.output_combo.addItem(tr("status.no_output_device"), None)
            self.output_combo.setEnabled(False)
            self.player.set_device(None)
        self.output_combo.blockSignals(False)

    def _current_output_key(self) -> str | None:
        data = self.output_combo.currentData()
        if data is None:
            return None
        for device in output_devices():
            if device.index == data:
                return output_device_key(device)
        return None

    def _output_changed(self, _index: int) -> None:
        data = self.output_combo.currentData()
        device = int(data) if data is not None else None
        key = self._current_output_key()
        self._settings.setValue("audio/output_device_key", key or "")
        self.player.set_device(device)
        if self.player.error:
            self.statusBar().showMessage(
                tr("status.output_device_unavailable", error=self.player.error)
            )
        elif self.audio is not None:
            self.statusBar().showMessage(
                tr("status.output", name=self.output_combo.currentText())
            )

    def _build_inspector(self) -> QWidget:
        panel = QWidget(self)
        panel.setMinimumWidth(280)
        panel.setMaximumWidth(360)
        layout = QVBoxLayout(panel)
        title = self.inspector_title = QLabel(tr("ui.inspector"))
        title.setStyleSheet("font-weight: 600; font-size: 14px;")
        layout.addWidget(title)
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
        self._update_nudge_labels()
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

        words_title = self.words_title = QLabel(tr("ui.words"))
        words_title.setStyleSheet(f"color: {MUTED}; margin-top: 8px;")
        layout.addWidget(words_title)
        self.word_list = QListWidget()
        layout.addWidget(self.word_list, 1)
        self.btn_start.clicked.connect(lambda: self.set_boundary("start_ms"))
        self.btn_end.clicked.connect(lambda: self.set_boundary("end_ms"))
        self.btn_minus.clicked.connect(
            lambda: self.nudge(-self.preferences.nudge_step_ms)
        )
        self.btn_plus.clicked.connect(
            lambda: self.nudge(self.preferences.nudge_step_ms)
        )
        self.btn_lock.clicked.connect(self.toggle_lock)
        self.btn_split.clicked.connect(self.split_selected_word)
        self.btn_merge.clicked.connect(self.merge_selected_word)
        self.btn_delete.clicked.connect(self.delete_selected_word)
        self.btn_edit.clicked.connect(self.edit_selected_word_text)
        self.word_list.itemClicked.connect(self._word_clicked)
        return panel

    def _connect(self) -> None:
        self.timeline.selection_changed.connect(self._selection_changed)
        self.timeline.track_properties_requested.connect(self.edit_track_properties)
        self.timeline.seek_requested.connect(self.seek)
        self.timeline.play_toggle_requested.connect(self.toggle_play)
        self.timeline.project_edited.connect(self._project_edited)
        self.timeline.status_message.connect(self.statusBar().showMessage)
        self.timeline.track_selected.connect(self._track_selected)
        self.timeline.line_edit_requested.connect(self._edit_line_from_timeline)
        self.timeline.word_edit_requested.connect(self._edit_word_from_timeline)

    # ------------------------------------------------------------------- state
    def _update_preview(self) -> None:
        self.preview.set_project(self.project)
        self.preview.set_position(self.timeline.playhead_ms)
        self.preview.set_active_track(self.timeline.active_track)

    def _refresh_all(self) -> None:
        self.timeline.refresh()
        self._update_title()
        self._update_inspector()
        self._update_time()
        self._update_preview()

    @property
    def last_align_settings(self) -> AlignSettings:
        return self._last_align_settings

    def _update_title(self) -> None:
        mask = " *" if (self.history.dirty or self._draft_dirty) else ""
        name = self.project_path.name if self.project_path else self.project.title
        self.setWindowTitle(f"{name}{mask} - {APP_NAME}")

    def _update_time(self) -> None:
        duration = self.project.duration_ms()
        current = self.timeline.playhead_ms
        self.time_label.setText(f"{_format_ms(current)} / {_format_ms(duration)}")

    def _tick(self) -> None:
        if self.player.is_playing:
            self.timeline.set_playhead(self.player.position_ms(), ensure_visible=True)
            self._update_time()
            self.action_play.setText(tr("action.pause"))
        else:
            self.action_play.setText(tr("action.play"))
        self.preview.set_position(self.timeline.playhead_ms)

    def _selection_changed(self, selection: Selection | None) -> None:
        self._current_line_id = selection.line_id if selection is not None else None
        self._current_word_id = selection.word_id if selection is not None else None
        self._update_inspector()
        self._update_preview()

    def _track_selected(self, track: object) -> None:
        if isinstance(track, tuple):
            self.preview.set_active_track(track)
        self._update_preview()

    def _edit_line_from_timeline(self, line_id: str) -> None:
        self.timeline.select_line(line_id)
        self.edit_selected_line_text()

    def _edit_word_from_timeline(self, line_id: str, word_id: str) -> None:
        self.timeline.select_word(line_id, word_id)
        self.edit_selected_word_text()

    def _update_inspector(self) -> None:
        line = self.timeline.selected_line()
        word = self.timeline.selected_word()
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
        ):
            button.setEnabled(not target.locked)
        self.btn_lock.setEnabled(True)
        for button in (
            self.btn_split,
            self.btn_merge,
            self.btn_delete,
            self.btn_edit,
        ):
            button.setEnabled(not target.locked)
        if line is not None:
            self.inspector_line.setText(line.text)
        else:
            self.inspector_line.setText("")
        self.inspector_time.setText(
            f"{_format_ms(target.start_ms)} -> {_format_ms(target.end_ms)}"
            f"  ({target.end_ms - target.start_ms:.0f}ms)"
            + ("  [locked]" if target.locked else "")
        )
        blocker = QSignalBlocker(self.word_list)
        self.word_list.clear()
        if line is not None:
            for word_item in line.words:
                item = QListWidgetItem(
                    f"{_format_ms(word_item.start_ms)}  {word_item.text}"
                )
                item.setData(Qt.ItemDataRole.UserRole, word_item.id)
                if word is not None and word_item.id == word.id:
                    item.setSelected(True)
                self.word_list.addItem(item)
        del blocker

    def _word_clicked(self, item: QListWidgetItem) -> None:
        if self._current_line_id is None:
            return
        word_id = item.data(Qt.ItemDataRole.UserRole)
        self.timeline.select_word(self._current_line_id, str(word_id))

    def _sync_audio_mix(self) -> None:
        playback: list[PlaybackTrack] = []
        for track in self.project.iter_audio_leaves():
            audio = self.audios.get(track.id)
            if audio is None or not self.project.audio_effective_enabled(track):
                continue
            playback.append(
                PlaybackTrack(
                    track_id=track.id,
                    audio=audio,
                    gain=track.gain,
                    offset_ms=track.offset_ms,
                )
            )
        self.player.set_tracks(playback)

    def _ensure_audios(self) -> None:
        valid_ids = {track.id for track in self.project.audio_tracks}
        self.audios = {
            track_id: audio
            for track_id, audio in self.audios.items()
            if track_id in valid_ids
        }
        for track in self.project.iter_audio_leaves():
            if track.id in self.audios or not track.path:
                continue
            try:
                self.audios[track.id] = self._load_audio_with_progress(
                    self._audio_file_path(track.path)
                )
            except AudioLoadCancelled:
                self.statusBar().showMessage(tr("status.audio_load_cancelled"))
                break
            except Exception as exc:  # noqa: BLE001
                self.statusBar().showMessage(
                    tr("status.track_not_loaded", name=track.name, error=exc)
                )
        self.timeline.audio = self.audio
        self.timeline.audios = self.audios
        self._sync_audio_mix()

    def _load_audio_with_progress(self, path: Path) -> AudioData:
        label = tr("status.loading_audio", name=path.name)
        progress = QProgressDialog(label, tr("action.cancel"), 0, 100, self)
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

    def _audio_file_path(self, stored_path: str) -> Path:
        """工程里的音频路径：相对路径按工程文件所在目录解析。"""
        path = Path(stored_path)
        if path.is_absolute() or self.project_path is None:
            return path
        return self.project_path.parent / path

    def _project_edited(self) -> None:
        if touches_lyrics(self.history.last_command):
            self._lyrics_dirty = True
        self._sync_audio_mix()
        self._update_title()
        self._update_inspector()
        self._update_preview()
        self.timeline.update()

    # -------------------------------------------------------------------- file
    def _ask_discard(self) -> bool:
        answer = QMessageBox.question(
            self,
            "Unsaved changes",
            "Save changes before continuing?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_project()
        return answer == QMessageBox.StandardButton.Discard

    def _confirm_discard(self) -> bool:
        return (
            True
            if not (self.history.dirty or self._draft_dirty)
            else self._ask_discard()
        )

    def _confirm_lyrics_discard(self) -> bool:
        # 加载 LRC 只替换歌词，不丢 audio；只有歌词本身有未保存修改时才值得打断。
        return True if not self._lyrics_dirty else self._ask_discard()

    def open_project(self) -> None:
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.open_project"),
            str(Path.cwd()),
            "karakara project (*.json)",
        )
        if not path:
            return
        self.load_project_path(Path(path))

    def load_project_path(self, path: Path) -> None:
        try:
            project = Project.load(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.open_project"), str(exc))
            return
        if not self._close_tap_workspace():
            return
        self.project = project
        self.project_path = project.path
        self.history = History()
        self._lyrics_dirty = False
        self._draft_dirty = False
        self.last_report = None
        self._align_track_id = None
        self.action_report.setEnabled(False)
        self.timeline.history = self.history
        self.timeline.set_project(project)
        self.audios = {}
        self.timeline.audio = None
        self.timeline.audios = {}
        self.player.close()
        for track in project.audio_tracks:
            if not track.path:
                continue
            try:
                audio = self._load_audio_with_progress(
                    self._audio_file_path(track.path)
                )
            except AudioLoadCancelled:
                self.statusBar().showMessage(tr("status.audio_load_cancelled"))
                break
            except Exception as exc:  # noqa: BLE001
                self.statusBar().showMessage(
                    tr("status.track_not_loaded", name=track.name, error=exc)
                )
                continue
            self._apply_audio(
                audio,
                track_id=track.id,
                mark_dirty=False,
                rename=False,
                persist_metadata=False,
            )
        self._refresh_all()
        self.seek(0.0)

    def open_audio(self) -> None:
        # 打开音频不会清掉歌词；即使歌词有未保存修改，也不该在这里打断。
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.import_audio"),
            str(Path.cwd()),
            "Audio (*.wav *.flac *.mp3 *.ogg);;All files (*)",
        )
        if not path:
            return
        try:
            self._load_audio_path(Path(path))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.import_audio"), str(exc))

    def _active_audio_track(self) -> AudioTrack | None:
        target = self.timeline.active_track
        if target is None or target[0] != "audio":
            return None
        if not 0 <= target[1] < len(self.project.audio_tracks):
            return None
        return self.project.audio_tracks[target[1]]

    def open_separate_audio(self) -> None:
        if self._separate_thread is not None:
            self.statusBar().showMessage(tr("status.separation_running"))
            return
        track = self._active_audio_track()
        if track is None:
            self.statusBar().showMessage(tr("status.select_audio_track"))
            return
        if track.is_group:
            self.statusBar().showMessage(tr("status.select_leaf_audio"))
            return
        if track.parent_id is not None:
            self.statusBar().showMessage(tr("status.cannot_separate_child"))
            return
        if self.project_path is None and not self.save_project_as():
            return
        if self.project_path is None:
            return
        dialog = SeparateDialog(self, self._last_separate_settings)
        if not dialog.exec():
            return
        settings = replace(
            dialog.settings(),
            engine_url=self._last_align_settings.engine_url,
        )
        self._last_separate_settings = settings
        source = self._audio_file_path(track.path)
        if not source.is_file():
            QMessageBox.critical(
                self, tr("dialog.separate_audio"), tr("status.audio_missing")
            )
            return
        dest = self.project_path.parent / "stems" / track.id
        if dest.exists() and any(dest.iterdir()):
            answer = QMessageBox.question(
                self,
                tr("dialog.separate_audio"),
                tr("status.overwrite_stems"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            shutil.rmtree(dest)
        self._start_separation(source, dest, settings, track.id)

    def _start_separation(
        self,
        source: Path,
        dest: Path,
        settings: SeparateSettings,
        source_id: str,
    ) -> None:
        def _launch(session: EngineSession) -> None:
            effective = replace(settings, engine_url=session.base_url)
            thread = QThread(self)
            worker = SeparateWorker(source, dest, effective)
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.finished.connect(self._on_separate_finished)
            worker.failed.connect(self._on_separate_failed)
            worker.finished.connect(thread.quit)
            worker.failed.connect(thread.quit)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(self._on_separate_thread_finished)
            self._separate_thread = thread
            self._separate_worker = worker
            self._separate_source_id = source_id
            progress = QProgressDialog(
                tr("status.separating_audio", name=source.name),
                "",
                0,
                0,
                self,
            )
            progress.setWindowTitle(tr("dialog.separate_audio"))
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setCancelButton(None)
            progress.setMinimumDuration(0)
            progress.show()
            self._separate_progress = progress
            thread.start()

        self._ensure_engine_async(settings.engine_url, _launch)

    def _close_separate_progress(self) -> None:
        if self._separate_progress is not None:
            self._separate_progress.close()
            self._separate_progress = None

    def _rebind_lyric_after_separation(
        self, lyric: LyricTrack, children: list[AudioTrack]
    ) -> None:
        if not children:
            return
        names = [child.name for child in children]
        default = next(
            (
                index
                for index, child in enumerate(children)
                if child.stem_type == "vocals"
            ),
            0,
        )
        name, accepted = QInputDialog.getItem(
            self,
            tr("dialog.separate_audio"),
            tr("dialog.rebind_lyric_prompt", name=lyric.name),
            names,
            default,
            False,
        )
        if not accepted:
            self.statusBar().showMessage(
                tr("status.lyric_still_unbound", name=lyric.name)
            )
            return
        chosen = children[names.index(name)]
        command = SetLyricAudioBindingCommand(lyric.id, None, chosen.id)
        self.history.execute(command, self.project)

    def _on_separate_finished(self, stems: object) -> None:
        self._close_separate_progress()
        if not isinstance(stems, dict) or self._separate_source_id is None:
            self._on_separate_failed(tr("status.invalid_separator_result"))
            return
        source = self.project.find_audio_track(self._separate_source_id)
        if source is None or self.project_path is None:
            return
        project_dir = self.project_path.parent
        children: list[AudioTrack] = []
        order = {"vocals": 0, "drums": 1, "bass": 2, "other": 3}
        for name, raw_path in sorted(
            stems.items(), key=lambda item: order.get(str(item[0]), 99)
        ):
            path = Path(str(raw_path)).resolve()
            try:
                info = sf.info(path)
            except Exception as exc:  # noqa: BLE001
                self._on_separate_failed(str(exc))
                return
            try:
                stored = path.relative_to(project_dir).as_posix()
            except ValueError:
                stored = str(path)
            stem_name = str(name)
            children.append(
                AudioTrack(
                    id=new_id("audio"),
                    name=stem_name,
                    path=stored,
                    duration_ms=info.frames / info.samplerate * 1000.0,
                    sample_rate=info.samplerate,
                    parent_id=source.id,
                    stem_type=stem_name
                    if stem_name in ("vocals", "drums", "bass", "other")
                    else None,
                    height=90.0,
                )
            )
        command = SeparateAudioCommand(source.id, children)
        bound_lyrics = [
            lyric.id
            for lyric in self.project.lyric_tracks
            if lyric.align_audio_track_id == source.id
        ]
        try:
            if not self.history.execute(command, self.project):
                return
        except Exception as exc:  # noqa: BLE001
            self._on_separate_failed(str(exc))
            return
        for lyric_id in bound_lyrics:
            lyric = self.project.find_track(lyric_id)
            if lyric is not None:
                self._rebind_lyric_after_separation(lyric, children)
        self._ensure_audios()
        self.timeline.refresh()
        index = self.project.audio_tracks.index(source)
        self.timeline.select_track("audio", index)
        self._project_edited()
        self.statusBar().showMessage(
            tr("status.separated_audio", name=source.name, count=len(children))
        )

    def _on_separate_failed(self, message: str) -> None:
        self._close_separate_progress()
        self._separate_source_id = None
        QMessageBox.critical(self, tr("dialog.separate_audio"), message)

    def _on_separate_thread_finished(self) -> None:
        self._close_separate_progress()
        self._separate_thread = None
        self._separate_worker = None
        self._separate_source_id = None

    def open_reference_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.import_reference_audio"),
            str(Path.cwd()),
            "Audio (*.wav *.flac *.mp3 *.ogg);;All files (*)",
        )
        if not path:
            return
        try:
            audio = self._load_audio_with_progress(Path(path))
        except AudioLoadCancelled:
            self.statusBar().showMessage(tr("status.audio_load_cancelled"))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.import_reference_audio"), str(exc))
            return
        track = AudioTrack(
            id=new_id("audio"),
            name=Path(path).stem,
            height=110.0,
        )
        command = AddAudioTrackCommand(track, len(self.project.audio_tracks))
        if not self.history.execute(command, self.project):
            return
        self._apply_audio(audio, track_id=track.id, mark_dirty=True)
        self.timeline.refresh()
        self.timeline.fit_to_project()
        self.statusBar().showMessage(
            tr("status.added_reference_audio", name=track.name)
        )

    def load_audio_path(self, path: str | Path, *, mark_dirty: bool = True) -> None:
        self._load_audio_path(Path(path), mark_dirty=mark_dirty)

    def _load_audio_path(
        self, path: Path, *, track_id: str | None = None, mark_dirty: bool = True
    ) -> None:
        try:
            audio = self._load_audio_with_progress(path)
        except AudioLoadCancelled:
            self.statusBar().showMessage(tr("status.audio_load_cancelled"))
            return
        self._apply_audio(audio, track_id=track_id, mark_dirty=mark_dirty)

    def _apply_audio(
        self,
        audio: AudioData,
        *,
        track_id: str | None = None,
        mark_dirty: bool = True,
        rename: bool = True,
        persist_metadata: bool = True,
    ) -> None:
        source = audio.path
        track = self.project.find_audio_track(track_id) if track_id else None
        if track is None:
            track = AudioTrack(
                id=new_id("audio"),
                name=source.stem,
                path=str(source),
                duration_ms=audio.duration_ms,
                sample_rate=audio.sample_rate,
            )
            self.project.audio_tracks.append(track)
        if persist_metadata:
            track.path = str(source)
            track.duration_ms = audio.duration_ms
            track.sample_rate = audio.sample_rate
        if rename:
            track.name = source.stem
        self.audios[track.id] = audio
        self.timeline.audio = self.audio
        self.timeline.audios = self.audios
        self._sync_audio_mix()
        if self.player.error:
            self.statusBar().showMessage(
                tr("status.audio_loaded_playback_disabled", error=self.player.error)
            )
        else:
            self.statusBar().showMessage(tr("status.loaded_file", name=source.name))
        self.timeline.refresh()
        self.timeline.fit_to_project()
        if mark_dirty:
            self.history.mark_dirty()
        self._update_title()
        self._update_time()

    def open_lyrics(self) -> None:
        if not self._confirm_lyrics_discard():
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.import_lyrics"),
            str(Path.cwd()),
            "Lyrics (*.lrc *.srt *.vtt *.txt);;All files (*)",
        )
        if not path:
            return
        try:
            self.load_lyrics_path(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.import_lyrics"), str(exc))

    def _active_lyric_track(self) -> tuple[int, LyricTrack]:
        active_id = self.timeline.active_track_id
        if active_id is not None:
            track = self.project.find_track(active_id)
            if track is not None:
                return self.project.lyric_tracks.index(track), track
        active = self.timeline.active_track
        if active is not None and active[0] == "lyric":
            index = active[1]
            if 0 <= index < len(self.project.lyric_tracks):
                return index, self.project.lyric_tracks[index]
        track = self.project.ensure_lyric_track()
        return self.project.lyric_tracks.index(track), track

    def edit_track_properties(
        self, target: tuple[TrackKind, int] | None = None
    ) -> None:
        if target is None:
            target = self.timeline.active_track
        if target is None:
            self.statusBar().showMessage(tr("status.select_track"))
            return
        kind, index = target
        tracks = (
            self.project.audio_tracks if kind == "audio" else self.project.lyric_tracks
        )
        track: AudioTrack | LyricTrack | None = None
        if self.timeline.active_track_id is not None:
            for position, candidate in enumerate(tracks):
                if candidate.id == self.timeline.active_track_id:
                    track = candidate
                    index = position
                    break
        if track is None:
            if not 0 <= index < len(tracks):
                self.statusBar().showMessage(tr("status.track_missing"))
                return
            track = tracks[index]
        dialog = TrackPropertiesDialog(
            kind, track, index, self, self.project.iter_audio_leaves()
        )
        if not dialog.exec():
            return
        new_values = dialog.values()
        old_values = {field: getattr(track, field) for field in new_values}
        command = SetTrackPropertiesCommand(kind, track.id, old_values, new_values)
        if self.history.execute(command, self.project):
            self.timeline.refresh()
            if self._tap_workspace is not None:
                self._tap_workspace.refresh_binding()
            self._project_edited()
            self.statusBar().showMessage(tr("status.updated_track", name=track.name))

    def add_lyric_track(self) -> None:
        index = len(self.project.lyric_tracks)
        track = LyricTrack(
            id=new_id("track"),
            name=f"Lyrics {index + 1}",
            height=180.0,
        )
        command = AddLyricTrackCommand(track, index)
        if self.history.execute(command, self.project):
            self.timeline.refresh()
            self.timeline.select_track("lyric", index)
            self._project_edited()
            self.statusBar().showMessage(tr("status.added_track", name=track.name))

    def remove_active_track(self) -> None:
        target = self.timeline.active_track or ("lyric", 0)
        kind, index = target
        if kind == "audio":
            if not 0 <= index < len(self.project.audio_tracks):
                return
            track = self.project.audio_tracks[index]
            subtree = self.project.audio_subtree(track)
            subtree_ids = {item.id for item in subtree}
            affected = [
                lyric
                for lyric in self.project.lyric_tracks
                if lyric.align_audio_track_id in subtree_ids
            ]
            if affected and track.is_group:
                self.statusBar().showMessage(tr("status.group_has_bindings"))
                return
            if affected:
                answer = QMessageBox.question(
                    self,
                    tr("action.remove_track"),
                    tr("status.clear_binding_confirm"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
            command = RemoveAudioTrackCommand(track, index)
            if self.history.execute(command, self.project):
                for item in subtree:
                    self.audios.pop(item.id, None)
                self.timeline.audio = self.audio
                self.timeline.audios = self.audios
                self._sync_audio_mix()
                self.timeline.refresh()
                self.timeline.select_track("lyric", 0)
                self._project_edited()
                self.statusBar().showMessage(
                    tr("status.removed_track", name=track.name)
                )
            return
        self.remove_active_lyric_track()

    def remove_active_lyric_track(self) -> None:
        if len(self.project.lyric_tracks) <= 1:
            self.statusBar().showMessage(tr("status.keep_one_lyric_track"))
            return
        index, track = self._active_lyric_track()
        if (
            self._tap_workspace is not None
            and self._tap_workspace.track is track
            and not self._close_tap_workspace()
        ):
            return
        command = RemoveLyricTrackCommand(track, index)
        if self.history.execute(command, self.project):
            self.timeline.clear_selection()
            self.timeline.refresh()
            self.timeline.select_track(
                "lyric", min(index, len(self.project.lyric_tracks) - 1)
            )
            self._project_edited()
            self.statusBar().showMessage(tr("status.removed_track", name=track.name))

    def ungroup_active_audio(self) -> None:
        track = self._active_audio_track()
        if track is None:
            self.statusBar().showMessage(tr("status.select_audio_track"))
            return
        group = track
        if track.parent_id is not None:
            parent = self.project.find_audio_track(track.parent_id)
            if parent is not None:
                group = parent
        if not group.is_group:
            self.statusBar().showMessage(tr("status.select_audio_group"))
            return
        index = self.project.audio_tracks.index(group)
        command = UngroupAudioCommand(group.id)
        if self.history.execute(command, self.project):
            self.timeline.refresh()
            if self.project.audio_tracks:
                self.timeline.select_track(
                    "audio", min(index, len(self.project.audio_tracks) - 1)
                )
            self._sync_audio_mix()
            self._project_edited()
            self.statusBar().showMessage(tr("status.ungrouped_audio", name=group.name))

    def move_active_track(self, delta: int) -> None:
        target = self.timeline.active_track
        if target is None:
            return
        kind, index = target
        tracks = (
            self.project.audio_tracks if kind == "audio" else self.project.lyric_tracks
        )
        if kind == "audio" and any(
            track.is_group for track in self.project.audio_tracks
        ):
            self.statusBar().showMessage(tr("status.grouped_audio_move_unavailable"))
            return
        new_index = index + delta
        if not 0 <= new_index < len(tracks):
            return
        command = MoveTrackCommand(kind, index, new_index)
        if self.history.execute(command, self.project):
            self.timeline.refresh()
            self.timeline.select_track(kind, new_index)
            self._project_edited()
            self.statusBar().showMessage(tr("status.moved_track"))

    def load_lyrics_path(self, path: str | Path) -> None:
        target = Path(path)
        _index, active_track = self._active_lyric_track()
        if target.suffix.lower() == ".txt":
            draft = load_text_draft(target)
            if not self._replace_draft(active_track, draft):
                return
            self.statusBar().showMessage(
                tr("status.loaded_draft", count=len(draft.lines))
            )
            self.open_text_draft()
            return
        track, imported = import_into_project(
            self.project,
            target,
            track_id=active_track.id,
            track_name=active_track.name,
        )
        self.project.title = target.stem
        self.history = History()
        self._lyrics_dirty = True
        self.last_report = None
        self._align_track_id = None
        self.action_report.setEnabled(False)
        self.timeline.history = self.history
        self.timeline.set_project(self.project)
        self.history.mark_dirty()
        self._refresh_all()
        if imported.warnings:
            self.statusBar().showMessage(
                tr(
                    "status.loaded_lines_warnings",
                    count=len(track.lines),
                    warnings=len(imported.warnings),
                )
            )
        else:
            self.statusBar().showMessage(
                tr("status.loaded_lines", count=len(track.lines))
            )

    def _copy_audio_assets(self, target: Path) -> None:
        project_dir = target.resolve().parent
        plan: list[tuple[AudioTrack, Path, Path, str]] = []
        current_paths = {
            track.path for track in self.project.iter_audio_leaves() if track.path
        }
        for track in self.project.iter_audio_leaves():
            if not track.path:
                continue
            source = self._audio_file_path(track.path).resolve()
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
        for raw in self.history.referenced_asset_paths():
            if not raw or raw in current_paths:
                continue
            stored = Path(raw)
            if stored.is_absolute():
                continue
            destination = (project_dir / stored).resolve()
            if not destination.is_relative_to(project_dir):
                continue
            source = self._audio_file_path(raw).resolve()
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

    def _save_to(self, target: Path) -> bool:
        old_paths = {track.id: track.path for track in self.project.audio_tracks}
        try:
            self._copy_audio_assets(target)
            self.project.save(target)
        except Exception as exc:  # noqa: BLE001
            for track in self.project.audio_tracks:
                if track.id in old_paths:
                    track.path = old_paths[track.id]
            QMessageBox.critical(self, tr("dialog.save_project_as"), str(exc))
            return False
        return True

    def save_project(self) -> bool:
        if self.project_path is None:
            return self.save_project_as()
        if not self._save_to(self.project_path):
            return False
        self.history.mark_saved()
        if self._tap_workspace is not None:
            self._tap_workspace.mark_saved()
        self._lyrics_dirty = False
        self._draft_dirty = False
        self._update_title()
        self.statusBar().showMessage(
            tr("status.saved_file", name=self.project_path.name)
        )
        return True

    def save_project_as(self) -> bool:
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("dialog.save_project_as"),
            str(self.project_path or Path.cwd() / "project.json"),
            "karakara project (*.json)",
        )
        if not path:
            return False
        target = Path(path)
        if not self._save_to(target):
            return False
        self.project_path = target
        self.history.mark_saved()
        if self._tap_workspace is not None:
            self._tap_workspace.mark_saved()
        self._lyrics_dirty = False
        self._draft_dirty = False
        self._update_title()
        self.statusBar().showMessage(tr("status.saved_file", name=target.name))
        return True

    def export_lrc(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("dialog.export_lrc"),
            str(Path.cwd() / "lyrics.kara.lrc"),
            "LRC (*.lrc)",
        )
        if not path:
            return
        _index, track = self._active_lyric_track()
        try:
            write_lrc(self.project, path, track_id=track.id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.export_lrc"), str(exc))
            return
        self.statusBar().showMessage(tr("status.exported_file", name=Path(path).name))

    def export_all_lrc(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, tr("dialog.export_all"), str(Path.cwd())
        )
        if not directory:
            return
        try:
            written = export_lyric_tracks(self.project, directory)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.export_all"), str(exc))
            return
        self.statusBar().showMessage(tr("status.exported_tracks", count=len(written)))

    # ---------------------------------------------------------------- transport
    def toggle_play(self) -> None:
        if self.audio is None:
            self.statusBar().showMessage(tr("ui.import_audio_first"))
            return
        if not self.player.available:
            self.statusBar().showMessage(
                tr("status.playback_unavailable", error=self.player.error)
            )
            return
        playing = self.player.toggle()
        self.action_play.setText(tr("action.pause") if playing else tr("action.play"))

    def stop(self) -> None:
        self.player.pause()
        self.player.seek(0.0)
        self.timeline.set_playhead(0.0)
        self._update_time()
        self._update_preview()

    def seek(self, position_ms: float) -> None:
        self.player.seek(position_ms)
        self.timeline.set_playhead(position_ms)
        self._update_time()
        self._update_preview()

    # ------------------------------------------------------------------- align
    @staticmethod
    def _line_is_locked(line: LyricLine) -> bool:
        """行锁或任意词锁都视为这一行不参与整行对齐。"""
        return line.locked or any(word.locked for word in line.words)

    @classmethod
    def _alignable_line_indices(cls, track: LyricTrack) -> tuple[int, ...]:
        return tuple(
            index
            for index, line in enumerate(track.lines)
            if not cls._line_is_locked(line)
        )

    def _confirm_non_vocal_alignment(self, track: AudioTrack) -> bool:
        if (
            track.stem_type == "vocals"
            or not self.preferences.confirm_non_vocal_alignment
        ):
            return True
        box = QMessageBox(self)
        box.setWindowTitle(tr("align.confirm_non_vocal_title"))
        box.setText(tr("align.confirm_non_vocal_text"))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        dont_ask = QCheckBox(tr("align.confirm_non_vocal_dont_ask"))
        box.setCheckBox(dont_ask)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return False
        if dont_ask.isChecked():
            self.preferences = replace(
                self.preferences, confirm_non_vocal_alignment=False
            )
            self.preferences.save(self._settings)
        return True

    def _preferred_alignment_audio_track(self) -> AudioTrack | None:
        target = self.timeline.active_track
        if target is not None and target[0] == "audio":
            if 0 <= target[1] < len(self.project.audio_tracks):
                track = self.project.audio_tracks[target[1]]
                if not track.is_group and track.path:
                    return track
        return self.project.primary_audio_track()

    def _alignment_audio_track(
        self, lyric: LyricTrack | None = None
    ) -> AudioTrack | None:
        if lyric is not None:
            if lyric.align_audio_track_id is None:
                return None
            audio = self.project.find_audio_track(lyric.align_audio_track_id)
            if audio is not None and audio.is_leaf and audio.path:
                return audio
            return None
        return self._preferred_alignment_audio_track()

    def _choose_alignment_audio(self, lyric: LyricTrack) -> AudioTrack | None:
        candidates = [track for track in self.project.iter_audio_leaves() if track.path]
        if not candidates:
            self.statusBar().showMessage(tr("status.no_leaf_audio"))
            return None
        current = (
            self._alignment_audio_track(lyric)
            or self._preferred_alignment_audio_track()
        )
        names = [track.name for track in candidates]
        selected = current.name if current in candidates else names[0]
        name, accepted = QInputDialog.getItem(
            self,
            tr("dialog.bind_lyric_audio"),
            tr("dialog.bind_lyric_audio_prompt"),
            names,
            names.index(selected),
            False,
        )
        if not accepted:
            return None
        chosen = candidates[names.index(name)]
        command = SetLyricAudioBindingCommand(
            lyric.id, lyric.align_audio_track_id, chosen.id
        )
        if not self.history.execute(command, self.project):
            return None
        return chosen

    def align_selected(self) -> None:
        line = self.timeline.selected_line()
        if line is None:
            self.statusBar().showMessage(tr("ui.select_line_first"))
            return
        if self._line_is_locked(line):
            self.statusBar().showMessage(tr("status.line_locked"))
            return
        found = self.project.find_line(line.id)
        if found is None:
            self.statusBar().showMessage(tr("status.line_missing"))
            return
        track, _line = found
        self.timeline.select_track("lyric", self.project.lyric_tracks.index(track))
        index = track.lines.index(line)
        self.open_align_dialog(only_lines=(index,))

    def _set_engine_status_key(self, key: str) -> None:
        self._engine_status_key = key
        if hasattr(self, "btn_engine_status"):
            self.btn_engine_status.setText(tr(key))

    def _on_engine_shutdown_from_dialog(self) -> None:
        session, self._engine_session = self._engine_session, None
        self._set_engine_status_key("engine.status_not_started")
        if session is not None and session.owned:
            # EngineDialog 已发送 /v1/shutdown；在后台等待优雅退出后再释放 Job 句柄，
            # 避免立即 close Job 触发 KILL_ON_JOB_CLOSE 强杀正在排空的 engine。
            def _reap() -> None:
                try:
                    self._engine_launcher.close(session, send_shutdown=False)
                except Exception:  # noqa: BLE001 - 后台回收不弹错误
                    pass

            threading.Thread(
                target=_reap, name="karakara-engine-reap", daemon=True
            ).start()

    def _cancel_engine_launch(self) -> None:
        token = self._engine_launch_cancel
        if token is not None:
            token.cancel()

    def _ensure_engine_async(
        self,
        engine_url: str | None,
        on_ready: Callable[[EngineSession], None],
    ) -> None:
        """在后台线程确保目标 engine 可用，完成后把真实 ``EngineSession`` 交给回调。"""
        if self._engine_launch_thread is not None:
            self.statusBar().showMessage(tr("engine.starting_prompt"))
            return
        url = self._last_align_settings.engine_url if engine_url is None else engine_url
        cancel = _LaunchCancel()
        self._engine_launch_cancel = cancel
        self._set_engine_status_key("engine.status_starting")
        self.statusBar().showMessage(tr("engine.starting_prompt"))

        progress = QProgressDialog(
            tr("engine.starting_prompt"),
            tr("action.cancel"),
            0,
            0,
            self,
        )
        progress.setWindowTitle(tr("engine.title"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(200)
        progress.canceled.connect(self._cancel_engine_launch)
        self._engine_launch_progress = progress

        thread = _EngineLaunchThread(
            self._engine_launcher,
            url,
            self._engine_session,
            cancel,
        )
        self._engine_launch_thread = thread
        _ACTIVE_LAUNCH_THREADS.add(thread)

        def _cleanup_thread() -> None:
            _ACTIVE_LAUNCH_THREADS.discard(thread)
            thread.deleteLater()

        def _close_progress() -> None:
            if self._engine_launch_progress is progress:
                self._engine_launch_progress = None
            progress.close()
            progress.deleteLater()

        def _on_succeeded(session: EngineSession) -> None:
            if self._engine_launch_thread is thread:
                self._engine_launch_thread = None
                self._engine_launch_cancel = None
            _close_progress()
            if self._shutting_down:
                if session.owned and session is not self._engine_session:
                    self._engine_launcher.close(session)
                return
            if self._engine_session is not None and session is not self._engine_session:
                self._engine_launcher.close(self._engine_session)
            self._engine_session = session
            self._set_engine_status_key(
                "engine.status_owned" if session.owned else "engine.status_attached"
            )
            on_ready(session)

        def _on_failed(exc: BaseException) -> None:
            if self._engine_launch_thread is thread:
                self._engine_launch_thread = None
                self._engine_launch_cancel = None
            _close_progress()
            if self._shutting_down:
                return
            if isinstance(exc, EngineLaunchCancelled):
                self._set_engine_status_key(
                    "engine.status_owned"
                    if self._engine_session and self._engine_session.owned
                    else (
                        "engine.status_attached"
                        if self._engine_session
                        else "engine.status_not_started"
                    )
                )
                self.statusBar().showMessage(tr("engine.launch_cancelled"))
                return
            self._set_engine_status_key("engine.status_unavailable")
            QMessageBox.critical(self, tr("dialog.engine_unavailable"), str(exc))
            self.statusBar().showMessage(tr("status.engine_unavailable", error=exc))

        thread.finished.connect(_cleanup_thread)
        thread.succeeded.connect(_on_succeeded)
        thread.failed.connect(_on_failed)
        thread.start()

    def _shutdown_engine(self) -> None:
        self._cancel_engine_launch()
        launch_thread = self._engine_launch_thread
        if launch_thread is not None and launch_thread.isRunning():
            launch_thread.wait(3000)
        session, self._engine_session = self._engine_session, None
        self._set_engine_status_key("engine.status_not_started")
        if session is None:
            return
        if not session.owned or session.process is None:
            try:
                self._engine_launcher.close(session)
            except Exception:  # noqa: BLE001 - 退出路径不再弹窗
                pass
            return
        done = threading.Event()

        def _close_bg() -> None:
            try:
                self._engine_launcher.close(session)
            except Exception:  # noqa: BLE001 - 退出路径不再弹窗
                pass
            finally:
                done.set()

        threading.Thread(
            target=_close_bg, name="karakara-engine-shutdown", daemon=True
        ).start()
        app = QApplication.instance()
        while not done.wait(timeout=0.05):
            if app is not None:
                app.processEvents()

    def _owned_engine_has_active_jobs(self) -> bool:
        session = self._engine_session
        if session is None or not session.owned:
            return False
        try:
            import requests

            resp = requests.get(f"{session.base_url}/v1/health", timeout=1.0)
            if not resp.ok:
                return False
            pool = resp.json().get("pool")
            if isinstance(pool, dict):
                return int(pool.get("busy", 0)) + int(pool.get("waiting", 0)) > 0
        except Exception:  # noqa: BLE001 - 探测失败不阻断关闭
            return False
        return False

    def open_engine_instances(self) -> None:
        def _open(session: EngineSession) -> None:
            dialog = EngineDialog(
                self,
                engine_url=session.base_url,
                settings=self._last_align_settings,
            )
            dialog.engine_shutdown_sent.connect(self._on_engine_shutdown_from_dialog)
            dialog.exec()

        self._ensure_engine_async(None, _open)

    def open_align_dialog(self, only_lines: tuple[int, ...] | None = None) -> None:
        if self._align_thread is not None:
            self.statusBar().showMessage(tr("status.alignment_running"))
            return
        if not self.project.iter_lines():
            self.statusBar().showMessage(tr("status.import_lyrics_first"))
            return
        _index, track = self._active_lyric_track()
        audio_track = self._alignment_audio_track(track)
        if audio_track is None:
            audio_track = self._choose_alignment_audio(track)
            if audio_track is None:
                return
        if only_lines is None:
            only_lines = self._alignable_line_indices(track)
            if not only_lines:
                self.statusBar().showMessage(tr("status.all_lines_locked"))
                return
        if not self._confirm_non_vocal_alignment(audio_track):
            return
        dialog = AlignDialog(self, self._last_align_settings)
        if not dialog.exec():
            return
        settings = dialog.settings()
        if only_lines is not None:
            settings = replace(settings, only_lines=only_lines)
        self._last_align_settings = settings
        self._align_track_id = track.id
        try:
            lyrics = project_to_lyrics(self.project, track_id=track.id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("dialog.align"), str(exc))
            return
        self._start_align(self._audio_file_path(audio_track.path), lyrics, settings)

    def _start_align(
        self, audio_path: Path, lyrics: Lyrics, settings: AlignSettings
    ) -> None:
        def _launch(session: EngineSession) -> None:
            effective = replace(settings, engine_url=session.base_url)
            thread = QThread(self)
            worker = AlignWorker(audio_path, lyrics, effective)
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.progress.connect(self._on_align_progress)
            worker.finished.connect(self._on_align_finished)
            worker.failed.connect(self._on_align_failed)
            worker.cancelled.connect(self._on_align_cancelled)
            for signal in (worker.finished, worker.failed, worker.cancelled):
                signal.connect(thread.quit)
            thread.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(self._on_align_thread_finished)
            self._align_thread = thread
            self._align_worker = worker
            progress = QProgressDialog("Starting alignment...", "Cancel", 0, 0, self)
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            progress.canceled.connect(self._cancel_align)
            progress.show()
            self._align_progress = progress
            self.action_align.setEnabled(False)
            thread.start()

        self._ensure_engine_async(settings.engine_url, _launch)

    def _cancel_align(self) -> None:
        if self._align_worker is not None:
            self._align_worker.request_cancel()
        if self._align_progress is not None:
            self._align_progress.setLabelText("Cancelling...")

    def _on_align_progress(self, event: ProgressEvent) -> None:
        stage = getattr(event, "stage", "")
        current = getattr(event, "current", 0)
        total = getattr(event, "total", 0)
        message = getattr(event, "message", "")
        if self._align_progress is not None:
            self._align_progress.setRange(0, max(0, total))
            if total:
                self._align_progress.setValue(min(current, total))
            label = f"{stage} {current}/{total}".strip()
            if message:
                label = f"{label}  {message}"
            self._align_progress.setLabelText(label)
        self.statusBar().showMessage(f"{stage} {current}/{total} {message}".strip())

    def _close_align_progress(self) -> None:
        if self._align_progress is not None:
            self._align_progress.close()
            self._align_progress = None

    def _on_align_finished(self, result: AlignResult) -> None:
        self._close_align_progress()
        track = self.project.find_track(self._align_track_id or "")
        if track is None:
            track = self.project.ensure_lyric_track()
        old_lines = list(track.lines)
        new_lines = lines_from_lyrics(result.lyrics, old_lines)
        command = ReplaceLinesCommand(
            track.id, old_lines, new_lines, "command.apply_alignment"
        )
        if self.history.execute(command, self.project):
            self.timeline.refresh()
            self._project_edited()
            self._update_inspector()
        counts = result.report.counts
        summary = tr(
            "status.alignment_summary",
            aligned=counts.aligned,
            total=counts.total_lines,
            preserved=counts.preserved,
            skipped=counts.skipped,
            failed=counts.failed,
            units=counts.units,
            zero=counts.zero_length,
        )
        self.last_report = result.report
        self.action_report.setEnabled(True)
        self.statusBar().showMessage(summary)
        if counts.failed or counts.skipped or result.report.warnings:
            self.show_last_report()

    def show_last_report(self) -> None:
        if self.last_report is None:
            self.statusBar().showMessage(tr("status.no_report"))
            return
        dialog = ReportDialog(self.last_report, self)
        dialog.line_selected.connect(
            lambda row, window=dialog: self._report_line_selected(row, window)
        )
        dialog.exec()

    def _report_line_selected(self, row: int, dialog: ReportDialog) -> None:
        track = self.project.find_track(self._align_track_id or "")
        if track is None:
            _index, track = self._active_lyric_track()
        lines = track.lines
        if 0 <= row < len(lines):
            line = lines[row]
            self.timeline.select_line(line.id)
            self.timeline.set_playhead(line.start_ms)
            self._update_inspector()
            self._update_preview()
        dialog.accept()

    def _on_align_failed(self, failure: object) -> None:
        self._close_align_progress()
        self.statusBar().showMessage(tr("status.alignment_failed"))
        message = failure.message if isinstance(failure, AlignFailure) else str(failure)
        report = failure.report if isinstance(failure, AlignFailure) else None
        QMessageBox.critical(self, tr("dialog.alignment_failed"), message)
        if report is not None:
            ReportDialog(report, self).exec()

    def _on_align_cancelled(self, message: str) -> None:
        self._close_align_progress()
        self.statusBar().showMessage(tr("status.alignment_cancelled", message=message))

    def _on_align_thread_finished(self) -> None:
        self._close_align_progress()
        self._align_worker = None
        self._align_thread = None
        self.action_align.setEnabled(True)

    # ------------------------------------------------------------------ timing
    def _selected_target(self) -> tuple[LyricLine, Word | None] | None:
        line = self.timeline.selected_line()
        if line is None:
            return None
        return line, self.timeline.selected_word()

    def _line_start_taken(self, line: LyricLine, start_ms: float) -> bool:
        found = self.project.find_line(line.id)
        if found is None:
            return False
        track = found[0]
        target = round(start_ms)
        return any(
            other.id != line.id and round(other.start_ms) == target
            for other in track.lines
        )

    def _free_line_start(self, track: LyricTrack, preferred_ms: float) -> float:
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
        if self.history.execute(command, self.project):
            self.timeline.refresh()
            self.timeline.select_line(select_id)
            self._project_edited()
            self.statusBar().showMessage(tr(status_key))

    def paste_lyrics(self) -> None:
        text, ok = QInputDialog.getMultiLineText(
            self,
            tr("dialog.paste_lyrics"),
            tr("dialog.paste_lyrics_prompt"),
        )
        if not ok or not text.strip():
            return
        _index, track = self._active_lyric_track()
        draft = text_to_draft(text)
        if not self._replace_draft(track, draft):
            return
        self.statusBar().showMessage(tr("status.loaded_draft", count=len(draft.lines)))
        self.open_text_draft()

    def add_line(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            tr("dialog.add_line"),
            tr("dialog.add_line_prompt"),
        )
        text = text.strip()
        if not ok or not text:
            return
        _index, track = self._active_lyric_track()
        start = self._free_line_start(track, self.timeline.playhead_ms)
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
        line = self.timeline.selected_line()
        if line is None:
            self.statusBar().showMessage(tr("status.select_line_first"))
            return
        found = self.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        if target.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        if target.words:
            self.statusBar().showMessage(tr("status.line_has_words"))
            return
        split_ms = self.timeline.playhead_ms
        if not target.start_ms + 1.0 < split_ms < target.end_ms - 1.0:
            self.statusBar().showMessage(tr("status.playhead_inside_line"))
            return
        text = target.text
        ratio = (split_ms - target.start_ms) / (target.end_ms - target.start_ms)
        cut = round(len(text) * ratio)
        if not text or cut <= 0 or cut >= len(text):
            self.statusBar().showMessage(tr("status.line_text_required"))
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
            self.statusBar().showMessage(tr("status.line_text_required"))
            return
        new_lines = copy.deepcopy(track.lines)
        index = track.lines.index(target)
        new_lines[index : index + 1] = [first, second]
        self._commit_line_change(track, new_lines, first.id, "status.split_line")

    def merge_selected_line(self) -> None:
        line = self.timeline.selected_line()
        if line is None:
            self.statusBar().showMessage(tr("status.select_line_first"))
            return
        found = self.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        index = track.lines.index(target)
        if index + 1 >= len(track.lines):
            self.statusBar().showMessage(tr("status.no_next_line"))
            return
        following = track.lines[index + 1]
        if target.locked or following.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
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
        line = self.timeline.selected_line()
        if line is None:
            self.statusBar().showMessage(tr("status.select_line_first"))
            return
        found = self.project.find_line(line.id)
        if found is None:
            return
        track, target = found
        if target.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        index = track.lines.index(target)
        new_lines = copy.deepcopy(track.lines)
        del new_lines[index]
        next_id = new_lines[min(index, len(new_lines) - 1)].id if new_lines else None
        self._commit_line_change(track, new_lines, next_id, "status.deleted_line")

    def edit_selected_line_text(self) -> None:
        line = self.timeline.selected_line()
        if line is None:
            self.statusBar().showMessage(tr("status.select_line_first"))
            return
        if line.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        text, ok = QInputDialog.getText(
            self,
            tr("dialog.edit_line"),
            tr("dialog.edit_line_prompt"),
            text=line.text,
        )
        text = text.strip()
        if not ok or not text or text == line.text:
            if ok and not text:
                self.statusBar().showMessage(tr("status.line_text_required"))
            return
        if line.words:
            answer = QMessageBox.question(
                self,
                tr("dialog.edit_line"),
                tr("dialog.text_clears_words"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        found = self.project.find_line(line.id)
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

    def set_draft_preview(
        self, track_id: str | None, lines: list[tuple[float, float, str]]
    ) -> None:
        self.timeline.set_draft_preview(track_id, lines)

    def clear_draft_preview(self) -> None:
        self.timeline.set_draft_preview(None, [])

    def _close_tap_workspace(self) -> bool:
        if self._tap_workspace is None:
            return True
        workspace = self._tap_workspace
        workspace.close()
        if workspace.isVisible():
            return False
        self._tap_workspace = None
        self.clear_draft_preview()
        return True

    def _on_tap_workspace_destroyed(self, workspace: object) -> None:
        if self._tap_workspace is workspace:
            self._tap_workspace = None

    def _replace_draft(self, track: LyricTrack, draft: TextDraft) -> bool:
        if track.draft is not None and track.draft.lines:
            answer = QMessageBox.question(
                self,
                tr("tap.paste"),
                tr("tap.replace_draft_confirm"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        if (
            self._tap_workspace is not None
            and self._tap_workspace.track is track
            and not self._close_tap_workspace()
        ):
            return False
        track.draft = draft
        self._draft_dirty = True
        self._update_title()
        return True

    def open_text_draft(self) -> None:
        _index, track = self._active_lyric_track()
        if self._tap_workspace is not None:
            if (
                self._tap_workspace.track is track
                and self._tap_workspace.draft is track.draft
            ):
                self._tap_workspace.show()
                self._tap_workspace.raise_()
                self._tap_workspace.activateWindow()
                return
            if not self._close_tap_workspace():
                return
        if track.draft is None:
            track.draft = TextDraft()
        workspace = TapWorkspace(self, track)
        workspace.destroyed.connect(
            lambda _=None, value=workspace: self._on_tap_workspace_destroyed(value)
        )
        self._tap_workspace = workspace
        workspace.show()

    def set_boundary(self, field: Literal["start_ms", "end_ms"]) -> None:
        target = self._selected_target()
        if target is None:
            self.statusBar().showMessage(tr("status.select_line_or_word"))
            return
        line, word = target
        item: LyricLine | Word = word if word is not None else line
        if item.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        old_ms = item.start_ms if field == "start_ms" else item.end_ms
        new_ms = self.timeline.playhead_ms
        if field == "start_ms":
            new_ms = min(new_ms, max(0.0, item.end_ms - 1.0))
        else:
            new_ms = max(new_ms, item.start_ms + 1.0)
        if (
            word is None
            and field == "start_ms"
            and self._line_start_taken(line, new_ms)
        ):
            self.statusBar().showMessage(tr("status.duplicate_line_start"))
            return
        if word is None:
            command = SetLineBoundaryCommand(
                line.id, field, old_ms, new_ms, line.end_explicit
            )
        else:
            command = SetWordBoundaryCommand(line.id, word.id, field, old_ms, new_ms)
        if self.history.execute(command, self.project):
            self._project_edited()

    def nudge(self, delta_ms: float) -> None:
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
            self.statusBar().showMessage(tr("status.duplicate_line_start"))
            return
        if word is None:
            command = ShiftLineCommand(line.id, old_start, old_end, new_start, new_end)
        else:
            command = ShiftWordCommand(
                line.id, word.id, old_start, old_end, new_start, new_end
            )
        if self.history.execute(command, self.project):
            self._project_edited()

    def toggle_lock(self) -> None:
        target = self._selected_target()
        if target is None:
            return
        line, word = target
        item: LyricLine | Word = word if word is not None else line
        command = SetLockedCommand(
            line.id, word.id if word is not None else None, item.locked, not item.locked
        )
        if self.history.execute(command, self.project):
            self._project_edited()

    def _selected_word_context(self) -> tuple[LyricLine, Word, int] | None:
        line = self.timeline.selected_line()
        word = self.timeline.selected_word()
        if line is None or word is None:
            return None
        try:
            return line, word, line.words.index(word)
        except ValueError:
            return None

    def split_selected_line_into_words(self) -> None:
        line = self.timeline.selected_line()
        if line is None:
            self.statusBar().showMessage(tr("ui.select_line_first"))
            return
        if line.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        if line.words:
            self.statusBar().showMessage(tr("status.line_has_words"))
            return
        words = split_line_into_words(line)
        if not words:
            self.statusBar().showMessage(tr("status.line_no_text"))
            return
        command = ReplaceWordsCommand(
            line.id, copy.deepcopy(line.words), words, "command.split_line_words"
        )
        if self.history.execute(command, self.project):
            self._project_edited()
            self.timeline.select_word(line.id, words[0].id)
            self.statusBar().showMessage(
                tr("status.split_line_words", count=len(words))
            )

    def split_selected_word(self) -> None:
        context = self._selected_word_context()
        if context is None:
            self.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, index = context
        if line.locked or word.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        parts = split_word(word, self.timeline.playhead_ms)
        if parts is None:
            self.statusBar().showMessage(tr("status.playhead_in_word"))
            return
        old_words = copy.deepcopy(line.words)
        new_words = list(line.words)
        new_words[index : index + 1] = [parts[0], parts[1]]
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.split_word"
        )
        if self.history.execute(command, self.project):
            self._project_edited()
            self.timeline.select_word(line.id, parts[1].id)
            self.statusBar().showMessage(tr("status.split_word"))

    def merge_selected_word(self) -> None:
        context = self._selected_word_context()
        if context is None:
            self.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, index = context
        if line.locked or word.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        if len(line.words) < MIN_WORDS_TO_MERGE:
            self.statusBar().showMessage(tr("status.line_one_word"))
            return
        left_index = index if index + 1 < len(line.words) else index - 1
        right_index = left_index + 1
        left, right = line.words[left_index], line.words[right_index]
        if left.locked or right.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        merged = merge_words(left, right)
        old_words = copy.deepcopy(line.words)
        new_words = list(line.words)
        new_words[left_index : right_index + 1] = [merged]
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.merge_word"
        )
        if self.history.execute(command, self.project):
            self._project_edited()
            self.timeline.select_word(line.id, merged.id)
            self.statusBar().showMessage(tr("status.merged_word"))

    def delete_selected_word(self) -> None:
        context = self._selected_word_context()
        if context is None:
            self.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, index = context
        if line.locked or word.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        old_words = copy.deepcopy(line.words)
        new_words = list(line.words)
        new_words.pop(index)
        command = ReplaceWordsCommand(
            line.id, old_words, new_words, "command.delete_word"
        )
        if not self.history.execute(command, self.project):
            return
        self._project_edited()
        if new_words:
            target = new_words[min(index, len(new_words) - 1)]
            self.timeline.select_word(line.id, target.id)
        else:
            self.timeline.select_line(line.id)
            self.statusBar().showMessage(tr("status.deleted_last_word"))
            return
        self.statusBar().showMessage(tr("status.deleted_word"))

    def edit_selected_word_text(self) -> None:
        context = self._selected_word_context()
        if context is None:
            self.statusBar().showMessage(tr("status.select_word"))
            return
        line, word, _index = context
        if line.locked or word.locked:
            self.statusBar().showMessage(tr("ui.target_locked"))
            return
        text, accepted = QInputDialog.getText(
            self, "Edit Word Text", "Word text:", text=word.text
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
        if self.history.execute(command, self.project):
            self._project_edited()
            self.timeline.select_word(line.id, word.id)
            self.statusBar().showMessage(tr("status.edited_word"))

    def undo(self) -> None:
        command = self.history.next_undo()
        label = self.history.undo(self.project)
        if label:
            if touches_lyrics(command):
                self._lyrics_dirty = True
            self._ensure_audios()
            self.timeline.refresh()
            self._project_edited()
            self.statusBar().showMessage(tr("status.undo", label=tr(label)))

    def redo(self) -> None:
        command = self.history.next_redo()
        label = self.history.redo(self.project)
        if label:
            if touches_lyrics(command):
                self._lyrics_dirty = True
            self._ensure_audios()
            self.timeline.refresh()
            self._project_edited()
            self.statusBar().showMessage(tr("status.redo", label=tr(label)))

    # -------------------------------------------------------------------- close
    def _finish_close(self) -> None:
        self._shutting_down = True
        self._shutdown_engine()
        self.player.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._align_thread is not None:
            QMessageBox.information(
                self, "Alignment running", "Cancel the alignment before closing."
            )
            event.ignore()
            return
        if self._separate_thread is not None:
            QMessageBox.information(
                self,
                tr("dialog.separation_running"),
                tr("status.separation_running_close"),
            )
            event.ignore()
            return
        if self._tap_workspace is not None and self._tap_workspace.has_running_align():
            QMessageBox.information(
                self,
                tr("tap.align"),
                tr("status.wait_for_alignment"),
            )
            event.ignore()
            return
        if self._owned_engine_has_active_jobs():
            answer = QMessageBox.question(
                self,
                tr("engine.title"),
                tr("engine.close_busy_confirm"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if not (self.history.dirty or self._draft_dirty) or (
            not self.project.audio_tracks
            and not any(
                track.lines or (track.draft and track.draft.lines)
                for track in self.project.lyric_tracks
            )
        ):
            self._finish_close()
            event.accept()
            return
        answer = QMessageBox.question(
            self,
            "Unsaved changes",
            "Save changes before closing?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            if self.save_project():
                self._finish_close()
                event.accept()
            else:
                event.ignore()
        elif answer == QMessageBox.StandardButton.Discard:
            self._finish_close()
            event.accept()
        else:
            event.ignore()
