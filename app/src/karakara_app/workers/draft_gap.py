"""Gap alignment worker for a TextDraft."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from karakara_core.cancel import Cancellation
from karakara_core.reports import ProgressEvent
from karakara_core.utils.lrc import SERIALIZE
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import QObject, Signal, Slot

from karakara_app.engine.client import (
    EngineClient,
    EngineJobCancelled,
    EngineJobError,
    align_result_from_payload,
    report_from_dict,
    wait_for_job,
)
from karakara_app.engine.settings import AlignSettings
from karakara_app.lrc import draft_lines_to_alignment_lyrics
from karakara_app.model import DraftLine
from karakara_app.workers.align import AlignFailure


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
        client: EngineClient | None = None
        try:
            client = EngineClient(self.settings.resolved_engine_url())
            options = replace(
                self.settings,
                only_lines=None,
                trim_line_tail=False,
                offset_ms=0.0,
            )
            results: list[DraftGapAligned] = []
            total = len(self.specs)
            for index, spec in enumerate(self.specs):
                if self.cancel.is_cancelled():
                    self.cancelled.emit("draft gap alignment cancelled")
                    return
                raw_left = max(0.0, spec.left_ms - self.offset_ms)
                raw_right = max(0.0, spec.right_ms - self.offset_ms)
                if raw_right <= raw_left:
                    raise ValueError(f"gap {index} 的时间范围无效")
                lyrics = draft_lines_to_alignment_lyrics(
                    list(spec.lines),
                    start_ms=raw_left,
                    end_ms=raw_right,
                )
                job = client.start_align(
                    None,
                    lyrics.dumps(options=SERIALIZE),
                    options.to_request_options(),
                    vocals_path=self.audio_path,
                )
                payload = wait_for_job(
                    client,
                    str(job["job_id"]),
                    cancel=self.cancel,
                    on_state=lambda state, index=index: self._emit_gap_state(
                        index, total, state
                    ),
                )
                result = align_result_from_payload(payload)
                results.append(DraftGapAligned(spec, result.lyrics))
                self._emit_gap_progress(index + 1, total, None)
            self.finished.emit(results)
        except EngineJobCancelled as exc:
            self.cancelled.emit(str(exc))
        except EngineJobError as exc:
            report = (
                report_from_dict(exc.report) if isinstance(exc.report, dict) else None
            )
            self.failed.emit(AlignFailure(str(exc), detail=exc.detail, report=report))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(
                AlignFailure(f"{type(exc).__name__}: {exc}", detail=type(exc).__name__)
            )
        finally:
            if client is not None:
                client.close()

    def _emit_gap_state(self, index: int, total: int, state: dict) -> None:
        message = str(state.get("message") or "")
        self._emit_gap_progress(index, total, ProgressEvent("draft-gap", 0, 0, message))

    def _emit_gap_progress(
        self, current: int, total: int, event: ProgressEvent | None
    ) -> None:
        message = ""
        if event is not None:
            message = event.message
        self.progress.emit(ProgressEvent("draft-gap", current, total, message))
