"""用户可调的时间轴和编辑偏好。"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QSettings

DEFAULT_AUTO_PAGE_ANCHOR = 0.35
DEFAULT_NUDGE_STEP_MS = 10.0
DEFAULT_VIEW_TAIL_MS = 5_000.0
DEFAULT_MIN_SPAN_MS = 100.0
DEFAULT_WORD_LOD_MS_PER_PX = 40.0
DEFAULT_SNAP_THRESHOLD_PX = 8.0


@dataclass(frozen=True)
class Preferences:
    auto_page_anchor: float = DEFAULT_AUTO_PAGE_ANCHOR
    nudge_step_ms: float = DEFAULT_NUDGE_STEP_MS
    view_tail_ms: float = DEFAULT_VIEW_TAIL_MS
    min_span_ms: float = DEFAULT_MIN_SPAN_MS
    word_lod_ms_per_px: float = DEFAULT_WORD_LOD_MS_PER_PX
    confirm_non_vocal_alignment: bool = True
    snap_enabled: bool = True
    snap_block_to_playhead: bool = True
    snap_block_to_blocks: bool = True
    snap_playhead_to_blocks: bool = False
    snap_threshold_px: float = DEFAULT_SNAP_THRESHOLD_PX
    tap_key: str = "Return"
    tap_back_key: str = "Backspace"
    tap_fill_key: str = "Ctrl+Return"
    tap_exit_key: str = "Escape"
    engine_executable: str = ""
    demucs_executable: str = ""
    audio_separator_executable: str = ""
    aligner_executable: str = ""
    demucs_model_dir: str = ""
    audio_separator_model_dir: str = ""
    aligner_model_dir: str = ""

    def engine_launch_config(self) -> tuple[list[str] | None, dict[str, str]]:
        """把首选项里的自定义可执行路径和模型目录转成 EngineLauncher 参数。"""
        engine_exe = _clean_path(self.engine_executable)
        demucs_exe = _clean_path(self.demucs_executable)
        audio_sep_exe = _clean_path(self.audio_separator_executable)
        aligner_exe = _clean_path(self.aligner_executable)
        demucs_dir = _clean_path(self.demucs_model_dir)
        audio_sep_dir = _clean_path(self.audio_separator_model_dir)
        aligner_dir = _clean_path(self.aligner_model_dir)

        command = [engine_exe] if engine_exe else None
        env: dict[str, str] = {}
        if demucs_exe:
            env["KARAKARA_SEPARATOR_CMD_DEMUCS"] = _format_cmd(demucs_exe)
        if audio_sep_exe:
            env["KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR"] = _format_cmd(audio_sep_exe)
        if aligner_exe:
            env["KARAKARA_ALIGNER_CMD"] = _format_cmd(aligner_exe, ("--port", "0"))
        if demucs_dir:
            env["KARAKARA_DEMUCS_MODEL_DIR"] = demucs_dir
        if audio_sep_dir:
            env["KARAKARA_AUDIO_SEPARATOR_MODEL_DIR"] = audio_sep_dir
        if aligner_dir:
            env["KARAKARA_ALIGNER_MODEL_DIR"] = aligner_dir
        return command, env

    def configured_model_dir(
        self, capability: Literal["separator", "aligner"], backend: str
    ) -> Path | None:
        raw = ""
        if capability == "separator":
            if backend == "demucs":
                raw = self.demucs_model_dir
            elif backend == "audio-separator":
                raw = self.audio_separator_model_dir
        elif capability == "aligner" and backend == "hfa":
            raw = self.aligner_model_dir
        cleaned = _clean_path(raw)
        return Path(cleaned) if cleaned else None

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
            snap_enabled=_read_bool(settings, "preferences/snap_enabled", True),
            snap_block_to_playhead=_read_bool(
                settings, "preferences/snap_block_to_playhead", True
            ),
            snap_block_to_blocks=_read_bool(
                settings, "preferences/snap_block_to_blocks", True
            ),
            snap_playhead_to_blocks=_read_bool(
                settings, "preferences/snap_playhead_to_blocks", False
            ),
            snap_threshold_px=_read_float(
                settings,
                "preferences/snap_threshold_px",
                DEFAULT_SNAP_THRESHOLD_PX,
                2.0,
                30.0,
            ),
            tap_key=_read_str(settings, "preferences/tap_key", "Return"),
            tap_back_key=_read_str(settings, "preferences/tap_back_key", "Backspace"),
            tap_fill_key=_read_str(settings, "preferences/tap_fill_key", "Ctrl+Return"),
            tap_exit_key=_read_str(settings, "preferences/tap_exit_key", "Escape"),
            engine_executable=_clean_path(
                _read_str(settings, "preferences/engine_executable", "")
            ),
            demucs_executable=_clean_path(
                _read_str(settings, "preferences/demucs_executable", "")
            ),
            audio_separator_executable=_clean_path(
                _read_str(settings, "preferences/audio_separator_executable", "")
            ),
            aligner_executable=_clean_path(
                _read_str(settings, "preferences/aligner_executable", "")
            ),
            demucs_model_dir=_clean_path(
                _read_str(settings, "preferences/demucs_model_dir", "")
            ),
            audio_separator_model_dir=_clean_path(
                _read_str(settings, "preferences/audio_separator_model_dir", "")
            ),
            aligner_model_dir=_clean_path(
                _read_str(settings, "preferences/aligner_model_dir", "")
            ),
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
        settings.setValue("preferences/snap_enabled", self.snap_enabled)
        settings.setValue(
            "preferences/snap_block_to_playhead", self.snap_block_to_playhead
        )
        settings.setValue("preferences/snap_block_to_blocks", self.snap_block_to_blocks)
        settings.setValue(
            "preferences/snap_playhead_to_blocks", self.snap_playhead_to_blocks
        )
        settings.setValue("preferences/snap_threshold_px", self.snap_threshold_px)
        settings.setValue("preferences/tap_key", self.tap_key)
        settings.setValue("preferences/tap_back_key", self.tap_back_key)
        settings.setValue("preferences/tap_fill_key", self.tap_fill_key)
        settings.setValue("preferences/tap_exit_key", self.tap_exit_key)
        settings.setValue("preferences/engine_executable", self.engine_executable)
        settings.setValue("preferences/demucs_executable", self.demucs_executable)
        settings.setValue(
            "preferences/audio_separator_executable",
            self.audio_separator_executable,
        )
        settings.setValue("preferences/aligner_executable", self.aligner_executable)
        settings.setValue("preferences/demucs_model_dir", self.demucs_model_dir)
        settings.setValue(
            "preferences/audio_separator_model_dir",
            self.audio_separator_model_dir,
        )
        settings.setValue("preferences/aligner_model_dir", self.aligner_model_dir)


_MIN_QUOTED_LEN = 2


def clean_path(raw: str) -> str:
    """清理首尾空白及 Windows "复制文件地址" 带入的外层成对引号。"""
    text = raw.strip()
    if len(text) >= _MIN_QUOTED_LEN and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


_clean_path = clean_path


def _format_cmd(executable: str, extra_args: tuple[str, ...] = ()) -> str:
    argv = [executable, *extra_args]
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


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
