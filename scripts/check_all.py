"""一次跑完所有环境的闸门。

仓库是 uv workspace + 四个 worker、一个 app 与一个 engine **独立 project**，所以「检查」
不再是一条命令能覆盖的：

* ruff 与 import 解析无关，一条命令扫全仓库；
* ty 与 pytest 都要在**对的环境**里跑（worker 的 torch / onnxruntime 不在根环境里，
  engine 的 FastAPI 也不在根环境里，而根测试又要核心的依赖）。每个 project 各自跑一遍，
  跑哪些 project 由**目录扫描**决定，这样新加一个 worker 会被自动带上，不需要谁来记得改这里。

用法::

    uv run python scripts/check_all.py              # ruff + ty + pytest（16 步）
    uv run python scripts/check_all.py --only packages  # 只看根环境（快速循环）
    uv run python scripts/check_all.py --only engine    # 只看 engine
    uv run python scripts/check_all.py --only app       # 只看 app
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Step:
    """一步检查：在哪跑、跑什么。"""

    label: str
    command: list[str]
    cwd: Path


def _run(step: Step) -> bool:
    print(f"\n=== {step.label} ===", flush=True)
    print(f"$ {' '.join(step.command)}", flush=True)
    # 本脚本自己是被 `uv run` 拉起来的，环境里带着根的 VIRTUAL_ENV；子进程再
    # `uv --project <别的 project>` 时，uv 会为这个不匹配发一条警告，刷屏且无意义。
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    result = subprocess.run(step.command, cwd=step.cwd, check=False, env=env)
    return result.returncode == 0


def _worker_projects() -> list[Path]:
    """`workers/*/`，按目录扫描而不是写死清单。"""
    return sorted(
        path
        for path in (ROOT / "workers").iterdir()
        if path.is_dir() and (path / "pyproject.toml").is_file()
    )


def _app_project() -> Path | None:
    """`app/` 是独立的 PySide6 uv project。"""
    path = ROOT / "app"
    return path if (path / "pyproject.toml").is_file() else None


def _engine_project() -> Path | None:
    """`packages/karakara-engine` 是独立的 FastAPI uv project（不是 workspace 成员）。"""
    path = ROOT / "packages" / "karakara-engine"
    return path if (path / "pyproject.toml").is_file() else None


def build_steps(*, only: str | None) -> list[Step]:
    steps: list[Step] = []

    if only not in ("workers", "app", "engine"):
        # 根环境：core + cli + shim + 图形 + runtime 的测试，以及全仓库的 lint/类型检查。
        steps.append(
            Step("ruff check（全仓库）", ["uv", "run", "ruff", "check", "."], ROOT)
        )
        steps.append(
            Step(
                "ruff format --check（全仓库）",
                ["uv", "run", "ruff", "format", "--check", "."],
                ROOT,
            )
        )
        steps.append(Step("ty check（根环境）", ["uv", "run", "ty", "check"], ROOT))
        steps.append(Step("pytest（根环境）", ["uv", "run", "pytest", "-q"], ROOT))

    app_project = _app_project()
    if app_project is not None and only in (None, "app"):
        steps.append(
            Step(
                "ty check（app）",
                [
                    "uv",
                    "--project",
                    "app",
                    "run",
                    "ty",
                    "check",
                    "app/src",
                ],
                ROOT,
            )
        )
        steps.append(
            Step(
                "pytest（app）",
                [
                    "uv",
                    "--project",
                    "app",
                    "run",
                    "pytest",
                    "-q",
                    "-c",
                    "app/pyproject.toml",
                    "app/tests",
                ],
                ROOT,
            )
        )

    if only not in ("packages", "app", "engine"):
        for project in _worker_projects():
            relative = project.relative_to(ROOT)
            # `-c <project>/pyproject.toml`：不然 pytest 会按 CWD 往上找到仓库根的
            # pytest.ini，把根测试也收进来，而它们在这个环境里必然全错。
            steps.append(
                Step(
                    f"ty check（{relative}）",
                    [
                        "uv",
                        "--project",
                        str(relative),
                        "run",
                        "ty",
                        "check",
                        str(relative / "src"),
                    ],
                    ROOT,
                )
            )
            steps.append(
                Step(
                    f"pytest（{relative}）",
                    [
                        "uv",
                        "--project",
                        str(relative),
                        "run",
                        "pytest",
                        "-q",
                        "-c",
                        str(relative / "pyproject.toml"),
                        str(relative / "tests"),
                    ],
                    ROOT,
                )
            )

    engine_project = _engine_project()
    if engine_project is not None and only in (None, "engine"):
        relative = engine_project.relative_to(ROOT)
        steps.append(
            Step(
                "ty check（engine）",
                [
                    "uv",
                    "--project",
                    str(relative),
                    "run",
                    "ty",
                    "check",
                    str(relative / "src"),
                ],
                ROOT,
            )
        )
        steps.append(
            Step(
                "pytest（engine）",
                [
                    "uv",
                    "--project",
                    str(relative),
                    "run",
                    "pytest",
                    "-q",
                    "-c",
                    str(relative / "pyproject.toml"),
                    str(relative / "tests"),
                ],
                ROOT,
            )
        )

    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--only",
        choices=("packages", "workers", "app", "engine"),
        default=None,
        help="只跑某一侧（默认全部跑）",
    )
    parser.add_argument("--stop-on-failure", action="store_true", help="第一处失败就停")
    args = parser.parse_args(argv)

    steps = build_steps(only=args.only)
    failed: list[str] = []
    for step in steps:
        if not _run(step):
            failed.append(step.label)
            if args.stop_on_failure:
                break

    print("\n" + "=" * 60)
    if failed:
        print(f"失败 {len(failed)}/{len(steps)}:")
        for label in failed:
            print(f"  - {label}")
        return 1
    print(f"全部通过（{len(steps)} 步）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
