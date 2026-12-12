"""karakara-engine 的轻量 HTTP 客户端。

app 需要的是 job 提交、状态轮询、取消和结果读取；SSE 留给后续客户端。engine 的
`/v1/align` 是 multipart，`/v1/jobs/{id}` 返回状态，`/v1/jobs/{id}/result` 返回
LRC 文本与报告。
"""

from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from typing import Any

import requests
from karakara_core.reports import LineReport, RunCounts, RunReport
from karakara_core.service import AlignResult
from lemony_lrc_parser import loads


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

    def start_align(
        self,
        audio_path: Path,
        lyrics_text: str,
        options: dict[str, Any],
    ) -> dict[str, Any]:
        with audio_path.open("rb") as audio:
            response = self.session.post(
                self._url("/v1/align"),
                files={"audio": (audio_path.name, audio, "application/octet-stream")},
                data={
                    "lyrics": lyrics_text,
                    "options": json.dumps(options, ensure_ascii=False),
                },
                timeout=self.timeout,
            )
        return self._json(response)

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
