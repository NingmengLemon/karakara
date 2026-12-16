from __future__ import annotations

from typing import Any, ClassVar

import karakara_app.dialogs.engine as engine_dialog
import pytest
from karakara_app.engine.settings import AlignSettings
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication


class _FakeDialogClient:
    calls: ClassVar[list[tuple[str, tuple[Any, ...], dict[str, Any]]]] = []
    threads: ClassVar[list[QThread | None]] = []
    capabilities: ClassVar[list[str]] = ["instances", "models", "shutdown"]
    models_by_backend: ClassVar[dict[str, tuple[list[str], str | None]]] = {
        "demucs": (["UVR_Demucs_Model_1", "htdemucs"], "UVR_Demucs_Model_1"),
        "audio-separator": (["UVR_MDXNET_KARA_2.onnx"], "UVR_MDXNET_KARA_2.onnx"),
    }

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def health(self) -> dict[str, Any]:
        type(self).threads.append(QThread.currentThread())
        return {
            "status": "ok",
            "version": "0.1.0",
            "pool": {"instances": 1, "busy": 0, "waiting": 0},
        }

    def manifest(self) -> dict[str, Any]:
        return {"version": "0.1.0", "capabilities": list(self.capabilities)}

    def instances(self) -> list[dict[str, Any]]:
        return [
            {
                "instance_id": "i1",
                "capability": "separator",
                "backend": "demucs",
                "model": "UVR_Demucs_Model_1",
                "device": "cuda",
                "state": "idle",
                "managed": True,
            }
        ]

    def models(self, capability: str, backend: str) -> dict[str, Any]:
        names, default_model = self.models_by_backend.get(backend, ([], None))
        return {
            "capability": capability,
            "backend": backend,
            "model_dir": f"/models/{backend}",
            "exists": bool(names),
            "models": list(names),
            "default_model": default_model,
        }

    def warm_instance(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        type(self).threads.append(QThread.currentThread())
        type(self).calls.append(("warm", args, kwargs))
        return {"instance_id": "i1"}

    def stop_instance(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        type(self).threads.append(QThread.currentThread())
        type(self).calls.append(("stop", args, kwargs))
        return {"instance_id": "i1"}

    def shutdown(self) -> dict[str, Any]:
        type(self).threads.append(QThread.currentThread())
        type(self).calls.append(("shutdown", (), {}))
        return {"status": "stopping"}

    def close(self) -> None:
        pass


def test_engine_dialog_reads_capabilities_and_issues_operations_off_ui_thread(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeDialogClient.calls.clear()
    _FakeDialogClient.threads.clear()
    _FakeDialogClient.capabilities = ["instances", "shutdown"]
    monkeypatch.setattr(engine_dialog, "EngineClient", _FakeDialogClient)
    dialog = engine_dialog.EngineDialog(
        engine_url="http://engine.test",
        settings=AlignSettings(separator_backend="demucs", aligner_backend="hfa"),
    )

    dialog.refresh()
    assert dialog.wait_for_idle()

    assert dialog.capabilities == {"instances", "shutdown"}
    assert dialog.warm_separator_button.isEnabled()
    assert dialog.shutdown_button.isEnabled()
    assert dialog.table.rowCount() == 1
    cell = dialog.table.item(0, 0)
    assert cell is not None
    assert cell.text() == "separator"

    dialog.warm_separator()
    assert dialog.wait_for_idle()
    assert any(call[0] == "warm" for call in _FakeDialogClient.calls)

    dialog.table.selectRow(0)
    dialog.stop_selected("graceful")
    assert dialog.wait_for_idle()
    assert any(call[0] == "stop" for call in _FakeDialogClient.calls)

    dialog.shutdown_engine()
    assert dialog.wait_for_idle()
    assert any(call[0] == "shutdown" for call in _FakeDialogClient.calls)

    # 所有网络操作都在后台 QThread 中执行，不阻塞 Qt 主线程。
    assert _FakeDialogClient.threads
    assert all(thread is not qapp.thread() for thread in _FakeDialogClient.threads)


def test_engine_dialog_disables_operations_when_manifest_lacks_features(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeDialogClient.capabilities = ["align"]
    monkeypatch.setattr(engine_dialog, "EngineClient", _FakeDialogClient)
    dialog = engine_dialog.EngineDialog(engine_url="http://engine.test")

    dialog.refresh()
    assert dialog.wait_for_idle()

    assert not dialog.warm_separator_button.isEnabled()
    assert not dialog.separator_backend_combo.isEnabled()
    assert not dialog.aligner_backend_combo.isEnabled()
    assert not dialog.stop_graceful_button.isEnabled()
    assert not dialog.shutdown_button.isEnabled()


def test_engine_dialog_forwards_selected_backend_model_device_and_aligner(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeDialogClient.calls.clear()
    _FakeDialogClient.capabilities = ["instances", "models", "shutdown"]
    monkeypatch.setattr(engine_dialog, "EngineClient", _FakeDialogClient)
    dialog = engine_dialog.EngineDialog(
        engine_url="http://engine.test",
        settings=AlignSettings(separator_backend="demucs", aligner_backend="hfa"),
    )
    dialog.refresh()
    assert dialog.wait_for_idle()

    assert [
        dialog.separator_model_combo.itemText(i)
        for i in range(dialog.separator_model_combo.count())
    ] == ["UVR_Demucs_Model_1", "htdemucs"]
    assert dialog.separator_model_combo.currentText() == "UVR_Demucs_Model_1"

    model_cell = dialog.table.item(0, 2)
    device_cell = dialog.table.item(0, 3)
    assert model_cell is not None and model_cell.text() == "UVR_Demucs_Model_1"
    assert device_cell is not None and device_cell.text() == "cuda"

    warmed_sep: list[tuple[str, str, str]] = []
    warmed_align: list[str] = []
    dialog.separator_warmed.connect(lambda b, m, d: warmed_sep.append((b, m, d)))
    dialog.aligner_warmed.connect(warmed_align.append)

    dialog.separator_backend_combo.setCurrentText("audio-separator")
    assert [
        dialog.separator_model_combo.itemText(i)
        for i in range(dialog.separator_model_combo.count())
    ] == ["UVR_MDXNET_KARA_2.onnx"]
    assert dialog.separator_model_combo.currentText() == "UVR_MDXNET_KARA_2.onnx"
    dialog.separator_model_combo.setEditText("mel_band.ckpt")
    cpu_idx = dialog.separator_device_combo.findData("cpu")
    assert cpu_idx >= 0
    dialog.separator_device_combo.setCurrentIndex(cpu_idx)
    dialog.warm_separator()
    assert dialog.wait_for_idle()

    dialog.aligner_backend_combo.setCurrentText("hfa")
    dialog.warm_aligner()
    assert dialog.wait_for_idle()

    warm_calls = [call for call in _FakeDialogClient.calls if call[0] == "warm"]
    assert len(warm_calls) == 2
    assert warm_calls[0][1] == ("separator", "audio-separator")
    assert warm_calls[0][2]["model"] == "mel_band.ckpt"
    assert warm_calls[0][2]["device"] == "cpu"
    assert warm_calls[1][1] == ("aligner", "hfa")
    assert warm_calls[1][2]["model"] is None
    assert warm_calls[1][2]["device"] is None
    assert warmed_sep == [("audio-separator", "mel_band.ckpt", "cpu")]
    assert warmed_align == ["hfa"]
    assert (
        AlignSettings(separator_device="cpu").to_request_options()["separator_device"]
        == "cpu"
    )


def test_engine_dialog_reject_during_inflight_request_does_not_crash_or_refresh(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """慢请求进行中通过 reject() 关闭对话框，不会崩溃也不会在关闭后重触发 refresh。"""
    import threading
    import time

    gate = threading.Event()
    started = threading.Event()
    health_calls = 0

    class _SlowClient(_FakeDialogClient):
        def health(self) -> dict[str, Any]:
            nonlocal health_calls
            health_calls += 1
            return super().health()

        def warm_instance(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            started.set()
            gate.wait(timeout=5.0)
            return {"instance_id": "i1"}

    monkeypatch.setattr(engine_dialog, "EngineClient", _SlowClient)
    dialog = engine_dialog.EngineDialog(engine_url="http://engine.test")
    dialog.refresh()
    assert dialog.wait_for_idle()
    assert health_calls == 1

    dialog.warm_separator()
    assert started.wait(timeout=2.0)
    dialog.reject()
    gate.set()
    deadline = time.monotonic() + 2.0
    while engine_dialog._ACTIVE_THREADS and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert not engine_dialog._ACTIVE_THREADS
    assert health_calls == 1
