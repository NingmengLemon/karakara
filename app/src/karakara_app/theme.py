"""应用配色与轨道默认色。"""

from __future__ import annotations

BG = "#111318"
PANEL = "#181c22"
PANEL_ALT = "#141920"
RULER = "#2a3038"
GRID = "#252b34"
TEXT = "#e8e8e8"
MUTED = "#8b93a1"
PLAYHEAD = "#ffd166"
SNAP_GUIDE = "#38d9a9"
SELECTED = "#ffffff"
LINE_COLOR = "#3b4656"
BUTTON_ACTIVE = "#314052"
ACCENT = "#ffd166"
LOCKED = "#f39c12"
WORD_ACTIVE = "#4aa3ff"
DARK_TEXT = "#081018"
TOOLTIP_BG = "#2a3038"
TOOLTIP_BORDER = "#3b4656"
HIGHLIGHT = "#2f6fae"

WORD_COLORS = ("#4aa3ff", "#7bd88f", "#f78fb3", "#c792ea")
AUDIO_COLOR = "#4aa3ff"


def default_track_color(kind: str, index: int) -> str:
    if kind == "audio":
        return AUDIO_COLOR
    return WORD_COLORS[index % len(WORD_COLORS)]
