"""LRC 导入/导出。

方言与 CLI 产物保持一致：foobar2000 兼容的逐字标签、3 位小数。解析和序列化都交给
`lemony-lrc-parser`，app 不自己发明格式。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from lemony_lrc_parser import (
    BasicLyricLine,
    LyricLine,
    Lyrics,
    LyricToken,
    SerializationOptions,
    loads,
)

from karakara_app.model import LyricLine as AppLine
from karakara_app.model import LyricTrack, Project, Word, new_id

SERIALIZE = SerializationOptions(
    use_bracket_for_byword_tag=True,
    line_tag_decimal_length=3,
    word_tag_decimal_length=3,
)

_ENCODINGS = ("utf-8-sig", "gb18030", "cp932")


@dataclass
class LrcImport:
    metadata: dict[str, str] = field(default_factory=dict)
    lines: list[AppLine] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _read_text(path: Path) -> str:
    for encoding in _ENCODINGS:
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法按 UTF-8/GB18030/CP932 解码 {path}")


def _line_end(lines: list[LyricLine], index: int, start: float) -> float:
    line = lines[index]
    if line.end is not None:
        return float(line.end)
    if index + 1 < len(lines):
        return float(lines[index + 1].start)
    return start + 1_000.0


def import_lrc(path: str | Path) -> LrcImport:
    source = Path(path)
    lyrics = loads(_read_text(source))
    parsed = list(lyrics)
    result = LrcImport(
        metadata={str(key): str(value) for key, value in lyrics.metadata.items()}
    )
    for index, line in enumerate(parsed):
        start = float(line.start)
        end = _line_end(parsed, index, start)
        tokens = list(line.content)
        has_word_times = any(token.start is not None for token in tokens)
        words: list[Word] = []
        if has_word_times:
            previous_end: float | None = None
            for token_index, token in enumerate(tokens):
                word_start = token.start
                if word_start is None:
                    word_start = previous_end if previous_end is not None else start
                word_end = token.end
                if word_end is None:
                    if token_index + 1 < len(tokens):
                        next_start = tokens[token_index + 1].start
                        word_end = next_start if next_start is not None else end
                    else:
                        word_end = end
                word_start = max(float(word_start), start)
                word_end = max(float(word_end), word_start)
                previous_end = word_end
                words.append(
                    Word(
                        id=new_id("word"),
                        text=token.content,
                        start_ms=word_start,
                        end_ms=word_end,
                        source="import",
                    )
                )
        elif any(token.start is None for token in tokens) and len(tokens) > 1:
            result.warnings.append(f"第 {index + 1} 行有多个 token 但没有词级时间")

        text = line.text or "".join(token.content for token in tokens)
        result.lines.append(
            AppLine(
                id=new_id("line"),
                text=text,
                start_ms=start,
                end_ms=end,
                words=words,
                source="import",
            )
        )
    return result


def apply_import(
    project: Project, imported: LrcImport, *, track_name: str = "Lyrics"
) -> LyricTrack:
    track = project.ensure_lyric_track()
    track.name = track_name
    track.lines = imported.lines
    project.metadata = dict(imported.metadata)
    return track


def project_to_lyrics(project: Project) -> Lyrics:
    track = project.ensure_lyric_track()
    lyrics = Lyrics(
        metadata={str(key): str(value) for key, value in project.metadata.items()}
    )
    for line in track.lines:
        start = round(line.start_ms)
        end = max(start, round(line.end_ms))
        if line.words:
            tokens = [
                LyricToken(
                    content=word.text,
                    start=round(word.start_ms),
                    end=max(round(word.start_ms), round(word.end_ms)),
                )
                for word in line.words
            ]
            content = BasicLyricLine(tokens)
        else:
            content = BasicLyricLine(
                [LyricToken(content=line.text, start=None, end=end)]
            )
        lyrics.add_line(LyricLine(start=start, end=end, content=content))
    return lyrics


def serialize_lrc(project: Project) -> str:
    return project_to_lyrics(project).dumps(options=SERIALIZE)


def write_lrc(project: Project, path: str | Path) -> Path:
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    text = serialize_lrc(project)
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=target.parent
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if target.exists():
            shutil.copy2(target, target.with_suffix(target.suffix + ".bak"))
        os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)
    return target


def import_into_project(
    project: Project, path: str | Path, *, track_name: str = "Lyrics"
) -> tuple[LyricTrack, LrcImport]:
    imported = import_lrc(path)
    return apply_import(project, imported, track_name=track_name), imported
