"""在后台 QThread 中通过 engine 的 ``/v1/separate`` job 执行显式分离。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from karakara_app.engine.client import EngineClient, wait_for_job
from karakara_app.engine.settings import SeparateSettings


class SeparateWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        audio_path: Path,
        dest_dir: Path,
        settings: SeparateSettings,
    ) -> None:
        super().__init__()
        self.audio_path = audio_path
        self.dest_dir = dest_dir
        self.settings = settings

    @Slot()
    def run(self) -> None:
        client: EngineClient | None = None
        try:
            client = EngineClient(self.settings.resolved_engine_url())
            job = client.start_separate(
                self.audio_path,
                {
                    "separator_backend": self.settings.backend,
                    "separator_model": self.settings.model or None,
                    "separator_device": self.settings.device or None,
                },
            )
            job_id = str(job["job_id"])
            payload = wait_for_job(client, job_id)
            stems = payload.get("stems")
            if not isinstance(stems, dict) or not stems:
                raise RuntimeError("engine separate 结果没有返回 stems")
            self.dest_dir.mkdir(parents=True, exist_ok=True)
            saved: dict[str, Path] = {}
            for name, artifact_name in stems.items():
                filename = Path(str(artifact_name)).name
                if not filename:
                    raise RuntimeError(f"分离音轨 {name!r} 缺少文件名")
                target = self.dest_dir / filename
                target.write_bytes(client.artifact(job_id, str(artifact_name)))
                saved[str(name)] = target
            self.finished.emit(saved)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if client is not None:
                client.close()
