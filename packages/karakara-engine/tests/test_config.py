"""``Settings.from_env`` 的默认值、覆盖与非法值处理。"""

from __future__ import annotations

from pathlib import Path

import pytest
from karakara_engine.config import Settings

_ENV_NAMES = (
    "KARAKARA_ENGINE_HOST",
    "KARAKARA_ENGINE_PORT",
    "KARAKARA_TEMP_DIR",
    "KARAKARA_ALIGNER_URL",
    "KARAKARA_CONCURRENCY",
    "KARAKARA_JOB_TTL_S",
    "KARAKARA_MAX_ACTIVE_JOBS",
    "KARAKARA_ALIGNER_TIMEOUT",
    "KARAKARA_ALIGNER_CMD",
    "KARAKARA_ALIGNER_MODEL_DIR",
    "KARAKARA_SEPARATOR_CMD",
    "KARAKARA_SEPARATOR_CMD_DEMUCS",
    "KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR",
    "KARAKARA_DEMUCS_MODEL_DIR",
    "KARAKARA_AUDIO_SEPARATOR_MODEL_DIR",
    "KARAKARA_SEPARATOR_TIMEOUT",
    "KARAKARA_WORKER_IDLE_TTL_S",
    "KARAKARA_SHUTDOWN_GRACE_S",
    "KARAKARA_NODE_HOST",
    "KARAKARA_NODE_PORT",
    "KARAKARA_NODE_TOKEN",
    "KARAKARA_NODE_ALLOWED_HOSTS",
    "KARAKARA_LOG_LEVEL",
    "KARAKARA_LOG_FILE",
)


@pytest.fixture(autouse=True)
def _clear_engine_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults() -> None:
    settings = Settings.from_env()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8790
    assert settings.concurrency == 1
    assert settings.job_ttl_s == 1800.0
    assert settings.max_active_jobs == 16
    assert settings.aligner_timeout_s == 120.0
    assert settings.separator_timeout_s == 900.0
    assert settings.worker_idle_ttl_s == 900.0
    assert settings.shutdown_grace_s == 15.0
    assert settings.node_plane_enabled is False
    assert settings.node_token is None
    assert settings.aligner_url is None
    assert settings.log_file is None
    assert settings.allowed_node_hosts() == {
        "127.0.0.1",
        "localhost",
        "::1",
    }
    assert settings.resolved_temp_dir().name == "karakara-engine"


def test_configured_aligner_host_is_allowed() -> None:
    settings = Settings(aligner_url="http://Other-Host:9000")

    assert "other-host" in settings.allowed_node_hosts()


def test_explicit_allowed_node_hosts_normalize_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KARAKARA_NODE_ALLOWED_HOSTS", "Node.LAN, 10.0.0.5")

    settings = Settings.from_env()

    assert settings.allowed_node_hosts() == {
        "127.0.0.1",
        "localhost",
        "::1",
        "node.lan",
        "10.0.0.5",
    }


def test_env_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("KARAKARA_ENGINE_HOST", "127.0.0.1")
    monkeypatch.setenv("KARAKARA_ENGINE_PORT", "9001")
    monkeypatch.setenv("KARAKARA_TEMP_DIR", str(tmp_path))
    monkeypatch.setenv("KARAKARA_ALIGNER_URL", "http://127.0.0.1:8788")
    monkeypatch.setenv("KARAKARA_CONCURRENCY", "2")
    monkeypatch.setenv("KARAKARA_JOB_TTL_S", "60")
    monkeypatch.setenv("KARAKARA_MAX_ACTIVE_JOBS", "4")
    monkeypatch.setenv("KARAKARA_ALIGNER_TIMEOUT", "0")
    monkeypatch.setenv("KARAKARA_ALIGNER_CMD", "python fake-aligner.py --flag")
    monkeypatch.setenv("KARAKARA_SEPARATOR_CMD", "python fake-separator.py")
    monkeypatch.setenv("KARAKARA_SEPARATOR_TIMEOUT", "300")
    monkeypatch.setenv("KARAKARA_WORKER_IDLE_TTL_S", "42")
    monkeypatch.setenv("KARAKARA_SHUTDOWN_GRACE_S", "7")
    monkeypatch.setenv("KARAKARA_NODE_HOST", "127.0.0.1")
    monkeypatch.setenv("KARAKARA_NODE_PORT", "8791")
    monkeypatch.setenv("KARAKARA_NODE_TOKEN", "secret-token")
    monkeypatch.setenv("KARAKARA_NODE_ALLOWED_HOSTS", "node.lan, 10.0.0.5")
    monkeypatch.setenv("KARAKARA_LOG_LEVEL", "debug")
    monkeypatch.setenv("KARAKARA_LOG_FILE", str(tmp_path / "engine.log"))

    settings = Settings.from_env()

    assert settings.host == "127.0.0.1"
    assert settings.port == 9001
    assert settings.temp_dir == tmp_path
    assert settings.aligner_url == "http://127.0.0.1:8788"
    assert settings.concurrency == 2
    assert settings.job_ttl_s == 60.0
    assert settings.max_active_jobs == 4
    assert settings.aligner_timeout_s == 0.0
    assert settings.aligner_cmd == ("python", "fake-aligner.py", "--flag")
    assert settings.separator_cmd == ("python", "fake-separator.py")
    assert settings.separator_timeout_s == 300.0
    assert settings.worker_idle_ttl_s == 42.0
    assert settings.shutdown_grace_s == 7.0
    assert settings.node_host == "127.0.0.1"
    assert settings.node_port == 8791
    assert settings.node_token == "secret-token"
    assert "node.lan" in settings.allowed_node_hosts()
    assert settings.log_level == "debug"
    assert settings.log_file == str(tmp_path / "engine.log")
    assert settings.resolved_temp_dir() == tmp_path


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("KARAKARA_ENGINE_PORT", "not-a-number"),
        ("KARAKARA_ENGINE_PORT", "70000"),
        ("KARAKARA_CONCURRENCY", "0"),
        ("KARAKARA_JOB_TTL_S", "-1"),
        ("KARAKARA_ENGINE_HOST", "0.0.0.0"),
        ("KARAKARA_NODE_HOST", "127.0.0.1"),
        ("KARAKARA_NODE_PORT", "8791"),
    ],
)
def test_invalid_env_raises(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv(name, value)
    # 节点面的 host/port 必须成对且带 token。
    if name == "KARAKARA_NODE_HOST":
        monkeypatch.delenv("KARAKARA_NODE_PORT", raising=False)
    if name == "KARAKARA_NODE_PORT":
        monkeypatch.delenv("KARAKARA_NODE_HOST", raising=False)
    if name == "KARAKARA_ENGINE_HOST":
        with pytest.raises(ValueError, match="回环"):
            Settings.from_env()
        return

    with pytest.raises(ValueError):
        Settings.from_env()


def test_per_backend_commands_and_model_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    demucs_dir = tmp_path / "demucs models"
    audio_sep_dir = tmp_path / "audio sep models"
    aligner_dir = tmp_path / "hfa models"
    monkeypatch.setenv("KARAKARA_SEPARATOR_CMD", "python fallback.py")
    monkeypatch.setenv(
        "KARAKARA_SEPARATOR_CMD_DEMUCS",
        '"/opt/my tools/karakara-sep-demucs"',
    )
    monkeypatch.setenv("KARAKARA_DEMUCS_MODEL_DIR", str(demucs_dir))
    monkeypatch.setenv("KARAKARA_AUDIO_SEPARATOR_MODEL_DIR", str(audio_sep_dir))
    monkeypatch.setenv("KARAKARA_ALIGNER_MODEL_DIR", str(aligner_dir))

    settings = Settings.from_env()

    assert settings.command_for_separator("demucs") == (
        "/opt/my tools/karakara-sep-demucs",
    )
    assert settings.command_for_separator("audio-separator") == (
        "python",
        "fallback.py",
    )
    assert settings.model_dir_for_separator("demucs") == demucs_dir
    assert settings.model_dir_for_separator("audio-separator") == audio_sep_dir
    assert settings.model_dir_for_aligner("hfa") == aligner_dir


def test_command_env_round_trip_with_spaces_mid_token_quotes_and_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import shlex
    import subprocess

    argv = ["/opt/my tools/worker", "--flag=my value", "--port", "0"]
    formatted = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    monkeypatch.setenv("KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR", formatted)
    monkeypatch.setenv("KARAKARA_SEPARATOR_CMD_DEMUCS", '""')

    settings = Settings.from_env()

    assert settings.command_for_separator("audio-separator") == tuple(argv)
    assert settings.command_for_separator("demucs") is None
