"""``POST /v1/align`` 的 options 解析、预检与 core 映射。

预检放在提交阶段而不是 job 跑起来之后：语言/后端不受支持时，人声分离已经白跑完了
才报错最浪费。这里把 ``options`` 先落成 :class:`AlignOptionsModel`，再做与 CLI 相同
的后端能力检查，最后映射成 core 的 :class:`karakara_core.service.AlignOptions`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from karakara_core.backends import (
    ALIGNER_BACKENDS,
    SEPARATOR_BACKENDS,
    ensure_aligner_granularity,
    ensure_aligner_language,
    resolve_granularity,
    validate_separator_model,
)
from karakara_core.errors import InvalidOptions
from karakara_core.service import AlignOptions
from karakara_core.trim import TailTrimConfig
from pydantic import ValidationError

from karakara_engine.config import Settings
from karakara_engine.errors import ApiError
from karakara_engine.schemas import (
    AlignOptionsModel,
    SeparateOptionsModel,
    TrimLineTailOptions,
)

#: options 里允许出现的字段；报错时列给客户端，免得去翻 OpenAPI。
_OPTION_FIELDS = ", ".join(sorted(AlignOptionsModel.model_fields))
_SEPARATE_OPTION_FIELDS = ", ".join(sorted(SeparateOptionsModel.model_fields))


def parse_align_options(raw: str) -> AlignOptionsModel:
    """解析 multipart 里的 ``options`` JSON 字符串。

    Raises:
        ApiError: JSON 非法、不是对象，或字段校验失败（422）。
    """
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(
            422,
            "invalid_options",
            "options 不是合法的 JSON",
            detail=f"{exc.msg}（line {exc.lineno}, column {exc.colno}）",
            remediation=f"传一个 JSON 对象，可用字段: {_OPTION_FIELDS}",
        ) from exc
    if not isinstance(data, dict):
        raise ApiError(
            422,
            "invalid_options",
            "options 必须是 JSON 对象",
            detail=f"收到 {type(data).__name__}",
            remediation=f'例如 {{"aligner_backend": "hfa"}}；可用字段: {_OPTION_FIELDS}',
        )
    try:
        return AlignOptionsModel.model_validate(data)
    except ValidationError as exc:
        raise ApiError(
            422,
            "invalid_options",
            "options 字段不合法",
            detail=exc.json(include_url=False),
            remediation=f"按 /openapi.json 的 AlignOptionsModel 修正；可用字段: {_OPTION_FIELDS}",
        ) from exc


def parse_separate_options(raw: str) -> SeparateOptionsModel:
    """解析 ``POST /v1/separate`` 的 ``options`` JSON 字符串。"""
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(
            422,
            "invalid_options",
            "options 不是合法的 JSON",
            detail=f"{exc.msg}（line {exc.lineno}, column {exc.colno}）",
            remediation=f"传一个 JSON 对象，可用字段: {_SEPARATE_OPTION_FIELDS}",
        ) from exc
    if not isinstance(data, dict):
        raise ApiError(
            422,
            "invalid_options",
            "options 必须是 JSON 对象",
            detail=f"收到 {type(data).__name__}",
            remediation=f'例如 {{"separator_backend": "demucs"}}；可用字段: {_SEPARATE_OPTION_FIELDS}',
        )
    try:
        return SeparateOptionsModel.model_validate(data)
    except ValidationError as exc:
        raise ApiError(
            422,
            "invalid_options",
            "options 字段不合法",
            detail=exc.json(include_url=False),
            remediation=f"按 /openapi.json 的 SeparateOptionsModel 修正；可用字段: {_SEPARATE_OPTION_FIELDS}",
        ) from exc


def validate_separate_options(options: SeparateOptionsModel) -> None:
    """开跑前检查分离后端与模型名。"""
    if options.separator_backend not in SEPARATOR_BACKENDS:
        raise ApiError(
            422,
            "invalid_options",
            f"未知的分离后端 {options.separator_backend!r}",
            detail=f"已登记: {', '.join(sorted(SEPARATOR_BACKENDS))}",
            remediation="把 separator_backend 改成已登记的后端名。",
        )
    try:
        validate_separator_model(options.separator_model)
    except InvalidOptions as exc:
        raise ApiError(
            422,
            "invalid_options",
            str(exc),
            detail=f"separator_model={options.separator_model!r}",
            remediation="只传模型文件名；不要传路径、URL 或 hf:// 形式。",
        ) from exc


def validate_aligner_url(url: str | None, settings: Settings) -> None:
    """限制客户端覆盖的对齐服务地址，避免 engine 变成任意内网请求代理。"""
    if not url:
        return
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except ValueError as exc:
        raise ApiError(
            422,
            "invalid_options",
            f"aligner_url 不是合法 URL: {url!r}",
            detail=str(exc),
            remediation="传 http(s)://host:port 形式，且 host 在允许列表里。",
        ) from exc
    if parts.scheme not in {"http", "https"} or hostname is None:
        raise ApiError(
            422,
            "invalid_options",
            "aligner_url 只允许 http/https 且必须带 host",
            detail=url,
            remediation="例如 http://127.0.0.1:8788。",
        )
    if parts.username is not None or parts.password is not None:
        raise ApiError(
            422,
            "invalid_options",
            "aligner_url 不能带用户名或密码",
            remediation="凭据不要放进 URL。",
        )
    allowed = settings.allowed_aligner_hosts()
    if hostname.lower() not in allowed:
        raise ApiError(
            422,
            "invalid_options",
            f"aligner_url 的 host 不在允许列表: {hostname}",
            detail=f"allowed={sorted(allowed)}",
            remediation=(
                "把 host 加进 KARAKARA_ALIGNER_ALLOWED_HOSTS，"
                "或改用 KARAKARA_ALIGNER_URL 配置的地址。"
            ),
        )


def validate_align_options(options: AlignOptionsModel) -> None:
    """在开跑前检查后端名、语言与日文粒度。

    Raises:
        ApiError: 选项与登记的后端能力不匹配（422）。
    """
    if options.only_lines is not None:
        if not options.only_lines:
            raise ApiError(
                422,
                "invalid_options",
                "only_lines 不能为空",
                remediation="传至少一个 0-based 行号，或省略该字段表示全部行。",
            )
        if any(index < 0 for index in options.only_lines):
            raise ApiError(
                422,
                "invalid_options",
                "only_lines 不能包含负数",
                detail=str(options.only_lines),
                remediation="行号从 0 开始；未选中的行会原样保留。",
            )
    if options.aligner_backend not in ALIGNER_BACKENDS:
        raise ApiError(
            422,
            "invalid_options",
            f"未知的对齐后端 {options.aligner_backend!r}",
            detail=f"已登记: {', '.join(sorted(ALIGNER_BACKENDS))}",
            remediation="把 aligner_backend 改成已登记的后端名。",
        )
    if options.separator_backend not in SEPARATOR_BACKENDS:
        raise ApiError(
            422,
            "invalid_options",
            f"未知的分离后端 {options.separator_backend!r}",
            detail=f"已登记: {', '.join(sorted(SEPARATOR_BACKENDS))}",
            remediation="把 separator_backend 改成已登记的后端名。",
        )
    try:
        validate_separator_model(options.separator_model)
    except InvalidOptions as exc:
        raise ApiError(
            422,
            "invalid_options",
            str(exc),
            detail=f"separator_model={options.separator_model!r}",
            remediation="只传模型文件名；不要传路径、URL 或 hf:// 形式。",
        ) from exc
    if options.language != "auto":
        try:
            ensure_aligner_language(options.aligner_backend, options.language)
        except ValueError as exc:
            raise ApiError(
                422,
                "invalid_options",
                str(exc),
                detail=f"aligner_backend={options.aligner_backend!r}",
                remediation="换一个支持该语言的 aligner_backend，或把 language 设为 auto。",
            ) from exc
    granularity = resolve_granularity(options.aligner_backend, options.ja_granularity)
    try:
        ensure_aligner_granularity(options.aligner_backend, granularity)
    except ValueError as exc:
        raise ApiError(
            422,
            "invalid_options",
            str(exc),
            detail=f"aligner_backend={options.aligner_backend!r}",
            remediation="去掉 ja_granularity 让后端用默认值，或换一个支持该粒度的后端。",
        ) from exc


def _trim_config(
    value: bool | TrimLineTailOptions | None,
) -> TailTrimConfig | None:
    """``trim_line_tail`` 的三种形态 -> core 的 ``TailTrimConfig | None``。"""
    if value is None or value is False:
        return None
    if value is True:
        return TailTrimConfig()
    return TailTrimConfig(
        relative_threshold=value.relative_threshold,
        min_run_ms=value.min_run_ms,
        margin_ms=value.margin_ms,
        min_tail_ms=value.min_tail_ms,
        guard_active_ratio=value.guard_active_ratio,
        min_keep_ms=value.min_keep_ms,
    )


def to_core_options(
    options: AlignOptionsModel,
    *,
    work_dir: Path,
) -> AlignOptions:
    """把 API 选项映射成 core 的 :class:`AlignOptions`。

    ``metadata_filter`` 暂不支持，固定为 ``None``（不过滤）。每个 job 的分离中间
    产物放在自己的临时目录里，避免并发 job 互相覆盖。
    """
    language: Literal["auto", "zh", "ja", "en"] = options.language
    return AlignOptions(
        aligner_language=language,
        target_lang=options.target_lang,
        only_lines=(
            tuple(options.only_lines) if options.only_lines is not None else None
        ),
        ja_granularity=resolve_granularity(
            options.aligner_backend, options.ja_granularity
        ),
        offset_ms=options.offset_ms,
        estimate_offset=options.estimate_offset,
        min_vocal_activity=options.min_vocal_activity,
        existing_byword_policy=options.existing_byword_policy,
        refine_collapsed_words=options.refine_collapsed_words,
        trim_line_tail=_trim_config(options.trim_line_tail),
        metadata_filter=None,
        separate_work_dir=work_dir / "separate",
        aligner_backend=options.aligner_backend,
        separator_backend=options.separator_backend,
        separator_model=options.separator_model,
    )
