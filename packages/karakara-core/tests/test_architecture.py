"""core 的架构闸门：纯后端，不 import CLI / HTTP / UI / 反向依赖。

包拆分之后，这条边界只能靠机械检查维持：`karakara_core` 一旦 import 了
`karakara_cli`、FastAPI、pydantic 或 tkinter，根环境仍能跑，但 core 的「纯后端」
定位就没了，而且要到拆包发布时才会暴露。这里查 import 与危险语句，不查文档字符串。
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from karakara_runtime.paths import REPO_ROOT

CORE = REPO_ROOT / "packages" / "karakara-core" / "src" / "karakara_core"
CORE_CLI = CORE / "cli"
ENGINE = REPO_ROOT / "packages" / "karakara-engine" / "src" / "karakara_engine"
APP = REPO_ROOT / "app" / "src" / "karakara_app"

#: core 非 CLI 模块不允许 import 的顶层模块。`requests` 是对齐/分离的 HTTP 客户端，
#: 属于允许项；这里挡的是 CLI、Web 框架、UI 工具包、校验库与反向依赖。
FORBIDDEN = {
    "argparse",
    "click",
    "fastapi",
    "karakara",  # 已删除的旧包；core 只能 import karakara_core 自己
    "karakara_app",
    "karakara_cli",
    "karakara_engine",
    "pydantic",
    "starlette",
    "tkinter",
    "uvicorn",
}

#: engine 也不该 import CLI 或 app；它可以用 core 与自己的 pydantic/FastAPI。
ENGINE_FORBIDDEN = {"karakara_cli", "karakara_app", "karakara"}
APP_FORBIDDEN = {"karakara_cli", "karakara_engine", "karakara"}


def _imported_names(path: Path) -> Iterator[str]:
    """文件里所有绝对 import 的完整模块名（相对 import 留在包内部，跳过）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module


def _imported_roots(path: Path) -> Iterator[str]:
    """文件里所有绝对 import 的顶层模块名（相对 import 仍留在包内部，跳过）。"""
    for name in _imported_names(path):
        yield name.split(".", 1)[0]


def _dangerous_statements(path: Path) -> Iterator[str]:
    """core 不允许直接 print/input/sys.exit/sys.argv；日志与返回值才是接口。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in {"print", "input"}:
                yield func.id
            elif (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "sys"
                and func.attr in {"exit", "argv"}
            ):
                yield f"sys.{func.attr}"
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
            and node.attr == "argv"
        ):
            yield "sys.argv"


def _python_files(root: Path) -> list[Path]:
    assert root.is_dir(), f"包目录不存在: {root}"
    files = sorted(root.rglob("*.py"))
    assert files, f"包目录里没有 Python 文件: {root}"
    return files


def _core_non_cli_files() -> list[Path]:
    return [path for path in _python_files(CORE) if CORE_CLI not in path.parents]


def _import_offenders(root: Path, forbidden: set[str]) -> list[str]:
    offenders: list[str] = []
    for path in _python_files(root):
        for name in sorted(set(_imported_roots(path))):
            if name in forbidden:
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {name}")
    return offenders


def _imports_cli_package(root: Path) -> list[str]:
    offenders: list[str] = []
    for path in _python_files(root):
        for name in sorted(set(_imported_names(path))):
            if name == "karakara_core.cli" or name.startswith("karakara_core.cli."):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {name}")
    return offenders


def test_core_non_cli_does_not_import_cli_http_or_ui() -> None:
    offenders: list[str] = []
    for path in _core_non_cli_files():
        for name in sorted(set(_imported_roots(path))):
            if name in FORBIDDEN:
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {name}")
    assert not offenders, "karakara_core 非 CLI 模块越界 import：\n" + "\n".join(
        offenders
    )


def test_core_non_cli_does_not_import_karakara_core_cli() -> None:
    offenders: list[str] = []
    for path in _core_non_cli_files():
        for name in sorted(set(_imported_names(path))):
            if name == "karakara_core.cli" or name.startswith("karakara_core.cli."):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {name}")
    assert not offenders, "领域/适配器反向 import 了 CLI：\n" + "\n".join(offenders)


def test_core_non_cli_does_not_print_or_exit() -> None:
    offenders: list[str] = []
    for path in _core_non_cli_files():
        for name in sorted(set(_dangerous_statements(path))):
            offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {name}")
    assert not offenders, "karakara_core 非 CLI 模块直接使用 I/O 接口：\n" + "\n".join(
        offenders
    )


def test_engine_does_not_import_cli_or_app() -> None:
    offenders = _import_offenders(ENGINE, ENGINE_FORBIDDEN)
    assert not offenders, "karakara_engine 越界 import：\n" + "\n".join(offenders)


def test_app_does_not_import_engine_or_cli() -> None:
    offenders = _import_offenders(APP, APP_FORBIDDEN)
    assert not offenders, "karakara_app 越界 import：\n" + "\n".join(offenders)


def test_engine_and_app_do_not_import_core_cli() -> None:
    offenders = _imports_cli_package(ENGINE) + _imports_cli_package(APP)
    assert not offenders, "engine/app 不应 import core 的 CLI：\n" + "\n".join(
        offenders
    )


def test_app_does_not_import_compute_or_adapters() -> None:
    offenders: list[str] = []
    for path in _python_files(APP):
        for name in sorted(set(_imported_names(path))):
            if name in {
                "karakara_core.compute",
                "karakara_core.adapters",
            } or name.startswith(("karakara_core.compute.", "karakara_core.adapters.")):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {name}")
    assert not offenders, "app 必须经 engine HTTP 使用计算资源：\n" + "\n".join(
        offenders
    )
