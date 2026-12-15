from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest
from karakara_app.lrc import validate_project
from karakara_app.model import (
    AddAudioTrackCommand,
    AddLyricTrackCommand,
    AudioTrack,
    DraftLine,
    FillNewLyricTrackCommand,
    History,
    LyricLine,
    LyricTrack,
    MoveTrackCommand,
    Project,
    RemoveAudioTrackCommand,
    RemoveLyricTrackCommand,
    ReplaceLinesCommand,
    ReplaceWordsCommand,
    SeparateAudioCommand,
    SetAudioEnabledCommand,
    SetLineBoundaryCommand,
    SetLockedCommand,
    SetLyricAudioBindingCommand,
    SetTrackFlagCommand,
    SetTrackHeightCommand,
    SetTrackPropertiesCommand,
    SetWordBoundaryCommand,
    ShiftLineCommand,
    ShiftWordCommand,
    SoloAudioCommand,
    TextDraft,
    UngroupAudioCommand,
    Word,
    draft_to_lyric_lines,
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


def test_group_and_ungroup_are_undoable() -> None:
    project = Project.empty("tree")
    source = AudioTrack(
        id=new_id("audio"),
        name="Song",
        path="song.flac",
        duration_ms=60_000,
        sample_rate=48_000,
    )
    project.audio_tracks.append(source)
    children = [
        AudioTrack(
            id=new_id("audio"),
            name="vocals",
            path="vocals.wav",
            duration_ms=60_000,
            sample_rate=48_000,
            stem_type="vocals",
        ),
        AudioTrack(
            id=new_id("audio"),
            name="instrumental",
            path="instrumental.wav",
            duration_ms=60_000,
            sample_rate=48_000,
            stem_type="other",
        ),
    ]
    history = History()
    separate = SeparateAudioCommand(source.id, children)

    assert history.execute(separate, project)
    assert source.is_group
    assert source.path == ""
    assert [child.parent_id for child in children] == [source.id, source.id]
    assert project.audio_effective_enabled(children[0])

    ungroup = UngroupAudioCommand(source.id)
    assert history.execute(ungroup, project)
    assert project.find_audio_track(source.id) is None
    assert all(child.parent_id is None for child in children)
    history.undo(project)
    assert project.find_audio_track(source.id) is not None
    assert all(child.parent_id == source.id for child in children)

    history.undo(project)
    restored = project.find_audio_track(source.id)
    assert restored is not None
    assert restored.is_group is False
    assert restored.path == "song.flac"
    assert not children[0].parent_id


def test_removing_a_group_removes_its_subtree() -> None:
    project = Project.empty("remove-tree")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    vocals = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    other = AudioTrack(
        id=new_id("audio"),
        name="other",
        path="other.wav",
        parent_id=group.id,
        stem_type="other",
    )
    project.audio_tracks = [group, vocals, other]
    history = History()
    command = RemoveAudioTrackCommand(group, 0)

    assert history.execute(command, project)
    assert project.audio_tracks == []
    history.undo(project)
    assert [track.id for track in project.audio_tracks] == [
        group.id,
        vocals.id,
        other.id,
    ]


def test_leaf_solo_keeps_its_ancestors_enabled() -> None:
    project = Project.empty("leaf-solo")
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
    instrumental.enabled = False

    command = SoloAudioCommand.build(project, vocals)
    command.apply(project)

    assert project.audio_effective_enabled(vocals)
    assert group.enabled
    assert not instrumental.enabled


def test_solo_of_a_single_track_is_a_noop() -> None:
    project = Project.empty("single-solo")
    only = AudioTrack(id=new_id("audio"), name="audio")
    project.audio_tracks = [only]

    command = SoloAudioCommand.build(project, only)

    assert command.is_noop


def test_removing_the_last_child_removes_the_empty_group(tmp_path: Path) -> None:
    project = Project.empty("last-child")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    history = History()
    command = RemoveAudioTrackCommand(child, 1)

    assert history.execute(command, project)
    assert project.audio_tracks == []
    target = project.save(tmp_path / "last-child.json")
    assert target.exists()
    history.undo(project)
    assert [track.id for track in project.audio_tracks] == [group.id, child.id]


def test_separating_a_child_track_is_rejected() -> None:
    project = Project.empty("child-separate")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    command = SeparateAudioCommand(
        child.id,
        [
            AudioTrack(
                id=new_id("audio"),
                name="nested",
                path="nested.wav",
                stem_type="other",
            )
        ],
    )

    with pytest.raises(ValueError, match="根音轨"):
        command.apply(project)
    assert project.audio_tracks == [group, child]


def test_audio_enabled_and_solo_commands() -> None:
    project = Project.empty("enabled")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True, parent_id=None)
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

    disabled = SetAudioEnabledCommand(vocals.id, True, False)
    disabled.apply(project)
    assert not vocals.enabled
    disabled.undo(project)
    assert vocals.enabled

    instrumental.enabled = False
    solo = SoloAudioCommand.build(project, group)
    solo.apply(project)
    assert group.enabled and vocals.enabled and instrumental.enabled
    solo.undo(project)
    assert group.enabled and vocals.enabled and not instrumental.enabled


def test_audio_tree_validation_and_group_roundtrip(tmp_path: Path) -> None:
    project = Project.empty("tree")
    group = AudioTrack(id=new_id("audio"), name="Song", is_group=True)
    child = AudioTrack(
        id=new_id("audio"),
        name="vocals",
        path="vocals.wav",
        parent_id=group.id,
        stem_type="vocals",
    )
    project.audio_tracks = [group, child]
    project.validate_audio_tree()

    target = project.save(tmp_path / "tree.json")
    loaded = Project.load(target)

    assert loaded.audio_tracks[0].is_group
    assert loaded.audio_tracks[1].parent_id == group.id
    assert loaded.audio_effective_enabled(loaded.audio_tracks[1])


def test_audio_tree_rejects_orphan_and_nested_group() -> None:
    project = Project.empty("bad")
    project.audio_tracks = [
        AudioTrack(id="group", name="g", is_group=True),
        AudioTrack(id="valid", name="ok", parent_id="group"),
        AudioTrack(id="child", name="c", parent_id="missing"),
    ]
    with pytest.raises(ValueError, match="找不到父轨"):
        project.validate_audio_tree()

    project.audio_tracks = [
        AudioTrack(id="group", name="g", is_group=True),
        AudioTrack(id="nested", name="n", parent_id="group", is_group=True),
    ]
    with pytest.raises(ValueError, match="嵌套"):
        project.validate_audio_tree()


def test_text_draft_roundtrip_and_fill() -> None:
    project = Project.empty("draft")
    lyric = project.ensure_lyric_track()
    draft = TextDraft(
        lines=[
            DraftLine("a", "first", 1_000.0),
            DraftLine("b", "second", 3_000.0),
        ]
    )
    lyric.draft = draft
    loaded = Project.from_dict(project.to_dict())
    assert loaded.lyric_tracks[0].draft is not None
    assert [line.anchor_ms for line in loaded.lyric_tracks[0].draft.lines] == [
        1_000.0,
        3_000.0,
    ]
    lines = draft_to_lyric_lines(draft, audio_end_ms=5_000.0)
    history = History()
    command = ReplaceLinesCommand(lyric.id, [], lines)
    assert history.execute(command, project)
    assert [line.start_ms for line in lyric.lines] == [1_000.0, 3_000.0]
    assert len({line.id for line in lyric.lines}) == 2
    history.undo(project)
    assert lyric.lines == []

    new_track = LyricTrack(id=new_id("track"), name="new")
    fill_new = FillNewLyricTrackCommand(new_track, 1, lines)
    assert history.execute(fill_new, project)
    assert new_track in project.lyric_tracks
    history.undo(project)
    assert new_track not in project.lyric_tracks


def test_text_draft_rejects_missing_or_duplicate_anchors() -> None:
    draft = TextDraft(
        lines=[
            DraftLine("a", "first", None),
            DraftLine("b", "second", 3_000.0),
        ]
    )
    with pytest.raises(ValueError, match="未打点"):
        draft_to_lyric_lines(draft, audio_end_ms=5_000.0)

    draft.lines[0].anchor_ms = 3_000.0
    with pytest.raises(ValueError, match="同一毫秒"):
        draft_to_lyric_lines(draft, audio_end_ms=5_000.0)

    draft = TextDraft(
        lines=[
            DraftLine("a", "first", 1_000.0),
            DraftLine("b", "second", 1_000.4),
        ]
    )
    with pytest.raises(ValueError, match="同一毫秒"):
        draft_to_lyric_lines(draft, audio_end_ms=5_000.0)

    draft = TextDraft(lines=[DraftLine("a", "first", 9_000.0)])
    with pytest.raises(ValueError, match="超出音频"):
        draft_to_lyric_lines(draft, audio_end_ms=5_000.0)

    draft = TextDraft(lines=[DraftLine("a", "first", float("inf"))])
    with pytest.raises(ValueError, match="有限数"):
        draft.validate()


def test_lyric_audio_binding_roundtrip_and_validation(tmp_path: Path) -> None:
    project = Project.empty("binding")
    audio = AudioTrack(id=new_id("audio"), name="vocals", path="vocals.wav")
    project.audio_tracks = [audio]
    lyric = project.ensure_lyric_track()
    command = SetLyricAudioBindingCommand(lyric.id, None, audio.id)
    history = History()

    assert history.execute(command, project)
    assert lyric.align_audio_track_id == audio.id
    loaded = Project.from_dict(project.to_dict())
    assert loaded.lyric_tracks[0].align_audio_track_id == audio.id
    history.undo(project)
    assert lyric.align_audio_track_id is None

    group = AudioTrack(id=new_id("audio"), name="group", is_group=True)
    project.audio_tracks = [group, audio]
    audio.parent_id = group.id
    with pytest.raises(ValueError, match="叶子音频轨"):
        SetLyricAudioBindingCommand(lyric.id, None, group.id).apply(project)


def test_separation_clears_bound_lyrics_and_undo_restores() -> None:
    project = Project.empty("separate-binding")
    source = AudioTrack(id=new_id("audio"), name="Song", path="song.wav")
    lyric = project.ensure_lyric_track()
    lyric.align_audio_track_id = source.id
    project.audio_tracks = [source]
    child = AudioTrack(id=new_id("audio"), name="vocals", path="vocals.wav")
    history = History()

    assert history.execute(SeparateAudioCommand(source.id, [child]), project)
    assert lyric.align_audio_track_id is None
    history.undo(project)
    assert lyric.align_audio_track_id == source.id


def test_removing_audio_clears_bindings_and_undo_restores() -> None:
    project = Project.empty("remove-binding")
    audio = AudioTrack(id=new_id("audio"), name="audio", path="audio.wav")
    lyric = project.ensure_lyric_track()
    lyric.align_audio_track_id = audio.id
    project.audio_tracks = [audio]
    history = History()

    assert history.execute(RemoveAudioTrackCommand(audio, 0), project)
    assert lyric.align_audio_track_id is None
    history.undo(project)
    assert lyric.align_audio_track_id == audio.id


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
    payload["schema_version"] = 3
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


def test_batch_replace_lines_command_is_atomic_and_undoable() -> None:
    from karakara_app.model import BatchReplaceLinesCommand, touches_lyrics

    project, first_line = _project()
    second_track = LyricTrack(id=new_id("track"), name="Track 2")
    second_line = LyricLine(
        id=new_id("line"), text="second", start_ms=6_000, end_ms=8_000
    )
    second_track.lines.append(second_line)
    project.lyric_tracks.append(second_track)
    history = History()

    bad = BatchReplaceLinesCommand(
        (
            (project.lyric_tracks[0].id, [first_line], []),
            ("missing-track", [], []),
        ),
        "command.delete_lines",
    )
    with pytest.raises(ValueError, match="missing-track"):
        history.execute(bad, project)
    assert len(project.lyric_tracks[0].lines) == 1
    assert not history.can_undo

    good = BatchReplaceLinesCommand(
        (
            (project.lyric_tracks[0].id, [first_line], []),
            (second_track.id, [second_line], []),
        ),
        "command.delete_lines",
    )
    assert touches_lyrics(good)
    assert history.execute(good, project)
    assert project.lyric_tracks[0].lines == []
    assert second_track.lines == []
    history.undo(project)
    assert len(project.lyric_tracks[0].lines) == 1
    assert len(second_track.lines) == 1
