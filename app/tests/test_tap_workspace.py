from __future__ import annotations

from types import SimpleNamespace

import pytest
from karakara_app.model import AudioTrack, DraftLine, Project, TextDraft, new_id
from karakara_app.ui.main_window import MainWindow
from karakara_app.ui.tap_workspace import TapWorkspace
from karakara_app.workers.draft_gap import DraftGapAligned, DraftGapSpec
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
    assert window.timeline.draft_preview_lines == [
        (100.0, 500.0, "one"),
        (500.0, 1000.0, "two"),
    ]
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


def test_gap_specs_split_opening_middle_and_ending(qapp: QApplication) -> None:
    project = Project.empty("tap-gaps")
    audio = AudioTrack(
        id=new_id("audio"), name="song", path="song.wav", duration_ms=10_000
    )
    project.audio_tracks = [audio]
    track = project.ensure_lyric_track()
    track.align_audio_track_id = audio.id
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    workspace.draft.lines = [
        DraftLine("a", "opening"),
        DraftLine("b", "anchor1", 3_000),
        DraftLine("c", "middle"),
        DraftLine("d", "ending"),
    ]
    workspace.draft.lines[1].anchor_ms = 3_000.0
    workspace._reload()

    specs = workspace._gap_specs()
    assert [(spec.target_ids, spec.left_ms, spec.right_ms) for spec in specs] == [
        (("a",), 0.0, 3_000.0),
        (("c", "d"), 3_000.0, 10_000.0),
    ]
    window._draft_dirty = False
    window.close()


def test_gap_alignment_applies_only_target_lines(qapp: QApplication) -> None:
    project = Project.empty("tap-gap-result")
    audio = AudioTrack(
        id=new_id("audio"), name="song", path="song.wav", duration_ms=10_000
    )
    project.audio_tracks = [audio]
    track = project.ensure_lyric_track()
    track.align_audio_track_id = audio.id
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    lines = [
        DraftLine("a", "opening"),
        DraftLine("b", "anchor", 3_000),
        DraftLine("c", "middle"),
        DraftLine("d", "ending"),
    ]
    lines[1].anchor_ms = 3_000.0
    workspace.draft.lines = lines
    workspace._reload()
    from lemony_lrc_parser import BasicLyricLine, LyricLine, Lyrics, LyricToken

    def lyrics(texts: list[tuple[str, int]]) -> Lyrics:
        content = BasicLyricLine(
            [
                LyricToken(
                    content=text + ("\n" if index + 1 < len(texts) else ""),
                    start=start,
                    end=None,
                )
                for index, (text, start) in enumerate(texts)
            ]
        )
        result = Lyrics()
        result.add_line(LyricLine(start=0, end=10_000, content=content))
        return result

    opening = DraftGapSpec((lines[0],), ("a",), 0.0, 3_000.0, clamp_first=True)
    ending = DraftGapSpec(tuple(lines[1:]), ("c", "d"), 3_000.0, 10_000.0)
    workspace._on_gap_finished(
        [
            DraftGapAligned(opening, lyrics([("opening", 500)])),
            DraftGapAligned(
                ending,
                lyrics([("anchor", 3_000), ("middle", 5_000), ("ending", 7_000)]),
            ),
        ]
    )

    assert lines[0].anchor_ms == 0.0
    assert lines[1].anchor_ms == 3_000.0
    assert lines[2].anchor_ms == 5_000.0
    assert lines[3].anchor_ms == 7_000.0
    workspace.history.undo(project)
    assert [line.anchor_ms for line in lines] == [None, 3_000.0, None, None]
    window._draft_dirty = False
    window.close()


def test_rejecting_workspace_clears_ghost_preview(qapp: QApplication) -> None:
    project = Project.empty("tap-preview-close")
    window = MainWindow(project)
    window.open_text_draft()
    workspace = window._tap_workspace
    assert isinstance(workspace, TapWorkspace)
    workspace.draft.lines = [DraftLine("a", "one", 100)]
    workspace._reload()
    assert window.timeline.draft_preview_lines

    workspace.reject()
    qapp.processEvents()

    assert window.timeline.draft_preview_track_id is None
    assert window.timeline.draft_preview_lines == []
    window._draft_dirty = False
    window.close()
