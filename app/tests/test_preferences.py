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
            demucs_executable="C:/tools/karakara-sep-demucs.exe",
            audio_separator_executable="C:/tools/karakara-sep-audio-separator.exe",
            aligner_executable="C:/tools/karakara-align-hfa.exe",
            demucs_model_dir="D:/models/demucs",
            audio_separator_model_dir="D:/models/audio-sep",
            aligner_model_dir="D:/models/HubertFA",
        )
    )
    # 模拟用户直接粘贴 Windows "复制文件地址" 带外层双引号的路径
    dialog.demucs_executable.setText('  "C:/My Tools/karakara-sep-demucs.exe"  ')

    values = dialog.preferences()

    assert values.auto_page_anchor == 0.4
    assert values.nudge_step_ms == 20.0
    assert values.engine_executable == "C:/tools/karakara-engine.exe"
    assert values.demucs_executable == "C:/My Tools/karakara-sep-demucs.exe"
    assert (
        values.audio_separator_executable == "C:/tools/karakara-sep-audio-separator.exe"
    )
    assert values.aligner_executable == "C:/tools/karakara-align-hfa.exe"
    assert values.demucs_model_dir == "D:/models/demucs"
    assert values.audio_separator_model_dir == "D:/models/audio-sep"
    assert values.aligner_model_dir == "D:/models/HubertFA"


def test_preferences_engine_paths_round_trip_and_launch_config(tmp_path: Path) -> None:
    from karakara_runtime.process import split_command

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
    assert split_command(env["KARAKARA_SEPARATOR_CMD_DEMUCS"]) == (
        "E:/My Tools/karakara-sep-demucs.exe",
    )
    assert split_command(env["KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR"]) == (
        "E:/My Tools/karakara-sep-audio-separator.exe",
    )
    assert split_command(env["KARAKARA_ALIGNER_CMD"]) == (
        "E:/My Tools/karakara-align-hfa.exe",
        "--port",
        "0",
    )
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


def test_apply_preferences_updates_launcher_and_guards_owned_engine(
    qapp: QApplication, tmp_path: Path, monkeypatch: object
) -> None:
    import pytest
    from karakara_app.engine.launcher import EngineLauncher, EngineSession
    from karakara_app.ui.main_window import MainWindow
    from PySide6.QtWidgets import QMessageBox

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)
    win = MainWindow()
    try:
        win._settings = QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat)
        win.engine.launcher = EngineLauncher(
            runtime_base=tmp_path / "rt",
            logs_base=tmp_path / "logs",
        )
        shutdown_calls: list[bool] = []
        mp.setattr(win.engine, "shutdown", lambda: shutdown_calls.append(True))

        # 1) 外部 attached 引擎：不提示重启，也不调用 shutdown
        win.engine.session = EngineSession(
            base_url="http://127.0.0.1:8790", owned=False
        )
        prefs1 = Preferences(demucs_model_dir=str(tmp_path / "m1"))
        win._apply_preferences(prefs1)
        assert shutdown_calls == []
        assert win.engine.launcher._runtime_base == tmp_path / "rt"
        assert win.engine.launcher._logs_base == tmp_path / "logs"

        # 2) owned 引擎有活跃任务时：延迟到下次重启，不弹确认框也不停引擎
        win.engine.session = EngineSession(base_url="http://127.0.0.1:8790", owned=True)
        mp.setattr(win.engine, "owned_has_active_jobs", lambda: True)
        asked: list[bool] = []
        mp.setattr(
            QMessageBox,
            "question",
            lambda *_a, **_k: (asked.append(True), QMessageBox.StandardButton.Yes)[1],
        )
        prefs2 = Preferences(demucs_model_dir=str(tmp_path / "m2"))
        win._apply_preferences(prefs2)
        assert asked == []
        assert shutdown_calls == []

        # 3) owned 引擎空闲且用户点 Yes：停止受管引擎以便下次拉起生效
        mp.setattr(win.engine, "owned_has_active_jobs", lambda: False)
        prefs3 = Preferences(demucs_model_dir=str(tmp_path / "m3"))
        win._apply_preferences(prefs3)
        assert asked == [True]
        assert shutdown_calls == [True]
    finally:
        win.close()


def test_separator_models_provider_prefers_live_engine_and_falls_back(
    qapp: QApplication, tmp_path: Path, monkeypatch: object
) -> None:
    import karakara_app.ui.engine_controller as ctrl_mod
    import pytest
    from karakara_app.engine.launcher import EngineSession
    from karakara_app.ui.main_window import MainWindow

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)
    local_dir = tmp_path / "local_demucs"
    local_dir.mkdir()
    (local_dir / "local_bag.yaml").write_text("models: []\n", encoding="utf-8")

    win = MainWindow()
    try:
        win.preferences = Preferences(demucs_model_dir=str(local_dir))
        # 离线时直接扫本地目录
        assert win.engine._separator_models_provider("demucs") == (
            ["local_bag"],
            "local_bag",
        )

        # 已连接 engine 时优先走 GET /v1/models
        class _LiveClient:
            should_fail = False

            def __init__(self, _url: str) -> None:
                pass

            def models(
                self, capability: str, backend: str, *, timeout: float = 10.0
            ) -> dict[str, object]:
                del capability, backend, timeout
                if self.should_fail:
                    raise RuntimeError("boom")
                return {
                    "models": ["remote_model"],
                    "default_model": "remote_model",
                }

            def close(self) -> None:
                pass

        mp.setattr(ctrl_mod, "EngineClient", _LiveClient)
        win.engine.session = EngineSession(base_url="http://127.0.0.1:8790", owned=True)
        assert win.engine._separator_models_provider("demucs") == (
            ["remote_model"],
            "remote_model",
        )

        # 在线查询失败时记录日志并回退本地扫描
        _LiveClient.should_fail = True
        assert win.engine._separator_models_provider("demucs") == (
            ["local_bag"],
            "local_bag",
        )
    finally:
        win.close()
