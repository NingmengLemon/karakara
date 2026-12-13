from __future__ import annotations

from types import SimpleNamespace

import pytest
from karakara_app.main_window import MainWindow
from karakara_app.model import DraftLine, Project, TextDraft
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


def test_workspace_can_be_reopened_after_close(qapp: QApplication) -> None:
    project = Project.empty("tap-reopen")
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    workspace.close()
    qapp.processEvents()
    assert window._tap_workspace is None

    window.open_text_draft()
    assert isinstance(window._tap_workspace, TapWorkspace)
    window._draft_dirty = False
    window.close()


def test_replacing_draft_invalidates_open_workspace(qapp: QApplication) -> None:
    project = Project.empty("tap-replace")
    window = MainWindow(project)
    window.open_text_draft()
    track = project.lyric_tracks[0]
    replacement = TextDraft([DraftLine("new", "replacement")])

    assert window._replace_draft(track, replacement)
    assert window._tap_workspace is None

    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    assert workspace.draft is replacement
    window._draft_dirty = False
    window.close()


def test_draft_undo_returns_to_clean(qapp: QApplication) -> None:
    project = Project.empty("tap-undo")
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    workspace.draft.lines = [DraftLine("a", "one")]
    workspace._reload()
    window.timeline.set_playhead(100)
    workspace.tap_current()
    assert window._draft_dirty
    workspace.undo_draft()
    assert workspace.draft.lines[0].anchor_ms is None
    assert not window._draft_dirty
    window.close()


def test_whole_draft_alignment_applies_anchors(qapp: QApplication) -> None:
    project = Project.empty("tap-align")
    project.ensure_lyric_track()
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    workspace.draft.lines = [
        DraftLine("a", "first"),
        DraftLine("b", "second"),
    ]
    workspace._reload()
    from lemony_lrc_parser import BasicLyricLine, LyricLine, Lyrics, LyricToken

    result_lyrics = Lyrics()
    result_lyrics.add_line(
        LyricLine(
            start=0,
            end=3_000,
            content=BasicLyricLine(
                [
                    LyricToken(content="first\n", start=1_000, end=1_000),
                    LyricToken(content="second", start=2_000, end=3_000),
                ]
            ),
        )
    )
    workspace._on_align_finished(SimpleNamespace(lyrics=result_lyrics))

    assert [line.anchor_ms for line in workspace.draft.lines] == [1_000.0, 2_000.0]
    assert window._draft_dirty
    workspace.history.undo(project)
    assert [line.anchor_ms for line in workspace.draft.lines] == [None, None]
    window._draft_dirty = False
    window.close()


def test_partial_alignment_does_not_use_tail_gap_as_anchor(
    qapp: QApplication,
) -> None:
    project = Project.empty("tap-partial")
    project.ensure_lyric_track()
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    workspace.draft.lines = [
        DraftLine("a", "first"),
        DraftLine("b", "second"),
    ]
    workspace._reload()
    from lemony_lrc_parser import BasicLyricLine, LyricLine, Lyrics, LyricToken

    lyrics = Lyrics()
    lyrics.add_line(
        LyricLine(
            start=0,
            end=3_000,
            content=BasicLyricLine(
                [
                    LyricToken(content="first", start=1_000, end=1_400),
                    LyricToken(content="\nsecond", start=1_400, end=None),
                ]
            ),
        )
    )
    with pytest.raises(ValueError, match=r"start time|每一行"):
        workspace._anchors_from_result(SimpleNamespace(lyrics=lyrics))
    window._draft_dirty = False
    window.close()
