from __future__ import annotations

from karakara_app.model import LyricLine, LyricTrack, Project, Word, new_id
from karakara_app.ui.preview import LyricsPreview
from PySide6.QtWidgets import QApplication


def test_preview_follows_playhead_and_active_track(qapp: QApplication) -> None:
    project = Project.empty("preview")
    first = LyricLine(new_id("line"), "first line", 1_000, 3_000)
    first.words = [
        Word(new_id("word"), "first ", 1_000, 2_000),
        Word(new_id("word"), "line", 2_000, 3_000),
    ]
    second = LyricLine(new_id("line"), "second line", 3_500, 5_500)
    track = project.lyric_tracks[0]
    track.lines = [first, second]
    other = LyricTrack(id=new_id("track"), name="Other")
    project.lyric_tracks.append(other)

    preview = LyricsPreview(project)
    preview.set_position(2_500)
    line, index = preview._nearest_line()
    assert line is first
    assert index == 0

    preview.set_position(3_200)
    previous, current, following, _next_index, gap = preview._context()
    assert previous is first
    assert current is None
    assert following is second
    assert gap == 500.0

    preview.set_position(4_000)
    line, index = preview._nearest_line()
    assert line is second
    assert index == 1

    preview.set_active_track(("lyric", 1))
    line, index = preview._nearest_line()
    assert line is None
    assert index == -1

    preview.resize(800, 180)
    image = preview.grab()
    assert image.width() == 800
