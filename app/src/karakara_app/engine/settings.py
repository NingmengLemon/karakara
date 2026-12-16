"""引擎对齐与分离任务的纯数据配置（与 UI 解耦）。"""

from __future__ import annotations

from dataclasses import dataclass

from karakara_core.backends import (
    DEFAULT_ALIGNER_BACKEND,
    DEFAULT_SEPARATOR_BACKEND,
    resolve_granularity,
)

from karakara_app.engine.client import DEFAULT_ENGINE_URL

ALIGN_LANGUAGES = ("auto", "zh", "ja", "en")
BYWORD_POLICIES = ("realign", "preserve")


@dataclass(frozen=True)
class AlignSettings:
    engine_url: str = ""
    only_lines: tuple[int, ...] | None = None
    aligner_backend: str = DEFAULT_ALIGNER_BACKEND
    aligner_language: str = "auto"
    separator_backend: str = DEFAULT_SEPARATOR_BACKEND
    separator_model: str = ""
    separator_device: str = ""
    offset_ms: float = 0.0
    min_vocal_activity: float = 0.01
    existing_byword_policy: str = "realign"
    trim_line_tail: bool = False

    def resolved_engine_url(self) -> str:
        return self.engine_url.strip() or DEFAULT_ENGINE_URL

    def to_request_options(self) -> dict[str, object]:
        return {
            "aligner_backend": self.aligner_backend,
            "only_lines": list(self.only_lines)
            if self.only_lines is not None
            else None,
            "aligner_timeout": None,
            "separator_backend": self.separator_backend,
            "separator_model": self.separator_model or None,
            "separator_device": self.separator_device or None,
            "language": self.aligner_language,
            "target_lang": None,
            "ja_granularity": resolve_granularity(self.aligner_backend, None),
            "offset_ms": self.offset_ms,
            "estimate_offset": False,
            "min_vocal_activity": self.min_vocal_activity,
            "existing_byword_policy": self.existing_byword_policy,
            "refine_collapsed_words": False,
            "trim_line_tail": self.trim_line_tail,
        }


@dataclass(frozen=True)
class SeparateSettings:
    backend: str = DEFAULT_SEPARATOR_BACKEND
    model: str = ""
    device: str = ""
    engine_url: str = ""

    def resolved_engine_url(self) -> str:
        return self.engine_url.strip() or DEFAULT_ENGINE_URL
