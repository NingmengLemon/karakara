from __future__ import annotations

from pathlib import Path

from karakara_app.lrc import apply_import, import_lrc, serialize_lrc, write_lrc
from karakara_app.model import Project
from lemony_lrc_parser import loads

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "whisper_a_secret_to_me.lrc"


def test_import_sample_line_and_byword() -> None:
    imported = import_lrc(SAMPLE)
    assert len(imported.lines) == 28
    assert imported.lines[0].text.startswith("Hey, whisper")
    assert imported.lines[0].words == []
    byword = imported.lines[13]
    assert len(byword.words) == 3
    assert [word.text for word in byword.words] == ["We can, ", "we can, ", "we can."]
    assert byword.words[0].start_ms == byword.start_ms
    assert byword.words[-1].end_ms == byword.end_ms


def test_roundtrip_keeps_byword_times() -> None:
    imported = import_lrc(SAMPLE)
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


def test_write_lrc_keeps_backup(tmp_path: Path) -> None:
    imported = import_lrc(SAMPLE)
    project = Project.empty()
    apply_import(project, imported)
    target = tmp_path / "out.lrc"
    write_lrc(project, target)
    first = target.read_bytes()
    write_lrc(project, target)
    assert target.with_suffix(".lrc.bak").read_bytes() == first
