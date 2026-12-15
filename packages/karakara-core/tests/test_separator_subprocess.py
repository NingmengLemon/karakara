"""`SubprocessStemSeparator` 的 HTTP 节点客户端与生命周期测试。

用只依赖标准库的假 HTTP 节点，而不是真 Demucs：握手、上传、产物下载、超时与
进程清理都能在没有 torch、没有 GPU 的机器上验证。
"""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pytest
from karakara_core.adapters import SubprocessStemSeparator
from karakara_core.backends import SEPARATOR_BACKENDS
from karakara_core.compute.errors import (
    ComputeTimeout,
    ExecutableMissing,
    InvalidRequest,
    NodeExited,
    RequestFailed,
    StartError,
    Stopped,
)
from karakara_runtime.logging import setup_logging
from karakara_runtime.paths import REPO_ROOT, venv_script_path

FAKE_NODE = REPO_ROOT / "tests" / "support" / "fake_http_node.py"
VOCALS = "vocals"


@pytest.fixture
def audio(tmp_path: Path) -> Path:
    path = tmp_path / "source.wav"
    path.write_bytes(b"fake-audio-bytes")
    return path


def node_command(*args: str) -> list[str]:
    return [
        sys.executable,
        str(FAKE_NODE),
        "--capability",
        "separator",
        *args,
    ]


def test_separate_returns_readable_stem_paths(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(node_command())
    try:
        stems = separator.separate(audio, tmp_path / "out", stems=[VOCALS])

        assert set(stems) == {VOCALS}
        assert stems[VOCALS].name == "vocals.wav"
        assert stems[VOCALS].read_bytes() == audio.read_bytes()
    finally:
        separator.close()


def test_worker_process_is_reused_across_requests(tmp_path: Path, audio: Path) -> None:
    """模型只加载一次的前提：节点进程必须跨请求常驻。"""
    separator = SubprocessStemSeparator(node_command())
    try:
        separator.separate(audio, tmp_path / "o1", stems=[VOCALS])
        process = separator._process
        assert process is not None
        pid_after_first = process.pid

        separator.separate(audio, tmp_path / "o2", stems=[VOCALS])

        assert separator._process is process
        assert process.poll() is None
        assert process.pid == pid_after_first
    finally:
        separator.close()


def test_separate_forwards_options(tmp_path: Path, audio: Path) -> None:
    record = tmp_path / "requests.jsonl"
    separator = SubprocessStemSeparator(
        node_command("--record-file", str(record)),
        model="htdemucs_6s",
        device="cpu",
        model_dir="models/x",
    )
    try:
        separator.separate(audio, tmp_path / "out", stems=[VOCALS])
    finally:
        separator.close()

    data = json.loads(record.read_text(encoding="utf-8").splitlines()[0])
    assert data["fields"]["model"] == "htdemucs_6s"
    assert data["fields"]["device"] == "cpu"
    assert data["fields"]["model_dir"] == "models/x"
    assert json.loads(data["fields"]["stems"]) == [VOCALS]
    assert "audio" in data["files"]


def test_missing_vocal_stem_is_an_error(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(node_command("--separate-stem", "drums"))
    try:
        with pytest.raises(RequestFailed, match="缺少 'vocals'"):
            separator.separate(audio, tmp_path / "out", stems=[VOCALS])
    finally:
        separator.close()


def test_worker_reported_failure_propagates(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(
        node_command("--fail-separate", "--fail-message", "模型不存在")
    )
    try:
        with pytest.raises(RequestFailed, match="模型不存在") as excinfo:
            separator.separate(audio, tmp_path / "out")
        assert excinfo.value.code == "request_failed"
    finally:
        separator.close()


def test_worker_exiting_without_response_is_an_error(
    tmp_path: Path, audio: Path
) -> None:
    separator = SubprocessStemSeparator(
        node_command("--crash-on-request", "--exit-code", "9")
    )
    try:
        with pytest.raises(NodeExited, match=r"提前退出（returncode=9）"):
            separator.separate(audio, tmp_path / "out")
    finally:
        separator.close()


def test_early_exit_error_points_at_the_command(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(
        node_command("--crash-on-start", "--exit-code", "3")
    )
    try:
        with pytest.raises(StartError) as excinfo:
            separator.separate(audio, tmp_path / "out")
    finally:
        separator.close()

    message = str(excinfo.value)
    assert excinfo.value.code == "node_exited"
    assert "returncode=3" in message
    assert str(FAKE_NODE) in message
    assert "当前工作目录" in message


def test_request_timeout_is_a_readable_error(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(
        node_command("--request-delay", "2"), request_timeout=0.3
    )
    try:
        start = time.monotonic()
        with pytest.raises(ComputeTimeout, match="超时"):
            separator.separate(audio, tmp_path / "out")
        elapsed = time.monotonic() - start
        assert elapsed < 5.0
    finally:
        separator.close()


def test_missing_source_audio_is_rejected_before_spawning(tmp_path: Path) -> None:
    separator = SubprocessStemSeparator([sys.executable, "does-not-matter.py"])
    try:
        with pytest.raises(InvalidRequest, match="源音频不存在"):
            separator.separate(tmp_path / "nope.mp3", tmp_path / "out")
        assert separator._process is None
    finally:
        separator.close()


def test_missing_executable_reports_actionable_error(
    tmp_path: Path, audio: Path
) -> None:
    separator = SubprocessStemSeparator(["definitely-not-a-real-binary-xyz"])
    try:
        with pytest.raises(ExecutableMissing, match="--separator-cmd") as excinfo:
            separator.separate(audio, tmp_path / "out")
        assert excinfo.value.code == "executable_missing"
    finally:
        separator.close()


def test_info_round_trip(tmp_path: Path) -> None:
    separator = SubprocessStemSeparator(node_command())
    try:
        info = separator.info()
        assert info["backend"] == "fake"
        assert info["capability"] == "separator"
        assert info["protocol"] == 1
        assert info["model_available"] is True
    finally:
        separator.close()


def test_close_is_idempotent_and_kills_worker(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(node_command())
    separator.separate(audio, tmp_path / "out", stems=[VOCALS])
    process = separator._process
    assert process is not None

    separator.close()
    separator.close()

    assert process.poll() is not None


def test_request_after_close_is_rejected(tmp_path: Path, audio: Path) -> None:
    separator = SubprocessStemSeparator(node_command())
    separator.close()

    with pytest.raises(Stopped, match="已关闭"):
        separator.separate(audio, tmp_path / "out")


def test_environment_command_override_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自定义命令只能显式传入；环境变量不应改变 worker 的启动命令。"""
    monkeypatch.setenv("KARAKARA_SEPARATOR_CMD", "python fake.py")

    separator = SubprocessStemSeparator()
    try:
        entry = SEPARATOR_BACKENDS["demucs"]
        expected = venv_script_path(entry.project, entry.script)
        assert separator.command == [str(expected)]
        assert "fake.py" not in separator.command
    finally:
        separator.close()


def _log_env_of_node(
    tmp_path: Path, *, extra_env: dict[str, str] | None = None
) -> dict[str, str]:
    dump = tmp_path / "env.json"
    separator = SubprocessStemSeparator(
        node_command("--env-dump-file", str(dump)),
        extra_env=extra_env,
    )
    try:
        separator.info()
    finally:
        separator.close()
    return json.loads(dump.read_text(encoding="utf-8"))


@pytest.fixture
def _clean_log_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KARAKARA_LOG_LEVEL", raising=False)
    monkeypatch.delenv("KARAKARA_LOG_FILE", raising=False)


def test_worker_inherits_the_configured_logging_level_and_file(
    tmp_path: Path, _clean_log_env: None
) -> None:
    log_file = tmp_path / "run.log"
    setup_logging("debug", log_file=log_file, stream=io.StringIO())

    env = _log_env_of_node(tmp_path)

    assert env["log_level"] == "debug"
    assert Path(env["log_file"]) == log_file


def test_worker_gets_no_logging_env_without_setup(
    tmp_path: Path, _clean_log_env: None
) -> None:
    env = _log_env_of_node(tmp_path)

    assert env == {"log_level": "", "log_file": "", "worker_tag": ""}


def test_worker_tag_is_forwarded_to_node_env(tmp_path: Path) -> None:
    dump = tmp_path / "env.json"
    separator = SubprocessStemSeparator(
        node_command("--env-dump-file", str(dump)), worker_tag="sep-1"
    )
    try:
        separator.info()
    finally:
        separator.close()
    env = json.loads(dump.read_text(encoding="utf-8"))
    assert env["worker_tag"] == "sep-1"


def test_explicit_extra_env_beats_the_inherited_logging(
    tmp_path: Path, _clean_log_env: None
) -> None:
    setup_logging("debug", stream=io.StringIO())

    env = _log_env_of_node(tmp_path, extra_env={"KARAKARA_LOG_LEVEL": "warning"})

    assert env["log_level"] == "warning"
