from __future__ import annotations

from pathlib import Path

import pytest
from karakara_app.lrc import (
    apply_import,
    draft_to_alignment_lyrics,
    export_lyric_tracks,
    import_lyrics,
    lines_from_lyrics,
    load_text_draft,
    project_to_lyrics,
    serialize_lrc,
    write_lrc,
)
from karakara_app.model import LyricLine, LyricTrack, Project, Word, new_id
from karakara_core.utils.lrc import save_lyrics
from lemony_lrc_parser import loads

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "whisper_a_secret_to_me.lrc"


def test_import_sample_line_and_byword() -> None:
    imported = import_lyrics(SAMPLE)
    assert len(imported.lines) == 28
    assert imported.lines[0].text.startswith("Hey, whisper")
    assert imported.lines[0].words == []
    byword = imported.lines[13]
    assert len(byword.words) == 3
    assert [word.text for word in byword.words] == ["We can, ", "we can, ", "we can."]
    assert byword.words[0].start_ms == byword.start_ms
    assert byword.words[-1].end_ms == byword.end_ms


def test_roundtrip_keeps_byword_times() -> None:
    imported = import_lyrics(SAMPLE)
    project = Project.empty()
    apply_import(project, imported)
    text = serialize_lrc(project)
    parsed = loads(text)
    assert len(parsed) == 28
    byword = parsed[13]
    assert len(list(byword.content)) == 3
    assert [
        round(token.start if token.start is not None else byword.start)
        for token in byword.content
    ] == [round(word.start_ms) for word in imported.lines[13].words]


def test_import_can_target_an_existing_lyric_track() -> None:
    imported = import_lyrics(SAMPLE)
    project = Project.empty()
    first = project.ensure_lyric_track()
    first.lines = [LyricLine(new_id("line"), "first", 0, 1_000)]
    second = LyricTrack(id=new_id("track"), name="Second", height=120.0)
    project.lyric_tracks.append(second)

    applied = apply_import(
        project, imported, track_id=second.id, track_name=second.name
    )

    assert applied is second
    assert len(first.lines) == 1
    assert len(second.lines) == 28
    assert second.name == "Second"


def test_export_all_lyric_tracks_writes_one_file_per_track(
    tmp_path: Path,
) -> None:
    imported = import_lyrics(SAMPLE)
    project = Project.empty("Song")
    first = project.ensure_lyric_track()
    apply_import(project, imported)
    first.name = "Lead"
    second = LyricTrack(id=new_id("track"), name="Harmony")
    project.lyric_tracks.append(second)
    second.lines = [LyricLine(new_id("line"), "second", 1_000, 2_000)]

    written = export_lyric_tracks(project, tmp_path)

    assert len(written) == 2
    assert {path.name for path in written} == {
        "Song.Lead.kara.lrc",
        "Song.Harmony.kara.lrc",
    }
    assert "second" in written[1].read_text(encoding="utf-8")


def test_encoding_detection_keeps_cp932_and_gb18030(tmp_path: Path) -> None:
    for encoding, text in (("cp932", "こんにちは世界"), ("gb18030", "你好世界")):
        path = tmp_path / f"{encoding}.lrc"
        path.write_bytes(f"[00:01.000]{text}\n".encode(encoding))
        imported = import_lyrics(path)
        assert imported.lines[0].text == text


def test_preserves_translations_and_missing_line_end(tmp_path: Path) -> None:
    path = tmp_path / "translations.lrc"
    path.write_text(
        "[00:01.000]line\n[00:01.000]translation\n[00:02.000]next\n",
        encoding="utf-8",
    )

    imported = import_lyrics(path)

    assert len(imported.lines) == 2
    assert imported.lines[0].references == ["translation"]
    assert not any(line.end_explicit for line in imported.lines)
    project = Project.empty()
    apply_import(project, imported)
    text = serialize_lrc(project)
    assert "[00:01.000]line" in text
    assert "[00:02.000]next" in text


def test_loads_plain_text_as_a_draft(tmp_path: Path) -> None:
    path = tmp_path / "lyrics.txt"
    path.write_text("first\n\nsecond\n", encoding="utf-8")

    draft = load_text_draft(path)

    assert [line.text for line in draft.lines] == ["first", "second"]
    assert [line.anchor_ms for line in draft.lines] == [None, None]


@pytest.mark.parametrize(
    ("suffix", "text"),
    [
        (
            ".srt",
            "1\n00:00:01,000 --> 00:00:03,000\nHello\nWorld\n\n",
        ),
        (
            ".vtt",
            "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello\nWorld\n",
        ),
    ],
)
def test_imports_srt_and_webvtt(tmp_path: Path, suffix: str, text: str) -> None:
    path = tmp_path / f"subtitle{suffix}"
    path.write_text(text, encoding="utf-8")

    imported = import_lyrics(path)

    assert len(imported.lines) == 1
    line = imported.lines[0]
    assert (line.text, line.start_ms, line.end_ms) == ("Hello", 1_000, 3_000)
    assert line.references == ["World"]


def test_export_rejects_words_outside_line() -> None:
    project = Project.empty()
    line = project.ensure_lyric_track().lines
    target = LyricLine(new_id("line"), "hello world", 2_000, 6_000)
    target.words = [
        Word(new_id("word"), "hello", 2_000, 4_000),
        Word(new_id("word"), "world", 4_000, 6_000),
    ]
    line.append(target)
    target.start_ms = 5_000
    with pytest.raises(ValueError, match="超出"):
        serialize_lrc(project)


def test_import_repairs_zero_length_and_out_of_line_words(tmp_path: Path) -> None:
    """导入不能被自身的导出校验拒绝：零长度与越行尾的词要在导入时修好。"""
    cases = {
        "overlap": "[00:01.000]a[00:01.500]b[00:03.000]c\n",
        "zero": "[00:01.000]a[00:01.000]b[00:02.000]c\n",
    }
    for name, text in cases.items():
        path = tmp_path / f"{name}.lrc"
        path.write_text(text, encoding="utf-8")
        imported = import_lyrics(path)
        project = Project.empty(name)
        apply_import(project, imported)

        exported = serialize_lrc(project)

        parsed = loads(exported)
        assert len(parsed) == 1
        assert parsed[0].text == "abc"


def test_export_validates_only_the_target_track() -> None:
    project = Project.empty("tracks")
    first = project.ensure_lyric_track()
    first.lines = [
        LyricLine(
            new_id("line"),
            "bad",
            0,
            1_000,
            words=[Word(new_id("word"), "bad", 0, 2_000)],
        )
    ]
    second = LyricTrack(id=new_id("track"), name="Second")
    second.lines = [LyricLine(new_id("line"), "good", 1_000, 2_000)]
    project.lyric_tracks.append(second)

    exported = serialize_lrc(project, track_id=second.id)

    assert "good" in exported
    with pytest.raises(ValueError, match="轨道 1"):
        serialize_lrc(project, track_id=first.id)
    with pytest.raises(ValueError, match="歌词轨不存在"):
        serialize_lrc(project, track_id="missing")


def test_export_rejects_duplicate_line_starts() -> None:
    project = Project.empty("duplicate")
    track = project.ensure_lyric_track()
    track.lines = [
        LyricLine(new_id("line"), "first", 1_000, 2_000),
        LyricLine(new_id("line"), "second", 1_000, 3_000),
    ]

    with pytest.raises(ValueError, match="同起点"):
        serialize_lrc(project)


def test_lines_from_lyrics_preserves_word_locked_lines() -> None:
    old = LyricLine(
        new_id("line"),
        "old",
        1_000,
        2_000,
        words=[Word(new_id("word"), "old", 1_000, 2_000, locked=True)],
    )

    result = lines_from_lyrics(loads("[00:01.000]new"), [old])

    assert result[0].text == "old"
    assert result[0].words[0].locked


def test_app_and_core_export_the_same_bytes(tmp_path: Path) -> None:
    project = Project.empty("bytes")
    project.metadata = {"ti": "Demo"}
    project.lyric_tracks[0].lines = [
        LyricLine(
            new_id("line"),
            "hello",
            1_000,
            2_000,
            words=[Word(new_id("word"), "hello", 1_000, 2_000)],
        )
    ]
    app_path = tmp_path / "app.lrc"
    core_path = tmp_path / "core.lrc"

    write_lrc(project, app_path)
    save_lyrics(project_to_lyrics(project), core_path)

    assert app_path.read_bytes() == core_path.read_bytes()
    assert b"\r\n" not in app_path.read_bytes()


def test_write_lrc_keeps_backup(tmp_path: Path) -> None:
    imported = import_lyrics(SAMPLE)
    project = Project.empty()
    apply_import(project, imported)
    target = tmp_path / "out.lrc"
    write_lrc(project, target)
    first = target.read_bytes()
    write_lrc(project, target)
    assert target.with_suffix(".lrc.bak").read_bytes() == first


def test_draft_to_alignment_lyrics_creates_provisional_lines() -> None:
    from karakara_app.model import DraftLine, TextDraft

    lyrics = draft_to_alignment_lyrics(
        TextDraft([DraftLine("a", "first"), DraftLine("b", "second")]),
        duration_ms=4_000.0,
    )
    parsed = list(lyrics)
    assert [line.text for line in parsed] == ["first", "second"]
    assert [line.start for line in parsed] == [0, 2_000]
    assert [line.end for line in parsed] == [2_000, 4_000]
