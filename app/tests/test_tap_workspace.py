from __future__ import annotations

import pytest
from karakara_app.main_window import MainWindow
from karakara_app.model import Project
from karakara_app.tap_workspace import TapWorkspace
from PySide6.QtWidgets import QApplication, QInputDialog


def test_tap_workspace_tap_and_fill(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project.empty("tap")
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    monkeypatch.setattr(
        QInputDialog, "getMultiLineText", lambda *_args, **_kwargs: ("one\ntwo", True)
    )
    workspace.paste_text()
    assert [line.text for line in workspace.draft.lines] == ["one", "two"]

    window.timeline.set_playhead(100)
    workspace.tap_current()
    window.timeline.set_playhead(500)
    workspace.tap_current()

    assert [line.anchor_ms for line in workspace.draft.lines] == [100, 500]
    workspace.fill_track()

    track = project.lyric_tracks[0]
    assert [line.text for line in track.lines] == ["one", "two"]
    assert [line.start_ms for line in track.lines] == [100, 500]
    assert workspace.draft.detached
    window.history.mark_saved()
    window._draft_dirty = False
    window.close()
