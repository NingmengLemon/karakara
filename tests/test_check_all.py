from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest


def test_full_gate_has_the_expected_steps(
    load_script: Callable[[str, str], Any],
) -> None:
    script = load_script("scripts/check_all.py", "check_all_full")

    assert len(script.build_steps(only=None)) == 12


def test_missing_engine_is_not_a_silent_success(
    load_script: Callable[[str, str], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = load_script("scripts/check_all.py", "check_all_missing_engine")
    monkeypatch.setattr(script, "_engine_project", lambda: None)

    assert script.main(["--only", "engine"]) == 1
