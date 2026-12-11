from __future__ import annotations

from karakara_app.main_window import MainWindow, apply_dark_theme
from karakara_app.model import LyricLine, Project, new_id
from PySide6.QtWidgets import QApplication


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
