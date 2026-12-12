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


def test_subset_modes_still_run_lint(
    load_script: Callable[[str, str], Any],
) -> None:
    script = load_script("scripts/check_all.py", "check_all_subset")
    labels = [step.label for step in script.build_steps(only="engine")]

    assert any("ruff check" in label for label in labels)
    assert any("ruff format" in label for label in labels)
    assert not any("pytest（根环境）" in label for label in labels)
