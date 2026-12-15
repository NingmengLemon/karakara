"""一次跑完所有环境的闸门。

仓库是 uv workspace（app / core / engine / runtime）+ 三个重依赖 worker **独立 project**，
所以「检查」不再是一条命令能覆盖的：

* ruff 与 import 解析无关，一条命令扫全仓库；
* 根环境的 ty 与 pytest 覆盖四个 workspace 成员；
* worker 的 torch / onnxruntime 不在根环境里，必须在各自环境里跑 ty 与 pytest，跑哪些
  project 由**目录扫描**决定，这样新加一个 worker 会被自动带上。

用法::

    uv run python scripts/check_all.py              # ruff + ty + pytest（10 步）
    uv run python scripts/check_all.py --only packages  # 根环境（含 app/engine，快速循环）
    uv run python scripts/check_all.py --only engine    # 只跑 engine 的测试
    uv run python scripts/check_all.py --only workers   # 只跑三个 worker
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


def _root_steps(*, only: str | None) -> list[Step]:
    """根环境（app / core / engine / runtime）的检查。"""
    if only == "engine":
        return [
            Step("ty check（根环境）", ["uv", "run", "ty", "check"], ROOT),
            Step(
                "pytest（engine）",
                [
                    "uv",
                    "run",
                    "pytest",
                    "-q",
                    "packages/karakara-engine/tests",
                ],
                ROOT,
            ),
        ]
    if only in (None, "packages"):
        return [
            Step("ty check（根环境）", ["uv", "run", "ty", "check"], ROOT),
            Step("pytest（根环境）", ["uv", "run", "pytest", "-q"], ROOT),
        ]
    return []


def build_steps(*, only: str | None) -> list[Step]:
    steps: list[Step] = []
    if only == "workers" and not _worker_projects():
        return steps

    # lint/format 是跨环境的，任何 --only 模式都要跑；否则子集闸门会放过格式错误。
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

    steps.extend(_root_steps(only=only))

    if only not in ("packages", "engine"):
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

    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--only",
        choices=("packages", "workers", "engine"),
        default=None,
        help="只跑某一侧（默认全部跑）",
    )
    parser.add_argument("--stop-on-failure", action="store_true", help="第一处失败就停")
    args = parser.parse_args(argv)

    steps = build_steps(only=args.only)
    if not steps:
        print("没有可运行的检查步骤：目标 project 不存在或没有被发现")
        return 1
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
