"""app 的字符串资源。

每种语言一个 JSON 文件，放在 ``karakara_app/locales/``，结构是稳定的语义 key 到文案，
不再用英文源串当 key。缺失的 key 先回退到英文；英文也没有时返回 key 本身，方便测试
和开发时定位漏配。
"""

from __future__ import annotations

import json
import os
from importlib.resources import files

DEFAULT_LANGUAGE = "en"
LANGUAGES = ("en", "zh")


def _load_catalog(language: str) -> dict[str, str]:
    path = files("karakara_app").joinpath("locales", f"{language}.json")
    return json.loads(path.read_text(encoding="utf-8"))


_CATALOGS: dict[str, dict[str, str]] = {
    language: _load_catalog(language) for language in LANGUAGES
}
_language = DEFAULT_LANGUAGE


def normalize_language(language: str | None) -> str:
    if not language:
        return DEFAULT_LANGUAGE
    base = language.replace("_", "-").split("-", 1)[0].lower()
    return base if base in LANGUAGES else DEFAULT_LANGUAGE


def set_language(language: str | None) -> str:
    global _language
    _language = normalize_language(language)
    return _language


def current_language() -> str:
    return _language


def language_from_environment() -> str:
    return normalize_language(os.environ.get("KARAKARA_APP_LANG"))


def tr(key: str, **kwargs: object) -> str:
    translated = _CATALOGS[_language].get(key)
    if translated is None:
        translated = _CATALOGS[DEFAULT_LANGUAGE].get(key, key)
    if kwargs:
        return translated.format(**kwargs)
    return translated
