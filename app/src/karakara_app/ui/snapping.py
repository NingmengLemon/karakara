"""时间轴吸附计算：纯数据、无 Qt 依赖。

按像素阈值把目标时间吸附到播放头或相邻歌词块边界：
- 拖动播放头（受 ``playhead_to_blocks`` 控制）：吸附到可见行/词边界；
- 拖动单个行边界 / 词边界（受 ``block_to_playhead`` 与 ``block_to_blocks`` 控制）：
  吸附到播放头或其它块边界，且只接受落在合法约束区间内的候选点；
- 拖动单个行块体或跨轨多选块体：同时对首尾两个外边界求最近吸附位移。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from karakara_app.model import LyricLine, LyricTrack, Project

SnapSource = Literal["playhead", "block"]

_TIE_EPS_MS = 1e-6


@dataclass(frozen=True)
class SnapConfig:
    enabled: bool = True
    block_to_playhead: bool = True
    block_to_blocks: bool = True
    playhead_to_blocks: bool = False
    threshold_px: float = 8.0


@dataclass(frozen=True)
class SnapTarget:
    time_ms: float
    source: SnapSource


@dataclass(frozen=True)
class SnapResult:
    snapped_ms: float
    target: SnapTarget | None = None


def _source_rank(source: SnapSource) -> int:
    return 0 if source == "playhead" else 1


def _find_best_target(
    raw_ms: float,
    candidates: Iterable[SnapTarget],
    *,
    threshold_ms: float,
    min_ms: float | None = None,
    max_ms: float | None = None,
) -> SnapTarget | None:
    if threshold_ms <= 0.0:
        return None
    best: SnapTarget | None = None
    best_dist = threshold_ms + _TIE_EPS_MS
    for candidate in candidates:
        t = candidate.time_ms
        if min_ms is not None and t < min_ms:
            continue
        if max_ms is not None and t > max_ms:
            continue
        dist = abs(t - raw_ms)
        if dist > threshold_ms:
            continue
        if best is None or dist < best_dist - _TIE_EPS_MS:
            best = candidate
            best_dist = dist
        elif abs(dist - best_dist) <= _TIE_EPS_MS and _source_rank(
            candidate.source
        ) < _source_rank(best.source):
            best = candidate
            best_dist = dist
    return best


def _collect_line_targets(
    project: Project,
    *,
    exclude_line_ids: frozenset[str] = frozenset(),
    exclude_same_track_starts_for: str | None = None,
    include_words: bool = False,
) -> list[SnapTarget]:
    targets: list[SnapTarget] = []
    for track in project.lyric_tracks:
        skip_starts = (
            exclude_same_track_starts_for is not None
            and track.id == exclude_same_track_starts_for
        )
        for line in track.lines:
            if line.id in exclude_line_ids:
                continue
            if not skip_starts:
                targets.append(SnapTarget(line.start_ms, "block"))
            targets.append(SnapTarget(line.end_ms, "block"))
            if include_words:
                for word in line.words:
                    targets.append(SnapTarget(word.start_ms, "block"))
                    targets.append(SnapTarget(word.end_ms, "block"))
    return targets


def snap_playhead(
    raw_ms: float,
    project: Project,
    *,
    config: SnapConfig,
    ms_per_px: float,
    words_visible: bool,
    bypass: bool = False,
) -> SnapResult:
    """拖动播放头时吸附到行/词边界。"""
    clamped = max(0.0, raw_ms)
    if bypass or not config.enabled or not config.playhead_to_blocks:
        return SnapResult(clamped, None)
    threshold_ms = config.threshold_px * max(ms_per_px, 0.0)
    candidates = _collect_line_targets(project, include_words=words_visible)
    hit = _find_best_target(clamped, candidates, threshold_ms=threshold_ms, min_ms=0.0)
    if hit is None:
        return SnapResult(clamped, None)
    return SnapResult(hit.time_ms, hit)


def snap_line_boundary(
    raw_ms: float,
    project: Project,
    track: LyricTrack,
    line: LyricLine,
    *,
    edge: Literal["start", "end"],
    playhead_ms: float,
    min_ms: float,
    max_ms: float,
    config: SnapConfig,
    ms_per_px: float,
    bypass: bool = False,
) -> SnapResult:
    """拖动单行左/右边界时吸附到播放头或其它行边界。"""
    clamped = max(min_ms, min(raw_ms, max_ms))
    if (
        bypass
        or not config.enabled
        or not (config.block_to_playhead or config.block_to_blocks)
    ):
        return SnapResult(clamped, None)
    threshold_ms = config.threshold_px * max(ms_per_px, 0.0)
    candidates: list[SnapTarget] = []
    if config.block_to_playhead:
        candidates.append(SnapTarget(playhead_ms, "playhead"))
    if config.block_to_blocks:
        candidates.extend(
            _collect_line_targets(
                project,
                exclude_line_ids=frozenset({line.id}),
                exclude_same_track_starts_for=(track.id if edge == "start" else None),
                include_words=False,
            )
        )
    hit = _find_best_target(
        clamped,
        candidates,
        threshold_ms=threshold_ms,
        min_ms=min_ms,
        max_ms=max_ms,
    )
    if hit is None:
        return SnapResult(clamped, None)
    return SnapResult(hit.time_ms, hit)


def snap_word_boundary(
    raw_ms: float,
    project: Project,
    line: LyricLine,
    word_id: str,
    *,
    playhead_ms: float,
    min_ms: float,
    max_ms: float,
    config: SnapConfig,
    ms_per_px: float,
    words_visible: bool,
    bypass: bool = False,
) -> SnapResult:
    """拖动词边界时吸附到播放头、同行其它词边界、父行边界或其它可见块边界。"""
    clamped = max(min_ms, min(raw_ms, max_ms))
    if (
        bypass
        or not config.enabled
        or not (config.block_to_playhead or config.block_to_blocks)
    ):
        return SnapResult(clamped, None)
    threshold_ms = config.threshold_px * max(ms_per_px, 0.0)
    candidates: list[SnapTarget] = []
    if config.block_to_playhead:
        candidates.append(SnapTarget(playhead_ms, "playhead"))
    if config.block_to_blocks:
        candidates.append(SnapTarget(line.start_ms, "block"))
        candidates.append(SnapTarget(line.end_ms, "block"))
        for word in line.words:
            if word.id == word_id:
                continue
            candidates.append(SnapTarget(word.start_ms, "block"))
            candidates.append(SnapTarget(word.end_ms, "block"))
        candidates.extend(
            _collect_line_targets(
                project,
                exclude_line_ids=frozenset({line.id}),
                include_words=words_visible,
            )
        )
    hit = _find_best_target(
        clamped,
        candidates,
        threshold_ms=threshold_ms,
        min_ms=min_ms,
        max_ms=max_ms,
    )
    if hit is None:
        return SnapResult(clamped, None)
    return SnapResult(hit.time_ms, hit)


def snap_block_delta(
    raw_delta_ms: float,
    project: Project,
    *,
    anchor_edges: Sequence[tuple[float, str | None]],
    exclude_line_ids: frozenset[str],
    min_delta_ms: float,
    playhead_ms: float,
    config: SnapConfig,
    ms_per_px: float,
    bypass: bool = False,
) -> SnapResult:
    """拖动单个行块体或跨轨多选行块体时，按首尾外边界求最近吸附位移。

    Args:
        raw_delta_ms: 未吸附前的原始位移（ms）。
        project: 当前工程。
        anchor_edges: ``(orig_edge_ms, exclude_same_track_starts_for)`` 列表，
            通常为移动组的起点与终点两个外边界。
        exclude_line_ids: 正在移动的行 ID 集合，避免块吸附到自己。
        min_delta_ms: 位移下界（防止任何行移到负时间）。
        playhead_ms: 当前播放头位置。
        config: 吸附开关与像素阈值。
        ms_per_px: 当前视窗比例（ms/px）。
        bypass: 是否因修饰键（Alt）临时禁用吸附。

    Returns:
        ``SnapResult(snapped_delta_ms, hit_target)``。
    """
    clamped_delta = max(min_delta_ms, raw_delta_ms)
    if (
        bypass
        or not anchor_edges
        or not config.enabled
        or not (config.block_to_playhead or config.block_to_blocks)
    ):
        return SnapResult(clamped_delta, None)
    threshold_ms = config.threshold_px * max(ms_per_px, 0.0)
    if threshold_ms <= 0.0:
        return SnapResult(clamped_delta, None)

    best_delta: float | None = None
    best_target: SnapTarget | None = None
    best_dist = threshold_ms + _TIE_EPS_MS

    for orig_edge_ms, skip_track_id in anchor_edges:
        candidates: list[SnapTarget] = []
        if config.block_to_playhead:
            candidates.append(SnapTarget(playhead_ms, "playhead"))
        if config.block_to_blocks:
            candidates.extend(
                _collect_line_targets(
                    project,
                    exclude_line_ids=exclude_line_ids,
                    exclude_same_track_starts_for=skip_track_id,
                    include_words=False,
                )
            )
        raw_edge = orig_edge_ms + clamped_delta
        min_edge = orig_edge_ms + min_delta_ms
        hit = _find_best_target(
            raw_edge,
            candidates,
            threshold_ms=threshold_ms,
            min_ms=min_edge,
        )
        if hit is None:
            continue
        snapped_delta = hit.time_ms - orig_edge_ms
        dist = abs(snapped_delta - clamped_delta)
        if best_target is None or dist < best_dist - _TIE_EPS_MS:
            best_delta = snapped_delta
            best_target = hit
            best_dist = dist
        elif abs(dist - best_dist) <= _TIE_EPS_MS and _source_rank(
            hit.source
        ) < _source_rank(best_target.source):
            best_delta = snapped_delta
            best_target = hit
            best_dist = dist

    if best_target is None or best_delta is None:
        return SnapResult(clamped_delta, None)
    return SnapResult(max(min_delta_ms, best_delta), best_target)
