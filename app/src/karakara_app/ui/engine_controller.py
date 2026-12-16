"""主窗口的引擎生命周期、对齐与分离任务控制器。"""

from __future__ import annotations

import logging
import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import soundfile as sf
from karakara_core.backends import scan_local_models
from karakara_core.reports import ProgressEvent, RunReport
from karakara_core.service import AlignResult
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QInputDialog,
    QMessageBox,
    QProgressDialog,
)

from karakara_app.dialogs.align import AlignDialog
from karakara_app.dialogs.engine import EngineDialog
from karakara_app.dialogs.report import ReportDialog
from karakara_app.dialogs.separate import SeparateDialog
from karakara_app.engine.client import EngineClient
from karakara_app.engine.launcher import (
    EngineLaunchCancelled,
    EngineLauncher,
    EngineSession,
)
from karakara_app.engine.settings import AlignSettings, SeparateSettings
from karakara_app.i18n import tr
from karakara_app.lrc import lines_from_lyrics, project_to_lyrics
from karakara_app.model import (
    AudioTrack,
    LyricLine,
    LyricTrack,
    ReplaceLinesCommand,
    SeparateAudioCommand,
    SetLyricAudioBindingCommand,
    new_id,
)
from karakara_app.preferences import Preferences
from karakara_app.workers.align import AlignFailure, AlignWorker
from karakara_app.workers.separate import SeparateWorker

if TYPE_CHECKING:
    from karakara_app.ui.main_window import MainWindow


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


logger = logging.getLogger(__name__)

_ACTIVE_LAUNCH_THREADS: set[_EngineLaunchThread] = set()

_SEPARATOR_MODEL_DIR_ENVS: dict[str, str] = {
    "demucs": "KARAKARA_DEMUCS_MODEL_DIR",
    "audio-separator": "KARAKARA_AUDIO_SEPARATOR_MODEL_DIR",
}

LaunchConfigState = Literal["owned_running", "launching", "attached", "idle"]


def _build_launcher(
    preferences: Preferences,
    *,
    previous: EngineLauncher | None = None,
) -> EngineLauncher:
    command, env = preferences.engine_launch_config()
    if previous is None:
        return EngineLauncher(command=command, env=env)
    return EngineLauncher(
        command=command,
        env=env,
        startup_timeout_s=previous._startup_timeout_s,
        health_timeout_s=previous._health_timeout_s,
        poll_interval_s=previous._poll_interval_s,
        shutdown_timeout_s=previous._shutdown_timeout_s,
        log_file=previous._log_file,
        runtime_base=previous._runtime_base,
        logs_base=previous._logs_base,
    )


class EngineController(QObject):
    """管理 engine 会话、后台拉起、对齐与分离工作流。"""

    status_changed = Signal(str)

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window
        self.launcher = _build_launcher(window.preferences)
        self.session: EngineSession | None = None
        self.status_key = "engine.status_not_started"
        self.last_align_settings = AlignSettings()
        self.last_separate_settings = SeparateSettings()
        self.last_report: RunReport | None = None

        self._launch_thread: _EngineLaunchThread | None = None
        self._launch_cancel: _LaunchCancel | None = None
        self._launch_progress: QProgressDialog | None = None
        self._shutting_down_engine = False

        self._align_thread: QThread | None = None
        self._align_worker: AlignWorker | None = None
        self._align_progress: QProgressDialog | None = None
        self._align_track_id: str | None = None

        self._separate_thread: QThread | None = None
        self._separate_worker: SeparateWorker | None = None
        self._separate_progress: QProgressDialog | None = None
        self._separate_source_id: str | None = None

    @property
    def is_align_running(self) -> bool:
        return self._align_thread is not None

    @property
    def is_separate_running(self) -> bool:
        return self._separate_thread is not None

    def reset_report(self) -> None:
        self.last_report = None
        self._align_track_id = None
        self._window.action_report.setEnabled(False)

    # -------------------------------------------------------- engine lifecycle
    def set_status_key(self, key: str) -> None:
        self.status_key = key
        self.status_changed.emit(key)

    def retranslate_status(self) -> None:
        self.set_status_key(self.status_key)

    def update_launch_config(self, preferences: Preferences) -> LaunchConfigState:
        """按新首选项重建 launcher（保留超时与目录配置），返回当前会话状态。"""
        self.launcher = _build_launcher(preferences, previous=self.launcher)
        if self._launch_thread is not None and self._launch_thread.isRunning():
            return "launching"
        session = self.session
        if session is None:
            return "idle"
        if session.owned:
            if session.process is not None and session.process.poll() is not None:
                return "idle"
            return "owned_running"
        return "attached"

    def _separator_models_provider(self, backend: str) -> tuple[list[str], str | None]:
        session = self.session
        if session is not None:
            client = EngineClient(session.base_url)
            try:
                payload = client.models("separator", backend, timeout=1.5)
            except Exception as exc:  # noqa: BLE001 - 在线查询失败时记录日志并回退本地扫描
                logger.warning(
                    "向已连接 engine 查询可用模型失败（separator/%s），回退本地扫描: %s",
                    backend,
                    exc,
                )
            else:
                raw_models = payload.get("models")
                names = (
                    [str(name) for name in raw_models]
                    if isinstance(raw_models, list)
                    else []
                )
                raw_default = payload.get("default_model")
                default_name = (
                    str(raw_default)
                    if isinstance(raw_default, str) and raw_default
                    else None
                )
                return names, default_name
            finally:
                client.close()
        model_dir = self._window.preferences.configured_model_dir("separator", backend)
        if model_dir is None:
            env_name = _SEPARATOR_MODEL_DIR_ENVS.get(backend)
            raw = os.environ.get(env_name, "").strip() if env_name else ""
            if raw:
                model_dir = Path(raw)
        _, models, default_model = scan_local_models(
            "separator", backend, model_dir=model_dir
        )
        return models, default_model

    def on_shutdown_from_dialog(self) -> None:
        session, self.session = self.session, None
        self.set_status_key("engine.status_not_started")
        if session is not None and session.owned:
            # EngineDialog 已发送 /v1/shutdown；在后台等待优雅退出后再释放 Job 句柄，
            # 避免立即 close Job 触发 KILL_ON_JOB_CLOSE 强杀正在排空的 engine。
            def _reap() -> None:
                try:
                    self.launcher.close(session, send_shutdown=False)
                except Exception:  # noqa: BLE001 - 后台回收不弹错误
                    pass

            threading.Thread(
                target=_reap, name="karakara-engine-reap", daemon=True
            ).start()

    def cancel_launch(self) -> None:
        token = self._launch_cancel
        if token is not None:
            token.cancel()

    def ensure_running_async(
        self,
        engine_url: str | None,
        on_ready: Callable[[EngineSession], None],
    ) -> None:
        """在后台线程确保目标 engine 可用，完成后把真实 ``EngineSession`` 交给回调。"""
        win = self._window
        if self._shutting_down_engine or self._launch_thread is not None:
            win.statusBar().showMessage(tr("engine.starting_prompt"))
            return
        url = self.last_align_settings.engine_url if engine_url is None else engine_url
        cancel = _LaunchCancel()
        self._launch_cancel = cancel
        self.set_status_key("engine.status_starting")
        win.statusBar().showMessage(tr("engine.starting_prompt"))

        progress = QProgressDialog(
            tr("engine.starting_prompt"),
            tr("action.cancel"),
            0,
            0,
            win,
        )
        progress.setWindowTitle(tr("engine.title"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(200)
        progress.canceled.connect(self.cancel_launch)
        self._launch_progress = progress

        thread = _EngineLaunchThread(
            self.launcher,
            url,
            self.session,
            cancel,
        )
        self._launch_thread = thread
        _ACTIVE_LAUNCH_THREADS.add(thread)

        def _cleanup_thread() -> None:
            _ACTIVE_LAUNCH_THREADS.discard(thread)
            thread.deleteLater()

        def _close_progress() -> None:
            if self._launch_progress is progress:
                self._launch_progress = None
            progress.close()
            progress.deleteLater()

        def _on_succeeded(session: EngineSession) -> None:
            if self._launch_thread is thread:
                self._launch_thread = None
                self._launch_cancel = None
            _close_progress()
            if win._shutting_down:
                if session.owned and session is not self.session:
                    self.launcher.close(session)
                return
            if self.session is not None and session is not self.session:
                self.launcher.close(self.session)
            self.session = session
            self.set_status_key(
                "engine.status_owned" if session.owned else "engine.status_attached"
            )
            on_ready(session)

        def _on_failed(exc: BaseException) -> None:
            if self._launch_thread is thread:
                self._launch_thread = None
                self._launch_cancel = None
            _close_progress()
            if win._shutting_down:
                return
            if isinstance(exc, EngineLaunchCancelled):
                self.set_status_key(
                    "engine.status_owned"
                    if self.session and self.session.owned
                    else (
                        "engine.status_attached"
                        if self.session
                        else "engine.status_not_started"
                    )
                )
                win.statusBar().showMessage(tr("engine.launch_cancelled"))
                return
            self.set_status_key("engine.status_unavailable")
            QMessageBox.critical(win, tr("dialog.engine_unavailable"), str(exc))
            win.statusBar().showMessage(tr("status.engine_unavailable", error=exc))

        thread.finished.connect(_cleanup_thread)
        thread.succeeded.connect(_on_succeeded)
        thread.failed.connect(_on_failed)
        thread.start()

    def shutdown(self) -> None:
        if self._shutting_down_engine:
            return
        self._shutting_down_engine = True
        try:
            self.cancel_launch()
            launch_thread = self._launch_thread
            if launch_thread is not None and launch_thread.isRunning():
                launch_thread.wait(3000)
            session, self.session = self.session, None
            self.set_status_key("engine.status_not_started")
            if session is None:
                return
            if not session.owned or session.process is None:
                try:
                    self.launcher.close(session)
                except Exception:  # noqa: BLE001 - 退出路径不再弹窗
                    pass
                return
            done = threading.Event()

            def _close_bg() -> None:
                try:
                    self.launcher.close(session)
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
        finally:
            self._shutting_down_engine = False

    def owned_has_active_jobs(self) -> bool:
        session = self.session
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

    def open_instances(self) -> None:
        win = self._window

        def _sync_separator(backend: str, model: str, device: str) -> None:
            self.last_separate_settings = replace(
                self.last_separate_settings,
                backend=backend,
                model=model,
                device=device,
            )
            self.last_align_settings = replace(
                self.last_align_settings,
                separator_backend=backend,
                separator_model=model,
                separator_device=device,
            )

        def _sync_aligner(backend: str) -> None:
            self.last_align_settings = replace(
                self.last_align_settings,
                aligner_backend=backend,
            )

        def _open(session: EngineSession) -> None:
            dialog = EngineDialog(
                win,
                engine_url=session.base_url,
                settings=self.last_align_settings,
            )
            dialog.engine_shutdown_sent.connect(self.on_shutdown_from_dialog)
            dialog.separator_warmed.connect(_sync_separator)
            dialog.aligner_warmed.connect(_sync_aligner)
            dialog.exec()

        self.ensure_running_async(None, _open)

    # --------------------------------------------------------------- alignment
    @staticmethod
    def line_is_locked(line: LyricLine) -> bool:
        """行锁或任意词锁都视为这一行不参与整行对齐。"""
        return line.locked or any(word.locked for word in line.words)

    @classmethod
    def alignable_line_indices(cls, track: LyricTrack) -> tuple[int, ...]:
        return tuple(
            index
            for index, line in enumerate(track.lines)
            if not cls.line_is_locked(line)
        )

    def confirm_non_vocal_alignment(self, track: AudioTrack) -> bool:
        win = self._window
        if (
            track.stem_type == "vocals"
            or not win.preferences.confirm_non_vocal_alignment
        ):
            return True
        box = QMessageBox(win)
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
            win.preferences = replace(
                win.preferences, confirm_non_vocal_alignment=False
            )
            win.preferences.save(win._settings)
        return True

    def _preferred_alignment_audio_track(self) -> AudioTrack | None:
        win = self._window
        target = win.timeline.active_track
        if target is not None and target[0] == "audio":
            if 0 <= target[1] < len(win.project.audio_tracks):
                track = win.project.audio_tracks[target[1]]
                if not track.is_group and track.path:
                    return track
        return win.project.primary_audio_track()

    def _alignment_audio_track(
        self, lyric: LyricTrack | None = None
    ) -> AudioTrack | None:
        win = self._window
        if lyric is not None:
            if lyric.align_audio_track_id is None:
                return None
            audio = win.project.find_audio_track(lyric.align_audio_track_id)
            if audio is not None and audio.is_leaf and audio.path:
                return audio
            return None
        return self._preferred_alignment_audio_track()

    def _choose_alignment_audio(self, lyric: LyricTrack) -> AudioTrack | None:
        win = self._window
        candidates = [track for track in win.project.iter_audio_leaves() if track.path]
        if not candidates:
            win.statusBar().showMessage(tr("status.no_leaf_audio"))
            return None
        current = (
            self._alignment_audio_track(lyric)
            or self._preferred_alignment_audio_track()
        )
        names = [track.name for track in candidates]
        selected = current.name if current in candidates else names[0]
        name, accepted = QInputDialog.getItem(
            win,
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
        if not win.history.execute(command, win.project):
            return None
        return chosen

    def align_selected(self) -> None:
        win = self._window
        line = win.timeline.selected_line()
        if line is None:
            win.statusBar().showMessage(tr("ui.select_line_first"))
            return
        if self.line_is_locked(line):
            win.statusBar().showMessage(tr("status.line_locked"))
            return
        found = win.project.find_line(line.id)
        if found is None:
            win.statusBar().showMessage(tr("status.line_missing"))
            return
        track, _line = found
        win.timeline.select_track("lyric", win.project.lyric_tracks.index(track))
        index = track.lines.index(line)
        self.open_align_dialog(only_lines=(index,))

    def open_align_dialog(self, only_lines: tuple[int, ...] | None = None) -> None:
        win = self._window
        if self._align_thread is not None:
            win.statusBar().showMessage(tr("status.alignment_running"))
            return
        if not win.project.iter_lines():
            win.statusBar().showMessage(tr("status.import_lyrics_first"))
            return
        _index, track = win._active_lyric_track()
        audio_track = self._alignment_audio_track(track)
        if audio_track is None:
            audio_track = self._choose_alignment_audio(track)
            if audio_track is None:
                return
        if only_lines is None:
            only_lines = self.alignable_line_indices(track)
            if not only_lines:
                win.statusBar().showMessage(tr("status.all_lines_locked"))
                return
        if not self.confirm_non_vocal_alignment(audio_track):
            return
        dialog = AlignDialog(win, self.last_align_settings)
        if not dialog.exec():
            return
        settings = dialog.settings()
        if only_lines is not None:
            settings = replace(settings, only_lines=only_lines)
        self.last_align_settings = settings
        self._align_track_id = track.id
        try:
            lyrics = project_to_lyrics(win.project, track_id=track.id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(win, tr("dialog.align"), str(exc))
            return
        self._start_align(win._audio_file_path(audio_track.path), lyrics, settings)

    def _start_align(
        self, audio_path: Path, lyrics: Lyrics, settings: AlignSettings
    ) -> None:
        win = self._window

        def _launch(session: EngineSession) -> None:
            effective = replace(settings, engine_url=session.base_url)
            thread = QThread(win)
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
            progress = QProgressDialog("Starting alignment...", "Cancel", 0, 0, win)
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            progress.canceled.connect(self._cancel_align)
            progress.show()
            self._align_progress = progress
            win.action_align.setEnabled(False)
            thread.start()

        self.ensure_running_async(settings.engine_url, _launch)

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
        self._window.statusBar().showMessage(
            f"{stage} {current}/{total} {message}".strip()
        )

    def _close_align_progress(self) -> None:
        if self._align_progress is not None:
            self._align_progress.close()
            self._align_progress = None

    def _on_align_finished(self, result: AlignResult) -> None:
        win = self._window
        self._close_align_progress()
        track = win.project.find_track(self._align_track_id or "")
        if track is None:
            track = win.project.ensure_lyric_track()
        old_lines = list(track.lines)
        new_lines = lines_from_lyrics(result.lyrics, old_lines)
        command = ReplaceLinesCommand(
            track.id, old_lines, new_lines, "command.apply_alignment"
        )
        if win.history.execute(command, win.project):
            win.timeline.refresh()
            win._project_edited()
            win._update_inspector()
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
        win.action_report.setEnabled(True)
        win.statusBar().showMessage(summary)
        if counts.failed or counts.skipped or result.report.warnings:
            self.show_last_report()

    def show_last_report(self) -> None:
        win = self._window
        if self.last_report is None:
            win.statusBar().showMessage(tr("status.no_report"))
            return
        dialog = ReportDialog(self.last_report, win)
        dialog.line_selected.connect(
            lambda row, dlg=dialog: self._report_line_selected(row, dlg)
        )
        dialog.exec()

    def _report_line_selected(self, row: int, dialog: ReportDialog) -> None:
        win = self._window
        track = win.project.find_track(self._align_track_id or "")
        if track is None:
            _index, track = win._active_lyric_track()
        lines = track.lines
        if 0 <= row < len(lines):
            line = lines[row]
            win.timeline.select_line(line.id)
            win.timeline.set_playhead(line.start_ms)
            win._update_inspector()
            win._update_preview()
        dialog.accept()

    def _on_align_failed(self, failure: object) -> None:
        win = self._window
        self._close_align_progress()
        win.statusBar().showMessage(tr("status.alignment_failed"))
        message = failure.message if isinstance(failure, AlignFailure) else str(failure)
        report = failure.report if isinstance(failure, AlignFailure) else None
        QMessageBox.critical(win, tr("dialog.alignment_failed"), message)
        if report is not None:
            ReportDialog(report, win).exec()

    def _on_align_cancelled(self, message: str) -> None:
        self._close_align_progress()
        self._window.statusBar().showMessage(
            tr("status.alignment_cancelled", message=message)
        )

    def _on_align_thread_finished(self) -> None:
        self._close_align_progress()
        self._align_worker = None
        self._align_thread = None
        self._window.action_align.setEnabled(True)

    # -------------------------------------------------------------- separation
    def open_separate_audio(self) -> None:
        win = self._window
        if self._separate_thread is not None:
            win.statusBar().showMessage(tr("status.separation_running"))
            return
        track = win._active_audio_track()
        if track is None:
            win.statusBar().showMessage(tr("status.select_audio_track"))
            return
        if track.is_group:
            win.statusBar().showMessage(tr("status.select_leaf_audio"))
            return
        if track.parent_id is not None:
            win.statusBar().showMessage(tr("status.cannot_separate_child"))
            return
        if win.project_path is None and not win.save_project_as():
            return
        if win.project_path is None:
            return
        dialog = SeparateDialog(
            win,
            self.last_separate_settings,
            models_provider=self._separator_models_provider,
        )
        if not dialog.exec():
            return
        settings = replace(
            dialog.settings(),
            engine_url=self.last_align_settings.engine_url,
        )
        self.last_separate_settings = settings
        source = win._audio_file_path(track.path)
        if not source.is_file():
            QMessageBox.critical(
                win, tr("dialog.separate_audio"), tr("status.audio_missing")
            )
            return
        dest = win.project_path.parent / "stems" / track.id
        if dest.exists() and any(dest.iterdir()):
            answer = QMessageBox.question(
                win,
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
        win = self._window

        def _launch(session: EngineSession) -> None:
            effective = replace(settings, engine_url=session.base_url)
            thread = QThread(win)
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
                win,
            )
            progress.setWindowTitle(tr("dialog.separate_audio"))
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setCancelButton(None)
            progress.setMinimumDuration(0)
            progress.show()
            self._separate_progress = progress
            thread.start()

        self.ensure_running_async(settings.engine_url, _launch)

    def _close_separate_progress(self) -> None:
        if self._separate_progress is not None:
            self._separate_progress.close()
            self._separate_progress = None

    def _rebind_lyric_after_separation(
        self, lyric: LyricTrack, children: list[AudioTrack]
    ) -> None:
        win = self._window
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
            win,
            tr("dialog.separate_audio"),
            tr("dialog.rebind_lyric_prompt", name=lyric.name),
            names,
            default,
            False,
        )
        if not accepted:
            win.statusBar().showMessage(
                tr("status.lyric_still_unbound", name=lyric.name)
            )
            return
        chosen = children[names.index(name)]
        command = SetLyricAudioBindingCommand(lyric.id, None, chosen.id)
        win.history.execute(command, win.project)

    def _on_separate_finished(self, stems: object) -> None:
        win = self._window
        self._close_separate_progress()
        if not isinstance(stems, dict) or self._separate_source_id is None:
            self._on_separate_failed(tr("status.invalid_separator_result"))
            return
        source = win.project.find_audio_track(self._separate_source_id)
        if source is None or win.project_path is None:
            return
        project_dir = win.project_path.parent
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
            for lyric in win.project.lyric_tracks
            if lyric.align_audio_track_id == source.id
        ]
        try:
            if not win.history.execute(command, win.project):
                return
        except Exception as exc:  # noqa: BLE001
            self._on_separate_failed(str(exc))
            return
        for lyric_id in bound_lyrics:
            lyric = win.project.find_track(lyric_id)
            if lyric is not None:
                self._rebind_lyric_after_separation(lyric, children)
        win._ensure_audios()
        win.timeline.refresh()
        index = win.project.audio_tracks.index(source)
        win.timeline.select_track("audio", index)
        win._project_edited()
        win.statusBar().showMessage(
            tr("status.separated_audio", name=source.name, count=len(children))
        )

    def _on_separate_failed(self, message: str) -> None:
        self._close_separate_progress()
        self._separate_source_id = None
        QMessageBox.critical(self._window, tr("dialog.separate_audio"), message)

    def _on_separate_thread_finished(self) -> None:
        self._close_separate_progress()
        self._separate_thread = None
        self._separate_worker = None
        self._separate_source_id = None
