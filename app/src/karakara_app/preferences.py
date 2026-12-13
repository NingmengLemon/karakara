"""用户可调的时间轴和编辑偏好。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSettings

DEFAULT_AUTO_PAGE_ANCHOR = 0.35
DEFAULT_NUDGE_STEP_MS = 10.0
DEFAULT_VIEW_TAIL_MS = 5_000.0
DEFAULT_MIN_SPAN_MS = 100.0
DEFAULT_WORD_LOD_MS_PER_PX = 40.0


@dataclass(frozen=True)
class Preferences:
    auto_page_anchor: float = DEFAULT_AUTO_PAGE_ANCHOR
    nudge_step_ms: float = DEFAULT_NUDGE_STEP_MS
    view_tail_ms: float = DEFAULT_VIEW_TAIL_MS
    min_span_ms: float = DEFAULT_MIN_SPAN_MS
    word_lod_ms_per_px: float = DEFAULT_WORD_LOD_MS_PER_PX
    confirm_non_vocal_alignment: bool = True
    tap_key: str = "Return"
    tap_back_key: str = "Backspace"
    tap_fill_key: str = "Ctrl+Return"
    tap_exit_key: str = "Escape"

    @classmethod
    def load(cls, settings: QSettings) -> Preferences:
        return cls(
            auto_page_anchor=_read_float(
                settings,
                "preferences/auto_page_anchor",
                DEFAULT_AUTO_PAGE_ANCHOR,
                0.1,
                0.9,
            ),
            nudge_step_ms=_read_float(
                settings,
                "preferences/nudge_step_ms",
                DEFAULT_NUDGE_STEP_MS,
                1.0,
                500.0,
            ),
            view_tail_ms=_read_float(
                settings,
                "preferences/view_tail_ms",
                DEFAULT_VIEW_TAIL_MS,
                0.0,
                30_000.0,
            ),
            min_span_ms=_read_float(
                settings,
                "preferences/min_span_ms",
                DEFAULT_MIN_SPAN_MS,
                20.0,
                5_000.0,
            ),
            word_lod_ms_per_px=_read_float(
                settings,
                "preferences/word_lod_ms_per_px",
                DEFAULT_WORD_LOD_MS_PER_PX,
                5.0,
                200.0,
            ),
            confirm_non_vocal_alignment=_read_bool(
                settings,
                "preferences/confirm_non_vocal_alignment",
                True,
            ),
            tap_key=_read_str(settings, "preferences/tap_key", "Return"),
            tap_back_key=_read_str(settings, "preferences/tap_back_key", "Backspace"),
            tap_fill_key=_read_str(settings, "preferences/tap_fill_key", "Ctrl+Return"),
            tap_exit_key=_read_str(settings, "preferences/tap_exit_key", "Escape"),
        )

    def save(self, settings: QSettings) -> None:
        settings.setValue("preferences/auto_page_anchor", self.auto_page_anchor)
        settings.setValue("preferences/nudge_step_ms", self.nudge_step_ms)
        settings.setValue("preferences/view_tail_ms", self.view_tail_ms)
        settings.setValue("preferences/min_span_ms", self.min_span_ms)
        settings.setValue("preferences/word_lod_ms_per_px", self.word_lod_ms_per_px)
        settings.setValue(
            "preferences/confirm_non_vocal_alignment",
            self.confirm_non_vocal_alignment,
        )
        settings.setValue("preferences/tap_key", self.tap_key)
        settings.setValue("preferences/tap_back_key", self.tap_back_key)
        settings.setValue("preferences/tap_fill_key", self.tap_fill_key)
        settings.setValue("preferences/tap_exit_key", self.tap_exit_key)


def _read_float(
    settings: QSettings, key: str, default: float, minimum: float, maximum: float
) -> float:
    value = settings.value(key, default)
    if not isinstance(value, (int, float, str)):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _read_bool(settings: QSettings, key: str, default: bool) -> bool:
    value = settings.value(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    if isinstance(value, int):
        return value != 0
    return default


def _read_str(settings: QSettings, key: str, default: str) -> str:
    value = settings.value(key, default)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default
