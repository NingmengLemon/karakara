"""在后台 QThread 中执行显式 stem 分离。"""

from __future__ import annotations

from pathlib import Path

from karakara_core.backends import build_separator
from karakara_core.separator import SubprocessStemSeparator
from PySide6.QtCore import QObject, Signal, Slot

from karakara_app.separate_dialog import SeparateSettings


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
        separator: SubprocessStemSeparator | None = None
        try:
            separator = build_separator(
                self.settings.backend,
                model=self.settings.model or None,
                request_timeout=900.0,
            )
            stems = separator.separate(self.audio_path, self.dest_dir)
            self.finished.emit(stems)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if separator is not None:
                separator.close()
