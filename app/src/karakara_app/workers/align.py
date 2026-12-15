"""在后台线程里跑对齐：计算全部经 karakara-engine 的 HTTP job。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from karakara_core.cancel import Cancellation
from karakara_core.reports import ProgressEvent, RunReport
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


@dataclass(frozen=True)
class AlignFailure:
    """一次对齐失败：给用户看的消息，加上可选的逐行报告。"""

    message: str
    detail: str | None = None
    report: RunReport | None = None


class AlignWorker(QObject):
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(object)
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
        # 真正的 HTTP cancel 由 worker 轮询循环在后台线程发出，避免阻塞 GUI。
        self.cancel.cancel()

    @Slot()
    def run(self) -> None:
        client: EngineClient | None = None
        try:
            client = EngineClient(self.settings.resolved_engine_url())
            job = client.start_align(
                None,
                self.lyrics.dumps(options=SERIALIZE),
                self.settings.to_request_options(),
                vocals_path=self.audio_path,
            )
            payload = wait_for_job(
                client,
                str(job["job_id"]),
                cancel=self.cancel,
                on_state=self._emit_state,
            )
            self.finished.emit(align_result_from_payload(payload))
        except EngineJobCancelled as exc:
            self.cancelled.emit(str(exc))
        except EngineJobError as exc:
            report = (
                report_from_dict(exc.report) if isinstance(exc.report, dict) else None
            )
            self.failed.emit(
                AlignFailure(
                    f"没有产出任何词级时间：{exc}"
                    if exc.report is not None and exc.code == "no_word_timing"
                    else str(exc),
                    detail=exc.detail,
                    report=report,
                )
            )
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(
                AlignFailure(f"{type(exc).__name__}: {exc}", detail=type(exc).__name__)
            )
        finally:
            if client is not None:
                client.close()

    def _emit_state(self, state: dict) -> None:
        progress = state.get("progress") or {}
        current = int(progress.get("current", 0))
        total = int(progress.get("total", 0))
        stage = str(state.get("stage") or state.get("status") or "")
        message = str(state.get("message") or "")
        self.progress.emit(ProgressEvent(stage, current, total, message))
