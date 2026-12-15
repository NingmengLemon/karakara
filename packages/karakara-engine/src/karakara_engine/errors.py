"""engine 的错误模型与 core 异常映射。

HTTP 层统一返回 ``{"code", "message", "retryable", "detail", "remediation"}``；
job 失败时同一份结构也写进 ``JobState.error``。计算资源错误统一走
:class:`karakara_core.compute.errors.ComputeError` 家族并按错误码给出对应补救建议。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from karakara_core.compute.errors import ComputeError
from karakara_core.errors import (
    Cancelled,
    InvalidOptions,
    NoWordTimingError,
    StemSeparationError,
)
from karakara_core.reports import RunReport

COMPUTE_ERROR_REMEDIATIONS: dict[str, str] = {
    "invalid_request": "检查请求参数、模型名与后端配置是否合法。",
    "protocol_mismatch": "确认节点与 engine/core 使用同一协议版本及匹配的能力与后端。",
    "model_missing": "按模型目录里的 SOURCE.md 准备模型文件，再重试。",
    "decode_failed": "确认上传的音频未损坏且为受支持格式（wav/mp3/flac/m4a）。",
    "out_of_memory": "降低并发度、切换到 CPU 或释放显存后重试。",
    "request_failed": "查看节点与 engine 的诊断日志定位后端失败原因。",
    "internal_error": "查看节点与 engine 日志，排查未预期的内部异常。",
    "not_implemented": "该后端不支持所请求的命令或参数，请更换后端或调整选项。",
    "cancelled": "请求已取消；需要结果请重新提交。",
    "spawn_failed": "检查本地节点启动命令、工作目录与运行权限。",
    "executable_missing": "运行对应 worker 项目的 uv sync 补齐可执行入口，或显式配置命令。",
    "node_exited": "节点进程提前退出，请查看其 stderr 诊断日志与依赖环境。",
    "crashed": "请求中途与节点断开连接，请检查节点日志与显存状态后决定是否重试。",
    "timeout": "节点响应超时，可调大超时配置或检查节点负载与模型规模。",
    "stopped": "节点实例已停止，可重新预热或重新提交请求。",
    "busy_timeout": "节点持续忙碌且等待租约超时，稍后重试或调整并发/实例数。",
    "pool_closed": "engine 计算池已关闭，等待重启后再提交。",
    "not_managed": "外部节点不由 engine 关闭，请在其宿主侧管理进程。",
    "stop_failed": "无法终止本地节点进程树，请手动检查残留进程 PID。",
    "node_unreachable": "确认计算节点已启动、地址可达且令牌正确。",
    "registration_rejected": "检查节点 URL 白名单、令牌以及 /v1/info 与 /v1/health 返回值。",
}

_DEFAULT_COMPUTE_REMEDIATION = (
    "检查计算节点是否已同步或已启动，以及模型、设备与网络配置。"
)


def remediation_for_compute_code(code: str) -> str:
    """按计算错误码返回具体的补救建议。"""
    return COMPUTE_ERROR_REMEDIATIONS.get(code, _DEFAULT_COMPUTE_REMEDIATION)


#: 失败 job 在 ``JobState.error`` 里使用的形状。
@dataclass(frozen=True)
class JobFailure:
    """一次 job 失败/取消的原因与可执行的补救建议。"""

    code: str
    message: str
    retryable: bool = False
    detail: str | None = None
    remediation: str | None = None
    report: dict[str, Any] | None = None


class ApiError(Exception):
    """带 HTTP 状态码与统一错误字段的异常。

    路由层只抛这个类型；:mod:`karakara_engine.app.error_handlers` 把它转成
    ``ErrorResponse`` 形状的 JSON。
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        detail: str | None = None,
        remediation: str | None = None,
        report: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable
        self.detail = detail
        self.remediation = remediation
        self.report = report


def report_as_dict(report: RunReport | None) -> dict[str, Any] | None:
    """把 core 的 ``RunReport`` 转成 JSON 可序列化的字典。"""
    return None if report is None else asdict(report)


def failure_from_exception(exc: BaseException) -> JobFailure:
    """把 runner 抛出的异常映射成 API 的 ``code``、``retryable`` 与补救建议。"""
    if isinstance(exc, NoWordTimingError):
        return JobFailure(
            code="no_word_timing",
            message=str(exc),
            detail="core 没有产出任何词级时间（P0 硬错误）",
            remediation=(
                "检查 LRC 行时间与音频是否匹配、歌词是否错字，"
                "并确认对齐后端支持所选语言；必要时换 aligner_backend。"
            ),
            report=report_as_dict(exc.report),
        )
    if isinstance(exc, InvalidOptions):
        return JobFailure(
            code="invalid_options",
            message=str(exc),
            detail="core 拒绝了对齐选项",
            remediation="修正 options 字段后重新提交；可用字段见 /openapi.json。",
        )
    if isinstance(exc, Cancelled):
        detail = f"stage={exc.stage}" if exc.stage else None
        return JobFailure(
            code="cancelled",
            message=str(exc),
            detail=detail,
            remediation=remediation_for_compute_code("cancelled"),
            report=report_as_dict(exc.report),
        )
    if isinstance(exc, ComputeError):
        return JobFailure(
            code=exc.code,
            message=str(exc),
            retryable=exc.retryable,
            detail=type(exc).__name__,
            remediation=remediation_for_compute_code(exc.code),
        )
    if isinstance(exc, StemSeparationError):
        return JobFailure(
            code="worker_unavailable",
            message=str(exc),
            retryable=True,
            detail=type(exc).__name__,
            remediation=(
                "确认分离 worker 可启动（just sep-info），检查 models/ 与 CUDA/CPU 环境。"
            ),
        )

    name = type(exc).__name__
    if name == "ModelMissing":
        return JobFailure(
            code="model_missing",
            message=str(exc),
            detail=name,
            remediation=remediation_for_compute_code("model_missing"),
        )
    if name == "WorkerUnavailable":
        return JobFailure(
            code="worker_unavailable",
            message=str(exc),
            detail=name,
            remediation=(
                "启动对应的 worker（just aligner / just sep-info），"
                "或用 KARAKARA_ALIGNER_URL 指向已在运行的对齐服务。"
            ),
        )
    if name == "AlignmentEnvironmentError":
        return JobFailure(
            code="alignment_environment_error",
            message=str(exc),
            detail=name,
            remediation="检查对齐服务的依赖与模型环境；详见 docs/current/aligner.md。",
        )

    if any(
        base.__module__.split(".", 1)[0] == "requests" for base in type(exc).__mro__
    ):
        return JobFailure(
            code="aligner_unavailable",
            message=str(exc),
            retryable=True,
            detail=name,
            remediation=(
                "确认对齐服务在运行（just aligner 或 KARAKARA_ALIGNER_URL），"
                "并检查 engine 的对齐地址与 aligner_timeout 配置。"
            ),
        )

    return JobFailure(
        code="internal_error",
        message="engine job failed due to an internal error",
        retryable=True,
        detail=name,
        remediation=remediation_for_compute_code("internal_error"),
    )
