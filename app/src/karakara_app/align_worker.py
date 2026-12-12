"""在后台线程里跑对齐：默认进程内 core，也可以走 karakara-engine。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import requests
from karakara.aligner import HttpAligner
from karakara.backends import build_separator
from karakara.cancel import Cancellation
from karakara.errors import Cancelled, NoWordTimingError
from karakara.reports import ProgressEvent
from karakara.separator import SubprocessStemSeparator
from karakara.service import KaraokeService
from karakara.utils.lrc import SERIALIZE
from lemony_lrc_parser import Lyrics
from PySide6.QtCore import QObject, Signal, Slot

from karakara_app.align_dialog import AlignSettings
from karakara_app.engine_client import EngineClient, align_result_from_payload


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
        self._lock = threading.Lock()
        self._client: EngineClient | None = None
        self._job_id: str | None = None

    def request_cancel(self) -> None:
        self.cancel.cancel()
        with self._lock:
            base_url = self.settings.engine_url.strip()
            job_id = self._job_id
        if base_url and job_id:
            try:
                requests.post(
                    f"{base_url.rstrip('/')}/v1/jobs/{job_id}/cancel", timeout=5.0
                )
            except requests.RequestException:
                pass

    @Slot()
    def run(self) -> None:
        if self.settings.engine_url.strip():
            self._run_engine()
        else:
            self._run_in_process()

    def _run_in_process(self) -> None:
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

    def _run_engine(self) -> None:
        client: EngineClient | None = None
        try:
            client = EngineClient(self.settings.engine_url)
            with self._lock:
                self._client = client
            job = client.start_align(
                self.audio_path,
                self.lyrics.dumps(options=SERIALIZE),
                self.settings.to_request_options(),
            )
            job_id = str(job["job_id"])
            with self._lock:
                self._job_id = job_id
            deadline = time.monotonic() + 3_600
            cancelling = False
            while time.monotonic() < deadline:
                if self.cancel.is_cancelled() and not cancelling:
                    cancelling = True
                    try:
                        client.cancel(job_id)
                    except Exception:  # noqa: BLE001
                        pass
                state = client.job(job_id)
                self._emit_state(state)
                status = state.get("status")
                if status == "succeeded":
                    payload = client.result(job_id)
                    self.finished.emit(align_result_from_payload(payload))
                    return
                if status == "failed":
                    error = state.get("error") or {}
                    message = (
                        error.get("message") if isinstance(error, dict) else str(error)
                    )
                    self.failed.emit(str(message or "engine job failed"))
                    return
                if status == "cancelled":
                    self.cancelled.emit("engine job cancelled")
                    return
                time.sleep(0.5)
            self.failed.emit("engine job timed out")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._client = None
                self._job_id = None
            if client is not None:
                client.close()

    def _emit_state(self, state: dict) -> None:
        progress = state.get("progress") or {}
        current = int(progress.get("current", 0))
        total = int(progress.get("total", 0))
        stage = str(state.get("stage") or state.get("status") or "")
        message = str(state.get("message") or "")
        self.progress.emit(ProgressEvent(stage, current, total, message))
