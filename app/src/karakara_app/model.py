"""App 的工程模型、原子持久化和撤销栈。

这一层不 import Qt，方便在没有显示器的环境里单测。时间统一用毫秒（float）；音频帧和
采样率只出现在音频层。
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, Self

SCHEMA_VERSION = 2
Source = Literal["manual", "aligner", "import"]
LineField = Literal["start_ms", "end_ms"]
TrackKind = Literal["audio", "lyric"]
StemType = Literal["vocals", "drums", "bass", "other"]
TrackFlag = Literal["mute", "solo"]
MIN_SPLIT_DURATION_MS = 2.0
MIN_SPLIT_TEXT_LENGTH = 2


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


@dataclass
class Word:
    id: str
    text: str
    start_ms: float
    end_ms: float
    locked: bool = False
    source: Source = "manual"

    @property
    def duration_ms(self) -> float:
        return max(0.0, self.end_ms - self.start_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "locked": self.locked,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        return cls(
            id=str(data.get("id") or new_id("word")),
            text=str(data.get("text", "")),
            start_ms=float(data.get("start_ms", 0.0)),
            end_ms=float(data.get("end_ms", 0.0)),
            locked=bool(data.get("locked", False)),
            source=data.get("source", "manual"),
        )


@dataclass
class LyricLine:
    id: str
    text: str
    start_ms: float
    end_ms: float
    words: list[Word] = field(default_factory=list)
    translation: str = ""
    references: list[str] = field(default_factory=list)
    end_explicit: bool = True
    locked: bool = False
    source: Source = "manual"

    @property
    def duration_ms(self) -> float:
        return max(0.0, self.end_ms - self.start_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "translation": self.translation,
            "references": list(self.references),
            "end_explicit": self.end_explicit,
            "locked": self.locked,
            "source": self.source,
            "words": [word.to_dict() for word in self.words],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        return cls(
            id=str(data.get("id") or new_id("line")),
            text=str(data.get("text", "")),
            start_ms=float(data.get("start_ms", 0.0)),
            end_ms=float(data.get("end_ms", 0.0)),
            words=[Word.from_dict(word) for word in data.get("words", [])],
            translation=str(data.get("translation", "")),
            references=[str(value) for value in data.get("references", [])],
            end_explicit=bool(data.get("end_explicit", True)),
            locked=bool(data.get("locked", False)),
            source=data.get("source", "manual"),
        )


@dataclass
class DraftLine:
    id: str
    text: str
    anchor_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "anchor_ms": self.anchor_ms,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        anchor = data.get("anchor_ms")
        return cls(
            id=str(data.get("id") or new_id("draft")),
            text=str(data.get("text", "")),
            anchor_ms=float(anchor) if anchor is not None else None,
        )


@dataclass
class TextDraft:
    lines: list[DraftLine] = field(default_factory=list)
    detached: bool = False

    def validate(self) -> None:
        ids = [line.id for line in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("draft line id 重复")
        for line in self.lines:
            if line.anchor_ms is None:
                continue
            if not math.isfinite(line.anchor_ms):
                raise ValueError(f"draft line anchor 必须是有限数: {line.id}")
            if line.anchor_ms < 0:
                raise ValueError(f"draft line anchor 不能为负数: {line.id}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines": [line.to_dict() for line in self.lines],
            "detached": self.detached,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        return cls(
            lines=[DraftLine.from_dict(line) for line in data.get("lines", [])],
            detached=bool(data.get("detached", False)),
        )


@dataclass
class LyricTrack:
    id: str
    name: str
    language: str = "auto"
    singer: str = ""
    lines: list[LyricLine] = field(default_factory=list)
    mute: bool = False
    solo: bool = False
    height: float = 180.0
    color: str = ""
    align_audio_track_id: str | None = None
    draft: TextDraft | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "language": self.language,
            "singer": self.singer,
            "mute": self.mute,
            "solo": self.solo,
            "height": self.height,
            "color": self.color,
            "align_audio_track_id": self.align_audio_track_id,
            "draft": self.draft.to_dict() if self.draft is not None else None,
            "lines": [line.to_dict() for line in self.lines],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        raw_binding = data.get("align_audio_track_id")
        raw_draft = data.get("draft")
        track = cls(
            id=str(data.get("id") or new_id("track")),
            name=str(data.get("name", "Lyrics")),
            language=str(data.get("language", "auto")),
            singer=str(data.get("singer", "")),
            lines=[LyricLine.from_dict(line) for line in data.get("lines", [])],
            mute=bool(data.get("mute", False)),
            solo=bool(data.get("solo", False)),
            height=float(data.get("height", 180.0)),
            color=str(data.get("color", "")),
            align_audio_track_id=str(raw_binding) if raw_binding else None,
            draft=TextDraft.from_dict(raw_draft)
            if isinstance(raw_draft, dict)
            else None,
        )
        sort_track_lines(track)
        return track


def sort_track_lines(track: LyricTrack) -> None:
    """歌词行始终按起点排序；LRC 库和按索引映射的预览都依赖这个顺序。"""
    track.lines.sort(key=lambda line: line.start_ms)


@dataclass
class AudioTrack:
    id: str
    name: str
    path: str = ""
    duration_ms: float = 0.0
    sample_rate: int = 0
    offset_ms: float = 0.0
    gain: float = 1.0
    enabled: bool = True
    parent_id: str | None = None
    is_group: bool = False
    stem_type: StemType | None = None
    height: float = 110.0
    color: str = ""

    @property
    def is_leaf(self) -> bool:
        return not self.is_group

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "path": self.path,
            "duration_ms": self.duration_ms,
            "sample_rate": self.sample_rate,
            "offset_ms": self.offset_ms,
            "gain": self.gain,
            "enabled": self.enabled,
            "parent_id": self.parent_id,
            "is_group": self.is_group,
            "stem_type": self.stem_type,
            "height": self.height,
            "color": self.color,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        stem_type = data.get("stem_type")
        if stem_type not in (None, "vocals", "drums", "bass", "other"):
            stem_type = None
        parent_id = data.get("parent_id")
        return cls(
            id=str(data.get("id") or new_id("audio")),
            name=str(data.get("name", "Audio")),
            path=str(data.get("path", "")),
            duration_ms=float(data.get("duration_ms", 0.0)),
            sample_rate=int(data.get("sample_rate", 0)),
            offset_ms=float(data.get("offset_ms", 0.0)),
            gain=float(data.get("gain", 1.0)),
            enabled=bool(data.get("enabled", True)),
            parent_id=str(parent_id) if parent_id else None,
            is_group=bool(data.get("is_group", False)),
            stem_type=stem_type,
            height=float(data.get("height", 110.0)),
            color=str(data.get("color", "")),
        )


@dataclass
class Project:
    title: str
    audio_tracks: list[AudioTrack] = field(default_factory=list)
    lyric_tracks: list[LyricTrack] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION
    path: Path | None = field(default=None, compare=False, repr=False)

    @classmethod
    def empty(cls, title: str = "untitled") -> Self:
        return cls(
            title=title,
            audio_tracks=[],
            lyric_tracks=[LyricTrack(id=new_id("track"), name="Lyrics")],
        )

    def ensure_lyric_track(self) -> LyricTrack:
        if not self.lyric_tracks:
            self.lyric_tracks.append(LyricTrack(id=new_id("track"), name="Lyrics"))
        return self.lyric_tracks[0]

    def iter_lines(self) -> list[LyricLine]:
        return [line for track in self.lyric_tracks for line in track.lines]

    def find_track(self, track_id: str) -> LyricTrack | None:
        for track in self.lyric_tracks:
            if track.id == track_id:
                return track
        return None

    def find_audio_track(self, track_id: str) -> AudioTrack | None:
        for track in self.audio_tracks:
            if track.id == track_id:
                return track
        return None

    def audio_children(self, track_id: str) -> list[AudioTrack]:
        return [track for track in self.audio_tracks if track.parent_id == track_id]

    def audio_subtree(self, track: AudioTrack) -> list[AudioTrack]:
        if not track.is_group:
            return [track]
        return [track, *self.audio_children(track.id)]

    def iter_audio_leaves(self) -> list[AudioTrack]:
        return [track for track in self.audio_tracks if track.is_leaf]

    def audio_effective_enabled(self, track: AudioTrack) -> bool:
        current = track
        while True:
            if not current.enabled:
                return False
            if current.parent_id is None:
                return True
            parent = self.find_audio_track(current.parent_id)
            if parent is None:
                return False
            current = parent

    def primary_audio_track(self) -> AudioTrack | None:
        for track in self.audio_tracks:
            if track.is_leaf and track.path:
                return track
        return None

    def validate_audio_tree(self) -> None:
        """校验 group/子树关系；保存和载入时都不允许悬空或嵌套非法。"""
        ids = [track.id for track in self.audio_tracks]
        if len(ids) != len(set(ids)):
            raise ValueError("音频轨 id 重复")
        by_id = {track.id: track for track in self.audio_tracks}
        for track in self.audio_tracks:
            if track.is_group:
                if track.parent_id is not None:
                    raise ValueError(f"group 不能有父轨: {track.id}")
                if track.path:
                    raise ValueError(f"group 不能拥有播放文件: {track.id}")
                if track.stem_type is not None:
                    raise ValueError(f"group 不能标记 stem 类型: {track.id}")
                children = self.audio_children(track.id)
                if not children:
                    raise ValueError(f"group 没有子轨: {track.id}")
                group_index = self.audio_tracks.index(track)
                if (
                    self.audio_tracks[group_index + 1 : group_index + 1 + len(children)]
                    != children
                ):
                    raise ValueError(f"group 子轨必须紧跟 group: {track.id}")
                for child in children:
                    if child.is_group:
                        raise ValueError(f"group 下不能嵌套 group: {child.id}")
            elif track.parent_id is not None:
                parent = by_id.get(track.parent_id)
                if parent is None:
                    raise ValueError(f"子轨找不到父轨: {track.id}")
                if not parent.is_group:
                    raise ValueError(f"子轨的父轨不是 group: {track.id}")
                if parent.parent_id is not None:
                    raise ValueError(f"音频树超过两层: {track.id}")

    def validate_audio_references(self) -> None:
        for lyric in self.lyric_tracks:
            binding = lyric.align_audio_track_id
            if binding is not None:
                audio = self.find_audio_track(binding)
                if audio is None:
                    raise ValueError(f"歌词轨 {lyric.id} 绑定不存在的音频轨: {binding}")
                if audio.is_group:
                    raise ValueError(f"歌词轨不能绑定音频 group: {binding}")
            if lyric.draft is not None:
                lyric.draft.validate()

    def find_track_any(
        self, kind: TrackKind, track_id: str
    ) -> AudioTrack | LyricTrack | None:
        if kind == "audio":
            return self.find_audio_track(track_id)
        return self.find_track(track_id)

    def find_line(self, line_id: str) -> tuple[LyricTrack, LyricLine] | None:
        for track in self.lyric_tracks:
            for line in track.lines:
                if line.id == line_id:
                    return track, line
        return None

    def find_word(self, line_id: str, word_id: str) -> tuple[LyricLine, Word] | None:
        found = self.find_line(line_id)
        if found is None:
            return None
        _, line = found
        for word in line.words:
            if word.id == word_id:
                return line, word
        return None

    def duration_ms(self) -> float:
        audio_end = max(
            (track.duration_ms + track.offset_ms for track in self.audio_tracks),
            default=0.0,
        )
        lyric_end = max((line.end_ms for line in self.iter_lines()), default=0.0)
        return max(audio_end, lyric_end, 1_000.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "title": self.title,
            "metadata": dict(self.metadata),
            "audio_tracks": [track.to_dict() for track in self.audio_tracks],
            "lyric_tracks": [track.to_dict() for track in self.lyric_tracks],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        if not isinstance(data, dict):
            raise ValueError("工程文件顶层必须是 JSON 对象")
        if "schema_version" not in data:
            raise ValueError("工程文件缺少 schema_version")
        version = data["schema_version"]
        if isinstance(version, bool) or not isinstance(version, int):
            raise ValueError("schema_version 必须是整数")
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"工程 schema v{version} 不受支持；当前只支持 v{SCHEMA_VERSION}"
            )
        if not isinstance(data.get("title"), str):
            raise ValueError("工程文件缺少字符串 title")
        for key in ("audio_tracks", "lyric_tracks"):
            if not isinstance(data.get(key), list):
                raise ValueError(f"工程文件缺少列表字段 {key}")
        metadata = data.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("工程文件的 metadata 必须是对象")
        return cls(
            schema_version=SCHEMA_VERSION,
            title=data["title"],
            metadata={str(key): str(value) for key, value in metadata.items()},
            audio_tracks=[
                AudioTrack.from_dict(track) for track in data["audio_tracks"]
            ],
            lyric_tracks=[
                LyricTrack.from_dict(track) for track in data["lyric_tracks"]
            ],
        )._validated()

    def _validated(self) -> Self:
        self.validate_audio_tree()
        self.validate_audio_references()
        return self

    def save(self, path: str | Path | None = None, *, backup: bool = True) -> Path:
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError("保存工程需要路径")
        self.validate_audio_tree()
        self.validate_audio_references()
        target = target.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"
        fd, temp_name = tempfile.mkstemp(
            prefix=target.name + ".", suffix=".tmp", dir=target.parent
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if backup and target.exists():
                shutil.copy2(target, target.with_suffix(target.suffix + ".bak"))
            os.replace(temp_path, target)
        finally:
            temp_path.unlink(missing_ok=True)
        self.path = target
        return target

    @classmethod
    def load(cls, path: str | Path) -> Self:
        target = Path(path).resolve()
        project = cls.from_dict(json.loads(target.read_text(encoding="utf-8")))
        project.path = target
        return project


class Command(Protocol):
    label: str

    def apply(self, project: Project) -> None: ...

    def undo(self, project: Project) -> None: ...


def _word_min_start(line: LyricLine) -> float | None:
    return min((word.start_ms for word in line.words), default=None)


def _word_max_end(line: LyricLine) -> float | None:
    return max((word.end_ms for word in line.words), default=None)


def _clamp_line_boundary(line: LyricLine, field: LineField, value: float) -> float:
    """行边界不能越过自己的词；先夹到词包络，再保证行区间非空。"""
    if field == "start_ms":
        word_start = _word_min_start(line)
        if word_start is not None:
            value = min(value, word_start)
        return max(0.0, min(value, max(0.0, line.end_ms - 1.0)))
    word_end = _word_max_end(line)
    if word_end is not None:
        value = max(value, word_end)
    return max(value, line.start_ms + 1.0)


def _clamp_word_boundary(
    line: LyricLine, word: Word, field: LineField, value: float
) -> float:
    """把词的单侧边界夹到行内，并保持词的起止有序。"""
    if field == "start_ms":
        return max(
            line.start_ms,
            min(value, word.end_ms - 1.0, line.end_ms - 1.0),
        )
    return min(line.end_ms, max(value, word.start_ms + 1.0))


def _clamp_word_boundaries(
    line: LyricLine, start_ms: float, end_ms: float
) -> tuple[float, float]:
    """把一个词的区间夹到它所属的行内。"""
    start = max(line.start_ms, min(start_ms, line.end_ms - 1.0))
    end = min(line.end_ms, max(end_ms, start + 1.0))
    return start, end


@dataclass
class SetLineBoundaryCommand:
    line_id: str
    field: LineField
    old_ms: float
    new_ms: float
    old_end_explicit: bool = True
    label: str = "command.set_line_boundary"

    @property
    def is_noop(self) -> bool:
        if self.field == "end_ms" and not self.old_end_explicit:
            return False
        return self.old_ms == self.new_ms

    def apply(self, project: Project) -> None:
        found = project.find_line(self.line_id)
        if found is not None:
            line = found[1]
            setattr(
                line, self.field, _clamp_line_boundary(line, self.field, self.new_ms)
            )
            if self.field == "end_ms":
                line.end_explicit = True
            sort_track_lines(found[0])

    def undo(self, project: Project) -> None:
        found = project.find_line(self.line_id)
        if found is not None:
            setattr(found[1], self.field, self.old_ms)
            if self.field == "end_ms":
                found[1].end_explicit = self.old_end_explicit
            sort_track_lines(found[0])


@dataclass
class SetWordBoundaryCommand:
    line_id: str
    word_id: str
    field: LineField
    old_ms: float
    new_ms: float
    label: str = "command.set_word_boundary"

    @property
    def is_noop(self) -> bool:
        return self.old_ms == self.new_ms

    def apply(self, project: Project) -> None:
        found = project.find_word(self.line_id, self.word_id)
        line = project.find_line(self.line_id)
        if found is not None and line is not None:
            value = _clamp_word_boundary(line[1], found[1], self.field, self.new_ms)
            setattr(found[1], self.field, value)

    def undo(self, project: Project) -> None:
        found = project.find_word(self.line_id, self.word_id)
        if found is not None:
            setattr(found[1], self.field, self.old_ms)


_CJK_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def _text_segments(text: str) -> list[str]:
    """按空白分词；含 CJK 时 CJK 逐字、拉丁片段保持整词。"""
    if not text.strip():
        return []
    if _CJK_CHAR.search(text):
        raw = re.findall(
            r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
            r"|[^\s\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+|\s+",
            text,
        )
        segments: list[str] = []
        for token in raw:
            if token.isspace() and segments:
                segments[-1] += token
            else:
                segments.append(token)
        return segments
    segments = re.findall(r"\S+\s*", text)
    return segments if segments else [text]


def split_line_into_words(line: LyricLine) -> list[Word]:
    """把没有词级的行按文本切成词，时间按字符数均分。"""
    segments = _text_segments(line.text)
    duration = line.end_ms - line.start_ms
    if not segments or duration <= 0:
        return []
    total = sum(max(1, len(segment)) for segment in segments)
    words: list[Word] = []
    consumed = 0
    for index, segment in enumerate(segments):
        weight = max(1, len(segment))
        start = line.start_ms + duration * consumed / total
        consumed += weight
        end = (
            line.end_ms
            if index == len(segments) - 1
            else line.start_ms + duration * consumed / total
        )
        words.append(
            Word(
                id=new_id("word"),
                text=segment,
                start_ms=start,
                end_ms=max(start, end),
                source="manual",
            )
        )
    return words


def split_word(
    word: Word,
    split_ms: float,
    *,
    second_id: str | None = None,
) -> tuple[Word, Word] | None:
    """把一个词在 ``split_ms`` 处拆成两个；文本按时间比例切分。"""
    if word.end_ms - word.start_ms < MIN_SPLIT_DURATION_MS:
        return None
    split_ms = max(word.start_ms + 1.0, min(split_ms, word.end_ms - 1.0))
    if not word.text or len(word.text) < MIN_SPLIT_TEXT_LENGTH:
        return None
    ratio = (split_ms - word.start_ms) / (word.end_ms - word.start_ms)
    cut = min(len(word.text) - 1, max(1, round(len(word.text) * ratio)))
    first_text, second_text = word.text[:cut], word.text[cut:]
    if not first_text or not second_text:
        return None
    first = Word(
        id=word.id,
        text=first_text,
        start_ms=word.start_ms,
        end_ms=split_ms,
        locked=word.locked,
        source="manual",
    )
    second = Word(
        id=second_id or new_id("word"),
        text=second_text,
        start_ms=split_ms,
        end_ms=word.end_ms,
        locked=word.locked,
        source="manual",
    )
    return first, second


def merge_words(left: Word, right: Word) -> Word:
    """把相邻两个词合成一个，保留左词 id 与最大时间范围。"""
    return Word(
        id=left.id,
        text=left.text + right.text,
        start_ms=min(left.start_ms, right.start_ms),
        end_ms=max(left.end_ms, right.end_ms),
        locked=left.locked or right.locked,
        source="manual",
    )


@dataclass
class SetTrackPropertiesCommand:
    kind: TrackKind
    track_id: str
    old_values: dict[str, object]
    new_values: dict[str, object]
    label: str = "command.set_track_properties"

    @property
    def is_noop(self) -> bool:
        return self.old_values == self.new_values

    def _apply(self, project: Project, values: dict[str, object]) -> None:
        track = project.find_track_any(self.kind, self.track_id)
        if track is None:
            return
        for attr_name, value in values.items():
            if hasattr(track, attr_name):
                setattr(track, attr_name, value)

    def apply(self, project: Project) -> None:
        self._apply(project, self.new_values)

    def undo(self, project: Project) -> None:
        self._apply(project, self.old_values)


@dataclass
class AddLyricTrackCommand:
    track: LyricTrack
    index: int
    label: str = "command.add_lyric_track"

    def apply(self, project: Project) -> None:
        project.lyric_tracks.insert(self.index, self.track)
        sort_track_lines(self.track)

    def undo(self, project: Project) -> None:
        if self.track in project.lyric_tracks:
            project.lyric_tracks.remove(self.track)


@dataclass
class RemoveLyricTrackCommand:
    track: LyricTrack
    index: int
    label: str = "command.remove_lyric_track"

    def apply(self, project: Project) -> None:
        if self.track in project.lyric_tracks:
            project.lyric_tracks.remove(self.track)

    def undo(self, project: Project) -> None:
        project.lyric_tracks.insert(self.index, self.track)


@dataclass
class SetLyricAudioBindingCommand:
    lyric_track_id: str
    old_audio_track_id: str | None
    new_audio_track_id: str | None
    label: str = "command.bind_lyric_audio"

    @property
    def is_noop(self) -> bool:
        return self.old_audio_track_id == self.new_audio_track_id

    def apply(self, project: Project) -> None:
        lyric = project.find_track(self.lyric_track_id)
        if lyric is None:
            return
        if self.new_audio_track_id is not None:
            audio = project.find_audio_track(self.new_audio_track_id)
            if audio is None or audio.is_group:
                raise ValueError("歌词轨只能绑定叶子音频轨")
        lyric.align_audio_track_id = self.new_audio_track_id

    def undo(self, project: Project) -> None:
        lyric = project.find_track(self.lyric_track_id)
        if lyric is not None:
            lyric.align_audio_track_id = self.old_audio_track_id


@dataclass
class AddAudioTrackCommand:
    track: AudioTrack
    index: int
    label: str = "command.add_audio_track"

    def apply(self, project: Project) -> None:
        project.audio_tracks.insert(self.index, self.track)

    def undo(self, project: Project) -> None:
        if self.track in project.audio_tracks:
            project.audio_tracks.remove(self.track)

    def asset_paths(self) -> set[str]:
        return {self.track.path} if self.track.path else set()


@dataclass
class RemoveAudioTrackCommand:
    track: AudioTrack
    index: int
    removed: list[tuple[int, AudioTrack]] = field(default_factory=list)
    bindings: dict[str, str | None] = field(default_factory=dict)
    label: str = "command.remove_audio_track"

    def apply(self, project: Project) -> None:
        found = project.find_audio_track(self.track.id)
        if found is None:
            return
        if found.is_leaf and found.parent_id is not None:
            parent = project.find_audio_track(found.parent_id)
            if parent is not None and len(project.audio_children(parent.id)) == 1:
                # 子轨是 group 的最后一个成员时，连带移除空 group，避免工程
                # 变成无法通过 save() 校验的中间状态。
                found = parent
        index = project.audio_tracks.index(found)
        subtree = project.audio_subtree(found)
        removed_ids = {item.id for item in subtree}
        self.removed = [(index + offset, item) for offset, item in enumerate(subtree)]
        self.bindings = {
            lyric.id: lyric.align_audio_track_id
            for lyric in project.lyric_tracks
            if lyric.align_audio_track_id in removed_ids
        }
        for lyric in project.lyric_tracks:
            if lyric.id in self.bindings:
                lyric.align_audio_track_id = None
        del project.audio_tracks[index : index + len(subtree)]

    def undo(self, project: Project) -> None:
        for index, track in sorted(self.removed, key=lambda item: item[0]):
            project.audio_tracks.insert(index, track)
        for lyric_id, binding in self.bindings.items():
            lyric = project.find_track(lyric_id)
            if lyric is not None:
                lyric.align_audio_track_id = binding

    def asset_paths(self) -> set[str]:
        return {track.path for _index, track in self.removed if track.path}


@dataclass
class SeparateAudioCommand:
    source_id: str
    children: list[AudioTrack]
    label: str = "command.separate_audio"
    _old_path: str = ""
    _old_duration: float = 0.0
    _old_sample_rate: int = 0
    _old_stem_type: StemType | None = None
    _bindings: dict[str, str | None] = field(default_factory=dict)

    def _source(self, project: Project) -> AudioTrack | None:
        track = project.find_audio_track(self.source_id)
        if track is None or not track.is_leaf or track.parent_id is not None:
            return None
        if not self.children:
            raise ValueError("分离至少需要一个子音轨")
        ids = [child.id for child in self.children]
        if len(ids) != len(set(ids)):
            raise ValueError("分离产生的子音轨 id 重复")
        existing = {track.id for track in project.audio_tracks}
        if any(child_id in existing for child_id in ids):
            raise ValueError("分离产生的子音轨 id 已存在")
        return track

    def apply(self, project: Project) -> None:
        source = self._source(project)
        if source is None:
            raise ValueError("只能分离根音轨")
        self._old_path = source.path
        self._old_duration = source.duration_ms
        self._old_sample_rate = source.sample_rate
        self._old_stem_type = source.stem_type
        index = project.audio_tracks.index(source) + 1
        for offset, child in enumerate(self.children):
            child.parent_id = source.id
            child.is_group = False
            child.offset_ms = source.offset_ms
            child.gain = source.gain
            project.audio_tracks.insert(index + offset, child)
        source.is_group = True
        source.path = ""
        source.duration_ms = 0.0
        source.sample_rate = 0
        source.stem_type = None
        self._bindings = {
            lyric.id: lyric.align_audio_track_id
            for lyric in project.lyric_tracks
            if lyric.align_audio_track_id == source.id
        }
        for lyric in project.lyric_tracks:
            if lyric.id in self._bindings:
                lyric.align_audio_track_id = None

    def undo(self, project: Project) -> None:
        source = project.find_audio_track(self.source_id)
        if source is None:
            return
        for child in self.children:
            if child in project.audio_tracks:
                project.audio_tracks.remove(child)
            child.parent_id = None
        source.is_group = False
        source.path = self._old_path
        source.duration_ms = self._old_duration
        source.sample_rate = self._old_sample_rate
        source.stem_type = self._old_stem_type
        for lyric_id, binding in self._bindings.items():
            lyric = project.find_track(lyric_id)
            if lyric is not None:
                lyric.align_audio_track_id = binding

    def asset_paths(self) -> set[str]:
        return {
            path
            for path in [self._old_path, *(child.path for child in self.children)]
            if path
        }


@dataclass
class UngroupAudioCommand:
    group_id: str
    label: str = "command.ungroup_audio"
    _group: AudioTrack | None = None
    _index: int = 0
    _children: list[AudioTrack] = field(default_factory=list)

    def _group_track(self, project: Project) -> AudioTrack | None:
        track = project.find_audio_track(self.group_id)
        return track if track is not None and track.is_group else None

    def apply(self, project: Project) -> None:
        group = self._group_track(project)
        if group is None:
            return
        self._group = group
        self._index = project.audio_tracks.index(group)
        self._children = list(project.audio_children(group.id))
        for child in project.audio_children(group.id):
            child.parent_id = None
        project.audio_tracks.pop(self._index)

    def undo(self, project: Project) -> None:
        if self._group is None:
            return
        project.audio_tracks.insert(self._index, self._group)
        for child in self._children:
            found = project.find_audio_track(child.id)
            if found is not None:
                found.parent_id = self._group.id


@dataclass
class SetAudioEnabledCommand:
    track_id: str
    old_value: bool
    new_value: bool
    label: str = "command.toggle_audio_enabled"

    @property
    def is_noop(self) -> bool:
        return self.old_value == self.new_value

    def apply(self, project: Project) -> None:
        track = project.find_audio_track(self.track_id)
        if track is not None:
            track.enabled = self.new_value

    def undo(self, project: Project) -> None:
        track = project.find_audio_track(self.track_id)
        if track is not None:
            track.enabled = self.old_value


@dataclass
class SoloAudioCommand:
    target_id: str
    old_values: dict[str, bool]
    new_values: dict[str, bool]
    label: str = "command.solo_audio_track"

    @property
    def is_noop(self) -> bool:
        return self.old_values == self.new_values

    @classmethod
    def build(cls, project: Project, target: AudioTrack) -> SoloAudioCommand:
        old_values = {track.id: track.enabled for track in project.audio_tracks}
        new_values = dict.fromkeys(old_values, False)
        for track in project.audio_subtree(target):
            new_values[track.id] = True
        ancestor = project.find_audio_track(target.parent_id or "")
        while ancestor is not None:
            new_values[ancestor.id] = True
            ancestor = project.find_audio_track(ancestor.parent_id or "")
        return cls(target.id, old_values, new_values)

    def apply(self, project: Project) -> None:
        for track_id, enabled in self.new_values.items():
            track = project.find_audio_track(track_id)
            if track is not None:
                track.enabled = enabled

    def undo(self, project: Project) -> None:
        for track_id, enabled in self.old_values.items():
            track = project.find_audio_track(track_id)
            if track is not None:
                track.enabled = enabled


@dataclass
class MoveTrackCommand:
    kind: TrackKind
    old_index: int
    new_index: int
    label: str = "command.move_track"

    @property
    def is_noop(self) -> bool:
        return self.old_index == self.new_index

    def _move(self, project: Project, old_index: int, new_index: int) -> None:
        if self.kind == "audio":
            if not 0 <= old_index < len(project.audio_tracks):
                return
            track = project.audio_tracks.pop(old_index)
            project.audio_tracks.insert(
                max(0, min(new_index, len(project.audio_tracks))), track
            )
        else:
            if not 0 <= old_index < len(project.lyric_tracks):
                return
            lyric = project.lyric_tracks.pop(old_index)
            project.lyric_tracks.insert(
                max(0, min(new_index, len(project.lyric_tracks))), lyric
            )

    def apply(self, project: Project) -> None:
        self._move(project, self.old_index, self.new_index)

    def undo(self, project: Project) -> None:
        self._move(project, self.new_index, self.old_index)


@dataclass
class ReplaceWordsCommand:
    line_id: str
    old_words: list[Word]
    new_words: list[Word]
    label: str = "command.edit_words"

    @property
    def is_noop(self) -> bool:
        return self.old_words == self.new_words

    def apply(self, project: Project) -> None:
        found = project.find_line(self.line_id)
        if found is not None:
            found[1].words = copy.deepcopy(self.new_words)

    def undo(self, project: Project) -> None:
        found = project.find_line(self.line_id)
        if found is not None:
            found[1].words = copy.deepcopy(self.old_words)


@dataclass
class SetLockedCommand:
    line_id: str
    word_id: str | None
    old_locked: bool
    new_locked: bool
    label: str = "command.toggle_lock"

    @property
    def is_noop(self) -> bool:
        return self.old_locked == self.new_locked

    def _target(self, project: Project) -> LyricLine | Word | None:
        if self.word_id is None:
            found = project.find_line(self.line_id)
            return found[1] if found is not None else None
        found_word = project.find_word(self.line_id, self.word_id)
        return found_word[1] if found_word is not None else None

    def apply(self, project: Project) -> None:
        target = self._target(project)
        if target is not None:
            target.locked = self.new_locked

    def undo(self, project: Project) -> None:
        target = self._target(project)
        if target is not None:
            target.locked = self.old_locked


@dataclass
class SetTrackFlagCommand:
    kind: Literal["lyric"]
    track_id: str
    field: TrackFlag
    old_value: bool
    new_value: bool
    label: str = "command.toggle_track_flag"

    @property
    def is_noop(self) -> bool:
        return self.old_value == self.new_value

    def apply(self, project: Project) -> None:
        track = project.find_track_any(self.kind, self.track_id)
        if track is not None:
            setattr(track, self.field, self.new_value)

    def undo(self, project: Project) -> None:
        track = project.find_track_any(self.kind, self.track_id)
        if track is not None:
            setattr(track, self.field, self.old_value)


@dataclass
class SetTrackHeightCommand:
    kind: TrackKind
    track_id: str
    old_height: float
    new_height: float
    label: str = "command.set_track_height"

    @property
    def is_noop(self) -> bool:
        return self.old_height == self.new_height

    def apply(self, project: Project) -> None:
        track = project.find_track_any(self.kind, self.track_id)
        if track is not None:
            track.height = self.new_height

    def undo(self, project: Project) -> None:
        track = project.find_track_any(self.kind, self.track_id)
        if track is not None:
            track.height = self.old_height


@dataclass
class ShiftLineCommand:
    line_id: str
    old_start_ms: float
    old_end_ms: float
    new_start_ms: float
    new_end_ms: float
    label: str = "command.shift_line"

    @property
    def is_noop(self) -> bool:
        return (
            self.old_start_ms == self.new_start_ms
            and self.old_end_ms == self.new_end_ms
        )

    def apply(self, project: Project) -> None:
        found = project.find_line(self.line_id)
        if found is not None:
            line = found[1]
            delta = self.new_start_ms - self.old_start_ms
            line.start_ms = self.new_start_ms
            line.end_ms = self.new_end_ms
            for word in line.words:
                word.start_ms = max(0.0, word.start_ms + delta)
                word.end_ms = max(word.start_ms + 1.0, word.end_ms + delta)
            if line.words:
                line.start_ms = min(line.start_ms, min(w.start_ms for w in line.words))
                line.end_ms = max(line.end_ms, max(w.end_ms for w in line.words))
            sort_track_lines(found[0])

    def undo(self, project: Project) -> None:
        found = project.find_line(self.line_id)
        if found is not None:
            line = found[1]
            delta = self.old_start_ms - self.new_start_ms
            line.start_ms = self.old_start_ms
            line.end_ms = self.old_end_ms
            for word in line.words:
                word.start_ms = max(0.0, word.start_ms + delta)
                word.end_ms = max(word.start_ms + 1.0, word.end_ms + delta)
            if line.words:
                line.start_ms = min(line.start_ms, min(w.start_ms for w in line.words))
                line.end_ms = max(line.end_ms, max(w.end_ms for w in line.words))
            sort_track_lines(found[0])


@dataclass
class ShiftWordCommand:
    line_id: str
    word_id: str
    old_start_ms: float
    old_end_ms: float
    new_start_ms: float
    new_end_ms: float
    label: str = "command.shift_word"

    @property
    def is_noop(self) -> bool:
        return (
            self.old_start_ms == self.new_start_ms
            and self.old_end_ms == self.new_end_ms
        )

    def apply(self, project: Project) -> None:
        found = project.find_word(self.line_id, self.word_id)
        line = project.find_line(self.line_id)
        if found is not None and line is not None:
            start, end = _clamp_word_boundaries(
                line[1], self.new_start_ms, self.new_end_ms
            )
            found[1].start_ms = start
            found[1].end_ms = end

    def undo(self, project: Project) -> None:
        found = project.find_word(self.line_id, self.word_id)
        if found is not None:
            found[1].start_ms = self.old_start_ms
            found[1].end_ms = self.old_end_ms


@dataclass
class FillNewLyricTrackCommand:
    track: LyricTrack
    index: int
    new_lines: list[LyricLine]
    old_lines: list[LyricLine] = field(default_factory=list)
    label: str = "command.fill_draft"

    def apply(self, project: Project) -> None:
        self.old_lines = copy.deepcopy(self.track.lines)
        self.track.lines = copy.deepcopy(self.new_lines)
        sort_track_lines(self.track)
        project.lyric_tracks.insert(self.index, self.track)

    def undo(self, project: Project) -> None:
        if self.track in project.lyric_tracks:
            project.lyric_tracks.remove(self.track)
        self.track.lines = copy.deepcopy(self.old_lines)


@dataclass
class SetDraftTextCommand:
    track_id: str
    line_id: str
    old_text: str
    new_text: str
    label: str = "command.edit_draft_text"

    @property
    def is_noop(self) -> bool:
        return self.old_text == self.new_text

    def _line(self, project: Project) -> DraftLine | None:
        track = project.find_track(self.track_id)
        if track is None or track.draft is None:
            return None
        return next(
            (line for line in track.draft.lines if line.id == self.line_id), None
        )

    def apply(self, project: Project) -> None:
        line = self._line(project)
        if line is not None:
            line.text = self.new_text

    def undo(self, project: Project) -> None:
        line = self._line(project)
        if line is not None:
            line.text = self.old_text


@dataclass
class SetDraftAnchorCommand:
    track_id: str
    line_id: str
    old_anchor_ms: float | None
    new_anchor_ms: float | None
    label: str = "command.set_draft_anchor"

    @property
    def is_noop(self) -> bool:
        return self.old_anchor_ms == self.new_anchor_ms

    def _line(self, project: Project) -> DraftLine | None:
        track = project.find_track(self.track_id)
        if track is None or track.draft is None:
            return None
        return next(
            (line for line in track.draft.lines if line.id == self.line_id), None
        )

    def apply(self, project: Project) -> None:
        line = self._line(project)
        if line is not None:
            line.anchor_ms = self.new_anchor_ms

    def undo(self, project: Project) -> None:
        line = self._line(project)
        if line is not None:
            line.anchor_ms = self.old_anchor_ms


@dataclass
class SetDraftAnchorsCommand:
    track_id: str
    anchors: list[tuple[str, float | None, float | None]]
    label: str = "command.set_draft_anchors"

    @property
    def is_noop(self) -> bool:
        return all(old == new for _line_id, old, new in self.anchors)

    def _lines(self, project: Project) -> dict[str, DraftLine]:
        track = project.find_track(self.track_id)
        if track is None or track.draft is None:
            return {}
        return {line.id: line for line in track.draft.lines}

    def _require_lines(self, project: Project) -> dict[str, DraftLine]:
        lines = self._lines(project)
        missing = [
            line_id for line_id, _old, _new in self.anchors if line_id not in lines
        ]
        if missing:
            raise ValueError(f"draft line 不存在: {missing}")
        return lines

    def apply(self, project: Project) -> None:
        lines = self._require_lines(project)
        for line_id, _old, new in self.anchors:
            lines[line_id].anchor_ms = new

    def undo(self, project: Project) -> None:
        lines = self._require_lines(project)
        for line_id, old, _new in self.anchors:
            lines[line_id].anchor_ms = old


def draft_to_lyric_lines(draft: TextDraft, *, audio_end_ms: float) -> list[LyricLine]:
    draft.validate()
    if not draft.lines:
        return []
    anchors: list[float] = []
    for line in draft.lines:
        if line.anchor_ms is None:
            raise ValueError("draft 还有未打点的行")
        anchors.append(line.anchor_ms)
    rounded = [round(anchor) for anchor in anchors]
    if len(set(rounded)) != len(rounded):
        raise ValueError("draft 有两个 anchor 落在同一毫秒")
    if anchors != sorted(anchors):
        raise ValueError("draft anchor 顺序与文本行顺序不一致")
    if audio_end_ms > 0 and anchors[-1] > audio_end_ms:
        raise ValueError("draft 最后一个 anchor 超出音频终点")
    result: list[LyricLine] = []
    for index, line in enumerate(draft.lines):
        start = float(line.anchor_ms or 0.0)
        end = (
            float(draft.lines[index + 1].anchor_ms or 0.0)
            if index + 1 < len(draft.lines)
            else max(start + 1.0, audio_end_ms)
        )
        result.append(
            LyricLine(
                id=new_id("line"),
                text=line.text,
                start_ms=start,
                end_ms=max(start + 1.0, end),
                source="manual",
            )
        )
    return result


@dataclass
class ReplaceLinesCommand:
    track_id: str
    old_lines: list[LyricLine]
    new_lines: list[LyricLine]
    label: str = "command.replace_lines"

    def apply(self, project: Project) -> None:
        track = project.find_track(self.track_id)
        if track is not None:
            track.lines = copy.deepcopy(self.new_lines)
            sort_track_lines(track)

    def undo(self, project: Project) -> None:
        track = project.find_track(self.track_id)
        if track is not None:
            track.lines = copy.deepcopy(self.old_lines)
            sort_track_lines(track)


def shift_line_copy(line: LyricLine, delta_ms: float) -> LyricLine:
    """返回整体平移 delta_ms 后的行副本（连同词时间一起平移，并保持非负与有序）。"""
    shifted = copy.deepcopy(line)
    old_start = shifted.start_ms
    new_start = max(0.0, old_start + delta_ms)
    applied = new_start - old_start
    shifted.start_ms = new_start
    shifted.end_ms = max(new_start + 1.0, shifted.end_ms + applied)
    for word in shifted.words:
        word.start_ms = max(0.0, word.start_ms + applied)
        word.end_ms = max(word.start_ms + 1.0, word.end_ms + applied)
    if shifted.words:
        shifted.start_ms = min(shifted.start_ms, min(w.start_ms for w in shifted.words))
        shifted.end_ms = max(shifted.end_ms, max(w.end_ms for w in shifted.words))
    return shifted


@dataclass
class BatchReplaceLinesCommand:
    """多轨原子行替换命令：所有受影响轨道在一次 apply/undo 内同步提交或回滚。"""

    changes: tuple[tuple[str, list[LyricLine], list[LyricLine]], ...]
    label: str = "command.batch_replace_lines"

    @property
    def is_noop(self) -> bool:
        return not self.changes

    def apply(self, project: Project) -> None:
        targets: list[tuple[LyricTrack, list[LyricLine]]] = []
        for track_id, _old_lines, new_lines in self.changes:
            track = project.find_track(track_id)
            if track is None:
                raise ValueError(f"LyricTrack not found: {track_id}")
            targets.append((track, new_lines))
        for track, new_lines in targets:
            track.lines = copy.deepcopy(new_lines)
            sort_track_lines(track)

    def undo(self, project: Project) -> None:
        targets: list[tuple[LyricTrack, list[LyricLine]]] = []
        for track_id, old_lines, _new_lines in self.changes:
            track = project.find_track(track_id)
            if track is None:
                raise ValueError(f"LyricTrack not found: {track_id}")
            targets.append((track, old_lines))
        for track, old_lines in targets:
            track.lines = copy.deepcopy(old_lines)
            sort_track_lines(track)


def touches_lyrics(command: object) -> bool:
    """命令是否改了歌词内容/时间；轨道静音、gain、颜色等不算。"""
    return isinstance(
        command,
        (
            SetLineBoundaryCommand,
            SetWordBoundaryCommand,
            ShiftLineCommand,
            ShiftWordCommand,
            SetLockedCommand,
            ReplaceWordsCommand,
            ReplaceLinesCommand,
            BatchReplaceLinesCommand,
            FillNewLyricTrackCommand,
        ),
    )


class History:
    def __init__(self) -> None:
        self._undo: list[Command] = []
        self._redo: list[Command] = []
        self._saved_depth = 0
        self._forced_dirty = False

    @property
    def dirty(self) -> bool:
        """是否偏离最近一次保存点；撤销回保存点后应重新变干净。"""
        return self._forced_dirty or len(self._undo) != self._saved_depth

    @dirty.setter
    def dirty(self, value: bool) -> None:
        if value:
            self._forced_dirty = True
        else:
            self._saved_depth = len(self._undo)
            self._forced_dirty = False

    def execute(self, command: Command, project: Project) -> bool:
        if getattr(command, "is_noop", False):
            return False
        command.apply(project)
        self._undo.append(command)
        self._redo.clear()
        return True

    def undo(self, project: Project) -> str | None:
        if not self._undo:
            return None
        command = self._undo.pop()
        command.undo(project)
        self._redo.append(command)
        return command.label

    def redo(self, project: Project) -> str | None:
        if not self._redo:
            return None
        command = self._redo.pop()
        command.apply(project)
        self._undo.append(command)
        return command.label

    def mark_dirty(self) -> None:
        """记录一次没有进撤销栈的外部修改（例如替换音频资产）。"""
        self._forced_dirty = True

    def mark_saved(self) -> None:
        self._saved_depth = len(self._undo)
        self._forced_dirty = False

    @property
    def last_command(self) -> Command | None:
        return self._undo[-1] if self._undo else None

    def next_undo(self) -> Command | None:
        return self._undo[-1] if self._undo else None

    def next_redo(self) -> Command | None:
        return self._redo[-1] if self._redo else None

    def referenced_asset_paths(self) -> set[str]:
        paths: set[str] = set()
        for command in [*self._undo, *self._redo]:
            getter = getattr(command, "asset_paths", None)
            if getter is not None:
                paths.update(getter())
        return paths

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)
