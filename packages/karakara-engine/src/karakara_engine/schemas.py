"""engine 的 pydantic 请求/响应模型。

core 的 dataclass 不依赖 pydantic；engine 在这里把 API 形状固定下来。LRC 文本与
``report`` 都按设计稿 §9.2 返回：``report`` 是 ``dataclasses.asdict(RunReport)`` 的
结果，客户端不必解析日志。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

#: job 的生命周期状态。
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]

#: core 支持的对齐语言。
LanguageCode = Literal["zh", "ja", "en"]

#: 已有逐字标签的行的处理策略。
ExistingBywordPolicy = Literal["realign", "preserve"]


def _iso_z(value: datetime) -> str:
    """把 UTC 时间序列化成设计稿里的 ``...Z`` 形式。"""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class PoolSummaryResponse(BaseModel):
    """健康检查里的池摘要；不暴露 spec 细节。"""

    instances: int = 0
    busy: int = 0
    waiting: int = 0


class HealthResponse(BaseModel):
    """``GET /v1/health`` 的响应。"""

    status: Literal["ok"] = "ok"
    version: str
    pool: PoolSummaryResponse = Field(default_factory=PoolSummaryResponse)


class VersionResponse(BaseModel):
    """``GET /v1/version`` 的简短版本信息。"""

    name: str
    version: str
    api_version: str


class EngineManifestResponse(BaseModel):
    """``GET /v1/engine_manifest``：与 ``engine_manifest.json`` 同一份内容。"""

    name: str
    version: str
    api_version: str
    port: int
    capabilities: list[str]
    defaults: dict[str, Any]


class TrimLineTailOptions(BaseModel):
    """行尾裁剪参数；不传字段时用 core 的默认值。"""

    model_config = ConfigDict(extra="forbid")

    relative_threshold: float = 0.05
    min_run_ms: float = 200.0
    margin_ms: int = 300
    min_tail_ms: int = 1000
    guard_active_ratio: float = 0.05
    min_keep_ms: int = 500


class AlignOptionsModel(BaseModel):
    """``POST /v1/align`` 的 ``options`` 字段。

    字段名与 core :class:`karakara_core.service.AlignOptions` 尽量保持一致；差别只在
    ``language``（core 叫 ``aligner_language``）与 ``trim_line_tail``（这里接受
    ``bool`` 或参数对象）。``metadata_filter`` 暂不支持，engine 固定传 ``None``。
    """

    model_config = ConfigDict(extra="forbid")

    aligner_backend: str = "hfa"
    #: ``None`` 表示用 engine 的 ``KARAKARA_ALIGNER_TIMEOUT``（默认 120s）。
    aligner_timeout: float | None = None
    separator_backend: str = "demucs"
    separator_model: str | None = None
    separator_device: str | None = None
    language: Literal["auto", "zh", "ja", "en"] = "auto"
    target_lang: LanguageCode | None = None
    only_lines: list[int] | None = None
    ja_granularity: str | None = None
    offset_ms: float | None = None
    estimate_offset: bool = False
    min_vocal_activity: float = Field(default=0.01, ge=0.0)
    existing_byword_policy: ExistingBywordPolicy = "realign"
    refine_collapsed_words: bool = False
    trim_line_tail: bool | TrimLineTailOptions | None = None


class SeparateOptionsModel(BaseModel):
    """``POST /v1/separate`` 的 ``options`` 字段。"""

    model_config = ConfigDict(extra="forbid")

    separator_backend: str = "demucs"
    separator_model: str | None = None
    separator_device: str | None = None


class InstanceWarmRequest(BaseModel):
    """``POST /v1/instances`` 的请求体；不接受 command/url。"""

    model_config = ConfigDict(extra="forbid")

    capability: Literal["separator", "aligner"]
    backend: str
    model: str | None = None
    device: str | None = None
    model_dir: str | None = None


class InstanceStatusResponse(BaseModel):
    """实例状态；不暴露 pid、argv、端口等进程细节。"""

    instance_id: str
    capability: str
    backend: str
    model: str | None = None
    device: str | None = None
    model_dir: str | None = None
    state: str
    managed: bool
    active_leases: int
    info: dict[str, Any] | None = None
    error: str | None = None


class ModelsResponse(BaseModel):
    """``GET /v1/models`` 响应：当前配置的本地模型目录下发现的模型列表。"""

    capability: Literal["separator", "aligner"]
    backend: str
    model_dir: str
    exists: bool
    models: list[str]
    default_model: str | None = None


class ShutdownResponse(BaseModel):
    """``POST /v1/shutdown`` 的响应。"""

    status: Literal["stopping"] = "stopping"


class NodeRegistrationRequest(BaseModel):
    """节点面向 engine 注册的请求体。"""

    model_config = ConfigDict(extra="forbid")

    capability: Literal["separator", "aligner"]
    backend: str
    protocol: int
    url: str


class NodeRegistrationResponse(BaseModel):
    """节点注册成功后的实例摘要。"""

    instance_id: str
    capability: str
    backend: str
    state: str
    managed: Literal[False] = False


class JobProgress(BaseModel):
    """job 当前阶段的进度计数。"""

    current: int = 0
    total: int = 0


class JobErrorState(BaseModel):
    """job 失败/取消时保留的错误信息。

    ``report`` 只在 core 抛出 :class:`karakara_core.errors.NoWordTimingError` 或
    :class:`karakara_core.errors.Cancelled` 时出现：异常对象自带失败当时的逐行报告。
    """

    code: str
    message: str
    retryable: bool = False
    detail: str | None = None
    remediation: str | None = None
    report: dict[str, Any] | None = None


class JobState(BaseModel):
    """``GET /v1/jobs/{job_id}`` 与提交响应的 job 状态形状。"""

    job_id: str
    kind: str
    status: JobStatus
    stage: str | None = None
    progress: JobProgress = Field(default_factory=JobProgress)
    message: str = ""
    created_at: datetime
    finished_at: datetime | None = None
    error: JobErrorState | None = None

    @field_serializer("created_at", "finished_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        return None if value is None else _iso_z(value)


class AlignResultResponse(BaseModel):
    """``GET /v1/jobs/{job_id}/result`` 的成功响应。"""

    job_id: str
    status: Literal["succeeded"] = "succeeded"
    lrc: str
    report: dict[str, Any]
    duration_ms: float


class SeparateResultResponse(BaseModel):
    """``GET /v1/jobs/{job_id}/result`` 对 separate job 的成功响应。"""

    job_id: str
    status: Literal["succeeded"] = "succeeded"
    stems: dict[str, str]


class ErrorResponse(BaseModel):
    """所有非 2xx 响应的统一错误形状。

    ``detail`` 保留原始诊断信息；``report`` 与 :class:`JobErrorState` 同义，只在
    core 异常自带报告时出现。
    """

    code: str
    message: str
    retryable: bool = False
    detail: str | None = None
    remediation: str | None = None
    report: dict[str, Any] | None = None
