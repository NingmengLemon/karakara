"""karakara-engine 的轻量 HTTP 客户端。

app 需要的是 job 提交、状态轮询、取消和结果读取；SSE 留给后续客户端。engine 的
`/v1/align` 是 multipart，`/v1/jobs/{id}` 返回状态，`/v1/jobs/{id}/result` 返回
LRC 文本与报告。
"""

from __future__ import annotations

import json
import time
from dataclasses import fields
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from karakara_core.cancel import CancelToken
from karakara_core.reports import LineReport, RunCounts, RunReport
from karakara_core.service import AlignResult
from lemony_lrc_parser import loads

#: app 没有显式配置引擎地址时连接的本地 engine。
DEFAULT_ENGINE_URL = "http://127.0.0.1:8790"


class EngineError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        detail: str | None = None,
        remediation: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.remediation = remediation


class EngineJobError(RuntimeError):
    """engine job 失败；携带结构化字段供 UI 显示。"""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        detail: str | None = None,
        report: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.report = report


class EngineJobCancelled(RuntimeError):
    """engine job 在取消后被标记取消。"""


def wait_for_job(
    client: EngineClient,
    job_id: str,
    *,
    cancel: CancelToken | None = None,
    on_state: Any = None,
    timeout_s: float = 3600.0,
    poll_interval_s: float = 0.5,
) -> dict[str, Any]:
    """轮询一个 job 直到终态，返回成功结果 payload。

    Raises:
        EngineJobError: job 失败或超时。
        EngineJobCancelled: job 被取消。
    """
    deadline = time.monotonic() + timeout_s
    cancelling = False
    while time.monotonic() < deadline:
        if cancel is not None and cancel.is_cancelled() and not cancelling:
            cancelling = True
            try:
                client.cancel(job_id)
            except Exception:  # noqa: BLE001
                pass
        state = client.job(job_id)
        if on_state is not None:
            on_state(state)
        status = state.get("status")
        if status == "succeeded":
            return client.result(job_id)
        if status == "failed":
            error = state.get("error")
            if isinstance(error, dict):
                raise EngineJobError(
                    str(error.get("message") or "engine job failed"),
                    code=error.get("code"),
                    detail=(
                        str(error.get("detail"))
                        if error.get("detail") is not None
                        else None
                    ),
                    report=(
                        error.get("report")
                        if isinstance(error.get("report"), dict)
                        else None
                    ),
                )
            raise EngineJobError(str(error or "engine job failed"))
        if status == "cancelled":
            raise EngineJobCancelled("engine job cancelled")
        time.sleep(poll_interval_s)
    try:
        client.cancel(job_id)
    except Exception:  # noqa: BLE001
        pass
    raise EngineJobError("engine job timed out")


def _filtered(cls, payload: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN001
    names = {field.name for field in fields(cls)}
    return {key: value for key, value in payload.items() if key in names}


def report_from_dict(payload: dict[str, Any]) -> RunReport:
    counts = RunCounts(**_filtered(RunCounts, payload.get("counts", {})))
    lines = tuple(
        LineReport(**_filtered(LineReport, line)) for line in payload.get("lines", [])
    )
    base = _filtered(RunReport, payload)
    for key in ("counts", "lines", "warnings", "artifacts"):
        base.pop(key, None)
    return RunReport(
        **base,
        counts=counts,
        lines=lines,
        warnings=tuple(payload.get("warnings", [])),
        artifacts=dict(payload.get("artifacts", {})),
    )


def align_result_from_payload(payload: dict[str, Any]) -> AlignResult:
    return AlignResult(
        lyrics=loads(str(payload["lrc"])),
        report=report_from_dict(payload.get("report", {})),
        duration_ms=float(payload.get("duration_ms", 0.0)),
    )


class EngineClient:
    def __init__(self, base_url: str, *, timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def close(self) -> None:
        self.session.close()

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _json(self, response: requests.Response) -> dict[str, Any]:
        if response.ok:
            try:
                return response.json()
            except ValueError as exc:
                raise EngineError("engine 返回了非 JSON 响应") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        message = str(payload.get("message") or payload.get("detail") or response.text)
        raise EngineError(
            f"engine HTTP {response.status_code}: {message}",
            code=payload.get("code"),
            detail=payload.get("detail"),
            remediation=payload.get("remediation"),
        )

    def health(self) -> dict[str, Any]:
        return self._json(self.session.get(self._url("/v1/health"), timeout=5.0))

    def manifest(self) -> dict[str, Any]:
        return self._json(
            self.session.get(self._url("/v1/engine_manifest"), timeout=10.0)
        )

    def instances(self, capability: str | None = None) -> list[dict[str, Any]]:
        params = {"capability": capability} if capability else None
        response = self.session.get(
            self._url("/v1/instances"), params=params, timeout=10.0
        )
        payload = self._json(response)
        if not isinstance(payload, list):
            raise EngineError("engine /v1/instances 响应不是数组")
        return payload

    def instance(self, instance_id: str) -> dict[str, Any]:
        return self._json(
            self.session.get(
                self._url(f"/v1/instances/{quote(instance_id, safe='')}"),
                timeout=10.0,
            )
        )

    def warm_instance(
        self,
        capability: str,
        backend: str,
        *,
        model: str | None = None,
        device: str | None = None,
        model_dir: str | None = None,
        wait_ready: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        body = {
            "capability": capability,
            "backend": backend,
            "model": model,
            "device": device,
            "model_dir": model_dir,
        }
        params: dict[str, Any] = {}
        if wait_ready:
            params["wait"] = "ready"
        if timeout_s is not None:
            params["timeout_s"] = timeout_s
        return self._json(
            self.session.post(
                self._url("/v1/instances"),
                json=body,
                params=params,
                timeout=max(self.timeout, (timeout_s or 0.0) + 10.0),
            )
        )

    def stop_instance(
        self, instance_id: str, *, mode: str = "graceful"
    ) -> dict[str, Any]:
        return self._json(
            self.session.delete(
                self._url(f"/v1/instances/{quote(instance_id, safe='')}"),
                params={"mode": mode},
                timeout=10.0,
            )
        )

    def shutdown(self) -> dict[str, Any]:
        return self._json(self.session.post(self._url("/v1/shutdown"), timeout=5.0))

    def start_align(
        self,
        audio_path: Path | None,
        lyrics_text: str,
        options: dict[str, Any],
        *,
        vocals_path: Path | None = None,
    ) -> dict[str, Any]:
        if audio_path is None and vocals_path is None:
            raise ValueError("start_align 需要 audio_path 或 vocals_path")
        files: dict[str, Any] = {}
        handles: list[Any] = []
        try:
            if audio_path is not None:
                audio = audio_path.open("rb")
                handles.append(audio)
                files["audio"] = (
                    audio_path.name,
                    audio,
                    "application/octet-stream",
                )
            if vocals_path is not None:
                vocals = vocals_path.open("rb")
                handles.append(vocals)
                files["vocals"] = (
                    vocals_path.name,
                    vocals,
                    "application/octet-stream",
                )
            response = self.session.post(
                self._url("/v1/align"),
                files=files,
                data={
                    "lyrics": lyrics_text,
                    "options": json.dumps(options, ensure_ascii=False),
                },
                timeout=self.timeout,
            )
        finally:
            for handle in handles:
                handle.close()
        return self._json(response)

    def start_separate(
        self,
        audio_path: Path,
        options: dict[str, Any],
    ) -> dict[str, Any]:
        with audio_path.open("rb") as audio:
            response = self.session.post(
                self._url("/v1/separate"),
                files={"audio": (audio_path.name, audio, "application/octet-stream")},
                data={"options": json.dumps(options, ensure_ascii=False)},
                timeout=self.timeout,
            )
        return self._json(response)

    def artifact(self, job_id: str, name: str) -> bytes:
        url = self._url(f"/v1/jobs/{job_id}/artifacts/{quote(name, safe='')}")
        response = self.session.get(url, timeout=max(self.timeout, 120.0))
        if not response.ok:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            message = str(
                payload.get("message") or payload.get("detail") or response.text
            )
            raise EngineError(
                f"engine HTTP {response.status_code}: {message}",
                code=payload.get("code"),
                detail=payload.get("detail"),
                remediation=payload.get("remediation"),
            )
        return response.content

    def job(self, job_id: str) -> dict[str, Any]:
        return self._json(
            self.session.get(self._url(f"/v1/jobs/{job_id}"), timeout=10.0)
        )

    def cancel(self, job_id: str) -> dict[str, Any]:
        return self._json(
            self.session.post(self._url(f"/v1/jobs/{job_id}/cancel"), timeout=10.0)
        )

    def result(self, job_id: str) -> dict[str, Any]:
        return self._json(
            self.session.get(self._url(f"/v1/jobs/{job_id}/result"), timeout=30.0)
        )
