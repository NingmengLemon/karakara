from __future__ import annotations

from karakara_app.i18n import current_language, normalize_language, set_language, tr


def test_language_normalization_and_fallback() -> None:
    assert normalize_language("zh-CN") == "zh"
    assert normalize_language("fr") == "en"
    assert normalize_language(None) == "en"


def test_translation_falls_back_to_english() -> None:
    set_language("zh")
    try:
        assert current_language() == "zh"
        assert tr("Play") == "播放"
        assert tr("Not translated") == "Not translated"
    finally:
        set_language("en")
