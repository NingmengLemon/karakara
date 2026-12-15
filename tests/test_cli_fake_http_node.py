"""CLI 走假 HTTP 对齐节点与假分离 worker 的端到端特征测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from karakara_core.cli import cli as cli_module
from karakara_runtime.paths import REPO_ROOT

FAKE_NODE = REPO_ROOT / "tests" / "support" / "fake_http_node.py"
FAKE_SEPARATOR = REPO_ROOT / "tests" / "support" / "fake_separator_node.py"


@contextmanager
def _running_node(*args: str) -> Iterator[tuple[subprocess.Popen[str], dict[str, Any]]]:
    process = subprocess.Popen(
        [sys.executable, str(FAKE_NODE), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    lines: list[str] = []

    def _read() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.append(line)

    threading.Thread(target=_read, daemon=True).start()
    deadline = time.monotonic() + 5
    while not lines and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    if not lines:
        stderr = process.stderr.read() if process.stderr is not None else ""
        process.kill()
        process.wait(timeout=5)
        raise AssertionError(f"fake node failed to start: {stderr}")
    try:
        yield process, json.loads(lines[0])
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def test_cli_align_through_fake_http_node(tmp_path: Path) -> None:
    audio = tmp_path / "song.wav"
    sample_rate = 44100
    samples = np.sin(
        2 * np.pi * 440 * np.arange(sample_rate, dtype=np.float32) / sample_rate
    ) * np.float32(0.1)
    sf.write(str(audio), samples, sample_rate, subtype="FLOAT")
    lyrics = tmp_path / "song.lrc"
    lyrics.write_text("[00:00.00]hello world\n", encoding="utf-8")
    output = tmp_path / "song.kara.lrc"

    with _running_node("--capability", "aligner", "--backend", "hfa") as (
        _,
        handshake,
    ):
        url = f"http://127.0.0.1:{handshake['port']}"
        with pytest.raises(SystemExit) as excinfo:
            cli_module.main(
                [
                    "align",
                    "--lyrics",
                    str(lyrics),
                    "--audio",
                    str(audio),
                    "--output",
                    str(output),
                    "--aligner-url",
                    url,
                    "--aligner-timeout",
                    "5",
                    "--separator-timeout",
                    "30",
                    "--min-vocal-activity",
                    "0",
                    "--separator-cmd",
                    sys.executable,
                    str(FAKE_SEPARATOR),
                ]
            )

    assert excinfo.value.code == 0
    text = output.read_text(encoding="utf-8")
    assert "hello world" in text
