"""对齐器输出的后处理：零长度词的统计、细分与合并依据。

**零长度词从哪来**：对齐器把相邻两个边界量化到同一帧时，单元的真实时长短于一帧，
``start == end``。HubertFA 的帧移是 **10ms**，输出又是对整段的连续划分（静音/呼吸
也占区间），实测日文只有 **1.9%**；但产物规范（不出现重复时间标签）与逐行降级路径
仍然需要这套处理。历史对照见 ``docs/records/2026-09-18-aligner-choice-and-stability.md``。

零长度单元在产物里的表现是「与前一个标签完全重复的标签」，播放器无法单独高亮它。
本模块负责两件事：

* :func:`count_zero_length` / :class:`ZeroLengthStats`（含 ``ratio``）—— 把它作为
  **质量信号**报出来；
* :func:`refine_collapsed_words` —— **可选**的细分：把折叠段摊进它**后面**的空隙，
  且**绝不改动任何被模型报告过的边界**（对应 ``--refine-collapsed-words``）。
"""

from __future__ import annotations

from dataclasses import dataclass

from karakara_core.aligner.abc import AlignedWord

#: 零长度占比超过这个值就告警。HFA 正常只有 1.9%，所以这条线更像是「后端在这首歌上
#: 塌了」的兜底信号，而不是质量门槛。
DEGENERATE_RATIO_WARN = 0.30

#: 细分时给每个折叠单元的最小长度（ms）。取 1 是因为这是**推断值**，
#: 再往下取整就变成 0 了，没有意义。
MIN_REFINED_MS = 1


@dataclass(frozen=True)
class ZeroLengthStats:
    """一次对齐（通常是一整首歌）的零长度统计。"""

    units: int = 0
    zero_length: int = 0
    refined: int = 0

    @property
    def ratio(self) -> float:
        """零长度单元占全部单元的比例。"""
        return self.zero_length / self.units if self.units else 0.0

    def merged_with(self, other: ZeroLengthStats) -> ZeroLengthStats:
        return ZeroLengthStats(
            units=self.units + other.units,
            zero_length=self.zero_length + other.zero_length,
            refined=self.refined + other.refined,
        )


def count_zero_length(words: list[AlignedWord]) -> ZeroLengthStats:
    """统计一批对齐单元里的零长度数量。"""
    units = sum(1 for word in words if word.position is not None)
    zero = sum(
        1
        for word in words
        if word.position is not None and word.position[0] == word.position[1]
    )
    return ZeroLengthStats(units=units, zero_length=zero)


def _median_positive_duration(words: list[AlignedWord]) -> int | None:
    """这一批单元里"正常"跨度的中位数，用作细分时的时长上限。"""
    durations = sorted(
        end - start
        for word in words
        if word.position is not None and word.position[1] > word.position[0]
        for start, end in (word.position,)
    )
    if not durations:
        return None
    return durations[len(durations) // 2]


def refine_collapsed_words(
    words: list[AlignedWord],
    *,
    total_ms: float,
    max_duration_ms: int | None = None,
) -> tuple[list[AlignedWord], int]:
    """把零长度（折叠）单元摊进它**后面**的空隙里，返回 ``(新列表, 被细分的数量)``。

    三条不变量：

    1. **不改动任何被模型报告过的边界。** 只给折叠单元分配它们原本拿不到的时长，
       借的是"折叠段之后到下一个正常单元起点"之间的空闲区间（行末折叠段则借到整段末尾）。
    2. **不越过下一个正常单元的起点。** 借不到（空隙为 0）就原样返回，交给上游合并。
    3. **不摊出比这一行典型单元还长的时长**：每个折叠单元的上限取本行正常跨度的
      中位数（可用 ``max_duration_ms`` 覆盖），总预算按单元文本长度加权分配。

    Args:
        words: 对齐器返回的单元列表（时间相对于本段起点，单位 ms）。
        total_ms: 本段的长度，用于给行末的折叠段划定可用区间。
        max_duration_ms: 单个折叠单元的时长上限；``None`` 时取本行正常跨度的中位数。

    Returns:
        新的单元列表与其中被细分的数量。**没有可用空隙的折叠段原样保留**。
    """
    out: list[AlignedWord] = []
    refined = 0
    cap = (
        max_duration_ms
        if max_duration_ms is not None
        else _median_positive_duration(words)
    )
    if cap is None:
        # 整行没有任何正常单元可作参照，不能拿整段窗口当预算。
        return words, 0
    index = 0
    total = len(words)

    while index < total:
        word = words[index]
        position = word.position
        if position is None or position[0] != position[1]:
            out.append(word)
            index += 1
            continue

        # 收集连续的折叠段 [index, end)
        end = index
        while end < total:
            candidate = words[end].position
            if candidate is None or candidate[0] != candidate[1]:
                break
            end += 1
        run = end - index
        start_ms = position[0]

        # 可用空隙：段后第一个"正常单元"的起点，没有就用本段末尾
        limit_ms = float(total_ms)
        for later in range(end, total):
            later_position = words[later].position
            if later_position is not None and later_position[1] > later_position[0]:
                limit_ms = float(later_position[0])
                break

        available = limit_ms - start_ms
        if available < run * MIN_REFINED_MS:
            # 没有空隙可分——保持折叠，让上层把它并进相邻单元
            out.extend(words[index:end])
            index = end
            continue

        budget = available
        if cap is not None:
            budget = min(budget, float(cap) * run)

        weights = [max(1, len(item.word)) for item in words[index:end]]
        total_weight = sum(weights)
        cursor = float(start_ms)
        for offset, item in enumerate(words[index:end]):
            share = budget * weights[offset] / total_weight
            segment_start = int(cursor)
            cursor = min(limit_ms, cursor + max(MIN_REFINED_MS, share))
            segment_end = int(cursor)
            if offset == len(weights) - 1:
                segment_end = max(segment_end, segment_start + MIN_REFINED_MS)
            out.append(
                AlignedWord(word=item.word, position=(segment_start, segment_end))
            )
            refined += 1
        index = end

    return out, refined
