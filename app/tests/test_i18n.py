from __future__ import annotations

import re
from pathlib import Path

from karakara_app.i18n import (
    _CATALOGS,
    LANGUAGES,
    current_language,
    normalize_language,
    set_language,
    tr,
)

_SOURCE = Path(__file__).resolve().parents[1] / "src" / "karakara_app"
_KEY_CALL = re.compile(r"""\b(?:tr|_action)\(\s*["']([a-z][a-z0-9_.]*)["']""")


def test_language_normalization_and_fallback() -> None:
    assert normalize_language("zh-CN") == "zh"
    assert normalize_language("fr") == "en"
    assert normalize_language(None) == "en"


def test_every_language_has_the_same_keys() -> None:
    keys = set(_CATALOGS["en"])
    for language in LANGUAGES:
        assert set(_CATALOGS[language]) == keys


def test_every_referenced_key_is_in_the_catalog() -> None:
    used: set[str] = set()
    for path in _SOURCE.rglob("*.py"):
        used.update(_KEY_CALL.findall(path.read_text(encoding="utf-8")))

    assert used <= set(_CATALOGS["en"]), sorted(used - set(_CATALOGS["en"]))


def test_translation_uses_semantic_keys_and_falls_back() -> None:
    set_language("zh")
    try:
        assert current_language() == "zh"
        assert tr("action.play") == "播放"
        assert tr("missing.key") == "missing.key"
    finally:
        set_language("en")
