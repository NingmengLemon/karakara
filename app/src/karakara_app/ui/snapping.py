"""时间轴吸附计算：纯数据、无 Qt 依赖。

按像素阈值把目标时间吸附到播放头或相邻歌词块边界：
- 拖动播放头（受 ``playhead_to_blocks`` 控制）：吸附到行边界，词块 LOD 可见时同时含词边界；
- 拖动单个行边界 / 词边界（受 ``block_to_playhead`` 与 ``block_to_blocks`` 控制）：
  按未夹取的原始光标位置计算吸附距离，且只接受落在合法约束区间内、且不造成同轨行起点冲突的候选点；
- 拖动单个行块体或跨轨多选块体：同时对首尾两个外边界求最近吸附位移，并校验所有被移动行不会与
  同轨静止行产生重复起点。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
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


@dataclass(frozen=True)
class SnapDeltaResult:
    delta_ms: float
    target: SnapTarget | None = None


def _source_rank(source: SnapSource) -> int:
    return 0 if source == "playhead" else 1


def _is_better_hit(
    dist: float,
    candidate: SnapTarget,
    best_dist: float,
    best: SnapTarget | None,
) -> bool:
    if best is None or dist < best_dist - _TIE_EPS_MS:
        return True
    return abs(dist - best_dist) <= _TIE_EPS_MS and _source_rank(
        candidate.source
    ) < _source_rank(best.source)


def _find_best_target(
    raw_ms: float,
    candidates: Iterable[SnapTarget],
    *,
    threshold_ms: float,
    min_ms: float | None = None,
    max_ms: float | None = None,
    accept: Callable[[float], bool] | None = None,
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
        if accept is not None and not accept(t):
            continue
        if _is_better_hit(dist, candidate, best_dist, best):
            best = candidate
            best_dist = dist
    return best


def _collect_line_targets(
    project: Project,
    *,
    exclude_line_ids: frozenset[str] = frozenset(),
    include_words: bool = False,
) -> list[SnapTarget]:
    targets: list[SnapTarget] = []
    for track in project.lyric_tracks:
        for line in track.lines:
            if line.id in exclude_line_ids:
                continue
            targets.append(SnapTarget(line.start_ms, "block"))
            targets.append(SnapTarget(line.end_ms, "block"))
            if include_words:
                for word in line.words:
                    targets.append(SnapTarget(word.start_ms, "block"))
                    targets.append(SnapTarget(word.end_ms, "block"))
    return targets


def _stationary_track_starts(
    project: Project,
    *,
    exclude_line_ids: frozenset[str],
) -> dict[str, tuple[float, ...]]:
    return {
        track.id: tuple(
            line.start_ms for line in track.lines if line.id not in exclude_line_ids
        )
        for track in project.lyric_tracks
    }


def _conflicts_with_starts(
    candidate_start_ms: float,
    existing_starts: Sequence[float],
    tolerance_ms: float,
) -> bool:
    rounded = round(candidate_start_ms)
    return any(
        abs(start - candidate_start_ms) <= tolerance_ms or round(start) == rounded
        for start in existing_starts
    )


def snap_playhead(
    raw_ms: float,
    project: Project,
    *,
    config: SnapConfig,
    ms_per_px: float,
    words_visible: bool,
    bypass: bool = False,
) -> SnapResult:
    """拖动播放头时吸附到行边界（词块 LOD 可见时同时含词边界）。"""
    clamped = max(0.0, raw_ms)
    if bypass or not config.enabled or not config.playhead_to_blocks:
        return SnapResult(clamped, None)
    threshold_ms = config.threshold_px * max(ms_per_px, 0.0)
    candidates = _collect_line_targets(project, include_words=words_visible)
    # 按未夹取的 raw_ms 计算距离，避免向左拖过 0 时仍被靠近 0 的块吸回。
    hit = _find_best_target(raw_ms, candidates, threshold_ms=threshold_ms, min_ms=0.0)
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
    duplicate_tolerance_ms: float = 2.0,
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
                include_words=False,
            )
        )
    same_track_starts = (
        tuple(other.start_ms for other in track.lines if other.id != line.id)
        if edge == "start"
        else ()
    )
    accept = (
        (
            lambda value: (
                not _conflicts_with_starts(
                    value, same_track_starts, duplicate_tolerance_ms
                )
            )
        )
        if same_track_starts
        else None
    )
    hit = _find_best_target(
        raw_ms,
        candidates,
        threshold_ms=threshold_ms,
        min_ms=min_ms,
        max_ms=max_ms,
        accept=accept,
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
    """拖动词边界时吸附到播放头、同行其它词边界、父行边界或其它行/词边界。"""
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
        raw_ms,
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
    anchor_edges_ms: Sequence[float],
    moved_line_starts: Sequence[tuple[str, float]],
    exclude_line_ids: frozenset[str],
    min_delta_ms: float,
    playhead_ms: float,
    config: SnapConfig,
    ms_per_px: float,
    duplicate_tolerance_ms: float = 2.0,
    bypass: bool = False,
) -> SnapDeltaResult:
    """拖动单个行块体或跨轨多选行块体时，按首尾外边界求最近吸附位移。

    Args:
        raw_delta_ms: 未夹取的原始位移（ms）。
        project: 当前工程。
        anchor_edges_ms: 参与吸附对齐的原始外边界时间列表（通常为组起点与组终点）。
        moved_line_starts: 被移动的每条行的 ``(track_id, orig_start_ms)``，用于在接受吸附前
            排除会与同轨静止行产生重复起点的候选位移。
        exclude_line_ids: 正在移动的行 ID 集合，避免块吸附到自己。
        min_delta_ms: 位移下界（防止任何行移到负时间）。
        playhead_ms: 当前播放头位置。
        config: 吸附开关与像素阈值。
        ms_per_px: 当前视窗比例（ms/px）。
        duplicate_tolerance_ms: 同轨重复起点判定容差（ms）。
        bypass: 是否因修饰键（Alt）临时禁用吸附。

    Returns:
        ``SnapDeltaResult(delta_ms, hit_target)``。
    """
    clamped_delta = max(min_delta_ms, raw_delta_ms)
    if (
        bypass
        or not anchor_edges_ms
        or not config.enabled
        or not (config.block_to_playhead or config.block_to_blocks)
    ):
        return SnapDeltaResult(clamped_delta, None)
    threshold_ms = config.threshold_px * max(ms_per_px, 0.0)
    if threshold_ms <= 0.0:
        return SnapDeltaResult(clamped_delta, None)

    candidates: list[SnapTarget] = []
    if config.block_to_playhead:
        candidates.append(SnapTarget(playhead_ms, "playhead"))
    if config.block_to_blocks:
        candidates.extend(
            _collect_line_targets(
                project,
                exclude_line_ids=exclude_line_ids,
                include_words=False,
            )
        )

    stationary_starts = _stationary_track_starts(
        project, exclude_line_ids=exclude_line_ids
    )

    def _delta_valid(candidate_delta: float) -> bool:
        if candidate_delta < min_delta_ms - _TIE_EPS_MS:
            return False
        for track_id, orig_start in moved_line_starts:
            starts = stationary_starts.get(track_id)
            if starts and _conflicts_with_starts(
                orig_start + candidate_delta, starts, duplicate_tolerance_ms
            ):
                return False
        return True

    best_delta: float | None = None
    best_target: SnapTarget | None = None
    best_dist = threshold_ms + _TIE_EPS_MS

    for orig_edge_ms in anchor_edges_ms:
        raw_edge = orig_edge_ms + raw_delta_ms
        min_edge = orig_edge_ms + min_delta_ms
        hit = _find_best_target(
            raw_edge,
            candidates,
            threshold_ms=threshold_ms,
            min_ms=min_edge,
            accept=lambda target_ms, edge=orig_edge_ms: _delta_valid(target_ms - edge),
        )
        if hit is None:
            continue
        snapped_delta = hit.time_ms - orig_edge_ms
        dist = abs(snapped_delta - raw_delta_ms)
        if _is_better_hit(dist, hit, best_dist, best_target):
            best_delta = snapped_delta
            best_target = hit
            best_dist = dist

    if best_target is None or best_delta is None:
        return SnapDeltaResult(clamped_delta, None)
    return SnapDeltaResult(max(min_delta_ms, best_delta), best_target)
