"""engine 测试共用的假 core 服务与 API 辅助。

所有用例都通过 ``service_factory`` 注入假实现，不加载 HFA/Demucs，也不访问网络。
假服务照 ``KaraokeService.align`` 的签名实现同一件事：可选地发进度、等待取消、
抛异常，最后返回 ``AlignResult``。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

from fastapi.testclient import TestClient
from httpx import Response
from karakara_core.cancel import CancelToken
from karakara_core.errors import Cancelled
from karakara_core.reports import (
    LineReport,
    ProgressCallback,
    ProgressEvent,
    RunCounts,
    RunReport,
)
from karakara_core.service import AlignOptions, AlignResult
from karakara_core.utils.lrc import Lyrics
from karakara_engine.app.application import create_app
from karakara_engine.config import Settings
from karakara_engine.jobs.manager import JobManager
from karakara_engine.jobs.runner import ServiceHandle
from karakara_engine.schemas import AlignOptionsModel

LRC_TEXT = "[00:01.00]hello\n[00:03.00]world\n"
AUDIO_BYTES = b"RIFFfake-audio"


@dataclass
class FakeBehavior:
    """一次假对齐的行为。"""

    progress_events: list[ProgressEvent] = field(default_factory=list)
    release: Event | None = None
    wait_for_cancel: bool = False
    error: BaseException | None = None
    report: RunReport | None = None
    duration_ms: float = 1234.5


@dataclass(frozen=True)
class FakeCall:
    """假服务收到的一次调用。"""

    audio: Path
    lyrics: Lyrics
    options: AlignOptions | None


def default_report(backend: str | None) -> RunReport:
    """一份有逐行数据的报告，用来验证 ``dataclasses.asdict`` 的返回形状。"""
    return RunReport(
        language="ja",
        backend=backend,
        offset_ms=0.0,
        counts=RunCounts(
            total_lines=2,
            alignable=2,
            attempted=2,
            aligned=2,
            units=4,
            zero_length=0,
        ),
        lines=(
            LineReport(
                index=0,
                text="hello",
                status="aligned",
                start_ms=1000.0,
                end_ms=2000.0,
                units=2,
                first_token_start=1000.0,
                last_token_end=2000.0,
                coverage=1.0,
            ),
        ),
    )


class FakeService:
    """``KaraokeService.align`` 的假实现。"""

    def __init__(self, behavior: FakeBehavior) -> None:
        self.behavior = behavior
        self.calls: list[FakeCall] = []

    def align(
        self,
        audio: str | Path,
        lyrics: Lyrics,
        *,
        options: AlignOptions | None = None,
        progress: ProgressCallback | None = None,
        cancel: CancelToken | None = None,
        vocals: str | Path | None = None,
    ) -> AlignResult:
        del vocals
        self.calls.append(FakeCall(audio=Path(audio), lyrics=lyrics, options=options))
        for event in self.behavior.progress_events:
            if progress is not None:
                progress(event)

        if self.behavior.wait_for_cancel:
            if cancel is None or not cancel.wait(5.0):
                raise RuntimeError("测试期望取消请求，但一直没收到")
            raise Cancelled("cancelled by request", stage="aligning")

        if self.behavior.release is not None:
            if not self.behavior.release.wait(5.0):
                raise RuntimeError("测试没有释放 job")
        if self.behavior.error is not None:
            raise self.behavior.error
        return AlignResult(
            lyrics=lyrics,
            report=(
                self.behavior.report
                if self.behavior.report is not None
                else default_report(
                    None if options is None else options.aligner_backend
                )
            ),
            duration_ms=self.behavior.duration_ms,
        )


class FakeServiceFactory:
    """按提交顺序发放预设行为；没预设时用默认行为。"""

    def __init__(self) -> None:
        self._pending: list[FakeBehavior] = []
        self.services: list[FakeService] = []
        self.options: list[AlignOptionsModel] = []

    def enqueue(self, behavior: FakeBehavior | None = None) -> FakeBehavior:
        resolved = behavior if behavior is not None else FakeBehavior()
        self._pending.append(resolved)
        return resolved

    def __call__(self, options: AlignOptionsModel) -> ServiceHandle:
        behavior = self._pending.pop(0) if self._pending else FakeBehavior()
        service = FakeService(behavior)
        self.services.append(service)
        self.options.append(options)
        return ServiceHandle(service=service)


@dataclass(frozen=True)
class ApiHelper:
    """TestClient + 假工厂 + 常用请求封装。"""

    client: TestClient
    factory: FakeServiceFactory
    settings: Settings

    @property
    def manager(self) -> JobManager:
        return self.client.app.state.job_manager  # type: ignore[attr-defined]

    def post(
        self,
        *,
        options: dict[str, Any] | str | None = None,
        lyrics: str = LRC_TEXT,
        audio: bytes = AUDIO_BYTES,
        filename: str = "audio.wav",
    ) -> Response:
        options_text = (
            options
            if isinstance(options, str)
            else json.dumps(options if options is not None else {})
        )
        return self.client.post(
            "/v1/align",
            data={"lyrics": lyrics, "options": options_text},
            files={"audio": (filename, audio, "audio/wav")},
        )

    def submit(
        self,
        *,
        behavior: FakeBehavior | None = None,
        options: dict[str, Any] | str | None = None,
        lyrics: str = LRC_TEXT,
        audio: bytes = AUDIO_BYTES,
        filename: str = "audio.wav",
    ) -> dict[str, Any]:
        if behavior is not None:
            self.factory.enqueue(behavior)
        response = self.post(
            options=options,
            lyrics=lyrics,
            audio=audio,
            filename=filename,
        )
        assert response.status_code == 202, response.text
        result: dict[str, Any] = response.json()
        return result

    def wait(
        self,
        job_id: str,
        *,
        statuses: set[str] | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        expected = statuses or {"succeeded", "failed", "cancelled"}
        deadline = time.monotonic() + timeout
        last: dict[str, Any] = {}
        while time.monotonic() < deadline:
            response = self.client.get(f"/v1/jobs/{job_id}")
            assert response.status_code == 200, response.text
            last = response.json()
            if last["status"] in expected:
                return last
            time.sleep(0.01)
        raise AssertionError(f"job {job_id} 没有进入 {expected}，最后一次状态: {last}")

    def wait_status(
        self,
        job_id: str,
        status: str,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        return self.wait(job_id, statuses={status}, timeout=timeout)


def create_api(
    tmp_path: Path,
    factory: FakeServiceFactory,
    **settings_overrides: Any,
) -> tuple[TestClient, ApiHelper]:
    """按测试需要构造一个 engine app（调用方负责 ``with`` 关闭 TestClient）。"""
    settings = Settings(
        temp_dir=tmp_path / "engine",
        **settings_overrides,
    )
    app = create_app(settings=settings, service_factory=factory)
    client = TestClient(app, raise_server_exceptions=False)
    return client, ApiHelper(client=client, factory=factory, settings=settings)
