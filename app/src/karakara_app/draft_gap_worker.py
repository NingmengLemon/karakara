"""Gap alignment worker for a TextDraft."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from karakara_core.adapters import HttpAligner
from karakara_core.cancel import Cancellation
from karakara_core.errors import Cancelled, NoWordTimingError
from karakara_core.reports import ProgressEvent
from karakara_core.service import KaraokeService
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import QObject, Signal, Slot

from karakara_app.align_dialog import AlignSettings
from karakara_app.align_worker import AlignFailure
from karakara_app.lrc import draft_lines_to_alignment_lyrics
from karakara_app.model import DraftLine


@dataclass(frozen=True)
class DraftGapSpec:
    lines: tuple[DraftLine, ...]
    target_ids: tuple[str, ...]
    left_ms: float
    right_ms: float
    clamp_first: bool = False


@dataclass(frozen=True)
class DraftGapAligned:
    spec: DraftGapSpec
    lyrics: Lyrics


class DraftGapWorker(QObject):
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(object)
    cancelled = Signal(str)

    def __init__(
        self,
        audio_path: Path,
        specs: list[DraftGapSpec],
        offset_ms: float,
        settings: AlignSettings,
    ) -> None:
        super().__init__()
        self.audio_path = audio_path
        self.specs = specs
        self.offset_ms = offset_ms
        self.settings = settings
        self.cancel = Cancellation()

    def request_cancel(self) -> None:
        self.cancel.cancel()

    @Slot()
    def run(self) -> None:
        aligner: HttpAligner | None = None
        try:
            aligner = HttpAligner(
                base_url=self.settings.resolved_aligner_url(),
                timeout=120.0,
            )
            service = KaraokeService(aligner=aligner, separator=None)
            options = replace(
                self.settings,
                only_lines=None,
                trim_line_tail=False,
                offset_ms=0.0,
            ).to_options()
            results: list[DraftGapAligned] = []
            total = len(self.specs)
            for index, spec in enumerate(self.specs):
                if self.cancel.is_cancelled():
                    raise Cancelled("draft gap alignment cancelled")
                raw_left = max(0.0, spec.left_ms - self.offset_ms)
                raw_right = max(0.0, spec.right_ms - self.offset_ms)
                if raw_right <= raw_left:
                    raise ValueError(f"gap {index} 的时间范围无效")
                lyrics = draft_lines_to_alignment_lyrics(
                    list(spec.lines),
                    start_ms=raw_left,
                    end_ms=raw_right,
                )
                result = service.align(
                    self.audio_path,
                    lyrics,
                    options=options,
                    progress=lambda event, index=index: self._emit_gap_progress(
                        index, total, event
                    ),
                    cancel=self.cancel,
                    vocals=self.audio_path,
                )
                results.append(DraftGapAligned(spec, result.lyrics))
                self._emit_gap_progress(index + 1, total, None)
            self.finished.emit(results)
        except Cancelled as exc:
            self.cancelled.emit(str(exc))
        except NoWordTimingError as exc:
            self.failed.emit(
                AlignFailure(f"没有产出任何词级时间：{exc}", report=exc.report)
            )
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(
                AlignFailure(f"{type(exc).__name__}: {exc}", detail=type(exc).__name__)
            )
        finally:
            if aligner is not None:
                aligner.close()

    def _emit_gap_progress(
        self, current: int, total: int, event: ProgressEvent | None
    ) -> None:
        message = ""
        if event is not None:
            message = event.message
        self.progress.emit(ProgressEvent("draft-gap", current, total, message))
