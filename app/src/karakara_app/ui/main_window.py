"""PySide6 主窗口、传输控制与协作者装配。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QToolBar,
    QToolButton,
)

from karakara_app.audio import (
    AudioData,
    MultiAudioPlayer,
    default_output_device,
    output_device_key,
    output_devices,
)
from karakara_app.dialogs.preferences import PreferencesDialog
from karakara_app.engine.settings import AlignSettings
from karakara_app.i18n import current_language, set_language, tr
from karakara_app.model import (
    AudioTrack,
    History,
    LyricTrack,
    Project,
    TextDraft,
    TrackKind,
    touches_lyrics,
)
from karakara_app.preferences import Preferences
from karakara_app.theme import (
    ACCENT,
    BG,
    HIGHLIGHT,
    PANEL,
    PANEL_ALT,
    RULER,
    SELECTED,
    TEXT,
    TOOLTIP_BG,
    TOOLTIP_BORDER,
)
from karakara_app.ui.engine_controller import EngineController
from karakara_app.ui.inspector import InspectorPanel, format_ms
from karakara_app.ui.lyric_editor import LyricEditor
from karakara_app.ui.preview import LyricsPreview
from karakara_app.ui.project_controller import ProjectController
from karakara_app.ui.tap_workspace import TapWorkspace
from karakara_app.ui.timeline import ContextMenuRequest, Selection, TimelineWidget

APP_NAME = "karakara"
PLAYBACK_TIMER_MS = 33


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
        self._lyrics_dirty = False
        self._draft_dirty = False
        self._tap_workspace: TapWorkspace | None = None
        self._shutting_down = False
        self.engine = EngineController(self)
        self.lyric_editor = LyricEditor(self)
        self.project_io = ProjectController(self)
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
        self.action_snap = self._action(
            "action.snap",
            shortcut="S",
            slot=self._toggle_snap_master,
            checkable=True,
        )
        self.action_snap.setToolTip(tr("tooltip.snap"))
        self.action_snap_block_to_playhead = self._action(
            "action.snap_block_to_playhead",
            slot=lambda: self._toggle_snap_option("snap_block_to_playhead"),
            checkable=True,
        )
        self.action_snap_block_to_blocks = self._action(
            "action.snap_block_to_blocks",
            slot=lambda: self._toggle_snap_option("snap_block_to_blocks"),
            checkable=True,
        )
        self.action_snap_playhead_to_blocks = self._action(
            "action.snap_playhead_to_blocks",
            slot=lambda: self._toggle_snap_option("snap_playhead_to_blocks"),
            checkable=True,
        )
        self._sync_snap_actions()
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
        view_menu.addSeparator()
        view_menu.addAction(self.action_snap)
        view_menu.addAction(self.action_snap_block_to_playhead)
        view_menu.addAction(self.action_snap_block_to_blocks)
        view_menu.addAction(self.action_snap_playhead_to_blocks)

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
        self.snap_menu = QMenu(self)
        self.snap_menu.addAction(self.action_snap_block_to_playhead)
        self.snap_menu.addAction(self.action_snap_block_to_blocks)
        self.snap_menu.addAction(self.action_snap_playhead_to_blocks)
        self.snap_button = QToolButton(self)
        self.snap_button.setDefaultAction(self.action_snap)
        self.snap_button.setMenu(self.snap_menu)
        self.snap_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        toolbar.addWidget(self.snap_button)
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

        self.inspector = InspectorPanel(self.preferences.nudge_step_ms, self)
        self.inspector.set_start_requested.connect(self._set_start)
        self.inspector.set_end_requested.connect(self._set_end)
        self.inspector.nudge_requested.connect(self.nudge)
        self.inspector.toggle_lock_requested.connect(self.toggle_lock)
        self.inspector.split_word_requested.connect(self.split_selected_word)
        self.inspector.merge_word_requested.connect(self.merge_selected_word)
        self.inspector.delete_word_requested.connect(self.delete_selected_word)
        self.inspector.edit_word_requested.connect(self.edit_selected_word_text)
        self.inspector.split_line_requested.connect(self.split_selected_line)
        self.inspector.merge_line_requested.connect(self.merge_selected_line)
        self.inspector.delete_line_requested.connect(self.delete_selected_line)
        self.inspector.edit_line_requested.connect(self.edit_selected_line_text)
        self.inspector.split_line_words_requested.connect(
            self.split_selected_line_into_words
        )
        self.inspector.align_selected_requested.connect(self.align_selected)
        self.inspector.clear_selection_requested.connect(self.timeline.clear_selection)
        self.inspector.select_parent_line_requested.connect(self._select_parent_line)
        self.inspector.word_selected.connect(self._word_clicked)
        self.inspector.track_properties_requested.connect(
            lambda: self.edit_track_properties()
        )
        self.inspector.separate_audio_requested.connect(self.open_separate_audio)
        self.inspector.ungroup_audio_requested.connect(self.ungroup_active_audio)
        self.inspector.toggle_audio_enabled_requested.connect(
            self._toggle_active_audio_enabled
        )
        self.inspector.solo_audio_requested.connect(self._solo_active_audio)
        self.inspector.text_draft_requested.connect(self.open_text_draft)
        self.inspector.align_all_requested.connect(lambda: self.open_align_dialog())
        self.inspector.add_line_requested.connect(self.add_line)
        self.inspector.paste_lyrics_requested.connect(self.paste_lyrics)
        self.inspector.toggle_lyric_hidden_requested.connect(
            self._toggle_active_lyric_hidden
        )
        self.inspector.toggle_lyric_solo_requested.connect(
            self._toggle_active_lyric_solo
        )
        self.inspector.add_lyric_track_requested.connect(self.add_lyric_track)
        self.inspector.move_track_requested.connect(self.move_active_track)
        self.inspector.remove_track_requested.connect(self.remove_active_track)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.addWidget(self.left_splitter)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([1_000, 300])
        self.setCentralWidget(self.splitter)
        self.resize(1_500, 900)

        self.btn_engine_status = QPushButton(tr(self.engine.status_key), self)
        self.btn_engine_status.setFlat(True)
        self.btn_engine_status.clicked.connect(self.open_engine_instances)
        self.engine.status_changed.connect(
            lambda key: self.btn_engine_status.setText(tr(key))
        )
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
        self.inspector.set_nudge_step(self.preferences.nudge_step_ms)

    def _sync_snap_actions(self) -> None:
        prefs = self.preferences
        self.action_snap.setChecked(prefs.snap_enabled)
        self.action_snap_block_to_playhead.setChecked(prefs.snap_block_to_playhead)
        self.action_snap_block_to_blocks.setChecked(prefs.snap_block_to_blocks)
        self.action_snap_playhead_to_blocks.setChecked(prefs.snap_playhead_to_blocks)

    def _commit_snap_preferences(self, updated: Preferences) -> None:
        self.preferences = updated
        self.preferences.save(self._settings)
        self.timeline.set_preferences(self.preferences)
        self._sync_snap_actions()

    def _toggle_snap_master(self) -> None:
        enabled = self.action_snap.isChecked()
        self._commit_snap_preferences(replace(self.preferences, snap_enabled=enabled))
        self.statusBar().showMessage(
            tr("status.snap_enabled" if enabled else "status.snap_disabled")
        )

    def _toggle_snap_option(
        self,
        field: Literal[
            "snap_block_to_playhead",
            "snap_block_to_blocks",
            "snap_playhead_to_blocks",
        ],
    ) -> None:
        action = {
            "snap_block_to_playhead": self.action_snap_block_to_playhead,
            "snap_block_to_blocks": self.action_snap_block_to_blocks,
            "snap_playhead_to_blocks": self.action_snap_playhead_to_blocks,
        }[field]
        value = action.isChecked()
        self._commit_snap_preferences(replace(self.preferences, **{field: value}))
        self.statusBar().showMessage(
            tr(
                "status.snap_option_toggled",
                name=action.text(),
                state=tr("ui.on" if value else "ui.off"),
            )
        )

    def open_preferences(self) -> None:
        dialog = PreferencesDialog(self, self.preferences)
        if dialog.exec():
            self._apply_preferences(dialog.preferences())

    def _has_active_engine_work(self) -> bool:
        return (
            self.engine.is_align_running
            or self.engine.is_separate_running
            or (
                self._tap_workspace is not None
                and self._tap_workspace.has_running_align()
            )
            or self.engine.owned_has_active_jobs()
        )

    def _apply_preferences(self, preferences: Preferences) -> None:
        old_launch = self.preferences.engine_launch_config()
        self.preferences = preferences
        preferences.save(self._settings)
        self.timeline.set_preferences(preferences)
        self._sync_snap_actions()
        if self._tap_workspace is not None:
            self._tap_workspace.refresh_shortcuts()
        self._update_nudge_labels()
        if old_launch != preferences.engine_launch_config():
            state = self.engine.update_launch_config(preferences)
            if state == "launching":
                self.statusBar().showMessage(tr("status.engine_paths_next_restart"))
                return
            if state == "attached":
                self.statusBar().showMessage(
                    tr("status.engine_paths_attached_external")
                )
                return
            if state == "owned_running":
                if self._has_active_engine_work():
                    self.statusBar().showMessage(tr("status.engine_paths_next_restart"))
                    return
                answer = QMessageBox.question(
                    self,
                    tr("preferences.engine_paths_changed_title"),
                    tr("preferences.engine_paths_changed_prompt"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if answer == QMessageBox.StandardButton.Yes:
                    self.engine.shutdown()
                    self.statusBar().showMessage(
                        tr("status.engine_restarted_for_paths")
                    )
                    return
        self.statusBar().showMessage(tr("status.preferences_saved"))

    def retranslate_ui(self) -> None:
        self.engine.retranslate_status()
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
        self.action_snap.setToolTip(tr("tooltip.snap"))
        self.output_label.setText(tr("ui.output"))
        self.inspector.retranslate_ui()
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
        self.timeline.context_menu_requested.connect(self._show_timeline_context_menu)

    def build_timeline_context_menu(self, request: ContextMenuRequest) -> QMenu:
        """按时间轴右键命中目标构建上下文菜单（复用现有 QAction 保持快捷键与译文一致）。"""
        menu = QMenu(self)
        if request.target_type == "track_header":
            self._populate_track_header_menu(menu, request)
        elif request.target_type == "word":
            menu.addAction(self.action_edit_word)
            menu.addAction(self.action_split_word)
            menu.addAction(self.action_merge_word)
            menu.addAction(self.action_delete_word)
            menu.addSeparator()
            menu.addAction(self.action_set_start)
            menu.addAction(self.action_set_end)
            menu.addAction(self.action_lock)
            menu.addSeparator()
            menu.addAction(self.action_align_selected)
        elif request.target_type == "line":
            if self.timeline.is_multi_selected():
                menu.addAction(self.action_lock)
                menu.addAction(self.action_delete_line)
                menu.addSeparator()
                menu.addAction(
                    tr("action.clear_selection"), self.timeline.clear_selection
                )
            else:
                menu.addAction(self.action_align_selected)
                menu.addAction(self.action_edit_line)
                menu.addAction(self.action_split_line_words)
                menu.addSeparator()
                menu.addAction(self.action_split_line)
                menu.addAction(self.action_merge_line)
                menu.addAction(self.action_set_start)
                menu.addAction(self.action_set_end)
                menu.addAction(self.action_lock)
                menu.addSeparator()
                menu.addAction(self.action_delete_line)
        elif request.target_type == "empty":
            menu.addAction(self.action_add_line)
            menu.addAction(self.action_paste_lyrics)
            menu.addSeparator()
            menu.addAction(self.action_add_lyric_track)
            menu.addAction(self.action_fit)
        return menu

    def _populate_track_header_menu(
        self, menu: QMenu, request: ContextMenuRequest
    ) -> None:
        kind = request.track_kind
        index = request.track_index
        if kind is None or index is None:
            return
        if kind == "audio" and 0 <= index < len(self.project.audio_tracks):
            track = self.project.audio_tracks[index]
            menu.addAction(self.action_track_properties)
            if track.is_group:
                menu.addAction(self.action_ungroup_audio)
            elif track.parent_id is None:
                menu.addAction(self.action_separate_audio)
            menu.addSeparator()
            toggle_en = menu.addAction(
                tr("action.toggle_track_enabled"),
                lambda i=index: self.timeline.toggle_audio_enabled(i),
            )
            toggle_en.setCheckable(True)
            toggle_en.setChecked(track.enabled)
            # 音频独奏是单向命令（SoloAudioCommand），因此不设 checkable，避免无法取消勾选。
            menu.addAction(
                tr("action.toggle_track_solo"),
                lambda i=index: self.timeline.solo_audio_track(i),
            )
            if track.parent_id is None:
                menu.addSeparator()
                menu.addAction(self.action_move_track_up)
                menu.addAction(self.action_move_track_down)
            menu.addSeparator()
            menu.addAction(self.action_remove_lyric_track)
        elif kind == "lyric" and 0 <= index < len(self.project.lyric_tracks):
            lyric_track = self.project.lyric_tracks[index]
            menu.addAction(self.action_track_properties)
            menu.addAction(self.action_text_draft)
            menu.addAction(self.action_align)
            menu.addSeparator()
            toggle_hide = menu.addAction(
                tr("action.toggle_track_hidden"),
                lambda i=index: self.timeline.toggle_lyric_hidden(i),
            )
            toggle_hide.setCheckable(True)
            toggle_hide.setChecked(lyric_track.mute)
            toggle_solo = menu.addAction(
                tr("action.toggle_track_solo"),
                lambda i=index: self.timeline.toggle_lyric_solo(i),
            )
            toggle_solo.setCheckable(True)
            toggle_solo.setChecked(lyric_track.solo)
            menu.addSeparator()
            menu.addAction(self.action_add_lyric_track)
            menu.addAction(self.action_move_track_up)
            menu.addAction(self.action_move_track_down)
            menu.addAction(self.action_remove_lyric_track)

    def _show_timeline_context_menu(self, request: object) -> None:
        if not isinstance(request, ContextMenuRequest):
            return
        menu = self.build_timeline_context_menu(request)
        try:
            if menu.actions():
                menu.exec(request.global_pos)
        finally:
            menu.deleteLater()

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
        return self.engine.last_align_settings

    def _update_title(self) -> None:
        mask = " *" if (self.history.dirty or self._draft_dirty) else ""
        name = self.project_path.name if self.project_path else self.project.title
        self.setWindowTitle(f"{name}{mask} - {APP_NAME}")

    def _update_time(self) -> None:
        duration = self.project.duration_ms()
        current = self.timeline.playhead_ms
        self.time_label.setText(f"{format_ms(current)} / {format_ms(duration)}")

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
        self._update_inspector()
        self._update_preview()

    def _edit_line_from_timeline(self, line_id: str) -> None:
        self.timeline.select_line(line_id)
        self.edit_selected_line_text()

    def _edit_word_from_timeline(self, line_id: str, word_id: str) -> None:
        self.timeline.select_word(line_id, word_id)
        self.edit_selected_word_text()

    def _resolve_active_track(
        self,
    ) -> tuple[AudioTrack | LyricTrack | None, int]:
        active = self.timeline.active_track
        if active is None:
            return None, 0
        kind, index = active
        if kind == "audio" and 0 <= index < len(self.project.audio_tracks):
            track = self.project.audio_tracks[index]
            children = (
                len(self.project.audio_children(track.id)) if track.is_group else 0
            )
            return track, children
        if kind == "lyric" and 0 <= index < len(self.project.lyric_tracks):
            return self.project.lyric_tracks[index], 0
        return None, 0

    def _update_inspector(self) -> None:
        selected = self.timeline.selected_lines()
        selected_count = len(selected)
        locked_count = sum(1 for _track, item in selected if item.locked)
        active_track, audio_group_children = self._resolve_active_track()
        self.inspector.update_selection(
            self.timeline.selected_line(),
            self.timeline.selected_word(),
            selected_count=selected_count,
            locked_count=locked_count,
            active_track=active_track,
            audio_group_children=audio_group_children,
        )
        single_only = selected_count <= 1
        for action in (
            self.action_set_start,
            self.action_set_end,
            self.action_split_line,
            self.action_merge_line,
            self.action_edit_line,
            self.action_split_line_words,
            self.action_split_word,
            self.action_merge_word,
            self.action_delete_word,
            self.action_edit_word,
            self.action_align_selected,
        ):
            action.setEnabled(single_only)

    def _select_parent_line(self) -> None:
        if self._current_line_id is not None:
            self.timeline.select_line(self._current_line_id)

    def _toggle_active_audio_enabled(self) -> None:
        active = self.timeline.active_track
        if active is not None and active[0] == "audio":
            self.timeline.toggle_audio_enabled(active[1])

    def _solo_active_audio(self) -> None:
        active = self.timeline.active_track
        if active is not None and active[0] == "audio":
            self.timeline.solo_audio_track(active[1])

    def _toggle_active_lyric_hidden(self) -> None:
        active = self.timeline.active_track
        if active is not None and active[0] == "lyric":
            self.timeline.toggle_lyric_hidden(active[1])

    def _toggle_active_lyric_solo(self) -> None:
        active = self.timeline.active_track
        if active is not None and active[0] == "lyric":
            self.timeline.toggle_lyric_solo(active[1])

    def _word_clicked(self, word_id: str) -> None:
        if self._current_line_id is None:
            return
        self.timeline.select_word(self._current_line_id, word_id)

    def _sync_audio_mix(self) -> None:
        self.project_io.sync_audio_mix()

    def _ensure_audios(self) -> None:
        self.project_io.ensure_audios()

    def _audio_file_path(self, stored_path: str) -> Path:
        return self.project_io.audio_file_path(stored_path)

    def _project_edited(self) -> None:
        if touches_lyrics(self.history.last_command):
            self._lyrics_dirty = True
        self._sync_audio_mix()
        self._update_title()
        self._update_inspector()
        self._update_preview()
        self.timeline.update()

    # -------------------------------------------------------------------- file
    def open_project(self) -> None:
        self.project_io.open_project()

    def load_project_path(self, path: Path) -> None:
        self.project_io.load_project_path(path)

    def open_audio(self) -> None:
        self.project_io.open_audio()

    def _active_audio_track(self) -> AudioTrack | None:
        return self.project_io.active_audio_track()

    def open_separate_audio(self) -> None:
        self.engine.open_separate_audio()

    def open_reference_audio(self) -> None:
        self.project_io.open_reference_audio()

    def load_audio_path(self, path: str | Path, *, mark_dirty: bool = True) -> None:
        self.project_io.load_audio_path(path, mark_dirty=mark_dirty)

    def _apply_audio(
        self,
        audio: AudioData,
        *,
        track_id: str | None = None,
        mark_dirty: bool = True,
        rename: bool = True,
        persist_metadata: bool = True,
    ) -> None:
        self.project_io.apply_audio(
            audio,
            track_id=track_id,
            mark_dirty=mark_dirty,
            rename=rename,
            persist_metadata=persist_metadata,
        )

    def open_lyrics(self) -> None:
        self.project_io.open_lyrics()

    def _active_lyric_track(self) -> tuple[int, LyricTrack]:
        return self.project_io.active_lyric_track()

    def edit_track_properties(
        self, target: tuple[TrackKind, int] | None = None
    ) -> None:
        self.project_io.edit_track_properties(target)

    def add_lyric_track(self) -> None:
        self.project_io.add_lyric_track()

    def remove_active_track(self) -> None:
        self.project_io.remove_active_track()

    def remove_active_lyric_track(self) -> None:
        self.project_io.remove_active_lyric_track()

    def ungroup_active_audio(self) -> None:
        self.project_io.ungroup_active_audio()

    def move_active_track(self, delta: int) -> None:
        self.project_io.move_active_track(delta)

    def load_lyrics_path(self, path: str | Path) -> None:
        self.project_io.load_lyrics_path(path)

    def save_project(self) -> bool:
        return self.project_io.save_project()

    def save_project_as(self) -> bool:
        return self.project_io.save_project_as()

    def export_lrc(self) -> None:
        self.project_io.export_lrc()

    def export_all_lrc(self) -> None:
        self.project_io.export_all_lrc()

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
    def align_selected(self) -> None:
        self.engine.align_selected()

    def open_engine_instances(self) -> None:
        self.engine.open_instances()

    def open_align_dialog(self, only_lines: tuple[int, ...] | None = None) -> None:
        self.engine.open_align_dialog(only_lines=only_lines)

    def show_last_report(self) -> None:
        self.engine.show_last_report()

    # ------------------------------------------------------------------ timing
    def paste_lyrics(self) -> None:
        self.lyric_editor.paste_lyrics()

    def add_line(self) -> None:
        self.lyric_editor.add_line()

    def split_selected_line(self) -> None:
        self.lyric_editor.split_selected_line()

    def merge_selected_line(self) -> None:
        self.lyric_editor.merge_selected_line()

    def delete_selected_line(self) -> None:
        self.lyric_editor.delete_selected_line()

    def edit_selected_line_text(self) -> None:
        self.lyric_editor.edit_selected_line_text()

    def set_draft_preview(
        self, track_id: str | None, lines: list[tuple[float, float, str]]
    ) -> None:
        self.timeline.set_draft_preview(track_id, lines)

    def clear_draft_preview(self) -> None:
        self.timeline.set_draft_preview(None, [])

    def _close_tap_workspace(self) -> bool:
        return self.lyric_editor.close_tap_workspace()

    def _replace_draft(self, track: LyricTrack, draft: TextDraft) -> bool:
        return self.lyric_editor.replace_draft(track, draft)

    def open_text_draft(self) -> None:
        self.lyric_editor.open_text_draft()

    def set_boundary(self, field: Literal["start_ms", "end_ms"]) -> None:
        self.lyric_editor.set_boundary(field)

    def nudge(self, delta_ms: float) -> None:
        self.lyric_editor.nudge(delta_ms)

    def toggle_lock(self) -> None:
        self.lyric_editor.toggle_lock()

    def split_selected_line_into_words(self) -> None:
        self.lyric_editor.split_selected_line_into_words()

    def split_selected_word(self) -> None:
        self.lyric_editor.split_selected_word()

    def merge_selected_word(self) -> None:
        self.lyric_editor.merge_selected_word()

    def delete_selected_word(self) -> None:
        self.lyric_editor.delete_selected_word()

    def edit_selected_word_text(self) -> None:
        self.lyric_editor.edit_selected_word_text()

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
        self.engine.shutdown()
        self.player.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.engine.is_align_running:
            QMessageBox.information(
                self, "Alignment running", "Cancel the alignment before closing."
            )
            event.ignore()
            return
        if self.engine.is_separate_running:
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
        if self.engine.owned_has_active_jobs():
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
