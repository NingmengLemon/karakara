from __future__ import annotations

from collections.abc import Callable
from typing import Any


def test_full_gate_has_the_expected_steps(
    load_script: Callable[[str, str], Any],
) -> None:
    script = load_script("scripts/check_all.py", "check_all_full")

    assert len(script.build_steps(only=None)) == 10


def test_engine_is_checked_in_the_root_environment(
    load_script: Callable[[str, str], Any],
) -> None:
    script = load_script("scripts/check_all.py", "check_all_engine")
    steps = script.build_steps(only="engine")
    commands = [step.command for step in steps]

    assert any("karakara-engine/tests" in " ".join(command) for command in commands)
    assert any(command[:3] == ["uv", "run", "ty"] for command in commands)


def test_subset_modes_still_run_lint(
    load_script: Callable[[str, str], Any],
) -> None:
    script = load_script("scripts/check_all.py", "check_all_subset")
    labels = [step.label for step in script.build_steps(only="engine")]

    assert any("ruff check" in label for label in labels)
    assert any("ruff format" in label for label in labels)
    assert not any("pytest（根环境）" in label for label in labels)
