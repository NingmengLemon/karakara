from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import soundfile as sf
from karakara_app.audio import AudioData
from karakara_app.dialogs.track_properties import TrackPropertiesDialog
from karakara_app.lrc import serialize_lrc
from karakara_app.model import (
    AudioTrack,
    LyricLine,
    LyricTrack,
    Project,
    SeparateAudioCommand,
    Word,
    new_id,
)
from karakara_app.preferences import Preferences
from karakara_app.ui.main_window import MainWindow, apply_dark_theme
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QMessageBox,
)


def _project() -> tuple[Project, LyricLine]:
    project = Project.empty("app")
    line = LyricLine(id=new_id("line"), text="hello", start_ms=1_000, end_ms=5_000)
    project.ensure_lyric_track().lines.append(line)
    return project, line


def test_main_window_smoke_and_edit(qapp: QApplication) -> None:
    apply_dark_theme(qapp)
    project, line = _project()
    window = MainWindow(project)
    window.resize(1_200, 800)
    window.show()
    qapp.processEvents()
    assert window.timeline.tracks[-1].kind == "lyric"
    window.timeline.select_line(line.id)
    window.timeline.set_playhead(2_000)
    window.set_boundary("start_ms")
    assert line.start_ms == 2_000
    assert window.history.dirty
    window.undo()
    assert line.start_ms == 1_000
    window.redo()
    assert line.start_ms == 2_000
    image = window.grab()
    assert image.width() == 1_200
    window.history.mark_saved()
    window.close()


def test_line_nudge_moves_words_and_keeps_exportable(
    qapp: QApplication,
) -> None:
    project, line = _project()
    word = Word(id="w", text="hello", start_ms=1_000, end_ms=5_000)
    line.words = [word]
    window = MainWindow(project)
    window.timeline.select_line(line.id)

    window.nudge(10.0)

    assert (line.start_ms, line.end_ms) == (1_010, 5_010)
    assert (word.start_ms, word.end_ms) == (1_010, 5_010)
    serialize_lrc(project)
    window.history.mark_saved()
    window.close()


def test_load_project_keeps_track_name(qapp: QApplication, tmp_path: Path) -> None:
    sample_audio = (
        Path(__file__).resolve().parents[2] / "samples" / "whisper_a_secret_to_me.mp3"
    )
    project, _line = _project()
    track = AudioTrack(
        id=new_id("audio"),
        name="Custom One",
        path=str(sample_audio),
        duration_ms=207_000,
        sample_rate=44_100,
    )
    reference = AudioTrack(
        id=new_id("audio"),
        name="Reference",
        path=str(sample_audio),
        duration_ms=207_000,
        sample_rate=44_100,
    )
    project.audio_tracks = [track, reference]
    target = project.save(tmp_path / "project.json")

    window = MainWindow(Project.empty())
    window.load_project_path(target)
    assert [item.name for item in window.project.audio_tracks] == [
        "Custom One",
        "Reference",
    ]
    assert window.project.audio_tracks[0].path == str(sample_audio)
    assert len(window.player.tracks) == 2
    assert window.player.position_ms() == 0.0
    window.history.mark_saved()
    window.close()


def test_load_project_resolves_relative_audio_path(
    qapp: QApplication, tmp_path: Path
) -> None:
    audio_path = tmp_path / "audio.wav"
    sf.write(str(audio_path), np.zeros(100, dtype=np.float32), 100)
    project = Project.empty("relative")
    project.audio_tracks.append(
        AudioTrack(
            id=new_id("audio"),
            name="Relative",
            path="audio.wav",
            duration_ms=1_000,
            sample_rate=100,
        )
    )
    target = project.save(tmp_path / "project.json")

    window = MainWindow(Project.empty())
    window.load_project_path(target)

    assert window.project.audio_tracks[0].path == "audio.wav"
    assert len(window.player.tracks) == 1
    window.history.mark_saved()
    window.close()


def test_lyrics_load_does_not_prompt_for_audio_only_changes(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _line = _project()
    window = MainWindow(project)
    window.history.mark_dirty()
    window._lyrics_dirty = False
    called = False

    def fail_question(*_args: Any, **_kwargs: Any) -> QMessageBox.StandardButton:
        nonlocal called
        called = True
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(QMessageBox, "question", fail_question)
    assert window.project_io.confirm_lyrics_discard()
    assert not called

    window._lyrics_dirty = True
    assert not window.project_io.confirm_lyrics_discard()
    assert called
    window.history.mark_saved()
    window.close()


def test_track_edits_do_not_mark_lyrics_dirty(qapp: QApplication) -> None:
    project, _line = _project()
    window = MainWindow(project)
    track = project.ensure_lyric_track()
    track.height = 220.0
    window.timeline.refresh()
    view = next(item for item in window.timeline.tracks if item.kind == "lyric")
    window.timeline._toggle_track_flag(view, "mute")
    assert not window._lyrics_dirty
    window.history.mark_saved()
    window.close()


def test_align_selected_uses_line_track(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, first_line = _project()
    second_track = LyricTrack(id=new_id("track"), name="Second")
    second_track.lines.append(LyricLine(new_id("line"), "second", 6_000, 8_000))
    project.lyric_tracks.append(second_track)
    window = MainWindow(project)
    captured: list[tuple[int, ...] | None] = []
    monkeypatch.setattr(
        window.engine,
        "open_align_dialog",
        lambda only_lines=None: captured.append(only_lines),
    )
    window.timeline.select_line(second_track.lines[0].id)
    window.align_selected()
    assert captured == [(0,)]
    assert first_line.id != second_track.lines[0].id
    window.history.mark_saved()
    window.close()


def test_add_and_remove_lyric_track(qapp: QApplication) -> None:
    project, _line = _project()
    window = MainWindow(project)
    window.add_lyric_track()
    assert len(project.lyric_tracks) == 2
    assert window.timeline.active_track == ("lyric", 1)
    window.remove_active_lyric_track()
    assert len(project.lyric_tracks) == 1
    window.history.mark_saved()
    window.close()


def test_undo_track_add_refreshes_timeline(qapp: QApplication) -> None:
    project, _line = _project()
    window = MainWindow(project)
    window.add_lyric_track()
    assert len(window.timeline.tracks) == 2

    window.undo()

    assert len(project.lyric_tracks) == 1
    assert len(window.timeline.tracks) == 1
    assert window.timeline.active_track == ("lyric", 0)
    image = window.timeline.grab()
    assert image.width() > 0
    window.history.mark_saved()
    window.close()


def test_empty_project_closes_without_a_prompt(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project.empty("empty")
    window = MainWindow(project)
    asked: list[object] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: (
            asked.append(object()) or QMessageBox.StandardButton.Discard
        ),
    )

    window.close()

    assert not asked


def test_preferences_apply_live(qapp: QApplication, tmp_path: Path) -> None:
    from karakara_app.preferences import Preferences

    window = MainWindow(Project.empty())
    window._settings = QSettings(
        str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat
    )
    preferences = Preferences(
        auto_page_anchor=0.5,
        nudge_step_ms=25.0,
        view_tail_ms=2_000.0,
        min_span_ms=50.0,
        word_lod_ms_per_px=30.0,
    )

    window._apply_preferences(preferences)

    assert window.timeline.auto_page_anchor == 0.5
    assert window.timeline.min_span_ms == 50.0
    assert window.inspector.btn_minus.text() == "-25ms"
    assert window.inspector.btn_plus.text() == "+25ms"
    window.history.mark_saved()
    window.close()


def test_inspector_split_dispatches_to_line_or_word(
    qapp: QApplication,
) -> None:
    del qapp
    project, line = _project()
    window = MainWindow(project)
    try:
        window.set_ui_language("en")
        window.timeline.select_line(line.id)

        assert window.inspector.mode == "line"
        assert window.inspector.btn_split.isEnabled()
        window.inspector.btn_split.click()
        assert window.statusBar().currentMessage() == (
            "Place the playhead inside the selected line."
        )

        # 播放头位于行内时，点击同一个 Split 按钮直接拆分成两行并可撤销
        expected_split_lines = 2
        window.timeline.set_playhead(3_000.0)
        window.inspector.btn_split.click()
        assert len(project.lyric_tracks[0].lines) == expected_split_lines
        window.undo()
        assert len(project.lyric_tracks[0].lines) == 1
        window.timeline.select_line(project.lyric_tracks[0].lines[0].id)

        # 拆成词并选中词后，同一个 Split 按钮会派发到词级拆分
        window.inspector.btn_split_line_words.click()
        assert window.inspector.mode == "word"
        before_words = len(project.lyric_tracks[0].lines[0].words)
        assert before_words > 0
        window.inspector.btn_split.click()
        assert len(project.lyric_tracks[0].lines[0].words) == before_words + 1
        assert window.statusBar().currentMessage() == "Split word"
    finally:
        window.history.mark_saved()
        window.close()


def test_editing_a_boundary_keeps_the_current_zoom(qapp: QApplication) -> None:
    project, line = _project()
    window = MainWindow(project)
    window.timeline.select_line(line.id)
    window.timeline.set_playhead(2_000)
    window.timeline.view_start_ms = 500
    window.timeline.view_end_ms = 3_500

    window.set_boundary("start_ms")

    assert line.start_ms == 2_000
    assert (window.timeline.view_start_ms, window.timeline.view_end_ms) == (
        500,
        3_500,
    )
    window.history.mark_saved()
    window.close()


def test_track_flag_status_uses_the_selected_language(qapp: QApplication) -> None:
    from karakara_app.i18n import set_language

    project, _line = _project()
    window = MainWindow(project)
    lyric = next(view for view in window.timeline.tracks if view.kind == "lyric")
    try:
        window.set_ui_language("en")
        window.timeline._toggle_track_flag(lyric, "mute")
        assert window.statusBar().currentMessage() == "Hide lyric track"

        window.set_ui_language("zh")
        window.timeline._toggle_track_flag(lyric, "mute")
        assert window.statusBar().currentMessage() == "显示歌词轨"
    finally:
        set_language("en")
        window.history.mark_saved()
        window.close()


def test_language_switch_retranslates_the_window(qapp: QApplication) -> None:
    from karakara_app.i18n import set_language

    project, _line = _project()
    window = MainWindow(project)
    try:
        window.set_ui_language("zh")
        assert window.file_menu.title() == "文件(&F)"
        assert window.action_open_audio.text() == "导入音频..."
        assert window.language_menu.actions()[1].isChecked()
        window.set_ui_language("en")
        assert window.file_menu.title() == "&File"
        assert window.action_open_audio.text() == "Import Audio..."
    finally:
        set_language("en")
        window.history.mark_saved()
        window.close()


def test_double_click_block_edits_line_text(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, line = _project()
    window = MainWindow(project)
    window.resize(1_200, 700)
    window.show()
    window.timeline.fit_to_project()
    qapp.processEvents()
    monkeypatch.setattr(
        QInputDialog, "getText", lambda *_args, **_kwargs: ("changed", True)
    )
    lyric = next(view for view in window.timeline.tracks if view.kind == "lyric")
    x = int(window.timeline.ms_to_x((line.start_ms + line.end_ms) / 2))
    y = int(lyric.y + lyric.height / 2)

    QTest.mouseDClick(
        window.timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x, y),
    )
    qapp.processEvents()

    assert project.lyric_tracks[0].lines[0].text == "changed"
    window.history.mark_saved()
    window.close()


def test_paste_lyrics_creates_a_draft(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project.empty("paste")
    window = MainWindow(project)
    monkeypatch.setattr(
        QInputDialog,
        "getMultiLineText",
        lambda *_args, **_kwargs: ("first\nsecond", True),
    )

    window.paste_lyrics()

    track = project.lyric_tracks[0]
    assert track.lines == []
    assert track.draft is not None
    assert [line.text for line in track.draft.lines] == ["first", "second"]
    assert window._draft_dirty
    window._draft_dirty = False
    window.close()


def test_manual_line_add_split_merge_edit_delete(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project.empty("manual")
    window = MainWindow(project)
    monkeypatch.setattr(
        QInputDialog, "getText", lambda *_args, **_kwargs: ("alpha", True)
    )

    window.add_line()
    line = project.lyric_tracks[0].lines[0]
    window.timeline.set_playhead(500)
    window.split_selected_line()
    assert [entry.text for entry in project.lyric_tracks[0].lines] == ["al", "pha"]

    window.timeline.select_line(project.lyric_tracks[0].lines[0].id)
    window.merge_selected_line()
    assert [entry.text for entry in project.lyric_tracks[0].lines] == ["al pha"]

    window.timeline.select_line(line.id)
    window.edit_selected_line_text()
    assert project.lyric_tracks[0].lines[0].text == "alpha"

    window.delete_selected_line()
    assert project.lyric_tracks[0].lines == []
    assert window.history.can_undo
    window.history.mark_saved()
    window.close()


def test_playback_uses_effective_audio_enabled(qapp: QApplication) -> None:
    project = Project.empty("group-playback")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    vocals = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    instrumental = AudioTrack(
        id=new_id("audio"),
        name="instrumental",
        path="instrumental.wav",
        parent_id=group.id,
        stem_type="other",
    )
    project.audio_tracks = [group, vocals, instrumental]
    window = MainWindow(project)
    for child in (vocals, instrumental):
        window.audios[child.id] = AudioData(
            path=Path(child.path),
            samples=np.zeros((4_800, 2), dtype=np.float32),
            sample_rate=48_000,
            peaks=np.zeros(10, dtype=np.float32),
            duration_ms=100.0,
        )

    window._sync_audio_mix()
    assert [track.track_id for track in window.player.tracks] == [
        vocals.id,
        instrumental.id,
    ]

    group.enabled = False
    window._sync_audio_mix()
    assert window.player.tracks == []
    group.enabled = True
    instrumental.enabled = False
    window._sync_audio_mix()
    assert [track.track_id for track in window.player.tracks] == [vocals.id]
    window.history.mark_saved()
    window.close()


def test_open_audio_adds_a_root_instead_of_overwriting_a_stem(
    qapp: QApplication, tmp_path: Path
) -> None:
    project = Project.empty("open-audio")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    window = MainWindow(project)
    new_audio = tmp_path / "new.wav"
    sf.write(str(new_audio), np.zeros(1_000, dtype=np.float32), 48_000)

    window.load_audio_path(new_audio)

    assert child.path == "vocals.wav"
    assert project.audio_tracks[-1].path == str(new_audio.resolve())
    assert project.audio_tracks[-1].parent_id is None
    window.history.mark_saved()
    window.close()


def test_grouped_audio_tracks_cannot_be_moved(qapp: QApplication) -> None:
    project = Project.empty("move-group")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    window = MainWindow(project)
    window.timeline.select_track("audio", 0)

    window.move_active_track(1)

    assert [track.id for track in project.audio_tracks] == [group.id, child.id]
    assert "not available" in window.statusBar().currentMessage()
    window.history.mark_saved()
    window.close()


def test_save_copies_external_audio_into_the_project(
    qapp: QApplication, tmp_path: Path
) -> None:
    source = tmp_path / "external.wav"
    sf.write(str(source), np.zeros(1_000, dtype=np.float32), 48_000)
    project = Project.empty("assets")
    track = AudioTrack(
        id=new_id("audio"),
        name="external",
        path=str(source),
        duration_ms=20.0,
        sample_rate=48_000,
    )
    project.audio_tracks = [track]
    target = tmp_path / "project" / "project.json"
    window = MainWindow(project)

    assert window.project_io.save_to(target)

    assert track.path == f"audio/{track.id}.wav"
    assert (target.parent / track.path).is_file()
    assert Project.load(target).audio_tracks[0].path == track.path
    window.history.mark_saved()
    window.close()


def test_separator_cannot_be_started_on_a_child_track(qapp: QApplication) -> None:
    project = Project.empty("child-separator")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    window = MainWindow(project)
    window.timeline.select_track("audio", 1)

    window.open_separate_audio()

    assert window.statusBar().currentMessage() == "Cannot separate a child audio track."
    window.history.mark_saved()
    window.close()


def test_ungroup_promotes_children(qapp: QApplication) -> None:
    project = Project.empty("ungroup")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    window = MainWindow(project)
    window.timeline.select_track("audio", 0)

    window.ungroup_active_audio()

    assert project.find_audio_track(group.id) is None
    promoted = project.find_audio_track(child.id)
    assert promoted is not None
    assert promoted.parent_id is None
    window.history.mark_saved()
    window.close()


def test_unbound_lyric_alignment_chooses_and_remembers_audio(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _line = _project()
    audio = AudioTrack(id=new_id("audio"), name="audio", path="audio.wav")
    project.audio_tracks = [audio]
    lyric = project.lyric_tracks[0]
    lyric.align_audio_track_id = None
    window = MainWindow(project)
    window.preferences = Preferences(confirm_non_vocal_alignment=False)
    monkeypatch.setattr(
        QInputDialog, "getItem", lambda *_args, **_kwargs: (audio.name, True)
    )
    monkeypatch.setattr(
        "karakara_app.ui.engine_controller.AlignDialog.exec", lambda _self: 0
    )

    window.open_align_dialog()

    assert lyric.align_audio_track_id == audio.id
    window.history.mark_saved()
    window.close()


def test_save_as_keeps_assets_referenced_by_undo(
    qapp: QApplication, tmp_path: Path
) -> None:
    old_dir = tmp_path / "old"
    (old_dir / "audio").mkdir(parents=True)
    source_file = old_dir / "audio" / "source.wav"
    sf.write(str(source_file), np.zeros(100, dtype=np.float32), 48_000)
    project = Project.empty("undo-assets")
    source = AudioTrack(id=new_id("audio"), name="source", path="audio/source.wav")
    project.audio_tracks = [source]
    window = MainWindow(project)
    window.project_path = old_dir / "project.json"
    child_file = old_dir / "vocals.wav"
    sf.write(str(child_file), np.zeros(100, dtype=np.float32), 48_000)
    child = AudioTrack(
        id=new_id("audio"), name="vocals", path=str(child_file), stem_type="vocals"
    )
    assert window.history.execute(SeparateAudioCommand(source.id, [child]), project)
    target = tmp_path / "new" / "project.json"

    assert window.project_io.save_to(target)
    window.project_path = target
    window.history.undo(project)
    assert window.project_io.save_to(target)
    window.history.mark_saved()
    window.close()


def test_failed_asset_copy_keeps_track_paths(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    existing = tmp_path / "existing.wav"
    sf.write(str(existing), np.zeros(100, dtype=np.float32), 48_000)
    project = Project.empty("atomic-assets")
    first = AudioTrack(id=new_id("audio"), name="first", path=str(existing))
    second = AudioTrack(
        id=new_id("audio"), name="second", path=str(tmp_path / "missing.wav")
    )
    project.audio_tracks = [first, second]
    window = MainWindow(project)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Ok,
    )

    assert not window.project_io.save_to(tmp_path / "project" / "project.json")
    assert first.path == str(existing)
    assert second.path == str(tmp_path / "missing.wav")
    window.history.mark_saved()
    window.close()


def test_track_properties_expose_audio_binding(qapp: QApplication) -> None:
    project = Project.empty("properties")
    audio = AudioTrack(id=new_id("audio"), name="vocals", path="vocals.wav")
    project.audio_tracks = [audio]
    lyric = project.ensure_lyric_track()

    dialog = TrackPropertiesDialog("lyric", lyric, 0, audio_tracks=[audio])
    assert dialog.binding_combo is not None
    dialog.binding_combo.setCurrentIndex(1)
    values = dialog.values()

    assert values["align_audio_track_id"] == audio.id


def test_separation_rebinds_bound_lyrics(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source_path = tmp_path / "mix.wav"
    sf.write(str(source_path), np.zeros(1_000, dtype=np.float32), 48_000)
    project = Project.empty("rebind")
    source = AudioTrack(
        id=new_id("audio"), name="Song", path=str(source_path), duration_ms=20.0
    )
    lyric = project.ensure_lyric_track()
    lyric.align_audio_track_id = source.id
    project.audio_tracks = [source]
    window = MainWindow(project)
    window.project_path = tmp_path / "project.json"
    vocal_path = tmp_path / "stems" / source.id / "vocals.wav"
    vocal_path.parent.mkdir(parents=True)
    sf.write(str(vocal_path), np.zeros(1_000, dtype=np.float32), 48_000)
    window.engine._separate_source_id = source.id
    monkeypatch.setattr(
        QInputDialog, "getItem", lambda *_args, **_kwargs: ("vocals", True)
    )

    window.engine._on_separate_finished({"vocals": vocal_path})

    assert source.is_group
    assert lyric.align_audio_track_id is not None
    assert lyric.align_audio_track_id != source.id
    window.history.mark_saved()
    window.close()


def test_primary_audio_is_the_first_playable_leaf(qapp: QApplication) -> None:
    project, _line = _project()
    reference = AudioTrack(id=new_id("audio"), name="reference", duration_ms=30_000)
    mix = AudioTrack(id=new_id("audio"), name="mix", path="mix.wav", duration_ms=30_000)
    project.audio_tracks.extend([reference, mix])

    window = MainWindow(project)

    assert window._primary_audio_track() is mix
    window.history.mark_saved()
    window.close()


def test_active_track_follows_move_and_undo(qapp: QApplication) -> None:
    project, _line = _project()
    window = MainWindow(project)
    window.add_lyric_track()
    second_id = project.lyric_tracks[1].id
    assert window.timeline.active_track_id == second_id

    window.move_active_track(-1)
    assert project.lyric_tracks[0].id == second_id
    assert window.timeline.active_track == ("lyric", 0)
    assert window.timeline.active_track_id == second_id

    window.undo()
    assert project.lyric_tracks[1].id == second_id
    assert window.timeline.active_track == ("lyric", 1)
    assert window.timeline.active_track_id == second_id
    window.history.mark_saved()
    window.close()


def test_alignable_lines_skip_word_locks(qapp: QApplication) -> None:
    project, first = _project()
    word_locked = LyricLine(new_id("line"), "word-locked", 6_000, 8_000)
    word_locked.words = [
        Word(id="w", text="word-locked", start_ms=6_000, end_ms=8_000, locked=True)
    ]
    open_line = LyricLine(new_id("line"), "open", 9_000, 10_000)
    track = project.ensure_lyric_track()
    track.lines = [first, word_locked, open_line]
    first.locked = True
    window = MainWindow(project)

    assert window.engine.alignable_line_indices(track) == (2,)
    window.history.mark_saved()
    window.close()


def test_align_selected_rejects_a_word_locked_line(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, line = _project()
    line.words = [Word(id="w", text="hello", start_ms=1_000, end_ms=5_000, locked=True)]
    window = MainWindow(project)
    window.timeline.select_line(line.id)
    captured: list[tuple[int, ...] | None] = []
    monkeypatch.setattr(
        window.engine,
        "open_align_dialog",
        lambda only_lines=None: captured.append(only_lines),
    )

    window.align_selected()

    assert captured == []
    window.history.mark_saved()
    window.close()


def test_split_line_into_words(qapp: QApplication) -> None:
    project, line = _project()
    line.text = "hello world"
    window = MainWindow(project)
    window.timeline.select_line(line.id)
    window.split_selected_line_into_words()
    assert [word.text for word in line.words] == ["hello ", "world"]
    assert window.history.can_undo
    window.history.mark_saved()
    window.close()


def test_word_split_merge_and_delete(qapp: QApplication) -> None:
    project, line = _project()
    word = Word(id="w", text="hello", start_ms=1_000, end_ms=5_000)
    line.words = [word]
    window = MainWindow(project)
    window.timeline.select_word(line.id, word.id)
    window.timeline.set_playhead(3_000)

    window.split_selected_word()
    assert len(line.words) == 2
    assert "".join(item.text for item in line.words) == "hello"
    window.undo()
    assert len(line.words) == 1

    window.timeline.select_word(line.id, word.id)
    window.merge_selected_word()
    assert len(line.words) == 1
    window.delete_selected_word()
    assert line.words == []
    window.history.mark_saved()
    window.close()


class _FakePlayer:
    def __init__(self) -> None:
        self.closed = False

    @property
    def is_playing(self) -> bool:
        return False

    def close(self) -> None:
        self.closed = True

    def set_tracks(self, tracks: list[object]) -> None:
        del tracks


def test_close_cancel_keeps_player(qapp: QApplication, monkeypatch) -> None:  # noqa: ANN001
    project, line = _project()
    window = MainWindow(project)
    window.player = cast(Any, _FakePlayer())
    window.timeline.select_line(line.id)
    window.timeline.set_playhead(2_000)
    window.set_boundary("start_ms")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Cancel,
    )
    window.close()
    assert not window.player.closed
    window.history.mark_saved()
    window.close()


def test_open_audio_does_not_prompt_after_loading_lyrics(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_lrc = (
        Path(__file__).resolve().parents[2] / "samples" / "whisper_a_secret_to_me.lrc"
    )
    sample_audio = (
        Path(__file__).resolve().parents[2] / "samples" / "whisper_a_secret_to_me.mp3"
    )
    window = MainWindow(Project.empty())
    window.load_lyrics_path(sample_lrc)
    assert window._lyrics_dirty

    called = False

    def fail_question(*_args: Any, **_kwargs: Any) -> QMessageBox.StandardButton:
        nonlocal called
        called = True
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(QMessageBox, "question", fail_question)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(sample_audio), "Audio"),
    )
    window.open_audio()
    assert not called
    window.history.mark_saved()
    window.close()


def test_load_lyrics_marks_dirty(qapp: QApplication) -> None:
    sample = (
        Path(__file__).resolve().parents[2] / "samples" / "whisper_a_secret_to_me.lrc"
    )
    window = MainWindow(Project.empty())
    window.load_lyrics_path(sample)
    assert window.history.dirty
    assert len(window.project.lyric_tracks[0].lines) == 28
    window.history.mark_saved()
    window.close()


def test_multi_select_batch_operations_and_inspector_menu_state(
    qapp: QApplication,
) -> None:
    project, l1 = _project()
    l2 = LyricLine(id=new_id("line"), text="second", start_ms=6_000, end_ms=8_000)
    project.lyric_tracks[0].lines.append(l2)
    second_track = LyricTrack(id=new_id("track"), name="Lyrics 2")
    l3 = LyricLine(id=new_id("line"), text="third", start_ms=10_000, end_ms=12_000)
    second_track.lines.append(l3)
    project.lyric_tracks.append(second_track)
    window = MainWindow(project)

    window.timeline.select_lines(
        [
            (project.lyric_tracks[0].id, l1.id),
            (project.lyric_tracks[0].id, l2.id),
            (second_track.id, l3.id),
        ]
    )

    assert "3" in window.inspector.inspector_line.text()
    assert not window.inspector.btn_start.isEnabled()
    assert not window.inspector.btn_split.isEnabled()
    assert window.inspector.btn_minus.isEnabled()
    assert window.inspector.btn_lock.isEnabled()
    assert not window.action_split_line.isEnabled()
    assert not window.action_merge_line.isEnabled()
    assert not window.action_edit_line.isEnabled()
    assert window.action_delete_line.isEnabled()
    assert window.action_lock.isEnabled()

    # 批量平移 + 一次撤销恢复
    window.nudge(100.0)
    assert project.lyric_tracks[0].lines[0].start_ms == 1_100.0
    assert second_track.lines[0].start_ms == 10_100.0
    window.undo()
    assert project.lyric_tracks[0].lines[0].start_ms == 1_000.0
    assert second_track.lines[0].start_ms == 10_000.0

    # 批量锁定 + 批量解锁
    window.toggle_lock()
    assert all(line.locked for _t, line in window.timeline.selected_lines())
    assert not window.inspector.btn_minus.isEnabled()
    window.toggle_lock()
    assert not any(line.locked for _t, line in window.timeline.selected_lines())

    # 批量删除跳过锁定行 + 一次撤销全部恢复
    project.lyric_tracks[0].lines[1].locked = True
    window.delete_selected_line()
    assert len(project.lyric_tracks[0].lines) == 1
    assert project.lyric_tracks[0].lines[0].id == l2.id
    assert second_track.lines == []
    window.undo()
    assert len(project.lyric_tracks[0].lines) == 2
    assert len(second_track.lines) == 1

    window.history.mark_saved()
    window.close()
