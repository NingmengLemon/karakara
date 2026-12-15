from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from karakara_app.audio import AudioData
from karakara_app.model import AudioTrack, History, LyricLine, Project, Word, new_id
from karakara_app.preferences import Preferences
from karakara_app.ui.timeline import HEADER_W, TimelineWidget
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def _project() -> tuple[Project, LyricLine]:
    project = Project.empty("timeline")
    project.audio_tracks.append(
        AudioTrack(id=new_id("audio"), name="audio", duration_ms=60_000)
    )
    line = LyricLine(
        id=new_id("line"),
        text="hello world",
        start_ms=2_000,
        end_ms=6_000,
        words=[
            Word(new_id("word"), "hello", 2_000, 4_000),
            Word(new_id("word"), "world", 4_000, 6_000),
        ],
    )
    project.ensure_lyric_track().lines.append(line)
    return project, line


def test_time_mapping_and_fit(qapp: QApplication) -> None:
    project, _ = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.fit_to_project()
    assert timeline.ms_to_x(0.0) == HEADER_W
    assert timeline.x_to_ms(HEADER_W) == 0.0
    assert timeline.x_to_ms(timeline.width()) > 0.0
    assert timeline.tracks[0].kind == "audio"
    assert timeline.tracks[1].kind == "lyric"


def test_selection_and_paint(qapp: QApplication, tmp_path: Path) -> None:
    project, line = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_200, 600)
    timeline.show()
    qapp.processEvents()
    timeline.select_line(line.id)
    assert timeline.selected_line() is line
    timeline.set_playhead(3_000)
    image = timeline.grab()
    assert image.width() == 1_200
    assert image.height() == 600
    assert image.save(str(tmp_path / "timeline.png"))


def test_locked_word_cannot_be_dragged(qapp: QApplication) -> None:
    project, line = _project()
    word = line.words[0]
    word.locked = True
    history = History()
    timeline = TimelineWidget(project, history)
    timeline.resize(1_000, 600)
    timeline.show()
    qapp.processEvents()
    track = next(track for track in timeline.tracks if track.kind == "lyric")
    x = int(timeline.ms_to_x(word.start_ms))
    y = int(track.y + track.height / 2)
    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x, y),
    )
    QTest.mouseMove(timeline, QPoint(x + 80, y))
    QTest.mouseRelease(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x + 80, y),
    )
    qapp.processEvents()
    assert word.start_ms == 2_000
    assert not history.can_undo


def test_zoom_bounds(qapp: QApplication) -> None:
    project, _ = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.fit_to_project()
    before = timeline.view_end_ms - timeline.view_start_ms
    timeline.zoom_at(500, 0.5)
    assert timeline.view_end_ms - timeline.view_start_ms < before
    for _ in range(20):
        timeline.zoom_at(500, 1.5)
    assert timeline.view_end_ms - timeline.view_start_ms >= 100.0


def test_dragging_a_line_start_onto_another_is_rejected(
    qapp: QApplication,
) -> None:
    project = Project.empty("duplicate")
    track = project.ensure_lyric_track()
    first = LyricLine(id=new_id("line"), text="first", start_ms=2_000, end_ms=4_000)
    second = LyricLine(id=new_id("line"), text="second", start_ms=8_000, end_ms=9_000)
    track.lines.extend([first, second])
    history = History()
    timeline = TimelineWidget(project, history)
    timeline.resize(1_000, 600)
    timeline.show()
    timeline.fit_to_project()
    qapp.processEvents()
    lyric = next(view for view in timeline.tracks if view.kind == "lyric")
    y = int(lyric.y + lyric.height / 2)
    start = QPoint(int(timeline.ms_to_x(second.start_ms)), y)

    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        start,
    )
    QTest.mouseMove(timeline, QPoint(int(timeline.ms_to_x(first.start_ms)), y))
    QTest.mouseRelease(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(int(timeline.ms_to_x(first.start_ms)), y),
    )
    qapp.processEvents()

    assert second.start_ms == 8_000
    assert not history.can_undo


def test_last_line_end_can_be_extended(qapp: QApplication) -> None:
    project = Project.empty("tail")
    line = LyricLine(id=new_id("line"), text="last", start_ms=1_000, end_ms=2_000)
    project.ensure_lyric_track().lines.append(line)
    history = History()
    timeline = TimelineWidget(project, history)
    timeline.resize(1_000, 600)
    timeline.show()
    timeline.fit_to_project()
    qapp.processEvents()
    assert timeline.view_end_ms == 2_000 + Preferences().view_tail_ms
    track = next(track for track in timeline.tracks if track.kind == "lyric")
    x = int(timeline.ms_to_x(line.end_ms))
    y = int(track.y + track.height / 2)

    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x, y),
    )
    QTest.mouseMove(timeline, QPoint(x + 100, y))
    QTest.mouseRelease(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x + 100, y),
    )
    qapp.processEvents()

    assert line.end_ms > 2_000
    assert history.can_undo


def test_single_track_solo_does_not_start_dirty(qapp: QApplication) -> None:
    project = Project.empty("single")
    only = AudioTrack(id=new_id("audio"), name="only", path="only.wav")
    project.audio_tracks = [only]
    history = History()
    timeline = TimelineWidget(project, history)
    view = next(track for track in timeline.tracks if track.kind == "audio")

    assert timeline._track_flags(view) == (True, False)
    timeline._solo_audio_track(view)

    assert timeline._track_flags(view) == (True, True)
    assert not history.can_undo


def test_group_waveform_and_audio_flags(qapp: QApplication) -> None:
    project = Project.empty("group")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    vocals = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
        color="#cc3344",
    )
    instrumental = AudioTrack(
        id=new_id("audio"),
        name="instrumental",
        path="instrumental.wav",
        parent_id=group.id,
        stem_type="other",
        color="#aa7744",
    )
    project.audio_tracks = [group, vocals, instrumental]
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    samples = np.zeros((48_000, 2), dtype=np.float32)
    for child in (vocals, instrumental):
        timeline.audios[child.id] = AudioData(
            path=Path(child.path),
            samples=samples,
            sample_rate=48_000,
            peaks=np.zeros(100, dtype=np.float32),
            duration_ms=1_000.0,
        )
    timeline.show()
    timeline.fit_to_project()
    qapp.processEvents()

    group_view = next(view for view in timeline.tracks if view.data is group)
    timeline._toggle_audio_enabled(group_view)
    assert not group.enabled
    assert timeline.history.can_undo
    timeline.history.undo(project)
    assert group.enabled

    image = timeline.grab()
    assert image.width() == timeline.width()


def test_track_height_and_mute_controls(qapp: QApplication) -> None:
    project, _line = _project()
    lyric_track = project.ensure_lyric_track()
    lyric_track.height = 220.0
    history = History()
    timeline = TimelineWidget(project, history)
    timeline.resize(1_000, 600)
    view = next(track for track in timeline.tracks if track.kind == "lyric")
    assert view.height == 220.0

    timeline._toggle_track_flag(view, "mute")
    assert lyric_track.mute
    history.undo(project)
    assert not lyric_track.mute

    timeline.select_track("lyric", 0)
    assert timeline.active_track == ("lyric", 0)


def test_playhead_can_be_dragged(qapp: QApplication) -> None:
    project, _line = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.show()
    qapp.processEvents()
    timeline.set_playhead(3_000)
    seeked: list[float] = []
    timeline.seek_requested.connect(seeked.append)
    start = QPoint(int(timeline.ms_to_x(3_000)), 10)
    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        start,
    )
    QTest.mouseMove(timeline, QPoint(start.x() + 80, start.y()))
    QTest.mouseRelease(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(start.x() + 80, start.y()),
    )
    assert seeked
    assert seeked[-1] > 3_000


def test_playhead_does_not_drag_from_track_body(qapp: QApplication) -> None:
    project, _line = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.show()
    timeline.fit_to_project()
    timeline.set_playhead(3_000)
    qapp.processEvents()
    lyric = next(view for view in timeline.tracks if view.kind == "lyric")
    x = int(timeline.ms_to_x(3_000))
    y = int(lyric.y + lyric.height / 2)

    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x, y),
    )
    QTest.mouseMove(timeline, QPoint(x + 80, y))

    assert not timeline._playhead_drag
    QTest.mouseRelease(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x + 80, y),
    )


def _wheel_event(
    modifiers: Qt.KeyboardModifier,
    angle: QPoint | None = None,
) -> QWheelEvent:
    position = QPointF(500, 300)
    return QWheelEvent(
        position,
        position,
        QPoint(0, 0),
        angle or QPoint(0, 120),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_auto_page_keeps_the_playhead_left_of_center(qapp: QApplication) -> None:
    project, _ = _project()
    timeline = TimelineWidget(project, History())
    timeline.view_start_ms = 0
    timeline.view_end_ms = 10_000

    timeline.set_playhead(11_000, ensure_visible=True)

    assert timeline.playhead_ms == pytest.approx(11_000)
    assert timeline.view_start_ms == pytest.approx(7_500)
    assert timeline.view_end_ms == pytest.approx(17_500)


def test_block_edge_wins_over_playhead_hit(qapp: QApplication) -> None:
    project, line = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.show()
    timeline.fit_to_project()
    timeline.set_playhead(line.start_ms)
    qapp.processEvents()
    lyric = next(view for view in timeline.tracks if view.kind == "lyric")
    x = int(timeline.ms_to_x(line.start_ms))
    y = int(lyric.y + lyric.height / 2)

    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x, y),
    )

    assert timeline._drag is not None
    assert not timeline._playhead_drag


def test_dragging_a_block_body_shifts_the_line(qapp: QApplication) -> None:
    project, line = _project()
    history = History()
    timeline = TimelineWidget(project, history)
    timeline.resize(1_000, 600)
    timeline.show()
    timeline.fit_to_project()
    qapp.processEvents()
    lyric = next(view for view in timeline.tracks if view.kind == "lyric")
    x = int(timeline.ms_to_x((line.start_ms + line.end_ms) / 2))
    y = int(lyric.y + lyric.height / 2)
    old_start = line.start_ms

    QTest.mousePress(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x, y),
    )
    QTest.mouseMove(timeline, QPoint(x + 60, y))
    QTest.mouseRelease(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(x + 60, y),
    )
    qapp.processEvents()

    assert line.start_ms > old_start
    assert history.can_undo
    history.undo(project)
    assert project.lyric_tracks[0].lines[0].start_ms == old_start


def test_ctrl_and_alt_wheel_zoom_use_different_anchors(
    qapp: QApplication,
) -> None:
    project, _ = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.set_playhead(10_000)
    timeline.view_start_ms = 5_000
    timeline.view_end_ms = 25_000
    cursor = 500

    anchor_before = timeline.x_to_ms(cursor)
    timeline.wheelEvent(_wheel_event(Qt.KeyboardModifier.ControlModifier))
    assert timeline.x_to_ms(cursor) == pytest.approx(anchor_before)

    timeline.set_playhead(10_000)
    timeline.view_start_ms = 5_000
    timeline.view_end_ms = 25_000
    # Windows 下 Alt+滚轮会被 QPA 改成横向 angleDelta。
    timeline.wheelEvent(_wheel_event(Qt.KeyboardModifier.AltModifier, QPoint(120, 0)))
    assert timeline.x_to_ms(timeline.ms_to_x(10_000)) == pytest.approx(10_000)


def test_wheel_pans_and_ctrl_wheel_zooms(qapp: QApplication) -> None:
    project, _ = _project()
    timeline = TimelineWidget(project, History())
    timeline.resize(1_000, 600)
    timeline.view_start_ms = 10_000
    timeline.view_end_ms = 30_000
    timeline.wheelEvent(_wheel_event(Qt.KeyboardModifier.NoModifier))
    assert timeline.view_start_ms < 10_000
    assert timeline.view_end_ms - timeline.view_start_ms == 20_000

    timeline.view_start_ms = 10_000
    timeline.view_end_ms = 30_000
    timeline.wheelEvent(_wheel_event(Qt.KeyboardModifier.ControlModifier))
    assert timeline.view_end_ms - timeline.view_start_ms < 20_000
