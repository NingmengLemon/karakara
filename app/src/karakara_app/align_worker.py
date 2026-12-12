"""在后台线程里跑 KaraokeService.align。"""

from __future__ import annotations

from pathlib import Path

from karakara.aligner import HttpAligner
from karakara.backends import build_separator
from karakara.cancel import Cancellation
from karakara.errors import Cancelled, NoWordTimingError
from karakara.separator import SubprocessStemSeparator
from karakara.service import KaraokeService
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import QObject, Signal, Slot

from karakara_app.align_dialog import AlignSettings


class AlignWorker(QObject):
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(
        self,
        audio_path: Path,
        lyrics: Lyrics,
        settings: AlignSettings,
    ) -> None:
        super().__init__()
        self.audio_path = audio_path
        self.lyrics = lyrics
        self.settings = settings
        self.cancel = Cancellation()

    def request_cancel(self) -> None:
        self.cancel.cancel()

    @Slot()
    def run(self) -> None:
        aligner: HttpAligner | None = None
        separator: SubprocessStemSeparator | None = None
        try:
            aligner = HttpAligner(
                base_url=self.settings.resolved_aligner_url(),
                timeout=120.0,
            )
            separator = build_separator(
                self.settings.separator_backend,
                model=self.settings.separator_model or None,
                request_timeout=900.0,
            )
            service = KaraokeService(aligner=aligner, separator=separator)
            result = service.align(
                self.audio_path,
                self.lyrics,
                options=self.settings.to_options(),
                progress=self.progress.emit,
                cancel=self.cancel,
            )
            self.finished.emit(result)
        except Cancelled as exc:
            self.cancelled.emit(str(exc))
        except NoWordTimingError as exc:
            self.failed.emit(f"没有产出任何词级时间：{exc}")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if separator is not None:
                separator.close()
            if aligner is not None:
                aligner.close()
