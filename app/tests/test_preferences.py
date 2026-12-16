from __future__ import annotations

from pathlib import Path

from karakara_app.dialogs.preferences import PreferencesDialog
from karakara_app.preferences import Preferences
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication


def test_preferences_round_trip(tmp_path: Path) -> None:
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    preferences = Preferences(
        auto_page_anchor=0.5,
        nudge_step_ms=25.0,
        view_tail_ms=2_000.0,
        min_span_ms=50.0,
        word_lod_ms_per_px=30.0,
    )

    preferences.save(settings)
    loaded = Preferences.load(settings)

    assert loaded == preferences


def test_preferences_clamp_invalid_values(tmp_path: Path) -> None:
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    settings.setValue("preferences/auto_page_anchor", 2.0)
    settings.setValue("preferences/nudge_step_ms", -5)
    settings.setValue("preferences/view_tail_ms", 99_000)
    settings.setValue("preferences/min_span_ms", 1)
    settings.setValue("preferences/word_lod_ms_per_px", "bad")

    loaded = Preferences.load(settings)

    assert loaded.auto_page_anchor == 0.9
    assert loaded.nudge_step_ms == 1.0
    assert loaded.view_tail_ms == 30_000.0
    assert loaded.min_span_ms == 20.0
    assert loaded.word_lod_ms_per_px == Preferences().word_lod_ms_per_px


def test_preferences_dialog_returns_values(qapp: QApplication) -> None:
    dialog = PreferencesDialog(
        preferences=Preferences(
            auto_page_anchor=0.4,
            nudge_step_ms=20.0,
            engine_executable="C:/tools/karakara-engine.exe",
            demucs_model_dir="D:/models/demucs",
        )
    )

    values = dialog.preferences()

    assert values.auto_page_anchor == 0.4
    assert values.nudge_step_ms == 20.0
    assert values.engine_executable == "C:/tools/karakara-engine.exe"
    assert values.demucs_model_dir == "D:/models/demucs"


def test_preferences_engine_paths_round_trip_and_launch_config(tmp_path: Path) -> None:
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    prefs = Preferences(
        engine_executable="E:/My Tools/karakara-engine.exe",
        demucs_executable="E:/My Tools/karakara-sep-demucs.exe",
        audio_separator_executable="E:/My Tools/karakara-sep-audio-separator.exe",
        aligner_executable="E:/My Tools/karakara-align-hfa.exe",
        demucs_model_dir="E:/Models/demucs",
        audio_separator_model_dir="E:/Models/audio-sep",
        aligner_model_dir="E:/Models/HubertFA",
    )

    prefs.save(settings)
    loaded = Preferences.load(settings)
    assert loaded == prefs

    command, env = loaded.engine_launch_config()
    assert command == ["E:/My Tools/karakara-engine.exe"]
    assert "karakara-sep-demucs.exe" in env["KARAKARA_SEPARATOR_CMD_DEMUCS"]
    assert (
        "karakara-sep-audio-separator.exe"
        in env["KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR"]
    )
    assert "karakara-align-hfa.exe" in env["KARAKARA_ALIGNER_CMD"]
    assert "--port 0" in env["KARAKARA_ALIGNER_CMD"]
    assert env["KARAKARA_DEMUCS_MODEL_DIR"] == "E:/Models/demucs"
    assert env["KARAKARA_AUDIO_SEPARATOR_MODEL_DIR"] == "E:/Models/audio-sep"
    assert env["KARAKARA_ALIGNER_MODEL_DIR"] == "E:/Models/HubertFA"
    assert loaded.configured_model_dir("separator", "demucs") == Path(
        "E:/Models/demucs"
    )
    assert loaded.configured_model_dir("separator", "audio-separator") == Path(
        "E:/Models/audio-sep"
    )
    assert loaded.configured_model_dir("aligner", "hfa") == Path("E:/Models/HubertFA")
