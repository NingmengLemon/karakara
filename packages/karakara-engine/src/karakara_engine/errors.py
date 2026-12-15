"""engine 的错误模型与 core 异常映射。

HTTP 层统一返回 ``{"code", "message", "detail", "remediation"}``；job 失败时同一份
结构也写进 ``JobState.error``。core 的异常类型目前只有
:class:`karakara_core.errors.InvalidOptions` / :class:`karakara_core.errors.NoWordTimingError`
/ :class:`karakara_core.errors.Cancelled` 与分离器的
:class:`karakara_core.errors.StemSeparationError`；设计稿里提到的
``ModelMissing`` / ``WorkerUnavailable`` 尚未在 core 落地，这里先按类名兼容，
等 core 补上具体类型时不需要再改 engine 的 runner。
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
    """把 runner 抛出的异常映射成 API 的 ``code`` 与状态码语义。

    映射规则：

    * ``NoWordTimingError`` -> ``no_word_timing``（P0 硬错误，报告随身带）；
    * ``InvalidOptions`` -> ``invalid_options``；
    * ``StemSeparationError`` / ``WorkerUnavailable`` -> ``worker_unavailable``；
    * ``ModelMissing`` / ``AlignmentEnvironmentError`` 按类名兼容；
    * ``requests`` 的异常（对齐服务连不上/超时）-> ``aligner_unavailable``；
    * 其他 -> ``internal_error``，``message`` 原样保留。
    """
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
            remediation="需要结果请重新提交 job。",
            report=report_as_dict(exc.report),
        )
    if isinstance(exc, ComputeError):
        return JobFailure(
            code=exc.code,
            message=str(exc),
            retryable=exc.retryable,
            detail=type(exc).__name__,
            remediation=(
                "检查本地子进程环境（worker venv 是否已同步）与显式 command，"
                "以及模型和设备配置。"
            ),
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
            remediation=(
                "按模型目录里的 SOURCE.md 准备模型，"
                "必要时运行 git submodule update --init third_party/HubertFA。"
            ),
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
        remediation="查看 engine 的日志；这是未预期的内部错误。",
    )
