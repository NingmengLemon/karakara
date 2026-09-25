"""分离 worker 的行协议服务端测试。

盯的都是「只有真实运行才会暴露」的行为：依赖用 ``sys.exit()`` 报错时 worker 必须回一条
可读的错误而不是死掉、分离期间往 stdout 漏的任何东西都要被赶去 stderr、单条请求失败不能
让循环停下。这些行为以前散在两个 worker 脚本里各测一遍，现在协议只有一份实现，也就只有
一份测试。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from karakara_runtime.protocol import separator_handler, serve


class FakeBackend:
    """可编程的假后端（真后端要 torch，协议层不该依赖它）。"""

    def __init__(self, behaviour: str, payload: dict[str, Any] | None = None) -> None:
        self.behaviour = behaviour
        self.payload = payload or {"stems": {"vocals": "x.wav"}, "samplerate": 8000}
        self.seen: list[dict[str, Any]] = []

    def separate(self, **kwargs: Any) -> dict[str, Any]:
        self.seen.append(kwargs)
        if self.behaviour == "systemexit":
            raise SystemExit(1)
        if self.behaviour == "exception":
            raise ValueError("模型不存在")
        if self.behaviour == "noisy":
            # 模拟第三方库往 stdout 乱打印
            print("library banner on stdout")
        return dict(self.payload)

    def info(self, model_dir: str | None) -> dict[str, Any]:
        return {"backend": "fake", "model_dir": model_dir}


def run_requests(
    backend: Any,
    requests: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    *,
    extra: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """喂入若干请求，返回 (响应列表, 协议 stdout 的原始文本)。"""
    stdin = io.StringIO("\n".join(json.dumps(item) for item in requests) + "\n")
    captured = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", captured)
    serve(separator_handler(backend, extra=extra), label="fake worker")
    lines = [json.loads(line) for line in captured.getvalue().splitlines() if line]
    return lines, captured.getvalue()


def test_system_exit_becomes_a_readable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """回归：依赖 ``sys.exit()`` 时 worker 不能静默死掉。"""
    responses, _ = run_requests(
        FakeBackend("systemexit"),
        [{"id": 1, "cmd": "separate", "audio": "a.mp3", "dest_dir": "d"}],
        monkeypatch,
    )

    assert len(responses) == 1
    assert responses[0]["ok"] is False
    assert "sys.exit" in responses[0]["error"]


def test_failed_request_does_not_stop_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """一首歌失败不能让整批任务陪葬：后续请求仍要被处理。"""
    responses, _ = run_requests(
        FakeBackend("exception"),
        [
            {"id": 1, "cmd": "separate", "audio": "a.mp3", "dest_dir": "d"},
            {"id": 2, "cmd": "info"},
        ],
        monkeypatch,
    )

    assert [item["ok"] for item in responses] == [False, True]
    assert "模型不存在" in responses[0]["error"]


def test_stray_stdout_is_redirected_off_the_protocol_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """分离期间第三方库的 stdout 输出不能污染协议通道。"""
    responses, raw = run_requests(
        FakeBackend("noisy"),
        [{"id": 1, "cmd": "separate", "audio": "a.mp3", "dest_dir": "d"}],
        monkeypatch,
    )

    assert len(responses) == 1 and responses[0]["ok"] is True
    assert "library banner" not in raw


def test_unknown_command_and_bad_payload_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses, _ = run_requests(
        FakeBackend("ok"),
        [
            {"id": 1, "cmd": "frobnicate"},
            {"id": 2, "cmd": "separate"},
            {
                "id": 3,
                "cmd": "separate",
                "audio": "a.mp3",
                "dest_dir": "d",
                "stems": "vocals",
            },
        ],
        monkeypatch,
    )

    assert all(item["ok"] is False for item in responses)
    assert "未知命令" in responses[0]["error"]
    assert "需要 audio" in responses[1]["error"]
    assert "stems 必须是字符串数组" in responses[2]["error"]


def test_shutdown_stops_the_loop_and_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    responses, _ = run_requests(
        FakeBackend("ok"),
        [{"id": 1, "cmd": "shutdown"}, {"id": 2, "cmd": "info"}],
        monkeypatch,
    )

    assert len(responses) == 1, "收到 shutdown 之后不应再处理后续请求"
    assert responses[0]["ok"] is True


def test_invalid_json_and_non_object_requests_are_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdin = io.StringIO('not json\n[1, 2, 3]\n{"id": 9, "cmd": "shutdown"}\n')
    captured = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", captured)

    serve(separator_handler(FakeBackend("ok")), label="fake worker")

    responses = [json.loads(line) for line in captured.getvalue().splitlines() if line]
    assert responses[0]["error"].startswith("非法 JSON")
    assert responses[1]["error"] == "请求必须是 JSON 对象"
    assert responses[2]["ok"] is True


def test_separate_forwards_request_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """worker 必须把模型/设备/目录/音轨白名单原样转给后端。"""
    backend = FakeBackend("ok")
    responses, _ = run_requests(
        backend,
        [
            {
                "id": 1,
                "cmd": "separate",
                "audio": "a.mp3",
                "dest_dir": "d",
                "stems": ["vocals"],
                "model": "htdemucs_6s",
                "device": "cpu",
                "model_dir": "models/x",
            }
        ],
        monkeypatch,
    )

    assert responses[0]["ok"] is True
    assert responses[0]["elapsed_s"] >= 0
    assert backend.seen[0]["model"] == "htdemucs_6s"
    assert backend.seen[0]["device"] == "cpu"
    assert backend.seen[0]["model_dir"] == "models/x"
    assert backend.seen[0]["stems"] == ["vocals"]


def test_extra_commands_are_dispatched(monkeypatch: pytest.MonkeyPatch) -> None:
    """`audio-separator` 靠这个接 `list_models`，别的后端不该被它牵连。"""
    seen: list[str | None] = []

    def list_models(request: dict[str, Any]) -> dict[str, Any]:
        seen.append(request.get("model_dir"))
        return {"models": ["a.onnx"]}

    responses, _ = run_requests(
        FakeBackend("ok"),
        [{"id": 1, "cmd": "list_models", "model_dir": "m"}],
        monkeypatch,
        extra={"list_models": list_models},
    )

    assert seen == ["m"]
    assert responses[0] == {"id": 1, "ok": True, "models": ["a.onnx"]}


def test_requests_are_logged_with_their_cost(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`-v` 至少要能回答「这一条为什么慢、实际用的哪个模型 / 设备」。"""
    backend = FakeBackend("ok", {"stems": {}, "model": "m1", "device": "cuda:0"})
    with caplog.at_level("DEBUG", logger="karakara.worker.protocol"):
        run_requests(
            backend,
            [{"id": 1, "cmd": "separate", "audio": "a.mp3", "dest_dir": "d"}],
            monkeypatch,
        )

    assert any("model=m1 device=cuda:0" in item.getMessage() for item in caplog.records)


def test_protocol_module_needs_only_the_standard_library() -> None:
    """这个包要装进每一个重环境的 worker，多一个依赖就是四份。

    用 AST 看 import：比 `import` 之后翻 `sys.modules` 稳（后者会被测试自身的依赖带偏）。
    """
    import ast

    spec = importlib.util.find_spec("karakara_runtime.protocol")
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
        "contextlib",
        "json",
        "logging",
        "pathlib",
        "sys",
        "time",
        "typing",
    }
