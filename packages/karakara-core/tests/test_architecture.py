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
CORE_COMPUTE = CORE / "compute"
ENGINE = REPO_ROOT / "packages" / "karakara-engine" / "src" / "karakara_engine"
APP = REPO_ROOT / "app" / "src" / "karakara_app"
APP_ENGINE = APP / "engine"
APP_WORKERS = APP / "workers"
APP_DIALOGS = APP / "dialogs"
WORKERS = REPO_ROOT / "workers"

#: 领域模块与纯领域工具：只依赖同层与 capability/postprocess，不得碰 compute/adapters。
DOMAIN_FILES = (
    "pipeline.py",
    "service.py",
    "service_types.py",
    "service_reports.py",
    "offset.py",
    "preprocess.py",
    "trim.py",
    "capability.py",
    "postprocess.py",
    "reports.py",
    "errors.py",
    "cancel.py",
    "debug.py",
    "loss_report.py",
    "typ.py",
)
DOMAIN_FORBIDDEN = ("karakara_core.compute", "karakara_core.adapters")
COMPUTE_HOST_FORBIDDEN = (
    "karakara_core.cli",
    "karakara_core.adapters",
    "karakara_core.backends",
    "karakara_core.cancel",
    "karakara_engine",
    "karakara_app",
    "karakara_cli",
)
APP_COMPUTE_FORBIDDEN = ("karakara_core.compute", "karakara_core.adapters")
APP_ENGINE_FORBIDDEN = (
    "PySide6",
    "karakara_app.preferences",
    "karakara_app.workers",
    "karakara_app.dialogs",
    "karakara_app.ui",
)
APP_WORKERS_FORBIDDEN = (
    "PySide6.QtWidgets",
    "PySide6.QtGui",
    "karakara_app.dialogs",
    "karakara_app.ui",
)
APP_DIALOGS_FORBIDDEN = ("karakara_app.ui",)
APP_PURE_CORE_FILES = ("model.py", "lrc.py", "audio.py", "i18n.py")
APP_PURE_CORE_FORBIDDEN = (
    "karakara_app.workers",
    "karakara_app.dialogs",
    "karakara_app.ui",
)
CORE_RUNTIME_SERVER_FORBIDDEN = (
    "karakara_runtime.separator_node",
    "karakara_runtime.node_server",
)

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


def _infer_src_root(path: Path) -> Path | None:
    for candidate in (CORE.parent, ENGINE.parent, APP.parent):
        if path.is_relative_to(candidate):
            return candidate
    return None


def _resolve_relative_module(
    path: Path, level: int, module: str | None, src_root: Path | None
) -> str | None:
    root = src_root if src_root is not None else _infer_src_root(path)
    if root is None or not path.is_relative_to(root):
        return None
    pkg_parts = path.relative_to(root).parts[:-1]
    up = level - 1
    if up > len(pkg_parts):
        return None
    base_parts = pkg_parts[: len(pkg_parts) - up] if up else pkg_parts
    extra = tuple(module.split(".")) if module else ()
    full = base_parts + extra
    return ".".join(full) if full else None


def _imported_names(path: Path, *, src_root: Path | None = None) -> Iterator[str]:
    """文件里所有绝对/相对 import（含 from pkg import submod）与动态 import 的模块名。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            base: str | None
            if node.level == 0:
                base = node.module
            else:
                base = _resolve_relative_module(path, node.level, node.module, src_root)
            if not base:
                continue
            yield base
            for alias in node.names:
                if alias.name != "*":
                    yield f"{base}.{alias.name}"
        elif isinstance(node, ast.Call) and node.args:
            first = node.args[0]
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            func = node.func
            is_import_call = (
                isinstance(func, ast.Name)
                and func.id in {"import_module", "__import__"}
            ) or (isinstance(func, ast.Attribute) and func.attr == "import_module")
            if is_import_call:
                yield first.value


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


def _import_offenders_by_prefix(
    root: Path,
    prefixes: tuple[str, ...],
    *,
    src_root: Path | None = None,
) -> list[str]:
    offenders: list[str] = []
    for path in _python_files(root):
        for name in sorted(set(_imported_names(path, src_root=src_root))):
            if any(
                name == prefix or name.startswith(prefix + ".") for prefix in prefixes
            ):
                offenders.append(f"{path.relative_to(root).as_posix()}: {name}")
    return offenders


def _files_import_offenders_by_prefix(
    paths: list[Path],
    prefixes: tuple[str, ...],
    *,
    src_root: Path | None = None,
) -> list[str]:
    offenders: list[str] = []
    for path in paths:
        for name in sorted(set(_imported_names(path, src_root=src_root))):
            if any(
                name == prefix or name.startswith(prefix + ".") for prefix in prefixes
            ):
                offenders.append(f"{path.name}: {name}")
    return offenders


def _domain_paths() -> list[Path]:
    paths = [CORE / name for name in DOMAIN_FILES if (CORE / name).is_file()]
    utils = CORE / "utils"
    if utils.is_dir():
        paths.extend(sorted(utils.rglob("*.py")))
    return paths


def _domain_import_offenders(paths: list[Path] | None = None) -> list[str]:
    offenders: list[str] = []
    for path in paths if paths is not None else _domain_paths():
        for name in sorted(set(_imported_names(path))):
            if any(
                name == prefix or name.startswith(prefix + ".")
                for prefix in DOMAIN_FORBIDDEN
            ):
                offenders.append(f"{path.name}: {name}")
    return offenders


def _worker_core_import_offenders(workers_root: Path = WORKERS) -> list[str]:
    offenders: list[str] = []
    if not workers_root.is_dir():
        return offenders
    for project in sorted(workers_root.iterdir()):
        src = project / "src"
        if not src.is_dir():
            continue
        for path in _python_files(src):
            for name in sorted(set(_imported_names(path))):
                if name == "karakara_core" or name.startswith("karakara_core."):
                    offenders.append(
                        f"{path.relative_to(workers_root).as_posix()}: {name}"
                    )
    return offenders


def _pool_references(root: Path) -> list[str]:
    offenders: list[str] = []
    for path in _python_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "Pool":
                        offenders.append(
                            f"{path.relative_to(root).as_posix()}: import Pool"
                        )
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "Pool":
                    offenders.append(f"{path.relative_to(root).as_posix()}: call Pool")
                elif isinstance(func, ast.Attribute) and func.attr == "Pool":
                    offenders.append(
                        f"{path.relative_to(root).as_posix()}: call *.Pool"
                    )
    return offenders


def test_domain_modules_do_not_import_compute_or_adapters() -> None:
    offenders = _domain_import_offenders()
    assert not offenders, "领域模块越界 import：\n" + "\n".join(offenders)


def test_compute_does_not_import_hosts_or_adapters() -> None:
    offenders = _import_offenders_by_prefix(CORE_COMPUTE, COMPUTE_HOST_FORBIDDEN)
    assert not offenders, "compute 只能依赖 capability 与 runtime：\n" + "\n".join(
        offenders
    )


def test_app_does_not_import_compute_or_adapters() -> None:
    offenders = _import_offenders_by_prefix(APP, APP_COMPUTE_FORBIDDEN)
    assert not offenders, "app 必须经 engine HTTP 使用计算资源：\n" + "\n".join(
        offenders
    )


def test_app_does_not_create_or_import_pool() -> None:
    offenders = _pool_references(APP)
    assert not offenders, "app 不得创建或 import Pool：\n" + "\n".join(offenders)


def test_worker_packages_do_not_import_core() -> None:
    offenders = _worker_core_import_offenders()
    assert not offenders, "worker 包只依赖 karakara_runtime：\n" + "\n".join(offenders)


def test_core_does_not_import_runtime_node_server_modules() -> None:
    offenders = _import_offenders_by_prefix(CORE, CORE_RUNTIME_SERVER_FORBIDDEN)
    assert not offenders, "karakara_core 不得导入节点服务端模块：\n" + "\n".join(
        offenders
    )


def test_app_subpackage_layering() -> None:
    engine_offenders = _import_offenders_by_prefix(APP_ENGINE, APP_ENGINE_FORBIDDEN)
    assert not engine_offenders, (
        "karakara_app.engine 不得依赖 PySide6/preferences 或上层 UI/worker：\n"
        + "\n".join(engine_offenders)
    )
    workers_offenders = _import_offenders_by_prefix(APP_WORKERS, APP_WORKERS_FORBIDDEN)
    assert not workers_offenders, (
        "karakara_app.workers 不得依赖 dialogs/ui/QtWidgets/QtGui：\n"
        + "\n".join(workers_offenders)
    )
    dialogs_offenders = _import_offenders_by_prefix(APP_DIALOGS, APP_DIALOGS_FORBIDDEN)
    assert not dialogs_offenders, (
        "karakara_app.dialogs 不得反向依赖 ui：\n" + "\n".join(dialogs_offenders)
    )
    pure_core_paths = [
        APP / name for name in APP_PURE_CORE_FILES if (APP / name).is_file()
    ]
    pure_core_offenders = _files_import_offenders_by_prefix(
        pure_core_paths, APP_PURE_CORE_FORBIDDEN
    )
    assert not pure_core_offenders, (
        "karakara_app 顶层纯模块不得反向依赖 workers/dialogs/ui：\n"
        + "\n".join(pure_core_offenders)
    )


def test_architecture_gates_report_known_bad_samples(tmp_path: Path) -> None:
    """先用已知坏样本自检闸门，避免空输出被误当成没问题。"""
    domain_bad = tmp_path / "domain_bad.py"
    domain_bad.write_text(
        "from karakara_core.compute import Pool\nfrom karakara_core.adapters import HttpAligner\n",
        encoding="utf-8",
    )
    assert _domain_import_offenders([domain_bad])

    compute_bad = tmp_path / "compute_bad.py"
    compute_bad.write_text(
        "from karakara_core.cli import main\nfrom karakara_core.adapters import HttpAligner\n",
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(tmp_path, COMPUTE_HOST_FORBIDDEN)

    dynamic_dir = tmp_path / "dynamic_compute"
    dynamic_dir.mkdir()
    (dynamic_dir / "bad.py").write_text(
        'import importlib\nimportlib.import_module("karakara_core.adapters")\n',
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(dynamic_dir, COMPUTE_HOST_FORBIDDEN)

    app = tmp_path / "app"
    app.mkdir()
    (app / "bad.py").write_text(
        "from karakara_core.compute import Pool\n\ndef f():\n    return Pool()\n",
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(app, APP_COMPUTE_FORBIDDEN)
    assert _pool_references(app)

    workers = tmp_path / "workers"
    src = workers / "worker-a" / "src"
    src.mkdir(parents=True)
    (src / "bad.py").write_text("import karakara_core.capability\n", encoding="utf-8")
    assert _worker_core_import_offenders(workers)

    core_bad = tmp_path / "core_bad"
    core_bad.mkdir()
    (core_bad / "bad.py").write_text(
        "from karakara_runtime.separator_node import create_separator_app\n",
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(core_bad, CORE_RUNTIME_SERVER_FORBIDDEN)

    fake_src = tmp_path / "fake_src"
    bad_engine = fake_src / "karakara_app" / "engine"
    bad_engine.mkdir(parents=True)
    (bad_engine / "bad.py").write_text(
        "from PySide6.QtCore import QObject\n",
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(
        bad_engine, APP_ENGINE_FORBIDDEN, src_root=fake_src
    )

    bad_worker_submod = fake_src / "karakara_app" / "workers"
    bad_worker_submod.mkdir(parents=True)
    (bad_worker_submod / "bad.py").write_text(
        "from PySide6 import QtWidgets\n",
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(
        bad_worker_submod, APP_WORKERS_FORBIDDEN, src_root=fake_src
    )

    bad_dialog_rel = fake_src / "karakara_app" / "dialogs"
    bad_dialog_rel.mkdir(parents=True)
    (bad_dialog_rel / "bad.py").write_text(
        "from ..ui import main_window\n",
        encoding="utf-8",
    )
    assert _import_offenders_by_prefix(
        bad_dialog_rel, APP_DIALOGS_FORBIDDEN, src_root=fake_src
    )

    bad_pure_core = fake_src / "karakara_app" / "model.py"
    bad_pure_core.write_text(
        "from karakara_app import dialogs\n",
        encoding="utf-8",
    )
    assert _files_import_offenders_by_prefix(
        [bad_pure_core], APP_PURE_CORE_FORBIDDEN, src_root=fake_src
    )
