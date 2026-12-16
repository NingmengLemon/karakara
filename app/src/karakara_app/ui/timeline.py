"""自绘多轨时间轴。

只负责画和收事件：工程数据在 `model`，音频/播放在 `audio`。时间轴按毫秒映射到 x，
缩放只动时间轴，不改轨道高度。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Literal

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from karakara_app.audio import AudioData
from karakara_app.i18n import tr
from karakara_app.model import (
    AudioTrack,
    BatchReplaceLinesCommand,
    History,
    LyricLine,
    LyricTrack,
    Project,
    ReplaceLinesCommand,
    SetAudioEnabledCommand,
    SetLineBoundaryCommand,
    SetTrackFlagCommand,
    SetTrackHeightCommand,
    SetWordBoundaryCommand,
    SoloAudioCommand,
    TrackFlag,
    TrackKind,
    Word,
    shift_line_copy,
)
from karakara_app.preferences import Preferences
from karakara_app.theme import (
    ACCENT,
    BG,
    BUTTON_ACTIVE,
    DARK_TEXT,
    GRID,
    LINE_COLOR,
    LOCKED,
    MUTED,
    PANEL,
    PANEL_ALT,
    PLAYHEAD,
    RULER,
    SELECTED,
    SNAP_GUIDE,
    TEXT,
    default_track_color,
)
from karakara_app.ui.snapping import (
    SnapConfig,
    SnapTarget,
    snap_block_delta,
    snap_line_boundary,
    snap_playhead,
    snap_word_boundary,
)

HEADER_W = 168.0
RULER_H = 30.0
AUDIO_TRACK_H = 110.0
LYRIC_TRACK_H = 180.0
TRACK_GAP = 4.0
TRACK_MIN_H = 80.0
TRACK_MAX_H = 320.0
TRACK_BUTTON_W = 22.0
TRACK_BUTTON_H = 18.0
EDGE_PX = 6.0
DRAG_THRESHOLD_PX = 4.0
MIN_MULTI_DRAG_MS = 0.5
PLAYHEAD_HIT_PX = 8.0
HIT_TOLERANCE_MS = 2.0
RULER_MIN_LABEL_SPACING_PX = 90.0
WAVEFORM_MIN_STEP_MS_PER_PX = 4.0
LINE_LABEL_MIN_WIDTH_PX = 50.0
WORD_LABEL_MIN_WIDTH_PX = 28.0

SelectionKind = Literal["line", "word"]
Edge = Literal["start", "end", "body"]
SelectionKey = tuple[str, str]


@dataclass(frozen=True)
class TrackView:
    kind: Literal["audio", "lyric"]
    index: int
    y: float
    height: float
    name: str
    color: str
    data: AudioTrack | LyricTrack


@dataclass(frozen=True)
class Selection:
    kind: SelectionKind
    track_index: int
    line_id: str
    word_id: str | None = None
    edge: Edge = "body"
    line_ids: tuple[str, ...] = ()


@dataclass
class _Drag:
    selection: Selection
    edge: Literal["start", "end", "body"]
    press_x: float
    old_ms: float
    line_id: str
    word_id: str | None
    old_end_explicit: bool = True
    old_start_ms: float = 0.0
    old_end_ms: float = 0.0
    old_word_spans: tuple[tuple[float, float], ...] = ()
    old_lines: list[LyricLine] | None = None


@dataclass
class _MultiDrag:
    press_x: float
    clicked_key: SelectionKey
    movable_ids: frozenset[str]
    locked_count: int
    min_start_ms: float
    max_end_ms: float = 0.0
    min_start_track_id: str | None = None
    delta_ms: float = 0.0
    moved: bool = False


@dataclass
class _Marquee:
    origin: QPointF
    current: QPointF
    modifiers: Qt.KeyboardModifier
    active: bool = False


@dataclass
class _Pan:
    press_x: float
    view_start: float
    view_end: float


@dataclass
class _TrackResize:
    kind: TrackKind
    track_id: str
    press_y: float
    old_height: float


class TimelineWidget(QWidget):
    selection_changed = Signal(object)
    seek_requested = Signal(float)
    play_toggle_requested = Signal()
    project_edited = Signal()
    status_message = Signal(str)
    track_selected = Signal(object)
    track_properties_requested = Signal(object)
    line_edit_requested = Signal(str)
    word_edit_requested = Signal(str, str)

    def __init__(
        self,
        project: Project,
        history: History,
        audio: AudioData | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.project = project
        self.history = history
        self.audio = audio
        self.audios: dict[str, AudioData] = {}
        self.preferences = Preferences()
        self.auto_page_anchor = self.preferences.auto_page_anchor
        self.view_tail_ms = self.preferences.view_tail_ms
        self.min_span_ms = self.preferences.min_span_ms
        self.word_lod_ms_per_px = self.preferences.word_lod_ms_per_px
        self.view_start_ms = 0.0
        self.view_end_ms = max(
            project.duration_ms() + self.view_tail_ms, self.min_span_ms
        )
        self.playhead_ms = 0.0
        self.selected_keys: list[SelectionKey] = []
        self.selected_line_id: str | None = None
        self.selected_word_id: str | None = None
        self._tracks: list[TrackView] = []
        self._drag: _Drag | None = None
        self._multi_drag: _MultiDrag | None = None
        self._marquee: _Marquee | None = None
        self._pan: _Pan | None = None
        self._track_resize: _TrackResize | None = None
        self._playhead_drag = False
        self._snap_guide: SnapTarget | None = None
        self._solo_audio_id: str | None = None
        self.draft_preview_track_id: str | None = None
        self.draft_preview_lines: list[tuple[float, float, str]] = []
        self.active_track: tuple[TrackKind, int] | None = None
        self.active_track_id: str | None = None
        self.setMinimumHeight(360)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._rebuild_tracks()
        if self.project.lyric_tracks:
            self.active_track = ("lyric", 0)
            self.active_track_id = self.project.lyric_tracks[0].id

    # ---------------------------------------------------------------- geometry
    def _rebuild_tracks(self) -> None:
        tracks: list[TrackView] = []
        y = RULER_H + 4.0
        for index, track in enumerate(self.project.audio_tracks):
            height = max(TRACK_MIN_H, min(TRACK_MAX_H, float(track.height)))
            color = track.color or default_track_color("audio", index)
            tracks.append(
                TrackView("audio", index, y, height, track.name, color, track)
            )
            y += height + TRACK_GAP
        for index, track in enumerate(self.project.lyric_tracks):
            color = track.color or default_track_color("lyric", index)
            height = max(TRACK_MIN_H, min(TRACK_MAX_H, float(track.height)))
            tracks.append(
                TrackView("lyric", index, y, height, track.name, color, track)
            )
            y += height + TRACK_GAP
        self._tracks = tracks
        self.setMinimumHeight(int(max(360, y + 8.0)))

    @property
    def tracks(self) -> list[TrackView]:
        return list(self._tracks)

    def set_draft_preview(
        self, track_id: str | None, lines: list[tuple[float, float, str]]
    ) -> None:
        self.draft_preview_track_id = track_id
        self.draft_preview_lines = list(lines)
        self.update()

    def set_project(self, project: Project) -> None:
        self.project = project
        self.selected_keys = []
        self.selected_line_id = None
        self.selected_word_id = None
        self.playhead_ms = 0.0
        self._snap_guide = None
        self._solo_audio_id = None
        self.active_track = ("lyric", 0) if project.lyric_tracks else None
        self.active_track_id = (
            project.lyric_tracks[0].id if project.lyric_tracks else None
        )
        self._rebuild_tracks()
        self.fit_to_project()
        self._emit_selection()

    def refresh(self) -> None:
        self._rebuild_tracks()
        self._clamp_active_track()
        self._prune_selection()
        self._solo_audio_id = None
        self.update()

    def set_preferences(self, preferences: Preferences) -> None:
        self.preferences = preferences
        self.auto_page_anchor = preferences.auto_page_anchor
        self.view_tail_ms = preferences.view_tail_ms
        self.min_span_ms = preferences.min_span_ms
        self.word_lod_ms_per_px = preferences.word_lod_ms_per_px
        if self.view_end_ms - self.view_start_ms < self.min_span_ms:
            self.view_end_ms = self.view_start_ms + self.min_span_ms
        self.update()

    def _view_duration(self) -> float:
        return max(self.project.duration_ms() + self.view_tail_ms, self.min_span_ms)

    def _clamp_active_track(self) -> None:
        """轨道增删/撤销后，按稳定 id 找回活动轨道，再校正索引。"""
        if self.active_track is None:
            self.active_track_id = None
            return
        kind, index = self.active_track
        tracks = (
            self.project.audio_tracks if kind == "audio" else self.project.lyric_tracks
        )
        if self.active_track_id is not None:
            for position, track in enumerate(tracks):
                if track.id == self.active_track_id:
                    self.active_track = (kind, position)
                    return
        self.active_track_id = None
        if 0 <= index < len(tracks):
            self.active_track_id = tracks[index].id
            return
        if tracks:
            self.active_track = (kind, len(tracks) - 1)
            self.active_track_id = tracks[-1].id
        else:
            self.active_track = None

    def _span(self) -> float:
        return max(self.view_end_ms - self.view_start_ms, self.min_span_ms)

    def _ms_per_px(self) -> float:
        return self._span() / max(self.width() - HEADER_W, 1.0)

    def _words_visible(self) -> bool:
        return self._ms_per_px() <= self.word_lod_ms_per_px

    def _snap_config(self) -> SnapConfig:
        prefs = self.preferences
        return SnapConfig(
            enabled=prefs.snap_enabled,
            block_to_playhead=prefs.snap_block_to_playhead,
            block_to_blocks=prefs.snap_block_to_blocks,
            playhead_to_blocks=prefs.snap_playhead_to_blocks,
            threshold_px=prefs.snap_threshold_px,
        )

    @staticmethod
    def _snap_bypass(event: QMouseEvent) -> bool:
        modifiers = event.modifiers() | QApplication.keyboardModifiers()
        return bool(modifiers & Qt.KeyboardModifier.AltModifier)

    def ms_to_x(self, time_ms: float) -> float:
        return HEADER_W + (time_ms - self.view_start_ms) / self._span() * (
            self.width() - HEADER_W
        )

    def x_to_ms(self, x: float) -> float:
        return (
            self.view_start_ms
            + (x - HEADER_W) / max(self.width() - HEADER_W, 1.0) * self._span()
        )

    def fit_to_project(self) -> None:
        self.view_start_ms = 0.0
        self.view_end_ms = self._view_duration()
        self.update()

    def pan_by(self, delta_ms: float) -> None:
        """把视窗整体向时间轴右侧平移 ``delta_ms``（负值向左）。"""
        duration = self._view_duration()
        span = min(self._span(), duration)
        start = max(0.0, min(self.view_start_ms + delta_ms, duration - span))
        self.view_start_ms = start
        self.view_end_ms = start + span
        self.update()

    def zoom_at(self, x: float, factor: float) -> None:
        self.zoom_around(self.x_to_ms(x), factor)

    def zoom_around(self, anchor_ms: float, factor: float) -> None:
        span = self._span()
        duration = self._view_duration()
        new_span = max(self.min_span_ms, min(duration, span * factor))
        anchor = max(self.view_start_ms, min(anchor_ms, self.view_end_ms))
        ratio = (anchor - self.view_start_ms) / span
        new_start = anchor - ratio * new_span
        new_start = max(0.0, min(new_start, duration - new_span))
        self.view_start_ms = new_start
        self.view_end_ms = new_start + new_span
        self.update()

    def set_playhead(self, position_ms: float, *, ensure_visible: bool = False) -> None:
        position = max(0.0, min(position_ms, self._view_duration()))
        if ensure_visible and self.view_end_ms > self.view_start_ms:
            if position < self.view_start_ms or position > self.view_end_ms:
                span = self.view_end_ms - self.view_start_ms
                self.view_start_ms = max(0.0, position - span * self.auto_page_anchor)
                self.view_end_ms = self.view_start_ms + span
        self.playhead_ms = position
        self.update()

    def _prune_selection(self) -> None:
        valid: list[SelectionKey] = []
        seen: set[SelectionKey] = set()
        for key in self.selected_keys:
            if key in seen:
                continue
            found = self.project.find_line(key[1])
            if found is not None and found[0].id == key[0]:
                valid.append(key)
                seen.add(key)
        self.selected_keys = valid
        valid_ids = {line_id for _track_id, line_id in valid}
        if self.selected_line_id not in valid_ids:
            self.selected_line_id = valid[0][1] if valid else None
            self.selected_word_id = None
        if len(valid) != 1:
            self.selected_word_id = None

    def select_line(self, line_id: str | None) -> None:
        if line_id is None:
            self.clear_selection()
            return
        found = self.project.find_line(line_id)
        if found is None:
            self.clear_selection()
            return
        self.selected_keys = [(found[0].id, line_id)]
        self.selected_line_id = line_id
        self.selected_word_id = None
        self._emit_selection()
        self.update()

    def select_lines(
        self,
        keys: list[SelectionKey],
        *,
        primary_line_id: str | None = None,
    ) -> None:
        valid: list[SelectionKey] = []
        seen: set[SelectionKey] = set()
        for key in keys:
            if key in seen:
                continue
            found = self.project.find_line(key[1])
            if found is not None and found[0].id == key[0]:
                valid.append(key)
                seen.add(key)
        if not valid:
            self.clear_selection()
            return
        self.selected_keys = valid
        valid_ids = {line_id for _track_id, line_id in valid}
        self.selected_line_id = (
            primary_line_id
            if primary_line_id is not None and primary_line_id in valid_ids
            else valid[0][1]
        )
        self.selected_word_id = None
        self._emit_selection()
        self.update()

    def select_word(self, line_id: str, word_id: str | None) -> None:
        found = self.project.find_line(line_id)
        if found is None:
            self.clear_selection()
            return
        self.selected_keys = [(found[0].id, line_id)]
        self.selected_line_id = line_id
        self.selected_word_id = word_id
        self._emit_selection()
        self.update()

    def clear_selection(self) -> None:
        self.selected_keys = []
        self.selected_line_id = None
        self.selected_word_id = None
        self._emit_selection()
        self.update()

    def selected_line_ids(self) -> set[str]:
        return {line_id for _track_id, line_id in self.selected_keys}

    def is_multi_selected(self) -> bool:
        return len(self.selected_keys) > 1

    def selected_lines(self) -> list[tuple[LyricTrack, LyricLine]]:
        self._prune_selection()
        key_set = set(self.selected_keys)
        result: list[tuple[LyricTrack, LyricLine]] = []
        for track in self.project.lyric_tracks:
            for line in track.lines:
                if (track.id, line.id) in key_set:
                    result.append((track, line))
        return result

    def selected_line(self) -> LyricLine | None:
        if self.selected_line_id is None:
            return None
        found = self.project.find_line(self.selected_line_id)
        return found[1] if found is not None else None

    def selected_word(self) -> Word | None:
        if (
            self.selected_line_id is None
            or self.selected_word_id is None
            or self.is_multi_selected()
        ):
            return None
        found = self.project.find_word(self.selected_line_id, self.selected_word_id)
        return found[1] if found is not None else None

    def _emit_selection(self) -> None:
        selection = self._selection_from_ids()
        self.selection_changed.emit(selection)

    def _selection_from_ids(self) -> Selection | None:
        self._prune_selection()
        if self.selected_line_id is None:
            return None
        found = self.project.find_line(self.selected_line_id)
        if found is None:
            return None
        track, _ = found
        track_index = self.project.lyric_tracks.index(track)
        line_ids = tuple(line_id for _track_id, line_id in self.selected_keys)
        return Selection(
            kind="word" if self.selected_word_id and len(line_ids) == 1 else "line",
            track_index=track_index,
            line_id=self.selected_line_id,
            word_id=self.selected_word_id if len(line_ids) == 1 else None,
            line_ids=line_ids,
        )

    def _all_ordered_line_keys(self) -> list[SelectionKey]:
        return [
            (track.id, line.id)
            for track in self.project.lyric_tracks
            for line in track.lines
        ]

    def _marquee_hit_keys(self, rect: QRectF) -> list[SelectionKey]:
        hits: list[SelectionKey] = []
        for track in self._tracks:
            if track.kind != "lyric":
                continue
            lyric_track = self.project.lyric_tracks[track.index]
            for line in lyric_track.lines:
                if line.end_ms < self.view_start_ms or line.start_ms > self.view_end_ms:
                    continue
                x1 = self.ms_to_x(line.start_ms)
                x2 = max(self.ms_to_x(line.end_ms), x1 + 1.0)
                block = QRectF(x1, track.y + 12, x2 - x1, track.height - 24)
                if rect.intersects(block):
                    hits.append((lyric_track.id, line.id))
        return hits

    # ------------------------------------------------------------------ events
    def mousePressEvent(self, event: QMouseEvent) -> None:
        x = event.position().x()
        y = event.position().y()
        if event.button() == Qt.MouseButton.LeftButton and x < HEADER_W:
            header = self._track_header_hit(x, y)
            if header is not None:
                action, track = header
                self.select_track(track.kind, track.index)
                if action in ("enabled", "solo"):
                    if track.kind == "audio":
                        if action == "solo":
                            self._solo_audio_track(track)
                        else:
                            self._toggle_audio_enabled(track)
                    else:
                        self._toggle_track_flag(
                            track, "solo" if action == "solo" else "mute"
                        )
                elif action == "resize":
                    self._track_resize = _TrackResize(
                        kind=track.kind,
                        track_id=str(track.data.id),
                        press_y=y,
                        old_height=float(track.data.height),
                    )
                    self.setCursor(Qt.CursorShape.SizeVerCursor)
            return
        if (
            event.button() == Qt.MouseButton.MiddleButton
            or event.button() == Qt.MouseButton.RightButton
        ):
            self._pan = _Pan(x, self.view_start_ms, self.view_end_ms)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        if y <= RULER_H and x >= HEADER_W:
            self._playhead_drag = True
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            snapped = snap_playhead(
                self.x_to_ms(x),
                self.project,
                config=self._snap_config(),
                ms_per_px=self._ms_per_px(),
                words_visible=self._words_visible(),
                bypass=self._snap_bypass(event),
            )
            self._snap_guide = snapped.target
            self.seek_requested.emit(snapped.snapped_ms)
            self.update()
            return
        hit = self._hit_test(x, y)
        if isinstance(hit, Selection):
            found = self.project.find_line(hit.line_id)
            if found is None:
                return None
            track_index = self.project.lyric_tracks.index(found[0])
            self.select_track("lyric", track_index)
            modifiers = event.modifiers()
            clicked_key: SelectionKey = (found[0].id, hit.line_id)

            if modifiers & Qt.KeyboardModifier.ControlModifier:
                current_keys = list(self.selected_keys)
                if clicked_key in current_keys:
                    current_keys.remove(clicked_key)
                    new_primary = (
                        current_keys[0][1]
                        if self.selected_line_id == hit.line_id and current_keys
                        else self.selected_line_id
                    )
                else:
                    current_keys.append(clicked_key)
                    new_primary = hit.line_id
                self.select_lines(current_keys, primary_line_id=new_primary)
                self.setFocus()
                return None
            if (
                modifiers & Qt.KeyboardModifier.ShiftModifier
                and self.selected_line_id is not None
            ):
                ordered = self._all_ordered_line_keys()
                primary_key = next(
                    (k for k in ordered if k[1] == self.selected_line_id), None
                )
                if primary_key is not None and clicked_key in ordered:
                    a = ordered.index(primary_key)
                    b = ordered.index(clicked_key)
                    lo, hi = (a, b) if a <= b else (b, a)
                    self.select_lines(
                        ordered[lo : hi + 1], primary_line_id=self.selected_line_id
                    )
                    self.setFocus()
                    return None

            if self.is_multi_selected() and clicked_key in self.selected_keys:
                self.setFocus()
                if hit.word_id is None and hit.edge in ("start", "end"):
                    # 边界拖动只对单一主选择开放；多选状态下边界拖动不生效。
                    return None
                selected = self.selected_lines()
                movable_pairs = [
                    (track, item) for track, item in selected if not item.locked
                ]
                movable = [item for _t, item in movable_pairs]
                earliest = min(
                    movable_pairs, key=lambda pair: pair[1].start_ms, default=None
                )
                self._multi_drag = _MultiDrag(
                    press_x=x,
                    clicked_key=clicked_key,
                    movable_ids=frozenset(item.id for item in movable),
                    locked_count=len(selected) - len(movable),
                    min_start_ms=earliest[1].start_ms if earliest is not None else 0.0,
                    max_end_ms=max((item.end_ms for item in movable), default=0.0),
                    min_start_track_id=(
                        earliest[0].id if earliest is not None else None
                    ),
                )
                return None

            if hit.word_id is not None:
                self.select_word(hit.line_id, hit.word_id)
                self.setFocus()
                line = self.selected_line()
                word = self.selected_word()
                if (
                    word is not None
                    and hit.edge in ("start", "end")
                    and not word.locked
                ):
                    old_ms = word.start_ms if hit.edge == "start" else word.end_ms
                    self._drag = _Drag(
                        selection=hit,
                        edge=hit.edge,
                        press_x=x,
                        old_ms=old_ms,
                        line_id=hit.line_id,
                        word_id=hit.word_id,
                        old_end_explicit=line.end_explicit
                        if line is not None
                        else True,
                    )
                return None

            self.select_line(hit.line_id)
            self.setFocus()
            line = self.selected_line()
            if line is not None and hit.edge in ("start", "end"):
                if not line.locked:
                    old_ms = line.start_ms if hit.edge == "start" else line.end_ms
                    self._drag = _Drag(
                        selection=hit,
                        edge=hit.edge,
                        press_x=x,
                        old_ms=old_ms,
                        line_id=hit.line_id,
                        word_id=None,
                        old_end_explicit=line.end_explicit,
                    )
            elif hit.edge == "body" and line is not None and not line.locked:
                self._drag = _Drag(
                    selection=hit,
                    edge="body",
                    press_x=x,
                    old_ms=line.start_ms,
                    line_id=hit.line_id,
                    word_id=None,
                    old_end_explicit=line.end_explicit,
                    old_start_ms=line.start_ms,
                    old_end_ms=line.end_ms,
                    old_word_spans=tuple(
                        (word.start_ms, word.end_ms) for word in line.words
                    ),
                    old_lines=copy.deepcopy(found[0].lines),
                )
            return None

        # 游标交互收口在标尺；轨道空白左键单击清选择、拖动框选，不移动游标。
        self._marquee = _Marquee(
            origin=event.position(),
            current=event.position(),
            modifiers=event.modifiers(),
            active=False,
        )
        self.setFocus()
        return None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().x() < HEADER_W
        ):
            header = self._track_header_hit(event.position().x(), event.position().y())
            if header is not None and header[0] == "select":
                track = header[1]
                self.select_track(track.kind, track.index)
                self.track_properties_requested.emit((track.kind, track.index))
                return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().x() >= HEADER_W
        ):
            hit = self._hit_test(event.position().x(), event.position().y())
            if isinstance(hit, Selection):
                self.select_line(hit.line_id)
                if hit.word_id is not None:
                    self.select_word(hit.line_id, hit.word_id)
                    self.word_edit_requested.emit(hit.line_id, hit.word_id)
                else:
                    self.line_edit_requested.emit(hit.line_id)
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._playhead_drag:
            snapped = snap_playhead(
                self.x_to_ms(event.position().x()),
                self.project,
                config=self._snap_config(),
                ms_per_px=self._ms_per_px(),
                words_visible=self._words_visible(),
                bypass=self._snap_bypass(event),
            )
            self._snap_guide = snapped.target
            self.seek_requested.emit(snapped.snapped_ms)
            self.update()
            return
        if self._marquee is not None:
            self._marquee.current = event.position()
            if (
                not self._marquee.active
                and (self._marquee.current - self._marquee.origin).manhattanLength()
                >= DRAG_THRESHOLD_PX
            ):
                self._marquee.active = True
            if self._marquee.active:
                self.update()
            return
        if self._multi_drag is not None:
            if (
                not self._multi_drag.moved
                and abs(event.position().x() - self._multi_drag.press_x)
                >= DRAG_THRESHOLD_PX
            ):
                self._multi_drag.moved = True
            if self._multi_drag.moved and self._multi_drag.movable_ids:
                raw_delta = (
                    (event.position().x() - self._multi_drag.press_x)
                    / max(self.width() - HEADER_W, 1.0)
                    * self._span()
                )
                snapped = snap_block_delta(
                    raw_delta,
                    self.project,
                    anchor_edges=(
                        (
                            self._multi_drag.min_start_ms,
                            self._multi_drag.min_start_track_id,
                        ),
                        (self._multi_drag.max_end_ms, None),
                    ),
                    exclude_line_ids=self._multi_drag.movable_ids,
                    min_delta_ms=-self._multi_drag.min_start_ms,
                    playhead_ms=self.playhead_ms,
                    config=self._snap_config(),
                    ms_per_px=self._ms_per_px(),
                    bypass=self._snap_bypass(event),
                )
                self._multi_drag.delta_ms = snapped.snapped_ms
                self._snap_guide = snapped.target
                self.update()
            return
        if self._track_resize is not None:
            resize = self._track_resize
            track = self.project.find_track_any(resize.kind, resize.track_id)
            if track is not None:
                height = max(
                    TRACK_MIN_H,
                    min(
                        TRACK_MAX_H,
                        resize.old_height + event.position().y() - resize.press_y,
                    ),
                )
                track.height = height
                self._rebuild_tracks()
                self.update()
            return
        if self._drag is not None:
            delta_ms = (
                (event.position().x() - self._drag.press_x)
                / max(self.width() - HEADER_W, 1.0)
                * self._span()
            )
            bypass = self._snap_bypass(event)
            snap_cfg = self._snap_config()
            ms_per_px = self._ms_per_px()
            if self._drag.edge == "body":
                line = self.project.find_line(self._drag.line_id)
                if line is not None:
                    track, target = line
                    snapped = snap_block_delta(
                        delta_ms,
                        self.project,
                        anchor_edges=(
                            (self._drag.old_start_ms, track.id),
                            (self._drag.old_end_ms, None),
                        ),
                        exclude_line_ids=frozenset({target.id}),
                        min_delta_ms=-self._drag.old_start_ms,
                        playhead_ms=self.playhead_ms,
                        config=snap_cfg,
                        ms_per_px=ms_per_px,
                        bypass=bypass,
                    )
                    applied = snapped.snapped_ms
                    self._snap_guide = snapped.target
                    new_start = max(0.0, self._drag.old_start_ms + applied)
                    target.start_ms = new_start
                    target.end_ms = max(
                        new_start + 1.0, self._drag.old_end_ms + applied
                    )
                    for index, word in enumerate(target.words):
                        if index < len(self._drag.old_word_spans):
                            orig_s, orig_e = self._drag.old_word_spans[index]
                        else:
                            orig_s, orig_e = word.start_ms, word.end_ms
                        word.start_ms = max(0.0, orig_s + applied)
                        word.end_ms = max(word.start_ms + 1.0, orig_e + applied)
                    self.update()
                return
            upper = (
                self._view_duration()
                if self._drag.edge == "end"
                else self.project.duration_ms()
            )
            new_ms = max(0.0, min(self._drag.old_ms + delta_ms, upper))
            line = self.project.find_line(self._drag.line_id)
            if line is not None:
                if self._drag.word_id is not None:
                    found = self.project.find_word(
                        self._drag.line_id, self._drag.word_id
                    )
                    if found is not None:
                        word = found[1]
                        parent_line = line[1]
                        line_start = parent_line.start_ms
                        line_end = parent_line.end_ms
                        if self._drag.edge == "start":
                            min_bound = line_start
                            max_bound = max(
                                min_bound, min(word.end_ms - 1.0, line_end - 1.0)
                            )
                            snapped = snap_word_boundary(
                                new_ms,
                                self.project,
                                parent_line,
                                word.id,
                                playhead_ms=self.playhead_ms,
                                min_ms=min_bound,
                                max_ms=max_bound,
                                config=snap_cfg,
                                ms_per_px=ms_per_px,
                                words_visible=self._words_visible(),
                                bypass=bypass,
                            )
                            word.start_ms = snapped.snapped_ms
                            self._snap_guide = snapped.target
                        else:
                            min_bound = min(line_end, word.start_ms + 1.0)
                            max_bound = max(min_bound, line_end)
                            snapped = snap_word_boundary(
                                new_ms,
                                self.project,
                                parent_line,
                                word.id,
                                playhead_ms=self.playhead_ms,
                                min_ms=min_bound,
                                max_ms=max_bound,
                                config=snap_cfg,
                                ms_per_px=ms_per_px,
                                words_visible=self._words_visible(),
                                bypass=bypass,
                            )
                            word.end_ms = snapped.snapped_ms
                            self._snap_guide = snapped.target
                else:
                    track, target = line
                    if self._drag.edge == "start":
                        max_bound = max(0.0, target.end_ms - 1.0)
                        if target.words:
                            max_bound = min(
                                max_bound,
                                min(word.start_ms for word in target.words),
                            )
                        snapped = snap_line_boundary(
                            new_ms,
                            self.project,
                            track,
                            target,
                            edge="start",
                            playhead_ms=self.playhead_ms,
                            min_ms=0.0,
                            max_ms=max(0.0, max_bound),
                            config=snap_cfg,
                            ms_per_px=ms_per_px,
                            bypass=bypass,
                        )
                        target.start_ms = snapped.snapped_ms
                        self._snap_guide = snapped.target
                    else:
                        min_bound = target.start_ms + 1.0
                        if target.words:
                            min_bound = max(
                                min_bound,
                                max(word.end_ms for word in target.words),
                            )
                        snapped = snap_line_boundary(
                            new_ms,
                            self.project,
                            track,
                            target,
                            edge="end",
                            playhead_ms=self.playhead_ms,
                            min_ms=min_bound,
                            max_ms=max(min_bound, upper),
                            config=snap_cfg,
                            ms_per_px=ms_per_px,
                            bypass=bypass,
                        )
                        target.end_ms = snapped.snapped_ms
                        target.end_explicit = True
                        self._snap_guide = snapped.target
                self.update()
            return
        if self._pan is not None:
            delta_ms = (
                (event.position().x() - self._pan.press_x)
                / max(self.width() - HEADER_W, 1.0)
                * (self._pan.view_end - self._pan.view_start)
            )
            span = self._pan.view_end - self._pan.view_start
            duration = max(self.project.duration_ms(), self.min_span_ms)
            start = max(0.0, min(self._pan.view_start - delta_ms, duration - span))
            self.view_start_ms = start
            self.view_end_ms = start + span
            self.update()
            return
        if event.position().x() < HEADER_W:
            header = self._track_header_hit(event.position().x(), event.position().y())
            if header is None:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            elif header[0] == "resize":
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            elif header[0] in ("enabled", "solo"):
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if (
            event.position().y() <= RULER_H
            and abs(event.position().x() - self.ms_to_x(self.playhead_ms))
            <= PLAYHEAD_HIT_PX
        ):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            return
        hit = self._hit_test(event.position().x(), event.position().y())
        if (
            isinstance(hit, Selection)
            and hit.edge in ("start", "end")
            and not (self.is_multi_selected() and hit.word_id is None)
        ):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._playhead_drag:
            self._playhead_drag = False
            self._snap_guide = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            return
        if self._marquee is not None:
            marquee = self._marquee
            self._marquee = None
            if marquee.active:
                self._finish_marquee(marquee)
            else:
                self.clear_selection()
            self.update()
            return
        if self._multi_drag is not None:
            drag = self._multi_drag
            self._multi_drag = None
            self._snap_guide = None
            self._finish_multi_drag(drag)
            self.update()
            return
        if self._track_resize is not None:
            self._finish_track_resize()
            return
        if self._drag is not None:
            drag = self._drag
            self._drag = None
            self._snap_guide = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            line = self.project.find_line(drag.line_id)
            if line is not None:
                if drag.edge == "body":
                    track, target = line
                    if (
                        target.start_ms == drag.old_start_ms
                        and target.end_ms == drag.old_end_ms
                    ):
                        return
                    if self._line_start_taken(track.lines, target.id, target.start_ms):
                        track.lines = copy.deepcopy(drag.old_lines or [])
                        self.update()
                        self.status_message.emit(tr("status.duplicate_line_start"))
                        return
                    command = ReplaceLinesCommand(
                        track.id,
                        copy.deepcopy(drag.old_lines or []),
                        copy.deepcopy(track.lines),
                        "command.shift_line",
                    )
                    if self.history.execute(command, self.project):
                        self.project_edited.emit()
                        self.status_message.emit(tr(command.label))
                    return
                target: LyricLine | Word = line[1]
                if drag.word_id is not None:
                    found = self.project.find_word(drag.line_id, drag.word_id)
                    if found is not None:
                        target = found[1]
                new_ms = target.start_ms if drag.edge == "start" else target.end_ms
                if drag.word_id is None and drag.edge == "start":
                    found = self.project.find_line(drag.line_id)
                    if found is not None and self._line_start_taken(
                        found[0].lines, drag.line_id, new_ms
                    ):
                        target.start_ms = drag.old_ms
                        self.update()
                        self.status_message.emit(tr("status.duplicate_line_start"))
                        return
                command = (
                    SetWordBoundaryCommand(
                        line_id=drag.line_id,
                        word_id=drag.word_id,
                        field="start_ms" if drag.edge == "start" else "end_ms",
                        old_ms=drag.old_ms,
                        new_ms=new_ms,
                    )
                    if drag.word_id is not None
                    else SetLineBoundaryCommand(
                        line_id=drag.line_id,
                        field="start_ms" if drag.edge == "start" else "end_ms",
                        old_ms=drag.old_ms,
                        new_ms=new_ms,
                        old_end_explicit=drag.old_end_explicit,
                    )
                )
                if self.history.execute(command, self.project):
                    self.project_edited.emit()
                    self.status_message.emit(tr(command.label))
            return
        if self._pan is not None:
            self._pan = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        super().mouseReleaseEvent(event)

    def _marquee_viewport(self) -> QRectF:
        return QRectF(
            HEADER_W,
            RULER_H,
            max(0.0, self.width() - HEADER_W),
            max(0.0, self.height() - RULER_H),
        )

    def _finish_marquee(self, marquee: _Marquee) -> None:
        rect = (
            QRectF(marquee.origin, marquee.current)
            .normalized()
            .intersected(self._marquee_viewport())
        )
        hits = self._marquee_hit_keys(rect) if not rect.isEmpty() else []
        if marquee.modifiers & Qt.KeyboardModifier.ShiftModifier:
            merged = list(self.selected_keys)
            for key in hits:
                if key not in merged:
                    merged.append(key)
            primary = (
                self.selected_line_id
                if self.selected_line_id is not None
                else (hits[0][1] if hits else None)
            )
            self.select_lines(merged, primary_line_id=primary)
        elif marquee.modifiers & Qt.KeyboardModifier.ControlModifier:
            toggled = list(self.selected_keys)
            last_added: str | None = None
            for key in hits:
                if key in toggled:
                    toggled.remove(key)
                else:
                    toggled.append(key)
                    last_added = key[1]
            primary = last_added or (
                self.selected_line_id
                if self.selected_line_id in {k[1] for k in toggled}
                else (toggled[0][1] if toggled else None)
            )
            self.select_lines(toggled, primary_line_id=primary)
        else:
            primary = hits[0][1] if hits else None
            self.select_lines(hits, primary_line_id=primary)
        if len(self.selected_keys) > 1:
            self.status_message.emit(
                tr("status.selected_lines", count=len(self.selected_keys))
            )

    def _finish_multi_drag(self, drag: _MultiDrag) -> None:
        if not drag.moved:
            self.select_line(drag.clicked_key[1])
            return
        if not drag.movable_ids:
            self.status_message.emit(tr("ui.target_locked"))
            return
        if abs(drag.delta_ms) < MIN_MULTI_DRAG_MS:
            return
        changes: list[tuple[str, list[LyricLine], list[LyricLine]]] = []
        for track in self.project.lyric_tracks:
            if not any(line.id in drag.movable_ids for line in track.lines):
                continue
            new_lines = [
                shift_line_copy(line, drag.delta_ms)
                if line.id in drag.movable_ids
                else copy.deepcopy(line)
                for line in track.lines
            ]
            starts = [round(line.start_ms) for line in new_lines]
            if len(starts) != len(set(starts)):
                self.status_message.emit(tr("status.duplicate_line_start"))
                return
            changes.append((track.id, copy.deepcopy(track.lines), new_lines))
        if not changes:
            return
        command = BatchReplaceLinesCommand(tuple(changes), "command.shift_lines")
        if self.history.execute(command, self.project):
            self.project_edited.emit()
            if drag.locked_count:
                self.status_message.emit(
                    tr(
                        "status.shifted_lines_skipped",
                        count=len(drag.movable_ids),
                        skipped=drag.locked_count,
                    )
                )
            else:
                self.status_message.emit(
                    tr("status.shifted_lines", count=len(drag.movable_ids))
                )

    def _toggle_audio_enabled(self, track: TrackView) -> None:
        data = track.data
        if not isinstance(data, AudioTrack):
            return
        command = SetAudioEnabledCommand(data.id, data.enabled, not data.enabled)
        if self.history.execute(command, self.project):
            self._solo_audio_id = None
            self.update()
            self.project_edited.emit()
            self.status_message.emit(tr(command.label))

    def _solo_audio_track(self, track: TrackView) -> None:
        data = track.data
        if not isinstance(data, AudioTrack):
            return
        command = SoloAudioCommand.build(self.project, data)
        if command.is_noop:
            self._solo_audio_id = data.id
            self.update()
            self.status_message.emit(tr(command.label))
            return
        if self.history.execute(command, self.project):
            self._solo_audio_id = data.id
            self.update()
            self.project_edited.emit()
            self.status_message.emit(tr(command.label))

    def _toggle_track_flag(self, track: TrackView, field: TrackFlag) -> None:
        data = track.data
        if not isinstance(data, LyricTrack):
            return
        old_value = bool(getattr(data, field))
        if field == "mute":
            label = (
                "command.hide_lyric_track"
                if not old_value
                else "command.show_lyric_track"
            )
        else:
            label = "command.solo_track" if not old_value else "command.unsolo_track"
        command = SetTrackFlagCommand(
            "lyric",
            str(data.id),
            field,
            old_value,
            not old_value,
            label,
        )
        if self.history.execute(command, self.project):
            self.update()
            self.project_edited.emit()
            self.status_message.emit(tr(command.label))

    def _finish_track_resize(self) -> None:
        resize = self._track_resize
        self._track_resize = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if resize is None:
            return
        track = self.project.find_track_any(resize.kind, resize.track_id)
        if track is None:
            return
        new_height = float(track.height)
        command = SetTrackHeightCommand(
            resize.kind, resize.track_id, resize.old_height, new_height
        )
        if self.history.execute(command, self.project):
            self._rebuild_tracks()
            self.update()
            self.project_edited.emit()
            self.status_message.emit(tr(command.label))

    def wheelEvent(self, event: QWheelEvent) -> None:
        angle = event.angleDelta()
        delta = angle.y() or angle.x()
        if delta == 0:
            pixel = event.pixelDelta()
            delta = pixel.y() or pixel.x()
        if delta == 0:
            return
        modifiers = event.modifiers() | QApplication.keyboardModifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        alt = bool(modifiers & Qt.KeyboardModifier.AltModifier)
        if ctrl or alt:
            factor = 0.8 if delta > 0 else 1.25
            if alt:
                self.zoom_around(self.playhead_ms, factor)
            else:
                self.zoom_at(event.position().x(), factor)
            return
        # 无修饰键默认平移：滚轮向上看更早，向下看更晚。
        self.pan_by(-delta / 120.0 * self._span() * 0.12)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Space:
            self.play_toggle_requested.emit()
        elif key == Qt.Key.Key_Left:
            step = (
                10.0 if event.modifiers() & Qt.KeyboardModifier.AltModifier else 1_000.0
            )
            self.seek_requested.emit(max(0.0, self.playhead_ms - step))
        elif key == Qt.Key.Key_Right:
            step = (
                10.0 if event.modifiers() & Qt.KeyboardModifier.AltModifier else 1_000.0
            )
            self.seek_requested.emit(self.playhead_ms + step)
        elif key == Qt.Key.Key_BracketLeft:
            self._select_relative_line(-1)
        elif key == Qt.Key.Key_BracketRight:
            self._select_relative_line(1)
        elif key == Qt.Key.Key_T:
            self._set_selected_boundary(
                shift=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            )
        elif key == Qt.Key.Key_Escape:
            self.clear_selection()
        elif key == Qt.Key.Key_F:
            self.fit_to_project()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_at(self.width() / 2, 0.8)
        elif key == Qt.Key.Key_Minus:
            self.zoom_at(self.width() / 2, 1.25)
        else:
            super().keyPressEvent(event)

    # --------------------------------------------------------------- selection
    def _set_selected_boundary(self, *, shift: bool) -> None:
        if self.is_multi_selected():
            return
        line = self.selected_line()
        word = self.selected_word()
        target = word if word is not None else line
        if target is None or target.locked:
            return
        field = "end_ms" if shift else "start_ms"
        old_ms = target.end_ms if shift else target.start_ms
        new_ms = self.playhead_ms
        if field == "start_ms":
            new_ms = min(new_ms, max(0.0, target.end_ms - 1.0))
        else:
            new_ms = max(new_ms, target.start_ms + 1.0)
        command = (
            SetWordBoundaryCommand(
                line_id=self.selected_line_id or "",
                word_id=self.selected_word_id or "",
                field=field,
                old_ms=old_ms,
                new_ms=new_ms,
            )
            if word is not None
            else SetLineBoundaryCommand(
                line_id=self.selected_line_id or "",
                field=field,
                old_ms=old_ms,
                new_ms=new_ms,
                old_end_explicit=line.end_explicit if line is not None else True,
            )
        )
        if self.history.execute(command, self.project):
            self.update()
            self.project_edited.emit()
            self.status_message.emit(tr(command.label))

    def _select_relative_line(self, delta: int) -> None:
        lines = self.project.iter_lines()
        if not lines:
            return
        ids = [line.id for line in lines]
        current = self.selected_line_id
        index = ids.index(current) if current in ids else -1
        index = max(0, min(len(ids) - 1, index + delta))
        self.select_line(ids[index])

    # ----------------------------------------------------------------- hit test
    def _track_at(self, y: float) -> TrackView | None:
        for track in self._tracks:
            if track.y <= y < track.y + track.height:
                return track
        return None

    def _hit_test(self, x: float, y: float) -> Selection | float | None:
        if x < HEADER_W:
            return None
        track = self._track_at(y)
        if track is None:
            return self.x_to_ms(x)
        if track.kind == "audio":
            return self.x_to_ms(x)
        lyric_track = self.project.lyric_tracks[track.index]
        time_ms = self.x_to_ms(x)
        for line in lyric_track.lines:
            edge = self._edge_at(x, line.start_ms, line.end_ms)
            if edge == "body" and (
                time_ms < line.start_ms - HIT_TOLERANCE_MS
                or time_ms > line.end_ms + HIT_TOLERANCE_MS
            ):
                continue
            if edge in ("start", "end"):
                return Selection("line", track.index, line.id, None, edge)
            if (
                line.words
                and self._span() / max(self.width() - HEADER_W, 1.0)
                <= self.word_lod_ms_per_px
            ):
                for word in line.words:
                    word_edge = self._edge_at(x, word.start_ms, word.end_ms)
                    if word_edge in ("start", "end") or (
                        word.start_ms - HIT_TOLERANCE_MS
                        <= time_ms
                        <= word.end_ms + HIT_TOLERANCE_MS
                    ):
                        return Selection(
                            "word",
                            track.index,
                            line.id,
                            word.id,
                            word_edge,
                        )
            return Selection("line", track.index, line.id, None, edge)
        return self.x_to_ms(x)

    def _edge_at(self, x: float, start_ms: float, end_ms: float) -> Edge:
        start_x = self.ms_to_x(start_ms)
        end_x = self.ms_to_x(end_ms)
        if abs(x - start_x) <= EDGE_PX:
            return "start"
        if abs(x - end_x) <= EDGE_PX:
            return "end"
        return "body"

    # ------------------------------------------------------------------ painter
    def paintEvent(self, event) -> None:  # noqa: ANN001
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.fillRect(self.rect(), QColor(BG))
        self._paint_ruler(painter)
        for track in self._tracks:
            if track.kind == "audio":
                self._paint_audio_track(painter, track)
            else:
                self._paint_lyric_track(painter, track)
        self._paint_playhead(painter)
        self._paint_snap_guide(painter)
        if self._marquee is not None and self._marquee.active:
            clip = self._marquee_viewport()
            marquee_rect = QRectF(
                self._marquee.origin, self._marquee.current
            ).normalized()
            painter.save()
            painter.setClipRect(clip)
            fill = QColor(ACCENT)
            fill.setAlpha(45)
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(ACCENT), 1.5, Qt.PenStyle.DashLine))
            painter.drawRect(marquee_rect)
            painter.restore()
        painter.end()

    def _paint_ruler(self, painter: QPainter) -> None:
        painter.fillRect(
            QRectF(HEADER_W, 0, self.width() - HEADER_W, RULER_H), QColor(RULER)
        )
        painter.fillRect(QRectF(0, 0, HEADER_W, RULER_H), QColor(PANEL))
        painter.setPen(QPen(QColor(MUTED), 1))
        painter.setFont(QFont("Segoe UI", 8))
        painter.drawText(QRectF(12, 0, HEADER_W - 20, RULER_H), tr("ui.time"))
        span = self._span()
        ms_per_px = span / max(self.width() - HEADER_W, 1.0)
        steps = (1_000, 2_000, 5_000, 10_000, 30_000, 60_000, 120_000, 300_000)
        step = next(
            (
                value
                for value in steps
                if value / ms_per_px >= RULER_MIN_LABEL_SPACING_PX
            ),
            steps[-1],
        )
        first = int(self.view_start_ms // step) * step
        value = first
        while value <= self.view_end_ms:
            x = self.ms_to_x(value)
            if x >= HEADER_W:
                painter.setPen(QPen(QColor(GRID), 1))
                painter.drawLine(QLineF(x, RULER_H, x, self.height()))
                painter.setPen(QPen(QColor(MUTED), 1))
                painter.drawText(QRectF(x + 4, 2, 90, RULER_H - 4), _format_ms(value))
            value += step

    def _track_flags(self, track: TrackView) -> tuple[bool, bool]:
        data = track.data
        if isinstance(data, AudioTrack):
            return data.enabled, data.id == self._solo_audio_id
        return bool(data.mute), bool(data.solo)

    def _track_button_rects(self, track: TrackView) -> dict[str, QRectF]:
        y = track.y + track.height - TRACK_BUTTON_H - 6
        solo_x = HEADER_W - 8 - TRACK_BUTTON_W
        mute_x = solo_x - TRACK_BUTTON_W - 4
        return {
            "enabled": QRectF(mute_x, y, TRACK_BUTTON_W, TRACK_BUTTON_H),
            "solo": QRectF(solo_x, y, TRACK_BUTTON_W, TRACK_BUTTON_H),
        }

    def _track_header_hit(self, x: float, y: float) -> tuple[str, TrackView] | None:
        track = self._track_at(y)
        if track is None:
            return None
        if y >= track.y + track.height - 6:
            return "resize", track
        buttons = self._track_button_rects(track)
        if buttons["enabled"].contains(x, y):
            return "enabled", track
        if buttons["solo"].contains(x, y):
            return "solo", track
        return "select", track

    def select_track(self, kind: TrackKind, index: int) -> None:
        tracks = (
            self.project.audio_tracks if kind == "audio" else self.project.lyric_tracks
        )
        if not 0 <= index < len(tracks):
            return
        self.active_track = (kind, index)
        self.active_track_id = tracks[index].id
        self.track_selected.emit(self.active_track)
        self.update()

    def _line_start_taken(
        self, lines: list[LyricLine], line_id: str, start_ms: float
    ) -> bool:
        # 拖拽位置由像素反算，允许一个像素的量化误差，避免看起来已经对齐却漏判。
        tolerance = max(
            HIT_TOLERANCE_MS,
            self._span() / max(self.width() - HEADER_W, 1.0),
        )
        return any(
            line.id != line_id and abs(line.start_ms - start_ms) <= tolerance
            for line in lines
        )

    def _track_active(self, track: TrackView) -> bool:
        if self.active_track_id is not None:
            return track.data.id == self.active_track_id
        return self.active_track == (track.kind, track.index)

    def _paint_track_header(self, painter: QPainter, track: TrackView) -> None:
        painter.fillRect(QRectF(0, track.y, HEADER_W, track.height), QColor(PANEL))
        painter.fillRect(QRectF(0, track.y, 4, track.height), QColor(track.color))
        if self._track_active(track):
            painter.setPen(QPen(QColor(SELECTED), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(1, track.y + 1, HEADER_W - 2, track.height - 2))
        painter.setPen(QPen(QColor(TEXT), 1))
        painter.setFont(QFont("Segoe UI", 10))
        indent = (
            12 if isinstance(track.data, AudioTrack) and track.data.parent_id else 0
        )
        painter.drawText(
            QRectF(14 + indent, track.y + 8, HEADER_W - 24 - indent, 22),
            Qt.AlignmentFlag.AlignVCenter,
            track.name,
        )
        painter.setPen(QPen(QColor(MUTED), 1))
        painter.setFont(QFont("Segoe UI", 8))
        if isinstance(track.data, AudioTrack):
            if track.data.is_group:
                count = len(self.project.audio_children(track.data.id))
                subtitle = tr("ui.audio_group", count=count)
            elif track.data.stem_type:
                subtitle = f"{tr(f'stem.{track.data.stem_type}')} · {tr('ui.audio')}"
            else:
                subtitle = tr("ui.audio")
        else:
            lyric_track = self.project.lyric_tracks[track.index]
            count = f"{len(lyric_track.lines)} {tr('lines')}"
            subtitle = (
                f"{lyric_track.singer} · {count}" if lyric_track.singer else count
            )
        painter.drawText(
            QRectF(14 + indent, track.y + 30, HEADER_W - 24 - indent, 18), subtitle
        )

        enabled, solo = self._track_flags(track)
        enabled_label = "E" if track.kind == "audio" else "H"
        for name, rect, active in (
            (enabled_label, self._track_button_rects(track)["enabled"], enabled),
            ("S", self._track_button_rects(track)["solo"], solo),
        ):
            painter.setPen(QPen(QColor(SELECTED if active else LINE_COLOR), 1))
            painter.setBrush(QColor(BUTTON_ACTIVE if active else PANEL_ALT))
            painter.drawRoundedRect(rect, 3, 3)
            painter.setPen(QPen(QColor(TEXT if active else MUTED), 1))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, name)

    def _waveform_lines(
        self,
        audio: AudioData,
        *,
        center: float,
        amplitude: float,
        width: int,
        offset_ms: float,
        gain: float = 1.0,
    ) -> list[QLineF]:
        span = self._span()
        ms_per_px = span / max(width, 1)
        step = 2 if ms_per_px > WAVEFORM_MIN_STEP_MS_PER_PX else 1
        if ms_per_px <= audio.bucket_ms:
            # 放大到峰值桶以下时直接读原始采样，画出每个像素内的真实 min/max。
            offsets = np.arange(0, width, dtype=np.float64)
            lines: list[QLineF] = []
            for offset in offsets:
                start_ms = self.view_start_ms - offset_ms + offset * ms_per_px
                first = max(0, int(start_ms / 1000.0 * audio.sample_rate))
                last = max(
                    first + 1,
                    int((start_ms + ms_per_px) / 1000.0 * audio.sample_rate),
                )
                if first >= len(audio.samples):
                    continue
                chunk = audio.samples[first : min(last, len(audio.samples))]
                if chunk.size == 0:
                    continue
                low = float(chunk.min()) * gain
                high = float(chunk.max()) * gain
                x = HEADER_W + offset
                lines.append(
                    QLineF(x, center - high * amplitude, x, center - low * amplitude)
                )
            return lines
        offsets = np.arange(0, width, step, dtype=np.float64)
        times = self.view_start_ms - offset_ms + offsets / max(width, 1) * span
        # 不要按最近的 peak 直接取样：放大后每个像素会落进同一个 10ms 桶，
        # 慢慢平移时波形就会一格一格跳。按峰值桶中心线性插值，位移才是连续的。
        peak_times = (
            np.arange(len(audio.peaks), dtype=np.float64) + 0.5
        ) * audio.bucket_ms
        values = np.interp(
            times,
            peak_times,
            audio.peaks,
            left=0.0,
            right=0.0,
        ).astype(np.float64)
        xs = HEADER_W + offsets
        return [
            QLineF(
                float(x),
                center - value * gain * amplitude,
                float(x),
                center + value * gain * amplitude,
            )
            for x, value in zip(xs, values, strict=True)
        ]

    def _paint_audio_track(self, painter: QPainter, track: TrackView) -> None:
        self._paint_track_header(painter, track)
        rect = QRectF(HEADER_W, track.y, self.width() - HEADER_W, track.height)
        painter.fillRect(rect, QColor(PANEL_ALT))
        painter.setPen(QPen(QColor(GRID), 1))
        painter.drawLine(
            QLineF(
                HEADER_W, track.y + track.height, self.width(), track.y + track.height
            )
        )
        if not isinstance(track.data, AudioTrack):
            return
        if track.data.is_group:
            self._paint_group_waveform(painter, track, rect)
            return
        audio = self.audios.get(track.data.id)
        if audio is None and track.index == 0:
            audio = self.audio
        if audio is None:
            painter.setPen(QPen(QColor(MUTED), 1))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(
                rect, Qt.AlignmentFlag.AlignCenter, tr("ui.no_audio_loaded")
            )
            return
        muted = not self.project.audio_effective_enabled(track.data)
        painter.save()
        painter.setClipRect(rect)
        if muted:
            painter.setOpacity(0.35)
        center = track.y + track.height / 2
        amplitude = track.height / 2 - 12
        lines = self._waveform_lines(
            audio,
            center=center,
            amplitude=amplitude,
            width=int(self.width() - HEADER_W),
            offset_ms=track.data.offset_ms,
            gain=track.data.gain,
        )
        painter.setPen(
            QPen(
                QColor(
                    MUTED
                    if muted
                    else track.color or default_track_color("audio", track.index)
                ),
                1,
            )
        )
        painter.drawLines(lines)
        painter.setPen(QPen(QColor(GRID), 1))
        painter.drawLine(QLineF(HEADER_W, center, self.width(), center))
        painter.restore()

    def _paint_group_waveform(
        self, painter: QPainter, track: TrackView, rect: QRectF
    ) -> None:
        if not isinstance(track.data, AudioTrack):
            return
        children = self.project.audio_children(track.data.id)
        children.sort(key=lambda child: 1 if child.stem_type == "vocals" else 0)
        center = track.y + track.height / 2
        amplitude = track.height / 2 - 12
        width = int(self.width() - HEADER_W)
        loaded = 0
        has_loaded_audio = any(child.id in self.audios for child in children)
        painter.save()
        painter.setClipRect(rect)
        if not track.data.enabled:
            painter.setOpacity(0.35)
        for child in children:
            if not child.enabled:
                continue
            audio = self.audios.get(child.id)
            if audio is None:
                continue
            lines = self._waveform_lines(
                audio,
                center=center,
                amplitude=amplitude,
                width=width,
                offset_ms=child.offset_ms,
                gain=child.gain,
            )
            index = self.project.audio_tracks.index(child)
            color = child.color or default_track_color("audio", index)
            painter.setPen(QPen(QColor(color), 1))
            painter.drawLines(lines)
            loaded += 1
        if loaded == 0:
            painter.setPen(QPen(QColor(MUTED), 1))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignCenter,
                tr("ui.no_enabled_stems")
                if has_loaded_audio
                else tr("ui.no_audio_loaded"),
            )
        else:
            painter.setPen(QPen(QColor(GRID), 1))
            painter.drawLine(QLineF(HEADER_W, center, self.width(), center))
        painter.restore()

    def _paint_lyric_track(self, painter: QPainter, track: TrackView) -> None:
        lyric_track: LyricTrack = self.project.lyric_tracks[track.index]
        self._paint_track_header(painter, track)
        rect = QRectF(HEADER_W, track.y, self.width() - HEADER_W, track.height)
        painter.fillRect(rect, QColor(PANEL_ALT))
        any_solo = any(item.solo for item in self.project.lyric_tracks)
        muted = lyric_track.mute or (any_solo and not lyric_track.solo)
        painter.save()
        painter.setClipRect(rect)
        if muted:
            painter.setOpacity(0.35)
        span = self._span()
        ms_per_px = span / max(self.width() - HEADER_W, 1.0)
        selected_ids = self.selected_line_ids()
        multi_drag = self._multi_drag
        for line in lyric_track.lines:
            drag_delta = (
                multi_drag.delta_ms
                if (
                    multi_drag is not None
                    and multi_drag.moved
                    and line.id in multi_drag.movable_ids
                )
                else 0.0
            )
            draw_start = line.start_ms + drag_delta
            draw_end = line.end_ms + drag_delta
            if draw_end < self.view_start_ms or draw_start > self.view_end_ms:
                continue
            x1 = self.ms_to_x(draw_start)
            x2 = max(self.ms_to_x(draw_end), x1 + 1)
            block = QRectF(x1, track.y + 12, x2 - x1, track.height - 24)
            is_selected = line.id in selected_ids
            is_primary = line.id == self.selected_line_id
            color = QColor(MUTED if muted else track.color)
            color.setAlpha(64 if (is_selected and not is_primary) else 38)
            painter.setPen(QPen(QColor(LINE_COLOR), 1))
            painter.setBrush(color)
            painter.drawRoundedRect(block, 3, 3)
            if is_selected:
                if line.locked:
                    painter.setPen(QPen(QColor(LOCKED), 2))
                elif is_primary:
                    painter.setPen(QPen(QColor(SELECTED), 2))
                else:
                    painter.setPen(QPen(QColor(ACCENT), 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(block, 3, 3)
            if x2 - x1 > LINE_LABEL_MIN_WIDTH_PX:
                painter.setPen(QPen(QColor(MUTED if muted else TEXT), 1))
                painter.setFont(QFont("Segoe UI", 9))
                flags = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                text_rect = block.adjusted(5, 0, -5, 0)
                # 行级 LOD 用整块高度；词块出现后只占顶部文字条，避免压到词条。
                if line.words and ms_per_px <= self.word_lod_ms_per_px:
                    text_rect.setHeight(min(34.0, block.height()))
                flags |= int(Qt.TextFlag.TextWordWrap)
                painter.drawText(text_rect, flags, line.text)
            if ms_per_px <= self.word_lod_ms_per_px:
                for word in line.words:
                    wx1 = self.ms_to_x(word.start_ms + drag_delta)
                    wx2 = max(self.ms_to_x(word.end_ms + drag_delta), wx1 + 1)
                    word_rect = QRectF(wx1 + 1, track.y + 44, max(wx2 - wx1 - 2, 1), 58)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(MUTED if muted else track.color))
                    painter.drawRoundedRect(word_rect, 2, 2)
                    if word.id == self.selected_word_id:
                        painter.setPen(QPen(QColor(SELECTED), 2))
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRoundedRect(word_rect, 2, 2)
                    if word_rect.width() > WORD_LABEL_MIN_WIDTH_PX:
                        painter.setPen(QPen(QColor(DARK_TEXT), 1))
                        painter.setFont(QFont("Segoe UI", 8))
                        painter.drawText(
                            word_rect.adjusted(3, 0, -3, 0),
                            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                            word.text,
                        )
        if lyric_track.id == self.draft_preview_track_id:
            painter.setBrush(QColor(track.color))
            painter.setOpacity(0.18)
            painter.setPen(QPen(QColor(track.color), 1, Qt.PenStyle.DashLine))
            for start_ms, end_ms, text in self.draft_preview_lines:
                if end_ms < self.view_start_ms or start_ms > self.view_end_ms:
                    continue
                x1 = self.ms_to_x(start_ms)
                x2 = max(self.ms_to_x(end_ms), x1 + 1)
                block = QRectF(x1, track.y + 12, x2 - x1, track.height - 24)
                painter.drawRoundedRect(block, 3, 3)
                if x2 - x1 > LINE_LABEL_MIN_WIDTH_PX:
                    painter.setPen(QPen(QColor(TEXT), 1))
                    painter.setFont(QFont("Segoe UI", 9))
                    painter.drawText(
                        block.adjusted(5, 0, -5, 0),
                        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                        text,
                    )
                    painter.setPen(QPen(QColor(track.color), 1, Qt.PenStyle.DashLine))
        painter.restore()

    def _paint_playhead(self, painter: QPainter) -> None:
        x = self.ms_to_x(self.playhead_ms)
        if x < HEADER_W:
            return
        painter.setPen(QPen(QColor(PLAYHEAD), 2))
        painter.drawLine(QLineF(x, 0, x, self.height()))
        painter.setBrush(QColor(PLAYHEAD))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(x - 5, 0),
                    QPointF(x + 5, 0),
                    QPointF(x, 7),
                ]
            )
        )

    def _paint_snap_guide(self, painter: QPainter) -> None:
        guide = self._snap_guide
        if guide is None:
            return
        x = self.ms_to_x(guide.time_ms)
        if x < HEADER_W or x > self.width():
            return
        painter.save()
        color = QColor(SNAP_GUIDE)
        painter.setPen(QPen(color, 1.5, Qt.PenStyle.DashLine))
        painter.drawLine(QLineF(x, RULER_H, x, self.height()))
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        cy = RULER_H - 5.0
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(x, cy - 4.0),
                    QPointF(x + 4.0, cy),
                    QPointF(x, cy + 4.0),
                    QPointF(x - 4.0, cy),
                ]
            )
        )
        painter.restore()


def _format_ms(value: float) -> str:
    value = max(0, round(value))
    minutes, remainder = divmod(value, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"
