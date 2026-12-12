"""core 的架构闸门：纯后端，不 import CLI / HTTP / UI / 反向依赖。

包拆分之后，这条边界只能靠机械检查维持：`karakara_core` 一旦 import 了
`karakara_cli`、FastAPI 或 tkinter，根环境仍能跑，但 core 的「纯后端」定位就没了，
而且要到拆包发布时才会暴露。这里只查 import，不查文档字符串。
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from karakara_runtime.paths import REPO_ROOT

CORE = REPO_ROOT / "packages" / "karakara-core" / "src" / "karakara_core"

#: core 不允许 import 的顶层模块。`requests` 是对齐/分离的 HTTP 客户端，属于允许项；
#: 这里挡的是 CLI、Web 框架、UI 工具包与反向依赖。
FORBIDDEN = {
    "argparse",
    "fastapi",
    "karakara",  # 兼容 shim；core 只能 import karakara_core 自己
    "karakara_app",
    "karakara_cli",
    "karakara_engine",
    "karakara_gui",
    "starlette",
    "tkinter",
    "uvicorn",
}


def _imported_roots(path: Path) -> Iterator[str]:
    """文件里所有绝对 import 的顶层模块名（相对 import 仍留在 core 内部，跳过）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".", 1)[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".", 1)[0]


def test_core_does_not_import_cli_http_or_ui() -> None:
    offenders: list[str] = []
    for path in sorted(CORE.rglob("*.py")):
        for root in sorted(set(_imported_roots(path))):
            if root in FORBIDDEN:
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}: {root}")

    assert not offenders, "karakara_core 越界 import：\n" + "\n".join(offenders)
