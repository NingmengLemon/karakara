"""本地受管对齐节点的启动、握手与 HTTP 调用。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from karakara_core.adapters import SubprocessAligner
from karakara_core.compute.errors import ExecutableMissing, Stopped
from karakara_runtime.paths import REPO_ROOT

FAKE_NODE = REPO_ROOT / "tests" / "support" / "fake_http_node.py"


def node_command(*args: str) -> list[str]:
    return [
        sys.executable,
        str(FAKE_NODE),
        "--capability",
        "aligner",
        "--backend",
        "fake",
        *args,
    ]


def test_local_aligner_starts_and_aligns() -> None:
    aligner = SubprocessAligner(node_command())
    try:
        info = aligner.info()
        assert info["capability"] == "aligner"
        assert info["backend"] == "fake"
        assert aligner.pid is not None
        words = aligner.align(
            np.zeros((1, 1000), dtype=np.float32), "hello world", 1000
        )
    finally:
        aligner.close()
    assert [(word.word, word.position) for word in words] == [("hello world", (0, 500))]


def test_local_aligner_missing_executable_and_closed() -> None:
    aligner = SubprocessAligner(["definitely-not-a-real-binary-xyz"])
    with pytest.raises(ExecutableMissing):
        aligner.info()
    aligner.close()
    with pytest.raises(Stopped, match="已关闭"):
        aligner.info()


def test_local_aligner_rejects_wrong_capability(tmp_path: Path) -> None:
    aligner = SubprocessAligner(
        [
            sys.executable,
            str(FAKE_NODE),
            "--capability",
            "separator",
            "--backend",
            "fake",
        ]
    )
    with pytest.raises(Exception) as excinfo:
        aligner.info()
    assert getattr(excinfo.value, "code", "") == "protocol_mismatch"
    aligner.close()
