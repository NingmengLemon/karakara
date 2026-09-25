"""TextGrid → 行文本的单元。

上游导出的 TextGrid 里，``words`` 层的非静音区间按**输入顺序**对应送进去的音节序列，
这里把它聚合回 G2P 片段。解析是自己写的（几十行正则），因此不依赖 textgrid 包，
也就能在没有那个包的环境里测。
"""

from __future__ import annotations

import re
from pathlib import Path

from karakara_align_hfa.languages import G2PChunk


def parse_textgrid(path: Path) -> dict[str, list[tuple[float, float, str]]]:
    """极简 TextGrid 读取：``{tier: [(xmin_s, xmax_s, text)]}``。"""
    text = path.read_text(encoding="utf-8")
    tiers: dict[str, list[tuple[float, float, str]]] = {}
    for block in re.split(r"item \[\d+\]:", text)[1:]:
        name = re.search(r'name = "([^"]+)"', block)
        if not name:
            continue
        intervals: list[tuple[float, float, str]] = []
        for item in re.split(r"intervals \[\d+\]:", block)[1:]:
            xmin = re.search(r"xmin = ([\d.eE+-]+)", item)
            xmax = re.search(r"xmax = ([\d.eE+-]+)", item)
            label = re.search(r'text = "(.*)"', item)
            if xmin and xmax:
                intervals.append(
                    (
                        float(xmin.group(1)),
                        float(xmax.group(1)),
                        label.group(1) if label else "",
                    )
                )
        tiers[name.group(1)] = intervals
    return tiers


def build_units(
    chunks: list[G2PChunk], tiers: dict[str, list[tuple[float, float, str]]]
) -> list[tuple[str, float, float]]:
    """把音节/モーラ的时间按顺序聚合回 G2P 片段，返回 ``(原文片段, 起点ms, 终点ms)``。

    TextGrid 的 words 层里，非静音（``SP``/``AP``/``EP``）区间按**输入顺序**对应 `.lab`
    里送进去的音节序列，所以这里用「按顺序消耗」的方式把音节归回片段——多音节的片段
    （``空`` = ``so``+``ra``）拿到覆盖全部音节的跨度。
    """
    words = [
        (xmin * 1000, xmax * 1000, label)
        for xmin, xmax, label in tiers.get("words", [])
        if label not in {"SP", "AP", "EP", "sil", ""}
    ]
    units: list[tuple[str, float, float]] = []
    cursor = 0
    for chunk in chunks:
        wanted = len(chunk.syllables)
        taken = words[cursor : cursor + wanted]
        cursor += wanted
        if not taken:
            continue
        units.append((chunk.text, taken[0][0], taken[-1][1]))
    return units
