from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest
from karakara_app.lrc import validate_project
from karakara_app.model import (
    AddAudioTrackCommand,
    AddLyricTrackCommand,
    AudioTrack,
    History,
    LyricLine,
    LyricTrack,
    MoveTrackCommand,
    Project,
    RemoveAudioTrackCommand,
    RemoveLyricTrackCommand,
    ReplaceWordsCommand,
    SetLineBoundaryCommand,
    SetLockedCommand,
    SetTrackFlagCommand,
    SetTrackHeightCommand,
    SetTrackPropertiesCommand,
    SetWordBoundaryCommand,
    ShiftLineCommand,
    ShiftWordCommand,
    Word,
    merge_words,
    new_id,
    split_line_into_words,
    split_word,
)


def _project() -> tuple[Project, LyricLine]:
    project = Project.empty("test")
    project.audio_tracks.append(
        AudioTrack(id=new_id("audio"), name="audio", duration_ms=60_000)
    )
    line = LyricLine(id=new_id("line"), text="hello", start_ms=1_000, end_ms=5_000)
    project.ensure_lyric_track().lines.append(line)
    return project, line


def test_line_boundary_edits_keep_lines_sorted() -> None:
    project, first = _project()
    track = project.lyric_tracks[0]
    second = LyricLine(id=new_id("line"), text="early", start_ms=500, end_ms=3_000)
    track.lines.append(second)
    history = History()

    command = SetLineBoundaryCommand(second.id, "start_ms", 500, 2_500)
    assert history.execute(command, project)

    assert [line.start_ms for line in track.lines] == [1_000, 2_500]
    history.undo(project)
    assert [line.start_ms for line in track.lines] == [500, 1_000]
    assert first in track.lines


def test_project_load_sorts_lines() -> None:
    project, first = _project()
    second = LyricLine(id=new_id("line"), text="early", start_ms=500, end_ms=900)
    project.lyric_tracks[0].lines = [first, second]

    loaded = Project.from_dict(project.to_dict())

    assert [line.start_ms for line in loaded.lyric_tracks[0].lines] == [500, 1_000]


def test_validate_project_rejects_unsorted_lines() -> None:
    project, first = _project()
    second = LyricLine(id=new_id("line"), text="early", start_ms=500, end_ms=900)
    project.lyric_tracks[0].lines = [first, second]

    with pytest.raises(ValueError, match="必须按起点排序"):
        validate_project(project)


def test_track_add_and_remove_commands_roundtrip() -> None:
    project, _line = _project()
    lyric = LyricTrack(id=new_id("lyric"), name="extra")
    add_lyric = AddLyricTrackCommand(lyric, 1)
    add_lyric.apply(project)
    assert project.lyric_tracks[1] is lyric
    add_lyric.undo(project)
    assert lyric not in project.lyric_tracks
    add_lyric.apply(project)
    remove_lyric = RemoveLyricTrackCommand(lyric, 1)
    remove_lyric.apply(project)
    assert lyric not in project.lyric_tracks
    remove_lyric.undo(project)
    assert project.lyric_tracks[1] is lyric

    audio = AudioTrack(id=new_id("audio"), name="extra", duration_ms=30_000)
    add_audio = AddAudioTrackCommand(audio, 1)
    add_audio.apply(project)
    assert project.audio_tracks[1] is audio
    add_audio.undo(project)
    assert audio not in project.audio_tracks
    add_audio.apply(project)
    remove_audio = RemoveAudioTrackCommand(audio, 1)
    remove_audio.apply(project)
    assert audio not in project.audio_tracks
    remove_audio.undo(project)
    assert project.audio_tracks[1] is audio


def test_project_save_load_roundtrip(tmp_path: Path) -> None:
    project, line = _project()
    target = project.save(tmp_path / "project.json")
    assert target.exists()
    loaded = Project.load(target)
    assert loaded.title == "test"
    assert loaded.audio_tracks[0].duration_ms == 60_000
    assert loaded.lyric_tracks[0].lines[0].start_ms == line.start_ms
    assert loaded.lyric_tracks[0].lines[0].text == "hello"


def test_project_save_failure_keeps_the_original_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _line = _project()
    target = project.save(tmp_path / "project.json")
    original = target.read_bytes()
    project.title = "changed"

    def fail_replace(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("karakara_app.model.os.replace", fail_replace)

    with pytest.raises(OSError, match="disk full"):
        project.save(target)

    assert target.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


def test_project_load_rejects_corrupt_json(tmp_path: Path) -> None:
    target = tmp_path / "project.json"
    target.write_text("{", encoding="utf-8")

    with pytest.raises(ValueError):
        Project.load(target)


def test_project_from_dict_rejects_non_project_json() -> None:
    with pytest.raises(ValueError, match="schema_version"):
        Project.from_dict({})

    payload = _project()[0].to_dict()
    payload["schema_version"] = 2
    with pytest.raises(ValueError, match="不受支持"):
        Project.from_dict(payload)

    payload = _project()[0].to_dict()
    del payload["title"]
    with pytest.raises(ValueError, match="title"):
        Project.from_dict(payload)


def test_history_undo_redo() -> None:
    project, line = _project()
    history = History()
    command = SetLineBoundaryCommand(line.id, "start_ms", 1_000, 2_000)
    assert history.execute(command, project)
    assert line.start_ms == 2_000
    assert history.undo(project) == command.label
    assert line.start_ms == 1_000
    assert history.redo(project) == command.label
    assert line.start_ms == 2_000


def test_history_noop_is_ignored() -> None:
    project, line = _project()
    history = History()
    assert not history.execute(
        SetLineBoundaryCommand(line.id, "start_ms", line.start_ms, line.start_ms),
        project,
    )
    assert not history.dirty


def test_undo_back_to_saved_state_clears_dirty() -> None:
    project, line = _project()
    history = History()
    first = SetLineBoundaryCommand(line.id, "start_ms", 1_000, 1_100)
    second = SetLineBoundaryCommand(line.id, "start_ms", 1_100, 1_200)
    assert history.execute(first, project)
    history.mark_saved()
    assert not history.dirty
    assert history.execute(second, project)
    assert history.dirty

    history.undo(project)

    assert not history.dirty
    history.redo(project)
    assert history.dirty


def test_line_end_edit_marks_end_explicit() -> None:
    project, line = _project()
    line.end_explicit = False
    history = History()
    command = SetLineBoundaryCommand(
        line.id, "end_ms", line.end_ms, 5_500, old_end_explicit=False
    )
    assert history.execute(command, project)
    assert line.end_explicit
    history.undo(project)
    assert not line.end_explicit
    assert line.end_ms == 5_000


def test_track_flags_and_height_are_undoable() -> None:
    project, _line = _project()
    track = project.ensure_lyric_track()
    track.height = 180.0
    history = History()

    mute = SetTrackFlagCommand("lyric", track.id, "mute", False, True)
    assert history.execute(mute, project)
    assert track.mute
    history.undo(project)
    assert not track.mute

    resize = SetTrackHeightCommand("lyric", track.id, 180.0, 240.0)
    assert history.execute(resize, project)
    assert track.height == 240.0
    history.undo(project)
    assert track.height == 180.0


def test_track_properties_are_undoable() -> None:
    project, _line = _project()
    track = project.ensure_lyric_track()
    track.name = "Lead"
    track.singer = "A"
    track.language = "auto"
    history = History()
    command = SetTrackPropertiesCommand(
        "lyric",
        track.id,
        {"name": "Lead", "singer": "A", "language": "auto"},
        {"name": "Harmony", "singer": "B", "language": "ja"},
    )
    assert history.execute(command, project)
    assert (track.name, track.singer, track.language) == ("Harmony", "B", "ja")
    history.undo(project)
    assert (track.name, track.singer, track.language) == ("Lead", "A", "auto")


def test_track_controls_roundtrip() -> None:
    project, _line = _project()
    track = project.ensure_lyric_track()
    track.mute = True
    track.solo = True
    track.height = 210.0
    track.color = "#ff8800"
    restored = Project.from_dict(project.to_dict())
    restored_track = restored.lyric_tracks[0]
    assert restored_track.mute
    assert restored_track.solo
    assert restored_track.height == 210.0
    assert restored_track.color == "#ff8800"


def test_move_and_remove_tracks_are_undoable() -> None:
    project, _line = _project()
    audio = project.audio_tracks[0]
    history = History()
    second = LyricTrack(id=new_id("track"), name="Second")
    project.lyric_tracks.append(second)

    move = MoveTrackCommand("lyric", 0, 1)
    assert history.execute(move, project)
    assert project.lyric_tracks[0] is second
    history.undo(project)
    assert project.lyric_tracks[0] is not second

    remove = RemoveAudioTrackCommand(audio, 0)
    assert history.execute(remove, project)
    assert not project.audio_tracks
    history.undo(project)
    assert project.audio_tracks[0] is audio


def test_split_line_into_words() -> None:
    line = LyricLine(id="line", text="hello world", start_ms=1_000, end_ms=5_000)
    words = split_line_into_words(line)
    assert [word.text for word in words] == ["hello ", "world"]
    assert "".join(word.text for word in words) == line.text
    assert words[0].start_ms == 1_000
    assert words[-1].end_ms == 5_000
    assert all(left.end_ms == right.start_ms for left, right in pairwise(words))

    cjk = LyricLine(id="cjk", text="你好世界", start_ms=0, end_ms=4_000)
    assert [word.text for word in split_line_into_words(cjk)] == [
        "你",
        "好",
        "世",
        "界",
    ]

    mixed = LyricLine(id="mixed", text="你好 world", start_ms=0, end_ms=4_000)
    assert [word.text for word in split_line_into_words(mixed)] == [
        "你",
        "好 ",
        "world",
    ]


def test_split_and_merge_words() -> None:
    word = Word(id="w", text="hello", start_ms=1_000, end_ms=5_000)
    parts = split_word(word, 3_000)
    assert parts is not None
    first, second = parts
    assert first.id == word.id
    assert first.text + second.text == "hello"
    assert (first.start_ms, first.end_ms) == (1_000, 3_000)
    assert (second.start_ms, second.end_ms) == (3_000, 5_000)
    assert first.text and second.text

    merged = merge_words(first, second)
    assert merged.id == first.id
    assert merged.text == "hello"
    assert (merged.start_ms, merged.end_ms) == (1_000, 5_000)


def test_replace_words_command_undo() -> None:
    project, line = _project()
    old = [Word("a", "he", 1_000, 2_000), Word("b", "llo", 2_000, 5_000)]
    new = [Word("a", "hello", 1_000, 5_000)]
    line.words = old
    history = History()
    command = ReplaceWordsCommand(line.id, list(line.words), new)
    assert history.execute(command, project)
    assert [word.text for word in line.words] == ["hello"]
    history.undo(project)
    assert [word.text for word in line.words] == ["he", "llo"]


def test_line_boundary_commands_keep_words_inside_the_line() -> None:
    project, line = _project()
    word = Word("w", "hello", 1_000, 4_000)
    line.words = [word]
    history = History()

    start = SetLineBoundaryCommand(line.id, "start_ms", 1_000, 3_000)
    assert history.execute(start, project)
    assert line.start_ms == 1_000

    end = SetLineBoundaryCommand(line.id, "end_ms", 5_000, 2_000)
    assert history.execute(end, project)
    assert line.end_ms == 4_000
    history.undo(project)
    assert line.end_ms == 5_000


def test_nudging_a_line_moves_its_words_and_undoes_them() -> None:
    project, line = _project()
    word = Word("w", "hello", 1_000, 2_000)
    line.words = [word]
    history = History()

    shift = ShiftLineCommand(line.id, 1_000, 5_000, 1_010, 5_010)
    assert history.execute(shift, project)
    assert (line.start_ms, line.end_ms) == (1_010, 5_010)
    assert (word.start_ms, word.end_ms) == (1_010, 2_010)

    history.undo(project)
    assert (line.start_ms, line.end_ms) == (1_000, 5_000)
    assert (word.start_ms, word.end_ms) == (1_000, 2_000)


def test_nudge_negative_clamps_line_and_words_together() -> None:
    project, line = _project()
    line.start_ms = 5
    line.words = [Word("w", "hello", 5, 1_000)]
    history = History()

    shift = ShiftLineCommand(line.id, 5, 1_000, 0, 990)
    assert history.execute(shift, project)

    assert line.start_ms == 0
    assert line.end_ms >= line.words[0].end_ms
    validate_project(project)


def test_word_boundary_commands_clamp_to_the_line() -> None:
    project, line = _project()
    word = Word("w", "hello", 1_000, 2_000)
    line.words = [word]
    history = History()

    start = SetWordBoundaryCommand(line.id, word.id, "start_ms", 1_000, 500)
    assert history.execute(start, project)
    assert word.start_ms == 1_000

    end = SetWordBoundaryCommand(line.id, word.id, "end_ms", 2_000, 9_000)
    assert history.execute(end, project)
    assert word.end_ms == 5_000

    shift = ShiftWordCommand(line.id, word.id, 1_000, 5_000, 8_000, 12_000)
    assert history.execute(shift, project)
    assert (word.start_ms, word.end_ms) == (4_999, 5_000)


def test_shift_and_lock_commands() -> None:
    project, line = _project()
    history = History()
    shift = ShiftLineCommand(line.id, 1_000, 5_000, 2_000, 6_000)
    assert history.execute(shift, project)
    assert (line.start_ms, line.end_ms) == (2_000, 6_000)
    lock = SetLockedCommand(line.id, None, False, True)
    assert history.execute(lock, project)
    assert line.locked
    history.undo(project)
    assert not line.locked
    history.undo(project)
    assert (line.start_ms, line.end_ms) == (1_000, 5_000)
