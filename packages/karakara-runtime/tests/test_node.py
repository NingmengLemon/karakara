"""计算节点协议数据结构的测试。"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest
from karakara_runtime.node import (
    PROTOCOL_VERSION,
    Capability,
    ErrorCode,
    Handshake,
    error_body,
    info_body,
    parse_error_body,
)


def test_error_body_uses_known_retryable_values() -> None:
    assert error_body(ErrorCode.MODEL_MISSING, "missing") == {
        "error": {
            "code": "model_missing",
            "message": "missing",
            "retryable": False,
        }
    }
    assert error_body("out_of_memory", "oom")["error"]["retryable"] is True
    assert error_body("custom", "boom")["error"]["retryable"] is False
    assert (
        error_body("request_failed", "busy", retryable=True)["error"]["retryable"]
        is True
    )


def test_parse_error_body_validates_shape() -> None:
    payload = error_body(ErrorCode.INVALID_REQUEST, "bad")
    assert parse_error_body(payload) == ("invalid_request", "bad", False)
    assert parse_error_body({}) is None
    assert parse_error_body({"error": {"code": "x", "message": "m"}}) is None


def test_handshake_round_trip_and_validation() -> None:
    handshake = Handshake(
        protocol=PROTOCOL_VERSION,
        capability=Capability.SEPARATOR,
        backend="demucs",
        port=54321,
        pid=1234,
    )
    assert Handshake.from_dict(handshake.to_dict()) == handshake
    with pytest.raises(ValueError, match="协议版本"):
        Handshake.from_dict({**handshake.to_dict(), "protocol": 2})
    with pytest.raises(ValueError, match="capability"):
        Handshake.from_dict({**handshake.to_dict(), "capability": "other"})
    with pytest.raises(ValueError, match="port"):
        Handshake.from_dict({**handshake.to_dict(), "port": 0})


def test_info_body_defaults() -> None:
    payload = info_body(capability=Capability.ALIGNER, backend="hfa")
    assert payload == {
        "protocol": PROTOCOL_VERSION,
        "capability": "aligner",
        "backend": "hfa",
        "model_available": True,
        "missing": [],
    }


def test_node_module_needs_only_the_standard_library() -> None:
    spec = importlib.util.find_spec("karakara_runtime.node")
    assert spec is not None and spec.origin is not None
    tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert imported <= {
        "__future__",
        "collections",
        "dataclasses",
        "enum",
        "typing",
    }


@pytest.mark.parametrize(
    "module_name",
    ["karakara_runtime.process", "karakara_runtime.runtime_dir"],
)
def test_process_and_runtime_dir_use_only_stdlib(module_name: str) -> None:
    import sys

    spec = importlib.util.find_spec(module_name)
    assert spec is not None and spec.origin is not None
    tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    allowed = set(sys.stdlib_module_names) | {"__future__", "karakara_runtime"}
    assert imported <= allowed, (
        f"{module_name} 引入了非标准库依赖: {imported - allowed}"
    )
