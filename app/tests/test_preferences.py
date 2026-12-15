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
        preferences=Preferences(auto_page_anchor=0.4, nudge_step_ms=20.0)
    )

    values = dialog.preferences()

    assert values.auto_page_anchor == 0.4
    assert values.nudge_step_ms == 20.0
