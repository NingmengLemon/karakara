from __future__ import annotations

from pathlib import Path

from karakara_app.model import AudioTrack, History, LyricLine, Project, Word, new_id
from karakara_app.timeline import HEADER_W, TimelineWidget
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
    assert timeline.view_end_ms - timeline.view_start_ms >= 1_000.0
