"""LRC 导入/导出。

方言与 CLI 产物保持一致：foobar2000 兼容的逐字标签、3 位小数。解析和序列化都交给
`lemony-lrc-parser`，app 不自己发明格式。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

from charset_normalizer import from_bytes
from karakara_core.utils.lrc import SERIALIZE, write_text_atomic
from lemony_lrc_parser import (
    BasicLyricLine,
    LyricLine,
    Lyrics,
    LyricToken,
    loads,
    parse_srt,
    parse_webvtt,
)

from karakara_app.model import (
    DraftLine,
    LyricTrack,
    Project,
    Source,
    TextDraft,
    Word,
    new_id,
    sort_track_lines,
)
from karakara_app.model import LyricLine as AppLine

_ENCODINGS = ("utf-8-sig", "gb18030", "cp932")
_CANDIDATE_ENCODINGS = ["utf_8", "gb18030", "cp932"]
PLACEHOLDER_LINE_MS = 1_000.0


@dataclass
class LyricsImport:
    metadata: dict[str, str] = field(default_factory=dict)
    lines: list[AppLine] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    # GB18030 几乎能解任意字节；先让 charset-normalizer 在这三种候选里选，
    # 避免 CP932 日文被 GB18030 静默解成乱码。
    match = from_bytes(raw, cp_isolation=_CANDIDATE_ENCODINGS).best()
    if match is not None:
        return str(match).lstrip("\ufeff")
    for encoding in _ENCODINGS:
        try:
            return raw.decode(encoding)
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


def _tokens_to_words(
    tokens: list[LyricToken],
    line_start: float,
    line_end: float,
    *,
    source: Source = "import",
) -> list[Word]:
    if not any(token.start is not None for token in tokens):
        return []
    words: list[Word] = []
    previous_end: float | None = None
    for index, token in enumerate(tokens):
        word_start = token.start
        if word_start is None:
            word_start = previous_end if previous_end is not None else line_start
        word_end = token.end
        if word_end is None:
            if index + 1 < len(tokens):
                next_start = tokens[index + 1].start
                word_end = next_start if next_start is not None else line_end
            else:
                word_end = line_end
        word_start = max(float(word_start), line_start)
        word_end = max(float(word_end), word_start)
        previous_end = word_end
        words.append(
            Word(
                id=new_id("word"),
                text=token.content,
                start_ms=word_start,
                end_ms=word_end,
                source=source,
            )
        )
    return words


def _normalise_imported_words(
    words: list[Word],
    *,
    line_start: float,
    line_end: float,
) -> tuple[list[Word], float]:
    """把导入的词修到可导出的形状：合并零长度、扩展行尾、夹到行内。

    解析器对重复/乱序时间标签会产出 ``start == end`` 或越过行尾的 token；如果原样
    放进工程，``validate_project`` 会让这份刚导入的 LRC 立刻无法导出或对齐。这里
    只做**保文本**的修复：零长度词的文本并进相邻词，行尾扩到最后一个词的结束，
    词起点夹到行起点。
    """
    merged: list[Word] = []
    leading_text = ""
    for word in words:
        if word.end_ms <= word.start_ms:
            if merged:
                merged[-1].text += word.text
                merged[-1].end_ms = max(merged[-1].end_ms, word.end_ms)
            else:
                leading_text += word.text
            continue
        if leading_text:
            word.text = leading_text + word.text
            leading_text = ""
        merged.append(word)

    if not merged:
        # 整行都是零长度 token：保留行级文本，导出时不会伪造词级时间。
        return [], max(line_end, line_start + 1.0)

    for word in merged:
        word.start_ms = max(word.start_ms, line_start)
        word.end_ms = max(word.end_ms, word.start_ms)
    effective_end = max(line_end, max(word.end_ms for word in merged))
    if effective_end <= line_start:
        effective_end = line_start + 1.0
    return merged, effective_end


def text_to_draft(text: str) -> TextDraft:
    """把纯文本按非空行建成 TextDraft，不创建任何时间。"""
    return TextDraft(
        lines=[
            DraftLine(id=new_id("draft"), text=line)
            for line in (value.strip() for value in text.splitlines())
            if line
        ]
    )


def load_text_draft(path: str | Path) -> TextDraft:
    return text_to_draft(_read_text(Path(path)))


def import_lyrics(path: str | Path) -> LyricsImport:
    """按扩展名导入 LRC、SRT 或 WebVTT；纯文本应走 TextDraft。"""
    source = Path(path)
    text = _read_text(source)
    suffix = source.suffix.lower()
    if suffix == ".srt":
        lyrics = parse_srt(text)
    elif suffix == ".vtt":
        lyrics = parse_webvtt(text)
    elif suffix == ".txt":
        raise ValueError("纯文本没有时间标签，请使用 TextDraft 导入")
    else:
        lyrics = loads(text)
    parsed = list(lyrics)
    result = LyricsImport(
        metadata={str(key): str(value) for key, value in lyrics.metadata.items()}
    )
    for index, line in enumerate(parsed):
        start = float(line.start)
        end_explicit = line.end is not None
        end = (
            float(line.end) if line.end is not None else _line_end(parsed, index, start)
        )
        references = [
            "".join(token.content for token in reference)
            for reference in line.reference_lines
        ]
        references = [text for text in references if text]
        tokens = list(line.content)
        has_word_times = any(token.start is not None for token in tokens)
        words = _tokens_to_words(tokens, start, end)
        if words:
            words, end = _normalise_imported_words(
                words, line_start=start, line_end=end
            )
        if end <= start:
            end = start + 1.0
            end_explicit = False
        if not has_word_times and len(tokens) > 1:
            result.warnings.append(f"第 {index + 1} 行有多个 token 但没有词级时间")

        text = line.text or "".join(token.content for token in tokens)
        result.lines.append(
            AppLine(
                id=new_id("line"),
                text=text,
                start_ms=start,
                end_ms=end,
                words=words,
                translation=references[0] if references else "",
                references=references,
                end_explicit=end_explicit,
                source="import",
            )
        )
    return result


def apply_import(
    project: Project,
    imported: LyricsImport,
    *,
    track_name: str = "Lyrics",
    track_id: str | None = None,
) -> LyricTrack:
    if track_id is not None:
        track = project.find_track(track_id)
        if track is None:
            raise ValueError(f"歌词轨不存在: {track_id}")
    else:
        track = project.ensure_lyric_track()
    track.name = track_name
    track.lines = imported.lines
    sort_track_lines(track)
    project.metadata = dict(imported.metadata)
    return track


def lines_from_lyrics(
    lyrics: Lyrics,
    existing_lines: list[AppLine] | None = None,
) -> list[AppLine]:
    """把 core 的对齐结果映射回 app 模型；锁定行整行保留。"""
    existing = existing_lines or []
    result: list[AppLine] = []
    parsed = list(lyrics)
    for index, line in enumerate(parsed):
        old = existing[index] if index < len(existing) else None
        if old is not None and (old.locked or any(word.locked for word in old.words)):
            result.append(copy.deepcopy(old))
            continue
        start = float(line.start)
        end_explicit = line.end is not None
        end = (
            float(line.end) if line.end is not None else _line_end(parsed, index, start)
        )
        references = [
            "".join(token.content for token in reference)
            for reference in line.reference_lines
        ]
        references = [text for text in references if text]
        if not references and old is not None:
            references = list(old.references)
        tokens = list(line.content)
        words = _tokens_to_words(tokens, start, end, source="aligner")
        if not words and old is not None and old.words:
            words = copy.deepcopy(old.words)
        result.append(
            AppLine(
                id=old.id if old is not None else new_id("line"),
                text=line.text or (old.text if old is not None else ""),
                start_ms=start,
                end_ms=end,
                words=words,
                translation=references[0] if references else "",
                references=references,
                end_explicit=end_explicit,
                locked=False,
                source="aligner"
                if words
                else (old.source if old is not None else "import"),
            )
        )
    return result


def export_lyric_tracks(
    project: Project,
    directory: str | Path,
    *,
    base_name: str | None = None,
) -> list[Path]:
    """每条歌词轨写一个 LRC；文件名带轨道名，避免互相覆盖。"""
    target_dir = Path(directory).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    base = base_name or project.title or "lyrics"
    safe_base = re.sub(r'[<>:"/\\|?*]+', "_", base).strip() or "lyrics"
    written: list[Path] = []
    used: set[str] = set()
    for index, track in enumerate(project.lyric_tracks, 1):
        safe_track = re.sub(r'[<>:"/\\|?*]+', "_", track.name).strip()
        safe_track = safe_track or f"track{index}"
        suffix = f".{safe_track}" if safe_track else ""
        filename = f"{safe_base}{suffix}.kara.lrc"
        if filename in used:
            filename = f"{safe_base}.{safe_track}.{index}.kara.lrc"
        used.add(filename)
        written.append(write_lrc(project, target_dir / filename, track_id=track.id))
    return written


def validate_project(project: Project, *, track_id: str | None = None) -> None:
    """检查行/词时间；``track_id`` 给定时只检查那一轨。

    导出与对齐都是针对**一条**歌词轨的操作，不能因为另一条轨里有一个坏词就拒绝
    当前轨。``track_id`` 为 ``None`` 时检查全部轨道（工程级自检）。
    """
    if track_id is None:
        tracks = list(project.lyric_tracks)
    else:
        target = project.find_track(track_id)
        if target is None:
            raise ValueError(f"歌词轨不存在: {track_id}")
        tracks = [target]
    for track in tracks:
        track_index = project.lyric_tracks.index(track)
        starts: dict[int, int] = {}
        previous_start: float | None = None
        for line_index, line in enumerate(track.lines):
            where = f"轨道 {track_index + 1} 第 {line_index + 1} 行"
            if previous_start is not None and line.start_ms < previous_start:
                raise ValueError(f"{where} 的起点早于上一行；歌词行必须按起点排序")
            previous_start = line.start_ms
            start_key = round(line.start_ms)
            if start_key in starts:
                raise ValueError(
                    f"{where} 的起点与第 {starts[start_key] + 1} 行相同；"
                    f"同一歌词轨不能有两行同起点，LRC 会把后一行当成翻译行"
                )
            starts[start_key] = line_index
            if line.start_ms < 0 or line.end_ms <= line.start_ms:
                raise ValueError(f"{where} 的时间区间无效")
            for word_index, word in enumerate(line.words, 1):
                if word.end_ms <= word.start_ms:
                    raise ValueError(f"{where} 第 {word_index} 个词的时间区间无效")
                if (
                    word.start_ms < line.start_ms - 0.5
                    or word.end_ms > line.end_ms + 0.5
                ):
                    raise ValueError(
                        f"{where} 第 {word_index} 个词超出行的 "
                        f"[{line.start_ms:.0f}, {line.end_ms:.0f}]ms"
                    )


def project_to_lyrics(project: Project, *, track_id: str | None = None) -> Lyrics:
    if track_id is not None:
        track = project.find_track(track_id)
        if track is None:
            raise ValueError(f"歌词轨不存在: {track_id}")
    else:
        track = project.ensure_lyric_track()
    validate_project(project, track_id=track.id)
    lyrics = Lyrics(
        metadata={str(key): str(value) for key, value in project.metadata.items()}
    )
    for line in track.lines:
        start = round(line.start_ms)
        end = round(line.end_ms) if line.end_explicit else None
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
        references = line.references or ([line.translation] if line.translation else [])
        reference_lines = [
            BasicLyricLine([LyricToken(content=reference, start=None, end=None)])
            for reference in references
        ]
        lyrics.add_line(
            LyricLine(
                start=start,
                end=end,
                content=content,
                reference_lines=reference_lines,
            )
        )
    return lyrics


def draft_lines_to_alignment_lyrics(
    lines: list[DraftLine],
    *,
    start_ms: float,
    end_ms: float,
) -> Lyrics:
    """Build one timed line containing a draft segment for alignment."""
    if not lines:
        return Lyrics()
    start = max(0, round(start_ms))
    end = max(start + 1, round(end_ms))
    text = "\n".join(line.text for line in lines)
    lyrics = Lyrics()
    lyrics.add_line(
        LyricLine(
            start=start,
            end=end,
            content=BasicLyricLine([LyricToken(content=text, start=None, end=end)]),
            reference_lines=[],
        )
    )
    return lyrics


def draft_to_alignment_lyrics(draft: TextDraft, *, duration_ms: float) -> Lyrics:
    """Build one timed line containing the whole draft for alignment."""
    return draft_lines_to_alignment_lyrics(
        draft.lines, start_ms=0.0, end_ms=max(1.0, duration_ms)
    )


def serialize_lrc(project: Project, *, track_id: str | None = None) -> str:
    return project_to_lyrics(project, track_id=track_id).dumps(options=SERIALIZE)


def write_lrc(
    project: Project,
    path: str | Path,
    *,
    track_id: str | None = None,
) -> Path:
    text = serialize_lrc(project, track_id=track_id)
    return write_text_atomic(path, text)


def import_into_project(
    project: Project,
    path: str | Path,
    *,
    track_name: str = "Lyrics",
    track_id: str | None = None,
) -> tuple[LyricTrack, LyricsImport]:
    imported = import_lyrics(path)
    return (
        apply_import(
            project,
            imported,
            track_name=track_name,
            track_id=track_id,
        ),
        imported,
    )
